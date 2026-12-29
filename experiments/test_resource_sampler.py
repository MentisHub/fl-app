import json
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from experiments.resource_sampler import (
    _gpu_snapshot,
    _cpu_busy_ratio,
    _docker_failure_context,
    _reconcile,
    _pair_bytes,
    _proc_memory,
    _proc_network,
    _scaled_bytes,
)
from experiments.resource_telemetry import ResourceTelemetry

class ResourceSamplerTest(unittest.TestCase):
    def test_docker_byte_units_preserve_binary_and_decimal_scales(self) -> None:
        self.assertEqual(_scaled_bytes("1.5GiB"), 1.5 * 1024**3)
        self.assertEqual(_scaled_bytes("2MB"), 2_000_000)
        self.assertEqual(_pair_bytes("12.5MiB / 1GiB"), (12.5 * 1024**2, 1024**3))
        with self.assertRaises(ValueError):
            _scaled_bytes("not-a-counter")

    # RF-EXP-04: Docker's %g formatter emits exponent notation near SI boundaries.
    def test_docker_scientific_byte_quantities_keep_reported_scales(self) -> None:
        self.assertEqual(_pair_bytes("1e+03MB / 23.6MB"), (1_000_000_000, 23_600_000))
        self.assertEqual(_scaled_bytes("1.25E+02KiB"), 128_000)
        self.assertEqual(_scaled_bytes("2.5e-1GB"), 250_000_000)

    def test_docker_byte_quantities_reject_malformed_or_nonfinite_exponents(self) -> None:
        for value in ("1eMB", "1e+MB", "1e++03MB", "-1e3MB", "NaNMB",
                      "InfinityMB", "1e309B", "1e308TB", "1e3MBjunk"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                _scaled_bytes(value)

    def test_gpu_snapshot_reports_available_devices(self) -> None:
        result = CompletedProcess(
            args=["nvidia-smi"], returncode=0, stdout="0, 42, 1024, 8192\n", stderr=""
        )
        with patch("experiments.resource_sampler.subprocess.run", return_value=result):
            sample = _gpu_snapshot()
        self.assertEqual(sample["status"], "present")
        self.assertEqual(sample["devices"], [{
            "index": 0,
            "utilization_ratio": 0.42,
            "memory_used_bytes": 1024 * 1024 * 1024,
            "memory_total_bytes": 8192 * 1024 * 1024,
        }])

    def test_cpu_busy_ratio_uses_deltas_and_rejects_resets(self) -> None:
        self.assertAlmostEqual(_cpu_busy_ratio((100, 20), (200, 40)), 0.8)
        self.assertIsNone(_cpu_busy_ratio(None, (100, 20)))
        self.assertIsNone(_cpu_busy_ratio((100, 20), (90, 19)))
        self.assertIsNone(_cpu_busy_ratio((100, 20), (200, 250)))

    def test_network_counters_exclude_loopback_and_virtual_links(self) -> None:
        fields = "100 2 1 3 0 0 0 0 200 4 5 6 0 0 0 0"
        content = (
            "Inter-| Receive | Transmit\n"
            " face |bytes packets errs drop fifo frame compressed multicast|bytes packets errs drop fifo colls carrier compressed\n"
            f"  eth0: {fields}\n"
            f"    lo: {fields}\n"
            f"docker0: {fields}\n"
            f"   veth0: {fields}\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dev"
            path.write_text(content, encoding="ascii")
            self.assertEqual(
                _proc_network(path),
                {"receive_bytes": 100, "transmit_bytes": 200,
                 "receive_packets": 2, "transmit_packets": 4,
                 "errors": 6, "drops": 9},
            )

    def test_memory_requires_both_total_and_available_counters(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meminfo"
            path.write_text("MemTotal: 1024 kB\nMemAvailable: 256 kB\n", encoding="ascii")
            self.assertEqual(_proc_memory(path), (256 * 1024, 1024 * 1024))
            path.write_text("MemTotal: 1024 kB\n", encoding="ascii")
            self.assertIsNone(_proc_memory(path))

    def test_docker_failure_context_does_not_archive_unrestricted_values(self) -> None:
        marker = "private-diagnostic-payload"
        row = {"Name": "owned-node", "CPUPerc": "1.25%", "MemUsage": marker,
               "NetIO": "--", "BlockIO": "0B / 0B", "extra_metadata": marker}
        result = CompletedProcess(
            args=["docker"], returncode=1, stdout=json.dumps(row),
            stderr="timeout waiting for stats " + marker,
        )
        context = _docker_failure_context(result, "invalid_stat_fields",
                                          {"supernode_container": "owned-node"})
        self.assertEqual(context["stderr_reason"], "timeout waiting for stats")
        self.assertEqual(context["stat_fields"], [{
            "scope": "supernode_container", "CPUPerc": "1.25%",
            "MemUsage": {"type": "str"}, "NetIO": "--", "BlockIO": "0B / 0B",
        }])
        self.assertNotIn(marker, json.dumps(context))

    def test_docker_failure_context_rejects_unexpected_record_shapes(self) -> None:
        for row, status in (
            ({"Name": {"private-diagnostic-payload": 1}}, "unexpected_record"),
            ({"Name": "owned-node", "MemUsage": "private-diagnostic-payload" * 256},
             "oversized_record"),
        ):
            with self.subTest(status=status):
                result = CompletedProcess(args=["docker"], returncode=0,
                                          stdout=json.dumps(row), stderr="")
                context = _docker_failure_context(result, "invalid_stat_fields",
                                                  {"supernode_container": "owned-node"})
                self.assertEqual(context["stdout_status"], status)
                self.assertEqual(context["stat_fields"], [])
                self.assertNotIn("private-diagnostic-payload", json.dumps(context))
    # RF-EXP-06: a late process query must not erase a cooperative terminal seal.
    def test_status_preserves_terminal_seal_written_after_running_snapshot(self) -> None:
        running = {
            "experiment_id": "stop-race", "node_label": "lab-p0",
            "resource_scope": "linux_physical", "pid": 123,
            "process_start_identity": "456", "state": "running",
            "completion_reason": None, "sample_count": 1, "length_bytes": 100,
        }
        terminal = dict(running, state="stopped", completion_reason="stop_requested",
                        sample_count=2, length_bytes=200, sha256="a" * 64)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            path.write_text(json.dumps(terminal), encoding="utf-8")
            with patch("experiments.resource_sampler._process_start_identity", return_value=None):
                result = _reconcile(running, path)
        self.assertEqual(result["state"], "stopped")
        self.assertEqual(result["completion_reason"], "stop_requested")
        self.assertEqual(result["sample_count"], 2)
        self.assertEqual(result["length_bytes"], 200)
        self.assertEqual(result["sha256"], "a" * 64)

    def test_vanished_collector_rejects_absent_or_foreign_terminal_seal(self) -> None:
        running = {
            "experiment_id": "stop-race", "node_label": "lab-p0",
            "resource_scope": "linux_physical", "pid": 123,
            "process_start_identity": "456", "state": "running",
            "completion_reason": None, "sample_count": 1, "length_bytes": 100,
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            for foreign in (None, dict(running, state="stopped", pid=124, sha256="a" * 64),
                            dict(running, state="stopped", process_start_identity="457",
                                 sha256="a" * 64)):
                with self.subTest(foreign=foreign):
                    if foreign is not None:
                        path.write_text(json.dumps(foreign), encoding="utf-8")
                    with patch("experiments.resource_sampler._process_start_identity", return_value=None):
                        result = _reconcile(running, path)
                    self.assertEqual(result["state"], "exited")
                    self.assertIsNone(result["completion_reason"])
                    self.assertNotIn("sha256", result)


# RF-EXP-02: missing/raw-inconsistent disk measurements must not become valid zeros.
class WindowsDiskMeasurementTest(unittest.TestCase):
    def setUp(self) -> None:
        self.sample = {
            "sample_errors": [], "cpu_usage_ratio": 0.2,
            "memory_total_bytes": 1024, "memory_available_bytes": 512,
            "capture_duration_seconds": 0.5,
            "sampler_process": {"cpu_seconds_total": 1, "memory_rss_bytes": 256},
            "network_receive_bytes_total": 100, "network_transmit_bytes_total": 200,
            "physical_network_adapter_count": 1,
            "disk_read_bytes_per_second": 100, "disk_write_bytes_per_second": 200,
            "disk_idle_percent_raw": 75, "disk_busy_ratio": 0.25,
            "gpu_status": "present",
            "gpu_devices": [{"index": 0, "utilization_ratio": 0.1,
                             "memory_total_bytes": 1024, "memory_used_bytes": 128}],
        }

    def test_windows_disk_rejects_missing_or_invalid_raw_idle(self) -> None:
        for idle in (None, -1, float("nan"), float("inf"), True):
            with self.subTest(idle=idle):
                self.sample["disk_idle_percent_raw"] = idle
                with self.assertRaises(ValueError):
                    ResourceTelemetry._validate_measurements(
                        self.sample, "windows_physical", agent_required=False)

    def test_windows_disk_rejects_occupancy_inconsistent_with_raw_idle(self) -> None:
        self.sample["disk_idle_percent_raw"] = 101
        self.sample["disk_busy_ratio"] = 0.2
        with self.assertRaises(ValueError):
            ResourceTelemetry._validate_measurements(
                self.sample, "windows_physical", agent_required=False)

    def test_idle_overshoot_does_not_hide_a_real_sampling_error(self) -> None:
        self.sample["disk_idle_percent_raw"] = 101
        self.sample["disk_busy_ratio"] = 0
        self.sample["sample_errors"] = ["disk_unavailable"]
        with self.assertRaises(ValueError):
            ResourceTelemetry._validate_measurements(
                self.sample, "windows_physical", agent_required=False)


if __name__ == "__main__":
    unittest.main()
