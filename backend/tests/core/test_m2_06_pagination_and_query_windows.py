from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.deps import get_current_auth
from app.core.enums import (
    Difficulty,
    FoodType,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryStatus,
    InventoryTargetType,
    MealLogRecordStatus,
    MealLogRecordTargetKind,
    MealType,
    MembershipStatus,
    UserRole,
)
from app.db.session import get_db
from app.main import app
from app.models.domain import (
    Base,
    Family,
    Food,
    Ingredient,
    InventoryItem,
    MealLog,
    MealLogFood,
    MealLogRecordOperation,
    Membership,
    Recipe,
    RecipeIngredient,
    RecipeStep,
    ShoppingListItem,
    User,
)
from app.repos.meal_log_insights import list_meal_food_occurrences
from app.repos.meal_log_record_operations import list_active_record_operations_for_actor
from app.services import clock as clock_service
from app.services.search.hybrid import HybridSearchResponse, HybridSearchResult, hybrid_search


@dataclass
class ScalingHarness:
    client: TestClient
    SessionLocal: sessionmaker[Session]
    engine: Any
    family_id: str
    user_id: str
    today: date
    now_utc: datetime


def _capture_queries(engine: Any) -> tuple[list[tuple[str, Any]], Any]:
    recorded: list[tuple[str, Any]] = []

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        del conn, cursor, context, executemany
        recorded.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    return recorded, before_cursor_execute


