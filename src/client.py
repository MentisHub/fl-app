from collections import OrderedDict
from typing import List

from flwr.client import Client, ClientApp, NumPyClient
from flwr.common import Context, NDArrays, Scalar
from numpy import ndarray
from torch import Tensor

from .config import DEVICE, NUM_EPOCHS
from .dataset import load_datasets
from .model import Net, test, train
from .telemetry import (
    MetricsTimer,
    client_eval_accuracy,
    client_eval_duration_seconds,
    client_eval_loss,
    client_train_accuracy,
    client_train_duration_seconds,
    client_train_loss,
)


class FlowerClient(NumPyClient):
    def __init__(self, net, trainloader, valloader, node_id: int):
        self.net = net
        self.trainloader = trainloader
        self.valloader = valloader
        self.node_id = node_id
        self.attributes = {"node_id": str(node_id)}

    def get_parameters(self, config):
        return get_parameters(self.net)

    def fit(self, parameters: NDArrays, config: dict[str, Scalar]) -> tuple[NDArrays, int, dict[str, Scalar]]:
        set_parameters(self.net, parameters)

        with MetricsTimer(client_train_duration_seconds, self.attributes):
            train_loss, train_accuracy = train(self.net, self.trainloader, epochs=NUM_EPOCHS, node_id=self.node_id)

        client_train_loss.set(float(train_loss), self.attributes)
        client_train_accuracy.set(float(train_accuracy), self.attributes)

        return get_parameters(self.net), len(self.trainloader), {
            "train_loss": float(train_loss),
            "train_accuracy": float(train_accuracy)
        }

    def evaluate(self, parameters, config):
        set_parameters(self.net, parameters)

        with MetricsTimer(client_eval_duration_seconds, self.attributes):
            loss, accuracy = test(self.net, self.valloader)

        client_eval_loss.set(float(loss), self.attributes)
        client_eval_accuracy.set(float(accuracy), self.attributes)

        return float(loss), len(self.valloader.dataset), {"accuracy": accuracy}

def set_parameters(net, parameters: List[ndarray]):
    params_dict = zip(net.state_dict().keys(), parameters)
    state_dict = OrderedDict({k: Tensor(v) for k, v in params_dict})

    net.load_state_dict(state_dict, strict=False)


def get_parameters(net) -> List[ndarray]:
    return [val.cpu().numpy() for _, val in net.state_dict().items()]

def client_fn(context: Context) -> Client:
    partition_id = context.node_config["partition-id"]

    net = Net().to(DEVICE)
    trainloader, valloader, _ = load_datasets(partition_id=int(partition_id))

    return FlowerClient(net, trainloader, valloader, node_id=context.node_id).to_client()

app = ClientApp(client_fn=client_fn)
