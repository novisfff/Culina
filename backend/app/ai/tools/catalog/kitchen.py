from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.common import register_tool, row_version_int
from app.ai.tools.catalog.family_context import execute_family_read_context
from app.ai.tools.catalog.inventory import (
    _load_food_low_stock_records,
    _load_ingredient_low_stock_batches,
    _presence_low_stock_records,
    inventory_record,
    overview_inventory_record,
)
from app.ai.tools.registry import ToolRegistry
from app.models.domain import Food, FoodPlanItem, Ingredient, MealLog, MealLogFood, Recipe, ShoppingListItem
from app.services.clock import today_for_family
from app.services.family_memories import (
    HouseholdMemoryService,
    compact_memory_for_ai,
    resolve_conversation_audience,
)
from app.services.inventory_overview import build_inventory_overview


_WEEKDAY_LABELS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


KITCHEN_PLANNING_SNAPSHOT_INPUT = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "recentMealDays": {
            "type": "integer",
            "minimum": 1,
            "maximum": 14,
            "description": "可选：回看近期餐食记录的天数窗口（1~14，默认 7）。",
        },
        "upcomingPlanDays": {
            "type": "integer",
            "minimum": 1,
            "maximum": 14,
            "description": "可选：前瞻已排餐食计划的天数窗口（1~14，默认 3）。",
        },
        "expiringDays": {
            "type": "integer",
            "minimum": 1,
            "maximum": 14,
            "description": "可选：判定临期库存的天数窗口（1~14，默认 5）。",
        },
        "itemLimit": {
            "type": "integer",
            "minimum": 1,
            "maximum": 50,
            "description": "可选：每类明细列表最多返回条数（1~50，默认 20）。",
        },
    },
}

KITCHEN_PLANNING_SNAPSHOT_OUTPUT = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "audienceScope",
        "today",
        "upcomingCalendar",
        "family",
        "familyMemories",
        "inventory",
        "recentMeals",
        "upcomingPlans",
        "pendingShopping",
    ],
    "properties": {
        "audienceScope": {"type": "string", "enum": ["family", "private"]},
        "today": {"type": "string"},
        "upcomingCalendar": {
            "type": "array",
            "description": "从 today 起的未来 14 天日期与中文星期对照表，可直接用于多日排期避免手算星期。",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["date", "weekday"],
                "properties": {
                    "date": {"type": "string"},
                    "weekday": {"type": "string"},
                },
            },
        },
        "family": {"type": "object"},
        "familyMemories": {"type": "array", "items": {"type": "object"}},
        "inventory": {
            "type": "object",
            "required": [
                "availableCount",
                "expiringCount",
                "expiredCount",
                "lowStockCount",
                "foodStockCount",
                "expiringItems",
                "lowStockItems",
                "availableHighlights",
            ],
            "properties": {
                "availableCount": {"type": "integer", "minimum": 0},
                "expiringCount": {"type": "integer", "minimum": 0},
                "expiredCount": {"type": "integer", "minimum": 0},
                "lowStockCount": {"type": "integer", "minimum": 0},
                "foodStockCount": {"type": "integer", "minimum": 0},
                "expiringItems": {"type": "array", "items": {"type": "object"}},
                "lowStockItems": {"type": "array", "items": {"type": "object"}},
                "availableHighlights": {"type": "array", "items": {"type": "object"}},
            },
        },
        "recentMeals": {"type": "array", "items": {"type": "object"}},
        "upcomingPlans": {"type": "array", "items": {"type": "object"}},
        "pendingShopping": {
            "type": "object",
            "required": ["pendingCount", "items"],
            "properties": {
                "pendingCount": {"type": "integer", "minimum": 0},
                "items": {"type": "array", "items": {"type": "object"}},
            },
        },
    },
}


def _resolve_audience_scope(context: ToolContext) -> str:
    """Resolve safe audience scope for this conversation (fail-closed to 'family')."""
    return resolve_conversation_audience(
        context.db,
        family_id=context.family_id,
        conversation_id=context.conversation_id,
        user_id=context.user_id,
    ).scope


