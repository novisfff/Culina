from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from app.services.ai_contracts.errors import ApprovalRequired, ToolExecutionError
from app.ai.observability import error_codes
from app.ai.tools.base import ToolDefinition
from app.ai.tools.validation import suggest_property_name
from app.ai.workflows.orchestrator.skill_injection import SkillInjectionManager
from app.ai.workflows.orchestrator.continuation import normalize_continuation
from app.ai.workflows.orchestrator.profiles import OrchestratorCapabilityPolicy
from app.ai.workflows.orchestrator.state import OrchestratorRunState
from app.services.ai_auto_execution.intent_evidence import (
    intent_evidence_validation_record,
    validate_intent_evidence,
)
from app.services.ai_auto_execution.policy_types import TrustedResolutionSource
from app.services.ai_operations.changeset_dag import (
    ALLOWED_DAG_BUNDLE_DRAFT_TYPES,
    ELIGIBLE_REF_PRODUCER_DRAFT_TYPES,
    has_payload_refs,
    normalize_depends_on_refs,
    validate_temp_ref_key,
)
from app.services.ai_operations.staging_changeset import (
    StagingChangesetService,
)


@dataclass(frozen=True, slots=True)
class PreparedToolPayload:
    payload: dict[str, Any]
    continuation: dict[str, Any] = field(default_factory=dict)
    stage_in_changeset: bool = False
    temp_ref_key: str | None = None
    depends_on_refs: list[str] = field(default_factory=list)


def should_stage_in_changeset(
    *,
    state: OrchestratorRunState,
    draft_type: str,
    stage_in_changeset: bool = False,
    temp_ref_key: str | None = None,
    depends_on_refs: list[str] | None = None,
    draft_payload: dict[str, Any] | None = None,
) -> bool:
    if draft_type not in ALLOWED_DAG_BUNDLE_DRAFT_TYPES:
        return False
    if stage_in_changeset or bool(temp_ref_key) or bool(depends_on_refs):
        return True
    if state.active_changeset_id is not None:
        return True
    if isinstance(draft_payload, dict) and has_payload_refs(draft_payload):
        return True
    return draft_type in {"meal_plan", "shopping_list"} and {"meal_plan", "shopping_list"} <= set(
        state.active_skill_keys
    )


def _reject_nested_intent_evidence(draft: dict[str, Any]) -> None:
    if "intentEvidence" in draft:
        raise ValueError("intentEvidence must be placed at top-level arguments.intentEvidence, not inside arguments.draft")
    nested_payload = draft.get("payload")
    if isinstance(nested_payload, dict) and "intentEvidence" in nested_payload:
        raise ValueError("intentEvidence must be placed at top-level arguments.intentEvidence, not inside arguments.draft.payload")
    operations = draft.get("operations")
    if isinstance(operations, list):
        for operation in operations:
            if not isinstance(operation, dict):
                continue
            if "intentEvidence" in operation or (
                isinstance(operation.get("payload"), dict) and "intentEvidence" in operation["payload"]
            ):
                raise ValueError(
                    "intentEvidence must be placed at top-level arguments.intentEvidence, not inside arguments.draft.operations"
                )


