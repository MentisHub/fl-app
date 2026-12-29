import unittest

from src.telemetry import _ctx, set_metrics_context, set_metrics_scope


class MetricsScopeTest(unittest.TestCase):
    def test_scope_preserves_run_and_node_identity(self) -> None:
        set_metrics_context(
            {
                "flower_run_id": "42",
                "run_id": "42",
                "node_id": "7",
            }
        )

        set_metrics_scope(3, "fit")

        self.assertEqual(
            _ctx.get(),
            {
                "flower_run_id": "42",
                "run_id": "42",
                "node_id": "7",
                "server_round": "3",
                "phase": "fit",
            },
        )

    def test_scope_rejects_invalid_round_and_phase(self) -> None:
        with self.assertRaisesRegex(ValueError, "positive"):
            set_metrics_scope(0, "fit")
        with self.assertRaisesRegex(ValueError, "phase"):
            set_metrics_scope(1, "invalid")
