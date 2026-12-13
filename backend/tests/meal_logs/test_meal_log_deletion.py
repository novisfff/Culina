from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.deps import get_current_auth
from app.core.enums import (
    ActivityAction,
    Difficulty,
    FoodType,
    MealLogRecordStatus,
    MealLogRecordTargetKind,
    MealType,
    MediaSource,
    MembershipStatus,
    UserRole,
)
from app.core.utils import utcnow
from app.db.session import get_db
from app.main import app as fastapi_app
from app.models.domain import (
    ActivityLog,
    Family,
    Food,
    FoodPlanItem,
    MealLog,
    MealLogFood,
    MealLogRecordOperation,
    MediaAsset,
    Membership,
    Recipe,
    RecipeCookLog,
    SearchIndexJob,
    User,
)


@pytest.fixture()
def meal_del_env() -> Iterator[tuple[TestClient, sessionmaker[Session]]]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Family.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    with SessionLocal() as db:
        fam = Family(id="fam-meal-del", name="餐食删除家庭")
        fam2 = Family(id="fam-meal-other", name="其他家庭")
        user = User(id="user-md-1", username="md_member", display_name="家庭成员")
        mem = Membership(
            id="mem-md-1",
            family_id=fam.id,
            user_id=user.id,
            role=UserRole.MEMBER,
            status=MembershipStatus.ACTIVE,
        )
        db.add_all([fam, fam2, user, mem])
        db.commit()

    def override_get_db() -> Iterator[Session]:
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def override_auth() -> tuple[User, Membership]:
        with SessionLocal() as db:
            u = db.get(User, "user-md-1")
            m = db.get(Membership, "mem-md-1")
            assert u is not None and m is not None
            return u, m

    fastapi_app.dependency_overrides[get_db] = override_get_db
    fastapi_app.dependency_overrides[get_current_auth] = override_auth
    try:
        yield TestClient(fastapi_app), SessionLocal
    finally:
        fastapi_app.dependency_overrides.clear()
        engine.dispose()


