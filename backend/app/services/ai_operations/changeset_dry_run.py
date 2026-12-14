"""Deterministic Dry-Run validator & batch preloader for Staging Changesets.

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.enums import FoodType, MealType, MembershipStatus
from app.core.utils import create_id
from app.models.domain import (
    Food,
    FoodPlanItem,
    Ingredient,
    Membership,
    Recipe,
    ShoppingListItem,
)
from app.services.food_inventory import (
    food_canonical_unit,
    is_food_stock_managed,
    load_food_stock_summaries,
)
from app.services.ingredient_units import UnitConversionError, normalize_unit_label, quantize_quantity, resolve_ratio_to_default
from app.services.ai_contracts.draft_contracts import default_draft_schema_version
from app.services.ai_contracts.drafts import validate_draft_envelope, validate_draft_input_envelope
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_contracts.occ import (
    extract_supplied_row_version,
    parse_optional_expected_row_version,
)
from app.services.ai_operations.changeset_dag import (
    extract_payload_refs,
    has_payload_refs,
    is_ref_token,
    parse_ref_token,
    validate_ref_occurrence_against_producer,
)
from app.services.ai_operations.drafts import normalize_ai_draft_payload
from app.services.ai_operations.recovery_loaders import (
    MEAL_TYPE_LABELS as _MEAL_TYPE_LABELS,
    build_ingredient_profile_current_value,
    build_meal_plan_current_value,
    build_shopping_list_current_value,
)
from app.services.inventory_operation_locking import probe_committed_mysql_ids


def _discover_locked_candidate_ids(db: Session, id_stmt: Any) -> set[str]:
    """Discover candidate row IDs under MySQL REPEATABLE READ without cross-index OR FOR UPDATE."""
    found: set[str] = set()
    probed_ok, probed_ids = probe_committed_mysql_ids(db, id_stmt)
    if probed_ok:
        found.update(db.scalars(id_stmt))
        found.update(probed_ids)
    else:
        found.update(db.scalars(id_stmt.with_for_update()))
    return found


@dataclass(slots=True)
class DryRunResult:
    status: str  # valid | warning | error
    normalized_payload: dict[str, Any]
    diagnostics: list[dict[str, Any]] = field(default_factory=list)


def _diagnostic(
    *,
    severity: str,
    code: str,
    message: str,
    recovery_hint: str = "",
    target_id: str | None = None,
    operation_id: str | None = None,
    expected_row_version: int | None = None,
    current_row_version: int | None = None,
    current_value: dict[str, Any] | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "severity": severity,
        "code": code,
        "message": message,
    }
    if recovery_hint:
        record["recoveryHint"] = recovery_hint
    if target_id:
        record["targetId"] = target_id
    if operation_id:
        record["operationId"] = operation_id
    if expected_row_version is not None:
        record["expectedRowVersion"] = int(expected_row_version)
    if current_row_version is not None:
        record["currentRowVersion"] = int(current_row_version)
    if current_value is not None:
        record["currentValue"] = jsonable_encoder(current_value)
    return record


def _meal_plan_current_value(item: FoodPlanItem) -> dict[str, Any]:
    return build_meal_plan_current_value(item, localize_labels=True)


def _shopping_item_current_value(item: ShoppingListItem) -> dict[str, Any]:
    return build_shopping_list_current_value(item)


def _ingredient_profile_current_value(
    db: Session,
    *,
    family_id: str,
    ingredient_row: Ingredient,
) -> dict[str, Any]:
    return build_ingredient_profile_current_value(db, family_id=family_id, item=ingredient_row)


def _parse_optional_row_version(op: Mapping[str, Any]) -> tuple[int | None, str | None]:
    try:
        raw = extract_supplied_row_version(op, "expectedRowVersion", "expected_row_version")
        return parse_optional_expected_row_version(raw), None
    except ValueError as exc:
        return None, str(exc)


def _dry_run_ingredient_profile(
    db: Session,
    *,
    family_id: str,
    payload: dict[str, Any],
    locked: bool,
) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    operations = payload.get("operations")
    if not isinstance(operations, list):
        return diagnostics

    target_ids = sorted(
        {
            target_id
            for op in operations
            if isinstance(op, dict)
            and str(op.get("action") or "").strip() in {"update", "transition_tracking_mode"}
            for target_id in (str(op.get("targetId") or op.get("target_id") or "").strip(),)
            if target_id and not is_ref_token(target_id)
        }
    )
    ingredients_by_id: dict[str, Ingredient] = {}
    if target_ids:
        stmt = (
            select(Ingredient)
            .where(
                Ingredient.family_id == family_id,
                Ingredient.id.in_(target_ids),
            )
            .order_by(Ingredient.id.asc())
        )
        if locked:
            stmt = (
                stmt.with_hint(Ingredient, "FORCE INDEX (PRIMARY)", "mysql")
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        for row in db.scalars(stmt):
            ingredients_by_id[row.id] = row

    for op in operations:
        if not isinstance(op, dict):
            continue
        action = str(op.get("action") or "").strip()
        op_id = str(op.get("operationId") or "").strip() or None
        if action not in {"update", "transition_tracking_mode"}:
            continue
        target_id = str(op.get("targetId") or op.get("target_id") or "").strip()
        if not target_id:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="missing_target_id",
                    message="食材档案修改项缺少目标食材 ID。",
                    recovery_hint="请重新生成草稿或取消勾选此项。",
                    operation_id=op_id,
                )
            )
            continue
        if is_ref_token(target_id):
            continue
        ingredient_row = ingredients_by_id.get(target_id)
        if ingredient_row is None:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="target_not_found",
                    message="目标食材已不存在或已被删除。",
                    recovery_hint="请取消勾选此项后再提交。",
                    target_id=target_id,
                    operation_id=op_id,
                )
            )
            continue
        if ingredient_row.archived_at is not None:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="ingredient_archived",
                    message=f"食材「{ingredient_row.name}」已归档，请先恢复后再编辑。",
                    recovery_hint="请先恢复该食材或取消勾选此项后再提交。",
                    target_id=target_id,
                    operation_id=op_id,
                )
            )
            continue
        can_sync_in_place = action == "update"
        expected_rv, rv_error = _parse_optional_row_version(op)
        if rv_error is not None:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="invalid_row_version",
                    message=rv_error,
                    recovery_hint=(
                        "请刷新最新状态或取消勾选此项。"
                        if can_sync_in_place
                        else "切换数量记录方式需要基于最新库存批次重新生成草稿，请取消勾选此项后重新发起。"
                    ),
                    target_id=target_id,
                    operation_id=op_id,
                    current_row_version=int(ingredient_row.row_version) if can_sync_in_place else None,
                    current_value=(
                        _ingredient_profile_current_value(
                            db, family_id=family_id, ingredient_row=ingredient_row
                        )
                        if can_sync_in_place
                        else None
                    ),
                )
            )
            continue
        if expected_rv is not None and int(ingredient_row.row_version) != expected_rv:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="stale_row_version",
                    message=f"食材「{ingredient_row.name}」已被其他成员更新，版本号已变化。",
                    recovery_hint=(
                        "可点击「应用最新状态」同步版本号，或取消勾选此项后重试。"
                        if can_sync_in_place
                        else "切换数量记录方式需要基于最新库存批次重新生成草稿，请取消勾选此项后重新发起。"
                    ),
                    target_id=target_id,
                    operation_id=op_id,
                    expected_row_version=expected_rv,
                    current_row_version=int(ingredient_row.row_version) if can_sync_in_place else None,
                    current_value=(
                        _ingredient_profile_current_value(
                            db, family_id=family_id, ingredient_row=ingredient_row
                        )
                        if can_sync_in_place
                        else None
                    ),
                )
            )
    return diagnostics


def _dry_run_meal_plan(
    db: Session,
    *,
    family_id: str,
    payload: dict[str, Any],
    locked: bool,
) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    operations = payload.get("operations")
    if not isinstance(operations, list):
        return diagnostics

    food_ids: set[str] = set()
    recipe_ids: set[str] = set()
    target_plan_ids: set[str] = set()
    slot_dates: set[date] = set()
    slot_food_ids: set[str] = set()
    for op in operations:
        if not isinstance(op, dict):
            continue
        action = str(op.get("action") or "").strip()
        if action == "create":
            op_payload = op.get("payload") if isinstance(op.get("payload"), dict) else {}
            fid = str(op_payload.get("foodId") or op_payload.get("food_id") or "").strip()
            rid = str(op_payload.get("recipeId") or op_payload.get("recipe_id") or "").strip()
            if fid and not is_ref_token(fid):
                food_ids.add(fid)
            if rid and not is_ref_token(rid):
                recipe_ids.add(rid)
            raw_date = str(op_payload.get("date") or op_payload.get("planDate") or "").strip()
            raw_meal = str(op_payload.get("mealType") or "").strip()
            if raw_date and raw_meal and fid and not is_ref_token(fid):
                try:
                    parsed_date = date.fromisoformat(raw_date)
                    MealType(raw_meal)
                except ValueError:
                    pass
                else:
                    slot_dates.add(parsed_date)
                    slot_food_ids.add(fid)
        else:
            tid = str(op.get("targetId") or op.get("target_id") or "").strip()
            if tid:
                target_plan_ids.add(tid)

    # Batch-preload in strict M1 lock order: Food (id ASC) -> Recipe -> FoodPlanItem (id ASC)
    foods_by_id: dict[str, Food] = {}
    if food_ids:
        food_stmt = (
            select(Food)
            .where(
                Food.family_id == family_id,
                Food.id.in_(sorted(food_ids)),
                Food.archived_at.is_(None),
            )
            .order_by(Food.id.asc())
        )
        if locked:
            food_stmt = (
                food_stmt.with_hint(Food, "FORCE INDEX (PRIMARY)", "mysql")
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        for food_row in db.scalars(food_stmt):
            foods_by_id[food_row.id] = food_row

    stock_summaries = (
        load_food_stock_summaries(
            db,
            family_id=family_id,
            foods=foods_by_id.values(),
            current_read=locked,
        )
        if foods_by_id
        else {}
    )

    recipes_by_id: dict[str, Recipe] = {}
    if recipe_ids:
        recipe_stmt = (
            select(Recipe)
            .where(
                Recipe.family_id == family_id,
                Recipe.id.in_(sorted(recipe_ids)),
                Recipe.archived_at.is_(None),
            )
            .order_by(Recipe.id.asc())
        )
        if locked:
            recipe_stmt = recipe_stmt.execution_options(populate_existing=True)
        for recipe_row in db.scalars(recipe_stmt):
            recipes_by_id[recipe_row.id] = recipe_row

    plan_items_by_id: dict[str, FoodPlanItem] = {}
    duplicate_by_slot: dict[tuple[date, MealType, str], FoodPlanItem] = {}
    if locked:
        # Discover duplicate-slot IDs via committed-read probe (after Food PKs are locked)
        # so the FOR UPDATE query strictly uses PRIMARY (id ASC) with zero secondary-index OR escalation.
        candidate_plan_ids = set(target_plan_ids)
        existing_slot_food_ids = sorted(slot_food_ids & set(foods_by_id.keys()))
        if slot_dates and existing_slot_food_ids:
            slot_id_stmt = select(FoodPlanItem.id).where(
                FoodPlanItem.family_id == family_id,
                FoodPlanItem.status == "planned",
                FoodPlanItem.plan_date.in_(sorted(slot_dates)),
                FoodPlanItem.food_id.in_(existing_slot_food_ids),
            )
            candidate_plan_ids.update(_discover_locked_candidate_ids(db, slot_id_stmt))
        if candidate_plan_ids:
            plan_stmt = (
                select(FoodPlanItem)
                .with_hint(FoodPlanItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    FoodPlanItem.family_id == family_id,
                    FoodPlanItem.id.in_(sorted(candidate_plan_ids)),
                )
                .order_by(FoodPlanItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            for plan_row in db.scalars(plan_stmt):
                plan_items_by_id[plan_row.id] = plan_row
                if str(getattr(plan_row.status, "value", plan_row.status)) == "planned":
                    duplicate_by_slot.setdefault(
                        (plan_row.plan_date, plan_row.meal_type, plan_row.food_id),
                        plan_row,
                    )
    else:
        plan_filters = []
        if target_plan_ids:
            plan_filters.append(FoodPlanItem.id.in_(sorted(target_plan_ids)))
        existing_slot_food_ids = sorted(slot_food_ids & set(foods_by_id.keys()))
        if slot_dates and existing_slot_food_ids:
            plan_filters.append(
                and_(
                    FoodPlanItem.status == "planned",
                    FoodPlanItem.plan_date.in_(sorted(slot_dates)),
                    FoodPlanItem.food_id.in_(existing_slot_food_ids),
                )
            )
        if plan_filters:
            plan_stmt = (
                select(FoodPlanItem)
                .where(
                    FoodPlanItem.family_id == family_id,
                    or_(*plan_filters) if len(plan_filters) > 1 else plan_filters[0],
                )
                .order_by(FoodPlanItem.id.asc())
            )
            for plan_row in db.scalars(plan_stmt):
                plan_items_by_id[plan_row.id] = plan_row
                if str(getattr(plan_row.status, "value", plan_row.status)) == "planned":
                    duplicate_by_slot.setdefault(
                        (plan_row.plan_date, plan_row.meal_type, plan_row.food_id),
                        plan_row,
                    )

    for op in operations:
        if not isinstance(op, dict):
            continue
        action = str(op.get("action") or "").strip()
        op_id = str(op.get("operationId") or "").strip() or None
        if action == "create":
            op_payload = op.get("payload") if isinstance(op.get("payload"), dict) else {}
            _check_meal_plan_create_item(
                db,
                family_id=family_id,
                item=op_payload,
                diagnostics=diagnostics,
                operation_id=op_id,
                locked=locked,
                foods_by_id=foods_by_id,
                recipes_by_id=recipes_by_id,
                duplicate_by_slot=duplicate_by_slot,
            )
            continue
        target_id = str(op.get("targetId") or op.get("target_id") or "").strip()
        if not target_id:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="missing_target_id",
                    message="餐食计划修改项缺少目标计划 ID。",
                    recovery_hint="请重新生成草稿或取消勾选此项。",
                    operation_id=op_id,
                )
            )
            continue
        plan_item = plan_items_by_id.get(target_id)
        if plan_item is None:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="target_not_found",
                    message="目标餐食计划已不存在或已被删除。",
                    recovery_hint="请取消勾选此项后再提交。",
                    target_id=target_id,
                    operation_id=op_id,
                )
            )
            continue
        expected_rv, rv_error = _parse_optional_row_version(op)
        if rv_error is not None:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="invalid_row_version",
                    message=rv_error,
                    recovery_hint="请刷新最新状态或取消勾选此项。",
                    target_id=target_id,
                    operation_id=op_id,
                    current_row_version=int(plan_item.row_version),
                    current_value=_meal_plan_current_value(plan_item),
                )
            )
            continue
        if expected_rv is not None and int(plan_item.row_version) != expected_rv:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="stale_row_version",
                    message="其他成员已修改这条餐食计划，当前版本与草稿不一致。",
                    recovery_hint="可点击「应用最新状态」同步版本号，或取消勾选此项后重试。",
                    target_id=target_id,
                    operation_id=op_id,
                    expected_row_version=expected_rv,
                    current_row_version=int(plan_item.row_version),
                    current_value=_meal_plan_current_value(plan_item),
                )
            )
            continue
        if action in {"update", "delete"} and str(getattr(plan_item.status, "value", plan_item.status)) != "planned":
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="target_already_completed",
                    message="该餐食计划已完成或跳过，不能直接修改或删除。",
                    recovery_hint="请取消勾选此项后再提交。",
                    target_id=target_id,
                    operation_id=op_id,
                    current_row_version=int(plan_item.row_version),
                    current_value=_meal_plan_current_value(plan_item),
                )
            )
    return diagnostics


def _check_meal_plan_create_item(
    db: Session,
    *,
    family_id: str,
    item: dict[str, Any],
    diagnostics: list[dict[str, Any]],
    operation_id: str | None,
    locked: bool,
    foods_by_id: Mapping[str, Food] | None = None,
    recipes_by_id: Mapping[str, Recipe] | None = None,
    duplicate_by_slot: Mapping[tuple[date, MealType, str], FoodPlanItem] | None = None,
) -> None:
    raw_date = str(item.get("date") or item.get("planDate") or "").strip()
    raw_meal = str(item.get("mealType") or "").strip()
    food_id = str(item.get("foodId") or item.get("food_id") or "").strip()
    recipe_id = str(item.get("recipeId") or item.get("recipe_id") or "").strip()
    title = str(item.get("title") or "").strip()
    if food_id and not is_ref_token(food_id):
        if foods_by_id is not None:
            food = foods_by_id.get(food_id)
        else:
            food_stmt = select(Food).where(
                Food.family_id == family_id,
                Food.id == food_id,
                Food.archived_at.is_(None),
            )
            if locked:
                food_stmt = food_stmt.with_for_update().execution_options(populate_existing=True)
            food = db.scalar(food_stmt)
        if food is None:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="food_not_found",
                    message=f"引用的食物「{title or food_id}」不存在或已移除。",
                    recovery_hint="请重新选择家庭已有食物，或取消勾选此项。",
                    target_id=food_id,
                    operation_id=operation_id,
                )
            )
            return
        if not title and food.name:
            item["title"] = food.name
            title = food.name
    if recipe_id and not is_ref_token(recipe_id):
        if recipes_by_id is not None:
            recipe = recipes_by_id.get(recipe_id)
        else:
            recipe_stmt = select(Recipe).where(
                Recipe.family_id == family_id,
                Recipe.id == recipe_id,
                Recipe.archived_at.is_(None),
            )
            if locked:
                recipe_stmt = recipe_stmt.execution_options(populate_existing=True)
            recipe = db.scalar(recipe_stmt)
        if recipe is None:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="recipe_not_found",
                    message=f"引用的菜谱「{title or recipe_id}」不存在或已移除。",
                    recovery_hint="请重新选择家庭已有菜谱，或取消勾选此项。",
                    target_id=recipe_id,
                    operation_id=operation_id,
                )
            )
            return
    if not raw_date or not raw_meal or not food_id or is_ref_token(food_id):
        return
    try:
        plan_date = date.fromisoformat(raw_date)
        meal_enum = MealType(raw_meal)
    except ValueError:
        return
    if duplicate_by_slot is not None:
        duplicate = duplicate_by_slot.get((plan_date, meal_enum, food_id))
    else:
        stmt = select(FoodPlanItem).where(
            FoodPlanItem.family_id == family_id,
            FoodPlanItem.plan_date == plan_date,
            FoodPlanItem.meal_type == meal_enum,
            FoodPlanItem.food_id == food_id,
            FoodPlanItem.status == "planned",
        )
        if locked:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        duplicate = db.scalar(stmt)
    if duplicate is not None:
        meal_label = _MEAL_TYPE_LABELS.get(raw_meal, raw_meal)
        current_value = _meal_plan_current_value(duplicate)
        duplicate_label = title or str(current_value.get("label") or "")
        diagnostics.append(
            _diagnostic(
                severity="warning",
                code="duplicate_meal_plan_slot",
                message=f"{raw_date} {meal_label}已存在「{duplicate_label}」计划。",
                recovery_hint="若无需重复安排，可取消勾选此项或改排其他日期。",
                target_id=duplicate.id,
                operation_id=operation_id,
                current_row_version=int(duplicate.row_version),
                current_value=current_value,
            )
        )


def _dry_run_shopping_list(
    db: Session,
    *,
    family_id: str,
    payload: dict[str, Any],
    locked: bool,
) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    operations = payload.get("operations")
    if not isinstance(operations, list):
        return diagnostics

    bound_in_batch = {
        str(op.get("targetId") or op.get("target_id") or "").strip()
        for op in operations
        if isinstance(op, dict)
        and str(op.get("action") or "").strip() == "update"
        and isinstance(op.get("payload"), dict)
        and any(
            str(op["payload"].get(key) or "").strip()
            for key in ("ingredient_id", "ingredientId", "food_id", "foodId")
        )
    }
    bound_in_batch.discard("")

    ingredient_ids: set[str] = set()
    food_ids: set[str] = set()
    target_item_ids: set[str] = set()
    for op in operations:
        if not isinstance(op, dict):
            continue
        action = str(op.get("action") or "").strip()
        if action == "create":
            op_payload = op.get("payload") if isinstance(op.get("payload"), dict) else {}
            ing_id = str(op_payload.get("ingredient_id") or op_payload.get("ingredientId") or "").strip()
            fid = str(op_payload.get("food_id") or op_payload.get("foodId") or "").strip()
            if ing_id and not is_ref_token(ing_id):
                ingredient_ids.add(ing_id)
            elif fid and not is_ref_token(fid):
                food_ids.add(fid)
        else:
            tid = str(op.get("targetId") or op.get("target_id") or "").strip()
            if tid:
                target_item_ids.add(tid)

    # Batch-preload in strict M1 lock order: Ingredient -> Food -> ShoppingListItem (all id ASC)
    ingredients_by_id: dict[str, Ingredient] = {}
    if ingredient_ids:
        ing_stmt = (
            select(Ingredient)
            .where(
                Ingredient.family_id == family_id,
                Ingredient.id.in_(sorted(ingredient_ids)),
                Ingredient.archived_at.is_(None),
            )
            .order_by(Ingredient.id.asc())
        )
        if locked:
            ing_stmt = (
                ing_stmt.with_hint(Ingredient, "FORCE INDEX (PRIMARY)", "mysql")
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        for ing_row in db.scalars(ing_stmt):
            ingredients_by_id[ing_row.id] = ing_row

    foods_by_id: dict[str, Food] = {}
    if food_ids:
        food_stmt = (
            select(Food)
            .where(
                Food.family_id == family_id,
                Food.id.in_(sorted(food_ids)),
                Food.archived_at.is_(None),
            )
            .order_by(Food.id.asc())
        )
        if locked:
            food_stmt = (
                food_stmt.with_hint(Food, "FORCE INDEX (PRIMARY)", "mysql")
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        for food_row in db.scalars(food_stmt):
            foods_by_id[food_row.id] = food_row

    stock_summaries = (
        load_food_stock_summaries(
            db,
            family_id=family_id,
            foods=foods_by_id.values(),
            current_read=locked,
        )
        if foods_by_id
        else {}
    )

    items_by_id: dict[str, ShoppingListItem] = {}
    open_by_ingredient_id: dict[str, ShoppingListItem] = {}
    open_by_food_id: dict[str, ShoppingListItem] = {}
    existing_ing_ids = sorted(ingredients_by_id.keys())
    existing_food_ids = sorted(foods_by_id.keys())
    if locked:
        # Parent Ingredient/Food PKs are already locked above; discover open shopping item IDs
        # without cross-index OR FOR UPDATE, then lock all candidate PKs strictly in id ASC order.
        candidate_item_ids = set(target_item_ids)
        if existing_ing_ids:
            ing_item_id_stmt = select(ShoppingListItem.id).where(
                ShoppingListItem.family_id == family_id,
                ShoppingListItem.done.is_(False),
                ShoppingListItem.ingredient_id.in_(existing_ing_ids),
            )
            candidate_item_ids.update(_discover_locked_candidate_ids(db, ing_item_id_stmt))
        if existing_food_ids:
            food_item_id_stmt = select(ShoppingListItem.id).where(
                ShoppingListItem.family_id == family_id,
                ShoppingListItem.done.is_(False),
                ShoppingListItem.food_id.in_(existing_food_ids),
            )
            candidate_item_ids.update(_discover_locked_candidate_ids(db, food_item_id_stmt))
        if candidate_item_ids:
            item_stmt = (
                select(ShoppingListItem)
                .with_hint(ShoppingListItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.id.in_(sorted(candidate_item_ids)),
                )
                .order_by(ShoppingListItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            for item_row in db.scalars(item_stmt):
                items_by_id[item_row.id] = item_row
                if not item_row.done:
                    if item_row.ingredient_id:
                        open_by_ingredient_id.setdefault(item_row.ingredient_id, item_row)
                    if item_row.food_id:
                        open_by_food_id.setdefault(item_row.food_id, item_row)
    else:
        item_filters = []
        if target_item_ids:
            item_filters.append(ShoppingListItem.id.in_(sorted(target_item_ids)))
        if existing_ing_ids:
            item_filters.append(
                and_(
                    ShoppingListItem.done.is_(False),
                    ShoppingListItem.ingredient_id.in_(existing_ing_ids),
                )
            )
        if existing_food_ids:
            item_filters.append(
                and_(
                    ShoppingListItem.done.is_(False),
                    ShoppingListItem.food_id.in_(existing_food_ids),
                )
            )
        if item_filters:
            item_stmt = (
                select(ShoppingListItem)
                .where(
                    ShoppingListItem.family_id == family_id,
                    or_(*item_filters) if len(item_filters) > 1 else item_filters[0],
                )
                .order_by(ShoppingListItem.id.asc())
            )
            for item_row in db.scalars(item_stmt):
                items_by_id[item_row.id] = item_row
                if not item_row.done:
                    if item_row.ingredient_id:
                        open_by_ingredient_id.setdefault(item_row.ingredient_id, item_row)
                    if item_row.food_id:
                        open_by_food_id.setdefault(item_row.food_id, item_row)

    for op in operations:
        if not isinstance(op, dict):
            continue
        action = str(op.get("action") or "").strip()
        op_id = str(op.get("operationId") or "").strip() or None
        if action == "create":
            op_payload = op.get("payload") if isinstance(op.get("payload"), dict) else {}
            _check_shopping_create_item(
                db,
                family_id=family_id,
                item=op_payload,
                diagnostics=diagnostics,
                operation_id=op_id,
                locked=locked,
                ingredients_by_id=ingredients_by_id,
                foods_by_id=foods_by_id,
                open_by_ingredient_id=open_by_ingredient_id,
                open_by_food_id=open_by_food_id,
            )
            continue
        target_id = str(op.get("targetId") or op.get("target_id") or "").strip()
        if not target_id:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="missing_target_id",
                    message="购物清单修改项缺少目标项 ID。",
                    recovery_hint="请重新生成草稿或取消勾选此项。",
                    operation_id=op_id,
                )
            )
            continue
        item_row = items_by_id.get(target_id)
        if item_row is None:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="target_not_found",
                    message="目标待买项已不存在或已被删除。",
                    recovery_hint="请取消勾选此项后再提交。",
                    target_id=target_id,
                    operation_id=op_id,
                )
            )
            continue
        if action == "set_done":
            op_payload = op.get("payload") if isinstance(op.get("payload"), dict) else {}
            if op_payload.get("done") is True and (
                item_row.ingredient_id is not None
                or item_row.food_id is not None
                or target_id in bound_in_batch
            ):
                diagnostics.append(
                    _diagnostic(
                        severity="error",
                        code="shopping_completion_requires_inventory_intake",
                        message="完成采购并入库请改由统一入库草稿处理，不能通过购物清单草稿直接标记买到。",
                        recovery_hint="请取消勾选此项，或改用统一入库流程更新采购状态和库存。",
                        target_id=target_id,
                        operation_id=op_id,
                    )
                )
                continue
        expected_rv, rv_error = _parse_optional_row_version(op)
        if rv_error is not None:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="invalid_row_version",
                    message=rv_error,
                    recovery_hint="请刷新最新状态或取消勾选此项。",
                    target_id=target_id,
                    operation_id=op_id,
                    current_row_version=int(item_row.row_version),
                    current_value=_shopping_item_current_value(item_row),
                )
            )
            continue
        if expected_rv is not None and int(item_row.row_version) != expected_rv:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="stale_row_version",
                    message=f"待买项「{item_row.title}」已被其他成员更新，版本号已变化。",
                    recovery_hint="可点击「应用最新状态」同步版本号，或取消勾选此项后重试。",
                    target_id=target_id,
                    operation_id=op_id,
                    expected_row_version=expected_rv,
                    current_row_version=int(item_row.row_version),
                    current_value=_shopping_item_current_value(item_row),
                )
            )
    return diagnostics


def _check_shopping_create_item(
    db: Session,
    *,
    family_id: str,
    item: dict[str, Any],
    diagnostics: list[dict[str, Any]],
    operation_id: str | None,
    locked: bool,
    ingredients_by_id: Mapping[str, Ingredient] | None = None,
    foods_by_id: Mapping[str, Food] | None = None,
    open_by_ingredient_id: Mapping[str, ShoppingListItem] | None = None,
    open_by_food_id: Mapping[str, ShoppingListItem] | None = None,
) -> None:
    ingredient_id = str(item.get("ingredient_id") or item.get("ingredientId") or "").strip()
    food_id = str(item.get("food_id") or item.get("foodId") or "").strip()
    title = str(item.get("title") or item.get("display_label") or "").strip()
    if ingredient_id and not is_ref_token(ingredient_id):
        if ingredients_by_id is not None:
            ing = ingredients_by_id.get(ingredient_id)
        else:
            ing_stmt = select(Ingredient).where(
                Ingredient.family_id == family_id,
                Ingredient.id == ingredient_id,
                Ingredient.archived_at.is_(None),
            )
            if locked:
                ing_stmt = ing_stmt.with_for_update().execution_options(populate_existing=True)
            ing = db.scalar(ing_stmt)
        if ing is None:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="ingredient_not_found",
                    message=f"引用的食材「{title or ingredient_id}」不存在或已移除。",
                    recovery_hint="请重新选择已有食材或取消勾选此项。",
                    target_id=ingredient_id,
                    operation_id=operation_id,
                )
            )
            return
        if open_by_ingredient_id is not None:
            existing = open_by_ingredient_id.get(ingredient_id)
        else:
            stmt = select(ShoppingListItem).where(
                ShoppingListItem.family_id == family_id,
                ShoppingListItem.ingredient_id == ingredient_id,
                ShoppingListItem.done.is_(False),
            )
            if locked:
                stmt = stmt.with_for_update().execution_options(populate_existing=True)
            existing = db.scalar(stmt)
        if existing is not None:
            diagnostics.append(
                _diagnostic(
                    severity="warning",
                    code="already_in_shopping_list",
                    message=f"待买清单已有「{existing.title}」，确认时将自动合并数量。",
                    recovery_hint="如需避免合并，可取消勾选或修改数量。",
                    target_id=existing.id,
                    operation_id=operation_id,
                    current_row_version=int(existing.row_version),
                    current_value=_shopping_item_current_value(existing),
                )
            )
    elif food_id and not is_ref_token(food_id):
        if foods_by_id is not None:
            food = foods_by_id.get(food_id)
        else:
            food_stmt = select(Food).where(
                Food.family_id == family_id,
                Food.id == food_id,
                Food.archived_at.is_(None),
            )
            if locked:
                food_stmt = food_stmt.with_for_update().execution_options(populate_existing=True)
            food = db.scalar(food_stmt)
        if food is None:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="food_not_found",
                    message=f"引用的食物「{title or food_id}」不存在或已移除。",
                    recovery_hint="请重新选择已有食物或取消勾选此项。",
                    target_id=food_id,
                    operation_id=operation_id,
                )
            )
            return
        if open_by_food_id is not None:
            existing = open_by_food_id.get(food_id)
        else:
            stmt = select(ShoppingListItem).where(
                ShoppingListItem.family_id == family_id,
                ShoppingListItem.food_id == food_id,
                ShoppingListItem.done.is_(False),
            )
            if locked:
                stmt = stmt.with_for_update().execution_options(populate_existing=True)
            existing = db.scalar(stmt)
        if existing is not None:
            diagnostics.append(
                _diagnostic(
                    severity="warning",
                    code="already_in_shopping_list",
                    message=f"待买清单已有「{existing.title}」，确认时将自动合并数量。",
                    recovery_hint="如需避免合并，可取消勾选或修改数量。",
                    target_id=existing.id,
                    operation_id=operation_id,
                    current_row_version=int(existing.row_version),
                    current_value=_shopping_item_current_value(existing),
                )
            )


def collect_upstream_food_intakes(
    payloads: list[tuple[str, dict[str, Any]]],
) -> dict[str, list[tuple[Decimal, str]]]:
    """Collect planned food stock additions from upstream `inventory_intake` payloads (concrete foodId only)."""
    intakes: dict[str, list[tuple[Decimal, str]]] = {}
    for draft_type, payload in payloads:
        if draft_type != "inventory_intake" or not isinstance(payload, dict):
            continue
        items = payload.get("items") if isinstance(payload.get("items"), list) else []
        for item in items:
            if not isinstance(item, dict):
                continue
            if str(item.get("targetKind") or "").strip() != "food":
                continue
            if str(item.get("action") or "").strip() not in {"stock_only", "complete_and_stock"}:
                continue
            target_id = str(item.get("targetId") or "").strip()
            if not target_id or is_ref_token(target_id):
                continue
            raw_qty = item.get("enteredQuantity")
            unit = str(item.get("enteredUnit") or "").strip()
            if raw_qty is None or not unit:
                continue
            try:
                qty = Decimal(str(raw_qty))
            except (InvalidOperation, TypeError, ValueError):
                continue
            if qty.is_finite() and qty > 0:
                intakes.setdefault(target_id, []).append((qty, unit))
    return intakes


def _meal_log_uses_upstream_food_intake(
    payload: Mapping[str, Any],
    upstream_food_intakes: Mapping[str, list[tuple[Decimal, str]]] | None,
) -> bool:
    if not upstream_food_intakes:
        return False
    inner = payload.get("payload") if isinstance(payload.get("payload"), Mapping) else None
    if not isinstance(inner, Mapping):
        return False
    foods = inner.get("foods") if isinstance(inner.get("foods"), list) else []
    for entry in foods:
        if not isinstance(entry, Mapping) or entry.get("deductStock") is not True:
            continue
        fid = str(entry.get("foodId") or entry.get("food_id") or "").strip()
        if fid and not is_ref_token(fid) and fid in upstream_food_intakes:
            return True
    return False


_READY_LIKE_FOOD_TYPE_VALUES = frozenset(
    {FoodType.READY_MADE.value, FoodType.INSTANT.value, FoodType.PACKAGED.value}
)


def _extract_deferred_food_producer_payload(
    food_id_token: str,
    deferred_producer_payloads: Mapping[str, Mapping[str, Any]] | None,
) -> Mapping[str, Any] | None:
    if not deferred_producer_payloads or not is_ref_token(food_id_token):
        return None
    try:
        ref_key, _attr = parse_ref_token(food_id_token)
    except ValueError:
        return None
    producer = deferred_producer_payloads.get(ref_key)
    if not isinstance(producer, Mapping):
        return None
    if str(producer.get("draftType") or "").strip() not in {"", "food_profile"}:
        return None
    inner = producer.get("payload")
    return inner if isinstance(inner, Mapping) else None


def _format_positive_decimal_text(raw: Any, *, default: str = "1") -> str:
    try:
        parsed = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError):
        return default
    if not parsed.is_finite() or parsed <= 0:
        return default
    return format(parsed.normalize(), "f")


def _dry_run_meal_log(
    db: Session,
    *,
    family_id: str,
    payload: dict[str, Any],
    locked: bool,
    upstream_food_intakes: Mapping[str, list[tuple[Decimal, str]]] | None = None,
    deferred_producer_payloads: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    action = str(payload.get("action") or "").strip()
    if action != "create":
        diagnostics.append(
            _diagnostic(
                severity="error",
                code="unsupported_changeset_action",
                message="组合变更集仅支持新建餐食记录（action=create），更新或评分请发起独立草稿。",
                recovery_hint="请取消勾选此项并单独发起更新或评分草稿。",
            )
        )
        return diagnostics
    inner = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    raw_date = str(inner.get("date") or "").strip()
    raw_meal_type = str(inner.get("mealType") or "").strip()
    parsed_date: date | None = None
    parsed_meal_type: MealType | None = None
    try:
        parsed_date = date.fromisoformat(raw_date)
    except ValueError:
        diagnostics.append(
            _diagnostic(
                severity="error",
                code="invalid_date",
                message="餐食记录日期格式不正确，需为 YYYY-MM-DD。",
                recovery_hint="请修正日期后再提交。",
            )
        )
    try:
        parsed_meal_type = MealType(raw_meal_type)
    except ValueError:
        diagnostics.append(
            _diagnostic(
                severity="error",
                code="invalid_meal_type",
                message="餐别无效，仅支持早餐、午餐、晚餐或加餐。",
                recovery_hint="请选择有效餐别后再提交。",
            )
        )

    participant_ids = [
        str(uid).strip()
        for uid in (inner.get("participantUserIds") or [])
        if str(uid).strip()
    ]
    if participant_ids:
        active_members = set(
            db.scalars(
                select(Membership.user_id).where(
                    Membership.family_id == family_id,
                    Membership.user_id.in_(sorted(set(participant_ids))),
                    Membership.status == MembershipStatus.ACTIVE,
                )
            )
        )
        invalid_members = sorted(set(participant_ids) - active_members)
        if invalid_members:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="invalid_participant",
                    message="参与用餐的家庭成员不存在或已失效。",
                    recovery_hint="请重新核对参与家人后再提交。",
                )
            )

    foods = inner.get("foods") if isinstance(inner.get("foods"), list) else []
    if not foods:
        diagnostics.append(
            _diagnostic(
                severity="error",
                code="empty_foods",
                message="餐食记录至少需要包含一项食物。",
                recovery_hint="请补充食物后再提交。",
            )
        )
        return diagnostics

    concrete_food_ids: set[str] = set()
    has_ref_food = False
    for entry in foods:
        if not isinstance(entry, dict):
            continue
        fid = str(entry.get("foodId") or entry.get("food_id") or "").strip()
        if not fid:
            continue
        if is_ref_token(fid):
            has_ref_food = True
        else:
            concrete_food_ids.add(fid)

    foods_by_id: dict[str, Food] = {}
    if concrete_food_ids:
        food_stmt = (
            select(Food)
            .where(
                Food.family_id == family_id,
                Food.id.in_(sorted(concrete_food_ids)),
            )
            .order_by(Food.id.asc())
        )
        if locked:
            food_stmt = (
                food_stmt.with_hint(Food, "FORCE INDEX (PRIMARY)", "mysql")
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        for food_row in db.scalars(food_stmt):
            foods_by_id[food_row.id] = food_row

    stock_summaries = (
        load_food_stock_summaries(
            db,
            family_id=family_id,
            foods=foods_by_id.values(),
            current_read=locked,
        )
        if foods_by_id
        else {}
    )

    for entry in foods:
        if not isinstance(entry, dict):
            continue
        fid = str(entry.get("foodId") or entry.get("food_id") or "").strip()
        if not fid:
            continue
        if is_ref_token(fid):
            if entry.get("deductStock") is True:
                producer_inner = _extract_deferred_food_producer_payload(fid, deferred_producer_payloads)
                producer_name = str(
                    (producer_inner or {}).get("name")
                    or entry.get("name")
                    or "前置新建食物"
                ).strip()
                producer_type = str((producer_inner or {}).get("type") or "").strip()
                if producer_type and producer_type not in _READY_LIKE_FOOD_TYPE_VALUES:
                    diagnostics.append(
                        _diagnostic(
                            severity="error",
                            code="food_stock_not_managed",
                            message=f"{producer_name} 不是成品、速食或包装食品，不支持随记餐扣减库存。",
                            recovery_hint="请取消勾选该食物的库存扣减。",
                            target_id=fid,
                        )
                    )
                    continue
                raw_stock_qty = entry.get("stockQuantity")
                if raw_stock_qty in (None, ""):
                    raw_stock_qty = entry.get("servings", 1)
                try:
                    stock_qty = Decimal(str(raw_stock_qty))
                except (InvalidOperation, TypeError, ValueError):
                    stock_qty = Decimal("0")
                if not stock_qty.is_finite() or stock_qty <= 0:
                    diagnostics.append(
                        _diagnostic(
                            severity="error",
                            code="invalid_stock_quantity",
                            message=f"{producer_name} 的扣减数量必须大于 0。",
                            recovery_hint="请修改扣减数量或取消勾选库存扣减。",
                            target_id=fid,
                        )
                    )
            continue
        food_row = foods_by_id.get(fid)
        if food_row is None:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="food_not_found",
                    message=f"餐食记录引用的食物（{entry.get('name') or fid}）不存在或不属于当前家庭。",
                    recovery_hint="请重新选择已有食物或取消勾选此项。",
                    target_id=fid,
                )
            )
            continue
        if food_row.archived_at is not None:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="food_archived",
                    message=f"食物「{food_row.name}」已归档，请先恢复后再记录用餐。",
                    recovery_hint="请先恢复该食物或取消勾选此项。",
                    target_id=fid,
                )
            )
            continue
        if not str(entry.get("name") or "").strip() and food_row.name:
            entry["name"] = food_row.name
        if entry.get("deductStock") is True:
            if not is_food_stock_managed(food_row):
                diagnostics.append(
                    _diagnostic(
                        severity="error",
                        code="food_stock_not_managed",
                        message=f"{food_row.name} 不是成品、速食或包装食品，不支持随记餐扣减库存。",
                        recovery_hint="请取消勾选该食物的库存扣减。",
                        target_id=fid,
                    )
                )
                continue
            effective_unit = food_canonical_unit(food_row)
            if not effective_unit:
                diagnostics.append(
                    _diagnostic(
                        severity="error",
                        code="food_stock_unit_missing",
                        message=f"{food_row.name} 缺少默认单位，无法扣减库存。",
                        recovery_hint="请先维护该食物的默认单位，或取消勾选库存扣减。",
                        target_id=fid,
                    )
                )
                continue
            if not str(entry.get("stockUnit") or "").strip():
                entry["stockUnit"] = effective_unit
            requested_unit = normalize_unit_label(str(entry.get("stockUnit") or "")) or effective_unit
            raw_stock_qty = entry.get("stockQuantity")
            if raw_stock_qty in (None, ""):
                raw_stock_qty = entry.get("servings", 1)
            try:
                stock_qty = Decimal(str(raw_stock_qty))
            except (InvalidOperation, TypeError, ValueError):
                stock_qty = Decimal("0")
            if not stock_qty.is_finite() or stock_qty <= 0:
                diagnostics.append(
                    _diagnostic(
                        severity="error",
                        code="invalid_stock_quantity",
                        message=f"{food_row.name} 的扣减数量必须大于 0。",
                        recovery_hint="请修改扣减数量或取消勾选库存扣减。",
                        target_id=fid,
                    )
                )
                continue
            try:
                ratio = resolve_ratio_to_default(
                    effective_unit,
                    food_row.unit_conversions or [],
                    requested_unit,
                )
            except UnitConversionError as exc:
                diagnostics.append(
                    _diagnostic(
                        severity="error",
                        code="invalid_stock_unit",
                        message=f"{food_row.name}：{exc}",
                        recovery_hint="请改为默认单位或已配置的换算单位。",
                        target_id=fid,
                    )
                )
                continue
            deduct_in_default = stock_qty * ratio
            stock_summary = stock_summaries.get(food_row.id)
            available_in_default = quantize_quantity(
                (stock_summary.total_quantity if stock_summary is not None else None) or Decimal("0")
            )
            for up_qty, up_unit in (upstream_food_intakes or {}).get(food_row.id, ()):
                try:
                    up_ratio = resolve_ratio_to_default(
                        effective_unit,
                        food_row.unit_conversions or [],
                        up_unit,
                    )
                    available_in_default += up_qty * up_ratio
                except UnitConversionError:
                    continue
            if deduct_in_default > available_in_default:
                diagnostics.append(
                    _diagnostic(
                        severity="error",
                        code="insufficient_stock",
                        message=f"{food_row.name} 当前及本次入库后可用库存不足以扣减 {stock_qty}{requested_unit}。",
                        recovery_hint="请调小扣减数量、先补充入库或取消勾选库存扣减。",
                        target_id=fid,
                    )
                )

    raw_plan_id = str(inner.get("planItemId") or inner.get("plan_item_id") or "").strip()
    if raw_plan_id and not is_ref_token(raw_plan_id):
        plan_stmt = select(FoodPlanItem).where(
            FoodPlanItem.family_id == family_id,
            FoodPlanItem.id == raw_plan_id,
        )
        if locked:
            plan_stmt = (
                plan_stmt.with_hint(FoodPlanItem, "FORCE INDEX (PRIMARY)", "mysql")
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        plan_row = db.scalar(plan_stmt)
        if plan_row is None:
            diagnostics.append(
                _diagnostic(
                    severity="error",
                    code="target_not_found",
                    message="关联的餐食计划项不存在或已被删除。",
                    recovery_hint="请取消勾选此项或重新生成草稿。",
                    target_id=raw_plan_id,
                )
            )
        else:
            if plan_row.status != "planned" or plan_row.meal_log_id is not None:
                diagnostics.append(
                    _diagnostic(
                        severity="error",
                        code="plan_item_not_planned",
                        message="关联的餐食计划项已完成或状态已变化。",
                        recovery_hint="请取消勾选此项或刷新后重试。",
                        target_id=raw_plan_id,
                        current_row_version=int(plan_row.row_version),
                        current_value=_meal_plan_current_value(plan_row),
                    )
                )
            raw_expected_rv = inner.get("expectedPlanItemRowVersion")
            if isinstance(raw_expected_rv, int) and not isinstance(raw_expected_rv, bool):
                if int(plan_row.row_version) != raw_expected_rv:
                    diagnostics.append(
                        _diagnostic(
                            severity="error",
                            code="stale_row_version",
                            message="关联的餐食计划项已被更新，版本号已变化。",
                            recovery_hint="请刷新后重新生成草稿或取消勾选此项。",
                            target_id=raw_plan_id,
                            expected_row_version=raw_expected_rv,
                            current_row_version=int(plan_row.row_version),
                            current_value=_meal_plan_current_value(plan_row),
                        )
                    )
            if (parsed_date is not None and plan_row.plan_date != parsed_date) or (
                parsed_meal_type is not None and plan_row.meal_type != parsed_meal_type
            ):
                diagnostics.append(
                    _diagnostic(
                        severity="error",
                        code="food_plan_slot_mismatch",
                        message="关联计划项的日期或餐别与餐食记录不一致。",
                        recovery_hint="请调整日期餐别与计划保持一致，或取消勾选此项。",
                        target_id=raw_plan_id,
                    )
                )
            if not has_ref_food and plan_row.food_id not in concrete_food_ids:
                diagnostics.append(
                    _diagnostic(
                        severity="error",
                        code="food_plan_food_not_selected",
                        message="关联计划项对应的食物不在本次餐食记录的食物列表中。",
                        recovery_hint="请核对食物项或取消勾选此项。",
                        target_id=raw_plan_id,
                    )
                )
    return diagnostics


def _default_deferred_schema_version(draft_type: str, payload: dict[str, Any]) -> str:
    return default_draft_schema_version(draft_type, payload)


def _canonicalize_deferred_payload_aliases(
    draft_type: str,
    payload: dict[str, Any],
    *,
    user_id: str | None = None,
    deferred_producer_payloads: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Canonicalize legacy snake_case FK aliases and input-only fields before strict Pydantic envelope validation."""
    cloned = copy.deepcopy(payload)
    if not str(cloned.get("draftType") or "").strip():
        cloned["draftType"] = draft_type
    if not str(cloned.get("schemaVersion") or "").strip():
        cloned["schemaVersion"] = _default_deferred_schema_version(draft_type, cloned)
    if draft_type in {"meal_plan", "shopping_list", "ingredient_profile"} and isinstance(cloned.get("operations"), list):
        existing_op_ids: set[str] = set()
        for op in cloned["operations"]:
            if not isinstance(op, dict):
                continue
            if "operation_id" in op:
                if not str(op.get("operationId") or "").strip():
                    op["operationId"] = op["operation_id"]
                op.pop("operation_id", None)
            raw_op_id = str(op.get("operationId") or "").strip()
            if raw_op_id:
                op["operationId"] = raw_op_id
                existing_op_ids.add(raw_op_id)
        next_op_seq = 1
        for op in cloned["operations"]:
            if not isinstance(op, dict):
                continue
            if not str(op.get("operationId") or "").strip():
                while f"op-{next_op_seq}" in existing_op_ids:
                    next_op_seq += 1
                generated_id = f"op-{next_op_seq}"
                op["operationId"] = generated_id
                existing_op_ids.add(generated_id)
                next_op_seq += 1
    if draft_type == "meal_plan":
        def _norm_mp_entry(entry: Any) -> None:
            if not isinstance(entry, dict):
                return
            if "food_id" in entry:
                if not entry.get("foodId"):
                    entry["foodId"] = entry["food_id"]
                entry.pop("food_id", None)
            if "recipe_id" in entry:
                if not entry.get("recipeId"):
                    entry["recipeId"] = entry["recipe_id"]
                entry.pop("recipe_id", None)

        if isinstance(cloned.get("operations"), list):
            for op in cloned["operations"]:
                if isinstance(op, dict) and isinstance(op.get("payload"), dict):
                    _norm_mp_entry(op["payload"])
    elif draft_type == "shopping_list":
        _SHOP_ALIAS_MAP = (
            ("ingredient_id", "ingredientId"),
            ("food_id", "foodId"),
            ("quantity_mode", "quantityMode"),
            ("display_label", "displayLabel"),
        )

        def _norm_shop_entry(entry: Any) -> None:
            if not isinstance(entry, dict):
                return
            for snake, camel in _SHOP_ALIAS_MAP:
                if snake in entry:
                    if camel not in entry or entry[camel] is None:
                        entry[camel] = entry[snake]
                    entry.pop(snake, None)

        if isinstance(cloned.get("operations"), list):
            for op in cloned["operations"]:
                if isinstance(op, dict) and isinstance(op.get("payload"), dict):
                    _norm_shop_entry(op["payload"])
    elif draft_type == "meal_log":
        inner = cloned.get("payload")
        if isinstance(inner, dict):
            if "plan_item_id" in inner:
                if not inner.get("planItemId"):
                    inner["planItemId"] = inner["plan_item_id"]
                inner.pop("plan_item_id", None)
            if "expected_plan_item_row_version" in inner:
                if inner.get("expectedPlanItemRowVersion") is None:
                    inner["expectedPlanItemRowVersion"] = inner["expected_plan_item_row_version"]
                inner.pop("expected_plan_item_row_version", None)
            if "participant_user_ids" in inner:
                if not inner.get("participantUserIds"):
                    inner["participantUserIds"] = inner["participant_user_ids"]
                inner.pop("participant_user_ids", None)
            if "media_ids" in inner:
                if not inner.get("mediaIds"):
                    inner["mediaIds"] = inner["media_ids"]
                inner.pop("media_ids", None)
            if "sync_to_plan" in inner:
                if "syncToPlan" not in inner or inner.get("syncToPlan") is None:
                    inner["syncToPlan"] = inner["sync_to_plan"]
                inner.pop("sync_to_plan", None)
            if not inner.get("participantUserIds") and user_id and str(user_id).strip():
                inner["participantUserIds"] = [str(user_id).strip()]
            if inner.get("notes") is None:
                inner["notes"] = ""
            if inner.get("mood") is None:
                inner["mood"] = ""
            if inner.get("mediaIds") is None:
                inner["mediaIds"] = []
            plan_ref = str(inner.get("planItemId") or "").strip()
            if plan_ref:
                inner["syncToPlan"] = False
            elif inner.get("syncToPlan") is None:
                inner["syncToPlan"] = True
            foods_list = inner.get("foods")
            if isinstance(foods_list, list):
                for entry in foods_list:
                    if not isinstance(entry, dict):
                        continue
                    if "food_id" in entry:
                        if not entry.get("foodId"):
                            entry["foodId"] = entry["food_id"]
                        entry.pop("food_id", None)
                    if entry.get("name") is None:
                        entry["name"] = ""
                    if entry.get("servings") is None:
                        entry["servings"] = 1
                    if entry.get("note") is None:
                        entry["note"] = ""
                    if entry.get("deductStock") is None:
                        entry["deductStock"] = False
                    # Strip blank UI/projection fields; preserve non-empty OCC conversion
                    # baselines (stockDefaultUnit / stockConversionRatio) when present.
                    for opt_key in (
                        "foodType",
                        "stockCurrentQuantity",
                        "stockAfterQuantity",
                        "stockDefaultUnit",
                        "stockConversionRatio",
                    ):
                        raw_val = entry.get(opt_key)
                        if raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
                            entry.pop(opt_key, None)
                    has_occ_baseline = bool(
                        str(entry.get("stockDefaultUnit") or "").strip()
                        or str(entry.get("stockConversionRatio") or "").strip()
                    )
                    if not has_occ_baseline:
                        # Pure input-envelope item (or deferred $ref item): strip server-only
                        # display projections so strict MealLogInputDraftModel passes cleanly.
                        entry.pop("foodType", None)
                        entry.pop("stockCurrentQuantity", None)
                        entry.pop("stockAfterQuantity", None)
                    if entry.get("deductStock") is True:
                        raw_stock_qty = entry.get("stockQuantity")
                        if raw_stock_qty is None or (isinstance(raw_stock_qty, str) and not raw_stock_qty.strip()):
                            entry["stockQuantity"] = _format_positive_decimal_text(entry.get("servings", 1))
                        elif isinstance(raw_stock_qty, (int, float)) and not isinstance(raw_stock_qty, bool):
                            entry["stockQuantity"] = _format_positive_decimal_text(raw_stock_qty, default=str(raw_stock_qty))
                        raw_stock_unit = entry.get("stockUnit")
                        if raw_stock_unit is None or (isinstance(raw_stock_unit, str) and not raw_stock_unit.strip()):
                            fid = str(entry.get("foodId") or "").strip()
                            producer_inner = _extract_deferred_food_producer_payload(fid, deferred_producer_payloads)
                            producer_unit = str(
                                (producer_inner or {}).get("defaultUnit")
                                or (producer_inner or {}).get("default_unit")
                                or ""
                            ).strip()
                            if producer_unit:
                                entry["stockUnit"] = producer_unit
                            else:
                                entry.pop("stockUnit", None)
                    else:
                        entry.pop("stockQuantity", None)
                        entry.pop("stockUnit", None)
                        entry.pop("stockDefaultUnit", None)
                        entry.pop("stockConversionRatio", None)
    elif draft_type == "inventory_intake":
        if not str(cloned.get("clientRequestId") or "").strip():
            cloned["clientRequestId"] = create_id("ai-inventory-intake")
        if not str(cloned.get("intakeDateSource") or "").strip():
            cloned["intakeDateSource"] = "family_today"
        elif cloned["intakeDateSource"] == "user":
            cloned["intakeDateSource"] = "user_explicit"
        elif cloned["intakeDateSource"] == "family_business_date":
            cloned["intakeDateSource"] = "family_today"
        if not isinstance(cloned.get("ignoredItems"), list):
            cloned["ignoredItems"] = []
        if isinstance(cloned.get("items"), list):
            for idx, item in enumerate(cloned["items"], start=1):
                if not isinstance(item, dict):
                    continue
                if not str(item.get("lineId") or "").strip():
                    item["lineId"] = f"line-{idx}"
                if not str(item.get("sourceLineId") or "").strip():
                    item["sourceLineId"] = item["lineId"]
                if not str(item.get("sourceText") or "").strip():
                    item["sourceText"] = str(item.get("title") or item["lineId"])
                if isinstance(item.get("packageConversion"), dict):
                    conv = item["packageConversion"]
                    conv.pop("sourceUnit", None)
                    raw_ratio = conv.get("ratio")
                    if raw_ratio is None or str(raw_ratio).strip() == "":
                        raw_source = conv.get("sourceQuantity")
                        raw_target = conv.get("targetQuantity")
                        if (
                            raw_source is not None
                            and str(raw_source).strip() != ""
                            and raw_target is not None
                            and str(raw_target).strip() != ""
                        ):
                            try:
                                source_qty = Decimal(str(raw_source))
                                target_qty = Decimal(str(raw_target))
                                if (
                                    source_qty.is_finite()
                                    and target_qty.is_finite()
                                    and source_qty > 0
                                    and target_qty > 0
                                ):
                                    conv["ratio"] = format((target_qty / source_qty).normalize(), "f")
                            except (InvalidOperation, TypeError, ValueError):
                                pass
    return cloned


