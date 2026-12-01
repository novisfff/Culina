from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from minio.error import S3Error
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.advisory_lock import mysql_advisory_lock
from app.models.domain import Base, Family, User
from app.services.bootstrap import initialize_configured_admin
from app.services.media import ensure_media_bucket


class _FakeScalarResult:
    def __init__(self, value: object) -> None:
        self._value = value

    def scalar(self) -> object:
        return self._value


class _FakeMySqlEngine:
    def __init__(self, *, lock_result: object = 1) -> None:
        self.dialect = SimpleNamespace(name="mysql")
        self.lock_result = lock_result
        self.connections_opened = 0
        self.executed: list[tuple[str, dict[str, object]]] = []

    @contextmanager
    def connect(self):
        self.connections_opened += 1
        engine = self

        class _Conn:
            def execute(self, statement, params=None):
                sql = str(statement)
                engine.executed.append((sql, dict(params or {})))
                if "GET_LOCK" in sql:
                    return _FakeScalarResult(engine.lock_result)
                return _FakeScalarResult(1)

        yield _Conn()


def test_mysql_advisory_lock_acquires_reenters_and_releases_on_exception() -> None:
    engine = _FakeMySqlEngine(lock_result=1)
    session = SimpleNamespace(get_bind=lambda: engine)

    with pytest.raises(ValueError, match="boom"):
        with mysql_advisory_lock(session, lock_name="culina:test_lock", timeout_seconds=12):
            # Re-entering the same lock in the same execution context must not open
            # a second connection or self-deadlock.
            with mysql_advisory_lock(session, lock_name="culina:test_lock", timeout_seconds=12):
                raise ValueError("boom")

    assert engine.connections_opened == 1
    assert len(engine.executed) == 2
    assert "GET_LOCK" in engine.executed[0][0]
    assert engine.executed[0][1] == {"lock_name": "culina:test_lock", "timeout_seconds": 12}
    assert "RELEASE_LOCK" in engine.executed[1][0]
    assert engine.executed[1][1] == {"lock_name": "culina:test_lock"}


def test_mysql_advisory_lock_raises_when_lock_times_out() -> None:
    engine = _FakeMySqlEngine(lock_result=0)

    with pytest.raises(RuntimeError, match="culina:busy_lock"):
        with mysql_advisory_lock(engine, lock_name="culina:busy_lock", timeout_seconds=5):
            raise AssertionError("body must not run when lock acquisition fails")

    assert engine.connections_opened == 1
    assert len(engine.executed) == 1
    assert "GET_LOCK" in engine.executed[0][0]


def test_mysql_advisory_lock_is_noop_for_non_mysql_and_mock_sessions() -> None:
    sqlite_engine = create_engine("sqlite:///:memory:", future=True)
    try:
        entered = False
        with mysql_advisory_lock(sqlite_engine, lock_name="culina:noop"):
            entered = True
        assert entered is True
    finally:
        sqlite_engine.dispose()

    mock_entered = False
    with mysql_advisory_lock(SimpleNamespace(), lock_name="culina:noop"):
        mock_entered = True
    assert mock_entered is True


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
            calls = {"count": 0}
            real_has_user = lambda session: session.scalar(select(User.id).limit(1)) is not None

            def fake_has_existing_user(session) -> bool:
                calls["count"] += 1
                if calls["count"] == 1:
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
                return real_has_user(session)

            with (
                patch("app.services.bootstrap.get_settings", return_value=_admin_settings()),
                patch("app.services.bootstrap._has_existing_user", side_effect=fake_has_existing_user),
            ):
                created = initialize_configured_admin(db, commit=True)
                assert created is False

        with SessionLocal() as verify_db:
            assert verify_db.query(Family).count() == 1
            assert verify_db.query(User).count() == 1
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_initialize_configured_admin_savepoint_preserves_outer_tx_on_integrity_race() -> None:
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
            calls = {"count": 0}
            real_has_user = lambda session: session.scalar(select(User.id).limit(1)) is not None

            def fake_has_existing_user(session) -> bool:
                calls["count"] += 1
                if calls["count"] == 1:
                    # Hide the pre-seeded row on the first check to simulate a
                    # concurrent worker committing right before our flush.
                    return False
                return real_has_user(session)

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
