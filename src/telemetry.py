import time
from functools import wraps
from typing import Any, Callable, Dict, Optional

from opentelemetry import metrics
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource

from src.config import OTEL_EXPORTER_OTLP_ENDPOINT

_INSTRUMENTED = False
_METER = None

def _get_access_token() -> str:
    """Get access token dynamically at runtime"""
    import os
    from pathlib import Path
    
    token = os.environ.get("OTEL_EXPORTER_OTLP_TOKEN", "")
    if token:
        return token

    certs_dir = os.environ.get("CERTS_DIR", "/app/certs")
    token_file = Path(certs_dir) / "node.token"

    if token_file.exists():
        return token_file.read_text().strip()

    return ""

def init_telemetry(service_name: str = "fl-app"):
    global _INSTRUMENTED, _METER
    if _INSTRUMENTED:
        return _METER

    resource = Resource.create({"service.name": service_name})

    headers = {}
    token = _get_access_token()
    if token:
        headers["authorization"] = f"Node {token}"

    endpoint_url = OTEL_EXPORTER_OTLP_ENDPOINT
    if not endpoint_url.startswith("http"):
        endpoint_url = f"http://{endpoint_url}"

    if not endpoint_url.endswith("/v1/metrics"):
        if endpoint_url.endswith("/"):
            endpoint_url = endpoint_url + "v1/metrics"
        else:
            endpoint_url = endpoint_url + "/v1/metrics"

    exporter = OTLPMetricExporter(
        endpoint=endpoint_url,
        headers=headers
    )

    reader = PeriodicExportingMetricReader(exporter, export_interval_millis=5000)
    provider = MeterProvider(resource=resource, metric_readers=[reader])
    metrics.set_meter_provider(provider)

    _INSTRUMENTED = True
    _METER = metrics.get_meter(service_name)

    return _METER

init_telemetry()
meter = metrics.get_meter("fl-app")

# --- Client Metrics ---

client_current_epoch = meter.create_gauge(
    "fl_client_current_epoch",
    description="Current epoch being processed by the client"
)

client_total_epochs = meter.create_gauge(
    "fl_client_total_epochs",
    description="Total epochs configured for the client"
)

client_current_batch = meter.create_gauge(
    "fl_client_current_batch",
    description="Current batch being processed"
)

client_total_batches = meter.create_gauge(
    "fl_client_total_batches",
    description="Total batches in the current epoch"
)

client_train_loss = meter.create_gauge(
    "fl_client_train_loss",
    description="Training loss for the client"
)

client_train_accuracy = meter.create_gauge(
    "fl_client_train_accuracy",
    description="Training accuracy for the client"
)

client_eval_loss = meter.create_gauge(
    "fl_client_eval_loss",
    description="Evaluation loss for the client"
)

client_eval_accuracy = meter.create_gauge(
    "fl_client_eval_accuracy",
    description="Evaluation accuracy for the client"
)

client_train_duration_seconds = meter.create_histogram(
    "fl_client_train_duration_seconds",
    description="Time taken for client training",
    unit="s"
)

client_eval_duration_seconds = meter.create_histogram(
    "fl_client_eval_duration_seconds",
    description="Time taken for client evaluation",
    unit="s"
)

client_batch_duration_seconds = meter.create_histogram(
    "fl_client_batch_duration_seconds",
    description="Time taken to process a single batch",
    unit="s"
)

# --- Server Metrics ---

server_round_current = meter.create_gauge(
    "fl_server_round_current",
    description="Current federated learning round"
)

server_round_total = meter.create_gauge(
    "fl_server_round_total",
    description="Total number of rounds configured"
)

server_clients_participated = meter.create_gauge(
    "fl_server_clients_participated",
    description="Number of clients that participated in current round"
)

server_round_duration_seconds = meter.create_histogram(
    "fl_server_round_duration_seconds",
    description="Total duration of a federated learning round",
    unit="s"
)

server_aggregated_train_loss = meter.create_gauge(
    "fl_server_aggregated_train_loss",
    description="Weighted average training loss across all clients"
)

server_aggregated_eval_loss = meter.create_gauge(
    "fl_server_aggregated_eval_loss",
    description="Weighted average evaluation loss across all clients"
)

server_aggregated_accuracy = meter.create_gauge(
    "fl_server_aggregated_accuracy",
    description="Weighted average accuracy across all clients"
)

server_aggregated_f1 = meter.create_gauge(
    "fl_server_aggregated_f1",
    description="Weighted average F1 score across all clients"
)

server_aggregated_precision = meter.create_gauge(
    "fl_server_aggregated_precision",
    description="Weighted average precision across all clients"
)

server_aggregated_recall = meter.create_gauge(
    "fl_server_aggregated_recall",
    description="Weighted average recall across all clients"
)

server_train_examples_total = meter.create_counter(
    "fl_server_train_examples_total",
    description="Total number of training examples processed across all rounds"
)

server_eval_examples_total = meter.create_counter(
    "fl_server_eval_examples_total",
    description="Total number of evaluation examples processed across all rounds"
)

# --- Utilities ---

class MetricsTimer:
    def __init__(self, metric, attributes: Optional[Dict[str, str]] = None):
        self.metric = metric
        self.attributes = attributes
        self.start_time = None

    def __enter__(self):
        self.start_time = time.time()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.start_time is not None:
            duration = time.time() - self.start_time
            self.metric.record(duration, self.attributes)

def time_operation(metric, attributes: Optional[Dict[str, str]] = None) -> Callable:
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            start_time = time.time()
            try:
                return func(*args, **kwargs)
            finally:
                duration = time.time() - start_time
                # Merge dynamic attributes if needed, or just use static ones
                # For now, we use the passed attributes
                metric.record(duration, attributes)
        return wrapper
    return decorator
