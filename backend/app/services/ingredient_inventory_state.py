from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import (
    ActivityAction,
    IngredientQuantityTrackingMode,
    InventoryAvailabilityLevel,
    InventoryConfirmationSource,
    InventoryStatus,
)
from app.core.utils import create_id, utcnow
from app.models.domain import Ingredient, IngredientInventoryState, InventoryItem, ShoppingListItem
from app.schemas.ingredients import (
    ExactTransitionResolution,
    IngredientTrackingModeTransitionRequest,
    PresenceTransitionResolution,
)
from app.services.activity import log_activity
from app.services.ingredient_units import (
    get_supported_units,
    normalize_unit_label,
    quantize_quantity,
)
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    lock_inventory_targets,
    probe_committed_mysql_ids,
)
from app.services.inventory_usage import remaining_quantity, tracks_quantity
from app.services.inventory_versions import (
    InventoryConflictError,
    bump_ingredient_collection,
    require_expected_version,
)


PRESENCE_STATE_REQUIRED_CODE = "presence_state_required"
PRESENCE_STATE_REQUIRED_MESSAGE = "不记录数量的食材请使用库存状态接口"
TRACKING_TRANSITION_REQUIRED_CODE = "tracking_transition_required"
TRACKING_TRANSITION_REQUIRED_MESSAGE = "修改数量记录方式请使用专用的跟踪模式切换接口"


class PresenceStateRequiredError(ValueError):
    """Raised when a precise inventory path is used for a presence ingredient."""

    def __init__(self, message: str = PRESENCE_STATE_REQUIRED_MESSAGE) -> None:
        super().__init__(message)
        self.code = PRESENCE_STATE_REQUIRED_CODE
        self.message = message


def presence_state_required_detail(message: str = PRESENCE_STATE_REQUIRED_MESSAGE) -> dict[str, str]:
    return {
        "code": PRESENCE_STATE_REQUIRED_CODE,
        "message": message,
    }


def tracking_transition_required_detail(
    message: str = TRACKING_TRANSITION_REQUIRED_MESSAGE,
) -> dict[str, str]:
    return {
        "code": TRACKING_TRANSITION_REQUIRED_CODE,
        "message": message,
    }


def state_is_physically_present(state: IngredientInventoryState) -> bool:
    return state.availability_level != InventoryAvailabilityLevel.ABSENT


def state_is_usable(state: IngredientInventoryState, *, business_date: date) -> bool:
    if not state_is_physically_present(state):
        return False
    return state.expiry_date is None or state.expiry_date >= business_date


def list_inventory_states(
    db: Session,
    *,
    family_id: str,
    ingredient_ids: Iterable[str] | None = None,
    include_archived: bool = False,
) -> list[IngredientInventoryState]:
    statement = select(IngredientInventoryState).where(IngredientInventoryState.family_id == family_id)
    if not include_archived:
        statement = statement.join(
            Ingredient,
            Ingredient.id == IngredientInventoryState.ingredient_id,
        ).where(
            Ingredient.family_id == family_id,
            Ingredient.archived_at.is_(None),
        )
    ids = [item for item in (ingredient_ids or []) if item]
    if ids:
        statement = statement.where(IngredientInventoryState.ingredient_id.in_(list(dict.fromkeys(ids))))
    statement = statement.order_by(
        IngredientInventoryState.updated_at.desc(),
        IngredientInventoryState.ingredient_id.asc(),
    )
    return list(db.scalars(statement))


def load_presence_states_by_ingredient(
    db: Session,
    *,
    family_id: str,
    ingredient_ids: Iterable[str],
) -> dict[str, IngredientInventoryState]:
    ids = list(dict.fromkeys(item for item in ingredient_ids if item))
    if not ids:
        return {}
    states = list_inventory_states(db, family_id=family_id, ingredient_ids=ids)
    return {state.ingredient_id: state for state in states}


