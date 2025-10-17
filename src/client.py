from collections import OrderedDict
from typing import cast

import torch
from flwr.app import ArrayRecord, Context, Message, MetricRecord, RecordDict
from flwr.clientapp import ClientApp
from transformers import AutoTokenizer

from src.data_loaders.lener import LeNERDataset
from src.models.bert_ner import BERTForNER

app = ClientApp()


@app.train()
def train(msg: Message, context: Context):
    device = "cuda:0" if torch.cuda.is_available() else "cpu"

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
        device=device,
    )

    arrays = cast(ArrayRecord, msg.content["arrays"])
    state_dict: OrderedDict[str, torch.Tensor] = arrays.to_torch_state_dict()
    model_wrapper.model = model_wrapper.build_model()
    _ = model_wrapper.model.load_state_dict(state_dict)

    partition_id = int(context.node_config["partition-id"])
    num_partitions = int(context.node_config["num-partitions"])

    print(f"\n[CLIENT {partition_id}] Preparing data...")
    data_split = dataset.prepare_client_data(partition_id, num_partitions)
    print(f"[CLIENT {partition_id}] Train size: {len(data_split.train)}")
    print(f"[CLIENT {partition_id}] Validation size: {len(data_split.validation)}")

    trainloader, _, _ = dataset.create_dataloaders(data_split, shuffle_train=True)
    print(f"[CLIENT {partition_id}] Number of training batches: {len(trainloader)}")

    local_epochs = int(context.run_config["local-epochs"])
    lr = float(msg.content["config"]["lr"])
    print(f"[CLIENT {partition_id}] Training with lr={lr}, epochs={local_epochs}")

    optimizer = torch.optim.AdamW(
        model_wrapper.model.parameters(),
        lr=lr,
        weight_decay=0.01,
    )

    print(f"[CLIENT {partition_id}] Starting training...")
    metrics = model_wrapper.train_epoch(trainloader, optimizer, epochs=local_epochs)
    print(f"[CLIENT {partition_id}] Training completed!")
    print(f"[CLIENT {partition_id}] Loss: {metrics.loss:.4f}, Examples: {metrics.num_examples}")
    if metrics.additional_metrics:
        print(f"[CLIENT {partition_id}] Metrics: {metrics.additional_metrics}")

    model_state = OrderedDict(model_wrapper.model.state_dict())
    model_record = ArrayRecord(model_state)

    response_metrics = {
        "train_loss": metrics.loss,
        "num-examples": metrics.num_examples,
    }
    if metrics.additional_metrics:
        response_metrics.update(metrics.additional_metrics)

    metric_record = MetricRecord(response_metrics)
    content = RecordDict({"arrays": model_record, "metrics": metric_record})
    return Message(content=content, reply_to=msg)


@app.evaluate()
def evaluate(msg: Message, context: Context):
    device = "cuda:0" if torch.cuda.is_available() else "cpu"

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
        device=device,
    )

    arrays = cast(ArrayRecord, msg.content["arrays"])
    state_dict: OrderedDict[str, torch.Tensor] = arrays.to_torch_state_dict()
    model_wrapper.model = model_wrapper.build_model()
    model_wrapper.model.load_state_dict(state_dict)

    partition_id = int(context.node_config["partition-id"])
    num_partitions = int(context.node_config["num-partitions"])

    data_split = dataset.prepare_client_data(partition_id, num_partitions)
    _, valloader, _ = dataset.create_dataloaders(data_split, shuffle_train=False)

    eval_metrics = model_wrapper.evaluate(valloader)

    response_metrics = {
        "eval_loss": eval_metrics.loss,
        "eval_acc": eval_metrics.accuracy,
        "num-examples": eval_metrics.num_examples,
    }
    if eval_metrics.additional_metrics:
        response_metrics.update(eval_metrics.additional_metrics)

    metric_record = MetricRecord(response_metrics)
    content = RecordDict({"metrics": metric_record})
    return Message(content=content, reply_to=msg)
