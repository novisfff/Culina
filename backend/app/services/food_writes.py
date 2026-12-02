from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import ActivityAction, FoodType
from app.core.utils import create_id
from app.models.domain import Food
from app.schemas.foods import CreateFoodRequest, UpdateFoodRequest
from app.services.activity import log_activity
from app.services.food_plan_writes import enqueue_meal_plan_reindex_for_food
from app.services.food_stock_quantity import (
    normalize_food_stock_quantity,
    validate_food_stock_quantity_precision,
)
from app.services.ingredient_units import (
    UnitConversionError,
    validate_unit_conversions,
)
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    lock_inventory_targets,
)
from app.services.inventory_versions import require_expected_version
from app.services.media import bind_media_assets, replace_media_assets
from app.services.search.jobs import enqueue_search_index_job


SYNCED_SELF_MADE_MESSAGE = "家常菜由菜谱自动同步"
READY_LIKE_TYPES = {
    FoodType.READY_MADE.value,
    FoodType.INSTANT.value,
    FoodType.PACKAGED.value,
}


class FoodWriteValidationError(ValueError):
    """Domain validation error for Food create/update/favorite writes."""


class FoodNotFoundError(LookupError):
    """Raised when the target Food does not exist in the caller's family."""


class FoodMediaJobNotFoundError(ValueError):
    """Raised when pending_image_job_id cannot be attached to the Food."""


def _food_type_value(value: FoodType | str) -> str:
    return value.value if hasattr(value, "value") else str(value)


def merge_food_tags(*groups: list[str] | tuple[str, ...] | None) -> list[str]:
    tags: list[str] = []
    for group in groups:
        for value in group or []:
            tag = str(value).strip()
            if tag and tag not in tags:
                tags.append(tag)
    return tags


def is_synced_self_made_food(food: Food) -> bool:
    return _food_type_value(food.type) == FoodType.SELF_MADE.value or food.recipe_id is not None


def validate_non_synced_food_payload(food_type: FoodType | str, recipe_id: str | None) -> None:
    if _food_type_value(food_type) == FoodType.SELF_MADE.value:
        raise FoodWriteValidationError(SYNCED_SELF_MADE_MESSAGE)
    if recipe_id is not None:
        raise FoodWriteValidationError("普通食物不能关联菜谱")


def validate_synced_food_update_payload(
    food: Food,
    food_type: FoodType | str,
    recipe_id: str | None,
) -> None:
    if _food_type_value(food_type) != FoodType.SELF_MADE.value or recipe_id != food.recipe_id:
        raise FoodWriteValidationError(SYNCED_SELF_MADE_MESSAGE)


def resolve_food_stock_quantity(value: float | Decimal | None) -> Decimal | None:
    if value is None:
        return None
    quantity = Decimal(str(value))
    try:
        validate_food_stock_quantity_precision(quantity, field_label="剩余数量")
    except ValueError as exc:
        raise FoodWriteValidationError(str(exc)) from exc
    return normalize_food_stock_quantity(quantity)


