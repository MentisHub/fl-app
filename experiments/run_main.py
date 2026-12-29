"""Run the preregistered main schedule serially, preserving every attempt."""

import argparse
import hashlib
import json
import os
import subprocess
import tomllib
from pathlib import Path

from experiments.prepare_schedule import prepare
from experiments.run_pilot import run_one
from experiments.pilot_queue import _ensure_role
from experiments.create_manifest import _git_revision, _serverapp_image
from experiments.bounded_command import run_bounded
from experiments.coordinator_resources import SERVICES


_RESOURCE_SCRIPTS = (
    "resource_sampler.py", "resource_sampler.ps1", "resource_telemetry.py",
    "run_pilot.py", "run_main.py", "platform_run.cjs",
    "node_agent.sh", "collect_node_evidence.py", "coordinator_resources.py",
    "bounded_command.py",
)

_DEPLOYMENT_FILES = (
    "docker/compose/docker-compose.dev.yml",
    "docker/compose/docker-compose.override.dev.yml",
    "docker/compose/docker-compose.lab.yml",
    "platform/docker/docker-compose.dev.yml",
    "docker/supabase/kong.lab.yml",
    "docker/observability/otel-collector.yaml",
    "docker/observability/prometheus.yml",
    "docker/env/.env.dev",
    "docker/env/.env.lab-v14",
    "fl-app/docker/scripts/common.sh",
    "docker/network/install-lab-v14-ingress.py",
)

_DEPLOYMENT_CERTIFICATES = (
    "certs-lab-v14/ca.crt",
    "certs-lab-v14/server.crt",
    "certs-lab-v14/node-https.crt",
)


def _require_frozen_deployment(provenance: dict, repository: Path) -> None:
    hashes = provenance.get("deployment_config_sha256")
    if not isinstance(hashes, dict) or set(hashes) != set(_DEPLOYMENT_FILES):
        raise RuntimeError("laboratory provenance lacks deployment configuration hashes")
    for name in _DEPLOYMENT_FILES:
        if hashlib.sha256((repository / name).read_bytes()).hexdigest() != hashes[name]:
            raise RuntimeError("frozen laboratory deployment configuration changed")
    certificates = provenance.get("deployment_certificate_sha256")
    if not isinstance(certificates, dict) or set(certificates) != set(_DEPLOYMENT_CERTIFICATES):
        raise RuntimeError("laboratory provenance lacks public certificate hashes")
    for name in _DEPLOYMENT_CERTIFICATES:
        if hashlib.sha256((repository / name).read_bytes()).hexdigest() != certificates[name]:
            raise RuntimeError("frozen laboratory service certificate changed")
    ingress = run_bounded(
        ["systemctl", "is-active", "--quiet", "mentishub-lab-ingress-v14.service"],
        timeout=5, max_stdout_bytes=64,
    )
    if ingress.returncode:
        raise RuntimeError("laboratory ingress policy is not active")
    expected = provenance.get("deployment_service_images")
    if not isinstance(expected, dict) or set(expected) != set(SERVICES):
        raise RuntimeError("laboratory provenance lacks service image pins")
    result = run_bounded(
        ["docker", "inspect", "--format", "{{.Name}}\t{{.Image}}", *SERVICES],
        timeout=5, max_stdout_bytes=4096,
    )
    if result.returncode:
        raise RuntimeError("laboratory service images could not be inspected")
    observed = {}
    for line in result.stdout.decode("ascii").splitlines():
        name, image = line.split("\t")
        observed[name.lstrip("/")] = image
    if observed != expected:
        raise RuntimeError("frozen laboratory service image changed")


