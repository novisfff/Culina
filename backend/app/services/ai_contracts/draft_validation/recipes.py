from __future__ import annotations
from app.core.enums import IngredientQuantityTrackingMode, MealType
from app.models.domain import IngredientInventoryState, Recipe
from app.schemas.recipes import CookRecipeDraftFields, CreateRecipeRequest
from app.services.ai_contracts.draft_contracts import RECIPE_COOK_V2, require_recipe_cook_schema_version
from app.services.ai_contracts.draft_validation.common import (
    _bound_media_ids,
    _extract_supplied_version,
    _load_recipe_cook_plan_item,
    _load_recipe_target,
    _normalize_expected_row_version,
    _reject_legacy_timestamp_occ,
    _serialize_meal_plan_before,
    _serialize_recipe_before,
    _strip_transport_fields,
    _today_for_family,
    logger,
)
from app.services.ai_contracts.errors import AIConflictError
from app.services.inventory_usage import build_cook_inventory_plan, serialize_cook_preview_item
from app.services.recipe_ingredient_refs import normalize_recipe_ingredient_items
from app.services.recipe_writes import normalize_step_ingredients
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session
from typing import Any


def _normalize_recipe_fields(
    db: Session,
    *,
    family_id: str,
    payload: Any,
    allowed_archived_ingredient_ids: set[str] | None = None,
) -> dict[str, Any]:
    recipe_input = dict(payload) if isinstance(payload, dict) else payload
    if isinstance(recipe_input, dict):
        for optional_key in ("tips", "scene_tags", "media_ids", "mediaIds"):
            if recipe_input.get(optional_key) is None:
                recipe_input.pop(optional_key, None)
    recipe = _strip_transport_fields(CreateRecipeRequest.model_validate(recipe_input).model_dump(mode="json"))
    try:
        normalized_items = normalize_recipe_ingredient_items(
            db,
            family_id=family_id,
            items=recipe["ingredient_items"],
            allowed_archived_ingredient_ids=allowed_archived_ingredient_ids,
        )
    except ValueError as exc:
        if getattr(exc, "code", None) == "ingredient_archived":
            raise AIConflictError(str(exc), code="ingredient_archived") from exc
        raise
    normalized_steps = [
        {
            **step,
            "step_ingredients": normalize_step_ingredients(step.get("step_ingredients")),
        }
        for step in recipe.get("steps", [])
    ]
    return {
        **recipe,
        "ingredient_items": normalized_items,
        "steps": normalized_steps,
    }

def normalize_recipe_draft_for_tools(
    db: Session,
    *,
    family_id: str,
    payload: Any,
    phase: str = "proposal",
    allowed_archived_ingredient_ids: set[str] | None = None,
) -> dict[str, Any]:
    del allowed_archived_ingredient_ids
    if not isinstance(payload, dict):
        raise ValueError("菜谱草稿格式不正确")
    _reject_legacy_timestamp_occ(payload, phase=phase)
    raw_schema = payload.get("schemaVersion") or payload.get("schema_version")
    if raw_schema is not None and str(raw_schema) != "recipe_operation.v1":
        raise ValueError("菜谱草稿仅支持 recipe_operation.v1，请使用 action + payload 结构")
    return _normalize_recipe_operation_draft(db, family_id=family_id, payload=payload, phase=phase)

