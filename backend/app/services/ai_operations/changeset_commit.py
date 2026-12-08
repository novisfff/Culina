"""Atomic Changeset Approval Commit & 1-Hour Bundle Revert (Spec §3.6 & §7.2, PR-H2-02).

Guarantees:
1. Strict global lock order (§3.6):
   AIAgentRun -> AIConversation -> AIRunChangeset -> AIApprovalRequest ->
   AITaskDraft (id ASC) -> AIOperation (id ASC) -> Membership -> Domain Tables
2. Locked second Dry-Run across all selected drafts before executing any write.
3. Single outer Savepoint wrapping ALL selected child commits via
   `DraftCommitCoordinator.commit_locked(..., persist_message_result=False)`.
   Any conflict or validation failure rolls back the ENTIRE bundle cleanly,
   leaving `approval.status == "pending"` and `changeset.status == "pending_approval"`
   editable while raising `ChangesetCommitConflictError` (HTTP 409) with exact
   `currentValue` & `recoveryHint`.
4. Duplicate-click idempotency keyed by `(approval_id, changeset_id, changeset_version)`.
5. Atomic reverse-order 1-hour bundle revert (`POST /api/ai/changesets/{id}/revert`).

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.core.enums import MembershipStatus, UserRole
from app.core.utils import create_id, utcnow
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIMessage,
    AIOperation,
    AIRunChangeset,
    AITaskDraft,
    AIUserApproval,
    Food,
    FoodPlanItem,
    Ingredient,
    InventoryItem,
    InventoryOperationLine,
    Membership,
    Recipe,
    ShoppingListItem,
)
from app.repos.ai_operations import (
    find_ai_operation_by_revert_request_id,
    find_ai_operation_by_revert_request_id_for_update,
)
from app.services.ai_auto_execution.policy_types import (
    AICacheScope,
    AIOperationResultProjection,
    DraftCommitRequest,
    DraftCommitResult,
    normalize_ai_cache_scopes,
)
from app.services.ai_contracts.access import require_ai_conversation_access
from app.services.ai_contracts.attachments import validate_submitted_attachment_subset
from app.services.ai_contracts.draft_contracts import CHANGESET_BUNDLE_V1
from app.services.ai_contracts.errors import AIConflictError, ChangesetCommitConflictError
from app.services.ai_operations.changeset_dag import (
    BUNDLE_KIND_GENERIC_REF_DAG,
    extract_resolved_ref_entry,
    has_payload_refs,
    is_create_producer_draft,
    is_ref_token,
    substitute_payload_refs,
    validate_and_sort_changeset_dag,
)
from app.services.ai_operations.commit_coordinator import (
    DraftCommitCoordinator,
    derive_draft_payload_hash,
)
from app.services.ai_contracts.occ import is_database_lock_conflict
from app.services.ai_operations.recovery import (
    extract_failed_operation_id,
    load_operation_current_value,
)
from app.services.ai_operations.draft_specs.common import (
    is_pure_create_operation_list,
    validate_pure_create_operations,
    validate_shopping_list_set_done_no_flip,
)
from app.services.ai_operations.draft_specs.profiles import (
    validate_ingredient_profile_operation_attachments,
    validate_ingredient_transition_boundaries,
)
from app.services.ai_operations.registry import draft_operation_registry
from app.services.ai_operations.result_projection import (
    serialize_ai_operation_result_projection,
)
from app.services.ai_operations.run_cancellation import (
    cancellation_wins,
    finalize_run_cancellation,
    lock_run_for_transition,
)
from app.services.ai_operations.staging_changeset import (
    StagingChangesetService,
    run_draft_dry_run,
)
from app.services.ai_contracts.status import (
    DRAFT_CANCELLED,
    DRAFT_EXECUTED,
    DRAFT_REJECTED,
    is_operation_completed,
    normalize_draft_status,
    normalize_operation_status,
)
from app.services.ai_revert.coordinator import AIRevertCoordinator, PERMANENT_REVERT_CODES
from app.services.ai_revert.errors import AIRevertError, ai_revert_error
from app.services.ai_revert.types import AIRevertResponse
from app.services.ai_timeline import AITimelineService
from app.services.serializers import (
    serialize_ai_approval_request,
    serialize_ai_operation,
    serialize_ai_run_changeset,
    serialize_ai_task_draft,
)

logger = logging.getLogger(__name__)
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


def _has_overlapping_revert_targets(operations: list[AIOperation]) -> bool:
    """Return True if two child operations in the same changeset mutated the exact same row."""
    seen_targets: set[tuple[str, str]] = set()
    for op in operations:
        ctx = op.revert_context_json if isinstance(op.revert_context_json, dict) else {}
        items = ctx.get("items") if isinstance(ctx.get("items"), list) else []
        op_targets: set[tuple[str, str]] = set()
        for rec in items:
            if not isinstance(rec, dict):
                continue
            sid = rec.get("shopping_item_id")
            if isinstance(sid, str) and sid:
                op_targets.add(("shopping_list_item", sid))
            pid = rec.get("food_plan_item_id")
            if isinstance(pid, str) and pid:
                op_targets.add(("food_plan_item", pid))
        fid = ctx.get("food_id")
        if isinstance(fid, str) and fid:
            op_targets.add(("food", fid))
        inv_op_id = ctx.get("inventory_operation_id")
        if isinstance(inv_op_id, str) and inv_op_id:
            op_targets.add(("inventory_operation", inv_op_id))
        completed_plan_ids = ctx.get("completed_plan_item_ids")
        if isinstance(completed_plan_ids, list):
            for pid in completed_plan_ids:
                if isinstance(pid, str) and pid:
                    op_targets.add(("food_plan_item", pid))
        if seen_targets & op_targets:
            return True
        seen_targets |= op_targets
    return False


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _canonical_hash(value: Any) -> str:
    raw = json.dumps(jsonable_encoder(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _child_revert_request_id(bundle_client_request_id: str, operation_id: str) -> str:
    digest = hashlib.sha256(f"{bundle_client_request_id}\0{operation_id}".encode("utf-8")).hexdigest()[:40]
    return f"cs-rev:{digest}"


def _operation_revert_request_id(
    bundle_client_request_id: str,
    *,
    operation_id: str,
    primary_operation_id: str,
) -> str:
    """Bind the primary child op to the raw client_request_id so DB UNIQUE prevents cross-changeset reuse."""
    if operation_id == primary_operation_id:
        return bundle_client_request_id
    return _child_revert_request_id(bundle_client_request_id, operation_id)


def _extract_all_draft_media_ids(payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return []
    collected: list[str] = []
    if isinstance(payload.get("media_ids"), list):
        collected.extend(str(mid) for mid in payload["media_ids"] if mid is not None)
    nested = payload.get("payload")
    if isinstance(nested, dict) and isinstance(nested.get("media_ids"), list):
        collected.extend(str(mid) for mid in nested["media_ids"] if mid is not None)
    if isinstance(payload.get("operations"), list):
        for op in payload["operations"]:
            if not isinstance(op, dict):
                continue
            if isinstance(op.get("media_ids"), list):
                collected.extend(str(mid) for mid in op["media_ids"] if mid is not None)
            op_payload = op.get("payload")
            if isinstance(op_payload, dict) and isinstance(op_payload.get("media_ids"), list):
                collected.extend(str(mid) for mid in op_payload["media_ids"] if mid is not None)
    return collected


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


def _lock_domain_ids_m1_order(
    db: Session,
    *,
    family_id: str,
    recipe_ids: set[str] | None = None,
    ingredient_ids: set[str],
    food_ids: set[str],
    shopping_item_ids: set[str],
    food_plan_item_ids: set[str],
) -> None:
    """Pre-lock existing domain rows in strict global order to prevent AB-BA deadlocks:
    Recipe (id ASC) -> Ingredient (id ASC) -> Food (id ASC) -> ShoppingListItem (id ASC) -> FoodPlanItem (id ASC).

    Acquiring Recipe before Ingredient/Food matches `recipe_writes.py` (`Recipe -> Ingredient -> Food`).
    Missing IDs are tolerated so downstream Dry-Run / revert adapters emit structured conflicts.
    """
    if recipe_ids:
        list(
            db.scalars(
                select(Recipe)
                .with_hint(Recipe, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    Recipe.family_id == family_id,
                    Recipe.id.in_(sorted(recipe_ids)),
                )
                .order_by(Recipe.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
    if ingredient_ids:
        list(
            db.scalars(
                select(Ingredient)
                .with_hint(Ingredient, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    Ingredient.family_id == family_id,
                    Ingredient.id.in_(sorted(ingredient_ids)),
                )
                .order_by(Ingredient.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
    if food_ids:
        list(
            db.scalars(
                select(Food)
                .with_hint(Food, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    Food.family_id == family_id,
                    Food.id.in_(sorted(food_ids)),
                )
                .order_by(Food.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
    if shopping_item_ids:
        list(
            db.scalars(
                select(ShoppingListItem)
                .with_hint(ShoppingListItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.id.in_(sorted(shopping_item_ids)),
                )
                .order_by(ShoppingListItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
    if food_plan_item_ids:
        list(
            db.scalars(
                select(FoodPlanItem)
                .with_hint(FoodPlanItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    FoodPlanItem.family_id == family_id,
                    FoodPlanItem.id.in_(sorted(food_plan_item_ids)),
                )
                .order_by(FoodPlanItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )


def _prelock_changeset_domain_rows_m1_order(
    db: Session,
    *,
    family_id: str,
    selected_entries: list[tuple[AITaskDraft, dict[str, Any]]],
) -> None:
    recipe_ids: set[str] = set()
    ingredient_ids: set[str] = set()
    food_ids: set[str] = set()
    shopping_item_ids: set[str] = set()
    food_plan_item_ids: set[str] = set()
    shopping_create_titles: set[str] = set()

    def _collect_item_refs(draft_type: str, record: dict[str, Any]) -> None:
        recipe_id = str(record.get("recipeId") or record.get("recipe_id") or "").strip()
        if recipe_id and not is_ref_token(recipe_id):
            recipe_ids.add(recipe_id)
        ing_id = str(
            record.get("ingredientId")
            or record.get("ingredient_id")
            or record.get("linked_ingredient_id")
            or ""
        ).strip()
        if ing_id and not is_ref_token(ing_id):
            ingredient_ids.add(ing_id)
        food_id = str(record.get("foodId") or record.get("food_id") or "").strip()
        if food_id and not is_ref_token(food_id):
            food_ids.add(food_id)
        if draft_type == "shopping_list":
            title = str(record.get("title") or record.get("display_label") or "").strip()
            if title and not ing_id and not food_id:
                shopping_create_titles.add(title)
        elif draft_type == "inventory_intake":
            shop_id = str(record.get("shoppingItemId") or "").strip()
            if shop_id and not is_ref_token(shop_id):
                shopping_item_ids.add(shop_id)
            target_kind = str(record.get("targetKind") or "").strip()
            target_id = str(record.get("targetId") or "").strip()
            if target_id and not is_ref_token(target_id):
                if target_kind in {"exact_ingredient", "presence_ingredient"}:
                    ingredient_ids.add(target_id)
                elif target_kind == "food":
                    food_ids.add(target_id)

    for draft, payload in selected_entries:
        if not isinstance(payload, dict):
            continue
        top_target_id = str(payload.get("targetId") or payload.get("target_id") or "").strip()
        if top_target_id and not is_ref_token(top_target_id):
            if draft.draft_type == "recipe":
                recipe_ids.add(top_target_id)
            elif draft.draft_type == "ingredient_profile":
                ingredient_ids.add(top_target_id)
            elif draft.draft_type == "food_profile":
                food_ids.add(top_target_id)
        if draft.draft_type == "food_profile":
            inner = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
            _collect_item_refs(draft.draft_type, inner)
        elif draft.draft_type == "recipe":
            inner = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
            ing_items = inner.get("ingredient_items") if isinstance(inner.get("ingredient_items"), list) else []
            for entry in ing_items:
                if isinstance(entry, dict):
                    _collect_item_refs(draft.draft_type, entry)
        operations = payload.get("operations")
        if isinstance(operations, list):
            for op in operations:
                if not isinstance(op, dict):
                    continue
                target_id = str(op.get("targetId") or op.get("target_id") or "").strip()
                if target_id and not is_ref_token(target_id):
                    if draft.draft_type == "meal_plan":
                        food_plan_item_ids.add(target_id)
                    elif draft.draft_type == "shopping_list":
                        shopping_item_ids.add(target_id)
                    elif draft.draft_type == "ingredient_profile":
                        ingredient_ids.add(target_id)
                op_payload = op.get("payload") if isinstance(op.get("payload"), dict) else {}
                _collect_item_refs(draft.draft_type, op_payload)
        items = payload.get("items")
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    _collect_item_refs(draft.draft_type, item)

    # Non-locking discovery of synced Recipe->Food, parent Ingredient/Food IDs, and pending ShoppingListItems.
    if recipe_ids:
        for fid in db.scalars(
            select(Food.id).where(
                Food.family_id == family_id,
                Food.recipe_id.in_(sorted(recipe_ids)),
            )
        ):
            food_ids.add(fid)
    if food_plan_item_ids:
        for row in db.scalars(
            select(FoodPlanItem).where(
                FoodPlanItem.family_id == family_id,
                FoodPlanItem.id.in_(sorted(food_plan_item_ids)),
            )
        ):
            if row.food_id:
                food_ids.add(row.food_id)
    if shopping_item_ids:
        for row in db.scalars(
            select(ShoppingListItem).where(
                ShoppingListItem.family_id == family_id,
                ShoppingListItem.id.in_(sorted(shopping_item_ids)),
            )
        ):
            if row.ingredient_id:
                ingredient_ids.add(row.ingredient_id)
            if row.food_id:
                food_ids.add(row.food_id)
    if ingredient_ids:
        for sid in db.scalars(
            select(ShoppingListItem.id).where(
                ShoppingListItem.family_id == family_id,
                ShoppingListItem.done.is_(False),
                ShoppingListItem.ingredient_id.in_(sorted(ingredient_ids)),
            )
        ):
            shopping_item_ids.add(sid)
    if food_ids:
        for sid in db.scalars(
            select(ShoppingListItem.id).where(
                ShoppingListItem.family_id == family_id,
                ShoppingListItem.done.is_(False),
                ShoppingListItem.food_id.in_(sorted(food_ids)),
            )
        ):
            shopping_item_ids.add(sid)
    if shopping_create_titles:
        for sid in db.scalars(
            select(ShoppingListItem.id).where(
                ShoppingListItem.family_id == family_id,
                ShoppingListItem.done.is_(False),
                ShoppingListItem.ingredient_id.is_(None),
                ShoppingListItem.food_id.is_(None),
                ShoppingListItem.title.in_(sorted(shopping_create_titles)),
            )
        ):
            shopping_item_ids.add(sid)

    _lock_domain_ids_m1_order(
        db,
        family_id=family_id,
        recipe_ids=recipe_ids,
        ingredient_ids=ingredient_ids,
        food_ids=food_ids,
        shopping_item_ids=shopping_item_ids,
        food_plan_item_ids=food_plan_item_ids,
    )


def _prelock_revert_domain_rows_m1_order(
    db: Session,
    *,
    family_id: str,
    operations: list[AIOperation],
) -> None:
    ingredient_ids: set[str] = set()
    food_ids: set[str] = set()
    shopping_item_ids: set[str] = set()
    food_plan_item_ids: set[str] = set()
    inventory_op_ids: set[str] = set()

    for op in operations:
        ctx = op.revert_context_json if isinstance(op.revert_context_json, dict) else {}
        ctx_mode = ctx.get("mode")
        items = ctx.get("items") if isinstance(ctx.get("items"), list) else []
        for rec in items:
            if not isinstance(rec, dict):
                continue
            sid = rec.get("shopping_item_id")
            if isinstance(sid, str) and sid and ctx_mode != "delete":
                shopping_item_ids.add(sid)
            pid = rec.get("food_plan_item_id")
            if isinstance(pid, str) and pid and ctx_mode != "delete":
                food_plan_item_ids.add(pid)
            for snap in (rec.get("before"), rec.get("after")):
                if not isinstance(snap, dict):
                    continue
                ing_id = snap.get("ingredient_id")
                if isinstance(ing_id, str) and ing_id:
                    ingredient_ids.add(ing_id)
                f_id = snap.get("food_id")
                if isinstance(f_id, str) and f_id:
                    food_ids.add(f_id)
        completed_plan_ids = ctx.get("completed_plan_item_ids")
        if isinstance(completed_plan_ids, list):
            for pid in completed_plan_ids:
                if isinstance(pid, str) and pid:
                    food_plan_item_ids.add(pid)
        fid = ctx.get("food_id")
        if isinstance(fid, str) and fid:
            food_ids.add(fid)
        inv_op_id = ctx.get("inventory_operation_id")
        if isinstance(inv_op_id, str) and inv_op_id:
            inventory_op_ids.add(inv_op_id)

    if inventory_op_ids:
        inv_item_ids: set[str] = set()
        for line in db.scalars(
            select(InventoryOperationLine).where(
                InventoryOperationLine.operation_id.in_(sorted(inventory_op_ids)),
            )
        ):
            for snap in (line.before_snapshot, line.after_snapshot):
                if not isinstance(snap, dict):
                    continue
                ing_id = snap.get("ingredient_id")
                if isinstance(ing_id, str) and ing_id:
                    ingredient_ids.add(ing_id)
                f_id = snap.get("food_id")
                if isinstance(f_id, str) and f_id:
                    food_ids.add(f_id)
            etype = str(getattr(line.entity_type, "value", line.entity_type) or "")
            if etype == "inventory_item" and line.entity_id:
                inv_item_ids.add(line.entity_id)
        if inv_item_ids:
            for item_row in db.scalars(
                select(InventoryItem).where(
                    InventoryItem.family_id == family_id,
                    InventoryItem.id.in_(sorted(inv_item_ids)),
                )
            ):
                if item_row.ingredient_id:
                    ingredient_ids.add(item_row.ingredient_id)
                if item_row.food_id:
                    food_ids.add(item_row.food_id)

    if shopping_item_ids:
        for row in db.scalars(
            select(ShoppingListItem).where(
                ShoppingListItem.family_id == family_id,
                ShoppingListItem.id.in_(sorted(shopping_item_ids)),
            )
        ):
            if row.ingredient_id:
                ingredient_ids.add(row.ingredient_id)
            if row.food_id:
                food_ids.add(row.food_id)
    if food_plan_item_ids:
        for row in db.scalars(
            select(FoodPlanItem).where(
                FoodPlanItem.family_id == family_id,
                FoodPlanItem.id.in_(sorted(food_plan_item_ids)),
            )
        ):
            if row.food_id:
                food_ids.add(row.food_id)

    _lock_domain_ids_m1_order(
        db,
        family_id=family_id,
        ingredient_ids=ingredient_ids,
        food_ids=food_ids,
        shopping_item_ids=shopping_item_ids,
        food_plan_item_ids=food_plan_item_ids,
    )


def _record_user_approval_once(
    db: Session,
    *,
    family_id: str,
    approval: AIApprovalRequest,
    draft: AITaskDraft,
    user_id: str,
    approved_at: datetime,
    decision: str,
    submitted_values: dict[str, Any],
    operation_summary: dict[str, Any],
) -> None:
    existing = db.scalar(
        select(AIUserApproval.id).where(
            AIUserApproval.family_id == family_id,
            AIUserApproval.approval_request_id == approval.id,
            AIUserApproval.draft_id == draft.id,
        )
    )
    if existing is not None:
        return
    db.add(
        AIUserApproval(
            id=create_id("ai_user_approval"),
            family_id=family_id,
            approval_request_id=approval.id,
            draft_id=draft.id,
            approved_by=user_id,
            approved_at=approved_at,
            decision=decision,
            approval_payload=jsonable_encoder(submitted_values),
            operation_summary=jsonable_encoder(operation_summary),
            comment=approval.comment,
        )
    )


def _sync_changeset_approval_part(
    db: Session,
    *,
    approval: AIApprovalRequest,
    user_id: str,
) -> None:
    if not approval.message_id:
        return
    message = db.get(AIMessage, approval.message_id)
    if message is None:
        return
    approval_record = jsonable_encoder(serialize_ai_approval_request(approval))
    part_id = next(
        (
            str(part.get("id") or "")
            for part in (message.parts or [])
            if isinstance(part, dict)
            and part.get("type") == "approval_request"
            and isinstance(part.get("approval"), dict)
            and str(part["approval"].get("id") or "") == approval.id
        ),
        f"approval-part-{approval.id}",
    )
    AITimelineService(db).upsert_part(
        family_id=message.family_id,
        conversation_id=message.conversation_id,
        message_id=message.id,
        run_id=message.run_id,
        part={
            "id": part_id,
            "type": "approval_request",
            "approval": approval_record,
        },
        created_by=user_id,
        allow_after_terminal=True,
    )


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
    def _extract_current_row_version(value: Any) -> int | None:
        if not isinstance(value, dict):
            return None
        raw_val = value.get("row_version")
        if not isinstance(raw_val, int) or isinstance(raw_val, bool):
            nested_payload = value.get("payload")
            if isinstance(nested_payload, dict):
                raw_val = nested_payload.get("row_version")
        if isinstance(raw_val, int) and not isinstance(raw_val, bool):
            return raw_val
        return None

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
                cand_curr_rv = _extract_current_row_version(cand_current)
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
        raw_curr_rv = encoded_current.get("row_version") if isinstance(encoded_current, dict) else None
        if not isinstance(raw_curr_rv, int) and isinstance(encoded_current, dict) and isinstance(encoded_current.get("payload"), dict):
            raw_curr_rv = encoded_current["payload"].get("row_version")
        if isinstance(raw_curr_rv, int) and not isinstance(raw_curr_rv, bool):
            entry["currentRowVersion"] = raw_curr_rv
    return entry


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
    # Revert in strict reverse changeset sequence order!
    ops_with_drafts.sort(key=lambda pair: (pair[0].changeset_seq or 0, pair[0].id), reverse=True)

    merged_scopes_list: list[AICacheScope] = ["ai_conversation"]
    reverted_op_ids: list[str] = []
    committed_pairs_for_card: list[tuple[AITaskDraft, AIOperation, DraftCommitResult]] = []

    try:
        with db.begin_nested():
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
                )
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
