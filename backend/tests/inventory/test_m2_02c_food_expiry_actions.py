from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.deps import get_current_auth
from app.core.enums import (
    FoodType,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryStatus,
    InventoryTargetType,
    MembershipStatus,
    UserRole,
)
from app.db.session import get_db
from app.main import app
from app.models.domain import (
    ActivityLog,
    Base,
    Family,
    Food,
    Ingredient,
    InventoryItem,
    Membership,
    SearchIndexJob,
    User,
)
from app.services.clock import today_for_family
from app.services.food_inventory import deterministic_m2_food_batch_id
from app.services.search.indexing import (
    upsert_food_search_document,
    upsert_ingredient_search_document,
)


@pytest.fixture()
def m2_02c_ctx() -> Iterator[dict]:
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
    family_id = "family-02c"
    today = today_for_family(family_id)
    with SessionLocal() as db:
        family = Family(id=family_id, name="测试家庭02C", motto="", location="")
        other_family = Family(id="family-02c-other", name="其他家庭", motto="", location="")
        user = User(id="user-02c", username="owner02c", display_name="测试家长")
        membership = Membership(
            id="member-02c",
            family_id=family.id,
            user_id=user.id,
            role=UserRole.OWNER,
            status=MembershipStatus.ACTIVE,
        )
        ingredient = Ingredient(
            id="ing-egg-02c",
            family_id=family.id,
            name="鸡蛋",
            category="蛋奶",
            default_unit="个",
            unit_conversions=[],
            quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            default_storage="冷藏",
            default_expiry_mode=IngredientExpiryMode.DAYS,
            default_expiry_days=14,
            notes="",
            created_by=user.id,
            updated_by=user.id,
        )
        milk = Food(
            id="food-milk-02c",
            family_id=family.id,
            name="巴氏鲜牛奶",
            type=FoodType.READY_MADE,
            category="饮品",
            default_unit="盒",
            stock_unit="盒",
            stock_quantity=Decimal("3.00"),
            default_storage="冷藏",
            storage_location="冷藏",
            expiry_date=today - timedelta(days=1),
            default_low_stock_threshold=Decimal("1.00"),
            unit_conversions=[],
            created_by=user.id,
            updated_by=user.id,
        )
        self_made = Food(
            id="food-self-02c",
            family_id=family.id,
            name="自制番茄炒蛋",
            type=FoodType.SELF_MADE,
            category="热菜",
            default_unit="份",
            default_storage="冷藏",
            unit_conversions=[],
            created_by=user.id,
            updated_by=user.id,
        )
        other_food = Food(
            id="food-other-family-02c",
            family_id=other_family.id,
            name="邻居家酸奶",
            type=FoodType.READY_MADE,
            category="饮品",
            default_unit="杯",
            stock_unit="杯",
            default_storage="冷藏",
            unit_conversions=[],
            created_by=user.id,
            updated_by=user.id,
        )
        db.add_all([family, other_family, user, membership, ingredient, milk, self_made, other_food])
        db.flush()

        ing_batch = InventoryItem(
            id="inv-ing-02c",
            family_id=family.id,
            target_type=InventoryTargetType.INGREDIENT.value,
            ingredient_id=ingredient.id,
            food_id=None,
            quantity=Decimal("6.00"),
            consumed_quantity=Decimal("0.00"),
            disposed_quantity=Decimal("0.00"),
            unit="个",
            status=InventoryStatus.FRESH,
            purchase_date=today - timedelta(days=5),
            expiry_date=today + timedelta(days=2),
            storage_location="冷藏",
            notes="",
            low_stock_threshold=Decimal("0.00"),
            created_by=user.id,
            updated_by=user.id,
        )
        milk_expired = InventoryItem(
            id="inv-milk-expired",
            family_id=family.id,
            target_type=InventoryTargetType.FOOD.value,
            ingredient_id=None,
            food_id=milk.id,
            quantity=Decimal("1.00"),
            consumed_quantity=Decimal("0.00"),
            disposed_quantity=Decimal("0.00"),
            unit="盒",
            status=InventoryStatus.FRESH,
            purchase_date=today - timedelta(days=7),
            expiry_date=today - timedelta(days=1),
            storage_location="冷藏",
            notes="旧批",
            low_stock_threshold=Decimal("0.00"),
            created_by=user.id,
            updated_by=user.id,
        )
        milk_soon = InventoryItem(
            id="inv-milk-soon",
            family_id=family.id,
            target_type=InventoryTargetType.FOOD.value,
            ingredient_id=None,
            food_id=milk.id,
            quantity=Decimal("2.00"),
            consumed_quantity=Decimal("0.00"),
            disposed_quantity=Decimal("0.00"),
            unit="盒",
            status=InventoryStatus.FRESH,
            purchase_date=today - timedelta(days=2),
            expiry_date=today + timedelta(days=2),
            storage_location="冷藏",
            notes="新批",
            low_stock_threshold=Decimal("0.00"),
            created_by=user.id,
            updated_by=user.id,
        )
        self_made_batch = InventoryItem(
            id="inv-self-made-leak",
            family_id=family.id,
            target_type=InventoryTargetType.FOOD.value,
            ingredient_id=None,
            food_id=self_made.id,
            quantity=Decimal("1.00"),
            consumed_quantity=Decimal("0.00"),
            disposed_quantity=Decimal("0.00"),
            unit="份",
            status=InventoryStatus.FRESH,
            purchase_date=today - timedelta(days=2),
            expiry_date=today - timedelta(days=1),
            storage_location="冷藏",
            notes="",
            low_stock_threshold=Decimal("0.00"),
            created_by=user.id,
            updated_by=user.id,
        )
        other_food_batch = InventoryItem(
            id="inv-other-family-milk",
            family_id=other_family.id,
            target_type=InventoryTargetType.FOOD.value,
            ingredient_id=None,
            food_id=other_food.id,
            quantity=Decimal("2.00"),
            consumed_quantity=Decimal("0.00"),
            disposed_quantity=Decimal("0.00"),
            unit="杯",
            status=InventoryStatus.FRESH,
            purchase_date=today - timedelta(days=3),
            expiry_date=today - timedelta(days=1),
            storage_location="冷藏",
            notes="",
            low_stock_threshold=Decimal("0.00"),
            created_by=user.id,
            updated_by=user.id,
        )
        db.add_all([ing_batch, milk_expired, milk_soon, self_made_batch, other_food_batch])
        db.commit()

    def override_get_db() -> Iterator[Session]:
        with SessionLocal() as db:
            yield db

    def override_get_current_auth():
        with SessionLocal() as db:
            u = db.get(User, "user-02c")
            m = db.get(Membership, "member-02c")
            return u, m

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_auth] = override_get_current_auth
    try:
        yield {
            "client": TestClient(app),
            "SessionLocal": SessionLocal,
            "family_id": family_id,
            "user_id": "user-02c",
            "today": today,
            "ingredient_id": "ing-egg-02c",
            "food_id": "food-milk-02c",
            "self_made_food_id": "food-self-02c",
        }
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_list_inventory_returns_food_batches_filters_unmanaged_and_stale_backfill_and_supports_search(
    m2_02c_ctx: dict,
) -> None:
    client: TestClient = m2_02c_ctx["client"]
    SessionLocal = m2_02c_ctx["SessionLocal"]
    family_id: str = m2_02c_ctx["family_id"]
    today: date = m2_02c_ctx["today"]

    # Insert a stale untouched PR-M2-01 backfill batch whose legacy Food column diverged.
    with SessionLocal() as db:
        stale_food = Food(
            id="food-stale-backfill",
            family_id=family_id,
            name="过期回填酸奶",
            type=FoodType.PACKAGED,
            category="零食",
            default_unit="瓶",
            stock_unit="瓶",
            stock_quantity=Decimal("5.00"),
            default_storage="冷藏",
            storage_location="冷藏",
            expiry_date=today + timedelta(days=5),
            unit_conversions=[],
            created_by=m2_02c_ctx["user_id"],
            updated_by=m2_02c_ctx["user_id"],
        )
        db.add(stale_food)
        db.flush()
        db.add(
            InventoryItem(
                id=deterministic_m2_food_batch_id(stale_food.id),
                family_id=family_id,
                target_type=InventoryTargetType.FOOD.value,
                ingredient_id=None,
                food_id=stale_food.id,
                quantity=Decimal("2.00"),
                consumed_quantity=Decimal("0.00"),
                disposed_quantity=Decimal("0.00"),
                unit="瓶",
                status=InventoryStatus.FRESH,
                purchase_date=today - timedelta(days=3),
                expiry_date=today - timedelta(days=1),
                storage_location="冷藏",
                notes="",
                low_stock_threshold=Decimal("0.00"),
                created_by=m2_02c_ctx["user_id"],
                updated_by=m2_02c_ctx["user_id"],
            )
        )
        db.commit()

    resp = client.get("/api/inventory")
    assert resp.status_code == 200, resp.text
    items = resp.json()
    by_id = {item["id"]: item for item in items}

    assert set(by_id.keys()) == {"inv-ing-02c", "inv-milk-expired", "inv-milk-soon"}
    assert by_id["inv-ing-02c"]["target_type"] == "ingredient"
    assert by_id["inv-ing-02c"]["ingredient_id"] == m2_02c_ctx["ingredient_id"]
    assert by_id["inv-ing-02c"]["food_id"] is None

    assert by_id["inv-milk-expired"]["target_type"] == "food"
    assert by_id["inv-milk-expired"]["ingredient_id"] is None
    assert by_id["inv-milk-expired"]["ingredient_name"] == ""
    assert by_id["inv-milk-expired"]["food_id"] == m2_02c_ctx["food_id"]
    assert by_id["inv-milk-expired"]["food_name"] == "巴氏鲜牛奶"

    # Search q covers foods as well as ingredients.
    food_search = client.get("/api/inventory", params={"q": "巴氏鲜牛奶"})
    assert food_search.status_code == 200, food_search.text
    assert {item["id"] for item in food_search.json()} == {"inv-milk-expired", "inv-milk-soon"}

    ing_search = client.get("/api/inventory", params={"q": "鸡蛋"})
    assert ing_search.status_code == 200, ing_search.text
    assert [item["id"] for item in ing_search.json()] == ["inv-ing-02c"]


