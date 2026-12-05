"""Schema-directed repair of model tool-call arguments.

Models (especially flash-tier ones) frequently send structurally wrong but
semantically correct tool arguments, e.g. a JSON array encoded as a string.
This module repairs those shapes *before* schema validation, never inventing
or guessing values. Repaired arguments still pass through the full JSON Schema
validation and every handler-level business/permission check.

Two modes:

- ``lossless``: only changes that preserve the exact value the model meant
  (JSON-string decoding, strict numeric/boolean string coercion). Safe for all
  tools, including draft tools that may be committed by server policy.
- ``conservative``: ``lossless`` plus normalizations that drop or reshape
  information (null drop, single value -> array, enum case, field-name
  normalization). Only used for read/control tools.
"""

from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from app.ai.tools.validation import (
    collect_validation_issues,
    matches_json_type,
    normalize_property_name,
)

RepairMode = Literal["lossless", "conservative"]
_InternalRepairMode = Literal["decode_only", "lossless", "conservative"]

# Root-level subtrees whose shape carries server-verified semantics; only
# lossless JSON container decoding is ever applied inside them (no scalar
# coercion or conservative normalization).
DECODE_ONLY_ROOT_KEYS = frozenset({"intentEvidence", "continuation"})
LOSSLESS_ONLY_ROOT_KEYS = DECODE_ONLY_ROOT_KEYS

_MAX_JSON_DECODE_DEPTH = 2
_MAX_NUMBER_STR_LEN = 32
_INTEGER_RE = re.compile(r"-?(?:0|[1-9]\d{0,17})")
_WHOLE_FLOAT_STR_RE = re.compile(r"-?(?:0|[1-9]\d{0,17})\.0+")
_NUMBER_RE = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][-+]?\d+)?")
_CONTAINER_TYPES = frozenset({"array", "object"})


@dataclass(frozen=True, slots=True)
class ArgumentRepair:
    path: str
    kind: str

    def to_payload(self) -> dict[str, str]:
        return {"path": self.path or "(root)", "kind": self.kind}


@dataclass(frozen=True, slots=True)
class RepairResult:
    args: dict[str, Any]
    repairs: list[ArgumentRepair] = field(default_factory=list)

    @property
    def repaired(self) -> bool:
        return bool(self.repairs)


def repair_mode_for_side_effect(side_effect: str | None) -> RepairMode:
    return "conservative" if side_effect in {"read", "control"} else "lossless"


def repair_tool_arguments(
    args: dict[str, Any],
    schema: dict[str, Any] | None,
    *,
    mode: RepairMode = "lossless",
) -> RepairResult:
    """Return repaired arguments (a deep copy) plus the list of applied repairs."""
    if not isinstance(args, dict) or not isinstance(schema, dict):
        return RepairResult(args=args if isinstance(args, dict) else {}, repairs=[])
    repairs: list[ArgumentRepair] = []
    repaired = _repair(copy.deepcopy(args), schema, path="", mode=mode, repairs=repairs, is_root=True)
    if not isinstance(repaired, dict):  # pragma: no cover - root is always an object
        return RepairResult(args=args, repairs=[])
    return RepairResult(args=repaired, repairs=repairs)


def _schema_types(schema: dict[str, Any]) -> set[str]:
    raw = schema.get("type")
    if isinstance(raw, list):
        return {str(item) for item in raw}
    if isinstance(raw, str):
        return {raw}
    return set()


def _repair(
    value: Any,
    schema: dict[str, Any],
    *,
    path: str,
    mode: _InternalRepairMode,
    repairs: list[ArgumentRepair],
    is_root: bool = False,
) -> Any:
    if not isinstance(schema, dict):
        return value

    any_of = schema.get("anyOf")
    if isinstance(any_of, list):
        return _repair_any_of(value, [option for option in any_of if isinstance(option, dict)], path=path, repairs=repairs)

    types = _schema_types(schema)

    if types and not matches_json_type(value, list(types)):
        value = _coerce_scalar_shape(value, schema, types, path=path, mode=mode, repairs=repairs)

    if mode == "conservative":
        enum = schema.get("enum")
        if isinstance(enum, list) and isinstance(value, str) and value not in enum:
            folded = value.strip().lower()
            matches = [item for item in enum if isinstance(item, str) and item.lower() == folded]
            if len(matches) == 1:
                value = matches[0]
                repairs.append(ArgumentRepair(path, "enum_case_normalized"))

    if isinstance(value, dict):
        value = _repair_object(value, schema, path=path, mode=mode, repairs=repairs, is_root=is_root)
    elif isinstance(value, list):
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            value = [
                _repair(item, item_schema, path=f"{path}[{index}]", mode=mode, repairs=repairs)
                for index, item in enumerate(value)
            ]
    return value