@pytest.fixture()
def scaling_harness() -> Iterator[ScalingHarness]:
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

    today = date.today()
    now_utc = datetime(today.year, today.month, today.day, 10, 0, 0, tzinfo=timezone.utc)
    family_id = "family-m2-06"
    user_id = "user-m2-06-owner"
    membership_id = "membership-m2-06-owner"

    with SessionLocal() as db:
        db.add_all(
            [
                Family(id=family_id, name="缩放测试家庭", motto="", location=""),
                User(
                    id=user_id,
                    username="m206owner",
                    display_name="测试主理人",
                    avatar_seed="seed",
                    is_active=True,
                ),
                Membership(
                    id=membership_id,
                    family_id=family_id,
                    user_id=user_id,
                    role=UserRole.OWNER,
                    status=MembershipStatus.ACTIVE,
                ),
            ]
        )
        db.commit()

    def override_db() -> Iterator[Session]:
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def override_auth(db: Session = Depends(get_db)) -> tuple[User, Membership]:
        user = db.get(User, user_id)
        membership = db.get(Membership, membership_id)
        assert user is not None
        assert membership is not None
        return user, membership

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_auth] = override_auth
    original_now_utc = clock_service.now_utc
    clock_service.now_utc = lambda: now_utc  # type: ignore[assignment]

    try:
        yield ScalingHarness(
            client=TestClient(app),
            SessionLocal=SessionLocal,
            engine=engine,
            family_id=family_id,
            user_id=user_id,
            today=today,
            now_utc=now_utc,
        )
    finally:
        clock_service.now_utc = original_now_utc  # type: ignore[assignment]
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _seed_base_ingredient_and_foods(harness: ScalingHarness) -> dict[str, str]:
    with harness.SessionLocal() as db:
        ingredient = Ingredient(
            id="ing-tomato",
            family_id=harness.family_id,
            name="番茄",
            category="蔬菜",
            default_unit="个",
            unit_conversions=[],
            quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            default_storage="冷藏",
            default_expiry_mode=IngredientExpiryMode.DAYS,
            default_expiry_days=7,
            default_low_stock_threshold=Decimal("2"),
            notes="",
            created_by=harness.user_id,
            updated_by=harness.user_id,
        )
        recipe = Recipe(
            id="rec-tomato-egg",
            family_id=harness.family_id,
            title="番茄炒蛋",
            prep_minutes=15,
            difficulty=Difficulty.EASY,
            servings=2,
            tips="",
            created_by=harness.user_id,
            updated_by=harness.user_id,
        )
        recipe_item = RecipeIngredient(
            id="ri-tomato",
            recipe_id=recipe.id,
            ingredient_id=ingredient.id,
            ingredient_name="番茄",
            quantity=Decimal("2"),
            unit="个",
            note="",
            sort_order=0,
        )
        recipe_step = RecipeStep(
            id="rs-1",
            recipe_id=recipe.id,
            text="切番茄炒蛋",
            sort_order=1,
        )
        food_self = Food(
            id="food-tomato-egg",
            family_id=harness.family_id,
            name="番茄炒蛋",
            type=FoodType.SELF_MADE.value,
            category="家常菜",
            flavor_tags=[],
            scene_tags=[],
            suitable_meal_types=["dinner", "lunch"],
            source_name="",
            purchase_source="",
            scene="",
            notes="",
            routine_note="",
            default_unit="份",
            default_storage="",
            favorite=True,
            recipe_id=recipe.id,
            created_by=harness.user_id,
            updated_by=harness.user_id,
        )
        food_ready_exhausted = Food(
            id="food-ready-exhausted",
            family_id=harness.family_id,
            name="已吃完酸奶",
            type=FoodType.READY_MADE.value,
            category="乳制品",
            flavor_tags=[],
            scene_tags=[],
            suitable_meal_types=["breakfast"],
            source_name="超市",
            purchase_source="超市",
            scene="",
            notes="",
            routine_note="",
            default_unit="杯",
            default_storage="冷藏",
            favorite=False,
            recipe_id=None,
            created_by=harness.user_id,
            updated_by=harness.user_id,
        )
        food_ready_never_stocked = Food(
            id="food-ready-never",
            family_id=harness.family_id,
            name="从未入库麦片",
            type=FoodType.PACKAGED.value,
            category="谷物",
            flavor_tags=[],
            scene_tags=[],
            suitable_meal_types=["breakfast"],
            source_name="超市",
            purchase_source="超市",
            scene="",
            notes="",
            routine_note="",
            default_unit="袋",
            default_storage="常温",
            favorite=False,
            recipe_id=None,
            created_by=harness.user_id,
            updated_by=harness.user_id,
        )
        food_archived = Food(
            id="food-archived-old",
            family_id=harness.family_id,
            name="已归档菜品",
            type=FoodType.TAKEOUT.value,
            category="外卖",
            flavor_tags=[],
            scene_tags=[],
            suitable_meal_types=["dinner"],
            source_name="外卖店",
            purchase_source="外卖店",
            scene="",
            notes="",
            routine_note="",
            default_unit="份",
            default_storage="",
            favorite=False,
            recipe_id=None,
            archived_at=harness.now_utc,
            created_by=harness.user_id,
            updated_by=harness.user_id,
        )
        db.add_all(
            [
                ingredient,
                recipe,
                recipe_item,
                recipe_step,
                food_self,
                food_ready_exhausted,
                food_ready_never_stocked,
                food_archived,
            ]
        )
        db.commit()
    return {
        "ingredient_id": "ing-tomato",
        "recipe_id": "rec-tomato-egg",
        "food_self_id": "food-tomato-egg",
        "food_ready_exhausted_id": "food-ready-exhausted",
        "food_ready_never_id": "food-ready-never",
        "food_archived_id": "food-archived-old",
    }


