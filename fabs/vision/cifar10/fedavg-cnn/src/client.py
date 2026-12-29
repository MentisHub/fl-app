from collections import OrderedDict
import time

from flwr.client import Client, ClientApp, NumPyClient
from flwr.common import Context, NDArrays, Scalar
import torch
from torch import Tensor

from .experiment import ExperimentConfig
from .task import DEVICE, Net, load_data, test, train
from .telemetry import (
    MetricsTimer,
    client_eval_accuracy,
    client_eval_duration,
    client_eval_loss,
    client_train_accuracy,
    client_train_duration,
    client_train_loss,
    record_node_profile,
    set_metrics_enabled,
    set_metrics_context,
    set_metrics_scope,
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
        dataset: str,
        partition_alpha: float,
        experiment: ExperimentConfig,
    ) -> None:
        self.net = net
        self.partition_id = partition_id
        self.experiment = experiment
        self.num_epochs = num_epochs
        self.trainloader, self.valloader = load_data(
            partition_id,
            num_clients,
            batch_size,
            dataset=dataset,
            partition_alpha=partition_alpha,
            corrupt=(
                experiment.scenario == "label_corruption"
                and partition_id == experiment.corrupt_partition_id
            ),
            corrupt_label_fraction=experiment.corrupt_label_fraction,
            seed=experiment.seed,
        )

    def get_parameters(self, config: dict[str, Scalar]) -> NDArrays:
        return get_parameters(self.net)

    def fit(
        self, parameters: NDArrays, config: dict[str, Scalar]
    ) -> tuple[NDArrays, int, dict[str, Scalar]]:
        set_parameters(self.net, parameters)
        set_metrics_scope(_server_round(config), "fit")
        with MetricsTimer(client_train_duration):
            self._apply_fault("fit", config)
            loss, accuracy = train(self.net, self.trainloader, self.num_epochs)
        client_train_loss.set(float(loss))
        client_train_accuracy.set(float(accuracy))
        return (
            get_parameters(self.net),
            len(self.trainloader),
            {
                "train_loss": float(loss),
                "train_accuracy": float(accuracy),
            },
        )

    def evaluate(
        self, parameters: NDArrays, config: dict[str, Scalar]
    ) -> tuple[float, int, dict[str, Scalar]]:
        set_parameters(self.net, parameters)
        set_metrics_scope(_server_round(config), "evaluate")
        with MetricsTimer(client_eval_duration):
            self._apply_fault("evaluate", config)
            loss, accuracy = test(self.net, self.valloader)
        client_eval_loss.set(float(loss))
        client_eval_accuracy.set(float(accuracy))
        return float(loss), len(self.valloader.dataset), {"accuracy": float(accuracy)}

    def _apply_fault(self, phase: str, config: dict[str, Scalar]) -> None:
        server_round = config.get("server-round", 0)
        if isinstance(server_round, bool) or not isinstance(server_round, int):
            raise ValueError("server-round must be an integer")
        if self.experiment.fails_at(self.partition_id, phase, server_round):
            raise RuntimeError(
                f"Controlled {phase} failure for experiment {self.experiment.experiment_id}"
            )
        delay_seconds = self.experiment.delay_for(self.partition_id, phase)
        if delay_seconds:
            time.sleep(delay_seconds)


def client_fn(context: Context) -> Client:
    cfg = context.run_config
    partition_id = int(context.node_config["partition-id"])
    experiment = ExperimentConfig.from_run_config(cfg)
    torch.manual_seed(experiment.seed + partition_id)
    set_metrics_enabled(experiment.metrics_enabled)
    set_metrics_context(
        {
            "node_id": str(context.node_id),
            "run_id": str(context.run_id),
            "flower_run_id": str(context.run_id),
            **experiment.telemetry_attributes(),
        }
    )
    record_node_profile()

    net = Net().to(DEVICE)
    return FlowerClient(
        net=net,
        partition_id=partition_id,
        num_epochs=int(cfg["num-epochs"]),
        batch_size=int(cfg["batch-size"]),
        num_clients=int(cfg["num-clients"]),
        dataset=str(cfg["dataset"]),
        partition_alpha=float(cfg["partition-alpha"]),
        experiment=experiment,
    ).to_client()


def _server_round(config: dict[str, Scalar]) -> int:
    server_round = config.get("server-round", 0)
    if isinstance(server_round, bool) or not isinstance(server_round, int):
        raise ValueError("server-round must be an integer")
    if server_round <= 0:
        raise ValueError("server-round must be positive")
    return server_round


app = ClientApp(client_fn=client_fn)
