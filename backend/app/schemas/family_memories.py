from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


FamilyMemoryScope = Literal["family", "member"]
FamilyMemoryCategory = Literal[
    "preference",
    "appliance",
    "routine",
    "temporary_constraint",
    "recipe_note",
]
FamilyMemoryStatus = Literal["active", "superseded", "expired", "deleted"]
FamilyMemorySourceType = Literal["explicit_user", "manual_ui", "reflection"]


class FamilyMemoryOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    family_id: str
    scope: FamilyMemoryScope
    subject_user_id: str | None = None
    category: FamilyMemoryCategory
    normalized_key: str
    content: str
    confidence: float = 1.0
    source_type: FamilyMemorySourceType
    source_conversation_id: str | None = None
    source_visibility: str | None = None
    status: FamilyMemoryStatus
    is_expired: bool = False
    expires_at: str | None = None
    row_version: int = 1
    created_at: str
    updated_at: str
    created_by: str | None = None
    updated_by: str | None = None
    can_edit: bool = True
    can_delete: bool = True
    can_convert_to_member: bool = False


class FamilyMemoryListResponse(BaseModel):
    items: list[FamilyMemoryOut]
    total: int


class FamilyMemoryCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: FamilyMemoryScope = "member"
    category: FamilyMemoryCategory = "preference"
    content: str = Field(..., min_length=1, max_length=500)
    normalized_key: str | None = Field(default=None, max_length=120)
    expires_at: datetime | str | None = None


class FamilyMemoryUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: FamilyMemoryScope | None = None
    category: FamilyMemoryCategory | None = None
    content: str | None = Field(default=None, min_length=1, max_length=500)
    normalized_key: str | None = Field(default=None, max_length=120)
    expires_at: datetime | str | None = None
    clear_expires_at: bool = False
    expected_row_version: int | None = Field(default=None, ge=1)


class FamilyMemoryDeleteResponse(BaseModel):
    deleted: bool = True
    id: str
