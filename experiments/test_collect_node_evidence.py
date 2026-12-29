import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from experiments.collect_node_evidence import build_evidence

NATIVE = "sha256:" + "a" * 64
OBSERVABILITY = "sha256:" + "b" * 64


def _fake_docker(binary_dir: Path, calls: Path, missing_image: str = "") -> None:
    docker = binary_dir / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "$DOCKER_CALLS"\n'
        'if [ "$1" = "image" ] && [ "$2" = "inspect" ]; then\n'
        '  if [ -n "$MISSING_IMAGE" ] && [ "$3" = "$MISSING_IMAGE" ]; then exit 1; fi\n'
        "  exit 0\n"
        "fi\n"
        'if [ "$1" = "container" ] && [ "$2" = "inspect" ] && [ "$3" = "--format" ]; then\n'
        "  case \"$4\" in\n"
        "    '{{.State.Status}}') printf 'running\\n' ;;\n"
        "    '{{.Image}}') printf '%s\\n' \"$SUPERNODE_IMAGE\" ;;\n"
        "  esac\n"
        "  exit 0\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    calls.write_text("", encoding="utf-8")


def _environment_file(directory: Path) -> Path:
    path = directory / "supernode.env"
    path.write_text(
        "\n".join(
            [
                'SUPERNODE_NAME="supernode-lab-a-01"',
                f'FL_APP_IMAGE="{NATIVE}"',
                'IMAGE_PULL_POLICY="never"',
                'SUPERNODE_NETWORK="mentishub-network"',
                'SUPERNODE_CERT_VOLUME="client-1-certs"',
                'SUPERLINK_ADDRESS="superlink:9092"',
                'PARTITION_ID="0"',
                'GPU_RUNTIME="none"',
                'OTEL_EXPORTER_OTLP_ENDPOINT="coordinator:4318"',
                'NODE_AGENT_INTERVAL_SECONDS="5"',
                'NODE_PSK="local-test-value"',
            ]
        ),
        encoding="utf-8",
    )
    return path


class NodeEvidenceTest(unittest.TestCase):

    def test_preflight_fails_when_a_declared_image_is_absent(self) -> None:
        repository_root = Path(__file__).resolve().parent.parent
        agent = repository_root / "experiments" / "node_agent.sh"

        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary = Path(temporary_directory)
            binary_dir = temporary / "bin"
            binary_dir.mkdir()
            calls = temporary / "docker-calls"
            _fake_docker(binary_dir, calls)
            environment_file = _environment_file(temporary)
            result = subprocess.run(
                [
                    str(agent),
                    "--environment-file",
                    str(environment_file),
                    "--profile-label",
                    "lab-a-01",
                    "--expected-image",
                    f"observability={OBSERVABILITY}",
                    "preflight",
                ],
                check=False,
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "PATH": f"{binary_dir}:{os.environ['PATH']}",
                    "DOCKER_CALLS": str(calls),
                    "SUPERNODE_IMAGE": OBSERVABILITY,
                    "MISSING_IMAGE": OBSERVABILITY,
                },
            )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"declared observability image {OBSERVABILITY} is not present", result.stderr)

    def test_expected_image_rejects_other_actions_and_bad_references(self) -> None:
        repository_root = Path(__file__).resolve().parent.parent
        agent = repository_root / "experiments" / "node_agent.sh"

        with tempfile.TemporaryDirectory() as temporary_directory:
            environment_file = _environment_file(Path(temporary_directory))
            unrelated = subprocess.run(
                [
                    str(agent),
                    "--environment-file",
                    str(environment_file),
                    "--expected-image",
                    f"native={NATIVE}",
                    "status",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            malformed = subprocess.run(
                [
                    str(agent),
                    "--environment-file",
                    str(environment_file),
                    "--profile-label",
                    "lab-a-01",
                    "--expected-image",
                    "latest",
                    "preflight",
                ],
                check=False,
                capture_output=True,
                text=True,
            )

        self.assertEqual(unrelated.returncode, 64)
        self.assertIn("only valid with preflight", unrelated.stderr)
        self.assertEqual(malformed.returncode, 64)
        self.assertIn("observability=<sha256 image ID>", malformed.stderr)

    def test_evidence_builder_rejects_unknown_roles_and_labels(self) -> None:
        script_paths = [Path(__file__)]
        with self.assertRaises(ValueError):
            build_evidence("Lab User", {}, script_paths, {}, None, None, None)
        with self.assertRaises(ValueError):
            build_evidence(
                "lab-a-01", {"metrics": NATIVE}, script_paths, {}, None, None, None
            )
        with self.assertRaises(ValueError):
            build_evidence(
                "lab-a-01",
                {"native": "mentishub/fl-app:latest"},
                script_paths,
                {},
                None,
                None,
                None,
            )