def upsert_inventory_state(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    ingredient: Ingredient,
    expected_ingredient_row_version: int,
    state_id: str | None,
    expected_state_row_version: int | None,
    availability_level: InventoryAvailabilityLevel,
    inventory_status: InventoryStatus,
    purchase_date: date | None,
    expiry_date: date | None,
    storage_location: str | None,
    notes: str,
    confirmation_source: InventoryConfirmationSource | None,
    record_activity: bool = False,
) -> IngredientInventoryState:
    if tracks_quantity(ingredient):
        raise ValueError("精确计量食材请使用库存批次接口")

    try:
        locked = lock_inventory_targets(
            db,
            family_id=family_id,
            ingredient_ids=[ingredient.id],
            state_ingredient_ids=[ingredient.id] if state_id is not None else (),
            optional_state_ingredient_ids=[ingredient.id] if state_id is None else (),
        )
    except InventoryTargetNotFoundError as exc:
        entity_type = "ingredient_inventory_state" if state_id is not None else "ingredient"
        entity_id = state_id or ingredient.id
        raise InventoryConflictError(
            str(exc),
            code="stale_version",
            conflicts=[
                {
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "reason": "missing",
                }
            ],
        ) from exc
    locked_ingredient = locked.ingredients.get(ingredient.id)
    if locked_ingredient is None:
        raise ValueError("食材不存在或不属于当前家庭")
    ingredient = locked_ingredient
    if tracks_quantity(ingredient):
        raise ValueError("精确计量食材请使用库存批次接口")

    require_expected_version(
        ingredient,
        expected_ingredient_row_version,
        entity_type="ingredient",
        entity_id=ingredient.id,
    )

    existing = locked.states_by_ingredient_id.get(ingredient.id)

    if state_id is None:
        if existing is not None:
            raise InventoryConflictError(
                "库存状态已变化，请刷新后重试",
                code="stale_version",
                conflicts=[
                    {
                        "entity_type": "ingredient_inventory_state",
                        "entity_id": existing.id,
                        "reason": "created_concurrently",
                        "current_row_version": existing.row_version,
                    }
                ],
            )
        state = IngredientInventoryState(
            id=create_id("inventory-state"),
            family_id=family_id,
            ingredient_id=ingredient.id,
            availability_level=availability_level,
            inventory_status=inventory_status,
            notes=notes or "",
            created_by=user_id,
            updated_by=user_id,
        )
        db.add(state)
    else:
        if existing is None or existing.id != state_id:
            raise ValueError("库存状态不存在或不属于当前食材")
        if expected_state_row_version is None:
            raise ValueError("更新库存状态时必须提供 expected_state_row_version")
        require_expected_version(
            existing,
            expected_state_row_version,
            entity_type="ingredient_inventory_state",
            entity_id=existing.id,
        )
        state = existing

    if ingredient.archived_at is not None:
        raise InventoryConflictError(
            f"食材“{ingredient.name}”已归档，请先恢复后再更新库存状态",
            code="ingredient_archived",
        )

    previous_expiry = state.expiry_date
    resolved_purchase_date = purchase_date
    resolved_expiry_date = expiry_date
    resolved_storage = storage_location.strip() if storage_location else None

    if availability_level is InventoryAvailabilityLevel.ABSENT:
        resolved_purchase_date = None
        resolved_expiry_date = None
        resolved_storage = None
        state.expiry_alert_snoozed_until = None
        state.expiry_reviewed_at = None
        state.expiry_reviewed_by = None
    else:
        if not resolved_storage:
            resolved_storage = ingredient.default_storage or "常温"
        if resolved_purchase_date is not None and resolved_expiry_date is not None:
            if resolved_expiry_date < resolved_purchase_date:
                raise ValueError("到期日不能早于采购日")
        if previous_expiry != resolved_expiry_date:
            state.expiry_alert_snoozed_until = None
            state.expiry_reviewed_at = None
            state.expiry_reviewed_by = None

    state.availability_level = availability_level
    state.inventory_status = inventory_status
    state.purchase_date = resolved_purchase_date
    state.expiry_date = resolved_expiry_date
    state.storage_location = resolved_storage
    state.notes = notes or ""
    state.updated_by = user_id

    if confirmation_source is not None:
        state.last_confirmed_at = utcnow()
        state.last_confirmed_by = user_id
        state.last_confirmation_source = confirmation_source

    bump_ingredient_collection(ingredient, user_id=user_id)
    db.flush()

    if record_activity:
        if availability_level is InventoryAvailabilityLevel.ABSENT:
            summary = f"确认没有 {ingredient.name}"
        elif availability_level is InventoryAvailabilityLevel.LOW:
            summary = f"确认 {ingredient.name} 余量偏低"
        elif availability_level is InventoryAvailabilityLevel.SUFFICIENT:
            summary = f"确认 {ingredient.name} 充足"
        else:
            summary = f"确认已有 {ingredient.name}"
        log_activity(
            db,
            family_id=family_id,
            actor_id=user_id,
            action=ActivityAction.UPDATE if state_id is not None else ActivityAction.CREATE,
            entity_type="IngredientInventoryState",
            entity_id=state.id,
            summary=summary,
        )
    return state


