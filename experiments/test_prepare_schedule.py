import hashlib
import unittest
from pathlib import Path

from experiments.prepare_schedule import prepare


PLAN = Path(__file__).with_name("experiment-plan.toml")


class PrepareScheduleTest(unittest.TestCase):
    def test_schedule_is_reproducible_paired_and_complete(self) -> None:
        schedule = prepare(PLAN)
        self.assertEqual(schedule, prepare(PLAN))
        cells = schedule["cells"]
        self.assertEqual(len(cells), 320)

        block_order = []
        for cell in cells:
            key = (cell["scenario"], cell["repetition"])
            if not block_order or block_order[-1] != key:
                block_order.append(key)
        self.assertEqual(len(block_order), 80)
        expected_order = sorted(
            block_order,
            key=lambda pair: hashlib.sha256(
                f"2026:{pair[0]}:{pair[1]}:pair".encode()
            ).digest(),
        )
        self.assertEqual(block_order, expected_order)
        groups = {}
        for cell in cells:
            groups.setdefault((cell["scenario"], cell["repetition"]), []).append(cell)

        self.assertEqual(len(groups), 80)
        for (scenario, repetition), pair in groups.items():
            self.assertEqual({cell["condition"] for cell in pair}, {"C0", "C1", "C2", "C3"})
            self.assertEqual({cell["seed"] for cell in pair}, {2025 + repetition})
            self.assertEqual({cell["order_within_pair"] for cell in pair}, {1, 2, 3, 4})
            self.assertEqual(
                {cell["experiment_id"] for cell in pair},
                {
                    f"flower-observability-v1-{condition}-{scenario}-r{repetition:02d}"
                    for condition in ("C0", "C1", "C2", "C3")
                },
            )


if __name__ == "__main__":
    unittest.main()
