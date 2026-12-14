from __future__ import annotations
from app.core.enums import IngredientQuantityTrackingMode, MealType
from app.models.domain import Ingredient, IngredientInventoryState, Recipe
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
from app.services.inventory_usage import build_cook_inventory_plan, serialize_cook_preview_item, tracks_quantity
from app.services.recipe_ingredient_refs import normalize_recipe_ingredient_items
from app.services.recipe_writes import normalize_step_images, normalize_step_ingredients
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
            "step_images": normalize_step_images(step.get("step_images")),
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

    raw_allow_partial = (
        payload.get("allowPartialInventoryDeduction")
        if "allowPartialInventoryDeduction" in payload
        else payload.get("allow_partial_inventory_deduction")
    )
    if raw_allow_partial is None:
        allow_partial_inventory_deduction = False
    elif isinstance(raw_allow_partial, bool):
        allow_partial_inventory_deduction = raw_allow_partial
    else:
        raise ValueError("allowPartialInventoryDeduction 必须是布尔值")

    preview_items, shortages, inventory_boundaries = _build_recipe_cook_preview(
        db,
        family_id=family_id,
        recipe=recipe,
        servings=request.servings,
        allow_partial_deduction=allow_partial_inventory_deduction,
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
        "allowPartialInventoryDeduction": allow_partial_inventory_deduction,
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

def _match_incoming_steps_to_existing(
    raw_steps: list[Any],
    existing_steps: list[Any],
) -> dict[int, int]:
    existing_index_by_id = {
        step.id: idx for idx, step in enumerate(existing_steps) if step.id
    }
    existing_indices_by_title: dict[str, list[int]] = {}
    for idx, step in enumerate(existing_steps):
        title_key = (step.title or "").strip().lower()
        if title_key:
            existing_indices_by_title.setdefault(title_key, []).append(idx)

    incoming_title_counts: dict[str, int] = {}
    for raw_step in raw_steps:
        if isinstance(raw_step, dict):
            title_key = str(raw_step.get("title") or "").strip().lower()
            if title_key:
                incoming_title_counts[title_key] = incoming_title_counts.get(title_key, 0) + 1

    matched_existing_index: dict[int, int] = {}
    consumed_existing_indices: set[int] = set()
    # Pass 1: 1-to-1 match by explicit step id or mutually-unique step title
    for index, raw_step in enumerate(raw_steps):
        if not isinstance(raw_step, dict):
            continue
        step_id = str(raw_step.get("id") or "").strip()
        if step_id and step_id in existing_index_by_id:
            existing_idx = existing_index_by_id[step_id]
            if existing_idx not in consumed_existing_indices:
                matched_existing_index[index] = existing_idx
                consumed_existing_indices.add(existing_idx)
                continue
        title_key = str(raw_step.get("title") or "").strip().lower()
        if (
            title_key
            and incoming_title_counts.get(title_key) == 1
            and len(existing_indices_by_title.get(title_key, [])) == 1
        ):
            existing_idx = existing_indices_by_title[title_key][0]
            if existing_idx not in consumed_existing_indices:
                matched_existing_index[index] = existing_idx
                consumed_existing_indices.add(existing_idx)

    # Pass 2: positional fallback only for same-length updates, unconsumed slot, and compatible title
    if len(raw_steps) == len(existing_steps):
        for index, raw_step in enumerate(raw_steps):
            if index in matched_existing_index or index in consumed_existing_indices:
                continue
            if not isinstance(raw_step, dict):
                continue
            new_title = str(raw_step.get("title") or "").strip().lower()
            old_title = (existing_steps[index].title or "").strip().lower()
            if (
                not new_title
                or not old_title
                or old_title == new_title
                or old_title in new_title
                or new_title in old_title
            ):
                matched_existing_index[index] = index
                consumed_existing_indices.add(index)
    return matched_existing_index


def backfill_recipe_update_step_images(
    db: Session,
    *,
    family_id: str,
    recipe: Recipe,
    raw_steps: list[Any],
) -> list[Any]:
    """Preserve live step_images on update proposals when a step omits step_images (or passes null).

    Only backfills media IDs still actively bound to the target recipe (`recipe` or `recipe_step`)
    so dangling JSON entries never self-lock AI updates. Explicit `[]` clears intentionally.
    """
    existing_steps = list(recipe.steps or [])
    if not existing_steps:
        return raw_steps
    live_media_ids = set(
        _bound_media_ids(db, family_id=family_id, entity_type="recipe", entity_id=recipe.id)
    ) | set(
        _bound_media_ids(db, family_id=family_id, entity_type="recipe_step", entity_id=recipe.id)
    )
    if not live_media_ids:
        return raw_steps
    matched_existing_index = _match_incoming_steps_to_existing(raw_steps, existing_steps)
    merged_steps: list[Any] = []
    for index, raw_step in enumerate(raw_steps):
        if not isinstance(raw_step, dict):
            merged_steps.append(raw_step)
            continue
        step_copy = dict(raw_step)
        if "step_images" not in step_copy or step_copy.get("step_images") is None:
            existing_idx = matched_existing_index.get(index)
            if existing_idx is not None:
                existing_imgs = [
                    entry
                    for entry in normalize_step_images(
                        getattr(existing_steps[existing_idx], "step_images", None)
                    )
                    if entry["media_id"] in live_media_ids
                ]
                if existing_imgs:
                    step_copy["step_images"] = existing_imgs
        merged_steps.append(step_copy)
    return merged_steps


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
    # Preserve existing step_ingredients on update proposals when a step omits step_ingredients
    # (or passes null); an explicit empty list `[]` clears step_ingredients intentionally.
    # Never backfill during `phase="approval"` so user-submitted approval edits are respected verbatim.
    raw_steps = recipe_input.get("steps")
    existing_steps = list(recipe.steps or [])
    backfilled_step_indices: set[int] = set()
    if phase == "proposal" and isinstance(raw_steps, list) and existing_steps:
        matched_existing_index = _match_incoming_steps_to_existing(raw_steps, existing_steps)
        live_recipe_media_ids = set(
            _bound_media_ids(db, family_id=family_id, entity_type="recipe", entity_id=recipe.id)
        ) | set(
            _bound_media_ids(db, family_id=family_id, entity_type="recipe_step", entity_id=recipe.id)
        )

        merged_steps: list[Any] = []
        for index, raw_step in enumerate(raw_steps):
            if not isinstance(raw_step, dict):
                merged_steps.append(raw_step)
                continue
            step_copy = dict(raw_step)
            existing_idx = matched_existing_index.get(index)
            if "step_ingredients" not in step_copy or step_copy.get("step_ingredients") is None:
                if existing_idx is not None:
                    existing_si = normalize_step_ingredients(
                        getattr(existing_steps[existing_idx], "step_ingredients", None)
                    )
                    if existing_si:
                        step_copy["step_ingredients"] = existing_si
                        backfilled_step_indices.add(index)
            if "step_images" not in step_copy or step_copy.get("step_images") is None:
                if existing_idx is not None and live_recipe_media_ids:
                    existing_imgs = [
                        entry
                        for entry in normalize_step_images(
                            getattr(existing_steps[existing_idx], "step_images", None)
                        )
                        if entry["media_id"] in live_recipe_media_ids
                    ]
                    if existing_imgs:
                        step_copy["step_images"] = existing_imgs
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
    if backfilled_step_indices:
        before_ingredient_names = {
            item.ingredient_name.strip().lower()
            for item in recipe.ingredient_items
            if item.ingredient_name and item.ingredient_name.strip()
        }
        after_ingredient_names = {
            str(item.get("ingredient_name") or "").strip().lower()
            for item in (normalized.get("ingredient_items") or [])
            if isinstance(item, dict) and str(item.get("ingredient_name") or "").strip()
        }
        removed_ingredient_names = before_ingredient_names - after_ingredient_names
        servings_changed = normalized.get("servings") != recipe.servings
        normalized_steps = normalized.get("steps") or []
        for idx in backfilled_step_indices:
            if idx >= len(normalized_steps) or not isinstance(normalized_steps[idx], dict):
                continue
            cleaned_si: list[dict[str, Any]] = []
            for entry in normalized_steps[idx].get("step_ingredients") or []:
                if not isinstance(entry, dict):
                    continue
                name_key = str(entry.get("ingredient_name") or "").strip().lower()
                if name_key in removed_ingredient_names:
                    continue
                if servings_changed:
                    cleaned_si.append(
                        {
                            "ingredient_name": entry.get("ingredient_name", ""),
                            "quantity": None,
                            "unit": "",
                            "note": entry.get("note", ""),
                        }
                    )
                else:
                    cleaned_si.append(entry)
            normalized_steps[idx]["step_ingredients"] = cleaned_si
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
    allow_partial_deduction: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    preview, shortages = build_cook_inventory_plan(
        db,
        family_id=family_id,
        recipe=recipe,
        servings=servings,
        today=_today_for_family(family_id),
        allow_partial_deduction=allow_partial_deduction,
    )
    linked_ingredient_ids = sorted(
        {
            item.ingredient_id
            for item in recipe.ingredient_items
            if item.ingredient_id
        }
    )
    linked_ingredients = (
        list(
            db.scalars(
                select(Ingredient)
                .where(
                    Ingredient.family_id == family_id,
                    Ingredient.id.in_(linked_ingredient_ids),
                )
                .order_by(Ingredient.id.asc())
            )
        )
        if linked_ingredient_ids
        else []
    )
    presence_ingredient_ids = sorted(
        {
            *(
                ingredient.id
                for ingredient in linked_ingredients
                if not tracks_quantity(ingredient)
            ),
            *(
                item.ingredient.id
                for item in preview
                if item.quantity_tracking_mode == IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY.value
            ),
        }
    )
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
    for ingredient in linked_ingredients:
        tracking_mode = (
            IngredientQuantityTrackingMode.TRACK_QUANTITY.value
            if tracks_quantity(ingredient)
            else IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY.value
        )
        state = states_by_ingredient_id.get(ingredient.id)
        boundaries_by_ingredient_id[ingredient.id] = {
            "ingredientId": ingredient.id,
            "quantityTrackingMode": tracking_mode,
            "expectedIngredientRowVersion": int(ingredient.row_version),
            "stateId": state.id if state is not None else None,
            "expectedStateRowVersion": int(state.row_version) if state is not None else None,
            "batches": [],
        }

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
