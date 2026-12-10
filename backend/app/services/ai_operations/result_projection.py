from __future__ import annotations

import copy
from datetime import datetime
from typing import Any, cast

from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from app.models.domain import AIMessage, AIOperation, AITaskDraft
from app.services.ai_timeline import AITimelineService
from app.services.ai_auto_execution.policy_types import (
    AICacheScope,
    AIOperationResultProjection,
    ExecutionMode,
    RevertAvailability,
)
from app.services.ai_contracts.result_hydration import (
    _expire_revert_availability,
    _hydrate_operation_result_payload,
    as_utc as _as_utc,
    hydrate_operation_result_server_now,
)
from app.services.ai_contracts.errors import (
    DOMAIN_VALIDATION_ERROR_CODE,
    is_safe_validation_display_message,
)
from app.services.ai_contracts.status import normalize_draft_status, normalize_operation_status


PUBLIC_RESULT_FIELDS = (
    "draft_id",
    "operation_id",
    "result_status",
    "execution_mode",
    "operation_status",
    "execution_explanation",
    "revert_availability",
    "revertible_until",
    "revert_blocked_code",
    "server_now",
    "entities",
    "cache_scopes",
)

PUBLIC_RESULT_ENTITY_FIELDS = (
    "id",
    "label",
    "entityType",
    "operation",
    "operationLabel",
    "updatedAt",
)

EXECUTION_EXPLANATIONS = {
    "manual_approval": "已按你的确认执行。",
    "policy_no_change": "相关内容已经是你要求的状态。",
    "pending": "操作正在处理中。",
    "reverted": "已撤销该操作。",
}

SAFE_FAILURE_EXPLANATIONS = {
    "draft_commit_transient_database_error": "数据库暂时不可用，请重试原草稿",
    "draft_commit_database_error": "数据库写入失败，请稍后重试",
    "draft_commit_domain_conflict": "目标状态已变化，请刷新后重新生成草稿",
    "idempotency_key_reused": "相同操作标识已用于不同内容，请重新生成草稿",
}
DEFAULT_FAILURE_EXPLANATION = "操作未能完成，请稍后重新生成草稿"


def _public_entities(entities: tuple[dict[str, Any], ...]) -> tuple[dict[str, Any], ...]:
    public: list[dict[str, Any]] = []
    for entity in entities:
        if not isinstance(entity, dict):
            continue
        public.append(
            {
                field: copy.deepcopy(entity[field])
                for field in PUBLIC_RESULT_ENTITY_FIELDS
                if field in entity
            }
        )
    return tuple(public)


def project_ai_operation_result(
    *,
    draft: AITaskDraft,
    operation: AIOperation | None,
    entities: tuple[dict[str, Any], ...],
    cache_scopes: tuple[AICacheScope, ...],
    server_now: datetime,
) -> AIOperationResultProjection:
    if normalize_draft_status(draft.status) == "no_change":
        return AIOperationResultProjection(
            draft_id=draft.id,
            operation_id=None,
            result_status="no_change",
            execution_mode="policy_no_change",
            operation_status=None,
            execution_explanation=EXECUTION_EXPLANATIONS["policy_no_change"],
            revert_availability="unsupported",
            revertible_until=None,
            revert_blocked_code=None,
            server_now=_as_utc(server_now),
            entities=_public_entities(entities),
            cache_scopes=("ai_conversation",),
        )
    if operation is None:
        raise ValueError("真实写入结果必须关联 AIOperation")
    return _project_persisted_operation(
        draft=draft,
        operation=operation,
        entities=entities,
        cache_scopes=cache_scopes,
        server_now=server_now,
    )


