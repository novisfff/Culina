"""Atomic reverse-order 1-hour Changeset bundle revert.

AST boundary: MUST NEVER import `app.ai.*`."""

from __future__ import annotations

from app.core.enums import MembershipStatus, UserRole
from app.core.utils import as_utc as _as_utc
from app.models.domain import (
    AIApprovalRequest,
    AIOperation,
    AIRunChangeset,
    AITaskDraft,
    FoodPlanItem,
    Membership,
)
from app.repos.ai_operations import find_ai_operation_by_revert_request_id, find_ai_operation_by_revert_request_id_for_update
from app.services.ai_auto_execution.policy_types import (
    AICacheScope,
    DraftCommitResult,
    normalize_ai_cache_scopes,
)
from app.services.ai_contracts.access import require_ai_conversation_access
from app.services.ai_contracts.occ import is_database_lock_conflict
from app.services.ai_contracts.status import is_operation_completed
from app.services.ai_operations.changeset_locking import (
    _find_chained_plan_completions,
    _has_overlapping_revert_targets,
    _operation_revert_request_id,
    _prelock_revert_domain_rows_m1_order,
)
from app.services.ai_operations.changeset_projection import _build_combined_result_projection_and_card, _upsert_combined_result_part
from app.services.ai_operations.commit_coordinator import DraftCommitCoordinator
from app.services.ai_operations.run_cancellation import lock_run_for_transition
from app.services.ai_operations.staging_changeset import StagingChangesetService
from app.services.ai_revert.coordinator import AIRevertCoordinator, PERMANENT_REVERT_CODES
from app.services.ai_revert.errors import AIRevertError, AIRevertTargetChanged, ai_revert_error
from app.services.ai_revert.types import AIRevertResponse
from datetime import datetime
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from typing import Any


