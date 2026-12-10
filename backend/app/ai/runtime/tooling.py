from __future__ import annotations

import inspect
import json
import re
from dataclasses import dataclass
from typing import Any

from app.ai.observability import error_codes
from app.ai.runtime.prompt_cache import canonical_json
from app.ai.runtime.types import ToolCallHandler
from app.ai.tools.base import ToolDefinition
from app.ai.tools.validation import ToolInputValidationError, json_type_name
from app.services.ai_contracts.drafts import (
    MAX_STRICT_SCHEMA_DEPTH,
    schema_object_nesting_depth,
    try_compile_strict_json_schema,
)
from app.services.ai_operations.changeset_dag import (
    ALLOWED_DAG_BUNDLE_DRAFT_TYPES,
    ELIGIBLE_REF_PRODUCER_DRAFT_TYPES,
    TEMP_REF_KEY_RE,
)

_CODE_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?```$", re.S)


def model_tool_name(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", name)[:64]


def json_object(text: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(text)
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


@dataclass(frozen=True, slots=True)
class ParsedToolArguments:
    """Top-level tool-call arguments as parsed from a provider response.

    `error` is a value-free description (decoder message + position) when the
    arguments could not be turned into a JSON object; `args` is then `{}` and the
    runtime must report the failure instead of executing the tool with empty input.
    """

    args: dict[str, Any]
    error: str | None = None
    repairs: tuple[str, ...] = ()


def parse_tool_arguments(raw: Any) -> ParsedToolArguments:
    if isinstance(raw, dict):
        return ParsedToolArguments(args=dict(raw))
    if raw is None:
        return ParsedToolArguments(args={})
    if not isinstance(raw, str):
        return ParsedToolArguments(args={}, error=f"arguments must be a JSON object, got {json_type_name(raw)}")
    text = raw.strip()
    if not text:
        return ParsedToolArguments(args={})
    repairs: list[str] = []
    fence = _CODE_FENCE_RE.match(text)
    if fence is not None:
        text = fence.group(1).strip()
        repairs.append("code_fence_stripped")
    try:
        parsed: Any = json.loads(text)
    except json.JSONDecodeError as exc:
        return ParsedToolArguments(
            args={},
            error=f"{exc.msg} at line {exc.lineno} column {exc.colno} (char {exc.pos} of {len(text)})",
            repairs=tuple(repairs),
        )
    except RecursionError:
        return ParsedToolArguments(
            args={},
            error="JSON nesting depth exceeds parser limit",
            repairs=tuple(repairs),
        )
    if parsed is None:
        return ParsedToolArguments(args={}, repairs=tuple(repairs))
    if isinstance(parsed, str):
        try:
            inner = json.loads(parsed.strip())
        except json.JSONDecodeError as exc:
            return ParsedToolArguments(
                args={},
                error=f"arguments were a JSON string whose content is not valid JSON: {exc.msg} (char {exc.pos})",
                repairs=tuple(repairs),
            )
        except RecursionError:
            return ParsedToolArguments(
                args={},
                error="arguments were a JSON string whose nesting depth exceeds parser limit",
                repairs=tuple(repairs),
            )
        if inner is None:
            return ParsedToolArguments(args={}, repairs=tuple(repairs))
        if isinstance(inner, dict):
            repairs.append("double_encoded_decoded")
            parsed = inner
    if not isinstance(parsed, dict):
        return ParsedToolArguments(
            args={},
            error=f"arguments must be a JSON object, got {json_type_name(parsed)}",
            repairs=tuple(repairs),
        )
    return ParsedToolArguments(args=parsed, repairs=tuple(repairs))


def invoke_tool_handler(
    tool_handler: ToolCallHandler,
    name: str,
    args: dict[str, Any],
    progress_event_id: str | None,
    tool_call_id: str | None = None,
) -> dict[str, Any]:
    try:
        parameters = inspect.signature(tool_handler).parameters
    except (TypeError, ValueError):
        return tool_handler(name, args, progress_event_id, tool_call_id)
    positional = [
        parameter
        for parameter in parameters.values()
        if parameter.kind in {inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD}
    ]
    has_varargs = any(parameter.kind == inspect.Parameter.VAR_POSITIONAL for parameter in parameters.values())
    if has_varargs or len(positional) >= 4:
        return tool_handler(name, args, progress_event_id, tool_call_id)
    if len(positional) >= 3:
        return tool_handler(name, args, progress_event_id)
    return tool_handler(name, args)


def tool_error_message(name: str, exc: Exception) -> dict[str, Any]:
    # Keep the executor/handler's machine-readable category intact so the
    # model can distinguish malformed arguments from a handler failure and
    # correct the call instead of blindly retrying the same payload.
    error_code = str(getattr(exc, "code", "") or "")
    if not error_code and isinstance(exc, ToolInputValidationError):
        error_code = error_codes.TOOL_INPUT_VALIDATION_FAILED
    output: dict[str, Any] = {
        "status": "failed",
        "code": error_code or "tool_execution_failed",
        "tool": name,
        "error": str(exc) or exc.__class__.__name__,
        "recoverable": True,
    }
    details = getattr(exc, "details", None)
    if not isinstance(details, dict) and isinstance(exc, ToolInputValidationError):
        details = {"issues": exc.issue_payloads()}
    if not isinstance(details, dict):
        cause = exc.__cause__
        if isinstance(cause, ToolInputValidationError):
            details = {"issues": cause.issue_payloads()}
    if isinstance(details, dict):
        for key in ("issues", "expectedShape", "hint"):
            value = details.get(key)
            if value:
                output[key] = value
    return output


_OPENAI_STRICT_UNSUPPORTED_KEYWORDS = frozenset(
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
    }
)


def is_strict_tool_schema_compatible(
    schema: Any,
    *,
    max_depth: int = MAX_STRICT_SCHEMA_DEPTH,
) -> bool:
    """Return True iff `schema` satisfies OpenAI Strict Tool Calling JSON Schema rules recursively."""
    if not _is_strict_tool_schema_node_compatible(schema):
        return False
    if max_depth > 0 and schema_object_nesting_depth(schema) > max_depth:
        return False
    return True


def _is_strict_tool_schema_node_compatible(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    if any(keyword in schema for keyword in _OPENAI_STRICT_UNSUPPORTED_KEYWORDS):
        return False
    schema_type = schema.get("type")
    is_object = schema_type == "object" or (isinstance(schema_type, list) and "object" in schema_type) or "properties" in schema
    if is_object:
        if schema.get("additionalProperties") is not False:
            return False
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return False
        required = schema.get("required")
        if not isinstance(required, list) or set(required) != set(properties.keys()):
            return False
        for prop_schema in properties.values():
            if not _is_strict_tool_schema_node_compatible(prop_schema):
                return False
    is_array = schema_type == "array" or (isinstance(schema_type, list) and "array" in schema_type)
    if is_array:
        items = schema.get("items")
        if not isinstance(items, dict) or not _is_strict_tool_schema_node_compatible(items):
            return False
    elif "items" in schema:
        items = schema.get("items")
        if not isinstance(items, dict) or not _is_strict_tool_schema_node_compatible(items):
            return False
    for combinator in ("anyOf", "allOf"):
        branches = schema.get(combinator)
        if isinstance(branches, list):
            for branch in branches:
                if not _is_strict_tool_schema_node_compatible(branch):
                    return False
    defs = schema.get("$defs") or schema.get("definitions")
    if isinstance(defs, dict):
        for def_schema in defs.values():
            if not _is_strict_tool_schema_node_compatible(def_schema):
                return False
    return True


def _scoped_continuation_input_schema(state_schemas: tuple[str, ...]) -> dict[str, Any]:
    import copy
    from app.ai.workflows.orchestrator.continuation import CONTINUATION_INPUT_SCHEMA

    schema = copy.deepcopy(CONTINUATION_INPUT_SCHEMA)
    if state_schemas:
        props = schema.get("properties")
        if isinstance(props, dict) and isinstance(props.get("stateSchema"), dict):
            props["stateSchema"]["enum"] = list(state_schemas)
            props["stateSchema"]["description"] = (
                f"审批后续跑状态 schema，仅允许：{', '.join(state_schemas)}。"
            )
    return schema


def build_model_tool_parameters(definition: ToolDefinition) -> tuple[str, dict[str, Any]]:
    """Build the uncompiled model-facing tool description and JSON Schema parameters."""
    description = f"{definition.display_name}: {definition.description} original_name={definition.name} side_effect={definition.side_effect}"
    parameters = definition.input_schema
    if definition.side_effect == "draft":
        root_properties = definition.input_schema.get("properties") if isinstance(definition.input_schema, dict) else None
        draft_schema = definition.input_schema
        if isinstance(root_properties, dict) and isinstance(root_properties.get("draft"), dict):
            draft_schema = root_properties["draft"]
        description = f"{description}. Use arguments.draft for the draft object."
        model_properties: dict[str, Any] = {
            "draft": draft_schema,
        }
        if definition.expose_continuation:
            model_properties["continuation"] = _scoped_continuation_input_schema(
                definition.continuation_state_schemas
            )
        if isinstance(root_properties, dict) and isinstance(root_properties.get("intentEvidence"), dict):
            model_properties["intentEvidence"] = root_properties["intentEvidence"]
            description += (
                " Put optional intentEvidence only at arguments.intentEvidence, as a sibling of "
                "arguments.draft; never nest it inside arguments.draft or arguments.draft.payload."
            )
        if any(dt in ALLOWED_DAG_BUNDLE_DRAFT_TYPES for dt in (definition.draft_types or ())):
            is_ref_producer = any(dt in ELIGIBLE_REF_PRODUCER_DRAFT_TYPES for dt in (definition.draft_types or ()))
            model_properties["stageInChangeset"] = {
                "type": "boolean",
                "description": "设为 true 将本草稿暂存进当前组合变更篮（Staging Changeset），而不是立即发起独立审批。",
            }
            if is_ref_producer:
                model_properties["tempRefKey"] = {
                    "type": ["string", "null"],
                    "pattern": TEMP_REF_KEY_RE.pattern,
                    "description": (
                        "可选：仅用于 action='create' 的新建食材/食物/菜谱/餐食计划草稿，声明临时产出引用键"
                        "（英文开头，仅字母/数字/_/-，如 'ing_1'、'recipe_1'、'plan_1'），供下游草稿用 `$ref:<key>` 引用。"
                    ),
                }
            model_properties["dependsOnRefs"] = {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "可选：声明本草稿依赖的上游 tempRefKey 列表；配合草稿外键里的 `$ref:<key>`"
                    "（批量新建食材或餐食计划用 `$ref:<key>.0`，菜谱转食物用 `$ref:<key>.food_id`）使用。"
                ),
            }
            if is_ref_producer:
                description += (
                    " 组合暂存时可传 arguments.stageInChangeset=true（新建草稿可配 tempRefKey / dependsOnRefs 与 `$ref:<key>`），"
                    "全部暂存后再调用 changeset.submit。"
                )
            else:
                description += (
                    " 组合暂存时可传 arguments.stageInChangeset=true（可配 dependsOnRefs 与 `$ref:<key>` 引用上游新建草稿），"
                    "全部暂存后再调用 changeset.submit。"
                )
        if definition.expose_continuation:
            description += " Use arguments.continuation only for a declared typed Skill handoff after user approval."
        parameters = {
            "type": "object",
            "additionalProperties": False,
            "properties": model_properties,
            "required": ["draft"],
        }
    return description, parameters


def chat_tool_definition_to_model_tool(
    definition: ToolDefinition,
    *,
    strict: bool = False,
) -> dict[str, Any]:
    description, parameters = build_model_tool_parameters(definition)
    effective_strict = False
    if strict and definition.allow_strict_mode:
        compiled = try_compile_strict_json_schema(parameters)
        if compiled is not None and is_strict_tool_schema_compatible(compiled):
            parameters = compiled
            effective_strict = True
    function_payload: dict[str, Any] = {
        "name": model_tool_name(definition.name),
        "description": description,
        "parameters": parameters,
    }
    if effective_strict:
        function_payload["strict"] = True
    return {
        "type": "function",
        "function": function_payload,
    }


def responses_tool_definition_to_model_tool(
    definition: ToolDefinition,
    *,
    strict: bool = False,
) -> dict[str, Any]:
    chat_tool = chat_tool_definition_to_model_tool(definition, strict=strict)
    function = chat_tool.get("function") if isinstance(chat_tool.get("function"), dict) else {}
    return {
        "type": "function",
        "name": function.get("name"),
        "description": function.get("description"),
        "parameters": function.get("parameters") or {"type": "object"},
        "strict": bool(function.get("strict", False)),
    }


def dedupe_responses_tool_calls(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for call in calls:
        call_id = call.get("id")
        if call_id:
            key = f"id:{call_id}"
        else:
            key = canonical_json(
                {
                    "name": call.get("name"),
                    "args": call.get("args") if isinstance(call.get("args"), dict) else {},
                }
            )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(call)
    return deduped


def model_tools_for_cache_options(
    single_turn_provider: Any,
    tools: list[Any],
    *,
    strict_tools: bool,
) -> list[dict[str, Any]]:
    effective_strict = single_turn_provider.effective_strict_tools(strict_tools)
    if single_turn_provider.capabilities.protocol == "openai_responses":
        return sorted(
            [responses_tool_definition_to_model_tool(tool, strict=effective_strict) for tool in tools],
            key=lambda item: str(item.get("name") or ""),
        )
    return [chat_tool_definition_to_model_tool(tool, strict=effective_strict) for tool in tools]