def _project_persisted_operation(
    *,
    draft: AITaskDraft,
    operation: AIOperation,
    entities: tuple[dict[str, Any], ...],
    cache_scopes: tuple[AICacheScope, ...],
    server_now: datetime,
) -> AIOperationResultProjection:
    now = _as_utc(server_now)
    raw_status = normalize_operation_status(operation.status)
    execution_mode = cast(ExecutionMode, operation.execution_mode)
    if raw_status == "failed":
        result_status = "failed"
        operation_status = "failed"
        error_code_str = str(operation.error_code or "")
        if (
            error_code_str == DOMAIN_VALIDATION_ERROR_CODE
            and is_safe_validation_display_message(operation.error_message)
        ):
            explanation = str(operation.error_message).strip()
        else:
            explanation = SAFE_FAILURE_EXPLANATIONS.get(
                error_code_str,
                DEFAULT_FAILURE_EXPLANATION,
            )
        availability: RevertAvailability = "unsupported"
    elif raw_status == "reverted":
        result_status = "reverted"
        operation_status = "reverted"
        explanation = EXECUTION_EXPLANATIONS["reverted"]
        availability = "reverted"
    elif raw_status == "pending":
        result_status = "completed"
        operation_status = "pending"
        explanation = EXECUTION_EXPLANATIONS["pending"]
        availability = "unsupported"
    elif raw_status == "completed":
        result_status = "completed"
        operation_status = "completed"
        # Policy-auto results are returned to the model as tool data.  Keep
        # this projection field empty so a server-owned canned explanation
        # cannot leak into the user-facing assistant response or result card.
        explanation = (
            ""
            if execution_mode == "policy_auto"
            else EXECUTION_EXPLANATIONS.get(
                execution_mode,
                EXECUTION_EXPLANATIONS["manual_approval"],
            )
        )
        availability = _completed_revert_availability(operation, server_now=now)
    else:
        raise ValueError("AIOperation 操作状态无效")
    return AIOperationResultProjection(
        draft_id=draft.id,
        operation_id=operation.id,
        result_status=cast(Any, result_status),
        execution_mode=execution_mode,
        operation_status=cast(Any, operation_status),
        execution_explanation=explanation,
        revert_availability=availability,
        revertible_until=(
            _as_utc(operation.revertible_until)
            if operation.revertible_until is not None
            else None
        ),
        revert_blocked_code=operation.revert_blocked_code,
        server_now=now,
        entities=_public_entities(entities if result_status == "completed" else ()),
        cache_scopes=tuple(cache_scopes),
    )


def _completed_revert_availability(
    operation: AIOperation,
    *,
    server_now: datetime,
) -> RevertAvailability:
    if operation.revert_blocked_code:
        return "blocked"
    if (
        not operation.revert_adapter_key
        or not isinstance(operation.revert_context_json, dict)
        or not operation.revert_context_json
        or operation.revertible_until is None
    ):
        return "unsupported"
    if server_now > _as_utc(operation.revertible_until):
        return "expired"
    return "available"


def serialize_ai_operation_result_projection(
    projection: AIOperationResultProjection,
) -> dict[str, Any]:
    encoded = jsonable_encoder(projection)
    return {field: encoded[field] for field in PUBLIC_RESULT_FIELDS}


