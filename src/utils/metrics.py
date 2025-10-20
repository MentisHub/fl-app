from prometheus_client import Counter, Gauge, Histogram, Info
from functools import wraps
import time
from typing import Callable, Any

from src.utils.logger import get_logger

logger = get_logger(__name__)

server_round_current = Gauge(
    "fl_server_round_current",
    "Current federated learning round",
)

server_round_total = Gauge(
    "fl_server_round_total",
    "Total number of rounds configured",
)

server_clients_expected = Gauge(
    "fl_server_clients_expected",
    "Number of clients expected to participate in current round",
)

server_clients_participated = Gauge(
    "fl_server_clients_participated",
    "Number of clients that participated in current round",
)

server_aggregated_train_loss = Gauge(
    "fl_server_aggregated_train_loss",
    "Weighted average training loss across all clients",
)

server_aggregated_eval_loss = Gauge(
    "fl_server_aggregated_eval_loss",
    "Weighted average evaluation loss across all clients",
)

server_aggregated_eval_accuracy = Gauge(
    "fl_server_aggregated_eval_accuracy",
    "Weighted average evaluation accuracy (F1 for NER) across all clients",
)

server_aggregated_f1 = Gauge(
    "fl_server_aggregated_f1",
    "Weighted average F1 score across all clients",
)

server_aggregated_precision = Gauge(
    "fl_server_aggregated_precision",
    "Weighted average precision across all clients",
)

server_aggregated_recall = Gauge(
    "fl_server_aggregated_recall",
    "Weighted average recall across all clients",
)

server_train_examples_total = Counter(
    "fl_server_train_examples_total",
    "Total number of training examples processed across all rounds",
)

server_eval_examples_total = Counter(
    "fl_server_eval_examples_total",
    "Total number of evaluation examples processed across all rounds",
)

server_aggregation_duration_seconds = Histogram(
    "fl_server_aggregation_duration_seconds",
    "Time taken to aggregate client models",
    buckets=[0.1, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0],
)

server_round_duration_seconds = Histogram(
    "fl_server_round_duration_seconds",
    "Total duration of a federated learning round",
    buckets=[10.0, 30.0, 60.0, 120.0, 300.0, 600.0, 1200.0, 1800.0],
)

server_model_info = Info(
    "fl_server_model",
    "Information about the global model",
)

server_model_parameters_total = Gauge(
    "fl_server_model_parameters_total",
    "Total number of model parameters",
)

server_model_parameters_trainable = Gauge(
    "fl_server_model_parameters_trainable",
    "Number of trainable model parameters",
)

client_info = Info(
    "fl_client_info",
    "Information about the federated learning client",
    ["client_id"],
)

client_training_progress_percent = Gauge(
    "fl_client_training_progress_percent",
    "Training progress percentage for current epoch",
    ["client_id", "phase"],  # phase: train or eval
)

client_current_epoch = Gauge(
    "fl_client_current_epoch",
    "Current epoch being processed by the client",
    ["client_id"],
)

client_total_epochs = Gauge(
    "fl_client_total_epochs",
    "Total epochs configured for the client",
    ["client_id"],
)

client_current_batch = Gauge(
    "fl_client_current_batch",
    "Current batch being processed",
    ["client_id", "phase"],
)

client_total_batches = Gauge(
    "fl_client_total_batches",
    "Total batches in the current epoch",
    ["client_id", "phase"],
)

# Training metrics
client_train_loss = Gauge(
    "fl_client_train_loss",
    "Training loss for the client",
    ["client_id"],
)

client_train_f1 = Gauge(
    "fl_client_train_f1",
    "Training F1 score for the client",
    ["client_id"],
)

client_train_precision = Gauge(
    "fl_client_train_precision",
    "Training precision for the client",
    ["client_id"],
)

client_train_recall = Gauge(
    "fl_client_train_recall",
    "Training recall for the client",
    ["client_id"],
)

client_train_examples_total = Gauge(
    "fl_client_train_examples_total",
    "Total training examples for this client",
    ["client_id"],
)

client_eval_loss = Gauge(
    "fl_client_eval_loss",
    "Evaluation loss for the client",
    ["client_id"],
)

client_eval_accuracy = Gauge(
    "fl_client_eval_accuracy",
    "Evaluation accuracy (F1 for NER) for the client",
    ["client_id"],
)

client_eval_f1 = Gauge(
    "fl_client_eval_f1",
    "Evaluation F1 score for the client",
    ["client_id"],
)

client_eval_precision = Gauge(
    "fl_client_eval_precision",
    "Evaluation precision for the client",
    ["client_id"],
)

client_eval_recall = Gauge(
    "fl_client_eval_recall",
    "Evaluation recall for the client",
    ["client_id"],
)

client_eval_examples_total = Gauge(
    "fl_client_eval_examples_total",
    "Total evaluation examples for this client",
    ["client_id"],
)

client_train_duration_seconds = Histogram(
    "fl_client_train_duration_seconds",
    "Time taken for client training",
    ["client_id"],
    buckets=[1.0, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0, 600.0, 1200.0],
)

client_eval_duration_seconds = Histogram(
    "fl_client_eval_duration_seconds",
    "Time taken for client evaluation",
    ["client_id"],
    buckets=[0.5, 1.0, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0],
)

client_batch_duration_seconds = Histogram(
    "fl_client_batch_duration_seconds",
    "Time taken to process a single batch",
    ["client_id", "phase"],
    buckets=[0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0],
)

client_learning_rate = Gauge(
    "fl_client_learning_rate",
    "Current learning rate",
    ["client_id"],
)

client_batch_size = Gauge(
    "fl_client_batch_size",
    "Batch size used for training",
    ["client_id"],
)


def time_operation(metric: Histogram, labels: dict[str, str] | None = None) -> Callable:
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            start_time = time.time()
            try:
                result = func(*args, **kwargs)
                return result
            finally:
                duration = time.time() - start_time
                if labels:
                    metric.labels(**labels).observe(duration)
                else:
                    metric.observe(duration)
                logger.debug(f"{func.__name__} took {duration:.2f}s")

        return wrapper

    return decorator


class MetricsTimer:
    metric: Histogram
    labels: dict[str, str] | None
    start_time: float | None

    def __init__(self, metric: Histogram, labels: dict[str, str] | None = None):
        self.metric = metric
        self.labels = labels
        self.start_time = None

    def __enter__(self):
        self.start_time = time.time()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.start_time is not None:
            duration = time.time() - self.start_time
            if self.labels:
                self.metric.labels(**self.labels).observe(duration)
            else:
                self.metric.observe(duration)
