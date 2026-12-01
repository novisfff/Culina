from __future__ import annotations

import os
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app import models  # noqa: F401
from app.db.advisory_lock import (
    mysql_advisory_lock_on_connection,
    mysql_advisory_locked_session,
)
from app.models.domain import Base, Family, User
from app.services.bootstrap import (
    BOOTSTRAP_MYSQL_LOCK_NAME,
    initialize_configured_admin,
)


pytestmark = pytest.mark.mysql


def _require_test_mysql_url() -> str:
    url = (os.environ.get("CULINA_TEST_MYSQL_URL") or "").strip()
    if not url:
        pytest.skip("CULINA_TEST_MYSQL_URL is not set")
    parsed = urlparse(url)
    database = (parsed.path or "").lstrip("/")
    if not database or not database.endswith("_test"):
        pytest.fail("CULINA_TEST_MYSQL_URL database name must end with _test")
    return url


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


def test_mysql_single_connection_pool_bootstrap_succeeds_and_releases_lock() -> None:
    url = _require_test_mysql_url()
    admin_engine = create_engine(url, poolclass=NullPool, future=True)
    Base.metadata.drop_all(admin_engine)
    Base.metadata.create_all(admin_engine)

    # Mirror DB_POOL_SIZE=1, DB_MAX_OVERFLOW=0 to verify the advisory lock shares
    # the exact same physical connection as the bootstrap transaction.
    single_conn_engine = create_engine(
        url,
        pool_size=1,
        max_overflow=0,
        pool_timeout=5,
        future=True,
    )
    SingleSessionLocal = sessionmaker(
        bind=single_conn_engine,
        autoflush=False,
        autocommit=False,
        future=True,
    )

    try:
        with patch("app.services.bootstrap.get_settings", return_value=_admin_settings()):
            with mysql_advisory_locked_session(
                SingleSessionLocal,
                lock_name=BOOTSTRAP_MYSQL_LOCK_NAME,
                timeout_seconds=10,
            ) as db:
                with db.begin():
                    created = initialize_configured_admin(db, commit=False)
                    assert created is True
                    # While the bootstrap transaction is still uncommitted, another
                    # connection must observe the advisory lock as held.
                    with admin_engine.connect() as probe_conn:
                        assert (
                            probe_conn.execute(
                                text("SELECT GET_LOCK(:name, 0)"),
                                {"name": BOOTSTRAP_MYSQL_LOCK_NAME},
                            ).scalar()
                            == 0
                        )

        # Once the locked session exits after commit, the lock must be free.
        with admin_engine.connect() as verify_conn:
            assert (
                verify_conn.execute(
                    text("SELECT GET_LOCK(:name, 0)"),
                    {"name": BOOTSTRAP_MYSQL_LOCK_NAME},
                ).scalar()
                == 1
            )
            verify_conn.execute(
                text("SELECT RELEASE_LOCK(:name)"),
                {"name": BOOTSTRAP_MYSQL_LOCK_NAME},
            )
            verify_conn.commit()
            assert verify_conn.execute(text("SELECT COUNT(*) FROM users")).scalar() == 1
    finally:
        single_conn_engine.dispose()
        Base.metadata.drop_all(admin_engine)
        admin_engine.dispose()


def test_mysql_same_connection_lock_survives_short_wait_timeout_during_active_work() -> None:
    url = _require_test_mysql_url()
    engine = create_engine(url, poolclass=NullPool, future=True)
    lock_name = "culina:test_wait_timeout_lock"

    try:
        with engine.connect() as work_conn:
            work_conn.execute(text("SET SESSION wait_timeout = 2"))
            work_conn.commit()
            with mysql_advisory_lock_on_connection(
                work_conn,
                lock_name=lock_name,
                timeout_seconds=5,
            ):
                # Keep executing on the work connection past wait_timeout (2s) so a
                # separate idle lock connection would have been dropped by MySQL.
                for _ in range(4):
                    time.sleep(0.7)
                    assert work_conn.execute(text("SELECT 1")).scalar() == 1
                    work_conn.commit()
                    with engine.connect() as contender:
                        assert (
                            contender.execute(
                                text("SELECT GET_LOCK(:name, 0)"),
                                {"name": lock_name},
                            ).scalar()
                            == 0
                        )

        with engine.connect() as verifier:
            assert (
                verifier.execute(
                    text("SELECT GET_LOCK(:name, 0)"),
                    {"name": lock_name},
                ).scalar()
                == 1
            )
            verifier.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name})
            verifier.commit()
    finally:
        engine.dispose()


def test_mysql_repeatable_read_bootstrap_recovers_from_concurrent_username_conflict() -> None:
    url = _require_test_mysql_url()
    engine = create_engine(url, poolclass=NullPool, future=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

    try:
        with SessionLocal() as db1:
            with db1.begin():
                # Fix InnoDB REPEATABLE READ snapshot while the users table is empty.
                assert db1.scalar(select(User.id).limit(1)) is None

                # Simulate an older replica without advisory locking committing the
                # initial admin after db1 established its MVCC snapshot.
                with SessionLocal() as db2:
                    db2.add(Family(id="fam-concurrent", name="并发家庭", motto="", location=""))
                    db2.add(
                        User(
                            id="user-concurrent",
                            username="admin",
                            display_name="并发管理员",
                            avatar_seed="并发管理员",
                            is_active=True,
                        )
                    )
                    db2.commit()

                # Under REPEATABLE READ, a plain snapshot read still sees an empty
                # table, so initialize_configured_admin attempts the insert, hits
                # MySQL 1062, rolls back its savepoint, and must see the committed
                # admin via FOR SHARE / LOCK IN SHARE MODE current read.
                with patch("app.services.bootstrap.get_settings", return_value=_admin_settings()):
                    created = initialize_configured_admin(db1, commit=False)
                    assert created is False
                    # Outer transaction must remain healthy after savepoint rollback.
                    assert (
                        db1.scalar(
                            select(User.username)
                            .where(User.username == "admin")
                            .with_for_update(read=True)
                        )
                        == "admin"
                    )

        with SessionLocal() as verify_db:
            assert verify_db.query(Family).count() == 1
            assert verify_db.query(User).count() == 1
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
