from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass
from typing import Any

MAX_VALIDATION_ISSUES = 5

_JSON_CONTAINER_TYPES = frozenset({"array", "object"})


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """One machine-readable, value-free schema violation.

    `received` only ever carries a JSON type name (never the offending value) so
    issues can be logged, traced and echoed back to the model without leaking
    family data.
    """

    path: str
    code: str
    message: str
    expected: str | None = None
    received: str | None = None
    hint: str | None = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"path": self.path or "(root)", "code": self.code}
        if self.expected is not None:
            payload["expected"] = self.expected
        if self.received is not None:
            payload["received"] = self.received
        if self.hint:
            payload["hint"] = self.hint
        return payload


class ToolInputValidationError(ValueError):
    """Schema validation failure carrying every collected issue (bounded)."""

    def __init__(self, issues: list[ValidationIssue], *, location: str) -> None:
        self.issues = list(issues)
        self.location = location
        super().__init__(self.issues[0].message if self.issues else f"{location} is invalid")

    def issue_payloads(self) -> list[dict[str, Any]]:
        return [issue.to_payload() for issue in self.issues]

    def issue_summary(self) -> str:
        """Value-free `path[code]` summary safe for traces and logs."""
        return ", ".join(f"{issue.path or '(root)'}[{issue.code}]" for issue in self.issues)


class _IssueCollector:
    def __init__(self, *, root_location: str, limit: int) -> None:
        self.root_location = root_location
        self.limit = max(1, int(limit))
        self.issues: list[ValidationIssue] = []

    @property
    def full(self) -> bool:
        return len(self.issues) >= self.limit

    def add(
        self,
        location: str,
        code: str,
        message: str,
        *,
        expected: str | None = None,
        received: str | None = None,
        hint: str | None = None,
    ) -> None:
        if self.full:
            return
        self.issues.append(
            ValidationIssue(
                path=_relative_path(location, self.root_location),
                code=code,
                message=message,
                expected=expected,
                received=received,
                hint=hint,
            )
        )


def validate_json_value(
    value: Any,
    schema: dict[str, Any],
    *,
    location: str,
    max_issues: int = MAX_VALIDATION_ISSUES,
) -> None:
    """Validate `value` against the supported JSON Schema subset.

    Collects up to `max_issues` issues (continuing across sibling fields) and
    raises `ToolInputValidationError` whose `str()` keeps the historical
    `<location>.<path> must be ...` prefix for the first issue.
    """
    collector = _IssueCollector(root_location=location, limit=max_issues)
    _validate(value, schema, location, collector)
    if collector.issues:
        raise ToolInputValidationError(collector.issues, location=location)


def collect_validation_issues(
    value: Any,
    schema: dict[str, Any],
    *,
    location: str = "input",
    max_issues: int = MAX_VALIDATION_ISSUES,
) -> list[ValidationIssue]:
    collector = _IssueCollector(root_location=location, limit=max_issues)
    _validate(value, schema, location, collector)
    return collector.issues


def json_type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def matches_json_type(value: Any, expected: str | list[str]) -> bool:
    return _matches_type(value, expected)


def _validate(value: Any, schema: dict[str, Any], location: str, collector: _IssueCollector) -> None:
    if collector.full or not isinstance(schema, dict):
        return

    any_of = schema.get("anyOf")
    if isinstance(any_of, list):
        option_errors: list[str] = []
        matched = False
        for index, option in enumerate(any_of):
            if not isinstance(option, dict):
                continue
            option_issues = collect_validation_issues(value, option, location=location, max_issues=1)
            if not option_issues:
                matched = True
                break
            option_errors.append(f"option {index + 1}: {option_issues[0].message}")
        if not matched:
            detail = "; ".join(option_errors) if option_errors else "no matching schema"
            collector.add(
                location,
                "no_matching_shape",
                f"{location} does not match any allowed shape ({detail})",
                received=json_type_name(value),
            )
            return

    expected_type = schema.get("type")
    if expected_type is not None and not _matches_type(value, expected_type):
        expected_label = _type_label(expected_type)
        received = json_type_name(value)
        code = "type_mismatch"
        hint: str | None = None
        if isinstance(value, str) and _string_decodes_to(value, expected_type):
            code = "json_encoded_string"
            hint = (
                f"The value was sent as a JSON-encoded string. Pass the {expected_label} directly "
                "as a JSON value; do not wrap it in quotes."
            )
        elif value is None:
            hint = "Omit optional fields instead of sending null."
        collector.add(
            location,
            code,
            f"{location} must be {_legacy_type_text(expected_type)}, got {received}",
            expected=expected_label,
            received=received,
            hint=hint,
        )
        return

    if isinstance(value, dict):
        _validate_object(value, schema, location, collector)

    if isinstance(value, list):
        _validate_array(value, schema, location, collector)

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        _validate_number(value, schema, location, collector)

    if isinstance(value, str):
        _validate_string(value, schema, location, collector)

    enum = schema.get("enum")
    if isinstance(enum, list) and value not in enum:
        allowed = ", ".join(str(item) for item in enum)
        hint = None
        if isinstance(value, str):
            folded = [item for item in enum if isinstance(item, str) and item.lower() == value.lower()]
            if len(folded) == 1:
                hint = f"Use the exact value '{folded[0]}'."
        collector.add(
            location,
            "enum_mismatch",
            f"{location} must be one of: {allowed}",
            expected=f"one of: {allowed}",
            received=json_type_name(value),
            hint=hint,
        )


