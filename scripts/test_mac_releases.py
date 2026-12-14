"""Допуски по релизам и повторная проверка перед выпуском."""
from pathlib import Path
import tempfile
import unittest

import mira_macos as mac


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.name = "БухгалтерияПредприятия"
        self.rule = {"configuration": self.name, "min_release": "3.0.99.9", "max_release": "3.0.205.0",
                     "tested_through": "3.0.100.1"}
        self.manifest = {"sha256": "a" * 64, "compatibility": {"universal": False, "targets": [self.rule]}}

    def test_inclusive_and_numeric(self):
        for release in ("3.0.99.9", "3.0.100.2", "3.0.204.22", "3.0.205.0"):
            mac.check_release(self.manifest, self.name, release)

    def test_reject_outside_range_and_other_configuration(self):
        for release in ("3.0.99.8", "3.0.205.1"):
            with self.assertRaises(mac.BuildError):
                mac.check_release(self.manifest, self.name, release)
        with self.assertRaises(mac.BuildError):
            mac.check_release(self.manifest, "Другая", "3.0.204.22")

    def test_optional_range(self):
        self.rule.update(min_release=None, max_release=None)
        mac.check_release(self.manifest, self.name, "3.0.900.10")
        mac.check_release({"compatibility": {"universal": True}}, self.name, "3.0.204.22")

    def test_recheck_at_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            tests = Path(tmp) / "tests.json"
            tests.write_bytes(b"{}")
            stamp = mac.sha(tests.read_bytes())
            env = dict(base="BP", configuration=self.name, release="3.0.204.22", status="passed",
                       mira_version="1.0.4.90", platform="8.3.27.1234", runtime_tests_passed=1,
                       sha256=self.manifest["sha256"], tests_sha256=stamp)
            for key in ("cfe_sha256", "factory_sha256", "runner_sha256", "results_sha256"):
                env[key] = "b" * 64
            receipt = dict(backend=mac.BACKEND, tests_sha256=stamp, environments=[env], tests_total=1,
                           runtime_tests_passed=1, platform_version=env["platform"])
            args = (receipt, self.manifest, tests, ["BP"], lambda *_: ([{}], 1))
            mac.check_receipt(*args)
            self.rule.update(min_release="3.0.250.1", max_release=None)
            with self.assertRaisesRegex(mac.BuildError, "диапазон"):
                mac.check_receipt(*args)


if __name__ == "__main__":
    unittest.main()
