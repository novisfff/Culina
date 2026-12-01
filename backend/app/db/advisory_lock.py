from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_HELD_ADVISORY_LOCKS: ContextVar[frozenset[str]] = ContextVar(
    "_held_mysql_advisory_locks",
    default=frozenset(),
)


def _dialect_name(obj: Any) -> str | None:
    return getattr(getattr(obj, "dialect", None), "name", None)


@contextmanager
def mysql_advisory_lock_on_connection(
    connection: Any,
    *,
    lock_name: str,
    timeout_seconds: int = 30,
) -> Iterator[None]:
    """Acquire and release a MySQL session advisory lock on ``connection`` itself.

    Holding the lock on the same physical connection that executes the work
    guarantees:
    - zero extra pool checkouts (safe even with ``DB_POOL_SIZE=1, DB_MAX_OVERFLOW=0``);
    - the connection stays active while migrations or startup queries run
      (cannot be dropped by MySQL ``wait_timeout`` as an idle side connection);
    - the lock is released after the work commits/rolls back and before the
      connection is returned to the pool.
    """
    held = _HELD_ADVISORY_LOCKS.get()
    if lock_name in held or _dialect_name(connection) != "mysql":
        yield
        return

    in_tx_method = getattr(connection, "in_transaction", None)
    was_in_tx = bool(in_tx_method()) if callable(in_tx_method) else False
    acquired = connection.execute(
        text("SELECT GET_LOCK(:lock_name, :timeout_seconds)"),
        {"lock_name": lock_name, "timeout_seconds": timeout_seconds},
    ).scalar()
    # End any autobegin transaction started by SELECT GET_LOCK so callers such
    # as Alembic `context.begin_transaction()` or `Session.begin()` start cleanly.
    # MySQL advisory locks are session-scoped and survive COMMIT/ROLLBACK.
    if not was_in_tx and callable(in_tx_method) and in_tx_method():
        connection.commit()
    if acquired != 1:
        raise RuntimeError(
            f"Could not acquire MySQL advisory lock '{lock_name}' "
            f"within {timeout_seconds}s (result={acquired!r})"
        )

    token = _HELD_ADVISORY_LOCKS.set(held | {lock_name})
    try:
        yield
    finally:
        _HELD_ADVISORY_LOCKS.reset(token)
        try:
            in_tx_after = bool(in_tx_method()) if callable(in_tx_method) else False
            connection.execute(
                text("SELECT RELEASE_LOCK(:lock_name)"),
                {"lock_name": lock_name},
            )
            if not in_tx_after and callable(in_tx_method) and in_tx_method():
                connection.commit()
        except Exception:
            logger.warning(
                "Failed to release MySQL advisory lock '%s'; lock will clear on disconnect",
                lock_name,
                exc_info=True,
            )


@contextmanager
def mysql_advisory_locked_session(
    session_factory: Any,
    *,
    lock_name: str,
    timeout_seconds: int = 30,
) -> Iterator[Any]:
    """Open a Session pinned to a single physical connection holding a MySQL lock.

    When ``session_factory`` is bound to a MySQL engine, checks out exactly one
    connection, acquires ``lock_name`` on it, binds the Session to that
    connection (so ``with db.begin():`` commits without returning the connection
    to the pool), and releases the lock only after the Session closes.
    """
    held = _HELD_ADVISORY_LOCKS.get()
    factory_kw = getattr(session_factory, "kw", None)
    bind = factory_kw.get("bind") if isinstance(factory_kw, dict) else None
    if (
        lock_name in held
        or bind is None
        or _dialect_name(bind) != "mysql"
        or not callable(getattr(bind, "connect", None))
    ):
        with session_factory() as db:
            yield db
        return

    with bind.connect() as connection:
        with mysql_advisory_lock_on_connection(
            connection,
            lock_name=lock_name,
            timeout_seconds=timeout_seconds,
        ):
            with session_factory(bind=connection) as db:
                yield db


@contextmanager
def mysql_advisory_lock_for_session(
    db: Any,
    *,
    lock_name: str,
    timeout_seconds: int = 30,
    will_commit: bool = False,
) -> Iterator[Any]:
    """Ensure ``lock_name`` is held on the physical connection used for ``db``.

    - If ``lock_name`` is already held in this context (e.g. via
      ``mysql_advisory_locked_session``), yields ``db`` as-is.
    - If ``will_commit`` is True and ``db`` has not checked out a connection yet
      on a pooled MySQL engine, checks out one pinned connection so the lock is
      released only after commit and before returning the connection to the pool.
    - Otherwise acquires and releases the lock directly on ``db.connection()``
      without opening a second pool connection.
    """
    held = _HELD_ADVISORY_LOCKS.get()
    if lock_name in held:
        yield db
        return

    get_bind = getattr(db, "get_bind", None)
    if not callable(get_bind):
        yield db
        return
    bind = get_bind()
    if _dialect_name(bind) != "mysql":
        yield db
        return

    in_tx = bool(db.in_transaction()) if callable(getattr(db, "in_transaction", None)) else False
    if will_commit and not in_tx:
        if isinstance(bind, Connection):
            with mysql_advisory_lock_on_connection(
                bind,
                lock_name=lock_name,
                timeout_seconds=timeout_seconds,
            ):
                yield db
            return
        if isinstance(bind, Engine) or callable(getattr(bind, "connect", None)):
            with bind.connect() as connection:
                with mysql_advisory_lock_on_connection(
                    connection,
                    lock_name=lock_name,
                    timeout_seconds=timeout_seconds,
                ):
                    with Session(
                        bind=connection,
                        autoflush=False,
                        autocommit=False,
                        future=True,
                    ) as locked_db:
                        yield locked_db
            return

    with mysql_advisory_lock_on_connection(
        db.connection(),
        lock_name=lock_name,
        timeout_seconds=timeout_seconds,
    ):
        yield db
