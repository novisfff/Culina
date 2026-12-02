from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import ActivityAction, FoodType, InventoryTargetType
from app.core.utils import create_id
from app.models.domain import Food, Ingredient, InventoryItem, ShoppingListItem
from app.schemas.foods import CreateFoodRequest, UpdateFoodRequest
from app.services.activity import log_activity
from app.services.clock import today_for_family
from app.services.food_inventory import (
    FoodStockSummary,
    build_food_consumption_plan,
    convert_food_default_to_item_unit,
    food_batch_status_for_storage,
    food_canonical_storage,
    food_canonical_unit,
    food_item_remaining_in_default,
    is_food_stock_managed,
    lock_food_inventory_batches,
    reconcile_stale_m2_backfill_batch,
    summarize_food_from_batches,
    sync_food_legacy_stock_cache,
)
from app.services.food_plan_writes import enqueue_meal_plan_reindex_for_food
from app.services.food_stock_quantity import (
    normalize_food_stock_quantity,
    validate_food_stock_quantity_precision,
)
from app.services.ingredient_units import (
    UnitConversionError,
    convert_quantity_to_default_unit,
    get_supported_units,
    normalize_unit_label,
    quantize_quantity,
    validate_unit_conversions,
)
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    lock_inventory_targets,
    probe_committed_mysql_ids,
)
from app.services.inventory_usage import remaining_quantity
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


def resolve_food_stock_quantity(
    value: float | Decimal | None,
    *,
    allow_exact_two_decimal: Decimal | None = None,
) -> Decimal | None:
    if value is None:
        return None
    quantity = Decimal(str(value))
    if (
        allow_exact_two_decimal is not None
        and quantity == quantize_quantity(quantity)
        and quantize_quantity(quantity) == quantize_quantity(allow_exact_two_decimal)
    ):
        return quantize_quantity(quantity)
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
    allow_exact_two_decimal_stock: Decimal | None = None,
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
    food.stock_quantity = resolve_food_stock_quantity(
        payload.stock_quantity,
        allow_exact_two_decimal=allow_exact_two_decimal_stock,
    )

    prev_default_unit = (food.default_unit or "").strip()
    existing_conversion_units = {
        normalize_unit_label(entry.get("unit"))
        for entry in (food.unit_conversions or [])
        if isinstance(entry, dict) and entry.get("unit")
    }
    has_explicit_default_unit = "default_unit" in fields_set and payload.default_unit is not None
    explicit_default_unit = normalize_unit_label(payload.default_unit) if has_explicit_default_unit else ""
    submitted_stock_unit_label = normalize_unit_label(payload.stock_unit)
    if (
        not is_create
        and explicit_default_unit
        and payload.stock_quantity is not None
        and payload.stock_quantity > 0
        and submitted_stock_unit_label
        and submitted_stock_unit_label != explicit_default_unit
    ):
        # Caller explicitly set default_unit AND a different stock_unit for a positive stock quantity:
        # preserve explicit default_unit so _sync_food_batches_on_update validates/converts stock_unit
        # consistently with create_food (instead of letting legacy sync overwrite default_unit).
        food.default_unit = explicit_default_unit
        food.stock_unit = payload.stock_unit
    elif (
        not is_create
        and not has_explicit_default_unit
        and "unit_conversions" not in fields_set
        and prev_default_unit
        and payload.stock_quantity is not None
        and payload.stock_quantity > 0
        and submitted_stock_unit_label in existing_conversion_units
    ):
        # Secondary conversion unit submitted on legacy stock_unit (e.g. 1 箱 for default_unit=盒):
        # keep default_unit unchanged and pass raw stock_unit through for batch conversion.
        food.default_unit = prev_default_unit
        food.stock_unit = payload.stock_unit
    else:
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
    if not canonical_unit:
        return
    supported_units = set(get_supported_units(canonical_unit, food.unit_conversions or []))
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
    orphaned = sorted(
        {
            normalize_unit_label(item.unit)
            for item in open_items
            if item.food_id == food.id
            and not item.done
            and normalize_unit_label(item.unit)
            and normalize_unit_label(item.unit) not in supported_units
        }
    )
    if orphaned:
        joined = "、".join(orphaned)
        raise FoodWriteValidationError(
            f"当前待买清单仍包含单位「{joined}」，请先处理待买清单后再修改单位"
        )


