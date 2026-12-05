"""Pydantic v2 Draft Schema SSOT base, compact JSON Schema exporter, and Strict Mode compiler.

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

import copy
from typing import Any, Sequence

from pydantic import BaseModel, ConfigDict

# Keywords disallowed by OpenAI Structured Outputs / Strict Tool Calling.
OPENAI_STRICT_UNSUPPORTED_KEYWORDS = frozenset(
    {
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minProperties",
        "maxProperties",
        "patternProperties",
        "propertyNames",
        "dependentRequired",
        "unevaluatedProperties",
        "oneOf",
        "not",
        "default",
        "title",
    }
)


class DraftContractModel(BaseModel):
    """Canonical base class for all Culina AI Draft schema models."""

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
    )


def _inline_refs(node: Any, defs: dict[str, Any], *, seen: frozenset[str] = frozenset()) -> Any:
    if isinstance(node, list):
        return [_inline_refs(item, defs, seen=seen) for item in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        def_name = ref[len("#/$defs/") :]
        if def_name in defs and def_name not in seen:
            resolved = _inline_refs(copy.deepcopy(defs[def_name]), defs, seen=seen | {def_name})
            extras = {
                k: _inline_refs(v, defs, seen=seen)
                for k, v in node.items()
                if k != "$ref"
            }
            if isinstance(resolved, dict) and extras:
                return {**resolved, **extras}
            return resolved
    return {
        key: _inline_refs(value, defs, seen=seen)
        for key, value in node.items()
        if key != "$defs"
    }


def _compact_pydantic_node(node: Any) -> Any:
    """Convert Pydantic v2 JSON Schema into compact JSON Schema matching Culina tool conventions."""
    if isinstance(node, list):
        return [_compact_pydantic_node(item) for item in node]
    if not isinstance(node, dict):
        return node

    cleaned: dict[str, Any] = {}
    for key, value in node.items():
        if key in {"title", "$defs", "default"}:
            continue
        if key == "const":
            cleaned["enum"] = [value]
            continue
        if key == "required" and isinstance(value, list) and not value:
            continue
        if key == "properties" and isinstance(value, dict):
            cleaned[key] = {
                prop_name: _compact_pydantic_node(prop_schema)
                for prop_name, prop_schema in value.items()
            }
        else:
            cleaned[key] = _compact_pydantic_node(value)

    # Collapse Pydantic `anyOf` unions into compact JSON Schema `type: [...]` wherever lossless.
    any_of = cleaned.get("anyOf")
    if isinstance(any_of, list) and any_of:
        null_branches = [
            b for b in any_of if isinstance(b, dict) and b.get("type") == "null" and set(b) == {"type"}
        ]
        non_null = [
            b for b in any_of if not (isinstance(b, dict) and b.get("type") == "null" and set(b) == {"type"})
        ]
        has_null = len(null_branches) > 0

        if len(non_null) == 1 and isinstance(non_null[0], dict):
            primary = copy.deepcopy(non_null[0])
            primary_type = primary.get("type")
            if isinstance(primary_type, str):
                primary["type"] = [primary_type, "null"] if has_null else primary_type
            elif isinstance(primary_type, list):
                if has_null and "null" not in primary_type:
                    primary["type"] = [*primary_type, "null"]
            if has_null and isinstance(primary.get("enum"), list) and None not in primary["enum"]:
                primary["enum"] = [*primary["enum"], None]
            for extra_key, extra_val in cleaned.items():
                if extra_key != "anyOf" and (extra_key == "description" or extra_key not in primary):
                    primary[extra_key] = extra_val
            cleaned = primary
        elif all(
            isinstance(b, dict)
            and isinstance(b.get("type"), str)
            and set(b) == {"type"}
            for b in non_null
        ):
            types = [b["type"] for b in non_null]
            if has_null and "null" not in types:
                types.append("null")
            merged = {k: v for k, v in cleaned.items() if k != "anyOf"}
            merged["type"] = types
            cleaned = merged

    # Free-form dict[str, Any] produces `{"type": "object", "additionalProperties": true}` (no properties).
    # Compact to `{"type": "object"}` (preserving nullability and description) matching existing contracts.
    schema_type = cleaned.get("type")
    is_object_only = schema_type == "object" or (isinstance(schema_type, list) and "object" in schema_type)
    if (
        is_object_only
        and "properties" not in cleaned
        and cleaned.get("additionalProperties") is True
    ):
        cleaned.pop("additionalProperties", None)

    if cleaned.get("type") == "array" and cleaned.get("items") == {}:
        cleaned.pop("items", None)

    return cleaned


def export_draft_json_schema(
    model_cls: type[BaseModel],
    *,
    description: str | None = None,
    required_override: Sequence[str] | None = None,
    exclude_properties: Sequence[str] = (),
    shallow_array_properties: Sequence[str] = (),
) -> dict[str, Any]:
    """Export a self-contained, `$defs`-free JSON Schema dict from a Pydantic v2 draft model."""
    raw = model_cls.model_json_schema(by_alias=True)
    defs = raw.get("$defs") if isinstance(raw.get("$defs"), dict) else {}
    inlined = _inline_refs(raw, defs)
    schema = _compact_pydantic_node(inlined)
    if not isinstance(schema, dict):
        raise ValueError(f"Expected object JSON Schema from {model_cls.__name__}")

    if description is not None:
        schema["description"] = description
    schema.setdefault("type", "object")
    schema["additionalProperties"] = False

    props = schema.get("properties")
    if isinstance(props, dict):
        for name in exclude_properties:
            props.pop(name, None)
        for name in shallow_array_properties:
            if name in props:
                props[name] = {"type": "array"}

    if required_override is not None:
        schema["required"] = list(required_override)
    elif isinstance(props, dict):
        existing_req = [req for req in (schema.get("required") or []) if req in props]
        if existing_req:
            schema["required"] = existing_req
        else:
            schema.pop("required", None)
    return schema


def _make_nullable(schema: dict[str, Any]) -> dict[str, Any]:
    updated = copy.deepcopy(schema)
    schema_type = updated.get("type")
    if isinstance(schema_type, str):
        if schema_type != "null":
            updated["type"] = [schema_type, "null"]
    elif isinstance(schema_type, list):
        if "null" not in schema_type:
            updated["type"] = [*schema_type, "null"]
    elif "anyOf" in updated and isinstance(updated["anyOf"], list):
        if not any(isinstance(b, dict) and b.get("type") == "null" for b in updated["anyOf"]):
            updated["anyOf"] = [*updated["anyOf"], {"type": "null"}]
    else:
        return {"anyOf": [updated, {"type": "null"}]}
    if isinstance(updated.get("enum"), list) and None not in updated["enum"]:
        updated["enum"] = [*updated["enum"], None]
    return updated


MAX_STRICT_SCHEMA_DEPTH = 5


def schema_object_nesting_depth(schema: Any, *, _depth: int = 0) -> int:
    """Return the maximum nesting depth of JSON objects/arrays in `schema`.

    OpenAI Structured Outputs / Strict Tool Calling enforces a maximum object
    nesting depth of 5 levels (root object = level 1).
    """
    if not isinstance(schema, dict):
        return _depth
    schema_type = schema.get("type")
    is_object = (
        schema_type == "object"
        or (isinstance(schema_type, list) and "object" in schema_type)
        or "properties" in schema
    )
    current = _depth + 1 if is_object else _depth
    max_seen = current
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for prop_schema in properties.values():
            max_seen = max(max_seen, schema_object_nesting_depth(prop_schema, _depth=current))
    items = schema.get("items")
    if isinstance(items, dict):
        max_seen = max(max_seen, schema_object_nesting_depth(items, _depth=current))
    for combinator in ("anyOf", "allOf", "oneOf"):
        branches = schema.get(combinator)
        if isinstance(branches, list):
            for branch in branches:
                max_seen = max(max_seen, schema_object_nesting_depth(branch, _depth=current))
    return max_seen


def try_compile_strict_json_schema(
    schema: Any,
    *,
    max_depth: int = MAX_STRICT_SCHEMA_DEPTH,
) -> dict[str, Any] | None:
    """Losslessly compile a closed JSON Schema into OpenAI Strict Mode format.

    Returns `None` (fail-closed) whenever the schema contains any open/free-form
    object (`type: "object"` without explicit `properties`, or `additionalProperties != False`),
    an untyped array (`type: "array"` without `items`), or unsupported combinators (`oneOf`/`not`),
    so callers NEVER silently amputate free-form fields into empty closed objects.
    """
    compiled = _compile_strict_json_schema_node(schema)
    if compiled is None:
        return None
    if max_depth > 0 and schema_object_nesting_depth(compiled) > max_depth:
        return None
    return compiled


def _compile_strict_json_schema_node(schema: Any) -> dict[str, Any] | None:
    if not isinstance(schema, dict):
        return None
    if "oneOf" in schema or "not" in schema:
        return None

    compiled: dict[str, Any] = {}
    for key, value in schema.items():
        if key in OPENAI_STRICT_UNSUPPORTED_KEYWORDS:
            continue
        if key in {"$defs", "definitions"}:
            if not isinstance(value, dict):
                return None
            compiled_defs: dict[str, Any] = {}
            for def_name, def_schema in value.items():
                strict_def = _compile_strict_json_schema_node(def_schema)
                if strict_def is None:
                    return None
                compiled_defs[def_name] = strict_def
            compiled[key] = compiled_defs
            continue
        if key in {"anyOf", "allOf"}:
            if not isinstance(value, list):
                return None
            compiled_branches: list[dict[str, Any]] = []
            for branch in value:
                strict_branch = _compile_strict_json_schema_node(branch)
                if strict_branch is None:
                    return None
                compiled_branches.append(strict_branch)
            compiled[key] = compiled_branches
            continue
        if key in {"properties", "items", "required", "additionalProperties"}:
            continue
        compiled[key] = copy.deepcopy(value)

    schema_type = compiled.get("type")
    is_object = (
        schema_type == "object"
        or (isinstance(schema_type, list) and "object" in schema_type)
        or "properties" in schema
    )
    is_array = schema_type == "array" or (isinstance(schema_type, list) and "array" in schema_type)

    if is_object:
        raw_props = schema.get("properties")
        if not isinstance(raw_props, dict):
            # Open dict (`{"type": "object"}`) cannot be represented losslessly in Strict Mode.
            return None
        if schema.get("additionalProperties") is not False:
            return None
        raw_required = set(schema.get("required") or []) if isinstance(schema.get("required"), list) else set()
        strict_props: dict[str, Any] = {}
        for prop_name, prop_schema in raw_props.items():
            prop_compiled = _compile_strict_json_schema_node(prop_schema)
            if prop_compiled is None:
                return None
            if prop_name not in raw_required:
                prop_compiled = _make_nullable(prop_compiled)
            strict_props[prop_name] = prop_compiled
        compiled["additionalProperties"] = False
        compiled["properties"] = strict_props
        compiled["required"] = list(strict_props.keys())
        if "type" not in compiled:
            compiled["type"] = "object"
    if is_array or "items" in schema:
        raw_items = schema.get("items")
        if not isinstance(raw_items, dict):
            return None
        strict_items = _compile_strict_json_schema_node(raw_items)
        if strict_items is None:
            return None
        compiled["items"] = strict_items
        if "type" not in compiled:
            compiled["type"] = "array"

    return compiled


def to_strict_json_schema(schema: Any) -> dict[str, Any]:
    """Compile a closed JSON Schema into OpenAI Strict Mode format, raising ValueError if open."""
    compiled = try_compile_strict_json_schema(schema)
    if compiled is None:
        raise ValueError("Schema contains open/untyped objects or arrays and cannot be compiled losslessly to OpenAI Strict Mode")
    return compiled


def _resolve_schema_ref(schema: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if isinstance(ref, str):
        for prefix in ("#/$defs/", "#/definitions/"):
            if ref.startswith(prefix):
                target = defs.get(ref[len(prefix) :])
                if isinstance(target, dict):
                    return target
    return schema


def _schema_allows_null(schema: Any, defs: dict[str, Any] | None = None) -> bool:
    if not isinstance(schema, dict):
        return False
    if defs:
        schema = _resolve_schema_ref(schema, defs)
    schema_type = schema.get("type")
    if schema_type == "null":
        return True
    if isinstance(schema_type, list) and "null" in schema_type:
        return True
    any_of = schema.get("anyOf")
    if isinstance(any_of, list) and any(_schema_allows_null(b, defs) for b in any_of):
        return True
    return False


def _merge_all_of_object_schema(branches: list[Any], defs: dict[str, Any]) -> dict[str, Any]:
    merged_props: dict[str, Any] = {}
    merged_required: list[str] = []
    for raw_branch in branches:
        if not isinstance(raw_branch, dict):
            continue
        branch = _resolve_schema_ref(raw_branch, defs)
        props = branch.get("properties")
        if isinstance(props, dict):
            merged_props.update(props)
        req = branch.get("required")
        if isinstance(req, list):
            for key in req:
                if key not in merged_required:
                    merged_required.append(key)
    return {"type": "object", "properties": merged_props, "required": merged_required}


def _select_any_of_branch(
    value: Any,
    branches: list[Any],
    defs: dict[str, Any],
) -> dict[str, Any] | None:
    resolved_branches = [
        _resolve_schema_ref(b, defs)
        for b in branches
        if isinstance(b, dict)
    ]
    if isinstance(value, list):
        for branch in resolved_branches:
            st = branch.get("type")
            if st == "array" or (isinstance(st, list) and "array" in st) or "items" in branch:
                return branch
        return None
    if not isinstance(value, dict):
        return None

    best_branch: dict[str, Any] | None = None
    best_score: tuple[int, int, int, int] | None = None
    value_keys = set(value.keys())
    for branch in resolved_branches:
        if branch.get("type") == "null":
            continue
        if isinstance(branch.get("allOf"), list):
            branch = _merge_all_of_object_schema(branch["allOf"], defs)
        props = branch.get("properties")
        if not isinstance(props, dict):
            continue
        prop_keys = set(props.keys())
        extra_keys = len(value_keys - prop_keys) if branch.get("additionalProperties") is False else 0
        enum_matches = 0
        enum_mismatches = 0
        req_present = 0
        for req_key in branch.get("required") or []:
            if req_key in value and value[req_key] is not None:
                req_present += 1
        for key, prop_schema in props.items():
            if key not in value or not isinstance(prop_schema, dict):
                continue
            resolved_prop = _resolve_schema_ref(prop_schema, defs)
            val = value[key]
            if val is None:
                continue
            if "const" in resolved_prop:
                if val == resolved_prop["const"]:
                    enum_matches += 1
                else:
                    enum_mismatches += 1
            elif isinstance(resolved_prop.get("enum"), list):
                if val in resolved_prop["enum"]:
                    enum_matches += 1
                else:
                    enum_mismatches += 1
        overlap = len(value_keys & prop_keys)
        score = (-enum_mismatches, -extra_keys, enum_matches * 4 + req_present * 2 + overlap, -len(prop_keys))
        if best_score is None or score > best_score:
            best_score = score
            best_branch = branch
    return best_branch


def strip_strict_mode_nulls(
    value: Any,
    schema: Any,
    *,
    _defs: dict[str, Any] | None = None,
) -> Any:
    """Strip `None` entries emitted by OpenAI Strict Mode for optional non-nullable schema fields.

    - Required fields receiving `None` are preserved untouched (so validators still reject them).
    - Explicitly nullable fields (`type: [..., "null"]` or `anyOf` containing `null`) preserve `None`.
    - Optional non-nullable fields receiving `None` are omitted so downstream validators and
      normalizers see the exact same shape as non-strict tool calls.
    - Handles nested objects, arrays, `$ref`/`$defs`, `allOf`, and `anyOf` object/array unions.
    """
    if not isinstance(schema, dict):
        return value
    defs = _defs
    if defs is None:
        raw_defs = schema.get("$defs") or schema.get("definitions")
        defs = raw_defs if isinstance(raw_defs, dict) else {}
    else:
        local_defs = schema.get("$defs") or schema.get("definitions")
        if isinstance(local_defs, dict) and local_defs:
            defs = {**defs, **local_defs}

    resolved = _resolve_schema_ref(schema, defs)
    if value is None:
        return None

    if isinstance(resolved.get("anyOf"), list):
        matched = _select_any_of_branch(value, resolved["anyOf"], defs)
        if matched is not None:
            return strip_strict_mode_nulls(value, matched, _defs=defs)

    if isinstance(resolved.get("allOf"), list) and isinstance(value, dict):
        merged = _merge_all_of_object_schema(resolved["allOf"], defs)
        return strip_strict_mode_nulls(value, merged, _defs=defs)

    if isinstance(value, dict):
        props = resolved.get("properties")
        if not isinstance(props, dict):
            return value
        required = set(resolved.get("required") or []) if isinstance(resolved.get("required"), list) else set()
        cleaned: dict[str, Any] = {}
        for key, item_val in value.items():
            prop_schema = props.get(key)
            if (
                item_val is None
                and prop_schema is not None
                and key not in required
                and not _schema_allows_null(prop_schema, defs)
            ):
                continue
            cleaned[key] = (
                strip_strict_mode_nulls(item_val, prop_schema, _defs=defs)
                if prop_schema is not None
                else item_val
            )
        return cleaned
    if isinstance(value, list):
        item_schema = resolved.get("items")
        if isinstance(item_schema, dict):
            return [strip_strict_mode_nulls(item, item_schema, _defs=defs) for item in value]
        return value
    return value
