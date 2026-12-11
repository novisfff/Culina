from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.clock import DEFAULT_FAMILY_TIMEZONE, now_for_family

_REVERTIBLE_UNTIL_KEYS = frozenset({"revertible_until", "revertibleUntil"})


def format_family_local_timestamp(
    value: datetime | str | None,
    *,
    family_id: str | None = None,
) -> str | None:
    """Format a UTC/offset datetime or ISO string in the family local timezone."""
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        normalized = f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            return text
    else:
        return None
    local_dt = now_for_family(family_id, at=parsed)
    return f"{local_dt.strftime('%Y-%m-%d %H:%M')} ({DEFAULT_FAMILY_TIMEZONE})"


def localize_model_context_timestamps(
    value: Any,
    *,
    family_id: str | None = None,
) -> Any:
    """Return a deep-copied structure with nested revertible_until timestamps localized.

    Never mutates the input object so persisted REST/card UTC ISO contracts stay untouched.
    """
    if isinstance(value, dict):
        copied: dict[Any, Any] = {}
        for key, item in value.items():
            if key in _REVERTIBLE_UNTIL_KEYS and isinstance(item, (str, datetime)):
                formatted = format_family_local_timestamp(item, family_id=family_id)
                copied[key] = formatted if formatted is not None else item
            else:
                copied[key] = localize_model_context_timestamps(item, family_id=family_id)
        return copied
    if isinstance(value, list):
        return [localize_model_context_timestamps(item, family_id=family_id) for item in value]
    if isinstance(value, tuple):
        return tuple(localize_model_context_timestamps(item, family_id=family_id) for item in value)
    return value