def test_meal_log_deletion_check_and_delete_resets_plan_and_detaches_cook_and_media(
    meal_del_env: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, SessionLocal = meal_del_env
    now = utcnow()

    with SessionLocal() as db:
        food = Food(id="food-md-1", family_id="fam-meal-del", name="清蒸鲈鱼", type=FoodType.SELF_MADE.value)
        recipe = Recipe(
            id="rec-md-1",
            family_id="fam-meal-del",
            title="清蒸鲈鱼",
            servings=2,
            prep_minutes=20,
            difficulty=Difficulty.EASY,
        )
        food.recipe_id = recipe.id
        meal = MealLog(
            id="meal-md-1",
            family_id="fam-meal-del",
            date=date.today(),
            meal_type=MealType.DINNER,
            notes="很好吃",
        )
        entry = MealLogFood(
            id="mlf-md-1",
            meal_log_id=meal.id,
            food_id=food.id,
            servings=Decimal("1"),
        )
        plan = FoodPlanItem(
            id="plan-md-1",
            family_id="fam-meal-del",
            food_id=food.id,
            plan_date=date.today(),
            meal_type=MealType.DINNER,
            status="cooked",
            completed_at=now,
            meal_log_id=meal.id,
        )
        cook_log = RecipeCookLog(
            id="cook-md-1",
            family_id="fam-meal-del",
            recipe_id=recipe.id,
            meal_log_id=meal.id,
            created_meal_entry_id=entry.id,
            cook_date=date.today(),
            meal_type=MealType.DINNER,
            servings=Decimal("2"),
            status="applied",
            revertible_until=now + timedelta(minutes=45),
        )
        photo = MediaAsset(
            id="photo-md-1",
            family_id="fam-meal-del",
            name="dinner.jpg",
            url="/uploads/dinner.jpg",
            file_path="fam-meal-del/dinner.jpg",
            source=MediaSource.UPLOAD,
            entity_type="meal_log",
            entity_id=meal.id,
        )
        other_meal = MealLog(
            id="meal-other",
            family_id="fam-meal-other",
            date=date.today(),
            meal_type=MealType.LUNCH,
        )
        db.add_all([recipe, food, meal, entry, plan, cook_log, photo, other_meal])
        db.commit()

    # Cross-family isolation -> 404
    assert client.get("/api/meal-logs/meal-other/deletion-check").status_code == 404
    assert client.delete("/api/meal-logs/meal-other?expected_row_version=1").status_code == 404

    # Deletion check reports active recipe_cook revert window + linked plan + photo
    check = client.get("/api/meal-logs/meal-md-1/deletion-check")
    assert check.status_code == 200
    data = check.json()
    assert data["can_delete"] is True
    assert data["has_active_revert_operation"] is True
    assert data["revert_operation_id"] == "cook-md-1"
    assert data["revert_kind"] == "recipe_cook"
    assert data["linked_plan_count"] == 1
    assert data["linked_cook_log_count"] == 1
    assert data["photo_count"] == 1
    assert data["food_count"] == 1

    # Stale row_version -> 409
    stale = client.delete("/api/meal-logs/meal-md-1?expected_row_version=99")
    assert stale.status_code == 409

    # Delete succeeds -> 204
    deleted = client.delete("/api/meal-logs/meal-md-1?expected_row_version=1")
    assert deleted.status_code == 204

    with SessionLocal() as db:
        assert db.get(MealLog, "meal-md-1") is None
        assert db.get(MealLogFood, "mlf-md-1") is None

        # Linked FoodPlanItem reset cleanly to planned with bumped row_version
        reset_plan = db.get(FoodPlanItem, "plan-md-1")
        assert reset_plan is not None
        assert reset_plan.status == "planned"
        assert reset_plan.meal_log_id is None
        assert reset_plan.completed_at is None
        assert reset_plan.row_version >= 2

        # Search reindex job enqueued for reset meal_plan
        plan_job = db.scalar(
            select(SearchIndexJob).where(
                SearchIndexJob.family_id == "fam-meal-del",
                SearchIndexJob.entity_type == "meal_plan",
                SearchIndexJob.entity_id == "plan-md-1",
            )
        )
        assert plan_job is not None

        # RecipeCookLog preserved, detached from deleted MealLog
        kept_cook = db.get(RecipeCookLog, "cook-md-1")
        assert kept_cook is not None
        assert kept_cook.meal_log_id is None
        assert kept_cook.created_meal_entry_id is None

        # Photo unbound for GC
        detached_photo = db.get(MediaAsset, "photo-md-1")
        assert detached_photo is not None
        assert detached_photo.entity_type is None
        assert detached_photo.entity_id is None
        assert detached_photo.detached_at is not None

        # Activity logged
        act = db.scalar(
            select(ActivityLog).where(
                ActivityLog.family_id == "fam-meal-del",
                ActivityLog.entity_type == "MealLog",
                ActivityLog.entity_id == "meal-md-1",
                ActivityLog.action == ActivityAction.DELETE,
            )
        )
        assert act is not None
        assert "清蒸鲈鱼" in act.summary


def test_meal_log_deletion_check_detects_active_meal_record_revert_operation(
    meal_del_env: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, SessionLocal = meal_del_env
    now = utcnow()

    with SessionLocal() as db:
        food = Food(id="food-md-2", family_id="fam-meal-del", name="杂粮饭", type=FoodType.READY_MADE.value)
        meal = MealLog(
            id="meal-md-2",
            family_id="fam-meal-del",
            date=date.today(),
            meal_type=MealType.LUNCH,
        )
        entry = MealLogFood(id="mlf-md-2", meal_log_id=meal.id, food_id=food.id, servings=Decimal("1"))
        op = MealLogRecordOperation(
            id="mrop-1",
            family_id="fam-meal-del",
            client_request_id="req-mrop-1",
            request_hash="h1",
            status=MealLogRecordStatus.APPLIED,
            target_kind=MealLogRecordTargetKind.NEW,
            meal_log_id=meal.id,
            result_json={},
            created_by="user-md-1",
            applied_at=now,
            revertible_until=now + timedelta(minutes=30),
        )
        db.add_all([food, meal, entry, op])
        db.commit()

    check = client.get("/api/meal-logs/meal-md-2/deletion-check")
    assert check.status_code == 200
    body = check.json()
    assert body["has_active_revert_operation"] is True
    assert body["revert_operation_id"] == "mrop-1"
    assert body["revert_kind"] == "meal_record"
