"""Выбор совместимого выпуска mira-skill-builder и проверка полученного архива."""

import argparse
import base64
import hashlib
import hmac
from http.client import HTTPException
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as DeflateError


KIT_ROOT = Path(__file__).resolve().parents[1]
LOCAL_VERSION = "0.2.0"
RESOLVER_VERSION = (0, 2, 0)
EPF_CONTRACT = "local-skill-epf/1"
LOCAL_TARGETS = {"1.0.4.90"}
LOCAL_EVIDENCE = "БП"
KIT_NAME = "mira-skill-builder"
RELEASES_URL = "https://github.com/aiagent-cinimex/mira-skill-builder/releases"
INDEX_URL = f"{RELEASES_URL}/latest/download/index.json"
PUBLIC_KEY = "9m44dmmk89qlVhxUlomsxlLUjvPxXZRyAL36OS45P8Y="
ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
MAX_INDEX = 1024 * 1024
MAX_ARCHIVE = 16 * 1024 * 1024
MAX_UNPACKED = 32 * 1024 * 1024
SOCKET_TIMEOUT = 5
UPDATE_TIMEOUT = 20
NUMBER = r"(?:0|[1-9][0-9]{0,8})"
EXTENSION_VERSION = re.compile(rf"{NUMBER}(?:\.{NUMBER}){{3}}")
RELEASE_VERSION = re.compile(rf"({NUMBER}(?:\.{NUMBER}){{2}})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?")
RELEASE_FIELDS = {"version", "extension_versions", "epf_contract", "min_resolver_version", "archive_url", "sha256"}
CACHE_ENTRY = re.compile(rf"({NUMBER}(?:\.{NUMBER}){{2}})-([a-f0-9]{{16}})-[a-f0-9]{{12}}")
REQUIRED_FILES = {
    "SKILL.md",
    "references/authoring-contract.md", "references/mira-api.md", "references/verification.md",
    "assets/example/ObjectModule.bsl", "assets/example/skill.json", "assets/example/tests.json",
    "scripts/epf_skill_builder.py", "scripts/expectations.py", "scripts/mira.py", "scripts/resolve.py",
    "scripts/validation.py", "scripts/verify-com.ps1", "scripts/template/SkillTemplate.xml",
    "scripts/template/SkillTemplate/Ext/ObjectModule.bsl",
    "scripts/template/SkillTemplate/Forms/MainForm.xml",
    "scripts/template/SkillTemplate/Forms/MainForm/Ext/Form.xml",
    "scripts/template/SkillTemplate/Forms/MainForm/Ext/Form/Module.bsl",
}
ALLOWED_FILES = REQUIRED_FILES | {"README.md", "LICENSE", "requirements.txt"}
ALLOWED_DIRECTORIES = {str(parent) for name in ALLOWED_FILES
                       for parent in PurePosixPath(KIT_NAME, name).parents if parent != PurePosixPath(".")}


class ReleaseCheckError(ValueError):
    """Недоверенный или недоступный выпуск."""


