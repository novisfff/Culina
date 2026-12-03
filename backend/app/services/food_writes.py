from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import ActivityAction, FoodType
from app.core.utils import create_id
from app.models.domain import AIImageGenerationJob, Food, Ingredient, InventoryItem, ShoppingListItem
from app.schemas.foods import CreateFoodRequest, UpdateFoodRequest
from app.services.activity import log_activity
from app.services.food_inventory import (
    food_canonical_unit,
    is_food_stock_managed,
    lock_food_inventory_batches,
)
from app.services.food_plan_writes import enqueue_meal_plan_reindex_for_food
from app.services.ingredient_units import (
    UnitConversionError,
    convert_quantity_to_default_unit,
    get_supported_units,
    normalize_unit_label,
    validate_unit_conversions,
)
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    lock_inventory_targets,
    probe_committed_mysql_ids,
)
from app.services.inventory_usage import remaining_quantity
from app.services.inventory_versions import InventoryConflictError, require_expected_version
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

    if is_create:
        food.default_unit = normalize_unit_label(payload.default_unit)
        food.default_storage = (payload.default_storage or "").strip()
    else:
        if "default_unit" in fields_set and payload.default_unit is not None:
            food.default_unit = normalize_unit_label(payload.default_unit)
        if "default_storage" in fields_set and payload.default_storage is not None:
            next_storage = payload.default_storage.strip()
            if not (
                preserve_ready_storage_when_blank
                and next_type in READY_LIKE_TYPES
                and not next_storage
                and (food.default_storage or "").strip()
            ):
                food.default_storage = next_storage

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
        ingredient = lock_inventory_targets(
            db,
            family_id=family_id,
            ingredient_ids=[linked_ingredient_id],
        ).ingredients[linked_ingredient_id]
    except (InventoryTargetNotFoundError, KeyError) as exc:
        raise FoodWriteValidationError("关联食材不存在或不属于当前家庭") from exc
    if ingredient.archived_at is not None:
        raise FoodWriteValidationError("关联食材已归档，请先恢复后再关联")


