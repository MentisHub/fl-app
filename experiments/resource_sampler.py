"""Collect host/VM and Docker resource snapshots as protected per-run JSONL."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import re
import resource
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_LABEL = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_EXPERIMENT_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,127}$")
_CONTAINER = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
_DOCKER_STATS_TIMEOUT_SECONDS = 5
_NUMBER_UNIT = re.compile(
    r"^\s*([0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?)\s*([KMGTPE]?i?B)\s*$", re.I
)
_UNIT_SCALE = {
    "b": 1,
    "kb": 1000,
    "mb": 1000**2,
    "gb": 1000**3,
    "tb": 1000**4,
    "kib": 1024,
    "mib": 1024**2,
    "gib": 1024**3,
    "tib": 1024**4,
}


def _scaled_bytes(value: str) -> float:
    match = _NUMBER_UNIT.fullmatch(value)
    if not match:
        raise ValueError("invalid Docker byte quantity")
    unit = match.group(2).lower()
    if unit not in _UNIT_SCALE:
        raise ValueError("unsupported Docker byte unit")
    quantity = float(match.group(1)) * _UNIT_SCALE[unit]
    if not math.isfinite(quantity):
        raise ValueError("non-finite Docker byte quantity")
    return quantity


def _pair_bytes(value: str) -> tuple[float, float]:
    first, separator, second = value.partition("/")
    if not separator:
        raise ValueError("invalid Docker byte pair")
    return _scaled_bytes(first), _scaled_bytes(second)


def _proc_cpu(path: Path = Path("/proc/stat")) -> tuple[int, int] | None:
    try:
        parts = path.read_text(encoding="ascii").splitlines()[0].split()[1:]
        values = [int(value) for value in parts[:8]]
    except (OSError, ValueError, IndexError):
        return None
    if len(values) < 4 or any(value < 0 for value in values):
        return None
    return sum(values), values[3] + (values[4] if len(values) > 4 else 0)


def _proc_memory(path: Path = Path("/proc/meminfo")) -> tuple[int, int] | None:
    values: dict[str, int] = {}
    try:
        for line in path.read_text(encoding="ascii").splitlines():
            key, separator, remainder = line.partition(":")
            if separator and key in {"MemTotal", "MemAvailable"}:
                values[key] = int(remainder.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    if set(values) != {"MemTotal", "MemAvailable"} or values["MemTotal"] <= 0:
        return None
    return values["MemAvailable"], values["MemTotal"]


def _proc_network(path: Path = Path("/proc/net/dev")) -> dict[str, int] | None:
    totals = {"receive_bytes": 0, "transmit_bytes": 0, "receive_packets": 0,
              "transmit_packets": 0, "errors": 0, "drops": 0}
    interfaces = 0
    try:
        lines = path.read_text(encoding="ascii").splitlines()[2:]
    except (OSError, IndexError):
        return None
    for line in lines:
        name, separator, values = line.partition(":")
        if not separator:
            continue
        interface = name.strip()
        if interface == "lo" or interface.startswith(("veth", "docker", "br-")):
            continue
        fields = values.split()
        if len(fields) < 16:
            continue
        try:
            totals["receive_bytes"] += int(fields[0])
            totals["receive_packets"] += int(fields[1])
            totals["errors"] += int(fields[2]) + int(fields[10])
            totals["drops"] += int(fields[3]) + int(fields[11])
            totals["transmit_bytes"] += int(fields[8])
            totals["transmit_packets"] += int(fields[9])
            interfaces += 1
        except ValueError:
            continue
    return totals if interfaces else None

def _proc_disk(path: Path = Path("/proc/diskstats")) -> dict[str, int] | None:
    totals = {"read_bytes_total": 0, "write_bytes_total": 0, "io_time_milliseconds_total": 0}
    devices = 0
    try:
        for line in path.read_text(encoding="ascii").splitlines():
            fields = line.split()
            if len(fields) < 14 or not re.fullmatch(r"(?:sd[a-z]+|vd[a-z]+|nvme[0-9]+n[0-9]+)", fields[2]):
                continue
            totals["read_bytes_total"] += int(fields[5]) * 512
            totals["write_bytes_total"] += int(fields[9]) * 512
            totals["io_time_milliseconds_total"] += int(fields[12])
            devices += 1
    except (OSError, ValueError):
        return None
    return totals if devices else None



def _gpu_snapshot() -> dict[str, Any]:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=index,utilization.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3, check=False,
        )
    except FileNotFoundError:
        return {"status": "unsupported_query", "devices": []}
    except subprocess.TimeoutExpired:
        return {"status": "read_error", "devices": []}
    if result.returncode:
        return {"status": "read_error", "devices": []}
    devices = []
    for line in result.stdout.splitlines():
        fields = [field.strip() for field in line.split(",")]
        if len(fields) != 4:
            continue
        try:
            index, utilization, memory_used, memory_total = map(float, fields)
        except ValueError:
            continue
        devices.append({
            "index": int(index),
            "utilization_ratio": utilization / 100.0,
            "memory_used_bytes": memory_used * 1024 * 1024,
            "memory_total_bytes": memory_total * 1024 * 1024,
        })
    if not devices:
        return {"status": "read_error", "devices": []}
    return {"status": "present", "devices": devices}


def _docker_failure_context(
    result: subprocess.CompletedProcess, reason: str, containers: dict[str, str],
) -> dict[str, Any]:
    # Preserve failure evidence, not unrestricted daemon errors or metadata.
    stdout_bytes, stderr_bytes = result.stdout.encode(), result.stderr.encode()
    stderr_lower = result.stderr.lower()
    stderr_reason = next((message for message in (
        "timeout waiting for stats", "No such container", "Cannot connect to the Docker daemon",
        "permission denied", "context deadline exceeded", "unexpected EOF",
    ) if message.lower() in stderr_lower), "unclassified" if result.stderr else "none")
    diagnostic = {
        "reason": reason, "exit_code": result.returncode, "stderr_reason": stderr_reason,
        "stdout_sha256": hashlib.sha256(stdout_bytes).hexdigest(),
        "stderr_sha256": hashlib.sha256(stderr_bytes).hexdigest(),
        "stdout_bytes": len(stdout_bytes), "stderr_bytes": len(stderr_bytes),
        "stat_fields": [],
    }
    by_name = {name: scope for scope, name in containers.items()}
    for line in result.stdout.splitlines()[:2]:
        if len(line.encode()) > 4096:
            diagnostic["stdout_status"] = "oversized_record"
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            diagnostic["stdout_status"] = "invalid_json"
            continue
        if (not isinstance(row, dict) or not isinstance(row.get("Name"), str)
                or row["Name"] not in by_name):
            diagnostic["stdout_status"] = "unexpected_record"
            continue
        fields = {"scope": by_name[row["Name"]]}
        for name in ("CPUPerc", "MemUsage", "NetIO", "BlockIO"):
            value = row.get(name)
            safe = False
            if isinstance(value, str) and len(value) <= 64:
                if name == "CPUPerc":
                    safe = value == "--" or re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?%", value)
                else:
                    parts = value.split("/")
                    safe = value == "--" or (len(parts) == 2 and all(
                        part.strip() == "--" or _NUMBER_UNIT.fullmatch(part) for part in parts))
            fields[name] = value if safe else {
                "type": type(value).__name__ if name in row else "missing"}
        diagnostic["stat_fields"].append(fields)
    return diagnostic


def _docker_snapshot(containers: dict[str, str]) -> dict[str, Any]:
    def read_stats(names: list[str]) -> tuple[subprocess.CompletedProcess, dict[str, str]]:
        result = subprocess.run(
            ["docker", "stats", "--no-stream", "--format", "{{json .}}", *names],
            capture_output=True, text=True, timeout=_DOCKER_STATS_TIMEOUT_SECONDS, check=False,
        )
        return result, {name: scope for scope, name in containers.items() if name in names}

    names = list(containers.values())
    diagnostics = []
    try:
        result, by_name = read_stats(names)
        if result.returncode and "supernode_container" in containers:
            diagnostics.append(_docker_failure_context(result, "docker_exit_nonzero", containers))
            result, by_name = read_stats([containers["supernode_container"]])
        if result.returncode:
            diagnostics.append(_docker_failure_context(result, "docker_exit_nonzero", containers))
            return {"status": "read_error", "containers": {}, "diagnostics": diagnostics}
    except subprocess.TimeoutExpired:
        diagnostics.append({
            "reason": "subprocess_timeout", "timeout_seconds": _DOCKER_STATS_TIMEOUT_SECONDS,
        })
        return {"status": "read_error", "containers": {}, "diagnostics": diagnostics}
    except OSError as error:
        diagnostics.append({"reason": "subprocess_os_error", "error_type": type(error).__name__})
        return {"status": "read_error", "containers": {}, "diagnostics": diagnostics}
    readings: dict[str, dict[str, float]] = {}
    try:
        for line in result.stdout.splitlines():
            record = json.loads(line)
            scope = by_name.get(record.get("Name"))
            if scope is None:
                continue
            cpu = float(str(record["CPUPerc"]).rstrip("%")) / 100.0
            memory_used, memory_limit = _pair_bytes(record["MemUsage"])
            network_receive, network_transmit = _pair_bytes(record["NetIO"])
            block_read, block_write = _pair_bytes(record["BlockIO"])
            readings[scope] = {
                "cpu_cores": cpu,
                "memory_used_bytes": memory_used,
                "memory_limit_bytes": memory_limit,
                "network_receive_bytes_total": network_receive,
                "network_transmit_bytes_total": network_transmit,
                "block_read_bytes_total": block_read,
                "block_write_bytes_total": block_write,
                "network_scope": ("shared_supernode_namespace"
                                  if scope == "node_agent_container" else "supernode_namespace"),
            }
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        diagnostics.append(_docker_failure_context(result, "invalid_stat_fields", containers))
        diagnostics[-1]["error_type"] = type(error).__name__
        return {"status": "read_error", "containers": {}, "diagnostics": diagnostics}
    if not readings:
        diagnostics.append(_docker_failure_context(result, "empty_stat_records", containers))
    return {"status": "present" if readings else "read_error", "containers": readings,
            "diagnostics": diagnostics}


def _cpu_busy_ratio(
    previous: tuple[int, int] | None, current: tuple[int, int] | None,
) -> float | None:
    if previous is None or current is None:
        return None
    total_delta = current[0] - previous[0]
    idle_delta = current[1] - previous[1]
    if total_delta <= 0 or idle_delta < 0 or idle_delta > total_delta:
        return None
    return 1.0 - idle_delta / total_delta


def snapshot(
    *, experiment_id: str, node_label: str, resource_scope: str, sequence: int,
    supernode: str, node_agent: str | None, previous_cpu: tuple[int, int] | None,
    query_gpu: bool,
) -> tuple[dict[str, Any], tuple[int, int] | None]:
    captured_at = datetime.now(UTC).isoformat()
    capture_started = time.monotonic()
    current_cpu = _proc_cpu()
    memory = _proc_memory()
    network = _proc_network()
    disk = _proc_disk()
    gpu = _gpu_snapshot() if query_gpu else {
        "status": "delegated_to_windows_physical", "devices": []
    }
    containers = {"supernode_container": supernode}
    if node_agent:
        containers["node_agent_container"] = node_agent
    container_data = _docker_snapshot(containers)
    sampler_usage = resource.getrusage(resource.RUSAGE_SELF)
    cpu_ratio = _cpu_busy_ratio(previous_cpu, current_cpu)
    sample_errors = [
        name for name, value in (("cpu_unavailable", current_cpu),
                                 ("cpu_baseline_or_reset", cpu_ratio),
                                 ("memory_unavailable", memory),
                                 ("network_unavailable", network),
                                 ("disk_unavailable", disk))
        if value is None
    ]
    if gpu["status"] == "read_error":
        sample_errors.append("gpu_read_error")
    if container_data["status"] != "present":
        sample_errors.append("container_stats_unavailable")
    return {
        "schema_version": 1,
        "experiment_id": experiment_id,
        "node_label": node_label,
        "resource_scope": resource_scope,
        "sequence": sequence,
        "captured_at_utc": captured_at,
        "capture_duration_seconds": time.monotonic() - capture_started,
        "cpu_busy_ratio": cpu_ratio,
        "memory_available_bytes": None if memory is None else memory[0],
        "memory_total_bytes": None if memory is None else memory[1],
        "network_scope": "host_interfaces" if resource_scope == "linux_physical"
                         else "wsl_vm_interfaces",
        "network": network,
        "disk_scope": "kernel_block_devices",
        "disk": disk,
        "sampler_process": {
            "cpu_seconds_total": sampler_usage.ru_utime + sampler_usage.ru_stime,
            "peak_memory_rss_bytes": sampler_usage.ru_maxrss * 1024,
        },
        "gpu_scope": "device_global" if query_gpu else "windows_physical",
        "gpu": gpu,
        "container_stats_status": container_data["status"],
        "containers": container_data["containers"],
        "container_stats_diagnostics": container_data.get("diagnostics", []),
        "missing_containers": sorted(set(containers) - set(container_data["containers"])),
        "sample_errors": sample_errors,
    }, current_cpu


def _run_paths(args: argparse.Namespace) -> tuple[Path, Path, Path]:
    output = Path(args.output)
    stop = Path(args.stop_file)
    if output.resolve() == stop.resolve():
        raise ValueError("stop file must not be the output file")
    if output.resolve().parent != stop.resolve().parent:
        raise ValueError("stop file must be a sibling of the output file")
    return output, stop, Path(f"{output}.status.json")


def _process_start_identity(pid: int) -> str | None:
    """Return /proc/<pid>/stat starttime (field 22) without touching cmdline."""
    try:
        data = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    except OSError:
        return None
    closing = data.rfind(")")
    if closing < 0:
        return None
    fields = data[closing + 2:].split()
    if len(fields) < 20 or fields[0] == "Z":
        return None
    return fields[19]


def _sha256_file(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
    except OSError:
        return None
    return digest.hexdigest()


def _write_status(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(payload, separators=(",", ":"), sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _read_status(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _matches_identity(payload: dict[str, Any], args: argparse.Namespace) -> bool:
    return (
        payload.get("experiment_id") == args.experiment_id
        and payload.get("node_label") == args.node_label
        and payload.get("resource_scope") == args.resource_scope
    )


def _reconcile(payload: dict[str, Any], status_path: Path) -> dict[str, Any]:
    """Preserve a newer terminal seal before reporting a vanished collector."""
    if payload.get("state") != "running":
        return payload
    pid = payload.get("pid")
    recorded = payload.get("process_start_identity")
    alive = False
    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
        current = _process_start_identity(pid)
        alive = current is not None and current == recorded
    if alive:
        return payload
    latest = _read_status(status_path)
    if (latest is not None and latest.get("state") != "running"
            and all(latest.get(key) == payload.get(key) for key in (
                "experiment_id", "node_label", "resource_scope", "pid",
                "process_start_identity",
            ))):
        return latest
    reconciled = dict(payload)
    reconciled["state"] = "exited"
    reconciled["completion_reason"] = None
    return reconciled


def status(args: argparse.Namespace) -> int:
    _, _, status_path = _run_paths(args)
    payload = _read_status(status_path)
    if payload is None or not _matches_identity(payload, args):
        print("resource sampler status unavailable")
        return 1
    print(json.dumps(_reconcile(payload, status_path), separators=(",", ":"), sort_keys=True))
    return 0


def read_page(args: argparse.Namespace) -> int:
    output, _, _ = _run_paths(args)
    if args.offset < 0:
        print("resource sampler read offset must be nonnegative")
        return 1
    if not 1 <= args.limit <= 262144:
        print("resource sampler read limit must be in [1, 262144]")
        return 1
    try:
        length = output.stat().st_size
    except OSError:
        print("resource sampler output unavailable")
        return 1
    if args.offset > length:
        print("resource sampler read offset is beyond the file")
        return 1
    page = min(args.limit, length - args.offset)
    with output.open("rb") as handle:
        handle.seek(args.offset)
        data = handle.read(page)
    print(json.dumps({
        "offset": args.offset,
        "next_offset": args.offset + len(data),
        "data_base64": base64.b64encode(data).decode("ascii"),
        "length_bytes": length,
    }, separators=(",", ":"), sort_keys=True))
    return 0


def request_stop(args: argparse.Namespace) -> int:
    _, stop, status_path = _run_paths(args)
    descriptor = os.open(stop, os.O_WRONLY | os.O_CREAT, 0o600)
    os.close(descriptor)
    payload = _read_status(status_path)
    if payload is None or not _matches_identity(payload, args):
        print("resource sampler status unavailable")
        return 1
    print(json.dumps(_reconcile(payload, status_path), separators=(",", ":"), sort_keys=True))
    return 0


def launch(args: argparse.Namespace) -> int:
    output, _, status_path = _run_paths(args)
    if output.exists() or status_path.exists():
        raise FileExistsError("resource collector already exists")
    command = [
        sys.executable, str(Path(__file__).resolve()), "--action", "collect",
        "--experiment-id", args.experiment_id, "--node-label", args.node_label,
        "--resource-scope", args.resource_scope, "--supernode", args.supernode,
        "--output", args.output, "--stop-file", args.stop_file,
        "--max-samples", "1200",
    ]
    if args.node_agent:
        command.extend(["--node-agent", args.node_agent])
    if args.no_gpu:
        command.append("--no-gpu")
    descriptor = os.open(output.parent / "collector.log", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as log:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True)
    print(json.dumps({"launched": True, "pid": process.pid}))
    return 0


def collect(args: argparse.Namespace) -> int:
    output, stop, status_path = _run_paths(args)
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(output.parent, 0o700)
    if output.exists():
        raise FileExistsError("resource sample file already exists")
    if status_path.exists():
        raise FileExistsError("resource sampler status file already exists")
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    identity = _process_start_identity(os.getpid())
    if identity is None:
        raise RuntimeError("cannot read sampler process start identity")
    base = {
        "schema_version": 1,
        "experiment_id": args.experiment_id,
        "node_label": args.node_label,
        "resource_scope": args.resource_scope,
        "pid": os.getpid(),
        "process_start_identity": identity,
    }
    claim = os.open(status_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(claim)

    def seal(state: str, reason: str | None, samples: int, size: int) -> None:
        payload = dict(base)
        payload.update({
            "state": state,
            "completion_reason": reason,
            "sample_count": samples,
            "length_bytes": size,
        })
        if state != "running":
            payload["sha256"] = _sha256_file(output)
        _write_status(status_path, payload)

    seal("running", None, 0, 0)
    interval = 5.0
    next_tick = time.monotonic()
    previous_cpu = _proc_cpu()
    file = None
    length_bytes = 0
    sample_count = 0
    state, reason, code = "error", "collector_error", 1
    try:
        descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        file = os.fdopen(descriptor, "w", encoding="utf-8", newline="\n")
        for sequence in range(args.max_samples):
            if stop.exists():
                state, reason, code = "stopped", "stop_requested", 0
                break
            record, current_cpu = snapshot(
                experiment_id=args.experiment_id,
                node_label=args.node_label,
                resource_scope=args.resource_scope,
                sequence=sequence,
                supernode=args.supernode,
                node_agent=args.node_agent,
                previous_cpu=previous_cpu,
                query_gpu=not args.no_gpu,
            )
            previous_cpu = current_cpu
            line = json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n"
            file.write(line)
            file.flush()
            sample_count += 1
            length_bytes += len(line.encode("utf-8"))
            seal("running", None, sample_count, length_bytes)
            next_tick += interval
            delay = next_tick - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                next_tick = time.monotonic()
        else:
            state, reason, code = "exited", "sample_limit_reached", 2
    except (OSError, ValueError) as error:
        print(f"resource sampler failed: {error.__class__.__name__}")
        state, reason, code = "error", "collector_error", 1
    finally:
        if file is not None:
            try:
                file.close()
            except OSError:
                state, reason, code = "error", "collector_error", 1
        seal(state, reason, sample_count, length_bytes)
    return code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--action", choices=("start", "collect", "status", "read", "stop"), default="collect")
    parser.add_argument("--experiment-id", required=True)
    parser.add_argument("--node-label", required=True)
    parser.add_argument("--resource-scope", choices=("linux_physical", "wsl_vm"), required=True)
    parser.add_argument("--supernode")
    parser.add_argument("--node-agent")
    parser.add_argument("--output", required=True)
    parser.add_argument("--stop-file", required=True)
    parser.add_argument("--max-samples", type=int, default=1200)
    parser.add_argument("--no-gpu", action="store_true")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--limit", type=int, default=262144)
    args = parser.parse_args()
    if not _EXPERIMENT_ID.fullmatch(args.experiment_id.lower()):
        parser.error("experiment ID is invalid")
    if not _LABEL.fullmatch(args.node_label):
        parser.error("node label is invalid")
    if args.supernode and not _CONTAINER.fullmatch(args.supernode):
        parser.error("container name is invalid")
    if args.node_agent and not _CONTAINER.fullmatch(args.node_agent):
        parser.error("node-agent container name is invalid")
    if args.action in {"collect", "start"}:
        if not args.supernode:
            parser.error("--supernode is required for collect")
        if not 1 <= args.max_samples <= 5000:
            parser.error("max samples must be in [1, 5000]")
    try:
        if args.action == "start":
            return launch(args)
        if args.action == "collect":
            return collect(args)
        if args.action == "status":
            return status(args)
        if args.action == "read":
            return read_page(args)
        return request_stop(args)
    except (OSError, ValueError) as error:
        print(f"resource sampler failed: {error.__class__.__name__}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())