def test_meal_logs_pagination_headers_date_filters_and_page_scoped_media(
    scaling_harness: ScalingHarness,
) -> None:
    ids = _seed_base_ingredient_and_foods(scaling_harness)
    total_meals = 1050
    with scaling_harness.SessionLocal() as db:
        meals: list[MealLog] = []
        entries: list[MealLogFood] = []
        for idx in range(total_meals):
            meal_date = scaling_harness.today - timedelta(days=idx)
            stamp = scaling_harness.now_utc - timedelta(days=idx)
            meal_id = f"meal-scale-{idx:04d}"
            meals.append(
                MealLog(
                    id=meal_id,
                    family_id=scaling_harness.family_id,
                    date=meal_date,
                    meal_type=MealType.DINNER,
                    participant_user_ids=[scaling_harness.user_id],
                    notes=f"餐食 {idx}",
                    mood="",
                    row_version=1,
                    created_at=stamp,
                    updated_at=stamp,
                    created_by=scaling_harness.user_id,
                    updated_by=scaling_harness.user_id,
                )
            )
            entries.append(
                MealLogFood(
                    id=f"mlf-scale-{idx:04d}",
                    meal_log_id=meal_id,
                    food_id=ids["food_self_id"],
                    servings=Decimal("1"),
                    note="",
                    rating=Decimal("4.5") if idx < 5 else None,
                    created_at=stamp,
                )
            )
        db.add_all(meals)
        db.add_all(entries)
        db.commit()

    recorded, listener = _capture_queries(scaling_harness.engine)
    try:
        page1 = scaling_harness.client.get("/api/meal-logs")
    finally:
        event.remove(scaling_harness.engine, "before_cursor_execute", listener)

    assert page1.status_code == 200
    body1 = page1.json()
    assert len(body1) == 50
    assert page1.headers["x-total-count"] == str(total_meals)
    assert page1.headers["x-has-more"] == "true"
    assert body1[0]["id"] == "meal-scale-0000"
    assert body1[-1]["id"] == "meal-scale-0049"

    # Confirm SQL LIMIT/OFFSET was pushed and media lookup was bounded to <= 50 meal IDs.
    meal_selects = [
        sql for sql, _ in recorded if "FROM meal_logs" in sql and "COUNT(" not in sql.upper()
    ]
    assert any("LIMIT" in sql.upper() for sql in meal_selects)
    media_queries = [
        (sql, params) for sql, params in recorded if "FROM media_assets" in sql and "meal_log" in str(params)
    ]
    assert media_queries
    for _, params in media_queries:
        param_count = len(params) if isinstance(params, (list, tuple, dict)) else 0
        assert param_count <= 55

    page2 = scaling_harness.client.get("/api/meal-logs?limit=50&offset=50")
    assert page2.status_code == 200
    body2 = page2.json()
    assert len(body2) == 50
    assert page2.headers["x-total-count"] == str(total_meals)
    assert page2.headers["x-has-more"] == "true"
    assert set(item["id"] for item in body1).isdisjoint(item["id"] for item in body2)
    assert body2[0]["id"] == "meal-scale-0050"

    last_page = scaling_harness.client.get("/api/meal-logs?limit=100&offset=1000")
    assert last_page.status_code == 200
    assert len(last_page.json()) == 50
    assert last_page.headers["x-total-count"] == str(total_meals)
    assert last_page.headers["x-has-more"] == "false"

    window_from = (scaling_harness.today - timedelta(days=9)).isoformat()
    window_to = scaling_harness.today.isoformat()
    filtered = scaling_harness.client.get(
        f"/api/meal-logs?date_from={window_from}&date_to={window_to}&limit=50"
    )
    assert filtered.status_code == 200
    assert len(filtered.json()) == 10
    assert filtered.headers["x-total-count"] == "10"
    assert filtered.headers["x-has-more"] == "false"

    invalid_range = scaling_harness.client.get(
        f"/api/meal-logs?date_from={window_to}&date_to={window_from}"
    )
    assert invalid_range.status_code == 422