def run_draft_dry_run(
    db: Session,
    *,
    family_id: str,
    user_id: str | None,
    conversation_id: str,
    draft_type: str,
    payload: dict[str, Any],
    phase: str = "proposal",
    locked: bool = False,
    allow_deferred_refs: bool = False,
    deferred_producers: Mapping[str, str] | None = None,
    deferred_producer_payloads: Mapping[str, Mapping[str, Any]] | None = None,
    upstream_food_intakes: Mapping[str, list[tuple[Decimal, str]]] | None = None,
) -> DryRunResult:
    needs_deferred_meal_log_intake = (
        allow_deferred_refs
        and draft_type == "meal_log"
        and isinstance(payload, dict)
        and _meal_log_uses_upstream_food_intake(payload, upstream_food_intakes)
    )
    if allow_deferred_refs and isinstance(payload, dict) and (
        has_payload_refs(payload) or needs_deferred_meal_log_intake
    ):
        diagnostics: list[dict[str, Any]] = []
        canonical_payload = _canonicalize_deferred_payload_aliases(
            draft_type,
            payload,
            user_id=user_id,
            deferred_producer_payloads=deferred_producer_payloads,
        )
        try:
            validate_draft_input_envelope(draft_type, canonical_payload)
        except ValueError as input_exc:
            # Persisted/frontend-edited approval payloads carry output-envelope fields
            # (e.g. expectedIngredientRowVersion / before) that are valid under the output SSOT.
            try:
                validate_draft_envelope(draft_type, canonical_payload)
            except ValueError:
                return DryRunResult(
                    status="error",
                    normalized_payload=copy.deepcopy(canonical_payload),
                    diagnostics=[
                        _diagnostic(
                            severity="error",
                            code="validation_error",
                            message=str(input_exc) or "草稿结构校验未通过",
                            recovery_hint="请修正该项字段结构或取消勾选后再试。",
                        )
                    ],
                )
        occurrences = extract_payload_refs(draft_type, canonical_payload)
        producers = dict(deferred_producers or {})
        producer_payloads = dict(deferred_producer_payloads or {})
        for occ in occurrences:
            if occ.syntax_error:
                diagnostics.append(
                    _diagnostic(
                        severity="error",
                        code="invalid_ref_syntax",
                        message=f"字段 {occ.path} 引用语法无效：{occ.syntax_error}",
                        recovery_hint="请修正 $ref 引用语法或取消勾选此项。",
                        target_id=occ.token,
                    )
                )
                continue
            if occ.allowed_producer_types is None:
                diagnostics.append(
                    _diagnostic(
                        severity="error",
                        code="unsupported_ref_field",
                        message=f"字段 {occ.path} 不支持临时引用「{occ.token}」。",
                        recovery_hint="请替换为真实实体 ID 或取消勾选此项。",
                        target_id=occ.token,
                    )
                )
                continue
            assert occ.ref_key is not None
            producer_type = producers.get(occ.ref_key)
            if producer_type is None:
                diagnostics.append(
                    _diagnostic(
                        severity="warning",
                        code="unresolved_ref_pending",
                        message=f"引用的前置草稿「{occ.ref_key}」尚未暂存，请在提交前补齐。",
                        recovery_hint=f"请先暂存 tempRefKey=\"{occ.ref_key}\" 的前置草稿后再提交。",
                        target_id=occ.ref_key,
                    )
                )
            else:
                mismatch = validate_ref_occurrence_against_producer(
                    occ,
                    producer_draft_type=producer_type,
                    producer_payload=producer_payloads.get(occ.ref_key),
                )
                if mismatch is not None:
                    err_code, err_msg = mismatch
                    diagnostics.append(
                        _diagnostic(
                            severity="error",
                            code=err_code,
                            message=err_msg,
                            recovery_hint="请核对前置草稿类型及引用属性后缀或取消勾选此项。",
                            target_id=occ.ref_key,
                        )
                    )
        normalized_copy = copy.deepcopy(canonical_payload)
        if draft_type == "meal_plan":
            diagnostics.extend(_dry_run_meal_plan(db, family_id=family_id, payload=normalized_copy, locked=locked))
        elif draft_type == "meal_log":
            diagnostics.extend(
                _dry_run_meal_log(
                    db,
                    family_id=family_id,
                    payload=normalized_copy,
                    locked=locked,
                    upstream_food_intakes=upstream_food_intakes,
                    deferred_producer_payloads=producer_payloads,
                )
            )
        elif draft_type == "shopping_list":
            diagnostics.extend(_dry_run_shopping_list(db, family_id=family_id, payload=normalized_copy, locked=locked))
        elif draft_type == "ingredient_profile":
            diagnostics.extend(
                _dry_run_ingredient_profile(db, family_id=family_id, payload=normalized_copy, locked=locked)
            )
        elif (
            phase == "proposal"
            and draft_type == "recipe"
            and normalized_copy.get("action") == "update"
            and isinstance(normalized_copy.get("payload"), dict)
            and isinstance(normalized_copy["payload"].get("steps"), list)
        ):
            raw_target_id = str(normalized_copy.get("targetId") or normalized_copy.get("target_id") or "").strip()
            if raw_target_id and not raw_target_id.startswith("$ref:"):
                from app.services.ai_contracts.draft_validation.recipes import backfill_recipe_update_step_images

                target_recipe = db.scalar(
                    select(Recipe)
                    .options(selectinload(Recipe.steps))
                    .where(
                        Recipe.family_id == family_id,
                        Recipe.id == raw_target_id,
                        Recipe.archived_at.is_(None),
                    )
                )
                if target_recipe is not None:
                    normalized_copy["payload"]["steps"] = backfill_recipe_update_step_images(
                        db,
                        family_id=family_id,
                        recipe=target_recipe,
                        raw_steps=normalized_copy["payload"]["steps"],
                    )
        if any(item.get("severity") == "error" for item in diagnostics):
            status = "error"
        elif any(item.get("severity") == "warning" for item in diagnostics):
            status = "warning"
        else:
            status = "valid"
        return DryRunResult(status=status, normalized_payload=normalized_copy, diagnostics=diagnostics)

    try:
        normalized = normalize_ai_draft_payload(
            db,
            draft_type=draft_type,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            payload=copy.deepcopy(payload),
            phase=phase,
        )
    except (ValueError, AIConflictError) as exc:
        code = str(getattr(exc, "code", "") or "validation_error")
        return DryRunResult(
            status="error",
            normalized_payload=copy.deepcopy(payload) if isinstance(payload, dict) else {},
            diagnostics=[
                _diagnostic(
                    severity="error",
                    code=code,
                    message=str(exc) or "草稿校验未通过",
                    recovery_hint=str(getattr(exc, "recovery_hint", "") or "请修正该项内容或取消勾选后再试。"),
                )
            ],
        )

    diagnostics = []
    if draft_type == "meal_plan":
        diagnostics = _dry_run_meal_plan(db, family_id=family_id, payload=normalized, locked=locked)
    elif draft_type == "meal_log":
        diagnostics = _dry_run_meal_log(
            db,
            family_id=family_id,
            payload=normalized,
            locked=locked,
            upstream_food_intakes=upstream_food_intakes,
        )
    elif draft_type == "shopping_list":
        diagnostics = _dry_run_shopping_list(db, family_id=family_id, payload=normalized, locked=locked)
    elif draft_type == "ingredient_profile":
        diagnostics = _dry_run_ingredient_profile(db, family_id=family_id, payload=normalized, locked=locked)

    if any(item.get("severity") == "error" for item in diagnostics):
        status = "error"
    elif any(item.get("severity") == "warning" for item in diagnostics):
        status = "warning"
    else:
        status = "valid"
    return DryRunResult(status=status, normalized_payload=normalized, diagnostics=diagnostics)
