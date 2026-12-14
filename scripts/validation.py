from __future__ import annotations

import re
from typing import Any

try:
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError, ValidationError
    from referencing import Registry
    from referencing.exceptions import Unresolvable
except ImportError:  # Показываем понятную диагностику вместо ошибки импорта сервера.
    Draft202012Validator = None
    SchemaError = ValidationError = Exception


VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+$")
PLATFORM_PATTERN = re.compile(r"^\d+\.\d+\.\d+$")
SAFE_SKILL_NAME_PATTERN = re.compile(r"^local_[A-Za-z0-9_.-]+$")


class ContractError(ValueError):
    def __init__(self, code: str, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.field = field


def validate_manifest(manifest: dict[str, Any]) -> None:
    validate_manifest_fields(manifest)
    validate_parameters_schema(manifest["parameters"])


def validate_manifest_fields(manifest: dict[str, Any]) -> None:
    if not isinstance(manifest, dict):
        raise ContractError("MANIFEST_NOT_OBJECT", "Manifest должен быть JSON-объектом.")

    for field in ("name", "skill_name", "description", "version", "api_version", "entrypoint", "min_platform", "extension_family"):
        value = manifest.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ContractError("MANIFEST_FIELD_INVALID", f"Поле {field} должно быть непустой строкой.", field)

    for field in ("dangerous", "external_mcp", "require_confirmation"):
        if not isinstance(manifest.get(field), bool):
            raise ContractError("MANIFEST_FIELD_INVALID", f"Поле {field} должно иметь тип boolean.", field)

    if not SAFE_SKILL_NAME_PATTERN.fullmatch(manifest["skill_name"]):
        raise ContractError("SKILL_NAME_INVALID", "skill_name должен начинаться с local_ и быть безопасным именем файла.", "skill_name")
    if not VERSION_PATTERN.fullmatch(manifest["version"]):
        raise ContractError("VERSION_INVALID", "version должна иметь формат major.minor.patch.", "version")
    if manifest["api_version"] != "local-skill-epf/1":
        raise ContractError("API_VERSION_INVALID", "api_version должен быть равен local-skill-epf/1.", "api_version")
    if manifest["entrypoint"] != "ВыполнитьНавык":
        raise ContractError("ENTRYPOINT_INVALID", "entrypoint должен быть равен ВыполнитьНавык.", "entrypoint")
    if not PLATFORM_PATTERN.fullmatch(manifest["min_platform"]):
        raise ContractError("MIN_PLATFORM_INVALID", "min_platform должен иметь формат major.minor.patch.", "min_platform")
    if manifest["extension_family"] != "AI_Агент":
        raise ContractError("EXTENSION_FAMILY_INVALID", "extension_family должен быть равен AI_Агент.", "extension_family")

    computed = {"artifact_id", "sha256", "size_bytes"}.intersection(manifest)
    if computed:
        raise ContractError("COMPUTED_FIELDS_PRESENT", "Исходный manifest содержит вычисляемые поля: " + ", ".join(sorted(computed)))

    if not isinstance(manifest.get("parameters"), dict):
        raise ContractError("PARAMETERS_INVALID", "parameters должен быть объектом JSON Schema.", "parameters")
    validate_compatibility(manifest.get("compatibility"))


def validate_parameters_schema(schema: dict[str, Any]) -> None:
    validate_schema_document(schema)

    if schema.get("type") != "object":
        raise ContractError("JSON_SCHEMA_ROOT_TYPE", "Корень parameters должен иметь type=object.", "parameters.type")
    properties = schema.get("properties")
    required = schema.get("required")
    if not isinstance(properties, dict):
        raise ContractError("JSON_SCHEMA_PROPERTIES", "parameters.properties должен быть объектом.", "parameters.properties")
    if not isinstance(required, list):
        raise ContractError("JSON_SCHEMA_REQUIRED", "parameters.required должен быть массивом.", "parameters.required")
    if len(required) != len(set(required)):
        raise ContractError("JSON_SCHEMA_REQUIRED", "parameters.required содержит повторяющиеся имена.", "parameters.required")
    unknown = [name for name in required if name not in properties]
    if unknown:
        raise ContractError("JSON_SCHEMA_REQUIRED", "Обязательные параметры отсутствуют в properties: " + ", ".join(unknown), "parameters.required")
    _validate_property_descriptions(properties, "parameters.properties")


def validate_schema_document(schema: dict[str, Any]) -> None:
    validator_type = _validator_type()
    try:
        validator_type.check_schema(schema)
    except SchemaError as error:
        raise ContractError("JSON_SCHEMA_INVALID", error.message, _schema_path(error)) from error


def validate_arguments(arguments: dict[str, Any], schema: dict[str, Any]) -> None:
    if not isinstance(arguments, dict):
        raise ContractError("ARGUMENTS_NOT_OBJECT", "Аргументы навыка должны быть JSON-объектом.", "arguments")
    error = _instance_error(arguments, schema)
    if error is not None:
        field = "arguments" + ("." + ".".join(str(item) for item in error.absolute_path) if error.absolute_path else "")
        raise ContractError("ARGUMENT_SCHEMA_MISMATCH", error.message, field)


def validate_instance(value: Any, schema: dict[str, Any], field: str = "result") -> None:
    validator_type = _validator_type()
    try:
        validator_type.check_schema(schema)
    except SchemaError as error:
        raise ContractError("EXPECTATION_SCHEMA_INVALID", error.message, _schema_path(error)) from error
    error = _instance_error(value, schema)
    if error is not None:
        path = field + ("." + ".".join(str(item) for item in error.absolute_path) if error.absolute_path else "")
        raise ContractError("RESULT_SCHEMA_MISMATCH", error.message, path)


def _instance_error(value: Any, schema: dict[str, Any]) -> Any:
    validator = _validator_type()(schema, registry=Registry())
    try:
        return next(validator.iter_errors(value), None)
    except Unresolvable as error:
        raise ContractError("JSON_SCHEMA_REFERENCE_UNAVAILABLE", "Не удалось разрешить ссылку JSON Schema локально.") from error


def validate_compatibility(compatibility: Any) -> None:
    if not isinstance(compatibility, dict):
        raise ContractError("COMPATIBILITY_INVALID", "compatibility должен быть объектом.", "compatibility")
    universal = compatibility.get("universal")
    targets = compatibility.get("targets")
    if not isinstance(universal, bool) or not isinstance(targets, list):
        raise ContractError("COMPATIBILITY_INVALID", "compatibility требует boolean universal и массив targets.", "compatibility")
    if universal and targets:
        raise ContractError("COMPATIBILITY_INVALID", "Универсальный навык не должен содержать targets.", "compatibility.targets")
    if not universal and not targets:
        raise ContractError("COMPATIBILITY_INVALID", "Неуниверсальный навык должен содержать targets.", "compatibility.targets")


def _validate_property_descriptions(properties: dict[str, Any], path: str) -> None:
    for name, schema in properties.items():
        item_path = f"{path}.{name}"
        if not isinstance(schema, dict):
            raise ContractError("JSON_SCHEMA_PROPERTY", f"Схема параметра {name} должна быть объектом.", item_path)
        description = schema.get("description")
        if not isinstance(description, str) or not description.strip():
            raise ContractError("PARAMETER_DESCRIPTION_REQUIRED", f"Параметр {name} должен иметь description.", item_path + ".description")
        nested = schema.get("properties")
        if isinstance(nested, dict):
            _validate_property_descriptions(nested, item_path + ".properties")


def _validator_type() -> Any:
    if Draft202012Validator is None:
        raise ContractError(
            "JSONSCHEMA_UNAVAILABLE",
            'Установите зависимость: python -m pip install "jsonschema>=4.23,<5"',
        )
    return Draft202012Validator


def _schema_path(error: Exception) -> str | None:
    path = getattr(error, "absolute_schema_path", None)
    return None if not path else "parameters." + ".".join(str(item) for item in path)
