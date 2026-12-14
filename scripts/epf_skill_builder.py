#!/usr/bin/env python3
"""Build minimal 1C EPF skill packages from an object module and JSON manifest."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

TOOL_ROOT = Path(__file__).resolve().parent
DEFAULT_TEMPLATE_DIR = TOOL_ROOT / "template"

API_VERSION = "local-skill-epf/1"
BUNDLE_VERSION = "local-business-skill/1"
PIPELINE_CONTRACT = "local-business-pipeline/1"
ENTRYPOINT = "ВыполнитьНавык"
COMPUTED_MANIFEST_FIELDS = {"artifact_id", "sha256", "size_bytes"}
REQUIRED_STRING_FIELDS = {
    "name",
    "skill_name",
    "description",
    "version",
    "api_version",
    "entrypoint",
    "min_platform",
    "extension_family",
}
REQUIRED_BOOL_FIELDS = {"dangerous", "external_mcp", "require_confirmation"}
SKILL_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
ASSET_PATH_PATTERN = re.compile(r"^assets/[^/\\\x00-\x1f]+$")
MAX_ASSETS = 20
MAX_ASSET_BYTES = 1024 * 1024
MAX_ASSETS_TOTAL_BYTES = 5 * 1024 * 1024
RELEASE_PATTERN = re.compile(r"^\d+(?:\.\d+)*$")
ENTRYPOINT_PATTERN = re.compile(
    rf"^\s*Функция\s+{ENTRYPOINT}\s*\(\s*Контекст\s*\)\s+Экспорт\b",
    re.IGNORECASE | re.MULTILINE,
)
FORBIDDEN_XML_OBJECTS = {"Attribute", "TabularSection", "Template", "Command"}


class BuildError(RuntimeError):
    pass


def validate_release(value: object, field: str, target_index: int) -> None:
    if value is None:
        return
    if not isinstance(value, str) or not RELEASE_PATTERN.fullmatch(value):
        raise BuildError(
            f"compatibility.targets[{target_index}].{field} должен быть "
            "версией из числовых частей через точку или null."
        )


def release_parts(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split("."))


def validate_compatibility(manifest: dict) -> None:
    compatibility = manifest.get("compatibility")
    if not isinstance(compatibility, dict):
        raise BuildError("Поле compatibility должно быть объектом.")

    universal = compatibility.get("universal")
    targets = compatibility.get("targets")
    if not isinstance(universal, bool):
        raise BuildError("Поле compatibility.universal должно иметь тип boolean.")
    if not isinstance(targets, list):
        raise BuildError("Поле compatibility.targets должно быть массивом.")
    if universal and targets:
        raise BuildError("Для универсального навыка compatibility.targets должен быть пустым.")
    if not universal and not targets:
        raise BuildError("Для неуниверсального навыка compatibility.targets не должен быть пустым.")

    for target_index, target in enumerate(targets):
        if not isinstance(target, dict):
            raise BuildError(f"compatibility.targets[{target_index}] должен быть объектом.")

        configuration = target.get("configuration")
        if not isinstance(configuration, str) or not configuration.strip():
            raise BuildError(
                f"compatibility.targets[{target_index}].configuration должен быть "
                "непустой строкой."
            )

        for field in ("min_release", "max_release", "tested_through"):
            validate_release(target.get(field), field, target_index)

        min_release = target.get("min_release")
        max_release = target.get("max_release")
        if min_release and max_release and release_parts(min_release) > release_parts(max_release):
            raise BuildError(
                f"compatibility.targets[{target_index}]: min_release больше max_release."
            )

        required_metadata = target.get("required_metadata", [])
        if not isinstance(required_metadata, list):
            raise BuildError(
                f"compatibility.targets[{target_index}].required_metadata должен быть массивом."
            )
        for requirement_index, requirement in enumerate(required_metadata):
            if not isinstance(requirement, dict):
                raise BuildError(
                    f"compatibility.targets[{target_index}].required_metadata"
                    f"[{requirement_index}] должен быть объектом."
                )
            path = requirement.get("path")
            if not isinstance(path, str) or not path.strip():
                raise BuildError(
                    f"compatibility.targets[{target_index}].required_metadata"
                    f"[{requirement_index}].path должен быть непустой строкой."
                )
            # Виды объектов, поддержанные AI_EPFSkillInstaller.НайтиМетаданныеПоПути.
            if path.split(".", 1)[0].lower() not in {
                "catalog", "document", "informationregister", "accumulationregister",
                "accountingregister", "chartofaccounts", "enumeration", "commonmodule",
            }:
                raise BuildError(f"Загрузчик EPF не поддерживает вид метаданных в пути: {path}")
            expected_type = requirement.get("type")
            if expected_type is not None and (
                not isinstance(expected_type, str) or not expected_type.strip()
            ):
                raise BuildError(
                    f"compatibility.targets[{target_index}].required_metadata"
                    f"[{requirement_index}].type должен быть непустой строкой или отсутствовать."
                )


def read_log(log_path: Path) -> str:
    if not log_path.exists():
        return ""

    raw = log_path.read_bytes()
    for encoding in ("utf-8-sig", "utf-16", "cp1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def run_platform(command: list[str], log_path: Path, *, cwd: Path = TOOL_ROOT) -> None:
    environment = os.environ.copy()
    environment.pop("MIRA_1C_CONNECTION", None)
    environment.pop("MIRA_MAC_CONFIG", None)
    if sys.platform == "darwin":
        if not os.access("/usr/bin/sandbox-exec", os.X_OK):
            raise BuildError("Для изолированной сборки нужен sandbox-exec.")
        command = ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network-outbound)", *command]
    completed = subprocess.run(
        command,
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=environment,
        timeout=600,
    )
    if completed.returncode == 0:
        return

    raise BuildError(
        f"Конфигуратор завершился с кодом {completed.returncode}.\n"
        f"stdout:\n{completed.stdout}\n"
        f"stderr:\n{completed.stderr}\n"
        f"log:\n{read_log(log_path)}"
    )


def ensure_service_ib(platform: Path, service_ib: Path) -> None:
    service_ib.mkdir(parents=True, exist_ok=True)
    database_file = service_ib / "1Cv8.1CD"
    if database_file.is_file() and database_file.stat().st_size > 0:
        return

    log_path = service_ib.parent / "create_service_ib.log"
    run_platform(
        [
            str(platform),
            "CREATEINFOBASE",
            f'File="{service_ib}";' if sys.platform == "darwin" else f"File={service_ib.name};",
            "/DisableStartupMessages",
            "/DisableStartupDialogs",
            "/Out",
            str(log_path),
        ],
        log_path,
        cwd=service_ib.parent,
    )
    if not database_file.is_file() or database_file.stat().st_size == 0:
        raise BuildError(f"Служебная база не создана: {service_ib}")


def load_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as error:
        raise BuildError(f"Файл manifest не найден: {path}") from error
    except json.JSONDecodeError as error:
        raise BuildError(f"Некорректный JSON в {path}: {error}") from error

    if not isinstance(value, dict):
        raise BuildError("Корнем skill.json должен быть объект JSON.")
    return value


def validate_manifest(manifest: dict) -> None:
    computed = sorted(COMPUTED_MANIFEST_FIELDS.intersection(manifest))
    if computed:
        raise BuildError(
            "Исходный skill.json содержит вычисляемые поля: " + ", ".join(computed)
        )

    for field in sorted(REQUIRED_STRING_FIELDS):
        value = manifest.get(field)
        if not isinstance(value, str) or not value.strip():
            raise BuildError(f"Поле {field} должно быть непустой строкой.")

    for field in sorted(REQUIRED_BOOL_FIELDS):
        if not isinstance(manifest.get(field), bool):
            raise BuildError(f"Поле {field} должно иметь тип boolean.")

    parameters = manifest.get("parameters")
    if not isinstance(parameters, dict):
        raise BuildError("Поле parameters должно быть объектом JSON Schema.")

    skill_name = manifest["skill_name"]
    if not SKILL_NAME_PATTERN.fullmatch(skill_name):
        raise BuildError(
            "skill_name должен начинаться с латинской буквы и содержать только "
            "латинские буквы, цифры, точку, дефис или подчеркивание."
        )
    if not skill_name.startswith("local_"):
        raise BuildError("skill_name должен начинаться с префикса local_.")

    if manifest["api_version"] != API_VERSION:
        raise BuildError(f"api_version должен быть равен {API_VERSION}.")
    if manifest["entrypoint"] != ENTRYPOINT:
        raise BuildError(f"entrypoint должен быть равен {ENTRYPOINT}.")

    validate_compatibility(manifest)
    validate_pipeline(manifest)
    validate_assets(manifest)


def validate_assets(manifest: dict) -> None:
    assets = manifest.get("assets", [])
    if not isinstance(assets, list) or len(assets) > MAX_ASSETS:
        raise BuildError(f"assets должен быть массивом не более {MAX_ASSETS} файлов.")
    paths = set()
    for item in assets:
        if not isinstance(item, dict):
            raise BuildError("Каждый элемент assets должен быть объектом.")
        path = item.get("path")
        if (not isinstance(path, str) or not ASSET_PATH_PATTERN.fullmatch(path)
                or path.endswith(("/.", "/.."))):
            raise BuildError("assets.path должен быть именем файла внутри assets/ без вложенных каталогов.")
        if path.casefold() in paths:
            raise BuildError(f"Повторяется файл assets: {path}")
        paths.add(path.casefold())
        if not isinstance(item.get("description"), str) or not item["description"].strip():
            raise BuildError(f"Для {path} требуется описание назначения.")
        if {"sha256", "size_bytes"}.intersection(item):
            raise BuildError(f"Для {path} SHA-256 и размер вычисляет сборщик.")


def source_asset_paths(skill_dir: Path, manifest: dict) -> list[Path]:
    paths = []
    total = 0
    asset_root = (skill_dir / "assets").resolve()
    for item in manifest.get("assets", []):
        path = (skill_dir / item["path"]).resolve()
        if path.parent != asset_root or not path.is_file():
            raise BuildError(f"Файл ресурса навыка не найден: {item['path']}")
        size = path.stat().st_size
        total += size
        if size == 0 or size > MAX_ASSET_BYTES or total > MAX_ASSETS_TOTAL_BYTES:
            raise BuildError(f"Недопустимый размер ресурса навыка: {item['path']}")
        paths.append(path)
    return paths


def validate_pipeline(manifest: dict) -> None:
    pipeline = manifest.get("pipeline")
    bundle_version = manifest.get("bundle_version")
    if pipeline is None:
        if bundle_version is not None:
            raise BuildError("bundle_version допускается только вместе с pipeline.")
        return
    if bundle_version != BUNDLE_VERSION:
        raise BuildError(f"bundle_version должен быть равен {BUNDLE_VERSION}.")
    if not isinstance(pipeline, dict):
        raise BuildError("Поле pipeline должно быть объектом.")

    pipeline_id = pipeline.get("id")
    if not isinstance(pipeline_id, str) or not SKILL_NAME_PATTERN.fullmatch(pipeline_id):
        raise BuildError("pipeline.id должен быть безопасным непустым идентификатором.")

    public_tool = pipeline.get("public_tool")
    if not isinstance(public_tool, dict):
        raise BuildError("pipeline.public_tool должен быть объектом.")
    for field in ("name", "description"):
        if not isinstance(public_tool.get(field), str) or not public_tool[field].strip():
            raise BuildError(f"pipeline.public_tool.{field} должен быть непустой строкой.")
    if not SKILL_NAME_PATTERN.fullmatch(public_tool["name"]):
        raise BuildError("pipeline.public_tool.name содержит недопустимые символы.")
    if not public_tool["name"].startswith("local_"):
        raise BuildError("pipeline.public_tool.name должен начинаться с local_.")
    if public_tool["name"] == manifest["skill_name"]:
        raise BuildError("Публичный pipeline tool не должен совпадать с техническим EPF-навыком.")
    if not isinstance(public_tool.get("parameters"), dict):
        raise BuildError("pipeline.public_tool.parameters должен быть объектом JSON Schema.")

    source_arguments = pipeline.get("source_arguments")
    if not isinstance(source_arguments, list) or not all(
        isinstance(name, str) and name for name in source_arguments
    ):
        raise BuildError("pipeline.source_arguments должен быть массивом непустых строк.")
    if len(source_arguments) != len(set(source_arguments)):
        raise BuildError("pipeline.source_arguments не должен содержать дубликаты.")
    source_properties = manifest["parameters"].get("properties")
    public_properties = public_tool["parameters"].get("properties")
    if not isinstance(source_properties, dict) or not isinstance(public_properties, dict):
        raise BuildError("Схемы EPF и публичного pipeline tool должны содержать properties.")
    unknown_arguments = [
        name
        for name in source_arguments
        if name not in source_properties or name not in public_properties
    ]
    if unknown_arguments:
        raise BuildError(
            "pipeline.source_arguments отсутствуют в одной из схем: "
            + ", ".join(unknown_arguments)
        )

    processor = pipeline.get("processor")
    if not isinstance(processor, dict):
        raise BuildError("pipeline.processor должен быть объектом.")
    if processor.get("path") != "pipeline/processor.py":
        raise BuildError("pipeline.processor.path должен быть равен pipeline/processor.py.")
    if processor.get("contract") != PIPELINE_CONTRACT:
        raise BuildError(
            f"pipeline.processor.contract должен быть равен {PIPELINE_CONTRACT}."
        )
    if not isinstance(processor.get("input_contract"), str) or not processor["input_contract"].strip():
        raise BuildError("pipeline.processor.input_contract должен быть непустой строкой.")
    computed = {"sha256", "size_bytes"}.intersection(processor)
    if computed:
        raise BuildError(
            "Исходный skill.json содержит вычисляемые поля processor: "
            + ", ".join(sorted(computed))
        )

    output = pipeline.get("output")
    if not isinstance(output, dict):
        raise BuildError("pipeline.output должен быть объектом.")
    for field in ("default_file_name", "media_type"):
        if not isinstance(output.get(field), str) or not output[field].strip():
            raise BuildError(f"pipeline.output.{field} должен быть непустой строкой.")
    if any(character in output["default_file_name"] for character in ("/", "\\", "\r", "\n")):
        raise BuildError("pipeline.output.default_file_name должен быть именем файла без пути.")


def pipeline_processor_path(skill_dir: Path, manifest: dict) -> Path | None:
    if manifest.get("pipeline") is None:
        return None
    processor_path = skill_dir / "pipeline" / "processor.py"
    if not processor_path.is_file() or processor_path.stat().st_size == 0:
        raise BuildError(f"Постпроцессор pipeline не найден или пуст: {processor_path}")
    return processor_path


def read_object_module(skill_dir: Path) -> str:
    module_path = skill_dir / "ObjectModule.bsl"
    try:
        source = module_path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as error:
        raise BuildError(f"Объектный модуль не найден: {module_path}") from error

    if not ENTRYPOINT_PATTERN.search(source):
        raise BuildError(
            f"В ObjectModule.bsl не найдена экспортная функция "
            f"{ENTRYPOINT}(Контекст)."
        )
    return source


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def find_template_files(template_dir: Path) -> tuple[Path, Path]:
    if not template_dir.is_dir():
        raise BuildError(
            f"XML-каркас не инициализирован: {template_dir}. "
            "Сначала выполните init-template с пустой EPF."
        )

    root_xml_files = sorted(path for path in template_dir.glob("*.xml") if path.is_file())
    if len(root_xml_files) != 1:
        raise BuildError(
            f"В template должен быть ровно один корневой XML, найдено: {len(root_xml_files)}."
        )

    object_modules = sorted(template_dir.rglob("ObjectModule.bsl"))
    if len(object_modules) != 1:
        raise BuildError(
            f"В template должен быть ровно один ObjectModule.bsl, найдено: {len(object_modules)}."
        )

    all_bsl = sorted(template_dir.rglob("*.bsl"))
    allowed_bsl = set(object_modules)
    form_modules = [
        path for path in all_bsl
        if path not in object_modules and {"Form", "Forms"}.intersection(path.parts)
    ]
    if len(form_modules) > 1:
        raise BuildError(
            f"В template должно быть не больше одного модуля формы, найдено: {len(form_modules)}."
        )
    allowed_bsl.update(form_modules)
    if set(all_bsl) != allowed_bsl:
        extras = sorted(str(path.relative_to(template_dir)) for path in set(all_bsl) - allowed_bsl)
        raise BuildError("XML-каркас содержит дополнительные BSL-модули: " + ", ".join(extras))

    root_xml = root_xml_files[0]
    try:
        xml_root = ET.parse(root_xml).getroot()
    except ET.ParseError as error:
        raise BuildError(f"Некорректный XML-каркас {root_xml}: {error}") from error

    found_objects = sorted(
        {local_name(element.tag) for element in xml_root.iter()}.intersection(FORBIDDEN_XML_OBJECTS)
    )
    if found_objects:
        raise BuildError(
            "XML-каркас содержит запрещенные объекты метаданных: " + ", ".join(found_objects)
        )

    return root_xml, object_modules[0]


def metadata_name_for_skill(skill_name: str) -> str:
    safe_name = re.sub(r"[^A-Za-z0-9_]", "_", skill_name)
    suffix = hashlib.sha256(skill_name.encode("utf-8")).hexdigest()[:8]
    return f"{safe_name[:70]}_{suffix}"


def specialize_template(
    root_xml: Path,
    object_module: Path,
    skill_name: str,
) -> tuple[Path, Path]:
    namespaces = list(ET.iterparse(root_xml, events=("start-ns",)))
    for _, (prefix, uri) in namespaces:
        ET.register_namespace(prefix or "", uri)

    tree = ET.parse(root_xml)
    xml_root = tree.getroot()
    processors = [
        element for element in xml_root.iter()
        if local_name(element.tag) == "ExternalDataProcessor"
    ]
    if len(processors) != 1:
        raise BuildError(
            "В XML-каркасе должен быть ровно один ExternalDataProcessor."
        )

    metadata_name = metadata_name_for_skill(skill_name)
    processor = processors[0]
    processor.set(
        "uuid",
        str(uuid5(NAMESPACE_URL, f"ai-agent:epf-skill:{skill_name}:metadata")),
    )

    id_elements = {
        local_name(element.tag): element
        for element in processor.iter()
        if local_name(element.tag) in {"ClassId", "ObjectId", "TypeId", "ValueId"}
    }
    if set(id_elements) != {"ClassId", "ObjectId", "TypeId", "ValueId"}:
        raise BuildError("В XML-каркасе отсутствуют идентификаторы объектного типа EPF.")
    for field in {"ObjectId", "TypeId", "ValueId"}:
        element = id_elements[field]
        element.text = str(
            uuid5(NAMESPACE_URL, f"ai-agent:epf-skill:{skill_name}:{field}")
        )

    generated_types = [
        element for element in processor.iter()
        if local_name(element.tag) == "GeneratedType"
    ]
    names = [
        element for element in processor.iter()
        if local_name(element.tag) == "Name"
    ]
    if len(generated_types) != 1 or len(names) != 1:
        raise BuildError("В XML-каркасе не найдены имя и объектный тип EPF.")
    template_name = str(names[0].text or "")
    generated_types[0].set(
        "name",
        f"ExternalDataProcessorObject.{metadata_name}",
    )
    names[0].text = metadata_name

    source_dir = root_xml.parent
    metadata_dir = object_module.parents[1]
    renamed_metadata_dir = source_dir / metadata_name
    renamed_root_xml = source_dir / f"{metadata_name}.xml"
    metadata_dir.rename(renamed_metadata_dir)
    root_xml.rename(renamed_root_xml)
    tree.write(renamed_root_xml, encoding="utf-8", xml_declaration=True)
    for metadata_file in [renamed_root_xml, *renamed_metadata_dir.rglob("*")]:
        if metadata_file.is_file() and metadata_file.suffix in {".xml", ".form"}:
            text = metadata_file.read_text(encoding="utf-8-sig")
            if template_name in text:
                metadata_file.write_text(text.replace(template_name, metadata_name), encoding="utf-8")
    return renamed_root_xml, renamed_metadata_dir / "Ext" / "ObjectModule.bsl"


def replace_directory(source: Path, destination: Path) -> None:
    backup = destination.with_name(destination.name + ".backup")
    if backup.exists():
        shutil.rmtree(backup)

    if destination.exists():
        destination.rename(backup)

    try:
        source.rename(destination)
    except Exception:
        if backup.exists() and not destination.exists():
            backup.rename(destination)
        raise
    else:
        if backup.exists():
            shutil.rmtree(backup)


def build_epf(
    root_xml: Path,
    output_epf: Path,
    platform: Path,
    service_ib: Path,
) -> None:
    ensure_service_ib(platform, service_ib)
    output_epf.parent.mkdir(parents=True, exist_ok=True)
    log_path = output_epf.with_suffix(".build.log")
    run_platform(
        [
            str(platform),
            "DESIGNER",
            *(["/DisableStartupDialogs", "/DisableStartupMessages"] if sys.platform == "darwin" else []),
            "/F",
            str(service_ib),
            "/LoadExternalDataProcessorOrReportFromFiles",
            str(root_xml),
            str(output_epf),
            "/Out",
            str(log_path),
        ],
        log_path,
    )
    if not output_epf.is_file() or output_epf.stat().st_size == 0:
        raise BuildError(f"Конфигуратор не создал EPF: {output_epf}")
    log_path.unlink(missing_ok=True)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def final_manifest(
    source_manifest: dict,
    epf_path: Path,
    processor_path: Path | None = None,
    asset_paths: list[Path] | None = None,
) -> dict:
    result = dict(source_manifest)
    result["artifact_id"] = f"{result['skill_name']}@{result['version']}"
    result["sha256"] = sha256_file(epf_path)
    result["size_bytes"] = epf_path.stat().st_size
    if processor_path is not None:
        result["pipeline"] = dict(result["pipeline"])
        result["pipeline"]["processor"] = dict(result["pipeline"]["processor"])
        result["pipeline"]["processor"]["sha256"] = sha256_file(processor_path)
        result["pipeline"]["processor"]["size_bytes"] = processor_path.stat().st_size
    if asset_paths:
        result["assets"] = [
            {**item, "sha256": sha256_file(path), "size_bytes": path.stat().st_size}
            for item, path in zip(result["assets"], asset_paths, strict=True)
        ]
    return result


def build_package_archive(
    package_dir: Path,
    manifest_path: Path,
    epf_path: Path,
    skill_name: str,
    version: str,
    processor_path: Path | None = None,
    asset_paths: list[Path] | None = None,
) -> Path:
    archive_path = package_dir / f"{skill_name}-{version}.zip"
    with zipfile.ZipFile(
        archive_path,
        "w",
        compression=zipfile.ZIP_DEFLATED,
    ) as archive:
        archive.write(manifest_path, "manifest.json")
        archive.write(epf_path, epf_path.name)
        if processor_path is not None:
            archive.write(processor_path, "pipeline/processor.py")
        for path in asset_paths or []:
            archive.write(path, f"assets/{path.name}")
    return archive_path


def verify_pipeline_processor(artifact_dir: Path, manifest: dict) -> Path | None:
    pipeline = manifest.get("pipeline")
    if not isinstance(pipeline, dict):
        return None
    processor = pipeline.get("processor")
    if not isinstance(processor, dict):
        raise BuildError("В итоговом manifest отсутствует pipeline.processor.")
    processor_path = artifact_dir / "pipeline" / "processor.py"
    if (
        not processor_path.is_file()
        or processor_path.stat().st_size != processor.get("size_bytes")
        or sha256_file(processor_path) != processor.get("sha256")
    ):
        raise BuildError("Постпроцессор отсутствует или не совпадает с manifest.")
    return processor_path


def verify_assets(artifact_dir: Path, manifest: dict) -> list[Path]:
    paths = []
    for item in manifest.get("assets", []):
        path = artifact_dir / item["path"]
        if (not path.is_file() or path.stat().st_size != item.get("size_bytes")
                or sha256_file(path) != item.get("sha256")):
            raise BuildError(f"Ресурс навыка отсутствует или не совпадает с manifest: {item['path']}")
        paths.append(path)
    return paths


def build_skill_package(
    skill_dir: Path,
    template_dir: Path,
    output_root: Path,
    work_root: Path,
    platform: Path,
    service_ib: Path,
    keep_work: bool,
) -> Path:
    skill_dir = skill_dir.resolve()
    manifest = load_json(skill_dir / "skill.json")
    validate_manifest(manifest)
    destination = output_root / manifest["skill_name"] / manifest["version"]
    if destination.exists():
        raise BuildError(
            f"Версия {manifest['skill_name']}@{manifest['version']} уже собрана: "
            f"{destination}. Повышайте version перед следующей сборкой."
        )
    object_module = read_object_module(skill_dir)
    processor_source = pipeline_processor_path(skill_dir, manifest)
    asset_sources = source_asset_paths(skill_dir, manifest)
    find_template_files(template_dir)

    work_root.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix=f"{manifest['skill_name']}_", dir=work_root))
    package_dir = work_dir / "package"
    source_dir = work_dir / "source"
    try:
        shutil.copytree(template_dir, source_dir)
        root_xml, template_module = find_template_files(source_dir)
        root_xml, template_module = specialize_template(
            root_xml,
            template_module,
            manifest["skill_name"],
        )
        template_module.write_text(object_module, encoding="utf-8")

        package_dir.mkdir()
        epf_path = package_dir / f"{manifest['skill_name']}.epf"
        build_epf(root_xml, epf_path, platform, service_ib)

        packaged_processor = None
        if processor_source is not None:
            packaged_processor = package_dir / "pipeline" / "processor.py"
            packaged_processor.parent.mkdir(parents=True)
            shutil.copy2(processor_source, packaged_processor)

        packaged_assets = []
        for source in asset_sources:
            target = package_dir / "assets" / source.name
            target.parent.mkdir(exist_ok=True)
            shutil.copy2(source, target)
            packaged_assets.append(target)

        result_manifest = final_manifest(manifest, epf_path, packaged_processor, packaged_assets)
        manifest_path = package_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps(result_manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        replace_directory(package_dir, destination)
        return destination
    finally:
        if not keep_work:
            shutil.rmtree(work_dir, ignore_errors=True)
