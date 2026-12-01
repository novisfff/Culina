from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

logger = logging.getLogger(__name__)

_HELD_ADVISORY_LOCKS: ContextVar[frozenset[str]] = ContextVar(
    "_held_mysql_advisory_locks",
    default=frozenset(),
)


def _resolve_engine(bind_or_session: Any) -> Any | None:
    if isinstance(bind_or_session, Engine):
        return bind_or_session
    if isinstance(bind_or_session, Connection):
        return bind_or_session.engine

    get_bind = getattr(bind_or_session, "get_bind", None)
    if callable(get_bind):
        bind = get_bind()
        if isinstance(bind, Engine):
            return bind
        if isinstance(bind, Connection):
            return bind.engine
        if callable(getattr(bind, "connect", None)):
            return bind
        return None

    # Support duck-typed MySQL engines in unit tests.
    if callable(getattr(bind_or_session, "connect", None)):
        return bind_or_session
    return None


@contextmanager
def mysql_advisory_lock(
    bind_or_session: Any,
    *,
    lock_name: str,
    timeout_seconds: int = 30,
) -> Iterator[None]:
    """Serialize startup tasks across processes using a MySQL session advisory lock.

    Uses a dedicated connection from the engine so acquiring or releasing the lock
    never triggers ``Session``/``Connection`` autobegin or conflicts with an outer
    ``begin()`` / Alembic ``begin_transaction()``. Re-entering the same lock name
    in the same execution context is a safe no-op to avoid self-deadlock.
    """
    held = _HELD_ADVISORY_LOCKS.get()
    if lock_name in held:
        yield
        return

    engine = _resolve_engine(bind_or_session)
    dialect_name = getattr(getattr(engine, "dialect", None), "name", None)
    if engine is None or dialect_name != "mysql":
        yield
        return

    token = _HELD_ADVISORY_LOCKS.set(held | {lock_name})
    try:
        with engine.connect() as lock_connection:
            acquired = lock_connection.execute(
                text("SELECT GET_LOCK(:lock_name, :timeout_seconds)"),
                {"lock_name": lock_name, "timeout_seconds": timeout_seconds},
            ).scalar()
            if acquired != 1:
                raise RuntimeError(
                    f"Could not acquire MySQL advisory lock '{lock_name}' "
                    f"within {timeout_seconds}s (result={acquired!r})"
                )
            try:
                yield
            finally:
                try:
                    lock_connection.execute(
                        text("SELECT RELEASE_LOCK(:lock_name)"),
                        {"lock_name": lock_name},
                    )
                except Exception:
                    logger.warning(
                        "Failed to release MySQL advisory lock '%s'; lock will clear on disconnect",
                        lock_name,
                        exc_info=True,
                    )
    finally:
        _HELD_ADVISORY_LOCKS.reset(token)
