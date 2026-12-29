"""Create a secret-free, per-run provenance manifest before launch."""

import argparse
import hashlib
import json
import os
import subprocess
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from experiments.render_run import render
from experiments.collect_node_evidence import (
    _preinstalled_dependencies, validate_preinstalled_dependencies,
)
from experiments.coordinator_resources import _deployment


def _fab_provenance(fab_file: Path, metadata_file: Path) -> dict[str, str]:
    metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
    with fab_file.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    if (
        not isinstance(metadata, dict)
        or not isinstance(metadata.get("id"), str)
        or not isinstance(metadata.get("version"), str)
        or metadata.get("hash") != digest
        or not fab_file.name.endswith(f".{digest[:8]}.fab")
    ):
        raise ValueError("FAB artifact and uploaded metadata do not match")
    return {
        "id": metadata["id"],
        "hash": digest,
        "version": metadata["version"],
        "filename": fab_file.name,
    }


def _serverapp_image(image_role: str) -> dict[str, Any]:
    variable = "FL_APP_NATIVE_IMAGE" if image_role == "native" else "FL_APP_IMAGE"
    configured = subprocess.run(
        ["docker", "exec", "platform-backend", "printenv", variable],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    ).stdout.strip()
    if not configured:
        raise ValueError(f"backend has no {variable} image configured")
    image_id = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", configured],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    ).stdout.strip()
    if not image_id.startswith("sha256:") or len(image_id) != 71:
        raise ValueError("ServerApp image is not locally pinned by a full Docker ID")
    policy = subprocess.run(
        ["docker", "image", "inspect", "--format",
         '{{index .Config.Labels "mentishub.runtime-dependency-installation"}}', image_id],
        check=True, capture_output=True, text=True, timeout=20,
    ).stdout.strip()
    if policy not in {"", "<no value>", "true", "false"}:
        raise ValueError("ServerApp image runtime dependency policy is invalid")
    result: dict[str, Any] = {
        "configured_ref": configured, "image_id": image_id,
        "runtime_dependency_installation": policy != "false",
    }
    if policy == "false":
        result["preinstalled_dependencies"] = _preinstalled_dependencies(
            image_id, False, image=True,
        )
    return result