def _normalize_optional_id(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _resolve_food_threshold(value: float | Decimal | None) -> Decimal | None:
    if value is None:
        return None
    parsed = Decimal(str(value))
    if parsed <= 0:
        raise FoodWriteValidationError("默认低库存提醒值必须大于 0")
    return parsed.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _apply_food_payload(
    food: Food,
    payload: CreateFoodRequest | UpdateFoodRequest,
    *,
    is_create: bool,
    preserve_ready_storage_when_blank: bool = False,
) -> None:
    fields_set = payload.model_fields_set
    next_type = _food_type_value(payload.type)
    flavor_tags = merge_food_tags(payload.flavor_tags)
    food.name = payload.name
    food.type = next_type
    food.category = payload.category
    food.flavor_tags = flavor_tags
    food.scene_tags = merge_food_tags(
        payload.scene_tags,
        payload.scene.split("、") if payload.scene else [],
        flavor_tags,
    )
    food.suitable_meal_types = [_food_type_value(item) for item in payload.suitable_meal_types]
    food.source_name = payload.source_name
    food.purchase_source = payload.purchase_source
    food.scene = payload.scene
    food.notes = payload.notes
    food.routine_note = payload.routine_note
    food.price = Decimal(str(payload.price)) if payload.price is not None else None
    food.rating = payload.rating
    food.repurchase = payload.repurchase
    food.expiry_date = payload.expiry_date
    food.stock_quantity = resolve_food_stock_quantity(payload.stock_quantity)

    # Expand-phase sync between default_unit/default_storage and legacy stock_unit/storage_location.
    has_explicit_default_unit = "default_unit" in fields_set and payload.default_unit is not None
    has_explicit_stock_unit = "stock_unit" in fields_set
    if has_explicit_default_unit:
        food.default_unit = payload.default_unit.strip()
        if has_explicit_stock_unit:
            food.stock_unit = payload.stock_unit
        else:
            food.stock_unit = food.default_unit
    elif is_create or has_explicit_stock_unit:
        food.stock_unit = payload.stock_unit
        food.default_unit = payload.stock_unit.strip()

    has_explicit_default_storage = "default_storage" in fields_set and payload.default_storage is not None
    has_explicit_storage_location = "storage_location" in fields_set
    if has_explicit_default_storage:
        next_default_storage = payload.default_storage.strip()
        if not (
            preserve_ready_storage_when_blank
            and next_type in READY_LIKE_TYPES
            and not next_default_storage
            and (food.default_storage or food.storage_location)
        ):
            food.default_storage = next_default_storage
        if has_explicit_storage_location:
            if not (
                preserve_ready_storage_when_blank
                and next_type in READY_LIKE_TYPES
                and not payload.storage_location
                and food.storage_location
            ):
                food.storage_location = payload.storage_location
        else:
            food.storage_location = food.default_storage
    elif is_create or has_explicit_storage_location:
        if not (
            preserve_ready_storage_when_blank
            and next_type in READY_LIKE_TYPES
            and not payload.storage_location
            and food.storage_location
        ):
            food.storage_location = payload.storage_location
        food.default_storage = (food.storage_location or "").strip()

    if is_create or "linked_ingredient_id" in fields_set:
        food.linked_ingredient_id = _normalize_optional_id(payload.linked_ingredient_id)

    if is_create or "default_low_stock_threshold" in fields_set:
        food.default_low_stock_threshold = _resolve_food_threshold(payload.default_low_stock_threshold)

    if is_create or "unit_conversions" in fields_set:
        raw_conversions = [
            entry.model_dump() for entry in (payload.unit_conversions or [])
        ]
        if raw_conversions:
            try:
                food.unit_conversions = validate_unit_conversions(food.default_unit, raw_conversions)
            except UnitConversionError as exc:
                raise FoodWriteValidationError(str(exc)) from exc
        else:
            food.unit_conversions = []
    elif food.unit_conversions:
        # Revalidate existing conversions if default_unit changed under a legacy payload.
        try:
            food.unit_conversions = validate_unit_conversions(food.default_unit, food.unit_conversions)
        except UnitConversionError as exc:
            raise FoodWriteValidationError(str(exc)) from exc

    food.favorite = payload.favorite
    food.recipe_id = payload.recipe_id


def _apply_self_made_food_profile(food: Food, payload: UpdateFoodRequest) -> None:
    if (
        "linked_ingredient_id" in payload.model_fields_set
        and _normalize_optional_id(payload.linked_ingredient_id) is not None
    ):
        raise FoodWriteValidationError("家常菜由菜谱自动同步，不支持关联单一食材")
    flavor_tags = merge_food_tags(payload.flavor_tags)
    food.flavor_tags = flavor_tags
    food.scene_tags = merge_food_tags(
        payload.scene_tags,
        payload.scene.split("、") if payload.scene else [],
        flavor_tags,
    )
    food.suitable_meal_types = [_food_type_value(item) for item in payload.suitable_meal_types]
    food.scene = payload.scene
    food.notes = payload.notes
    food.routine_note = payload.routine_note
    food.favorite = payload.favorite


def _lock_food(db: Session, *, family_id: str, food_id: str) -> Food:
    try:
        return lock_inventory_targets(
            db,
            family_id=family_id,
            food_ids=[food_id],
        ).foods[food_id]
    except (InventoryTargetNotFoundError, KeyError) as exc:
        raise FoodNotFoundError("Food not found") from exc


def _lock_linked_ingredient_if_present(
    db: Session,
    *,
    family_id: str,
    linked_ingredient_id: str | None,
) -> None:
    if linked_ingredient_id is None:
        return
    try:
        lock_inventory_targets(
            db,
            family_id=family_id,
            ingredient_ids=[linked_ingredient_id],
        )
    except InventoryTargetNotFoundError as exc:
        raise FoodWriteValidationError("关联食材不存在或不属于当前家庭") from exc


def _attach_food_image_job(
    db: Session,
    *,
    family_id: str,
    job_id: str,
    food_id: str,
) -> None:
    from app.ai.images.jobs import attach_image_generation_job_to_entity

    try:
        attach_image_generation_job_to_entity(
            db,
            family_id=family_id,
            job_id=job_id,
            entity_type="food",
            entity_id=food_id,
        )
    except ValueError as exc:
        raise FoodMediaJobNotFoundError(str(exc)) from exc


def _resolve_activity_summary(
    activity_summary: str | Callable[[Food], str] | None,
    food: Food,
    default: str,
) -> str:
    if activity_summary is None:
        return default
    return activity_summary(food) if callable(activity_summary) else activity_summary


def create_food(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: CreateFoodRequest,
    activity_summary: str | Callable[[Food], str] | None = None,
) -> Food:
    """Create a non-synced Food, bind media/jobs, log activity, and enqueue search indexing."""
    validate_non_synced_food_payload(payload.type, payload.recipe_id)
    linked_ingredient_id = _normalize_optional_id(payload.linked_ingredient_id)
    _lock_linked_ingredient_if_present(
        db,
        family_id=family_id,
        linked_ingredient_id=linked_ingredient_id,
    )
    food = Food(
        id=create_id("food"),
        family_id=family_id,
        created_by=user_id,
        updated_by=user_id,
    )
    _apply_food_payload(food, payload, is_create=True)
    db.add(food)
    db.flush()
    bind_media_assets(
        db,
        family_id=family_id,
        media_ids=payload.media_ids,
        entity_type="food",
        entity_id=food.id,
    )
    if payload.pending_image_job_id:
        _attach_food_image_job(
            db,
            family_id=family_id,
            job_id=payload.pending_image_job_id,
            food_id=food.id,
        )
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.CREATE,
        entity_type="Food",
        entity_id=food.id,
        summary=_resolve_activity_summary(activity_summary, food, f"新增食物 {food.name}"),
    )
    enqueue_search_index_job(
        db,
        family_id=family_id,
        user_id=user_id,
        entity_type="food",
        entity_id=food.id,
        target_name=food.name,
    )
    return food


