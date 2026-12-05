from __future__ import annotations

from typing import Any

from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.common import register_tool
from app.ai.tools.registry import ToolRegistry
from app.ai.tools.schemas import FAMILY_MEMORY_DRAFT_INPUT_SCHEMA, draft_input_schema
from app.services.ai_contracts.drafts import FamilyMemoryDraftModel, export_draft_json_schema
from app.services.ai_operations.family_memories import normalize_family_memory_draft
from app.services.family_memories import (
    FAMILY_MEMORY_CATEGORIES,
    HouseholdMemoryService,
    compact_memory_for_ai,
    resolve_conversation_audience,
)

FAMILY_MEMORY_READ_INPUT = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "category": {
            "type": ["string", "null"],
            "enum": [*FAMILY_MEMORY_CATEGORIES, None],
            "description": "可选：按分类筛选记忆。",
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": 50,
            "description": "可选：最多返回记忆条数（1~50，默认 30）。",
        },
    },
}

FAMILY_MEMORY_ITEM_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id", "scope", "category", "normalizedKey", "content", "expiresAt", "rowVersion"],
    "properties": {
        "id": {"type": "string"},
        "scope": {"type": "string", "enum": ["family", "member"]},
        "category": {"type": "string", "enum": list(FAMILY_MEMORY_CATEGORIES)},
        "normalizedKey": {"type": "string"},
        "content": {"type": "string"},
        "expiresAt": {"type": ["string", "null"]},
        "rowVersion": {"type": "integer"},
    },
}

FAMILY_MEMORY_READ_OUTPUT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["audienceScope", "count", "items"],
    "properties": {
        "audienceScope": {"type": "string", "enum": ["family", "private"]},
        "count": {"type": "integer", "minimum": 0},
        "items": {"type": "array", "items": FAMILY_MEMORY_ITEM_SCHEMA},
    },
}

FAMILY_MEMORY_DRAFT_OBJECT_SCHEMA = export_draft_json_schema(FamilyMemoryDraftModel)
FAMILY_MEMORY_DRAFT_INPUT = draft_input_schema(FAMILY_MEMORY_DRAFT_INPUT_SCHEMA)
FAMILY_MEMORY_DRAFT_OUTPUT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["draft"],
    "properties": {
        "draft": {"type": "object"},
    },
}


def execute_family_memory_read(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    audience = resolve_conversation_audience(
        context.db,
        family_id=context.family_id,
        conversation_id=context.conversation_id,
        user_id=context.user_id,
    )
    raw_category = payload.get("category")
    category = str(raw_category).strip() if isinstance(raw_category, str) and raw_category.strip() else None
    limit = int(payload.get("limit") or 30)
    rows = HouseholdMemoryService.list_effective_memories_for_audience(
        context.db,
        family_id=context.family_id,
        audience_scope=audience.scope,
        subject_user_id=audience.subject_user_id,
        category=category,
        limit=limit,
    )
    items = [compact_memory_for_ai(row) for row in rows]
    return {
        "audienceScope": audience.scope,
        "count": len(items),
        "items": items,
    }


def execute_family_memory_create_draft(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    raw_draft = payload.get("draft")
    if not isinstance(raw_draft, dict):
        raise ValueError("家庭记忆草稿必须是对象。")
    normalized = normalize_family_memory_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        conversation_id=context.conversation_id,
        payload=raw_draft,
        phase="proposal",
    )
    return {"draft": normalized}


def register_family_memory_tools(registry: ToolRegistry) -> None:
    register_tool(
        registry,
        name="family_memory.read",
        display_name="家庭记忆",
        description=(
            "按当前会话可见受众安全读取小灶已记住的家庭软事实（厨具条件、做饭习惯、口味补充、临时约束等）。"
            "公开家庭会话只返回全家共享记忆，私有会话返回全家共享与本人私有记忆。"
        ),
        side_effect="read",
        concurrency_mode="parallel_safe",
        handler=execute_family_memory_read,
        input_schema=FAMILY_MEMORY_READ_INPUT,
        output_schema=FAMILY_MEMORY_READ_OUTPUT,
        requires_followup=True,
        followup_hint="读取有效记忆后，结合结果回答用户或生成更新/删除记忆草稿。",
    )
    register_tool(
        registry,
        name="family_memory.create_draft",
        display_name="家庭记忆草稿",
        description=(
            "仅在用户明确要求“记住/更新/忘掉”厨具条件、做饭时长习惯、口味补充或带过期时间的临时约束时生成待确认草稿。"
            "不得用于过敏或长期忌口（此类硬禁忌须引导用户在家庭/成员资料维护）；用户将在确认卡上明确选择「仅我可见」或「共享给全家」。"
        ),
        side_effect="draft",
        concurrency_mode="serial_stateful",
        draft_types=["family_memory"],
        handler=execute_family_memory_create_draft,
        input_schema=FAMILY_MEMORY_DRAFT_INPUT,
        output_schema=FAMILY_MEMORY_DRAFT_OUTPUT,
        allow_strict_mode=True,
    )
