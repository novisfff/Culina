"""Atomic Changeset approval decision execution.

AST boundary: MUST NEVER import `app.ai.*`."""

from __future__ import annotations

import copy
import hashlib
from app.core.enums import MembershipStatus
from app.core.utils import utcnow
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIOperation,
    AIRunChangeset,
    AITaskDraft,
    FoodPlanItem,
    Membership,
)
from app.services.ai_auto_execution.policy_types import DraftCommitRequest, DraftCommitResult
from app.services.ai_contracts.access import require_ai_conversation_access
from app.services.ai_contracts.attachments import validate_submitted_attachment_subset
from app.services.ai_contracts.draft_contracts import CHANGESET_BUNDLE_V1
from app.services.ai_contracts.errors import AIConflictError, ChangesetCommitConflictError
from app.services.ai_contracts.occ import is_database_lock_conflict
from app.services.ai_contracts.status import (
    DRAFT_CANCELLED,
    DRAFT_REJECTED,
    is_operation_completed,
)
from app.services.ai_operations.approval_requests import record_user_approval_once as _record_user_approval_once
from app.services.ai_operations.changeset_dag import (
    BUNDLE_KIND_GENERIC_REF_DAG,
    extract_resolved_ref_entry,
    has_payload_refs,
    is_create_producer_draft,
    is_ref_token,
    substitute_payload_refs,
    validate_and_sort_changeset_dag,
)
from app.services.ai_operations.changeset_dry_run import (
    _meal_log_uses_upstream_food_intake,
    collect_upstream_food_intakes,
)
from app.services.ai_operations.changeset_locking import (
    _canonical_hash,
    _extract_all_draft_media_ids,
    _prelock_changeset_domain_rows_m1_order,
)
from app.services.ai_operations.changeset_projection import (
    _build_combined_result_projection_and_card,
    _build_runtime_conflict_entry,
    _replay_committed_changeset,
    _sync_changeset_approval_part,
    _upsert_combined_result_part,
)
from app.services.ai_operations.commit_coordinator import DraftCommitCoordinator, derive_draft_payload_hash
from app.services.ai_operations.draft_specs.common import (
    is_pure_create_operation_list,
    validate_pure_create_operations,
    validate_shopping_list_set_done_no_flip,
)
from app.services.ai_operations.draft_specs.profiles import validate_ingredient_profile_operation_attachments, validate_ingredient_transition_boundaries
from app.services.ai_operations.registry import draft_operation_registry
from app.services.ai_operations.result_projection import serialize_ai_operation_result_projection
from app.services.ai_operations.run_cancellation import (
    cancellation_wins,
    finalize_run_cancellation,
    lock_run_for_transition,
)
from app.services.ai_operations.staging_changeset import StagingChangesetService, run_draft_dry_run
from app.services.serializers import (
    serialize_ai_approval_request,
    serialize_ai_operation,
    serialize_ai_run_changeset,
    serialize_ai_task_draft,
)
from collections import Counter
from collections.abc import Callable
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from typing import Any


ResolveUserId = Callable[[str], str | None]

class _AtomicChangesetRollback(Exception):
    """Internal control-flow signal to cleanly roll back the outer changeset savepoint."""

    def __init__(
        self,
        *,
        draft: AITaskDraft,
        payload: dict[str, Any],
        error_code: str | None,
        error_message: str | None,
        message: str,
    ) -> None:
        super().__init__(message)
        self.draft = draft
        self.payload = payload
        self.error_code = error_code
        self.error_message = error_message
        self.message = message