def test_food_snooze_expiry_alerts_and_validation_guards(m2_02c_ctx: dict) -> None:
    client: TestClient = m2_02c_ctx["client"]
    SessionLocal = m2_02c_ctx["SessionLocal"]
    today: date = m2_02c_ctx["today"]
    snooze_date = (today + timedelta(days=3)).isoformat()

    # Exclusive validation: neither or both returns 422.
    neither = client.post(
        "/api/inventory/snooze-expiry-alerts",
        json={
            "action": "retain_expired",
            "items": [{"inventory_item_id": "inv-milk-expired", "expected_row_version": 1}],
            "snoozed_until": snooze_date,
        },
    )
    assert neither.status_code == 422

    both = client.post(
        "/api/inventory/snooze-expiry-alerts",
        json={
            "action": "retain_expired",
            "ingredient_id": m2_02c_ctx["ingredient_id"],
            "food_id": m2_02c_ctx["food_id"],
            "items": [{"inventory_item_id": "inv-milk-expired", "expected_row_version": 1}],
            "snoozed_until": snooze_date,
        },
    )
    assert both.status_code == 422

    # Unmanaged food rejected with 400.
    unmanaged = client.post(
        "/api/inventory/snooze-expiry-alerts",
        json={
            "action": "retain_expired",
            "food_id": m2_02c_ctx["self_made_food_id"],
            "items": [{"inventory_item_id": "inv-self-made-leak", "expected_row_version": 1}],
            "snoozed_until": snooze_date,
        },
    )
    assert unmanaged.status_code == 400

    # Cross-target (ingredient batch under food_id) rejected with 400.
    wrong_target = client.post(
        "/api/inventory/snooze-expiry-alerts",
        json={
            "action": "snooze_upcoming",
            "food_id": m2_02c_ctx["food_id"],
            "items": [{"inventory_item_id": "inv-ing-02c", "expected_row_version": 1}],
            "snoozed_until": snooze_date,
        },
    )
    assert wrong_target.status_code == 400

    # Stale row_version rejected with 409.
    stale = client.post(
        "/api/inventory/snooze-expiry-alerts",
        json={
            "action": "retain_expired",
            "food_id": m2_02c_ctx["food_id"],
            "items": [{"inventory_item_id": "inv-milk-expired", "expected_row_version": 99}],
            "snoozed_until": snooze_date,
        },
    )
    assert stale.status_code == 409

    # Valid retain_expired on expired food batch succeeds.
    ok_retain = client.post(
        "/api/inventory/snooze-expiry-alerts",
        json={
            "action": "retain_expired",
            "food_id": m2_02c_ctx["food_id"],
            "items": [{"inventory_item_id": "inv-milk-expired", "expected_row_version": 1}],
            "snoozed_until": snooze_date,
        },
    )
    assert ok_retain.status_code == 200, ok_retain.text
    assert ok_retain.json() == {
        "target_type": "food",
        "ingredient_id": None,
        "food_id": m2_02c_ctx["food_id"],
        "snoozed_item_ids": ["inv-milk-expired"],
        "snoozed_count": 1,
        "reviewed_expired_count": 1,
        "snoozed_until": snooze_date,
    }

    # Valid snooze_upcoming on upcoming food batch succeeds.
    ok_upcoming = client.post(
        "/api/inventory/snooze-expiry-alerts",
        json={
            "action": "snooze_upcoming",
            "food_id": m2_02c_ctx["food_id"],
            "items": [{"inventory_item_id": "inv-milk-soon", "expected_row_version": 1}],
            "snoozed_until": snooze_date,
        },
    )
    assert ok_upcoming.status_code == 200, ok_upcoming.text
    assert ok_upcoming.json()["reviewed_expired_count"] == 0

    with SessionLocal() as db:
        milk = db.get(Food, m2_02c_ctx["food_id"])
        expired_row = db.get(InventoryItem, "inv-milk-expired")
        soon_row = db.get(InventoryItem, "inv-milk-soon")
        assert milk is not None and milk.row_version == 3
        assert expired_row is not None
        assert expired_row.expiry_alert_snoozed_until == date.fromisoformat(snooze_date)
        assert expired_row.expiry_reviewed_at is not None
        assert expired_row.expiry_reviewed_by == m2_02c_ctx["user_id"]
        assert soon_row is not None
        assert soon_row.expiry_alert_snoozed_until == date.fromisoformat(snooze_date)
        assert soon_row.expiry_reviewed_at is None
        logs = list(
            db.scalars(
                select(ActivityLog).where(
                    ActivityLog.family_id == m2_02c_ctx["family_id"],
                    ActivityLog.entity_type == "Food",
                    ActivityLog.entity_id == m2_02c_ctx["food_id"],
                )
            )
        )
        assert len(logs) == 2