def _validate_draft_wrapper_keys(
    *,
    payload: dict[str, Any],
    execution_definition: ToolDefinition,
    input_properties: dict[str, Any],
) -> None:
    draft_types = tuple(execution_definition.draft_types or ())
    allows_dag = any(dt in ALLOWED_DAG_BUNDLE_DRAFT_TYPES for dt in draft_types)
    allows_producer_ref = any(dt in ELIGIBLE_REF_PRODUCER_DRAFT_TYPES for dt in draft_types)
    allowed_wrapper_keys: set[str] = {"draft", "continuation"}
    if "intentEvidence" in input_properties:
        allowed_wrapper_keys.add("intentEvidence")
    if allows_dag:
        allowed_wrapper_keys.update({"stageInChangeset", "dependsOnRefs"})
    if allows_producer_ref:
        allowed_wrapper_keys.add("tempRefKey")

    if not allows_dag:
        for dag_key in ("stageInChangeset", "tempRefKey", "dependsOnRefs"):
            if payload.get(dag_key) not in (None, False, []):
                raise ToolExecutionError(
                    f"工具 {execution_definition.name} 不支持组合变更篮参数 {dag_key}，请直接发起独立草稿。",
                    code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
                    details={"hint": f"移除顶层参数 {dag_key} 后直接调用 {execution_definition.name}。"},
                )
    elif not allows_producer_ref and payload.get("tempRefKey") not in (None, ""):
        raise ToolExecutionError(
            f"工具 {execution_definition.name} 不支持 tempRefKey；tempRefKey 只能绑定在新建食材、食物或菜谱草稿上。",
            code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
            details={"hint": "移除顶层参数 tempRefKey；如需引用上游新建草稿请使用 dependsOnRefs 和 `$ref:<key>`。"},
        )

    unknown_keys = [
        str(key)
        for key in payload.keys()
        if str(key) not in allowed_wrapper_keys
        # Ignore explicitly null/false DAG keys already allowed to be omitted.
        and not (str(key) in {"stageInChangeset", "tempRefKey", "dependsOnRefs"} and payload.get(key) in (None, False, []))
        # Ignore explicitly null intentEvidence on draft_then_confirm tools.
        and not (str(key) == "intentEvidence" and payload.get(key) is None)
    ]
    if unknown_keys:
        issues: list[dict[str, Any]] = []
        hints: list[str] = []
        for bad_key in unknown_keys[:5]:
            if bad_key == "intentEvidence" and "intentEvidence" not in input_properties:
                hint = f"{execution_definition.name} 是人工确认草稿工具，不需要传 intentEvidence，请移除该字段。"
            else:
                suggestion = suggest_property_name(bad_key, sorted(allowed_wrapper_keys), exclude=payload.keys())
                hint = f"请改用 '{suggestion}'" if suggestion else f"仅允许顶层包装键: {', '.join(sorted(allowed_wrapper_keys))}"
            issues.append({"path": bad_key, "code": "unknown_field", "hint": hint})
            hints.append(f"{bad_key}: {hint}")
        raise ToolExecutionError(
            f"{execution_definition.name} input contains unsupported top-level keys: {', '.join(unknown_keys)}",
            code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
            details={"issues": issues, "hint": "；".join(hints)},
        )


def _infer_draft_envelope_defaults(
    draft: dict[str, Any],
    execution_definition: ToolDefinition,
) -> dict[str, Any]:
    """Auto-infer omitted `draftType` and `schemaVersion` for single-draft-type tools."""
    draft_types = tuple(execution_definition.draft_types or ())
    if len(draft_types) != 1:
        return draft
    inferred_type = draft_types[0]
    updated = dict(draft)
    if not str(updated.get("draftType") or updated.get("draft_type") or "").strip():
        updated["draftType"] = inferred_type
    if not str(updated.get("schemaVersion") or updated.get("schema_version") or "").strip():
        has_operations = isinstance(updated.get("operations"), list) and len(updated.get("operations") or []) > 0
        action = str(updated.get("action") or "").strip()
        nested_payload = updated.get("payload")
        has_nested_payload = isinstance(nested_payload, dict) and bool(nested_payload)
        if inferred_type == "recipe_cook":
            updated["schemaVersion"] = "recipe_cook_operation.v2"
        elif inferred_type in {"inventory_intake", "inventory_operation", "family_memory"}:
            updated["schemaVersion"] = f"{inferred_type}.v1"
        elif inferred_type in {"shopping_list", "meal_plan"}:
            updated["schemaVersion"] = f"{inferred_type}_operation.v1" if has_operations else f"{inferred_type}.v1"
        elif inferred_type == "ingredient_profile":
            updated["schemaVersion"] = (
                "ingredient_profile_operation.v1"
                if has_operations or action in {"update", "transition_tracking_mode"}
                else "ingredient_profile.v1"
            )
        elif inferred_type in {"food_profile", "meal_log", "recipe"}:
            is_op = (action and action != "create") or (action == "create" and has_nested_payload)
            updated["schemaVersion"] = f"{inferred_type}_operation.v1" if is_op else f"{inferred_type}.v1"
        else:
            updated["schemaVersion"] = f"{inferred_type}.v1"
    return updated


