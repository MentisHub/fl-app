from typing import List, Tuple

from flwr.common import Context, Metrics, ndarrays_to_parameters
from flwr.server import ServerApp, ServerAppComponents, ServerConfig
from flwr.server.strategy import FedAvg

from .config import DEVICE
from .model import Net
from .telemetry import (
    MetricsTimer,
    server_aggregated_accuracy,
    server_aggregated_eval_loss,
    server_aggregated_train_loss,
    server_clients_participated,
    server_eval_examples_total,
    server_round_current,
    server_round_duration_seconds,
    server_round_total,
    server_train_examples_total,
)


class TelemetryFedAvg(FedAvg):
    def __init__(self, *args, num_rounds: int = 3, **kwargs):
        super().__init__(*args, **kwargs)
        self.num_rounds = num_rounds
        self.current_round = 0
        self.attributes = {"server": "main"}
        self.round_timer = None

        server_round_total.set(num_rounds, self.attributes)

    def aggregate_fit(self, server_round, results, failures):
        if self.round_timer is None or server_round != self.current_round:
            self.round_timer = MetricsTimer(server_round_duration_seconds, self.attributes)
            self.round_timer.__enter__()

        self.current_round = server_round
        server_round_current.set(server_round, self.attributes)

        num_clients = len(results)
        server_clients_participated.set(num_clients, self.attributes)

        total_train_examples = sum(fit_res.num_examples for _, fit_res in results)
        server_train_examples_total.add(total_train_examples, self.attributes)

        if results:
            train_losses: list[float] = [float(fit_res.metrics["train_loss"]) * fit_res.num_examples for _, fit_res in results if "train_loss" in fit_res.metrics]
            total_examples = sum(fit_res.num_examples for _, fit_res in results)

            if train_losses and total_examples > 0:
                avg_train_loss = sum(train_losses) / total_examples
                server_aggregated_train_loss.set(avg_train_loss, self.attributes)

        return super().aggregate_fit(server_round, results, failures)

    def aggregate_evaluate(self, server_round, results, failures):
        total_eval_examples = sum(eval_res.num_examples for _, eval_res in results)
        server_eval_examples_total.add(total_eval_examples, self.attributes)

        if results:
            eval_losses: list[float] = [eval_res.loss * eval_res.num_examples for _, eval_res in results]
            eval_accuracies: list[float] = [float(eval_res.metrics["accuracy"]) * eval_res.num_examples for _, eval_res in results if "accuracy" in eval_res.metrics]
            total_examples = sum(eval_res.num_examples for _, eval_res in results)

            if eval_losses and total_examples > 0:
                avg_eval_loss = sum(eval_losses) / total_examples
                server_aggregated_eval_loss.set(avg_eval_loss, self.attributes)

            if eval_accuracies and total_examples > 0:
                avg_accuracy = sum(eval_accuracies) / total_examples
                server_aggregated_accuracy.set(avg_accuracy, self.attributes)

        result = super().aggregate_evaluate(server_round, results, failures)

        if self.round_timer is not None:
            self.round_timer.__exit__(None, None, None)
            self.round_timer = None

        return result


def weighted_average(metrics: List[Tuple[int, Metrics]]) -> Metrics:
    accuracies = [float(num_examples * m["accuracy"]) for num_examples, m in metrics]
    examples = [num_examples for num_examples, _ in metrics]

    return {"accuracy": sum(accuracies) / sum(examples)}

def get_initial_parameters():
    net = Net().to(DEVICE)
    return [val.cpu().numpy() for _, val in net.state_dict().items()]

def server_fn(context: Context):
    initial_parameters = ndarrays_to_parameters(get_initial_parameters())
    num_rounds = 3

    strategy = TelemetryFedAvg(
        fraction_fit=1.0,
        fraction_evaluate=0.5,
        min_fit_clients=2,
        min_evaluate_clients=1,
        min_available_clients=2,
        evaluate_metrics_aggregation_fn=weighted_average,
        initial_parameters=initial_parameters,
        num_rounds=num_rounds
    )
    config = ServerConfig(num_rounds=num_rounds)
    return ServerAppComponents(strategy=strategy, config=config)

app = ServerApp(server_fn=server_fn)
