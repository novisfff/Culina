from __future__ import annotations

from typing import Any

from app.ai.errors import AIConflictError


DATABASE_LOCK_CONFLICT_CODES = {1205, 1213, 3572}
DATABASE_LOCK_CONFLICT_MARKERS = (
    "lock wait timeout",
    "deadlock found",
    "nowait",
)


def parse_expected_row_version(
    value: Any,
    *,
    field_name: str = "expectedRowVersion",
) -> int:
    if value is None:
        raise ValueError(f"修改或删除操作必须提供 {field_name}")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} 必须是大于等于 1 的整数")
    return int(value)


def parse_optional_expected_row_version(
    value: Any,
    *,
    field_name: str = "expectedRowVersion",
) -> int | None:
    if value is None:
        return None
    return parse_expected_row_version(value, field_name=field_name)


def assert_row_version_matches(
    *,
    actual: int | None,
    expected: Any,
    label: str,
    field_name: str = "expectedRowVersion",
) -> None:
    if actual is None:
        raise AIConflictError(f"{label} 缺少版本信息，无法确认是否被修改")
    expected_version = parse_expected_row_version(expected, field_name=field_name)
    if int(actual) != expected_version:
        raise AIConflictError(f"{label} 已被其他修改更新，请刷新后重试")


def is_database_lock_conflict(exc: BaseException) -> bool:
    def matches(value: object) -> bool:
        if isinstance(value, int):
            return value in DATABASE_LOCK_CONFLICT_CODES
        if isinstance(value, str):
            normalized = value.lower()
            return any(marker in normalized for marker in DATABASE_LOCK_CONFLICT_MARKERS)
        if isinstance(value, BaseException):
            return any(matches(arg) for arg in value.args)
        if isinstance(value, tuple | list):
            return any(matches(item) for item in value)
        return False

    candidates = [exc, getattr(exc, "orig", None)]
    for candidate in candidates:
        if matches(candidate):
            return True
    return False