def test_inventory_default_excludes_exhausted_and_overview_preserves_empty_food_semantics(
    scaling_harness: ScalingHarness,
) -> None:
    ids = _seed_base_ingredient_and_foods(scaling_harness)
    exhausted_count = 1020
    with scaling_harness.SessionLocal() as db:
        batches: list[InventoryItem] = []
        for idx in range(exhausted_count):
            stamp = scaling_harness.now_utc - timedelta(minutes=idx + 10)
            batches.append(
                InventoryItem(
                    id=f"inv-exhausted-{idx:04d}",
                    family_id=scaling_harness.family_id,
                    target_type=InventoryTargetType.INGREDIENT.value,
                    ingredient_id=ids["ingredient_id"],
                    quantity=Decimal("5"),
                    consumed_quantity=Decimal("3"),
                    disposed_quantity=Decimal("2"),
                    unit="个",
                    status=InventoryStatus.FRESH,
                    purchase_date=scaling_harness.today - timedelta(days=30),
                    expiry_date=scaling_harness.today + timedelta(days=5),
                    storage_location="冷藏",
                    notes="",
                    low_stock_threshold=Decimal("1"),
                    created_at=stamp,
                    updated_at=stamp,
                    created_by=scaling_harness.user_id,
                    updated_by=scaling_harness.user_id,
                )
            )
        # One exhausted food batch for food-ready-exhausted -> should stay quantity == 0.0 in overview.
        batches.append(
            InventoryItem(
                id="inv-food-exhausted-0",
                family_id=scaling_harness.family_id,
                target_type=InventoryTargetType.FOOD.value,
                ingredient_id=None,
                food_id=ids["food_ready_exhausted_id"],
                quantity=Decimal("2"),
                consumed_quantity=Decimal("2"),
                disposed_quantity=Decimal("0"),
                unit="杯",
                status=InventoryStatus.FRESH,
                purchase_date=scaling_harness.today - timedelta(days=10),
                expiry_date=scaling_harness.today + timedelta(days=3),
                storage_location="冷藏",
                notes="",
                low_stock_threshold=Decimal("0"),
                created_at=scaling_harness.now_utc - timedelta(minutes=5),
                updated_at=scaling_harness.now_utc - timedelta(minutes=5),
                created_by=scaling_harness.user_id,
                updated_by=scaling_harness.user_id,
            )
        )
        # Three active ingredient batches.
        for active_idx in range(3):
            stamp = scaling_harness.now_utc - timedelta(minutes=active_idx)
            batches.append(
                InventoryItem(
                    id=f"inv-active-{active_idx}",
                    family_id=scaling_harness.family_id,
                    target_type=InventoryTargetType.INGREDIENT.value,
                    ingredient_id=ids["ingredient_id"],
                    quantity=Decimal("4"),
                    consumed_quantity=Decimal("1"),
                    disposed_quantity=Decimal("0"),
                    unit="个",
                    status=InventoryStatus.FRESH,
                    purchase_date=scaling_harness.today,
                    expiry_date=scaling_harness.today + timedelta(days=4 + active_idx),
                    storage_location="冷藏",
                    notes="",
                    low_stock_threshold=Decimal("1"),
                    created_at=stamp,
                    updated_at=stamp,
                    created_by=scaling_harness.user_id,
                    updated_by=scaling_harness.user_id,
                )
            )
        db.add_all(batches)
        db.commit()

    active_only = scaling_harness.client.get("/api/inventory")
    assert active_only.status_code == 200
    assert [item["id"] for item in active_only.json()] == [
        "inv-active-0",
        "inv-active-1",
        "inv-active-2",
    ]
    assert active_only.headers["x-total-count"] == "3"
    assert active_only.headers["x-has-more"] == "false"

    paged_active = scaling_harness.client.get("/api/inventory?limit=2&offset=0")
    assert paged_active.status_code == 200
    assert [item["id"] for item in paged_active.json()] == ["inv-active-0", "inv-active-1"]
    assert paged_active.headers["x-total-count"] == "3"
    assert paged_active.headers["x-has-more"] == "true"

    paged_active_2 = scaling_harness.client.get("/api/inventory?limit=2&offset=2")
    assert paged_active_2.status_code == 200
    assert [item["id"] for item in paged_active_2.json()] == ["inv-active-2"]
    assert paged_active_2.headers["x-total-count"] == "3"
    assert paged_active_2.headers["x-has-more"] == "false"

    with_exhausted = scaling_harness.client.get(
        "/api/inventory?include_exhausted=true&limit=20&offset=0"
    )
    assert with_exhausted.status_code == 200
    assert len(with_exhausted.json()) == 20
    assert with_exhausted.headers["x-total-count"] == str(exhausted_count + 4)
    assert with_exhausted.headers["x-has-more"] == "true"

    recorded, listener = _capture_queries(scaling_harness.engine)
    try:
        overview = scaling_harness.client.get("/api/inventory/overview?scope=all")
    finally:
        event.remove(scaling_harness.engine, "before_cursor_execute", listener)

    assert overview.status_code == 200
    overview_items = overview.json()["items"]
    ingredient_overview_ids = [
        item["inventory_item_id"] for item in overview_items if item["source_type"] == "ingredient"
    ]
    assert set(ingredient_overview_ids) == {"inv-active-0", "inv-active-1", "inv-active-2"}
    food_rows = {
        item["source_id"]: item for item in overview_items if item["source_type"] == "food"
    }
    assert food_rows[ids["food_ready_exhausted_id"]]["quantity"] == 0.0
    assert food_rows[ids["food_ready_never_id"]]["quantity"] is None

    # Confirm overview SQL pushes remaining-stock filter into inventory_items queries.
    inv_batch_queries = [
        sql for sql, _ in recorded if "FROM inventory_items" in sql and "DISTINCT" not in sql.upper()
    ]
    assert inv_batch_queries
    assert all("coalesce(" in sql.lower() for sql in inv_batch_queries)


