from collections import OrderedDict

import torch
from flwr.app import ArrayRecord, ConfigRecord, Context, MetricRecord, RecordDict
from flwr.serverapp import Grid, ServerApp
from flwr.serverapp.strategy import FedAvg
from transformers import AutoTokenizer

from src.models.bert_ner import BERTForNER
from src.data_loaders.lener import LeNERDataset
from src.utils.logger import setup_logger

logger = setup_logger("FL.Server")
app = ServerApp()


def weighted_average(
    records: list[RecordDict], weighting_metric_name: str
) -> MetricRecord:
    logger.debug(f"Received {len(records)} records for aggregation")
    logger.debug(f"Weighting metric: {weighting_metric_name}")

    metrics_list = []

    for i, record in enumerate(records):
        logger.debug(f"Processing record {i} (type: {type(record).__name__})")

        try:
            if hasattr(record, "metrics_records") and record.metrics_records:
                logger.debug(
                    f"Record {i} contains {len(record.metrics_records)} metric records"
                )
                for key, metric_record in record.metrics_records.items():
                    metrics_dict = dict(metric_record)
                    logger.debug(f"Metric key '{key}': {metrics_dict}")
                    num_examples = metrics_dict.get(weighting_metric_name, 0)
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

    all_keys = set()
    for _, metric_dict in metrics_list:
        all_keys.update(metric_dict.keys())

    all_keys.discard(weighting_metric_name)

    aggregated = MetricRecord()
    for key in all_keys:
        weighted_sum = sum(
            num_examples * metric_dict.get(key, 0.0)
            for num_examples, metric_dict in metrics_list
        )
        aggregated[key] = weighted_sum / total_examples

    logger.info(f"Aggregation completed: {total_examples} total examples")
    for i, (num_ex, metrics) in enumerate(metrics_list):
        logger.info(f"  Client {i}: {num_ex} examples - {metrics}")
    logger.info(f"Aggregated metrics: {dict(aggregated)}")

    return aggregated


@app.main()
def main(grid: Grid, context: Context) -> None:
    fraction_train = float(context.run_config["fraction-train"])
    num_rounds = int(context.run_config["num-server-rounds"])
    lr = float(context.run_config["lr"])

    model_name = "neuralmind/bert-base-portuguese-cased"
    logger.info(f"Loading tokenizer: {model_name}")
    tokenizer = AutoTokenizer.from_pretrained(model_name)

    logger.info("Initializing LeNER-BR dataset")
    dataset = LeNERDataset(
        tokenizer=tokenizer,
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
        evaluate_metrics_aggr_fn=weighted_average,
    )

    result = strategy.start(
        grid=grid,
        initial_arrays=arrays,
        train_config=ConfigRecord({"lr": lr}),
        num_rounds=num_rounds,
    )

    logger.info("Training completed! Saving final model...")

    state_dict = result.arrays.to_torch_state_dict()
    model_path = "final_model.pt"
    torch.save(state_dict, model_path)
    logger.info(f"Model saved to: {model_path}")
    logger.info("Server shutdown complete")
