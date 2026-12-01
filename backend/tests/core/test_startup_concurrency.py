from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from minio.error import S3Error
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.advisory_lock import (
    mysql_advisory_lock_for_session,
    mysql_advisory_lock_on_connection,
    mysql_advisory_locked_session,
)
from app.models.domain import Base, Family, User
from app.services.bootstrap import _has_existing_user, initialize_configured_admin
from app.services.media import ensure_media_bucket


class _FakeScalarResult:
    def __init__(self, value: object) -> None:
        self._value = value

    def scalar(self) -> object:
        return self._value


class _FakeMySqlConnection:
    def __init__(self, *, lock_result: object = 1, in_tx: bool = False) -> None:
        self.dialect = SimpleNamespace(name="mysql")
        self.lock_result = lock_result
        self._in_tx = in_tx
        self.events: list[tuple[str, dict[str, object]]] = []

    def in_transaction(self) -> bool:
        return self._in_tx

    def execute(self, statement, params=None):
        sql = str(statement)
        self.events.append((sql, dict(params or {})))
        self._in_tx = True
        if "GET_LOCK" in sql:
            return _FakeScalarResult(self.lock_result)
        return _FakeScalarResult(1)

    def commit(self) -> None:
        self.events.append(("COMMIT", {}))
        self._in_tx = False


class _FakeMySqlEngine:
    def __init__(self, *, lock_result: object = 1) -> None:
        self.dialect = SimpleNamespace(name="mysql")
        self.lock_result = lock_result
        self.connections_opened = 0
        self.connections: list[_FakeMySqlConnection] = []

    @contextmanager
    def connect(self):
        self.connections_opened += 1
        conn = _FakeMySqlConnection(lock_result=self.lock_result)
        self.connections.append(conn)
        yield conn


def test_mysql_advisory_lock_on_connection_uses_same_connection_commits_autobegin_and_reenters() -> None:
    conn = _FakeMySqlConnection(lock_result=1, in_tx=False)

    with pytest.raises(ValueError, match="boom"):
        with mysql_advisory_lock_on_connection(conn, lock_name="culina:test_lock", timeout_seconds=12):
            assert conn.in_transaction() is False
            # Re-entering the same lock in the same execution context is a safe no-op.
            with mysql_advisory_lock_on_connection(conn, lock_name="culina:test_lock", timeout_seconds=12):
                raise ValueError("boom")

    assert conn.in_transaction() is False
    assert [sql for sql, _ in conn.events] == [
        "SELECT GET_LOCK(:lock_name, :timeout_seconds)",
        "COMMIT",
        "SELECT RELEASE_LOCK(:lock_name)",
        "COMMIT",
    ]
    assert conn.events[0][1] == {"lock_name": "culina:test_lock", "timeout_seconds": 12}
    assert conn.events[2][1] == {"lock_name": "culina:test_lock"}


def test_mysql_advisory_lock_on_connection_preserves_existing_transaction_boundary() -> None:
    conn = _FakeMySqlConnection(lock_result=1, in_tx=True)

    with mysql_advisory_lock_on_connection(conn, lock_name="culina:in_tx_lock", timeout_seconds=5):
        assert conn.in_transaction() is True

    # Neither acquire nor release should prematurely commit a caller-managed tx.
    assert conn.in_transaction() is True
    assert [sql for sql, _ in conn.events] == [
        "SELECT GET_LOCK(:lock_name, :timeout_seconds)",
        "SELECT RELEASE_LOCK(:lock_name)",
    ]


def test_mysql_advisory_lock_on_connection_raises_and_ends_autobegin_on_timeout() -> None:
    conn = _FakeMySqlConnection(lock_result=0, in_tx=False)

    with pytest.raises(RuntimeError, match="culina:busy_lock"):
        with mysql_advisory_lock_on_connection(conn, lock_name="culina:busy_lock", timeout_seconds=5):
            raise AssertionError("body must not run when lock acquisition fails")

    assert conn.in_transaction() is False
    assert [sql for sql, _ in conn.events] == [
        "SELECT GET_LOCK(:lock_name, :timeout_seconds)",
        "COMMIT",
    ]


def test_mysql_advisory_locked_session_pins_single_connection_and_unlocks_after_close() -> None:
    engine = _FakeMySqlEngine(lock_result=1)
    timeline: list[str] = []

    class _FakeSession:
        def __init__(self, *, bind=None) -> None:
            self.bind = bind

        def __enter__(self):
            timeline.append("session:enter")
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            timeline.append("session:exit")

    class _FakeSessionFactory:
        kw = {"bind": engine}

        def __call__(self, *, bind=None):
            return _FakeSession(bind=bind)

    with mysql_advisory_locked_session(
        _FakeSessionFactory(),
        lock_name="culina:bootstrap_admin",
        timeout_seconds=10,
    ) as db:
        assert engine.connections_opened == 1
        assert db.bind is engine.connections[0]
        # Re-entering inside the pinned session must not check out a second connection.
        with mysql_advisory_lock_for_session(
            db,
            lock_name="culina:bootstrap_admin",
            timeout_seconds=10,
            will_commit=False,
        ) as inner_db:
            assert inner_db is db
            assert engine.connections_opened == 1
        assert [sql for sql, _ in engine.connections[0].events] == [
            "SELECT GET_LOCK(:lock_name, :timeout_seconds)",
            "COMMIT",
        ]
        timeline.append("work:done")

    assert timeline == ["session:enter", "work:done", "session:exit"]
    assert engine.connections_opened == 1
    assert [sql for sql, _ in engine.connections[0].events] == [
        "SELECT GET_LOCK(:lock_name, :timeout_seconds)",
        "COMMIT",
        "SELECT RELEASE_LOCK(:lock_name)",
        "COMMIT",
    ]