def test_shopping_list_keeps_all_open_items_and_paginates_done_items(
    scaling_harness: ScalingHarness,
) -> None:
    open_count = 4
    done_count = 1040
    with scaling_harness.SessionLocal() as db:
        rows: list[ShoppingListItem] = []
        for idx in range(open_count):
            stamp = scaling_harness.now_utc - timedelta(minutes=idx)
            rows.append(
                ShoppingListItem(
                    id=f"shop-open-{idx:02d}",
                    family_id=scaling_harness.family_id,
                    title=f"待买食材 {idx}",
                    quantity=Decimal("1"),
                    unit="份",
                    reason="补货",
                    done=False,
                    created_at=stamp,
                    updated_at=stamp,
                    created_by=scaling_harness.user_id,
                    updated_by=scaling_harness.user_id,
                )
            )
        for idx in range(done_count):
            stamp = scaling_harness.now_utc - timedelta(minutes=10 + idx)
            rows.append(
                ShoppingListItem(
                    id=f"shop-done-{idx:04d}",
                    family_id=scaling_harness.family_id,
                    title=f"已买历史 {idx}",
                    quantity=Decimal("1"),
                    unit="份",
                    reason="补货",
                    done=True,
                    created_at=stamp,
                    updated_at=stamp,
                    created_by=scaling_harness.user_id,
                    updated_by=scaling_harness.user_id,
                )
            )
        db.add_all(rows)
        db.commit()

    default_resp = scaling_harness.client.get("/api/shopping-list")
    assert default_resp.status_code == 200
    default_items = default_resp.json()
    assert len(default_items) == open_count + 50
    assert sum(1 for item in default_items if not item["done"]) == open_count
    assert sum(1 for item in default_items if item["done"]) == 50
    assert default_resp.headers["x-done-total"] == str(done_count)
    assert default_resp.headers["x-done-has-more"] == "true"
    assert default_resp.headers["x-total-count"] == str(open_count + done_count)
    assert default_resp.headers["x-has-more"] == "true"

    open_only = scaling_harness.client.get("/api/shopping-list?status=open")
    assert open_only.status_code == 200
    assert len(open_only.json()) == open_count
    assert all(not item["done"] for item in open_only.json())
    assert open_only.headers["x-done-total"] == str(done_count)
    assert open_only.headers["x-done-has-more"] == "true"
    assert open_only.headers["x-has-more"] == "false"

    done_zero = scaling_harness.client.get("/api/shopping-list?done_limit=0")
    assert done_zero.status_code == 200
    assert len(done_zero.json()) == open_count
    assert done_zero.headers["x-done-total"] == str(done_count)
    assert done_zero.headers["x-done-has-more"] == "true"

    done_page2 = scaling_harness.client.get("/api/shopping-list?status=done&done_limit=50&done_offset=50")
    assert done_page2.status_code == 200
    done_page2_items = done_page2.json()
    assert len(done_page2_items) == 50
    assert all(item["done"] for item in done_page2_items)
    assert done_page2_items[0]["id"] == "shop-done-0050"
    assert done_page2.headers["x-done-total"] == str(done_count)
    assert done_page2.headers["x-done-has-more"] == "true"

    done_last = scaling_harness.client.get("/api/shopping-list?status=done&done_limit=50&done_offset=1000")
    assert done_last.status_code == 200
    assert len(done_last.json()) == 40
    assert done_last.headers["x-done-total"] == str(done_count)
    assert done_last.headers["x-done-has-more"] == "false"


