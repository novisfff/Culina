from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol

from sqlalchemy.orm import Session

from app.ai.images.jobs import attach_image_generation_job_to_entity
from app.core.enums import ActivityAction
from app.core.utils import create_id
from app.models.domain import Ingredient
from app.schemas.ingredients import (
    CreateIngredientRequest,
    IngredientPayloadRequest,
    IngredientTrackingModeTransitionRequest,
)
from app.services.activity import log_activity
from app.services.ingredient_inventory_state import (
    TRACKING_TRANSITION_REQUIRED_MESSAGE,
    transition_ingredient_tracking_mode,
)
from app.services.ingredient_units import (
    assert_ingredient_units_change_safe,
    validate_unit_conversions,
)
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    lock_inventory_targets,
)
from app.services.inventory_versions import require_expected_version
from app.services.media import bind_media_assets, replace_media_assets
from app.services.search.jobs import enqueue_search_index_job

IngredientWriteSource = Literal["rest", "ai"]


class UpdatedAtValidator(Protocol):
    def __call__(self, *, actual: datetime | None, expected: str, label: str) -> None: ...


class IngredientNotFoundError(LookupError):
    """Raised when an Ingredient does not exist or belongs to another family."""


class IngredientMediaJobNotFoundError(ValueError):
    """Raised when pending_image_job_id does not exist or cannot attach to the ingredient."""


class IngredientTrackingModeMismatchError(ValueError):
    """Raised when an Ingredient update attempts to change quantity_tracking_mode directly."""


def create_ingredient(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: CreateIngredientRequest,
    source: IngredientWriteSource = "rest",
) -> Ingredient:
    """Create an Ingredient with unit validation, media/image binding, activity, and search job.

    Never commits; caller owns the surrounding transaction boundary.
    """
    unit_conversions = validate_unit_conversions(
        payload.default_unit,
        [item.model_dump() for item in payload.unit_conversions],
    )
    ingredient = Ingredient(
        id=create_id("ingredient"),
        family_id=family_id,
        name=payload.name,
        category=payload.category,
        default_unit=payload.default_unit,
        unit_conversions=unit_conversions,
        quantity_tracking_mode=payload.quantity_tracking_mode,
        default_storage=payload.default_storage,
        default_expiry_mode=payload.default_expiry_mode,
        default_expiry_days=payload.default_expiry_days,
        default_low_stock_threshold=payload.default_low_stock_threshold,
        notes=payload.notes,
        created_by=user_id,
        updated_by=user_id,
    )
    db.add(ingredient)
    db.flush()
    bind_media_assets(
        db,
        family_id=family_id,
        media_ids=payload.media_ids,
        entity_type="ingredient",
        entity_id=ingredient.id,
    )
    if payload.pending_image_job_id:
        try:
            attach_image_generation_job_to_entity(
                db,
                family_id=family_id,
                job_id=payload.pending_image_job_id,
                entity_type="ingredient",
                entity_id=ingredient.id,
            )
        except ValueError as exc:
            raise IngredientMediaJobNotFoundError(str(exc)) from exc

    summary = f"AI 创建食材 {ingredient.name}" if source == "ai" else f"新增食材 {ingredient.name}"
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.CREATE,
        entity_type="Ingredient",
        entity_id=ingredient.id,
        summary=summary,
    )
    enqueue_search_index_job(
        db,
        family_id=family_id,
        user_id=user_id,
        entity_type="ingredient",
        entity_id=ingredient.id,
        target_name=ingredient.name,
    )
    return ingredient


def update_ingredient(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    ingredient_id: str,
    payload: IngredientPayloadRequest,
    source: IngredientWriteSource = "rest",
    expected_row_version: int | None = None,
    base_updated_at: str | None = None,
    assert_updated_at_matches: UpdatedAtValidator | None = None,
) -> Ingredient:
    """Lock Ingredient via lock_inventory_targets, check OCC/units/mode, update, and reindex.

    Never commits; caller owns the surrounding transaction boundary.
    """
    try:
        ingredient = lock_inventory_targets(
            db,
            family_id=family_id,
            ingredient_ids=[ingredient_id],
        ).ingredients[ingredient_id]
    except (InventoryTargetNotFoundError, KeyError) as exc:
        raise IngredientNotFoundError("食材不存在或已被删除") from exc

    if expected_row_version is not None:
        require_expected_version(
            ingredient,
            expected_row_version,
            entity_type="ingredient",
            entity_id=ingredient.id,
        )
    elif assert_updated_at_matches is not None:
        assert_updated_at_matches(
            actual=ingredient.updated_at,
            expected=str(base_updated_at),
            label=f"食材 {ingredient.name}",
        )

    if payload.quantity_tracking_mode != ingredient.quantity_tracking_mode:
        raise IngredientTrackingModeMismatchError(TRACKING_TRANSITION_REQUIRED_MESSAGE)

    unit_conversions = validate_unit_conversions(
        payload.default_unit,
        [item.model_dump() for item in payload.unit_conversions],
    )
    assert_ingredient_units_change_safe(
        db,
        family_id=family_id,
        ingredient=ingredient,
        new_default_unit=payload.default_unit,
        new_unit_conversions=unit_conversions,
    )

    ingredient.name = payload.name
    ingredient.category = payload.category
    ingredient.default_unit = payload.default_unit
    ingredient.unit_conversions = unit_conversions
    ingredient.default_storage = payload.default_storage
    ingredient.default_expiry_mode = payload.default_expiry_mode
    ingredient.default_expiry_days = payload.default_expiry_days
    ingredient.default_low_stock_threshold = payload.default_low_stock_threshold
    ingredient.notes = payload.notes
    ingredient.updated_by = user_id

    replace_media_assets(
        db,
        family_id=family_id,
        media_ids=payload.media_ids,
        entity_type="ingredient",
        entity_id=ingredient.id,
    )
    if payload.pending_image_job_id:
        try:
            attach_image_generation_job_to_entity(
                db,
                family_id=family_id,
                job_id=payload.pending_image_job_id,
                entity_type="ingredient",
                entity_id=ingredient.id,
            )
        except ValueError as exc:
            raise IngredientMediaJobNotFoundError(str(exc)) from exc

    summary = f"AI 更新食材 {ingredient.name}" if source == "ai" else f"更新食材 {ingredient.name}"
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="Ingredient",
        entity_id=ingredient.id,
        summary=summary,
    )
    db.flush()
    enqueue_search_index_job(
        db,
        family_id=family_id,
        user_id=user_id,
        entity_type="ingredient",
        entity_id=ingredient.id,
        target_name=ingredient.name,
    )
    return ingredient


def transition_ingredient_tracking_mode_and_reindex(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    ingredient_id: str,
    request: IngredientTrackingModeTransitionRequest,
) -> Ingredient:
    """Switch Ingredient tracking mode (including pending ShoppingListItem sync) and enqueue reindex."""
    ingredient = transition_ingredient_tracking_mode(
        db,
        family_id=family_id,
        user_id=user_id,
        ingredient_id=ingredient_id,
        request=request,
    )
    enqueue_search_index_job(
        db,
        family_id=family_id,
        user_id=user_id,
        entity_type="ingredient",
        entity_id=ingredient.id,
        target_name=ingredient.name,
    )
    return ingredient
