"""Changeset approval/result projection, replay, and conflict entry builders.

AST boundary: MUST NEVER import `app.ai.*`."""

from __future__ import annotations

import copy
from app.core.utils import as_utc as _as_utc
from app.models.domain import (
    AIApprovalRequest,
    AIMessage,
    AIOperation,
    AIRunChangeset,
    AITaskDraft,
)
from app.services.ai_auto_execution.policy_types import (
    AICacheScope,
    AIOperationResultProjection,
    DraftCommitResult,
    normalize_ai_cache_scopes,
)
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_contracts.occ import extract_positive_int_row_version
from app.services.ai_contracts.status import (
    DRAFT_EXECUTED,
    normalize_draft_status,
    normalize_operation_status,
)
from app.services.ai_operations.changeset_dag import BUNDLE_KIND_GENERIC_REF_DAG
from app.services.ai_operations.changeset_locking import _has_overlapping_revert_targets
from app.services.ai_operations.commit_coordinator import DraftCommitCoordinator
from app.services.ai_operations.messages import upsert_message_approval_part
from app.services.ai_operations.recovery import extract_failed_operation_id, load_operation_current_value
from app.services.ai_operations.result_projection import serialize_ai_operation_result_projection
from app.services.ai_timeline import AITimelineService
from app.services.serializers import (
    serialize_ai_approval_request,
    serialize_ai_operation,
    serialize_ai_run_changeset,
    serialize_ai_task_draft,
)
from datetime import datetime
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session
from typing import Any


def _sync_changeset_approval_part(
    db: Session,
    *,
    approval: AIApprovalRequest,
    user_id: str,
) -> None:
    upsert_message_approval_part(db, approval=approval, created_by=user_id)

