from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.enums import InventoryOperationStatus, InventoryOperationType
from app.core.utils import create_id, utcnow
from app.models.domain import InventoryOperation
from app.schemas.inventory_operations import InventoryOperationDisplaySummary
from app.services.inventory_versions import InventoryConflictError
from app.services.revert_window import DOMAIN_REVERT_WINDOW

IDEMPOTENCY_KEY_REUSED_CODE = "idempotency_key_reused"
IDEMPOTENCY_KEY_REUSED_DETAIL = "相同请求标识已用于不同内容，请使用新的请求标识"


def _idempotency_conflict() -> InventoryConflictError:
    return InventoryConflictError(
        IDEMPOTENCY_KEY_REUSED_DETAIL,
        code=IDEMPOTENCY_KEY_REUSED_CODE,
        conflicts=[],
    )


def _as_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def find_idempotent_operation(
    db: Session,
    *,
    family_id: str,
    client_request_id: str,
    request_hash: str,
    for_update: bool = False,
) -> InventoryOperation | None:
    """Return the existing family-scoped operation when the hash matches.

    Raises InventoryConflictError(code=idempotency_key_reused) when the same
    client_request_id exists with a different request_hash.
    """
    stmt = select(InventoryOperation).where(
        InventoryOperation.family_id == family_id,
        InventoryOperation.client_request_id == client_request_id,
    )
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    existing = db.scalar(stmt)
    if existing is None:
        return None
    if existing.request_hash != request_hash:
        raise _idempotency_conflict()
    return existing


def claim_inventory_operation(
    db: Session,
    *,
    family_id: str,
    actor_id: str,
    operation_type: InventoryOperationType,
    client_request_id: str,
    request_hash: str,
    summary: InventoryOperationDisplaySummary,
    applied_at: datetime | None = None,
    revertible_until: datetime | None = None,
) -> tuple[InventoryOperation, bool]:
    """Claim a unique (family_id, client_request_id) operation row.

    Returns (operation, created_by_this_request). Race-safe via begin_nested
    unique insert; same hash replays, different hash raises structured 409.
    """
    existing = find_idempotent_operation(
        db,
        family_id=family_id,
        client_request_id=client_request_id,
        request_hash=request_hash,
    )
    if existing is not None:
        return existing, False

    effective_applied_at = applied_at or utcnow()
    deadline = revertible_until or effective_applied_at + DOMAIN_REVERT_WINDOW
    if _as_aware(deadline) < _as_aware(effective_applied_at):
        raise ValueError("revertible_until 不能早于 applied_at")
    operation = InventoryOperation(
        id=create_id("inventory-operation"),
        family_id=family_id,
        operation_type=operation_type,
        status=InventoryOperationStatus.APPLIED,
        client_request_id=client_request_id,
        request_hash=request_hash,
        actor_id=actor_id,
        applied_at=effective_applied_at,
        revertible_until=deadline,
        summary_json=summary.model_dump(mode="json"),
    )

    # On transactional server dialects (e.g. MySQL) or when already inside a
    # SAVEPOINT (e.g. DraftCommitCoordinator), wrap the claim INSERT in a
    # savepoint so IntegrityError only rolls back the claim and keeps outer
    # caller transactions/savepoints intact. On a root SQLite transaction,
    # pysqlite can turn RELEASE SAVEPOINT into an outer commit if no DML
    # preceded it, so keep the claim in the root transaction instead.
    bind = db.get_bind()
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
    use_savepoint = db.in_nested_transaction() or dialect_name != "sqlite"
    try:
        if use_savepoint:
            with db.begin_nested():
                db.add(operation)
                db.flush()
        else:
            db.add(operation)
            db.flush()
    except IntegrityError:
        if not use_savepoint:
            db.rollback()
        winner = find_idempotent_operation(
            db,
            family_id=family_id,
            client_request_id=client_request_id,
            request_hash=request_hash,
            for_update=True,
        )
        if winner is None:
            raise
        return winner, False

    return operation, True

def list_family_operations(
    db: Session,
    *,
    family_id: str,
    limit: int = 20,
) -> list[InventoryOperation]:
    """Return newest-first family operations, capped by limit."""
    return list(
        db.scalars(
            select(InventoryOperation)
            .where(InventoryOperation.family_id == family_id)
            .order_by(InventoryOperation.applied_at.desc(), InventoryOperation.id.desc())
            .limit(limit)
        )
    )


def get_family_operation(
    db: Session,
    *,
    family_id: str,
    operation_id: str,
    for_update: bool = False,
) -> InventoryOperation | None:
    """Load one family-scoped operation, optionally with FOR UPDATE."""
    stmt = select(InventoryOperation).where(
        InventoryOperation.family_id == family_id,
        InventoryOperation.id == operation_id,
    )
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return db.scalar(stmt)


def get_family_operation_with_lines(
    db: Session,
    *,
    family_id: str,
    operation_id: str,
    for_update: bool = False,
) -> InventoryOperation | None:
    """Load one family-scoped operation with lines, optionally locking the parent row."""
    from sqlalchemy.orm import selectinload

    stmt = (
        select(InventoryOperation)
        .where(
            InventoryOperation.family_id == family_id,
            InventoryOperation.id == operation_id,
        )
        .options(selectinload(InventoryOperation.lines))
    )
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return db.scalar(stmt)
