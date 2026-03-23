import os
import time
from contextvars import ContextVar

from opentelemetry import metrics
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource

_ctx: ContextVar[dict[str, str]] = ContextVar("metrics_ctx", default={})


def set_metrics_context(attrs: dict[str, str]) -> None:
    _ctx.set(attrs)


class CtxGauge:
    def __init__(self, gauge: metrics._Gauge) -> None:
        self._gauge = gauge

    def set(self, value: float, extra: dict[str, str] | None = None) -> None:
        attrs = {**_ctx.get(), **(extra or {})}
        self._gauge.set(value, attrs if attrs else None)


class CtxHistogram:
    def __init__(self, hist: metrics.Histogram) -> None:
        self._hist = hist

    def record(self, value: float, extra: dict[str, str] | None = None) -> None:
        attrs = {**_ctx.get(), **(extra or {})}
        self._hist.record(value, attrs if attrs else None)


class CtxCounter:
    def __init__(self, counter: metrics.Counter) -> None:
        self._counter = counter

    def add(self, value: int, extra: dict[str, str] | None = None) -> None:
        attrs = {**_ctx.get(), **(extra or {})}
        self._counter.add(value, attrs if attrs else None)


_CERTS_DIR = os.environ.get("CERTS_DIR", "/app/certs")
_CA_FILE = "/home/app/.flwr/certificates/ca.crt"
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


class MetricsTimer:
    def __init__(self, histogram: CtxHistogram) -> None:
        self.histogram = histogram
        self._start: float = 0.0

    def __enter__(self) -> "MetricsTimer":
        self._start = time.perf_counter()
        return self

    def __exit__(self, *_: object) -> None:
        self.histogram.record(time.perf_counter() - self._start)