def _validate_object(value: dict[str, Any], schema: dict[str, Any], location: str, collector: _IssueCollector) -> None:
    properties = schema.get("properties")
    required = schema.get("required")
    if isinstance(required, list):
        missing = [key for key in required if key not in value]
        if missing:
            collector.add(
                location,
                "missing_required",
                f"{location} missing required fields: {', '.join(missing)}",
                expected=", ".join(
                    f"{key}: {_type_label(properties.get(key, {}).get('type')) if isinstance(properties, dict) and isinstance(properties.get(key), dict) else 'any'}"
                    for key in missing
                ),
            )

    if isinstance(properties, dict):
        if schema.get("additionalProperties") is False:
            extra = [key for key in value if key not in properties]
            if extra:
                suggestions = {
                    key: suggestion
                    for key in extra
                    if (suggestion := suggest_property_name(key, properties.keys(), exclude=value.keys())) is not None
                }
                hint = (
                    "; ".join(f"did you mean '{target}' instead of '{source}'?" for source, target in suggestions.items())
                    if suggestions
                    else f"Allowed fields: {', '.join(sorted(properties.keys()))}."
                )
                collector.add(
                    location,
                    "unknown_field",
                    f"{location} contains unknown fields: {', '.join(extra)}",
                    hint=hint,
                )
        for key, item in value.items():
            if collector.full:
                return
            item_schema = properties.get(key)
            if isinstance(item_schema, dict):
                _validate(item, item_schema, f"{location}.{key}", collector)


def _validate_array(value: list[Any], schema: dict[str, Any], location: str, collector: _IssueCollector) -> None:
    min_items = schema.get("minItems")
    max_items = schema.get("maxItems")
    if min_items is not None and len(value) < min_items:
        collector.add(
            location,
            "too_few_items",
            f"{location} must contain at least {min_items} items",
            expected=f">= {min_items} items",
            received=f"{len(value)} items",
        )
    if max_items is not None and len(value) > max_items:
        collector.add(
            location,
            "too_many_items",
            f"{location} must contain at most {max_items} items",
            expected=f"<= {max_items} items",
            received=f"{len(value)} items",
        )
    item_schema = schema.get("items")
    if isinstance(item_schema, dict):
        for index, item in enumerate(value):
            if collector.full:
                return
            _validate(item, item_schema, f"{location}[{index}]", collector)


def _validate_number(value: int | float, schema: dict[str, Any], location: str, collector: _IssueCollector) -> None:
    minimum = schema.get("minimum")
    maximum = schema.get("maximum")
    exclusive_minimum = schema.get("exclusiveMinimum")
    if minimum is not None and value < minimum:
        collector.add(location, "out_of_range", f"{location} must be >= {minimum}", expected=f">= {minimum}")
    if exclusive_minimum is not None and value <= exclusive_minimum:
        collector.add(location, "out_of_range", f"{location} must be > {exclusive_minimum}", expected=f"> {exclusive_minimum}")
    if maximum is not None and value > maximum:
        collector.add(location, "out_of_range", f"{location} must be <= {maximum}", expected=f"<= {maximum}")


