"""Автономные проверки настроек macOS на вымышленных путях и файлах."""

from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import mac_config as config
import mira_macos as mac
from epf_skill_builder import BuildError


class MacConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="mira-config-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / "Тестовый каталог"
        self.home.mkdir()
        self.settings = self.home / "параметры теста.json"
        self.bp = self.database("Копия БП")
        self.erp = self.database("Копия ERP")
        self.guard = self.database("Занятость проверяется")
        self.entries = {
            "BP": {"test_copy": True, "database": "~/Копия БП", "user": "Проверка БП 1"},
            "ERP": {"test_copy": True, "database": str(self.erp), "user": "QA ERP 2"},
        }
        self.template = (mac.SCRIPTS / "mac-runner.bsl").read_text(encoding="utf-8-sig")
        # Все пути, в том числе блокировки и пользовательские настройки, изолированы.
        for change in (patch.object(Path, "home", return_value=self.home),
                       patch.dict(os.environ, {"HOME": str(self.home)}, clear=True)):
            change.start()
            self.addCleanup(change.stop)
        # Ни lsof, ни клиент, ни другие внешние процессы не запускаются.
        external = patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, b"", b""))
        self.lsof = external.start()
        self.addCleanup(external.stop)
        processes = patch.object(subprocess, "Popen", side_effect=AssertionError("Внешний процесс"))
        processes.start()
        self.addCleanup(processes.stop)

    def database(self, name):
        folder = self.home / name
        folder.mkdir()
        (folder / "1Cv8.1CD").write_bytes(b"synthetic fixture")
        return folder

    def load(self, *bases):
        self.settings.write_text(json.dumps(self.entries, ensure_ascii=False), encoding="utf-8")
        return config.load(self.settings, list(bases))

    def test_selected_targets_and_user_names(self):
        targets = self.load("ERP", "BP")
        self.assertEqual(list(targets), ["ERP", "BP"])
        code = mac.render_runner(self.template, self.home, targets)
        for base, folder in (("ERP", self.erp), ("BP", self.bp)):
            user = self.entries[base]["user"]
            self.assertEqual(targets[base].database, folder)
            self.assertEqual(targets[base].user, user)
            block = code.split(f'Путь = "{folder}";', 1)[1].split("КонецЕсли;", 1)[0]
            self.assertIn(f'Ключ = "{base}";', block)
            self.assertIn(f'ИмяДляПроверки = "{user}";', block)
        self.assertNotIn("__RUN_ROOT__", code)
        self.assertNotIn("__TARGETS__", code)
        self.assertNotIn(str(self.settings), code)

    def test_one_configured_base(self):
        del self.entries["BP"]
        targets = self.load("ERP")
        self.assertEqual(list(targets), ["ERP"])
        code = mac.render_runner(self.template, self.home, targets)
        self.assertNotIn(str(self.bp), code)
        self.assertNotIn('Ключ = "BP";', code)
        with self.assertRaises(BuildError):
            self.load("BP")

    def test_config_selection(self):
        self.load("BP")
        default = self.home / ".config" / config.NAME / "config.json"
        default.parent.mkdir(parents=True)
        default.write_bytes(self.settings.read_bytes())
        self.assertEqual(config.load(None, ["BP"])["BP"].database, self.bp)
        default.write_text("{}", encoding="utf-8")
        with patch.dict(os.environ, {"MIRA_MAC_CONFIG": str(self.settings)}):
            self.assertEqual(config.load(None, ["ERP"])["ERP"].database, self.erp)
            with self.assertRaises(BuildError):
                config.load(default, ["ERP"])

    def test_literal_markers_are_not_interpreted_twice(self):
        name = "Пользователь __RUN_ROOT__ и __TARGETS__"
        folder = self.database("Копия __RUN_ROOT__ БП")
        self.entries["BP"].update(user=name, database=str(folder))
        root = self.home / "Работа __TARGETS__"
        code = mac.render_runner(self.template, root, self.load("BP"))
        self.assertEqual(code.count(f'ИмяДляПроверки = "{name}";'), 1)
        self.assertEqual(code.count(f'Путь = "{folder}";'), 1)
        self.assertIn(f'Корень = "{root}/";', code)

    def test_missing_and_duplicate_template_markers(self):
        targets = self.load("BP")
        for marker in ("__RUN_ROOT__", "__TARGETS__"):
            for count in (0, 2):
                bad = self.template.replace(marker, marker * count)
                with self.subTest(marker=marker, count=count), self.assertRaises(BuildError):
                    mac.render_runner(bad, self.home, targets)
        with self.assertRaises(BuildError):
            mac.render_runner(self.template, self.home, {})

    def test_bad_literals_are_rejected_even_without_config_loader(self):
        bp = self.load("BP")["BP"]
        for invalid in ('Имя"проверки', "Тест\nкопии", "Имя\r", "Тест\x00", ""):
            with self.subTest(value=invalid), self.assertRaises(BuildError):
                mac.render_runner(self.template, self.home, {"BP": replace(bp, user=invalid)})
        with self.assertRaises(BuildError):
            mac.render_runner(self.template, self.home / 'тест"1', {"BP": bp})

    def test_bad_user_and_secret_fields(self):
        for name in ("", " Имя", "/N", "--user", "Имя\nФамилия", 'Имя"Фамилия', None):
            with self.subTest(user=name), self.assertRaises(BuildError):
                self.entries["BP"]["user"] = name
                self.load("BP")
        self.entries["BP"]["user"] = "QA BP"
        marker = "SYNTHETIC_UNDISCLOSED_VALUE"
        for field in ("password", "token", "connection_string"):
            self.entries["BP"][field] = marker
            with self.subTest(field=field), self.assertRaises(BuildError) as failure:
                self.load("BP")
            self.assertNotIn(marker, str(failure.exception))
            del self.entries["BP"][field]
        self.assertFalse(self.lsof.called)

    def test_selection_and_test_copy_confirmation(self):
        for selected in ((), ("BP", "BP"), ("other",)):
            with self.subTest(selected=selected), self.assertRaises(BuildError):
                self.load(*selected)
        for flag in (1, "true", False, None):
            self.entries["BP"]["test_copy"] = flag
            with self.subTest(flag=flag), self.assertRaises(BuildError):
                self.load("BP")

    def test_unused_section_cannot_hide_secrets_or_guard_conflict(self):
        marker = "SYNTHETIC_UNDISCLOSED_VALUE"
        for field in ({"password": marker}, {"user": "Usr=QA;Pwd=" + marker},
                      {"guard_databases": ["~/Копия БП"]}):
            with self.subTest(field=next(iter(field))):
                self.entries["ERP"] = field
                with self.assertRaises(BuildError) as failure:
                    self.load("BP")
                self.assertNotIn(marker, str(failure.exception))

    def test_secrets_and_config_not_forwarded_to_platform(self):
        executable = self.home / "синтетический файл"
        executable.write_bytes(b"fixture")
        executable.chmod(0o700)
        settings = {"MIRA_1C_CONNECTION": "SYNTHETIC_VALUE", "MIRA_MAC_CONFIG": str(self.settings)}
        with patch.dict(os.environ, settings), patch.object(subprocess, "Popen") as process:
            process.return_value.wait.return_value = 0
            mac.platform_command(executable, [], self.home, 1, "Тест")
            process.assert_called_once()
            self.assertFalse(settings.keys() & process.call_args.kwargs["env"].keys())
            self.assertFalse(set(settings.values()) & set(process.call_args.args[0]))

    def test_duplicate_json_keys(self):
        item = json.dumps(self.entries["BP"])
        for text in ('{"BP":' + item + ',"BP":' + item + '}',
                     '{"BP":' + item[:-1] + ',"user":"QA"}}'):
            self.settings.write_text(text, encoding="utf-8")
            with self.assertRaises(BuildError):
                config.load(self.settings, ["BP"])

    def test_conflicting_targets_and_guards(self):
        self.entries["ERP"]["database"] = str(self.bp)
        with self.assertRaises(BuildError):
            self.load("BP", "ERP")
        self.entries["ERP"]["database"] = str(self.erp)
        for guard in (self.bp, self.erp):
            self.entries["BP"]["guard_databases"] = [str(guard)]
            with self.subTest(guard=guard), self.assertRaises(BuildError):
                self.load("BP", "ERP")

    def test_invalid_folders_links_and_empty_database(self):
        alias = self.home / "Ссылка"
        alias.symlink_to(self.bp, target_is_directory=True)
        for path in ("relative", str(self.bp / ".." / self.bp.name), str(alias),
                     str(self.home / "Нет базы"), str(config.KIT)):
            self.entries["BP"]["database"] = path
            with self.subTest(path=path), self.assertRaises(BuildError):
                self.load("BP")
        self.entries["BP"]["database"] = str(self.bp)
        file = self.bp / "1Cv8.1CD"
        file.write_bytes(b"")
        with self.assertRaises(BuildError):
            self.load("BP")
        file.unlink()
        file.symlink_to(self.erp / "1Cv8.1CD")
        with self.assertRaises(BuildError):
            self.load("BP")
        file.unlink()
        os.link(self.erp / "1Cv8.1CD", file)
        with self.assertRaises(BuildError):
            self.load("BP")

    def test_lock_on_test_copy_or_guard(self):
        self.entries["BP"]["guard_databases"] = [str(self.guard)]
        target = self.load("BP")["BP"]
        for folder in (self.bp, self.guard):
            lock = folder / "1Cv8.1CL"
            lock.touch()
            with self.subTest(folder=folder), self.assertRaises(BuildError):
                config.ensure_idle(target)
            self.assertTrue(lock.exists())
            lock.unlink()
        self.lsof.assert_not_called()

    def test_idle_check_covers_all_guards_and_fails_closed(self):
        self.entries["BP"]["guard_databases"] = [str(self.guard)]
        target = self.load("BP")["BP"]
        self.assertEqual(config.ensure_idle(target), self.bp)
        args = self.lsof.call_args.args[0]
        self.assertEqual(args[-2:], [str(p / "1Cv8.1CD") for p in (self.bp, self.guard)])
        for status, output, warning in ((0, b"333", b""), (1, b"", b"denied"), (2, b"", b"")):
            self.lsof.return_value = subprocess.CompletedProcess(args, status, output, warning)
            with self.subTest(status=status), self.assertRaises(BuildError):
                config.ensure_idle(target)

    def test_launcher_lock_contention(self):
        lock = self.home / "тестовый запуск.lock"
        lock.write_bytes(b"test")
        self.entries["BP"]["lock_file"] = str(lock)
        target = self.load("BP")["BP"]
        with patch.object(config.fcntl, "lockf", side_effect=[None, BlockingIOError()]):
            with self.assertRaises(BuildError), config.session_slot(target):
                self.fail("Занятый слот не должен использоваться.")
        self.lsof.assert_not_called()
        with config.session_slot(target) as path:
            self.assertEqual(path, self.bp)
        self.assertEqual(lock.read_bytes(), b"test")


if __name__ == "__main__":
    unittest.main(verbosity=2)
