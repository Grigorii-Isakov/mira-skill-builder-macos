"""Проверка package на копиях артефакта, уже проверенного в БП и ERP."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile


CLI = Path(__file__).resolve().with_name("mira.py")


class MacPackageTests(unittest.TestCase):
    source = None
    tests = None

    def setUp(self):
        if self.source is None:
            self.skipTest("Укажите --artifact и --tests при запуске test_mac.py.")
        temp = tempfile.TemporaryDirectory(prefix="mira-package-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.artifact = self.root / "artifact"
        self.artifact.mkdir()
        self.manifest = self.artifact / "manifest.json"
        self.receipt = self.artifact / "verification.json"
        shutil.copyfile(self.source / self.manifest.name, self.manifest)
        data = json.loads(self.manifest.read_bytes())
        self.assertFalse(data.get("assets") or data.get("pipeline"))
        epf, = self.source.glob("*.epf")
        self.assertEqual(epf.name, data["skill_name"] + ".epf")
        self.epf = self.artifact / epf.name
        self.archive = self.artifact / f"{data['skill_name']}-{data['version']}.zip"
        shutil.copyfile(epf, self.epf)
        shutil.copyfile(self.source / self.receipt.name, self.receipt)

    def package(self):
        result = subprocess.run(
            [sys.executable, "-B", str(CLI), "package", "--artifact", str(self.artifact),
             "--tests", str(self.tests), "--bases", "BP", "ERP"],
            cwd=self.root, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertNotIn("Traceback", result.stdout + result.stderr)
        return result

    def assert_rejected(self, *, existing=False):
        result = self.package()
        self.assertEqual(result.returncode, 1, (result.stdout, result.stderr))
        self.assertRegex(result.stderr.strip(), r"[^\W\d_]{3,}\s+\S+")
        self.assertEqual(list(self.root.rglob("*.zip")), [self.archive] if existing else [])

    def test_changed_tests(self):
        # Дополнительный пробел сохраняет корректность JSON, но меняет SHA-256.
        changed = self.root / "tests.json"
        changed.write_bytes(self.tests.read_bytes() + b" ")
        self.tests = changed
        self.assert_rejected()

    def test_changed_epf_same_size(self):
        payload = bytearray(self.epf.read_bytes())
        payload[-1] ^= 1
        self.epf.write_bytes(payload)
        self.assert_rejected()

    def test_changed_manifest(self):
        self.manifest.write_bytes(self.manifest.read_bytes() + b" ")
        self.assert_rejected()

    def test_no_receipt(self):
        self.receipt.unlink()
        self.assert_rejected()

    def test_missing_erp(self):
        record = json.loads(self.receipt.read_bytes())
        environments = record["environments"]
        self.assertCountEqual([e["base"] for e in environments], ["BP", "ERP"])
        record["environments"] = [e for e in environments if e["base"] == "BP"]
        self.receipt.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        self.assert_rejected()

    def test_duplicate_base(self):
        record = json.loads(self.receipt.read_bytes())
        environments = record["environments"]
        self.assertCountEqual([e["base"] for e in environments], ["BP", "ERP"])
        bp = next(e for e in environments if e["base"] == "BP")
        record["environments"] = [bp, bp]
        self.receipt.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        self.assert_rejected()

    def test_zip_contents(self):
        result = self.package()
        self.assertEqual(result.returncode, 0, result.stderr)
        response = json.loads(result.stdout)
        self.assertEqual(Path(response["archive"]).resolve(), self.archive.resolve())
        self.assertEqual(response["sha256"], hashlib.sha256(self.archive.read_bytes()).hexdigest())
        with zipfile.ZipFile(self.archive) as archive:
            self.assertIsNone(archive.testzip())
            self.assertCountEqual(archive.namelist(), [self.manifest.name, self.epf.name])
            for path in (self.manifest, self.epf):
                self.assertEqual(archive.read(path.name), (self.source / path.name).read_bytes())

    def test_no_overwrite(self):
        result = self.package()
        self.assertEqual(result.returncode, 0, result.stderr)
        original = self.archive.read_bytes()
        stat = self.archive.stat()
        self.assert_rejected(existing=True)
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertEqual(self.archive.stat().st_ino, stat.st_ino)
        self.assertEqual(self.archive.stat().st_mtime_ns, stat.st_mtime_ns)


class MacFactoryTests(unittest.TestCase):
    def setUp(self):
        import mira_macos as mac
        self.mac = mac
        self.request = dict(base="BP", configurations=["БухгалтерияПредприятия"], platform="8.3.27.2490",
                            sha256="d"*64, nonce="this-run", cases=[dict(case_id="a"), dict(case_id="b")])
        self.rows = [{"case_id": "a", "result_json": '{"value":{"value":15}}'},
                     {"case_id": "b", "result_json": '{"value":0}'}]
        self.reply = dict(base="BP", configuration="БухгалтерияПредприятия", release="3.0.204.22",
                          nonce="this-run", platform="8.3.27.2490", sha256="d"*64, ok=True,
                          stage="done", account_ok=True, results=self.rows)

    def rejected(self, **changes):
        with self.assertRaises(self.mac.BuildError):
            self.mac.result_values({**self.reply, **changes}, self.request)

    def test_unwrap_once_and_preserve_zero(self):
        self.assertEqual(self.mac.result_values(self.reply, self.request), [{"value": 15}, 0])

    def test_stale_output(self):
        self.rejected(nonce="previous-run")

    def test_wrong_binary(self):
        self.rejected(sha256="c"*64)

    def test_wrong_configuration(self):
        self.rejected(configuration="УправлениеПредприятием")

    def test_wrong_platform(self):
        self.rejected(platform="8.3.27.2342")

    def test_wrong_user(self):
        self.rejected(account_ok=False)

    def test_operation_not_finished(self):
        self.rejected(ok=False, stage="timeout")

    def test_missing_result(self):
        self.rejected(results=self.rows[:1])

    def test_changed_order(self):
        self.rejected(results=list(reversed(self.rows)))

    def test_unexpected_error_is_not_a_value(self):
        self.rows[0]["result_json"] = '{"error":"failed","value":15}'
        self.rejected()

    def test_duplicate_keys(self):
        self.rows[0]["result_json"] = '{"value":12,"value":15}'
        self.rejected()

    def test_duplicate_base_argument(self):
        with self.assertRaises(self.mac.BuildError):
            self.mac.ensure_bases(["BP", "BP"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--tests", type=Path, required=True)
    args = parser.parse_args()
    MacPackageTests.source = args.artifact.resolve(strict=True)
    MacPackageTests.tests = args.tests.resolve(strict=True)
    unittest.main(argv=[sys.argv[0]], verbosity=2)