def _validate_changeset_item_approval_value(
    draft_type: str,
    original: Any,
    submitted: Any,
) -> None:
    """Validate an edited changeset child payload while permitting OCC baseline sync.

    In a composite Changeset, users may click「应用最新状态」after a 409 `stale_row_version`
    conflict to update `expectedRowVersion` / `before` on an operation before resubmitting.
    We keep `draftType`, `schemaVersion`, and the multiset of `(operationId, action, targetId)`
    strictly immutable (and forbid dropping a previously-set `expectedRowVersion`), while
    delegating the exact row-version check to Step 6's locked second Dry-Run + domain OCC.
    """
    if isinstance(original, dict) and isinstance(original.get("operations"), list):
        if not isinstance(submitted, dict) or not isinstance(submitted.get("operations"), list):
            raise ValueError("确认阶段不能修改草稿结构类型")
        for key in ("draftType", "schemaVersion"):
            if original.get(key) is not None and str(original.get(key) or "") != str(submitted.get(key) or ""):
                raise ValueError("确认阶段不能修改草稿结构类型")

        def op_identity(operation: Any) -> tuple[str, str, str]:
            if not isinstance(operation, dict):
                return ("", "", "")
            if "target_id" in operation or "operation_id" in operation:
                raise ValueError("确认阶段不能修改操作标识、类型或目标")
            return (
                str(operation.get("operationId") or ""),
                str(operation.get("action") or ""),
                str(operation.get("targetId") or ""),
            )

        orig_ops = original["operations"]
        sub_ops = submitted["operations"]
        if draft_type in {"shopping_list", "meal_plan"} and is_pure_create_operation_list(orig_ops):
            validate_pure_create_operations(sub_ops)
            return

        allowed = Counter(op_identity(op) for op in orig_ops)
        requested = Counter(op_identity(op) for op in sub_ops)
        if any(not op_id or not action for op_id, action, _ in requested):
            raise ValueError("操作草稿项格式不正确")
        if any(count > allowed.get(key, 0) for key, count in requested.items()):
            raise ValueError("确认阶段不能修改操作标识、类型或目标")

        orig_requires_rv: set[tuple[str, str, str]] = set()
        for op in orig_ops:
            if not isinstance(op, dict):
                continue
            if op.get("expectedRowVersion") is not None or op.get("expected_row_version") is not None:
                orig_requires_rv.add(op_identity(op))
        for op in sub_ops:
            if not isinstance(op, dict):
                continue
            key = op_identity(op)
            if key in orig_requires_rv:
                raw_rv = op.get("expectedRowVersion") if "expectedRowVersion" in op else op.get("expected_row_version")
                if raw_rv is None or isinstance(raw_rv, bool) or not isinstance(raw_rv, int) or raw_rv < 1:
                    raise ValueError("确认阶段不能移除或非法篡改版本基线")
        if draft_type == "shopping_list":
            validate_shopping_list_set_done_no_flip(original, submitted)
        if draft_type == "ingredient_profile":
            validate_ingredient_transition_boundaries(original, submitted)
            validate_ingredient_profile_operation_attachments(original, submitted)
        elif draft_type in {"food_profile", "recipe"}:
            validate_submitted_attachment_subset(
                original_media_ids=_extract_all_draft_media_ids(original),
                submitted_media_ids=_extract_all_draft_media_ids(submitted),
            )
        return

    draft_operation_registry.validate_approval_value(draft_type, original, submitted)