def read_limited(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ReleaseCheckError("Служебный файл выпуска превышает допустимый размер.")
    return data


def trusted_key(key_path=None):
    try:
        from cryptography import __version__
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from cryptography.hazmat.primitives.serialization import load_pem_public_key
    except ImportError:
        raise ReleaseCheckError("Для проверки подписи индекса требуется cryptography>=41.") from None
    major = re.match(r"\d+", __version__)
    if major is None or int(major[0]) < 41:
        raise ReleaseCheckError("Для проверки подписи индекса требуется cryptography>=41.")

    key_data = base64.b64decode(PUBLIC_KEY, validate=True) if key_path is None else read_limited(key_path, 4096)
    try:
        key = (Ed25519PublicKey.from_public_bytes(key_data) if key_path is None else load_pem_public_key(key_data))
    except (ValueError, UnsupportedAlgorithm):
        raise ReleaseCheckError("Доверенный открытый ключ должен быть в формате Ed25519 PEM.") from None
    if not isinstance(key, Ed25519PublicKey):
        raise ReleaseCheckError("Доверенный открытый ключ должен быть в формате Ed25519 PEM.")
    return key


def verify_index(data, signature, key):
    from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm

    try:
        key.verify(signature, data)
    except InvalidSignature:
        raise ReleaseCheckError("Подпись индекса выпусков не прошла проверку.") from None
    except UnsupportedAlgorithm:
        raise ReleaseCheckError("Проверка Ed25519 недоступна в установленном криптографическом провайдере.") from None

    try:
        index = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ReleaseCheckError("Подписанный индекс должен содержать JSON в UTF-8.") from None
    if (not isinstance(index, dict) or index.keys() != {"schema_version", "releases"}
            or type(index["schema_version"]) is not int or index["schema_version"] != 1
            or not isinstance(index["releases"], list)):
        raise ReleaseCheckError("Неподдерживаемый формат индекса выпусков.")
    return index["releases"]


def version_order(version):
    return tuple(map(int, version.split(".")))


def release_url(version):
    return f"{RELEASES_URL}/download/v{version}/{KIT_NAME}-{version}.zip"


def compatible_releases(releases, targets, *, public_source):
    compatible = {}
    versions = set()
    for item in releases:
        if (not isinstance(item, dict) or item.keys() != RELEASE_FIELDS
                or any(not isinstance(item[field], str) for field in RELEASE_FIELDS - {"extension_versions"})):
            raise ReleaseCheckError("В индексе есть неполная запись о выпуске.")
        version = RELEASE_VERSION.fullmatch(item["version"])
        minimum = RELEASE_VERSION.fullmatch(item["min_resolver_version"])
        extensions = item["extension_versions"]
        try:
            url = urlsplit(item["archive_url"])
        except ValueError:
            raise ReleaseCheckError("В индексе есть некорректный адрес архива.") from None
        if (version is None or minimum is None or minimum[2] is not None
                or not isinstance(extensions, list) or not extensions
                or any(not isinstance(ext, str) or not EXTENSION_VERSION.fullmatch(ext) for ext in extensions)
                or not item["epf_contract"] or not re.fullmatch(r"[a-f0-9]{64}", item["sha256"])
                or url.scheme != "https" or not url.hostname or url.username is not None):
            raise ReleaseCheckError("В индексе есть некорректная запись о выпуске.")
        if public_source and item["archive_url"] != release_url(item["version"]):
            raise ReleaseCheckError("Адрес архива не соответствует репозиторию и версии выпуска.")
        if item["version"] in versions:
            raise ReleaseCheckError("В индексе есть повторяющаяся версия выпуска.")
        versions.add(item["version"])
        if (version[2] is None and item["epf_contract"] == EPF_CONTRACT and targets.issubset(extensions)
                and version_order(minimum[1]) <= RESOLVER_VERSION):
            compatible[item["version"]] = item
    return compatible


def verify_archive(data, expected):
    if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), expected):
        raise ReleaseCheckError("SHA-256 архива не совпадает с подписанным индексом.")


class ReleaseRedirects(HTTPRedirectHandler):
    max_repeats = 1
    max_redirections = 4

    def __init__(self, origin, deadline):
        self.origin = origin
        self.deadline = deadline

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if monotonic() >= self.deadline:
            raise ReleaseCheckError("Истекло время проверки обновлений.")
        destination = urlsplit(newurl)
        initial = urlsplit(self.origin)
        index_redirect = (initial.path.rsplit("/", 1)[0].endswith("/latest/download")
                          and re.fullmatch(rf"{re.escape(urlsplit(RELEASES_URL).path)}/download/"
                                           rf"v{NUMBER}(?:\.{NUMBER}){{2}}/{re.escape(initial.path.rsplit('/', 1)[1])}",
                                           destination.path) and not destination.query)
        if (destination.scheme != "https" or destination.fragment
                or not (destination.netloc in ASSET_HOSTS
                        or destination.netloc == initial.netloc and (newurl == self.origin or index_redirect))):
            raise ReleaseCheckError("GitHub перенаправил запрос за пределы разрешённых адресов выпуска.")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            redirected.headers.clear()
            redirected.unredirected_hdrs.clear()
        return redirected


