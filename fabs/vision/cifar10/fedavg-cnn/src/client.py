from collections import OrderedDict

from flwr.client import Client, ClientApp, NumPyClient
from flwr.common import Context, NDArrays, Scalar
from torch import Tensor

from .task import DEVICE, Net, load_data, test, train
from .telemetry import (
    MetricsTimer,
    client_eval_accuracy,
    client_eval_duration,
    client_eval_loss,
    client_train_accuracy,
    client_train_duration,
    client_train_loss,
    set_metrics_context,
)


def get_parameters(net: Net) -> NDArrays:
    return [val.cpu().numpy() for _, val in net.state_dict().items()]


def set_parameters(net: Net, parameters: NDArrays) -> None:
    state_dict = OrderedDict(
        {k: Tensor(v) for k, v in zip(net.state_dict().keys(), parameters)}
    )
    net.load_state_dict(state_dict, strict=False)


class FlowerClient(NumPyClient):
    def __init__(
        self,
        net: Net,
        partition_id: int,
        num_epochs: int,
        batch_size: int,
        num_clients: int,
        corrupt: bool = False,
    ) -> None:
        self.net = net
        self.num_epochs = num_epochs
        self.trainloader, self.valloader = load_data(partition_id, num_clients, batch_size, corrupt)

    def get_parameters(self, config: dict[str, Scalar]) -> NDArrays:
        return get_parameters(self.net)

    def fit(
        self, parameters: NDArrays, config: dict[str, Scalar]
    ) -> tuple[NDArrays, int, dict[str, Scalar]]:
        set_parameters(self.net, parameters)
        with MetricsTimer(client_train_duration):
            loss, accuracy = train(self.net, self.trainloader, self.num_epochs)
        client_train_loss.set(float(loss))
        client_train_accuracy.set(float(accuracy))
        return get_parameters(self.net), len(self.trainloader), {
            "train_loss": float(loss),
            "train_accuracy": float(accuracy),
        }

    def evaluate(
        self, parameters: NDArrays, config: dict[str, Scalar]
    ) -> tuple[float, int, dict[str, Scalar]]:
        set_parameters(self.net, parameters)
        with MetricsTimer(client_eval_duration):
            loss, accuracy = test(self.net, self.valloader)
        client_eval_loss.set(float(loss))
        client_eval_accuracy.set(float(accuracy))
        return float(loss), len(self.valloader.dataset), {"accuracy": float(accuracy)}


def client_fn(context: Context) -> Client:
    cfg = context.run_config
    partition_id = int(context.node_config["partition-id"])
    set_metrics_context({"node_id": str(context.node_id), "run_id": str(context.run_id)})

    corrupt_partition_id = int(cfg.get("corrupt-partition-id", -1))
    corrupt = partition_id == corrupt_partition_id

    net = Net().to(DEVICE)
    return FlowerClient(
        net=net,
        partition_id=partition_id,
        num_epochs=int(cfg["num-epochs"]),
        batch_size=int(cfg["batch-size"]),
        num_clients=int(cfg["num-clients"]),
        corrupt=corrupt,
    ).to_client()


app = ClientApp(client_fn=client_fn)
