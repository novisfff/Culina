from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.ai_contracts.errors import ToolExecutionError
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.common import register_tool
from app.ai.tools.registry import ToolRegistry
from app.core.utils import create_id
from app.models.domain import AIRunTapeEntry, AITaskDraft, Ingredient
from app.services.clock import today_for_family
from app.services.dietary_avoidances import (
    collect_effective_family_avoidances,
    ingredient_matches_avoidances,
    match_avoidance_terms,
)
from app.services.ingredient_inventory_state import state_is_usable
from app.services.inventory_usage import (
    inventory_remaining_in_default,
    load_available_inventory_by_ingredient,
    load_presence_states_for_ingredients,
    tracks_quantity,
)


MEAL_IDEA_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["title", "ingredientIds", "reason"],
    "properties": {
        "title": {
            "type": "string",
            "minLength": 1,
            "maxLength": 120,
            "description": "建议菜名或餐食创意标题。",
        },
        "ingredientIds": {
            "type": "array",
            "minItems": 1,
            "maxItems": 30,
            "description": "该创意用到的当前家庭真实食材 ID 列表（1~30 项，必须传 Ingredient.id，不要传库存批次 ID 或 foodId）。",
            "items": {"type": "string", "minLength": 1, "maxLength": 64},
        },
        "reason": {
            "type": "string",
            "minLength": 1,
            "maxLength": 500,
            "description": "推荐该餐食想法的理由（如消耗哪些现有/临期食材、贴合家庭偏好）。",
        },
        "preparationSummary": {
            "type": ["string", "null"],
            "maxLength": 500,
            "description": "可选：简要做法步骤概述，帮助用户判断是否想做。",
        },
    },
}

MEAL_IDEA_INGREDIENT_OUTPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["ingredientId", "name", "quantityMode", "availableQuantity", "unit", "available"],
    "properties": {
        "ingredientId": {"type": "string"},
        "name": {"type": "string"},
        "quantityMode": {"type": "string", "enum": ["track_quantity", "not_track_quantity"]},
        "availableQuantity": {"type": ["string", "null"]},
        "unit": {"type": ["string", "null"]},
        "available": {"type": "boolean"},
    },
}

MEAL_IDEA_OUTPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["card"],
    "properties": {
        "card": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "type", "title", "data"],
            "properties": {
                "id": {"type": "string"},
                "type": {"type": "string", "enum": ["meal_idea_proposal"]},
                "title": {"type": "string"},
                "data": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["title", "reason", "ingredientIds", "ingredients", "preparationSummary"],
                    "properties": {
                        "title": {"type": "string"},
                        "reason": {"type": "string"},
                        "ingredientIds": {"type": "array", "items": {"type": "string"}},
                        "ingredients": {"type": "array", "items": MEAL_IDEA_INGREDIENT_OUTPUT},
                        "preparationSummary": {"type": ["string", "null"]},
                    },
                },
            },
        }
    },
}


