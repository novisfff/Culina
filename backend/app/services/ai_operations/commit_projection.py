"""Draft commit receipt serialization, hashing, replay, and result projection helpers.

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from app.core.utils import utcnow
from app.models.domain import AIApprovalRequest, AIOperation, AITaskDraft
from app.services.ai_auto_execution.policy_types import (
    DraftCommitRequest,
    DraftCommitResult,
    DraftExecutionReceipt,
    normalize_ai_cache_scopes,
)
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_contracts.status import is_operation_completed
from app.services.ai_operations.artifacts import (
    approval_decision_artifacts,
    approval_result_title,
    build_operation_result_entities,
)
from app.services.ai_operations.registry import draft_operation_registry
from app.services.ai_operations.result_projection import (
    build_operation_result_card,
    operation_result_artifacts,
    project_ai_operation_result,
    upsert_message_operation_result,
)
from app.services.serializers import (
    serialize_ai_approval_request,
    serialize_ai_operation,
    serialize_ai_task_draft,
)


def derive_draft_operation_idempotency_key(draft_id: str, draft_version: int) -> str:
    digest = hashlib.sha256(f"{draft_id}\0{draft_version}".encode("utf-8")).hexdigest()
    return f"ai-draft:{digest}"


def derive_draft_payload_hash(payload: dict[str, Any]) -> str:
    normalized_payload = dict(payload)
    normalized_payload.pop("intentEvidence", None)
    canonical = json.dumps(normalized_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def payload_contains_recipe_cook(draft_type: str, payload: dict[str, Any] | None) -> bool:
    _ = payload
    return draft_type == "recipe_cook"


def empty_receipt() -> DraftExecutionReceipt:
    return DraftExecutionReceipt(
        business_entity={},
        entity_ids=(),
        cache_scopes=("ai_conversation",),
        revert_adapter_key=None,
        revert_context=None,
    )


def apply_operation_request_audit(
    operation: AIOperation,
    *,
    request: DraftCommitRequest,
) -> None:
    operation.actor_user_id = request.actor_user_id
    operation.approval_request_id = request.approval_request_id
    operation.authorization_source = request.authorization_source
    operation.authorization_snapshot_json = dict(request.authorization_snapshot)


def receipt_to_json(receipt: DraftExecutionReceipt) -> dict[str, Any]:
    return jsonable_encoder(
        {
            "business_entity": receipt.business_entity,
            "entity_ids": list(receipt.entity_ids),
            "cache_scopes": list(receipt.cache_scopes),
            "revert_adapter_key": receipt.revert_adapter_key,
            "revert_context": receipt.revert_context,
        }
    )


def receipt_from_operation(operation: AIOperation) -> DraftExecutionReceipt:
    result = operation.result_json if isinstance(operation.result_json, dict) else None
    if result is None:
        raise AIConflictError("已完成操作缺少可重放结果")
    return DraftExecutionReceipt(
        business_entity=dict(result.get("business_entity") or {}),
        entity_ids=tuple(str(value) for value in result.get("entity_ids") or ()),
        cache_scopes=normalize_ai_cache_scopes(result.get("cache_scopes")),
        revert_adapter_key=(
            str(result.get("revert_adapter_key")) if result.get("revert_adapter_key") else None
        ),
        revert_context=(
            dict(result.get("revert_context"))
            if isinstance(result.get("revert_context"), dict)
            else None
        ),
    )


def persist_commit_result(
    db: Session,
    *,
    request: DraftCommitRequest,
    operation: AIOperation,
    draft: AITaskDraft,
    receipt: DraftExecutionReceipt,
    persist_message_result: bool = True,
) -> DraftCommitResult:
    approval_record: dict[str, Any]
    if request.approval_request_id:
        approval = db.get(AIApprovalRequest, request.approval_request_id)
        approval_record = serialize_ai_approval_request(approval) if approval is not None else {}
        if approval_record.get("status") != "approved":
            approval_record = {**approval_record, "status": "approved", "decision": "approved"}
    else:
        approval_record = {
            "id": None,
            "status": "approved",
            "approval_type": operation.operation_type,
            "message_id": draft.message_id,
        }
    draft_record = serialize_ai_task_draft(draft)
    operation_record = serialize_ai_operation(operation)
    internal_artifacts = tuple(
        approval_decision_artifacts(
            approval=approval_record,
            draft=draft_record,
            operation=operation_record,
            business_entity=receipt.business_entity or None,
        )
    )
    draft_config = draft_operation_registry.approval_config_for_payload(
        draft.draft_type,
        draft.payload,
    )
    is_completed_result = (
        approval_record.get("status") == "approved"
        and is_operation_completed(operation_record.get("status"))
    )
    entities = (
        tuple(
            build_operation_result_entities(
                draft_type=draft.draft_type,
                approval_type=str(approval_record.get("approval_type") or ""),
                draft_payload=draft.payload if isinstance(draft.payload, dict) else {},
                business_artifacts=[
                    artifact
                    for artifact in internal_artifacts
                    if artifact.get("kind") == "business_entity"
                ],
            )
        )
        if is_completed_result
        else ()
    )
    projection = project_ai_operation_result(
        operation=operation,
        draft=draft,
        entities=entities,
        cache_scopes=receipt.cache_scopes,
        server_now=request.committed_at,
    )
    workspace_label = draft_operation_registry.workspace_label(draft.draft_type)
    failure = (
        operation.result_json.get("failure")
        if isinstance(operation.result_json, dict)
        and isinstance(operation.result_json.get("failure"), dict)
        else {}
    )
    explicit_recovery_hint = failure.get("recovery_hint")
    recovery_hint = (
        str(explicit_recovery_hint)
        if explicit_recovery_hint
        else (
            "请检查当前状态后重新生成草稿"
            if projection.result_status == "failed"
            else None
        )
    )
    failure_summary = (
        failure.get("failure_summary")
        if isinstance(failure.get("failure_summary"), dict)
        else None
    )
    can_retry_original = (
        bool(failure.get("can_retry_original"))
        if "can_retry_original" in failure
        else None
    )
    failed_title = (
        "保存未完成"
        if operation.execution_mode == "manual_approval"
        else "自动执行未完成"
    )
    card = build_operation_result_card(
        projection,
        title=(
            approval_result_title(draft_config.get("title"), fallback=draft.draft_type)
            if is_completed_result
            else failed_title
        ),
        workspace_label=workspace_label,
        approval_id=(str(approval_record.get("id")) if approval_record.get("id") else None),
        workspace_hint=recovery_hint,
        error_code=(str(operation.error_code) if operation.error_code else None),
        recovery_hint=recovery_hint,
        failure_summary=failure_summary,
        can_retry_original=can_retry_original,
        draft_title=(str(draft_config.get("title") or "").strip() or None),
    )
    result_artifacts = operation_result_artifacts(projection, card=card)
    result_part = (
        upsert_message_operation_result(
            db,
            message_id=draft.message_id,
            projection=projection,
            card=card,
            artifacts=result_artifacts,
            approval_id=(str(approval_record.get("id")) if approval_record.get("id") else None),
        )
        if persist_message_result
        else {}
    )
    return DraftCommitResult(
        operation_id=operation.id,
        receipt=receipt,
        projection=projection,
        result_part=result_part,
        internal_artifacts=internal_artifacts,
        public_artifacts=result_artifacts,
    )


def replay_commit_result(
    db: Session,
    *,
    operation: AIOperation,
    draft: AITaskDraft,
    persist_message_result: bool = True,
) -> DraftCommitResult:
    request = DraftCommitRequest(
        family_id=operation.family_id,
        actor_user_id=str(operation.actor_user_id or draft.updated_by or draft.created_by or ""),
        conversation_id=draft.conversation_id,
        run_id=operation.run_id,
        draft_id=draft.id,
        draft_version=draft.version,
        committed_payload=dict(operation.committed_payload_json or {}),
        execution_mode=operation.execution_mode,  # type: ignore[arg-type]
        authorization_source=operation.authorization_source,  # type: ignore[arg-type]
        authorization_snapshot=dict(operation.authorization_snapshot_json or {}),
        approval_request_id=operation.approval_request_id,
        policy_key=operation.policy_key,
        policy_version=operation.policy_version,
        policy_reason_codes=tuple(operation.policy_reason_codes or ()),
        committed_at=operation.completed_at or utcnow(),
    )
    return persist_commit_result(
        db,
        request=request,
        operation=operation,
        draft=draft,
        receipt=receipt_from_operation(operation),
        persist_message_result=persist_message_result,
    )


def failed_commit_result(
    db: Session,
    *,
    operation: AIOperation,
    draft: AITaskDraft,
    persist_message_result: bool = True,
) -> DraftCommitResult:
    request = DraftCommitRequest(
        family_id=operation.family_id,
        actor_user_id=str(operation.actor_user_id or draft.updated_by or draft.created_by or ""),
        conversation_id=draft.conversation_id,
        run_id=operation.run_id,
        draft_id=draft.id,
        draft_version=draft.version,
        committed_payload=dict(operation.committed_payload_json or {}),
        execution_mode=operation.execution_mode,  # type: ignore[arg-type]
        authorization_source=operation.authorization_source,  # type: ignore[arg-type]
        authorization_snapshot=dict(operation.authorization_snapshot_json or {}),
        approval_request_id=operation.approval_request_id,
        policy_key=operation.policy_key,
        policy_version=operation.policy_version,
        policy_reason_codes=tuple(operation.policy_reason_codes or ()),
        committed_at=operation.failed_at or utcnow(),
    )
    return persist_commit_result(
        db,
        request=request,
        operation=operation,
        draft=draft,
        receipt=empty_receipt(),
        persist_message_result=persist_message_result,
    )