def _normalize_submitted_bundle(
    *,
    approval: AIApprovalRequest,
    changeset: AIRunChangeset,
    drafts: list[AITaskDraft],
    values: dict[str, Any],
) -> tuple[list[tuple[AITaskDraft, dict[str, Any]]], list[AITaskDraft], dict[str, Any]]:
    unknown_top = set(values) - {"changeset"}
    if unknown_top:
        raise ValueError(f"组合确认表单包含未知字段：{', '.join(sorted(unknown_top))}")

    raw_bundle = values.get("changeset")
    if raw_bundle is None:
        raw_bundle = (approval.initial_values or {}).get("changeset")
    if not isinstance(raw_bundle, dict):
        raise ValueError("组合方案单提交内容格式无效。")

    raw_schema = raw_bundle.get("schemaVersion")
    if raw_schema is not None and str(raw_schema).strip() != CHANGESET_BUNDLE_V1:
        raise ValueError("组合方案单协议版本不匹配。")
    raw_cs_id = raw_bundle.get("changesetId")
    if raw_cs_id is not None and str(raw_cs_id).strip() != changeset.id:
        raise ValueError("组合方案单标识与当前审批单不一致。")
    raw_cs_ver = raw_bundle.get("changesetVersion")
    if raw_cs_ver is not None:
        if isinstance(raw_cs_ver, bool) or not isinstance(raw_cs_ver, int) or raw_cs_ver != int(changeset.version):
            raise AIConflictError("组合方案单已更新，请刷新后重新确认")

    raw_items = raw_bundle.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("组合方案单至少需要包含一项待确认草稿。")

    drafts_by_id = {draft.id: draft for draft in drafts}
    seen_ids: set[str] = set()
    selected_entries: list[tuple[AITaskDraft, dict[str, Any]]] = []
    deselected_drafts: list[AITaskDraft] = []
    normalized_items_record: list[dict[str, Any]] = []

    for entry in raw_items:
        if not isinstance(entry, dict):
            raise ValueError("组合方案单项格式无效。")
        draft_id = str(entry.get("draftId") or "").strip()
        if not draft_id or draft_id not in drafts_by_id:
            raise ValueError(f"组合方案单包含未知或不属于本单的草稿项：{draft_id or '<empty>'}")
        if draft_id in seen_ids:
            raise ValueError(f"组合方案单包含重复草稿项：{draft_id}")
        seen_ids.add(draft_id)
        draft = drafts_by_id[draft_id]

        raw_draft_version = entry.get("draftVersion")
        if raw_draft_version is not None:
            if isinstance(raw_draft_version, bool) or not isinstance(raw_draft_version, int) or raw_draft_version != int(draft.version):
                raise AIConflictError("部分子草稿版本已更新，请刷新后重新确认。")

        raw_selected = entry.get("selected", True)
        if not isinstance(raw_selected, bool):
            raise ValueError(f"子草稿 {draft_id} 的勾选状态必须是布尔值。")
        selected = raw_selected
        payload = entry.get("payload")
        if payload is None:
            payload = copy.deepcopy(draft.payload)
        if not isinstance(payload, dict):
            raise ValueError(f"子草稿 {draft_id} 载荷必须是对象。")

        if selected:
            selected_entries.append((draft, payload))
        else:
            deselected_drafts.append(draft)
        normalized_items_record.append(
            {
                "draftId": draft.id,
                "draftVersion": int(draft.version),
                "seq": int(draft.changeset_seq or 0),
                "draftType": draft.draft_type,
                "tempRefKey": draft.temp_ref_key,
                "dependsOnRefs": list(draft.depends_on_refs or []),
                "selected": selected,
                "payload": payload,
            }
        )

    # Any active staged draft omitted by the client defaults to deselected.
    for draft in drafts:
        if draft.id not in seen_ids:
            deselected_drafts.append(draft)

    selected_entries.sort(key=lambda pair: (pair[0].changeset_seq or 999999, pair[0].id))
    normalized_bundle = {
        "changeset": {
            "schemaVersion": CHANGESET_BUNDLE_V1,
            "changesetId": changeset.id,
            "changesetVersion": int(changeset.version),
            "bundleKind": changeset.bundle_kind,
            "items": normalized_items_record,
        }
    }
    return selected_entries, deselected_drafts, normalized_bundle