def download(url, limit, deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise ReleaseCheckError("Истекло время проверки обновлений.")
    opener = build_opener(ReleaseRedirects(url, deadline))
    try:
        with opener.open(url, timeout=min(SOCKET_TIMEOUT, remaining)) as response:
            if response.status != 200:
                raise ReleaseCheckError("GitHub не вернул полный файл выпуска.")
            data = bytearray()
            while monotonic() < deadline:
                block = response.read1(min(65536, limit + 1 - len(data)))
                if not block:
                    return bytes(data)
                data.extend(block)
                if len(data) > limit:
                    raise ReleaseCheckError("Файл выпуска превышает допустимый размер.")
    except ReleaseCheckError:
        raise
    except (OSError, HTTPException, ValueError):
        raise ReleaseCheckError("GitHub недоступен или прервана передача файла выпуска.") from None
    raise ReleaseCheckError("Истекло время проверки обновлений.")


def unpack_files(data):
    names = set()
    files = {}
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            total = 0
            for entry in archive.infolist():
                path = entry.filename
                mode = stat.S_IFMT(entry.external_attr >> 16)
                directory = entry.is_dir()
                allowed = path[:-1] in ALLOWED_DIRECTORIES if directory else (
                    path.startswith(KIT_NAME + "/") and path[len(KIT_NAME) + 1:] in ALLOWED_FILES)
                if (not allowed or entry.orig_filename != path or path.casefold() in names
                        or mode not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
                        or entry.external_attr & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
                        or entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                        or directory and entry.file_size):
                    raise ReleaseCheckError("ZIP содержит непредусмотренный путь либо тип записи.")
                names.add(path.casefold())
                if directory:
                    continue
                total += entry.file_size
                if total > MAX_UNPACKED:
                    raise ReleaseCheckError("Распакованный комплект превышает допустимый размер.")
                files[path[len(KIT_NAME) + 1:]] = archive.read(entry)
    except (BadZipFile, DeflateError, EOFError, NotImplementedError, RuntimeError, OSError):
        raise ReleaseCheckError("Не удалось прочитать ZIP выпуска.") from None
    if not REQUIRED_FILES <= files.keys():
        raise ReleaseCheckError("В ZIP выпуска отсутствуют обязательные файлы комплекта.")
    return files


def cache_directory():
    configured = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CACHE_HOME")
    base = Path(configured) if configured else Path()
    if not base.is_absolute():
        base = Path.home() / ("AppData/Local" if os.name == "nt" else ".cache")
    return base / KIT_NAME / "versions"


def file_info(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(
            stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
        raise ReleaseCheckError("В кэше выпуска обнаружена файловая ссылка.")
    return info


def cached_file(path, limit):
    if not stat.S_ISREG(file_info(path).st_mode):
        raise ReleaseCheckError("В кэше выпуска ожидается обычный файл.")
    return read_limited(path, limit)


def check_cached_tree(root, files):
    directories = [root]
    seen = set()
    while directories:
        current = directories.pop()
        if not stat.S_ISDIR(file_info(current).st_mode):
            raise ReleaseCheckError("В кэше выпуска ожидается каталог комплекта.")
        for path in current.iterdir():
            name = path.relative_to(root).as_posix()
            mode = file_info(path).st_mode
            if stat.S_ISDIR(mode) and f"{KIT_NAME}/{name}" in ALLOWED_DIRECTORIES:
                directories.append(path)
            elif name in files and stat.S_ISREG(mode) and read_limited(path, len(files[name])) == files[name]:
                seen.add(name)
            else:
                raise ReleaseCheckError("Состав или содержимое распакованного кэша изменилось.")
    if seen != files.keys():
        raise ReleaseCheckError("В распакованном кэше отсутствует файл выпуска.")


def cached_selection(cache, key, targets):
    invalid = False
    if not cache.is_dir():
        return None, invalid
    entries = [(match, path) for path in cache.iterdir() if (match := CACHE_ENTRY.fullmatch(path.name))]
    for match, entry in sorted(entries, key=lambda pair: version_order(pair[0][1]), reverse=True):
        version, digest_prefix = match.groups()
        try:
            if not stat.S_ISDIR(file_info(entry).st_mode):
                raise ReleaseCheckError("В кэше выпуска ожидается каталог.")
            index = cached_file(entry / "index.json", MAX_INDEX)
            signature = cached_file(entry / "index.json.sig", 64)
            eligible = compatible_releases(verify_index(index, signature, key), targets, public_source=True)
            release = eligible.get(version)
            if release is None:
                continue
            digest = release["sha256"]
            if not digest.startswith(digest_prefix):
                raise ReleaseCheckError("SHA-256 записи кэша отличается от подписанного индекса.")
            data = cached_file(entry / "archive.zip", MAX_ARCHIVE)
            verify_archive(data, digest)
            root = entry / KIT_NAME
            check_cached_tree(root, unpack_files(data))
            return {"status": "cached", "root": str(root), "version": version, "sha256": digest}, invalid
        except (OSError, ReleaseCheckError):
            invalid = True
    return None, invalid


def cache_release(cache, release, data, index, signature):
    verify_archive(data, release["sha256"])
    files = unpack_files(data)
    if cache == KIT_ROOT or KIT_ROOT in cache.parents:
        raise ReleaseCheckError("Кэш обновлений должен находиться вне установленного комплекта.")
    cache.mkdir(parents=True, exist_ok=True)
    version, digest = release["version"], release["sha256"]
    entry = cache / f"{version}-{digest[:16]}-{uuid4().hex[:12]}"
    with TemporaryDirectory(dir=cache, prefix=".stage-") as directory:
        staging = Path(directory) / "release"
        root = staging / KIT_NAME
        for name, content in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        (staging / "index.json").write_bytes(index)
        (staging / "index.json.sig").write_bytes(signature)
        (staging / "archive.zip").write_bytes(data)
        staging.rename(entry)
    return {"status": "updated", "root": str(entry / KIT_NAME), "version": version, "sha256": digest}


def audit_release(args, targets):
    key = trusted_key(args.trusted_public_key)
    releases = verify_index(read_limited(args.index, MAX_INDEX), read_limited(args.signature, 64), key)
    eligible = compatible_releases(releases, targets, public_source=False)
    if not eligible:
        raise ReleaseCheckError("В подписанном индексе нет совместимого выпуска.")
    version = max(eligible, key=version_order)
    release = eligible[version]
    verify_archive(read_limited(args.archive, MAX_ARCHIVE), release["sha256"])
    return {"status": "archive_verified", "version": version, "archive": str(args.archive.resolve()),
            "sha256": release["sha256"]}


def resolve(args):
    targets = {target for target in (args.target, args.test_target) if target is not None}
    result = {"target": args.target, "test_target": args.test_target, "epf_contract": EPF_CONTRACT}
    selection = ({"status": "local", "version": LOCAL_VERSION, "root": str(KIT_ROOT), "evidence": LOCAL_EVIDENCE}
                 if targets <= LOCAL_TARGETS else None)
    diagnostic = "Офлайн: использованы только локальные выпуски."
    try:
        if args.index is not None:
            selection = audit_release(args, targets)
            diagnostic = "Подпись индекса и SHA-256 подтверждены. Архив ещё не установлен."
        else:
            cache = cache_directory().resolve()
            if not args.offline or cache.is_dir():
                key = trusted_key()
                cached, invalid = cached_selection(cache, key, targets)
                if cached and (selection is None or version_order(cached["version"]) > version_order(selection["version"])):
                    selection = cached
                if args.offline and invalid:
                    diagnostic = "Офлайн: повреждённые записи кэша исключены."
            if not args.offline:
                deadline = monotonic() + UPDATE_TIMEOUT
                index = download(INDEX_URL, MAX_INDEX, deadline)
                signature = download(f"{INDEX_URL}.sig", 64, deadline)
                eligible = compatible_releases(verify_index(index, signature, key), targets, public_source=True)
                if eligible:
                    version = max(eligible, key=version_order)
                    if selection is None or version_order(version) > version_order(selection["version"]):
                        release = eligible[version]
                        data = download(release["archive_url"], MAX_ARCHIVE, deadline)
                        selection = cache_release(cache, release, data, index, signature)
                        diagnostic = "Проверенный выпуск готов в пользовательском кэше."
                    else:
                        diagnostic = "Подходящий локальный выпуск уже доступен."
                else:
                    diagnostic = "В подписанном индексе нет стабильного выпуска для указанных версий и загрузчика."
    except ReleaseCheckError as exc:
        diagnostic = str(exc)
    except OSError:
        diagnostic = "Не удалось прочитать или сохранить локальные файлы выпуска."

    if selection is not None:
        return 0, {**result, **selection, "message": diagnostic}
    return 2, {**result, "status": "unknown_compatibility", "message": (
        f"{diagnostic} Совместимость с указанными версиями пока неизвестна. "
        "Подготовку исходников можно продолжить. Для статуса проверенного выпуска подтвердите целевой API и пробу."
    )}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="версия расширения Миры в целевой базе")
    parser.add_argument("--test-target", help="версия расширения Миры в отдельной тестовой базе")
    parser.add_argument("--offline", action="store_true", help="использовать только установленный комплект и локальный кэш")
    parser.add_argument("--index", type=Path, help="локальный подписанный JSON-индекс выпусков")
    parser.add_argument("--signature", type=Path, help="бинарная отсоединённая подпись Ed25519 индекса")
    parser.add_argument("--trusted-public-key", type=Path, help="заранее доверенный открытый ключ Ed25519 в PEM")
    parser.add_argument("--archive", type=Path, help="локальная копия архива для проверки SHA-256")
    args = parser.parse_args()
    for version in (args.target, args.test_target):
        if version is not None and not EXTENSION_VERSION.fullmatch(version):
            parser.error("версия расширения должна состоять из четырёх чисел, например 1.0.4.90")
    provided = (args.index, args.signature, args.trusted_public_key, args.archive)
    if any(provided) and not all(provided):
        parser.error("для проверки архива укажите --index, --signature, --trusted-public-key и --archive вместе")
    status, result = resolve(args)
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