def _decimal_text(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _require_empty_library_searches(context: ToolContext) -> None:
    latest_counts: dict[str, tuple[str, int | None]] = {}
    for result in reversed(context.tool_results):
        if result.name in {"food.search", "recipe.search"} and result.name not in latest_counts:
            raw_count = result.output.get("count") if isinstance(result.output, dict) else None
            count = raw_count if type(raw_count) is int and raw_count >= 0 else None
            latest_counts[result.name] = (result.status, count)

    if set(latest_counts) != {"food.search", "recipe.search"} and context.run_id and isinstance(context.db, Session):
        # Cross-resume fallback: inspect same-run tape entries in reverse, stopping if
        # a food_profile or recipe draft was executed (invalidating prior empty proof).
        executed_library_draft = context.db.scalar(
            select(AITaskDraft.id).where(
                AITaskDraft.family_id == context.family_id,
                AITaskDraft.source_run_id == context.run_id,
                AITaskDraft.draft_type.in_(("food_profile", "recipe")),
                AITaskDraft.status == "executed",
            )
        )
        if executed_library_draft is None:
            tape_entries = list(
                context.db.scalars(
                    select(AIRunTapeEntry)
                    .where(
                        AIRunTapeEntry.family_id == context.family_id,
                        AIRunTapeEntry.run_id == context.run_id,
                        AIRunTapeEntry.entry_type == "tool_result",
                    )
                    .order_by(AIRunTapeEntry.seq.desc())
                )
            )
            for entry in tape_entries:
                if entry.tool_name in {"food_profile.create_draft", "recipe.create_draft"}:
                    break
                if entry.tool_name in {"food.search", "recipe.search"} and entry.tool_name not in latest_counts:
                    content = entry.content_json if isinstance(entry.content_json, dict) else {}
                    output = content.get("output") if isinstance(content.get("output"), dict) else {}
                    status = str(content.get("status") or ("failed" if output.get("status") == "failed" else "completed"))
                    raw_count = output.get("count")
                    count = raw_count if type(raw_count) is int and raw_count >= 0 else None
                    latest_counts[str(entry.tool_name)] = (status, count)

    missing_searches = [name for name in ("food.search", "recipe.search") if name not in latest_counts]
    if missing_searches:
        raise ToolExecutionError(
            f"library_search_required: 调用前必须先完成 {' 和 '.join(missing_searches)} 检索以确认家庭库为空。",
            code="library_search_required",
            details={"hint": f"请先调用 {', '.join(missing_searches)} 查询家庭现有食物/菜谱。"},
        )
    if any(status != "completed" or count is None for status, count in latest_counts.values()):
        raise ToolExecutionError(
            "library_search_required: 需要先成功完成 food.search 和 recipe.search。",
            code="library_search_required",
        )
    non_empty = [name for name, (_status, count) in latest_counts.items() if count and count > 0]
    if non_empty:
        raise ToolExecutionError(
            f"library_candidates_available: {'、'.join(non_empty)} 已命中家庭库候选，请优先推荐库内已有食物或菜谱（meal_plan.recommend_today）。",
            code="library_candidates_available",
        )


def execute_propose_meal_idea(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    ingredient_ids = list(
        dict.fromkeys(str(ingredient_id).strip() for ingredient_id in payload.get("ingredientIds") or [] if str(ingredient_id).strip())
    )
    ingredients = list(
        context.db.scalars(
            select(Ingredient).where(
                Ingredient.family_id == context.family_id,
                Ingredient.archived_at.is_(None),
                Ingredient.id.in_(ingredient_ids),
            )
        )
    )
    ingredients_by_id = {ingredient.id: ingredient for ingredient in ingredients}
    if set(ingredients_by_id) != set(ingredient_ids):
        missing_ids = [item_id for item_id in ingredient_ids if item_id not in ingredients_by_id]
        raise ToolExecutionError(
            f"ingredient_not_found: 未找到有效的食材 ID（{', '.join(missing_ids[:5])}），请传真实 Ingredient.id，不要传库存批次 id 或 foodId。",
            code="unknown_entity_id",
        )
    title = str(payload.get("title") or "").strip()
    effective_avoidances = collect_effective_family_avoidances(
        context.db,
        family_id=context.family_id,
    )
    if effective_avoidances:
        if match_avoidance_terms([title], effective_avoidances, respect_negation=False):
            raise ValueError("dietary_avoidance_conflict")
        if match_avoidance_terms(
            [payload.get("preparationSummary"), payload.get("reason")],
            effective_avoidances,
            respect_negation=True,
        ):
            raise ValueError("dietary_avoidance_conflict")
        if any(
            ingredient_matches_avoidances(ingredient, effective_avoidances)
            for ingredient in ingredients
        ):
            raise ValueError("dietary_avoidance_conflict")
    _require_empty_library_searches(context)
    today = today_for_family(context.family_id)
    inventory_by_ingredient = load_available_inventory_by_ingredient(
        context.db,
        family_id=context.family_id,
        ingredient_ids=ingredient_ids,
        today=today,
    )
    presence_states = load_presence_states_for_ingredients(
        context.db,
        family_id=context.family_id,
        ingredient_ids=[
            ingredient_id
            for ingredient_id, ingredient in ingredients_by_id.items()
            if not tracks_quantity(ingredient)
        ],
    )
    summaries: list[dict[str, Any]] = []
    for ingredient_id in ingredient_ids:
        ingredient = ingredients_by_id[ingredient_id]
        available_items = inventory_by_ingredient.get(ingredient.id, [])
        is_tracked = tracks_quantity(ingredient)
        if is_tracked:
            available_quantity = sum(
                (inventory_remaining_in_default(item, ingredient) for item in available_items),
                Decimal("0"),
            )
            available = bool(available_items) and available_quantity > 0
        else:
            state = presence_states.get(ingredient.id)
            available_quantity = None
            available = state is not None and state_is_usable(state, business_date=today)
        summaries.append(
            {
                "ingredientId": ingredient.id,
                "name": ingredient.name,
                "quantityMode": "track_quantity" if is_tracked else "not_track_quantity",
                "availableQuantity": _decimal_text(available_quantity) if available_quantity is not None else None,
                "unit": ingredient.default_unit,
                "available": available,
            }
        )
    if not any(summary["available"] for summary in summaries):
        raise ValueError("inventory_not_available")
    return {
        "card": {
            "id": create_id("meal_idea_proposal"),
            "type": "meal_idea_proposal",
            "title": title,
            "data": {
                "title": title,
                "reason": str(payload.get("reason") or "").strip(),
                "ingredientIds": ingredient_ids,
                "ingredients": summaries,
                "preparationSummary": str(payload.get("preparationSummary") or "").strip() or None,
            },
        }
    }


def register_meal_idea_tools(registry: ToolRegistry) -> None:
    register_tool(
        registry,
        name="meal_plan.propose_from_inventory",
        display_name="库存餐食想法",
        description="仅当本轮 food.search 和 recipe.search 都返回空结果时，基于当前家庭真实 Ingredient ID 返回餐食想法卡，不创建 Food、Recipe 或计划。",
        side_effect="read",
        concurrency_mode="serial_stateful",
        handler=execute_propose_meal_idea,
        input_schema=MEAL_IDEA_INPUT,
        output_schema=MEAL_IDEA_OUTPUT,
        terminal_output=True,
        output_types=["meal_idea_proposal"],
    )