def prepare_tool_payload(
    *,
    payload: dict[str, Any],
    execution_definition: ToolDefinition,
    source_skill_key: str | None = None,
    injection_manager: SkillInjectionManager | None = None,
    capability_policy: OrchestratorCapabilityPolicy | None = None,
) -> PreparedToolPayload:
    if execution_definition.side_effect != "draft" or not isinstance(payload.get("draft"), dict):
        return PreparedToolPayload(payload=payload)
    _reject_nested_intent_evidence(payload["draft"])
    input_properties = (
        execution_definition.input_schema.get("properties")
        if isinstance(execution_definition.input_schema, dict)
        and isinstance(execution_definition.input_schema.get("properties"), dict)
        else {}
    )
    _validate_draft_wrapper_keys(
        payload=payload,
        execution_definition=execution_definition,
        input_properties=input_properties,
    )
    normalized_draft = _infer_draft_envelope_defaults(payload["draft"], execution_definition)
    tool_payload: dict[str, Any] = (
        {"draft": normalized_draft}
        if "draft" in input_properties
        else normalized_draft
    )
    if "intentEvidence" in payload and payload["intentEvidence"] is not None:
        if not isinstance(payload["intentEvidence"], dict):
            raise ValueError("intentEvidence must be an object")
        if isinstance(tool_payload, dict) and "draft" in input_properties and "intentEvidence" in input_properties:
            tool_payload["intentEvidence"] = payload["intentEvidence"]
    stage_in_changeset = bool(payload.get("stageInChangeset"))
    temp_ref_key = validate_temp_ref_key(payload.get("tempRefKey"))
    depends_on_refs = normalize_depends_on_refs(payload.get("dependsOnRefs"))
    if temp_ref_key or depends_on_refs:
        stage_in_changeset = True
    raw_continuation = payload.get("continuation")
    if raw_continuation is not None and (
        stage_in_changeset
        or temp_ref_key is not None
        or bool(depends_on_refs)
        or has_payload_refs(payload["draft"])
    ):
        raise ToolExecutionError(
            "continuation 不能与组合变更篮参数（stageInChangeset / tempRefKey / dependsOnRefs / $ref:）同时使用。",
            code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
            details={"hint": "组合暂存多个草稿时请去掉 continuation；单草稿审批后续跑时请去掉暂存参数与 $ref:。"},
        )
    if raw_continuation is None:
        return PreparedToolPayload(
            payload=tool_payload,
            stage_in_changeset=stage_in_changeset,
            temp_ref_key=temp_ref_key,
            depends_on_refs=depends_on_refs,
        )
    if not isinstance(raw_continuation, dict):
        raise ValueError("continuation must be an object")
    if not source_skill_key or injection_manager is None or capability_policy is None:
        raise ValueError("continuation requires one owning Skill and active capability policy")
    continuation = normalize_continuation(
        payload=raw_continuation,
        source_skill_key=source_skill_key,
        skill_registry=injection_manager.skill_registry,
        capability_policy=capability_policy,
    )
    return PreparedToolPayload(
        payload=tool_payload,
        continuation=continuation,
        stage_in_changeset=stage_in_changeset,
        temp_ref_key=temp_ref_key,
        depends_on_refs=depends_on_refs,
    )


