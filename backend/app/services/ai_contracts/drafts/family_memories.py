"""Pydantic v2 SSOT draft schema for `family_memory` (Wave 3, Spec §3.5 & §8).

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.services.ai_contracts.drafts.base import DraftContractModel


class FamilyMemoryDraftModel(DraftContractModel):
    draftType: Literal["family_memory"] = "family_memory"
    schemaVersion: Literal["family_memory.v1"] = "family_memory.v1"
    action: Literal["create", "update", "delete"] = "create"
    scope: Literal["family", "member"] = Field(
        default="member",
        description="可见范围：family（全家共享）或 member（仅本人私有会话可见）。",
    )
    category: Literal["preference", "appliance", "routine", "temporary_constraint", "recipe_note"] = Field(
        default="preference",
        description="软事实分类：preference/appliance/routine/temporary_constraint/recipe_note。",
    )
    content: str | None = Field(
        default=None,
        min_length=1,
        max_length=500,
        description="要记住的软事实内容（create 必填；不含过敏或长期忌口）。",
    )
    normalizedKey: str | None = Field(default=None, max_length=120)
    expiresAt: str | None = Field(
        default=None,
        max_length=64,
        description="可选过期日期或时间（YYYY-MM-DD 或 ISO-8601），适合临时约束。",
    )
    clearExpiresAt: bool | None = None
    targetId: str | None = Field(default=None, max_length=64)
    expectedRowVersion: int | None = Field(default=None, ge=1)
