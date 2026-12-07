from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy import BigInteger, Boolean, CheckConstraint, DDL, Date, DateTime, Enum as SqlEnum, Float, ForeignKey, Index, Integer, JSON, Numeric, String, Text, UniqueConstraint, event
from sqlalchemy.dialects import mysql
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.sql.expression import ClauseElement

from app.core.enums import (
    ActivityAction,
    ActivityHighlightKind,
    AiMode,
    AIConversationVisibility,
    Difficulty,
    FoodType,
    ImageGenerationMode,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryAvailabilityLevel,
    InventoryConfirmationSource,
    InventoryOperationChangeType,
    InventoryOperationEntityType,
    InventoryOperationStatus,
    InventoryOperationType,
    InventoryStatus,
    InventoryTargetType,
    MealLogRecordStatus,
    MealLogRecordTargetKind,
    MealType,
    MediaSource,
    MembershipStatus,
    UserRole,
)
from app.core.utils import create_id, utcnow


class _EmptyJsonArrayDefault(ClauseElement):
    """Dialect-aware empty JSON array server default ('[]' on SQLite, (JSON_ARRAY()) on MySQL)."""


@compiles(_EmptyJsonArrayDefault)
def _compile_empty_json_array_default(element: _EmptyJsonArrayDefault, compiler: Any, **kw: Any) -> str:
    return "'[]'"


@compiles(_EmptyJsonArrayDefault, "mysql")
def _compile_empty_json_array_default_mysql(element: _EmptyJsonArrayDefault, compiler: Any, **kw: Any) -> str:
    return "(JSON_ARRAY())"


class _EmptyJsonObjectDefault(ClauseElement):
    """Dialect-aware empty JSON object server default ('{}' on SQLite, (JSON_OBJECT()) on MySQL)."""


@compiles(_EmptyJsonObjectDefault)
def _compile_empty_json_object_default(element: _EmptyJsonObjectDefault, compiler: Any, **kw: Any) -> str:
    return "'{}'"


@compiles(_EmptyJsonObjectDefault, "mysql")
def _compile_empty_json_object_default_mysql(element: _EmptyJsonObjectDefault, compiler: Any, **kw: Any) -> str:
    return "(JSON_OBJECT())"


class Base(DeclarativeBase):
    pass


