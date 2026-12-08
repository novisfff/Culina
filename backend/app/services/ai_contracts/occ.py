from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services.ai_contracts.errors import AIConflictError

DATABASE_LOCK_CONFLICT_CODES = {1205, 1213, 3572}
DATABASE_LOCK_CONFLICT_MARKERS = (
    "lock wait timeout",
    "deadlock found",
    "nowait",
)


def extract_supplied_row_version(
    mapping: Mapping[str, Any],
    camel_key: str,
    snake_key: str,
) -> Any:
    camel_present = camel_key in mapping and mapping[camel_key] is not None
    snake_present = snake_key in mapping and mapping[snake_key] is not None
    if camel_present and snake_present:
        if (
            mapping[camel_key] != mapping[snake_key]
            or type(mapping[camel_key]) is not type(mapping[snake_key])
        ):
            raise ValueError(f"{camel_key} 与 {snake_key} 不一致")
        return mapping[camel_key]
    if camel_present:
        return mapping[camel_key]
    if snake_present:
        return mapping[snake_key]
    return None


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


def extract_positive_int_row_version(value: Any) -> int | None:
    """Best-effort extraction of a positive integer row_version from a value or snapshot dict."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 1:
        return int(value)
    if isinstance(value, Mapping):
        for key in ("row_version", "rowVersion"):
            raw = value.get(key)
            if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 1:
                return int(raw)
        nested = value.get("payload")
        if isinstance(nested, Mapping):
            return extract_positive_int_row_version(nested)
    return None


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
        if type(value) is int:
            return value in DATABASE_LOCK_CONFLICT_CODES
        if isinstance(value, str):
            normalized = value.lower()
            return any(marker in normalized for marker in DATABASE_LOCK_CONFLICT_MARKERS)
        if isinstance(value, BaseException):
            return any(matches(arg) for arg in value.args)
        if isinstance(value, tuple | list):
            return any(matches(item) for item in value)
        return False

    # Traverse __cause__ / __context__ and .orig chains with cycle protection.
    # On MySQL/InnoDB, a 1213 deadlock inside nested `begin_nested()` aborts the
    # outer transaction so savepoint cleanup raises 1305 ("SAVEPOINT does not
    # exist"), burying the original 1213 inside `__context__`.
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        marker = id(current)
        if marker in seen:
            continue
        seen.add(marker)
        orig = getattr(current, "orig", None)
        if matches(current) or (orig is not None and matches(orig)):
            return True
        for linked in (orig, current.__cause__, current.__context__):
            if isinstance(linked, BaseException) and id(linked) not in seen:
                stack.append(linked)
    return False
