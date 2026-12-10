"""M1-ordered domain prelocking and hashing/idempotency helpers for Changesets.

AST boundary: MUST NEVER import `app.ai.*`."""

from __future__ import annotations

import hashlib
import json
import sys
from app.models.domain import (
    AIOperation,
    AITaskDraft,
    Food,
    FoodPlanItem,
    Ingredient,
    InventoryItem,
    InventoryOperationLine,
    MealLog,
    MealLogRecordOperation,
    Recipe,
    ShoppingListItem,
)
from app.services.ai_operations.changeset_dag import is_ref_token
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session
from typing import Any


def _find_chained_plan_completions(operations: list[AIOperation]) -> dict[str, int]:
    """Identify FoodPlanItem rows created by a `meal_plan.simple_create.v1` (mode=add) op
    and completed by a `meal_log.simple_create.v1` op in the same changeset.

    Returns `{food_plan_item_id: meal_plan_after_row_version}` only when each such plan
    item is created by exactly one meal_plan op, completed by exactly one meal_log op,
    and not mutated by any other operation in the changeset.
    """
    added_plan_versions: dict[str, list[int]] = {}
    completed_plan_counts: dict[str, int] = {}
    other_plan_touches: set[str] = set()

    for op in operations:
        ctx = op.revert_context_json if isinstance(op.revert_context_json, dict) else {}
        adapter = str(op.revert_adapter_key or "")
        items = ctx.get("items") if isinstance(ctx.get("items"), list) else []
        if adapter == "meal_plan.simple_create.v1" and ctx.get("mode") == "add":
            for rec in items:
                if not isinstance(rec, dict):
                    continue
                pid = rec.get("food_plan_item_id")
                rv = rec.get("after_row_version")
                if isinstance(pid, str) and pid and type(rv) is int:
                    added_plan_versions.setdefault(pid, []).append(rv)
        else:
            for rec in items:
                if not isinstance(rec, dict):
                    continue
                pid = rec.get("food_plan_item_id")
                if isinstance(pid, str) and pid:
                    other_plan_touches.add(pid)
        completed_plan_ids = ctx.get("completed_plan_item_ids")
        if isinstance(completed_plan_ids, list):
            for pid in completed_plan_ids:
                if isinstance(pid, str) and pid:
                    if adapter == "meal_log.simple_create.v1":
                        completed_plan_counts[pid] = completed_plan_counts.get(pid, 0) + 1
                    else:
                        other_plan_touches.add(pid)
        created_plan_ids = ctx.get("created_plan_item_ids")
        if isinstance(created_plan_ids, list):
            for pid in created_plan_ids:
                if isinstance(pid, str) and pid:
                    other_plan_touches.add(pid)

    chained: dict[str, int] = {}
    for pid, rvs in added_plan_versions.items():
        if (
            len(rvs) == 1
            and completed_plan_counts.get(pid, 0) == 1
            and pid not in other_plan_touches
        ):
            chained[pid] = rvs[0]
    return chained


def _has_overlapping_revert_targets(operations: list[AIOperation]) -> bool:
    """Return True if two child operations in the same changeset mutated the exact same row,
    excluding the safe 1:1 `meal_plan(add) -> meal_log(complete)` DAG pair."""
    allowed_chained_plan_ids = set(_find_chained_plan_completions(operations))
    seen_targets: set[tuple[str, str]] = set()
    for op in operations:
        ctx = op.revert_context_json if isinstance(op.revert_context_json, dict) else {}
        adapter = str(op.revert_adapter_key or "")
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
                if not (
                    adapter == "meal_plan.simple_create.v1"
                    and ctx.get("mode") == "add"
                    and pid in allowed_chained_plan_ids
                ):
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
                    if not (
                        adapter == "meal_log.simple_create.v1"
                        and pid in allowed_chained_plan_ids
                    ):
                        op_targets.add(("food_plan_item", pid))
        created_plan_ids = ctx.get("created_plan_item_ids")
        if isinstance(created_plan_ids, list):
            for pid in created_plan_ids:
                if isinstance(pid, str) and pid:
                    op_targets.add(("food_plan_item", pid))
        if seen_targets & op_targets:
            return True
        seen_targets |= op_targets
    return False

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

def _lock_domain_ids_m1_order(
    db: Session,
    *,
    family_id: str,
    recipe_ids: set[str] | None = None,
    ingredient_ids: set[str],
    food_ids: set[str],
    shopping_item_ids: set[str],
    food_plan_item_ids: set[str],
    meal_log_ids: set[str] | None = None,
) -> None:
    """Pre-lock existing domain rows in strict global order to prevent AB-BA deadlocks:
    Recipe (id ASC) -> Ingredient (id ASC) -> Food (id ASC) -> MealLog (id ASC) -> ShoppingListItem (id ASC) -> FoodPlanItem (id ASC).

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
    if meal_log_ids:
        list(
            db.scalars(
                select(MealLog)
                .with_hint(MealLog, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    MealLog.family_id == family_id,
                    MealLog.id.in_(sorted(meal_log_ids)),
                )
                .order_by(MealLog.id.asc())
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
        elif draft.draft_type == "meal_log":
            inner = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
            plan_id = str(inner.get("planItemId") or inner.get("plan_item_id") or "").strip()
            if plan_id and not is_ref_token(plan_id):
                food_plan_item_ids.add(plan_id)
            foods_list = inner.get("foods") if isinstance(inner.get("foods"), list) else []
            for entry in foods_list:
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

    _facade = sys.modules.get("app.services.ai_operations.changeset_commit")
    _lock_fn = getattr(_facade, "_lock_domain_ids_m1_order", _lock_domain_ids_m1_order) if _facade is not None else _lock_domain_ids_m1_order
    _lock_fn(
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
    meal_log_record_op_ids: set[str] = set()
    meal_log_ids: set[str] = set()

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
        created_plan_ids = ctx.get("created_plan_item_ids")
        if isinstance(created_plan_ids, list):
            for pid in created_plan_ids:
                if isinstance(pid, str) and pid:
                    food_plan_item_ids.add(pid)
        ml_op_id = ctx.get("meal_log_record_operation_id")
        if isinstance(ml_op_id, str) and ml_op_id:
            meal_log_record_op_ids.add(ml_op_id)
            for eid in op.business_entity_ids or []:
                if isinstance(eid, str) and eid:
                    meal_log_ids.add(eid)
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

    if meal_log_record_op_ids:
        for record_op in db.scalars(
            select(MealLogRecordOperation)
            .with_hint(MealLogRecordOperation, "FORCE INDEX (PRIMARY)", "mysql")
            .where(
                MealLogRecordOperation.family_id == family_id,
                MealLogRecordOperation.id.in_(sorted(meal_log_record_op_ids)),
            )
            .order_by(MealLogRecordOperation.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        ):
            if record_op.meal_log_id:
                meal_log_ids.add(record_op.meal_log_id)

    _facade = sys.modules.get("app.services.ai_operations.changeset_commit")
    _lock_fn = getattr(_facade, "_lock_domain_ids_m1_order", _lock_domain_ids_m1_order) if _facade is not None else _lock_domain_ids_m1_order
    lock_kwargs: dict[str, Any] = {
        "family_id": family_id,
        "ingredient_ids": ingredient_ids,
        "food_ids": food_ids,
        "shopping_item_ids": shopping_item_ids,
        "food_plan_item_ids": food_plan_item_ids,
    }
    if meal_log_ids:
        lock_kwargs["meal_log_ids"] = meal_log_ids
    _lock_fn(db, **lock_kwargs)
