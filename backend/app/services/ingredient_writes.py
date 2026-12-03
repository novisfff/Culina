from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import ActivityAction
from app.core.utils import create_id, utcnow
from app.models.domain import AIImageGenerationJob, Ingredient, MediaAsset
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
from app.services.inventory_versions import InventoryConflictError, bump_ingredient_collection, require_expected_version
from app.services.media import bind_media_assets, replace_media_assets
from app.services.search.jobs import enqueue_search_index_job


class IngredientNotFoundError(LookupError):
    """Raised when an Ingredient does not exist or belongs to another family."""


class IngredientMediaJobNotFoundError(ValueError):
    """Raised when pending_image_job_id does not exist or cannot attach to the ingredient."""


class IngredientTrackingModeMismatchError(ValueError):
    """Raised when an Ingredient update attempts to change quantity_tracking_mode directly."""


def _attach_ingredient_image_job(
    db: Session,
    *,
    family_id: str,
    job_id: str,
    ingredient_id: str,
    locked_ingredient: Ingredient | None = None,
) -> None:
    # Local import breaks the services -> ai.images -> ai -> ai_operations -> services cycle.
    from app.ai.images.jobs import attach_image_generation_job_to_entity

    try:
        attach_image_generation_job_to_entity(
            db,
            family_id=family_id,
            job_id=job_id,
            entity_type="ingredient",
            entity_id=ingredient_id,
            locked_target=locked_ingredient,
        )
    except ValueError as exc:
        raise IngredientMediaJobNotFoundError(str(exc)) from exc


def _resolve_activity_summary(
    activity_summary: str | Callable[[Ingredient], str] | None,
    ingredient: Ingredient,
    default: str,
) -> str:
    if activity_summary is None:
        return default
    return activity_summary(ingredient) if callable(activity_summary) else activity_summary


def _next_updated_at(previous: datetime | None) -> datetime:
    now = utcnow()
    if previous is None:
        return now
    current = previous if previous.tzinfo is not None else previous.replace(tzinfo=timezone.utc)
    if now <= current:
        return current + timedelta(microseconds=1)
    return now


def _bound_ingredient_media_ids(db: Session, *, family_id: str, ingredient_id: str) -> set[str]:
    return set(
        db.scalars(
            select(MediaAsset.id).where(
                MediaAsset.family_id == family_id,
                MediaAsset.entity_type == "ingredient",
                MediaAsset.entity_id == ingredient_id,
            )
        )
    )


def create_ingredient(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: CreateIngredientRequest,
    activity_summary: str | Callable[[Ingredient], str] | None = None,
) -> Ingredient:
    """Create an Ingredient with unit validation, media/image binding, activity, and search job.

    Never commits; caller owns the surrounding transaction boundary.
    """
    if payload.pending_image_job_id:
        # Acquire AIImageGenerationJob lock before Ingredient/MediaAsset locks
        # to preserve the global AIImageGenerationJob -> Ingredient -> MediaAsset order.
        db.scalar(
            select(AIImageGenerationJob.id)
            .where(
                AIImageGenerationJob.family_id == family_id,
                AIImageGenerationJob.id == payload.pending_image_job_id,
            )
            .with_for_update()
        )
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
        db.flush()
        _attach_ingredient_image_job(
            db,
            family_id=family_id,
            job_id=payload.pending_image_job_id,
            ingredient_id=ingredient.id,
            locked_ingredient=ingredient,
        )

    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.CREATE,
        entity_type="Ingredient",
        entity_id=ingredient.id,
        summary=_resolve_activity_summary(activity_summary, ingredient, f"新增食材 {ingredient.name}"),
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
    expected_row_version: int | None = None,
    before_update_check: Callable[[Ingredient], None] | None = None,
    activity_summary: str | Callable[[Ingredient], str] | None = None,
) -> Ingredient:
    """Lock Ingredient via lock_inventory_targets, check OCC/units/mode, update, and reindex.

    Never commits; caller owns the surrounding transaction boundary.
    """
    if payload.pending_image_job_id:
        # Acquire AIImageGenerationJob lock before Ingredient FOR UPDATE to preserve
        # the global AIImageGenerationJob -> Ingredient -> MediaAsset lock order.
        db.scalar(
            select(AIImageGenerationJob.id)
            .where(
                AIImageGenerationJob.family_id == family_id,
                AIImageGenerationJob.id == payload.pending_image_job_id,
            )
            .with_for_update()
        )
    try:
        ingredient = lock_inventory_targets(
            db,
            family_id=family_id,
            ingredient_ids=[ingredient_id],
        ).ingredients[ingredient_id]
    except (InventoryTargetNotFoundError, KeyError) as exc:
        raise IngredientNotFoundError("食材不存在或已被删除") from exc

    if ingredient.archived_at is not None:
        raise InventoryConflictError(
            f"食材“{ingredient.name}”已归档，请先恢复后再编辑",
            code="ingredient_archived",
        )
    if expected_row_version is not None:
        require_expected_version(
            ingredient,
            expected_row_version,
            entity_type="ingredient",
            entity_id=ingredient.id,
        )
    if before_update_check is not None:
        before_update_check(ingredient)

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

    before_media_ids = _bound_ingredient_media_ids(
        db,
        family_id=family_id,
        ingredient_id=ingredient.id,
    )
    initial_row_version = ingredient.row_version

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

    replaced_assets = replace_media_assets(
        db,
        family_id=family_id,
        media_ids=payload.media_ids,
        entity_type="ingredient",
        entity_id=ingredient.id,
    )
    after_media_ids = {asset.id for asset in replaced_assets}
    media_changed = before_media_ids != after_media_ids

    if payload.pending_image_job_id:
        # Flush detached media assets (and any scalar edits) before late-bind inspection
        # under autoflush=False so replacing an uploaded image with an AI image job does
        # not skip late-binding.
        if db.is_modified(ingredient, include_collections=False):
            ingredient.updated_at = _next_updated_at(ingredient.updated_at)
        db.flush()
        _attach_ingredient_image_job(
            db,
            family_id=family_id,
            job_id=payload.pending_image_job_id,
            ingredient_id=ingredient.id,
            locked_ingredient=ingredient,
        )
        media_changed = True

    if (
        media_changed
        and ingredient.row_version == initial_row_version
        and not db.is_modified(ingredient, include_collections=False)
    ):
        ingredient.updated_at = _next_updated_at(ingredient.updated_at)
        bump_ingredient_collection(ingredient, user_id=user_id)
    elif db.is_modified(ingredient, include_collections=False):
        ingredient.updated_at = _next_updated_at(ingredient.updated_at)

    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="Ingredient",
        entity_id=ingredient.id,
        summary=_resolve_activity_summary(activity_summary, ingredient, f"更新食材 {ingredient.name}"),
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