def _lock_tracking_transition_children(
    db: Session,
    *,
    family_id: str,
    ingredient_id: str,
) -> tuple[IngredientInventoryState | None, list[InventoryItem], list[ShoppingListItem]]:
    """Read and lock State -> InventoryItem -> open ShoppingListItem in global lock order."""
    state = db.scalar(
        select(IngredientInventoryState)
        .where(
            IngredientInventoryState.family_id == family_id,
            IngredientInventoryState.ingredient_id == ingredient_id,
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    items = list(
        db.scalars(
            select(InventoryItem)
            .where(
                InventoryItem.family_id == family_id,
                InventoryItem.ingredient_id == ingredient_id,
            )
            .order_by(InventoryItem.id.asc())
            .execution_options(populate_existing=True)
            .with_for_update()
        )
    )
    open_shopping_ids_stmt = select(ShoppingListItem.id).where(
        ShoppingListItem.family_id == family_id,
        ShoppingListItem.ingredient_id == ingredient_id,
        ShoppingListItem.food_id.is_(None),
        ShoppingListItem.done.is_(False),
    )
    # Parent Ingredient is already locked FOR UPDATE, serializing writers for this
    # ingredient. Discover candidate shopping IDs via non-locking session + committed
    # MySQL reads, then lock strictly by PK to avoid secondary-index/gap locks on
    # shopping_list_items that would block or deadlock unrelated ingredients.
    # If the MySQL pool has no spare capacity for the committed-read probe, fall back
    # to a current locking read so newly committed rows are never silently missed.
    probed, probed_shopping_ids = probe_committed_mysql_ids(db, open_shopping_ids_stmt)
    if probed:
        candidate_shopping_ids = sorted(
            {
                *(str(item_id) for item_id in db.scalars(open_shopping_ids_stmt) if item_id),
                *probed_shopping_ids,
            }
        )
        if candidate_shopping_ids:
            locked_candidates = list(
                db.scalars(
                    select(ShoppingListItem)
                    .where(
                        ShoppingListItem.family_id == family_id,
                        ShoppingListItem.id.in_(candidate_shopping_ids),
                    )
                    .order_by(ShoppingListItem.id.asc())
                    .execution_options(populate_existing=True)
                    .with_for_update()
                )
            )
            pending_shopping_items = [
                item
                for item in locked_candidates
                if item.ingredient_id == ingredient_id
                and item.food_id is None
                and not item.done
            ]
        else:
            pending_shopping_items = []
    else:
        pending_shopping_items = list(
            db.scalars(
                select(ShoppingListItem)
                .where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.ingredient_id == ingredient_id,
                    ShoppingListItem.food_id.is_(None),
                    ShoppingListItem.done.is_(False),
                )
                .order_by(ShoppingListItem.id.asc())
                .execution_options(populate_existing=True)
                .with_for_update()
            )
        )
    return state, items, pending_shopping_items


def sync_shopping_item_for_tracking_mode(
    item: ShoppingListItem,
    *,
    ingredient: Ingredient,
    target_mode: IngredientQuantityTrackingMode,
    user_id: str,
) -> None:
    """Align a single ShoppingListItem with its Ingredient's quantity_tracking_mode."""
    default_unit = normalize_unit_label(ingredient.default_unit)
    if target_mode is IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY:
        fallback_unit = default_unit or "份"
        item.quantity_mode = IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY
        item.quantity = Decimal("1")
        item.unit = normalize_unit_label(item.unit) or fallback_unit
        item.display_label = (item.display_label or "").strip() or "需要补充"
        item.updated_by = user_id
        return

    supported_units = set(get_supported_units(ingredient.default_unit, ingredient.unit_conversions))
    item.quantity_mode = IngredientQuantityTrackingMode.TRACK_QUANTITY
    item.display_label = None
    current_unit = normalize_unit_label(item.unit)
    if not current_unit or (supported_units and current_unit not in supported_units):
        item.unit = default_unit or "份"
    else:
        item.unit = current_unit
    quantized_qty = (
        quantize_quantity(Decimal(str(item.quantity)))
        if item.quantity is not None
        else Decimal("0")
    )
    item.quantity = quantized_qty if quantized_qty > 0 else Decimal("1")
    item.updated_by = user_id


def _sync_pending_shopping_items_for_tracking_mode(
    pending_shopping_items: list[ShoppingListItem],
    *,
    ingredient: Ingredient,
    target_mode: IngredientQuantityTrackingMode,
    user_id: str,
) -> None:
    """Keep open ShoppingListItems aligned with their Ingredient's quantity_tracking_mode."""
    for item in pending_shopping_items:
        sync_shopping_item_for_tracking_mode(
            item,
            ingredient=ingredient,
            target_mode=target_mode,
            user_id=user_id,
        )


def _physical_remaining_batches(items: list[InventoryItem]) -> list[InventoryItem]:
    result = [item for item in items if remaining_quantity(item) > 0]
    result.sort(key=lambda item: item.id)
    return result


def _apply_presence_fields(
    state: IngredientInventoryState,
    *,
    ingredient: Ingredient,
    resolution: PresenceTransitionResolution,
    user_id: str,
) -> None:
    previous_expiry = state.expiry_date
    resolved_purchase_date = resolution.purchase_date
    resolved_expiry_date = resolution.expiry_date
    resolved_storage = resolution.storage_location.strip() if resolution.storage_location else None

    if resolution.availability_level is InventoryAvailabilityLevel.ABSENT:
        resolved_purchase_date = None
        resolved_expiry_date = None
        resolved_storage = None
        state.expiry_alert_snoozed_until = None
        state.expiry_reviewed_at = None
        state.expiry_reviewed_by = None
    else:
        if ingredient.archived_at is not None:
            raise InventoryConflictError(
                f"食材“{ingredient.name}”已归档，请先恢复后再更新库存状态",
                code="ingredient_archived",
            )
        if not resolved_storage:
            resolved_storage = ingredient.default_storage or "常温"
        if resolved_purchase_date is not None and resolved_expiry_date is not None:
            if resolved_expiry_date < resolved_purchase_date:
                raise ValueError("到期日不能早于采购日")
        if previous_expiry != resolved_expiry_date:
            state.expiry_alert_snoozed_until = None
            state.expiry_reviewed_at = None
            state.expiry_reviewed_by = None

    state.availability_level = resolution.availability_level
    state.inventory_status = resolution.inventory_status
    state.purchase_date = resolved_purchase_date
    state.expiry_date = resolved_expiry_date
    state.storage_location = resolved_storage
    state.notes = resolution.notes or ""
    state.updated_by = user_id

    if resolution.mark_inventory_confirmed:
        state.last_confirmed_at = utcnow()
        state.last_confirmed_by = user_id
        state.last_confirmation_source = InventoryConfirmationSource.MANUAL_ENTRY


def _clear_state_for_exact_mode(state: IngredientInventoryState, *, user_id: str) -> None:
    state.availability_level = InventoryAvailabilityLevel.ABSENT
    state.inventory_status = InventoryStatus.FRESH
    state.purchase_date = None
    state.expiry_date = None
    state.storage_location = None
    state.notes = ""
    state.expiry_alert_snoozed_until = None
    state.expiry_reviewed_at = None
    state.expiry_reviewed_by = None
    state.last_confirmed_at = None
    state.last_confirmed_by = None
    state.last_confirmation_source = None
    state.updated_by = user_id


def transition_ingredient_tracking_mode(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    ingredient_id: str,
    request: IngredientTrackingModeTransitionRequest,
) -> Ingredient:
    """Atomically switch Ingredient quantity tracking mode with explicit inventory resolution.

    Transitions are not recorded in the 15-minute InventoryOperation history.
    """
    if request.target_mode is IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY:
        return _transition_exact_to_presence(
            db,
            family_id=family_id,
            user_id=user_id,
            ingredient_id=ingredient_id,
            request=request,
        )
    return _transition_presence_to_exact(
        db,
        family_id=family_id,
        user_id=user_id,
        ingredient_id=ingredient_id,
        request=request,
    )


def _transition_exact_to_presence(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    ingredient_id: str,
    request: IngredientTrackingModeTransitionRequest,
) -> Ingredient:
    assert request.presence_resolution is not None
    resolution = request.presence_resolution

    try:
        locked = lock_inventory_targets(
            db,
            family_id=family_id,
            ingredient_ids=[ingredient_id],
        )
    except InventoryTargetNotFoundError as exc:
        raise InventoryConflictError(
            str(exc),
            code="stale_version",
            conflicts=[
                {
                    "entity_type": "ingredient",
                    "entity_id": ingredient_id,
                    "reason": "missing",
                }
            ],
        ) from exc

    ingredient = locked.ingredients.get(ingredient_id)
    if ingredient is None:
        raise InventoryConflictError(
            "食材不存在或不属于当前家庭",
            code="stale_version",
            conflicts=[
                {
                    "entity_type": "ingredient",
                    "entity_id": ingredient_id,
                    "reason": "missing",
                }
            ],
        )

    if not tracks_quantity(ingredient):
        raise InventoryConflictError(
            "食材跟踪模式已变更，请刷新后重试",
            code="tracking_mode_changed",
            conflicts=[
                {
                    "entity_type": "ingredient",
                    "entity_id": ingredient.id,
                    "expected_row_version": request.expected_ingredient_row_version,
                    "current_row_version": ingredient.row_version,
                    "reason": "tracking_mode_changed",
                }
            ],
        )

    require_expected_version(
        ingredient,
        request.expected_ingredient_row_version,
        entity_type="ingredient",
        entity_id=ingredient.id,
    )
    if ingredient.archived_at is not None:
        raise InventoryConflictError(
            f"食材“{ingredient.name}”已归档，请先恢复后再切换库存模式",
            code="ingredient_archived",
        )

    # Ingredient is already locked. Use current locking reads for the complete
    # State → InventoryItem → open ShoppingListItem subset so MySQL REPEATABLE READ cannot reuse an old snapshot.
    locked_state, all_items, pending_shopping_items = _lock_tracking_transition_children(
        db,
        family_id=family_id,
        ingredient_id=ingredient.id,
    )
    if locked_state is not None:
        if request.expected_state_row_version is None:
            raise InventoryConflictError(
                "库存状态已变化，请刷新后重试",
                code="stale_version",
                conflicts=[
                    {
                        "entity_type": "ingredient_inventory_state",
                        "entity_id": locked_state.id,
                        "reason": "missing_expected_version",
                        "current_row_version": locked_state.row_version,
                    }
                ],
            )
        require_expected_version(
            locked_state,
            request.expected_state_row_version,
            entity_type="ingredient_inventory_state",
            entity_id=locked_state.id,
        )
        state = locked_state
    else:
        if request.expected_state_row_version is not None:
            raise InventoryConflictError(
                "库存状态不存在，请刷新后重试",
                code="stale_version",
                conflicts=[
                    {
                        "entity_type": "ingredient_inventory_state",
                        "entity_id": ingredient.id,
                        "reason": "missing",
                        "expected_row_version": request.expected_state_row_version,
                    }
                ],
            )
        # Insert only after parent locks; no pre-existing State to lock.
        state = IngredientInventoryState(
            id=create_id("inventory-state"),
            family_id=family_id,
            ingredient_id=ingredient.id,
            availability_level=resolution.availability_level,
            inventory_status=resolution.inventory_status,
            notes=resolution.notes or "",
            created_by=user_id,
            updated_by=user_id,
        )
        db.add(state)

    current_physical = _physical_remaining_batches(all_items)
    current_ids = {item.id for item in current_physical}
    submitted_ids = {batch.inventory_item_id for batch in request.observed_batches}
    if current_ids != submitted_ids:
        raise InventoryConflictError(
            "当前精确库存批次集合已变化，请刷新后重试",
            code="scope_changed",
            conflicts=[
                {
                    "entity_type": "ingredient",
                    "entity_id": ingredient.id,
                    "expected_batch_ids": sorted(submitted_ids),
                    "current_batch_ids": sorted(current_ids),
                    "reason": "scope_changed",
                }
            ],
        )

    items_by_id = {item.id: item for item in all_items}
    for observed in request.observed_batches:
        item = items_by_id.get(observed.inventory_item_id)
        if item is None:
            raise InventoryConflictError(
                "库存批次不存在或不属于当前家庭",
                code="stale_version",
                conflicts=[
                    {
                        "entity_type": "inventory_item",
                        "entity_id": observed.inventory_item_id,
                        "reason": "missing",
                    }
                ],
            )
        require_expected_version(
            item,
            observed.expected_row_version,
            entity_type="inventory_item",
            entity_id=item.id,
        )

    ingredient.quantity_tracking_mode = IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY
    ingredient.default_low_stock_threshold = None
    _apply_presence_fields(state, ingredient=ingredient, resolution=resolution, user_id=user_id)
    _sync_pending_shopping_items_for_tracking_mode(
        pending_shopping_items,
        ingredient=ingredient,
        target_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
        user_id=user_id,
    )
    bump_ingredient_collection(ingredient, user_id=user_id)
    db.flush()

    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="Ingredient",
        entity_id=ingredient.id,
        summary=f"将 {ingredient.name} 切换为只记录有无",
    )
    return ingredient


