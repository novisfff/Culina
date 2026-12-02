from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.core.deps import get_current_auth
from app.core.utils import utcnow
from app.db.session import get_db
from app.db.transactions import commit_session
from app.models.domain import AIOperation, InventoryOperation
from app.schemas.inventory_operations import (
    InventoryOperationDetailOut,
    InventoryOperationResult,
    InventoryOperationSummaryOut,
)
from app.services.ai_operations.status import is_operation_completed
from app.services.ai_revert.coordinator import AIRevertCoordinator
from app.services.ai_revert.errors import AIRevertError
from app.services.inventory_operation_history import (
    InventoryOperationNotFoundError,
    InventoryOperationPermissionError,
    get_inventory_operation_detail,
    list_inventory_operations,
    revert_inventory_operation,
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


def _find_linked_completed_ai_operation_id(
    db: Session,
    *,
    family_id: str,
    operation_id: str,
) -> str | None:
    """Unlocked discovery of a completed AI operation owning this InventoryOperation.

    Because InventoryOperation.client_request_id == AIOperation.idempotency_key for
    AI draft commits, both lookups hit unique indexes. Delegating through
    AIRevertCoordinator preserves strict lock order:
    AITaskDraft -> AIOperation -> Membership -> InventoryOperation -> Domain.
    """
    client_request_id = db.scalar(
        select(InventoryOperation.client_request_id).where(
            InventoryOperation.family_id == family_id,
            InventoryOperation.id == operation_id,
        )
    )
    if not client_request_id or not client_request_id.startswith("ai-draft:"):
        return None
    ai_op = db.scalar(
        select(AIOperation).where(
            AIOperation.family_id == family_id,
            AIOperation.idempotency_key == client_request_id,
        )
    )
    if (
        ai_op is None
        or not is_operation_completed(ai_op.status)
        or ai_op.revert_adapter_key != "inventory.operation_ref.v1"
        or not isinstance(ai_op.revert_context_json, dict)
        or ai_op.revert_context_json.get("inventory_operation_id") != operation_id
    ):
        return None
    return ai_op.id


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
    linked_ai_op_id = _find_linked_completed_ai_operation_id(
        db,
        family_id=family_id,
        operation_id=operation_id,
    )
    if linked_ai_op_id is not None:
        try:
            AIRevertCoordinator.revert(
                db,
                family_id=family_id,
                actor_user_id=user_id,
                actor_role=user_role,
                operation_id=linked_ai_op_id,
                client_request_id=f"inventory-op-revert:{operation_id}",
                now=now,
            )
            result = revert_inventory_operation(
                db,
                family_id=family_id,
                user_id=user_id,
                user_role=user_role,
                operation_id=operation_id,
                now=now,
            )
            _commit_operation_session(db)
            return result
        except AIRevertError as exc:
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
            if exc.code != "operation_not_revertible":
                raise _http_conflict(
                    InventoryConflictError(exc.message, code=exc.code)
                ) from exc
            # Fall through to direct domain revert if AI operation state raced/became non-revertible.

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