def _build_combined_result_projection_and_card(
    *,
    changeset: AIRunChangeset,
    approval: AIApprovalRequest,
    committed_pairs: list[tuple[AITaskDraft, AIOperation, DraftCommitResult]],
    server_now: datetime,
    reverted: bool = False,
    revert_blocked_code: str | None = None,
) -> tuple[AIOperationResultProjection, dict[str, Any]]:
    now = _as_utc(server_now)
    primary_draft, primary_op, _ = committed_pairs[0]
    merged_entities: list[dict[str, Any]] = []
    merged_scopes: list[AICacheScope] = []
    child_operations: list[dict[str, Any]] = []
    revertible_deadlines: list[datetime] = []
    all_revertible = not _has_overlapping_revert_targets([op for _, op, _ in committed_pairs])

    for draft, op, commit_res in committed_pairs:
        for entity in commit_res.projection.entities:
            merged_entities.append(copy.deepcopy(entity))
        for scope in commit_res.projection.cache_scopes:
            if scope not in merged_scopes:
                merged_scopes.append(scope)
        op_revert_avail = (
            "reverted"
            if reverted
            else ("blocked" if revert_blocked_code else commit_res.projection.revert_availability)
        )
        if not reverted and not revert_blocked_code:
            if op_revert_avail != "available" or op.revertible_until is None or op.revert_blocked_code:
                all_revertible = False
            else:
                revertible_deadlines.append(_as_utc(op.revertible_until))
        child_operations.append(
            {
                "draftId": draft.id,
                "operationId": op.id,
                "draftType": draft.draft_type,
                "seq": int(draft.changeset_seq or 0),
                "previewSummary": draft.preview_summary,
                "entityCount": len(commit_res.projection.entities),
                "operationStatus": "reverted" if reverted else normalize_operation_status(op.status),
                "revertAvailability": op_revert_avail,
            }
        )

    if "ai_conversation" not in merged_scopes:
        merged_scopes.append("ai_conversation")
    normalized_scopes = normalize_ai_cache_scopes(merged_scopes)

    if reverted:
        bundle_revert_availability = "reverted"
        bundle_revertible_until = None
        result_status = "reverted"
        operation_status = "reverted"
        explanation = "已撤销组合方案单的全部操作。"
    elif revert_blocked_code:
        bundle_revert_availability = "blocked"
        bundle_revertible_until = None
        result_status = "completed"
        operation_status = "completed"
        explanation = f"已按你的确认执行组合方案（共 {len(committed_pairs)} 组变更）。"
    else:
        bundle_revertible_until = min(revertible_deadlines) if (all_revertible and revertible_deadlines) else None
        if all_revertible and bundle_revertible_until is not None and now <= bundle_revertible_until:
            bundle_revert_availability = "available"
        elif all_revertible and bundle_revertible_until is not None:
            bundle_revert_availability = "expired"
        else:
            bundle_revert_availability = "unsupported"
        result_status = "completed"
        operation_status = "completed"
        explanation = f"已按你的确认执行组合方案（共 {len(committed_pairs)} 组变更）。"

    projection = AIOperationResultProjection(
        draft_id=primary_draft.id,
        operation_id=primary_op.id,
        result_status=result_status,  # type: ignore[arg-type]
        execution_mode="manual_approval",
        operation_status=operation_status,  # type: ignore[arg-type]
        execution_explanation=explanation,
        revert_availability=bundle_revert_availability,  # type: ignore[arg-type]
        revertible_until=bundle_revertible_until,
        revert_blocked_code=revert_blocked_code,
        server_now=now,
        entities=tuple(merged_entities if not reverted else ()),
        cache_scopes=normalized_scopes,
    )
    count = len(merged_entities)
    is_generic_dag = changeset.bundle_kind == BUNDLE_KIND_GENERIC_REF_DAG
    card_data: dict[str, Any] = {
        **serialize_ai_operation_result_projection(projection),
        "actionSummary": explanation,
        "entityCount": count,
        "entityCountLabel": "已撤销" if reverted else f"{count} 项",
        "workspaceLabel": "厨房工作台" if is_generic_dag else "计划与待买",
        "workspaceHint": (
            "已完成跨模块联动写入，可前往对应页面查看最新结果"
            if is_generic_dag
            else "可前往餐食计划与购物清单查看最新结果"
        ),
        "approvalId": approval.id,
        "operationId": primary_op.id,
        "draftId": primary_draft.id,
        "changesetId": changeset.id,
        "childOperations": child_operations,
    }
    card = {
        "id": f"operation-result:{changeset.id}",
        "type": "operation_result",
        "title": changeset.title or "组合方案执行结果",
        "data": card_data,
    }
    return projection, card

def _upsert_combined_result_part(
    db: Session,
    *,
    changeset: AIRunChangeset,
    card: dict[str, Any],
    user_id: str,
) -> dict[str, Any]:
    if not changeset.message_id:
        return {}
    message = db.get(AIMessage, changeset.message_id)
    if message is None:
        return {}
    result_part = {
        "id": f"operation-result-part:{changeset.id}",
        "type": "result_card",
        "card": jsonable_encoder(card),
    }
    AITimelineService(db).upsert_part(
        family_id=message.family_id,
        conversation_id=message.conversation_id,
        message_id=message.id,
        run_id=message.run_id,
        part=result_part,
        created_by=user_id,
        allow_after_terminal=True,
    )
    return result_part