def _resolve_draft_type(
    injection_manager: SkillInjectionManager,
    tool_name: str,
    draft: dict[str, Any],
    active_skill_keys: list[str],
    tool_draft_types: list[str] | tuple[str, ...] | None = None,
) -> str:
    if tool_draft_types is not None:
        try:
            return injection_manager.draft_type_from_tool_output(
                tool_name,
                draft,
                active_skill_keys,
                tool_draft_types=tool_draft_types,
            )
        except TypeError:
            pass
    return injection_manager.draft_type_from_tool_output(tool_name, draft, active_skill_keys)


def enforce_single_draft_per_call(
    *,
    state: OrchestratorRunState,
    injection_manager: SkillInjectionManager,
    tool_name: str,
    tool_payload: dict[str, Any],
    stage_in_changeset: bool = False,
    temp_ref_key: str | None = None,
    depends_on_refs: list[str] | None = None,
    tool_draft_types: list[str] | tuple[str, ...] | None = None,
) -> None:
    if not state.draft_created_this_call:
        return
    retry_draft = tool_payload.get("draft") if isinstance(tool_payload.get("draft"), dict) else {}
    if retry_draft:
        retry_draft_type = _resolve_draft_type(
            injection_manager,
            tool_name,
            retry_draft,
            state.active_skill_keys,
            tool_draft_types,
        )
        if should_stage_in_changeset(
            state=state,
            draft_type=retry_draft_type,
            stage_in_changeset=stage_in_changeset,
            temp_ref_key=temp_ref_key,
            depends_on_refs=depends_on_refs,
            draft_payload=retry_draft,
        ):
            return
        retry_key = (
            retry_draft_type,
            json.dumps(retry_draft, sort_keys=True, ensure_ascii=False, default=str),
        )
        if retry_key in state.draft_input_keys_this_call:
            raise ApprovalRequired("approval required")
    raise ApprovalRequired("approval required")