def _validate_string(value: str, schema: dict[str, Any], location: str, collector: _IssueCollector) -> None:
    min_length = schema.get("minLength")
    max_length = schema.get("maxLength")
    pattern = schema.get("pattern")
    if min_length is not None and len(value) < min_length:
        collector.add(
            location,
            "too_short",
            f"{location} must contain at least {min_length} characters",
            expected=f">= {min_length} characters",
            received=f"{len(value)} characters",
        )
    if max_length is not None and len(value) > max_length:
        collector.add(
            location,
            "too_long",
            f"{location} must contain at most {max_length} characters",
            expected=f"<= {max_length} characters",
            received=f"{len(value)} characters",
            hint="Shorten the text instead of truncating identifiers.",
        )
    if isinstance(pattern, str) and re.search(pattern, value) is None:
        collector.add(
            location,
            "pattern_mismatch",
            f"{location} does not match required pattern",
            expected=f"pattern {pattern}",
        )


_MAX_SHAPE_CHARS = 600
_MAX_SHAPE_PROPERTIES = 14


def describe_schema_shape(schema: Any, *, depth: int = 2) -> str:
    """Render a compact, human/model-readable signature for a JSON Schema node."""
    text = _describe(schema, depth)
    return text if len(text) <= _MAX_SHAPE_CHARS else f"{text[: _MAX_SHAPE_CHARS - 1]}…"


_PATH_TOKEN_RE = re.compile(r"([^.\[\]]+)|\[(\d+)\]")


def _resolve_schema_path(
    schema: dict[str, Any],
    path: str,
) -> tuple[str, dict[str, Any] | None, str, dict[str, Any] | None]:
    """Walk `schema` along a dotted/indexed `path`, returning `(canonical, node, parent_canonical, parent_node)`."""
    if not path:
        return "(root)", schema, "", None
    tokens = list(_PATH_TOKEN_RE.finditer(path))
    if not tokens:
        return "(root)", schema, "", None
    current: dict[str, Any] | None = schema
    parent: dict[str, Any] | None = None
    canonical_parts: list[str] = []
    parent_canonical = "(root)"
    for match in tokens:
        prop_name = match.group(1)
        is_index = match.group(2) is not None
        parent = current
        parent_canonical = "".join(canonical_parts) or "(root)"
        if not isinstance(current, dict):
            current = None
            if prop_name is not None:
                canonical_parts.append(f".{prop_name}" if canonical_parts else prop_name)
            elif is_index:
                canonical_parts.append("[]")
            break
        if prop_name is not None:
            canonical_parts.append(f".{prop_name}" if canonical_parts else prop_name)
            props = current.get("properties")
            if isinstance(props, dict) and isinstance(props.get(prop_name), dict):
                current = props[prop_name]
            else:
                current = None
        elif is_index:
            canonical_parts.append("[]")
            items = current.get("items")
            current = items if isinstance(items, dict) else None
    canonical = "".join(canonical_parts) or "(root)"
    return canonical, current, parent_canonical, parent


def expected_shape_for_issues(schema: Any, issues: list[ValidationIssue]) -> dict[str, str]:
    """Compact expected shapes targeted at the schema nodes touched by `issues`."""
    if not isinstance(schema, dict):
        return {}
    properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    shapes: dict[str, str] = {}
    for issue in issues:
        if not issue.path:
            shapes.setdefault("(root)", describe_schema_shape(schema, depth=1))
        elif "." not in issue.path and "[" not in issue.path:
            if isinstance(properties.get(issue.path), dict):
                shapes.setdefault(issue.path, describe_schema_shape(properties[issue.path], depth=2))
            else:
                shapes.setdefault("(root)", describe_schema_shape(schema, depth=1))
        else:
            canonical, target_node, parent_canonical, parent_node = _resolve_schema_path(schema, issue.path)
            if isinstance(target_node, dict):
                shapes.setdefault(canonical, describe_schema_shape(target_node, depth=2))
                if (
                    len(shapes) < 4
                    and isinstance(parent_node, dict)
                    and parent_canonical
                    and parent_canonical != "(root)"
                    and parent_canonical != canonical
                    and not isinstance(target_node.get("properties"), dict)
                ):
                    shapes.setdefault(parent_canonical, describe_schema_shape(parent_node, depth=1))
            elif isinstance(parent_node, dict):
                shapes.setdefault(parent_canonical, describe_schema_shape(parent_node, depth=2))
            else:
                top = re.split(r"[.\[]", issue.path, maxsplit=1)[0]
                if top and isinstance(properties.get(top), dict):
                    shapes.setdefault(top, describe_schema_shape(properties[top], depth=2))
                else:
                    shapes.setdefault("(root)", describe_schema_shape(schema, depth=1))
        if len(shapes) >= 4:
            break
    return shapes


