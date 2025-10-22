from collections import OrderedDict
import os
import signal

import torch
from flwr.app import ArrayRecord, ConfigRecord, Context, MetricRecord, RecordDict
from flwr.common.typing import MetricRecordValues
from flwr.serverapp import Grid, ServerApp
from flwr.serverapp.strategy import FedAvg
from transformers import AutoTokenizer
from prometheus_client import start_http_server

from src.models.bert_ner import BERTForNER
from src.data_loaders.lener import LeNERDataset
from src.utils.logger import setup_logger
from src.utils import metrics as prom_metrics
from src.utils.helpers import get_float_metric, metric_to_float

MetricDict = dict[str, MetricRecordValues]

logger = setup_logger("FL.Server")
app = ServerApp()

metrics_port = int(os.getenv("PROMETHEUS_PORT", "8000"))
try:
    _ = start_http_server(port=metrics_port, addr="0.0.0.0")
    logger.info(
        f"Prometheus metrics endpoint started at http://0.0.0.0:{metrics_port}/metrics"
    )
except OSError as e:
    logger.warning(f"Could not start metrics endpoint on port {metrics_port}: {e}")


def weighted_average(
    records: list[RecordDict], weighting_metric_name: str, run_id: str
) -> MetricRecord:
    logger.debug(f"Received {len(records)} records for aggregation")
    logger.debug(f"Weighting metric: {weighting_metric_name}")

    prom_metrics.server_clients_participated.labels(run_id=run_id).set(len(records))

    metrics_list: list[tuple[float, MetricDict]] = []

    for i, record in enumerate(records):
        try:
            if hasattr(record, "metrics_records") and record.metrics_records:
                logger.debug(
                    f"Record {i} contains {len(record.metrics_records)} metric records"
                )
                for key, metric_record in record.metrics_records.items():
                    metrics_dict: MetricDict = dict(metric_record)  # type: ignore[assignment]
                    logger.debug(f"Metric key '{key}': {metrics_dict}")
                    num_examples_raw = metrics_dict.get(weighting_metric_name, 0)
                    num_examples = metric_to_float(num_examples_raw)

                    if num_examples > 0:
                        metrics_list.append((num_examples, metrics_dict))
                        logger.debug(f"Added {num_examples} examples from record {i}")
            else:
                logger.warning(f"Record {i} has no metrics_records attribute")
        except Exception as e:
            logger.error(f"Error processing record {i}: {e}", exc_info=True)

    total_examples = sum(num_examples for num_examples, _ in metrics_list)

    if total_examples == 0:
        logger.warning("No examples found for aggregation! Returning empty metrics.")
        return MetricRecord({})

    all_keys: set[str] = set()
    for _, metric_dict in metrics_list:
        all_keys.update(metric_dict.keys())

    all_keys.discard(weighting_metric_name)

    aggregated = MetricRecord()
    for key in all_keys:
        weighted_sum = 0.0
        for num_examples, metric_dict in metrics_list:
            metric_value_raw = metric_dict.get(key, 0.0)
            metric_value = metric_to_float(metric_value_raw)
            weighted_sum += num_examples * metric_value
        aggregated[key] = weighted_sum / total_examples

    if "train_loss" in aggregated:
        prom_metrics.server_aggregated_train_loss.labels(run_id=run_id).set(
            get_float_metric(aggregated, "train_loss")
        )
        prom_metrics.server_train_examples_total.labels(run_id=run_id).inc(total_examples)

    if "eval_loss" in aggregated:
        prom_metrics.server_aggregated_eval_loss.labels(run_id=run_id).set(
            get_float_metric(aggregated, "eval_loss")
        )
        prom_metrics.server_eval_examples_total.labels(run_id=run_id).inc(total_examples)

    if "f1" in aggregated:
        prom_metrics.server_aggregated_f1.labels(run_id=run_id).set(get_float_metric(aggregated, "f1"))

    if "precision" in aggregated:
        prom_metrics.server_aggregated_precision.labels(run_id=run_id).set(
            get_float_metric(aggregated, "precision")
        )

    if "recall" in aggregated:
        prom_metrics.server_aggregated_recall.labels(run_id=run_id).set(
            get_float_metric(aggregated, "recall")
        )

    logger.info(f"Aggregation completed: {total_examples} total examples")

    for i, (num_ex, metrics) in enumerate(metrics_list):
        logger.info(f"  Client {i}: {num_ex} examples - {metrics}")

    logger.info(f"Aggregated metrics: {dict(aggregated)}")

    return aggregated


@app.main()
def main(grid: Grid, context: Context) -> None:
    run_id = str(context.run_id)
    fraction_train = float(context.run_config["fraction-train"])
    num_rounds = int(context.run_config["num-server-rounds"])
    lr = float(context.run_config["lr"])

    prom_metrics.server_round_total.labels(run_id=run_id).set(num_rounds)
    logger.info(f"Federated Learning Run ID: {run_id}")
    logger.info(f"Federated Learning: {num_rounds} rounds planned")

    model_name = "neuralmind/bert-base-portuguese-cased"
    logger.info(f"Loading tokenizer: {model_name}")
    tokenizer = AutoTokenizer.from_pretrained(model_name)  # type: ignore[arg-type]

    logger.info("Initializing LeNER-BR dataset")
    dataset = LeNERDataset(
        tokenizer=tokenizer,  # type: ignore[arg-type]
        max_length=128,
        batch_size=4,
        train_test_split=0.2,
        random_seed=42,
    )
    logger.info(f"Dataset configured with {dataset.num_labels} labels")

    logger.info("Building global BERT model")
    model_wrapper = BERTForNER(
        model_name=model_name,
        num_labels=dataset.num_labels,
        node_id="server",
        label2id=dataset.label2id,
        id2label=dataset.id2label,
    )
    global_model = model_wrapper.build_model()

    total_params = sum(p.numel() for p in global_model.parameters())
    trainable_params = sum(
        p.numel() for p in global_model.parameters() if p.requires_grad
    )
    logger.info(
        f"Model parameters: {total_params:,} total, {trainable_params:,} trainable"
    )

    model_state = OrderedDict(global_model.state_dict())
    arrays = ArrayRecord(model_state)

    logger.info("Initializing FedAvg strategy with custom aggregation")
    strategy = FedAvg(
        fraction_train=fraction_train,
        evaluate_metrics_aggr_fn=lambda records, weighting_metric_name: weighted_average(
            records, weighting_metric_name, run_id
        ),
    )

    logger.info(f"Fraction of clients per round: {fraction_train}")

    result = None
    for round_num in range(1, num_rounds + 1):
        prom_metrics.server_round_current.labels(run_id=run_id).set(round_num)
        logger.info(f"=== Round {round_num}/{num_rounds} ===")

        with prom_metrics.MetricsTimer(prom_metrics.server_round_duration_seconds, labels={"run_id": run_id}):
            if round_num == 1:
                result = strategy.start(
                    grid=grid,
                    initial_arrays=arrays,
                    train_config=ConfigRecord({"lr": lr}),
                    num_rounds=1,
                )
            else:
                # Continue from previous result
                assert result is not None, "Result should be defined after first round"
                result = strategy.start(
                    grid=grid,
                    initial_arrays=result.arrays,
                    train_config=ConfigRecord({"lr": lr}),
                    num_rounds=1,
                )

    logger.info("Training completed! Saving final model...")

    assert result is not None, "Result should be defined after training rounds"
    state_dict = result.arrays.to_torch_state_dict()
    model_path = "final_model.pt"
    torch.save(state_dict, model_path)
    logger.info(f"Model saved to: {model_path}")

    signal.pause()
