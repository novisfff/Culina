from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.deps import get_current_auth
from app.core.enums import ActivityAction, MembershipStatus, UserRole
from app.db.session import get_db
from app.main import app as fastapi_app
from app.models.domain import ActivityLog, Family, Membership, ShoppingListItem, User


@pytest.fixture()
def shop_clear_env() -> Iterator[tuple[TestClient, sessionmaker[Session]]]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Family.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    with SessionLocal() as db:
        fam_a = Family(id="fam-shop-a", name="购物测试家庭A")
        fam_b = Family(id="fam-shop-b", name="购物测试家庭B")
        user_a = User(id="user-shop-a", username="shop_a", display_name="采购员A")
        mem_a = Membership(
            id="mem-shop-a",
            family_id=fam_a.id,
            user_id=user_a.id,
            role=UserRole.MEMBER,
            status=MembershipStatus.ACTIVE,
        )
        db.add_all([fam_a, fam_b, user_a, mem_a])
        db.commit()

    def override_get_db() -> Iterator[Session]:
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def override_auth() -> tuple[User, Membership]:
        with SessionLocal() as db:
            u = db.get(User, "user-shop-a")
            m = db.get(Membership, "mem-shop-a")
            assert u is not None and m is not None
            return u, m

    fastapi_app.dependency_overrides[get_db] = override_get_db
    fastapi_app.dependency_overrides[get_current_auth] = override_auth
    try:
        yield TestClient(fastapi_app), SessionLocal
    finally:
        fastapi_app.dependency_overrides.clear()
        engine.dispose()


def test_clear_completed_shopping_items_family_isolated_and_idempotent(
    shop_clear_env: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, SessionLocal = shop_clear_env

    with SessionLocal() as db:
        db.add_all(
            [
                ShoppingListItem(id="s-open-a", family_id="fam-shop-a", title="熟番茄", quantity=Decimal("4"), unit="个", done=False),
                ShoppingListItem(id="s-done-a1", family_id="fam-shop-a", title="鸡蛋", quantity=Decimal("6"), unit="个", done=True),
                ShoppingListItem(id="s-done-a2", family_id="fam-shop-a", title="牛奶", quantity=Decimal("1"), unit="盒", done=True),
                ShoppingListItem(id="s-done-b1", family_id="fam-shop-b", title="隔壁家庭已购", quantity=Decimal("1"), unit="袋", done=True),
            ]
        )
        db.commit()

    res = client.post("/api/shopping-list/clear-completed")
    assert res.status_code == 200
    assert res.json() == {"deleted_count": 2}

    with SessionLocal() as db:
        assert db.get(ShoppingListItem, "s-open-a") is not None
        assert db.get(ShoppingListItem, "s-done-a1") is None
        assert db.get(ShoppingListItem, "s-done-a2") is None
        assert db.get(ShoppingListItem, "s-done-b1") is not None
        act = db.scalar(
            select(ActivityLog).where(
                ActivityLog.family_id == "fam-shop-a",
                ActivityLog.entity_type == "ShoppingListItem",
                ActivityLog.action == ActivityAction.DELETE,
            )
        )
        assert act is not None
        assert "清空 2 项已购清单" in act.summary

    # Second call is idempotent and returns 0
    res2 = client.post("/api/shopping-list/clear-completed")
    assert res2.status_code == 200
    assert res2.json() == {"deleted_count": 0}