def _compact_inventory_item(
    record: dict[str, Any],
    *,
    expiring_days: int | None = None,
) -> dict[str, Any]:
    display_status = record.get("displayStatus")
    days_until_expiry = record.get("daysUntilExpiry")
    if display_status == "expiring":
        # `overview_inventory_record` maps `tone == "warning"` to "expiring",
        # which also covers non-expiring low-stock presence items. Reclassify
        # accurately so items without an upcoming expiry date are never labeled
        # "expiring".
        if days_until_expiry is None:
            display_status = "low_stock"
        elif expiring_days is not None and int(days_until_expiry) > expiring_days:
            display_status = "low_stock"
    return {
        "id": record.get("id"),
        "sourceType": record.get("sourceType"),
        "ingredientId": record.get("ingredientId"),
        "foodId": record.get("foodId"),
        "name": record.get("name"),
        "quantity": record.get("quantity"),
        "unit": record.get("unit"),
        "displayStatus": display_status,
        "expiryDate": record.get("expiryDate"),
        "daysUntilExpiry": days_until_expiry,
        "rowVersion": record.get("rowVersion"),
    }


def _enum_text(value: Any) -> str:
    return value.value if hasattr(value, "value") else str(value)


def _same_family_food(food: Food | None, family_id: str) -> Food | None:
    if food is None or food.family_id != family_id:
        return None
    return food


