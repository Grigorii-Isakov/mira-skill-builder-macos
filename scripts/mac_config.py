"""Настройки тестовых файловых баз на конкретном Mac."""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
import fcntl
import json
import os
import re
from pathlib import Path
import stat
import subprocess

from epf_skill_builder import BuildError

KIT = Path(__file__).resolve().parents[1]
NAME = "mira-skill-builder-macos"


@dataclass(frozen=True)
class Target:
    base: str
    database: Path
    user: str
    guards: tuple[Path, ...]
    lock: Path | None


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError
    return result


def _text(value, label):
    if (not isinstance(value, str) or not value.strip() or value != value.strip()
            or '"' in value or any(not c.isprintable() for c in value)):
        raise BuildError(f"Недопустимое значение поля {label}.")
    return value


def _path(raw, label):
    value = _text(raw, label)
    path = Path.home() / value[2:] if value.startswith("~/") else Path(value)
    if not path.is_absolute() or ".." in path.parts or path.is_symlink():
        raise BuildError(f"Для {label} нужен абсолютный путь без ссылок или путь от ~/.")
    resolved = path.resolve(strict=True)
    if resolved.is_relative_to(KIT):
        raise BuildError(f"Храните {label} за пределами каталога навыка.")
    return resolved


def _database(raw, label):
    folder = _path(raw, label)
    db = folder / "1Cv8.1CD"
    if (not folder.is_dir() or db.is_symlink() or not db.is_file()
            or not db.stat().st_size or db.stat().st_nlink != 1):
        raise BuildError(f"{label} должен указывать на каталог отдельной файловой базы 1С.")
    return folder


def load(config, bases):
    if not bases or len(set(bases)) != len(bases) or set(bases) - {"BP", "ERP"}:
        raise BuildError("Выберите BP и/или ERP без повторов.")
    default = Path.home() / ".config" / NAME / "config.json"
    location = config if config is not None else os.environ.get("MIRA_MAC_CONFIG", default)
    try:
        path = Path(location).expanduser()
        path = _path(str(path.parent.resolve() / path.name), "config")
        if not path.is_file() or path.stat().st_size > 65536:
            raise ValueError
        data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
    except BuildError:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        raise BuildError("Не удалось прочитать локальный JSON. Проверьте --config или MIRA_MAC_CONFIG.") from exc
    if not isinstance(data, dict) or set(data) - {"BP", "ERP"}:
        raise BuildError("В настройках допустимы только разделы BP и ERP.")
    result = {}
    seen = set()
    fields = {"test_copy", "database", "user", "guard_databases", "lock_file"}
    guarded = set()
    for alias, item in data.items():
        if not isinstance(item, dict) or set(item) - fields:
            raise BuildError(f"{alias}: недопустимые поля. Не храните пароли в настройках.")
        if "user" in item:
            login = _text(item["user"], "user")
            if login.startswith(("-", "/")) or re.search(r"[;=]", login):
                raise BuildError(f"{alias}: укажите только имя пользователя 1С.")
        if not isinstance(item.get("guard_databases", []), list):
            raise BuildError("guard_databases должен быть списком каталогов.")
        for raw in item.get("guard_databases", []):
            text = _text(raw, "guard_databases")
            value = Path.home() / text[2:] if text.startswith("~/") else Path(text)
            if not value.is_absolute() or ".." in value.parts:
                raise BuildError("Для guard_databases нужны абсолютные пути или пути от ~/.")
            try:
                guarded.add(value.resolve())
            except (OSError, RuntimeError) as exc:
                raise BuildError("Проверьте пути guard_databases.") from exc
    for base in bases:
        entry = data.get(base)
        if not isinstance(entry, dict) or entry.get("test_copy") is not True:
            raise BuildError(f"{base}: проверьте поля и подтвердите выделенную копию через test_copy=true.")
        user = _text(entry.get("user"), "user")
        guards = entry.get("guard_databases", [])
        try:
            path = _database(entry.get("database"), "database")
            others = tuple(_database(p, "guard_databases") for p in guards)
            lock = _path(entry["lock_file"], "lock_file") if "lock_file" in entry else None
            if lock and (lock.suffix != ".lock" or not lock.is_file()):
                raise BuildError("lock_file должен указывать на существующий файл .lock лаунчера.")
            file_info = (path / "1Cv8.1CD").stat()
        except BuildError:
            raise
        except (OSError, RuntimeError) as exc:
            raise BuildError(f"{base}: проверьте существование и доступность указанных путей.") from exc
        identity = (file_info.st_dev, file_info.st_ino)
        if identity in seen or path in guarded or any(path.samefile(other) for other in others):
            raise BuildError("Тестовые базы должны различаться и не совпадать с защищёнными каталогами.")
        seen.add(identity)
        result[base] = Target(base, path, user, others, lock)
    if any(t.database.samefile(p) for t in result.values() for g in result.values() for p in g.guards):
        raise BuildError("База из guard_databases не может служить целью проверки.")
    return result


def ensure_idle(target):
    files = []
    for folder in (target.database, *target.guards):
        db = folder / "1Cv8.1CD"
        lock = folder / "1Cv8.1CL"
        if (folder.resolve(strict=True) != folder or lock.exists() or lock.is_symlink()
                or db.is_symlink() or not db.is_file() or db.stat().st_size == 0 or db.stat().st_nlink != 1):
            raise BuildError(f"{target.base}: база недоступна, есть блокировка или ссылка.")
        files.append(str(db))
    status = subprocess.run(["/usr/sbin/lsof", "-nP", "-t", *files], capture_output=True, timeout=15)
    if status.returncode != 1 or status.stdout or status.stderr:
        raise BuildError(f"{target.base}: файл базы занят или не удалось проверить занятость.")
    return target.database


@contextlib.contextmanager
def session_slot(target):
    # Один локальный процесс на конфигурацию. При наличии дополнительно
    # занимаем тот же файл, что штатная команда запуска на этом компьютере.
    folder = Path.home() / "Library/Caches" / NAME
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_uid != os.getuid():
        raise BuildError("Небезопасный каталог для блокировок.")
    with contextlib.ExitStack() as stack:
        for path, flags in ((folder / (target.base + ".lock"), os.O_CREAT), (target.lock, 0)):
            if path is None:
                continue
            fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | flags, 0o600)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise BuildError("Недопустимый файл блокировки.")
            try:
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise BuildError(f"{target.base}: другой запуск уже занял блокировку.") from exc
        yield ensure_idle(target)
