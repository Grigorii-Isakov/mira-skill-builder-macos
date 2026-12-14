from __future__ import annotations

from typing import Any

from validation import ContractError, validate_instance, validate_schema_document


class ExpectationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def validate_expectation(expectation: dict[str, Any]) -> None:
    mode = str(expectation.get("mode") or "").strip()
    if mode in {"exact", "subset"}:
        if "value" not in expectation:
            raise ExpectationError("EXPECTATION_INVALID", f"Для mode={mode} требуется поле value.")
        return
    if mode == "schema":
        schema = expectation.get("schema")
        if not isinstance(schema, dict):
            raise ExpectationError("EXPECTATION_INVALID", "Для mode=schema требуется объект schema.")
        try:
            validate_schema_document(schema)
        except ContractError as error:
            raise ExpectationError(error.code, str(error)) from error
        return
    if mode == "number_tolerance":
        if not isinstance(expectation.get("path", ""), str):
            raise ExpectationError("EXPECTATION_INVALID", "number_tolerance.path должен быть строкой.")
        if not _is_number(expectation.get("value")) or not _is_number(expectation.get("tolerance", 0)):
            raise ExpectationError("EXPECTATION_INVALID", "number_tolerance требует числовые value и tolerance.")
        if expectation.get("tolerance", 0) < 0:
            raise ExpectationError("EXPECTATION_INVALID", "number_tolerance.tolerance не может быть отрицательным.")
        return
    if mode == "error":
        code = expectation.get("code")
        message = expectation.get("message_contains")
        if not ((isinstance(code, str) and code) or (isinstance(message, str) and message)):
            raise ExpectationError("EXPECTATION_INVALID", "mode=error требует code или message_contains.")
        return
    raise ExpectationError("EXPECTATION_MODE_UNSUPPORTED", f"Неподдерживаемый режим сравнения: {mode}")


def compare_result(actual: Any, error: dict[str, Any] | None, expectation: dict[str, Any]) -> None:
    validate_expectation(expectation)
    mode = str(expectation.get("mode") or "").strip()
    if mode == "exact":
        expected = expectation.get("value")
        if actual != expected:
            raise ExpectationError("RESULT_NOT_EQUAL", f"Фактический результат не равен ожидаемому: {actual!r} != {expected!r}")
        return
    if mode == "subset":
        expected = expectation.get("value")
        if not _is_subset(expected, actual):
            raise ExpectationError("RESULT_SUBSET_MISMATCH", "Фактический результат не содержит ожидаемое подмножество.")
        return
    if mode == "schema":
        schema = expectation.get("schema")
        if not isinstance(schema, dict):
            raise ExpectationError("EXPECTATION_INVALID", "Для mode=schema требуется объект schema.")
        try:
            validate_instance(actual, schema)
        except ContractError as error:
            raise ExpectationError(error.code, str(error)) from error
        return
    if mode == "number_tolerance":
        actual_number = _value_by_path(actual, str(expectation.get("path") or ""))
        expected_number = expectation.get("value")
        tolerance = expectation.get("tolerance", 0)
        if not _is_number(actual_number) or not _is_number(expected_number) or not _is_number(tolerance):
            raise ExpectationError("EXPECTATION_INVALID", "number_tolerance требует числовые actual, value и tolerance.")
        if abs(actual_number - expected_number) > tolerance:
            raise ExpectationError("RESULT_TOLERANCE_MISMATCH", f"Отклонение {abs(actual_number - expected_number)} больше {tolerance}.")
        return
    if mode == "error":
        if error is None:
            raise ExpectationError("EXPECTED_ERROR_MISSING", "Ожидалась ошибка, но навык завершился успешно.")
        expected_code = expectation.get("code")
        message_part = str(expectation.get("message_contains") or "")
        if expected_code and error.get("code") != expected_code:
            raise ExpectationError("ERROR_CODE_MISMATCH", f"Код ошибки {error.get('code')} не равен {expected_code}.")
        if message_part and message_part.casefold() not in str(error.get("message") or "").casefold():
            raise ExpectationError("ERROR_MESSAGE_MISMATCH", "Сообщение ошибки не содержит ожидаемый фрагмент.")
        return
    raise ExpectationError("EXPECTATION_MODE_UNSUPPORTED", f"Неподдерживаемый режим сравнения: {mode}")


def _is_subset(expected: Any, actual: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and _is_subset(value, actual[key]) for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(expected) <= len(actual) and all(_is_subset(value, actual[index]) for index, value in enumerate(expected))
    return expected == actual


def _value_by_path(value: Any, path: str) -> Any:
    current = value
    if not path:
        return current
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            raise ExpectationError("RESULT_PATH_NOT_FOUND", f"Путь результата не найден: {path}")
    return current


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)
