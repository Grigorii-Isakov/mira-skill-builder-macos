"""Автономные проверки выбора редакции macOS. Базы и файлы комплекта не изменяются."""

import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import resolve


SCRIPT = Path(__file__).resolve().with_name("resolve.py")
ROOT = SCRIPT.parents[1]
TARGET = "1.0.4.90"


class ResolveMacTests(unittest.TestCase):
    def cli(self, *args, expected=0):
        # Рабочий каталог и переменные окружения не должны менять каталог комплекта.
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            cwd=ROOT / "assets", env={**os.environ, "XDG_CACHE_HOME": str(ROOT / "assets")},
            capture_output=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(result.returncode, expected, (result.stderr, result.stdout))
        self.assertNotIn("Traceback", result.stderr)
        return result

    def test_local_with_and_without_offline(self):
        for options in ((), ("--offline",)):
            with self.subTest(options=options):
                data = json.loads(self.cli("--target", TARGET, *options).stdout)
                self.assertEqual(data["target"], TARGET)
                self.assertIsNone(data["test_target"])
                self.assertEqual(data["status"], "local")
                self.assertEqual(data["root"], str(ROOT))
                self.assertEqual(data["version"], "0.2.3-mac.2")
                self.assertEqual(data["epf_contract"], "local-skill-epf/1")

    def test_supported_pair(self):
        data = json.loads(self.cli("--target", TARGET, "--test-target", TARGET).stdout)
        self.assertEqual(data["test_target"], TARGET)
        self.assertEqual(data["root"], str(ROOT))

    def test_unsupported_target_or_test_target(self):
        for target, test in (("1.0.4.91", TARGET), (TARGET, "1.0.4.89")):
            with self.subTest(target=target, test=test):
                result = self.cli("--target", target, "--test-target", test, "--offline", expected=2)
                data = json.loads(result.stdout)
                self.assertEqual(data["status"], "unknown_compatibility")
                self.assertNotIn("root", data)

    def test_invalid_cli(self):
        for args in ((), ("--target", "1.0.4"), ("--target", TARGET, "--test-target", "1.0.4.090"),
                     ("--target", TARGET, "--index", "index.json")):
            with self.subTest(args=args):
                result = self.cli(*args, expected=2)
                self.assertFalse(result.stdout)
                self.assertTrue(result.stderr)

    def test_incomplete_or_linked_kit(self):
        original = Path.lstat
        cases = (
            ("scripts/mac-runner.bsl", None),
            ("scripts/mira_macos.py", SimpleNamespace(st_mode=stat.S_IFREG, st_size=0)),
            ("scripts/template", SimpleNamespace(st_mode=stat.S_IFLNK, st_size=10)),
            ("SKILL.md", SimpleNamespace(st_mode=stat.S_IFLNK, st_size=10)),
        )
        for name, info in cases:
            def lstat(path):
                if path == ROOT / name:
                    if info is None:
                        raise FileNotFoundError(name)
                    return info
                return original(path)

            with self.subTest(name=name), patch.object(Path, "lstat", lstat):
                status, data = resolve.resolve(argparse.Namespace(target=TARGET, test_target=None))
                self.assertEqual(status, 1)
                self.assertEqual(data["status"], "invalid_kit")
                self.assertNotIn("root", data)
                self.assertTrue(any(f == name or f.startswith(name + "/") for f in data["invalid_files"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
