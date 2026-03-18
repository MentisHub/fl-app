from typing import List, Optional, Tuple, Union

from flwr.common import (
    Context,
    FitRes,
    Metrics,
    Parameters,
    Scalar,
    ndarrays_to_parameters,
)
from flwr.server import ServerApp, ServerAppComponents, ServerConfig
from flwr.server.client_proxy import ClientProxy
from flwr.server.strategy import FedAvg

from .task import DEVICE, Net
from .telemetry import (
    MetricsTimer,
    server_aggregated_accuracy,
    server_aggregated_eval_loss,
    server_aggregated_train_loss,
    server_eval_examples_total,
    server_round_current,
    server_round_duration,
    server_train_examples_total,
    set_metrics_context,
)


class TelemetryFedAvg(FedAvg):
    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self._round_timer: Optional[MetricsTimer] = None

    def aggregate_fit(
        self,
        server_round: int,
        results: List[Tuple[ClientProxy, FitRes]],
        failures: List[Union[Tuple[ClientProxy, FitRes], BaseException]],
    ) -> Tuple[Optional[Parameters], dict[str, Scalar]]:
        if self._round_timer is None:
            self._round_timer = MetricsTimer(server_round_duration)
            self._round_timer.__enter__()

        server_round_current.set(server_round)
        server_train_examples_total.add(sum(r.num_examples for _, r in results))

        if results:
            total = sum(r.num_examples for _, r in results)
            losses = [
                float(r.metrics["train_loss"]) * r.num_examples
                for _, r in results
                if "train_loss" in r.metrics
            ]
            if losses and total > 0:
                server_aggregated_train_loss.set(sum(losses) / total)

        return super().aggregate_fit(server_round, results, failures)

    def aggregate_evaluate(
        self,
        server_round: int,
        results: List,
        failures: List,
    ) -> Tuple[Optional[float], dict[str, Scalar]]:
        server_eval_examples_total.add(sum(r.num_examples for _, r in results))

        if results:
            total = sum(r.num_examples for _, r in results)
            eval_losses = [r.loss * r.num_examples for _, r in results]
            accuracies = [
                float(r.metrics["accuracy"]) * r.num_examples
                for _, r in results
                if "accuracy" in r.metrics
            ]
            if eval_losses and total > 0:
                server_aggregated_eval_loss.set(sum(eval_losses) / total)
            if accuracies and total > 0:
                server_aggregated_accuracy.set(sum(accuracies) / total)

        result = super().aggregate_evaluate(server_round, results, failures)

        if self._round_timer is not None:
            self._round_timer.__exit__(None, None, None)
            self._round_timer = None

        return result


def _weighted_average(metrics: List[Tuple[int, Metrics]]) -> Metrics:
    total = sum(n for n, _ in metrics)
    return {"accuracy": sum(n * float(m["accuracy"]) for n, m in metrics) / total}


def _fit_weighted_average(metrics: List[Tuple[int, Metrics]]) -> Metrics:
    total = sum(n for n, _ in metrics)
    result: Metrics = {}
    if total == 0:
        return result
    for key in ("train_loss", "train_accuracy"):
        values = [(n, float(m[key])) for n, m in metrics if key in m]
        if values:
            result[key] = sum(n * v for n, v in values) / total
    return result


def server_fn(context: Context) -> ServerAppComponents:
    cfg = context.run_config
    set_metrics_context({"run_id": str(context.run_id)})
    num_rounds = int(cfg["num-rounds"])

    net = Net().to(DEVICE)
    initial_params = ndarrays_to_parameters(
        [val.cpu().numpy() for _, val in net.state_dict().items()]
    )

    strategy = TelemetryFedAvg(
        fraction_fit=float(cfg["fraction-fit"]),
        fraction_evaluate=float(cfg["fraction-evaluate"]),
        min_fit_clients=int(cfg["min-fit-clients"]),
        min_evaluate_clients=int(cfg["min-evaluate-clients"]),
        min_available_clients=int(cfg["min-available-clients"]),
        fit_metrics_aggregation_fn=_fit_weighted_average,
        evaluate_metrics_aggregation_fn=_weighted_average,
        initial_parameters=initial_params,
    )
    return ServerAppComponents(strategy=strategy, config=ServerConfig(num_rounds=num_rounds))


app = ServerApp(server_fn=server_fn)