def update_food(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food_id: str,
    payload: UpdateFoodRequest,
    expected_row_version: int | None = None,
    before_update_check: Callable[[Food], None] | None = None,
    preserve_ready_storage_when_blank: bool = False,
    activity_summary: str | Callable[[Food], str] | None = None,
) -> Food:
    """Lock, validate, update a Food (protecting synced selfMade fields/media), log, and index."""
    requested_linked_ingredient_id = (
        _normalize_optional_id(payload.linked_ingredient_id)
        if "linked_ingredient_id" in payload.model_fields_set
        else None
    )
    # Preserve global lock order: Ingredient -> Food.
    if requested_linked_ingredient_id is not None:
        if (
            db.scalar(select(Food.id).where(Food.family_id == family_id, Food.id == food_id))
            is None
        ):
            raise FoodNotFoundError("Food not found")
        _lock_linked_ingredient_if_present(
            db,
            family_id=family_id,
            linked_ingredient_id=requested_linked_ingredient_id,
        )
    food = _lock_food(db, family_id=family_id, food_id=food_id)
    if expected_row_version is not None:
        require_expected_version(
            food,
            expected_row_version,
            entity_type="food",
            entity_id=food.id,
        )
    if before_update_check is not None:
        before_update_check(food)

    before_plan_search_fields = (food.name, food.category, food.type)
    if is_synced_self_made_food(food):
        validate_synced_food_update_payload(food, payload.type, payload.recipe_id)
        _apply_self_made_food_profile(food, payload)
        food.updated_by = user_id
    else:
        validate_non_synced_food_payload(payload.type, payload.recipe_id)
        _apply_food_payload(
            food,
            payload,
            is_create=False,
            preserve_ready_storage_when_blank=preserve_ready_storage_when_blank,
        )
        food.updated_by = user_id
        replace_media_assets(
            db,
            family_id=family_id,
            media_ids=payload.media_ids,
            entity_type="food",
            entity_id=food.id,
        )
        if payload.pending_image_job_id:
            # Flush detached media assets before late-bind inspection under autoflush=False.
            db.flush()
            _attach_food_image_job(
                db,
                family_id=family_id,
                job_id=payload.pending_image_job_id,
                food_id=food.id,
            )

    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="Food",
        entity_id=food.id,
        summary=_resolve_activity_summary(activity_summary, food, f"更新食物 {food.name}"),
    )
    db.flush()
    enqueue_search_index_job(
        db,
        family_id=family_id,
        user_id=user_id,
        entity_type="food",
        entity_id=food.id,
        target_name=food.name,
    )
    if (food.name, food.category, food.type) != before_plan_search_fields:
        enqueue_meal_plan_reindex_for_food(
            db,
            family_id=family_id,
            user_id=user_id,
            food_id=food.id,
            target_name=food.name,
        )
    return food


def set_food_favorite(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    food_id: str,
    favorite: bool,
    expected_row_version: int | None = None,
    before_update_check: Callable[[Food], None] | None = None,
    activity_summary: str | Callable[[Food], str] | None = None,
) -> tuple[Food, bool]:
    """Lock, validate, toggle Food.favorite, log activity, and enqueue search re-indexing."""
    food = _lock_food(db, family_id=family_id, food_id=food_id)
    if expected_row_version is not None:
        require_expected_version(
            food,
            expected_row_version,
            entity_type="food",
            entity_id=food.id,
        )
    if before_update_check is not None:
        before_update_check(food)

    before_favorite = bool(food.favorite)
    food.favorite = bool(favorite)
    food.updated_by = user_id
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="Food",
        entity_id=food.id,
        summary=_resolve_activity_summary(
            activity_summary,
            food,
            f"{food.name}已{'加入' if food.favorite else '移出'}收藏",
        ),
    )
    db.flush()
    enqueue_search_index_job(
        db,
        family_id=family_id,
        user_id=user_id,
        entity_type="food",
        entity_id=food.id,
        target_name=food.name,
    )
    return food, before_favorite
