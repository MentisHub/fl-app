import unittest

from src.experiment import ExperimentConfig


class ExperimentConfigTest(unittest.TestCase):
    def test_metrics_are_enabled_only_for_metrics_conditions(self) -> None:
        native = ExperimentConfig.from_run_config(
            {
                "experiment-id": "pilot-01",
                "experiment-condition": "C0",
                "experiment-scenario": "normal",
            }
        )
        correlation = ExperimentConfig.from_run_config(
            {
                "experiment-id": "pilot-01",
                "experiment-condition": "C3",
                "experiment-scenario": "normal",
            }
        )

        self.assertFalse(native.metrics_enabled)
        self.assertTrue(correlation.metrics_enabled)

    def test_failure_is_limited_to_the_configured_client_phase_and_round(self) -> None:
        experiment = ExperimentConfig.from_run_config(
            {
                "experiment-id": "pilot-02",
                "experiment-condition": "C3",
                "experiment-scenario": "client_failure",
                "failure-partition-id": 2,
                "failure-phase": "fit",
                "failure-round": 3,
            }
        )

        self.assertTrue(experiment.fails_at(2, "fit", 3))
        self.assertFalse(experiment.fails_at(2, "evaluate", 3))
        self.assertFalse(experiment.fails_at(1, "fit", 3))
        self.assertFalse(experiment.fails_at(2, "fit", 2))
