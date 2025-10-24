from collections import OrderedDict
import os
import signal

import torch
from flwr.app import ArrayRecord, ConfigRecord, Context, MetricRecord, RecordDict
from flwr.common.typing import MetricRecordValues
from flwr.serverapp import Grid, ServerApp
from flwr.serverapp.strategy import FedAvg, DifferentialPrivacyClientSideAdaptiveClipping
from transformers import AutoTokenizer
from prometheus_client import start_http_server

from src.models.bert_ner import BERTForNER
from src.dataloaders.lener import LeNERDataset
from src.utils.structlog import configure_structlog, get_logger
from src.utils import metrics as prom_metrics
from src.utils.helpers import get_float_metric, metric_to_float

MetricDict = dict[str, MetricRecordValues]

configure_structlog()
logger = get_logger("server")
app = ServerApp()

metrics_port = int(os.getenv("PROMETHEUS_PORT", "8000"))
try:
    _ = start_http_server(port=metrics_port, addr="0.0.0.0")
    logger.info("metrics_endpoint_started", port=metrics_port, addr="0.0.0.0")
except OSError as e:
    logger.warning("metrics_endpoint_failed", port=metrics_port, error=str(e))


def weighted_average(
    records: list[RecordDict], weighting_metric_name: str, run_id: str
) -> MetricRecord:
    prom_metrics.server_clients_participated.labels(run_id=run_id).set(len(records))

    metrics_list: list[tuple[float, MetricDict]] = []

    for i, record in enumerate(records):
        try:
            if hasattr(record, "metrics_records") and record.metrics_records:
                for key, metric_record in record.metrics_records.items():
                    metrics_dict: MetricDict = dict(metric_record)  # type: ignore[assignment]
                    num_examples_raw = metrics_dict.get(weighting_metric_name, 0)
                    num_examples = metric_to_float(num_examples_raw)

                    if num_examples > 0:
                        metrics_list.append((num_examples, metrics_dict))
            else:
                logger.warning("record_missing_metrics", record_index=i, run_id=run_id)
        except Exception as e:
            logger.error("record_processing_failed", record_index=i, error=str(e), run_id=run_id)

    total_examples = sum(num_examples for num_examples, _ in metrics_list)

    if total_examples == 0:
        logger.warning("aggregation_no_examples", run_id=run_id)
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

    logger.info(
        "aggregation_completed",
        run_id=run_id,
        total_examples=total_examples,
        num_clients=len(metrics_list),
        train_loss=get_float_metric(aggregated, "train_loss") if "train_loss" in aggregated else None,
        eval_loss=get_float_metric(aggregated, "eval_loss") if "eval_loss" in aggregated else None,
        f1=get_float_metric(aggregated, "f1") if "f1" in aggregated else None,
        precision=get_float_metric(aggregated, "precision") if "precision" in aggregated else None,
        recall=get_float_metric(aggregated, "recall") if "recall" in aggregated else None,
    )

    return aggregated


@app.main()
def main(grid: Grid, context: Context) -> None:
    run_id = str(context.run_id)
    fraction_train = float(context.run_config["fraction-train"])
    num_rounds = int(context.run_config["num-server-rounds"])
    lr = float(context.run_config["lr"])

    prom_metrics.server_round_total.labels(run_id=run_id).set(num_rounds)

    model_name = "neuralmind/bert-base-portuguese-cased"
    tokenizer = AutoTokenizer.from_pretrained(model_name)  # type: ignore[arg-type]

    dataset = LeNERDataset(
        tokenizer=tokenizer,  # type: ignore[arg-type]
        max_length=128,
        batch_size=4,
        train_test_split=0.2,
        random_seed=42,
    )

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

    dp_noise_multiplier = float(os.getenv("DP_NOISE_MULTIPLIER", "0.1"))
    dp_clipping_norm = float(os.getenv("DP_CLIPPING_NORM", "1.0"))
    dp_num_sampled_clients = int(context.run_config.get("num-clients-per-round", 2))

    logger.info(
        "fl_server_initialized",
        run_id=run_id,
        num_rounds=num_rounds,
        fraction_train=fraction_train,
        learning_rate=lr,
        model=model_name,
        num_labels=dataset.num_labels,
        total_params=total_params,
        trainable_params=trainable_params,
        dp_noise_multiplier=dp_noise_multiplier,
        dp_clipping_norm=dp_clipping_norm,
        dp_num_sampled_clients=dp_num_sampled_clients,
    )

    model_state = OrderedDict(global_model.state_dict())
    arrays = ArrayRecord(model_state)

    base_strategy = FedAvg(
        fraction_train=fraction_train,
        evaluate_metrics_aggr_fn=lambda records, weighting_metric_name: weighted_average(
            records, weighting_metric_name, run_id
        ),
    )

    strategy = DifferentialPrivacyClientSideAdaptiveClipping(
        base_strategy,
        noise_multiplier=dp_noise_multiplier,
        clipping_norm=dp_clipping_norm,
        num_sampled_clients=dp_num_sampled_clients,
    )

    result = None
    for round_num in range(1, num_rounds + 1):
        prom_metrics.server_round_current.labels(run_id=run_id).set(round_num)
        logger.info("round_started", run_id=run_id, round=round_num, total_rounds=num_rounds)

        with prom_metrics.MetricsTimer(prom_metrics.server_round_duration_seconds, labels={"run_id": run_id}):
            if round_num == 1:
                result = strategy.start(
                    grid=grid,
                    initial_arrays=arrays,
                    train_config=ConfigRecord({"lr": lr}),
                    num_rounds=1,
                )
            else:
                assert result is not None, "Result should be defined after first round"
                result = strategy.start(
                    grid=grid,
                    initial_arrays=result.arrays,
                    train_config=ConfigRecord({"lr": lr}),
                    num_rounds=1,
                )

    assert result is not None, "Result should be defined after training rounds"
    state_dict = result.arrays.to_torch_state_dict()
    model_path = "final_model.pt"
    torch.save(state_dict, model_path)

    logger.info("training_completed", run_id=run_id, model_path=model_path)

    signal.pause()
