from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from app.services.ai_contracts.errors import ToolExecutionError
from app.ai.observability import error_codes
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.common import entity_media_map, first_entity_media, register_tool, row_version_int
from app.services.ai_contracts.draft_validation import normalize_meal_plan_draft
from app.ai.tools.registry import ToolRegistry
from app.ai.tools.schemas import (
    MEAL_PLAN_DRAFT_INPUT_SCHEMA,
    MEAL_PLAN_DRAFT_SCHEMA,
    READ_BY_ID_INPUT,
    draft_input_schema,
    draft_output_schema,
)
from app.core.enums import IngredientQuantityTrackingMode
from app.core.utils import create_id
from app.models.domain import Food, FoodPlanItem, Ingredient, IngredientInventoryState, InventoryItem, MealLog, Recipe
from app.services.clock import today_for_family
from app.services.dietary_avoidances import (
    collect_effective_family_avoidances,
    food_matches_avoidances,
    load_ingredients_for_avoidance_check,
    match_avoidance_terms,
    recipe_matches_avoidances,
)
from app.services.ingredient_inventory_state import state_is_physically_present, state_is_usable
from app.services.search.hybrid import hybrid_search
from app.services.serializers import serialize_food_plan_item


MEAL_PLAN_ITEM_OUTPUT = {
    "type": "object",
    "required": ["id", "date", "mealType", "title", "foodId", "status", "rowVersion"],
    "properties": {
        "id": {"type": "string"},
        "date": {"type": "string"},
        "mealType": {"type": "string", "enum": ["breakfast", "lunch", "dinner", "snack"]},
        "title": {"type": "string"},
        "foodId": {"type": "string"},
        "note": {"type": ["string", "null"]},
        "status": {"type": "string"},
        "recipeId": {"type": ["string", "null"]},
        "rowVersion": {"type": "integer", "minimum": 1},
        "updatedAt": {"type": ["string", "null"]},
    },
}

MEAL_PLAN_LIST_OUTPUT = {
    "type": "object",
    "required": ["count", "items"],
    "properties": {
        "count": {"type": "integer", "minimum": 0},
        "hasMore": {"type": "boolean"},
        "missingIds": {"type": "array", "items": {"type": "string"}},
        "items": {"type": "array", "items": MEAL_PLAN_ITEM_OUTPUT},
    },
}

MEAL_PLAN_READ_OUTPUT = {
    "type": "object",
    "required": ["item"],
    "properties": {"item": MEAL_PLAN_ITEM_OUTPUT},
}

RECOMMENDATION_EVIDENCE_INPUT = {
    "type": "object",
    "additionalProperties": True,
    "description": "单条推荐依据（支持精简对象或直接透传库存/临期条目对象）。",
    "properties": {
        "id": {"type": ["string", "null"], "description": "可选：关联库存/食材/菜谱 ID。"},
        "type": {"type": ["string", "null"], "description": "可选：依据类型（默认 inventory）。"},
        "label": {"type": ["string", "null"], "maxLength": 120, "description": "可选：展示标题（与 name 至少填一项）。"},
        "name": {"type": ["string", "null"], "maxLength": 120, "description": "可选：label 的兼容别名，如食材名。"},
        "detail": {"type": ["string", "null"], "maxLength": 200, "description": "可选：补充细节说明。"},
        "status": {"type": ["string", "null"], "maxLength": 40, "description": "可选：原始状态。"},
        "displayStatus": {"type": ["string", "null"], "maxLength": 40, "description": "可选：展示状态（如 expiring/available）。"},
        "quantity": {"type": ["string", "number", "null"], "description": "可选：数量文本或数值。"},
        "unit": {"type": ["string", "null"], "maxLength": 32, "description": "可选：单位。"},
        "expiryDate": {"type": ["string", "null"], "description": "可选：过期日期 YYYY-MM-DD。"},
    },
}