def _create_food_batch_row(
    db: Session,
    *,
    food: Food,
    user_id: str,
    quantity: Decimal,
    today: date,
    unit: str | None = None,
    entered_quantity: Decimal | None = None,
    entered_unit: str | None = None,
    expiry_date: date | None = None,
    storage_location: str | None = None,
    preserve_confirmation: bool = False,
) -> InventoryItem:
    resolved_unit = normalize_unit_label(unit) or food_canonical_unit(food) or "份"
    resolved_storage = (
        storage_location.strip()
        if storage_location is not None
        else ((food.storage_location or "").strip() or (food.default_storage or "").strip())
    )
    qty = quantize_quantity(quantity)
    raw_entered_qty = quantize_quantity(entered_quantity) if entered_quantity is not None else qty
    raw_entered_unit = normalize_unit_label(entered_unit) or resolved_unit
    item = InventoryItem(
        id=create_id("inventory"),
        family_id=food.family_id,
        target_type=InventoryTargetType.FOOD.value,
        ingredient_id=None,
        food_id=food.id,
        quantity=qty,
        consumed_quantity=Decimal("0"),
        disposed_quantity=Decimal("0"),
        unit=resolved_unit,
        entered_quantity=raw_entered_qty,
        entered_unit=raw_entered_unit,
        status=food_batch_status_for_storage(resolved_storage),
        purchase_date=today,
        expiry_date=expiry_date,
        storage_location=resolved_storage,
        notes="",
        low_stock_threshold=food.default_low_stock_threshold or Decimal("0"),
        last_confirmed_at=food.inventory_last_confirmed_at if preserve_confirmation else None,
        last_confirmed_by=food.inventory_last_confirmed_by if preserve_confirmation else None,
        last_confirmation_source=food.inventory_confirmation_source if preserve_confirmation else None,
        created_by=user_id,
        updated_by=user_id,
    )
    item.food = food
    db.add(item)
    db.flush([item])
    return item


def _validate_active_food_batches_convertible(
    *,
    food: Food,
    active_batches: list[InventoryItem],
    canonical_unit: str,
) -> None:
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


