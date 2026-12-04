from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.http_cache import build_weak_etag, extract_if_none_match, if_none_match_matches
from app.core.deps import get_current_auth
from app.core.enums import FoodType, MembershipStatus, UserRole
from app.db.session import get_db
from app.main import CORS_EXPOSED_HEADERS, app
from app.models.domain import Base, Family, Food, FoodPlanItem, Membership, ShoppingListItem, User


def test_weak_etag_matching_follows_rfc9110_weak_comparison() -> None:
    etag = build_weak_etag({"family": "fam-1", "items": [1, 2]})
    assert etag.startswith('W/"') and etag.endswith('"')
    raw_quoted = etag[2:]

    assert if_none_match_matches(etag, etag) is True
    assert if_none_match_matches(raw_quoted, etag) is True
    assert if_none_match_matches(f'W/"other", {etag}', etag) is True
    assert if_none_match_matches("*", etag) is True
    assert if_none_match_matches('W/"different"', etag) is False
    assert if_none_match_matches("", etag) is False
    assert if_none_match_matches(None, etag) is False

    class MultiHeaders(dict):
        def getlist(self, key: str) -> list[str]:
            return ['W/"first"', etag] if key == "if-none-match" else []

    combined = extract_if_none_match(MultiHeaders())
    assert combined == f'W/"first", {etag}'
    assert if_none_match_matches(combined, etag) is True


def test_cors_exposed_headers_include_etag() -> None:
    assert "ETag" in CORS_EXPOSED_HEADERS
    response = TestClient(app).get(
        "/api/health",
        headers={"Origin": "http://localhost:5173"},
    )
    assert response.status_code == 200
    exposed = {
        header.strip()
        for header in response.headers.get("access-control-expose-headers", "").split(",")
        if header.strip()
    }
    assert "ETag" in exposed


@pytest.fixture()
def conditional_get_context() -> Iterator[dict]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )

    with SessionLocal() as db:
        fam_a = Family(id="fam-a", name="家庭A", motto="", location="")
        fam_b = Family(id="fam-b", name="家庭B", motto="", location="")
        user_a = User(id="user-a", username="user-a", display_name="A", avatar_seed="", is_active=True)
        user_b = User(id="user-b", username="user-b", display_name="B", avatar_seed="", is_active=True)
        mem_a = Membership(
            id="mem-a",
            family_id=fam_a.id,
            user_id=user_a.id,
            role=UserRole.OWNER,
            status=MembershipStatus.ACTIVE,
        )
        mem_b = Membership(
            id="mem-b",
            family_id=fam_b.id,
            user_id=user_b.id,
            role=UserRole.OWNER,
            status=MembershipStatus.ACTIVE,
        )
        food_a = Food(
            id="food-a",
            family_id=fam_a.id,
            name="番茄炒蛋",
            type=FoodType.SELF_MADE.value,
            category="家常菜",
            created_by=user_a.id,
            updated_by=user_a.id,
        )
        plan_a = FoodPlanItem(
            id="plan-a",
            family_id=fam_a.id,
            user_id=user_a.id,
            food_id=food_a.id,
            plan_date=date(2026, 6, 3),
            meal_type="dinner",
            note="加点葱花",
            status="planned",
            created_by=user_a.id,
            updated_by=user_a.id,
        )
        open_item = ShoppingListItem(
            id="shop-open-1",
            family_id=fam_a.id,
            title="番茄",
            quantity=Decimal("2"),
            unit="个",
            reason="做菜用",
            done=False,
            created_by=user_a.id,
            updated_by=user_a.id,
        )
        done_item_1 = ShoppingListItem(
            id="shop-done-1",
            family_id=fam_a.id,
            title="鸡蛋",
            quantity=Decimal("6"),
            unit="个",
            reason="补货",
            done=True,
            created_by=user_a.id,
            updated_by=user_a.id,
        )
        done_item_2 = ShoppingListItem(
            id="shop-done-2",
            family_id=fam_a.id,
            title="牛奶",
            quantity=Decimal("1"),
            unit="盒",
            reason="补货",
            done=True,
            created_by=user_a.id,
            updated_by=user_a.id,
        )
        db.add_all([fam_a, fam_b, user_a, user_b, mem_a, mem_b, food_a, plan_a, open_item, done_item_1, done_item_2])
        db.commit()

    active_auth = {"user_id": "user-a", "membership_id": "mem-a"}

    def override_get_db() -> Iterator[Session]:
        with SessionLocal() as session:
            yield session

    def override_auth():
        with SessionLocal() as session:
            return (
                session.get(User, active_auth["user_id"]),
                session.get(Membership, active_auth["membership_id"]),
            )

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_auth] = override_auth
    try:
        client = TestClient(app)
        yield {"client": client, "SessionLocal": SessionLocal, "active_auth": active_auth}
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_shopping_list_weak_etag_and_304_preserves_pagination_headers(conditional_get_context: dict) -> None:
    client: TestClient = conditional_get_context["client"]
    SessionLocal: sessionmaker[Session] = conditional_get_context["SessionLocal"]
    active_auth: dict = conditional_get_context["active_auth"]

    first = client.get("/api/shopping-list?done_limit=1&done_offset=0")
    assert first.status_code == 200
    etag = first.headers["etag"]
    assert etag.startswith('W/"')
    assert first.headers["cache-control"] == "private, no-cache"
    assert "Authorization" in first.headers["vary"]
    assert first.headers["x-done-total"] == "2"
    assert first.headers["x-done-has-more"] == "true"
    assert first.headers["x-total-count"] == "3"
    assert first.headers["x-has-more"] == "true"

    # Matching weak ETag returns 304 and preserves all pagination headers.
    cached = client.get(
        "/api/shopping-list?done_limit=1&done_offset=0",
        headers={"If-None-Match": etag},
    )
    assert cached.status_code == 304
    assert cached.content == b""
    assert cached.headers["etag"] == etag
    assert cached.headers["cache-control"] == "private, no-cache"
    assert "Authorization" in cached.headers["vary"]
    assert cached.headers["x-done-total"] == "2"
    assert cached.headers["x-done-has-more"] == "true"
    assert cached.headers["x-total-count"] == "3"
    assert cached.headers["x-has-more"] == "true"

    # Different pagination window gets a different ETag and returns 200.
    other_window = client.get(
        "/api/shopping-list?done_limit=2&done_offset=0",
        headers={"If-None-Match": etag},
    )
    assert other_window.status_code == 200
    assert other_window.headers["etag"] != etag

    # Different family never receives 304 for Family A's ETag.
    active_auth["user_id"] = "user-b"
    active_auth["membership_id"] = "mem-b"
    other_family = client.get(
        "/api/shopping-list?done_limit=1&done_offset=0",
        headers={"If-None-Match": etag},
    )
    assert other_family.status_code == 200
    assert other_family.json() == []
    assert other_family.headers["etag"] != etag

    # Switching back to Family A and updating an item invalidates the old ETag.
    active_auth["user_id"] = "user-a"
    active_auth["membership_id"] = "mem-a"
    with SessionLocal() as db:
        item = db.get(ShoppingListItem, "shop-open-1")
        assert item is not None
        item.title = "有机番茄"
        db.commit()

    refreshed = client.get(
        "/api/shopping-list?done_limit=1&done_offset=0",
        headers={"If-None-Match": etag},
    )
    assert refreshed.status_code == 200
    assert refreshed.headers["etag"] != etag
    assert any(row["title"] == "有机番茄" for row in refreshed.json())