def _git_revision(path: Path) -> dict[str, str | bool]:
    revision = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    digest = hashlib.sha256()
    diff = subprocess.run(
        ["git", "-C", str(path), "diff", "--binary", "HEAD"],
        check=True,
        capture_output=True,
    ).stdout
    digest.update(diff)
    untracked = subprocess.run(
        ["git", "-C", str(path), "ls-files", "-z", "--others", "--exclude-standard"],
        check=True,
        capture_output=True,
    ).stdout.split(b"\0")
    for encoded in sorted(entry for entry in untracked if entry):
        relative = Path(os.fsdecode(encoded))
        if relative.parts[:2] == ("experiments", "runs"):
            continue
        candidate = path / relative
        if not candidate.is_file():
            continue
        digest.update(encoded)
        digest.update(b"\0")
        with candidate.open("rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(chunk)
    dirty = bool(
        subprocess.run(
            ["git", "-C", str(path), "status", "--porcelain"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )
    return {
        "commit": revision,
        "working_tree_dirty": dirty,
        "working_tree_sha256": digest.hexdigest(),
    }


def _evidence(
    repository: Path, directory: Path, labels: list[str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    collected: dict[str, Any] = {}
    for label in labels:
        path = directory / f"{label}.json"
        if not path.is_file():
            raise ValueError(f"preflight evidence not found for node {label}: {path}")
        evidence = json.loads(path.read_text(encoding="utf-8"))
        if evidence.get("profile_label") != label:
            raise ValueError(f"preflight evidence does not match node {label}")
        collected[label] = evidence

    profiles = {}
    for profile_path in sorted((repository / "fl-app/manifest-fragments").glob("*.json")):
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        profiles[profile["profile_label"]] = profile
    return collected, profiles


def build_manifest(
    repository: Path,
    plan_path: Path,
    inventory_path: Path,
    evidence_dir: Path,
    condition: str,
    scenario: str,
    repetition: int,
    fab_file: Path,
    fab_metadata: Path,
) -> dict[str, Any]:
    run = render(plan_path, condition, scenario, repetition)
    with inventory_path.open("rb") as file:
        inventory = tomllib.load(file)
    with plan_path.open("rb") as file:
        plan = tomllib.load(file)

    nodes = inventory.get("nodes")
    if not isinstance(nodes, dict) or not nodes:
        raise ValueError("inventory must define at least one node")
    deployment = None
    if "deployment" in plan:
        label, attribution, services = _deployment({"deployment": plan["deployment"]})
        if label not in nodes:
            raise ValueError("coordinator host must be one of the declared study nodes")
        deployment = {
            "coordinator_node_label": label,
            "host_resource_attribution": attribution,
            "coordinator_services": list(services),
        }

    node_evidence, profiles = _evidence(repository, evidence_dir, sorted(nodes))

    image_role = "native" if condition in {"C0", "C2"} else "observability"
    serverapp = _serverapp_image(image_role)
    if serverapp.get("runtime_dependency_installation") is not False:
        raise ValueError("sealed study requires preinstalled dependencies and runtime installation disabled")
    validate_preinstalled_dependencies(serverapp.get("preinstalled_dependencies"))
    for label, node in nodes.items():
        declared = node.get("images", {}).get(image_role)
        observed = node_evidence[label]
        supernode = observed.get("supernode") or {}
        if (
            declared is None
            or observed.get("declared_images", {}).get(image_role) != declared
            or supernode.get("status") != "running"
            or supernode.get("image_id") != declared
        ):
            raise ValueError(f"node {label} is not running the selected {image_role} image")
        policy = observed.get("runtime_dependency_installation")
        if type(policy) is not bool or policy != serverapp["runtime_dependency_installation"]:
            raise ValueError(f"node {label} dependency policy differs from ServerApp")
        dependencies = observed.get("preinstalled_dependencies")
        try:
            validated = validate_preinstalled_dependencies(dependencies)
            if validated["cuda"] == "12.8" and not validated["cuda_available"]:
                raise ValueError("CUDA device is unavailable")
        except ValueError:
            raise ValueError(f"node {label} has invalid preinstalled dependency readiness") from None
    manifest = {
        "fab": _fab_provenance(fab_file, fab_metadata),
        "schema_version": 2 if deployment is not None else 1,
        "created_at": datetime.now(UTC).isoformat(),
        "experiment": {
            "name": plan["plan"]["name"],
            "condition": condition,
            "scenario": scenario,
            "repetition": repetition,
            "seed": run["run_config"]["experiment-seed"],
            "run_config": run["run_config"],
        },
        "source_revisions": {
            "mentishub": _git_revision(repository),
            "fl_app_and_fab": _git_revision(repository / "fl-app"),
            "flower_instrumented": _git_revision(repository / "flower"),
            "platform": _git_revision(repository / "platform"),
            "flower_native_release": "1.35.0",
        },
        "images": {
            "selected_role": image_role,
            "serverapp": serverapp,
            "selected_image": run["image"],
            "plan_images": plan["images"],
            "node_images": {
                label: node.get("images", {}) for label, node in sorted(nodes.items())
            },
        },
        "telemetry_gap_policy": {
            "version": 1,
            "document": "docs/protocolo-experimental.md",
            "section": "5. Contrato de correlação",
            "rule": (
                "Event delivery is best effort: a missing event or metric is recorded "
                "as an observational gap and is never imputed or silently filled."
            ),
        },
        "topology": {
            "node_labels": sorted(nodes),
            "node_profiles": profiles,
        },
        "node_evidence": node_evidence,
    }
    if deployment is not None:
        manifest["deployment"] = deployment
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--condition", required=True)
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--repetition", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--fab-file", required=True, type=Path)
    parser.add_argument("--fab-metadata", required=True, type=Path)
    parser.add_argument(
        "--evidence-dir",
        type=Path,
        required=True,
        help="Directory of per-node preflight evidence JSON files.",
    )
    parser.add_argument(
        "--plan",
        type=Path,
        default=Path(__file__).with_name("experiment-plan.toml"),
    )
    parser.add_argument(
        "--inventory",
        type=Path,
        default=Path(__file__).with_name("inventory.toml"),
    )
    args = parser.parse_args()
    repository = Path(__file__).resolve().parents[2]
    manifest = build_manifest(
        repository,
        args.plan,
        args.inventory,
        args.evidence_dir,
        args.condition,
        args.scenario,
        args.repetition,
        args.fab_file,
        args.fab_metadata,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(manifest, file, indent=2, sort_keys=True)
        file.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