def _sync_food_batches_on_update(
    db: Session,
    *,
    food: Food,
    existing_batches: list[InventoryItem],
    before_summary: FoodStockSummary,
    user_id: str,
    today: date,
    submitted_stock_unit: str = "",
    has_submitted_stock_unit: bool = False,
    default_unit_explicitly_changed: bool = False,
) -> None:
    """Keep InventoryItem(target_type='food') synchronized with legacy Food PATCH edits."""
    active_batches = [batch for batch in existing_batches if remaining_quantity(batch) > 0]
    if not is_food_stock_managed(food):
        if active_batches:
            raise FoodWriteValidationError("该食物仍有在库批次，请先清空库存后再切换类型")
        return

    canonical_unit = food_canonical_unit(food) or "份"
    raw_target_qty = food.stock_quantity
    before_qty = (
        quantize_quantity(before_summary.total_quantity)
        if before_summary.total_quantity is not None
        else None
    )
    if has_submitted_stock_unit and submitted_stock_unit:
        qty_unit = submitted_stock_unit
    elif (
        default_unit_explicitly_changed
        and before_summary.unit
        and before_summary.unit != canonical_unit
        and food.unit_conversions
        and raw_target_qty is not None
        and before_qty is not None
        and quantize_quantity(raw_target_qty) == before_qty
    ):
        # Caller omitted stock_unit while echoing the previous stock_quantity during a default_unit change.
        qty_unit = before_summary.unit
    else:
        qty_unit = canonical_unit

    if (
        raw_target_qty is not None
        and raw_target_qty > Decimal("0")
        and qty_unit
        and qty_unit != canonical_unit
    ):
        try:
            raw_target_qty = convert_quantity_to_default_unit(
                raw_target_qty,
                canonical_unit,
                food.unit_conversions or [],
                qty_unit,
            )
        except UnitConversionError as exc:
            raise FoodWriteValidationError(str(exc)) from exc
    target_qty = quantize_quantity(raw_target_qty) if raw_target_qty is not None else None
    if active_batches:
        qty_changed = target_qty is None or target_qty != (before_qty or Decimal("0.00"))
    elif before_summary.active_batch_count > 0:
        # Legacy un-migrated food with inline stock_quantity > 0
        qty_changed = target_qty != before_qty
    else:
        qty_changed = target_qty is not None and target_qty > Decimal("0.00")

    expiry_changed = food.expiry_date != before_summary.earliest_expiry_date
    storage_changed = (food.storage_location or "").strip() != (
        before_summary.primary_storage_location or ""
    ).strip()
    unit_changed = bool(food_canonical_unit(food)) and food_canonical_unit(food) != before_summary.unit

    # Legacy un-migrated food (0 rows in inventory_items): materialize into a real batch when stock > 0.
    if not existing_batches and before_summary.active_batch_count > 0:
        if target_qty is not None and target_qty > Decimal("0.00"):
            created = _create_food_batch_row(
                db,
                food=food,
                user_id=user_id,
                quantity=target_qty,
                today=today,
                unit=canonical_unit,
                expiry_date=food.expiry_date,
                storage_location=(food.storage_location or "").strip() or (food.default_storage or "").strip(),
                preserve_confirmation=not (qty_changed or expiry_changed or storage_changed or unit_changed),
            )
            sync_food_legacy_stock_cache(
                db,
                food=food,
                today=today,
                locked_batches=[created],
            )
        return

    if not active_batches:
        if target_qty is not None and target_qty > Decimal("0.00"):
            created = _create_food_batch_row(
                db,
                food=food,
                user_id=user_id,
                quantity=target_qty,
                today=today,
                unit=canonical_unit,
                expiry_date=food.expiry_date,
                storage_location=(food.storage_location or "").strip() or (food.default_storage or "").strip(),
            )
            sync_food_legacy_stock_cache(
                db,
                food=food,
                today=today,
                locked_batches=[*existing_batches, created],
            )
        return

    if len(active_batches) == 1:
        batch = active_batches[0]
        if target_qty is None or target_qty <= Decimal("0.00"):
            batch.disposed_quantity += remaining_quantity(batch)
            batch.updated_by = user_id
            db.flush([batch])
            sync_food_legacy_stock_cache(
                db,
                food=food,
                today=today,
                locked_batches=existing_batches,
                clear_storage_when_empty=not bool((food.storage_location or "").strip()),
                clear_expiry_when_empty=food.expiry_date is None,
                explicit_empty_expiry=food.expiry_date,
                explicit_empty_storage=food.storage_location,
            )
            return

        batch_unit_renamed = False
        current_in_canonical = quantize_quantity(before_qty or Decimal("0.00"))
        if unit_changed:
            try:
                current_in_canonical = quantize_quantity(food_item_remaining_in_default(batch, food))
            except UnitConversionError as exc:
                if batch.consumed_quantity == 0 and batch.disposed_quantity == 0:
                    batch.unit = canonical_unit
                    batch.entered_unit = canonical_unit
                    batch.entered_quantity = target_qty
                    batch_unit_renamed = True
                    current_in_canonical = target_qty
                else:
                    raise FoodWriteValidationError(
                        f"当前在库批次单位 {batch.unit} 无法换算为新的默认单位 {canonical_unit}"
                    ) from exc

        effective_qty_changed = target_qty != current_in_canonical
        if effective_qty_changed or expiry_changed or storage_changed or batch_unit_renamed:
            if batch_unit_renamed:
                batch.quantity = target_qty
            elif effective_qty_changed:
                try:
                    target_in_batch_unit = convert_food_default_to_item_unit(target_qty, batch, food)
                except UnitConversionError as exc:
                    raise FoodWriteValidationError(str(exc)) from exc
                batch.quantity = batch.consumed_quantity + batch.disposed_quantity + target_in_batch_unit
            if expiry_changed:
                batch.expiry_date = food.expiry_date
                batch.expiry_alert_snoozed_until = None
                batch.expiry_reviewed_at = None
                batch.expiry_reviewed_by = None
            if storage_changed:
                cleaned_storage = (food.storage_location or "").strip()
                batch.storage_location = cleaned_storage
                batch.status = food_batch_status_for_storage(cleaned_storage)
            batch.updated_by = user_id
            db.flush([batch])
        sync_food_legacy_stock_cache(
            db,
            food=food,
            today=today,
            locked_batches=existing_batches,
        )
        return

    # Multi-batch food (2+ active batches): verify unit compatibility and re-aggregate in the
    # updated canonical unit before diffing target_qty against current_total.
    _validate_active_food_batches_convertible(
        food=food,
        active_batches=active_batches,
        canonical_unit=canonical_unit,
    )
    current_summary = (
        summarize_food_from_batches(food, existing_batches, today=today)
        if unit_changed
        else before_summary
    )
    current_total = quantize_quantity(current_summary.total_quantity or Decimal("0.00"))
    effective_qty_changed = target_qty is None or target_qty != current_total
    if not effective_qty_changed:
        sync_food_legacy_stock_cache(
            db,
            food=food,
            today=today,
            locked_batches=existing_batches,
        )
        return

    if target_qty is None or target_qty <= Decimal("0.00"):
        for batch in active_batches:
            batch.disposed_quantity += remaining_quantity(batch)
            batch.updated_by = user_id
        db.flush(active_batches)
        sync_food_legacy_stock_cache(
            db,
            food=food,
            today=today,
            locked_batches=existing_batches,
            clear_storage_when_empty=not bool((food.storage_location or "").strip()),
            clear_expiry_when_empty=food.expiry_date is None,
            explicit_empty_expiry=food.expiry_date,
            explicit_empty_storage=food.storage_location,
        )
        return

    if target_qty > current_total:
        delta = target_qty - current_total
        created = _create_food_batch_row(
            db,
            food=food,
            user_id=user_id,
            quantity=delta,
            today=today,
            unit=canonical_unit,
            expiry_date=food.expiry_date if expiry_changed else None,
            storage_location=(food.storage_location or "").strip() or food_canonical_storage(food),
        )
        sync_food_legacy_stock_cache(
            db,
            food=food,
            today=today,
            locked_batches=[*existing_batches, created],
        )
        return

    delta = current_total - target_qty
    try:
        _, _, deductions = build_food_consumption_plan(
            food=food,
            items=active_batches,
            requested_quantity=delta,
            unit=canonical_unit,
            today=today,
            prefer_non_expired=True,
            include_expired_fallback=True,
        )
    except UnitConversionError as exc:
        raise FoodWriteValidationError(str(exc)) from exc
    affected_items: list[InventoryItem] = []
    for deduction in deductions:
        deduction.item.consumed_quantity += deduction.quantity
        deduction.item.updated_by = user_id
        affected_items.append(deduction.item)
    if affected_items:
        db.flush(affected_items)
    sync_food_legacy_stock_cache(
        db,
        food=food,
        today=today,
        locked_batches=existing_batches,
    )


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
    initial_entered_qty: Decimal | None = None
    initial_entered_unit: str | None = None
    if is_food_stock_managed(food) and food.stock_quantity is not None and food.stock_quantity > 0:
        canonical_unit = food_canonical_unit(food)
        raw_stock_unit = normalize_unit_label(food.stock_unit) or canonical_unit
        if not canonical_unit:
            canonical_unit = "份"
            raw_stock_unit = "份"
            food.default_unit = "份"
            food.stock_unit = "份"
        initial_entered_qty = food.stock_quantity
        initial_entered_unit = raw_stock_unit or canonical_unit
        if initial_entered_unit != canonical_unit:
            try:
                converted_qty = convert_quantity_to_default_unit(
                    food.stock_quantity,
                    canonical_unit,
                    food.unit_conversions or [],
                    initial_entered_unit,
                )
            except UnitConversionError as exc:
                raise FoodWriteValidationError(str(exc)) from exc
            food.stock_quantity = converted_qty
            food.stock_unit = canonical_unit
    db.add(food)
    db.flush()
    if is_food_stock_managed(food) and food.stock_quantity is not None and food.stock_quantity > 0:
        _create_food_batch_row(
            db,
            food=food,
            user_id=user_id,
            quantity=food.stock_quantity,
            today=today_for_family(family_id),
            unit=food_canonical_unit(food) or "份",
            entered_quantity=initial_entered_qty,
            entered_unit=initial_entered_unit,
            expiry_date=food.expiry_date,
            storage_location=(food.storage_location or "").strip() or (food.default_storage or "").strip(),
        )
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
        today = today_for_family(family_id)
        existing_batches = _lock_food_batches(db, family_id=family_id, food_id=food.id)
        reconcile_stale_m2_backfill_batch(
            db,
            food=food,
            existing_batches=existing_batches,
            user_id=user_id,
        )
        before_summary = summarize_food_from_batches(food, existing_batches, today=today)
        prev_canonical_unit = food_canonical_unit(food)
        prev_unit_conversions = list(food.unit_conversions or [])
        has_submitted_stock_unit = "stock_unit" in payload.model_fields_set
        submitted_stock_unit = normalize_unit_label(payload.stock_unit) if has_submitted_stock_unit else ""
        submitted_default_unit = (
            normalize_unit_label(payload.default_unit)
            if "default_unit" in payload.model_fields_set and payload.default_unit is not None
            else ""
        )
        default_unit_explicitly_changed = bool(submitted_default_unit) and submitted_default_unit != prev_canonical_unit
        _apply_food_payload(
            food,
            payload,
            is_create=False,
            preserve_ready_storage_when_blank=preserve_ready_storage_when_blank,
            allow_exact_two_decimal_stock=before_summary.total_quantity,
        )
        if (
            food_canonical_unit(food) != prev_canonical_unit
            or list(food.unit_conversions or []) != prev_unit_conversions
        ):
            _assert_food_open_shopping_units_safe(
                db,
                family_id=family_id,
                food=food,
            )
        _sync_food_batches_on_update(
            db,
            food=food,
            existing_batches=existing_batches,
            before_summary=before_summary,
            user_id=user_id,
            today=today,
            submitted_stock_unit=submitted_stock_unit,
            has_submitted_stock_unit=has_submitted_stock_unit,
            default_unit_explicitly_changed=default_unit_explicitly_changed,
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