class AuditMixin:
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class Family(AuditMixin, Base):
    __tablename__ = "families"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("family"))
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    motto: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    location: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    food_preferences: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    food_avoidances: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    memberships: Mapped[list["Membership"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    ingredients: Mapped[list["Ingredient"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    inventory_items: Mapped[list["InventoryItem"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    ingredient_inventory_states: Mapped[list["IngredientInventoryState"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    inventory_operations: Mapped[list["InventoryOperation"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    shopping_items: Mapped[list["ShoppingListItem"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    recipes: Mapped[list["Recipe"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    food_scenes: Mapped[list["FoodScene"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    food_plan_items: Mapped[list["FoodPlanItem"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    foods: Mapped[list["Food"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    meal_logs: Mapped[list["MealLog"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    activity_logs: Mapped[list["ActivityLog"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    media_assets: Mapped[list["MediaAsset"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    ai_conversations: Mapped[list["AIConversation"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    ai_conversation_events: Mapped[list["AIConversationEvent"]] = relationship(
        back_populates="family", cascade="all, delete-orphan"
    )
    ai_recommendations: Mapped[list["AIRecommendation"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    ai_agent_runs: Mapped[list["AIAgentRun"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    ai_messages: Mapped[list["AIMessage"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    ai_run_events: Mapped[list["AIRunEvent"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    ai_task_drafts: Mapped[list["AITaskDraft"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    ai_run_changesets: Mapped[list["AIRunChangeset"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    ai_approval_requests: Mapped[list["AIApprovalRequest"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    ai_user_approvals: Mapped[list["AIUserApproval"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    ai_operations: Mapped[list["AIOperation"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    ai_image_generation_jobs: Mapped[list["AIImageGenerationJob"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    search_documents: Mapped[list["SearchDocument"]] = relationship(back_populates="family", cascade="all, delete-orphan")
    search_index_jobs: Mapped[list["SearchIndexJob"]] = relationship(back_populates="family", cascade="all, delete-orphan")


class User(AuditMixin, Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("user"))
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    avatar_seed: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    must_change_password: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=sa.false(),
        nullable=False,
    )

    credential: Mapped["UserCredential"] = relationship(back_populates="user", cascade="all, delete-orphan", uselist=False)
    memberships: Mapped[list["Membership"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    food_plan_items: Mapped[list["FoodPlanItem"]] = relationship(back_populates="user")


class UserCredential(Base):
    __tablename__ = "user_credentials"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("credential"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    user: Mapped["User"] = relationship(back_populates="credential")


class Membership(AuditMixin, Base):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("family_id", "user_id", name="uq_memberships_family_user"),
        Index("ix_memberships_family_status", "family_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("membership"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    role: Mapped[UserRole] = mapped_column(SqlEnum(UserRole, native_enum=False), nullable=False)
    status: Mapped[MembershipStatus] = mapped_column(
        SqlEnum(MembershipStatus, native_enum=False, length=32),
        default=MembershipStatus.ACTIVE,
        nullable=False,
    )
    food_avoidances: Mapped[list[str]] = mapped_column(
        JSON,
        default=list,
        server_default=sa.DefaultClause(_EmptyJsonArrayDefault()),
        nullable=False,
    )
    food_preferences: Mapped[list[str]] = mapped_column(
        JSON,
        default=list,
        server_default=sa.DefaultClause(_EmptyJsonArrayDefault()),
        nullable=False,
    )
    ai_auto_execution_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=sa.true(),
        nullable=False,
    )

    family: Mapped["Family"] = relationship(back_populates="memberships")
    user: Mapped["User"] = relationship(back_populates="memberships")


class ActivityLog(Base):
    __tablename__ = "activity_logs"
    __table_args__ = (
        CheckConstraint(
            "(highlight_kind IS NULL AND highlight_summary IS NULL) OR "
            "(highlight_kind IS NOT NULL AND highlight_summary IS NOT NULL)",
            name="ck_activity_logs_highlight_pair",
        ),
        Index(
            "ix_activity_logs_family_created_highlight",
            "family_id",
            "created_at",
            "highlight_kind",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("activity"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    action: Mapped[ActivityAction] = mapped_column(
        SqlEnum(ActivityAction, native_enum=False, length=32),
        nullable=False,
    )
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    summary: Mapped[str] = mapped_column(String(255), nullable=False)
    highlight_kind: Mapped[ActivityHighlightKind | None] = mapped_column(
        SqlEnum(ActivityHighlightKind, native_enum=False),
        nullable=True,
    )
    highlight_summary: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    family: Mapped["Family"] = relationship(back_populates="activity_logs")


class SearchDocument(Base):
    __tablename__ = "search_documents"
    __table_args__ = (
        UniqueConstraint("family_id", "entity_type", "entity_id", name="uq_search_documents_entity"),
        Index("ix_search_documents_family_scope", "family_id", "entity_type", "updated_at"),
        Index("ix_search_documents_vector_status", "vector_status", "last_vector_attempt_at", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("search-doc"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    title_text: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    keyword_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    detail_text: Mapped[str] = mapped_column(Text().with_variant(mysql.MEDIUMTEXT(), "mysql"), default="", nullable=False)
    semantic_text: Mapped[str] = mapped_column(Text().with_variant(mysql.MEDIUMTEXT(), "mysql"), default="", nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    document_builder_version: Mapped[str] = mapped_column(String(32), nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    embedding_dimensions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # A provider-success vector is committed here before its Qdrant handoff.
    # It is intentionally kept out of the model-usage ledger, which must not
    # retain document content or vectors.
    pending_vector: Mapped[list[float] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    pending_vector_content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pending_vector_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    pending_vector_dimensions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    vector_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    vector_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    vector_attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_vector_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    family: Mapped["Family"] = relationship(back_populates="search_documents")


class Ingredient(AuditMixin, Base):
    __tablename__ = "ingredients"
    __table_args__ = (
        Index("ix_ingredients_family_archived_at", "family_id", "archived_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("ingredient"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(120), default="未分类", nullable=False)
    default_unit: Mapped[str] = mapped_column(String(32), default="个", nullable=False)
    unit_conversions: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    quantity_tracking_mode: Mapped[IngredientQuantityTrackingMode] = mapped_column(
        SqlEnum(IngredientQuantityTrackingMode, native_enum=False),
        default=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        nullable=False,
    )
    default_storage: Mapped[str] = mapped_column(String(120), default="冷藏", nullable=False)
    default_expiry_mode: Mapped[IngredientExpiryMode] = mapped_column(
        SqlEnum(IngredientExpiryMode, native_enum=False),
        default=IngredientExpiryMode.NONE,
        nullable=False,
    )
    default_expiry_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    default_low_stock_threshold: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    family: Mapped["Family"] = relationship(back_populates="ingredients")
    inventory_items: Mapped[list["InventoryItem"]] = relationship(back_populates="ingredient", cascade="all, delete-orphan")
    inventory_state: Mapped["IngredientInventoryState | None"] = relationship(
        back_populates="ingredient",
        cascade="all, delete-orphan",
        uselist=False,
    )
    shopping_items: Mapped[list["ShoppingListItem"]] = relationship(back_populates="ingredient")

    __mapper_args__ = {"version_id_col": row_version}


class InventoryItem(AuditMixin, Base):
    __tablename__ = "inventory_items"
    __table_args__ = (
        Index("ix_inventory_items_family_food", "family_id", "food_id"),
        Index("ix_inventory_items_family_target", "family_id", "target_type"),
        CheckConstraint(
            "(target_type = 'ingredient' AND ingredient_id IS NOT NULL AND food_id IS NULL) "
            "OR (target_type = 'food' AND food_id IS NOT NULL AND ingredient_id IS NULL)",
            name="ck_inventory_items_target_xor",
        ),
        CheckConstraint(
            "quantity >= 0 AND consumed_quantity >= 0 AND disposed_quantity >= 0 "
            "AND ROUND(consumed_quantity + disposed_quantity, 2) <= ROUND(quantity, 2)",
            name="ck_inventory_items_quantities_valid",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("inventory"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    target_type: Mapped[str] = mapped_column(
        String(16),
        default=InventoryTargetType.INGREDIENT.value,
        server_default=InventoryTargetType.INGREDIENT.value,
        nullable=False,
    )
    ingredient_id: Mapped[str | None] = mapped_column(
        ForeignKey("ingredients.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    food_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("foods.id", ondelete="CASCADE", name="fk_inventory_items_food_id_foods"),
        nullable=True,
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    consumed_quantity: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=0, nullable=False)
    disposed_quantity: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=0, nullable=False)
    unit: Mapped[str] = mapped_column(String(32), nullable=False)
    entered_quantity: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    entered_unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[InventoryStatus] = mapped_column(SqlEnum(InventoryStatus, native_enum=False), nullable=False)
    purchase_date: Mapped[date] = mapped_column(Date, nullable=False)
    expiry_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    storage_location: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    low_stock_threshold: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=0, nullable=False)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    expiry_alert_snoozed_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    expiry_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expiry_reviewed_by: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    last_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_confirmed_by: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    last_confirmation_source: Mapped[InventoryConfirmationSource | None] = mapped_column(
        SqlEnum(InventoryConfirmationSource, native_enum=False),
        nullable=True,
    )

    family: Mapped["Family"] = relationship(back_populates="inventory_items")
    ingredient: Mapped["Ingredient | None"] = relationship(back_populates="inventory_items")
    food: Mapped["Food | None"] = relationship(back_populates="inventory_items")

    __mapper_args__ = {"version_id_col": row_version}


class IngredientInventoryState(AuditMixin, Base):
    __tablename__ = "ingredient_inventory_states"
    __table_args__ = (
        UniqueConstraint("family_id", "ingredient_id", name="uq_ingredient_inventory_states_family_ingredient"),
        Index("ix_ingredient_inventory_states_family_availability", "family_id", "availability_level"),
        Index(
            "ix_ingredient_inventory_states_family_storage_availability",
            "family_id",
            "storage_location",
            "availability_level",
        ),
        Index("ix_ingredient_inventory_states_family_expiry", "family_id", "expiry_date"),
        Index("ix_ingredient_inventory_states_family_confirmed", "family_id", "last_confirmed_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("inventory-state"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False)
    ingredient_id: Mapped[str] = mapped_column(ForeignKey("ingredients.id", ondelete="CASCADE"), nullable=False)
    availability_level: Mapped[InventoryAvailabilityLevel] = mapped_column(
        SqlEnum(InventoryAvailabilityLevel, native_enum=False),
        nullable=False,
    )
    inventory_status: Mapped[InventoryStatus] = mapped_column(
        SqlEnum(InventoryStatus, native_enum=False),
        default=InventoryStatus.FRESH,
        nullable=False,
    )
    purchase_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expiry_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    storage_location: Mapped[str | None] = mapped_column(String(120), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    expiry_alert_snoozed_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    expiry_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expiry_reviewed_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    last_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_confirmed_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    last_confirmation_source: Mapped[InventoryConfirmationSource | None] = mapped_column(
        SqlEnum(InventoryConfirmationSource, native_enum=False),
        nullable=True,
    )
    row_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)

    family: Mapped["Family"] = relationship(back_populates="ingredient_inventory_states")
    ingredient: Mapped["Ingredient"] = relationship(back_populates="inventory_state")

    __mapper_args__ = {"version_id_col": row_version}


class InventoryOperation(Base):
    __tablename__ = "inventory_operations"
    __table_args__ = (
        UniqueConstraint("family_id", "client_request_id", name="uq_inventory_operations_family_request"),
        Index("ix_inventory_operations_family_applied", "family_id", "applied_at"),
        Index("ix_inventory_operations_family_status_revertible", "family_id", "status", "revertible_until"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("inventory-operation"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False)
    operation_type: Mapped[InventoryOperationType] = mapped_column(
        SqlEnum(InventoryOperationType, native_enum=False),
        nullable=False,
    )
    status: Mapped[InventoryOperationStatus] = mapped_column(
        SqlEnum(InventoryOperationStatus, native_enum=False),
        nullable=False,
    )
    client_request_id: Mapped[str] = mapped_column(String(120), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revertible_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reverted_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    summary_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    family: Mapped["Family"] = relationship(back_populates="inventory_operations")
    lines: Mapped[list["InventoryOperationLine"]] = relationship(
        back_populates="operation",
        cascade="all, delete-orphan",
        order_by="InventoryOperationLine.sequence",
    )


class InventoryOperationLine(Base):
    __tablename__ = "inventory_operation_lines"
    __table_args__ = (
        UniqueConstraint("operation_id", "sequence", name="uq_inventory_operation_lines_sequence"),
        UniqueConstraint("operation_id", "entity_type", "entity_id", name="uq_inventory_operation_lines_entity"),
        Index("ix_inventory_operation_lines_entity", "entity_type", "entity_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("inventory-operation-line"))
    operation_id: Mapped[str] = mapped_column(ForeignKey("inventory_operations.id", ondelete="CASCADE"), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    entity_type: Mapped[InventoryOperationEntityType] = mapped_column(
        SqlEnum(InventoryOperationEntityType, native_enum=False),
        nullable=False,
    )
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    change_type: Mapped[InventoryOperationChangeType] = mapped_column(
        SqlEnum(InventoryOperationChangeType, native_enum=False),
        nullable=False,
    )
    before_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    after_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    before_row_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    after_row_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    change_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    snapshot_schema_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    operation: Mapped["InventoryOperation"] = relationship(back_populates="lines")


class ShoppingListItem(AuditMixin, Base):
    __tablename__ = "shopping_list_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_shopping_list_items_quantity_positive"),
        Index("ix_shopping_list_items_family_done_updated", "family_id", "done", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("shopping"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    ingredient_id: Mapped[str | None] = mapped_column(ForeignKey("ingredients.id", ondelete="SET NULL"), nullable=True, index=True)
    food_id: Mapped[str | None] = mapped_column(ForeignKey("foods.id", ondelete="SET NULL"), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    unit: Mapped[str] = mapped_column(String(32), nullable=False)
    quantity_mode: Mapped[IngredientQuantityTrackingMode] = mapped_column(
        SqlEnum(IngredientQuantityTrackingMode, native_enum=False),
        default=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        nullable=False,
    )
    display_label: Mapped[str | None] = mapped_column(String(80), nullable=True)
    reason: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    done: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    family: Mapped["Family"] = relationship(back_populates="shopping_items")
    ingredient: Mapped["Ingredient | None"] = relationship(back_populates="shopping_items")
    food: Mapped["Food | None"] = relationship(back_populates="shopping_items")

    __mapper_args__ = {"version_id_col": row_version}


# MySQL 8.4 forbids CHECK constraints referencing ON DELETE SET NULL FK columns (Error 3823)
# and blocks CREATE TRIGGER for non-SUPER users when binary logging is enabled (Error 1419).
# A functional index raising DOUBLE overflow on (ingredient_id IS NOT NULL AND food_id IS NOT NULL)
# enforces the XOR invariant on every INSERT/UPDATE on MySQL 8.4 while preserving both
# ON DELETE SET NULL foreign keys without SUPER privileges; SQLite uses BEFORE INSERT/UPDATE triggers
# during metadata.create_all() (and CHECK constraint in Alembic migrations).
event.listen(
    ShoppingListItem.__table__,
    "after_create",
    DDL(
        "ALTER TABLE shopping_list_items ADD INDEX ix_shopping_list_items_xor_target "
        "((CASE WHEN ingredient_id IS NOT NULL AND food_id IS NOT NULL THEN EXP(1000) ELSE NULL END))"
    ).execute_if(dialect="mysql"),
)
event.listen(
    ShoppingListItem.__table__,
    "after_create",
    DDL(
        "CREATE TRIGGER IF NOT EXISTS trg_shopping_list_items_xor_bi "
        "BEFORE INSERT ON shopping_list_items FOR EACH ROW "
        "WHEN NEW.ingredient_id IS NOT NULL AND NEW.food_id IS NOT NULL "
        "BEGIN SELECT RAISE(ABORT, 'ck_shopping_list_items_xor_target'); END;"
    ).execute_if(dialect="sqlite"),
)
event.listen(
    ShoppingListItem.__table__,
    "after_create",
    DDL(
        "CREATE TRIGGER IF NOT EXISTS trg_shopping_list_items_xor_bu "
        "BEFORE UPDATE ON shopping_list_items FOR EACH ROW "
        "WHEN NEW.ingredient_id IS NOT NULL AND NEW.food_id IS NOT NULL "
        "BEGIN SELECT RAISE(ABORT, 'ck_shopping_list_items_xor_target'); END;"
    ).execute_if(dialect="sqlite"),
)


class Recipe(AuditMixin, Base):
    __tablename__ = "recipes"
    __table_args__ = (
        Index("ix_recipes_family_archived_at", "family_id", "archived_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("recipe"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    servings: Mapped[int] = mapped_column(Integer, nullable=False)
    prep_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    difficulty: Mapped[Difficulty] = mapped_column(SqlEnum(Difficulty, native_enum=False), nullable=False)
    tips: Mapped[str] = mapped_column(Text, default="", nullable=False)
    scene_tags: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    family: Mapped["Family"] = relationship(back_populates="recipes")
    ingredient_items: Mapped[list["RecipeIngredient"]] = relationship(
        back_populates="recipe",
        cascade="all, delete-orphan",
        order_by="RecipeIngredient.sort_order",
    )
    steps: Mapped[list["RecipeStep"]] = relationship(
        back_populates="recipe",
        cascade="all, delete-orphan",
        order_by="RecipeStep.sort_order",
    )
    foods: Mapped[list["Food"]] = relationship(back_populates="recipe")
    cook_logs: Mapped[list["RecipeCookLog"]] = relationship(
        back_populates="recipe",
        cascade="all, delete-orphan",
        order_by=lambda: RecipeCookLog.created_at.desc(),
    )

    __mapper_args__ = {"version_id_col": row_version}


class RecipeIngredient(Base):
    __tablename__ = "recipe_ingredients"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("recipe-ingredient"))
    recipe_id: Mapped[str] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), nullable=False, index=True)
    ingredient_id: Mapped[str | None] = mapped_column(ForeignKey("ingredients.id", ondelete="SET NULL"), nullable=True)
    ingredient_name: Mapped[str] = mapped_column(String(120), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    unit: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    recipe: Mapped["Recipe"] = relationship(back_populates="ingredient_items")


class RecipeStep(Base):
    __tablename__ = "recipe_steps"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("step"))
    recipe_id: Mapped[str] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str | None] = mapped_column(String(80), nullable=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    icon: Mapped[str] = mapped_column(String(32), default="pan", nullable=False)
    summary: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    estimated_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tip: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    key_points: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    recipe: Mapped["Recipe"] = relationship(back_populates="steps")


class FoodScene(AuditMixin, Base):
    __tablename__ = "food_scenes"
    __table_args__ = (UniqueConstraint("family_id", "name", name="uq_food_scenes_family_name"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("food-scene"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    image_prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    custom: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    family: Mapped["Family"] = relationship(back_populates="food_scenes")


class FoodPlanItem(AuditMixin, Base):
    __tablename__ = "food_plan_items"
    __table_args__ = (
        Index("ix_food_plan_items_family_date_status", "family_id", "plan_date", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("food-plan"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    # Compatibility creator reference; plans are owned and authorized by family_id.
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    food_id: Mapped[str] = mapped_column(ForeignKey("foods.id", ondelete="CASCADE"), nullable=False, index=True)
    plan_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    meal_type: Mapped[MealType] = mapped_column(SqlEnum(MealType, native_enum=False), nullable=False)
    note: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="planned", nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    meal_log_id: Mapped[str | None] = mapped_column(ForeignKey("meal_logs.id", ondelete="SET NULL"), nullable=True, index=True)
    row_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)

    family: Mapped["Family"] = relationship(back_populates="food_plan_items")
    user: Mapped["User | None"] = relationship(back_populates="food_plan_items")
    food: Mapped["Food"] = relationship(back_populates="plan_items")

    __mapper_args__ = {"version_id_col": row_version}


class RecipeCookLog(AuditMixin, Base):
    __tablename__ = "recipe_cook_logs"
    __table_args__ = (
        UniqueConstraint(
            "family_id",
            "completion_request_id",
            name="uq_recipe_cook_logs_family_completion_request",
        ),
        Index("ix_recipe_cook_logs_family_status_revertible", "family_id", "status", "revertible_until"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("recipe-cook"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    recipe_id: Mapped[str] = mapped_column(ForeignKey("recipes.id", ondelete="CASCADE"), nullable=False, index=True)
    meal_log_id: Mapped[str | None] = mapped_column(ForeignKey("meal_logs.id", ondelete="SET NULL"), nullable=True, index=True)
    cook_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    meal_type: Mapped[MealType] = mapped_column(SqlEnum(MealType, native_enum=False), nullable=False)
    servings: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    result_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    adjustments: Mapped[str] = mapped_column(Text, default="", nullable=False)
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_request_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    completion_request_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    completion_result_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="applied", server_default="applied", nullable=False)
    inventory_operation_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("inventory_operations.id", ondelete="SET NULL", name="fk_recipe_cook_logs_inventory_operation_id"),
        nullable=True,
        index=True,
    )
    food_plan_item_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("food_plan_items.id", ondelete="SET NULL", name="fk_recipe_cook_logs_food_plan_item_id"),
        nullable=True,
    )
    meal_log_target_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_meal_entry_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_food_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    revertible_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reverted_by: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("users.id", ondelete="SET NULL", name="fk_recipe_cook_logs_reverted_by_users"),
        nullable=True,
    )
    revert_result_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    recipe: Mapped["Recipe"] = relationship(back_populates="cook_logs")


class Food(AuditMixin, Base):
    __tablename__ = "foods"
    __table_args__ = (
        UniqueConstraint("recipe_id", name="uq_foods_recipe_id"),
        Index("ix_foods_family_linked_ingredient", "family_id", "linked_ingredient_id"),
        Index("ix_foods_family_archived_at", "family_id", "archived_at"),
        CheckConstraint(
            "default_low_stock_threshold IS NULL OR default_low_stock_threshold >= 0",
            name="ck_foods_default_low_stock_threshold_non_negative",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("food"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    category: Mapped[str] = mapped_column(String(120), default="未分类", nullable=False)
    flavor_tags: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    scene_tags: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    suitable_meal_types: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    source_name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    purchase_source: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    scene: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    routine_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    repurchase: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    default_unit: Mapped[str] = mapped_column(String(32), default="", server_default="", nullable=False)
    default_storage: Mapped[str] = mapped_column(String(120), default="", server_default="", nullable=False)
    linked_ingredient_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("ingredients.id", ondelete="SET NULL", name="fk_foods_linked_ingredient_id_ingredients"),
        nullable=True,
    )
    default_low_stock_threshold: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    unit_conversions: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON,
        default=list,
        server_default=sa.DefaultClause(_EmptyJsonArrayDefault()),
        nullable=False,
    )
    favorite: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    recipe_id: Mapped[str | None] = mapped_column(ForeignKey("recipes.id", ondelete="SET NULL"), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    family: Mapped["Family"] = relationship(back_populates="foods")
    recipe: Mapped["Recipe | None"] = relationship(back_populates="foods")
    linked_ingredient: Mapped["Ingredient | None"] = relationship(foreign_keys=[linked_ingredient_id])
    inventory_items: Mapped[list["InventoryItem"]] = relationship(back_populates="food", cascade="all, delete-orphan")
    meal_entries: Mapped[list["MealLogFood"]] = relationship(back_populates="food", cascade="all, delete-orphan")
    plan_items: Mapped[list["FoodPlanItem"]] = relationship(back_populates="food", cascade="all, delete-orphan")
    shopping_items: Mapped[list["ShoppingListItem"]] = relationship(back_populates="food")

    __mapper_args__ = {"version_id_col": row_version}


class MealLog(AuditMixin, Base):
    __tablename__ = "meal_logs"
    __table_args__ = (
        Index("ix_meal_logs_family_date_type_created", "family_id", "date", "meal_type", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("meal"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    meal_type: Mapped[MealType] = mapped_column(SqlEnum(MealType, native_enum=False), nullable=False)
    participant_user_ids: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    mood: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    family: Mapped["Family"] = relationship(back_populates="meal_logs")
    food_entries: Mapped[list["MealLogFood"]] = relationship(
        back_populates="meal_log",
        cascade="all, delete-orphan",
        order_by="MealLogFood.created_at",
    )

    __mapper_args__ = {"version_id_col": row_version}


class MealLogFood(Base):
    __tablename__ = "meal_log_foods"
    __table_args__ = (
        UniqueConstraint("meal_log_id", "food_id", name="uq_meal_log_foods_log_food"),
        CheckConstraint("servings > 0", name="ck_meal_log_foods_servings_positive"),
        CheckConstraint(
            "rating IS NULL OR (rating >= 0.5 AND rating <= 5.0)",
            name="ck_meal_log_foods_rating_range",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("meal-food"))
    meal_log_id: Mapped[str] = mapped_column(ForeignKey("meal_logs.id", ondelete="CASCADE"), nullable=False, index=True)
    food_id: Mapped[str] = mapped_column(ForeignKey("foods.id", ondelete="CASCADE"), nullable=False, index=True)
    servings: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    note: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    rating: Mapped[Decimal | None] = mapped_column(Numeric(2, 1), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    meal_log: Mapped["MealLog"] = relationship(back_populates="food_entries")
    food: Mapped["Food"] = relationship(back_populates="meal_entries")


class MealLogRecordOperation(Base):
    __tablename__ = "meal_log_record_operations"
    __table_args__ = (
        UniqueConstraint("family_id", "client_request_id", name="uq_meal_log_record_operations_family_request"),
        Index("ix_meal_log_record_operations_family_status_revertible", "family_id", "status", "revertible_until"),
        Index("ix_meal_log_record_operations_family_actor_applied", "family_id", "created_by", "applied_at"),
        Index("ix_meal_log_record_operations_inventory_op", "inventory_operation_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("meal-record-op"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False)
    client_request_id: Mapped[str] = mapped_column(String(120), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[MealLogRecordStatus] = mapped_column(
        SqlEnum(MealLogRecordStatus, native_enum=False),
        nullable=False,
    )
    target_kind: Mapped[MealLogRecordTargetKind] = mapped_column(
        SqlEnum(MealLogRecordTargetKind, native_enum=False),
        nullable=False,
    )
    meal_log_id: Mapped[str] = mapped_column(String(64), nullable=False)
    inventory_operation_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("inventory_operations.id", ondelete="SET NULL", name="fk_meal_log_record_operations_inventory_op"),
        nullable=True,
    )
    created_entry_ids_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    created_food_ids_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    result_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    revert_result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revertible_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reverted_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class MediaAsset(Base):
    __tablename__ = "media_assets"
    __table_args__ = (
        Index("ix_media_assets_family_file_path", "family_id", "file_path"),
        Index("ix_media_assets_orphan_gc", "entity_type", "detached_at", "created_at"),
        Index("ix_media_assets_family_size", "family_id", "size_bytes"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("photo"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    url: Mapped[str] = mapped_column(String(255), nullable=False)
    file_path: Mapped[str] = mapped_column(String(255), nullable=False)
    source: Mapped[MediaSource] = mapped_column(SqlEnum(MediaSource, native_enum=False), nullable=False)
    alt: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    generation_mode: Mapped[ImageGenerationMode | None] = mapped_column(
        SqlEnum(ImageGenerationMode, native_enum=False), nullable=True
    )
    reference_media_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    style_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    variants: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0", nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    detached_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    family: Mapped["Family"] = relationship(back_populates="media_assets")


class AIImageGenerationJob(Base):
    __tablename__ = "ai_image_generation_jobs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("image-job"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    config_revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("family_model_config_revisions.id", ondelete="RESTRICT"), nullable=True
    )
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False, index=True)
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    reference_media_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    target_entity_type: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    target_entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    replace_anchor_media_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    generated_media_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    bind_status: Mapped[str | None] = mapped_column(String(32), default="pending", nullable=True, index=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # These are diagnostic links to the model-usage ledger, deliberately not
    # foreign keys: image-job cleanup must never retain ledger data (or vice
    # versa) past its own lifecycle.
    usage_attempt_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    usage_reservation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    usage_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_execution_status: Mapped[str] = mapped_column(String(32), default="not_started", nullable=False)
    provider_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    family: Mapped["Family"] = relationship(back_populates="ai_image_generation_jobs")


class SearchIndexJob(Base):
    __tablename__ = "search_index_jobs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("search-index-job"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    search_profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("family_search_profiles.id", ondelete="RESTRICT"), nullable=True
    )
    config_revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("family_model_config_revisions.id", ondelete="RESTRICT"), nullable=True
    )
    price_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("model_usage_price_versions.id", ondelete="RESTRICT"), nullable=True
    )
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_name: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    vector_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False, index=True)
    document_generation: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Safe provider diagnostics for a failed profile rebuild.  These are kept
    # separate from the human-readable ``error`` so the API can expose useful
    # status/certainty facts without parsing or echoing an untrusted response.
    provider_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provider_error_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    provider_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    request_sent: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    execution_certainty: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Diagnostic links deliberately remain scalar strings rather than ledger
    # foreign keys so retained usage data and search-job cleanup are decoupled.
    usage_attempt_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    usage_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    budget_blocked_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    budget_blocked_policy_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    family: Mapped["Family"] = relationship(back_populates="search_index_jobs")


class AIConversation(Base):
    __tablename__ = "ai_conversations"
    __table_args__ = (
        Index("ix_ai_conversations_family_owner_recent", "family_id", "owner_user_id", "last_message_at", "created_at"),
        Index("ix_ai_conversations_family_visibility_recent", "family_id", "visibility", "last_message_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("conversation"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    visibility: Mapped[AIConversationVisibility] = mapped_column(
        SqlEnum(AIConversationVisibility, native_enum=False),
        default=AIConversationVisibility.PRIVATE,
        nullable=False,
    )
    mode: Mapped[AiMode] = mapped_column(SqlEnum(AiMode, native_enum=False), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    response: Mapped[str] = mapped_column(Text, nullable=False)
    context: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    compacted_summary_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    title: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    summary: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False, index=True)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_run_status: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    # Monotonic allocator for the canonical user-visible conversation timeline.
    # AITimelineService increments this while holding the conversation row lock.
    timeline_version: Mapped[int] = mapped_column(
        sa.BigInteger(), default=0, server_default=sa.text("0"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    family: Mapped["Family"] = relationship(back_populates="ai_conversations")
    messages: Mapped[list["AIMessage"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by=lambda: (AIMessage.timeline_position, AIMessage.id),
    )
    timeline_events: Mapped[list["AIConversationEvent"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by=lambda: AIConversationEvent.sequence,
    )


class AIRecommendation(Base):
    __tablename__ = "ai_recommendations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("recommendation"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    family: Mapped["Family"] = relationship(back_populates="ai_recommendations")


class AIAgentRun(Base):
    __tablename__ = "ai_agent_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("agent_run"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    config_revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("family_model_config_revisions.id", ondelete="RESTRICT"), nullable=True
    )
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("ai_conversations.id", ondelete="SET NULL"), nullable=True, index=True)
    message_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    agent_key: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    feature_key: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    intent: Mapped[str] = mapped_column(String(80), default="", nullable=False, index=True)
    input_summary: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    context_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    output_summary: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    model: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    input: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    output: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    execution_state: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        default=dict,
        server_default=_EmptyJsonObjectDefault(),
        nullable=False,
    )
    next_tape_seq: Mapped[int] = mapped_column(sa.BigInteger(), default=0, server_default="0", nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    auto_execution_attempted: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=sa.false(), nullable=False
    )
    # This reverse marker forms a FK cycle with AIOperation.run_id; emit it via ALTER
    # so MySQL metadata create/drop can order the tables and constraints safely.
    auto_operation_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "ai_operations.id",
            name="fk_ai_agent_runs_auto_operation_id_ai_operations",
            ondelete="SET NULL",
            use_alter=True,
        ),
        nullable=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    family: Mapped["Family"] = relationship(back_populates="ai_agent_runs")


class AIRunExecutionLease(Base):
    __tablename__ = "ai_run_execution_leases"
    __table_args__ = (Index("ix_ai_run_execution_leases_expiry", "lease_until"),)

    run_id: Mapped[str] = mapped_column(ForeignKey("ai_agent_runs.id", ondelete="CASCADE"), primary_key=True)
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    worker_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fencing_token: Mapped[int] = mapped_column(sa.BigInteger(), default=0, server_default="0", nullable=False)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    provider_started: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false(), nullable=False)


class AIRunTapeEntry(Base):
    __tablename__ = "ai_run_tape_entries"
    __table_args__ = (
        UniqueConstraint("run_id", "seq", name="uq_ai_run_tape_entries_run_seq"),
        UniqueConstraint("run_id", "tool_call_id", name="uq_ai_run_tape_entries_run_tool_call_id"),
        Index("ix_ai_run_tape_entries_family_run_step", "family_id", "run_id", "step_index"),
        Index("ix_ai_run_tape_entries_conversation_created", "conversation_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("tape"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False)
    run_id: Mapped[str] = mapped_column(ForeignKey("ai_agent_runs.id", ondelete="CASCADE"), nullable=False)
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=True
    )
    seq: Mapped[int] = mapped_column(sa.BigInteger(), nullable=False)
    step_index: Mapped[int] = mapped_column(Integer, nullable=False)
    entry_type: Mapped[str] = mapped_column(String(40), nullable=False)
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    tool_call_id: Mapped[str | None] = mapped_column(
        String(128).with_variant(mysql.VARCHAR(128, collation="utf8mb4_bin"), "mysql"),
        nullable=True,
    )
    tool_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    content_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    summary_text: Mapped[str | None] = mapped_column(String(500), nullable=True)
    token_estimate: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    is_offloadable: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql"),
        default=utcnow,
        nullable=False,
    )


class AIRunSteerMessage(Base):
    __tablename__ = "ai_run_steer_messages"
    __table_args__ = (
        UniqueConstraint("family_id", "client_message_id", name="uq_ai_run_steer_messages_family_client_msg"),
        Index("ix_ai_run_steer_messages_run_status_created", "run_id", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("steer"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False)
    run_id: Mapped[str] = mapped_column(ForeignKey("ai_agent_runs.id", ondelete="CASCADE"), nullable=False)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    client_message_id: Mapped[str] = mapped_column(String(120), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="queued", server_default="queued", nullable=False)
    consumed_at_step: Mapped[int | None] = mapped_column(Integer, nullable=True)
    consumed_tape_seq: Mapped[int | None] = mapped_column(sa.BigInteger(), nullable=True)
    timeline_message_id: Mapped[str | None] = mapped_column(
        ForeignKey("ai_messages.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql"),
        default=utcnow,
        nullable=False,
    )


class AIRunCancelRequest(Base):
    __tablename__ = "ai_run_cancel_requests"
    __table_args__ = (
        UniqueConstraint("family_id", "run_id", name="uq_ai_run_cancel_requests_family_run"),
        Index("ix_ai_run_cancel_requests_family_status", "family_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("run_cancel"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    requested_by: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="requested", nullable=False)
    outcome_code: Mapped[str] = mapped_column(String(64), default="cancel_requested", nullable=False)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AIMessage(Base):
    __tablename__ = "ai_messages"
    __table_args__ = (
        UniqueConstraint("family_id", "client_message_id", name="uq_ai_messages_family_client_message"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("ai_message"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    content_type: Mapped[str] = mapped_column(String(32), default="text", nullable=False)
    parts: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(32), default="completed", nullable=False, index=True)
    message_metadata: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict, nullable=False)
    client_message_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    # Sequence assigned to this message.created event.  Zero is reserved for
    # legacy rows; newly prepared messages always receive a positive position
    # through AITimelineService.
    timeline_position: Mapped[int] = mapped_column(
        sa.BigInteger(), default=0, server_default=sa.text("0"), nullable=False, index=True
    )
    # Sequence of the last canonical event materialized into this message.
    snapshot_sequence: Mapped[int] = mapped_column(
        sa.BigInteger(), default=0, server_default=sa.text("0"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    family: Mapped["Family"] = relationship(back_populates="ai_messages")
    conversation: Mapped["AIConversation"] = relationship(back_populates="messages")


class AIRunEvent(Base):
    __tablename__ = "ai_run_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("ai_run_event"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("ai_agent_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=True, index=True)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    internal_code: Mapped[str] = mapped_column(String(120), nullable=False)
    user_message: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    # Observability-only correlation to the canonical visible timeline.
    timeline_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    timeline_sequence: Mapped[int | None] = mapped_column(sa.BigInteger(), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    family: Mapped["Family"] = relationship(back_populates="ai_run_events")


class AIConversationEvent(Base):
    """Append-only event log for the user-visible AI conversation timeline.

    ``sequence`` is allocated by :class:`AITimelineService` while the parent
    conversation is locked.  The event table is intentionally independent of
    ``AIRunEvent``: run events are diagnostic records and can never determine
    where a message part is rendered.
    """

    __tablename__ = "ai_conversation_events"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id",
            "sequence",
            name="uq_ai_conversation_events_conversation_sequence",
        ),
        Index(
            "ix_ai_conversation_events_conversation_sequence",
            "conversation_id",
            "sequence",
        ),
        Index("ix_ai_conversation_events_run_sequence", "run_id", "sequence"),
        Index("ix_ai_conversation_events_message_sequence", "message_id", "sequence"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    family_id: Mapped[str] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("ai_agent_runs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    message_id: Mapped[str | None] = mapped_column(
        ForeignKey("ai_messages.id", ondelete="CASCADE"), nullable=True, index=True
    )
    sequence: Mapped[int] = mapped_column(sa.BigInteger(), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    part_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    is_terminal: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=sa.false(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    family: Mapped["Family"] = relationship(back_populates="ai_conversation_events")
    conversation: Mapped["AIConversation"] = relationship(back_populates="timeline_events")


class AIRunTraceSpan(Base):
    __tablename__ = "ai_run_trace_spans"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("ai_span"))
    family_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    conversation_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    span_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    parent_span_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    span_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    round_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempt_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    input_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    output_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    exception_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class AIRunLLMExchange(Base):
    __tablename__ = "ai_run_llm_exchanges"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("ai_llm_exchange"))
    family_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    config_revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("family_model_config_revisions.id", ondelete="RESTRICT"), nullable=True
    )
    provider_profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("family_model_provider_profiles.id", ondelete="RESTRICT"), nullable=True
    )
    provider_profile_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("family_model_provider_profile_versions.id", ondelete="RESTRICT"), nullable=True
    )
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    conversation_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    span_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    provider_round: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_index: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    request_messages: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    request_tools: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    request_options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    request_original_digest: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    request_original_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    request_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    request_truncated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    response_message: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    response_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    stream_chunks: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    response_original_digest: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    response_original_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    response_digest: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    response_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    response_truncated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cached_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    token_usage: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

class AIRunChangeset(Base):
    __tablename__ = "ai_run_changesets"
    __table_args__ = (
        sa.Index("ix_ai_run_changesets_family_run_status", "family_id", "run_id", "status"),
        sa.Index("ix_ai_run_changesets_family_conv_created", "family_id", "conversation_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("changeset"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[str] = mapped_column(ForeignKey("ai_agent_runs.id", ondelete="CASCADE"), nullable=False)
    message_id: Mapped[str | None] = mapped_column(
        ForeignKey("ai_messages.id", ondelete="SET NULL"), nullable=True
    )
    approval_request_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "ai_approval_requests.id",
            name="fk_ai_run_changesets_approval_request_id",
            ondelete="SET NULL",
            use_alter=True,
        ),
        nullable=True,
    )
    bundle_kind: Mapped[str] = mapped_column(
        String(40), default="plan_and_shopping", server_default="plan_and_shopping", nullable=False
    )
    title: Mapped[str] = mapped_column(String(160), default="", server_default="", nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), default="staging", server_default="staging", nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    family: Mapped["Family"] = relationship(back_populates="ai_run_changesets")


class AITaskDraft(Base):
    __tablename__ = "ai_task_drafts"
    __table_args__ = (
        sa.Index("ix_ai_task_drafts_run_tool_call", "source_run_id", "source_tool_call_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("ai_draft"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    source_run_id: Mapped[str | None] = mapped_column(ForeignKey("ai_agent_runs.id", ondelete="SET NULL"), nullable=True, index=True)
    message_id: Mapped[str | None] = mapped_column(ForeignKey("ai_messages.id", ondelete="SET NULL"), nullable=True, index=True)
    changeset_id: Mapped[str | None] = mapped_column(
        ForeignKey("ai_run_changesets.id", name="fk_ai_task_drafts_changeset_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    changeset_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_tool_call_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    temp_ref_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    depends_on_refs: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    dry_run_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    dry_run_diagnostics: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    selected_for_commit: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=sa.true(), nullable=False
    )
    draft_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    preview_summary: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending_confirmation", nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    schema_version: Mapped[str] = mapped_column(String(32), default="recipe.v1", nullable=False)
    validation_errors: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    ai_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    intent_clarity: Mapped[str | None] = mapped_column(String(32), nullable=True)
    intent_evidence_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    execution_route: Mapped[str] = mapped_column(
        String(32), default="manual_confirmation", server_default="manual_confirmation", nullable=False, index=True
    )
    policy_key: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    policy_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    policy_reason_codes: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    policy_evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False, unique=True, index=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    family: Mapped["Family"] = relationship(back_populates="ai_task_drafts")


class AIApprovalRequest(Base):
    __tablename__ = "ai_approval_requests"
    __table_args__ = (
        sa.CheckConstraint(
            "(draft_id IS NOT NULL AND changeset_id IS NULL) "
            "OR (draft_id IS NULL AND changeset_id IS NOT NULL)",
            name="ck_ai_approval_requests_single_target",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("ai_approval"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    message_id: Mapped[str | None] = mapped_column(ForeignKey("ai_messages.id", ondelete="SET NULL"), nullable=True, index=True)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("ai_agent_runs.id", ondelete="SET NULL"), nullable=True, index=True)
    draft_id: Mapped[str | None] = mapped_column(ForeignKey("ai_task_drafts.id", ondelete="CASCADE"), nullable=True, index=True)
    draft_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    draft_schema_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    changeset_id: Mapped[str | None] = mapped_column(
        ForeignKey("ai_run_changesets.id", name="fk_ai_approval_requests_changeset_id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    changeset_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    approval_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False, index=True)
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    field_schema: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    initial_values: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    submitted_values: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    decision: Mapped[str | None] = mapped_column(String(32), nullable=True)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)

    family: Mapped["Family"] = relationship(back_populates="ai_approval_requests")


class AIUserApproval(Base):
    __tablename__ = "ai_user_approvals"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("ai_user_approval"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    approval_request_id: Mapped[str] = mapped_column(ForeignKey("ai_approval_requests.id", ondelete="CASCADE"), nullable=False, index=True)
    draft_id: Mapped[str] = mapped_column(ForeignKey("ai_task_drafts.id", ondelete="CASCADE"), nullable=False, index=True)
    approved_by: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    approval_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    operation_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)

    family: Mapped["Family"] = relationship(back_populates="ai_user_approvals")


class AIOperation(Base):
    __tablename__ = "ai_operations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("ai_operation"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    approval_request_id: Mapped[str | None] = mapped_column(
        ForeignKey("ai_approval_requests.id", ondelete="SET NULL"), nullable=True, index=True
    )
    draft_id: Mapped[str] = mapped_column(ForeignKey("ai_task_drafts.id", ondelete="CASCADE"), nullable=False, index=True)
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "ai_agent_runs.id",
            name="fk_ai_operations_run_id_ai_agent_runs",
            ondelete="SET NULL",
        ),
        nullable=True,
        index=True,
    )
    actor_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    operation_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False, index=True)
    execution_mode: Mapped[str] = mapped_column(
        String(32), default="manual_approval", server_default="manual_approval", nullable=False, index=True
    )
    authorization_source: Mapped[str] = mapped_column(
        String(48), default="approval_request", server_default="approval_request", nullable=False
    )
    authorization_snapshot_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    policy_key: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    policy_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    policy_reason_codes: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    committed_payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    business_entity_type: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    business_entity_ids: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False, unique=True, index=True)
    error_code: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revert_adapter_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    revert_context_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    revertible_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revert_request_id: Mapped[str | None] = mapped_column(String(120), nullable=True, unique=True, index=True)
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reverted_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    revert_result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    revert_blocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revert_blocked_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    family: Mapped["Family"] = relationship(back_populates="ai_operations")


class FamilyMemory(Base):
    """Audience-isolated soft-fact household memory (Wave 3, Spec §3.5 & §8).

    Hard constraints (allergies, long-term dietary avoidances) belong exclusively to
    Family / Membership structured profiles; this table stores only soft facts
    (appliances, cooking routines, subtle preferences, temporary expiring notes).
    """

    __tablename__ = "family_memories"
    __table_args__ = (
        CheckConstraint(
            "(scope = 'family' AND subject_user_id IS NULL) "
            "OR (scope = 'member' AND subject_user_id IS NOT NULL)",
            name="ck_family_memories_scope_subject",
        ),
        CheckConstraint("scope IN ('family', 'member')", name="ck_family_memories_scope_valid"),
        CheckConstraint(
            "category IN ('preference', 'appliance', 'routine', 'temporary_constraint', 'recipe_note')",
            name="ck_family_memories_category_valid",
        ),
        CheckConstraint(
            "status IN ('active', 'superseded', 'expired', 'deleted')",
            name="ck_family_memories_status_valid",
        ),
        Index("ix_family_memories_family_scope_status_expires", "family_id", "scope", "status", "expires_at"),
        Index("ix_family_memories_family_subject_status", "family_id", "subject_user_id", "status"),
        Index("ix_family_memories_family_key_status", "family_id", "normalized_key", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: create_id("family_memory"))
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    scope: Mapped[str] = mapped_column(String(24), nullable=False)
    subject_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    normalized_key: Mapped[str] = mapped_column(String(120), nullable=False)
    content: Mapped[str] = mapped_column(String(500), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0, server_default="1.0")
    source_type: Mapped[str] = mapped_column(String(24), nullable=False, default="manual_ui", server_default="manual_ui")
    source_conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("ai_conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_visibility: Mapped[str | None] = mapped_column(String(24), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active", server_default="active")
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql"), nullable=True
    )
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql"), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql"),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
