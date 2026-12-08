from __future__ import annotations

from typing import Any

from sqlalchemy import or_, select

from app.services.ai_contracts.errors import ToolExecutionError
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.common import register_tool, row_version_int
from app.services.ai_contracts.draft_validation import normalize_shopping_list_draft
from app.ai.tools.registry import ToolRegistry
from app.ai.tools.schemas import (
    READ_BY_ID_INPUT,
    SHOPPING_LIST_DRAFT_INPUT_SCHEMA,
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
        "missingIds": {"type": "array", "items": {"type": "string"}},
        "items": {"type": "array", "items": SHOPPING_ITEM_OUTPUT},
    },
}

SHOPPING_ITEM_READ_OUTPUT = {
    "type": "object",
    "required": ["item"],
    "properties": {"item": SHOPPING_ITEM_OUTPUT},
}


def shopping_read_pending(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    ids = list(dict.fromkeys(str(item).strip() for item in payload.get("ids") or [] if str(item).strip()))
    raw_limit = payload.get("limit")
    limit = int(raw_limit) if raw_limit is not None else (max(50, len(ids)) if ids else 50)
    offset = int(payload.get("offset") or 0)
    query = str(payload.get("query") or "").strip()
    exact = bool(payload.get("exact"))
    raw_status = str(payload.get("status") or "").strip()
    status = raw_status or ("all" if ids else "pending")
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
    result: dict[str, Any] = {
        "items": [serialize_shopping_tool_item(item) for item in items],
        "count": len(items),
        "hasMore": has_more,
    }
    if ids:
        has_filters_or_paging = status != "all" or bool(query) or offset > 0 or has_more
        if has_filters_or_paging:
            existing_ids = set(
                context.db.scalars(
                    select(ShoppingListItem.id).where(
                        ShoppingListItem.family_id == context.family_id,
                        ShoppingListItem.id.in_(ids),
                    )
                )
            )
        else:
            existing_ids = {item.id for item in items}
        if not items and not query and offset == 0 and not existing_ids:
            raise ToolExecutionError("购物项不存在或不属于当前家庭", code="unknown_entity_id")
        result["missingIds"] = [item_id for item_id in ids if item_id not in existing_ids]
    return result


shopping_read = shopping_read_pending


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
    raw_operations = raw_draft.get("operations") or []
    done_true_ops = [
        operation
        for operation in raw_operations
        if isinstance(operation, dict)
        and operation.get("action") == "set_done"
        and isinstance(operation.get("payload"), dict)
        and operation["payload"].get("done") is True
    ]
    if done_true_ops:
        done_target_ids = {
            str(operation.get("targetId") or operation.get("target_id") or "").strip()
            for operation in done_true_ops
        }
        done_target_ids.discard("")
        items_by_id = (
            {
                item.id: item
                for item in context.db.scalars(
                    select(ShoppingListItem).where(
                        ShoppingListItem.family_id == context.family_id,
                        ShoppingListItem.id.in_(done_target_ids),
                    )
                )
            }
            if done_target_ids
            else {}
        )
        bound_in_batch = {
            str(operation.get("targetId") or operation.get("target_id") or "").strip()
            for operation in raw_operations
            if isinstance(operation, dict)
            and str(operation.get("action") or "") == "update"
            and isinstance(operation.get("payload"), dict)
            and any(
                str(operation["payload"].get(key) or "").strip()
                for key in ("ingredient_id", "ingredientId", "food_id", "foodId")
            )
        }
        bound_in_batch.discard("")
        for operation in done_true_ops:
            target_id = str(operation.get("targetId") or operation.get("target_id") or "").strip()
            target_item = items_by_id.get(target_id)
            if (
                target_item is None
                or target_item.ingredient_id is not None
                or target_item.food_id is not None
                or target_id in bound_in_batch
            ):
                raise ValueError(
                    "完成采购并入库请改由 inventory_analysis 处理，使用统一入库草稿同时更新购物状态和库存"
                )
    normalized = normalize_shopping_list_draft(
        context.db,
        family_id=context.family_id,
        conversation_id=context.conversation_id,
        payload=raw_draft,
    )
    item_count = len(normalized.get("operations") or [])
    return {"draft": normalized, "itemCount": item_count}


def register_shopping_tools(registry: ToolRegistry) -> None:
    register_tool(
        registry,
        name="shopping.read",
        display_name="购物清单",
        description=(
            "读取当前家庭购物清单项（支持按 pending/completed/all 状态、关键词或 ids 精确查询；"
            "传入 ids 且未指定 status 时默认查询 all 状态，未传 ids 时默认 pending）。"
        ),
        side_effect="read",
        handler=shopping_read,
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "query": {"type": ["string", "null"], "maxLength": 100, "description": "可选：按名称或备注筛选。"},
                "ids": {
                    "type": ["array", "null"],
                    "maxItems": 50,
                    "items": {"type": "string", "minLength": 1},
                    "description": "可选：按购物项 ID 精确读取详情（未显式传 status 时自动查 all 状态）。",
                },
                "exact": {"type": ["boolean", "null"], "description": "可选：是否精确匹配 query。"},
                "status": {
                    "type": ["string", "null"],
                    "enum": ["pending", "completed", "all", None],
                    "description": "可选：pending=待采购（默认），completed=已完成，all=全部（传 ids 时默认 all）。",
                },
                "limit": {"type": ["integer", "null"], "minimum": 1, "maximum": 100, "description": "可选：最多返回条数（1~100，默认 50）。"},
                "offset": {"type": ["integer", "null"], "minimum": 0, "maximum": 1000, "description": "可选：分页偏移量（默认 0）。"},
            },
        },
        output_schema=SHOPPING_LIST_OUTPUT,
        requires_followup=True,
        followup_hint="读取购物清单后必须总结待处理项目、请求补充信息，或继续生成/调整购物清单草稿。",
    )
    register_tool(
        registry,
        name="shopping.create_draft",
        display_name="购物清单确认表单",
        description=(
            "生成购物清单可编辑草稿（shopping_list_operation.v1），不直接写入业务表。"
            "统一填 draft.operations：新增填 action='create' + payload；修改、删除、恢复未完成（action='set_done' 且 done=false）或划掉纯自由文本杂项（done=true）必填 targetId 与 expectedRowVersion。"
            "目录食材或成品食物的「已买到/采购入库」严禁使用本工具，请改用 inventory.create_intake_draft。"
            "已有食材或成品食物先通过 catalog.resolve(kind='purchasable') 获取真实 ingredientId/foodId，draftType/schemaVersion 可省略。"
        ),
        side_effect="draft",
        handler=shopping_list_create_draft,
        input_schema=draft_input_schema(SHOPPING_LIST_DRAFT_INPUT_SCHEMA, include_intent_evidence=True),
        output_schema=draft_output_schema(SHOPPING_LIST_DRAFT_SCHEMA),
        draft_types=["shopping_list"],
        allow_strict_mode=False,
    )
