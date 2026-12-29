import os
import platform
import subprocess
import threading
import time
from contextvars import ContextVar

from opentelemetry import metrics
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource

_ctx: ContextVar[dict[str, str]] = ContextVar("metrics_ctx", default={})
_metrics_enabled = True
_resource_monitor_started = False


def set_metrics_context(attrs: dict[str, str]) -> None:
    _ctx.set(attrs)


def set_metrics_scope(server_round: int, phase: str) -> None:
    if server_round <= 0:
        raise ValueError("server_round must be positive")
    if phase not in {"fit", "evaluate", "round"}:
        raise ValueError("phase must be fit, evaluate, or round")
    _ctx.set(
        {
            **_ctx.get(),
            "server_round": str(server_round),
            "phase": phase,
        }
    )


def set_metrics_enabled(enabled: bool) -> None:
    global _metrics_enabled
    _metrics_enabled = enabled


def _memory_limit_bytes() -> int | None:
    try:
        with open("/sys/fs/cgroup/memory.max", encoding="utf-8") as file:
            value = file.read().strip()
        return None if value == "max" else int(value)
    except (OSError, ValueError):
        return None


def _machine_profile() -> dict[str, str]:
    result = {
        "machine.os": platform.system(),
        "machine.architecture": platform.machine(),
        "machine.cpu.logical_count": str(os.cpu_count() or 0),
    }
    memory_limit = _memory_limit_bytes()
    if memory_limit is not None:
        result["machine.memory.limit_bytes"] = str(memory_limit)
    return result


def _read_cpu_times() -> tuple[int, int] | None:
    try:
        with open("/proc/stat", encoding="utf-8") as file:
            fields = file.readline().split()
        if not fields or fields[0] != "cpu":
            return None
        values = [int(value) for value in fields[1:]]
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        return sum(values), idle
    except (OSError, ValueError):
        return None


def _read_memory() -> tuple[int, int] | None:
    try:
        values: dict[str, int] = {}
        with open("/proc/meminfo", encoding="utf-8") as file:
            for line in file:
                key, raw_value = line.split(":", 1)
                values[key] = int(raw_value.split()[0]) * 1024
        total = values["MemTotal"]
        available = values.get("MemAvailable", values["MemFree"])
        return total - available, total
    except (KeyError, OSError, ValueError):
        return None


def _read_network_stats() -> tuple[int, int, int, int, int, int] | None:
    received = transmitted = received_packets = transmitted_packets = 0
    receive_errors = transmit_errors = receive_drops = transmit_drops = 0
    try:
        with open("/proc/net/dev", encoding="utf-8") as file:
            for line in file:
                if ":" not in line:
                    continue
                interface, values = line.split(":", 1)
                if interface.strip() == "lo":
                    continue
                fields = values.split()
                if len(fields) < 9:
                    continue
                received += int(fields[0])
                received_packets += int(fields[1])
                receive_errors += int(fields[2])
                receive_drops += int(fields[3])
                transmitted += int(fields[8])
                transmitted_packets += int(fields[9])
                transmit_errors += int(fields[10])
                transmit_drops += int(fields[11])
        return (
            received,
            transmitted,
            received_packets,
            transmitted_packets,
            receive_errors + transmit_errors,
            receive_drops + transmit_drops,
        )
    except (OSError, ValueError):
        return None


