from collections import OrderedDict
from typing import cast
import time
import os

import torch
from flwr.app import ArrayRecord, Context, Message, MetricRecord, RecordDict
from flwr.clientapp import ClientApp
from transformers import AutoTokenizer
from prometheus_client import start_http_server

from src.data_loaders.lener import LeNERDataset
from src.models.bert_ner import BERTForNER
from src.utils.logger import setup_logger
from src.utils import metrics as prom_metrics

logger = setup_logger("FL.Client")
app = ClientApp()

metrics_port = int(os.getenv("PROMETHEUS_PORT", "8001"))
try:
    start_http_server(port=metrics_port, addr="0.0.0.0")
    logger.info(
        f"Prometheus metrics endpoint started at http://0.0.0.0:{metrics_port}/metrics"
    )
except OSError as e:
    logger.warning(f"Could not start metrics endpoint on port {metrics_port}: {e}")


@app.train()
def train(msg: Message, context: Context):
    partition_id = int(context.node_config["partition-id"])
    client_id = str(partition_id)

    prom_metrics.client_info.labels(client_id=client_id).info(
        {
            "partition_id": str(partition_id),
            "phase": "train",
        }
    )

    start_time = time.time()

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

    prom_metrics.client_batch_size.labels(client_id=client_id).set(4)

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

    num_partitions = int(context.node_config["num-partitions"])

    logger.info(
        f"[Client {partition_id}] Preparing data partition {partition_id}/{num_partitions}"
    )
    data_split = dataset.prepare_client_data(partition_id, num_partitions)

    train_samples = len(data_split.train)
    prom_metrics.client_train_examples_total.labels(client_id=client_id).set(
        train_samples
    )

    logger.info(f"[Client {partition_id}] Train samples: {train_samples}")
    logger.info(
        f"[Client {partition_id}] Validation samples: {len(data_split.validation)}"
    )

    trainloader, _, _ = dataset.create_dataloaders(data_split, shuffle_train=True)
    total_batches = len(trainloader)
    prom_metrics.client_total_batches.labels(client_id=client_id, phase="train").set(
        total_batches
    )

    logger.info(f"[Client {partition_id}] Training batches: {total_batches}")

    local_epochs = int(context.run_config["local-epochs"])
    lr = float(msg.content["config"]["lr"])

    prom_metrics.client_total_epochs.labels(client_id=client_id).set(local_epochs)
    prom_metrics.client_learning_rate.labels(client_id=client_id).set(lr)

    logger.info(
        f"[Client {partition_id}] Hyperparameters: lr={lr}, epochs={local_epochs}"
    )

    optimizer = torch.optim.AdamW(
        model_wrapper.model.parameters(),
        lr=lr,
        weight_decay=0.01,
    )

    logger.info(f"[Client {partition_id}] Starting local training...")
    metrics = model_wrapper.train_epoch(trainloader, optimizer, epochs=local_epochs)

    train_duration = time.time() - start_time
    prom_metrics.client_train_duration_seconds.labels(client_id=client_id).observe(
        train_duration
    )
    prom_metrics.client_train_loss.labels(client_id=client_id).set(metrics.loss)

    if metrics.additional_metrics:
        if "f1" in metrics.additional_metrics:
            prom_metrics.client_train_f1.labels(client_id=client_id).set(
                metrics.additional_metrics["f1"]
            )
        if "precision" in metrics.additional_metrics:
            prom_metrics.client_train_precision.labels(client_id=client_id).set(
                metrics.additional_metrics["precision"]
            )
        if "recall" in metrics.additional_metrics:
            prom_metrics.client_train_recall.labels(client_id=client_id).set(
                metrics.additional_metrics["recall"]
            )

    logger.info(f"[Client {partition_id}] Training completed!")
    logger.info(f"[Client {partition_id}] Loss: {metrics.loss:.4f}")
    logger.info(f"[Client {partition_id}] Processed {metrics.num_examples} examples")

    if metrics.additional_metrics:
        for key, value in metrics.additional_metrics.items():
            logger.info(f"[Client {partition_id}] {key}: {value:.4f}")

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
    partition_id = int(context.node_config["partition-id"])
    client_id = str(partition_id)
    num_partitions = int(context.node_config["num-partitions"])

    prom_metrics.client_info.labels(client_id=client_id).info(
        {
            "partition_id": str(partition_id),
            "phase": "eval",
        }
    )

    logger.info(f"[Client {partition_id}] Starting evaluation phase")

    start_time = time.time()

    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    logger.debug(f"[Client {partition_id}] Using device: {device}")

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

    logger.debug(f"[Client {partition_id}] Loading global model state for evaluation")

    arrays = cast(ArrayRecord, msg.content["arrays"])
    state_dict: OrderedDict[str, torch.Tensor] = arrays.to_torch_state_dict()
    model_wrapper.model = model_wrapper.build_model()
    _ = model_wrapper.model.load_state_dict(state_dict)

    logger.info(f"[Client {partition_id}] Preparing validation data")
    data_split = dataset.prepare_client_data(partition_id, num_partitions)
    _, valloader, _ = dataset.create_dataloaders(data_split, shuffle_train=False)

    val_batches = len(valloader)
    prom_metrics.client_total_batches.labels(client_id=client_id, phase="eval").set(
        val_batches
    )

    logger.info(f"[Client {partition_id}] Validation batches: {val_batches}")

    logger.info(f"[Client {partition_id}] Running evaluation...")
    eval_metrics = model_wrapper.evaluate(valloader)

    eval_duration = time.time() - start_time
    prom_metrics.client_eval_duration_seconds.labels(client_id=client_id).observe(
        eval_duration
    )

    prom_metrics.client_eval_loss.labels(client_id=client_id).set(eval_metrics.loss)
    prom_metrics.client_eval_accuracy.labels(client_id=client_id).set(
        eval_metrics.accuracy
    )
    prom_metrics.client_eval_examples_total.labels(client_id=client_id).set(
        eval_metrics.num_examples
    )

    if eval_metrics.additional_metrics:
        if "f1" in eval_metrics.additional_metrics:
            prom_metrics.client_eval_f1.labels(client_id=client_id).set(
                eval_metrics.additional_metrics["f1"]
            )
        if "precision" in eval_metrics.additional_metrics:
            prom_metrics.client_eval_precision.labels(client_id=client_id).set(
                eval_metrics.additional_metrics["precision"]
            )
        if "recall" in eval_metrics.additional_metrics:
            prom_metrics.client_eval_recall.labels(client_id=client_id).set(
                eval_metrics.additional_metrics["recall"]
            )

    logger.info(f"[Client {partition_id}] Evaluation completed!")
    logger.info(f"[Client {partition_id}] Loss: {eval_metrics.loss:.4f}")
    logger.info(f"[Client {partition_id}] Accuracy: {eval_metrics.accuracy:.4f}")
    logger.info(
        f"[Client {partition_id}] Evaluated {eval_metrics.num_examples} examples"
    )

    if eval_metrics.additional_metrics:
        for key, value in eval_metrics.additional_metrics.items():
            logger.info(f"[Client {partition_id}] {key}: {value:.4f}")

    response_metrics = {
        "eval_loss": eval_metrics.loss,
        "eval_acc": eval_metrics.accuracy,
        "num-examples": eval_metrics.num_examples,
    }
    if eval_metrics.additional_metrics:
        response_metrics.update(eval_metrics.additional_metrics)

    metric_record = MetricRecord(response_metrics)
    content = RecordDict({"metrics": metric_record})

    logger.info(f"[Client {partition_id}] Sending evaluation results to server")
    return Message(content=content, reply_to=msg)