def normalize_recipe_cook_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: Any,
    phase: str = "proposal",
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("做菜草稿格式不正确")
    _reject_legacy_timestamp_occ(payload, phase=phase)
    if phase == "proposal" and not str(payload.get("schemaVersion") or payload.get("schema_version") or "").strip():
        schema_version = RECIPE_COOK_V2
    else:
        schema_version = require_recipe_cook_schema_version(payload)
    if "createMealLog" in payload or "create_meal_log" in payload:
        raise ValueError("recipe_cook_operation.v2 不支持 createMealLog 字段")
    if schema_version != RECIPE_COOK_V2:
        raise ValueError(f"不支持的做菜草稿版本: {schema_version}")

    recipe_id = str(payload.get("recipeId") or payload.get("recipe_id") or "")
    if not recipe_id:
        raise ValueError("做菜草稿必须引用真实菜谱")
    recipe = _load_recipe_target(db, family_id=family_id, recipe_id=recipe_id)

    raw_servings = payload.get("servings")
    if phase == "proposal" and raw_servings is None:
        raw_servings = float(recipe.servings)
    request = CookRecipeDraftFields.model_validate(
        {
            "servings": raw_servings,
            "date": payload.get("date"),
            "meal_type": payload.get("mealType") or payload.get("meal_type"),
            "participant_user_ids": payload.get("participantUserIds") or payload.get("participant_user_ids") or [],
            "notes": payload.get("notes") or "",
            "result_note": payload.get("resultNote") or payload.get("result_note") or "",
            "adjustments": payload.get("adjustments") or "",
            "rating": payload.get("rating"),
        }
    )
    plan_item_id = payload.get("planItemId") or payload.get("food_plan_item_id")
    plan_item = _load_recipe_cook_plan_item(
        db,
        family_id=family_id,
        user_id=user_id,
        recipe_id=recipe.id,
        plan_item_id=str(plan_item_id) if plan_item_id else None,
    )
    supplied_recipe_version = _extract_supplied_version(payload, "expectedRowVersion", "expected_row_version")
    if phase == "proposal" and supplied_recipe_version is None:
        expected_row_version = int(recipe.row_version)
    else:
        expected_row_version = _normalize_expected_row_version(supplied_recipe_version)

    supplied_plan_version = _extract_supplied_version(
        payload,
        "expectedPlanItemRowVersion",
        "expected_plan_item_row_version",
    )
    expected_plan_item_row_version: int | None = None
    if plan_item is not None:
        if phase == "proposal" and supplied_plan_version is None:
            expected_plan_item_row_version = int(plan_item.row_version)
        else:
            expected_plan_item_row_version = _normalize_expected_row_version(
                supplied_plan_version,
                field_name="expectedPlanItemRowVersion",
            )
    elif supplied_plan_version is not None:
        raise ValueError("expectedPlanItemRowVersion 不能脱离 planItemId 使用")

    preview_items, shortages, inventory_boundaries = _build_recipe_cook_preview(
        db,
        family_id=family_id,
        recipe=recipe,
        servings=request.servings,
    )
    participant_user_ids = list(request.participant_user_ids or [user_id])
    normalized: dict[str, Any] = {
        "draftType": "recipe_cook",
        "schemaVersion": schema_version,
        "recipeId": recipe.id,
        "title": recipe.title,
        "expectedRowVersion": expected_row_version,
        "before": {
            "recipeId": recipe.id,
            "title": recipe.title,
            "defaultServings": recipe.servings,
            "updatedAt": recipe.updated_at.isoformat() if recipe.updated_at is not None else None,
            "linkedPlanItem": _serialize_meal_plan_before(plan_item) if plan_item is not None else None,
        },
        "servings": request.servings,
        "date": (request.date or _today_for_family(family_id)).isoformat(),
        "mealType": (request.meal_type or MealType.DINNER).value,
        "participantUserIds": participant_user_ids,
        "notes": request.notes,
        "planItemId": plan_item.id if plan_item is not None else None,
        "expectedPlanItemRowVersion": expected_plan_item_row_version,
        "resultNote": request.result_note,
        "adjustments": request.adjustments,
        "rating": request.rating,
        "previewItems": preview_items,
        "shortages": shortages,
        "inventoryBoundaries": inventory_boundaries,
    }
    # Preserve nested composite identity when present.
    operation_id = payload.get("operationId") or payload.get("operation_id")
    if operation_id:
        normalized["operationId"] = str(operation_id)
    logger.info("ai_recipe_cook event=normalized version=%s", schema_version)
    return jsonable_encoder(normalized)

