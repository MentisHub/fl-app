import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from experiments.create_manifest import _evidence, build_manifest

PLAN = Path(__file__).with_name("experiment-plan.toml")
REPOSITORY = Path(__file__).resolve().parents[2]
IMAGE = "sha256:" + "a" * 64
LABELS = ["lab-a-01", "lab-a-02", "lab-a-03"]
DEPENDENCIES = {
    "torch": "2.11.0+cu128", "torchvision": "0.26.0+cu128",
    "cuda": "12.8", "cuda_available": True,
    "packages": {
        "flwr": "1.35.0", "flwr-datasets": "0.6.1",
        "opentelemetry-api": "1.45.0", "opentelemetry-sdk": "1.45.0",
        "opentelemetry-exporter-otlp-proto-http": "1.45.0",
    },
}


class CreateManifestTest(unittest.TestCase):
    def _reject_preparation(
        self, changed_node: dict, message: str, *, server_policy: bool = False,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            inventory = directory / "inventory.toml"
            inventory.write_text("\n".join(
                f'[nodes.{label}.images]\nnative = "{IMAGE}"' for label in LABELS
            ), encoding="utf-8")
            for label in LABELS:
                evidence = {
                    "profile_label": label,
                    "declared_images": {"native": IMAGE},
                    "supernode": {"status": "running", "image_id": IMAGE},
                    "runtime_dependency_installation": server_policy,
                    "preinstalled_dependencies": DEPENDENCIES,
                }
                if label == LABELS[-1]:
                    evidence.update(changed_node)
                (directory / f"{label}.json").write_text(json.dumps(evidence), encoding="utf-8")
            with patch("experiments.create_manifest._serverapp_image", return_value={
                "configured_ref": IMAGE, "image_id": IMAGE,
                "runtime_dependency_installation": server_policy,
                "preinstalled_dependencies": DEPENDENCIES,
            }):
                with self.assertRaisesRegex(ValueError, message):
                    build_manifest(
                        REPOSITORY, PLAN, inventory, directory, "C2", "normal", 1,
                        directory / "not-launched.fab", directory / "not-launched.json",
                    )

    # RF-EXP-07: one cold-install worker must block a sealed cohort before launch.
    def test_rejects_mixed_dependency_preparation_policies(self) -> None:
        self._reject_preparation(
            {"runtime_dependency_installation": True}, "dependency policy differs",
        )

    # RF-EXP-07: an image digest does not prove the effective PyTorch version.
    def test_rejects_runtime_version_drift_despite_matching_image(self) -> None:
        self._reject_preparation({"preinstalled_dependencies": {
            "torch": "2.14.1", "torchvision": "0.29.1", "cuda": "13.0",
            "cuda_available": True,
        }}, "invalid preinstalled dependency readiness")

    def test_rejects_uniformly_runtime_enabled_sealed_cohort(self) -> None:
        self._reject_preparation(
            {"runtime_dependency_installation": True},
            "sealed study requires preinstalled dependencies", server_policy=True,
        )

    def test_rejects_missing_non_torch_dependency_evidence(self) -> None:
        self._reject_preparation(
            {"preinstalled_dependencies": {
                key: value for key, value in DEPENDENCIES.items() if key != "packages"
            }}, "invalid preinstalled dependency readiness",
        )

    def test_rejects_gpu_worker_without_available_device(self) -> None:
        self._reject_preparation(
            {"preinstalled_dependencies": {**DEPENDENCIES, "cuda_available": False}},
            "invalid preinstalled dependency readiness",
        )

    def test_rejects_cpu_wheels_claiming_cuda_readiness(self) -> None:
        self._reject_preparation(
            {"preinstalled_dependencies": {
                **DEPENDENCIES, "torch": "2.11.0+cpu", "torchvision": "0.26.0+cpu",
            }}, "invalid preinstalled dependency readiness",
        )

    def test_manifest_fails_closed_without_deployed_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            with self.assertRaisesRegex(ValueError, "lab-a-01"):
                _evidence(REPOSITORY, Path(temporary_directory), ["lab-a-01"])

    def test_manifest_rejects_evidence_from_another_node(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            (directory / "lab-a-01.json").write_text(
                json.dumps({"profile_label": "lab-a-02"}), encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "does not match node lab-a-01"):
                _evidence(REPOSITORY, directory, ["lab-a-01"])
