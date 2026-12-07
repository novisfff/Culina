from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.core.deps import get_current_auth
from app.core.enums import InventoryOperationType
from app.core.utils import utcnow
from app.db.session import get_db
from app.db.transactions import commit_session
from app.models.domain import AIOperation, InventoryOperation
from app.repos.inventory_operations import get_family_operation_with_lines
from app.schemas.inventory_operations import (
    InventoryOperationDetailOut,
    InventoryOperationResult,
    InventoryOperationSummaryOut,
)
from app.services.ai_revert.coordinator import AIRevertCoordinator
from app.services.ai_revert.errors import AIRevertError
from app.services.inventory_operation_history import (
    InventoryOperationNotFoundError,
    InventoryOperationPermissionError,
    get_inventory_operation_detail,
    list_inventory_operations,
    operation_has_retired_legacy_food_stock_line,
    revert_inventory_operation,
    serialize_inventory_operation_result,
)
from app.services.inventory_versions import STALE_INVENTORY_DETAIL, InventoryConflictError, conflict_detail

router = APIRouter(tags=["inventory-operations"])


def _commit_operation_session(db: Session) -> None:
    try:
        commit_session(db)
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=STALE_INVENTORY_DETAIL,
        ) from exc


def _http_conflict(exc: InventoryConflictError) -> HTTPException:
    detail = conflict_detail(exc)
    if isinstance(detail, str):
        payload = {
            "code": exc.code,
            "message": detail,
            "conflicts": list(exc.conflicts or []),
            "field_errors": [],
        }
    else:
        payload = {
            "code": detail.get("code", exc.code),
            "message": detail.get("message", exc.message),
            "conflicts": detail.get("conflicts", list(exc.conflicts or [])),
            "field_errors": detail.get("field_errors", []),
        }
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=payload)


