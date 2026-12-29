import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class NodeAgentTest(unittest.TestCase):
    def test_profile_captures_node_resources_without_reading_environment_file(self) -> None:
        repository_root = Path(__file__).resolve().parent.parent

        with tempfile.TemporaryDirectory() as temporary_directory:
            experiments = Path(temporary_directory) / "experiments"
            experiments.mkdir()
            shutil.copy2(repository_root / "experiments" / "node_agent.sh", experiments)
            shutil.copy2(
                repository_root / "experiments" / "collect_node_profile.py",
                experiments,
            )
            result = subprocess.run(
                [
                    "bash",
                    str(experiments / "node_agent.sh"),
                    "profile",
                    "--profile-label",
                    "lab-a-02",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            profile = json.loads(
                (
                    experiments / "manifest-fragments" / "lab-a-02.json"
                ).read_text(encoding="utf-8")
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(profile["profile_label"], "lab-a-02")
        self.assertIn("logical_cpu_count", profile["resources"])
        self.assertNotIn("hostname", profile)
        self.assertNotIn("user", profile)

    def test_replace_stops_only_the_configured_node_and_uses_pinned_image(self) -> None:
        repository_root = Path(__file__).resolve().parent.parent
        agent = repository_root / "experiments" / "node_agent.sh"

        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary = Path(temporary_directory)
            binary_dir = temporary / "bin"
            binary_dir.mkdir()
            docker_calls = temporary / "docker-calls"
            fake_docker = binary_dir / "docker"
            fake_docker.write_text(
                "#!/bin/sh\n"
                'printf "%s\\n" "$*" >> "$DOCKER_CALLS"\n'
                'if [ "$1" = "image" ] && [ "$2" = "inspect" ]; then exit 0; fi\n'
                'if [ "$1" = "container" ] && [ "$2" = "inspect" ]; then exit 0; fi\n'
                "exit 0\n",
                encoding="utf-8",
            )
            fake_docker.chmod(0o755)
            environment_file = temporary / "supernode.env"
            environment_file.write_text(
                "\n".join(
                    [
                        'SUPERNODE_NAME="supernode-lab-a-01"',
                        'FL_APP_IMAGE="sha256:' + "a" * 64 + '"',
                        'SUPERNODE_NETWORK="mentishub-network"',
                        'SUPERNODE_CERT_VOLUME="client-1-certs"',
                        'SUPERLINK_ADDRESS="superlink:9092"',
                        'PARTITION_ID="0"',
                        'NODE_PSK="local-test-value"',
                        'NODE_AGENT_NAME="supernode-lab-a-01-agent"',
                        'IMAGE_PULL_POLICY="never"',
                        'GPU_RUNTIME="none"',
                    ]
                ),
                encoding="utf-8",
            )
            image_id = "sha256:" + "b" * 64
            result = subprocess.run(
                [
                    str(agent),
                    "--environment-file",
                    str(environment_file),
                    "--image-ref",
                    image_id,
                    "replace",
                ],
                check=False,
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "PATH": f"{binary_dir}:{os.environ['PATH']}",
                    "DOCKER_CALLS": str(docker_calls),
                },
            )
            calls = docker_calls.read_text(encoding="utf-8").splitlines()

        self.assertEqual(result.returncode, 0, result.stderr)
        lifecycle_calls = [call for call in calls if call.startswith(("stop ", "rm "))]
        self.assertEqual(
            lifecycle_calls,
            [
                "stop supernode-lab-a-01-agent",
                "rm supernode-lab-a-01-agent",
                "stop supernode-lab-a-01",
                "rm supernode-lab-a-01",
            ],
        )
        run_call = next(call for call in calls if call.startswith("run "))
        self.assertIn(image_id, run_call)
        self.assertIn("--root-certificates /app/certs/ca.crt", run_call)
        self.assertIn("--env NODE_PSK", run_call)
        self.assertNotIn("local-test-value", "\n".join(calls))

    def test_invalid_gpu_runtime_fails_before_starting_container(self) -> None:
        repository_root = Path(__file__).resolve().parent.parent
        agent = repository_root / "experiments" / "node_agent.sh"

        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary = Path(temporary_directory)
            environment_file = temporary / "supernode.env"
            environment_file.write_text(
                "\n".join(
                    [
                        'SUPERNODE_NAME="supernode-lab-a-01"',
                        'FL_APP_IMAGE="sha256:' + "a" * 64 + '"',
                        'IMAGE_PULL_POLICY="never"',
                        'SUPERNODE_NETWORK="mentishub-network"',
                        'SUPERNODE_CERT_VOLUME="client-1-certs"',
                        'SUPERLINK_ADDRESS="superlink:9092"',
                        'PARTITION_ID="0"',
                        'GPU_RUNTIME="invalid"',
                        'NODE_PSK="local-test-value"',
                    ]
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [str(agent), "--environment-file", str(environment_file), "start"],
                check=False,
                capture_output=True,
                text=True,
            )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("GPU_RUNTIME must be none or all", result.stderr)

    def test_start_rejects_mutable_image_tag_before_docker(self) -> None:
        agent = Path(__file__).resolve().parent / "node_agent.sh"

        with tempfile.TemporaryDirectory() as temporary_directory:
            environment_file = Path(temporary_directory) / "supernode.env"
            environment_file.write_text(
                "\n".join(
                    [
                        'SUPERNODE_NAME="supernode-lab-a-01"',
                        'FL_APP_IMAGE="mentishub/fl-app:latest"',
                        'IMAGE_PULL_POLICY="never"',
                        'SUPERNODE_NETWORK="mentishub-network"',
                        'SUPERNODE_CERT_VOLUME="client-1-certs"',
                        'SUPERLINK_ADDRESS="superlink:9092"',
                        'PARTITION_ID="0"',
                        'GPU_RUNTIME="none"',
                        'NODE_PSK="local-test-value"',
                    ]
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [str(agent), "--environment-file", str(environment_file), "start"],
                check=False,
                capture_output=True,
                text=True,
            )

        self.assertEqual(result.returncode, 64)
        self.assertIn("FL_APP_IMAGE must be a full sha256 image ID", result.stderr)

    def test_agent_uses_supernode_network_namespace_without_docker_socket(self) -> None:
        repository_root = Path(__file__).resolve().parent.parent
        agent = repository_root / "experiments" / "node_agent.sh"

        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary = Path(temporary_directory)
            binary_dir = temporary / "bin"
            binary_dir.mkdir()
            docker_args = temporary / "docker-args"
            fake_docker = binary_dir / "docker"
            fake_docker.write_text(
                "#!/bin/sh\n"
                'if [ "$1" = "container" ] && [ "$2" = "inspect" ]; then exit 1; fi\n'
                'if [ "$1" = "exec" ]; then exit 0; fi\n'
                'if [ "$1" = "run" ]; then printf "%s\\n" "$@" > "$DOCKER_ARGS_FILE"; exit 0; fi\n'
                "exit 2\n",
                encoding="utf-8",
            )
            fake_docker.chmod(0o755)
            environment_file = temporary / "supernode.env"
            environment_file.write_text(
                "\n".join(
                    [
                        'SUPERNODE_NAME="supernode-lab-a-01"',
                        'FL_APP_IMAGE="mentishub/fl-app:latest"',
                        'SUPERNODE_NETWORK="mentishub-network"',
                        'SUPERNODE_CERT_VOLUME="client-1-certs"',
                        'SUPERLINK_ADDRESS="superlink:9092"',
                        'PARTITION_ID="0"',
                        'NODE_AGENT_RUN_ID="123"',
                        'NODE_AGENT_NODE_ID="456"',
                        'OTEL_EXPORTER_OTLP_ENDPOINT="collector:4318"',
                        'GPU_RUNTIME="none"',
                    ]
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    str(agent),
                    "--environment-file",
                    str(environment_file),
                    "agent-start",
                    "--run-id",
                    "789",
                    "--condition",
                    "C2",
                    "--scenario",
                    "client_delay",
                    "--repetition",
                    "3",
                ],
                text=True,
                env={
                    **os.environ,
                    "PATH": f"{binary_dir}:{os.environ['PATH']}",
                    "DOCKER_ARGS_FILE": str(docker_args),
                },
            )
            arguments = docker_args.read_text(encoding="utf-8").splitlines()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(arguments[arguments.index("--network") + 1], "container:supernode-lab-a-01")
        self.assertNotIn("host", arguments)
        self.assertFalse(any("docker.sock" in argument for argument in arguments))
