import unittest

from experiments.collect_node_profile import build_profile


class CollectNodeProfileTest(unittest.TestCase):
    def test_profile_excludes_identifying_host_fields(self) -> None:
        profile = build_profile("lab-a-01")

        self.assertEqual(profile["schema_version"], 1)
        self.assertEqual(profile["profile_label"], "lab-a-01")
        self.assertIn("logical_cpu_count", profile["resources"])
        serialized = str(profile).lower()
        self.assertNotIn("hostname", serialized)
        self.assertNotIn("username", serialized)
        self.assertNotIn("ip_address", serialized)

    def test_profile_rejects_identifying_or_invalid_label(self) -> None:
        with self.assertRaises(ValueError):
            build_profile("Lab User")
