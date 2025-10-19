from collections import OrderedDict
from typing import cast

import torch
from flwr.app import ArrayRecord, Context, Message, MetricRecord, RecordDict
from flwr.clientapp import ClientApp
from transformers import AutoTokenizer

from src.data_loaders.lener import LeNERDataset
from src.models.bert_ner import BERTForNER
from src.utils.logger import setup_logger

logger = setup_logger("FL.Client")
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

    logger.info(
        f"[Client {partition_id}] Preparing data partition {partition_id}/{num_partitions}"
    )
    data_split = dataset.prepare_client_data(partition_id, num_partitions)
    logger.info(f"[Client {partition_id}] Train samples: {len(data_split.train)}")
    logger.info(
        f"[Client {partition_id}] Validation samples: {len(data_split.validation)}"
    )

    trainloader, _, _ = dataset.create_dataloaders(data_split, shuffle_train=True)
    logger.info(f"[Client {partition_id}] Training batches: {len(trainloader)}")

    local_epochs = int(context.run_config["local-epochs"])
    lr = float(msg.content["config"]["lr"])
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
    num_partitions = int(context.node_config["num-partitions"])

    logger.info(f"[Client {partition_id}] Starting evaluation phase")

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
    logger.info(f"[Client {partition_id}] Validation batches: {len(valloader)}")

    logger.info(f"[Client {partition_id}] Running evaluation...")
    eval_metrics = model_wrapper.evaluate(valloader)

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