def _transition_presence_to_exact(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    ingredient_id: str,
    request: IngredientTrackingModeTransitionRequest,
) -> Ingredient:
    assert request.exact_resolution is not None
    resolution: ExactTransitionResolution = request.exact_resolution

    try:
        locked = lock_inventory_targets(
            db,
            family_id=family_id,
            ingredient_ids=[ingredient_id],
        )
    except InventoryTargetNotFoundError as exc:
        raise InventoryConflictError(
            str(exc),
            code="stale_version",
            conflicts=[
                {
                    "entity_type": "ingredient",
                    "entity_id": ingredient_id,
                    "reason": "missing",
                }
            ],
        ) from exc

    ingredient = locked.ingredients.get(ingredient_id)
    if ingredient is None:
        raise InventoryConflictError(
            "食材不存在或不属于当前家庭",
            code="stale_version",
            conflicts=[
                {
                    "entity_type": "ingredient",
                    "entity_id": ingredient_id,
                    "reason": "missing",
                }
            ],
        )

    if tracks_quantity(ingredient):
        raise InventoryConflictError(
            "食材跟踪模式已变更，请刷新后重试",
            code="tracking_mode_changed",
            conflicts=[
                {
                    "entity_type": "ingredient",
                    "entity_id": ingredient.id,
                    "expected_row_version": request.expected_ingredient_row_version,
                    "current_row_version": ingredient.row_version,
                    "reason": "tracking_mode_changed",
                }
            ],
        )

    require_expected_version(
        ingredient,
        request.expected_ingredient_row_version,
        entity_type="ingredient",
        entity_id=ingredient.id,
    )
    if ingredient.archived_at is not None:
        raise InventoryConflictError(
            f"食材“{ingredient.name}”已归档，请先恢复后再切换库存模式",
            code="ingredient_archived",
        )

    # Historical exact rows remain in storage during presence mode. Lock the
    # complete State → InventoryItem → open ShoppingListItem child set with current reads.
    locked_state, historical_items, pending_shopping_items = _lock_tracking_transition_children(
        db,
        family_id=family_id,
        ingredient_id=ingredient.id,
    )
    if locked_state is not None:
        if request.expected_state_row_version is None:
            raise InventoryConflictError(
                "库存状态已变化，请刷新后重试",
                code="stale_version",
                conflicts=[
                    {
                        "entity_type": "ingredient_inventory_state",
                        "entity_id": locked_state.id,
                        "reason": "missing_expected_version",
                        "current_row_version": locked_state.row_version,
                    }
                ],
            )
        require_expected_version(
            locked_state,
            request.expected_state_row_version,
            entity_type="ingredient_inventory_state",
            entity_id=locked_state.id,
        )
    elif request.expected_state_row_version is not None:
        raise InventoryConflictError(
            "库存状态不存在，请刷新后重试",
            code="stale_version",
            conflicts=[
                {
                    "entity_type": "ingredient_inventory_state",
                    "entity_id": ingredient.id,
                    "reason": "missing",
                    "expected_row_version": request.expected_state_row_version,
                }
            ],
        )

    # The exact resolution is the new physical truth. Preserve audit history but
    # retire every pre-presence remainder without fabricating consumption/disposal.
    for item in historical_items:
        if remaining_quantity(item) <= 0:
            continue
        item.quantity = item.consumed_quantity + item.disposed_quantity
        item.updated_by = user_id

    ingredient.quantity_tracking_mode = IngredientQuantityTrackingMode.TRACK_QUANTITY

    if not resolution.confirm_absent:
        from app.services.inventory_operations import create_inventory_batch

        assert resolution.quantity is not None
        assert resolution.unit is not None
        assert resolution.inventory_status is not None
        assert resolution.purchase_date is not None
        assert resolution.storage_location is not None
        create_inventory_batch(
            db,
            family_id=family_id,
            user_id=user_id,
            ingredient=ingredient,
            quantity=Decimal(resolution.quantity),
            unit=resolution.unit,
            status=resolution.inventory_status,
            purchase_date=resolution.purchase_date,
            expiry_date=resolution.expiry_date,
            storage_location=resolution.storage_location,
            notes=resolution.notes or "",
            record_activity=False,
            already_locked=True,
        )
    else:
        bump_ingredient_collection(ingredient, user_id=user_id)

    if locked_state is not None:
        _clear_state_for_exact_mode(locked_state, user_id=user_id)

    _sync_pending_shopping_items_for_tracking_mode(
        pending_shopping_items,
        ingredient=ingredient,
        target_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        user_id=user_id,
    )

    db.flush()
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="Ingredient",
        entity_id=ingredient.id,
        summary=f"将 {ingredient.name} 切换为记录数量",
    )
    return ingredient