def _describe(schema: Any, depth: int) -> str:
    if not isinstance(schema, dict):
        return "any"
    any_of = schema.get("anyOf")
    if isinstance(any_of, list) and any_of:
        return " | ".join(_describe(option, depth) for option in any_of if isinstance(option, dict))
    enum = schema.get("enum")
    if isinstance(enum, list) and enum:
        values = [str(item) for item in enum if item is not None]
        suffix = " | null" if None in enum else ""
        return f"one of {'/'.join(values)}{suffix}"
    raw_type = schema.get("type")
    types = [str(item) for item in raw_type] if isinstance(raw_type, list) else ([str(raw_type)] if raw_type else [])
    rendered: list[str] = []
    for type_name in types or ["any"]:
        if type_name == "array":
            rendered.append(_describe_array(schema, depth))
        elif type_name == "object":
            rendered.append(_describe_object(schema, depth))
        elif type_name == "string" and isinstance(schema.get("format"), str):
            rendered.append(f"string({schema['format']})")
        else:
            rendered.append(type_name)
    if not types and isinstance(schema.get("properties"), dict):
        return _describe_object(schema, depth)
    return "|".join(rendered)


def _describe_array(schema: dict[str, Any], depth: int) -> str:
    min_items = schema.get("minItems")
    max_items = schema.get("maxItems")
    bounds = ""
    if min_items is not None and max_items is not None:
        bounds = f"({min_items}-{max_items})"
    elif max_items is not None:
        bounds = f"(<={max_items})"
    elif min_items is not None:
        bounds = f"(>={min_items})"
    items = schema.get("items")
    if depth > 0 and isinstance(items, dict):
        return f"array{bounds} of {_describe(items, depth - 1)}"
    return f"array{bounds}"


def _describe_object(schema: dict[str, Any], depth: int) -> str:
    properties = schema.get("properties")
    if depth <= 0 or not isinstance(properties, dict) or not properties:
        return "object"
    required = set(schema.get("required") or []) if isinstance(schema.get("required"), list) else set()
    parts = [
        f"{key}{'' if key in required else '?'}: {_describe(value, depth - 1)}"
        for key, value in list(properties.items())[:_MAX_SHAPE_PROPERTIES]
    ]
    if len(properties) > _MAX_SHAPE_PROPERTIES:
        parts.append("…")
    return "{" + ", ".join(parts) + "}"


def suggest_property_name(name: str, candidates: Any, *, exclude: Any = ()) -> str | None:
    """Return the closest declared property name for an unknown key (or None)."""
    pool = [str(candidate) for candidate in candidates if str(candidate) not in set(map(str, exclude))]
    if not pool:
        return None
    normalized = normalize_property_name(name)
    exact = [candidate for candidate in pool if normalize_property_name(candidate) == normalized]
    if len(exact) == 1:
        return exact[0]
    close = difflib.get_close_matches(name, pool, n=1, cutoff=0.75)
    return close[0] if close else None


def normalize_property_name(name: str) -> str:
    return re.sub(r"[_\-\s]", "", str(name)).lower()


def _string_decodes_to(value: str, expected: str | list[str]) -> bool:
    stripped = value.strip()
    if not stripped or stripped[0] not in "[{":
        return False
    expected_types = set(expected) if isinstance(expected, list) else {expected}
    if not expected_types & _JSON_CONTAINER_TYPES:
        return False
    try:
        decoded = json.loads(stripped)
    except (TypeError, ValueError, RecursionError):
        return False
    return _matches_type(decoded, expected)


def _type_label(expected: Any) -> str:
    if isinstance(expected, list):
        return " | ".join(str(item) for item in expected)
    if expected is None:
        return "any"
    return str(expected)


def _legacy_type_text(expected: Any) -> str:
    # Preserve the historical `must be ['string', 'null']` rendering for list types.
    return str(expected)


def _relative_path(location: str, root_location: str) -> str:
    if location == root_location:
        return ""
    if location.startswith(root_location):
        remainder = location[len(root_location) :]
        return remainder[1:] if remainder.startswith(".") else remainder
    return location


def _matches_type(value: Any, expected: str | list[str]) -> bool:
    if isinstance(expected, list):
        return any(_matches_type(value, item) for item in expected)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return True
