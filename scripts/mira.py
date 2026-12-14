"""Автономная сборка и проверка бизнес-навыков Миры."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timezone
from tempfile import TemporaryDirectory

import epf_skill_builder as builder
from expectations import ExpectationError, compare_result, validate_expectation
from validation import ContractError, validate_arguments, validate_manifest


SCRIPTS = Path(__file__).resolve().parent
CONNECTION_ENV = "MIRA_1C_CONNECTION"
VERIFICATION_CONTRACT = "mira-skill-verification/1"
RELEASE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:\.[0-9]+)?")
RESERVED_NAME = re.compile(r"CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]", re.IGNORECASE)


def json_object(data: bytes, label: str, *, number_parser=None) -> dict:
    def unique_fields(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("повторяющиеся ключи")
        return result

    def reject_constant(name):
        raise ValueError(f"недопустимое число {name}")

    try:
        value = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_fields,
                           parse_constant=reject_constant, parse_int=number_parser, parse_float=number_parser)
    except (ValueError, UnicodeError) as error:
        raise builder.BuildError(f"{label}: некорректный JSON ({error}).") from error
    if not isinstance(value, dict):
        raise builder.BuildError(f"{label}: требуется JSON-объект.")
    return value


def is_reparse_point(path: Path) -> bool:
    attributes = getattr(path.lstat(), "st_file_attributes", 0)
    return path.is_symlink() or bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def regular_file(directory: Path, name: str) -> Path:
    path = directory
    for part in name.split("/"):
        path = path / part
        try:
            if is_reparse_point(path):
                raise builder.BuildError(f"Файл является ссылкой: {path}")
        except FileNotFoundError as error:
            raise builder.BuildError(f"Файл недоступен: {path}") from error
    if not path.is_file():
        raise builder.BuildError(f"Ожидался обычный файл: {path}")
    return path


def read_json(directory: Path, name: str) -> dict:
    return json_object(regular_file(directory, name).read_bytes(), name)


def safe_filename(name: str) -> None:
    if (name.endswith((" ", ".")) or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or RESERVED_NAME.fullmatch(name.split(".", 1)[0].rstrip())):
        raise builder.BuildError(f"Имя несовместимо с Windows: {name}")


def source_payload(manifest: dict) -> list[str]:
    paths = [item["path"] for item in manifest.get("assets", [])]
    for name in paths:
        safe_filename(name.split("/", 1)[1])
    if manifest.get("pipeline") is not None:
        paths.append("pipeline/processor.py")
    return paths


def check_source_manifest(manifest: dict) -> list[str]:
    builder.validate_manifest(manifest)
    validate_manifest(manifest)
    safe_filename(manifest["skill_name"])
    return source_payload(manifest)


def check_source(directory: Path) -> tuple[dict, list[str]]:
    manifest = read_json(directory, "skill.json")
    paths = ["skill.json", "ObjectModule.bsl", *check_source_manifest(manifest)]
    for name in paths:
        regular_file(directory, name)
    builder.read_object_module(directory)
    builder.pipeline_processor_path(directory, manifest)
    builder.source_asset_paths(directory, manifest)
    builder.find_template_files(builder.DEFAULT_TEMPLATE_DIR)
    return manifest, paths


def release_parts(value: str) -> tuple[int, ...]:
    parts = tuple(int(part) for part in value.split("."))
    return parts + (0,) * (4 - len(parts))


def platform_release(executable: Path) -> tuple[int, ...]:
    folder = executable.parent.name if sys.platform == "darwin" else executable.parent.parent.name
    if RELEASE.fullmatch(folder):
        return release_parts(folder)
    if os.name == "nt":
        version_dll = ctypes.windll.version
        length = version_dll.GetFileVersionInfoSizeW(str(executable), None)
        if length:
            buffer = ctypes.create_string_buffer(length)
            value, size = ctypes.c_void_p(), ctypes.c_uint()
            if (version_dll.GetFileVersionInfoW(str(executable), 0, length, buffer)
                    and version_dll.VerQueryValueW(buffer, "\\", ctypes.byref(value), ctypes.byref(size))
                    and size.value >= 16):
                signature, _, major_minor, patch_build = (ctypes.c_uint32 * 4).from_address(value.value)
                if signature == 0xFEEF04BD:
                    return major_minor >> 16, major_minor & 0xFFFF, patch_build >> 16, patch_build & 0xFFFF
    raise builder.BuildError(f"Не удалось определить версию платформы: {executable}")


def platform_path(path: Path, minimum: str | None = None) -> tuple[Path, tuple[int, ...]]:
    path = path.expanduser().resolve()
    if sys.platform == "darwin":
        if (path.name != "1cv8" or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", path.parent.name)
                or not path.is_file() or not os.access(path, os.X_OK)):
            raise builder.BuildError("Укажите исполняемый файл 1cv8 в каталоге версии платформы вида 8.3.27.1234.")
    elif path.name.casefold() != "1cv8.exe" or not path.is_file():
        raise builder.BuildError(f"Укажите существующий Конфигуратор 1cv8.exe: {path}")
    release = platform_release(path)
    if minimum and release < release_parts(minimum):
        raise builder.BuildError(f"Выбрана платформа {'.'.join(map(str, release))}. Требуется {minimum} или новее.")
    return path, release


def platforms(_args) -> dict:
    paths = set()
    if sys.platform == "darwin":
        for candidate in Path("/opt/1cv8").glob("*/1cv8"):
            try:
                paths.add(platform_path(candidate)[0])
            except (builder.BuildError, OSError, RuntimeError):
                continue
    elif os.name == "nt":
        for variable in ("ProgramFiles", "ProgramFiles(x86)"):
            root = os.getenv(variable)
            if root:
                paths.update(p.resolve() for p in (Path(root) / "1cv8").glob("*/bin/1cv8.exe"))
    explicit = os.getenv("ONEC_PLATFORM_EXE")
    if explicit:
        paths.add(platform_path(Path(explicit))[0])
    installed = [platform_path(path) for path in paths if path.is_file()]
    installed.sort(key=lambda item: (item[1], str(item[0]).casefold()), reverse=True)
    return {"platforms": [{"path": str(path), "version": ".".join(map(str, release))}
                          for path, release in installed]}


def copy_files(source: Path, target: Path, names) -> None:
    for name in names:
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(regular_file(source, name), destination)


def doctor(args) -> dict:
    import mira_macos
    platform, version = platform_path(args.platform)
    targets = mira_macos.preflight(platform, args.bases, args.config)
    return {"preflight": "ok", "platform_version": ".".join(map(str, version)),
            "idle": list(targets), "opened_1c": False}


def validate(args) -> dict:
    manifest, _ = check_source(args.source.resolve())
    return {"skill_name": manifest["skill_name"], "version": manifest["version"], "valid": True}


def build(args) -> dict:
    source, output = args.source.resolve(), args.output.resolve()
    manifest, names = check_source(source)
    platform, _ = platform_path(args.platform, manifest["min_platform"])
    skill_root = output / manifest["skill_name"]
    destination = skill_root / manifest["version"]
    if destination.exists() or destination.is_symlink() or destination == source or destination in source.parents:
        raise builder.BuildError(f"Каталог артефакта уже существует или пересекается с исходником: {destination}")
    skill_root.mkdir(parents=True, exist_ok=True)
    if is_reparse_point(skill_root):
        raise builder.BuildError(f"Каталог результата является ссылкой: {skill_root}")
    with TemporaryDirectory(prefix=".mira-build-", dir=output) as temporary:
        stage = Path(temporary)
        copy_files(source, stage / "input", names)
        copied_manifest, _ = check_source(stage / "input")
        if copied_manifest != manifest:
            raise builder.BuildError("Описание исходника изменилось во время подготовки сборки.")
        built = builder.build_skill_package(stage / "input", builder.DEFAULT_TEMPLATE_DIR,
                                           stage / "out", stage / "work", platform,
                                           stage / "service_ib", keep_work=False)
        final, _ = check_artifact(built)
        built.rename(destination)
    return {"artifact": str(destination), "artifact_id": final["artifact_id"],
            "sha256": final["sha256"], "size_bytes": final["size_bytes"]}


def check_artifact(directory: Path) -> tuple[dict, dict[str, str]]:
    manifest_bytes = regular_file(directory, "manifest.json").read_bytes()
    manifest = json_object(manifest_bytes, "manifest.json")
    source_fields = {key: value for key, value in manifest.items() if key not in builder.COMPUTED_MANIFEST_FIELDS}
    computed = [(f"{manifest.get('skill_name')}.epf", manifest)]
    if isinstance(manifest.get("pipeline"), dict) and isinstance(manifest["pipeline"].get("processor"), dict):
        processor = manifest["pipeline"]["processor"]
        source_fields["pipeline"] = {**manifest["pipeline"], "processor": {
            key: value for key, value in processor.items() if key not in {"sha256", "size_bytes"}
        }}
        computed.append(("pipeline/processor.py", processor))
    if isinstance(manifest.get("assets"), list):
        source_fields["assets"] = [
            {key: value for key, value in item.items() if key not in {"sha256", "size_bytes"}}
            if isinstance(item, dict) else item for item in manifest["assets"]
        ]
    check_source_manifest(source_fields)
    computed.extend((item["path"], item) for item in manifest.get("assets", []))
    if manifest.get("artifact_id") != f"{manifest['skill_name']}@{manifest['version']}":
        raise builder.BuildError("artifact_id не совпадает с именем и версией навыка.")
    digests = {"manifest.json": hashlib.sha256(manifest_bytes).hexdigest()}
    for name, fields in computed:
        path = regular_file(directory, name)
        size = fields.get("size_bytes")
        digest = builder.sha256_file(path)
        if type(size) is not int or size <= 0 or size != path.stat().st_size or digest != fields.get("sha256"):
            raise builder.BuildError(f"Размер или SHA-256 изменились: {name}")
        digests[name] = digest
    builder.source_asset_paths(directory, source_fields)
    return manifest, digests


def test_cases(test_data: bytes, manifest: dict) -> tuple[list[dict], int]:
    tests = json_object(test_data, "Файл тестов")
    cases = tests.get("cases")
    if tests.get("skill_name") != manifest["skill_name"] or not isinstance(cases, list) or not cases:
        raise builder.BuildError("Файл тестов должен содержать правильный skill_name и непустой массив cases.")
    ids = set()
    runtime_cases = []
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            raise builder.BuildError(f"cases[{index}] должен быть объектом.")
        case_id = case.get("id")
        description = case.get("description")
        timeout = case.get("timeout_seconds", 30)
        if (not isinstance(case_id, str) or not case_id.strip() or case_id in ids
                or not isinstance(description, str) or not description.strip()
                or not isinstance(case.get("arguments"), dict) or not isinstance(case.get("expect"), dict)
                or type(timeout) is not int or not 1 <= timeout <= 300):
            raise builder.BuildError(f"Некорректный тест cases[{index}].")
        ids.add(case_id)
        try:
            validate_expectation(case["expect"])
        except (ContractError, ExpectationError) as error:
            raise builder.BuildError(f"cases[{index}] {error.code}: {error}") from error
        try:
            validate_arguments(case["arguments"], manifest["parameters"])
        except ContractError as error:
            if error.code != "ARGUMENT_SCHEMA_MISMATCH" or case["expect"]["mode"].strip() != "error":
                raise builder.BuildError(f"cases[{index}] {error.code}: {error}") from error
            try:
                compare_result(None, {"code": error.code, "message": str(error)}, case["expect"])
            except ExpectationError as mismatch:
                raise builder.BuildError(f"Проверка «{case_id}» не пройдена ({mismatch.code}).") from mismatch
        else:
            runtime_cases.append(case)
    if not runtime_cases:
        raise builder.BuildError("Для проверки EPF требуется хотя бы один случай с допустимыми аргументами.")
    return runtime_cases, len(cases)


def run_com(artifact: Path, tests: Path, platform: Path, cases: list[dict]) -> list:
    runner = SCRIPTS / "verify-com.ps1"
    if not runner.is_file():
        raise builder.BuildError("В комплекте отсутствует scripts/verify-com.ps1.")
    powershell = shutil.which("pwsh")
    if not powershell:
        raise builder.BuildError("Для проверки через COM требуется PowerShell 7 (pwsh).")
    if not os.getenv(CONNECTION_ENV):
        raise builder.BuildError(f"Локально задайте переменную {CONNECTION_ENV} со строкой подключения к тестовой 1С.")
    command = [powershell, "-NoProfile", "-File", str(runner), "-Artifact", str(artifact),
               "-Tests", str(tests), "-Platform", str(platform)]
    completed = subprocess.run(command, capture_output=True, timeout=60 + sum(
        case.get("timeout_seconds", 30) for case in cases
    ))
    if completed.returncode:
        # Верификатор помечает только собственную обезличенную диагностику.
        detail = next((line.removeprefix("MIRA_DIAG:").strip()
                       for line in completed.stderr.decode("utf-8-sig", errors="replace").splitlines()
                       if line.startswith("MIRA_DIAG:")), "")
        secret = os.environ[CONNECTION_ENV]
        if secret in detail or re.search(r"(?i)(?:pwd|password|usr|srvr|ref)\s*=", detail):
            detail = ""
        raise builder.BuildError(f"Проверка 1С через COM завершилась с кодом {completed.returncode}. {detail}".rstrip())
    try:
        response = json_object(completed.stdout, "Ответ verify-com.ps1")
    except builder.BuildError as error:
        raise builder.BuildError("verify-com.ps1 не вернул корректный JSON.") from error
    results = response.get("results")
    if response.keys() != {"results"} or not isinstance(results, list) or len(results) != len(cases):
        raise builder.BuildError("Число или формат результатов verify-com.ps1 не соответствует файлу тестов.")
    return results


def verify(args) -> dict:
    directory = args.artifact.resolve(strict=True)
    receipt = directory / "verification.json"
    receipt.unlink(missing_ok=True)
    manifest, digests = check_artifact(directory)
    platform, release = platform_path(args.platform, manifest["min_platform"])
    test_data = args.tests.read_bytes()
    cases, total = test_cases(test_data, manifest)
    with TemporaryDirectory(prefix=".mira-verify-", dir=directory) as temporary:
        stage = Path(temporary)
        snapshot = stage / "artifact"
        copy_files(directory, snapshot, digests)
        if check_artifact(snapshot)[1] != digests:
            raise builder.BuildError("Артефакт изменился при подготовке проверки.")
        test_snapshot = stage / "tests.json"
        runtime_data = json.dumps({"skill_name": manifest["skill_name"], "cases": cases}, ensure_ascii=False).encode("utf-8")
        test_snapshot.write_bytes(runtime_data)
        environments = []
        if sys.platform == "darwin":
            import mira_macos
            environments = mira_macos.run(snapshot, manifest, cases, platform, args.bases,
                                          hashlib.sha256(test_data).hexdigest(), compare_cases, args.config)
        else:
            compare_cases(cases, run_com(snapshot, test_snapshot, platform, cases))
        if check_artifact(directory)[1] != digests or check_artifact(snapshot)[1] != digests:
            raise builder.BuildError("Артефакт изменился во время проверки.")
        if args.tests.read_bytes() != test_data or test_snapshot.read_bytes() != runtime_data:
            raise builder.BuildError("Файл тестов изменился во время проверки.")
        record = {"contract": VERIFICATION_CONTRACT, "artifact_id": manifest["artifact_id"],
                  "sha256": manifest["sha256"], "files": digests, "status": "passed",
                  "tests_sha256": hashlib.sha256(test_data).hexdigest(), "tests_total": total,
                  "tests_passed": total, "runtime_tests_passed": len(cases), "platform_version": ".".join(map(str, release)),
                  "verified_at": datetime.now(timezone.utc).isoformat()}
        if sys.platform == "darwin":
            record.update(backend=mira_macos.BACKEND, environments=environments)
            mira_macos.check_receipt(record, manifest, args.tests, args.bases, test_cases)
        ready = stage / receipt.name
        ready.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        ready.replace(receipt)
    return {"verification": str(receipt), "artifact_id": manifest["artifact_id"],
            "tests_passed": total, "runtime_tests_passed": len(cases),
            **({"environments": environments} if environments else {})}


def compare_cases(cases, results):
    for case, actual in zip(cases, results, strict=True):
        error = actual.get("error") if isinstance(actual, dict) else None
        try:
            if error is not None and (not isinstance(error, dict) or case["expect"]["mode"].strip() != "error"):
                raise ExpectationError("UNEXPECTED_EPF_ERROR", "Неожиданная ошибка навыка.")
            compare_result(actual, error, case["expect"])
        except (ExpectationError, ContractError) as exc:
            raise builder.BuildError(f"Проверка «{case['id']}» не пройдена ({exc.code}).") from exc


def package(args) -> dict:
    directory = args.artifact.resolve(strict=True)
    manifest, digests = check_artifact(directory)
    receipt = read_json(directory, "verification.json")
    count = receipt.get("tests_total")
    runtime = receipt.get("runtime_tests_passed")
    if (receipt.get("contract") != VERIFICATION_CONTRACT or receipt.get("status") != "passed"
            or receipt.get("artifact_id") != manifest["artifact_id"] or receipt.get("sha256") != manifest["sha256"]
            or receipt.get("files") != digests or type(count) is not int or count < 1
            or type(receipt.get("tests_passed")) is not int or count != receipt["tests_passed"]
            or type(runtime) is not int or not 1 <= runtime <= count):
        raise builder.BuildError("Нужна успешная проверка текущего манифеста, EPF и материалов.")
    if sys.platform == "darwin":
        import mira_macos
        mira_macos.check_receipt(receipt, manifest, args.tests, args.bases, test_cases)
    archive_name = f"{manifest['skill_name']}-{manifest['version']}.zip"
    final = directory / archive_name
    if final.exists() or final.is_symlink():
        raise builder.BuildError(f"Архив уже существует: {final}")
    with TemporaryDirectory(prefix=".mira-package-", dir=directory) as temporary:
        stage = Path(temporary)
        copy_files(directory, stage, digests)
        if check_artifact(stage)[1] != digests:
            raise builder.BuildError("Артефакт изменился при подготовке упаковки.")
        staged = builder.build_package_archive(stage, stage / "manifest.json", stage / f"{manifest['skill_name']}.epf",
                                               manifest["skill_name"], manifest["version"],
                                               builder.verify_pipeline_processor(stage, manifest),
                                               builder.verify_assets(stage, manifest))
        if check_artifact(directory)[1] != digests or read_json(directory, "verification.json") != receipt:
            raise builder.BuildError("Артефакт или квитанция изменились во время упаковки.")
        if sys.platform == "darwin":
            mira_macos.check_receipt(receipt, manifest, args.tests, args.bases, test_cases)
            mira_macos.check_zip(staged, digests)
        if os.name == "nt":
            staged.rename(final)
        else:
            os.link(staged, final)
    return {"archive": str(final), "artifact_id": manifest["artifact_id"], "sha256": builder.sha256_file(final)}


class JsonNumber(str):
    """Исходное написание числа из захвата."""


def exact_json(value) -> str:
    if isinstance(value, JsonNumber):
        return value
    if isinstance(value, dict):
        return "{" + ",".join(f"{exact_json(key)}:{exact_json(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(map(exact_json, value)) + "]"
    return json.dumps(value, ensure_ascii=False)


def native_input(args) -> dict:
    try:
        capture = json_object(args.capture.read_bytes(), "Захват COM", number_parser=JsonNumber)
    except (builder.BuildError, RecursionError) as error:
        raise builder.BuildError("Захват COM не содержит корректного JSON.") from error
    results = capture.get("results")
    if capture.keys() != {"results"} or not isinstance(results, list) or not results:
        raise builder.BuildError("Ожидался непустой массив results в захвате COM.")
    if not 0 <= args.index < len(results):
        raise builder.BuildError("Индекс должен указывать на существующий элемент results.")
    payload = results[args.index]
    if payload in (None, [], {}) or isinstance(payload, str) and not payload.strip():
        raise builder.BuildError("Выбранный результат COM пуст.")
    if isinstance(payload, dict):
        error = payload.get("error")
        errors = payload.get("errors")
        if (error is not None and (not isinstance(error, str) or error.strip())
                or (errors.strip() if isinstance(errors, str) else errors)
                or payload.get("success") is False or payload.get("ok") is False
                or payload.get("status") in ("error", "failed", "not_available")):
            raise builder.BuildError("Выбранный результат COM содержит ошибку.")
    result = {
        "data": "Структура",
        "value": {"value": payload},
        "table": {"columns": [], "rows": [], "total": 0},
        "documents": [],
        "total": 0,
        "_source": {
            "display_name": "Учебная база",
            "configuration_name": "Учебная конфигурация",
            "infobase_id": "00000000-0000-0000-0000-000000000001",
            "executor_id": "native-input-fixture",
            "role": "primary",
        },
    }
    try:
        data = (exact_json(result) + "\n").encode("utf-8", errors="backslashreplace")
    except RecursionError as error:
        raise builder.BuildError("Выбранный результат COM слишком глубоко вложен.") from error
    safe_filename(args.output.name)
    with TemporaryDirectory(prefix=".mira-native-input-", dir=args.output.parent) as temporary:
        staged = Path(temporary) / "input.json"
        staged.write_bytes(data)
        try:
            if os.name == "nt":
                staged.rename(args.output)
            else:
                os.link(staged, args.output)
        except FileExistsError as error:
            raise builder.BuildError("Выходной файл уже существует.") from error
    return {"output": str(args.output.absolute())}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    actions = ((platforms, ()), (validate, ("source",)), (build, ("source", "platform", "output")),
                             (verify, ("artifact", "tests", "platform")), (package, ("artifact",)))
    if sys.platform == "darwin":
        actions += ((doctor, ("platform",)),)
    for action, required in actions:
        command = commands.add_parser(action.__name__)
        for argument in required:
            command.add_argument(f"--{argument}", type=Path, required=True)
        if sys.platform == "darwin" and action in (verify, package, doctor):
            if action in (verify, doctor):
                command.add_argument("--config", type=Path, help="Локальный файл настроек тестовых баз JSON.")
            command.add_argument("--bases", required=True, choices=["BP", "ERP"], nargs="+",
                                 help="Файловые тестовые копии. Для обеих укажите BP ERP.")
            if action is package:
                command.add_argument("--tests", type=Path, required=True)
        command.set_defaults(action=action)
    command = commands.add_parser("native-input", help="Подготовить вход песочницы из результата COM.")
    command.add_argument("--capture", type=Path, required=True)
    command.add_argument("--index", type=int, required=True, help="Индекс результата с нуля.")
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(action=native_input)
    args = parser.parse_args(argv)
    try:
        result = args.action(args)
    except (builder.BuildError, ContractError, OSError, ValueError) as error:
        code = f"{error.code}: " if isinstance(error, ContractError) else ""
        print(f"{code}{error}", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print("Истекло время ожидания 1С. Проверьте состояние задания до следующего запуска.", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
