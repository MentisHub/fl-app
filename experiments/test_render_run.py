import tempfile
import tomllib
import unittest
from pathlib import Path

from experiments.render_run import render


PLAN = Path(__file__).with_name("experiment-plan.toml")


class RenderRunTest(unittest.TestCase):
    def test_conditions_select_the_frozen_image_and_training_config(self) -> None:
        native = render(PLAN, "C0", "normal", 1)
        metrics = render(PLAN, "C2", "normal", 1)
        events = render(PLAN, "C1", "normal", 1)
        correlated = render(PLAN, "C3", "client-delay", 5)

        self.assertEqual(native["image"], metrics["image"])
        self.assertEqual(events["image"], correlated["image"])
        self.assertNotEqual(native["image"], events["image"])
        self.assertEqual(correlated["run_config"]["experiment-seed"], 2030)
        self.assertEqual(correlated["run_config"]["experiment-scenario"], "client_delay")
        self.assertEqual(correlated["run_config"]["delay-partition-id"], 1)
        self.assertEqual(
            correlated["run_config"]["experiment-id"],
            "flower-observability-v1-C3-client-delay-r05",
        )
        self.assertNotEqual(
            render(PLAN, "C2", "client-delay", 5)["run_config"]["experiment-id"],
            correlated["run_config"]["experiment-id"],
        )
        self.assertNotEqual(
            render(PLAN, "C3", "normal", 5)["run_config"]["experiment-id"],
            correlated["run_config"]["experiment-id"],
        )

    def test_mutable_image_tag_is_rejected(self) -> None:
        plan_text = PLAN.read_text(encoding="utf-8")
        pinned_native = tomllib.loads(plan_text)["images"]["native"]
        with tempfile.TemporaryDirectory() as directory:
            plan_path = Path(directory) / "plan.toml"
            plan_path.write_text(
                plan_text.replace(pinned_native, "mentishub/fl-app:latest"),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "full sha256 image ID"):
                render(plan_path, "C0", "normal", 1)
