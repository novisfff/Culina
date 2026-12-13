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
            meal_log_target_kind="new",
            completion_result_json={"post_state_refs": {"meal_log_row_version": 1}},
            cook_date=date.today(),
            meal_type=MealType.DINNER,
            servings=Decimal("2"),
            status="applied",
            created_by="user-md-1",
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

        # RecipeCookLog preserved, detached from deleted MealLog, revertible_until cleared
        kept_cook = db.get(RecipeCookLog, "cook-md-1")
        assert kept_cook is not None
        assert kept_cook.meal_log_id is None
        assert kept_cook.created_meal_entry_id is None
        assert kept_cook.revertible_until is None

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


def test_meal_log_delete_clears_recipe_can_revert_and_check_respects_actor_and_version(
    meal_del_env: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, SessionLocal = meal_del_env
    now = utcnow()

    with SessionLocal() as db:
        other_user = User(id="user-md-2", username="md_member_2", display_name="另一成员")
        other_mem = Membership(
            id="mem-md-2",
            family_id="fam-meal-del",
            user_id=other_user.id,
            role=UserRole.MEMBER,
            status=MembershipStatus.ACTIVE,
        )
        food = Food(id="food-md-3", family_id="fam-meal-del", name="番茄蛋汤", type=FoodType.SELF_MADE.value)
        recipe = Recipe(
            id="rec-md-3",
            family_id="fam-meal-del",
            title="番茄蛋汤",
            servings=2,
            prep_minutes=15,
            difficulty=Difficulty.EASY,
        )
        food.recipe_id = recipe.id
        meal_by_other = MealLog(
            id="meal-md-other-actor",
            family_id="fam-meal-del",
            date=date.today(),
            meal_type=MealType.DINNER,
        )
        entry_other = MealLogFood(
            id="mlf-md-3",
            meal_log_id=meal_by_other.id,
            food_id=food.id,
            servings=Decimal("1"),
        )
        op_by_other = MealLogRecordOperation(
            id="mrop-other",
            family_id="fam-meal-del",
            client_request_id="req-mrop-other",
            request_hash="h2",
            status=MealLogRecordStatus.APPLIED,
            target_kind=MealLogRecordTargetKind.NEW,
            meal_log_id=meal_by_other.id,
            result_json={"meal_log": {"id": meal_by_other.id, "row_version": 1}},
            created_by=other_user.id,
            applied_at=now,
            revertible_until=now + timedelta(minutes=30),
        )
        # Edited meal (row_version=2 while op recorded row_version=1)
        meal_edited = MealLog(
            id="meal-md-edited",
            family_id="fam-meal-del",
            date=date.today(),
            meal_type=MealType.LUNCH,
        )
        entry_edited = MealLogFood(
            id="mlf-md-4",
            meal_log_id=meal_edited.id,
            food_id=food.id,
            servings=Decimal("1"),
        )
        op_edited = MealLogRecordOperation(
            id="mrop-edited",
            family_id="fam-meal-del",
            client_request_id="req-mrop-edited",
            request_hash="h3",
            status=MealLogRecordStatus.APPLIED,
            target_kind=MealLogRecordTargetKind.NEW,
            meal_log_id=meal_edited.id,
            result_json={"meal_log": {"id": meal_edited.id, "row_version": 1}},
            created_by="user-md-1",
            applied_at=now,
            revertible_until=now + timedelta(minutes=30),
        )
        # Cook-created meal to verify GET /api/recipes flips can_revert -> False after delete
        meal_cooked = MealLog(
            id="meal-md-cooked",
            family_id="fam-meal-del",
            date=date.today(),
            meal_type=MealType.BREAKFAST,
        )
        entry_cooked = MealLogFood(
            id="mlf-md-5",
            meal_log_id=meal_cooked.id,
            food_id=food.id,
            servings=Decimal("1"),
        )
        cook_log = RecipeCookLog(
            id="cook-md-3",
            family_id="fam-meal-del",
            recipe_id=recipe.id,
            meal_log_id=meal_cooked.id,
            created_meal_entry_id=entry_cooked.id,
            meal_log_target_kind="new",
            completion_result_json={"post_state_refs": {"meal_log_row_version": 1}},
            cook_date=date.today(),
            meal_type=MealType.BREAKFAST,
            servings=Decimal("2"),
            status="applied",
            created_by="user-md-1",
            revertible_until=now + timedelta(minutes=45),
        )
        db.add_all([
            other_user,
            other_mem,
            recipe,
            food,
            meal_by_other,
            entry_other,
            op_by_other,
            meal_edited,
            entry_edited,
            op_edited,
            meal_cooked,
            entry_cooked,
            cook_log,
        ])
        db.commit()
        meal_edited.notes = "已补充评价"
        db.commit()
        assert meal_edited.row_version == 2

    # Non-actor non-owner member cannot revert another member's record
    c_other = client.get("/api/meal-logs/meal-md-other-actor/deletion-check")
    assert c_other.status_code == 200
    assert c_other.json()["has_active_revert_operation"] is False

    # Edited meal (row_version bumped) is no longer revertible
    c_edited = client.get("/api/meal-logs/meal-md-edited/deletion-check")
    assert c_edited.status_code == 200
    assert c_edited.json()["has_active_revert_operation"] is False

    # Before deleting meal_cooked, GET /api/recipes exposes can_revert=True
    recipes_before = client.get("/api/recipes").json()
    rec_before = next(r for r in recipes_before if r["id"] == "rec-md-3")
    assert rec_before["cook_logs"][0]["can_revert"] is True

    # Delete meal_cooked -> GET /api/recipes must now expose can_revert=False
    assert client.delete("/api/meal-logs/meal-md-cooked?expected_row_version=1").status_code == 204
    recipes_after = client.get("/api/recipes").json()
    rec_after = next(r for r in recipes_after if r["id"] == "rec-md-3")
    assert rec_after["cook_logs"][0]["can_revert"] is False


def test_meal_log_delete_downgrades_linked_plan_to_skipped_when_archived_or_duplicate_slot(
    meal_del_env: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, SessionLocal = meal_del_env
    now = utcnow()
    today = date.today()

    with SessionLocal() as db:
        archived_food = Food(
            id="food-md-archived",
            family_id="fam-meal-del",
            name="已归档菜",
            type=FoodType.READY_MADE.value,
            archived_at=now,
        )
        dup_food = Food(
            id="food-md-dup",
            family_id="fam-meal-del",
            name="重复槽位菜",
            type=FoodType.READY_MADE.value,
        )
        meal = MealLog(
            id="meal-md-plans",
            family_id="fam-meal-del",
            date=today,
            meal_type=MealType.DINNER,
        )
        e1 = MealLogFood(id="mlf-p1", meal_log_id=meal.id, food_id=archived_food.id, servings=Decimal("1"))
        e2 = MealLogFood(id="mlf-p2", meal_log_id=meal.id, food_id=dup_food.id, servings=Decimal("1"))
        plan_archived = FoodPlanItem(
            id="plan-for-archived",
            family_id="fam-meal-del",
            food_id=archived_food.id,
            plan_date=today,
            meal_type=MealType.DINNER,
            status="cooked",
            completed_at=now,
            meal_log_id=meal.id,
        )
        plan_dup_cooked = FoodPlanItem(
            id="plan-dup-cooked",
            family_id="fam-meal-del",
            food_id=dup_food.id,
            plan_date=today,
            meal_type=MealType.DINNER,
            status="cooked",
            completed_at=now,
            meal_log_id=meal.id,
        )
        plan_dup_existing = FoodPlanItem(
            id="plan-dup-existing",
            family_id="fam-meal-del",
            food_id=dup_food.id,
            plan_date=today,
            meal_type=MealType.DINNER,
            status="planned",
        )
        db.add_all([
            archived_food,
            dup_food,
            meal,
            e1,
            e2,
            plan_archived,
            plan_dup_cooked,
            plan_dup_existing,
        ])
        db.commit()

    resp = client.delete("/api/meal-logs/meal-md-plans?expected_row_version=1")
    assert resp.status_code == 204

    with SessionLocal() as db:
        p_arch = db.get(FoodPlanItem, "plan-for-archived")
        assert p_arch is not None
        assert p_arch.meal_log_id is None
        assert p_arch.completed_at is None
        assert p_arch.status == "skipped"

        p_dup = db.get(FoodPlanItem, "plan-dup-cooked")
        assert p_dup is not None
        assert p_dup.meal_log_id is None
        assert p_dup.completed_at is None
        assert p_dup.status == "skipped"

        # Existing planned slot untouched
        p_keep = db.get(FoodPlanItem, "plan-dup-existing")
        assert p_keep is not None
        assert p_keep.status == "planned"
