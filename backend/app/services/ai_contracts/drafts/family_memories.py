"""Pydantic v2 SSOT draft schema for `family_memory` (Wave 3, Spec §3.5 & §8).

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.services.ai_contracts.drafts.base import DraftContractModel


class FamilyMemoryDraftModel(DraftContractModel):
    draftType: Literal["family_memory"] = Field(
        default="family_memory",
        description="草稿类型，固定为 family_memory（可省略，服务端自动补齐）。",
    )
    schemaVersion: Literal["family_memory.v1"] = Field(
        default="family_memory.v1",
        description="草稿版本，固定为 family_memory.v1（可省略，服务端自动补齐）。",
    )
    action: Literal["create", "update", "delete"] = Field(
        default="create",
        description="操作类型：create 新增记忆；update 更新既有记忆；delete 忘掉/删除既有记忆。",
    )
    scope: Literal["family", "member"] = Field(
        default="member",
        description="可见范围：family（全家共享）或 member（仅本人私有会话可见）。",
    )
    category: Literal["preference", "appliance", "routine", "temporary_constraint", "recipe_note"] = Field(
        default="preference",
        description="软事实分类：preference（口味偏好）、appliance（厨具设备）、routine（日常做饭习惯）、temporary_constraint（临时约束）、recipe_note（菜谱备注）。",
    )
    content: str | None = Field(
        default=None,
        max_length=500,
        description="要记住的软事实内容（action=create 必填非空；update 可选；delete 可省略或传 null；不含过敏或长期忌口）。",
    )
    normalizedKey: str | None = Field(
        default=None,
        max_length=120,
        description="可选：用于合并去重的简短主题键（不传时由服务端自动推导）。",
    )
    expiresAt: str | None = Field(
        default=None,
        max_length=64,
        description="可选：过期日期或时间（YYYY-MM-DD 或 ISO-8601），适合临时约束。",
    )
    clearExpiresAt: bool | None = Field(
        default=None,
        description="可选：仅 update 时设为 true 可清除原有过期时间。",
    )
    targetId: str | None = Field(
        default=None,
        max_length=64,
        description="目标记忆 ID（update/delete 必填，来自 family_memory.read 返回的 id）。",
    )
    expectedRowVersion: int | None = Field(
        default=None,
        ge=1,
        description="可选：并发版本号（来自 family_memory.read 返回的 rowVersion）。",
    )