def _date_text(value: Any) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def kitchen_read_planning_snapshot(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    recent_meal_days = int(payload.get("recentMealDays") or 7)
    upcoming_plan_days = int(payload.get("upcomingPlanDays") or 3)
    expiring_days = int(payload.get("expiringDays") or 5)
    item_limit = int(payload.get("itemLimit") or 20)

    today = today_for_family(context.family_id)
    audience = resolve_conversation_audience(
        context.db,
        family_id=context.family_id,
        conversation_id=context.conversation_id,
        user_id=context.user_id,
    )
    audience_scope = audience.scope
    family_context = execute_family_read_context(context, {})
    family_memories = [
        compact_memory_for_ai(row)
        for row in HouseholdMemoryService.list_effective_memories_for_audience(
            context.db,
            family_id=context.family_id,
            audience_scope=audience.scope,
            subject_user_id=audience.subject_user_id,
            limit=item_limit,
        )
    ]

    overview = build_inventory_overview(
        context.db,
        family_id=context.family_id,
        scope="all",
        query="",
        today=today,
    )
    active_rows = [row for row in overview["items"] if row.get("tone") != "empty"]
    expiring_rows = [
        row
        for row in active_rows
        if row.get("days_until_expiry") is not None and 0 <= row["days_until_expiry"] <= expiring_days
    ]
    expiring_rows.sort(
        key=lambda row: (int(row["days_until_expiry"]), str(row.get("title") or row.get("name") or ""), str(row["id"]))
    )
    expired_count = sum(
        1
        for row in active_rows
        if row.get("days_until_expiry") is not None and row["days_until_expiry"] < 0
    )

    low_stock_batches = _load_ingredient_low_stock_batches(context)
    presence_low = _presence_low_stock_records(context, today=today, include_media=False)
    food_low = _load_food_low_stock_records(context, today=today, include_media=False)
    low_stock_records = [
        *[inventory_record(item, {}, today=today) for item in low_stock_batches],
        *presence_low,
        *food_low,
    ]

    non_expired_rows = [
        row
        for row in active_rows
        if row.get("days_until_expiry") is None or row["days_until_expiry"] >= 0
    ]
    non_expired_rows.sort(
        key=lambda row: (
            row.get("days_until_expiry") is None,
            int(row["days_until_expiry"]) if row.get("days_until_expiry") is not None else 999999,
            str(row.get("title") or row.get("name") or ""),
            str(row["id"]),
        )
    )

    recent_start = today - timedelta(days=recent_meal_days - 1)
    recent_logs = list(
        context.db.scalars(
            select(MealLog)
            .options(selectinload(MealLog.food_entries).selectinload(MealLogFood.food))
            .where(
                MealLog.family_id == context.family_id,
                MealLog.date >= recent_start,
                MealLog.date <= today,
            )
            .order_by(MealLog.date.desc(), MealLog.created_at.desc(), MealLog.id.desc())
            .limit(item_limit)
        )
    )

    plan_end = today + timedelta(days=upcoming_plan_days - 1)
    upcoming_plans = list(
        context.db.scalars(
            select(FoodPlanItem)
            .options(selectinload(FoodPlanItem.food))
            .where(
                FoodPlanItem.family_id == context.family_id,
                FoodPlanItem.plan_date >= today,
                FoodPlanItem.plan_date <= plan_end,
            )
            .order_by(FoodPlanItem.plan_date.asc(), FoodPlanItem.meal_type.asc(), FoodPlanItem.id.asc())
            .limit(item_limit)
        )
    )

    pending_shopping_count = int(
        context.db.scalar(
            select(func.count(ShoppingListItem.id)).where(
                ShoppingListItem.family_id == context.family_id,
                ShoppingListItem.done.is_(False),
            )
        )
        or 0
    )
    pending_shopping_items = list(
        context.db.scalars(
            select(ShoppingListItem)
            .where(
                ShoppingListItem.family_id == context.family_id,
                ShoppingListItem.done.is_(False),
            )
            .order_by(ShoppingListItem.updated_at.desc(), ShoppingListItem.id.asc())
            .limit(item_limit)
        )
    )
    shopping_ingredient_ids = sorted(
        {item.ingredient_id for item in pending_shopping_items if item.ingredient_id}
    )
    valid_shopping_ingredient_ids = (
        set(
            context.db.scalars(
                select(Ingredient.id).where(
                    Ingredient.family_id == context.family_id,
                    Ingredient.archived_at.is_(None),
                    Ingredient.id.in_(shopping_ingredient_ids),
                )
            )
        )
        if shopping_ingredient_ids
        else set()
    )
    shopping_food_ids = sorted(
        {item.food_id for item in pending_shopping_items if item.food_id}
    )
    valid_shopping_food_ids = (
        set(
            context.db.scalars(
                select(Food.id).where(
                    Food.family_id == context.family_id,
                    Food.archived_at.is_(None),
                    Food.id.in_(shopping_food_ids),
                )
            )
        )
        if shopping_food_ids
        else set()
    )

    upcoming_recipe_ids = sorted(
        {
            scoped_food.recipe_id
            for item in upcoming_plans
            for scoped_food in (_same_family_food(item.food, context.family_id),)
            if scoped_food is not None and scoped_food.archived_at is None and scoped_food.recipe_id
        }
    )
    valid_upcoming_recipe_ids = (
        set(
            context.db.scalars(
                select(Recipe.id).where(
                    Recipe.family_id == context.family_id,
                    Recipe.archived_at.is_(None),
                    Recipe.id.in_(upcoming_recipe_ids),
                )
            )
        )
        if upcoming_recipe_ids
        else set()
    )

    upcoming_calendar = [
        {
            "date": (today + timedelta(days=offset)).isoformat(),
            "weekday": _WEEKDAY_LABELS[(today + timedelta(days=offset)).weekday()],
        }
        for offset in range(14)
    ]

    return {
        "audienceScope": audience_scope,
        "today": today.isoformat(),
        "upcomingCalendar": upcoming_calendar,
        "family": family_context,
        "familyMemories": family_memories,
        "inventory": {
            "availableCount": len(non_expired_rows),
            "expiringCount": len(expiring_rows),
            "expiredCount": expired_count,
            "lowStockCount": len(low_stock_records),
            "foodStockCount": sum(1 for row in non_expired_rows if row.get("source_type") == "food"),
            "expiringItems": [
                _compact_inventory_item(overview_inventory_record(row), expiring_days=expiring_days)
                for row in expiring_rows[:item_limit]
            ],
            "lowStockItems": [
                _compact_inventory_item(record, expiring_days=expiring_days)
                for record in low_stock_records[:item_limit]
            ],
            "availableHighlights": [
                _compact_inventory_item(overview_inventory_record(row), expiring_days=expiring_days)
                for row in non_expired_rows[:item_limit]
            ],
        },
        "recentMeals": [
            {
                "id": log.id,
                "date": _date_text(log.date),
                "mealType": _enum_text(log.meal_type),
                "foods": [
                    {
                        "foodId": (
                            scoped_food.id
                            if scoped_food is not None and scoped_food.archived_at is None
                            else None
                        ),
                        "foodName": scoped_food.name if scoped_food is not None else "",
                        "rating": float(entry.rating) if entry.rating is not None else None,
                        **(
                            {"foodArchived": True}
                            if scoped_food is not None and scoped_food.archived_at is not None
                            else {}
                        ),
                    }
                    for entry in log.food_entries
                    for scoped_food in (_same_family_food(entry.food, context.family_id),)
                    if entry.food is None or scoped_food is not None
                ],
                "notes": (log.notes or "")[:120] or None,
            }
            for log in recent_logs
        ],
        "upcomingPlans": [
            {
                "id": item.id,
                "date": _date_text(item.plan_date),
                "mealType": _enum_text(item.meal_type),
                "title": scoped_food.name if scoped_food is not None else (item.note or ""),
                "foodId": (
                    scoped_food.id
                    if scoped_food is not None and scoped_food.archived_at is None
                    else None
                ),
                "recipeId": (
                    scoped_food.recipe_id
                    if scoped_food is not None
                    and scoped_food.archived_at is None
                    and scoped_food.recipe_id in valid_upcoming_recipe_ids
                    else None
                ),
                "foodArchived": bool(scoped_food is not None and scoped_food.archived_at is not None),
                "status": _enum_text(item.status),
                "rowVersion": row_version_int(item.row_version),
            }
            for item in upcoming_plans
            for scoped_food in (_same_family_food(item.food, context.family_id),)
        ],
        "pendingShopping": {
            "pendingCount": pending_shopping_count,
            "items": [
                {
                    "id": item.id,
                    "title": item.title,
                    "quantity": float(item.quantity),
                    "unit": item.unit,
                    "targetType": (
                        "food"
                        if scoped_food_id
                        else ("ingredient" if scoped_ingredient_id else "free_text")
                    ),
                    "ingredientId": scoped_ingredient_id,
                    "foodId": scoped_food_id,
                    "rowVersion": row_version_int(item.row_version),
                }
                for item in pending_shopping_items
                for scoped_ingredient_id in (
                    item.ingredient_id if item.ingredient_id in valid_shopping_ingredient_ids else None,
                )
                for scoped_food_id in (
                    item.food_id if item.food_id in valid_shopping_food_ids else None,
                )
            ],
        },
    }


def register_kitchen_tools(registry: ToolRegistry) -> None:
    register_tool(
        registry,
        name="kitchen.read_planning_snapshot",
        display_name="家庭厨房规划快照",
        description=(
            "一次只读调用返回当前家庭饮食偏好与忌口、未来 14 天日期星期对照表、可用/临期/低库存摘要、"
            "近 7 天餐食记录、未来 3 天已排计划与待买清单摘要，适合“今晚吃什么”和排期前快速摸底。"
        ),
        side_effect="read",
        handler=kitchen_read_planning_snapshot,
        input_schema=KITCHEN_PLANNING_SNAPSHOT_INPUT,
        output_schema=KITCHEN_PLANNING_SNAPSHOT_OUTPUT,
        requires_followup=True,
        followup_hint="读取规划快照后，继续结合缺口、临期食材和避重约束检索候选、追问或生成推荐/计划。",
    )
