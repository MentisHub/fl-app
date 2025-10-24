from collections import OrderedDict
from typing import cast
import time
import os

import torch
from flwr.app import ArrayRecord, Context, Message, MetricRecord, RecordDict
from flwr.clientapp import ClientApp
from flwr.clientapp.mod import LocalDpMod, fixedclipping_mod
from transformers import AutoTokenizer
from prometheus_client import start_http_server

from src.dataloaders.lener import LeNERDataset
from src.models.bert_ner import BERTForNER
from src.utils.structlog import get_logger
from src.utils import metrics as prom_metrics
from src.utils.helpers import config_to_float


logger = get_logger("client")

DP_CLIPPING_NORM = float(os.getenv("DP_CLIPPING_NORM", "1.0"))
DP_SENSITIVITY = float(os.getenv("DP_SENSITIVITY", "1.0"))
DP_EPSILON = float(os.getenv("DP_EPSILON", "0.5"))
DP_DELTA = float(os.getenv("DP_DELTA", "1e-5"))

local_dp = LocalDpMod(
    clipping_norm=DP_CLIPPING_NORM,
    sensitivity=DP_SENSITIVITY,
    epsilon=DP_EPSILON,
    delta=DP_DELTA,
)

app = ClientApp(mods=[fixedclipping_mod, local_dp])

metrics_port = int(os.getenv("PROMETHEUS_PORT", "8001"))
try:
    _ = start_http_server(port=metrics_port, addr="0.0.0.0")
    logger.info("metrics_endpoint_started", port=metrics_port, addr="0.0.0.0")
except OSError as e:
    logger.warning("metrics_endpoint_failed", port=metrics_port, error=str(e))