def test_recommendations_discovery_insights_and_record_ops_push_sql_windows(
    scaling_harness: ScalingHarness,
) -> None:
    ids = _seed_base_ingredient_and_foods(scaling_harness)
    with scaling_harness.SessionLocal() as db:
        # Active ingredient stock + 300 exhausted batches.
        db.add(
            InventoryItem(
                id="inv-rec-active",
                family_id=scaling_harness.family_id,
                target_type=InventoryTargetType.INGREDIENT.value,
                ingredient_id=ids["ingredient_id"],
                quantity=Decimal("6"),
                consumed_quantity=Decimal("0"),
                disposed_quantity=Decimal("0"),
                unit="个",
                status=InventoryStatus.FRESH,
                purchase_date=scaling_harness.today,
                expiry_date=scaling_harness.today + timedelta(days=2),
                storage_location="冷藏",
                notes="",
                low_stock_threshold=Decimal("1"),
                created_by=scaling_harness.user_id,
                updated_by=scaling_harness.user_id,
            )
        )
        for idx in range(300):
            db.add(
                InventoryItem(
                    id=f"inv-rec-exhausted-{idx:03d}",
                    family_id=scaling_harness.family_id,
                    target_type=InventoryTargetType.INGREDIENT.value,
                    ingredient_id=ids["ingredient_id"],
                    quantity=Decimal("3"),
                    consumed_quantity=Decimal("3"),
                    disposed_quantity=Decimal("0"),
                    unit="个",
                    status=InventoryStatus.FRESH,
                    purchase_date=scaling_harness.today - timedelta(days=20),
                    expiry_date=scaling_harness.today + timedelta(days=1),
                    storage_location="冷藏",
                    notes="",
                    low_stock_threshold=Decimal("1"),
                    created_by=scaling_harness.user_id,
                    updated_by=scaling_harness.user_id,
                )
            )

        # 3 recent meals for active food, 3 recent meals for archived food, and 1,000 ancient meals (> 400 days old).
        for idx in range(3):
            meal_date = scaling_harness.today - timedelta(days=2 + idx)
            stamp = scaling_harness.now_utc - timedelta(days=2 + idx)
            meal_id = f"meal-recent-active-{idx}"
            db.add(
                MealLog(
                    id=meal_id,
                    family_id=scaling_harness.family_id,
                    date=meal_date,
                    meal_type=MealType.DINNER,
                    participant_user_ids=[scaling_harness.user_id],
                    notes="",
                    mood="",
                    created_at=stamp,
                    updated_at=stamp,
                    created_by=scaling_harness.user_id,
                    updated_by=scaling_harness.user_id,
                )
            )
            db.add(
                MealLogFood(
                    id=f"mlf-recent-active-{idx}",
                    meal_log_id=meal_id,
                    food_id=ids["food_self_id"],
                    servings=Decimal("1"),
                    note="",
                    rating=Decimal("4.5"),
                    created_at=stamp,
                )
            )
            archived_meal_id = f"meal-recent-archived-{idx}"
            db.add(
                MealLog(
                    id=archived_meal_id,
                    family_id=scaling_harness.family_id,
                    date=meal_date,
                    meal_type=MealType.LUNCH,
                    participant_user_ids=[scaling_harness.user_id],
                    notes="",
                    mood="",
                    created_at=stamp,
                    updated_at=stamp,
                    created_by=scaling_harness.user_id,
                    updated_by=scaling_harness.user_id,
                )
            )
            db.add(
                MealLogFood(
                    id=f"mlf-recent-archived-{idx}",
                    meal_log_id=archived_meal_id,
                    food_id=ids["food_archived_id"],
                    servings=Decimal("1"),
                    note="",
                    rating=Decimal("5.0"),
                    created_at=stamp,
                )
            )

        ancient_meals: list[MealLog] = []
        ancient_entries: list[MealLogFood] = []
        for idx in range(1000):
            meal_date = scaling_harness.today - timedelta(days=400 + idx)
            stamp = scaling_harness.now_utc - timedelta(days=400 + idx)
            meal_id = f"meal-ancient-{idx:04d}"
            ancient_meals.append(
                MealLog(
                    id=meal_id,
                    family_id=scaling_harness.family_id,
                    date=meal_date,
                    meal_type=MealType.DINNER,
                    participant_user_ids=[scaling_harness.user_id],
                    notes="",
                    mood="",
                    created_at=stamp,
                    updated_at=stamp,
                    created_by=scaling_harness.user_id,
                    updated_by=scaling_harness.user_id,
                )
            )
            ancient_entries.append(
                MealLogFood(
                    id=f"mlf-ancient-{idx:04d}",
                    meal_log_id=meal_id,
                    food_id=ids["food_self_id"],
                    servings=Decimal("1"),
                    note="",
                    rating=Decimal("1.0"),
                    created_at=stamp,
                )
            )
        db.add_all(ancient_meals)
        db.add_all(ancient_entries)

        # 120 expired + 60 active meal log record operations.
        ops: list[MealLogRecordOperation] = []
        for idx in range(120):
            applied = scaling_harness.now_utc - timedelta(hours=5 + idx)
            ops.append(
                MealLogRecordOperation(
                    id=f"mrop-expired-{idx:03d}",
                    family_id=scaling_harness.family_id,
                    client_request_id=f"req-exp-{idx:03d}",
                    request_hash=f"hash-exp-{idx:03d}",
                    status=MealLogRecordStatus.APPLIED,
                    target_kind=MealLogRecordTargetKind.NEW,
                    meal_log_id="meal-recent-active-0",
                    result_json={},
                    created_by=scaling_harness.user_id,
                    applied_at=applied,
                    revertible_until=applied + timedelta(hours=1),
                )
            )
        for idx in range(60):
            applied = scaling_harness.now_utc - timedelta(minutes=idx)
            ops.append(
                MealLogRecordOperation(
                    id=f"mrop-active-{idx:03d}",
                    family_id=scaling_harness.family_id,
                    client_request_id=f"req-act-{idx:03d}",
                    request_hash=f"hash-act-{idx:03d}",
                    status=MealLogRecordStatus.APPLIED,
                    target_kind=MealLogRecordTargetKind.NEW,
                    meal_log_id="meal-recent-active-0",
                    result_json={},
                    created_by=scaling_harness.user_id,
                    applied_at=applied,
                    revertible_until=scaling_harness.now_utc + timedelta(minutes=30 + idx),
                )
            )
        db.add_all(ops)
        db.commit()

    # 1. GET /api/foods/recommendations: no recipe_steps load, SQL aggregated 90d window.
    rec_queries, rec_listener = _capture_queries(scaling_harness.engine)
    try:
        rec_resp = scaling_harness.client.get("/api/foods/recommendations?limit=6")
    finally:
        event.remove(scaling_harness.engine, "before_cursor_execute", rec_listener)

    assert rec_resp.status_code == 200
    assert not any("FROM recipe_steps" in sql for sql, _ in rec_queries)
    meal_log_rec_queries = [sql for sql, _ in rec_queries if "FROM meal_logs" in sql or "JOIN meal_logs" in sql]
    assert meal_log_rec_queries
    assert all("meal_logs.date" in sql for sql in meal_log_rec_queries)
    rec_items = rec_resp.json()["items"]
    tomato_rec = next(item for item in rec_items if item["food"]["id"] == ids["food_self_id"])
    # Ancient 1.0 ratings (> 400 days old) must not pollute 90-day +55 high rating bonus (vs -20 penalty).
    assert tomato_rec["score"] >= 440

    # 2. GET /api/recipes/discovery: pushes 90d window + active inventory SQL filters.
    disc_queries, disc_listener = _capture_queries(scaling_harness.engine)
    try:
        disc_resp = scaling_harness.client.get("/api/recipes/discovery?limit=6")
    finally:
        event.remove(scaling_harness.engine, "before_cursor_execute", disc_listener)

    assert disc_resp.status_code == 200
    disc_meal_queries = [sql for sql, _ in disc_queries if "FROM meal_logs" in sql]
    assert disc_meal_queries
    assert all("meal_logs.date >=" in sql for sql in disc_meal_queries)
    disc_inv_queries = [sql for sql, _ in disc_queries if "FROM inventory_items" in sql]
    assert disc_inv_queries
    assert any("coalesce(" in sql.lower() for sql in disc_inv_queries)

    # 3. GET /api/meal-logs/insights: excludes archived foods & ancient >365d rows in SQL.
    with scaling_harness.SessionLocal() as db:
        occurrences = list_meal_food_occurrences(
            db,
            family_id=scaling_harness.family_id,
            active_since=scaling_harness.today - timedelta(days=180),
            history_since=scaling_harness.today - timedelta(days=365),
            date_to=scaling_harness.today,
            exclude_archived=True,
        )
    assert len(occurrences) == 3
    assert all(row.food_id == ids["food_self_id"] for row in occurrences)

    insights_resp = scaling_harness.client.get("/api/meal-logs/insights")
    assert insights_resp.status_code == 200
    insight_food_ids = {item["food"]["id"] for item in insights_resp.json()}
    assert ids["food_self_id"] in insight_food_ids
    assert ids["food_archived_id"] not in insight_food_ids

    # 4. list_active_record_operations_for_actor pushes revertible_until >= now and LIMIT 50.
    ops_queries, ops_listener = _capture_queries(scaling_harness.engine)
    try:
        with scaling_harness.SessionLocal() as db:
            active_ops = list_active_record_operations_for_actor(
                db,
                family_id=scaling_harness.family_id,
                actor_user_id=scaling_harness.user_id,
                now=scaling_harness.now_utc,
            )
    finally:
        event.remove(scaling_harness.engine, "before_cursor_execute", ops_listener)

    assert len(active_ops) == 50
    assert all(op.id.startswith("mrop-active-") for op in active_ops)
    assert active_ops[0].id == "mrop-active-000"
    assert any(
        "revertible_until >=" in sql and "LIMIT" in sql.upper()
        for sql, _ in ops_queries
    )