def test_mysql_advisory_lock_is_noop_for_non_mysql_and_mock_sessions() -> None:
    sqlite_engine = create_engine("sqlite:///:memory:", future=True)
    try:
        with sqlite_engine.connect() as conn:
            entered = False
            with mysql_advisory_lock_on_connection(conn, lock_name="culina:noop"):
                entered = True
            assert entered is True
    finally:
        sqlite_engine.dispose()

    fake_db = SimpleNamespace(name="fake")

    @contextmanager
    def _mock_factory():
        yield fake_db

    with mysql_advisory_locked_session(_mock_factory, lock_name="culina:noop") as db:
        assert db is fake_db
    with mysql_advisory_lock_for_session(fake_db, lock_name="culina:noop") as inner_db:
        assert inner_db is fake_db


def _admin_settings() -> SimpleNamespace:
    return SimpleNamespace(
        initial_admin_username="admin",
        initial_admin_password="StrongPassword123!",
        initial_admin_display_name="管理员",
        initial_admin_email="",
        initial_admin_phone="",
        initial_family_name="测试家庭",
        initial_family_motto="",
        initial_family_location="",
    )


def test_initialize_configured_admin_handles_concurrent_integrity_race_with_commit() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

    try:
        with SessionLocal() as db:
            calls: list[tuple[str | None, bool]] = []

            def fake_has_existing_user(session, *, username=None, current_read=False) -> bool:
                calls.append((username, current_read))
                if len(calls) == 1:
                    with SessionLocal() as concurrent_db:
                        concurrent_db.add(
                            Family(id="fam-winner", name="先到家庭", motto="", location="")
                        )
                        concurrent_db.add(
                            User(
                                id="user-winner",
                                username="admin",
                                display_name="先到管理员",
                                avatar_seed="先到管理员",
                                is_active=True,
                            )
                        )
                        concurrent_db.commit()
                    return False
                return _has_existing_user(session, username=username, current_read=current_read)

            with (
                patch("app.services.bootstrap.get_settings", return_value=_admin_settings()),
                patch("app.services.bootstrap._has_existing_user", side_effect=fake_has_existing_user),
            ):
                created = initialize_configured_admin(db, commit=True)
                assert created is False

            assert calls == [(None, False), ("admin", True)]

        with SessionLocal() as verify_db:
            assert verify_db.query(Family).count() == 1
            assert verify_db.query(User).count() == 1
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_initialize_configured_admin_savepoint_uses_current_read_and_preserves_outer_tx() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _disable_pysqlite_implicit_tx(dbapi_connection, _connection_record) -> None:
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _emit_explicit_begin(conn) -> None:
        conn.exec_driver_sql("BEGIN")

    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

    try:
        with SessionLocal() as db:
            calls: list[tuple[str | None, bool]] = []

            def fake_has_existing_user(session, *, username=None, current_read=False) -> bool:
                calls.append((username, current_read))
                if len(calls) == 1:
                    # Hide the pre-seeded row on the first check to simulate a
                    # concurrent worker committing right before our flush.
                    return False
                return _has_existing_user(session, username=username, current_read=current_read)

            with SessionLocal() as seed_db:
                seed_db.add(Family(id="fam-winner", name="先到家庭", motto="", location=""))
                seed_db.add(
                    User(
                        id="user-winner",
                        username="admin",
                        display_name="先到管理员",
                        avatar_seed="先到管理员",
                        is_active=True,
                    )
                )
                seed_db.commit()

            with (
                patch("app.services.bootstrap.get_settings", return_value=_admin_settings()),
                patch("app.services.bootstrap._supports_savepoint", return_value=True),
                patch("app.services.bootstrap._has_existing_user", side_effect=fake_has_existing_user),
            ):
                with db.begin():
                    created = initialize_configured_admin(db, commit=False)
                    assert created is False
                    # Outer transaction remains active and readable after savepoint rollback.
                    assert db.scalar(select(User.username).where(User.id == "user-winner")) == "admin"

            assert calls == [(None, False), ("admin", True)]

        with SessionLocal() as verify_db:
            assert verify_db.query(Family).count() == 1
            assert verify_db.query(User).count() == 1
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _s3_error(code: str) -> S3Error:
    return S3Error(
        code=code,
        message=code,
        resource="/bucket",
        request_id="req-1",
        host_id="host-1",
        response=MagicMock(),
    )


@pytest.mark.parametrize("error_code", ["BucketAlreadyOwnedByYou", "BucketAlreadyExists"])
def test_ensure_media_bucket_ignores_concurrent_bucket_creation_race(error_code: str) -> None:
    client = MagicMock()
    client.bucket_exists.return_value = False
    client.make_bucket.side_effect = _s3_error(error_code)

    with (
        patch("app.services.media.get_settings", return_value=SimpleNamespace(minio_bucket="bucket")),
        patch("app.services.media._storage_client", return_value=client),
    ):
        ensure_media_bucket()

    client.make_bucket.assert_called_once_with("bucket")
    client.delete_bucket_policy.assert_called_once_with("bucket")


def test_ensure_media_bucket_reraises_non_idempotent_make_bucket_errors() -> None:
    client = MagicMock()
    client.bucket_exists.return_value = False
    client.make_bucket.side_effect = _s3_error("AccessDenied")

    with (
        patch("app.services.media.get_settings", return_value=SimpleNamespace(minio_bucket="bucket")),
        patch("app.services.media._storage_client", return_value=client),
    ):
        with pytest.raises(S3Error):
            ensure_media_bucket()