def apply_changeset_approval_decision(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    conversation_id: str,
    approval_id: str,
    decision: str,
    changeset_version: int | None,
    values: dict[str, Any],
    resolve_user_id: ResolveUserId,
    comment: str | None = None,
) -> dict[str, Any]:
    """Commit or reject a composite `AIRunChangeset` approval atomically."""
    # Step 1: Non-locking discovery of approval / run / changeset identifiers.
    approval_ref = db.scalar(
        select(AIApprovalRequest).where(
            AIApprovalRequest.id == approval_id,
            AIApprovalRequest.family_id == family_id,
            AIApprovalRequest.conversation_id == conversation_id,
        )
    )
    if approval_ref is None or not approval_ref.changeset_id:
        raise LookupError("组合确认请求不存在")

    # Step 2: Strict §3.6 global lock order:
    # AIAgentRun -> AIConversation -> AIRunChangeset -> AIApprovalRequest -> AITaskDraft (id ASC) -> Membership
    run: AIAgentRun | None = (
        lock_run_for_transition(db, family_id=family_id, run_id=approval_ref.run_id)
        if approval_ref.run_id
        else None
    )
    try:
        require_ai_conversation_access(
            db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            capability="contribute",
            for_update=True,
        )
        changeset = db.scalar(
            select(AIRunChangeset)
            .where(
                AIRunChangeset.id == approval_ref.changeset_id,
                AIRunChangeset.family_id == family_id,
                AIRunChangeset.conversation_id == conversation_id,
            )
            .with_for_update(nowait=True)
            .execution_options(populate_existing=True)
        )
        if changeset is None:
            raise LookupError("组合方案单不存在")
        approval = db.scalar(
            select(AIApprovalRequest)
            .where(
                AIApprovalRequest.id == approval_id,
                AIApprovalRequest.family_id == family_id,
                AIApprovalRequest.conversation_id == conversation_id,
            )
            .with_for_update(nowait=True)
            .execution_options(populate_existing=True)
        )
        if approval is None:
            raise LookupError("组合确认请求不存在")
        if (run is None and approval.run_id is not None) or (
            run is not None and approval.run_id != run.id
        ):
            raise AIConflictError("确认请求关联的运行状态已变化，请刷新后重试")
        drafts = StagingChangesetService.load_changeset_drafts(
            db,
            family_id=family_id,
            changeset_id=changeset.id,
            include_cancelled=False,
            for_update=True,
        )
        membership = db.scalar(
            select(Membership)
            .where(
                Membership.family_id == family_id,
                Membership.user_id == user_id,
                Membership.status == MembershipStatus.ACTIVE,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if membership is None:
            raise PermissionError("当前家庭成员状态不可提交确认")
    except OperationalError as exc:
        if is_database_lock_conflict(exc):
            raise AIConflictError("组合方案单正在处理，请稍后刷新或重试") from exc
        raise

    if run is not None and cancellation_wins(db, run=run, lock_request=False):
        finalize_run_cancellation(db, run=run)
        raise AIConflictError("运行任务已取消，不能继续提交确认")

    expected_version = (
        int(changeset_version)
        if changeset_version is not None
        else int(approval.changeset_version or changeset.version)
    )
    now = utcnow()

    # Step 3: Duplicate-click idempotency on `(approval_id, changeset_id, changeset_version)`.
    if (
        decision == "approved"
        and approval.status == "approved"
        and changeset.status == "committed"
        and expected_version == int(approval.changeset_version or 0)
    ):
        submitted_bundle_val = values.get("changeset")
        recorded_submitted = approval.submitted_values if isinstance(approval.submitted_values, dict) else {}
        recorded_bundle_val = recorded_submitted.get("changeset")
        recorded_raw_hash = str(recorded_submitted.get("rawSubmittedHash") or "")
        submitted_hash = _canonical_hash(submitted_bundle_val) if submitted_bundle_val is not None else ""
        if (
            submitted_bundle_val is None
            or (recorded_raw_hash and submitted_hash == recorded_raw_hash)
            or submitted_hash == _canonical_hash(recorded_bundle_val)
        ):
            all_drafts = StagingChangesetService.load_changeset_drafts(
                db,
                family_id=family_id,
                changeset_id=changeset.id,
                include_cancelled=True,
                for_update=False,
            )
            return _replay_committed_changeset(
                db,
                family_id=family_id,
                changeset=changeset,
                approval=approval,
                drafts=all_drafts,
                now=now,
            )
        raise AIConflictError("组合方案单已确认执行，不能以不同内容重复提交")

    if approval.status != "pending" or changeset.status != "pending_approval":
        raise AIConflictError("组合确认请求已处理，不能重复提交")
    if expected_version != int(changeset.version) or int(approval.changeset_version or 0) != int(changeset.version):
        raise AIConflictError("组合方案单已更新，请刷新后重新确认")
    if decision == "rejected" and approval.request_payload.get("requireRejectComment") and not (comment or "").strip():
        raise ValueError("请填写拒绝原因")

    # Step 4: Rejection path.
    if decision == "rejected":
        approval.status = "rejected"
        approval.decision = "rejected"
        approval.comment = (comment or "").strip() or None
        approval.submitted_values = {}
        approval.resolved_at = now
        approval.updated_by = user_id
        changeset.status = "rejected"
        changeset.updated_by = user_id
        for draft in drafts:
            draft.status = DRAFT_REJECTED
            draft.updated_by = user_id
            _record_user_approval_once(
                db,
                family_id=family_id,
                approval=approval,
                draft=draft,
                user_id=user_id,
                approved_at=now,
                decision="rejected",
                submitted_values={},
                operation_summary={},
            )
        db.flush()
        _sync_changeset_approval_part(db, approval=approval, user_id=user_id)
        return {
            "approval": serialize_ai_approval_request(approval),
            "draft": serialize_ai_task_draft(drafts[0]) if drafts else None,
            "changeset": serialize_ai_run_changeset(changeset, drafts=drafts),
            "operation": None,
            "operations": [],
            "business_entity": None,
        }

    # Step 5: Parse user selections & edited payloads.
    selected_entries, deselected_drafts, normalized_bundle = _normalize_submitted_bundle(
        approval=approval,
        changeset=changeset,
        drafts=drafts,
        values=values,
    )
    if not selected_entries:
        raise ValueError("请至少勾选一项要执行的方案内容。")

    # Step 5.2: Validate Generic `$ref` DAG edges & compute deterministic Kahn topological order.
    selected_payloads_by_id = {draft.id: edited_payload for draft, edited_payload in selected_entries}
    dag_result = validate_and_sort_changeset_dag(
        drafts,
        selected_draft_ids=set(selected_payloads_by_id.keys()),
        payload_overrides=selected_payloads_by_id,
        strict_missing_refs=True,
    )
    if not dag_result.ok:
        raise ChangesetCommitConflictError(
            "组合方案单存在未满足的前置依赖或循环依赖，未写入任何数据。",
            changeset_id=changeset.id,
            changeset_version=int(changeset.version),
            conflicts=dag_result.conflicts,
        )
    selected_entries = [(draft, selected_payloads_by_id[draft.id]) for draft in dag_result.ordered_drafts]
    has_dag_features = (
        changeset.bundle_kind == BUNDLE_KIND_GENERIC_REF_DAG
        or any(
            bool(d.temp_ref_key)
            or bool(d.depends_on_refs)
            or has_payload_refs(p)
            for d, p in selected_entries
        )
    )
    deferred_producers = {
        d.temp_ref_key: d.draft_type
        for d, p in selected_entries
        if d.temp_ref_key and is_create_producer_draft(d.draft_type, p)
    }
    deferred_producer_payloads = {
        d.temp_ref_key: p
        for d, p in selected_entries
        if d.temp_ref_key and isinstance(p, dict) and is_create_producer_draft(d.draft_type, p)
    }

    # Step 5.5: Pre-lock ALL referenced concrete domain rows in strict M1 global order
    # (Ingredient -> Food -> ShoppingListItem -> FoodPlanItem, id ASC) BEFORE Step 6's
    # locked second Dry-Run so concurrent writes cannot sneak in between Dry-Run and
    # commit, and cross-table AB-BA deadlocks are prevented.
    try:
        _prelock_changeset_domain_rows_m1_order(
            db,
            family_id=family_id,
            selected_entries=selected_entries,
        )
    except OperationalError as exc:
        if is_database_lock_conflict(exc):
            raise AIConflictError("组合方案单涉及的业务数据正在被其他操作更新，请稍后刷新或重试") from exc
        raise

    # Step 6: Locked Second Dry-Run across ALL selected drafts BEFORE mutating state.
    resolved_user_id = resolve_user_id(conversation_id) or user_id
    validated_entries: list[tuple[AITaskDraft, dict[str, Any]]] = []
    pre_conflicts: list[dict[str, Any]] = []
    upstream_food_intakes = collect_upstream_food_intakes(
        [(d.draft_type, p) for d, p in selected_entries if isinstance(p, dict)]
    )

    for draft, edited_payload in selected_entries:
        if not draft_operation_registry.supports(draft.draft_type):
            pre_conflicts.append(
                {
                    "draftId": draft.id,
                    "draftType": draft.draft_type,
                    "seq": int(draft.changeset_seq or 0),
                    "code": "unsupported_draft_type",
                    "message": f"暂不支持的草稿类型：{draft.draft_type}",
                    "recoveryHint": "请取消勾选此项后再提交。",
                }
            )
            continue
        try:
            _validate_changeset_item_approval_value(draft.draft_type, draft.payload, edited_payload)
        except (ValueError, AIConflictError) as exc:
            pre_conflicts.append(
                {
                    "draftId": draft.id,
                    "draftType": draft.draft_type,
                    "seq": int(draft.changeset_seq or 0),
                    "code": str(getattr(exc, "code", "") or "approval_value_invalid"),
                    "message": str(exc) or "编辑内容校验未通过",
                    "recoveryHint": "请修正此项内容或取消勾选后再提交。",
                }
            )
            continue

        dry_run = run_draft_dry_run(
            db,
            family_id=family_id,
            user_id=resolved_user_id,
            conversation_id=conversation_id,
            draft_type=draft.draft_type,
            payload=edited_payload,
            phase="approval",
            locked=True,
            allow_deferred_refs=has_dag_features,
            deferred_producers=deferred_producers,
            deferred_producer_payloads=deferred_producer_payloads,
            upstream_food_intakes=upstream_food_intakes,
        )
        errors = [d for d in dry_run.diagnostics if d.get("severity") == "error"]
        if errors:
            for err in errors:
                pre_conflicts.append(
                    {
                        "draftId": draft.id,
                        "draftType": draft.draft_type,
                        "seq": int(draft.changeset_seq or 0),
                        "code": str(err.get("code") or "dry_run_error"),
                        "message": str(err.get("message") or "该条目状态已变化"),
                        **({"targetId": err["targetId"]} if err.get("targetId") else {}),
                        **({"operationId": err["operationId"]} if err.get("operationId") else {}),
                        **(
                            {"expectedRowVersion": err["expectedRowVersion"]}
                            if "expectedRowVersion" in err
                            else {}
                        ),
                        **(
                            {"currentRowVersion": err["currentRowVersion"]}
                            if "currentRowVersion" in err
                            else {}
                        ),
                        **({"currentValue": err["currentValue"]} if "currentValue" in err else {}),
                        "recoveryHint": str(
                            err.get("recoveryHint") or "请取消勾选冲突项或应用最新状态后再提交。"
                        ),
                    }
                )
            continue
        validated_entries.append((draft, dry_run.normalized_payload))

    if pre_conflicts:
        # Approval & changeset remain `pending` / `pending_approval` and untouched!
        raise ChangesetCommitConflictError(
            "部分条目状态已变化或校验未通过，未写入任何数据。",
            changeset_id=changeset.id,
            changeset_version=int(changeset.version),
            conflicts=pre_conflicts,
        )

    # Step 7: Single Outer Savepoint Atomic Execution across ALL selected drafts in Kahn topological order.
    committed_pairs: list[tuple[AITaskDraft, AIOperation, DraftCommitResult]] = []
    public_artifacts: list[dict[str, Any]] = []
    resolved_refs: dict[str, dict[str, Any]] = {}
    commit_key_digest = hashlib.sha256(
        f"{approval.id}\0{changeset.id}\0{int(changeset.version)}".encode("utf-8")
    ).hexdigest()[:40]
    commit_idempotency_key = f"cs-commit:{commit_key_digest}"

    # Update normalized_bundle with normalized payloads so idempotent replay matches.
    raw_submitted_bundle = values.get("changeset") if values.get("changeset") is not None else (approval.initial_values or {}).get("changeset")
    normalized_bundle["rawSubmittedHash"] = _canonical_hash(raw_submitted_bundle)
    norm_payload_by_id = {d.id: p for d, p in validated_entries}
    for item_rec in normalized_bundle["changeset"]["items"]:
        if item_rec["draftId"] in norm_payload_by_id:
            item_rec["payload"] = norm_payload_by_id[item_rec["draftId"]]

    try:
        with db.begin_nested():
            approval.status = "approved"
            approval.decision = "approved"
            approval.comment = (comment or "").strip() or None
            approval.submitted_values = jsonable_encoder(normalized_bundle)
            approval.resolved_at = now
            approval.updated_by = user_id

            for skipped in deselected_drafts:
                skipped.selected_for_commit = False
                skipped.status = DRAFT_CANCELLED
                skipped.updated_by = user_id

            for draft, normalized_payload in validated_entries:
                draft.selected_for_commit = True
                draft.payload = jsonable_encoder(normalized_payload)
                draft.payload_hash = derive_draft_payload_hash(normalized_payload)
                draft.dry_run_status = "valid"
                draft.dry_run_diagnostics = []
                draft.validation_errors = []
                draft.updated_by = user_id
            db.flush()

            for exec_index, (draft, normalized_payload) in enumerate(validated_entries):
                effective_payload = normalized_payload
                needs_post_upstream_norm = (
                    draft.draft_type == "meal_log"
                    and _meal_log_uses_upstream_food_intake(effective_payload, upstream_food_intakes)
                )
                if has_payload_refs(effective_payload) or needs_post_upstream_norm:
                    had_ref_plan_item_id = (
                        draft.draft_type == "meal_log"
                        and isinstance(effective_payload.get("payload"), dict)
                        and is_ref_token(effective_payload["payload"].get("planItemId"))
                    )
                    if has_payload_refs(effective_payload):
                        try:
                            substituted = substitute_payload_refs(
                                draft.draft_type,
                                effective_payload,
                                resolved_refs,
                            )
                        except ValueError as exc:
                            raise _AtomicChangesetRollback(
                                draft=draft,
                                payload=effective_payload,
                                error_code="ref_resolution_failed",
                                error_message=str(exc),
                                message="组合方案单引用解析失败，已整包回滚且未写入任何数据。",
                            ) from None
                    else:
                        substituted = copy.deepcopy(effective_payload)
                    if had_ref_plan_item_id and isinstance(substituted.get("payload"), dict):
                        resolved_plan_id = str(substituted["payload"].get("planItemId") or "").strip()
                        plan_row = (
                            db.scalar(
                                select(FoodPlanItem).where(
                                    FoodPlanItem.family_id == family_id,
                                    FoodPlanItem.id == resolved_plan_id,
                                )
                            )
                            if resolved_plan_id
                            else None
                        )
                        substituted["payload"]["expectedPlanItemRowVersion"] = (
                            int(plan_row.row_version) if plan_row is not None else 1
                        )
                        substituted["payload"]["syncToPlan"] = False
                    post_sub_dry_run = run_draft_dry_run(
                        db,
                        family_id=family_id,
                        user_id=resolved_user_id,
                        conversation_id=conversation_id,
                        draft_type=draft.draft_type,
                        payload=substituted,
                        phase="approval",
                        locked=True,
                        allow_deferred_refs=False,
                    )
                    if post_sub_dry_run.status == "error":
                        first_err = next(
                            (d for d in post_sub_dry_run.diagnostics if d.get("severity") == "error"),
                            {},
                        )
                        raise _AtomicChangesetRollback(
                            draft=draft,
                            payload=substituted,
                            error_code=str(first_err.get("code") or "dry_run_error"),
                            error_message=str(first_err.get("message") or "引用解析后的草稿校验失败"),
                            message="组合方案单联动校验失败，已整包回滚且未写入任何数据。",
                        )
                    effective_payload = post_sub_dry_run.normalized_payload
                    draft.payload = jsonable_encoder(effective_payload)
                    draft.payload_hash = derive_draft_payload_hash(effective_payload)
                    db.flush()

                draft_meta = dict(draft.ai_metadata or {})
                draft_meta["changesetExecutionOrder"] = exec_index
                draft.ai_metadata = draft_meta

                request = DraftCommitRequest(
                    family_id=family_id,
                    actor_user_id=user_id,
                    conversation_id=conversation_id,
                    run_id=run.id if run is not None else None,
                    draft_id=draft.id,
                    draft_version=int(draft.version),
                    committed_payload=effective_payload,
                    execution_mode="manual_approval",
                    authorization_source="approval_request",
                    authorization_snapshot={
                        "approval_request_id": approval.id,
                        "changeset_id": changeset.id,
                        "changeset_version": int(changeset.version),
                        "changeset_execution_order": exec_index,
                        "draft_id": draft.id,
                        "draft_version": int(draft.version),
                    },
                    approval_request_id=approval.id,
                    policy_key=None,
                    policy_version=None,
                    policy_reason_codes=(),
                    committed_at=now,
                )
                try:
                    commit_res = DraftCommitCoordinator.commit_locked(
                        db,
                        request=request,
                        locked_run=run,
                        locked_draft=draft,
                        persist_message_result=False,
                    )
                except (ValueError, AIConflictError) as exc:
                    raise _AtomicChangesetRollback(
                        draft=draft,
                        payload=effective_payload,
                        error_code=str(getattr(exc, "code", "") or "draft_commit_domain_conflict"),
                        error_message=str(exc) or "组合方案执行失败",
                        message="组合方案执行时检测到冲突或校验失败，已整包回滚且未写入任何数据。",
                    ) from None
                operation = db.get(AIOperation, commit_res.operation_id)
                if operation is None or not is_operation_completed(operation.status):
                    raise _AtomicChangesetRollback(
                        draft=draft,
                        payload=effective_payload,
                        error_code=operation.error_code if operation is not None else None,
                        error_message=operation.error_message if operation is not None else None,
                        message="组合方案执行时检测到状态冲突，已整包回滚且未写入任何数据。",
                    )
                if draft.temp_ref_key:
                    try:
                        ref_entry = extract_resolved_ref_entry(
                            db,
                            family_id=family_id,
                            draft=draft,
                            operation=operation,
                            entity_ids=commit_res.receipt.entity_ids,
                        )
                    except ValueError as exc:
                        raise _AtomicChangesetRollback(
                            draft=draft,
                            payload=effective_payload,
                            error_code="ref_resolution_failed",
                            error_message=str(exc),
                            message="组合方案单前置实体产出解析失败，已整包回滚且未写入任何数据。",
                        ) from None
                    if ref_entry is not None:
                        resolved_refs[draft.temp_ref_key] = ref_entry
                committed_pairs.append((draft, operation, commit_res))
                public_artifacts.extend(commit_res.public_artifacts)

            changeset.status = "committed"
            changeset.idempotency_key = commit_idempotency_key
            changeset.updated_by = user_id

            for draft, operation, _ in committed_pairs:
                _record_user_approval_once(
                    db,
                    family_id=family_id,
                    approval=approval,
                    draft=draft,
                    user_id=user_id,
                    approved_at=now,
                    decision="approved",
                    submitted_values=normalized_bundle,
                    operation_summary={
                        "changesetId": changeset.id,
                        "operationId": operation.id,
                        "entityIds": list(operation.business_entity_ids or []),
                    },
                )
            db.flush()
    except _AtomicChangesetRollback as rollback_signal:
        # Savepoint rolled back cleanly; refresh ORM rows FIRST so currentValue reads
        # true post-rollback DB state (never uncommitted mutations from earlier child drafts!).
        db.expire(approval)
        db.expire(changeset)
        for d in drafts:
            db.expire(d)
        conflict_entry = _build_runtime_conflict_entry(
            db,
            family_id=family_id,
            draft=rollback_signal.draft,
            payload=rollback_signal.payload,
            error_code=rollback_signal.error_code,
            error_message=rollback_signal.error_message,
        )
        raise ChangesetCommitConflictError(
            rollback_signal.message,
            changeset_id=changeset.id,
            changeset_version=int(changeset.version),
            conflicts=[conflict_entry],
        ) from None
    except OperationalError as exc:
        if is_database_lock_conflict(exc):
            # MySQL 1213 (deadlock) aborts the entire outer transaction; roll back
            # cleanly so the session is usable and approval/changeset stay pending.
            try:
                db.rollback()
            except Exception:
                pass
            raise AIConflictError("当前存在并发修改冲突，未写入任何数据，请稍后重试。") from exc
        raise

    # Step 8: Sync timeline approval part & publish ONE combined operation_result card.
    _sync_changeset_approval_part(db, approval=approval, user_id=user_id)
    projection, card = _build_combined_result_projection_and_card(
        changeset=changeset,
        approval=approval,
        committed_pairs=committed_pairs,
        server_now=now,
        reverted=False,
    )
    result_part = _upsert_combined_result_part(
        db,
        changeset=changeset,
        card=card,
        user_id=user_id,
    )

    decision_result: dict[str, Any] = {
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
        "result_part": result_part or None,
        "artifacts": public_artifacts,
        "cache_scopes": list(projection.cache_scopes),
    }
    if run is not None and cancellation_wins(db, run=run):
        finalize_run_cancellation(db, run=run)
        decision_result["suppress_continuation"] = True
    return decision_result