def capture_draft_output(
    *,
    state: OrchestratorRunState,
    injection_manager: SkillInjectionManager,
    tool_name: str,
    tool_payload: dict[str, Any],
    output: dict[str, Any],
    continuation: dict[str, Any],
    progressive_draft_publisher,
    current_message: str = "",
    family_id: str = "",
    trusted_resolution_sources: dict[str, TrustedResolutionSource] | None = None,
    tool_call_id: str | None = None,
    db: Any | None = None,
    user_id: str = "",
    conversation_id: str = "",
    run_id: str = "",
    message_id: str | None = None,
    stage_in_changeset: bool = False,
    temp_ref_key: str | None = None,
    depends_on_refs: list[str] | None = None,
    tool_draft_types: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any] | None:
    input_draft = tool_payload.get("draft") if isinstance(tool_payload.get("draft"), dict) else {}
    raw_intent_evidence = (
        tool_payload.get("intentEvidence")
        if isinstance(tool_payload.get("intentEvidence"), dict)
        else None
    )
    draft = output.get("draft")
    if isinstance(draft, dict):
        draft_type = _resolve_draft_type(
            injection_manager,
            tool_name,
            draft,
            state.active_skill_keys,
            tool_draft_types,
        )
        if (
            db is not None
            and run_id
            and conversation_id
            and not continuation
            and should_stage_in_changeset(
                state=state,
                draft_type=draft_type,
                stage_in_changeset=stage_in_changeset,
                temp_ref_key=temp_ref_key,
                depends_on_refs=depends_on_refs,
                draft_payload=draft,
            )
        ):
            staged_receipt = StagingChangesetService.stage_draft_item(
                db,
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                run_id=run_id,
                message_id=message_id,
                draft_type=draft_type,
                payload=draft,
                schema_version=str(draft.get("schemaVersion") or f"{draft_type}.v1"),
                source_tool_call_id=tool_call_id,
                tool_name=tool_name,
                temp_ref_key=temp_ref_key,
                depends_on_refs=depends_on_refs,
            )
            state.active_changeset_id = str(staged_receipt["changesetId"])
            state.ever_had_active_changeset = True
            state.has_readable_artifacts = True
            item_draft_id = str(staged_receipt["itemDraftId"])
            if item_draft_id not in state.staged_draft_ids:
                state.staged_draft_ids.append(item_draft_id)
            state.active_changeset_summary = StagingChangesetService.summarize_active_changeset(
                db,
                family_id=family_id,
                run_id=run_id,
            )
            return staged_receipt
        if input_draft:
            state.draft_input_keys_this_call.add(
                (
                    _resolve_draft_type(
                        injection_manager,
                        tool_name,
                        input_draft,
                        state.active_skill_keys,
                        tool_draft_types,
                    ),
                    json.dumps(input_draft, sort_keys=True, ensure_ascii=False, default=str),
                )
            )
        owning_skill_keys = (
            injection_manager.skill_keys_for_tool(tool_name, state.active_skill_keys)
            if hasattr(injection_manager, "skill_keys_for_tool")
            else []
        )
        skill_registry = getattr(injection_manager, "skill_registry", None)
        skill_approval_policy = (
            skill_registry.get(owning_skill_keys[0]).manifest.approval_policy
            if len(owning_skill_keys) == 1 and skill_registry is not None
            else "draft_then_confirm"
        )
        draft_record = {
            "draft_type": draft_type,
            "payload": draft,
            "schema_version": str(draft.get("schemaVersion") or f"{draft_type}.v1"),
            "tool": tool_name,
            **({"source_tool_call_id": str(tool_call_id)} if tool_call_id else {}),
            "skill_approval_policy": skill_approval_policy,
            "continuation": continuation,
            "intent_evidence_input": raw_intent_evidence,
            "trusted_resolution_sources": dict(trusted_resolution_sources or {}),
            "intent_evidence_validation": intent_evidence_validation_record(
                validate_intent_evidence(
                    evidence=raw_intent_evidence,
                    current_message=current_message,
                    family_id=family_id,
                    requirements=(),
                    trusted_sources=trusted_resolution_sources or {},
                    draft_type=draft_type,
                )
            ),
        }
        draft_key = (
            draft_type,
            json.dumps(draft, sort_keys=True, ensure_ascii=False, default=str),
        )
        published = state.published_drafts_by_key.get(draft_key)
        if published is None and progressive_draft_publisher is not None:
            published = progressive_draft_publisher(draft_record)
            state.published_drafts_by_key[draft_key] = published
        if published:
            draft_record.update(published)
            state.has_readable_artifacts = True
        state.draft_outputs.append(draft_record)
        route_status = str(draft_record.get("route_status") or "")
        route_outcome = draft_record.get("route_outcome")
        if route_status in {"auto_executed", "no_change", "execution_failed"} and route_outcome is not None:
            state.draft_routed_this_call = True
            projection = getattr(route_outcome, "projection", None)
            operation_result: dict[str, Any] = {
                "route_status": route_status,
                "draft_id": str(getattr(route_outcome, "draft_id", "") or ""),
                "approval_id": getattr(route_outcome, "approval_id", None),
                "operation_id": getattr(route_outcome, "operation_id", None),
            }
            if projection is not None:
                from app.services.ai_operations.result_projection import (
                    serialize_ai_operation_result_projection,
                )

                operation_result["projection"] = serialize_ai_operation_result_projection(projection)
            # Return the committed result as an ordinary tool result.  The
            # provider must see it and decide how to explain the outcome; the
            # runtime must not terminate the model turn with a canned sentence.
            # Keep draft_created_this_call=False so a second draft in this same
            # message can be validated and cleanly degraded to manual approval.
            return {"operation_result": operation_result}
    state.draft_created_this_call = True
    latest_draft = state.draft_outputs[-1] if state.draft_outputs else {}
    approval_receipt = {
        "draftId": str(latest_draft.get("draft_id") or latest_draft.get("id") or ""),
        "approvalId": str(latest_draft.get("approval_id") or ""),
        "draftType": str(latest_draft.get("draft_type") or ""),
    }
    raise ApprovalRequired("approval required", draft=approval_receipt)