def _sanitize_public_failure_summary(failure_summary: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(failure_summary, dict):
        return None
    sanitized: dict[str, Any] = {}
    error_message = str(failure_summary.get("errorMessage") or "").strip()
    if error_message:
        sanitized["errorMessage"] = error_message
    recovery_hint = str(failure_summary.get("recoveryHint") or "").strip()
    if recovery_hint:
        sanitized["recoveryHint"] = recovery_hint
    failed_ids = failure_summary.get("failedOperationIds")
    if isinstance(failed_ids, list):
        clean_ids = [str(item).strip() for item in failed_ids if str(item or "").strip()][:10]
        if clean_ids:
            sanitized["failedOperationIds"] = clean_ids
    raw_summaries = failure_summary.get("failedOperationSummaries")
    if isinstance(raw_summaries, list):
        clean_summaries: list[dict[str, Any]] = []
        for entry in raw_summaries[:10]:
            if not isinstance(entry, dict):
                continue
            item: dict[str, Any] = {}
            for key in ("operationId", "action", "targetId", "summary", "recoveryHint"):
                val = entry.get(key)
                if isinstance(val, str) and val.strip():
                    item[key] = val.strip()
            raw_current = entry.get("currentValue")
            if isinstance(raw_current, dict):
                clean_current: dict[str, Any] = {}
                for ckey in ("id", "label", "summary", "status", "updatedAt"):
                    cval = raw_current.get(ckey)
                    if isinstance(cval, str) and cval.strip():
                        clean_current[ckey] = cval.strip()
                if clean_current:
                    item["currentValue"] = clean_current
            if item:
                clean_summaries.append(item)
        if clean_summaries:
            sanitized["failedOperationSummaries"] = clean_summaries
    return sanitized or None


def build_operation_result_card(
    projection: AIOperationResultProjection,
    *,
    title: str,
    workspace_label: str,
    approval_id: str | None = None,
    workspace_hint: str | None = None,
    error_code: str | None = None,
    recovery_hint: str | None = None,
    failure_summary: dict[str, Any] | None = None,
    can_retry_original: bool | None = None,
    draft_title: str | None = None,
) -> dict[str, Any]:
    count = len(projection.entities)
    if projection.result_status == "no_change":
        count_label = "无需修改"
    elif projection.result_status == "failed":
        count_label = "未完成"
    else:
        count_label = f"{count} 项"
    data: dict[str, Any] = {
        **serialize_ai_operation_result_projection(projection),
        "actionSummary": projection.execution_explanation or title,
        "entityCount": count,
        "entityCountLabel": count_label,
        "workspaceLabel": workspace_label,
        "workspaceHint": workspace_hint or f"可前往{workspace_label}查看",
        # Compatibility aliases remain display-only; the public result record
        # above is always produced from the fixed whitelist.
        "approvalId": approval_id,
        "operationId": projection.operation_id,
        "draftId": projection.draft_id,
    }
    if error_code:
        data["errorCode"] = error_code
    if recovery_hint:
        data["recoveryHint"] = recovery_hint
    if projection.result_status == "failed":
        clean_failure_summary = _sanitize_public_failure_summary(failure_summary)
        if clean_failure_summary:
            data["failureSummary"] = clean_failure_summary
        if can_retry_original is not None:
            data["canRetryOriginal"] = bool(can_retry_original)
        if draft_title and draft_title.strip():
            data["draftTitle"] = draft_title.strip()
    return {
        "id": f"operation-result:{projection.draft_id}",
        "type": "operation_result",
        "title": title,
        "data": data,
    }


def operation_result_artifacts(
    projection: AIOperationResultProjection,
    *,
    card: dict[str, Any],
) -> tuple[dict[str, Any], ...]:
    return (
        {
            "id": f"ai_operation_result:{projection.draft_id}",
            "type": "ai_operation_result",
            "kind": "operation_result",
            "version": 1,
            "status": projection.result_status,
            "sourceDraftId": projection.draft_id,
            "sourceOperationId": projection.operation_id,
            "payload": copy.deepcopy(card),
        },
    )


def upsert_message_operation_result(
    db: Session,
    *,
    message_id: str | None,
    projection: AIOperationResultProjection,
    card: dict[str, Any],
    artifacts: tuple[dict[str, Any], ...],
    approval_id: str | None = None,
) -> dict[str, Any]:
    _validate_public_operation_result_artifacts(
        artifacts,
        draft_id=projection.draft_id,
    )
    if not message_id:
        return {}
    message = db.get(AIMessage, message_id)
    if message is None:
        return {}
    del approval_id
    encoded_card = jsonable_encoder(card)
    existing_part = next(
        (
            part
            for part in (message.parts or [])
            if isinstance(part, dict) and _part_draft_id(part) == projection.draft_id
        ),
        None,
    )
    result_part = {
        "id": (
            str(existing_part.get("id") or "")
            if existing_part is not None
            else f"operation-result-part:{projection.draft_id}"
        ),
        "type": "result_card",
        "card": encoded_card,
    }
    timeline = AITimelineService(db)
    if existing_part is None:
        mutation = timeline.append_part(
            family_id=message.family_id,
            conversation_id=message.conversation_id,
            message_id=message.id,
            run_id=message.run_id,
            part=result_part,
            created_by=message.created_by,
            allow_after_terminal=True,
        )
    else:
        mutation = timeline.replace_part(
            family_id=message.family_id,
            conversation_id=message.conversation_id,
            message_id=message.id,
            run_id=message.run_id,
            part_id=result_part["id"],
            part=result_part,
            created_by=message.created_by,
            allow_after_terminal=True,
        )
    message = mutation.message or message
    _upsert_message_artifacts(
        db,
        message=message,
        artifacts=artifacts,
    )
    return result_part


def _validate_public_operation_result_artifacts(
    artifacts: tuple[dict[str, Any], ...],
    *,
    draft_id: str,
) -> None:
    if len(artifacts) != 1:
        raise ValueError("公开操作结果必须且只能包含一个 Artifact")
    artifact = artifacts[0]
    if (
        artifact.get("id") != f"ai_operation_result:{draft_id}"
        or artifact.get("type") != "ai_operation_result"
        or artifact.get("kind") != "operation_result"
        or artifact.get("sourceDraftId") != draft_id
    ):
        raise ValueError("公开操作结果 Artifact 与草稿不匹配")


def _part_draft_id(part: dict[str, Any]) -> str:
    if part.get("type") != "result_card" or not isinstance(part.get("card"), dict):
        return ""
    card = part["card"]
    data = card.get("data") if isinstance(card.get("data"), dict) else {}
    return str(data.get("draft_id") or data.get("draftId") or "")


def _upsert_message_artifacts(
    db: Session,
    *,
    message: AIMessage,
    artifacts: tuple[dict[str, Any], ...],
) -> None:
    from app.services.ai_operations.messages import persist_message_artifacts

    persist_message_artifacts(db, message=message, artifacts=artifacts)