def _load_schedule(path: Path, plan: Path) -> tuple[dict, str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    expected = prepare(plan)
    if payload != expected:
        raise ValueError("frozen schedule does not match the frozen experiment plan")
    cells = payload.get("cells")
    if not isinstance(cells, list) or len(cells) != 320:
        raise ValueError("main study requires exactly 320 scheduled cells")
    ids = [cell.get("experiment_id") for cell in cells]
    if len(set(ids)) != 320 or any(not isinstance(value, str) for value in ids):
        raise ValueError("schedule experiment IDs are missing or duplicated")
    return payload, hashlib.sha256(path.read_bytes()).hexdigest()


def _artifact_digest(run_dir: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(path for path in run_dir.rglob("*")
                       if path.is_file() and path.name != "main-validation.json"):
        digest.update(path.relative_to(run_dir).as_posix().encode())
        digest.update(b"\0")
        with path.open("rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def _completed(
    run_dir: Path, cell: dict, schedule_digest: str,
    source_revisions: dict | None = None,
) -> bool:
    marker = run_dir / "main-validation.json"
    if not marker.is_file():
        return False
    record = json.loads(marker.read_text(encoding="utf-8"))
    try:
        manifest_digest = hashlib.sha256((run_dir / "manifest.json").read_bytes()).hexdigest()
        metrics_digest = hashlib.sha256((run_dir / "api-metrics.json").read_bytes()).hexdigest()
    except FileNotFoundError:
        return False
    return (record.get("schedule_sha256") == schedule_digest
            and record.get("experiment_id") == cell["experiment_id"]
            and record.get("manifest_sha256") == manifest_digest
            and record.get("metrics_sha256") == metrics_digest
            and record.get("artifacts_sha256") == _artifact_digest(run_dir)
            and (source_revisions is None
                 or record.get("source_revisions") == source_revisions))


def _record_invalid(ledger: Path, run_dir: Path, cell: dict, error: Exception) -> None:
    ledger.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    record = {
        "condition": cell["condition"],
        "scenario": cell["scenario"],
        "seed": cell["seed"],
        "repetition": cell["repetition"],
        "experiment_id": cell["experiment_id"],
        "artifact_dir": run_dir.name,
        "reason": f"main runner halted before validation ({type(error).__name__})",
        "status": "invalid-main-run",
    }
    descriptor = os.open(ledger, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as file:
        file.write(json.dumps(record, sort_keys=True) + "\n")

def _source_revisions(repository: Path) -> dict[str, dict[str, str | bool]]:
    return {
        "mentishub": _git_revision(repository),
        "fl_app_and_fab": _git_revision(repository / "fl-app"),
        "flower_instrumented": _git_revision(repository / "flower"),
        "platform": _git_revision(repository / "platform"),
    }


def _require_frozen_inputs(args: argparse.Namespace, provenance: dict, repository: Path) -> None:
    plan = None
    for key, path in (
        ("schedule_sha256", args.schedule),
        ("plan_sha256", args.plan),
        ("inventory_sha256", args.inventory),
        ("fab_sha256", args.fab_file),
        ("fab_metadata_sha256", args.fab_metadata),
    ):
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != provenance.get(key):
            raise RuntimeError(f"frozen main-study input changed: {key}")
        if key == "plan_sha256":
            plan = tomllib.loads(content.decode("utf-8"))
    if plan is not None and "deployment" in plan:
        _require_frozen_deployment(provenance, repository)
    if _source_revisions(repository) != provenance.get("source_revisions"):
        raise RuntimeError("source tree differs from main-study provenance")
    scripts = provenance.get("resource_script_sha256", {})
    if set(scripts) != set(_RESOURCE_SCRIPTS):
        raise RuntimeError("main-study provenance lacks resource instrumentation hashes")
    for name in _RESOURCE_SCRIPTS:
        actual = hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
        if actual != scripts[name]:
            raise RuntimeError(f"frozen instrumentation changed: {name}")
    for role in ("native", "observability"):
        if _serverapp_image(role) != provenance.get("serverapp_images", {}).get(role):
            raise RuntimeError(f"frozen ServerApp image changed: {role}")
    coordinator = provenance.get("coordinator", {})
    image = subprocess.run(
        ["docker", "inspect", "superlink", "--format", "{{.Image}}"],
        check=True, capture_output=True, text=True, timeout=30,
    ).stdout.strip()
    if image != coordinator.get("image"):
        raise RuntimeError("frozen SuperLink image changed")
    corestate = (
        repository / "flower/framework/py/flwr/supercore/corestate/sql_corestate.py"
    )
    if hashlib.sha256(corestate.read_bytes()).hexdigest() != coordinator.get(
        "corestate_source_sha256"
    ):
        raise RuntimeError("frozen SuperLink SQL state source changed")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schedule", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--inventory", required=True, type=Path)
    parser.add_argument("--fab-file", required=True, type=Path)
    parser.add_argument("--fab-metadata", required=True, type=Path)
    parser.add_argument("--runs-dir", required=True, type=Path)
    parser.add_argument("--provenance", required=True, type=Path)
    parser.add_argument("--start-at", help="resume at a scheduled experiment ID")
    args = parser.parse_args()

    schedule, digest = _load_schedule(args.schedule, args.plan)
    args.runs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    repository = Path(__file__).resolve().parents[2]
    provenance_bytes = args.provenance.read_bytes()
    provenance = json.loads(provenance_bytes)
    _require_frozen_inputs(args, provenance, repository)
    frozen_sources = provenance["source_revisions"]
    cells = schedule["cells"]
    if args.start_at:
        indexes = [i for i, cell in enumerate(cells)
                   if cell["experiment_id"] == args.start_at]
        if not indexes:
            raise ValueError("resume ID is not in the frozen schedule")
        if any(not _completed(args.runs_dir / cell["experiment_id"], cell, digest,
                              frozen_sources)
               for cell in cells[:indexes[0]]):
            raise ValueError("all earlier cells must have validated archives before resume")
        cells = cells[indexes[0]:]

    for cell in cells:
        if args.provenance.read_bytes() != provenance_bytes:
            raise RuntimeError("main-study provenance changed")
        _require_frozen_inputs(args, provenance, repository)
        run_dir = args.runs_dir / cell["experiment_id"]
        if _completed(run_dir, cell, digest, frozen_sources):
            print(f"main_skip_validated {cell['experiment_id']}", flush=True)
            continue
        if run_dir.exists() and any(run_dir.iterdir()):
            raise FileExistsError(f"unvalidated attempt already exists: {run_dir}")
        condition = cell["condition"]
        scenario = cell["scenario"]
        repetition = cell["repetition"]
        try:
            _ensure_role(args.inventory, condition)
            run_one(run_dir, args.plan, args.inventory, args.fab_file,
                    args.fab_metadata, condition, scenario, repetition)
            _require_frozen_inputs(args, provenance, repository)
            manifest = run_dir / "manifest.json"
            metrics = run_dir / "api-metrics.json"
            if not manifest.is_file() or not metrics.is_file():
                raise RuntimeError("run completed without archived manifest and metric export")
        except Exception as error:
            _record_invalid(args.runs_dir.parent / "invalid-runs.jsonl",
                            run_dir, cell, error)
            raise
        marker = {
            "schema_version": 1,
            "schedule_sha256": digest,
            "experiment_id": cell["experiment_id"],
            "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
            "metrics_sha256": hashlib.sha256(metrics.read_bytes()).hexdigest(),
            "artifacts_sha256": _artifact_digest(run_dir),
            "source_revisions": frozen_sources,
        }
        (run_dir / "main-validation.json").write_text(
            json.dumps(marker, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        (run_dir / "main-validation.json").chmod(0o600)
        print(f"main_validated {cell['experiment_id']}", flush=True)
    print("main_schedule_complete", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
