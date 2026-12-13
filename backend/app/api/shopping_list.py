from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from app.api.http_cache import (
    apply_private_etag_headers,
    build_not_modified_response,
    build_weak_etag,
    extract_if_none_match,
    if_none_match_matches,
)
from app.core.deps import get_current_auth
from app.db.session import get_db
from app.db.transactions import commit_session
from app.models.domain import ShoppingListItem
from app.schemas.deletion import ClearCompletedShoppingResponse
from app.schemas.shopping import CreateShoppingListItemRequest, ShoppingListItemOut, UpdateShoppingListItemRequest
from app.services.inventory_versions import STALE_INVENTORY_DETAIL, InventoryConflictError, conflict_detail
from app.services.serializers import serialize_shopping_item
from app.services.shopping_writes import (
    ShoppingItemNotFoundError,
    ShoppingTargetNotFoundError,
    ShoppingWriteValidationError,
    clear_completed_shopping_items,
    create_or_merge_shopping_item,
    delete_shopping_item as delete_shopping_item_record,
    update_shopping_item as update_shopping_item_record,
)

router = APIRouter(tags=["shopping-list"])


def _commit_shopping_session(db: Session) -> None:
    try:
        commit_session(db)
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=STALE_INVENTORY_DETAIL,
        ) from exc


def _shopping_conflict_http(exc: InventoryConflictError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=conflict_detail(exc))


def _sort_timestamp_utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.min
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


@router.get("/api/shopping-list", response_model=list[ShoppingListItemOut])
def list_shopping_items(
    request: Request,
    response: Response,
    list_status: Literal["open", "done", "all"] = Query(default="all", alias="status"),
    done_limit: int = Query(default=50, ge=0, le=200),
    done_offset: int = Query(default=0, ge=0, le=100_000),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[dict] | Response:
    _, membership = auth
    family_id = membership.family_id

    done_total = int(
        db.scalar(
            select(func.count(ShoppingListItem.id)).where(
                ShoppingListItem.family_id == family_id,
                ShoppingListItem.done.is_(True),
            )
        )
        or 0
    )

    open_items: list[ShoppingListItem] = []
    if list_status in {"open", "all"}:
        open_items = list(
            db.scalars(
                select(ShoppingListItem)
                .where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.done.is_(False),
                )
                .order_by(ShoppingListItem.updated_at.desc(), ShoppingListItem.id.desc())
            )
        )

    done_items: list[ShoppingListItem] = []
    if list_status in {"done", "all"} and done_limit > 0 and done_offset < done_total:
        done_items = list(
            db.scalars(
                select(ShoppingListItem)
                .where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.done.is_(True),
                )
                .order_by(ShoppingListItem.updated_at.desc(), ShoppingListItem.id.desc())
                .offset(done_offset)
                .limit(done_limit)
            )
        )

    if list_status == "open":
        items = open_items
        done_has_more = done_total > 0
        total_count = len(open_items)
        has_more = False
    elif list_status == "done":
        items = done_items
        done_has_more = (done_offset + len(done_items)) < done_total
        total_count = done_total
        has_more = done_has_more
    else:
        items = [*open_items, *done_items]
        items.sort(key=lambda item: (_sort_timestamp_utc(item.updated_at), item.id), reverse=True)
        done_has_more = (done_offset + len(done_items)) < done_total
        total_count = len(open_items) + done_total
        has_more = done_has_more

    pagination_headers = {
        "X-Done-Total": str(done_total),
        "X-Done-Has-More": "true" if done_has_more else "false",
        "X-Total-Count": str(total_count),
        "X-Has-More": "true" if has_more else "false",
    }
    serialized = [serialize_shopping_item(item) for item in items]
    etag = build_weak_etag(
        (
            "shopping-list-v1",
            family_id,
            list_status,
            done_limit,
            done_offset,
            pagination_headers,
            serialized,
        )
    )
    if if_none_match_matches(extract_if_none_match(request.headers), etag):
        return build_not_modified_response(etag=etag, extra_headers=pagination_headers)

    for header_name, header_value in pagination_headers.items():
        response.headers[header_name] = header_value
    apply_private_etag_headers(response, etag=etag)
    return serialized


@router.post("/api/shopping-list", response_model=ShoppingListItemOut, status_code=status.HTTP_201_CREATED)
def create_shopping_item(
    payload: CreateShoppingListItemRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    # End any read-only auth transaction so MySQL REPEATABLE READ opens its
    # snapshot AFTER parent target locking and always observes concurrent commits.
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        result = create_or_merge_shopping_item(
            db,
            family_id=family_id,
            user_id=user_id,
            payload=payload,
        )
    except ShoppingTargetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InventoryConflictError as exc:
        raise _shopping_conflict_http(exc) from exc
    except ShoppingWriteValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    _commit_shopping_session(db)
    db.refresh(result.item)
    return serialize_shopping_item(result.item)


@router.patch("/api/shopping-list/{item_id}", response_model=ShoppingListItemOut)
def update_shopping_item(
    item_id: str,
    payload: UpdateShoppingListItemRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        item = update_shopping_item_record(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            item_id=item_id,
            payload=payload,
            expected_row_version=payload.expected_row_version,
        )
    except (ShoppingItemNotFoundError, ShoppingTargetNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InventoryConflictError as exc:
        raise _shopping_conflict_http(exc) from exc
    except ShoppingWriteValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    _commit_shopping_session(db)
    db.refresh(item)
    return serialize_shopping_item(item)


@router.delete("/api/shopping-list/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_shopping_item(
    item_id: str,
    expected_row_version: int = Query(ge=1),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Response:
    user, membership = auth
    try:
        delete_shopping_item_record(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            item_id=item_id,
            expected_row_version=expected_row_version,
        )
    except ShoppingItemNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InventoryConflictError as exc:
        raise _shopping_conflict_http(exc) from exc
    _commit_shopping_session(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/api/shopping-list/clear-completed", response_model=ClearCompletedShoppingResponse)
def clear_completed_shopping(
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ClearCompletedShoppingResponse:
    user, membership = auth
    try:
        deleted_count = clear_completed_shopping_items(
            db,
            family_id=membership.family_id,
            user_id=user.id,
        )
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=STALE_INVENTORY_DETAIL,
        ) from exc
    _commit_shopping_session(db)
    return ClearCompletedShoppingResponse(deleted_count=deleted_count)