def _normalize_recipe_operation_draft(db: Session, *, family_id: str, payload: dict[str, Any], phase: str = "proposal") -> dict[str, Any]:
    _reject_legacy_timestamp_occ(payload, phase=phase)
    action = str(payload.get("action") or "")
    if action not in {"create", "update", "delete"}:
        raise ValueError("菜谱操作类型不正确")
    misplaced_top_level = sorted(
        key
        for key in ("title", "servings", "prep_minutes", "difficulty", "ingredient_items", "steps", "tips", "scene_tags", "media_ids", "mediaIds")
        if key in payload and payload.get(key) is not None
    )
    op_payload = payload.get("payload")
    if misplaced_top_level:
        strict_misplaced = [
            key for key in misplaced_top_level
            if key in {"title", "servings", "prep_minutes", "difficulty", "ingredient_items", "steps"}
        ] or misplaced_top_level
        raise ValueError(
            f"操作式菜谱草稿的业务字段必须放在 payload 内：{', '.join(strict_misplaced)}"
        )
    if action == "create":
        if not isinstance(op_payload, dict):
            raise ValueError("新增菜谱操作必须提供 payload 对象")
        normalized = _normalize_recipe_fields(db, family_id=family_id, payload=op_payload)
        return {
            "draftType": "recipe",
            "schemaVersion": "recipe_operation.v1",
            "action": "create",
            "payload": normalized,
        }

    target_id = str(payload.get("targetId") or payload.get("target_id") or "")
    if not target_id:
        raise ValueError("菜谱操作必须引用真实菜谱")
    recipe = _load_recipe_target(db, family_id=family_id, recipe_id=target_id)
    expected_row_version = _normalize_expected_row_version(
        _extract_supplied_version(payload, "expectedRowVersion", "expected_row_version")
    )
    before = _serialize_recipe_before(db, family_id=family_id, recipe=recipe)
    if action == "delete":
        return {
            "draftType": "recipe",
            "schemaVersion": "recipe_operation.v1",
            "action": "delete",
            "targetId": recipe.id,
            "expectedRowVersion": expected_row_version,
            "before": before,
            "payload": {"reason": str((payload.get("payload") or {}).get("reason") or "")},
        }
    incoming_payload = payload.get("payload")
    if not isinstance(incoming_payload, dict):
        raise ValueError("更新菜谱操作必须提供 payload 对象")
    recipe_input = dict(incoming_payload)
    for optional_key in ("tips", "scene_tags", "media_ids", "mediaIds"):
        if recipe_input.get(optional_key) is None:
            recipe_input.pop(optional_key, None)
    # Preserve existing step_ingredients on update when a step omits step_ingredients (or passes null);
    # an explicit empty list `[]` still clears step_ingredients intentionally.
    raw_steps = recipe_input.get("steps")
    existing_steps = list(recipe.steps or [])
    if isinstance(raw_steps, list) and existing_steps:
        existing_by_id = {step.id: step for step in existing_steps if step.id}
        existing_by_title: dict[str, list[Any]] = {}
        for step in existing_steps:
            title_key = (step.title or "").strip().lower()
            if title_key:
                existing_by_title.setdefault(title_key, []).append(step)
        merged_steps: list[Any] = []
        for index, raw_step in enumerate(raw_steps):
            if not isinstance(raw_step, dict):
                merged_steps.append(raw_step)
                continue
            step_copy = dict(raw_step)
            if "step_ingredients" not in step_copy or step_copy.get("step_ingredients") is None:
                matched_existing = None
                step_id = str(step_copy.get("id") or "").strip()
                if step_id and step_id in existing_by_id:
                    matched_existing = existing_by_id[step_id]
                else:
                    title_key = str(step_copy.get("title") or "").strip().lower()
                    title_matches = existing_by_title.get(title_key, []) if title_key else []
                    if len(title_matches) == 1:
                        matched_existing = title_matches[0]
                    elif len(raw_steps) == len(existing_steps):
                        matched_existing = existing_steps[index]
                if matched_existing is not None:
                    existing_si = normalize_step_ingredients(getattr(matched_existing, "step_ingredients", None))
                    if existing_si:
                        step_copy["step_ingredients"] = existing_si
            merged_steps.append(step_copy)
        recipe_input["steps"] = merged_steps
    normalized = _strip_transport_fields(CreateRecipeRequest.model_validate(recipe_input).model_dump(mode="json"))
    existing_ingredient_ids = {
        item.ingredient_id
        for item in recipe.ingredient_items
        if item.ingredient_id
    }
    normalized = _normalize_recipe_fields(
        db,
        family_id=family_id,
        payload=normalized,
        allowed_archived_ingredient_ids=existing_ingredient_ids,
    )
    if incoming_payload.get("media_ids") is None and incoming_payload.get("mediaIds") is None:
        normalized["media_ids"] = _bound_media_ids(
            db,
            family_id=family_id,
            entity_type="recipe",
            entity_id=recipe.id,
        )
    return {
        "draftType": "recipe",
        "schemaVersion": "recipe_operation.v1",
        "action": "update",
        "targetId": recipe.id,
        "expectedRowVersion": expected_row_version,
        "before": before,
        "payload": normalized,
    }

def _build_recipe_cook_preview(
    db: Session,
    *,
    family_id: str,
    recipe: Recipe,
    servings: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    preview, shortages = build_cook_inventory_plan(
        db,
        family_id=family_id,
        recipe=recipe,
        servings=servings,
        today=_today_for_family(family_id),
    )
    presence_ingredient_ids = [
        item.ingredient.id
        for item in preview
        if item.quantity_tracking_mode == IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY.value
    ]
    states_by_ingredient_id = {
        state.ingredient_id: state
        for state in db.scalars(
            select(IngredientInventoryState).where(
                IngredientInventoryState.family_id == family_id,
                IngredientInventoryState.ingredient_id.in_(presence_ingredient_ids),
            )
        )
    } if presence_ingredient_ids else {}

    boundaries_by_ingredient_id: dict[str, dict[str, Any]] = {}
    batch_ids_by_ingredient_id: dict[str, set[str]] = {}
    for item in preview:
        ingredient = item.ingredient
        state = states_by_ingredient_id.get(ingredient.id)
        boundary = boundaries_by_ingredient_id.setdefault(
            ingredient.id,
            {
                "ingredientId": ingredient.id,
                "quantityTrackingMode": item.quantity_tracking_mode,
                "expectedIngredientRowVersion": int(ingredient.row_version),
                "stateId": state.id if state is not None else None,
                "expectedStateRowVersion": int(state.row_version) if state is not None else None,
                "batches": [],
            },
        )
        batch_ids = batch_ids_by_ingredient_id.setdefault(ingredient.id, set())
        for deduction in item.deductions:
            if deduction.item.id in batch_ids:
                continue
            boundary["batches"].append(
                {
                    "inventoryItemId": deduction.item.id,
                    "expectedRowVersion": int(deduction.item.row_version),
                }
            )
            batch_ids.add(deduction.item.id)

    return (
        jsonable_encoder([serialize_cook_preview_item(item) for item in preview]),
        jsonable_encoder(shortages),
        list(boundaries_by_ingredient_id.values()),
    )