def revert_changeset(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    actor_role: UserRole,
    changeset_id: str,
    client_request_id: str,
    now: datetime,
) -> dict[str, Any]:
    """Atomically revert all committed child operations of a Changeset in reverse order within 1h."""
    # Step 1: Non-locking discovery.
    discovered = db.scalar(
        select(AIRunChangeset).where(
            AIRunChangeset.id == changeset_id,
            AIRunChangeset.family_id == family_id,
        )
    )
    if discovered is None:
        raise ai_revert_error("operation_not_revertible", status_code=404, message="未找到该组合方案单")

    # Step 2: Strict §3.6 global lock order:
    # AIAgentRun -> AIConversation -> AIRunChangeset -> AITaskDraft (id ASC) -> AIOperation (id ASC) -> Membership -> Domain
    try:
        if discovered.run_id:
            lock_run_for_transition(db, family_id=family_id, run_id=discovered.run_id)
        try:
            require_ai_conversation_access(
                db,
                family_id=family_id,
                user_id=actor_user_id,
                conversation_id=discovered.conversation_id,
                capability="view",
                for_update=True,
            )
        except LookupError:
            raise ai_revert_error("operation_not_revertible", status_code=404, message="未找到该组合方案单") from None

        changeset = db.scalar(
            select(AIRunChangeset)
            .where(
                AIRunChangeset.id == changeset_id,
                AIRunChangeset.family_id == family_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if changeset is None:
            raise ai_revert_error("operation_not_revertible", status_code=404, message="未找到该组合方案单")

        drafts = StagingChangesetService.load_changeset_drafts(
            db,
            family_id=family_id,
            changeset_id=changeset.id,
            include_cancelled=True,
            for_update=True,
        )
        draft_ids = sorted(d.id for d in drafts)
        operations = (
            list(
                db.scalars(
                    select(AIOperation)
                    .where(
                        AIOperation.family_id == family_id,
                        AIOperation.draft_id.in_(draft_ids),
                    )
                    .order_by(AIOperation.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            if draft_ids
            else []
        )
        membership = db.scalar(
            select(Membership)
            .where(
                Membership.family_id == family_id,
                Membership.user_id == actor_user_id,
                Membership.status == MembershipStatus.ACTIVE,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    except OperationalError as exc:
        if is_database_lock_conflict(exc):
            raise AIRevertError(
                "revert_lock_conflict",
                "组合方案单正在处理中，请稍后重试",
                status_code=409,
                permanent_block=False,
            ) from exc
        raise
    if membership is None:
        raise ai_revert_error("revert_forbidden")

    if not operations:
        raise ai_revert_error("operation_not_revertible", status_code=409, message="该组合方案单没有可撤销的操作")

    # Verify actor authorization across all child operations.
    for op in operations:
        if op.actor_user_id != actor_user_id and membership.role != UserRole.OWNER:
            raise ai_revert_error("revert_forbidden")

    # Global uniqueness check: forbid reusing a client_request_id already claimed by another changeset or operation.
    own_operation_ids = {op.id for op in operations}
    request_owner = find_ai_operation_by_revert_request_id(
        db,
        client_request_id=client_request_id,
    )
    if request_owner is not None and request_owner.id not in own_operation_ids:
        raise ai_revert_error("revert_request_id_reused")

    primary_op_id = operations[0].id
    now_utc = _as_utc(now)
    draft_by_id = {d.id: d for d in drafts}

    # Idempotent replay if already reverted with the same client_request_id.
    if changeset.status == "reverted":
        expected_ids = {
            _operation_revert_request_id(
                client_request_id,
                operation_id=op.id,
                primary_operation_id=primary_op_id,
            )
            for op in operations
        }
        actual_ids = {str(op.revert_request_id or "") for op in operations}
        if actual_ids == expected_ids:
            merged_scopes: list[AICacheScope] = ["ai_conversation"]
            replay_pairs: list[tuple[AITaskDraft, AIOperation, DraftCommitResult]] = []
            for op in operations:
                replayed_revert = AIRevertCoordinator._replay_existing_result(
                    operation=op,
                    now=now_utc,
                )
                for scope in replayed_revert.cache_scopes:
                    if scope not in merged_scopes:
                        merged_scopes.append(scope)
                draft = draft_by_id.get(op.draft_id or "")
                if draft is not None:
                    replay_pairs.append(
                        (
                            draft,
                            op,
                            DraftCommitResult(
                                operation_id=op.id,
                                receipt=DraftCommitCoordinator._receipt_from_operation(op),
                                projection=replayed_revert.projection,
                                result_part={},
                                internal_artifacts=(),
                                public_artifacts=(),
                            ),
                        )
                    )
            approval = (
                db.get(AIApprovalRequest, changeset.approval_request_id)
                if changeset.approval_request_id
                else None
            )
            replayed_card: dict[str, Any] | None = None
            if approval is not None and replay_pairs:
                replay_pairs.sort(key=lambda pair: (pair[0].changeset_seq or 0, pair[0].id))
                _, replayed_card = _build_combined_result_projection_and_card(
                    changeset=changeset,
                    approval=approval,
                    committed_pairs=replay_pairs,
                    server_now=now_utc,
                    reverted=True,
                )
            return {
                "changeset_id": changeset.id,
                "status": "reverted",
                "reverted_operation_ids": [op.id for op in operations],
                "result_card": replayed_card,
                "cache_scopes": list(normalize_ai_cache_scopes(merged_scopes)),
                "server_now": now_utc,
                "replayed": True,
            }
        raise ai_revert_error("operation_not_revertible", status_code=409, message="该组合方案单已被撤销")

    if changeset.status != "committed":
        raise ai_revert_error("operation_not_revertible", status_code=409, message="该组合方案单当前不可撤销")

    # Idempotent replay if a prior revert attempt with this exact client_request_id
    # already recorded a permanent block across the changeset's child operations.
    expected_block_ids = {
        _operation_revert_request_id(
            client_request_id,
            operation_id=op.id,
            primary_operation_id=primary_op_id,
        )
        for op in operations
    }
    actual_block_ids = {str(op.revert_request_id or "") for op in operations}
    blocked_codes = {str(op.revert_blocked_code or "") for op in operations}
    if (
        actual_block_ids == expected_block_ids
        and len(blocked_codes) == 1
        and next(iter(blocked_codes)) in PERMANENT_REVERT_CODES
    ):
        blocked_code = next(iter(blocked_codes))
        approval_for_replay = (
            db.get(AIApprovalRequest, changeset.approval_request_id)
            if changeset.approval_request_id
            else None
        )
        replay_ops_with_drafts = [
            (draft_by_id[op.draft_id], op)
            for op in operations
            if op.draft_id and op.draft_id in draft_by_id
        ]
        replayed_blocked_response: AIRevertResponse | None = None
        if approval_for_replay is not None and replay_ops_with_drafts:
            replay_blocked_pairs = [
                (
                    draft,
                    op,
                    DraftCommitCoordinator._replay_result(
                        db,
                        operation=op,
                        draft=draft,
                        persist_message_result=False,
                    ),
                )
                for draft, op in sorted(
                    replay_ops_with_drafts,
                    key=lambda pair: (pair[0].changeset_seq or 0, pair[0].id),
                )
            ]
            blocked_projection, blocked_card = _build_combined_result_projection_and_card(
                changeset=changeset,
                approval=approval_for_replay,
                committed_pairs=replay_blocked_pairs,
                server_now=now_utc,
                reverted=False,
                revert_blocked_code=blocked_code,
            )
            replayed_blocked_response = AIRevertResponse(
                projection=blocked_projection,
                result_card=blocked_card,
                cache_scopes=blocked_projection.cache_scopes,
                server_now=now_utc,
                replayed=True,
            )
        raise ai_revert_error(blocked_code, response=replayed_blocked_response)

    # All-or-nothing pre-check before touching any business table.
    if _has_overlapping_revert_targets(operations):
        raise ai_revert_error(
            "operation_not_revertible",
            status_code=409,
            message="该组合方案单包含同一对象的多次变更，暂不支持一键撤销",
        )
    for op in operations:
        if not is_operation_completed(op.status) or op.revert_blocked_code:
            raise ai_revert_error("operation_not_revertible", status_code=409, message="组合方案单中包含不可撤销的子操作")
        if not op.revert_adapter_key or not isinstance(op.revert_context_json, dict) or not op.revert_context_json:
            raise ai_revert_error("operation_not_revertible", status_code=409, message="组合方案单中包含不支持撤销的子操作")
        if op.revertible_until is None or now_utc > _as_utc(op.revertible_until):
            raise ai_revert_error("revert_expired")

    # Pre-lock ALL referenced domain rows in strict M1 global order
    # (Ingredient -> Food -> ShoppingListItem -> FoodPlanItem, id ASC) BEFORE
    # running child revert adapters in reverse sequence order to prevent AB-BA deadlocks.
    try:
        _prelock_revert_domain_rows_m1_order(
            db,
            family_id=family_id,
            operations=operations,
        )
    except OperationalError as exc:
        if is_database_lock_conflict(exc):
            raise AIRevertError(
                "revert_lock_conflict",
                "组合方案单正在处理中，请稍后重试",
                status_code=409,
                permanent_block=False,
            ) from exc
        raise

    ops_with_drafts = [
        (draft_by_id[op.draft_id], op)
        for op in operations
        if op.draft_id and op.draft_id in draft_by_id
    ]
    # Revert in strict reverse execution order (falling back to changeset_seq)!
    def _reverse_exec_key(pair: tuple[AITaskDraft, AIOperation]) -> tuple[int, int, str]:
        draft, op = pair
        meta = draft.ai_metadata if isinstance(draft.ai_metadata, dict) else {}
        raw_order = meta.get("changesetExecutionOrder")
        if raw_order is None:
            snap = op.authorization_snapshot_json if isinstance(op.authorization_snapshot_json, dict) else {}
            raw_order = snap.get("changeset_execution_order")
        exec_ord = int(raw_order) if isinstance(raw_order, int) and not isinstance(raw_order, bool) else -1
        return (exec_ord, draft.changeset_seq or 0, draft.id)

    ops_with_drafts.sort(key=_reverse_exec_key, reverse=True)

    chained_plan_after_rv = _find_chained_plan_completions(operations)
    restored_plan_version_offsets: dict[str, int] = {}

    merged_scopes_list: list[AICacheScope] = ["ai_conversation"]
    reverted_op_ids: list[str] = []
    committed_pairs_for_card: list[tuple[AITaskDraft, AIOperation, DraftCommitResult]] = []

    try:
        with db.begin_nested():
            # Verify chained `meal_plan(add) -> meal_log(complete)` plan items were
            # NOT externally modified after the changeset committed (rv == after_rv + 1).
            for chained_plan_id, plan_after_rv in sorted(chained_plan_after_rv.items()):
                plan_row = db.get(FoodPlanItem, chained_plan_id)
                if (
                    plan_row is None
                    or plan_row.family_id != family_id
                    or plan_row.status != "cooked"
                    or plan_row.meal_log_id is None
                    or int(plan_row.row_version) != plan_after_rv + 1
                ):
                    raise AIRevertTargetChanged()

            for draft, op in ops_with_drafts:
                child_req_id = _operation_revert_request_id(
                    client_request_id,
                    operation_id=op.id,
                    primary_operation_id=primary_op_id,
                )
                revert_res = AIRevertCoordinator.revert(
                    db,
                    family_id=family_id,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    operation_id=op.id,
                    client_request_id=child_req_id,
                    now=now_utc,
                    persist_message_result=False,
                    allow_changeset_child=True,
                    plan_version_offsets=restored_plan_version_offsets,
                )
                if op.revert_adapter_key == "meal_log.simple_create.v1" and chained_plan_after_rv:
                    ctx = op.revert_context_json if isinstance(op.revert_context_json, dict) else {}
                    for completed_pid in ctx.get("completed_plan_item_ids") or []:
                        if isinstance(completed_pid, str) and completed_pid in chained_plan_after_rv:
                            # +1 from meal_log completion at commit time, +1 from restore at revert time.
                            restored_plan_version_offsets[completed_pid] = 2
                reverted_op_ids.append(op.id)
                for scope in revert_res.cache_scopes:
                    if scope not in merged_scopes_list:
                        merged_scopes_list.append(scope)
                committed_pairs_for_card.append(
                    (
                        draft,
                        op,
                        DraftCommitResult(
                            operation_id=op.id,
                            receipt=DraftCommitCoordinator._receipt_from_operation(op),
                            projection=revert_res.projection,
                            result_part={},
                            internal_artifacts=(),
                            public_artifacts=(),
                        ),
                    )
                )
            changeset.status = "reverted"
            changeset.updated_by = actor_user_id
            db.flush()
    except AIRevertError as exc:
        if exc.permanent_block:
            # Outer savepoint rolled back all partial child reverts cleanly.
            # Persist permanent block markers across the bundle + combined result card
            # so reloading the page does not re-enable a broken revert button and
            # same-client_request_id retries can replay the exact permanent conflict.
            db.expire(changeset)
            for op in operations:
                db.expire(op)
            for draft in drafts:
                db.expire(draft)
            try:
                with db.begin_nested():
                    for op in operations:
                        if not op.revert_blocked_code:
                            op.revert_blocked_code = exc.code
                        if op.revert_blocked_at is None:
                            op.revert_blocked_at = now_utc
                        if not op.revert_request_id:
                            op.revert_request_id = _operation_revert_request_id(
                                client_request_id,
                                operation_id=op.id,
                                primary_operation_id=primary_op_id,
                            )
                        op.reverted_by = None
                    db.flush()
            except IntegrityError:
                claimed = find_ai_operation_by_revert_request_id_for_update(
                    db,
                    client_request_id=client_request_id,
                )
                if claimed is not None and claimed.id not in own_operation_ids:
                    raise ai_revert_error("revert_request_id_reused") from None
                raise
            approval_for_block = (
                db.get(AIApprovalRequest, changeset.approval_request_id)
                if changeset.approval_request_id
                else None
            )
            blocked_response: AIRevertResponse | None = None
            if approval_for_block is not None and ops_with_drafts:
                blocked_pairs = [
                    (
                        draft,
                        op,
                        DraftCommitCoordinator._replay_result(
                            db,
                            operation=op,
                            draft=draft,
                            persist_message_result=False,
                        ),
                    )
                    for draft, op in sorted(ops_with_drafts, key=lambda pair: (pair[0].changeset_seq or 0, pair[0].id))
                ]
                blocked_projection, blocked_card = _build_combined_result_projection_and_card(
                    changeset=changeset,
                    approval=approval_for_block,
                    committed_pairs=blocked_pairs,
                    server_now=now_utc,
                    reverted=False,
                    revert_blocked_code=exc.code,
                )
                _upsert_combined_result_part(
                    db,
                    changeset=changeset,
                    card=blocked_card,
                    user_id=actor_user_id,
                )
                db.flush()
                blocked_response = AIRevertResponse(
                    projection=blocked_projection,
                    result_card=blocked_card,
                    cache_scopes=blocked_projection.cache_scopes,
                    server_now=now_utc,
                    replayed=False,
                )
            raise AIRevertError(
                exc.code,
                exc.message,
                status_code=exc.status_code,
                permanent_block=True,
                response=blocked_response,
            ) from None
        raise
    except OperationalError as exc:
        if is_database_lock_conflict(exc):
            try:
                db.rollback()
            except Exception:
                pass
            raise AIRevertError(
                "revert_lock_conflict",
                "组合方案单正在处理中，请稍后重试",
                status_code=409,
                permanent_block=False,
            ) from exc
        raise

    approval = (
        db.get(AIApprovalRequest, changeset.approval_request_id)
        if changeset.approval_request_id
        else None
    )
    result_card: dict[str, Any] | None = None
    if approval is not None and committed_pairs_for_card:
        committed_pairs_for_card.sort(key=lambda pair: (pair[0].changeset_seq or 0, pair[0].id))
        _, card = _build_combined_result_projection_and_card(
            changeset=changeset,
            approval=approval,
            committed_pairs=committed_pairs_for_card,
            server_now=now_utc,
            reverted=True,
        )
        _upsert_combined_result_part(
            db,
            changeset=changeset,
            card=card,
            user_id=actor_user_id,
        )
        result_card = card

    return {
        "changeset_id": changeset.id,
        "status": "reverted",
        "reverted_operation_ids": reverted_op_ids,
        "result_card": result_card,
        "cache_scopes": list(normalize_ai_cache_scopes(merged_scopes_list)),
        "server_now": now_utc,
        "replayed": False,
    }
