from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.common import register_tool
from app.ai.tools.registry import ToolRegistry
from app.core.enums import MembershipStatus
from app.models.domain import Family, Membership
from app.services.dietary_avoidances import collect_effective_family_dietary_context


FAMILY_READ_CONTEXT_INPUT = {
    "type": "object",
    "additionalProperties": False,
    "properties": {},
}
FAMILY_READ_CONTEXT_OUTPUT = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "familyId",
        "name",
        "location",
        "preferences",
        "avoidances",
        "effectivePreferences",
        "effectiveAvoidances",
        "members",
    ],
    "properties": {
        "familyId": {"type": "string"},
        "name": {"type": "string"},
        "location": {"type": "string"},
        "preferences": {"type": "array", "items": {"type": "string"}},
        "avoidances": {"type": "array", "items": {"type": "string"}},
        "effectivePreferences": {"type": "array", "items": {"type": "string"}},
        "effectiveAvoidances": {"type": "array", "items": {"type": "string"}},
        "members": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "id",
                    "familyId",
                    "userId",
                    "displayName",
                    "role",
                    "foodPreferences",
                    "foodAvoidances",
                ],
                "properties": {
                    "id": {"type": "string"},
                    "familyId": {"type": "string"},
                    "userId": {"type": "string"},
                    "displayName": {"type": "string"},
                    "role": {"type": "string"},
                    "foodPreferences": {"type": "array", "items": {"type": "string"}},
                    "foodAvoidances": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}


def _clean_string_list(collection: list[str] | tuple[str, ...] | None) -> list[str]:
    if not collection:
        return []
    return [cleaned for raw in collection if (cleaned := str(raw or "").strip())]


def execute_family_read_context(
    context: ToolContext,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    del arguments
    family = context.db.get(Family, context.family_id)
    if family is None:
        raise ValueError("当前家庭不存在")

    members = list(
        context.db.scalars(
            select(Membership)
            .options(selectinload(Membership.user))
            .where(
                Membership.family_id == context.family_id,
                Membership.status == MembershipStatus.ACTIVE,
            )
            .order_by(Membership.created_at.asc(), Membership.id.asc())
        )
    )
    effective_preferences, effective_avoidances = collect_effective_family_dietary_context(
        context.db,
        family_id=context.family_id,
    )
    member_records = [
        {
            "id": member.id,
            "familyId": member.family_id,
            "userId": member.user_id,
            "displayName": member.user.display_name,
            "role": member.role.value,
            "foodPreferences": _clean_string_list(getattr(member, "food_preferences", None)),
            "foodAvoidances": _clean_string_list(getattr(member, "food_avoidances", None)),
        }
        for member in members
    ]
    effective_pref_list = list(effective_preferences)
    effective_avoid_list = list(effective_avoidances)
    return {
        "familyId": family.id,
        "name": family.name,
        "location": family.location,
        "preferences": effective_pref_list,
        "avoidances": effective_avoid_list,
        "effectivePreferences": effective_pref_list,
        "effectiveAvoidances": effective_avoid_list,
        "members": member_records,
    }


def register_family_context_tools(registry: ToolRegistry) -> None:
    register_tool(
        registry,
        name="family.read_context",
        display_name="家庭饮食偏好",
        description="读取当前家庭及各活跃成员的饮食偏好、忌口和安全成员摘要，用于生成符合家庭情况的建议。",
        side_effect="read",
        handler=execute_family_read_context,
        input_schema=FAMILY_READ_CONTEXT_INPUT,
        output_schema=FAMILY_READ_CONTEXT_OUTPUT,
        requires_followup=True,
        followup_hint="读取家庭饮食偏好后，继续结合当前任务生成建议或草稿。",
    )
