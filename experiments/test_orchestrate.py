import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from experiments.orchestrate import (
    Node,
    SshConfig,
    build_ssh_command,
    run_node,
    write_evidence,
)


class OrchestrateTest(unittest.TestCase):
    def test_ssh_command_fails_closed_and_does_not_transport_node_secrets(self) -> None:
        command = build_ssh_command(
            SshConfig(
                identity_file=Path("/keys/experiment"),
                known_hosts_file=Path("/keys/known_hosts"),
            ),
            Node(
                label="lab-a-01",
                host="192.0.2.10",
                user="experiment",
                port=22,
                workdir="/opt/mentishub/fl-app",
                environment_file="/etc/mentishub/supernode.env",
            ),
            "start",
        )

        self.assertIn("BatchMode=yes", command)
        self.assertIn("StrictHostKeyChecking=yes", command)
        self.assertIn("UserKnownHostsFile=/keys/known_hosts", command)
        self.assertIn("experiment@192.0.2.10", command)
        self.assertNotIn("NODE_PSK", " ".join(command))

    def test_wsl_node_runs_fixed_agent_inside_distribution_as_root(self) -> None:
        command = build_ssh_command(
            SshConfig(Path("/keys/experiment"), Path("/keys/known_hosts")),
            Node(
                label="lab-a-02",
                host="192.0.2.11",
                user="games",
                port=22,
                workdir="/opt/mentishub/fl-app",
                environment_file="/etc/mentishub/supernode.env",
                wsl_distribution="Ubuntu-24.04",
            ),
            "status",
        )

        self.assertEqual(
            command[-1],
            "wsl.exe -d Ubuntu-24.04 -u root -- /bin/bash "
            "/opt/mentishub/fl-app/experiments/node_agent.sh "
            "--environment-file /etc/mentishub/supernode.env status",
        )
        self.assertIn("StrictHostKeyChecking=yes", command)
        self.assertNotIn("NODE_PSK", " ".join(command))

    def test_wsl_profile_action_does_not_reference_node_credentials(self) -> None:
        command = build_ssh_command(
            SshConfig(Path("/keys/experiment"), Path("/keys/known_hosts")),
            Node(
                label="lab-a-02",
                host="192.0.2.11",
                user="games",
                port=22,
                workdir="/opt/mentishub/fl-app",
                environment_file="/etc/mentishub/supernode.env",
                wsl_distribution="Ubuntu-24.04",
            ),
            "profile",
        )

        self.assertEqual(
            command[-1],
            "wsl.exe -d Ubuntu-24.04 -u root -- /bin/bash "
            "/opt/mentishub/fl-app/experiments/node_agent.sh "
            "profile --profile-label lab-a-02",
        )
        self.assertNotIn("/etc/mentishub/supernode.env", command[-1])

    def test_replace_uses_only_a_pinned_image_and_never_transports_psk(self) -> None:
        image_id = "sha256:" + "a" * 64
        command = build_ssh_command(
            SshConfig(Path("/keys/experiment"), Path("/keys/known_hosts")),
            Node(
                label="lab-a-02",
                host="192.0.2.11",
                user="games",
                port=22,
                workdir="/opt/mentishub/fl-app",
                environment_file="/etc/mentishub/supernode.env",
                wsl_distribution="Ubuntu-24.04",
            ),
            "replace",
            image_ref=image_id,
        )

        self.assertIn("--image-ref " + image_id, command[-1])
        self.assertIn("wsl.exe -d Ubuntu-24.04 -u root", command[-1])
        self.assertNotIn("NODE_PSK", " ".join(command))
        self.assertNotIn("local-test-value", " ".join(command))


    def test_replace_resolves_role_to_node_local_immutable_image_id(self) -> None:
        image_id = "sha256:" + "b" * 64
        node = Node(
            label="lab-a-02",
            host="192.0.2.11",
            user="games",
            port=22,
            workdir="/opt/mentishub/fl-app",
            environment_file="/etc/mentishub/supernode.env",
            wsl_distribution="Ubuntu-24.04",
            image_refs={
                "native": "sha256:" + "a" * 64,
                "observability": image_id,
            },
        )
        command = build_ssh_command(
            SshConfig(Path("/keys/experiment"), Path("/keys/known_hosts")),
            node,
            "replace",
            image_role="observability",
        )

        self.assertIn("--image-ref " + image_id, command[-1])
        self.assertNotIn("sha256:" + "a" * 64, command[-1])

    def test_replace_requires_local_image_mapping_for_role(self) -> None:
        node = Node(
            label="lab-a-02",
            host="192.0.2.11",
            user="games",
            port=22,
            workdir="/opt/mentishub/fl-app",
            environment_file="/etc/mentishub/supernode.env",
        )
        with self.assertRaisesRegex(ValueError, "nodes.lab-a-02.images"):
            build_ssh_command(
                SshConfig(Path("/keys/experiment"), Path("/keys/known_hosts")),
                node,
                "replace",
                image_role="native",
            )
    def test_agent_start_requires_explicit_run_context(self) -> None:
        with self.assertRaisesRegex(ValueError, "valid run context"):
            build_ssh_command(
                SshConfig(Path("/keys/experiment"), Path("/keys/known_hosts")),
                Node(
                    label="lab-a-01",
                    host="192.0.2.10",
                    user="experiment",
                    port=22,
                    workdir="/opt/mentishub/fl-app",
                    environment_file="/etc/mentishub/supernode.env",
                ),
                "agent-start",
            )

        command = build_ssh_command(
            SshConfig(Path("/keys/experiment"), Path("/keys/known_hosts")),
            Node(
                label="lab-a-01",
                host="192.0.2.10",
                user="experiment",
                port=22,
                workdir="/opt/mentishub/fl-app",
                environment_file="/etc/mentishub/supernode.env",
            ),
            "agent-start",
            run_id=789,
            condition="C2",
            scenario="client_delay",
            repetition=3,
        )

        self.assertIn("--run-id 789", command[-1])
        self.assertIn("--condition C2", command[-1])
        self.assertIn("--scenario client_delay", command[-1])
        self.assertIn("--repetition 3", command[-1])

    def test_timeout_is_reported_for_one_node_without_raising(self) -> None:
        node = Node(
            label="lab-a-01",
            host="192.0.2.10",
            user="experiment",
            port=22,
            workdir="/opt/mentishub/fl-app",
            environment_file="/etc/mentishub/supernode.env",
        )
        ssh = SshConfig(Path("/keys/experiment"), Path("/keys/known_hosts"))

        with patch(
            "experiments.orchestrate.subprocess.run",
            side_effect=subprocess.TimeoutExpired("ssh", 120),
        ):
            label, succeeded, output = run_node(ssh, node, "status")

        self.assertEqual(label, "lab-a-01")
        self.assertFalse(succeeded)
        self.assertIn("timed out", output)

    def test_preflight_verifies_the_images_declared_for_the_node(self) -> None:
        native = "sha256:" + "a" * 64
        observability = "sha256:" + "b" * 64
        command = build_ssh_command(
            SshConfig(Path("/keys/experiment"), Path("/keys/known_hosts")),
            Node(
                label="lab-a-01",
                host="192.0.2.10",
                user="experiment",
                port=22,
                workdir="/opt/mentishub/fl-app",
                environment_file="/etc/mentishub/supernode.env",
                image_refs={"native": native, "observability": observability},
            ),
            "preflight",
        )

        self.assertIn(f"--expected-image native={native}", command[-1])
        self.assertIn(f"--expected-image observability={observability}", command[-1])

    def test_preflight_requires_the_local_image_mapping(self) -> None:
        with self.assertRaisesRegex(ValueError, "nodes.lab-a-01.images"):
            build_ssh_command(
                SshConfig(Path("/keys/experiment"), Path("/keys/known_hosts")),
                Node(
                    label="lab-a-01",
                    host="192.0.2.10",
                    user="experiment",
                    port=22,
                    workdir="/opt/mentishub/fl-app",
                    environment_file="/etc/mentishub/supernode.env",
                ),
                "preflight",
            )

    def test_evidence_is_written_once_and_must_match_the_node_label(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory) / "evidence"
            payload = json.dumps({"schema_version": 1, "profile_label": "lab-a-01"})

            succeeded, path = write_evidence(directory, "lab-a-01", payload)

            self.assertTrue(succeeded)
            self.assertEqual(
                json.loads(Path(path).read_text(encoding="utf-8"))["profile_label"],
                "lab-a-01",
            )
            repeated, message = write_evidence(directory, "lab-a-01", payload)
            mismatched, _ = write_evidence(directory, "lab-a-02", payload)
            malformed, _ = write_evidence(directory, "lab-a-03", "preflight passed")

        self.assertFalse(repeated)
        self.assertIn("already exists", message)
        self.assertFalse(mismatched)
        self.assertFalse(malformed)
