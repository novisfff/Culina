from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.exc import StaleDataError
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from app.core.deps import get_current_auth
from app.core.enums import IngredientQuantityTrackingMode, InventoryTargetType
from app.core.utils import utcnow
from app.db.session import get_db
from app.db.transactions import commit_session
from app.models.domain import Food, Ingredient, InventoryItem
from app.services.food_inventory import READY_LIKE_FOOD_TYPE_VALUES, is_food_stock_managed
from app.services.ingredient_inventory_state import (
    PresenceStateRequiredError,
    presence_state_required_detail,
)
from app.services.inventory_usage import inventory_has_remaining_clause, tracks_quantity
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
    correct_inventory_expiry_date_response,
    dispose_expired_inventory_items,
    snooze_expiry_alerts,
)
from app.services.inventory_operation_locking import InventoryTargetNotFoundError
from app.services.inventory_versions import STALE_INVENTORY_DETAIL, InventoryConflictError, conflict_detail

from app.services.inventory_overview import build_inventory_overview
from app.services.inventory_operations import (
    apply_inventory_quantity_operations,
    create_inventory_batch_with_ledger,
    dispose_inventory_batch_with_ledger,
)
from app.services.search.hybrid import hybrid_search as _default_hybrid_search
from app.services.serializers import serialize_inventory_item

hybrid_search = _default_hybrid_search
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

    hidden_food_ids: set[str] = set()
    for food_id, food_rows in food_rows_by_id.items():
        food = food_rows[0].food
        if (
            food is None
            or food.family_id != family_id
            or food.archived_at is not None
            or not is_food_stock_managed(food)
        ):
            hidden_food_ids.add(food_id)

    visible: list[InventoryItem] = []
    for item in items:
        if item.family_id != family_id:
            continue
        if item.target_type == InventoryTargetType.FOOD.value:
            if not item.food_id or item.food_id in hidden_food_ids:
                continue
            visible.append(item)
            continue
        if item.ingredient_id is None:
            continue
        if item.ingredient is not None and (
            item.ingredient.family_id != family_id or item.ingredient.archived_at is not None
        ):
            continue
        if item.ingredient is None or tracks_quantity(item.ingredient):
            visible.append(item)
    return visible


def _visible_inventory_filters(*, family_id: str, include_exhausted: bool) -> list:
    filters: list = [
        InventoryItem.family_id == family_id,
        or_(
            and_(
                InventoryItem.target_type == InventoryTargetType.FOOD.value,
                InventoryItem.food_id.is_not(None),
                Food.id.is_not(None),
                Food.family_id == family_id,
                Food.archived_at.is_(None),
                Food.type.in_(READY_LIKE_FOOD_TYPE_VALUES),
            ),
            and_(
                InventoryItem.target_type != InventoryTargetType.FOOD.value,
                InventoryItem.ingredient_id.is_not(None),
                or_(
                    Ingredient.id.is_(None),
                    and_(
                        Ingredient.family_id == family_id,
                        Ingredient.archived_at.is_(None),
                        Ingredient.quantity_tracking_mode != IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                    ),
                ),
            ),
        ),
    ]
    if not include_exhausted:
        filters.append(inventory_has_remaining_clause())
    return filters


def _set_inventory_pagination_headers(
    response: Response,
    *,
    total: int,
    offset: int,
    page_size: int,
    limit: int | None,
) -> None:
    has_more = limit is not None and (offset + page_size) < total
    response.headers["X-Total-Count"] = str(total)
    response.headers["X-Has-More"] = "true" if has_more else "false"


