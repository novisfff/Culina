from __future__ import annotations

from typing import Any

from sqlalchemy import or_, select

from app.ai.errors import ToolExecutionError
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.common import register_tool, row_version_int
from app.ai.tools.draft_validation import normalize_shopping_list_draft
from app.ai.tools.registry import ToolRegistry
from app.ai.tools.schemas import (
    READ_BY_ID_INPUT,
    SHOPPING_LIST_DRAFT_SCHEMA,
    draft_input_schema,
    draft_output_schema,
)
from app.models.domain import ShoppingListItem


SHOPPING_ITEM_OUTPUT = {
    "type": "object",
    "required": ["id", "ingredientId", "foodId", "targetType", "title", "quantity", "unit", "quantityMode", "done", "rowVersion"],
    "properties": {
        "id": {"type": "string"},
        "ingredientId": {"type": ["string", "null"]},
        "foodId": {"type": ["string", "null"]},
        "targetType": {"type": "string", "enum": ["ingredient", "food", "free_text"]},
        "title": {"type": "string"},
        "quantity": {"type": "number"},
        "unit": {"type": "string"},
        "quantityMode": {"type": "string", "enum": ["track_quantity", "not_track_quantity"]},
        "displayLabel": {"type": ["string", "null"]},
        "reason": {"type": ["string", "null"]},
        "done": {"type": "boolean"},
        "rowVersion": {"type": "integer", "minimum": 1},
        "updatedAt": {"type": ["string", "null"]},
    },
}

SHOPPING_LIST_OUTPUT = {
    "type": "object",
    "required": ["count", "items"],
    "properties": {
        "count": {"type": "integer", "minimum": 0},
        "hasMore": {"type": "boolean"},
        "items": {"type": "array", "items": SHOPPING_ITEM_OUTPUT},
    },
}

SHOPPING_ITEM_READ_OUTPUT = {
    "type": "object",
    "required": ["item"],
    "properties": {"item": SHOPPING_ITEM_OUTPUT},
}


def shopping_read_pending(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    limit = int(payload.get("limit") or 50)
    offset = int(payload.get("offset") or 0)
    query = str(payload.get("query") or "").strip()
    ids = [str(item).strip() for item in payload.get("ids") or [] if str(item).strip()]
    exact = bool(payload.get("exact"))
    status = str(payload.get("status") or "pending")
    statement = select(ShoppingListItem).where(ShoppingListItem.family_id == context.family_id)
    if status == "pending":
        statement = statement.where(ShoppingListItem.done.is_(False))
    elif status == "completed":
        statement = statement.where(ShoppingListItem.done.is_(True))
    if ids:
        statement = statement.where(ShoppingListItem.id.in_(ids))
    if query:
        if exact:
            statement = statement.where(or_(ShoppingListItem.title == query, ShoppingListItem.reason == query))
        else:
            pattern = f"%{query}%"
            statement = statement.where(or_(ShoppingListItem.title.ilike(pattern), ShoppingListItem.reason.ilike(pattern)))
    items = list(
        context.db.scalars(
            statement.order_by(ShoppingListItem.updated_at.desc(), ShoppingListItem.id).offset(offset).limit(limit + 1)
        )
    )
    has_more = len(items) > limit
    items = items[:limit]
    return {
        "items": [serialize_shopping_tool_item(item) for item in items],
        "count": len(items),
        "hasMore": has_more,
    }


def serialize_shopping_tool_item(item: ShoppingListItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "ingredientId": item.ingredient_id,
        "foodId": item.food_id,
        "targetType": "food" if item.food_id else ("ingredient" if item.ingredient_id else "free_text"),
        "title": item.title,
        "quantity": float(item.quantity),
        "unit": item.unit,
        "quantityMode": item.quantity_mode.value if hasattr(item.quantity_mode, "value") else item.quantity_mode,
        "displayLabel": item.display_label,
        "reason": item.reason,
        "done": item.done,
        "rowVersion": row_version_int(item.row_version),
        "updatedAt": item.updated_at.isoformat() if item.updated_at is not None else None,
    }


def shopping_read_by_id(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    item = context.db.scalar(
        select(ShoppingListItem).where(
            ShoppingListItem.family_id == context.family_id,
            ShoppingListItem.id == str(payload["id"]),
        )
    )
    if item is None:
        raise ToolExecutionError("购物项不存在或不属于当前家庭", code="unknown_entity_id")
    return {"item": serialize_shopping_tool_item(item)}


def shopping_list_create_draft(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    raw_draft = payload.get("draft") if isinstance(payload.get("draft"), dict) else {}
    if any(
        isinstance(operation, dict)
        and operation.get("action") == "set_done"
        and isinstance(operation.get("payload"), dict)
        and operation["payload"].get("done") is True
        for operation in raw_draft.get("operations") or []
    ):
        raise ValueError("完成采购并入库请改由 inventory_analysis 处理，使用统一入库草稿同时更新购物状态和库存")
    normalized = normalize_shopping_list_draft(
        context.db,
        family_id=context.family_id,
        conversation_id=context.conversation_id,
        payload=raw_draft,
    )
    item_count = len(normalized.get("operations") or normalized.get("items") or [])
    return {"draft": normalized, "itemCount": item_count}


def register_shopping_tools(registry: ToolRegistry) -> None:
    register_tool(
        registry,
        name="shopping.read_pending",
        display_name="待采购清单",
        description="按 pending、completed 或 all 状态读取当前家庭待采购或已完成购物项。",
        side_effect="read",
        handler=shopping_read_pending,
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "query": {"type": "string", "maxLength": 100},
                "ids": {"type": "array", "maxItems": 50, "items": {"type": "string", "minLength": 1}},
                "exact": {"type": "boolean"},
                "status": {
                    "type": "string",
                    "enum": ["pending", "completed", "all"],
                    "default": "pending",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0, "maximum": 1000},
            },
        },
        output_schema=SHOPPING_LIST_OUTPUT,
        requires_followup=True,
        followup_hint="读取待采购清单后必须总结待处理项目、请求补充信息，或继续生成/调整购物清单草稿。",
    )
    register_tool(
        registry,
        name="shopping.read_by_id",
        display_name="购物项详情",
        description="读取当前家庭指定购物项的完整内容。",
        side_effect="read",
        handler=shopping_read_by_id,
        input_schema=READ_BY_ID_INPUT,
        output_schema=SHOPPING_ITEM_READ_OUTPUT,
        requires_followup=True,
        followup_hint="读取购物项详情后必须说明可调整项、请求补充信息，或继续生成/调整购物清单草稿。",
    )
    register_tool(
        registry,
        name="shopping.create_draft",
        display_name="购物清单确认表单",
        description="生成购物清单草稿，不写入业务表。",
        side_effect="draft",
        handler=shopping_list_create_draft,
        input_schema=draft_input_schema(SHOPPING_LIST_DRAFT_SCHEMA, include_intent_evidence=True),
        output_schema=draft_output_schema(SHOPPING_LIST_DRAFT_SCHEMA),
        draft_types=["shopping_list"],
    )
