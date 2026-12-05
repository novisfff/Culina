from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from app.ai.errors import ToolExecutionError
from app.ai.observability import error_codes
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.common import register_tool
from app.ai.tools.draft_validation import normalize_meal_log_draft
from app.ai.tools.registry import ToolRegistry
from app.ai.workflows.runner_support.attachments import validate_current_attachment_ids
from app.ai.tools.schemas import (
    MEAL_LOG_DRAFT_INPUT_SCHEMA,
    MEAL_LOG_DRAFT_SCHEMA,
    READ_BY_ID_INPUT,
    SEARCH_INPUT,
    draft_input_schema,
    draft_output_schema,
)
from app.models.domain import Food, MealLog, MealLogFood
from app.repos.media import build_media_map, get_media_assets_for_entities
from app.services.serializers import serialize_meal_log


MEAL_LOG_ITEM_OUTPUT = {
    "type": "object",
    "required": ["id", "date", "mealType", "rowVersion"],
    "properties": {
        "id": {"type": "string"},
        "date": {"type": "string"},
        "mealType": {"type": "string", "enum": ["breakfast", "lunch", "dinner", "snack"]},
        "foods": {"type": "array", "items": {"type": "object"}},
        "foodEntries": {"type": "array", "items": {"type": "object"}},
        "participantUserIds": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": ["string", "null"]},
        "mood": {"type": ["string", "null"]},
        "photos": {"type": "array", "items": {"type": "object"}},
        "rowVersion": {"type": "integer", "minimum": 1},
        "createdAt": {"type": ["string", "null"]},
        "updatedAt": {"type": ["string", "null"]},
    },
}

MEAL_LOG_LIST_OUTPUT = {
    "type": "object",
    "required": ["count", "items"],
    "properties": {
        "count": {"type": "integer", "minimum": 0},
        "hasMore": {"type": "boolean"},
        "missingIds": {"type": "array", "items": {"type": "string"}},
        "items": {"type": "array", "items": MEAL_LOG_ITEM_OUTPUT},
    },
}

MEAL_LOG_READ_OUTPUT = {
    "type": "object",
    "required": ["item"],
    "properties": {"item": MEAL_LOG_ITEM_OUTPUT},
}


def _tool_date(value: Any) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _tool_enum(value: Any) -> str:
    return value.value if hasattr(value, "value") else str(value)


