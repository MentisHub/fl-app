"""Preserve one terminal Flower run without erasing failed or partial evidence."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from experiments.coordinator_resources import COVERAGE_FILENAME
from experiments.export_flower_task_logs import export as export_task_logs
from experiments.export_flower_events import export as export_events
from experiments.export_docker_logs import export_logs

_UUID = re.compile(r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$")
_CONTAINER = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
_DECIMAL = re.compile(r"^[1-9][0-9]{0,19}$")


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _supplemental_artifacts(run_dir: Path) -> list[dict]:
    """List the coordinator-container artifacts present, sealed state included."""
    coverage_path = run_dir / COVERAGE_FILENAME
    if not coverage_path.is_file():
        return []
    entry: dict = {
        "file": coverage_path.name,
        "sha256": _digest(coverage_path),
        "length_bytes": coverage_path.stat().st_size,
    }
    try:
        coverage = json.loads(coverage_path.read_text(encoding="utf-8"))
    except ValueError:
        return [entry]
    if not isinstance(coverage, dict):
        return [entry]
    seal = coverage.get("seal")
    if isinstance(seal, dict):
        entry["seal"] = {
            "cooperative": seal.get("cooperative"),
            "terminal_reason": seal.get("terminal_reason"),
            "sha256": seal.get("sha256"),
            "sample_count": seal.get("sample_count"),
        }
    samples_name = coverage.get("samples_file")
    if (isinstance(samples_name, str) and samples_name
            and Path(samples_name).name == samples_name
            and (run_dir / samples_name).is_file()):
        samples_path = run_dir / samples_name
        samples_digest = _digest(samples_path)
        entry["samples"] = {
            "file": samples_path.name,
            "sha256": samples_digest,
            "length_bytes": samples_path.stat().st_size,
            "sample_count": len(samples_path.read_bytes().splitlines()),
            "seal_matches": (seal.get("sha256") if isinstance(seal, dict) else None)
            == samples_digest,
        }
    return [entry]


def _command(args: list[str]) -> str:
    result = subprocess.run(args, capture_output=True, text=True, timeout=360)
    if result.returncode:
        raise RuntimeError(f"command failed: {args[0]} {args[1]}")
    return result.stdout.strip()


def archive(run_dir: Path, inventory: Path) -> dict:
    manifest = run_dir / "manifest.json"
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    training_id = record.get("training_run_id", "")
    flower_id = record.get("flower_run_id", "")
    container = record.get("serverapp_container", "")
    if (
        not isinstance(training_id, str)
        or not _UUID.fullmatch(training_id)
        or not isinstance(flower_id, str)
        or not _DECIMAL.fullmatch(flower_id)
        or not 0 < int(flower_id) < 2**64
        or not isinstance(container, str)
        or not _CONTAINER.fullmatch(container)
        or record.get("stage") != "started"
        or not manifest.is_file()
    ):
        raise ValueError("invalid run artifact")
    status_sql = (
        "select status,completed_at from platform.training_runs where id='"
        + training_id + "' and flower_run_id='" + flower_id + "'"
    )
    database = _command([
        "docker", "exec", "supabase-db", "psql", "-U", "postgres", "-d", "postgres",
        "-Atqc", status_sql,
    ])
    columns = database.split("|")
    if len(columns) != 2 or columns[0] not in {"COMPLETED", "FAILED", "CANCELLED"}:
        raise ValueError("platform run is not terminal")
    started = datetime.fromisoformat(record["started_at"].replace("Z", "+00:00"))
    completed = datetime.fromisoformat(columns[1].replace(" ", "T") + "+00:00")
    if started.tzinfo is None or completed <= started:
        raise ValueError("invalid run window")
    since = (started - timedelta(seconds=15)).astimezone(UTC).isoformat()
    until = (completed + timedelta(seconds=30)).astimezone(UTC).isoformat()
    time.sleep(max(0, (completed + timedelta(seconds=30) - datetime.now(UTC)).total_seconds()))

    output_basename = f"tcc_archive_{training_id[:8]}"
    remote_run = f"/tmp/tcc_run_{training_id[:8]}.json"
    remote_index = f"/tmp/{output_basename}.json"
    _command(["docker", "cp", str(Path(__file__).with_name("platform_run.cjs")),
              "platform-backend:/tmp/tcc_platform_run.cjs"])
    _command(["docker", "cp", str(run_dir / "run.json"), f"platform-backend:{remote_run}"])
    result = _command([
        "docker", "exec", "platform-backend", "node", "/tmp/tcc_platform_run.cjs",
        "export", remote_run, remote_index,
    ])
    for suffix, filename in (
        ("", "api-index.json"), ("_events", "api-events.json"),
        ("_metrics", "api-metrics.json"),
    ):
        destination = run_dir / filename
        if destination.exists():
            raise FileExistsError(destination)
        _command(["docker", "cp", f"platform-backend:/tmp/{output_basename}{suffix}.json",
                  str(destination)])
        os.chmod(destination, 0o600)
    api_index = json.loads((run_dir / "api-index.json").read_text(encoding="utf-8"))
    expected = {
        "COMPLETED": ("completed",),
        "FAILED": ("failed", "stopped"),
        "CANCELLED": ("stopped",),
    }[columns[0]]
    if api_index["flower_status"]["sub_status"] not in expected:
        raise ValueError("platform and Flower terminal status do not match")
    log_index = export_logs(manifest, inventory, since, until, container)
    if any(entry["exit_code"] for entry in log_index["logs"]):
        raise RuntimeError("at least one Flower Docker log could not be archived")
    event_count = export_events(int(flower_id), run_dir / "task-events.jsonl")
    persisted_count = api_index["event_count"]
    task_log_count = export_task_logs(int(flower_id), run_dir / "flower-task-logs.jsonl")
    return {
        "training_run_id": training_id,
        "flower_run_id": flower_id,
        "platform_status": columns[0],
        "flower_status": api_index["flower_status"],
        "events": event_count,
        "persisted_events": persisted_count,
        "task_logs": task_log_count,
        "logs": len(log_index["logs"]),
        "since": since,
        "until": until,
        "api_export": result,
        "supplemental": _supplemental_artifacts(run_dir),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--inventory", required=True, type=Path)
    args = parser.parse_args()
    result = archive(args.run_dir, args.inventory)
    print(f"Archived {result['events']} Flower events, {result['task_logs']} Flower task logs, "
          f"and {result['logs']} Docker logs; "
          f"Flower={result['flower_status']['sub_status']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
