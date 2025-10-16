from collections import OrderedDict
from typing import cast

import torch
from flwr.app import ArrayRecord, Context, Message, MetricRecord, RecordDict
from flwr.clientapp import ClientApp

from src.data_loaders.cifar10 import CIFAR10Dataset
from src.models.cnn import CNNModel

app = ClientApp()


@app.train()
def train(msg: Message, context: Context):
    device = "cuda:0" if torch.cuda.is_available() else "cpu"

    model_wrapper = CNNModel(num_classes=10, device=device)

    arrays = cast(ArrayRecord, msg.content["arrays"])
    state_dict: OrderedDict[str, torch.Tensor] = arrays.to_torch_state_dict()
    model_wrapper.model = model_wrapper.build_model()
    _ = model_wrapper.model.load_state_dict(state_dict)

    partition_id = int(context.node_config["partition-id"])
    num_partitions = int(context.node_config["num-partitions"])

    dataset = CIFAR10Dataset(batch_size=32, train_test_split=0.2, random_seed=42)
    data_split = dataset.prepare_client_data(partition_id, num_partitions)
    trainloader, _, _ = dataset.create_dataloaders(data_split, shuffle_train=True)

    local_epochs = int(context.run_config["local-epochs"])
    lr = float(msg.content["config"]["lr"])
    optimizer = torch.optim.Adam(model_wrapper.model.parameters(), lr=lr)

    metrics = model_wrapper.train_epoch(trainloader, optimizer, epochs=local_epochs)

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
    model_wrapper = CNNModel(num_classes=10, device=device)

    arrays = cast(ArrayRecord, msg.content["arrays"])
    state_dict: OrderedDict[str, torch.Tensor] = arrays.to_torch_state_dict()
    model_wrapper.model = model_wrapper.build_model()
    model_wrapper.model.load_state_dict(state_dict)

    partition_id = int(context.node_config["partition-id"])
    num_partitions = int(context.node_config["num-partitions"])

    dataset = CIFAR10Dataset(batch_size=32, train_test_split=0.2, random_seed=42)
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