def test_food_dispose_expired_syncs_cache_bumps_version_and_enqueues_search(m2_02c_ctx: dict) -> None:
    client: TestClient = m2_02c_ctx["client"]
    SessionLocal = m2_02c_ctx["SessionLocal"]
    today: date = m2_02c_ctx["today"]

    # Non-expired food batch rejected with 400.
    not_expired = client.post(
        "/api/inventory/dispose-expired",
        json={
            "food_id": m2_02c_ctx["food_id"],
            "items": [{"inventory_item_id": "inv-milk-soon", "expected_row_version": 1}],
        },
    )
    assert not_expired.status_code == 400

    # Dispose expired batch succeeds and promotes remaining fresh batch summary.
    ok = client.post(
        "/api/inventory/dispose-expired",
        json={
            "food_id": m2_02c_ctx["food_id"],
            "items": [{"inventory_item_id": "inv-milk-expired", "expected_row_version": 1}],
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json() == {
        "target_type": "food",
        "ingredient_id": None,
        "food_id": m2_02c_ctx["food_id"],
        "disposed_item_ids": ["inv-milk-expired"],
        "disposed_count": 1,
    }

    with SessionLocal() as db:
        milk = db.get(Food, m2_02c_ctx["food_id"])
        expired_row = db.get(InventoryItem, "inv-milk-expired")
        assert milk is not None
        assert milk.row_version == 2
        assert milk.stock_quantity == Decimal("2.00")
        assert milk.expiry_date == today + timedelta(days=2)
        assert expired_row is not None
        assert expired_row.disposed_quantity == Decimal("1.00")
        assert expired_row.row_version == 2
        jobs = list(
            db.scalars(
                select(SearchIndexJob).where(
                    SearchIndexJob.family_id == m2_02c_ctx["family_id"],
                    SearchIndexJob.entity_type == "food",
                    SearchIndexJob.entity_id == m2_02c_ctx["food_id"],
                )
            )
        )
        assert len(jobs) >= 1

    # Re-disposing with stale row_version returns 409 (version wins over exhausted state).
    stale_again = client.post(
        "/api/inventory/dispose-expired",
        json={
            "food_id": m2_02c_ctx["food_id"],
            "items": [{"inventory_item_id": "inv-milk-expired", "expected_row_version": 1}],
        },
    )
    assert stale_again.status_code == 409


def test_food_correct_expiry_date_updates_batch_food_summary_and_handles_missing_item(m2_02c_ctx: dict) -> None:
    client: TestClient = m2_02c_ctx["client"]
    SessionLocal = m2_02c_ctx["SessionLocal"]
    today: date = m2_02c_ctx["today"]
    new_expiry = (today + timedelta(days=10)).isoformat()

    # Missing item returns 400 (not 500).
    missing = client.patch(
        "/api/inventory/inv-does-not-exist/expiry-date",
        json={"expiry_date": new_expiry, "expected_row_version": 1},
    )
    assert missing.status_code == 400

    # Unmanaged food batch rejected with 400.
    unmanaged = client.patch(
        "/api/inventory/inv-self-made-leak/expiry-date",
        json={"expiry_date": new_expiry, "expected_row_version": 1},
    )
    assert unmanaged.status_code == 400

    # Stale version rejected with 409.
    stale = client.patch(
        "/api/inventory/inv-milk-expired/expiry-date",
        json={"expiry_date": new_expiry, "expected_row_version": 99},
    )
    assert stale.status_code == 409

    # Valid expiry correction clears snooze and updates Food summary + search job.
    snooze_resp = client.post(
        "/api/inventory/snooze-expiry-alerts",
        json={
            "action": "retain_expired",
            "food_id": m2_02c_ctx["food_id"],
            "items": [{"inventory_item_id": "inv-milk-expired", "expected_row_version": 1}],
            "snoozed_until": (today + timedelta(days=2)).isoformat(),
        },
    )
    assert snooze_resp.status_code == 200

    corrected = client.patch(
        "/api/inventory/inv-milk-expired/expiry-date",
        json={"expiry_date": new_expiry, "expected_row_version": 2},
    )
    assert corrected.status_code == 200, corrected.text
    body = corrected.json()
    assert body["target_type"] == "food"
    assert body["food_id"] == m2_02c_ctx["food_id"]
    assert body["food_name"] == "巴氏鲜牛奶"
    assert body["ingredient_id"] is None
    assert body["expiry_date"] == new_expiry
    assert body["expiry_alert_snoozed_until"] is None
    assert body["expiry_reviewed_at"] is None
    assert body["row_version"] == 3

    with SessionLocal() as db:
        milk = db.get(Food, m2_02c_ctx["food_id"])
        assert milk is not None
        assert milk.expiry_date == today + timedelta(days=2)  # soon batch is now earliest
        assert milk.row_version == 3
        jobs = list(
            db.scalars(
                select(SearchIndexJob).where(
                    SearchIndexJob.family_id == m2_02c_ctx["family_id"],
                    SearchIndexJob.entity_type == "food",
                    SearchIndexJob.entity_id == m2_02c_ctx["food_id"],
                )
            )
        )
        assert len(jobs) >= 1


def test_list_inventory_drops_cross_family_parent_pointer_and_paginates_search_past_unstocked_foods(
    m2_02c_ctx: dict,
) -> None:
    client: TestClient = m2_02c_ctx["client"]
    SessionLocal = m2_02c_ctx["SessionLocal"]
    family_id: str = m2_02c_ctx["family_id"]
    today: date = m2_02c_ctx["today"]

    with SessionLocal() as db:
        # Synthetic cross-family parent mismatch: batch belongs to family-02c but points to other family's food.
        db.add(
            InventoryItem(
                id="inv-cross-family-food-leak",
                family_id=family_id,
                target_type=InventoryTargetType.FOOD.value,
                ingredient_id=None,
                food_id="food-other-family-02c",
                quantity=Decimal("1.00"),
                consumed_quantity=Decimal("0.00"),
                disposed_quantity=Decimal("0.00"),
                unit="杯",
                status=InventoryStatus.FRESH,
                purchase_date=today - timedelta(days=1),
                expiry_date=today + timedelta(days=2),
                storage_location="冷藏",
                notes="",
                low_stock_threshold=Decimal("0.00"),
                created_by=m2_02c_ctx["user_id"],
                updated_by=m2_02c_ctx["user_id"],
            )
        )
        # 105 unmanaged takeout foods with depleted historical batches + 1000 unstocked
        # takeout foods matching "可可" + 1 stocked ingredient whose category matches "可可".
        takeout_foods: list[Food] = []
        for idx in range(1105):
            takeout = Food(
                id=f"food-takeout-cocoa-{idx:04d}",
                family_id=family_id,
                name=f"可可奶茶{idx:04d}",
                type=FoodType.TAKEOUT,
                category="饮品",
                default_unit="杯",
                default_storage="常温",
                unit_conversions=[],
                created_by=m2_02c_ctx["user_id"],
                updated_by=m2_02c_ctx["user_id"],
            )
            takeout_foods.append(takeout)
            db.add(takeout)
        cocoa_ing = Ingredient(
            id="ing-cocoa-stocked",
            family_id=family_id,
            name="烘培粉",
            category="可可",
            default_unit="克",
            unit_conversions=[],
            quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            default_storage="常温",
            default_expiry_mode=IngredientExpiryMode.DAYS,
            default_expiry_days=30,
            notes="",
            created_by=m2_02c_ctx["user_id"],
            updated_by=m2_02c_ctx["user_id"],
        )
        db.add(cocoa_ing)
        db.flush()
        for idx, takeout in enumerate(takeout_foods):
            upsert_food_search_document(db, takeout)
            if idx < 105:
                db.add(
                    InventoryItem(
                        id=f"inv-takeout-depleted-{idx:03d}",
                        family_id=family_id,
                        target_type=InventoryTargetType.FOOD.value,
                        ingredient_id=None,
                        food_id=takeout.id,
                        quantity=Decimal("1.00"),
                        consumed_quantity=Decimal("1.00"),
                        disposed_quantity=Decimal("0.00"),
                        unit="杯",
                        status=InventoryStatus.FRESH,
                        purchase_date=today - timedelta(days=5),
                        expiry_date=None,
                        storage_location="常温",
                        notes="",
                        low_stock_threshold=Decimal("0.00"),
                        created_by=m2_02c_ctx["user_id"],
                        updated_by=m2_02c_ctx["user_id"],
                    )
                )
        upsert_ingredient_search_document(db, cocoa_ing)
        db.add(
            InventoryItem(
                id="inv-cocoa-stocked",
                family_id=family_id,
                target_type=InventoryTargetType.INGREDIENT.value,
                ingredient_id=cocoa_ing.id,
                food_id=None,
                quantity=Decimal("200.00"),
                consumed_quantity=Decimal("0.00"),
                disposed_quantity=Decimal("0.00"),
                unit="克",
                status=InventoryStatus.FRESH,
                purchase_date=today - timedelta(days=1),
                expiry_date=today + timedelta(days=20),
                storage_location="常温",
                notes="",
                low_stock_threshold=Decimal("0.00"),
                created_by=m2_02c_ctx["user_id"],
                updated_by=m2_02c_ctx["user_id"],
            )
        )
        db.commit()

    # Cross-family parent food must never leak into GET /api/inventory.
    resp = client.get("/api/inventory")
    assert resp.status_code == 200, resp.text
    ids = {row["id"] for row in resp.json()}
    assert "inv-cross-family-food-leak" not in ids
    assert all(row.get("food_id") != "food-other-family-02c" for row in resp.json())

    # Search q="可可" must paginate past 105 unstocked takeout foods to return the stocked ingredient batch.
    search_resp = client.get("/api/inventory", params={"q": "可可"})
    assert search_resp.status_code == 200, search_resp.text
    assert [row["id"] for row in search_resp.json()] == ["inv-cocoa-stocked"]


def test_food_expiry_actions_version_409_wins_over_unmanaged_type_stale_backfill_cross_family_and_noop_patch(
    m2_02c_ctx: dict,
) -> None:
    client: TestClient = m2_02c_ctx["client"]
    SessionLocal = m2_02c_ctx["SessionLocal"]
    family_id: str = m2_02c_ctx["family_id"]
    today: date = m2_02c_ctx["today"]
    snooze_date = (today + timedelta(days=3)).isoformat()

    # 1. Cross-family food_id / batch rejected with 400 on all 3 endpoints.
    assert client.post(
        "/api/inventory/snooze-expiry-alerts",
        json={
            "action": "retain_expired",
            "food_id": "food-other-family-02c",
            "items": [{"inventory_item_id": "inv-other-family-milk", "expected_row_version": 1}],
            "snoozed_until": snooze_date,
        },
    ).status_code == 400
    assert client.post(
        "/api/inventory/dispose-expired",
        json={
            "food_id": "food-other-family-02c",
            "items": [{"inventory_item_id": "inv-other-family-milk", "expected_row_version": 1}],
        },
    ).status_code == 400
    assert client.patch(
        "/api/inventory/inv-other-family-milk/expiry-date",
        json={"expiry_date": (today + timedelta(days=5)).isoformat(), "expected_row_version": 1},
    ).status_code == 400

    # 2. Stale M2 backfill batch rejected with 409 on all 3 endpoints.
    with SessionLocal() as db:
        stale_food = Food(
            id="food-stale-02c-ops",
            family_id=family_id,
            name="陈旧回填豆乳",
            type=FoodType.PACKAGED,
            category="饮品",
            default_unit="盒",
            stock_unit="盒",
            stock_quantity=Decimal("5.00"),
            default_storage="冷藏",
            storage_location="冷藏",
            expiry_date=today + timedelta(days=5),
            unit_conversions=[],
            created_by=m2_02c_ctx["user_id"],
            updated_by=m2_02c_ctx["user_id"],
        )
        db.add(stale_food)
        db.flush()
        stale_batch_id = deterministic_m2_food_batch_id(stale_food.id)
        db.add(
            InventoryItem(
                id=stale_batch_id,
                family_id=family_id,
                target_type=InventoryTargetType.FOOD.value,
                ingredient_id=None,
                food_id=stale_food.id,
                quantity=Decimal("2.00"),
                consumed_quantity=Decimal("0.00"),
                disposed_quantity=Decimal("0.00"),
                unit="盒",
                status=InventoryStatus.FRESH,
                purchase_date=today - timedelta(days=3),
                expiry_date=today - timedelta(days=1),
                storage_location="冷藏",
                notes="",
                low_stock_threshold=Decimal("0.00"),
                created_by=m2_02c_ctx["user_id"],
                updated_by=m2_02c_ctx["user_id"],
            )
        )
        db.commit()

    assert client.post(
        "/api/inventory/snooze-expiry-alerts",
        json={
            "action": "retain_expired",
            "food_id": "food-stale-02c-ops",
            "items": [{"inventory_item_id": stale_batch_id, "expected_row_version": 1}],
            "snoozed_until": snooze_date,
        },
    ).status_code == 409
    assert client.post(
        "/api/inventory/dispose-expired",
        json={
            "food_id": "food-stale-02c-ops",
            "items": [{"inventory_item_id": stale_batch_id, "expected_row_version": 1}],
        },
    ).status_code == 409
    assert client.patch(
        f"/api/inventory/{stale_batch_id}/expiry-date",
        json={"expiry_date": (today + timedelta(days=7)).isoformat(), "expected_row_version": 1},
    ).status_code == 409

    # 3. Repeated PATCH with unchanged expiry_date and no snooze/review is an idempotent no-op.
    original_expiry = (today - timedelta(days=1)).isoformat()
    with SessionLocal() as db:
        milk_before = db.get(Food, m2_02c_ctx["food_id"])
        assert milk_before is not None
        version_before = milk_before.row_version
        logs_before = len(
            list(
                db.scalars(
                    select(ActivityLog).where(
                        ActivityLog.family_id == family_id,
                        ActivityLog.entity_id == "inv-milk-expired",
                    )
                )
            )
        )
    noop_resp = client.patch(
        "/api/inventory/inv-milk-expired/expiry-date",
        json={"expiry_date": original_expiry, "expected_row_version": 1},
    )
    assert noop_resp.status_code == 200, noop_resp.text
    assert noop_resp.json()["row_version"] == 1
    with SessionLocal() as db:
        milk_after = db.get(Food, m2_02c_ctx["food_id"])
        assert milk_after is not None and milk_after.row_version == version_before
        logs_after = len(
            list(
                db.scalars(
                    select(ActivityLog).where(
                        ActivityLog.family_id == family_id,
                        ActivityLog.entity_id == "inv-milk-expired",
                    )
                )
            )
        )
        assert logs_after == logs_before

    # 4. Food transitions to takeout while batch version advances to v2 -> stale v1 returns 409, current v2 returns 400.
    with SessionLocal() as db:
        milk = db.get(Food, m2_02c_ctx["food_id"])
        batch = db.get(InventoryItem, "inv-milk-expired")
        assert milk is not None and batch is not None
        batch.disposed_quantity = Decimal("1.00")
        milk.type = FoodType.TAKEOUT
        db.commit()
        assert batch.row_version == 2

    for method, url, body in (
        (
            "post",
            "/api/inventory/snooze-expiry-alerts",
            {
                "action": "retain_expired",
                "food_id": m2_02c_ctx["food_id"],
                "items": [{"inventory_item_id": "inv-milk-expired", "expected_row_version": 1}],
                "snoozed_until": snooze_date,
            },
        ),
        (
            "post",
            "/api/inventory/dispose-expired",
            {
                "food_id": m2_02c_ctx["food_id"],
                "items": [{"inventory_item_id": "inv-milk-expired", "expected_row_version": 1}],
            },
        ),
        (
            "patch",
            "/api/inventory/inv-milk-expired/expiry-date",
            {"expiry_date": (today + timedelta(days=4)).isoformat(), "expected_row_version": 1},
        ),
    ):
        resp = getattr(client, method)(url, json=body)
        assert resp.status_code == 409, f"{method} {url} expected 409, got {resp.status_code}: {resp.text}"

    # With current row_version=2, unmanaged food returns 400.
    assert client.patch(
        "/api/inventory/inv-milk-expired/expiry-date",
        json={"expiry_date": (today + timedelta(days=4)).isoformat(), "expected_row_version": 2},
    ).status_code == 400
    assert client.post(
        "/api/inventory/dispose-expired",
        json={
            "food_id": m2_02c_ctx["food_id"],
            "items": [{"inventory_item_id": "inv-milk-expired", "expected_row_version": 2}],
        },
    ).status_code == 400
