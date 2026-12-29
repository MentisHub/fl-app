"""Collect sealed per-role Docker counters for a declared coordinator deployment.

Supplemental to the five physical/VM resource streams: only runs whose manifest
declares ``schema_version`` 2 with an explicit coordinator deployment are
sampled. The collector reads Docker's own counters for the nine declared
coordinator services plus, once a run is bound, the single active ServerApp
container. Container environments, logs, and credentials are never inspected.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Docker byte quantities are parsed with the same bounded parser the worker
# sampler uses; importing it keeps one unit table without changing that module.
from experiments.resource_sampler import _docker_failure_context, _pair_bytes
from experiments.bounded_command import OutputLimitExceeded, run_bounded

SERVICES: tuple[str, ...] = (
    "platform-backend",
    "superlink",
    "supabase-db",
    "supabase-auth",
    "supabase-rest",
    "supabase-storage",
    "supabase-kong",
    "otel-collector",
    "prometheus",
)
HOST_RESOURCE_ATTRIBUTION = "coordinator_plus_client"
COVERAGE_FILENAME = "coordinator-coverage.json"
SAMPLES_FILENAME_TEMPLATE = "resource-samples-coordinator_containers-{label}.jsonl"

_SCHEMA_VERSION = 1
_EXPERIMENT_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,127}$")
_LABEL = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_CONTAINER = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
_CONTAINER_ID = re.compile(r"^[0-9a-f]{12,64}$")
_FULL_CONTAINER_ID = re.compile(r"^[0-9a-f]{64}$")
_UUID = re.compile(r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$")
_DECIMAL = re.compile(r"^[1-9][0-9]{0,19}$")
_SERVERAPP = re.compile(r"^serverapp-[0-9a-f]{8}$")
_INTERVAL_SECONDS = 5.0
_STALE_SECONDS = 20.0
_DOCKER_TIMEOUT_SECONDS = 5
_MAX_SAMPLES = 1200
_MAX_LINE_BYTES = 65536
_MAX_GAP_SECONDS = 15.0
_STATS_FIELDS = (
    "network_receive_bytes_total",
    "network_transmit_bytes_total",
    "block_read_bytes_total",
    "block_write_bytes_total",
)
_SHARED_HOST_SEMANTICS: dict[str, Any] = {
    "attribution": HOST_RESOURCE_ATTRIBUTION,
    "coordinator_and_client_share_physical_host": True,
    "container_counters_are_not_isolated_host_totals": True,
    "container_counters_must_not_be_summed_with_host_totals": True,
    "container_network_counters_include_intra_host_bridge_traffic": True,
    "note": (
        "Coordinator containers share their physical host with the local client; "
        "container counters are subsets of host activity and must never be "
        "reported as, or summed into, isolated host totals."
    ),
}


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamp is not a string")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp lacks a timezone")
    return parsed.astimezone(UTC)


def _number(value: Any, maximum: float | None = None) -> bool:
    return (type(value) in (int, float) and math.isfinite(value) and value >= 0
            and (maximum is None or value <= maximum))


def _require_number(value: Any, maximum: float | None = None) -> None:
    if not _number(value, maximum):
        raise ValueError("container measurement is missing or outside its bounds")


def _validate_reading(reading: dict[str, Any]) -> None:
    container_id = reading.get("container_id")
    if not isinstance(container_id, str) or not _CONTAINER_ID.fullmatch(container_id):
        raise ValueError("container ID is invalid")
    _require_number(reading.get("cpu_cores"))
    limit = reading.get("memory_limit_bytes")
    _require_number(limit)
    _require_number(reading.get("memory_used_bytes"), limit)
    for name in _STATS_FIELDS:
        _require_number(reading.get(name))
    _require_number(reading.get("process_count"))


def _deployment(manifest: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    deployment = manifest.get("deployment")
    if not isinstance(deployment, dict):
        raise ValueError("schema-2 manifest lacks the coordinator deployment declaration")
    label = deployment.get("coordinator_node_label")
    attribution = deployment.get("host_resource_attribution")
    services = deployment.get("coordinator_services")
    if (not isinstance(label, str) or not _LABEL.fullmatch(label)
            or attribution != HOST_RESOURCE_ATTRIBUTION
            or not isinstance(services, list)
            or any(not isinstance(name, str) or not _CONTAINER.fullmatch(name)
                   for name in services)
            or sorted(services) != sorted(SERVICES)):
        raise ValueError("coordinator deployment declaration is not the approved nine-service layout")
    return label, attribution, tuple(services)


@dataclass(frozen=True)
class _Entry:
    sample: dict[str, Any]
    captured_at: datetime
    training_active: bool


def _parse_samples(
    raw: bytes, experiment_id: str, node_label: str, roles: tuple[str, ...],
) -> tuple[list[_Entry], int, int]:
    entries: list[_Entry] = []
    parse_errors = 0
    identity_errors = 0
    for line in raw.splitlines():
        try:
            sample = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            parse_errors += 1
            continue
        if not isinstance(sample, dict):
            parse_errors += 1
            continue
        try:
            captured_at = _timestamp(sample.get("captured_at_utc"))
            training_active = sample.get("training_active")
            binding = sample.get("binding")
            readings = sample.get("roles")
            serverapp = sample.get("serverapp")
            candidates = sample.get("active_serverapps")
            errors = sample.get("sample_errors")
            diagnostics = sample.get("diagnostics")
            if (sample.get("schema_version") != _SCHEMA_VERSION
                    or sample.get("experiment_id") != experiment_id
                    or sample.get("coordinator_node_label") != node_label
                    or not isinstance(sample.get("sequence"), int)
                    or sample["sequence"] < 0
                    or not isinstance(training_active, bool)
                    or not isinstance(binding, dict)
                    or set(binding) != {"training_run_id", "flower_run_id", "serverapp_container"}
                    or any(value is not None and not isinstance(value, str)
                           for value in binding.values())
                    or not isinstance(readings, dict)
                    or not isinstance(candidates, list)
                    or len(candidates) > 2
                    or any(not isinstance(name, str) or not _CONTAINER.fullmatch(name)
                           for name in candidates)
                    or not isinstance(errors, list)
                    or len(errors) > 32
                    or any(not isinstance(error, str) or not error or len(error) > 200
                           for error in errors)
                    or not isinstance(diagnostics, list)
                    or len(diagnostics) > 4
                    or any(not isinstance(entry, dict) for entry in diagnostics)
                    or sample.get("container_stats_status") not in {"present", "read_error"}
                    or not _number(sample.get("capture_duration_seconds"))):
                raise ValueError("coordinator sample identity is invalid")
            for name, reading in readings.items():
                if name not in roles or not isinstance(reading, dict):
                    raise ValueError("coordinator role reading is invalid")
                _validate_reading(reading)
            if serverapp is not None:
                if not isinstance(serverapp, dict):
                    raise ValueError("coordinator ServerApp reading is invalid")
                _validate_reading(serverapp)
        except ValueError:
            identity_errors += 1
            continue
        entries.append(_Entry(sample=sample, captured_at=captured_at,
                              training_active=training_active))
    return entries, parse_errors, identity_errors


def _read_entries(
    path: Path, experiment_id: str, node_label: str, roles: tuple[str, ...],
) -> tuple[bytes, list[_Entry], int, int]:
    raw = path.read_bytes()
    entries, parse_errors, identity_errors = _parse_samples(raw, experiment_id, node_label, roles)
    return raw, entries, parse_errors, identity_errors


def _summarize(
    entries: list[_Entry],
    *,
    roles: tuple[str, ...],
    binding: dict[str, Any] | None,
    started_at: datetime | None,
    ended_at: datetime | None,
) -> dict[str, Any]:
    timestamps = [entry.captured_at for entry in entries]
    intervals = [(later - earlier).total_seconds()
                 for earlier, later in zip(timestamps, timestamps[1:])]
    window = [entry for entry in entries if entry.training_active]
    serverapp_name = binding.get("serverapp_container") if binding else None
    role_summary: dict[str, Any] = {}
    for role in roles:
        readings = [entry.sample["roles"].get(role) for entry in entries]
        present = [reading for reading in readings if isinstance(reading, dict)]
        role_summary[role] = {
            "samples_present": len(present),
            "training_window_samples_present": sum(
                1 for entry in window
                if isinstance(entry.sample["roles"].get(role), dict)),
            "container_ids": sorted({reading["container_id"] for reading in present}),
        }
    serverapp_readings = [entry.sample.get("serverapp") for entry in entries]
    serverapp_present = [reading for reading in serverapp_readings
                         if isinstance(reading, dict)]
    clean_window = 0
    window_error_samples = 0
    window_discovery_mismatch = 0
    for entry in window:
        errors = entry.sample["sample_errors"]
        candidates = entry.sample["active_serverapps"]
        if errors:
            window_error_samples += 1
        if candidates != [serverapp_name]:
            window_discovery_mismatch += 1
        if (entry.sample["container_stats_status"] == "present" and not errors
                and all(isinstance(entry.sample["roles"].get(role), dict) for role in roles)
                and isinstance(entry.sample.get("serverapp"), dict)
                and candidates == [serverapp_name]):
            clean_window += 1
    error_counts: dict[str, int] = {}
    for entry in entries:
        for error in entry.sample["sample_errors"]:
            error_counts[error] = error_counts.get(error, 0) + 1
    first = entries[0] if entries else None
    after_start = ([entry.captured_at for entry in entries if entry.captured_at >= started_at]
                   if started_at else [])
    before_end = ([entry.captured_at for entry in entries if entry.captured_at <= ended_at]
                  if ended_at else [])
    return {
        "sample_count": len(entries),
        "sequence_contiguous": ([entry.sample["sequence"] for entry in entries]
                                == list(range(len(entries)))),
        "timestamps_increasing": all(a < b for a, b in zip(timestamps, timestamps[1:])),
        "first_sample_at_utc": timestamps[0].isoformat() if timestamps else None,
        "last_sample_at_utc": timestamps[-1].isoformat() if timestamps else None,
        "maximum_sample_gap_seconds": max(intervals, default=None),
        "gap_count_over_15_seconds": sum(gap > _MAX_GAP_SECONDS for gap in intervals),
        "training_start_sample_gap_seconds": (
            (min(after_start) - started_at).total_seconds() if after_start else None),
        "training_end_sample_gap_seconds": (
            (ended_at - max(before_end)).total_seconds() if before_end else None),
        "training_window_sample_count": len(window),
        "training_window_clean_sample_count": clean_window,
        "training_window_error_sample_count": window_error_samples,
        "training_window_discovery_mismatch_count": window_discovery_mismatch,
        "container_identity_change_count": sum(
            1 for entry in entries
            if any(error.startswith("container_identity_changed:")
                   for error in entry.sample["sample_errors"])),
        "sample_error_counts": dict(sorted(error_counts.items())),
        "roles": role_summary,
        "serverapp": {
            "container_name": serverapp_name,
            "samples_present": len(serverapp_present),
            "training_window_samples_present": sum(
                1 for entry in window if isinstance(entry.sample.get("serverapp"), dict)),
            "container_ids": sorted({reading["container_id"]
                                     for reading in serverapp_present}),
        },
        "serverapp_discovery": {
            "pre_deployment_absent": bool(
                first is not None
                and first.sample["training_active"] is False
                and not first.sample["active_serverapps"]
                and first.sample.get("serverapp") is None
                and first.sample["binding"]["serverapp_container"] is None),
            "multiple_active_detected": any(
                len(entry.sample["active_serverapps"]) > 1 for entry in entries),
            "discovery_error_sample_count": sum(
                1 for entry in entries
                if "serverapp_discovery_unavailable" in entry.sample["sample_errors"]),
            "training_window_discovery_error_sample_count": sum(
                1 for entry in window
                if "serverapp_discovery_unavailable" in entry.sample["sample_errors"]),
            "unbound_candidate_sample_count": sum(
                1 for entry in entries
                if entry.sample["binding"]["serverapp_container"] is None
                and entry.sample["active_serverapps"]),
        },
    }


class CoordinatorTelemetry:
    """Own sealed coordinator-container samples for one declared deployment run."""

    def __init__(self, run_dir: Path, experiment_id: str, node_label: str,
                 roles: tuple[str, ...]) -> None:
        self.run_dir = run_dir
        self.experiment_id = experiment_id
        self.node_label = node_label
        self.roles = roles
        self.stream_key = f"coordinator_containers:{node_label}"
        self.samples_path = run_dir / SAMPLES_FILENAME_TEMPLATE.format(label=node_label)
        self.coverage_path = run_dir / COVERAGE_FILENAME
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._data_fd: int | None = None
        self._latest: dict[str, Any] | None = None
        self._sample_count = 0
        self._full_ids: dict[str, str] = {}
        self._stream_errors: dict[str, dict[str, Any]] = {}
        self._binding: dict[str, Any] | None = None
        self._started_at: datetime | None = None
        self._ended_at: datetime | None = None
        self._cap_reached = False
        self._fatal: str | None = None
        self._started = False
        self._stopped = False

    @classmethod
    def for_run(cls, run_dir: Path) -> "CoordinatorTelemetry | None":
        """Return a collector for a schema-2 declared deployment, else ``None``."""
        manifest_path = run_dir / "manifest.json"
        if not manifest_path.is_file():
            raise ValueError("run manifest is missing")
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("run manifest is not an object")
        schema_version = payload.get("schema_version", 1)
        if schema_version == 1:
            return None
        if schema_version != 2:
            raise ValueError("run manifest schema version is unsupported")
        node_label, _attribution, services = _deployment(payload)
        experiment_id = run_dir.name.lower()
        if not _EXPERIMENT_ID.fullmatch(experiment_id):
            raise ValueError("coordinator experiment ID is invalid")
        return cls(run_dir, experiment_id, node_label, services)

    def start(self) -> None:
        """Open the samples artifact and prove the pre-deployment state."""
        if self._stopped or self._started:
            raise RuntimeError("coordinator collection was already started")
        self.run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.run_dir, 0o700)
        self._data_fd = os.open(
            self.samples_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.chmod(self.samples_path, 0o600)
        try:
            self._collect_once()
            sample = self._latest
            if (sample is None or sample["container_stats_status"] != "present"
                    or set(sample["roles"]) != set(self.roles)
                    or sample["serverapp"] is not None
                    or sample["active_serverapps"]
                    or sample["sample_errors"]):
                raise ValueError("coordinator deployment is not ready before launch")
            thread = threading.Thread(target=self._run, name="coordinator-resources",
                                      daemon=True)
            self._thread = thread
            thread.start()
            self._started = True
        except Exception as error:
            self._record_failures([f"coordinator_start_failed:{type(error).__name__}"])
            self._close_data_fd()
            self._write_coverage(cooperative=False, terminal_reason="start_failed")
            self._stopped = True
            raise

    def bind_run(self, record: dict[str, Any]) -> None:
        """Bind the launched training, Flower run, and ServerApp container."""
        if self._stopped or not self._started:
            raise RuntimeError("coordinator collection is not running")
        training_run_id = record.get("training_run_id")
        flower_run_id = record.get("flower_run_id")
        container = record.get("serverapp_container")
        if (record.get("stage") != "started"
                or not isinstance(training_run_id, str)
                or not _UUID.fullmatch(training_run_id)
                or not isinstance(flower_run_id, str)
                or not _DECIMAL.fullmatch(flower_run_id)
                or not isinstance(container, str)
                or not _SERVERAPP.fullmatch(container)
                or container != f"serverapp-{training_run_id[:8]}"):
            raise ValueError("run artifact does not bind a deployed ServerApp")
        container_id, running, type_label, run_label = self._inspect_serverapp(container)
        if (running is not True or type_label != "serverapp"
                or run_label != training_run_id):
            raise ValueError("deployed ServerApp container identity does not match the run")
        candidates, diagnostics = self._discover_serverapps()
        if diagnostics:
            raise RuntimeError("ServerApp discovery failed while binding the run")
        if candidates != [container]:
            raise ValueError("active ServerApp discovery does not match the deployed container")
        with self._lock:
            self._binding = {
                "training_run_id": training_run_id,
                "flower_run_id": flower_run_id,
                "serverapp_container": container,
                "serverapp_container_id_full": container_id,
            }

    def mark_training_started(self, started_at: str) -> None:
        if self._stopped or not self._started:
            raise RuntimeError("coordinator collection is not running")
        with self._lock:
            self._started_at = _timestamp(started_at)

    def mark_training_ended(self) -> None:
        with self._lock:
            if self._started_at is not None and self._ended_at is None:
                self._ended_at = datetime.now(UTC)

    def check(self) -> list[str]:
        """Return the current coordinator stream failures; never retries a read."""
        if self._stopped:
            return []
        key = self.stream_key
        failures: list[str] = []
        with self._lock:
            latest = self._latest
            fatal = self._fatal
        if fatal is not None:
            failures.append(f"{key}:sampler_stopped:{fatal}")
        if latest is None:
            failures.append(f"{key}:no_samples")
        else:
            captured_at = datetime.fromisoformat(latest["captured_at_utc"])
            if (datetime.now(UTC) - captured_at).total_seconds() > _STALE_SECONDS:
                failures.append(f"{key}:sample_stale")
            if latest["training_active"]:
                for error in latest["sample_errors"]:
                    failures.append(f"{key}:sample_error:{error}")
                for role in self.roles:
                    if role not in latest["roles"]:
                        failures.append(f"{key}:role_missing:{role}")
                serverapp_name = latest["binding"]["serverapp_container"]
                if not serverapp_name:
                    failures.append(f"{key}:run_not_bound")
                elif not isinstance(latest.get("serverapp"), dict):
                    failures.append(f"{key}:serverapp_missing")
                candidates = latest["active_serverapps"]
                if len(candidates) > 1:
                    failures.append(f"{key}:multiple_active_serverapps")
                elif serverapp_name and candidates != [serverapp_name]:
                    failures.append(f"{key}:serverapp_discovery_mismatch")
        if failures:
            self._record_failures(failures)
        return failures

    def stop(self) -> None:
        """Stop the sampler, seal the samples artifact, and write coverage."""
        if self._stopped:
            return
        self._stopped = True
        if not self._started:
            return
        errors: list[str] = []
        thread = self._thread
        if thread is not None:
            self._stop_event.set()
            thread.join(timeout=30)
            if thread.is_alive():
                self._record_failures(["sampler_thread_unresponsive"])
                self._write_coverage(cooperative=False, terminal_reason="thread_unresponsive")
                raise RuntimeError(
                    "coordinator sampler did not stop cooperatively; samples retained unsealed")
        if self._fatal is not None:
            errors.append(f"sampler_thread_failed:{self._fatal}")
        elif not self._cap_reached:
            try:
                self._collect_once()
            except Exception as error:
                errors.append(f"final_sample_failed:{type(error).__name__}")
        if errors:
            self._record_failures(errors)
        self._close_data_fd()
        if self._fatal is not None:
            terminal_reason = "sampler_failed"
        elif self._cap_reached:
            terminal_reason = "sample_cap_reached"
        else:
            terminal_reason = "stop_requested"
        self._write_coverage(cooperative=True, terminal_reason=terminal_reason)

    def _run(self) -> None:
        next_at = time.monotonic() + _INTERVAL_SECONDS
        try:
            while not self._stop_event.wait(max(0.0, next_at - time.monotonic())):
                with self._lock:
                    if self._sample_count >= _MAX_SAMPLES:
                        self._cap_reached = True
                        return
                try:
                    self._collect_once()
                except Exception as error:
                    message = f"{type(error).__name__}: {error}"
                    with self._lock:
                        self._fatal = message[:200]
                    return
                next_at += _INTERVAL_SECONDS
        except Exception as error:
            message = f"{type(error).__name__}: {error}"
            with self._lock:
                self._fatal = message[:200]

    @staticmethod
    def _docker_run(arguments: list[str]) -> tuple[
            subprocess.CompletedProcess | None, list[dict[str, Any]]]:
        try:
            result = run_bounded(
                arguments, timeout=_DOCKER_TIMEOUT_SECONDS,
                max_stdout_bytes=_MAX_LINE_BYTES, max_stderr_bytes=4096)
            return subprocess.CompletedProcess(
                result.args, result.returncode, result.stdout.decode("utf-8", errors="replace"),
                result.stderr.decode("utf-8", errors="replace")), []
        except OutputLimitExceeded as error:
            return None, [{"reason": "subprocess_output_limit",
                           "stream": error.stream, "limit_bytes": error.limit}]
        except subprocess.TimeoutExpired:
            return None, [{"reason": "subprocess_timeout",
                           "timeout_seconds": _DOCKER_TIMEOUT_SECONDS}]
        except OSError as error:
            return None, [{"reason": "subprocess_os_error",
                           "error_type": type(error).__name__}]

    def _discover_serverapps(self) -> tuple[list[str], list[dict[str, Any]]]:
        result, diagnostics = self._docker_run([
            "docker", "ps", "--filter", "label=mentishub.type=serverapp",
            "--filter", "status=running", "--last", "2", "--format", "{{.Names}}",
        ])
        if result is None:
            return [], diagnostics
        if result.returncode:
            return [], [_docker_failure_context(result, "docker_exit_nonzero",
                                                {"serverapp": "serverapp"})]
        names = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        candidates = [
            name if _CONTAINER.fullmatch(name) else "unexpected_container_name"
            for name in names[:2]
        ]
        return candidates, []

    def _container_states(self, names: list[str]) -> tuple[
            dict[str, dict[str, Any]], list[dict[str, Any]]]:
        result, diagnostics = self._docker_run([
            "docker", "inspect", "--format",
            "{{.Id}}\t{{.Name}}\t{{.State.Running}}", *names,
        ])
        if result is None:
            return {}, diagnostics
        if result.returncode:
            diagnostic = _docker_failure_context(
                result, "docker_exit_nonzero", {name: name for name in names})
            resolved = {line.split("\t")[1].lstrip("/") for line in result.stdout.splitlines()
                        if line.count("\t") == 2}
            diagnostic["resolved_count"] = sum(name in names for name in resolved)
            diagnostic["expected_count"] = len(names)
            return {}, [diagnostic]
        states: dict[str, dict[str, Any]] = {}
        for line in result.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) != 3:
                return {}, [{"reason": "invalid_inspect_fields"}]
            container_id, raw_name, running = fields
            name = raw_name.lstrip("/")
            if (not _FULL_CONTAINER_ID.fullmatch(container_id) or name not in names
                    or running not in {"true", "false"}):
                return {}, [{"reason": "invalid_inspect_fields"}]
            states[name] = {"id": container_id, "running": running == "true"}
        if set(states) != set(names):
            return {}, [{"reason": "inspect_incomplete",
                         "resolved_count": len(states), "expected_count": len(names)}]
        return states, []

    def _docker_stats(self, names: list[str]) -> dict[str, Any]:
        result, diagnostics = self._docker_run([
            "docker", "stats", "--no-stream", "--format", "{{json .}}", *names,
        ])
        if result is None:
            return {"status": "read_error", "readings": {}, "diagnostics": diagnostics}
        if result.returncode:
            return {"status": "read_error", "readings": {},
                    "diagnostics": [_docker_failure_context(
                        result, "docker_exit_nonzero", {name: name for name in names})]}
        readings: dict[str, dict[str, Any]] = {}
        try:
            for line in result.stdout.splitlines():
                record = json.loads(line)
                if not isinstance(record, dict):
                    raise ValueError("docker stats emitted a non-object")
                name = record.get("Name")
                if name not in names:
                    raise ValueError("docker stats returned an undeclared container")
                memory_used, memory_limit = _pair_bytes(record["MemUsage"])
                network_receive, network_transmit = _pair_bytes(record["NetIO"])
                block_read, block_write = _pair_bytes(record["BlockIO"])
                reading = {
                    "container_id": record.get("ID"),
                    "cpu_cores": float(str(record["CPUPerc"]).rstrip("%")) / 100.0,
                    "memory_used_bytes": memory_used,
                    "memory_limit_bytes": memory_limit,
                    "network_receive_bytes_total": network_receive,
                    "network_transmit_bytes_total": network_transmit,
                    "block_read_bytes_total": block_read,
                    "block_write_bytes_total": block_write,
                    "process_count": int(str(record["PIDs"])),
                }
                _validate_reading(reading)
                readings[name] = reading
            if set(readings) != set(names):
                raise ValueError("docker stats did not return every selected container")
        except (KeyError, TypeError, ValueError):
            return {"status": "read_error", "readings": {},
                    "diagnostics": [_docker_failure_context(
                        result, "invalid_stat_fields", {name: name for name in names})]}
        return {"status": "present", "readings": readings, "diagnostics": []}

    def _inspect_serverapp(self, container: str) -> tuple[str, bool, str, str]:
        result, diagnostics = self._docker_run([
            "docker", "inspect", "--format",
            "{{.Id}}\t{{.State.Running}}\t{{index .Config.Labels \"mentishub.type\"}}"
            "\t{{index .Config.Labels \"mentishub.training-run-id\"}}", container,
        ])
        if result is None:
            raise RuntimeError("ServerApp inspection failed")
        if result.returncode:
            raise ValueError("ServerApp container is missing or unlabeled")
        fields = result.stdout.strip().split("\t")
        if len(fields) != 4:
            raise ValueError("ServerApp inspection returned unexpected fields")
        container_id, running, type_label, run_label = fields
        if not _FULL_CONTAINER_ID.fullmatch(container_id) or running not in {"true", "false"}:
            raise ValueError("ServerApp container ID is invalid")
        return container_id, running == "true", type_label, run_label

    def _collect_once(self) -> None:
        captured_at = datetime.now(UTC)
        started = time.monotonic()
        with self._lock:
            binding = dict(self._binding) if self._binding is not None else None
            training_active = self._started_at is not None and self._ended_at is None
        serverapp_name = binding["serverapp_container"] if binding else None
        names = list(self.roles)
        if serverapp_name is not None:
            names.append(serverapp_name)
        sample_errors: list[str] = []
        diagnostics: list[dict[str, Any]] = []
        candidates, discovery_diagnostics = self._discover_serverapps()
        diagnostics.extend(discovery_diagnostics)
        if discovery_diagnostics:
            sample_errors.append("serverapp_discovery_unavailable")
        if len(candidates) > 1:
            sample_errors.append("multiple_active_serverapps")
        states, state_diagnostics = self._container_states(names)
        diagnostics.extend(state_diagnostics)
        stats = self._docker_stats(names)
        diagnostics.extend(stats["diagnostics"])
        readings: dict[str, dict[str, Any]] = {}
        complete = False
        if state_diagnostics:
            sample_errors.append("container_state_unavailable")
        elif stats["status"] != "present":
            sample_errors.append("container_stats_unavailable")
        else:
            complete = True
            for name, reading in stats["readings"].items():
                if states[name]["running"] is not True or reading["process_count"] == 0:
                    sample_errors.append(f"container_not_running:{name}")
                    complete = False
                    continue
                known = self._full_ids.get(name)
                if known is None:
                    self._full_ids[name] = states[name]["id"]
                elif known != states[name]["id"] or not states[name]["id"].startswith(
                        reading["container_id"]):
                    sample_errors.append(f"container_identity_changed:{name}")
                    complete = False
                    continue
                readings[name] = reading
        sample = {
            "schema_version": _SCHEMA_VERSION,
            "experiment_id": self.experiment_id,
            "coordinator_node_label": self.node_label,
            "host_resource_attribution": HOST_RESOURCE_ATTRIBUTION,
            "captured_at_utc": captured_at.isoformat(),
            "capture_duration_seconds": round(time.monotonic() - started, 6),
            "training_active": training_active,
            "binding": {
                key: binding.get(key) if binding else None
                for key in ("training_run_id", "flower_run_id", "serverapp_container")
            },
            "active_serverapps": candidates,
            "container_stats_status": "present" if complete else "read_error",
            "roles": {name: reading for name, reading in readings.items()
                      if name in self.roles},
            "serverapp": readings.get(serverapp_name) if serverapp_name else None,
            "diagnostics": diagnostics,
            "sample_errors": sorted(set(sample_errors)),
        }
        self._write_sample(sample)

    def _write_sample(self, sample: dict[str, Any]) -> None:
        with self._lock:
            if self._data_fd is None:
                raise RuntimeError("coordinator sample file is closed")
            sample = dict(sample)
            sample["sequence"] = self._sample_count
            line = json.dumps(sample, sort_keys=True, separators=(",", ":")).encode("utf-8")
            line += b"\n"
            if len(line) > _MAX_LINE_BYTES:
                raise ValueError("coordinator sample exceeds the size limit")
            remaining = memoryview(line)
            while remaining:
                written = os.write(self._data_fd, remaining)
                if written <= 0:
                    raise OSError("coordinator sample write made no progress")
                remaining = remaining[written:]
            self._sample_count += 1
            self._latest = sample

    def _close_data_fd(self) -> None:
        with self._lock:
            if self._data_fd is not None:
                os.close(self._data_fd)
                self._data_fd = None

    def _record_failures(self, failures: list[str]) -> None:
        at = datetime.now(UTC).isoformat()
        with self._lock:
            for failure in failures:
                entry = self._stream_errors.get(failure)
                if entry is None:
                    self._stream_errors[failure] = {
                        "failure": failure, "count": 1,
                        "first_at_utc": at, "last_at_utc": at,
                    }
                else:
                    entry["count"] += 1
                    entry["last_at_utc"] = at

    def _stream_error_list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(entry) for _, entry in sorted(self._stream_errors.items())]

    def _container_identity(self) -> dict[str, Any]:
        with self._lock:
            return {
                "roles": {role: self._full_ids.get(role) for role in self.roles},
                "serverapp": (self._binding or {}).get("serverapp_container_id_full"),
            }

    def _write_coverage(self, *, cooperative: bool, terminal_reason: str) -> None:
        if self.coverage_path.exists():
            return
        seal: dict[str, Any] = {
            "cooperative": cooperative,
            "terminal_reason": terminal_reason,
            "sealed_at_utc": datetime.now(UTC).isoformat(),
            "sha256": None,
            "length_bytes": None,
            "sample_count": None,
            "parse_error_count": None,
            "identity_error_count": None,
        }
        aggregate: dict[str, Any] | None = None
        thread = self._thread
        quiescent = thread is None or not thread.is_alive()
        if self.samples_path.is_file() and quiescent:
            raw, entries, parse_errors, identity_errors = _read_entries(
                self.samples_path, self.experiment_id, self.node_label, self.roles)
            seal.update({
                "sha256": hashlib.sha256(raw).hexdigest(),
                "length_bytes": len(raw),
                "sample_count": len(raw.splitlines()),
                "parse_error_count": parse_errors,
                "identity_error_count": identity_errors,
            })
            aggregate = _summarize(entries, roles=self.roles, binding=self._binding,
                                   started_at=self._started_at, ended_at=self._ended_at)
        payload = {
            "schema_version": _SCHEMA_VERSION,
            "collection_mode": "local_docker_stats",
            "stream_key": self.stream_key,
            "experiment_id": self.experiment_id,
            "coordinator_node_label": self.node_label,
            "host_resource_attribution": HOST_RESOURCE_ATTRIBUTION,
            "declared_services": list(self.roles),
            "sampling_interval_seconds": _INTERVAL_SECONDS,
            "stats_timeout_seconds": _DOCKER_TIMEOUT_SECONDS,
            "max_samples": _MAX_SAMPLES,
            "samples_file": self.samples_path.name,
            "training_started_at_utc": (self._started_at.isoformat()
                                        if self._started_at else None),
            "training_ended_at_utc": (self._ended_at.isoformat()
                                      if self._ended_at else None),
            "binding": self._binding,
            "container_identity": self._container_identity(),
            "shared_host_semantics": dict(_SHARED_HOST_SEMANTICS),
            "seal": seal,
            "aggregate": aggregate,
            "stream_errors": self._stream_error_list(),
        }
        descriptor = os.open(
            self.coverage_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(payload, file, indent=2, sort_keys=True)
            file.write("\n")
        os.chmod(self.coverage_path, 0o600)


def require_coordinator_evidence(
    run_dir: Path, manifest: dict[str, Any], record: dict[str, Any],
) -> dict[str, Any]:
    """Raise ``ValueError`` unless sealed supplemental evidence covers this run."""
    if manifest.get("schema_version") != 2:
        raise ValueError("coordinator evidence requires a schema-2 deployment manifest")
    label, attribution, services = _deployment(manifest)

    def invalid(reason: str) -> None:
        raise ValueError(f"supplemental coordinator evidence invalid: {reason}")

    coverage_path = run_dir / COVERAGE_FILENAME
    if not coverage_path.is_file():
        raise ValueError("supplemental coordinator evidence is missing")
    try:
        coverage = json.loads(coverage_path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ValueError("supplemental coordinator evidence is malformed") from error
    if not isinstance(coverage, dict):
        raise ValueError("supplemental coordinator evidence is malformed")
    if (coverage.get("schema_version") != _SCHEMA_VERSION
            or coverage.get("collection_mode") != "local_docker_stats"
            or coverage.get("stream_key") != f"coordinator_containers:{label}"
            or coverage.get("experiment_id") != run_dir.name.lower()
            or coverage.get("coordinator_node_label") != label
            or coverage.get("host_resource_attribution") != attribution
            or coverage.get("declared_services") != list(services)
            or coverage.get("sampling_interval_seconds") != _INTERVAL_SECONDS
            or coverage.get("stats_timeout_seconds") != _DOCKER_TIMEOUT_SECONDS
            or coverage.get("max_samples") != _MAX_SAMPLES):
        invalid("identity or declaration mismatch")
    if coverage.get("shared_host_semantics") != _SHARED_HOST_SEMANTICS:
        invalid("shared-host semantics mismatch")
    samples_file = SAMPLES_FILENAME_TEMPLATE.format(label=label)
    if coverage.get("samples_file") != samples_file:
        invalid("samples file name mismatch")
    samples_path = run_dir / samples_file
    if not samples_path.is_file():
        invalid("samples artifact is missing")
    raw, entries, parse_errors, identity_errors = _read_entries(
        samples_path, coverage["experiment_id"], label, services)
    seal = coverage.get("seal")
    if not isinstance(seal, dict) or seal.get("cooperative") is not True:
        invalid("seal is not cooperative")
    if seal.get("terminal_reason") not in {"stop_requested", "sample_cap_reached"}:
        invalid("seal terminal reason")
    if seal.get("sha256") != hashlib.sha256(raw).hexdigest():
        invalid("seal hash mismatch")
    if seal.get("length_bytes") != len(raw):
        invalid("seal length mismatch")
    if seal.get("sample_count") != len(raw.splitlines()):
        invalid("sample count mismatch")
    if (seal.get("parse_error_count") != parse_errors
            or seal.get("identity_error_count") != identity_errors):
        invalid("parse error recount mismatch")
    try:
        started_at = _timestamp(coverage.get("training_started_at_utc"))
        ended_at = _timestamp(coverage.get("training_ended_at_utc"))
        sealed_at = _timestamp(seal.get("sealed_at_utc"))
        recorded_start = _timestamp(record.get("started_at"))
    except ValueError:
        invalid("training window timestamps are malformed")
    binding = coverage.get("binding")
    if not isinstance(binding, dict):
        invalid("binding is missing")
    training_run_id = record.get("training_run_id")
    flower_run_id = record.get("flower_run_id")
    container = record.get("serverapp_container")
    if (record.get("stage") != "started"
            or not isinstance(training_run_id, str) or not _UUID.fullmatch(training_run_id)
            or not isinstance(flower_run_id, str) or not _DECIMAL.fullmatch(flower_run_id)
            or not isinstance(container, str) or not _SERVERAPP.fullmatch(container)
            or container != f"serverapp-{training_run_id[:8]}"):
        invalid("run artifact does not bind a deployed ServerApp")
    if (binding.get("training_run_id") != training_run_id
            or binding.get("flower_run_id") != flower_run_id
            or binding.get("serverapp_container") != container):
        invalid("binding does not match the run artifact")
    if started_at != recorded_start:
        invalid("training start does not match the run artifact")
    if ended_at < started_at or sealed_at < ended_at:
        invalid("training window ordering")
    try:
        aggregate = _summarize(entries, roles=services, binding=binding,
                               started_at=started_at, ended_at=ended_at)
    except ValueError as error:
        raise ValueError(
            f"supplemental coordinator evidence invalid: aggregate recount failed ({error})"
        ) from error
    if coverage.get("aggregate") != aggregate:
        invalid("aggregate recount mismatch")
    if aggregate["container_identity_change_count"]:
        invalid("container identity changed during collection")
    identity = coverage.get("container_identity")
    if not isinstance(identity, dict) or not isinstance(identity.get("roles"), dict):
        invalid("container identity block is missing")
    if set(identity["roles"]) != set(services):
        invalid("container identity roles mismatch")
    for role in services:
        full_id = identity["roles"].get(role)
        if not isinstance(full_id, str) or not _FULL_CONTAINER_ID.fullmatch(full_id):
            invalid(f"container identity for {role} is missing")
        observed = aggregate["roles"][role]["container_ids"]
        if not observed or any(not full_id.startswith(short) for short in observed):
            invalid(f"container identity does not match samples for {role}")
    if (not isinstance(identity.get("serverapp"), str)
            or not _FULL_CONTAINER_ID.fullmatch(identity["serverapp"])
            or identity["serverapp"] != binding.get("serverapp_container_id_full")):
        invalid("ServerApp container identity is missing")
    serverapp_observed = aggregate["serverapp"]["container_ids"]
    if (not serverapp_observed
            or any(not identity["serverapp"].startswith(short)
                   for short in serverapp_observed)):
        invalid("ServerApp identity does not match samples")
    if aggregate["sample_count"] < 2:
        invalid("too few samples")
    if (not aggregate["sequence_contiguous"] or not aggregate["timestamps_increasing"]
            or parse_errors or identity_errors):
        invalid("samples are discontinuous or malformed")
    if (aggregate["gap_count_over_15_seconds"]
            or (aggregate["maximum_sample_gap_seconds"] or 0) > _MAX_GAP_SECONDS):
        invalid("sampling gap")
    if (aggregate["training_start_sample_gap_seconds"] is None
            or aggregate["training_start_sample_gap_seconds"] > _MAX_GAP_SECONDS
            or aggregate["training_end_sample_gap_seconds"] is None
            or aggregate["training_end_sample_gap_seconds"] > _MAX_GAP_SECONDS):
        invalid("training window boundary gap")
    if aggregate["training_window_sample_count"] < 2:
        invalid("training window lacks samples")
    if (aggregate["training_window_clean_sample_count"]
            != aggregate["training_window_sample_count"]):
        invalid("training window samples are incomplete")
    if aggregate["training_window_error_sample_count"]:
        invalid("training window records sampling errors")
    if aggregate["training_window_discovery_mismatch_count"]:
        invalid("training window ServerApp discovery mismatch")
    for role in services:
        if (aggregate["roles"][role]["training_window_samples_present"]
                != aggregate["training_window_sample_count"]):
            invalid(f"role {role} is missing from training window samples")
    if (aggregate["serverapp"]["training_window_samples_present"]
            != aggregate["training_window_sample_count"]):
        invalid("ServerApp is missing from training window samples")
    discovery = aggregate["serverapp_discovery"]
    if not discovery["pre_deployment_absent"]:
        invalid("ServerApp absence before deployment is not evidenced")
    if discovery["multiple_active_detected"]:
        invalid("more than one active ServerApp was observed")
    if discovery["training_window_discovery_error_sample_count"]:
        invalid("ServerApp discovery failed during training")
    if coverage.get("stream_errors"):
        invalid("collection recorded stream errors")
    return {
        "stream_key": coverage["stream_key"],
        "sample_count": aggregate["sample_count"],
        "training_window_sample_count": aggregate["training_window_sample_count"],
        "roles": sorted(services),
        "serverapp_container": binding["serverapp_container"],
        "seal_sha256": seal["sha256"],
    }
