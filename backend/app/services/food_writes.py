from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import ActivityAction, FoodType
from app.core.utils import create_id
from app.models.domain import Food, Ingredient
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
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise FoodWriteValidationError("默认低库存提醒值格式不正确") from exc
    if not parsed.is_finite():
        raise FoodWriteValidationError("默认低库存提醒值必须是有限数字")
    quantized = parsed.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if quantized <= Decimal("0.00"):
        raise FoodWriteValidationError("默认低库存提醒值必须大于 0")
    if quantized > Decimal("99999999.99"):
        raise FoodWriteValidationError("默认低库存提醒值超出合法范围")
    return quantized


def _sync_expand_profile_field(
    prev_default: str,
    prev_legacy: str,
    *,
    has_default: bool,
    raw_default: str | None,
    has_legacy: bool,
    raw_legacy: str,
    is_create: bool,
    preserve_when_blank: bool = False,
) -> tuple[str, str]:
    """Synchronize an Expand-phase profile default column with its legacy stock column.

    Preserves independent profile defaults (e.g. default_unit='盒' while current stock_unit='箱')
    when a legacy client echoes back unchanged stock fields, while keeping legacy-only and
    spread-payload updates synchronized when both fields were previously aligned.
    """
    existing_default = (prev_default or "").strip()
    existing_legacy = (prev_legacy or "").strip()
    existing_fallback = existing_default or existing_legacy
    explicit_default = has_default and raw_default is not None
    new_default = raw_default.strip() if explicit_default else ""
    new_legacy = raw_legacy.strip() if has_legacy else ""

    if is_create:
        if explicit_default and has_legacy:
            resolved_default = new_default or new_legacy
            resolved_legacy = raw_legacy if new_legacy else resolved_default
            return resolved_default, resolved_legacy
        if explicit_default:
            return new_default, new_default
        return new_legacy, raw_legacy

    if explicit_default and has_legacy:
        default_changed = new_default != existing_default
        legacy_changed = new_legacy != existing_legacy
        if legacy_changed and not default_changed:
            if preserve_when_blank and not new_legacy and existing_fallback:
                return existing_default or existing_fallback, existing_legacy or existing_fallback
            next_default = (
                new_legacy
                if (not existing_default or existing_default == existing_legacy)
                else existing_default
            )
            return next_default, raw_legacy
        if default_changed and not legacy_changed:
            if preserve_when_blank and not new_default and existing_fallback:
                return existing_default or existing_fallback, existing_legacy or existing_fallback
            next_legacy = (
                new_default
                if (not existing_legacy or existing_legacy == existing_default)
                else prev_legacy
            )
            return new_default, next_legacy
        if default_changed and legacy_changed:
            if preserve_when_blank and not new_default and not new_legacy and existing_fallback:
                return existing_default or existing_fallback, existing_legacy or existing_fallback
            next_default = new_default or new_legacy
            next_legacy = raw_legacy if new_legacy else next_default
            return next_default, next_legacy
        if not existing_default and existing_legacy:
            return existing_legacy, prev_legacy
        return prev_default, prev_legacy

    if explicit_default:
        if preserve_when_blank and not new_default and existing_fallback:
            return existing_default or existing_fallback, existing_legacy or existing_fallback
        next_legacy = (
            new_default
            if (not existing_legacy or existing_legacy == existing_default)
            else prev_legacy
        )
        return new_default, next_legacy

    if has_legacy:
        if preserve_when_blank and not new_legacy and existing_fallback:
            return existing_default or existing_fallback, existing_legacy or existing_fallback
        if new_legacy == existing_legacy:
            next_default = existing_default or existing_legacy
        elif not existing_default or existing_default == existing_legacy:
            next_default = new_legacy
        else:
            next_default = existing_default
        return next_default, raw_legacy

    if not existing_default and existing_legacy:
        return existing_legacy, prev_legacy
    return prev_default, prev_legacy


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

    food.default_unit, food.stock_unit = _sync_expand_profile_field(
        food.default_unit or "",
        food.stock_unit or "",
        has_default="default_unit" in fields_set,
        raw_default=payload.default_unit,
        has_legacy="stock_unit" in fields_set,
        raw_legacy=payload.stock_unit,
        is_create=is_create,
    )
    food.default_storage, food.storage_location = _sync_expand_profile_field(
        food.default_storage or "",
        food.storage_location or "",
        has_default="default_storage" in fields_set,
        raw_default=payload.default_storage,
        has_legacy="storage_location" in fields_set,
        raw_legacy=payload.storage_location,
        is_create=is_create,
        preserve_when_blank=preserve_ready_storage_when_blank and next_type in READY_LIKE_TYPES,
    )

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
    # Preserve global lock order (Ingredient -> Food) using only current locking reads so
    # MySQL REPEATABLE READ never opens a stale snapshot prior to acquiring row locks,
    # while still preferring 404 FoodNotFoundError over 400 when Food is missing.
    locked_linked_ingredient = None
    if requested_linked_ingredient_id is not None:
        locked_linked_ingredient = db.scalar(
            select(Ingredient)
            .with_hint(Ingredient, "FORCE INDEX (PRIMARY)", "mysql")
            .where(
                Ingredient.family_id == family_id,
                Ingredient.id == requested_linked_ingredient_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    food = _lock_food(db, family_id=family_id, food_id=food_id)
    if requested_linked_ingredient_id is not None and locked_linked_ingredient is None:
        raise FoodWriteValidationError("关联食材不存在或不属于当前家庭")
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