def _coerce_scalar_shape(
    value: Any,
    schema: dict[str, Any],
    types: set[str],
    *,
    path: str,
    mode: _InternalRepairMode,
    repairs: list[ArgumentRepair],
) -> Any:
    # 1. JSON-encoded container sent as a string (applies in all modes including decode_only).
    if isinstance(value, str) and types & _CONTAINER_TYPES and "string" not in types:
        decoded = _decode_json_container(value, types)
        if decoded is not _MISSING:
            repairs.append(ArgumentRepair(path, "json_decoded"))
            return decoded

    if mode == "decode_only":
        return value

    # 2. Strict numeric / boolean scalars (lossless & conservative).
    if isinstance(value, float) and "integer" in types and math.isfinite(value) and value.is_integer():
        repairs.append(ArgumentRepair(path, "number_coerced"))
        return int(value)
    if isinstance(value, str) and "string" not in types:
        text = value.strip()
        if "integer" in types:
            if _INTEGER_RE.fullmatch(text):
                repairs.append(ArgumentRepair(path, "number_coerced"))
                return int(text)
            if _WHOLE_FLOAT_STR_RE.fullmatch(text):
                repairs.append(ArgumentRepair(path, "number_coerced"))
                return int(text.split(".", 1)[0])
        if "number" in types and len(text) <= _MAX_NUMBER_STR_LEN:
            if "." not in text and "e" not in text.lower():
                if _INTEGER_RE.fullmatch(text):
                    repairs.append(ArgumentRepair(path, "number_coerced"))
                    return int(text)
            elif _NUMBER_RE.fullmatch(text):
                number = float(text)
                if math.isfinite(number):
                    repairs.append(ArgumentRepair(path, "number_coerced"))
                    return number
        if "boolean" in types and text.lower() in {"true", "false"}:
            repairs.append(ArgumentRepair(path, "boolean_coerced"))
            return text.lower() == "true"

    # 3. Single value where an array is required (conservative only). Strings that
    #    look like (broken/over-nested) JSON containers or quoted JSON strings are
    #    never wrapped: they are malformed encodings, not single items.
    if (
        mode == "conservative"
        and "array" in types
        and value is not None
        and not isinstance(value, list)
        and not (isinstance(value, str) and value.strip()[:1] in {"[", "{", '"'})
    ):
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            item_repairs: list[ArgumentRepair] = []
            candidate = _repair(value, item_schema, path=f"{path}[0]", mode=mode, repairs=item_repairs)
            if not collect_validation_issues(candidate, item_schema, max_issues=1):
                repairs.append(ArgumentRepair(path, "wrapped_in_array"))
                repairs.extend(item_repairs)
                return [candidate]
    return value


_MISSING = object()


def _decode_json_container(value: str, types: set[str]) -> Any:
    current: Any = value
    for _ in range(_MAX_JSON_DECODE_DEPTH):
        if not isinstance(current, str):
            break
        text = current.strip()
        if not text or text[0] not in "[{\"":
            return _MISSING
        try:
            current = json.loads(text)
        except (TypeError, ValueError, RecursionError):
            return _MISSING
        if matches_json_type(current, list(types)):
            return current
    return _MISSING


def _repair_any_of(
    value: Any,
    options: list[dict[str, Any]],
    *,
    path: str,
    repairs: list[ArgumentRepair],
) -> Any:
    if any(not collect_validation_issues(value, option, max_issues=1) for option in options):
        return value
    if isinstance(value, str):
        container_types: set[str] = set()
        for option in options:
            container_types |= _schema_types(option) & _CONTAINER_TYPES
        if container_types:
            decoded = _decode_json_container(value, container_types)
            if decoded is not _MISSING and any(
                not collect_validation_issues(decoded, option, max_issues=1) for option in options
            ):
                repairs.append(ArgumentRepair(path, "json_decoded"))
                return decoded
    return value


def _repair_object(
    value: dict[str, Any],
    schema: dict[str, Any],
    *,
    path: str,
    mode: _InternalRepairMode,
    repairs: list[ArgumentRepair],
    is_root: bool,
) -> dict[str, Any]:
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return value
    required = set(schema.get("required") or []) if isinstance(schema.get("required"), list) else set()

    if mode != "decode_only" and schema.get("additionalProperties") is False:
        value = _normalize_keys(
            value,
            properties,
            path=path,
            repairs=repairs,
            excluded_targets=DECODE_ONLY_ROOT_KEYS if is_root else frozenset(),
        )

    result: dict[str, Any] = {}
    for key, item in value.items():
        child_schema = properties.get(key)
        child_path = f"{path}.{key}" if path else str(key)
        if not isinstance(child_schema, dict):
            result[key] = item
            continue
        child_mode: _InternalRepairMode = "decode_only" if is_root and key in DECODE_ONLY_ROOT_KEYS else mode
        if (
            child_mode != "decode_only"
            and item is None
            and key not in required
            and not _allows_null(child_schema)
        ):
            repairs.append(ArgumentRepair(child_path, "null_dropped"))
            continue
        result[key] = _repair(item, child_schema, path=child_path, mode=child_mode, repairs=repairs)
    return result


def _normalize_keys(
    value: dict[str, Any],
    properties: dict[str, Any],
    *,
    path: str,
    repairs: list[ArgumentRepair],
    excluded_targets: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    unknown = [key for key in value if key not in properties]
    if not unknown:
        return value
    normalized_index: dict[str, list[str]] = {}
    for declared in properties:
        if str(declared) in excluded_targets:
            continue
        normalized_index.setdefault(normalize_property_name(declared), []).append(str(declared))
    renamed = dict(value)
    for key in unknown:
        candidates = normalized_index.get(normalize_property_name(key), [])
        if len(candidates) != 1:
            continue
        target = candidates[0]
        if target in renamed:
            continue
        renamed[target] = renamed.pop(key)
        repairs.append(ArgumentRepair(f"{path}.{target}" if path else target, "key_renamed"))
    return renamed


def _allows_null(schema: dict[str, Any]) -> bool:
    types = _schema_types(schema)
    if "null" in types:
        return True
    enum = schema.get("enum")
    if isinstance(enum, list) and None in enum:
        return True
    any_of = schema.get("anyOf")
    if isinstance(any_of, list):
        return any(isinstance(option, dict) and _allows_null(option) for option in any_of)
    return not types and not isinstance(enum, list)
