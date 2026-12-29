"""Recover per-run local resource samples through bounded SSH requests."""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import json
import math
import os
import re
import selectors
import shlex
import subprocess
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from experiments.orchestrate import Node, _validate_ssh_files, load_inventory
from experiments.coordinator_resources import _deployment

_EXPERIMENT_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,127}$")
_INTERVAL_SECONDS = 5.0
_STALE_SECONDS = 20.0
_PAGE_BYTES = 262144
_MAX_BYTES = 1200 * 65536


class _TransportUnavailable(RuntimeError):
    pass


class ResourceTelemetry:
    """Own local collectors, verified exports, and exact per-run cleanup."""

    def __init__(self, inventory: Path, evidence_dir: Path, run_dir: Path,
                 experiment_id: str) -> None:
        if not _EXPERIMENT_ID.fullmatch(experiment_id):
            raise ValueError("resource telemetry experiment ID is invalid")
        self.ssh, self.nodes = load_inventory(inventory)
        _validate_ssh_files(self.ssh)
        if any(node.wsl_distribution is not None
               and not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", node.user)
               for node in self.nodes):
            raise ValueError("Windows SSH user is not a safe local account name")
        self.evidence_dir = evidence_dir
        self.run_dir = run_dir
        self.experiment_id = experiment_id
        self.sampler_py = Path(__file__).with_name("resource_sampler.py")
        self.sampler_ps1 = Path(__file__).with_name("resource_sampler.ps1")
        self._records: dict[str, dict[str, Any]] = {}
        self._remote_directories: dict[str, str] = {}
        self._windows_uploads: dict[str, list[str]] = {}
        self._temporary_id = uuid.uuid4().hex
        self._started_at: datetime | None = None
        self._ended_at: datetime | None = None
        self._stream_failures: dict[str, list[str]] = {}
        self._stopped = False

    def _ssh_command(self, node: Node, remote: list[str], *, native: bool = False) -> list[str]:
        if node.wsl_distribution is not None and not native:
            remote = ["wsl.exe", "-d", node.wsl_distribution, "-u", "root", "--", *remote]
        return [
            "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={self.ssh.known_hosts_file}",
            "-o", "IdentitiesOnly=yes", "-i", str(self.ssh.identity_file),
            "-p", str(node.port), f"{node.user}@{node.host}", shlex.join(remote),
        ]

    def _scp(self, node: Node, source: Path, destination: str) -> None:
        command = [
            "scp", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={self.ssh.known_hosts_file}",
            "-o", "IdentitiesOnly=yes", "-i", str(self.ssh.identity_file),
            "-P", str(node.port), str(source), f"{node.user}@{node.host}:{destination}",
        ]
        self._run(command, node.label)

    @staticmethod
    def _run(command: list[str], label: str) -> str:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 15
        payload = bytearray()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise _TransportUnavailable(f"resource control timed out for {label}")
                    for key, _ in selector.select(remaining):
                        block = os.read(key.fd, 65536)
                        if not block:
                            selector.unregister(key.fileobj)
                            continue
                        if len(payload) + len(block) > 2 * _PAGE_BYTES:
                            raise ValueError("resource control response exceeds size limit")
                        payload.extend(block)
            remaining = deadline - time.monotonic()
            try:
                code = process.wait(timeout=max(0, remaining))
            except subprocess.TimeoutExpired as error:
                raise _TransportUnavailable(f"resource control timed out for {label}") from error
            if code:
                raise _TransportUnavailable(f"resource control unavailable for {label}")
            return payload.decode("utf-8").strip()
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()

    def _evidence(self, node: Node) -> dict[str, Any]:
        data = json.loads((self.evidence_dir / f"{node.label}.json").read_text(encoding="utf-8"))
        if data.get("profile_label") != node.label:
            raise ValueError("resource preflight identity mismatch")
        supernode = data.get("supernode")
        if (not isinstance(supernode, dict) or not isinstance(supernode.get("name"), str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", supernode["name"])):
            raise ValueError("resource SuperNode identity unavailable")
        return data

    def _new_record(self, node: Node, scope: str, remote_script: str,
                    **paths: str) -> dict[str, Any]:
        raw_path = self.run_dir / f"resource-samples-{scope}-{node.label}.jsonl"
        descriptor = os.open(raw_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(descriptor)
        record = {
            "node": node, "scope": scope, "raw_path": raw_path,
            "remote_script": remote_script, "offset": 0, "pending": b"",
            "samples": 0, "latest": None, "incarnation": None,
            "transport_errors": [], "transport_unavailable": False,
            "remote_export_verified": False, **paths,
        }
        self._records[f"{scope}:{node.label}"] = record
        return record

    def _control_command(self, record: dict[str, Any], action: str,
                         *, offset: int = 0) -> list[str]:
        node = record["node"]
        if record["scope"] == "windows_physical":
            remote = [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                record["remote_script"], "-Action", action.capitalize(),
                "-ExperimentId", self.experiment_id, "-NodeLabel", node.label,
            ]
            if record.get("directory"):
                remote.extend(["-RunDirectory", record["directory"]])
            if action == "read":
                remote.extend(["-Offset", str(offset), "-Limit", str(_PAGE_BYTES)])
            # cmd.exe does not interpret POSIX single-quote escaping.
            command = self._ssh_command(node, [], native=True)
            command[-1] = subprocess.list2cmdline(remote)
            return command
        remote = [
            "python3", record["remote_script"], "--action", action,
            "--experiment-id", self.experiment_id, "--node-label", node.label,
            "--resource-scope", record["scope"], "--output", record["remote_output"],
            "--stop-file", record["stop_path"],
        ]
        if action == "start":
            remote.extend(["--supernode", record["supernode"], "--node-agent", record["agent"]])
            if record["scope"] == "wsl_vm":
                remote.append("--no-gpu")
        if action == "read":
            remote.extend(["--offset", str(offset), "--limit", str(_PAGE_BYTES)])
        return self._ssh_command(node, remote)

    def _control(self, record: dict[str, Any], action: str,
                 *, offset: int = 0) -> dict[str, Any]:
        value = json.loads(self._run(self._control_command(record, action, offset=offset),
                                    record["node"].label))
        if not isinstance(value, dict):
            raise ValueError("resource control returned a non-object")
        return value

    def _start_linux_collector(self, node: Node, scope: str, supernode: str) -> None:
        directory = self._run(self._ssh_command(
            node, ["mktemp", "-d", "/tmp/mentishub-resources-XXXXXXXX"]), node.label)
        if not re.fullmatch(r"/tmp/mentishub-resources-[A-Za-z0-9]{8}", directory):
            raise ValueError("remote sampler directory is invalid")
        self._remote_directories[node.label] = directory
        remote_script = f"{directory}/sampler.py"
        if node.wsl_distribution is None:
            self._scp(node, self.sampler_py, remote_script)
        else:
            filename = f"resource_sampler_{self._temporary_id}_{node.label}.py"
            staging = f"/mnt/c/Users/{node.user}/{filename}"
            self._scp(node, self.sampler_py, f"C:/Users/{node.user}/{filename}")
            self._windows_uploads.setdefault(node.label, []).append(staging)
            self._run(self._ssh_command(node, ["install", "-m", "0600", staging, remote_script]),
                      node.label)
        record = self._new_record(node, scope, remote_script,
                                  remote_output=f"{directory}/samples.jsonl",
                                  stop_path=f"{directory}/stop", directory=directory)
        agent = self._evidence(node).get("telemetry", {}).get("node_agent_container_name")
        if not isinstance(agent, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", agent):
            raise ValueError("node-agent identity unavailable")
        record["supernode"], record["agent"] = supernode, agent
        if self._control(record, "start").get("launched") is not True:
            raise RuntimeError("Linux sampler did not acknowledge launch")

    def _start_windows_collector(self, node: Node) -> None:
        filename = f"resource_sampler_{self._temporary_id}_{node.label}.ps1"
        remote_script = f"C:/Users/{node.user}/{filename}"
        self._scp(node, self.sampler_ps1, remote_script)
        self._windows_uploads.setdefault(node.label, []).append(f"/mnt/c/Users/{node.user}/{filename}")
        record = self._new_record(node, "windows_physical", remote_script)
        prepared = self._control(record, "prepare")
        directory = prepared.get("directory")
        if (prepared.get("ready") is not True or prepared.get("resource_scope") != "windows_physical"
                or not isinstance(directory, str)
                or not re.fullmatch(r"[A-Za-z]:\\[A-Za-z0-9._\\ -]{1,240}", directory)
                or directory.split("\\")[-1] != self.experiment_id):
            raise ValueError("Windows sampler prepare response is invalid")
        record["directory"] = directory
        if self._control(record, "start").get("launched") is not True:
            raise RuntimeError("Windows sampler did not acknowledge launch")

    def start(self) -> None:
        self.run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.run_dir, 0o700)
        try:
            for node in self.nodes:
                scope = "wsl_vm" if node.wsl_distribution is not None else "linux_physical"
                self._start_linux_collector(node, scope, self._evidence(node)["supernode"]["name"])
                if node.wsl_distribution is not None:
                    self._start_windows_collector(node)
            self._wait_for_first_samples()
            self._write_collector_registry()
        except Exception:
            self._write_collector_registry()
            self.stop()
            raise

    def _write_collector_registry(self) -> None:
        payload = {
            "experiment_id": self.experiment_id, "collection_mode": "detached_local_file",
            "streams": {key: {name: record.get(name) for name in (
                "scope", "remote_script", "remote_output", "stop_path", "directory", "incarnation")}
                        for key, record in self._records.items()},
            "staged_windows_uploads": self._windows_uploads,
            "remote_directories": self._remote_directories,
        }
        path = self.run_dir / "resource-collectors.json"
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        path.chmod(0o600)

    def _validate_status(self, record: dict[str, Any], status: dict[str, Any]) -> None:
        self._validate_identity(record, status)
        if (status.get("state") not in {"running", "stopped", "error", "exited"}
                or type(status.get("pid")) is not int or status["pid"] <= 0
                or not isinstance(status.get("process_start_identity"), str)
                or not status["process_start_identity"]
                or type(status.get("length_bytes")) is not int
                or not 0 <= status["length_bytes"] <= _MAX_BYTES
                or type(status.get("sample_count")) is not int
                or not 0 <= status["sample_count"] <= 1200):
            raise ValueError("resource lifecycle response is invalid")
        incarnation = [status["pid"], status["process_start_identity"]]
        if record["incarnation"] is None:
            record["incarnation"] = incarnation
        elif record["incarnation"] != incarnation:
            raise ValueError("resource collector process identity changed")

    def _validate_identity(self, record: dict[str, Any], value: dict[str, Any]) -> None:
        if (value.get("schema_version") != 1 or value.get("experiment_id") != self.experiment_id
                or value.get("node_label") != record["node"].label
                or value.get("resource_scope") != record["scope"]):
            raise ValueError("resource sample identity mismatch")

    @staticmethod
    def _validate_measurements(sample: dict[str, Any], scope: str,
                               *, agent_required: bool) -> None:
        def number(value: Any, maximum: float | None = None) -> None:
            if (type(value) not in (int, float) or not math.isfinite(value) or value < 0
                    or (maximum is not None and value > maximum)):
                raise ValueError("resource measurement is missing or outside its bounds")

        if sample.get("sample_errors"):
            raise ValueError("resource sampling reported an error")
        number(sample.get("cpu_usage_ratio", sample.get("cpu_busy_ratio")), 1)
        total = sample.get("memory_total_bytes")
        number(total)
        if total == 0:
            raise ValueError("resource memory capacity is zero")
        number(sample.get("memory_available_bytes"), total)
        number(sample.get("capture_duration_seconds"))
        sampler = sample.get("sampler_process", {})
        number(sampler.get("cpu_seconds_total"))
        number(sampler.get("memory_rss_bytes", sampler.get("peak_memory_rss_bytes")))
        if scope == "windows_physical":
            for name in ("network_receive_bytes_total", "network_transmit_bytes_total",
                         "disk_read_bytes_per_second", "disk_write_bytes_per_second"):
                number(sample.get(name))
            number(sample.get("disk_busy_ratio"), 1)
            idle = sample.get("disk_idle_percent_raw")
            number(idle)
            expected_busy = 1.0 - min(100.0, idle) / 100.0
            if not math.isclose(sample["disk_busy_ratio"], expected_busy, rel_tol=0, abs_tol=1e-12):
                raise ValueError("resource disk occupancy disagrees with its raw idle percentage")
            if type(sample.get("physical_network_adapter_count")) is not int or sample["physical_network_adapter_count"] < 1:
                raise ValueError("physical Windows network measurement is unavailable")
            gpu_status, devices = sample.get("gpu_status"), sample.get("gpu_devices")
        else:
            for name in ("receive_bytes", "transmit_bytes", "receive_packets",
                         "transmit_packets", "errors", "drops"):
                number(sample.get("network", {}).get(name))
            for name in ("read_bytes_total", "write_bytes_total", "io_time_milliseconds_total"):
                number(sample.get("disk", {}).get(name))
            wanted = {"supernode_container", "node_agent_container"} if agent_required else {"supernode_container"}
            containers = sample.get("containers", {})
            if sample.get("container_stats_status") != "present" or not wanted.issubset(containers):
                raise ValueError("configured experiment container measurements are unavailable")
            for name in wanted:
                values = containers[name]
                number(values.get("cpu_cores"))
                limit = values.get("memory_limit_bytes")
                number(limit)
                number(values.get("memory_used_bytes"), limit)
                for field in ("network_receive_bytes_total", "network_transmit_bytes_total",
                              "block_read_bytes_total", "block_write_bytes_total"):
                    number(values.get(field))
            gpu_status, devices = sample.get("gpu", {}).get("status"), sample.get("gpu", {}).get("devices")
        if scope == "wsl_vm":
            if gpu_status != "delegated_to_windows_physical":
                raise ValueError("WSL GPU measurement has the wrong physical scope")
        else:
            if gpu_status != "present" or not isinstance(devices, list) or not devices:
                raise ValueError("physical GPU measurement is unavailable")
            for device in devices:
                number(device.get("index"))
                number(device.get("utilization_ratio"), 1)
                total = device.get("memory_total_bytes")
                number(total)
                number(device.get("memory_used_bytes"), total)

    def _retrieve(self, record: dict[str, Any], *, final_length: int | None = None) -> None:
        for _ in range(1 + _MAX_BYTES // _PAGE_BYTES if final_length is not None else 4):
            offset = record["offset"]
            page = self._control(record, "read", offset=offset)
            length = page.get("length_bytes")
            if (type(page.get("offset")) is not int or page["offset"] != offset
                    or type(length) is not int or not offset <= length <= _MAX_BYTES
                    or not isinstance(page.get("data_base64"), str)
                    or len(page["data_base64"]) > 4 * ((_PAGE_BYTES + 2) // 3)):
                raise ValueError("resource read page is invalid")
            data = base64.b64decode(page["data_base64"], validate=True)
            if (len(data) > _PAGE_BYTES or type(page.get("next_offset")) is not int
                    or page["next_offset"] != offset + len(data)
                    or page["next_offset"] > length
                    or (final_length is not None and length != final_length)):
                raise ValueError("resource read cursor is invalid")
            if not data:
                if final_length is not None and offset != final_length:
                    raise ValueError("resource terminal export is truncated")
                return
            # Preserve original bytes before validating: failed evidence is not discarded.
            with record["raw_path"].open("ab") as output:
                output.write(data)
            record["offset"] += len(data)
            combined = record["pending"] + data
            lines = combined.split(b"\n")
            record["pending"] = lines.pop()
            if len(record["pending"]) > 65536:
                raise ValueError("resource sample record exceeds size limit")
            for line in lines:
                if len(line) > 65536:
                    raise ValueError("resource sample record exceeds size limit")
                sample = json.loads(line)
                if not isinstance(sample, dict):
                    raise ValueError("resource sampler emitted a non-object")
                self._validate_identity(record, sample)
                if type(sample.get("sequence")) is not int or sample["sequence"] != record["samples"]:
                    raise ValueError("resource sample sequence is discontinuous")
                timestamp = datetime.fromisoformat(sample["captured_at_utc"].replace("Z", "+00:00"))
                if timestamp.tzinfo is None:
                    raise ValueError("resource sample timestamp is invalid")
                previous = record["latest"]
                if previous and timestamp <= datetime.fromisoformat(previous["captured_at_utc"].replace("Z", "+00:00")):
                    raise ValueError("resource sample timestamps are not increasing")
                if (self._started_at and timestamp >= self._started_at
                        and (self._ended_at is None or timestamp <= self._ended_at)):
                    self._validate_measurements(
                        sample, record["scope"],
                        agent_required=(timestamp - self._started_at).total_seconds() >= 60)
                record["samples"] += 1
                record["latest"] = sample
            if record["offset"] == (final_length if final_length is not None else length):
                return
        if final_length is not None:
            raise ValueError("resource export exceeded bounded page count")

    def _observe(self, record: dict[str, Any]) -> dict[str, Any]:
        status = self._control(record, "status")
        self._validate_status(record, status)
        self._retrieve(record)
        if record["transport_unavailable"]:
            record["transport_errors"].append({"event": "recovered", "at_utc": datetime.now(UTC).isoformat()})
            record["transport_unavailable"] = False
        return status

    def _wait_for_first_samples(self) -> None:
        deadline = time.monotonic() + 90
        pending = set(self._records)
        while pending and time.monotonic() < deadline:
            with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
                futures = {key: pool.submit(self._observe, self._records[key]) for key in pending}
                for key, future in futures.items():
                    try:
                        status = future.result()
                    except _TransportUnavailable:
                        continue
                    if status["state"] != "running":
                        raise RuntimeError(f"resource collector exited before readiness: {key}")
                    sample = self._records[key]["latest"]
                    if sample is None or sample["sequence"] < 1 or sample.get("sample_errors"):
                        continue
                    self._validate_measurements(sample, self._records[key]["scope"], agent_required=False)
                    pending.remove(key)
            if pending:
                time.sleep(1)
        if pending:
            raise TimeoutError(f"resource collectors not ready: {sorted(pending)}")

    def mark_training_started(self, started_at: str) -> None:
        value = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        if value.tzinfo is None:
            raise ValueError("training start timestamp must include its timezone")
        self._started_at = value.astimezone(UTC)

    def mark_training_ended(self) -> None:
        self._ended_at = datetime.now(UTC)

    def check(self) -> list[str]:
        failures = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            futures = {key: pool.submit(self._observe, record) for key, record in self._records.items()}
            for key, future in futures.items():
                record = self._records[key]
                try:
                    status = future.result()
                except _TransportUnavailable:
                    if not record["transport_unavailable"]:
                        record["transport_errors"].append({"event": "unavailable", "at_utc": datetime.now(UTC).isoformat()})
                        record["transport_unavailable"] = True
                    failures.append(f"{key}:transport_unavailable_collection_state_unknown")
                    continue
                latest = record["latest"]
                failure = ""
                if status["state"] != "running":
                    failure = "remote_collector_exited"
                elif latest is None or (datetime.now(UTC) - datetime.fromisoformat(
                        latest["captured_at_utc"].replace("Z", "+00:00"))).total_seconds() > _STALE_SECONDS:
                    failure = "remote_sample_stale"
                if failure:
                    self._stream_failures.setdefault(key, []).append(failure)
                    failures.append(f"{key}:{failure}")
        return failures

    def _finish_record(self, key: str, record: dict[str, Any]) -> None:
        deadline = time.monotonic() + 90
        requested = False
        while time.monotonic() < deadline:
            try:
                if not requested:
                    self._control(record, "stop")
                    requested = True
                status = self._control(record, "status")
                self._validate_status(record, status)
                if status["state"] == "running":
                    time.sleep(1)
                    continue
                self._retrieve(record, final_length=status["length_bytes"])
                digest = status.get("sha256")
                if (record["pending"] or status["sample_count"] != record["samples"]
                        or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                        or hashlib.sha256(record["raw_path"].read_bytes()).hexdigest() != digest):
                    raise ValueError("resource final export does not match remote original")
                record["remote_export_verified"] = True
                record["terminal_status"] = status
                if status.get("completion_reason") != "stop_requested":
                    self._stream_failures.setdefault(key, []).append("collector_did_not_stop_cooperatively")
                return
            except _TransportUnavailable:
                time.sleep(2)
        raise RuntimeError("resource stop/export unconfirmed; remote original retained")

    def _cleanup_node(self, node: Node) -> None:
        records = [record for record in self._records.values() if record["node"].label == node.label]
        if not records or not all(record["remote_export_verified"] for record in records):
            return
        windows = self._records.get(f"windows_physical:{node.label}")
        if windows and self._control(windows, "cleanup").get("cleaned") is not True:
            raise RuntimeError("Windows sampler artifacts retained after cleanup")
        directory = self._remote_directories.get(node.label)
        paths = list(self._windows_uploads.get(node.label, []))
        if directory:
            paths.extend(f"{directory}/{name}" for name in (
                "sampler.py", "samples.jsonl", "samples.jsonl.status.json", "stop", "collector.log"))
        if paths:
            self._run(self._ssh_command(node, ["rm", "-f", *paths]), node.label)
        if directory:
            self._run(self._ssh_command(node, ["rmdir", directory]), node.label)

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        errors = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            futures = {key: pool.submit(self._finish_record, key, record) for key, record in self._records.items()}
            for key, future in futures.items():
                try:
                    future.result()
                except Exception as error:
                    self._stream_failures.setdefault(key, []).append("stop_or_export_unconfirmed")
                    errors.append(f"resource finalization failed: {key} ({type(error).__name__})")
        self._write_coverage()
        # Failed export or coverage never destroys the only recoverable original.
        if not errors:
            for node in self.nodes:
                try:
                    self._cleanup_node(node)
                except Exception:
                    errors.append(f"resource cleanup incomplete: {node.label}")
        if errors:
            raise RuntimeError("; ".join(errors))

    def _write_coverage(self) -> None:
        run_path = self.run_dir / "run.json"
        run = json.loads(run_path.read_text(encoding="utf-8")) if run_path.is_file() else {}
        manifest_path = self.run_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
        coordinator_label = attribution = None
        if manifest.get("schema_version") == 2:
            coordinator_label, attribution, _services = _deployment(manifest)
        coverage = {
            "schema_version": 1, "experiment_id": self.experiment_id,
            "collection_mode": "detached_local_file", "sampling_interval_seconds": _INTERVAL_SECONDS,
            "training_started_at_utc": self._started_at.isoformat() if self._started_at else None,
            "training_ended_at_utc": self._ended_at.isoformat() if self._ended_at else None,
            "training_end_time_basis": "coordinator_observed_terminal_state",
            "flower_run_id": run.get("flower_run_id"), "training_run_id": run.get("training_run_id"),
            "sampler_sha256": {
                "linux": hashlib.sha256(self.sampler_py.read_bytes()).hexdigest(),
                "windows": hashlib.sha256(self.sampler_ps1.read_bytes()).hexdigest(),
            }, "streams": {},
        }
        for key, record in self._records.items():
            path = record["raw_path"]
            samples = []
            parse_errors = 0
            for line in path.read_bytes().splitlines():
                try:
                    sample = json.loads(line)
                    if isinstance(sample, dict):
                        samples.append(sample)
                    else:
                        parse_errors += 1
                except (ValueError, UnicodeDecodeError):
                    parse_errors += 1
            timestamps = [datetime.fromisoformat(sample["captured_at_utc"].replace("Z", "+00:00"))
                          for sample in samples if isinstance(sample.get("captured_at_utc"), str)]
            intervals = [(b - a).total_seconds() for a, b in zip(timestamps, timestamps[1:])]
            coverage["streams"][key] = {
                "file": path.name, "resource_scope": record["scope"], "node_label": record["node"].label,
                "flower_node_id": self._evidence(record["node"]).get("telemetry", {}).get("flower_node_id"),
                "sample_count": len(samples), "parse_error_count": parse_errors,
                "sample_errors": {error: sum(error in sample.get("sample_errors", []) for sample in samples)
                                  for error in sorted({error for sample in samples for error in sample.get("sample_errors", [])})},
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "first_sample_at_utc": timestamps[0].isoformat() if timestamps else None,
                "last_sample_at_utc": timestamps[-1].isoformat() if timestamps else None,
                "maximum_sample_gap_seconds": max(intervals, default=None),
                "gap_count_over_15_seconds": sum(gap > 15 for gap in intervals),
                "training_start_sample_gap_seconds": max(0.0, (timestamps[0] - self._started_at).total_seconds()) if timestamps and self._started_at else None,
                "training_end_sample_gap_seconds": max(0.0, (self._ended_at - timestamps[-1]).total_seconds()) if timestamps and self._ended_at else None,
                "sequence_contiguous": [s.get("sequence") for s in samples] == list(range(len(samples))),
                "stream_errors": self._stream_failures.get(key, []),
                "transport_errors": record["transport_errors"],
                "remote_export_verified": record["remote_export_verified"],
                "remote_terminal_status": record.get("terminal_status"),
                "container_stats_statuses": sorted({s["container_stats_status"] for s in samples if "container_stats_status" in s}),
                "gpu_statuses": sorted({s.get("gpu_status", s.get("gpu", {}).get("status")) for s in samples}),
            }
            if key == f"linux_physical:{coordinator_label}":
                coverage["streams"][key]["host_resource_attribution"] = attribution
        descriptor = os.open(self.run_dir / "resource-coverage.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(json.dumps(coverage, indent=2, sort_keys=True) + "\n")

    def __enter__(self) -> "ResourceTelemetry":
        self.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        self.stop()
        return False
