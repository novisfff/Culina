from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.security import validate_password_strength

from app.core.enums import UserRole
from app.schemas.family import FamilyDetailOut, normalize_food_context_tags
from app.schemas.media import MediaAssetOut


class UserSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    username: str
    display_name: str
    email: str | None = None
    phone: str | None = None
    avatar_seed: str
    avatar_image: MediaAssetOut | None = None
    must_change_password: bool = False


class MembershipSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    family_id: str
    user_id: str
    role: UserRole
    status: str
    food_preferences: list[str] = Field(default_factory=list)
    food_avoidances: list[str] = Field(default_factory=list)


class LoginRequest(BaseModel):
    username: str
    password: str


class UpdateProfileRequest(BaseModel):
    display_name: str
    email: str | None = None
    phone: str | None = None
    avatar_seed: str | None = None
    avatar_media_id: str | None = None
    pending_image_job_id: str | None = None
    food_preferences: list[str] | None = None
    food_avoidances: list[str] | None = None

    @field_validator("food_preferences", "food_avoidances")
    @classmethod
    def validate_profile_food_context(cls, value: list[str] | None) -> list[str] | None:
        return normalize_food_context_tags(value)


class UpdatePasswordRequest(BaseModel):
    current_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, value: str) -> str:
        return validate_password_strength(value)

    @model_validator(mode="after")
    def validate_password_changed(self) -> "UpdatePasswordRequest":
        if self.new_password == self.current_password:
            raise ValueError("新密码不能与当前密码相同")
        return self


class AuthSnapshotResponse(BaseModel):
    user: UserSummary
    membership: MembershipSummary
    family: FamilyDetailOut


class LoginResponse(AuthSnapshotResponse):
    access_token: str


class RefreshResponse(LoginResponse):
    pass


class MeResponse(AuthSnapshotResponse):
    pass
