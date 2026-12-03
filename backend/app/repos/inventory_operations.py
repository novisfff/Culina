from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone

from sqlalchemy import inspect as sa_inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.core.enums import InventoryOperationStatus, InventoryOperationType
from app.core.utils import create_id, utcnow
from app.models.domain import InventoryOperation, InventoryOperationLine
from app.schemas.inventory_operations import InventoryOperationDisplaySummary
from app.services.inventory_operation_locking import probe_committed_mysql_ids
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
    for_share: bool = False,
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
    elif for_share:
        stmt = stmt.with_for_update(read=True).execution_options(populate_existing=True)
    existing = db.scalar(stmt)
    if existing is None:
        return None
    if existing.request_hash != request_hash:
        raise _idempotency_conflict()
    return existing


def _refresh_operation_for_share(
    db: Session,
    *,
    family_id: str,
    operation_id: str,
    request_hash: str,
) -> InventoryOperation | None:
    """Refresh an already-discovered PK row via FOR SHARE current read (no gap lock)."""
    refreshed = db.scalar(
        select(InventoryOperation)
        .where(
            InventoryOperation.family_id == family_id,
            InventoryOperation.id == operation_id,
        )
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    )
    if refreshed is None:
        return None
    if refreshed.request_hash != request_hash:
        raise _idempotency_conflict()
    return refreshed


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

    Returns (operation, created_by_this_request). Same hash replays; different
    hash raises structured 409.
    """
    existing = find_idempotent_operation(
        db,
        family_id=family_id,
        client_request_id=client_request_id,
        request_hash=request_hash,
    )
    if existing is not None:
        refreshed = _refresh_operation_for_share(
            db,
            family_id=family_id,
            operation_id=existing.id,
            request_hash=request_hash,
        )
        if refreshed is not None:
            return refreshed, False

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

    # Only use an inner SAVEPOINT when the caller is ALREADY inside one (e.g.
    # DraftCommitCoordinator). On root transactions (REST paths), claim is the
    # first write: keeping it in the root transaction guarantees (1) SQLite
    # rollbacks never leak committed rows from RELEASE SAVEPOINT, and (2) MySQL
    # IntegrityError rollbacks release duplicate-key S-locks and refresh the
    # REPEATABLE READ snapshot so concurrent replays see the winner and its
    # lines without S->X upgrade deadlocks.
    inside_savepoint = db.in_nested_transaction()
    try:
        if inside_savepoint:
            with db.begin_nested():
                db.add(operation)
                db.flush()
        else:
            db.add(operation)
            db.flush()
    except IntegrityError:
        if not inside_savepoint:
            db.rollback()
        # Use FOR SHARE (not FOR UPDATE) when staying inside an outer savepoint
        # so multiple concurrent duplicate-key waiters never deadlock upgrading
        # their InnoDB duplicate-key S-locks to X-locks, while still performing
        # a MySQL current read of the committed winner.
        winner = find_idempotent_operation(
            db,
            family_id=family_id,
            client_request_id=client_request_id,
            request_hash=request_hash,
            for_share=inside_savepoint,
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


def _is_mysql_session(db: Session) -> bool:
    bind = db.get_bind()
    dialect = getattr(getattr(bind, "engine", bind), "dialect", None)
    return getattr(dialect, "name", None) == "mysql"


def _session_uncommitted_line_ids(db: Session, operation_id: str) -> list[str]:
    ids: list[str] = []
    seen: set[int] = set()
    for obj in (*db.new, *db.dirty):
        if not isinstance(obj, InventoryOperationLine) or id(obj) in seen:
            continue
        seen.add(id(obj))
        state = sa_inspect(obj)
        # Never touch expired attributes: triggering an unlocked lazy SELECT on
        # MySQL REPEATABLE READ would open an MVCC Read View before parent locks.
        if state.expired:
            continue
        obj_dict = state.dict
        if obj_dict.get("operation_id") == operation_id and obj_dict.get("id"):
            ids.append(str(obj_dict["id"]))
    return ids


def get_family_operation_with_lines(
    db: Session,
    *,
    family_id: str,
    operation_id: str,
    for_update: bool = False,
    for_share: bool = False,
    known_line_ids: Sequence[str] | None = None,
) -> InventoryOperation | None:
    """Load one family-scoped operation with lines, using current reads when locking.

    Under MySQL REPEATABLE READ, selectinload() emits an unlocked snapshot SELECT
    for child lines that can miss rows committed after the outer Read View opened,
    while a secondary-index range FOR SHARE on (operation_id, sequence) acquires
    InnoDB next-key/gap locks that can deadlock with concurrent line inserts.
    On MySQL, probe committed line PKs (or use caller-provided immutable PKs) and
    lock only exact PKs via FORCE INDEX (PRIMARY).
    """
    if for_update or for_share:
        stmt = (
            select(InventoryOperation)
            .with_hint(InventoryOperation, "FORCE INDEX (PRIMARY)", "mysql")
            .where(
                InventoryOperation.family_id == family_id,
                InventoryOperation.id == operation_id,
            )
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        else:
            stmt = stmt.with_for_update(read=True).execution_options(populate_existing=True)
        operation = db.scalar(stmt)
        if operation is None:
            return None
        if _is_mysql_session(db):
            if known_line_ids is not None:
                candidate_ids = sorted(
                    {
                        *(str(lid) for lid in known_line_ids if lid),
                        *_session_uncommitted_line_ids(db, operation.id),
                    }
                )
                probed_ok = True
            else:
                probed_ok, probed_ids = probe_committed_mysql_ids(
                    db,
                    select(InventoryOperationLine.id).where(
                        InventoryOperationLine.operation_id == operation.id
                    ),
                )
                candidate_ids = sorted(
                    {
                        *probed_ids,
                        *_session_uncommitted_line_ids(db, operation.id),
                    }
                )
            if probed_ok:
                if candidate_ids:
                    lines = list(
                        db.scalars(
                            select(InventoryOperationLine)
                            .with_hint(InventoryOperationLine, "FORCE INDEX (PRIMARY)", "mysql")
                            .where(
                                InventoryOperationLine.id.in_(candidate_ids),
                                InventoryOperationLine.operation_id == operation.id,
                            )
                            .order_by(InventoryOperationLine.id.asc())
                            .with_for_update(read=True)
                            .execution_options(populate_existing=True)
                        )
                    )
                    lines.sort(key=lambda item: (item.sequence, item.id))
                else:
                    lines = []
            else:
                lines = list(
                    db.scalars(
                        select(InventoryOperationLine)
                        .where(InventoryOperationLine.operation_id == operation.id)
                        .order_by(InventoryOperationLine.sequence.asc(), InventoryOperationLine.id.asc())
                        .with_for_update(read=True)
                        .execution_options(populate_existing=True)
                    )
                )
        else:
            lines = list(
                db.scalars(
                    select(InventoryOperationLine)
                    .where(InventoryOperationLine.operation_id == operation.id)
                    .order_by(InventoryOperationLine.sequence.asc(), InventoryOperationLine.id.asc())
                    .with_for_update(read=True)
                    .execution_options(populate_existing=True)
                )
            )
        set_committed_value(operation, "lines", lines)
        return operation

    from sqlalchemy.orm import selectinload

    stmt = (
        select(InventoryOperation)
        .where(
            InventoryOperation.family_id == family_id,
            InventoryOperation.id == operation_id,
        )
        .options(selectinload(InventoryOperation.lines))
    )
    return db.scalar(stmt)
