from __future__ import annotations

import inspect
import json
import re
from typing import Any

from app.ai.runtime.prompt_cache import canonical_json
from app.ai.runtime.types import ToolCallHandler
from app.ai.tools.base import ToolDefinition
from app.services.ai_contracts.drafts import try_compile_strict_json_schema
from app.services.ai_operations.changeset_dag import ALLOWED_DAG_BUNDLE_DRAFT_TYPES


def model_tool_name(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", name)[:64]


def json_object(text: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(text)
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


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
    error_code = str(getattr(exc, "code", "") or "") or "tool_execution_failed"
    return {
        "status": "failed",
        "code": error_code,
        "tool": name,
        "error": str(exc) or exc.__class__.__name__,
        "recoverable": True,
    }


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


def is_strict_tool_schema_compatible(schema: Any) -> bool:
    """Return True iff `schema` satisfies OpenAI Strict Tool Calling JSON Schema rules recursively."""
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
            if not is_strict_tool_schema_compatible(prop_schema):
                return False
    is_array = schema_type == "array" or (isinstance(schema_type, list) and "array" in schema_type)
    if is_array:
        items = schema.get("items")
        if not isinstance(items, dict) or not is_strict_tool_schema_compatible(items):
            return False
    elif "items" in schema:
        items = schema.get("items")
        if not isinstance(items, dict) or not is_strict_tool_schema_compatible(items):
            return False
    for combinator in ("anyOf", "allOf"):
        branches = schema.get(combinator)
        if isinstance(branches, list):
            for branch in branches:
                if not is_strict_tool_schema_compatible(branch):
                    return False
    defs = schema.get("$defs") or schema.get("definitions")
    if isinstance(defs, dict):
        for def_schema in defs.values():
            if not is_strict_tool_schema_compatible(def_schema):
                return False
    return True


def build_model_tool_parameters(definition: ToolDefinition) -> tuple[str, dict[str, Any]]:
    """Build the uncompiled model-facing tool description and JSON Schema parameters."""
    description = f"{definition.display_name}: {definition.description} original_name={definition.name} side_effect={definition.side_effect}"
    parameters = definition.input_schema
    if definition.side_effect == "draft":
        from app.ai.workflows.orchestrator.continuation import CONTINUATION_INPUT_SCHEMA

        root_properties = definition.input_schema.get("properties") if isinstance(definition.input_schema, dict) else None
        draft_schema = definition.input_schema
        if isinstance(root_properties, dict) and isinstance(root_properties.get("draft"), dict):
            draft_schema = root_properties["draft"]
        description = f"{description}. Use arguments.draft for the draft object."
        model_properties: dict[str, Any] = {
            "draft": draft_schema,
            "continuation": CONTINUATION_INPUT_SCHEMA,
        }
        if isinstance(root_properties, dict) and isinstance(root_properties.get("intentEvidence"), dict):
            model_properties["intentEvidence"] = root_properties["intentEvidence"]
            description += (
                " Put optional intentEvidence only at arguments.intentEvidence, as a sibling of "
                "arguments.draft; never nest it inside arguments.draft or arguments.draft.payload."
            )
        if any(dt in ALLOWED_DAG_BUNDLE_DRAFT_TYPES for dt in (definition.draft_types or ())):
            model_properties["stageInChangeset"] = {
                "type": "boolean",
                "description": "Set true to stage this draft into the active composite Changeset instead of requesting standalone approval.",
            }
            model_properties["tempRefKey"] = {
                "type": ["string", "null"],
                "description": "Optional temporary output reference key (e.g. 'ing_1', 'recipe_1') for downstream `$ref:<key>` DAG dependencies.",
            }
            model_properties["dependsOnRefs"] = {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional list of upstream tempRefKey values this draft depends on inside the composite Changeset.",
            }
            description += (
                " Set arguments.stageInChangeset=true (with optional tempRefKey / dependsOnRefs and `$ref:<key>` foreign keys) "
                "when assembling a multi-draft composite Changeset before calling changeset.submit."
            )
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
    if strict:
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
