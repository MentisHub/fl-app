"""Assemble the deployed-state evidence of one node for one experiment run."""

import argparse
import hashlib
import json
import os
import re
import selectors
import subprocess
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Mirrors collect_node_profile so this script also runs as a standalone file on a node.
_PROFILE_LABEL = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
_IMAGE_ROLES = {"native", "observability"}


def build_evidence(
    profile_label: str,
    declared_images: dict[str, str],
    script_paths: list[Path],
    telemetry: dict[str, Any],
    supernode: dict[str, str] | None,
    node_agent_status: str | None,
    checkout_commit: str | None,
) -> dict[str, Any]:
    """Return what this node actually runs, without secrets or host identity."""
    if not _PROFILE_LABEL.fullmatch(profile_label):
        raise ValueError(
            "profile label must use lowercase letters, digits, and hyphens only"
        )
    if set(declared_images) - _IMAGE_ROLES:
        raise ValueError("declared images must use the native and observability roles")
    if any(not _IMAGE_ID.fullmatch(image) for image in declared_images.values()):
        raise ValueError("declared images must be full sha256 image IDs")
    scripts: dict[str, str] = {}
    for path in script_paths:
        if path.name in scripts:
            raise ValueError(f"node script repeated: {path.name}")
        scripts[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    if not scripts:
        raise ValueError("at least one node script digest is required")

    return {
        "schema_version": 1,
        "profile_label": profile_label,
        "captured_at": datetime.now(UTC).isoformat(),
        "declared_images": dict(sorted(declared_images.items())),
        "telemetry": telemetry,
        "supernode": supernode,
        "node_agent": {"status": node_agent_status} if node_agent_status else None,
        "scripts": dict(sorted(scripts.items())),
        "checkout_commit": checkout_commit,
    }


def _declared_image(value: str) -> tuple[str, str]:
    role, separator, image = value.partition("=")
    if not separator or role not in _IMAGE_ROLES or not _IMAGE_ID.fullmatch(image):
        raise ValueError(
            "declared images must use native=<sha256 image ID> or "
            "observability=<sha256 image ID>"
        )
    return role, image


def _resource_interval(value: str) -> int:
    try:
        seconds = int(value)
    except ValueError:
        raise ValueError("resource interval must be a positive whole number of seconds")
    if seconds < 1:
        raise ValueError("resource interval must be a positive whole number of seconds")
    return seconds


def _preinstalled_dependencies(
    target: str, require_cuda: bool, *, image: bool = False,
) -> dict[str, Any]:
    pattern = _IMAGE_ID if image else re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
    if not pattern.fullmatch(target):
        raise ValueError("Dependency probe target is invalid")
    probe = (
        "import json,importlib.metadata as m;"
        "import torch,torchvision,flwr_datasets,opentelemetry.sdk;"
        "import opentelemetry.exporter.otlp.proto.http.metric_exporter;"
        "names=('flwr','flwr-datasets','opentelemetry-api','opentelemetry-sdk',"
        "'opentelemetry-exporter-otlp-proto-http');"
        "print(json.dumps(dict(torch=torch.__version__,torchvision=torchvision.__version__,"
        "cuda=torch.version.cuda,cuda_available=torch.cuda.is_available(),"
        "packages={n:m.version(n) for n in names})))"
    )
    probe = (
        "import os,signal;signal.signal(signal.SIGALRM,lambda *_:os._exit(124));"
        "signal.alarm(25);"
    ) + probe
    probe_name = "tcc-dependency-probe-" + uuid.uuid4().hex if image else None
    command = (
        ["docker", "run", "--name", probe_name, "--pull", "never", "--network", "none", "--entrypoint", "python3", target]
        if image else ["docker", "exec", target, "python3"]
    )
    process = None
    try:
        process = subprocess.Popen(
            [*command, "-c", probe], stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 30
        captured = bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise ValueError("Preinstalled dependency probe timed out")
                chunk = os.read(process.stdout.fileno(), 2049 - len(captured))
                if not chunk:
                    break
                captured.extend(chunk)
                if len(captured) > 2048:
                    raise ValueError("Preinstalled dependency evidence is oversized")
        if process.wait(timeout=max(0.01, deadline - time.monotonic())) != 0:
            raise ValueError("Preinstalled FAB dependencies are unavailable")
        data = json.loads(captured)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("Preinstalled FAB dependencies are unavailable") from None
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            process.stdout.close()
        if probe_name is not None:
            try:
                cleanup = subprocess.run(
                    ["docker", "rm", "--force", probe_name],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=5,
                )
            except (OSError, subprocess.SubprocessError):
                raise ValueError("Dependency probe cleanup failed") from None
            if cleanup.returncode != 0 and process is not None and process.returncode == 0:
                raise ValueError("Dependency probe cleanup failed")
    return validate_preinstalled_dependencies(data, require_cuda)


def validate_preinstalled_dependencies(
    data: Any, require_cuda: bool = False,
) -> dict[str, Any]:
    expected = {"torch", "torchvision", "cuda", "cuda_available", "packages"}
    package_names = {
        "flwr", "flwr-datasets", "opentelemetry-api", "opentelemetry-sdk",
        "opentelemetry-exporter-otlp-proto-http",
    }
    if (
        not isinstance(data, dict) or set(data) != expected
        or not isinstance(data["packages"], dict)
        or set(data["packages"]) != package_names
        or type(data["cuda_available"]) is not bool
    ):
        raise ValueError("Preinstalled dependency evidence is invalid")
    versions = [data["torch"], data["torchvision"], *data["packages"].values()]
    if any(not isinstance(v, str) or not re.fullmatch(r"[0-9][0-9A-Za-z.+_-]{0,63}", v) for v in versions):
        raise ValueError("Preinstalled dependency versions are invalid")
    if (
        data["torch"] not in ("2.11.0", "2.11.0+cpu", "2.11.0+cu128")
        or data["torchvision"] not in ("0.26.0", "0.26.0+cpu", "0.26.0+cu128")
    ):
        raise ValueError("Preinstalled PyTorch versions differ from the FAB pins")
    if data["cuda"] is not None and data["cuda"] != "12.8":
        raise ValueError("Preinstalled CUDA backend is not the approved backend")
    cuda_build = data["cuda"] == "12.8"
    if (
        (cuda_build and (
            data["torch"] != "2.11.0+cu128" or data["torchvision"] != "0.26.0+cu128"
        ))
        or (not cuda_build and (
            data["torch"].endswith("+cu128") or data["torchvision"].endswith("+cu128")
            or data["cuda_available"]
        ))
    ):
        raise ValueError("Preinstalled dependency backend evidence is inconsistent")
    if require_cuda and (not cuda_build or not data["cuda_available"]):
        raise ValueError("Preinstalled PyTorch cannot use the required CUDA device")
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile-label", required=True)
    parser.add_argument("--script-path", action="append", default=[], type=Path)
    parser.add_argument("--declared-image", action="append", default=[])
    parser.add_argument("--supernode-name")
    parser.add_argument("--supernode-status")
    parser.add_argument("--supernode-image-id")
    parser.add_argument("--node-agent-status")
    parser.add_argument("--node-agent-name")
    parser.add_argument("--flower-node-id")
    parser.add_argument("--otlp-endpoint")
    parser.add_argument("--resource-interval-seconds")
    parser.add_argument("--checkout-commit")
    parser.add_argument("--runtime-dependency-installation", choices=("true", "false"), default="true")
    parser.add_argument("--require-cuda", action="store_true")
    args = parser.parse_args()

    declared_images: dict[str, str] = {}
    for entry in args.declared_image:
        role, image = _declared_image(entry)
        if role in declared_images:
            raise ValueError(f"declared image role repeated: {role}")
        declared_images[role] = image

    telemetry: dict[str, Any] = {}
    if args.node_agent_name:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", args.node_agent_name):
            raise ValueError("node-agent container name is invalid")
        telemetry["node_agent_container_name"] = args.node_agent_name
    if args.flower_node_id:
        if not re.fullmatch(r"[1-9][0-9]{0,19}", args.flower_node_id):
            raise ValueError("Flower node ID is invalid")
        telemetry["flower_node_id"] = args.flower_node_id
    if args.otlp_endpoint:
        telemetry["otlp_endpoint"] = args.otlp_endpoint
    if args.resource_interval_seconds:
        telemetry["resource_interval_seconds"] = _resource_interval(
            args.resource_interval_seconds
        )

    supernode = None
    if args.supernode_status:
        supernode = {"name": args.supernode_name, "status": args.supernode_status}
        if args.supernode_image_id:
            if not _IMAGE_ID.fullmatch(args.supernode_image_id):
                raise ValueError("supernode image ID must be a full sha256 image ID")
            supernode["image_id"] = args.supernode_image_id

    evidence = build_evidence(
        args.profile_label,
        declared_images,
        args.script_path,
        telemetry,
        supernode,
        args.node_agent_status,
        args.checkout_commit,
    )
    evidence["runtime_dependency_installation"] = args.runtime_dependency_installation == "true"
    if not evidence["runtime_dependency_installation"]:
        if supernode is None or supernode["status"] != "running":
            parser.error("Preinstalled dependencies require a running SuperNode")
        try:
            evidence["preinstalled_dependencies"] = _preinstalled_dependencies(
                args.supernode_name or "", args.require_cuda,
            )
        except ValueError as error:
            parser.error(str(error))
    print(json.dumps(evidence, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
