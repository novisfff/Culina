from __future__ import annotations

from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.services.ai_contracts.draft_contracts import (
    DraftContractCapabilities,
    generated_recipe_cook_version,
    select_recipe_cook_generation_version,
)
from app.services.ai_contracts.errors import ToolExecutionError
from app.ai.skills.registry import build_workspace_skill_registry
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.common import entity_media_map, first_entity_media, register_tool, row_version_int
from app.services.ai_contracts.draft_validation import normalize_recipe_cook_draft, normalize_recipe_draft_for_tools
from app.ai.tools.registry import ToolRegistry
from app.ai.tools.schemas import (
    READ_BY_ID_INPUT,
    RECIPE_COOK_DRAFT_INPUT_SCHEMA,
    RECIPE_COOK_DRAFT_SCHEMA,
    RECIPE_TOOL_DRAFT_INPUT_SCHEMA,
    SEARCH_INPUT,
    draft_input_schema,
    draft_output_schema,
)
from app.ai.workflows.orchestrator.continuation import normalize_continuation
from app.ai.workflows.orchestrator.product_continuations import ContinuationBuildError, build_recipe_shortage_continuation
from app.ai.workflows.orchestrator.profiles import MAIN_WORKSPACE_PROFILE
from app.ai.workflows.runner_support.attachments import (
    validate_current_attachment_ids,
    validate_recipe_step_attachment_ids,
)
from app.models.domain import Food, FoodPlanItem, Ingredient, Recipe
from app.repos.media import get_recipe_media_map
from app.services.ai_contracts.drafts import (
    RecipeToolDraftModel,
    export_draft_json_schema,
)
from app.services.clock import today_for_family
from app.services.ingredient_units import UnitConversionError
from app.services.inventory_usage import (
    build_cook_inventory_plan,
    load_available_inventory_by_ingredient,
    load_presence_states_for_ingredients,
    serialize_cook_preview_item,
    tracks_quantity,
)
from app.services.search.hybrid import hybrid_search
from app.services.serializers import serialize_recipe

RECIPE_TOOL_DRAFT_SCHEMA: dict[str, Any] = export_draft_json_schema(
    RecipeToolDraftModel,
    description=(
        "菜谱草稿（recipe_operation.v1）：统一填 action(create/update/delete)+payload"
        "（create/update 填 title/servings/prep_minutes/difficulty/ingredient_items/steps，update/delete 必填 targetId+expectedRowVersion）；不可提交空对象。"
    ),
)

RECIPE_ITEM_OUTPUT = {
    "type": "object",
    "required": ["id", "title", "servings", "prepMinutes", "difficulty", "foodIds", "favorite", "rowVersion", "updatedAt"],
    "properties": {
        "id": {"type": "string"},
        "title": {"type": "string"},
        "image": {"type": ["object", "null"]},
        "servings": {"type": "integer", "minimum": 1},
        "prepMinutes": {"type": "integer", "minimum": 0},
        "difficulty": {"type": "string"},
        "sceneTags": {"type": "array", "items": {"type": "string"}},
        "foodIds": {"type": "array", "items": {"type": "string"}},
        "favorite": {"type": "boolean"},
        "rowVersion": {"type": "integer", "minimum": 1},
        "updatedAt": {"type": ["string", "null"]},
        "ingredients": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["ingredientId", "name", "quantity", "unit"],
                "properties": {
                    "ingredientId": {"type": ["string", "null"]},
                    "name": {"type": "string"},
                    "quantity": {"type": "number"},
                    "unit": {"type": "string"},
                    "note": {"type": ["string", "null"]},
                },
            },
        },
    },
}

RECIPE_SEARCH_OUTPUT = {
    "type": "object",
    "required": ["count", "hasMore", "items"],
    "properties": {
        "count": {"type": "integer", "minimum": 0},
        "hasMore": {"type": "boolean"},
        "items": {"type": "array", "items": RECIPE_ITEM_OUTPUT},
    },
}