def test_search_deducts_dropped_stale_hits_and_bounds_offset_and_recall_window(
    scaling_harness: ScalingHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = _seed_base_ingredient_and_foods(scaling_harness)
    from app.api import search as search_api
    from app.services.search import hybrid as hybrid_module

    # 1. offset > 200 is rejected by API query validation.
    too_deep = scaling_harness.client.get("/api/search?q=番茄&offset=201")
    assert too_deep.status_code == 422

    # 2. Dropped deleted/archived stale hits are deducted from returned total.
    fake_result = HybridSearchResponse(
        items=[
            HybridSearchResult(
                entity_type="food",
                entity_id=ids["food_self_id"],
                score=1.0,
                keyword_score=1.0,
                semantic_score=0.0,
                business_score=0.0,
                match_reason=["名称命中"],
            ),
            HybridSearchResult(
                entity_type="food",
                entity_id=ids["food_archived_id"],
                score=0.9,
                keyword_score=0.9,
                semantic_score=0.0,
                business_score=0.0,
                match_reason=["已归档失效索引"],
            ),
            HybridSearchResult(
                entity_type="food",
                entity_id="food-deleted-ghost",
                score=0.8,
                keyword_score=0.8,
                semantic_score=0.0,
                business_score=0.0,
                match_reason=["已删除失效索引"],
            ),
        ],
        total=5,
        query="番茄",
        search_mode="keyword_only",
        degraded=False,
        degradation_code=None,
    )
    monkeypatch.setattr(search_api, "hybrid_search", lambda *args, **kwargs: fake_result)
    resp = scaling_harness.client.get("/api/search?q=番茄&scopes=foods")
    assert resp.status_code == 200
    payload = resp.json()
    assert [item["entity_id"] for item in payload["items"]] == [ids["food_self_id"]]
    # 2 stale hits dropped from raw total=5 -> adjusted total=3.
    assert payload["total"] == 3

    # 3. hybrid_search clamps offset <= 200 and caps keyword_limit / semantic_limit <= 400.
    captured_limits: list[int] = []
    original_keyword_recall = hybrid_module.search_keyword_documents

    def spy_keyword_recall(*args, **kwargs):
        captured_limits.append(int(kwargs["limit"]))
        return original_keyword_recall(*args, **kwargs)

    monkeypatch.setattr(hybrid_module, "search_keyword_documents", spy_keyword_recall)
    with scaling_harness.SessionLocal() as db:
        hybrid_search(
            db,
            family_id=scaling_harness.family_id,
            user_id=scaling_harness.user_id,
            query="番茄",
            scopes=["food"],
            limit=50,
            offset=500,
        )
    assert captured_limits == [400]