TODAY_RECOMMENDATION_INPUT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["recommendations"],
    "properties": {
        "recommendations": {
            "type": "array",
            "minItems": 1,
            "maxItems": 3,
            "description": "推荐候选列表（1~3 条），每条必须绑定当前家庭真实 foodId 或 recipeId。",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "foodId": {"type": ["string", "null"], "description": "可选：家庭真实食物 ID（与 recipeId 至少提供一项）。"},
                    "recipeId": {"type": ["string", "null"], "description": "可选：家庭真实菜谱 ID（与 foodId 至少提供一项）。"},
                    "reason": {"type": "string", "minLength": 1, "maxLength": 300, "description": "推荐理由（结合库存临期、近期避重与家庭口味）。"},
                    "evidence": {
                        "type": "array",
                        "maxItems": 10,
                        "description": "推荐依据（卡片最多展示前 3 条，超出部分自动截断）",
                        "items": RECOMMENDATION_EVIDENCE_INPUT,
                    },
                },
            },
        },
        "targetDate": {"type": ["string", "null"], "format": "date", "description": "可选：目标推荐日期 YYYY-MM-DD，不传默认家庭今天。"},
        "mealType": {
            "type": ["string", "null"],
            "enum": ["breakfast", "lunch", "dinner", "snack", None],
            "description": "可选：推荐餐别（breakfast=早餐、lunch=午餐、dinner=晚餐、snack=加餐）。",
        },
    },
}

TODAY_RECOMMENDATION_OUTPUT = {
    "type": "object",
    "required": ["card"],
    "properties": {
        "card": {
            "type": "object",
            "required": ["id", "type", "title", "data"],
            "properties": {
                "id": {"type": "string"},
                "type": {"type": "string", "enum": ["today_recommendation"]},
                "title": {"type": "string"},
                "data": {"type": "object"},
            },
        }
    },
}


