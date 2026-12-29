"""Coordinate individually configured SuperNodes through fail-closed SSH."""

import argparse
import concurrent.futures
import json
import re
import shlex
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from experiments.collect_node_profile import _PROFILE_LABEL

_ACTIONS = {"preflight", "profile", "start", "replace", "agent-start", "agent-stop", "status", "stop"}
_IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
_IMAGE_ROLES = {"native", "observability"}
_CONDITIONS = {"C0", "C1", "C2", "C3"}
_SCENARIOS = {"normal", "label_corruption", "client_delay", "client_failure"}


@dataclass(frozen=True)
class SshConfig:
    identity_file: Path
    known_hosts_file: Path


@dataclass(frozen=True)
class Node:
    label: str
    host: str
    user: str
    port: int
    workdir: str
    environment_file: str
    wsl_distribution: str | None = None
    image_refs: dict[str, str] | None = None


def _required_string(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _absolute_path(value: str, key: str) -> str:
    if not value.startswith("/"):
        raise ValueError(f"{key} must be an absolute path")
    return value


def _wsl_path(value: str, key: str) -> str:
    if not value.startswith("/") or any(
        character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-/"
        for character in value
    ):
        raise ValueError(f"{key} must be an absolute WSL path without shell characters")
    return value


def _wsl_distribution(value: Any, key: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value or any(
        character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
        for character in value
    ):
        raise ValueError(f"{key} must be a WSL distribution name")
    return value


def load_inventory(path: Path) -> tuple[SshConfig, list[Node]]:
    with path.open("rb") as file:
        data = tomllib.load(file)

    ssh = data.get("ssh")
    if not isinstance(ssh, dict):
        raise ValueError("inventory must define [ssh]")
    ssh_config = SshConfig(
        identity_file=Path(_required_string(ssh, "identity_file")).expanduser(),
        known_hosts_file=Path(_required_string(ssh, "known_hosts_file")).expanduser(),
    )

    nodes = data.get("nodes")
    if not isinstance(nodes, dict) or not nodes:
        raise ValueError("inventory must define at least one [nodes.<label>] entry")

    result: list[Node] = []
    for label, value in nodes.items():
        if not isinstance(label, str) or not _PROFILE_LABEL.fullmatch(label):
            raise ValueError(
                "node labels must use lowercase letters, digits, and hyphens"
            )
        if not isinstance(value, dict):
            raise ValueError(f"nodes.{label} must be a table")
        port = value.get("port", 22)
        if (
            isinstance(port, bool)
            or not isinstance(port, int)
            or not 1 <= port <= 65535
        ):
            raise ValueError(f"nodes.{label}.port must be a TCP port")
        distribution = _wsl_distribution(
            value.get("wsl_distribution"), f"nodes.{label}.wsl_distribution"
        )
        workdir = _required_string(value, "workdir")
        environment_file = _required_string(value, "environment_file")
        configured_images = value.get("images")
        image_refs = None
        if configured_images is not None:
            if not isinstance(configured_images, dict) or set(configured_images) != _IMAGE_ROLES:
                raise ValueError(f"nodes.{label}.images must define native and observability IDs")
            if any(
                not isinstance(ref, str) or not _IMAGE_ID.fullmatch(ref)
                for ref in configured_images.values()
            ):
                raise ValueError(f"nodes.{label}.images must contain full sha256 image IDs")
            image_refs = dict(configured_images)
        if distribution is not None:
            workdir = _wsl_path(workdir, f"nodes.{label}.workdir")
            environment_file = _wsl_path(
                environment_file, f"nodes.{label}.environment_file"
            )
        result.append(
            Node(
                label=label,
                host=_required_string(value, "host"),
                user=_required_string(value, "user"),
                port=port,
                workdir=_absolute_path(workdir, "workdir"),
                environment_file=_absolute_path(environment_file, "environment_file"),
                wsl_distribution=distribution,
                image_refs=image_refs,
            )
        )
    return ssh_config, result


def build_ssh_command(
    ssh: SshConfig,
    node: Node,
    action: str,
    image_ref: str | None = None,
    run_id: int | None = None,
    condition: str | None = None,
    scenario: str | None = None,
    repetition: int | None = None,
    image_role: str | None = None,
) -> list[str]:
    if action not in _ACTIONS:
        raise ValueError(f"unsupported action: {action}")
    if image_ref is not None and image_role is not None:
        raise ValueError("choose either an image ID or image role")
    if image_role is not None:
        if action not in {"start", "replace"} or image_role not in _IMAGE_ROLES:
            raise ValueError("image role must be native or observability for start or replace")
        if node.image_refs is None:
            raise ValueError(f"nodes.{node.label}.images must define native and observability IDs")
        image_ref = node.image_refs[image_role]
    if image_ref is not None:
        if action not in {"start", "replace"} or not _IMAGE_ID.fullmatch(image_ref):
            raise ValueError("image reference must be a full sha256 ID for start or replace")
    if action == "replace" and image_ref is None:
        raise ValueError("replace requires a full sha256 image ID or image role")

    context = (run_id, condition, scenario, repetition)
    if action == "agent-start":
        if (
            isinstance(run_id, bool)
            or not isinstance(run_id, int)
            or run_id < 1
            or condition not in _CONDITIONS
            or scenario not in _SCENARIOS
            or isinstance(repetition, bool)
            or not isinstance(repetition, int)
            or not 1 <= repetition <= 20
        ):
            raise ValueError("agent-start requires a valid run context")
    elif any(value is not None for value in context):
        raise ValueError("run context is only valid with agent-start")

    if action == "preflight":
        if node.image_refs is None:
            raise ValueError(
                f"nodes.{node.label}.images must define native and observability IDs"
            )

    script = f"{node.workdir}/experiments/node_agent.sh"
    agent_arguments = [script]
    if action != "profile":
        agent_arguments.extend(["--environment-file", node.environment_file])
    agent_arguments.append(action)
    if action in {"profile", "preflight"}:
        agent_arguments.extend(["--profile-label", node.label])
    if image_ref is not None:
        agent_arguments.extend(["--image-ref", image_ref])
    if action == "preflight":
        for role, reference in sorted(node.image_refs.items()):
            agent_arguments.extend(["--expected-image", f"{role}={reference}"])
    if action == "agent-start":
        agent_arguments.extend(
            [
                "--run-id",
                str(run_id),
                "--condition",
                str(condition),
                "--scenario",
                str(scenario),
                "--repetition",
                str(repetition),
            ]
        )
    remote_arguments = agent_arguments
    if node.wsl_distribution is not None:
        remote_arguments = [
            "wsl.exe",
            "-d",
            node.wsl_distribution,
            "-u",
            "root",
            "--",
            "/bin/bash",
            *agent_arguments,
        ]

    return [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={ssh.known_hosts_file}",
        "-o",
        "IdentitiesOnly=yes",
        "-i",
        str(ssh.identity_file),
        "-p",
        str(node.port),
        f"{node.user}@{node.host}",
        shlex.join(remote_arguments),
    ]


def _validate_ssh_files(ssh: SshConfig) -> None:
    if not ssh.identity_file.is_file():
        raise ValueError(f"SSH identity file not found: {ssh.identity_file}")
    if not ssh.known_hosts_file.is_file():
        raise ValueError(f"SSH known_hosts file not found: {ssh.known_hosts_file}")


def run_node(
    ssh: SshConfig,
    node: Node,
    action: str,
    image_ref: str | None = None,
    run_id: int | None = None,
    condition: str | None = None,
    scenario: str | None = None,
    repetition: int | None = None,
    image_role: str | None = None,
) -> tuple[str, bool, str]:
    try:
        completed = subprocess.run(
            build_ssh_command(
                ssh,
                node,
                action,
                image_ref,
                run_id,
                condition,
                scenario,
                repetition,
                image_role,
            ),
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return node.label, False, "SSH command timed out after 120 seconds"
    except OSError as error:
        return node.label, False, f"SSH command could not start: {error}"
    output = (
        completed.stdout if completed.returncode == 0 else completed.stderr
    ).strip()
    return node.label, completed.returncode == 0, output


def write_evidence(directory: Path, label: str, output: str) -> tuple[bool, str]:
    try:
        evidence = json.loads(output)
    except json.JSONDecodeError as error:
        return False, f"preflight evidence is not valid JSON: {error}"
    if not isinstance(evidence, dict) or evidence.get("profile_label") != label:
        return False, "preflight evidence does not report the expected node label"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{label}.json"
    if path.exists():
        return False, f"preflight evidence already exists: {path}"
    with path.open("x", encoding="utf-8") as file:
        json.dump(evidence, file, indent=2, sort_keys=True)
        file.write("\n")
    return True, str(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--parallelism", type=int, default=1)
    parser.add_argument("--image-ref")
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--image-role", choices=sorted(_IMAGE_ROLES))
    parser.add_argument("--condition")
    parser.add_argument("--scenario")
    parser.add_argument("--repetition", type=int)
    parser.add_argument(
        "--evidence-dir",
        type=Path,
        help="Write one deployed-state JSON file per node. Requires the preflight action.",
    )
    parser.add_argument("action", choices=sorted(_ACTIONS))
    args = parser.parse_args()

    if args.parallelism < 1:
        parser.error("--parallelism must be greater than zero")
    if args.evidence_dir is not None and args.action != "preflight":
        parser.error("--evidence-dir is only valid with the preflight action")
    try:
        ssh, nodes = load_inventory(args.inventory)
        _validate_ssh_files(ssh)
        for node in nodes:
            build_ssh_command(
                ssh,
                node,
                args.action,
                image_ref=args.image_ref,
                image_role=args.image_role,
                run_id=args.run_id,
                condition=args.condition,
                scenario=args.scenario,
                repetition=args.repetition,
            )
    except (OSError, ValueError, tomllib.TOMLDecodeError) as error:
        parser.error(str(error))

    failures = 0
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=args.parallelism
    ) as executor:
        futures = [
            executor.submit(
                run_node,
                ssh,
                node,
                args.action,
                args.image_ref,
                args.run_id,
                args.condition,
                args.scenario,
                args.repetition,
                args.image_role,
            )
            for node in nodes
        ]
        for future in concurrent.futures.as_completed(futures):
            label, succeeded, output = future.result()
            if succeeded and args.evidence_dir is not None:
                succeeded, output = write_evidence(args.evidence_dir, label, output)
            status = "ok" if succeeded else "failed"
            print(f"[{status}] {label}")
            if output:
                print(output)
            failures += not succeeded
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