def _replay_committed_changeset(
    db: Session,
    *,
    family_id: str,
    changeset: AIRunChangeset,
    approval: AIApprovalRequest,
    drafts: list[AITaskDraft],
    now: datetime,
) -> dict[str, Any]:
    executed_drafts = [d for d in drafts if normalize_draft_status(d.status) == DRAFT_EXECUTED]
    ops = list(
        db.scalars(
            select(AIOperation)
            .where(
                AIOperation.family_id == family_id,
                AIOperation.approval_request_id == approval.id,
            )
            .order_by(AIOperation.created_at.asc(), AIOperation.id.asc())
        )
    )
    ops_by_draft_id = {op.draft_id: op for op in ops if op.draft_id}
    op_index_by_draft_id = {op.draft_id: idx for idx, op in enumerate(ops) if op.draft_id}

    def _replay_sort_key(d: AITaskDraft) -> tuple[int, int, int, str]:
        meta = d.ai_metadata if isinstance(d.ai_metadata, dict) else {}
        raw_order = meta.get("changesetExecutionOrder")
        if raw_order is None:
            op = ops_by_draft_id.get(d.id)
            snap = op.authorization_snapshot_json if op is not None and isinstance(op.authorization_snapshot_json, dict) else {}
            raw_order = snap.get("changeset_execution_order")
        exec_ord = int(raw_order) if isinstance(raw_order, int) and not isinstance(raw_order, bool) else 999999
        return (
            exec_ord,
            op_index_by_draft_id.get(d.id, 999999),
            d.changeset_seq if d.changeset_seq is not None else 999999,
            d.id,
        )

    executed_drafts = sorted(executed_drafts, key=_replay_sort_key)
    committed_pairs: list[tuple[AITaskDraft, AIOperation, DraftCommitResult]] = []
    public_artifacts: list[dict[str, Any]] = []
    for draft in executed_drafts:
        op = ops_by_draft_id.get(draft.id)
        if op is None:
            continue
        replayed_res = DraftCommitCoordinator._replay_result(
            db,
            operation=op,
            draft=draft,
            persist_message_result=False,
        )
        committed_pairs.append((draft, op, replayed_res))
        public_artifacts.extend(replayed_res.public_artifacts)

    if not committed_pairs:
        raise AIConflictError("组合方案单已处理，不能重复提交")

    projection, card = _build_combined_result_projection_and_card(
        changeset=changeset,
        approval=approval,
        committed_pairs=committed_pairs,
        server_now=now,
        reverted=(changeset.status == "reverted"),
    )
    result_part = {
        "id": f"operation-result-part:{changeset.id}",
        "type": "result_card",
        "card": jsonable_encoder(card),
    }
    return {
        "approval": serialize_ai_approval_request(approval),
        "draft": serialize_ai_task_draft(committed_pairs[0][0]),
        "changeset": serialize_ai_run_changeset(changeset, drafts=drafts),
        "operation": serialize_ai_operation(committed_pairs[0][1]),
        "operations": [serialize_ai_operation(op) for _, op, _ in committed_pairs],
        "business_entity": {
            "changesetId": changeset.id,
            "items": [res.receipt.business_entity for _, _, res in committed_pairs],
        },
        "operation_result": serialize_ai_operation_result_projection(projection),
        "result_part": result_part,
        "artifacts": public_artifacts,
        "cache_scopes": list(projection.cache_scopes),
    }