def meal_plan_read_existing(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    today = today_for_family(context.family_id)
    ids = list(dict.fromkeys(str(item).strip() for item in payload.get("ids") or [] if str(item).strip()))
    raw_limit = payload.get("limit")
    limit = int(raw_limit) if raw_limit is not None else (max(20, len(ids)) if ids else 20)
    offset = int(payload.get("offset") or 0)
    query = str(payload.get("query") or "").strip()
    exact = bool(payload.get("exact"))
    meal_type = str(payload.get("mealType") or "").strip()
    recipe_id = str(payload.get("recipeId") or "").strip()
    plan_date = str(payload.get("date") or payload.get("planDate") or "").strip()
    statement = (
        select(FoodPlanItem)
        .options(selectinload(FoodPlanItem.food).selectinload(Food.recipe))
        .where(FoodPlanItem.family_id == context.family_id)
    )
    if not plan_date and not ids:
        statement = statement.where(FoodPlanItem.plan_date >= today)
    if ids:
        statement = statement.where(FoodPlanItem.id.in_(ids))
    if meal_type:
        statement = statement.where(FoodPlanItem.meal_type == meal_type)
    if recipe_id:
        statement = statement.where(FoodPlanItem.food.has(Food.recipe_id == recipe_id))
    if plan_date:
        try:
            parsed_plan_date = date.fromisoformat(plan_date)
        except ValueError as exc:
            raise ToolExecutionError(
                "计划日期格式不正确，请使用 YYYY-MM-DD。",
                code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
            ) from exc
        statement = statement.where(FoodPlanItem.plan_date == parsed_plan_date)
    if query and exact:
        statement = statement.where(or_(FoodPlanItem.note == query, FoodPlanItem.food.has(Food.name == query)))
    elif query:
        search_result = hybrid_search(
            context.db,
            family_id=context.family_id,
            user_id=context.user_id,
            query=query,
            scopes=["meal_plan"],
            limit=max(80, (offset + limit + 1) * 4),
            offset=0,
        )
        candidate_ids = [item.entity_id for item in search_result.items if item.entity_type == "meal_plan"]
        explicit_narrowing = bool(plan_date or ids)
        if not candidate_ids and not explicit_narrowing:
            return {"items": [], "count": 0, "hasMore": False}
        rank_by_id = {item_id: index for index, item_id in enumerate(candidate_ids)}
        if explicit_narrowing:
            match_clauses = [
                FoodPlanItem.note.contains(query),
                FoodPlanItem.food.has(Food.name.contains(query)),
            ]
            if candidate_ids:
                match_clauses.insert(0, FoodPlanItem.id.in_(candidate_ids))
            statement = statement.where(or_(*match_clauses))
        else:
            statement = statement.where(FoodPlanItem.id.in_(candidate_ids))
        plans = list(context.db.scalars(statement))
        plans.sort(key=lambda item: (rank_by_id.get(item.id, len(rank_by_id)), item.plan_date, item.id))
        has_more = len(plans) > offset + limit
        plans = plans[offset : offset + limit]
        res: dict[str, Any] = {
            "items": [serialize_meal_plan_tool_item(item) for item in plans],
            "count": len(plans),
            "hasMore": has_more,
        }
        if ids:
            existing_ids = set(
                context.db.scalars(
                    select(FoodPlanItem.id).where(
                        FoodPlanItem.family_id == context.family_id,
                        FoodPlanItem.id.in_(ids),
                    )
                )
            )
            res["missingIds"] = [item_id for item_id in ids if item_id not in existing_ids]
        return res
    plans = list(
        context.db.scalars(
            statement.order_by(FoodPlanItem.plan_date.asc(), FoodPlanItem.id.asc()).offset(offset).limit(limit + 1)
        )
    )
    has_more = len(plans) > limit
    plans = plans[:limit]
    if ids:
        has_filters_or_paging = bool(query or meal_type or recipe_id or plan_date or offset > 0 or has_more)
        if has_filters_or_paging:
            existing_ids = set(
                context.db.scalars(
                    select(FoodPlanItem.id).where(
                        FoodPlanItem.family_id == context.family_id,
                        FoodPlanItem.id.in_(ids),
                    )
                )
            )
        else:
            existing_ids = {item.id for item in plans}
        if not plans and not query and not meal_type and not recipe_id and not plan_date and offset == 0 and not existing_ids:
            raise ToolExecutionError("餐食计划不存在或不属于当前家庭", code="unknown_entity_id")
    result: dict[str, Any] = {
        "items": [serialize_meal_plan_tool_item(item) for item in plans],
        "count": len(plans),
        "hasMore": has_more,
    }
    if ids:
        result["missingIds"] = [item_id for item_id in ids if item_id not in existing_ids]
    return result


def serialize_meal_plan_tool_item(item: FoodPlanItem) -> dict[str, Any]:
    record = serialize_food_plan_item(item)
    meal_type = record["meal_type"]
    plan_date = record["plan_date"]
    updated_at = record["updated_at"]
    return {
        "id": record["id"],
        "date": plan_date.isoformat() if hasattr(plan_date, "isoformat") else str(plan_date),
        "mealType": meal_type.value if hasattr(meal_type, "value") else str(meal_type),
        "title": record.get("food_name") or record.get("note") or "未命名餐食",
        "foodId": record["food_id"],
        "note": record["note"],
        "status": record["status"],
        "recipeId": record.get("recipe_id"),
        "rowVersion": row_version_int(record.get("row_version")),
        "updatedAt": updated_at.isoformat() if hasattr(updated_at, "isoformat") else updated_at,
    }


def meal_plan_read_by_id(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    item = context.db.scalar(
        select(FoodPlanItem)
        .options(selectinload(FoodPlanItem.food))
        .where(
            FoodPlanItem.family_id == context.family_id,
            FoodPlanItem.id == str(payload["id"]),
        )
    )
    if item is None:
        raise ToolExecutionError("餐食计划不存在或不属于当前家庭", code="unknown_entity_id")
    return {"item": serialize_meal_plan_tool_item(item)}


def meal_plan_create_draft(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    raw_draft = payload.get("draft") if isinstance(payload.get("draft"), dict) else {}
    normalized = normalize_meal_plan_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        payload=raw_draft,
    )
    item_count = len(normalized.get("operations") or [])
    return {"draft": normalized, "itemCount": item_count}


def _remaining_expression():
    return InventoryItem.quantity - InventoryItem.consumed_quantity - InventoryItem.disposed_quantity


def _today_recommendation_context(context: ToolContext) -> dict[str, int]:
    today = today_for_family(context.family_id)
    remaining = _remaining_expression()
    # Precise batches only — historical presence placeholders must not inflate counts.
    tracked_available_count = context.db.scalar(
        select(func.count(InventoryItem.id))
        .join(Ingredient, Ingredient.id == InventoryItem.ingredient_id)
        .where(
            InventoryItem.family_id == context.family_id,
            Ingredient.family_id == context.family_id,
            Ingredient.quantity_tracking_mode == IngredientQuantityTrackingMode.TRACK_QUANTITY,
            remaining > 0,
        )
    )
    tracked_expiring_count = context.db.scalar(
        select(func.count(InventoryItem.id))
        .join(Ingredient, Ingredient.id == InventoryItem.ingredient_id)
        .where(
            InventoryItem.family_id == context.family_id,
            Ingredient.family_id == context.family_id,
            Ingredient.quantity_tracking_mode == IngredientQuantityTrackingMode.TRACK_QUANTITY,
            remaining > 0,
            InventoryItem.expiry_date.is_not(None),
            InventoryItem.expiry_date >= today,
            InventoryItem.expiry_date <= today + timedelta(days=7),
        )
    )
    presence_states = list(
        context.db.scalars(
            select(IngredientInventoryState).where(IngredientInventoryState.family_id == context.family_id)
        )
    )
    presence_available_count = sum(1 for state in presence_states if state_is_usable(state, business_date=today))
    presence_expiring_count = sum(
        1
        for state in presence_states
        if state_is_physically_present(state)
        and state.expiry_date is not None
        and today <= state.expiry_date <= today + timedelta(days=7)
    )
    recent_ids = list(
        context.db.scalars(
            select(MealLog.id)
            .where(MealLog.family_id == context.family_id)
            .order_by(MealLog.date.desc(), MealLog.created_at.desc())
            .limit(30)
        )
    )
    recipe_count = context.db.scalar(
        select(func.count(Recipe.id)).where(
            Recipe.family_id == context.family_id,
            Recipe.archived_at.is_(None),
        )
    )
    return {
        "inventoryCount": int(tracked_available_count or 0) + presence_available_count,
        "expiringCount": int(tracked_expiring_count or 0) + presence_expiring_count,
        "recentMealCount": len(recent_ids),
        "recipeCount": int(recipe_count or 0),
    }


def _recommendation_evidence(raw_items: Any) -> list[dict[str, Any]]:
    evidence: list[dict[str, Any]] = []
    source_items = raw_items if isinstance(raw_items, list) else []
    for raw in source_items[:3]:
        if not isinstance(raw, dict):
            continue
        label = raw.get("label") or raw.get("name")
        if not label:
            continue
        details: list[str] = []
        raw_qty = str(raw.get("quantity")).strip() if raw.get("quantity") is not None else ""
        raw_unit = str(raw.get("unit") or "").strip()
        if raw_qty:
            if not raw_unit or not any(ch.isdigit() for ch in raw_qty) or raw_qty.lower().endswith(raw_unit.lower()):
                details.append(raw_qty)
            else:
                details.append(f"{raw_qty}{raw_unit}")
        if raw.get("expiryDate"):
            details.append(f"保质期至 {raw.get('expiryDate')}")
        evidence.append(
            {
                "type": str(raw.get("type") or "inventory"),
                "id": raw.get("id"),
                "label": str(label),
                "status": raw.get("displayStatus") or raw.get("status"),
                "detail": " · ".join(details) or None,
            }
        )
    return evidence


def meal_plan_recommend_today(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    raw_recommendations = payload.get("recommendations") if isinstance(payload.get("recommendations"), list) else []
    food_ids = [
        str(item.get("foodId")).strip()
        for item in raw_recommendations
        if isinstance(item, dict) and item.get("foodId")
    ]
    recipe_ids = [
        str(item.get("recipeId")).strip()
        for item in raw_recommendations
        if isinstance(item, dict) and item.get("recipeId")
    ]
    foods = list(
        context.db.scalars(
            select(Food)
            .options(selectinload(Food.recipe).selectinload(Recipe.ingredient_items))
            .where(
                Food.family_id == context.family_id,
                Food.archived_at.is_(None),
                Food.id.in_(food_ids),
            )
        )
    ) if food_ids else []
    recipes = list(
        context.db.scalars(
            select(Recipe)
            .options(
                selectinload(Recipe.foods),
                selectinload(Recipe.ingredient_items),
            )
            .where(
                Recipe.family_id == context.family_id,
                Recipe.archived_at.is_(None),
                Recipe.id.in_(recipe_ids),
            )
        )
    ) if recipe_ids else []
    effective_avoidances = collect_effective_family_avoidances(
        context.db,
        family_id=context.family_id,
    )
    ingredient_lookup: dict[str, Ingredient] = {}
    if effective_avoidances:
        ingredient_ids_for_check: list[str | None] = [
            food.linked_ingredient_id for food in foods
        ]
        for food in foods:
            if food.recipe is not None:
                ingredient_ids_for_check.extend(
                    item.ingredient_id for item in (food.recipe.ingredient_items or ())
                )
        for recipe in recipes:
            ingredient_ids_for_check.extend(
                item.ingredient_id for item in (recipe.ingredient_items or ())
            )
        ingredient_lookup = load_ingredients_for_avoidance_check(
            context.db,
            family_id=context.family_id,
            ingredient_ids=ingredient_ids_for_check,
        )
    foods_by_id = {item.id: item for item in foods}
    recipes_by_id = {item.id: item for item in recipes}
    media_map = entity_media_map(
        context.db,
        family_id=context.family_id,
        entity_types={"food", "recipe"},
        entity_ids=[*foods_by_id.keys(), *recipes_by_id.keys()],
    )
    recommendations: list[dict[str, Any]] = []
    seen_entities: set[tuple[str, str]] = set()
    avoidance_rejected_names: list[str] = []
    for raw in raw_recommendations[:3]:
        if not isinstance(raw, dict):
            continue
        food_id = str(raw.get("foodId") or "").strip()
        recipe_id = str(raw.get("recipeId") or "").strip()
        food = foods_by_id.get(food_id) if food_id else None
        recipe = recipes_by_id.get(recipe_id) if recipe_id else None
        if recipe is not None and food is None:
            linked_food = next((item for item in recipe.foods if item.id in foods_by_id), None)
            if linked_food is not None:
                food = linked_food
                food_id = linked_food.id
        entity_type = "food" if food is not None else "recipe" if recipe is not None else ""
        entity_id = food.id if food is not None else recipe.id if recipe is not None else ""
        if not entity_type or not entity_id or (entity_type, entity_id) in seen_entities:
            continue
        evidence_items = _recommendation_evidence(raw.get("evidence"))
        if effective_avoidances:
            reason_text = str(raw.get("reason") or "")
            evidence_texts = [
                text
                for item in evidence_items
                for text in (item.get("label"), item.get("detail"))
                if text
            ]
            if (
                (food is not None and food_matches_avoidances(food, effective_avoidances, ingredient_lookup=ingredient_lookup))
                or (recipe is not None and recipe_matches_avoidances(recipe, effective_avoidances, ingredient_lookup=ingredient_lookup))
                or match_avoidance_terms([reason_text, *evidence_texts], effective_avoidances, respect_negation=True)
            ):
                label = food.name if food is not None else recipe.title if recipe is not None else entity_id
                avoidance_rejected_names.append(label)
                continue
        seen_entities.add((entity_type, entity_id))
        recipe_difficulty = None
        if recipe is not None:
            recipe_difficulty = recipe.difficulty.value if hasattr(recipe.difficulty, "value") else str(recipe.difficulty)
        recommendations.append(
            {
                "entityType": entity_type,
                "entityId": entity_id,
                "foodId": food_id or None,
                "recipeId": recipe_id or None,
                "name": food.name if food is not None else recipe.title if recipe is not None else "推荐",
                "image": first_entity_media(media_map, entity_type, entity_id),
                "category": food.category if food is not None else None,
                "foodType": food.type if food is not None else None,
                "prepMinutes": recipe.prep_minutes if recipe is not None else None,
                "servings": recipe.servings if recipe is not None else None,
                "difficulty": recipe_difficulty,
                "reason": str(raw.get("reason") or "结合当前家庭数据推荐。"),
                "evidence": evidence_items,
            }
        )
    if not recommendations:
        if avoidance_rejected_names:
            avoidance_summary = "、".join(effective_avoidances[:5])
            rejected_summary = "、".join(dict.fromkeys(avoidance_rejected_names))
            raise ValueError(
                f"dietary_avoidance_conflict: 推荐候选「{rejected_summary}」命中家庭忌口（{avoidance_summary}），请更换不含忌口食材的候选。"
            )
        raise ToolExecutionError(
            "即时推荐必须引用当前家庭真实存在的 foodId 或 recipeId",
            code="unknown_entity_id",
        )
    raw_target_date = str(payload.get("targetDate") or "").strip()
    if raw_target_date:
        try:
            target_date = date.fromisoformat(raw_target_date).isoformat()
        except ValueError as exc:
            raise ValueError("targetDate 必须是合法的 YYYY-MM-DD 日期") from exc
    else:
        target_date = today_for_family(context.family_id).isoformat()
    meal_type = str(payload.get("mealType") or "") or None
    return {
        "card": {
            "id": create_id("ai_card"),
            "type": "today_recommendation",
            "title": "今日吃什么",
            "data": {
                "recommendations": recommendations,
                "targetDate": target_date,
                "mealType": meal_type,
                "contextSummary": _today_recommendation_context(context),
            },
        }
    }


def register_meal_plan_tools(registry: ToolRegistry) -> None:
    register_tool(
        registry,
        name="meal_plan.read_existing",
        display_name="已有餐食计划",
        description="读取当前家庭已有餐食计划（未传 date 和 ids 时默认返回今天及以后），也支持传 ids 精确读取指定计划项详情。",
        side_effect="read",
        handler=meal_plan_read_existing,
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "query": {"type": ["string", "null"], "maxLength": 100, "description": "可选：按菜名或备注搜索。"},
                "ids": {
                    "type": ["array", "null"],
                    "maxItems": 50,
                    "items": {"type": "string", "minLength": 1},
                    "description": "可选：按餐食计划项 ID 精确读取详情。",
                },
                "exact": {"type": ["boolean", "null"], "description": "可选：是否精确匹配 query。"},
                "mealType": {
                    "type": ["string", "null"],
                    "enum": ["breakfast", "lunch", "dinner", "snack", None],
                    "description": "可选：按餐别筛选。",
                },
                "recipeId": {"type": ["string", "null"], "minLength": 1, "description": "可选：按关联菜谱 ID 筛选。"},
                "date": {"type": ["string", "null"], "format": "date", "description": "可选：按计划日期 YYYY-MM-DD 筛选。"},
                "limit": {"type": ["integer", "null"], "minimum": 1, "maximum": 100, "description": "可选：最多返回条数（1~100，默认 20）。"},
                "offset": {"type": ["integer", "null"], "minimum": 0, "maximum": 1000, "description": "可选：分页偏移量（默认 0）。"},
            },
        },
        output_schema=MEAL_PLAN_LIST_OUTPUT,
        requires_followup=True,
        followup_hint="读取已有餐食计划后必须总结冲突/空档、请求补充信息，或继续生成推荐/计划草稿。",
    )
    register_tool(
        registry,
        name="meal_plan.create_draft",
        display_name="餐食计划确认表单",
        description=(
            "生成餐食计划可编辑草稿（meal_plan_operation.v1），不直接写入业务表。"
            "统一填 draft.operations：新增填 action='create' + payload（必填 date、mealType、foodId，title 可省略由服务端按 food 补齐）；"
            "修改、改状态或删除填对应 action、targetId、expectedRowVersion 与 payload。"
            "若仅做“今晚吃什么”灵感推荐不落计划，请改用 meal_plan.recommend_today。"
            "foodId/recipeId 必须来自当前家庭真实检索或组合暂存 `$ref:`，draftType/schemaVersion 可省略。"
        ),
        side_effect="draft",
        handler=meal_plan_create_draft,
        input_schema=draft_input_schema(MEAL_PLAN_DRAFT_INPUT_SCHEMA, include_intent_evidence=True),
        output_schema=draft_output_schema(MEAL_PLAN_DRAFT_SCHEMA),
        draft_types=["meal_plan"],
        allow_strict_mode=False,
    )
    register_tool(
        registry,
        name="meal_plan.recommend_today",
        display_name="即时餐食推荐卡",
        description=(
            "基于已读取的当前家庭真实 foodId 或 recipeId 生成 today_recommendation 结果卡，不创建草稿或审批。"
            "仅在用户问吃什么/求推荐且无需写入餐食计划时调用；若家庭库为空请改用 meal_plan.propose_from_inventory。"
        ),
        side_effect="read",
        handler=meal_plan_recommend_today,
        input_schema=TODAY_RECOMMENDATION_INPUT,
        output_schema=TODAY_RECOMMENDATION_OUTPUT,
        terminal_output=True,
        followup_hint="即时餐食推荐卡可作为今日推荐模式的终态输出。",
        output_types=["today_recommendation"],
        allow_strict_mode=False,
    )
