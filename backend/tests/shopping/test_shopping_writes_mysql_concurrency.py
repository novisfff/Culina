from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.enums import (
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    MembershipStatus,
    UserRole,
)
from app.models.domain import Base, Family, Ingredient, Membership, ShoppingListItem, User
from app.schemas.shopping import CreateShoppingListItemRequest
from app.services.shopping_writes import create_or_merge_shopping_item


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


def _run_barriered(
    workers: list[Callable[[], Any]],
    *,
    timeout: float = 25.0,
) -> list[Any]:
    barrier = threading.Barrier(len(workers), timeout=timeout)
    results: list[Any] = [None] * len(workers)
    errors: list[BaseException] = []

    def _wrap(index: int, worker: Callable[[], Any]) -> None:
        try:
            barrier.wait(timeout=timeout)
            results[index] = worker()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=_wrap, args=(index, worker), daemon=True)
        for index, worker in enumerate(workers)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=timeout + 5)
        if thread.is_alive():
            pytest.fail("barriered concurrency worker hung / deadlocked")
    if errors:
        raise errors[0]
    return results


def _ensure_test_mysql_database(url: str) -> None:
    parsed = make_url(url)
    database = parsed.database
    assert database is not None and "`" not in database
    admin_url = URL.create(
        drivername=parsed.drivername,
        username=parsed.username,
        password=parsed.password,
        host=parsed.host,
        port=parsed.port,
        database=None,
        query=parsed.query,
    )
    admin_engine = create_engine(
        admin_url,
        poolclass=NullPool,
        isolation_level="AUTOCOMMIT",
        future=True,
    )
    try:
        with admin_engine.connect() as connection:
            connection.execute(
                text(
                    f"CREATE DATABASE IF NOT EXISTS `{database}` "
                    "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            )
    finally:
        admin_engine.dispose()


@pytest.fixture()
def mysql_shopping_context() -> Iterator[dict[str, Any]]:
    url = _require_test_mysql_url()
    _ensure_test_mysql_database(url)
    engine = create_engine(url, poolclass=NullPool, future=True, pool_pre_ping=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )
    family_id = "family-shopping-mysql"
    user_id = "user-shopping-mysql"
    with SessionLocal() as db:
        db.add_all(
            [
                Family(id=family_id, name="购物并发家庭", motto="", location=""),
                User(
                    id=user_id,
                    username="shopping-mysql-owner",
                    display_name="Owner",
                    avatar_seed="",
                    is_active=True,
                ),
                Membership(
                    id="membership-shopping-mysql",
                    family_id=family_id,
                    user_id=user_id,
                    role=UserRole.OWNER,
                    status=MembershipStatus.ACTIVE,
                ),
                Ingredient(
                    id="ingredient-mysql-tomato",
                    family_id=family_id,
                    name="番茄",
                    category="蔬菜",
                    default_unit="个",
                    unit_conversions=[],
                    quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                    default_storage="冷藏",
                    default_expiry_mode=IngredientExpiryMode.NONE,
                    notes="",
                    created_by=user_id,
                    updated_by=user_id,
                ),
                Ingredient(
                    id="ingredient-mysql-egg",
                    family_id=family_id,
                    name="鸡蛋",
                    category="蛋奶",
                    default_unit="个",
                    unit_conversions=[],
                    quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                    default_storage="冷藏",
                    default_expiry_mode=IngredientExpiryMode.NONE,
                    notes="",
                    created_by=user_id,
                    updated_by=user_id,
                ),
            ]
        )
        db.commit()
    try:
        yield {
            "SessionLocal": SessionLocal,
            "family_id": family_id,
            "user_id": user_id,
        }
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_concurrent_distinct_ingredient_adds_do_not_deadlock_on_empty_shopping_list(
    mysql_shopping_context: dict[str, Any],
) -> None:
    SessionLocal = mysql_shopping_context["SessionLocal"]
    family_id = mysql_shopping_context["family_id"]
    user_id = mysql_shopping_context["user_id"]

    # Matches frontend Promise.allSettled adding multiple distinct ingredients concurrently
    # on an empty shopping_list_items table under MySQL REPEATABLE READ (must not deadlock 1213).
    def _add(ingredient_id: str, title: str, qty: float) -> str:
        with SessionLocal() as db:
            # Simulate auth read + read-only snapshot reset in REST create_shopping_item.
            assert db.get(User, user_id) is not None
            if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
                db.rollback()
            result = create_or_merge_shopping_item(
                db,
                family_id=family_id,
                user_id=user_id,
                payload=CreateShoppingListItemRequest(
                    title=title,
                    quantity=qty,
                    unit="个",
                    ingredient_id=ingredient_id,
                    reason="并发添加",
                ),
            )
            db.commit()
            return result.item.id

    item_ids = _run_barriered(
        [
            lambda: _add("ingredient-mysql-tomato", "番茄", 2),
            lambda: _add("ingredient-mysql-egg", "鸡蛋", 6),
        ]
    )
    assert len(set(item_ids)) == 2


def test_concurrent_same_ingredient_adds_merge_into_single_row_under_repeatable_read(
    mysql_shopping_context: dict[str, Any],
) -> None:
    SessionLocal = mysql_shopping_context["SessionLocal"]
    family_id = mysql_shopping_context["family_id"]
    user_id = mysql_shopping_context["user_id"]

    def _add_same(qty: float, reason: str) -> str:
        with SessionLocal() as db:
            # Simulate get_current_auth reading User/Membership before route resets read-only snapshot.
            assert db.get(User, user_id) is not None
            if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
                db.rollback()
            result = create_or_merge_shopping_item(
                db,
                family_id=family_id,
                user_id=user_id,
                payload=CreateShoppingListItemRequest(
                    title="番茄",
                    quantity=qty,
                    unit="个",
                    ingredient_id="ingredient-mysql-tomato",
                    reason=reason,
                ),
            )
            db.commit()
            return result.item.id

    item_ids = _run_barriered(
        [
            lambda: _add_same(2, "周三炒蛋"),
            lambda: _add_same(3, "周四炖汤"),
        ]
    )
    assert len(set(item_ids)) == 1

    with SessionLocal() as verify_db:
        rows = list(
            verify_db.scalars(
                select(ShoppingListItem).where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.ingredient_id == "ingredient-mysql-tomato",
                )
            )
        )
        assert len(rows) == 1
        assert rows[0].quantity == Decimal("5.00")
        assert set(rows[0].reason.split("；")) == {"周三炒蛋", "周四炖汤"}


def test_ai_stale_repeatable_read_snapshot_merges_rest_committed_shopping_item(
    mysql_shopping_context: dict[str, Any],
) -> None:
    SessionLocal = mysql_shopping_context["SessionLocal"]
    family_id = mysql_shopping_context["family_id"]
    user_id = mysql_shopping_context["user_id"]

    # Interleaved cross-entry sequence under MySQL REPEATABLE READ:
    # 1. AI approval transaction starts and opens an early Read View (cannot rollback).
    # 2. REST POST commits 2 tomatoes.
    # 3. AI approval locks parent Ingredient and adds 3 tomatoes inside its original txn.
    # Expected: single merged shopping item with quantity 5.00 (no duplicate row).
    with SessionLocal() as ai_db:
        # Open AI transaction's REPEATABLE READ snapshot BEFORE REST inserts.
        tomato = ai_db.get(Ingredient, "ingredient-mysql-tomato")
        assert tomato is not None
        assert (
            ai_db.scalar(
                select(ShoppingListItem.id).where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.ingredient_id == "ingredient-mysql-tomato",
                )
            )
            is None
        )

        # Concurrent REST request creates & commits 2 tomatoes on another connection.
        with SessionLocal() as rest_db:
            rest_result = create_or_merge_shopping_item(
                rest_db,
                family_id=family_id,
                user_id=user_id,
                payload=CreateShoppingListItemRequest(
                    title="番茄",
                    quantity=2,
                    unit="个",
                    ingredient_id="ingredient-mysql-tomato",
                    reason="REST添加",
                ),
            )
            rest_db.commit()
            rest_item_id = rest_result.item.id

        # AI transaction now executes without resetting its active transaction.
        ai_result = create_or_merge_shopping_item(
            ai_db,
            family_id=family_id,
            user_id=user_id,
            payload=CreateShoppingListItemRequest(
                title="番茄",
                quantity=3,
                unit="个",
                ingredient_id="ingredient-mysql-tomato",
                reason="AI审批",
            ),
            allow_free_text=False,
        )
        ai_db.commit()

        assert ai_result.merged is True
        assert ai_result.item.id == rest_item_id
        assert ai_result.before_snapshot == {"quantity": 2.0, "unit": "个", "notes": "REST添加"}

    with SessionLocal() as verify_db:
        rows = list(
            verify_db.scalars(
                select(ShoppingListItem).where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.ingredient_id == "ingredient-mysql-tomato",
                )
            )
        )
        assert len(rows) == 1
        assert rows[0].quantity == Decimal("5.00")
        assert set(rows[0].reason.split("；")) == {"REST添加", "AI审批"}
