"""Archive SuperLink, ServerApp, and SuperNode Docker logs per experiment run."""

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from experiments.orchestrate import load_inventory

_CONTAINER = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
_LOCAL_SERVICES = ("superlink",)


def _time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("log window timestamps must have an explicit UTC offset")
    return parsed.astimezone(UTC)


def _container(value: str) -> str:
    if not _CONTAINER.fullmatch(value):
        raise ValueError("invalid Docker container name in log export")
    return value


def _ssh_command(ssh, node, docker_args: list[str]) -> list[str]:
    remote = docker_args
    if node.wsl_distribution:
        remote = ["wsl.exe", "-d", node.wsl_distribution, "-u", "root", "--", *docker_args]
    return [
        "ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={ssh.known_hosts_file}", "-o", "IdentitiesOnly=yes",
        "-i", str(ssh.identity_file), "-p", str(node.port),
        f"{node.user}@{node.host}", shlex.join(remote),
    ]


def export_logs(
    manifest_path: Path,
    inventory_path: Path,
    since: str,
    until: str,
    serverapp_container: str,
) -> dict:
    if _time(until) <= _time(since):
        raise ValueError("log window must end after it begins")
    serverapp_container = _container(serverapp_container)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    ssh, nodes = load_inventory(inventory_path)
    expected = set(manifest["node_evidence"])
    if expected != {node.label for node in nodes}:
        raise ValueError("manifest node labels do not match the inventory")

    directory = manifest_path.parent / "docker-logs"
    directory.mkdir(mode=0o700, exist_ok=True)
    exported = []
    jobs = []
    for node in nodes:
        evidence = manifest["node_evidence"][node.label]
        entry = evidence.get("supernode") or {}
        if not entry.get("name"):
            raise ValueError(f"missing SuperNode container name for {node.label}")
        name = _container(entry["name"])
        docker_args = [
            "docker", "logs", "--timestamps", "--since", since,
            "--until", until, name,
        ]
        jobs.append((f"{node.label}-supernode", name, _ssh_command(ssh, node, docker_args)))
    for name in (*_LOCAL_SERVICES, serverapp_container):
        jobs.append((f"coordinator-{name}", name, [
            "docker", "logs", "--timestamps", "--since", since, "--until", until, name,
        ]))

    for label, container, command in jobs:
        path = directory / f"{label}.log"
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
            try:
                completed = subprocess.run(command, stdout=file, stderr=subprocess.STDOUT, timeout=180)
                exit_code = completed.returncode
            except subprocess.TimeoutExpired:
                exit_code = -1
        digest = hashlib.sha256()
        with path.open("rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(chunk)
        exported.append({
            "component": label,
            "container": container,
            "file": path.name,
            "sha256": digest.hexdigest(),
            "bytes": path.stat().st_size,
            "exit_code": exit_code,
        })
    index = {
        "since": since,
        "until": until,
        "captured_at": datetime.now(UTC).isoformat(),
        "logs": exported,
    }
    index_path = directory / "index.json"
    with os.fdopen(os.open(index_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
        json.dump(index, file, indent=2, sort_keys=True)
        file.write("\n")
    return index


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--since", required=True)
    parser.add_argument("--until", required=True)
    parser.add_argument("--serverapp-container", required=True)
    args = parser.parse_args()
    index = export_logs(
        args.manifest, args.inventory, args.since, args.until,
        args.serverapp_container,
    )
    failures = [entry["component"] for entry in index["logs"] if entry["exit_code"]]
    print(f"Archived {len(index['logs'])} container logs; failures: {', '.join(failures) or 'none'}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