def _attach_food_image_job(
    db: Session,
    *,
    family_id: str,
    job_id: str,
    food_id: str,
    locked_food: Food | None = None,
) -> None:
    from app.ai.images.jobs import attach_image_generation_job_to_entity

    try:
        attach_image_generation_job_to_entity(
            db,
            family_id=family_id,
            job_id=job_id,
            entity_type="food",
            entity_id=food_id,
            locked_target=locked_food,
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


def _lock_food_batches(db: Session, *, family_id: str, food_id: str) -> list[InventoryItem]:
    return lock_food_inventory_batches(
        db,
        family_id=family_id,
        food_ids=[food_id],
    )


def _assert_food_open_shopping_units_safe(
    db: Session,
    *,
    family_id: str,
    food: Food,
) -> None:
    canonical_unit = food_canonical_unit(food)
    supported_units = (
        set(get_supported_units(canonical_unit, food.unit_conversions or []))
        if canonical_unit
        else set()
    )
    candidate_stmt = select(ShoppingListItem.id).where(
        ShoppingListItem.family_id == family_id,
        ShoppingListItem.food_id == food.id,
        ShoppingListItem.done.is_(False),
    )
    probed_ok, probed_ids = probe_committed_mysql_ids(db, candidate_stmt)
    if probed_ok:
        candidate_ids = sorted(
            {
                *(str(value) for value in db.scalars(candidate_stmt) if value),
                *probed_ids,
            }
        )
        if not candidate_ids:
            return
        open_items = list(
            db.scalars(
                select(ShoppingListItem)
                .with_hint(ShoppingListItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.id.in_(candidate_ids),
                )
                .order_by(ShoppingListItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
    else:
        open_items = list(
            db.scalars(
                select(ShoppingListItem)
                .where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.food_id == food.id,
                    ShoppingListItem.done.is_(False),
                )
                .order_by(ShoppingListItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
    active_open_items = [item for item in open_items if item.food_id == food.id and not item.done]
    if not canonical_unit:
        if any(normalize_unit_label(item.unit) for item in active_open_items):
            raise FoodWriteValidationError("当前待买清单仍关联该食物，请先处理待买清单或保留默认单位")
        return
    orphaned = sorted(
        {
            normalize_unit_label(item.unit)
            for item in active_open_items
            if normalize_unit_label(item.unit)
            and normalize_unit_label(item.unit) not in supported_units
        }
    )
    if orphaned:
        joined = "、".join(orphaned)
        raise FoodWriteValidationError(
            f"当前待买清单仍包含单位「{joined}」，请先处理待买清单后再修改单位"
        )


def _validate_active_food_batches_convertible(
    *,
    food: Food,
    active_batches: list[InventoryItem],
    canonical_unit: str,
) -> None:
    if not canonical_unit:
        if active_batches:
            raise FoodWriteValidationError("当前食物仍有在库批次，默认单位不能为空")
        return
    for batch in active_batches:
        batch_unit = normalize_unit_label(batch.unit)
        if not batch_unit or batch_unit == canonical_unit:
            continue
        try:
            convert_quantity_to_default_unit(
                Decimal("1"),
                canonical_unit,
                food.unit_conversions or [],
                batch_unit,
            )
        except UnitConversionError as exc:
            raise FoodWriteValidationError(
                f"当前在库批次单位 {batch_unit} 无法换算为新的默认单位 {canonical_unit}"
            ) from exc


def create_food(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: CreateFoodRequest,
    activity_summary: str | Callable[[Food], str] | None = None,
) -> Food:
    """Create a non-synced Food profile, bind media/jobs, log activity, and enqueue search indexing."""
    validate_non_synced_food_payload(payload.type, payload.recipe_id)
    if payload.pending_image_job_id:
        # Acquire AIImageGenerationJob lock before Ingredient/Food/MediaAsset locks
        # to preserve the global AIImageGenerationJob -> Ingredient -> Food -> MediaAsset order.
        db.scalar(
            select(AIImageGenerationJob.id)
            .where(
                AIImageGenerationJob.family_id == family_id,
                AIImageGenerationJob.id == payload.pending_image_job_id,
            )
            .with_for_update()
        )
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
        db.flush()
        _attach_food_image_job(
            db,
            family_id=family_id,
            job_id=payload.pending_image_job_id,
            food_id=food.id,
            locked_food=food,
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
    """Lock, validate, update a Food profile (protecting synced selfMade fields/media), log, and index."""
    requested_linked_ingredient_id = (
        _normalize_optional_id(payload.linked_ingredient_id)
        if "linked_ingredient_id" in payload.model_fields_set
        else None
    )
    if payload.pending_image_job_id:
        # Acquire AIImageGenerationJob lock before Ingredient/Food FOR UPDATE to preserve
        # the global AIImageGenerationJob -> Ingredient -> Food -> MediaAsset lock order.
        db.scalar(
            select(AIImageGenerationJob.id)
            .where(
                AIImageGenerationJob.family_id == family_id,
                AIImageGenerationJob.id == payload.pending_image_job_id,
            )
            .with_for_update()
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
    if (
        locked_linked_ingredient is not None
        and locked_linked_ingredient.archived_at is not None
        and requested_linked_ingredient_id != food.linked_ingredient_id
    ):
        raise FoodWriteValidationError("关联食材已归档，请先恢复后再关联")
    if food.archived_at is not None:
        raise InventoryConflictError(
            f"食物“{food.name}”已归档，请先恢复后再编辑",
            code="food_archived",
        )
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
        existing_batches = _lock_food_batches(db, family_id=family_id, food_id=food.id)
        active_batches = [batch for batch in existing_batches if remaining_quantity(batch) > 0]
        prev_canonical_unit = food_canonical_unit(food)
        prev_unit_conversions = list(food.unit_conversions or [])
        _apply_food_payload(
            food,
            payload,
            is_create=False,
            preserve_ready_storage_when_blank=preserve_ready_storage_when_blank,
        )
        if not is_food_stock_managed(food) and active_batches:
            raise FoodWriteValidationError("该食物仍有在库批次，请先清空库存后再切换类型")
        canonical_unit = food_canonical_unit(food)
        if canonical_unit != prev_canonical_unit or list(food.unit_conversions or []) != prev_unit_conversions:
            _assert_food_open_shopping_units_safe(
                db,
                family_id=family_id,
                food=food,
            )
            if active_batches:
                _validate_active_food_batches_convertible(
                    food=food,
                    active_batches=active_batches,
                    canonical_unit=canonical_unit,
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
                locked_food=food,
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
    if food.archived_at is not None:
        raise InventoryConflictError(
            f"食物“{food.name}”已归档，请先恢复后再操作",
            code="food_archived",
        )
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