@router.get("/api/inventory/operations", response_model=list[InventoryOperationSummaryOut])
def get_inventory_operations(
    limit: int = Query(default=20, ge=1, le=50),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[InventoryOperationSummaryOut]:
    user, membership = auth
    try:
        return list_inventory_operations(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            user_role=membership.role,
            now=utcnow(),
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.get("/api/inventory/operations/{operation_id}", response_model=InventoryOperationDetailOut)
def get_inventory_operation(
    operation_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> InventoryOperationDetailOut:
    user, membership = auth
    try:
        return get_inventory_operation_detail(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            user_role=membership.role,
            operation_id=operation_id,
            now=utcnow(),
        )
    except InventoryOperationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@dataclass(frozen=True, slots=True)
class _LinkedAIOperationRef:
    id: str
    status: str
    revert_blocked_code: str | None
    revert_request_id: str | None


def _context_owns_inventory_operation(revert_context_json: object, operation_id: str) -> bool:
    return (
        isinstance(revert_context_json, dict)
        and revert_context_json.get("inventory_operation_id") == operation_id
    )


def _find_linked_ai_operation(
    db: Session,
    *,
    family_id: str,
    operation_id: str,
) -> _LinkedAIOperationRef | None:
    """Unlocked discovery of any AI operation owning this InventoryOperation.

    Matches both direct inventory commits (idempotency_key == client_request_id)
    and legacy AI inventory intake commits (client_request_id == 'ai-inventory-intake-*')
    as well as already-reverted or permanently blocked AI operations so REST
    inventory revert can never bypass AIRevertCoordinator or diverge ledgers.
    Uses lightweight scalar projection + aligned time windows to avoid scanning
    historical big-JSON columns on non-AI manual reverts.
    """
    op_meta = db.execute(
        select(
            InventoryOperation.client_request_id,
            InventoryOperation.applied_at,
            InventoryOperation.revertible_until,
        ).where(
            InventoryOperation.family_id == family_id,
            InventoryOperation.id == operation_id,
        )
    ).first()
    if op_meta is None:
        return None
    client_request_id, applied_at, revertible_until = op_meta
    if client_request_id:
        fast = db.execute(
            select(
                AIOperation.id,
                AIOperation.status,
                AIOperation.revert_blocked_code,
                AIOperation.revert_request_id,
                AIOperation.revert_adapter_key,
                AIOperation.revert_context_json,
            ).where(
                AIOperation.family_id == family_id,
                AIOperation.idempotency_key == client_request_id,
            )
        ).first()
        if (
            fast is not None
            and fast.revert_adapter_key == "inventory.operation_ref.v1"
            and _context_owns_inventory_operation(fast.revert_context_json, operation_id)
        ):
            return _LinkedAIOperationRef(
                id=fast.id,
                status=fast.status,
                revert_blocked_code=fast.revert_blocked_code,
                revert_request_id=fast.revert_request_id,
            )

    time_filters = []
    if revertible_until is not None:
        time_filters.append(
            AIOperation.revertible_until.between(
                revertible_until - timedelta(seconds=5),
                revertible_until + timedelta(seconds=5),
            )
        )
    if applied_at is not None:
        time_filters.append(
            AIOperation.completed_at.between(
                applied_at - timedelta(minutes=10),
                applied_at + timedelta(minutes=10),
            )
        )
    fallback_stmt = (
        select(
            AIOperation.id,
            AIOperation.status,
            AIOperation.revert_blocked_code,
            AIOperation.revert_request_id,
            AIOperation.revert_context_json,
        )
        .where(
            AIOperation.family_id == family_id,
            AIOperation.revert_adapter_key == "inventory.operation_ref.v1",
            *([or_(*time_filters)] if time_filters else []),
        )
        .order_by(AIOperation.created_at.desc(), AIOperation.id.desc())
    )
    for row in db.execute(fallback_stmt):
        if _context_owns_inventory_operation(row.revert_context_json, operation_id):
            return _LinkedAIOperationRef(
                id=row.id,
                status=row.status,
                revert_blocked_code=row.revert_blocked_code,
                revert_request_id=row.revert_request_id,
            )
    return None


def _raise_mapped_ai_revert_error(db: Session, exc: AIRevertError) -> None:
    if exc.permanent_block:
        _commit_operation_session(db)
        raise _http_conflict(
            InventoryConflictError(
                exc.message,
                code="operation_modified_after_apply",
            )
        ) from exc
    db.rollback()
    if exc.code == "revert_forbidden":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="只有操作者或家庭管理员可以撤销",
        ) from exc
    if exc.code == "revert_expired":
        raise _http_conflict(
            InventoryConflictError("撤销时限已过，无法撤销", code="operation_expired")
        ) from exc
    raise _http_conflict(
        InventoryConflictError(exc.message, code=exc.code)
    ) from exc


@router.post("/api/inventory/operations/{operation_id}/revert", response_model=InventoryOperationResult)
def post_inventory_operation_revert(
    operation_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> InventoryOperationResult:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    user_role = membership.role
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    now = utcnow()
    op_type = db.scalar(
        select(InventoryOperation.operation_type).where(
            InventoryOperation.family_id == family_id,
            InventoryOperation.id == operation_id,
        )
    )
    linked_ai_op = (
        None
        if op_type == InventoryOperationType.RECIPE_COOK
        else _find_linked_ai_operation(
            db,
            family_id=family_id,
            operation_id=operation_id,
        )
    )
    if linked_ai_op is not None:
        linked_ai_op_id = linked_ai_op.id
        revert_request_id = (
            linked_ai_op.revert_request_id
            if (linked_ai_op.status == "reverted" or linked_ai_op.revert_blocked_code)
            and linked_ai_op.revert_request_id
            else f"inventory-op-revert:{operation_id}"
        )
        # Clear unlocked discovery snapshot before AIRevertCoordinator locks in canonical order.
        if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
            db.rollback()
        try:
            AIRevertCoordinator.revert(
                db,
                family_id=family_id,
                actor_user_id=user_id,
                actor_role=user_role,
                operation_id=linked_ai_op_id,
                client_request_id=revert_request_id,
                now=now,
            )
        except AIRevertError as exc:
            # Handle race where /api/ai/operations/{id}/revert concurrently completed
            # the revert with a different revert_request_id: replay via AIRevertCoordinator
            # (which still enforces actor authorization) rather than falling through.
            if exc.code == "operation_not_revertible" and not exc.permanent_block:
                db.rollback()
                latest_ai_op = db.scalar(
                    select(AIOperation).where(
                        AIOperation.family_id == family_id,
                        AIOperation.id == linked_ai_op_id,
                    )
                )
                if (
                    latest_ai_op is not None
                    and latest_ai_op.status == "reverted"
                    and not latest_ai_op.revert_blocked_code
                    and latest_ai_op.revert_request_id
                    and latest_ai_op.revert_request_id != revert_request_id
                ):
                    latest_req_id = latest_ai_op.revert_request_id
                    db.rollback()
                    try:
                        AIRevertCoordinator.revert(
                            db,
                            family_id=family_id,
                            actor_user_id=user_id,
                            actor_role=user_role,
                            operation_id=linked_ai_op_id,
                            client_request_id=latest_req_id,
                            now=now,
                        )
                    except AIRevertError as retry_exc:
                        _raise_mapped_ai_revert_error(db, retry_exc)
                else:
                    _raise_mapped_ai_revert_error(db, exc)
            else:
                _raise_mapped_ai_revert_error(db, exc)

        _commit_operation_session(db)
        reloaded = get_family_operation_with_lines(
            db,
            family_id=family_id,
            operation_id=operation_id,
            for_update=False,
        )
        if reloaded is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="库存操作不存在")
        return serialize_inventory_operation_result(
            reloaded,
            user_id=user_id,
            user_role=user_role,
            now=now,
            has_retired_legacy_food_stock=operation_has_retired_legacy_food_stock_line(reloaded.lines),
        )

    try:
        result = revert_inventory_operation(
            db,
            family_id=family_id,
            user_id=user_id,
            user_role=user_role,
            operation_id=operation_id,
            now=now,
        )
    except InventoryOperationNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InventoryOperationPermissionError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except InventoryConflictError as exc:
        db.rollback()
        raise _http_conflict(exc) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    _commit_operation_session(db)
    return result