def _read_gpu_metrics() -> list[dict[str, float | str]]:
    query = ",".join(
        [
            "index",
            "utilization.gpu",
            "memory.used",
            "memory.total",
        ]
    )
    try:
        result = subprocess.run(
            ["nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []

    metrics: list[dict[str, float | str]] = []
    for line in result.stdout.splitlines():
        fields = [field.strip() for field in line.split(",")]
        if len(fields) != 4:
            continue
        try:
            metrics.append(
                {
                    "gpu_index": fields[0],
                    "utilization_ratio": float(fields[1]) / 100,
                    "memory_used_bytes": float(fields[2]) * 1024 * 1024,
                    "memory_total_bytes": float(fields[3]) * 1024 * 1024,
                }
            )
        except ValueError:
            continue
    return metrics


class CtxGauge:
    def __init__(self, gauge: metrics._Gauge) -> None:
        self._gauge = gauge

    def set(self, value: float, extra: dict[str, str] | None = None) -> None:
        if not _metrics_enabled:
            return
        attrs = {**_ctx.get(), **(extra or {})}
        self._gauge.set(value, attrs if attrs else None)


class CtxHistogram:
    def __init__(self, hist: metrics.Histogram) -> None:
        self._hist = hist

    def record(self, value: float, extra: dict[str, str] | None = None) -> None:
        if not _metrics_enabled:
            return
        attrs = {**_ctx.get(), **(extra or {})}
        self._hist.record(value, attrs if attrs else None)


class CtxCounter:
    def __init__(self, counter: metrics.Counter) -> None:
        self._counter = counter

    def add(self, value: int, extra: dict[str, str] | None = None) -> None:
        if not _metrics_enabled:
            return
        attrs = {**_ctx.get(), **(extra or {})}
        self._counter.add(value, attrs if attrs else None)


_CERTS_DIR = os.environ.get("CERTS_DIR", "/app/certs")
_CA_FILE = (
    f"{_CERTS_DIR}/ca.crt"
    if os.path.isfile(f"{_CERTS_DIR}/ca.crt")
    else "/home/app/.flwr/certificates/ca.crt"
)
_CLIENT_CERT = f"{_CERTS_DIR}/node.crt"
_CLIENT_KEY = f"{_CERTS_DIR}/ec_private.key.pkcs8.pem"


def _init_telemetry(service_name: str = "fedavg-cnn") -> metrics.Meter:
    resource = Resource.create({"service.name": service_name})

    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "localhost:4318")
    if not endpoint.startswith("https"):
        endpoint = f"https://{endpoint.removeprefix('http://')}"
    if not endpoint.endswith("/v1/metrics"):
        endpoint = endpoint.rstrip("/") + "/v1/metrics"

    exporter = OTLPMetricExporter(
        endpoint=endpoint,
        certificate_file=_CA_FILE,
        client_key_file=_CLIENT_KEY,
        client_certificate_file=_CLIENT_CERT,
    )
    reader = PeriodicExportingMetricReader(exporter, export_interval_millis=5000)
    provider = MeterProvider(resource=resource, metric_readers=[reader])

    metrics.set_meter_provider(provider)
    return metrics.get_meter(service_name)


meter = _init_telemetry()

client_current_epoch = CtxGauge(
    meter.create_gauge("fl_client_current_epoch", description="[state] Current epoch")
)
experiment_node_profile = CtxGauge(
    meter.create_gauge(
        "fl_experiment_node_profile",
        description="Anonymized technical profile of a federated client node",
    )
)
node_cpu_usage_ratio = CtxGauge(
    meter.create_gauge("fl_node_cpu_usage_ratio", description="Node CPU usage ratio")
)
node_memory_usage_ratio = CtxGauge(
    meter.create_gauge(
        "fl_node_memory_usage_ratio", description="Node memory usage ratio"
    )
)
node_memory_used_bytes = CtxGauge(
    meter.create_gauge(
        "fl_node_memory_used_bytes", unit="By", description="Node memory used"
    )
)
node_network_receive_bytes_total = CtxGauge(
    meter.create_gauge(
        "fl_node_network_receive_bytes_total",
        unit="By",
        description="Node network bytes received",
    )
)
node_network_transmit_bytes_total = CtxGauge(
    meter.create_gauge(
        "fl_node_network_transmit_bytes_total",
        unit="By",
        description="Node network bytes transmitted",
    )
)
node_network_receive_bytes_per_second = CtxGauge(
    meter.create_gauge(
        "fl_node_network_receive_bytes_per_second",
        unit="By",
        description="Node network receive rate",
    )
)
node_network_transmit_bytes_per_second = CtxGauge(
    meter.create_gauge(
        "fl_node_network_transmit_bytes_per_second",
        unit="By",
        description="Node network transmit rate",
    )
)
node_network_receive_packets_total = CtxGauge(
    meter.create_gauge(
        "fl_node_network_receive_packets_total",
        description="Node network packets received",
    )
)
node_network_transmit_packets_total = CtxGauge(
    meter.create_gauge(
        "fl_node_network_transmit_packets_total",
        description="Node network packets transmitted",
    )
)
node_network_errors_total = CtxGauge(
    meter.create_gauge(
        "fl_node_network_errors_total", description="Node network errors"
    )
)
node_network_drops_total = CtxGauge(
    meter.create_gauge(
        "fl_node_network_drops_total", description="Node network dropped packets"
    )
)
node_gpu_utilization_ratio = CtxGauge(
    meter.create_gauge(
        "fl_node_gpu_utilization_ratio", description="GPU utilization ratio"
    )
)
node_gpu_memory_used_bytes = CtxGauge(
    meter.create_gauge(
        "fl_node_gpu_memory_used_bytes", unit="By", description="GPU memory used"
    )
)
node_gpu_memory_total_bytes = CtxGauge(
    meter.create_gauge(
        "fl_node_gpu_memory_total_bytes", unit="By", description="GPU memory total"
    )
)
client_current_batch = CtxGauge(
    meter.create_gauge("fl_client_current_batch", description="[state] Current batch")
)
client_train_loss = CtxGauge(
    meter.create_gauge("fl_client_train_loss", description="Training loss")
)
client_train_accuracy = CtxGauge(
    meter.create_gauge("fl_client_train_accuracy", description="Training accuracy")
)
client_eval_loss = CtxGauge(
    meter.create_gauge("fl_client_eval_loss", description="Evaluation loss")
)
client_eval_accuracy = CtxGauge(
    meter.create_gauge("fl_client_eval_accuracy", description="Evaluation accuracy")
)
client_train_duration = CtxHistogram(
    meter.create_histogram(
        "fl_client_train_duration_seconds", unit="s", description="Training duration"
    )
)
client_eval_duration = CtxHistogram(
    meter.create_histogram(
        "fl_client_eval_duration_seconds", unit="s", description="Evaluation duration"
    )
)
client_batch_duration = CtxHistogram(
    meter.create_histogram(
        "fl_client_batch_duration_seconds",
        unit="s",
        description="Batch processing duration",
    )
)

server_round_current = CtxGauge(
    meter.create_gauge(
        "fl_server_round_current", description="[state] Current FL round"
    )
)
server_round_duration = CtxHistogram(
    meter.create_histogram(
        "fl_server_round_duration_seconds", unit="s", description="FL round duration"
    )
)
server_aggregated_train_loss = CtxGauge(
    meter.create_gauge(
        "fl_server_aggregated_train_loss", description="Weighted avg training loss"
    )
)
server_aggregated_eval_loss = CtxGauge(
    meter.create_gauge(
        "fl_server_aggregated_eval_loss", description="Weighted avg evaluation loss"
    )
)
server_aggregated_accuracy = CtxGauge(
    meter.create_gauge(
        "fl_server_aggregated_accuracy", description="Weighted avg accuracy"
    )
)
server_train_examples_total = CtxCounter(
    meter.create_counter(
        "fl_server_train_examples_total",
        description="Total training examples processed",
    )
)
server_eval_examples_total = CtxCounter(
    meter.create_counter(
        "fl_server_eval_examples_total",
        description="Total evaluation examples processed",
    )
)


def record_node_profile() -> None:
    experiment_node_profile.set(1, _machine_profile())
    _start_resource_monitor()


def _start_resource_monitor() -> None:
    global _resource_monitor_started
    if _resource_monitor_started or not _metrics_enabled:
        return
    _resource_monitor_started = True
    context = dict(_ctx.get())
    thread = threading.Thread(
        target=_resource_monitor,
        args=(context,),
        name="mentishub-resource-monitor",
        daemon=True,
    )
    thread.start()


def _resource_monitor(context: dict[str, str]) -> None:
    _ctx.set(context)
    try:
        interval = float(
            os.environ.get("MENTISHUB_RESOURCE_INTERVAL_SECONDS", "5")
        )
    except ValueError:
        interval = 5.0
    if interval <= 0:
        return
    previous_cpu = _read_cpu_times()
    previous_network = _read_network_stats()
    previous_timestamp = time.monotonic()
    while _metrics_enabled:
        time.sleep(interval)
        current_cpu = _read_cpu_times()
        if previous_cpu and current_cpu:
            total_delta = current_cpu[0] - previous_cpu[0]
            idle_delta = current_cpu[1] - previous_cpu[1]
            if total_delta > 0:
                node_cpu_usage_ratio.set(
                    max(0.0, min(1.0, 1 - idle_delta / total_delta))
                )
        previous_cpu = current_cpu

        memory = _read_memory()
        if memory and memory[1] > 0:
            node_memory_used_bytes.set(memory[0])
            node_memory_usage_ratio.set(memory[0] / memory[1])

        now = time.monotonic()
        elapsed = now - previous_timestamp
        previous_timestamp = now
        network = _read_network_stats()
        if network:
            node_network_receive_bytes_total.set(network[0])
            node_network_transmit_bytes_total.set(network[1])
            if previous_network and elapsed > 0:
                node_network_receive_bytes_per_second.set(
                    max(0.0, (network[0] - previous_network[0]) / elapsed)
                )
                node_network_transmit_bytes_per_second.set(
                    max(0.0, (network[1] - previous_network[1]) / elapsed)
                )
            node_network_receive_packets_total.set(network[2])
            node_network_transmit_packets_total.set(network[3])
            node_network_errors_total.set(network[4])
            node_network_drops_total.set(network[5])
        previous_network = network

        for gpu in _read_gpu_metrics():
            labels = {"gpu_index": str(gpu["gpu_index"])}
            node_gpu_utilization_ratio.set(float(gpu["utilization_ratio"]), labels)
            node_gpu_memory_used_bytes.set(float(gpu["memory_used_bytes"]), labels)
            node_gpu_memory_total_bytes.set(float(gpu["memory_total_bytes"]), labels)


class MetricsTimer:
    def __init__(self, histogram: CtxHistogram) -> None:
        self.histogram = histogram
        self._start: float = 0.0

    def __enter__(self) -> "MetricsTimer":
        self._start = time.perf_counter()
        return self

    def __exit__(self, *_: object) -> None:
        self.histogram.record(time.perf_counter() - self._start)