def _tool_datetime(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _serialize_meal_log_tool_item(
    meal_log: MealLog,
    media_map: dict[tuple[str, str], list[Any]],
) -> dict[str, Any]:
    record = serialize_meal_log(meal_log, media_map)
    food_entries = [
        {
            "id": entry["id"],
            "foodId": entry["food_id"],
            "foodName": entry["food_name"],
            "servings": entry["servings"],
            "note": entry["note"],
            "rating": entry["rating"],
        }
        for entry in record["food_entries"]
    ]
    return {
        "id": record["id"],
        "date": _tool_date(record["date"]),
        "mealType": _tool_enum(record["meal_type"]),
        "foods": food_entries,
        "foodEntries": food_entries,
        "participantUserIds": list(record["participant_user_ids"] or []),
        "notes": record["notes"],
        "mood": record["mood"],
        "photos": record["photos"],
        "rowVersion": int(record["row_version"]),
        "createdAt": _tool_datetime(record["created_at"]),
        "updatedAt": _tool_datetime(record["updated_at"]),
    }


def meal_log_read_recent(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    ids = list(dict.fromkeys(str(item).strip() for item in payload.get("ids") or [] if str(item).strip()))
    raw_limit = payload.get("limit")
    limit = int(raw_limit) if raw_limit is not None else (max(8, len(ids)) if ids else 8)
    offset = int(payload.get("offset") or 0)
    query = str(payload.get("query") or "").strip()
    exact = bool(payload.get("exact"))
    meal_type = str(payload.get("mealType") or payload.get("meal_type") or "").strip()
    date_from = str(payload.get("dateFrom") or payload.get("date_from") or "").strip()
    date_to = str(payload.get("dateTo") or payload.get("date_to") or "").strip()
    parsed_date_from: date | None = None
    parsed_date_to: date | None = None
    if date_from:
        try:
            parsed_date_from = date.fromisoformat(date_from)
        except ValueError as exc:
            raise ToolExecutionError(
                "dateFrom 格式不正确，请使用 YYYY-MM-DD。",
                code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
            ) from exc
    if date_to:
        try:
            parsed_date_to = date.fromisoformat(date_to)
        except ValueError as exc:
            raise ToolExecutionError(
                "dateTo 格式不正确，请使用 YYYY-MM-DD。",
                code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
            ) from exc
    statement = (
        select(MealLog)
        .options(selectinload(MealLog.food_entries).selectinload(MealLogFood.food))
        .where(MealLog.family_id == context.family_id)
    )
    if ids:
        statement = statement.where(MealLog.id.in_(ids))
    if meal_type:
        statement = statement.where(MealLog.meal_type == meal_type)
    if parsed_date_from is not None:
        statement = statement.where(MealLog.date >= parsed_date_from)
    if parsed_date_to is not None:
        statement = statement.where(MealLog.date <= parsed_date_to)
    if query:
        pattern = query if exact else f"%{query}%"
        food_name_clause = Food.name == query if exact else Food.name.ilike(pattern)
        food_clause = MealLog.food_entries.any(MealLogFood.food.has(food_name_clause))
        notes_clause = MealLog.notes == query if exact else MealLog.notes.ilike(pattern)
        mood_clause = MealLog.mood == query if exact else MealLog.mood.ilike(pattern)
        statement = statement.where(or_(notes_clause, mood_clause, food_clause))
    logs = list(
        context.db.scalars(
            statement.order_by(MealLog.date.desc(), MealLog.created_at.desc()).offset(offset).limit(limit + 1)
        )
    )
    has_more = len(logs) > limit
    logs = logs[:limit]
    if ids:
        has_filters_or_paging = bool(query or meal_type or date_from or date_to or offset > 0 or has_more)
        if has_filters_or_paging:
            existing_ids = set(
                context.db.scalars(
                    select(MealLog.id).where(
                        MealLog.family_id == context.family_id,
                        MealLog.id.in_(ids),
                    )
                )
            )
        else:
            existing_ids = {item.id for item in logs}
        if not logs and not query and not meal_type and not date_from and not date_to and offset == 0 and not existing_ids:
            raise ToolExecutionError("餐食记录不存在或不属于当前家庭", code="unknown_entity_id")
    media_map = build_media_map(
        get_media_assets_for_entities(
            context.db,
            family_id=context.family_id,
            entity_type="meal_log",
            entity_ids=[item.id for item in logs],
        )
    )
    result: dict[str, Any] = {
        "items": [
            _serialize_meal_log_tool_item(item, media_map)
            for item in logs
        ],
        "count": len(logs),
        "hasMore": has_more,
    }
    if ids:
        result["missingIds"] = [item_id for item_id in ids if item_id not in existing_ids]
    return result


def meal_log_read_by_id(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    meal_log = context.db.scalar(
        select(MealLog)
        .options(selectinload(MealLog.food_entries).selectinload(MealLogFood.food))
        .where(MealLog.family_id == context.family_id, MealLog.id == str(payload["id"]))
    )
    if meal_log is None:
        raise ToolExecutionError("餐食记录不存在或不属于当前家庭", code="unknown_entity_id")
    media_map = build_media_map(
        get_media_assets_for_entities(
            context.db,
            family_id=context.family_id,
            entity_type="meal_log",
            entity_ids=[meal_log.id],
        )
    )
    return {"item": _serialize_meal_log_tool_item(meal_log, media_map)}


def meal_log_create_draft(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    raw_draft = payload.get("draft") if isinstance(payload.get("draft"), dict) else {}
    normalized = normalize_meal_log_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        payload=raw_draft,
    )
    action = str(normalized.get("action") or "")
    meal_payload = (
        normalized.get("payload")
        if action in {"create", "update_details"}
        else (normalized if not action else None)
    )
    if isinstance(meal_payload, dict):
        meal_payload["mediaIds"] = validate_current_attachment_ids(
            context.db,
            family_id=context.family_id,
            requested_media_ids=meal_payload.get("mediaIds") or [],
            current_attachments=context.current_message_attachments,
            existing_entity_type="meal_log" if action == "update_details" else None,
            existing_entity_id=str(normalized.get("targetId") or "") or None,
        )
    item_count = len(normalized.get("foods") or [])
    if not item_count and isinstance(normalized.get("payload"), dict):
        item_count = (
            len(normalized["payload"].get("foods") or [])
            or len(normalized["payload"].get("foodEntryRatings") or [])
            or 1
        )
    return {"draft": normalized, "itemCount": item_count}


def register_meal_log_tools(registry: ToolRegistry) -> None:
    register_tool(
        registry,
        name="meal_log.read_recent",
        display_name="最近餐食记录",
        description="读取当前家庭近期餐食记录，也支持传 ids 精确读取指定餐食记录详情。",
        side_effect="read",
        handler=meal_log_read_recent,
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "query": {"type": ["string", "null"], "maxLength": 100, "description": "可选：按菜名、备注或心情检索。"},
                "ids": {
                    "type": ["array", "null"],
                    "maxItems": 50,
                    "items": {"type": "string", "minLength": 1},
                    "description": "可选：按餐食记录 ID 精确读取详情。",
                },
                "exact": {"type": ["boolean", "null"], "description": "可选：是否精确匹配 query。"},
                "mealType": {
                    "type": ["string", "null"],
                    "enum": ["breakfast", "lunch", "dinner", "snack", None],
                    "description": "可选：按餐别筛选。",
                },
                "dateFrom": {"type": ["string", "null"], "minLength": 10, "maxLength": 10, "description": "可选：起始日期 YYYY-MM-DD。"},
                "dateTo": {"type": ["string", "null"], "minLength": 10, "maxLength": 10, "description": "可选：结束日期 YYYY-MM-DD。"},
                "limit": {"type": ["integer", "null"], "minimum": 1, "maximum": 100, "description": "可选：最多返回条数（1~100，默认 8）。"},
                "offset": {"type": ["integer", "null"], "minimum": 0, "maximum": 1000, "description": "可选：分页偏移量（默认 0）。"},
            },
        },
        output_schema=MEAL_LOG_LIST_OUTPUT,
        requires_followup=True,
        followup_hint="读取近期餐食记录后必须总结相关记录、请求补充信息，或继续生成/调整用餐记录草稿。",
    )
    register_tool(
        registry,
        name="meal_log.create_draft",
        display_name="餐食记录确认表单",
        description=(
            "生成餐食记录可编辑草稿，不直接写入业务表。"
            "记录新的一餐填 date、mealType 与 foods（每项仅 foodId 必填，可放顶层或 action='create' 的 payload 内）；"
            "修改备注/评分/菜品组成填 action（update_details/rate_food/update_composition）、targetId、expectedRowVersion 与 payload。"
            "若要按菜谱做菜并扣减食材库存，请改用 recipe.create_cook_draft。"
            "foodId 必须来自当前家庭真实检索结果或 `$ref:`，draftType/schemaVersion 可省略。"
        ),
        side_effect="draft",
        handler=meal_log_create_draft,
        input_schema=draft_input_schema(MEAL_LOG_DRAFT_INPUT_SCHEMA, include_intent_evidence=True),
        output_schema=draft_output_schema(MEAL_LOG_DRAFT_SCHEMA),
        draft_types=["meal_log"],
        allow_strict_mode=False,
    )
