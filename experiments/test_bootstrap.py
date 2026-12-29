import os
import subprocess
import tempfile
import unittest
from pathlib import Path


class BootstrapTest(unittest.TestCase):
    def test_existing_client_and_root_certificates_skip_reactivation(self) -> None:
        bootstrap = Path(__file__).resolve().parent.parent / "docker" / "scripts" / "bootstrap.sh"

        with tempfile.TemporaryDirectory() as temporary_directory:
            certs = Path(temporary_directory) / "certs"
            certs.mkdir()
            (certs / "node.crt").write_text("existing client certificate\n", encoding="utf-8")
            (certs / "ca.crt").write_text("existing root certificate\n", encoding="utf-8")
            environment = dict(os.environ, CERTS_DIR=str(certs))
            environment.pop("NODE_PSK", None)
            result = subprocess.run(
                ["bash", str(bootstrap)],
                check=False,
                capture_output=True,
                text=True,
                env=environment,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already activated", result.stdout)
        self.assertNotIn("activating", result.stdout)


if __name__ == "__main__":
    unittest.main()
