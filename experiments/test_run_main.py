import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from experiments.prepare_schedule import prepare
from experiments.run_main import (
    _artifact_digest,
    _completed,
    _load_schedule,
    _record_invalid,
)


PLAN = Path(__file__).with_name("experiment-plan.toml")


class MainRunScheduleTest(unittest.TestCase):
    def test_schedule_is_bound_to_plan_and_exact_cell_count(self) -> None:
        schedule = prepare(PLAN)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "schedule.json"
            path.write_text(json.dumps(schedule), encoding="utf-8")
            loaded, digest = _load_schedule(path, PLAN)
            self.assertEqual(len(loaded["cells"]), 320)
            self.assertEqual(digest, hashlib.sha256(path.read_bytes()).hexdigest())

            altered = dict(schedule)
            altered["cells"] = schedule["cells"][:-1]
            path.write_text(json.dumps(altered), encoding="utf-8")
            with self.assertRaises(ValueError):
                _load_schedule(path, PLAN)

    def test_resume_requires_matching_schedule_and_archive_hashes(self) -> None:
        cell = {"experiment_id": "run-1"}
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            manifest = run / "manifest.json"
            metrics = run / "api-metrics.json"
            manifest.write_text("{}", encoding="utf-8")
            metrics.write_text('{"series":[]}', encoding="utf-8")
            schedule_hash = "a" * 64
            marker = {
                "schedule_sha256": schedule_hash,
                "experiment_id": "run-1",
                "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
                "metrics_sha256": hashlib.sha256(metrics.read_bytes()).hexdigest(),
                "artifacts_sha256": _artifact_digest(run),
            }
            marker_path = run / "main-validation.json"
            marker_path.write_text(json.dumps(marker), encoding="utf-8")
            self.assertTrue(_completed(run, cell, schedule_hash))

            metrics.write_text('{"series":[1]}', encoding="utf-8")
            self.assertFalse(_completed(run, cell, schedule_hash))
            self.assertFalse(_completed(run, cell, "b" * 64))

    def test_invalid_attempt_is_recorded_without_raw_error_details(self) -> None:
        cell = {
            "condition": "C3",
            "scenario": "normal",
            "seed": 2026,
            "repetition": 1,
            "experiment_id": "run-1",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ledger = root / "invalid-runs.jsonl"
            run_dir = root / "run-1"
            _record_invalid(ledger, run_dir, cell, RuntimeError("/private/path"))
            record = json.loads(ledger.read_text(encoding="utf-8"))
            self.assertEqual(record["status"], "invalid-main-run")
            self.assertEqual(record["artifact_dir"], "run-1")
            self.assertNotIn("private", ledger.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