def _build_runtime_conflict_entry(
    db: Session,
    *,
    family_id: str,
    draft: AITaskDraft,
    payload: dict[str, Any],
    error_code: str | None = None,
    error_message: str | None = None,
) -> dict[str, Any]:
    target_id: str | None = None
    operation_id: str | None = None
    expected_rv: int | None = None
    operations = payload.get("operations")
    failed_op_id = (
        extract_failed_operation_id(error_message)
        if isinstance(error_message, str)
        else None
    )

    matched_action = str(payload.get("action") or "").strip()
    preloaded_current_value: dict[str, Any] | None = None
    has_preloaded_current = False
    if isinstance(operations, list):
        matched_spec: dict[str, Any] | None = None
        if failed_op_id:
            for op_spec in operations:
                if isinstance(op_spec, dict) and str(op_spec.get("operationId") or "") == failed_op_id:
                    matched_spec = op_spec
                    break
        if matched_spec is None:
            fallback_spec: dict[str, Any] | None = None
            fallback_current: dict[str, Any] | None = None
            has_fallback_current = False
            for op_spec in operations:
                if not isinstance(op_spec, dict):
                    continue
                cand_target = str(op_spec.get("targetId") or op_spec.get("target_id") or "").strip()
                if not cand_target:
                    continue
                cand_current = load_operation_current_value(
                    db,
                    family_id=family_id,
                    draft_type=draft.draft_type,
                    target_id=cand_target,
                )
                if fallback_spec is None:
                    fallback_spec = op_spec
                    fallback_current = cand_current
                    has_fallback_current = True
                cand_payload = cand_current.get("payload") if isinstance(cand_current, dict) else None
                cand_raw_rv = (
                    op_spec.get("expectedRowVersion")
                    if "expectedRowVersion" in op_spec
                    else op_spec.get("expected_row_version")
                )
                cand_expected_rv = (
                    cand_raw_rv if isinstance(cand_raw_rv, int) and not isinstance(cand_raw_rv, bool) else None
                )
                cand_curr_rv = extract_positive_int_row_version(cand_current)
                is_missing = cand_current is None or cand_payload is None
                is_archived = isinstance(cand_payload, dict) and cand_payload.get("archived_at") is not None
                is_stale = (
                    cand_expected_rv is not None
                    and cand_curr_rv is not None
                    and cand_curr_rv != cand_expected_rv
                )
                if is_missing or is_archived or is_stale:
                    matched_spec = op_spec
                    preloaded_current_value = cand_current
                    has_preloaded_current = True
                    break
            if matched_spec is None and fallback_spec is not None:
                matched_spec = fallback_spec
                preloaded_current_value = fallback_current
                has_preloaded_current = has_fallback_current
        if matched_spec is not None:
            matched_action = str(matched_spec.get("action") or "").strip()
            raw_op_id = str(matched_spec.get("operationId") or "").strip()
            if raw_op_id:
                operation_id = raw_op_id
            raw_target = str(matched_spec.get("targetId") or matched_spec.get("target_id") or "").strip()
            if raw_target:
                target_id = raw_target
            raw_rv = (
                matched_spec.get("expectedRowVersion")
                if "expectedRowVersion" in matched_spec
                else matched_spec.get("expected_row_version")
            )
            if isinstance(raw_rv, int) and not isinstance(raw_rv, bool):
                expected_rv = raw_rv
    if has_preloaded_current:
        current_value = preloaded_current_value
    else:
        current_value = (
            load_operation_current_value(
                db,
                family_id=family_id,
                draft_type=draft.draft_type,
                target_id=target_id,
            )
            if target_id
            else None
        )
    current_payload = current_value.get("payload") if isinstance(current_value, dict) else None
    is_archived_target = isinstance(current_payload, dict) and current_payload.get("archived_at") is not None
    is_non_syncable_transition = (
        draft.draft_type == "ingredient_profile" and matched_action == "transition_tracking_mode"
    )
    can_sync_in_place = not is_archived_target and not is_non_syncable_transition
    if is_archived_target:
        recovery_hint = "该目标已归档，请先恢复后再编辑，或取消勾选此项后再提交。"
    elif is_non_syncable_transition:
        recovery_hint = "切换数量记录方式需要基于最新库存批次重新生成草稿，请取消勾选此项后重新发起。"
    else:
        recovery_hint = "请取消勾选冲突项，或应用最新状态后再确认提交。"
    entry: dict[str, Any] = {
        "draftId": draft.id,
        "draftType": draft.draft_type,
        "seq": int(draft.changeset_seq or 0),
        "code": str(error_code or "draft_commit_domain_conflict"),
        "message": str(error_message or "目标状态已变化，整包事务已回滚"),
        "recoveryHint": recovery_hint,
    }
    if operation_id:
        entry["operationId"] = operation_id
    if target_id:
        entry["targetId"] = target_id
    if expected_rv is not None:
        entry["expectedRowVersion"] = expected_rv
    if current_value is not None and can_sync_in_place:
        encoded_current = jsonable_encoder(current_value)
        entry["currentValue"] = encoded_current
        curr_rv = extract_positive_int_row_version(encoded_current)
        if curr_rv is not None:
            entry["currentRowVersion"] = curr_rv
    return entry
