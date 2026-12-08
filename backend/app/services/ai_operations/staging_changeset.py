"""Staging Changeset service & deterministic Dry-Run validator (Spec §7.2, PR-H2-02).

First wave (`bundle_kind = "plan_and_shopping"`) supports staging multiple
`meal_plan` and `shopping_list` drafts inside one run without halting the
model loop, running live Dry-Run diagnostics on each staged/updated item, and
packaging them into a single unified `AIApprovalRequest(changeset_id=...)`.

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
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.enums import MealType
from app.core.utils import create_id
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIConversation,
    AIMessage,
    AIRunChangeset,
    AITaskDraft,
    Food,
    FoodPlanItem,
    Ingredient,
    Recipe,
    ShoppingListItem,
)
from app.services.ai_contracts.draft_contracts import CHANGESET_BUNDLE_V1, default_draft_schema_version
from app.services.ai_contracts.drafts import validate_draft_envelope, validate_draft_input_envelope
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_operations.changeset_dag import (
    ALLOWED_DAG_BUNDLE_DRAFT_TYPES,
    ALLOWED_V1_BUNDLE_DRAFT_TYPES,
    BUNDLE_KIND_GENERIC_REF_DAG,
    BUNDLE_KIND_PLAN_AND_SHOPPING,
    CHANGESET_APPROVAL_TYPE_DAG,
    CHANGESET_APPROVAL_TYPE_V1,
    approval_type_for_bundle_kind,
    extract_payload_refs,
    has_payload_refs,
    is_create_producer_draft,
    is_ref_token,
    normalize_depends_on_refs,
    validate_and_sort_changeset_dag,
    validate_ref_occurrence_against_producer,
    validate_temp_ref_key,
)
from app.services.ai_operations.commit_coordinator import derive_draft_payload_hash
from app.services.ai_contracts.occ import (
    extract_supplied_row_version,
    is_database_lock_conflict,
)
from app.services.ai_operations.drafts import (
    draft_preview_summary,
    normalize_ai_draft_payload,
)
from app.services.ai_operations.registry import draft_operation_registry
from app.services.ai_operations.run_cancellation import lock_run_for_transition
from app.services.ai_contracts.status import (
    DRAFT_CANCELLED,
    DRAFT_PENDING_CONFIRMATION,
    normalize_draft_status,
)
from app.repos.media import build_media_map, get_media_assets_for_entities
from app.services.ai_timeline import AITimelineService
from app.services.serializers import (
    serialize_ai_approval_request,
    serialize_food_plan_item,
    serialize_ingredient,
    serialize_shopping_item,
)

_UNSET: Any = object()

_MEAL_TYPE_LABELS = {
    "breakfast": "早餐",
    "lunch": "午餐",
    "dinner": "晚餐",
    "snack": "加餐",
}


@dataclass(frozen=True, slots=True)
class DryRunResult:
    status: str  # "valid" | "warning" | "error"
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


def _meal_plan_current_value(plan_item: FoodPlanItem) -> dict[str, Any]:
    serialized = serialize_food_plan_item(plan_item)
    meal_label = _MEAL_TYPE_LABELS.get(str(serialized.get("meal_type") or ""), str(serialized.get("meal_type") or ""))
    status_label = {
        "planned": "计划中",
        "cooked": "已完成",
        "skipped": "已跳过",
    }.get(str(serialized.get("status") or ""), str(serialized.get("status") or ""))
    return {
        "id": plan_item.id,
        "label": str(serialized.get("food_name") or "当前计划"),
        "summary": " · ".join(
            [part for part in (str(serialized.get("plan_date") or ""), meal_label, status_label) if part]
        ),
        "row_version": int(plan_item.row_version),
        "payload": serialized,
    }


def _shopping_item_current_value(item_row: ShoppingListItem) -> dict[str, Any]:
    serialized = serialize_shopping_item(item_row)
    status_label = "已完成" if serialized.get("done") else "待购买"
    return {
        "id": item_row.id,
        "label": str(serialized.get("title") or "当前购物项"),
        "summary": f"{serialized.get('quantity')} {serialized.get('unit')} · {status_label}",
        "row_version": int(item_row.row_version),
        "payload": serialized,
    }


def _ingredient_profile_current_value(
    db: Session,
    *,
    family_id: str,
    ingredient_row: Ingredient,
) -> dict[str, Any]:
    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type="ingredient",
            entity_ids=[ingredient_row.id],
        )
    )
    serialized = serialize_ingredient(ingredient_row, media_map)
    return {
        "id": ingredient_row.id,
        "label": str(serialized.get("name") or "当前食材"),
        "summary": " · ".join(
            [part for part in (str(serialized.get("category") or ""), str(serialized.get("default_unit") or "")) if part]
        ),
        "row_version": int(ingredient_row.row_version),
        "payload": serialized,
    }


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
        stmt = select(Ingredient).where(
            Ingredient.family_id == family_id,
            Ingredient.id == target_id,
        )
        if locked:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        ingredient_row = db.scalar(stmt)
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


def _parse_optional_row_version(mapping: dict[str, Any]) -> tuple[int | None, str | None]:
    try:
        raw = extract_supplied_row_version(mapping, "expectedRowVersion", "expected_row_version")
    except ValueError as exc:
        return None, str(exc)
    if raw is None:
        return None, None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        return None, "目标版本号格式无效，请刷新后重试。"
    return int(raw), None


def _dry_run_meal_plan(
    db: Session,
    *,
    family_id: str,
    payload: dict[str, Any],
    locked: bool,
) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    operations = payload.get("operations")
    if isinstance(operations, list):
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
            stmt = select(FoodPlanItem).where(
                FoodPlanItem.family_id == family_id,
                FoodPlanItem.id == target_id,
            )
            if locked:
                stmt = stmt.with_for_update().execution_options(populate_existing=True)
            plan_item = db.scalar(stmt)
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
    return diagnostics


def _check_meal_plan_create_item(
    db: Session,
    *,
    family_id: str,
    item: dict[str, Any],
    diagnostics: list[dict[str, Any]],
    operation_id: str | None,
    locked: bool,
) -> None:
    raw_date = str(item.get("date") or item.get("planDate") or "").strip()
    raw_meal = str(item.get("mealType") or "").strip()
    food_id = str(item.get("foodId") or item.get("food_id") or "").strip()
    recipe_id = str(item.get("recipeId") or item.get("recipe_id") or "").strip()
    title = str(item.get("title") or "").strip()
    if food_id and not is_ref_token(food_id):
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
    if recipe_id and not is_ref_token(recipe_id):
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
        diagnostics.append(
            _diagnostic(
                severity="warning",
                code="duplicate_meal_plan_slot",
                message=f"{raw_date} {meal_label}已存在「{title or duplicate.food_name}」计划。",
                recovery_hint="若无需重复安排，可取消勾选此项或改排其他日期。",
                target_id=duplicate.id,
                operation_id=operation_id,
                current_row_version=int(duplicate.row_version),
                current_value=_meal_plan_current_value(duplicate),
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
    if isinstance(operations, list):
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
            stmt = select(ShoppingListItem).where(
                ShoppingListItem.family_id == family_id,
                ShoppingListItem.id == target_id,
            )
            if locked:
                stmt = stmt.with_for_update().execution_options(populate_existing=True)
            item_row = db.scalar(stmt)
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
    return diagnostics


def _check_shopping_create_item(
    db: Session,
    *,
    family_id: str,
    item: dict[str, Any],
    diagnostics: list[dict[str, Any]],
    operation_id: str | None,
    locked: bool,
) -> None:
    ingredient_id = str(item.get("ingredient_id") or item.get("ingredientId") or "").strip()
    food_id = str(item.get("food_id") or item.get("foodId") or "").strip()
    title = str(item.get("title") or item.get("display_label") or "").strip()
    if ingredient_id and not is_ref_token(ingredient_id):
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


def _default_deferred_schema_version(draft_type: str, payload: dict[str, Any]) -> str:
    return default_draft_schema_version(draft_type, payload)


def _canonicalize_deferred_payload_aliases(draft_type: str, payload: dict[str, Any]) -> dict[str, Any]:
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
) -> DryRunResult:
    if allow_deferred_refs and isinstance(payload, dict) and has_payload_refs(payload):
        diagnostics: list[dict[str, Any]] = []
        canonical_payload = _canonicalize_deferred_payload_aliases(draft_type, payload)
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
        elif draft_type == "shopping_list":
            diagnostics.extend(_dry_run_shopping_list(db, family_id=family_id, payload=normalized_copy, locked=locked))
        elif draft_type == "ingredient_profile":
            diagnostics.extend(
                _dry_run_ingredient_profile(db, family_id=family_id, payload=normalized_copy, locked=locked)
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


def _changeset_summary(
    drafts: list[AITaskDraft],
    *,
    bundle_kind: str = BUNDLE_KIND_PLAN_AND_SHOPPING,
) -> tuple[str, str]:
    active = [d for d in drafts if normalize_draft_status(d.status) != DRAFT_CANCELLED]
    draft_types = {d.draft_type for d in active}
    if bundle_kind == BUNDLE_KIND_GENERIC_REF_DAG or not (draft_types <= ALLOWED_V1_BUNDLE_DRAFT_TYPES):
        title = "跨模块联动组合方案单"
    else:
        meal_count = sum(1 for d in active if d.draft_type == "meal_plan")
        shop_count = sum(1 for d in active if d.draft_type == "shopping_list")
        if meal_count and shop_count:
            title = "餐食计划与待买清单组合方案"
        elif meal_count:
            title = "餐食计划方案单"
        elif shop_count:
            title = "待买清单方案单"
        else:
            title = "组合方案单"
    parts = [d.preview_summary for d in active if (d.preview_summary or "").strip()]
    summary = "；".join(parts)[:500] if parts else f"共 {len(active)} 项待确认变更"
    return title, summary


def build_changeset_bundle_values(
    changeset: AIRunChangeset,
    drafts: list[AITaskDraft],
) -> dict[str, Any]:
    ordered = sorted(
        [d for d in drafts if normalize_draft_status(d.status) != DRAFT_CANCELLED],
        key=lambda d: (d.changeset_seq if d.changeset_seq is not None else 999999, d.id),
    )
    items: list[dict[str, Any]] = []
    for index, draft in enumerate(ordered, start=1):
        explicit_depends = (
            list(draft.ai_metadata.get("explicit_depends_on_refs") or [])
            if isinstance(draft.ai_metadata, dict) and "explicit_depends_on_refs" in draft.ai_metadata
            else list(draft.depends_on_refs or [])
        )
        items.append(
            {
                "draftId": draft.id,
                "draftVersion": int(draft.version or 1),
                "seq": int(draft.changeset_seq or index),
                "draftType": draft.draft_type,
                "schemaVersion": draft.schema_version,
                "previewSummary": draft.preview_summary,
                "selected": bool(draft.selected_for_commit),
                "dryRunStatus": draft.dry_run_status or "valid",
                "dryRunDiagnostics": list(draft.dry_run_diagnostics or []),
                "tempRefKey": draft.temp_ref_key,
                "dependsOnRefs": list(draft.depends_on_refs or []),
                "explicitDependsOnRefs": explicit_depends,
                "payload": copy.deepcopy(draft.payload),
            }
        )
    return {
        "changeset": {
            "schemaVersion": CHANGESET_BUNDLE_V1,
            "changesetId": changeset.id,
            "changesetVersion": int(changeset.version or 1),
            "bundleKind": changeset.bundle_kind,
            "title": changeset.title,
            "summary": changeset.summary,
            "items": items,
        }
    }


class StagingChangesetService:
    """Manages active per-run Staging Changesets and unified approval packaging."""

    @staticmethod
    def has_any_changeset_for_run(
        db: Session,
        *,
        family_id: str,
        run_id: str,
    ) -> bool:
        return (
            db.scalar(
                select(AIRunChangeset.id)
                .where(
                    AIRunChangeset.family_id == family_id,
                    AIRunChangeset.run_id == run_id,
                )
                .limit(1)
            )
            is not None
        )

    @staticmethod
    def find_active_staging_changeset(
        db: Session,
        *,
        family_id: str,
        run_id: str,
    ) -> AIRunChangeset | None:
        return db.scalar(
            select(AIRunChangeset)
            .where(
                AIRunChangeset.family_id == family_id,
                AIRunChangeset.run_id == run_id,
                AIRunChangeset.status == "staging",
            )
            .order_by(AIRunChangeset.created_at.desc(), AIRunChangeset.id.desc())
        )

    @staticmethod
    def load_changeset_drafts(
        db: Session,
        *,
        family_id: str,
        changeset_id: str,
        include_cancelled: bool = False,
        for_update: bool = False,
    ) -> list[AITaskDraft]:
        stmt = select(AITaskDraft).where(
            AITaskDraft.family_id == family_id,
            AITaskDraft.changeset_id == changeset_id,
        )
        # Always lock in deterministic id ASC order per Spec §3.6 global lock order.
        stmt = stmt.order_by(AITaskDraft.id.asc())
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        rows = list(db.scalars(stmt))
        if not include_cancelled:
            rows = [row for row in rows if normalize_draft_status(row.status) != DRAFT_CANCELLED]
        rows.sort(key=lambda d: (d.changeset_seq if d.changeset_seq is not None else 999999, d.id))
        return rows

    @classmethod
    def get_or_create_active_changeset(
        cls,
        db: Session,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        run_id: str,
        message_id: str | None = None,
        bundle_kind: str = BUNDLE_KIND_PLAN_AND_SHOPPING,
        title: str = "",
        summary: str = "",
    ) -> AIRunChangeset:
        existing = cls.find_active_staging_changeset(db, family_id=family_id, run_id=run_id)
        if existing is not None:
            if message_id and not existing.message_id:
                existing.message_id = message_id
            return existing
        changeset_id = create_id("ai_changeset")
        changeset = AIRunChangeset(
            id=changeset_id,
            family_id=family_id,
            conversation_id=conversation_id,
            run_id=run_id,
            message_id=message_id,
            bundle_kind=bundle_kind,
            title=title or "餐食计划与待买清单组合方案",
            summary=summary,
            status="staging",
            version=1,
            idempotency_key=f"cs-stage:{changeset_id}",
            created_by=user_id,
            updated_by=user_id,
        )
        db.add(changeset)
        db.flush()
        return changeset

    @classmethod
    def stage_draft_item(
        cls,
        db: Session,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        run_id: str,
        message_id: str | None,
        draft_type: str,
        payload: dict[str, Any],
        schema_version: str | None = None,
        source_tool_call_id: str | None = None,
        tool_name: str = "",
        bundle_kind: str = BUNDLE_KIND_PLAN_AND_SHOPPING,
        temp_ref_key: str | None = None,
        depends_on_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        if draft_type not in ALLOWED_DAG_BUNDLE_DRAFT_TYPES:
            raise ValueError(f"当前组合变更集暂不支持草稿类型：{draft_type}")
        if not draft_operation_registry.supports(draft_type):
            raise ValueError(f"暂不支持的草稿类型：{draft_type}")

        validated_ref_key = validate_temp_ref_key(temp_ref_key)
        explicit_depends = normalize_depends_on_refs(depends_on_refs)
        normalized_depends = list(explicit_depends)
        payload_has_refs = isinstance(payload, dict) and has_payload_refs(payload)
        if payload_has_refs:
            for occ in extract_payload_refs(draft_type, payload):
                if occ.ref_key and occ.ref_key not in normalized_depends:
                    normalized_depends.append(occ.ref_key)
        if validated_ref_key and validated_ref_key in normalized_depends:
            raise ValueError(f"草稿项不能引用自身 tempRefKey「{validated_ref_key}」")
        if validated_ref_key and not is_create_producer_draft(draft_type, payload):
            raise ValueError(f"tempRefKey「{validated_ref_key}」只能绑定在新建食材、食物或菜谱草稿上")

        is_dag_item = (
            bundle_kind == BUNDLE_KIND_GENERIC_REF_DAG
            or draft_type not in ALLOWED_V1_BUNDLE_DRAFT_TYPES
            or validated_ref_key is not None
            or bool(normalized_depends)
            or payload_has_refs
        )
        effective_bundle_kind = (
            BUNDLE_KIND_GENERIC_REF_DAG if is_dag_item else BUNDLE_KIND_PLAN_AND_SHOPPING
        )

        # Idempotent replay on `(family_id, source_run_id, source_tool_call_id)`
        # without gap-locking a miss.
        if source_tool_call_id:
            existing_draft = db.scalar(
                select(AITaskDraft).where(
                    AITaskDraft.family_id == family_id,
                    AITaskDraft.source_run_id == run_id,
                    AITaskDraft.source_tool_call_id == source_tool_call_id,
                )
            )
            if existing_draft is not None and existing_draft.changeset_id:
                existing_cs = db.get(AIRunChangeset, existing_draft.changeset_id)
                active_drafts = cls.load_changeset_drafts(
                    db,
                    family_id=family_id,
                    changeset_id=existing_draft.changeset_id,
                )
                return {
                    "staged": True,
                    "replayed": True,
                    "changesetId": existing_draft.changeset_id,
                    "changesetVersion": int(existing_cs.version if existing_cs is not None else 1),
                    "bundleKind": existing_cs.bundle_kind if existing_cs is not None else effective_bundle_kind,
                    "itemDraftId": existing_draft.id,
                    "seq": int(existing_draft.changeset_seq or 1),
                    "draftType": existing_draft.draft_type,
                    "tempRefKey": existing_draft.temp_ref_key,
                    "dependsOnRefs": list(existing_draft.depends_on_refs or []),
                    "previewSummary": existing_draft.preview_summary,
                    "dryRunStatus": existing_draft.dry_run_status or "valid",
                    "diagnostics": list(existing_draft.dry_run_diagnostics or []),
                    "itemCount": len(active_drafts),
                }

        changeset = cls.get_or_create_active_changeset(
            db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            run_id=run_id,
            message_id=message_id,
            bundle_kind=effective_bundle_kind,
        )
        if is_dag_item and changeset.bundle_kind != BUNDLE_KIND_GENERIC_REF_DAG:
            changeset.bundle_kind = BUNDLE_KIND_GENERIC_REF_DAG

        prior_drafts = cls.load_changeset_drafts(db, family_id=family_id, changeset_id=changeset.id)
        if validated_ref_key:
            for existing_item in prior_drafts:
                if existing_item.temp_ref_key == validated_ref_key:
                    raise ValueError(f"当前暂存变更篮已存在相同的 tempRefKey「{validated_ref_key}」")

        deferred_producers = {
            d.temp_ref_key: d.draft_type
            for d in prior_drafts
            if d.temp_ref_key and is_create_producer_draft(d.draft_type, d.payload)
        }
        deferred_producer_payloads = {
            d.temp_ref_key: d.payload
            for d in prior_drafts
            if d.temp_ref_key and isinstance(d.payload, dict) and is_create_producer_draft(d.draft_type, d.payload)
        }
        dry_run = run_draft_dry_run(
            db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            draft_type=draft_type,
            payload=payload,
            phase="proposal",
            locked=False,
            allow_deferred_refs=True,
            deferred_producers=deferred_producers,
            deferred_producer_payloads=deferred_producer_payloads,
        )
        resolved_payload = dry_run.normalized_payload
        preview_summary = (
            draft_preview_summary(draft_type, resolved_payload)
            if dry_run.status != "error"
            else f"{draft_type} 草稿（需修正）"
        )
        resolved_schema_version = (
            str(
                schema_version
                or resolved_payload.get("schemaVersion")
                or default_draft_schema_version(draft_type, resolved_payload)
            ).strip()
        )
        max_seq = db.scalar(
            select(func.max(AITaskDraft.changeset_seq)).where(
                AITaskDraft.family_id == family_id,
                AITaskDraft.changeset_id == changeset.id,
            )
        )
        next_seq = int(max_seq or 0) + 1
        draft_id = create_id("ai_draft")
        draft = AITaskDraft(
            id=draft_id,
            family_id=family_id,
            conversation_id=conversation_id,
            message_id=message_id,
            source_run_id=run_id,
            draft_type=draft_type,
            schema_version=resolved_schema_version,
            payload=jsonable_encoder(resolved_payload),
            payload_hash=derive_draft_payload_hash(resolved_payload),
            preview_summary=preview_summary,
            status=DRAFT_PENDING_CONFIRMATION,
            version=1,
            execution_route="manual_confirmation",
            idempotency_key=f"cs-draft:{draft_id}",
            ai_metadata={
                "toolName": tool_name,
                **({"sourceToolCallId": source_tool_call_id} if source_tool_call_id else {}),
                "stagedInChangeset": True,
                "changesetId": changeset.id,
                "explicit_depends_on_refs": explicit_depends,
            },
            validation_errors=[d for d in dry_run.diagnostics if d.get("severity") == "error"],
            changeset_id=changeset.id,
            changeset_seq=next_seq,
            source_tool_call_id=source_tool_call_id,
            temp_ref_key=validated_ref_key,
            depends_on_refs=normalized_depends,
            dry_run_status=dry_run.status,
            dry_run_diagnostics=jsonable_encoder(dry_run.diagnostics),
            selected_for_commit=True,
            created_by=user_id,
            updated_by=user_id,
        )
        db.add(draft)
        db.flush()

        all_drafts = cls.load_changeset_drafts(db, family_id=family_id, changeset_id=changeset.id)
        changeset.version = int(changeset.version or 1) + 1
        changeset.title, changeset.summary = _changeset_summary(all_drafts, bundle_kind=changeset.bundle_kind)
        changeset.updated_by = user_id
        db.flush()

        return {
            "staged": True,
            "replayed": False,
            "changesetId": changeset.id,
            "changesetVersion": int(changeset.version),
            "bundleKind": changeset.bundle_kind,
            "itemDraftId": draft.id,
            "seq": next_seq,
            "draftType": draft.draft_type,
            "tempRefKey": draft.temp_ref_key,
            "dependsOnRefs": list(draft.depends_on_refs or []),
            "previewSummary": draft.preview_summary,
            "dryRunStatus": dry_run.status,
            "diagnostics": list(dry_run.diagnostics),
            "itemCount": len(all_drafts),
        }

    @classmethod
    def update_staged_item(
        cls,
        db: Session,
        *,
        family_id: str,
        user_id: str,
        run_id: str,
        item_draft_id: str | None = None,
        seq: int | None = None,
        draft_type: str | None = None,
        payload: dict[str, Any] | None = None,
        selected_for_commit: bool | None = None,
        temp_ref_key: Any = _UNSET,
        depends_on_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        changeset = cls.find_active_staging_changeset(db, family_id=family_id, run_id=run_id)
        if changeset is None:
            raise LookupError("当前运行没有活跃的暂存变更篮。")
        drafts = cls.load_changeset_drafts(db, family_id=family_id, changeset_id=changeset.id)
        target = cls._resolve_staged_target(
            drafts,
            item_draft_id=item_draft_id,
            seq=seq,
            draft_type=draft_type,
        )
        next_payload = payload if isinstance(payload, dict) else dict(target.payload or {})
        next_temp_ref_key = (
            validate_temp_ref_key(temp_ref_key)
            if temp_ref_key is not _UNSET
            else target.temp_ref_key
        )
        if next_temp_ref_key:
            if not is_create_producer_draft(target.draft_type, next_payload):
                raise ValueError(f"tempRefKey「{next_temp_ref_key}」只能绑定在新建食材、食物或菜谱草稿上")
            for other in drafts:
                if other.id != target.id and other.temp_ref_key == next_temp_ref_key:
                    raise ValueError(f"当前暂存变更篮已存在相同的 tempRefKey「{next_temp_ref_key}」")

        existing_explicit_depends = (
            normalize_depends_on_refs(target.ai_metadata.get("explicit_depends_on_refs"))
            if isinstance(target.ai_metadata, dict) and "explicit_depends_on_refs" in target.ai_metadata
            else []
        )
        next_explicit_depends = (
            normalize_depends_on_refs(depends_on_refs)
            if depends_on_refs is not None
            else existing_explicit_depends
        )
        next_depends = list(next_explicit_depends)
        if isinstance(next_payload, dict) and has_payload_refs(next_payload):
            for occ in extract_payload_refs(target.draft_type, next_payload):
                if occ.ref_key and occ.ref_key not in next_depends:
                    next_depends.append(occ.ref_key)
        if next_temp_ref_key and next_temp_ref_key in next_depends:
            raise ValueError(f"草稿项不能引用自身 tempRefKey「{next_temp_ref_key}」")

        deferred_producers = {
            d.temp_ref_key: d.draft_type
            for d in drafts
            if d.id != target.id and d.temp_ref_key and is_create_producer_draft(d.draft_type, d.payload)
        }
        deferred_producer_payloads = {
            d.temp_ref_key: d.payload
            for d in drafts
            if d.id != target.id
            and d.temp_ref_key
            and isinstance(d.payload, dict)
            and is_create_producer_draft(d.draft_type, d.payload)
        }
        dry_run = run_draft_dry_run(
            db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=target.conversation_id,
            draft_type=target.draft_type,
            payload=next_payload,
            phase="proposal",
            locked=False,
            allow_deferred_refs=True,
            deferred_producers=deferred_producers,
            deferred_producer_payloads=deferred_producer_payloads,
        )
        target.payload = jsonable_encoder(dry_run.normalized_payload)
        target.payload_hash = derive_draft_payload_hash(dry_run.normalized_payload)
        target.temp_ref_key = next_temp_ref_key
        target.depends_on_refs = next_depends
        target_meta = dict(target.ai_metadata or {})
        target_meta["explicit_depends_on_refs"] = next_explicit_depends
        target.ai_metadata = target_meta
        target.preview_summary = (
            draft_preview_summary(target.draft_type, dry_run.normalized_payload)
            if dry_run.status != "error"
            else f"{target.draft_type} 草稿（需修正）"
        )
        target.dry_run_status = dry_run.status
        target.dry_run_diagnostics = jsonable_encoder(dry_run.diagnostics)
        target.validation_errors = [d for d in dry_run.diagnostics if d.get("severity") == "error"]
        if selected_for_commit is not None:
            target.selected_for_commit = bool(selected_for_commit)
        target.version = int(target.version or 1) + 1
        target.updated_by = user_id

        if (
            next_temp_ref_key
            or next_depends
            or (isinstance(next_payload, dict) and has_payload_refs(next_payload))
            or target.draft_type not in ALLOWED_V1_BUNDLE_DRAFT_TYPES
        ):
            changeset.bundle_kind = BUNDLE_KIND_GENERIC_REF_DAG
        changeset.version = int(changeset.version or 1) + 1
        changeset.title, changeset.summary = _changeset_summary(drafts, bundle_kind=changeset.bundle_kind)
        changeset.updated_by = user_id
        db.flush()

        return {
            "updated": True,
            "changesetId": changeset.id,
            "changesetVersion": int(changeset.version),
            "bundleKind": changeset.bundle_kind,
            "itemDraftId": target.id,
            "itemDraftVersion": int(target.version),
            "seq": int(target.changeset_seq or 1),
            "draftType": target.draft_type,
            "tempRefKey": target.temp_ref_key,
            "dependsOnRefs": list(target.depends_on_refs or []),
            "previewSummary": target.preview_summary,
            "selected": bool(target.selected_for_commit),
            "dryRunStatus": dry_run.status,
            "diagnostics": list(dry_run.diagnostics),
            "itemCount": len(drafts),
        }

    @classmethod
    def remove_staged_item(
        cls,
        db: Session,
        *,
        family_id: str,
        user_id: str,
        run_id: str,
        item_draft_id: str | None = None,
        seq: int | None = None,
    ) -> dict[str, Any]:
        changeset = cls.find_active_staging_changeset(db, family_id=family_id, run_id=run_id)
        if changeset is None:
            raise LookupError("当前运行没有活跃的暂存变更篮。")
        drafts = cls.load_changeset_drafts(db, family_id=family_id, changeset_id=changeset.id)
        target = cls._resolve_staged_target(
            drafts,
            item_draft_id=item_draft_id,
            seq=seq,
            draft_type=None,
        )
        removed_ref_key = target.temp_ref_key
        target.status = DRAFT_CANCELLED
        target.selected_for_commit = False
        target.updated_by = user_id
        remaining = [d for d in drafts if d.id != target.id]
        if remaining and removed_ref_key:
            remaining_producers = {
                d.temp_ref_key: d.draft_type
                for d in remaining
                if d.temp_ref_key and is_create_producer_draft(d.draft_type, d.payload)
            }
            remaining_producer_payloads = {
                d.temp_ref_key: d.payload
                for d in remaining
                if d.temp_ref_key
                and isinstance(d.payload, dict)
                and is_create_producer_draft(d.draft_type, d.payload)
            }
            for item in remaining:
                item_depends = list(item.depends_on_refs or [])
                payload_refs = (
                    {
                        occ.ref_key
                        for occ in extract_payload_refs(item.draft_type, item.payload)
                        if occ.ref_key
                    }
                    if isinstance(item.payload, dict)
                    else set()
                )
                referenced_keys = set(item_depends) | payload_refs
                if removed_ref_key not in referenced_keys:
                    continue
                other_producers = {
                    k: v for k, v in remaining_producers.items() if k != item.temp_ref_key
                }
                other_producer_payloads = {
                    k: v for k, v in remaining_producer_payloads.items() if k != item.temp_ref_key
                }
                previously_removed_keys = {
                    str(d.get("targetId") or "").strip()
                    for d in (item.dry_run_diagnostics or [])
                    if isinstance(d, dict) and d.get("code") == "missing_ref" and str(d.get("targetId") or "").strip()
                }
                removed_keys_for_item = sorted(
                    ((previously_removed_keys | {removed_ref_key}) & referenced_keys) - set(other_producers.keys())
                )
                removed_key_set = set(removed_keys_for_item)
                dry_run = run_draft_dry_run(
                    db,
                    family_id=family_id,
                    user_id=user_id,
                    conversation_id=item.conversation_id,
                    draft_type=item.draft_type,
                    payload=dict(item.payload) if isinstance(item.payload, dict) else {},
                    phase="proposal",
                    locked=False,
                    allow_deferred_refs=True,
                    deferred_producers=other_producers,
                    deferred_producer_payloads=other_producer_payloads,
                )
                filtered_dry_run_diagnostics = [
                    d
                    for d in dry_run.diagnostics
                    if not (
                        isinstance(d, dict)
                        and d.get("code") == "unresolved_ref_pending"
                        and str(d.get("targetId") or "").strip() in removed_key_set
                    )
                ]
                extra_diagnostics = [
                    _diagnostic(
                        severity="error",
                        code="missing_ref",
                        message=f"前置依赖 tempRefKey「{dep_key}」已被移除，请更新或移除当前草稿项。",
                        recovery_hint=f"重新暂存 tempRefKey=\"{dep_key}\" 或调用 changeset.update_item 更新当前项。",
                        target_id=dep_key,
                    )
                    for dep_key in removed_keys_for_item
                ]
                all_diagnostics = [*filtered_dry_run_diagnostics, *extra_diagnostics]
                next_status = (
                    "error"
                    if any(d.get("severity") == "error" for d in all_diagnostics)
                    else ("warning" if any(d.get("severity") == "warning" for d in all_diagnostics) else "valid")
                )
                item.dry_run_status = next_status
                item.dry_run_diagnostics = jsonable_encoder(all_diagnostics)
                item.validation_errors = [d for d in all_diagnostics if d.get("severity") == "error"]
                item.updated_by = user_id
        changeset.version = int(changeset.version or 1) + 1
        changeset.title, changeset.summary = _changeset_summary(remaining, bundle_kind=changeset.bundle_kind)
        changeset.updated_by = user_id
        db.flush()

        return {
            "removed": True,
            "changesetId": changeset.id,
            "changesetVersion": int(changeset.version),
            "itemDraftId": target.id,
            "remainingItemCount": len(remaining),
        }

    @classmethod
    def submit_changeset_for_approval(
        cls,
        db: Session,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        run_id: str,
        message_id: str | None = None,
        title: str | None = None,
        summary: str | None = None,
    ) -> tuple[AIRunChangeset, AIApprovalRequest, list[AITaskDraft]]:
        """Package the run's active staging changeset into ONE unified AIApprovalRequest.

        Strictly follows Spec §3.6 lock order:
          AIAgentRun -> AIConversation -> AIRunChangeset -> AITaskDraft (id ASC)
        """
        if run_id:
            lock_run_for_transition(db, family_id=family_id, run_id=run_id)

        try:
            conversation = db.scalar(
                select(AIConversation)
                .where(
                    AIConversation.id == conversation_id,
                    AIConversation.family_id == family_id,
                )
                .with_for_update()
            )
            if conversation is None:
                raise LookupError("会话不存在")

            changeset = db.scalar(
                select(AIRunChangeset)
                .where(
                    AIRunChangeset.family_id == family_id,
                    AIRunChangeset.run_id == run_id,
                    AIRunChangeset.status.in_({"staging", "pending_approval"}),
                )
                .order_by(AIRunChangeset.created_at.desc(), AIRunChangeset.id.desc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        except OperationalError as exc:
            if is_database_lock_conflict(exc):
                raise AIConflictError("组合方案单正在打包，请稍后刷新。") from exc
            raise

        if changeset is None:
            raise ValueError("当前没有待提交的暂存变更篮，请先生成组合方案草稿。")

        # Idempotent return if already packaged into pending_approval.
        if changeset.status == "pending_approval" and changeset.approval_request_id:
            existing_approval = db.get(AIApprovalRequest, changeset.approval_request_id)
            if existing_approval is not None:
                existing_drafts = cls.load_changeset_drafts(
                    db,
                    family_id=family_id,
                    changeset_id=changeset.id,
                    for_update=True,
                )
                return changeset, existing_approval, existing_drafts

        drafts = cls.load_changeset_drafts(
            db,
            family_id=family_id,
            changeset_id=changeset.id,
            for_update=True,
        )
        if not drafts:
            raise ValueError("当前暂存变更篮为空，请先暂存至少一项草稿。")

        has_dag_features = (
            changeset.bundle_kind == BUNDLE_KIND_GENERIC_REF_DAG
            or any(
                d.draft_type not in ALLOWED_V1_BUNDLE_DRAFT_TYPES
                or bool(d.temp_ref_key)
                or bool(d.depends_on_refs)
                or (isinstance(d.payload, dict) and has_payload_refs(d.payload))
                for d in drafts
            )
        )
        if has_dag_features:
            changeset.bundle_kind = BUNDLE_KIND_GENERIC_REF_DAG

        # Validate DAG edges (cycles, missing refs, type mismatches) BEFORE packaging approval.
        dag_check = validate_and_sort_changeset_dag(
            drafts,
            selected_draft_ids={d.id for d in drafts if bool(d.selected_for_commit)} or {d.id for d in drafts},
            strict_missing_refs=True,
        )
        if not dag_check.ok:
            first_conflict = dag_check.conflicts[0]
            raise ValueError(
                f"组合方案单依赖校验未通过（{first_conflict.get('code')}）：{first_conflict.get('message')}"
            )

        deferred_producers = {
            d.temp_ref_key: d.draft_type
            for d in drafts
            if d.temp_ref_key and is_create_producer_draft(d.draft_type, d.payload)
        }
        deferred_producer_payloads = {
            d.temp_ref_key: d.payload
            for d in drafts
            if d.temp_ref_key and isinstance(d.payload, dict) and is_create_producer_draft(d.draft_type, d.payload)
        }

        resolved_message_id = message_id or changeset.message_id
        if not resolved_message_id:
            assistant_msg = db.scalar(
                select(AIMessage)
                .where(
                    AIMessage.family_id == family_id,
                    AIMessage.conversation_id == conversation_id,
                    AIMessage.run_id == run_id,
                    AIMessage.role == "assistant",
                )
                .order_by(AIMessage.timeline_position.desc(), AIMessage.id.desc())
            )
            if assistant_msg is not None:
                resolved_message_id = assistant_msg.id

        # Pre-lock concrete domain rows in strict M1 global order before per-draft locked dry-runs.
        from app.services.ai_operations.changeset_commit import _prelock_changeset_domain_rows_m1_order

        try:
            _prelock_changeset_domain_rows_m1_order(
                db,
                family_id=family_id,
                selected_entries=[(d, dict(d.payload or {})) for d in drafts],
            )
        except OperationalError as exc:
            if is_database_lock_conflict(exc):
                raise AIConflictError("组合方案单涉及的业务数据正在被其他操作更新，请稍后重试。") from exc
            raise

        for draft in drafts:
            effective_deps = dag_check.effective_depends_by_draft_id.get(draft.id)
            if effective_deps is not None:
                draft.depends_on_refs = list(effective_deps)
            dry_run = run_draft_dry_run(
                db,
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                draft_type=draft.draft_type,
                payload=dict(draft.payload or {}),
                phase="approval",
                locked=True,
                allow_deferred_refs=has_dag_features,
                deferred_producers=deferred_producers,
                deferred_producer_payloads=deferred_producer_payloads,
            )
            draft.payload = jsonable_encoder(dry_run.normalized_payload)
            draft.payload_hash = derive_draft_payload_hash(dry_run.normalized_payload)
            draft.dry_run_status = dry_run.status
            draft.dry_run_diagnostics = jsonable_encoder(dry_run.diagnostics)
            draft.validation_errors = [d for d in dry_run.diagnostics if d.get("severity") == "error"]
            if dry_run.status != "error":
                draft.preview_summary = draft_preview_summary(draft.draft_type, dry_run.normalized_payload)
            if resolved_message_id:
                draft.message_id = resolved_message_id
            draft.source_run_id = run_id

        auto_title, auto_summary = _changeset_summary(drafts, bundle_kind=changeset.bundle_kind)
        changeset.title = (title or "").strip() or auto_title
        changeset.summary = (summary or "").strip() or auto_summary
        if resolved_message_id:
            changeset.message_id = resolved_message_id

        initial_values = build_changeset_bundle_values(changeset, drafts)
        approval_instruction = (
            "请核对以下跨模块联动变更，可取消勾选或微调后一次原子执行；取消勾选前置项将联动跳过依赖它的后续项。"
            if changeset.bundle_kind == BUNDLE_KIND_GENERIC_REF_DAG
            else "请核对以下餐食计划与待买清单，可取消勾选或微调后一次确认执行。"
        )
        approval = AIApprovalRequest(
            id=create_id("ai_approval"),
            family_id=family_id,
            conversation_id=conversation_id,
            message_id=resolved_message_id,
            run_id=run_id,
            draft_id=None,
            draft_version=None,
            draft_schema_version=None,
            changeset_id=changeset.id,
            changeset_version=int(changeset.version or 1),
            approval_type=approval_type_for_bundle_kind(changeset.bundle_kind),
            status="pending",
            request_payload={
                "title": changeset.title,
                "instruction": approval_instruction,
                "approveLabel": "确认执行组合方案",
                "rejectLabel": "暂不执行",
                "requireRejectComment": False,
                "bundleKind": changeset.bundle_kind,
            },
            field_schema=[
                {
                    "name": "changeset",
                    "label": "组合方案单",
                    "type": "object",
                    "widget": "changeset_bundle_editor",
                    "required": True,
                }
            ],
            initial_values=jsonable_encoder(initial_values),
            submitted_values={},
            created_by=user_id,
            updated_by=user_id,
        )
        db.add(approval)
        db.flush()

        changeset.status = "pending_approval"
        changeset.approval_request_id = approval.id
        changeset.updated_by = user_id
        db.flush()

        if resolved_message_id:
            AITimelineService(db).upsert_part(
                family_id=family_id,
                conversation_id=conversation_id,
                message_id=resolved_message_id,
                run_id=run_id,
                part={
                    "id": f"approval-part-{approval.id}",
                    "type": "approval_request",
                    "approval": jsonable_encoder(serialize_ai_approval_request(approval)),
                },
                created_by=user_id,
            )

        return changeset, approval, drafts

    @classmethod
    def summarize_active_changeset(
        cls,
        db: Session,
        *,
        family_id: str,
        run_id: str,
    ) -> dict[str, Any] | None:
        changeset = cls.find_active_staging_changeset(db, family_id=family_id, run_id=run_id)
        if changeset is None:
            return None
        drafts = cls.load_changeset_drafts(db, family_id=family_id, changeset_id=changeset.id)
        return {
            "changesetId": changeset.id,
            "version": int(changeset.version or 1),
            "status": changeset.status,
            "bundleKind": changeset.bundle_kind,
            "title": changeset.title,
            "itemCount": len(drafts),
            "items": [
                {
                    "draftId": d.id,
                    "seq": int(d.changeset_seq or idx),
                    "draftType": d.draft_type,
                    "tempRefKey": d.temp_ref_key,
                    "dependsOnRefs": list(d.depends_on_refs or []),
                    "previewSummary": d.preview_summary,
                    "dryRunStatus": d.dry_run_status or "valid",
                    "selected": bool(d.selected_for_commit),
                }
                for idx, d in enumerate(drafts, start=1)
            ],
        }

    @staticmethod
    def _resolve_staged_target(
        drafts: list[AITaskDraft],
        *,
        item_draft_id: str | None,
        seq: int | None,
        draft_type: str | None,
    ) -> AITaskDraft:
        if item_draft_id:
            for d in drafts:
                if d.id == item_draft_id:
                    return d
            raise LookupError(f"暂存变更篮中不存在草稿项：{item_draft_id}")
        if seq is not None:
            for d in drafts:
                if d.changeset_seq == seq:
                    return d
            raise LookupError(f"暂存变更篮中不存在序号为 {seq} 的草稿项。")
        if draft_type:
            matching = [d for d in drafts if d.draft_type == draft_type]
            if len(matching) == 1:
                return matching[0]
            if len(matching) > 1:
                raise ValueError(f"变更篮中存在多条 {draft_type} 草稿，请明确指定 itemDraftId 或 seq。")
        raise ValueError("请指定要操作的暂存草稿 itemDraftId 或 seq。")
