"""Standalone host resource agent: CPU/mem/net/disk/GPU via OTLP.

Independent of the Flower ClientApp/ServerApp lifecycle: survives while the
host is up, emitting even when training tasks are installing dependencies or
failing. Joins training signals via resource attributes (run/node/condition).

Contract (platform/docs/pt-br/architecture/architecture.md):
  - OTLP HTTP mTLS to the shared collector, same certs as the SuperNode.
  - Resource attributes: run_id (during training), node_id, client_id when
    known, experiment.condition/scenario/repetition when provided.
  - Absent GPU is explicit (fl_node_gpu_present=0), never inferred.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import socket
import subprocess
import time

from opentelemetry import metrics
from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
    OTLPMetricExporter,
)
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource

SERVICE_NAME = "mentishub-node-agent"
INTERVAL_SECONDS = float(os.environ.get("NODE_AGENT_INTERVAL_SECONDS", "5"))
ENDPOINT = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "localhost:4318")
CERTS_DIR = os.environ.get("CERTS_DIR", "/app/certs")


def _ca_file() -> str | None:
    for candidate in (
        os.environ.get("NODE_AGENT_CA_FILE", ""),
        "/app/certs/ca.crt",
        "/home/app/.flwr/certificates/ca.crt",
    ):
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


CA_FILE = "/home/app/.flwr/certificates/ca.crt"
CLIENT_CERT = f"{CERTS_DIR}/node.crt"
CLIENT_KEY = f"{CERTS_DIR}/ec_private.key.pkcs8.pem"

_NODE_ID_RE = re.compile(r"^[a-z2-7]{26}$")


def _resource() -> Resource:
    attrs = {
        "service.name": SERVICE_NAME,
        "host.name": socket.gethostname(),
        "os.type": platform.system().lower(),
        "os.arch": platform.machine(),
    }
    for key, env in (
        ("run_id", "NODE_AGENT_RUN_ID"),
        ("node_id", "NODE_AGENT_NODE_ID"),
        ("client_id", "NODE_AGENT_CLIENT_ID"),
        ("experiment.condition", "NODE_AGENT_CONDITION"),
        ("experiment.scenario", "NODE_AGENT_SCENARIO"),
        ("experiment.repetition", "NODE_AGENT_REPETITION"),
    ):
        value = os.environ.get(env, "").strip()
        if value:
            attrs[key] = value
    return Resource.create(attrs)


def _exporter() -> OTLPMetricExporter:
    endpoint = ENDPOINT
    if not endpoint.startswith("https"):
        endpoint = f"https://{endpoint.removeprefix('http://')}"
    if not endpoint.endswith("/v1/metrics"):
        endpoint = endpoint.rstrip("/") + "/v1/metrics"
    ca_file = _ca_file()
    if not (ca_file and os.path.isfile(CLIENT_CERT) and os.path.isfile(CLIENT_KEY)):
        raise RuntimeError("Node telemetry credentials are unavailable")
    return OTLPMetricExporter(
        endpoint=endpoint,
        certificate_file=ca_file,
        client_certificate_file=CLIENT_CERT,
        client_key_file=CLIENT_KEY,
    )


_PROC_ROOT = os.environ.get("NODE_AGENT_PROC_ROOT", "/host/proc" if os.path.isdir("/host/proc") else "/proc")


def _read_cpu() -> tuple[int, int] | None:
    try:
        parts = open(f"{_PROC_ROOT}/stat").readline().split()[1:]
        values = [int(v) for v in parts[:8]]
    except (OSError, ValueError, IndexError):
        return None
    total = sum(values)
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return total, idle


def _read_memory() -> tuple[int, int] | None:
    total = available = None
    try:
        with open(f"{_PROC_ROOT}/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    total = int(line.split()[1]) * 1024
                elif line.startswith("MemAvailable:"):
                    available = int(line.split()[1]) * 1024
    except (OSError, ValueError):
        return None
    if total is None or available is None:
        return None
    return total - available, total


def _read_network() -> dict[str, int] | None:
    rx_bytes = tx_bytes = rx_packets = tx_packets = errs = drops = 0
    try:
        with open(f"{_PROC_ROOT}/net/dev") as fh:
            lines = fh.readlines()[2:]
    except OSError:
        return None
    for line in lines:
        if ":" not in line:
            continue
        name, _, data = line.partition(":")
        name = name.strip()
        if name == "lo" or name.startswith(("veth", "docker", "br-")):
            continue
        fields = data.split()
        if len(fields) < 16:
            continue
        try:
            rx_bytes += int(fields[0])
            rx_packets += int(fields[1])
            errs += int(fields[2])
            drops += int(fields[3])
            tx_bytes += int(fields[8])
            tx_packets += int(fields[9])
            errs += int(fields[10])
            drops += int(fields[11])
        except ValueError:
            continue
    return {
        "rx_bytes": rx_bytes,
        "tx_bytes": tx_bytes,
        "rx_packets": rx_packets,
        "tx_packets": tx_packets,
        "errors": errs,
        "drops": drops,
    }


def _read_disk(path: str = "/") -> tuple[int, int] | None:
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return None
    return usage.used, usage.total


def _read_gpu() -> list[dict[str, float]]:
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    out: list[dict[str, float]] = []
    for line in result.stdout.splitlines():
        fields = [f.strip() for f in line.split(",")]
        if len(fields) != 4:
            continue
        try:
            out.append(
                {
                    "gpu_index": float(fields[0]),
                    "util": float(fields[1]) / 100.0,
                    "mem_used": float(fields[2]) * 1024 * 1024,
                    "mem_total": float(fields[3]) * 1024 * 1024,
                }
            )
        except ValueError:
            continue
    return out


def main() -> int:
    if INTERVAL_SECONDS <= 0:
        print("NODE_AGENT_INTERVAL_SECONDS must be positive")
        return 2
    provider = MeterProvider(
        resource=_resource(),
        metric_readers=[PeriodicExportingMetricReader(_exporter(), 5000)],
    )
    metrics.set_meter_provider(provider)
    meter = metrics.get_meter(SERVICE_NAME)
    g_cpu = meter.create_gauge("fl_node_cpu_usage_ratio")
    g_mem_used = meter.create_gauge("fl_node_memory_used_bytes")
    g_mem_ratio = meter.create_gauge("fl_node_memory_usage_ratio")
    g_rx = meter.create_gauge("fl_node_network_receive_bytes_total")
    g_tx = meter.create_gauge("fl_node_network_transmit_bytes_total")
    g_rx_rate = meter.create_gauge("fl_node_network_receive_bytes_per_second")
    g_tx_rate = meter.create_gauge("fl_node_network_transmit_bytes_per_second")
    g_rx_p = meter.create_gauge("fl_node_network_receive_packets_total")
    g_tx_p = meter.create_gauge("fl_node_network_transmit_packets_total")
    g_err = meter.create_gauge("fl_node_network_errors_total")
    g_drop = meter.create_gauge("fl_node_network_drops_total")
    g_disk_used = meter.create_gauge("fl_node_disk_used_bytes")
    g_disk_ratio = meter.create_gauge("fl_node_disk_usage_ratio")
    g_gpu_present = meter.create_gauge("fl_node_gpu_present")
    g_gpu_util = meter.create_gauge("fl_node_gpu_utilization_ratio")
    g_gpu_mem = meter.create_gauge("fl_node_gpu_memory_used_bytes")
    g_gpu_mem_total = meter.create_gauge("fl_node_gpu_memory_total_bytes")
    g_up = meter.create_gauge("fl_node_agent_up")

    prev_cpu = _read_cpu()
    prev_net = _read_network()
    prev_ts = time.monotonic()
    disk_path = os.environ.get("NODE_AGENT_DISK_PATH")
    while True:
        time.sleep(INTERVAL_SECONDS)
        g_up.set(1)
        cpu = _read_cpu()
        if cpu and prev_cpu and cpu[0] > prev_cpu[0]:
            g_cpu.set(max(0.0, min(1.0, 1 - (cpu[1] - prev_cpu[1]) / (cpu[0] - prev_cpu[0]))))
        prev_cpu = cpu
        mem = _read_memory()
        if mem and mem[1] > 0:
            g_mem_used.set(float(mem[0]))
            g_mem_ratio.set(mem[0] / mem[1])
        now = time.monotonic()
        elapsed = now - prev_ts
        prev_ts = now
        net = _read_network()
        if net:
            g_rx.set(float(net["rx_bytes"]))
            g_tx.set(float(net["tx_bytes"]))
            if prev_net and elapsed > 0:
                g_rx_rate.set(max(0.0, (net["rx_bytes"] - prev_net["rx_bytes"]) / elapsed))
                g_tx_rate.set(max(0.0, (net["tx_bytes"] - prev_net["tx_bytes"]) / elapsed))
            g_rx_p.set(float(net["rx_packets"]))
            g_tx_p.set(float(net["tx_packets"]))
            g_err.set(float(net["errors"]))
            g_drop.set(float(net["drops"]))
        prev_net = net
        disk = _read_disk(disk_path) if disk_path else None
        if disk and disk[1] > 0:
            g_disk_used.set(float(disk[0]))
            g_disk_ratio.set(disk[0] / disk[1])
        gpus = _read_gpu()
        g_gpu_present.set(1 if gpus else 0)
        for gpu in gpus:
            labels = {"gpu_index": str(int(gpu["gpu_index"]))}
            g_gpu_util.set(gpu["util"], labels)
            g_gpu_mem.set(gpu["mem_used"], labels)
            g_gpu_mem_total.set(gpu["mem_total"], labels)


if __name__ == "__main__":
    raise SystemExit(main())