@router.get("/api/inventory", response_model=list[InventoryItemOut])
def list_inventory(
    response: Response,
    q: str = Query(default="", max_length=100),
    include_exhausted: bool = Query(default=False),
    limit: int | None = Query(default=None, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=100_000),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[dict]:
    user, membership = auth
    family_id = membership.family_id
    filters = _visible_inventory_filters(
        family_id=family_id,
        include_exhausted=include_exhausted,
    )
    query = q.strip()
    if not query:
        total = int(
            db.scalar(
                select(func.count(InventoryItem.id))
                .select_from(InventoryItem)
                .outerjoin(Ingredient, Ingredient.id == InventoryItem.ingredient_id)
                .outerjoin(Food, Food.id == InventoryItem.food_id)
                .where(*filters)
            )
            or 0
        )
        if offset >= total:
            _set_inventory_pagination_headers(
                response,
                total=total,
                offset=offset,
                page_size=0,
                limit=limit,
            )
            return []
        statement = (
            select(InventoryItem)
            .outerjoin(Ingredient, Ingredient.id == InventoryItem.ingredient_id)
            .outerjoin(Food, Food.id == InventoryItem.food_id)
            .where(*filters)
            .options(selectinload(InventoryItem.ingredient), selectinload(InventoryItem.food))
            .order_by(InventoryItem.updated_at.desc(), InventoryItem.id.desc())
        )
        if offset > 0:
            statement = statement.offset(offset)
        if limit is not None:
            statement = statement.limit(limit)
        page_items = _filter_visible_inventory_items(list(db.scalars(statement)), family_id=family_id)
        _set_inventory_pagination_headers(
            response,
            total=total,
            offset=offset,
            page_size=len(page_items),
            limit=limit,
        )
        return [serialize_inventory_item(item) for item in page_items]

    target_rows = db.execute(
        select(
            InventoryItem.target_type,
            InventoryItem.ingredient_id,
            InventoryItem.food_id,
        )
        .distinct()
        .select_from(InventoryItem)
        .outerjoin(Ingredient, Ingredient.id == InventoryItem.ingredient_id)
        .outerjoin(Food, Food.id == InventoryItem.food_id)
        .where(*filters)
    ).all()
    if not target_rows:
        _set_inventory_pagination_headers(response, total=0, offset=offset, page_size=0, limit=limit)
        return []

    visible_ingredient_ids = {
        ingredient_id
        for target_type, ingredient_id, _food_id in target_rows
        if target_type == InventoryTargetType.INGREDIENT.value and ingredient_id
    }
    visible_food_ids = {
        food_id
        for target_type, _ingredient_id, food_id in target_rows
        if target_type == InventoryTargetType.FOOD.value and food_id
    }
    allowed_entity_ids_by_scope = {
        scope: ids
        for scope, ids in (
            ("ingredient", visible_ingredient_ids),
            ("food", visible_food_ids),
        )
        if ids
    }
    if not allowed_entity_ids_by_scope:
        _set_inventory_pagination_headers(response, total=0, offset=offset, page_size=0, limit=limit)
        return []

    search_limit = max(100, len(visible_ingredient_ids) + len(visible_food_ids))
    if hybrid_search is _default_hybrid_search:
        search_result = hybrid_search(
            db,
            family_id=family_id,
            user_id=user.id,
            query=query,
            scopes=["ingredient", "food"],
            limit=search_limit,
            offset=0,
            allowed_entity_ids_by_scope=allowed_entity_ids_by_scope,
            max_recall_limit=None,
        )
    else:
        search_result = hybrid_search(
            db,
            family_id=family_id,
            user_id=user.id,
            query=query,
            scopes=["ingredient", "food"],
            limit=search_limit,
            offset=0,
        )

    rank_by_target: dict[tuple[str, str], int] = {}
    for rank, result_item in enumerate(search_result.items):
        allowed_ids = allowed_entity_ids_by_scope.get(result_item.entity_type)
        if not allowed_ids or result_item.entity_id not in allowed_ids:
            continue
        key = (result_item.entity_type, result_item.entity_id)
        if key not in rank_by_target:
            rank_by_target[key] = rank

    if not rank_by_target:
        _set_inventory_pagination_headers(response, total=0, offset=offset, page_size=0, limit=limit)
        return []

    matched_ingredient_ids = [
        entity_id for scope, entity_id in rank_by_target if scope == "ingredient"
    ]
    matched_food_ids = [
        entity_id for scope, entity_id in rank_by_target if scope == "food"
    ]
    candidate_filters = list(filters)
    if len(matched_ingredient_ids) + len(matched_food_ids) <= 500:
        target_clauses = []
        if matched_ingredient_ids:
            target_clauses.append(
                and_(
                    InventoryItem.target_type != InventoryTargetType.FOOD.value,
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
        if target_clauses:
            candidate_filters.append(or_(*target_clauses))

    candidate_rows = db.execute(
        select(
            InventoryItem.id,
            InventoryItem.target_type,
            InventoryItem.ingredient_id,
            InventoryItem.food_id,
        )
        .select_from(InventoryItem)
        .outerjoin(Ingredient, Ingredient.id == InventoryItem.ingredient_id)
        .outerjoin(Food, Food.id == InventoryItem.food_id)
        .where(*candidate_filters)
        .order_by(InventoryItem.updated_at.desc(), InventoryItem.id.desc())
    ).all()
    ranked_ids = [
        (rank, item_id)
        for item_id, target_type, ingredient_id, food_id in candidate_rows
        if (
            rank := rank_by_target.get(
                (
                    "food" if target_type == InventoryTargetType.FOOD.value else "ingredient",
                    food_id if target_type == InventoryTargetType.FOOD.value else (ingredient_id or ""),
                )
            )
        )
        is not None
    ]
    # Stable sort preserves the SQL (updated_at DESC, id DESC) tie-breaker within equal search rank.
    ranked_ids.sort(key=lambda entry: entry[0])
    total = len(ranked_ids)
    page_entries = ranked_ids[offset : offset + limit] if limit is not None else ranked_ids[offset:]
    if not page_entries:
        _set_inventory_pagination_headers(
            response,
            total=total,
            offset=offset,
            page_size=0,
            limit=limit,
        )
        return []

    page_ids = [item_id for _, item_id in page_entries]
    loaded_by_id = {
        item.id: item
        for item in _filter_visible_inventory_items(
            list(
                db.scalars(
                    select(InventoryItem)
                    .where(
                        InventoryItem.family_id == family_id,
                        InventoryItem.id.in_(page_ids),
                    )
                    .options(selectinload(InventoryItem.ingredient), selectinload(InventoryItem.food))
                )
            ),
            family_id=family_id,
        )
    }
    paged_items = [loaded_by_id[item_id] for item_id in page_ids if item_id in loaded_by_id]
    _set_inventory_pagination_headers(
        response,
        total=total,
        offset=offset,
        page_size=len(paged_items),
        limit=limit,
    )
    return [serialize_inventory_item(item) for item in paged_items]


def _reset_readonly_transaction(db: Session) -> None:
    """Close get_current_auth's read-only transaction so MySQL REPEATABLE READ starts fresh."""
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()


@router.post("/api/inventory", response_model=InventoryItemOut, status_code=status.HTTP_201_CREATED)
def create_inventory_item(
    payload: CreateInventoryItemRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    _reset_readonly_transaction(db)
    try:
        response_payload, _ledger = create_inventory_batch_with_ledger(
            db,
            family_id=family_id,
            user_id=user_id,
            ingredient_id=payload.ingredient_id,
            quantity=Decimal(str(payload.quantity)) if payload.quantity is not None else None,
            unit=payload.unit,
            status=payload.status,
            purchase_date=payload.purchase_date,
            expiry_date=payload.expiry_date,
            storage_location=payload.storage_location,
            notes=payload.notes,
            low_stock_threshold=Decimal(str(payload.low_stock_threshold)),
            client_request_id=payload.client_request_id,
            now=utcnow(),
        )
    except InventoryTargetNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ingredient not found") from exc
    except InventoryConflictError as exc:
        db.rollback()
        raise _inventory_conflict_http(exc) from exc
    except PresenceStateRequiredError as exc:
        db.rollback()
        raise _presence_state_required_http(exc) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _commit_inventory_session(db)
    return response_payload


@router.post("/api/inventory/consume", response_model=ConsumeInventoryResponse)
def consume_inventory(
    payload: ConsumeInventoryRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    _reset_readonly_transaction(db)
    effective_request_id = payload.client_request_id or f"rest-consume-{uuid4().hex}"
    try:
        ledger = apply_inventory_quantity_operations(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            operations=[
                {
                    "operation_type": "consume",
                    "ingredient_id": payload.ingredient_id,
                    "inventory_item_id": None,
                    "quantity": Decimal(str(payload.quantity)) if payload.quantity is not None else None,
                    "unit": payload.unit,
                    "allow_default_unit_fallback": False,
                    "today": today_for_family(family_id),
                }
            ],
            client_request_id=effective_request_id,
            now=utcnow(),
            reject_reverted_replay=True,
        )
    except InventoryTargetNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ingredient not found") from exc
    except InventoryConflictError as exc:
        db.rollback()
        raise _inventory_conflict_http(exc) from exc
    except PresenceStateRequiredError as exc:
        db.rollback()
        raise _presence_state_required_http(exc) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _commit_inventory_session(db)
    result_ops = ((ledger.summary_json or {}).get("result_payload") or {}).get("operations") or []
    result = result_ops[0]
    return {
        "ingredient_id": result["ingredient_id"],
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
    user_id = user.id
    family_id = membership.family_id
    _reset_readonly_transaction(db)
    try:
        result, _ledger = dispose_inventory_batch_with_ledger(
            db,
            family_id=family_id,
            user_id=user_id,
            inventory_item_id=payload.inventory_item_id,
            expected_row_version=payload.expected_row_version,
            quantity=Decimal(str(payload.quantity)) if payload.quantity is not None else None,
            unit=payload.unit,
            reason=payload.reason,
            client_request_id=payload.client_request_id,
            now=utcnow(),
        )
    except InventoryTargetNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="库存批次不存在或不属于当前家庭") from exc
    except InventoryConflictError as exc:
        db.rollback()
        raise _inventory_conflict_http(exc) from exc
    except PresenceStateRequiredError as exc:
        db.rollback()
        raise _presence_state_required_http(exc) from exc
    except ValueError as exc:
        db.rollback()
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
    user_id = user.id
    family_id = membership.family_id
    actor_name = _actor_display_name(user)
    _reset_readonly_transaction(db)
    try:
        response_payload = correct_inventory_expiry_date_response(
            db,
            family_id=family_id,
            user_id=user_id,
            actor_display_name=actor_name,
            inventory_item_id=inventory_item_id,
            expiry_date=payload.expiry_date,
            expected_row_version=payload.expected_row_version,
            client_request_id=payload.client_request_id,
            now=utcnow(),
        )
    except InventoryStaleVersionError as exc:
        db.rollback()
        raise _inventory_conflict_http(exc) from exc
    except PresenceStateRequiredError as exc:
        db.rollback()
        raise _presence_state_required_http(exc) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _commit_inventory_session(db)
    return response_payload


@router.post("/api/inventory/dispose-expired", response_model=DisposeExpiredInventoryResponse)
def dispose_expired_inventory(
    payload: DisposeExpiredInventoryRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    actor_name = _actor_display_name(user)
    _reset_readonly_transaction(db)
    try:
        result = dispose_expired_inventory_items(
            db,
            family_id=family_id,
            user_id=user_id,
            actor_display_name=actor_name,
            ingredient_id=payload.ingredient_id,
            food_id=payload.food_id,
            item_refs=payload.items,
            today=today_for_family(family_id),
            client_request_id=payload.client_request_id,
            now=utcnow(),
        )
    except InventoryStaleVersionError as exc:
        db.rollback()
        raise _inventory_conflict_http(exc) from exc
    except PresenceStateRequiredError as exc:
        db.rollback()
        raise _presence_state_required_http(exc) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _commit_inventory_session(db)
    return result
