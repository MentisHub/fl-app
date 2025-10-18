from collections import OrderedDict

import torch
from flwr.app import ArrayRecord, ConfigRecord, Context, MetricRecord, RecordDict
from flwr.serverapp import Grid, ServerApp
from flwr.serverapp.strategy import FedAvg
from transformers import AutoTokenizer

from src.models.bert_ner import BERTForNER
from src.data_loaders.lener import LeNERDataset

app = ServerApp()


def weighted_average(
    records: list[RecordDict], weighting_metric_name: str
) -> MetricRecord:
    print(f"[AGGREGATION DEBUG] Received {len(records)} records")
    print(f"[AGGREGATION DEBUG] Weighting by: {weighting_metric_name}")

    metrics_list = []

    for i, record in enumerate(records):
        print(f"[AGGREGATION DEBUG] Processing record {i}: {type(record)}")

        try:
            if hasattr(record, "metrics_records") and record.metrics_records:
                print(
                    f"[AGGREGATION DEBUG] Record {i} has {len(record.metrics_records)} metric records"
                )
                for key, metric_record in record.metrics_records.items():
                    print(
                        f"[AGGREGATION DEBUG] Key: {key}, Type: {type(metric_record)}"
                    )
                    metrics_dict = dict(metric_record)
                    print(f"[AGGREGATION DEBUG] Metrics: {metrics_dict}")
                    num_examples = metrics_dict.get(weighting_metric_name, 0)
                    if num_examples > 0:
                        metrics_list.append((num_examples, metrics_dict))
            else:
                print(f"[AGGREGATION WARNING] Record {i} has no metrics_records!")
        except Exception as e:
            print(f"[AGGREGATION ERROR] Error processing record {i}: {e}")
            import traceback

            traceback.print_exc()

    total_examples = sum(num_examples for num_examples, _ in metrics_list)

    if total_examples == 0:
        print("[WARNING] No examples found for aggregation!")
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

    print(f"[AGGREGATION] Total examples: {total_examples}")
    print(f"[AGGREGATION] Individual client metrics:")
    for i, (num_ex, metrics) in enumerate(metrics_list):
        print(f"  Client {i}: {num_ex} examples - {metrics}")
    print(f"[AGGREGATION] Aggregated metrics: {aggregated}")

    return aggregated


@app.main()
def main(grid: Grid, context: Context) -> None:
    fraction_train = float(context.run_config["fraction-train"])
    num_rounds = int(context.run_config["num-server-rounds"])
    lr = float(context.run_config["lr"])

    model_name = "neuralmind/bert-base-portuguese-cased"
    tokenizer = AutoTokenizer.from_pretrained(model_name)

    dataset = LeNERDataset(
        tokenizer=tokenizer,
        max_length=128,
        batch_size=4,
        train_test_split=0.2,
        random_seed=42,
    )

    model_wrapper = BERTForNER(
        model_name=model_name,
        num_labels=dataset.num_labels,
        label2id=dataset.label2id,
        id2label=dataset.id2label,
    )
    global_model = model_wrapper.build_model()

    model_state = OrderedDict(global_model.state_dict())
    arrays = ArrayRecord(model_state)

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

    print("\nSaving final model to disk...")
    state_dict = result.arrays.to_torch_state_dict()
    torch.save(state_dict, "final_model.pt")