RECIPE_READ_OUTPUT = {
    "type": "object",
    "required": ["item"],
    "properties": {
        "item": {
            "type": "object",
            "required": ["id", "title", "rowVersion", "linkedFoods"],
            "properties": {
                "rowVersion": {"type": "integer", "minimum": 1},
                "linkedFoods": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["id", "name", "favorite", "rowVersion"],
                        "properties": {
                            "id": {"type": "string"},
                            "name": {"type": "string"},
                            "favorite": {"type": "boolean"},
                            "rowVersion": {"type": "integer", "minimum": 1},
                        },
                    },
                },
            },
        }
    },
}


def recipe_search(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    limit = int(payload.get("limit") or 24)
    offset = int(payload.get("offset") or 0)
    query = str(payload.get("query") or "").strip()
    ids = [str(item).strip() for item in payload.get("ids") or [] if str(item).strip()]
    exact = bool(payload.get("exact"))
    category = str(payload.get("category") or "").strip()
    if query and not exact and not ids:
        search_result = hybrid_search(
            context.db,
            family_id=context.family_id,
            user_id=context.user_id,
            query=query,
            scopes=["recipe"],
            limit=max(limit + offset + 1, 80),
            offset=0,
        )
        search_ids = [item.entity_id for item in search_result.items if item.entity_type == "recipe"]
        if not search_ids:
            recipes: list[Recipe] = []
        else:
            statement = (
                select(Recipe)
                .options(selectinload(Recipe.ingredient_items), selectinload(Recipe.foods))
                .where(
                    Recipe.family_id == context.family_id,
                    Recipe.archived_at.is_(None),
                    Recipe.id.in_(search_ids),
                )
            )
            if category:
                statement = statement.where(Recipe.scene_tags.contains([category]))
            recipes_by_id = {item.id: item for item in context.db.scalars(statement)}
            recipes = [recipes_by_id[item_id] for item_id in search_ids if item_id in recipes_by_id]
            recipes = recipes[offset : offset + limit + 1]
        return _recipe_search_response(context, recipes, limit=limit)

    statement = (
        select(Recipe)
        .options(selectinload(Recipe.ingredient_items), selectinload(Recipe.foods))
        .where(Recipe.family_id == context.family_id, Recipe.archived_at.is_(None))
    )
    if ids:
        statement = statement.where(Recipe.id.in_(ids))
    if category:
        statement = statement.where(Recipe.scene_tags.contains([category]))
    if query:
        if exact:
            statement = statement.where(Recipe.title == query)
    recipes = list(
        context.db.scalars(
            statement.order_by(Recipe.updated_at.desc(), Recipe.id).offset(offset).limit(limit + 1)
        )
    )
    return _recipe_search_response(context, recipes, limit=limit)


def _recipe_search_response(context: ToolContext, recipes: list[Recipe], *, limit: int) -> dict[str, Any]:
    has_more = len(recipes) > limit
    recipes = recipes[:limit]
    favorite_ids = set(context.db.scalars(select(Food.recipe_id).where(Food.family_id == context.family_id, Food.favorite.is_(True), Food.recipe_id.in_([item.id for item in recipes]))))
    media_map = entity_media_map(context.db, family_id=context.family_id, entity_types={"recipe"}, entity_ids=[item.id for item in recipes])
    return {
        "items": [
            {
                "id": item.id,
                "title": item.title,
                "image": first_entity_media(media_map, "recipe", item.id),
                "servings": item.servings,
                "prepMinutes": item.prep_minutes,
                "difficulty": item.difficulty.value if hasattr(item.difficulty, "value") else str(item.difficulty),
                "sceneTags": item.scene_tags or [],
                "foodIds": [food.id for food in item.foods],
                "favorite": item.id in favorite_ids,
                "rowVersion": row_version_int(item.row_version),
                "updatedAt": item.updated_at.isoformat() if item.updated_at is not None else None,
                "ingredients": [
                    {
                        "ingredientId": ingredient.ingredient_id,
                        "name": ingredient.ingredient_name,
                        "quantity": float(ingredient.quantity),
                        "unit": ingredient.unit,
                        "note": ingredient.note,
                    }
                    for ingredient in item.ingredient_items
                ],
            }
            for item in recipes
        ],
        "count": len(recipes),
        "hasMore": has_more,
    }


def recipe_read_by_id(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    recipe_id = str(payload["id"])
    recipe = context.db.scalar(
        select(Recipe)
        .options(selectinload(Recipe.ingredient_items), selectinload(Recipe.steps), selectinload(Recipe.cook_logs), selectinload(Recipe.foods))
        .where(Recipe.family_id == context.family_id, Recipe.id == recipe_id)
    )
    if recipe is None:
        owner_family_id = context.db.scalar(select(Recipe.family_id).where(Recipe.id == recipe_id))
        raise ToolExecutionError(
            "菜谱不存在或不属于当前家庭",
            code="unknown_entity_id" if owner_family_id is None else "family_scope_violation",
        )
    media_map = get_recipe_media_map(
        context.db,
        family_id=context.family_id,
        recipe_ids=[recipe.id],
    )
    favorite = context.db.scalar(select(Food.id).where(Food.family_id == context.family_id, Food.recipe_id == recipe.id, Food.favorite.is_(True)))
    return {
        "item": {
            **serialize_recipe(recipe, media_map),
            "rowVersion": row_version_int(recipe.row_version),
            "favorite": favorite is not None,
            "linkedFoods": [
                {
                    "id": food.id,
                    "name": food.name,
                    "favorite": bool(getattr(food, "favorite", False)),
                    "rowVersion": row_version_int(food.row_version),
                }
                for food in recipe.foods
            ],
        }
    }


def recipe_create_draft(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    draft = payload.get("draft") if isinstance(payload.get("draft"), dict) else {}
    normalized = normalize_recipe_draft_for_tools(context.db, family_id=context.family_id, payload=draft)
    action = str(normalized.get("action") or "")
    recipe_payload = normalized.get("payload") if action in {"create", "update"} else None
    if isinstance(recipe_payload, dict):
        target_recipe_id = str(normalized.get("targetId") or "") or None
        recipe_payload["media_ids"] = validate_current_attachment_ids(
            context.db,
            family_id=context.family_id,
            requested_media_ids=recipe_payload.get("media_ids") or [],
            current_attachments=context.current_message_attachments,
            existing_entity_type="recipe" if action == "update" else None,
            existing_entity_id=target_recipe_id if action == "update" else None,
        )
        validate_recipe_step_attachment_ids(
            context.db,
            family_id=context.family_id,
            steps=recipe_payload.get("steps"),
            current_attachments=context.current_message_attachments,
            existing_recipe_id=target_recipe_id if action == "update" else None,
        )
    ingredients = (
        normalized["payload"].get("ingredient_items")
        if isinstance(normalized.get("payload"), dict)
        else None
    )
    item_count = len(ingredients) if isinstance(ingredients, list) and ingredients else (1 if action == "delete" else 0)
    return {"draft": normalized, "itemCount": item_count}


def recipe_preview_cook(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    recipe = context.db.scalar(
        select(Recipe)
        .options(selectinload(Recipe.ingredient_items), selectinload(Recipe.steps), selectinload(Recipe.foods))
        .where(Recipe.family_id == context.family_id, Recipe.id == str(payload["recipeId"]))
    )
    if recipe is None:
        raise ValueError("菜谱不存在或不属于当前家庭")
    if recipe.archived_at is not None:
        raise ValueError("菜谱已归档，请先恢复后再安排制作")
    servings = float(payload.get("servings") or recipe.servings)
    allow_partial = bool(payload.get("allowPartialInventoryDeduction"))
    preview, shortages = build_cook_inventory_plan(
        context.db,
        family_id=context.family_id,
        recipe=recipe,
        servings=servings,
        today=today_for_family(context.family_id),
        allow_partial_deduction=allow_partial,
    )
    plan_item_id = str(payload.get("planItemId") or "") or None
    plan_item = None
    plan_item_warning = None
    if plan_item_id:
        plan_item = context.db.scalar(
            select(FoodPlanItem)
            .options(selectinload(FoodPlanItem.food))
            .where(
                FoodPlanItem.family_id == context.family_id,
                FoodPlanItem.id == plan_item_id,
            )
        )
        if plan_item is None:
            plan_item_warning = {
                "code": "plan_item_not_found",
                "message": "计划项不存在或不属于当前家庭，已仅返回不关联计划的做菜预览。",
                "planItemId": plan_item_id,
            }
        elif plan_item.food is None or plan_item.food.recipe_id != recipe.id:
            plan_item_warning = {
                "code": "plan_item_recipe_mismatch",
                "message": "计划项不属于当前菜谱，已仅返回不关联计划的做菜预览。",
                "planItemId": plan_item_id,
            }
            plan_item = None
    result = {
        "recipe": {
            "id": recipe.id,
            "title": recipe.title,
            "servings": recipe.servings,
            "rowVersion": row_version_int(recipe.row_version),
            "updatedAt": recipe.updated_at.isoformat(),
        },
        "preview": {
            "recipe_id": recipe.id,
            "allow_partial_inventory_deduction": allow_partial,
            "preview_items": jsonable_encoder([serialize_cook_preview_item(item) for item in preview]),
            "shortages": jsonable_encoder(shortages),
        },
        "planItem": {
            "id": plan_item.id,
            "status": plan_item.status,
            "rowVersion": row_version_int(plan_item.row_version),
            "updatedAt": plan_item.updated_at.isoformat(),
        }
        if plan_item is not None
        else None,
        "planItemWarning": plan_item_warning,
    }
    if shortages:
        try:
            continuation = normalize_continuation(
                payload=build_recipe_shortage_continuation(
                    recipe_id=recipe.id,
                    shortages=shortages,
                ),
                source_skill_key="recipe_cook",
                skill_registry=build_workspace_skill_registry(),
                capability_policy=MAIN_WORKSPACE_PROFILE.capability_policy,
            )
        except ContinuationBuildError:
            continuation = None
        if continuation is not None:
            result["card"] = {
                "id": f"recipe-shortage:{recipe.id}",
                "type": "recipe_shortage",
                "title": f"{recipe.title}缺少 {len(shortages)} 项食材",
                "data": {
                    "recipeId": recipe.id,
                    "recipeTitle": recipe.title,
                    "shortages": continuation["state"]["shortages"],
                    "continuation": continuation,
                    "actionPrompt": "把缺少的食材加入购物清单",
                },
            }
    return result


def recipe_batch_preview_cook(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    raw_items = payload.get("items") if isinstance(payload.get("items"), list) else None
    servings_map: dict[str, Any] = {}
    if raw_items is not None:
        recipe_ids: list[str] = []
        seen_ids: set[str] = set()
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            rid = str(entry.get("recipeId") or "").strip()
            if not rid or rid in seen_ids:
                continue
            seen_ids.add(rid)
            recipe_ids.append(rid)
            if entry.get("servings") is not None:
                servings_map[rid] = entry.get("servings")
    else:
        raw_ids = payload.get("recipeIds") if isinstance(payload.get("recipeIds"), list) else []
        recipe_ids = list(dict.fromkeys(str(item).strip() for item in raw_ids if str(item).strip()))
        if isinstance(payload.get("servingsMap"), dict):
            servings_map = dict(payload["servingsMap"])
    if not recipe_ids:
        raise ToolExecutionError("请至少提供一个菜谱项。", code="invalid_tool_payload")

    recipes = list(
        context.db.scalars(
            select(Recipe)
            .options(selectinload(Recipe.ingredient_items))
            .where(
                Recipe.family_id == context.family_id,
                Recipe.id.in_(recipe_ids),
                Recipe.archived_at.is_(None),
            )
        )
    )
    recipes_by_id = {recipe.id: recipe for recipe in recipes}
    unresolved_ids = [rid for rid in recipe_ids if rid not in recipes_by_id]
    if unresolved_ids:
        foreign_ids = list(
            context.db.scalars(
                select(Recipe.id).where(
                    Recipe.id.in_(unresolved_ids),
                    Recipe.family_id != context.family_id,
                )
            )
        )
        if foreign_ids:
            raise ToolExecutionError(
                "部分菜谱不属于当前家庭",
                code="family_scope_violation",
            )
        if len(unresolved_ids) == len(recipe_ids):
            raise ToolExecutionError(
                "未找到指定菜谱",
                code="unknown_entity_id",
            )

    today = today_for_family(context.family_id)
    # Preload ingredients, available inventory batches, and presence states ONCE
    # across the entire batch to avoid N+1 SQL queries inside the recipe loop.
    all_ingredient_ids = sorted(
        {
            item.ingredient_id
            for recipe in recipes
            for item in recipe.ingredient_items
            if item.ingredient_id
        }
    )
    ingredients_by_id: dict[str, Ingredient] = (
        {
            ingredient.id: ingredient
            for ingredient in context.db.scalars(
                select(Ingredient).where(
                    Ingredient.family_id == context.family_id,
                    Ingredient.id.in_(all_ingredient_ids),
                )
            )
        }
        if all_ingredient_ids
        else {}
    )
    inventory_by_ingredient = (
        load_available_inventory_by_ingredient(
            context.db,
            family_id=context.family_id,
            ingredient_ids=all_ingredient_ids,
            today=today,
            ingredients_by_id=ingredients_by_id,
        )
        if all_ingredient_ids
        else {}
    )
    presence_ids = [
        ingredient_id
        for ingredient_id, ingredient in ingredients_by_id.items()
        if not tracks_quantity(ingredient)
    ]
    presence_states_by_ingredient = (
        load_presence_states_for_ingredients(
            context.db,
            family_id=context.family_id,
            ingredient_ids=presence_ids,
        )
        if presence_ids
        else {}
    )

    results: list[dict[str, Any]] = []
    total_shortage_count = 0

    for rid in recipe_ids:
        recipe = recipes_by_id.get(rid)
        if recipe is None:
            continue
        raw_servings = servings_map.get(rid)
        if raw_servings is not None:
            try:
                servings = float(raw_servings)
            except (TypeError, ValueError) as exc:
                raise ToolExecutionError(f"菜谱 {rid} 的 servings 参数无效", code="invalid_tool_payload") from exc
            if servings <= 0:
                raise ToolExecutionError(f"菜谱 {rid} 的 servings 必须大于 0", code="invalid_tool_payload")
        else:
            servings = float(recipe.servings)

        try:
            preview, shortages = build_cook_inventory_plan(
                context.db,
                family_id=context.family_id,
                recipe=recipe,
                servings=servings,
                today=today,
                inventory_by_ingredient=inventory_by_ingredient,
                presence_states_by_ingredient=presence_states_by_ingredient,
                ingredients_by_id=ingredients_by_id,
            )
        except UnitConversionError as exc:
            results.append(
                {
                    "recipeId": recipe.id,
                    "title": recipe.title,
                    "servings": servings,
                    "defaultServings": recipe.servings,
                    "rowVersion": row_version_int(recipe.row_version),
                    "canCookNow": False,
                    "matchedIngredientCount": 0,
                    "totalIngredientCount": len(recipe.ingredient_items),
                    "shortageCount": 0,
                    "expiringMatchCount": 0,
                    "expiringPriorityScore": 0,
                    "shortages": [],
                    "previewItems": [],
                    "conversionError": str(exc),
                }
            )
            continue
        expiring_match_count = 0
        expiring_priority_score = 0
        matched_ingredient_count = 0
        compact_preview: list[dict[str, Any]] = []

        shortage_dicts: list[dict[str, Any]] = [
            shortage.as_dict() if hasattr(shortage, "as_dict") else dict(shortage)
            for shortage in shortages
        ]
        # `build_cook_inventory_plan` with `allow_partial_deduction=False` appends
        # to `preview` strictly for satisfied ingredient rows, so counting per
        # preview row remains accurate even when a recipe references the same
        # ingredient across multiple rows.
        for plan_item in preview:
            uses_expiring = False
            soonest_expiry_days: int | None = None
            for deduction in plan_item.deductions:
                expiry_date = getattr(deduction.item, "expiry_date", None)
                if expiry_date is not None:
                    days_left = (expiry_date - today).days
                    if soonest_expiry_days is None or days_left < soonest_expiry_days:
                        soonest_expiry_days = days_left
                    if 0 <= days_left <= 5:
                        uses_expiring = True
                        expiring_priority_score += max(1, 6 - days_left)
            if uses_expiring:
                expiring_match_count += 1
            ingredient_id = (
                plan_item.ingredient.id
                if plan_item.ingredient is not None and plan_item.ingredient.id in ingredients_by_id
                else None
            )
            ingredient_name = (
                plan_item.ingredient.name
                if plan_item.ingredient is not None
                else str(getattr(plan_item.ingredient_item, "ingredient_name", "") or "")
            )
            matched_ingredient_count += 1
            compact_preview.append(
                {
                    "ingredientId": ingredient_id,
                    "ingredientName": ingredient_name,
                    "requestedQuantity": float(plan_item.requested_quantity),
                    "unit": str(getattr(plan_item.ingredient_item, "unit", "") or ""),
                    "deductionCount": len(plan_item.deductions),
                    "usesExpiringBatch": uses_expiring,
                    "soonestExpiryDays": soonest_expiry_days,
                }
            )

        encoded_shortages = [
            {
                "ingredientId": (
                    shortage.get("ingredient_id")
                    if shortage.get("ingredient_id") in ingredients_by_id
                    else None
                ),
                "ingredientName": str(shortage.get("ingredient_name") or ""),
                "requiredQuantity": float(shortage.get("required_quantity") or 0),
                "availableQuantity": float(shortage.get("available_quantity") or 0),
                "missingQuantity": float(shortage.get("missing_quantity") or 0),
                "unit": str(shortage.get("unit") or ""),
                "shortageType": str(shortage.get("shortage_type") or "quantity"),
            }
            for shortage in shortage_dicts
        ]
        total_shortage_count += len(encoded_shortages)
        total_ingredients = len(recipe.ingredient_items)
        results.append(
            {
                "recipeId": recipe.id,
                "title": recipe.title,
                "servings": servings,
                "defaultServings": recipe.servings,
                "rowVersion": row_version_int(recipe.row_version),
                "canCookNow": len(encoded_shortages) == 0,
                "matchedIngredientCount": matched_ingredient_count,
                "totalIngredientCount": total_ingredients,
                "shortageCount": len(encoded_shortages),
                "expiringMatchCount": expiring_match_count,
                "expiringPriorityScore": expiring_priority_score,
                "shortages": encoded_shortages,
                "previewItems": compact_preview,
            }
        )

    results.sort(
        key=lambda item: (
            1 if item.get("conversionError") else 0,
            0 if item["canCookNow"] else 1,
            -int(item["expiringPriorityScore"]),
            int(item["shortageCount"]),
            str(item["title"]),
            str(item["recipeId"]),
        )
    )
    return {
        "count": len(results),
        "rankedRecipeIds": [item["recipeId"] for item in results],
        "missingRecipeIds": unresolved_ids,
        "totalShortageCount": total_shortage_count,
        "items": results,
    }


def recipe_create_cook_draft(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    import logging

    draft = payload.get("draft") if isinstance(payload.get("draft"), dict) else {}
    # Gate generation by the current request's capabilities before any draft persistence.
    schema_version = select_recipe_cook_generation_version(
        DraftContractCapabilities(values=frozenset(context.generation_contracts or ())),
        generated_version=generated_recipe_cook_version(),
    )
    draft = {**draft, "schemaVersion": schema_version}
    normalized = normalize_recipe_cook_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        payload=draft,
    )
    logging.getLogger(__name__).info(
        "ai_recipe_cook event=generated version=%s",
        normalized.get("schemaVersion"),
    )
    return {
        "draft": normalized,
        "itemCount": len(normalized["previewItems"]),
    }


def register_recipe_tools(registry: ToolRegistry) -> None:
    register_tool(
        registry,
        name="recipe.search",
        display_name="菜谱库",
        description="搜索当前家庭菜谱。",
        side_effect="read",
        handler=recipe_search,
        input_schema=SEARCH_INPUT,
        output_schema=RECIPE_SEARCH_OUTPUT,
        requires_followup=True,
        followup_hint="菜谱检索后必须说明候选、请求用户选择，或继续读取详情/生成草稿。",
    )
    register_tool(
        registry,
        name="recipe.read_by_id",
        display_name="菜谱详情",
        description="读取当前家庭指定菜谱的完整资料。",
        side_effect="read",
        handler=recipe_read_by_id,
        input_schema=READ_BY_ID_INPUT,
        output_schema=RECIPE_READ_OUTPUT,
        requires_followup=True,
        followup_hint="读取菜谱详情后必须说明可用信息、请求补充信息，或继续预览/生成草稿。",
    )
    register_tool(
        registry,
        name="recipe.create_draft",
        display_name="菜谱确认表单",
        description=(
            "生成菜谱可编辑草稿（recipe_operation.v1），不直接写入业务表。统一填 action 与 payload："
            "新建填 action='create' 并在 payload 中填 title、servings、prep_minutes、difficulty、ingredient_items、steps（步骤仅 text 必填，多动作步骤建议用受限轻 Markdown 如 `1. `、`**重点**`、`> 提示`，建议附带 step_ingredients 标注本步用料）；"
            "修改/删除填 action='update'|'delete'、targetId、expectedRowVersion 与 payload（更新时请从 recipe.read_by_id 保留或同步更新既有步骤的 step_ingredients 与 step_images，未改动步骤图时省略即可保留）。"
            "做菜扣减库存请改用 recipe.create_cook_draft。"
            "食材 ingredient_id 必须来自 catalog.resolve(kind='ingredient') 或 `$ref:`，draftType/schemaVersion 可省略。"
        ),
        side_effect="draft",
        handler=recipe_create_draft,
        input_schema=draft_input_schema(RECIPE_TOOL_DRAFT_INPUT_SCHEMA),
        output_schema=draft_output_schema(RECIPE_TOOL_DRAFT_SCHEMA),
        draft_types=["recipe"],
        allow_strict_mode=False,
    )
    register_tool(
        registry,
        name="recipe.preview_cook",
        display_name="做菜扣减预览",
        description="预览指定菜谱按当前份数的库存扣减和缺料情况。",
        side_effect="read",
        handler=recipe_preview_cook,
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["recipeId"],
            "properties": {
                "recipeId": {"type": "string", "minLength": 1, "description": "要预览做菜的当前家庭菜谱 ID。"},
                "servings": {"type": "number", "exclusiveMinimum": 0, "description": "可选：预计制作份数，不传按菜谱默认份数计算。"},
                "planItemId": {"type": "string", "minLength": 1, "description": "可选：关联的餐食计划项 ID，用于返回其状态与并发版本号。"},
                "allowPartialInventoryDeduction": {"type": "boolean", "description": "可选：为 true 时在库存不足时预览仅扣减现有库存并跳过缺料项（默认 false）。"},
            },
        },
        output_schema={
            "type": "object",
            "required": ["recipe", "preview"],
            "properties": {
                "recipe": {
                    "type": "object",
                    "required": ["id", "title", "servings", "rowVersion"],
                    "properties": {
                        "id": {"type": "string"},
                        "title": {"type": "string"},
                        "servings": {"type": "integer", "minimum": 1},
                        "rowVersion": {"type": "integer", "minimum": 1},
                        "updatedAt": {"type": ["string", "null"]},
                    },
                },
                "preview": {"type": "object"},
                "planItem": {
                    "type": ["object", "null"],
                    "required": ["id", "status", "rowVersion"],
                    "properties": {
                        "id": {"type": "string"},
                        "status": {"type": "string"},
                        "rowVersion": {"type": "integer", "minimum": 1},
                        "updatedAt": {"type": ["string", "null"]},
                    },
                },
                "planItemWarning": {"type": ["object", "null"]},
                "card": {
                    "type": "object",
                    "required": ["id", "type", "title", "data"],
                    "properties": {
                        "id": {"type": "string"},
                        "type": {"type": "string", "enum": ["recipe_shortage"]},
                        "title": {"type": "string"},
                        "data": {"type": "object"},
                    },
                },
            },
        },
        output_types=["recipe_shortage"],
        requires_followup=True,
        followup_hint="做菜预览后必须说明库存扣减和缺料情况、请求补充信息，或生成 recipe_cook 草稿。",
    )
    register_tool(
        registry,
        name="recipe.batch_preview_cook",
        display_name="批量做菜库存匹配预览",
        description="单次批量预览最多 20 道候选菜谱的库存匹配、精确缺料与临期消耗优先分，适合多菜筛选和周计划汇总缺料。",
        side_effect="read",
        handler=recipe_batch_preview_cook,
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["items"],
            "properties": {
                "items": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 20,
                    "description": "要批量预演库存匹配的菜谱项列表（1~20 项）。",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["recipeId"],
                        "properties": {
                            "recipeId": {"type": "string", "minLength": 1, "description": "菜谱 ID。"},
                            "servings": {
                                "type": ["number", "null"],
                                "exclusiveMinimum": 0,
                                "description": "可选：制作份数，不传则按菜谱默认份数计算。",
                            },
                        },
                    },
                },
            },
        },
        output_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["count", "rankedRecipeIds", "missingRecipeIds", "totalShortageCount", "items"],
            "properties": {
                "count": {"type": "integer", "minimum": 0},
                "rankedRecipeIds": {"type": "array", "items": {"type": "string"}},
                "missingRecipeIds": {"type": "array", "items": {"type": "string"}},
                "totalShortageCount": {"type": "integer", "minimum": 0},
                "items": {"type": "array", "items": {"type": "object"}},
            },
        },
        requires_followup=True,
        followup_hint="批量做菜预览后必须结合临期优先分与缺料情况做筛选、说明缺料，或继续生成计划/做菜/购物草稿。",
    )
    register_tool(
        registry,
        name="recipe.create_cook_draft",
        display_name="做菜确认表单",
        description=(
            "生成做菜扣减库存与可选餐食记录草稿，不直接写入库存或餐食记录。"
            "必填 recipeId；可选 servings/date/mealType（不传由服务端按菜谱默认份数与家庭今天补齐）；"
            "按餐食计划做菜时附带 planItemId 与 expectedPlanItemRowVersion；"
            "用户确认跳过 0 库存调料或缺料项时可传 allowPartialInventoryDeduction=true。"
            "previewItems/shortages/inventoryBoundaries 由后端按库存重算，draftType/schemaVersion 可省略。"
        ),
        side_effect="draft",
        handler=recipe_create_cook_draft,
        input_schema=draft_input_schema(RECIPE_COOK_DRAFT_INPUT_SCHEMA),
        output_schema=draft_output_schema(RECIPE_COOK_DRAFT_SCHEMA),
        draft_types=["recipe_cook"],
        allow_strict_mode=True,
    )
