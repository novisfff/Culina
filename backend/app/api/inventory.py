from __future__ import annotations

from decimal import Decimal

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.exc import StaleDataError
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.deps import get_current_auth
from app.core.enums import InventoryTargetType
from app.db.session import get_db
from app.db.transactions import commit_session
from app.models.domain import Food, Ingredient, InventoryItem
from app.services.food_inventory import is_food_stock_managed, is_stale_m2_backfill_batch
from app.services.ingredient_inventory_state import (
    PresenceStateRequiredError,
    presence_state_required_detail,
)
from app.services.inventory_usage import tracks_quantity
from app.schemas.inventory import (
    ConsumeInventoryRequest,
    ConsumeInventoryResponse,
    CorrectInventoryExpiryDateRequest,
    CreateInventoryItemRequest,
    DisposeInventoryRequest,
    DisposeInventoryResponse,
    DisposeExpiredInventoryRequest,
    DisposeExpiredInventoryResponse,
    InventoryItemOut,
    SnoozeExpiryAlertsRequest,
    SnoozeExpiryAlertsResponse,
)
from app.schemas.inventory_overview import InventoryOverviewOut, InventoryOverviewScope
from app.services.clock import today_for_family
from app.services.inventory_expiry_actions import (
    InventoryStaleVersionError,
    correct_inventory_expiry_date,
    dispose_expired_inventory_items,
    snooze_expiry_alerts,
)
from app.services.inventory_versions import STALE_INVENTORY_DETAIL, InventoryConflictError, conflict_detail

from app.services.inventory_overview import build_inventory_overview
from app.services.inventory_operations import (
    consume_ingredient_inventory,
    create_inventory_batch,
    dispose_inventory_quantity,
    require_inventory_item,
)
from app.services.search.hybrid import hybrid_search
from app.services.serializers import serialize_inventory_item

router = APIRouter(tags=["inventory"])


def _inventory_conflict_http(exc: InventoryConflictError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=conflict_detail(exc),
    )


def _presence_state_required_http(exc: PresenceStateRequiredError | None = None) -> HTTPException:
    message = exc.message if isinstance(exc, PresenceStateRequiredError) else None
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail=presence_state_required_detail(message or "不记录数量的食材请使用库存状态接口"),
    )


def _reject_presence_inventory_item(item: InventoryItem) -> None:
    ingredient = item.ingredient
    if ingredient is not None and not tracks_quantity(ingredient):
        raise _presence_state_required_http()


def _commit_inventory_session(db: Session) -> None:
    try:
        commit_session(db)
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=STALE_INVENTORY_DETAIL,
        ) from exc


def _actor_display_name(user) -> str:
    display_name = getattr(user, "display_name", None)
    if isinstance(display_name, str) and display_name.strip():
        return display_name.strip()
    username = getattr(user, "username", None)
    if isinstance(username, str) and username.strip():
        return username.strip()
    return "家庭成员"