@app.train()
def train(msg: Message, context: Context):
    partition_id = int(context.node_config["partition-id"])
    node_id = str(context.node_id)
    run_id = str(context.run_id)
    num_partitions = int(context.node_config["num-partitions"])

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

    model_wrapper = BERTForNER(
        model_name=model_name,
        num_labels=dataset.num_labels,
        label2id=dataset.label2id,
        id2label=dataset.id2label,
        device=device,
        node_id=node_id,
        run_id=run_id,
    )

    arrays = cast(ArrayRecord, msg.content["arrays"])
    state_dict: OrderedDict[str, torch.Tensor] = arrays.to_torch_state_dict()
    model_wrapper.model = model_wrapper.build_model()
    _ = model_wrapper.model.load_state_dict(state_dict)

    data_split = dataset.prepare_client_data(partition_id, num_partitions)
    train_samples = len(data_split.train)

    prom_metrics.client_train_examples_total.labels(run_id=run_id, client_id=node_id).set(train_samples)

    trainloader, _, _ = dataset.create_dataloaders(data_split, shuffle_train=True)

    local_epochs = int(context.run_config["local-epochs"])
    lr_value = msg.content["config"]["lr"]
    lr = config_to_float(lr_value) if not isinstance(lr_value, ArrayRecord) else 5e-5  # type: ignore[arg-type]

    max_batches = None
    if "max-batches" in context.run_config:
        max_batches = int(context.run_config["max-batches"])

    logger.info(
        "training_started",
        client_id=node_id,
        run_id=run_id,
        partition=partition_id + 1,
        total_partitions=num_partitions,
        train_samples=train_samples,
        validation_samples=len(data_split.validation),
        device=device,
        learning_rate=lr,
        local_epochs=local_epochs,
        max_batches=max_batches,
    )

    optimizer = torch.optim.AdamW(
        model_wrapper.model.parameters(),
        lr=lr,
        weight_decay=0.01,
    )

    metrics = model_wrapper.train_epoch(trainloader, optimizer, epochs=local_epochs, max_batches=max_batches)

    train_duration = time.time() - start_time
    prom_metrics.client_train_duration_seconds.labels(run_id=run_id, client_id=node_id).observe(train_duration)
    prom_metrics.client_train_loss.labels(run_id=run_id, client_id=node_id).set(metrics.loss)

    if metrics.additional_metrics:
        if "f1" in metrics.additional_metrics:
            prom_metrics.client_train_f1.labels(run_id=run_id, client_id=node_id).set(
                metrics.additional_metrics["f1"]
            )
        if "precision" in metrics.additional_metrics:
            prom_metrics.client_train_precision.labels(run_id=run_id, client_id=node_id).set(
                metrics.additional_metrics["precision"]
            )
        if "recall" in metrics.additional_metrics:
            prom_metrics.client_train_recall.labels(run_id=run_id, client_id=node_id).set(
                metrics.additional_metrics["recall"]
            )

    logger.info(
        "training_completed",
        client_id=node_id,
        run_id=run_id,
        loss=metrics.loss,
        num_examples=metrics.num_examples,
        duration_seconds=train_duration,
        f1=metrics.additional_metrics.get("f1") if metrics.additional_metrics else None,
        precision=metrics.additional_metrics.get("precision") if metrics.additional_metrics else None,
        recall=metrics.additional_metrics.get("recall") if metrics.additional_metrics else None,
    )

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
    node_id = str(context.node_id)
    run_id = str(context.run_id)
    num_partitions = int(context.node_config["num-partitions"])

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

    model_wrapper = BERTForNER(
        model_name=model_name,
        num_labels=dataset.num_labels,
        label2id=dataset.label2id,
        id2label=dataset.id2label,
        device=device,
        node_id=node_id,
        run_id=run_id,
    )

    arrays = cast(ArrayRecord, msg.content["arrays"])
    state_dict: OrderedDict[str, torch.Tensor] = arrays.to_torch_state_dict()
    model_wrapper.model = model_wrapper.build_model()
    _ = model_wrapper.model.load_state_dict(state_dict)

    data_split = dataset.prepare_client_data(partition_id, num_partitions)
    _, valloader, _ = dataset.create_dataloaders(data_split, shuffle_train=False)

    logger.info(
        "evaluation_started",
        client_id=node_id,
        run_id=run_id,
        partition=partition_id + 1,
        validation_samples=len(data_split.validation),
        device=device,
    )

    eval_metrics = model_wrapper.evaluate(valloader)

    eval_duration = time.time() - start_time
    prom_metrics.client_eval_duration_seconds.labels(run_id=run_id, client_id=node_id).observe(eval_duration)
    prom_metrics.client_eval_loss.labels(run_id=run_id, client_id=node_id).set(eval_metrics.loss)
    prom_metrics.client_eval_accuracy.labels(run_id=run_id, client_id=node_id).set(eval_metrics.accuracy)
    prom_metrics.client_eval_examples_total.labels(run_id=run_id, client_id=node_id).set(eval_metrics.num_examples)

    if eval_metrics.additional_metrics:
        if "f1" in eval_metrics.additional_metrics:
            prom_metrics.client_eval_f1.labels(run_id=run_id, client_id=node_id).set(
                eval_metrics.additional_metrics["f1"]
            )
        if "precision" in eval_metrics.additional_metrics:
            prom_metrics.client_eval_precision.labels(run_id=run_id, client_id=node_id).set(
                eval_metrics.additional_metrics["precision"]
            )
        if "recall" in eval_metrics.additional_metrics:
            prom_metrics.client_eval_recall.labels(run_id=run_id, client_id=node_id).set(
                eval_metrics.additional_metrics["recall"]
            )

    logger.info(
        "evaluation_completed",
        client_id=node_id,
        run_id=run_id,
        loss=eval_metrics.loss,
        accuracy=eval_metrics.accuracy,
        num_examples=eval_metrics.num_examples,
        duration_seconds=eval_duration,
        f1=eval_metrics.additional_metrics.get("f1") if eval_metrics.additional_metrics else None,
        precision=eval_metrics.additional_metrics.get("precision") if eval_metrics.additional_metrics else None,
        recall=eval_metrics.additional_metrics.get("recall") if eval_metrics.additional_metrics else None,
    )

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
