from dataclasses import dataclass
from typing import Mapping

from flwr.common import Scalar


_CONDITIONS_WITH_METRICS = {"C2", "C3"}
_CONDITIONS = {"C0", "C1", "C2", "C3"}
_SCENARIOS = {"normal", "label_corruption", "client_delay", "client_failure"}
_FAILURE_PHASES = {"fit", "evaluate"}


def _integer(config: Mapping[str, Scalar], key: str, default: int) -> int:
    value = config.get(key, default)
    if isinstance(value, bool):
        raise ValueError(f"{key} must be an integer")
    # The Flower Scalar proto only carries `double`, so integer run-config
    # values arrive as floats and must be accepted when they are integral.
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"{key} must be an integer")
        return int(value)
    if not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    return value


def _number(config: Mapping[str, Scalar], key: str, default: float) -> float:
    value = config.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number")
    return float(value)


def _string(config: Mapping[str, Scalar], key: str, default: str) -> str:
    value = config.get(key, default)
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    return value


@dataclass(frozen=True)
class ExperimentConfig:
    experiment_id: str
    condition: str
    scenario: str
    seed: int
    corrupt_partition_id: int
    corrupt_label_fraction: float
    delay_partition_id: int
    fit_delay_seconds: float
    evaluate_delay_seconds: float
    failure_partition_id: int
    failure_phase: str
    failure_round: int

    @classmethod
    def from_run_config(cls, config: Mapping[str, Scalar]) -> "ExperimentConfig":
        result = cls(
            experiment_id=_string(config, "experiment-id", "manual"),
            condition=_string(config, "experiment-condition", "C3"),
            scenario=_string(config, "experiment-scenario", "label_corruption"),
            seed=_integer(config, "experiment-seed", 42),
            corrupt_partition_id=_integer(config, "corrupt-partition-id", 2),
            corrupt_label_fraction=_number(config, "corrupt-label-fraction", 1.0),
            delay_partition_id=_integer(config, "delay-partition-id", -1),
            fit_delay_seconds=_number(config, "fit-delay-seconds", 0.0),
            evaluate_delay_seconds=_number(config, "evaluate-delay-seconds", 0.0),
            failure_partition_id=_integer(config, "failure-partition-id", -1),
            failure_phase=_string(config, "failure-phase", "fit"),
            failure_round=_integer(config, "failure-round", 1),
        )
        result.validate()
        return result

    @property
    def metrics_enabled(self) -> bool:
        return self.condition in _CONDITIONS_WITH_METRICS

    def telemetry_attributes(self) -> dict[str, str]:
        return {
            "experiment.id": self.experiment_id,
            "experiment.condition": self.condition,
            "experiment.scenario": self.scenario,
            "experiment.seed": str(self.seed),
        }

    def delay_for(self, partition_id: int, phase: str) -> float:
        if self.scenario != "client_delay" or partition_id != self.delay_partition_id:
            return 0.0
        if phase == "fit":
            return self.fit_delay_seconds
        if phase == "evaluate":
            return self.evaluate_delay_seconds
        return 0.0

    def fails_at(self, partition_id: int, phase: str, server_round: int) -> bool:
        return (
            self.scenario == "client_failure"
            and partition_id == self.failure_partition_id
            and phase == self.failure_phase
            and server_round == self.failure_round
        )

    def validate(self) -> None:
        if not self.experiment_id:
            raise ValueError("experiment-id must not be empty")
        if self.condition not in _CONDITIONS:
            raise ValueError("experiment-condition must be one of C0, C1, C2, C3")
        if self.scenario not in _SCENARIOS:
            raise ValueError(
                "experiment-scenario must be normal, label_corruption, client_delay, or client_failure"
            )
        if self.seed < 0:
            raise ValueError("experiment-seed must be non-negative")
        if not 0.0 <= self.corrupt_label_fraction <= 1.0:
            raise ValueError("corrupt-label-fraction must be between 0 and 1")
        if self.fit_delay_seconds < 0 or self.evaluate_delay_seconds < 0:
            raise ValueError("delay values must be non-negative")
        if self.failure_phase not in _FAILURE_PHASES:
            raise ValueError("failure-phase must be fit or evaluate")
        if self.failure_round < 1:
            raise ValueError("failure-round must be greater than zero")