@router.get("/api/inventory/overview", response_model=InventoryOverviewOut)
def inventory_overview(
    scope: InventoryOverviewScope = Query(default="all"),
    q: str = Query(default="", max_length=100),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    _, membership = auth
    return build_inventory_overview(
        db,
        family_id=membership.family_id,
        scope=scope,
        query=q,
        today=today_for_family(membership.family_id),
    )


def _filter_visible_inventory_items(
    items: list[InventoryItem],
    *,
    family_id: str,
) -> list[InventoryItem]:
    food_rows_by_id: dict[str, list[InventoryItem]] = {}
    for item in items:
        if item.family_id != family_id:
            continue
        if item.target_type == InventoryTargetType.FOOD.value and item.food_id:
            food_rows_by_id.setdefault(item.food_id, []).append(item)

    stale_food_ids: set[str] = set()
    for food_id, food_rows in food_rows_by_id.items():
        food = food_rows[0].food
        if (
            food is None
            or food.family_id != family_id
            or not is_food_stock_managed(food)
            or is_stale_m2_backfill_batch(food, food_rows)
        ):
            stale_food_ids.add(food_id)

    visible: list[InventoryItem] = []
    for item in items:
        if item.family_id != family_id:
            continue
        if item.target_type == InventoryTargetType.FOOD.value:
            if not item.food_id or item.food_id in stale_food_ids:
                continue
            visible.append(item)
            continue
        if item.ingredient_id is None:
            continue
        if item.ingredient is not None and item.ingredient.family_id != family_id:
            continue
        if item.ingredient is None or tracks_quantity(item.ingredient):
            visible.append(item)
    return visible


@router.get("/api/inventory", response_model=list[InventoryItemOut])
def list_inventory(
    q: str = Query(default="", max_length=100),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[dict]:
    user, membership = auth
    query = q.strip()
    if query:
        page_size = 100
        max_scan = 1000
        rank_by_target: dict[tuple[str, str], int] = {}
        matched_ingredient_ids: list[str] = []
        matched_food_ids: list[str] = []
        seen_ingredients: set[str] = set()
        seen_foods: set[str] = set()
        # Pre-check which target IDs actually have rows in this family so unstocked search
        # candidates (e.g. >100 takeout foods) cannot starve stocked inventory targets.
        family_target_rows = db.execute(
            select(
                InventoryItem.target_type,
                InventoryItem.ingredient_id,
                InventoryItem.food_id,
            )
            .where(InventoryItem.family_id == membership.family_id)
            .distinct()
        ).all()
        stocked_ingredient_ids = {
            row.ingredient_id
            for row in family_target_rows
            if row.target_type == InventoryTargetType.INGREDIENT.value and row.ingredient_id
        }
        stocked_food_ids = {
            row.food_id
            for row in family_target_rows
            if row.target_type == InventoryTargetType.FOOD.value and row.food_id
        }
        if not stocked_ingredient_ids and not stocked_food_ids:
            return []

        offset = 0
        global_rank = 0
        while offset < max_scan:
            search_result = hybrid_search(
                db,
                family_id=membership.family_id,
                user_id=user.id,
                query=query,
                scopes=["ingredient", "food"],
                limit=page_size,
                offset=offset,
            )
            page_items = search_result.items
            if not page_items:
                break
            for result_item in page_items:
                if result_item.entity_type == "ingredient":
                    if result_item.entity_id in stocked_ingredient_ids and result_item.entity_id not in seen_ingredients:
                        seen_ingredients.add(result_item.entity_id)
                        matched_ingredient_ids.append(result_item.entity_id)
                        rank_by_target[("ingredient", result_item.entity_id)] = global_rank
                elif result_item.entity_type == "food":
                    if result_item.entity_id in stocked_food_ids and result_item.entity_id not in seen_foods:
                        seen_foods.add(result_item.entity_id)
                        matched_food_ids.append(result_item.entity_id)
                        rank_by_target[("food", result_item.entity_id)] = global_rank
                global_rank += 1
            if (
                len(matched_ingredient_ids) + len(matched_food_ids) >= page_size
                or len(page_items) < page_size
                or offset + len(page_items) >= search_result.total
                or (
                    len(seen_ingredients) >= len(stocked_ingredient_ids)
                    and len(seen_foods) >= len(stocked_food_ids)
                )
            ):
                break
            offset += page_size

        if not matched_ingredient_ids and not matched_food_ids:
            return []
        target_clauses = []
        if matched_ingredient_ids:
            target_clauses.append(
                and_(
                    InventoryItem.target_type == InventoryTargetType.INGREDIENT.value,
                    InventoryItem.ingredient_id.in_(matched_ingredient_ids),
                )
            )
        if matched_food_ids:
            target_clauses.append(
                and_(
                    InventoryItem.target_type == InventoryTargetType.FOOD.value,
                    InventoryItem.food_id.in_(matched_food_ids),
                )
            )
        items = list(
            db.scalars(
                select(InventoryItem)
                .where(
                    InventoryItem.family_id == membership.family_id,
                    or_(*target_clauses),
                )
                .options(selectinload(InventoryItem.ingredient), selectinload(InventoryItem.food))
            )
        )
        items = _filter_visible_inventory_items(items, family_id=membership.family_id)
        items.sort(key=lambda item: (item.updated_at, item.id), reverse=True)
        items.sort(
            key=lambda item: rank_by_target.get(
                (
                    "food" if item.target_type == InventoryTargetType.FOOD.value else "ingredient",
                    item.food_id if item.target_type == InventoryTargetType.FOOD.value else (item.ingredient_id or ""),
                ),
                len(rank_by_target),
            )
        )
        return [serialize_inventory_item(item) for item in items]

    items = list(
        db.scalars(
            select(InventoryItem)
            .where(InventoryItem.family_id == membership.family_id)
            .options(selectinload(InventoryItem.ingredient), selectinload(InventoryItem.food))
            .order_by(InventoryItem.updated_at.desc())
        )
    )
    items = _filter_visible_inventory_items(items, family_id=membership.family_id)
    return [serialize_inventory_item(item) for item in items]


@router.post("/api/inventory", response_model=InventoryItemOut, status_code=status.HTTP_201_CREATED)
def create_inventory_item(
    payload: CreateInventoryItemRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    ingredient = db.scalar(
        select(Ingredient).where(Ingredient.family_id == membership.family_id, Ingredient.id == payload.ingredient_id)
    )
    if ingredient is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ingredient not found")
    if not tracks_quantity(ingredient):
        raise _presence_state_required_http()
    try:
        item = create_inventory_batch(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            ingredient=ingredient,
            quantity=Decimal(str(payload.quantity)) if payload.quantity is not None else None,
            unit=payload.unit,
            status=payload.status,
            purchase_date=payload.purchase_date,
            expiry_date=payload.expiry_date,
            storage_location=payload.storage_location,
            notes=payload.notes,
            low_stock_threshold=Decimal(str(payload.low_stock_threshold)),
        )
    except PresenceStateRequiredError as exc:
        raise _presence_state_required_http(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _commit_inventory_session(db)
    db.refresh(item)
    db.refresh(item, attribute_names=["ingredient"])
    return serialize_inventory_item(item)


@router.post("/api/inventory/consume", response_model=ConsumeInventoryResponse)
def consume_inventory(
    payload: ConsumeInventoryRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    ingredient = db.scalar(
        select(Ingredient).where(Ingredient.family_id == membership.family_id, Ingredient.id == payload.ingredient_id)
    )
    if ingredient is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ingredient not found")
    if not tracks_quantity(ingredient):
        raise _presence_state_required_http()

    try:
        result = consume_ingredient_inventory(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            ingredient=ingredient,
            quantity=Decimal(str(payload.quantity)) if payload.quantity is not None else None,
            unit=payload.unit,
            today=today_for_family(membership.family_id),
        )
    except PresenceStateRequiredError as exc:
        raise _presence_state_required_http(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _commit_inventory_session(db)
    return {
        "ingredient_id": ingredient.id,
        "unit": result["unit"],
        "consumed_quantity": result["quantity"],
        "affected_item_ids": result["affected_item_ids"],
    }


@router.post("/api/inventory/dispose", response_model=DisposeInventoryResponse)
def dispose_inventory(
    payload: DisposeInventoryRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        # Unlocked provisional load only to discover the parent ingredient id;
        # dispose_inventory_quantity locks Ingredient then InventoryItem.
        item = require_inventory_item(
            db,
            family_id=membership.family_id,
            inventory_item_id=payload.inventory_item_id,
            for_update=False,
        )
        if item.ingredient is None:
            db.refresh(item, attribute_names=["ingredient"])
        _reject_presence_inventory_item(item)
        result = dispose_inventory_quantity(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            item=item,
            quantity=Decimal(str(payload.quantity)) if payload.quantity is not None else None,
            unit=payload.unit,
            reason=payload.reason,
            expected_row_version=payload.expected_row_version,
        )
    except InventoryConflictError as exc:
        raise _inventory_conflict_http(exc) from exc
    except PresenceStateRequiredError as exc:
        raise _presence_state_required_http(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _commit_inventory_session(db)
    return {
        "ingredient_id": result["ingredient_id"],
        "inventory_item_id": result["inventory_item_id"],
        "unit": result["unit"],
        "disposed_quantity": result["quantity"],
        "remaining_quantity": result["remaining_quantity"],
    }


@router.post("/api/inventory/snooze-expiry-alerts", response_model=SnoozeExpiryAlertsResponse)
def snooze_inventory_expiry_alerts(
    payload: SnoozeExpiryAlertsRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    if payload.food_id is not None:
        food = db.scalar(
            select(Food).where(Food.family_id == membership.family_id, Food.id == payload.food_id)
        )
        if food is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="食物不存在或不属于当前家庭")
    else:
        ingredient = db.scalar(
            select(Ingredient).where(Ingredient.family_id == membership.family_id, Ingredient.id == payload.ingredient_id)
        )
        if ingredient is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="食材不存在或不属于当前家庭")
        if not tracks_quantity(ingredient):
            raise _presence_state_required_http()
    try:
        result = snooze_expiry_alerts(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            actor_display_name=_actor_display_name(user),
            ingredient_id=payload.ingredient_id,
            food_id=payload.food_id,
            action=payload.action,
            item_refs=payload.items,
            snoozed_until=payload.snoozed_until,
            today=today_for_family(membership.family_id),
        )
    except InventoryStaleVersionError as exc:
        raise _inventory_conflict_http(exc) from exc
    except PresenceStateRequiredError as exc:
        raise _presence_state_required_http(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _commit_inventory_session(db)
    return result


@router.patch("/api/inventory/{inventory_item_id}/expiry-date", response_model=InventoryItemOut)
def correct_inventory_item_expiry_date(
    inventory_item_id: str,
    payload: CorrectInventoryExpiryDateRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        provisional = require_inventory_item(
            db,
            family_id=membership.family_id,
            inventory_item_id=inventory_item_id,
            for_update=False,
        )
        if provisional.target_type != InventoryTargetType.FOOD.value:
            if provisional.ingredient is None and provisional.ingredient_id is not None:
                db.refresh(provisional, attribute_names=["ingredient"])
            _reject_presence_inventory_item(provisional)
        item = correct_inventory_expiry_date(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            actor_display_name=_actor_display_name(user),
            inventory_item_id=inventory_item_id,
            expiry_date=payload.expiry_date,
            expected_row_version=payload.expected_row_version,
        )
    except InventoryStaleVersionError as exc:
        raise _inventory_conflict_http(exc) from exc
    except PresenceStateRequiredError as exc:
        raise _presence_state_required_http(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _commit_inventory_session(db)
    db.refresh(item)
    db.refresh(item, attribute_names=["ingredient", "food"])
    return serialize_inventory_item(item)


@router.post("/api/inventory/dispose-expired", response_model=DisposeExpiredInventoryResponse)
def dispose_expired_inventory(
    payload: DisposeExpiredInventoryRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    if payload.food_id is not None:
        food = db.scalar(
            select(Food).where(Food.family_id == membership.family_id, Food.id == payload.food_id)
        )
        if food is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="食物不存在或不属于当前家庭")
    else:
        ingredient = db.scalar(
            select(Ingredient).where(Ingredient.family_id == membership.family_id, Ingredient.id == payload.ingredient_id)
        )
        if ingredient is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="食材不存在或不属于当前家庭")
        if not tracks_quantity(ingredient):
            raise _presence_state_required_http()
    try:
        result = dispose_expired_inventory_items(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            actor_display_name=_actor_display_name(user),
            ingredient_id=payload.ingredient_id,
            food_id=payload.food_id,
            item_refs=payload.items,
            today=today_for_family(membership.family_id),
        )
    except InventoryStaleVersionError as exc:
        raise _inventory_conflict_http(exc) from exc
    except PresenceStateRequiredError as exc:
        raise _presence_state_required_http(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _commit_inventory_session(db)
    return result