def test_food_plan_weak_etag_304_and_linked_food_invalidation(conditional_get_context: dict) -> None:
    client: TestClient = conditional_get_context["client"]
    SessionLocal: sessionmaker[Session] = conditional_get_context["SessionLocal"]
    active_auth: dict = conditional_get_context["active_auth"]

    url = "/api/food-plan?date_from=2026-06-01&date_to=2026-06-07"
    first = client.get(url)
    assert first.status_code == 200
    assert len(first.json()) == 1
    etag = first.headers["etag"]
    assert etag.startswith('W/"')
    assert first.headers["cache-control"] == "private, no-cache"
    assert "Authorization" in first.headers["vary"]

    # Matching If-None-Match returns 304 Not Modified.
    cached = client.get(url, headers={"If-None-Match": etag})
    assert cached.status_code == 304
    assert cached.content == b""
    assert cached.headers["etag"] == etag
    assert cached.headers["cache-control"] == "private, no-cache"

    # Renaming the linked Food (without touching FoodPlanItem.row_version) must invalidate ETag.
    with SessionLocal() as db:
        food = db.get(Food, "food-a")
        assert food is not None
        food.name = "西红柿炒鸡蛋"
        db.commit()

    after_rename = client.get(url, headers={"If-None-Match": etag})
    assert after_rename.status_code == 200
    assert after_rename.headers["etag"] != etag
    assert after_rename.json()[0]["food_name"] == "西红柿炒鸡蛋"

    # Empty date window also emits a weak ETag and supports 304, isolated by family.
    empty_url = "/api/food-plan?date_from=2026-07-01&date_to=2026-07-07"
    empty_a = client.get(empty_url)
    assert empty_a.status_code == 200
    assert empty_a.json() == []
    empty_etag_a = empty_a.headers["etag"]
    assert client.get(empty_url, headers={"If-None-Match": empty_etag_a}).status_code == 304

    active_auth["user_id"] = "user-b"
    active_auth["membership_id"] = "mem-b"
    empty_b = client.get(empty_url, headers={"If-None-Match": empty_etag_a})
    assert empty_b.status_code == 200
    assert empty_b.headers["etag"] != empty_etag_a
