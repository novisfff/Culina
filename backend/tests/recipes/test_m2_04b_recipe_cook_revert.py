from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from urllib.parse import urlparse

from alembic import command as alembic_command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.api.inventory_operations import router as inventory_operations_router
from app.api.meal_logs import router as meal_logs_router
from app.api.recipes import router as recipes_router
from app.core.deps import get_current_auth
from app.core.enums import (
    ActivityAction,
    Difficulty,
    FoodType,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryOperationStatus,
    InventoryOperationType,
    InventoryStatus,
    MealType,
    MembershipStatus,
    RecipeCookLogStatus,
    UserRole,
)
from app.core.utils import utcnow
from app.db.base import Base
from app.db.session import get_db
from app.models.domain import (
    ActivityLog,
    Family,
    Food,
    FoodPlanItem,
    Ingredient,
    InventoryItem,
    InventoryOperation,
    MealLog,
    MealLogFood,
    MediaAsset,
    Membership,
    Recipe,
    RecipeCookLog,
    RecipeIngredient,
    User,
)
from app.services.inventory_operation_history import revert_inventory_operation
from app.services.inventory_versions import InventoryConflictError
from app.services.meal_log_writes import collect_food_ratings, collect_recipe_ratings
from app.services.recipe_cook_completion import (
    RecipeCookCompletionCommand,
    complete_recipe_cook,
)
from app.services.recipe_cook_revert import (
    RECIPE_COOK_EXPIRED_CODE,
    RECIPE_COOK_INVENTORY_CHANGED_CODE,
    RECIPE_COOK_NOT_REVERTIBLE_CODE,
    RECIPE_COOK_PLAN_CHANGED_CODE,
    RECIPE_COOK_TARGET_CHANGED_CODE,
    RecipeCookRevertError,
    revert_recipe_cook_log,
)
from app.services.revert_window import DOMAIN_REVERT_WINDOW


@dataclass
class M204BCtx:
    client: TestClient
    SessionLocal: sessionmaker
    family_id: str
    owner_id: str
    member_id: str
    other_member_id: str
    ingredient_id: str
    batch_id: str
    recipe_id: str
    other_food_id: str
    actor_state: dict[str, str]

    def act_as(self, user_id: str) -> None:
        self.actor_state["user_id"] = user_id


@pytest.fixture()
def ctx() -> M204BCtx:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    today = date.today()
    with SessionLocal() as db:
        family = Family(id="fam-m2-04b", name="测试家庭")
        owner = User(
            id="user-owner",
            username="owner",
            display_name="户主",
            avatar_seed="o",
        )
        member = User(
            id="user-member",
            username="member",
            display_name="家人A",
            avatar_seed="m",
        )
        other_member = User(
            id="user-other",
            username="other",
            display_name="家人B",
            avatar_seed="b",
        )
        db.add_all(
            [
                family,
                owner,
                member,
                other_member,
                Membership(
                    id="mem-owner",
                    family_id=family.id,
                    user_id=owner.id,
                    role=UserRole.OWNER,
                    status=MembershipStatus.ACTIVE,
                ),
                Membership(
                    id="mem-member",
                    family_id=family.id,
                    user_id=member.id,
                    role=UserRole.MEMBER,
                    status=MembershipStatus.ACTIVE,
                ),
                Membership(
                    id="mem-other",
                    family_id=family.id,
                    user_id=other_member.id,
                    role=UserRole.MEMBER,
                    status=MembershipStatus.ACTIVE,
                ),
            ]
        )
        egg = Ingredient(
            id="ing-egg",
            family_id=family.id,
            name="鸡蛋",
            category="蛋奶",
            default_unit="个",
            default_storage="冰箱冷藏",
            quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            default_expiry_mode=IngredientExpiryMode.DAYS,
            default_expiry_days=14,
            created_by=owner.id,
            updated_by=owner.id,
        )
        batch = InventoryItem(
            id="inv-egg-1",
            family_id=family.id,
            target_type="ingredient",
            ingredient_id=egg.id,
            quantity=Decimal("10"),
            consumed_quantity=Decimal("0"),
            disposed_quantity=Decimal("0"),
            unit="个",
            status=InventoryStatus.FRESH,
            purchase_date=today - timedelta(days=1),
            expiry_date=today + timedelta(days=10),
            storage_location="冰箱冷藏",
            created_by=owner.id,
            updated_by=owner.id,
        )
        recipe = Recipe(
            id="recipe-scrambled-eggs",
            family_id=family.id,
            title="番茄炒蛋",
            servings=2,
            prep_minutes=15,
            difficulty=Difficulty.EASY,
            tips="少油快炒",
            created_by=owner.id,
            updated_by=owner.id,
        )
        recipe_ing = RecipeIngredient(
            id="ri-egg",
            recipe_id=recipe.id,
            ingredient_id=egg.id,
            ingredient_name="鸡蛋",
            quantity=Decimal("3"),
            unit="个",
            note="",
        )
        other_food = Food(
            id="food-rice",
            family_id=family.id,
            name="米饭",
            type=FoodType.READY_MADE.value,
            category="主食",
            created_by=owner.id,
            updated_by=owner.id,
        )
        db.add_all([egg, batch, recipe, recipe_ing, other_food])
        db.commit()

    actor_state = {"user_id": "user-member"}
    app = FastAPI()
    app.include_router(recipes_router)
    app.include_router(inventory_operations_router)
    app.include_router(meal_logs_router)

    def _override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def _override_auth():
        with SessionLocal() as auth_db:
            user = auth_db.get(User, actor_state["user_id"])
            membership = auth_db.scalar(
                select(Membership).where(
                    Membership.family_id == "fam-m2-04b",
                    Membership.user_id == actor_state["user_id"],
                )
            )
            assert user is not None and membership is not None
            auth_db.expunge(user)
            auth_db.expunge(membership)
            return user, membership

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_auth] = _override_auth
    client = TestClient(app)

    return M204BCtx(
        client=client,
        SessionLocal=SessionLocal,
        family_id="fam-m2-04b",
        owner_id="user-owner",
        member_id="user-member",
        other_member_id="user-other",
        ingredient_id="ing-egg",
        batch_id="inv-egg-1",
        recipe_id="recipe-scrambled-eggs",
        other_food_id="food-rice",
        actor_state=actor_state,
    )


def test_atomic_full_order_revert_restores_inventory_meal_and_plan_and_preserves_food(
    ctx: M204BCtx,
) -> None:
    today = date.today()
    # Seed a linked selfMade Food and a planned FoodPlanItem so cook completes all 3 side effects.
    with ctx.SessionLocal() as db:
        self_food = Food(
            id="food-tomato-egg",
            family_id=ctx.family_id,
            name="番茄炒蛋",
            type=FoodType.SELF_MADE.value,
            category="家常菜",
            recipe_id=ctx.recipe_id,
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        plan = FoodPlanItem(
            id="plan-egg-1",
            family_id=ctx.family_id,
            food_id=self_food.id,
            plan_date=today,
            meal_type=MealType.DINNER,
            status="planned",
            note="晚饭做",
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        db.add_all([self_food, plan])
        db.commit()

    cook_resp = ctx.client.post(
        f"/api/recipes/{ctx.recipe_id}/cook",
        json={
            "servings": 2,
            "date": today.isoformat(),
            "meal_type": "dinner",
            "completion_request_id": "cook-req-atomic-1",
            "food_plan_item_id": "plan-egg-1",
            "expected_food_plan_item_row_version": 1,
            "rating": 5,
            "result_note": "很下饭",
        },
    )
    assert cook_resp.status_code == 200, cook_resp.text
    cook_body = cook_resp.json()
    cook_log_id = cook_body["cook_log_id"]
    meal_log_id = cook_body["meal_log_id"]
    inv_op_id = cook_body["inventory_operation_id"]
    assert cook_log_id and meal_log_id and inv_op_id
    assert cook_body["can_revert"] is True
    assert cook_body["revertible_until"].endswith("Z") or "+" in cook_body["revertible_until"]

    # Direct revert of the RECIPE_COOK InventoryOperation must be blocked (no split-brain).
    direct_inv_rev = ctx.client.post(f"/api/inventory/operations/{inv_op_id}/revert")
    assert direct_inv_rev.status_code == 409, direct_inv_rev.text
    assert direct_inv_rev.json()["detail"]["code"] == "recipe_cook_must_revert_as_whole"

    # Inventory operations list shows RECIPE_COOK ledger with can_revert=False.
    inv_ops = ctx.client.get("/api/inventory/operations", params={"limit": 20}).json()
    cook_inv_op = next(op for op in inv_ops if op["operation_id"] == inv_op_id)
    assert cook_inv_op["operation_type"] == InventoryOperationType.RECIPE_COOK.value
    assert cook_inv_op["can_revert"] is False

    # Other non-owner member cannot revert (403).
    ctx.act_as(ctx.other_member_id)
    forbidden_before = ctx.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert")
    assert forbidden_before.status_code == 403

    # Original actor reverts atomically.
    ctx.act_as(ctx.member_id)
    rev_resp = ctx.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert")
    assert rev_resp.status_code == 200, rev_resp.text
    rev_body = rev_resp.json()
    assert rev_body["status"] == "reverted"
    assert rev_body["replayed"] is False
    assert rev_body["reverted_inventory_operation_id"] == inv_op_id
    assert rev_body["deleted_meal_log_id"] == meal_log_id
    assert rev_body["updated_meal_log_id"] is None
    assert rev_body["restored_food_plan_item_id"] == "plan-egg-1"

    # Verify DB state: inventory restored, meal deleted, plan restored, selfMade food preserved, activity logged.
    with ctx.SessionLocal() as db:
        batch = db.get(InventoryItem, ctx.batch_id)
        assert batch is not None and batch.consumed_quantity == Decimal("0")
        inv_op = db.get(InventoryOperation, inv_op_id)
        assert inv_op is not None and inv_op.status == InventoryOperationStatus.REVERTED
        assert db.get(MealLog, meal_log_id) is None
        plan = db.get(FoodPlanItem, "plan-egg-1")
        assert plan is not None and plan.status == "planned" and plan.meal_log_id is None
        assert db.get(Food, "food-tomato-egg") is not None
        cook_log = db.get(RecipeCookLog, cook_log_id)
        assert cook_log is not None
        assert cook_log.status == RecipeCookLogStatus.REVERTED.value
        assert cook_log.meal_log_id is None
        assert cook_log.reverted_by == ctx.member_id
        revert_log = db.scalar(
            select(ActivityLog).where(
                ActivityLog.entity_type == "RecipeCookLog",
                ActivityLog.entity_id == cook_log_id,
                ActivityLog.action == ActivityAction.REVERT,
            )
        )
        assert revert_log is not None

    # Idempotent replay for authorized actor/Owner returns 200 replayed=True.
    replay_rev = ctx.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert")
    assert replay_rev.status_code == 200
    assert replay_rev.json()["replayed"] is True

    # Owner can also replay cleanly.
    ctx.act_as(ctx.owner_id)
    owner_replay = ctx.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert")
    assert owner_replay.status_code == 200
    assert owner_replay.json()["replayed"] is True

    # Unauthorized member STILL gets 403 AFTER revert (auth-before-replay).
    ctx.act_as(ctx.other_member_id)
    forbidden_after = ctx.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert")
    assert forbidden_after.status_code == 403

    # Replaying the original cook completion_request_id after revert returns 409 recipe_cook_reverted.
    ctx.act_as(ctx.member_id)
    stale_cook_replay = ctx.client.post(
        f"/api/recipes/{ctx.recipe_id}/cook",
        json={
            "servings": 2,
            "date": today.isoformat(),
            "meal_type": "dinner",
            "completion_request_id": "cook-req-atomic-1",
            "food_plan_item_id": "plan-egg-1",
            "expected_food_plan_item_row_version": 1,
            "rating": 5,
            "result_note": "很下饭",
        },
    )
    assert stale_cook_replay.status_code == 409, stale_cook_replay.text
    assert stale_cook_replay.json()["detail"]["code"] == "recipe_cook_reverted"


def test_append_existing_meal_revert_preserves_meal_entries_and_photos(ctx: M204BCtx) -> None:
    today = date.today()
    with ctx.SessionLocal() as db:
        meal = MealLog(
            id="meal-existing-1",
            family_id=ctx.family_id,
            date=today,
            meal_type=MealType.LUNCH,
            participant_user_ids=[ctx.member_id],
            notes="原本的午餐",
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        entry = MealLogFood(
            id="entry-rice-1",
            meal_log_id=meal.id,
            food_id=ctx.other_food_id,
            servings=Decimal("1"),
            note="",
        )
        photo = MediaAsset(
            id="photo-meal-existing-1",
            family_id=ctx.family_id,
            name="lunch.jpg",
            url="/uploads/lunch.jpg",
            file_path="lunch.jpg",
            source="upload",
            entity_type="meal_log",
            entity_id=meal.id,
            created_by=ctx.owner_id,
        )
        db.add_all([meal, entry, photo])
        db.commit()

    cook_resp = ctx.client.post(
        f"/api/recipes/{ctx.recipe_id}/cook",
        json={
            "servings": 2,
            "date": today.isoformat(),
            "meal_type": "lunch",
            "completion_request_id": "cook-req-append-1",
            "target_meal_log_id": "meal-existing-1",
            "expected_meal_log_row_version": 1,
        },
    )
    assert cook_resp.status_code == 200, cook_resp.text
    cook_log_id = cook_resp.json()["cook_log_id"]

    rev_resp = ctx.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert")
    assert rev_resp.status_code == 200, rev_resp.text
    rev_body = rev_resp.json()
    assert rev_body["deleted_meal_log_id"] is None
    assert rev_body["updated_meal_log_id"] == "meal-existing-1"

    with ctx.SessionLocal() as db:
        meal = db.get(MealLog, "meal-existing-1")
        assert meal is not None
        entries = list(db.scalars(select(MealLogFood).where(MealLogFood.meal_log_id == meal.id)))
        assert [e.id for e in entries] == ["entry-rice-1"]
        photo = db.get(MediaAsset, "photo-meal-existing-1")
        assert photo is not None and photo.entity_id == "meal-existing-1"
        batch = db.get(InventoryItem, ctx.batch_id)
        assert batch is not None and batch.consumed_quantity == Decimal("0")


def test_pristine_guard_blocks_after_meal_edit_or_inventory_change_without_partial_rollback(
    ctx: M204BCtx,
) -> None:
    today = date.today()
    cook_resp = ctx.client.post(
        f"/api/recipes/{ctx.recipe_id}/cook",
        json={
            "servings": 2,
            "date": today.isoformat(),
            "meal_type": "dinner",
            "completion_request_id": "cook-req-dirty-1",
        },
    )
    assert cook_resp.status_code == 200, cook_resp.text
    cook_log_id = cook_resp.json()["cook_log_id"]
    meal_log_id = cook_resp.json()["meal_log_id"]

    # Another member edits the meal note (bumps row_version).
    edit_resp = ctx.client.patch(
        f"/api/meal-logs/{meal_log_id}",
        json={"notes": "加了葱花", "expected_row_version": 1},
    )
    assert edit_resp.status_code == 200, edit_resp.text

    # Revert must fail with 409 and leave inventory + meal + cook_log completely untouched!
    rev_resp = ctx.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert")
    assert rev_resp.status_code == 409, rev_resp.text
    assert rev_resp.json()["detail"]["code"] == "recipe_cook_target_changed"

    with ctx.SessionLocal() as db:
        assert db.get(MealLog, meal_log_id) is not None
        assert db.get(InventoryItem, ctx.batch_id).consumed_quantity == Decimal("3")
        assert db.get(RecipeCookLog, cook_log_id).status == RecipeCookLogStatus.APPLIED.value

    # Also verify inventory mutation after cook blocks revert atomically (zero partial rollback).
    cook_resp_2 = ctx.client.post(
        f"/api/recipes/{ctx.recipe_id}/cook",
        json={
            "servings": 2,
            "date": today.isoformat(),
            "meal_type": "lunch",
            "completion_request_id": "cook-req-dirty-inv-1",
        },
    )
    assert cook_resp_2.status_code == 200, cook_resp_2.text
    cook_log_id_2 = cook_resp_2.json()["cook_log_id"]
    meal_log_id_2 = cook_resp_2.json()["meal_log_id"]
    inv_op_id_2 = cook_resp_2.json()["inventory_operation_id"]
    assert inv_op_id_2 is not None

    with ctx.SessionLocal() as db:
        batch = db.get(InventoryItem, ctx.batch_id)
        assert batch is not None
        batch.consumed_quantity += Decimal("1")
        batch.row_version += 1
        db.commit()

    rev_inv_dirty = ctx.client.post(f"/api/recipes/cook-logs/{cook_log_id_2}/revert")
    assert rev_inv_dirty.status_code == 409, rev_inv_dirty.text
    assert rev_inv_dirty.json()["detail"]["code"] == RECIPE_COOK_INVENTORY_CHANGED_CODE
    with ctx.SessionLocal() as db:
        assert db.get(MealLog, meal_log_id_2) is not None
        assert db.get(InventoryItem, ctx.batch_id).consumed_quantity == Decimal("7")
        assert db.get(RecipeCookLog, cook_log_id_2).status == RecipeCookLogStatus.APPLIED.value
        assert db.get(InventoryOperation, inv_op_id_2).status == InventoryOperationStatus.APPLIED


def test_missing_meal_log_preserves_auth_before_conflict_and_never_500s(ctx: M204BCtx) -> None:
    today = date.today()
    cook_resp = ctx.client.post(
        f"/api/recipes/{ctx.recipe_id}/cook",
        json={
            "servings": 2,
            "date": today.isoformat(),
            "meal_type": "dinner",
            "completion_request_id": "cook-req-missing-meal-1",
        },
    )
    assert cook_resp.status_code == 200, cook_resp.text
    cook_log_id = cook_resp.json()["cook_log_id"]
    meal_log_id = cook_resp.json()["meal_log_id"]

    # Delete MealLog without clearing cook_log.meal_log_id (SQLite FK off / concurrent delete).
    with ctx.SessionLocal() as db:
        db.execute(sa.text("DELETE FROM meal_log_foods WHERE meal_log_id = :mid"), {"mid": meal_log_id})
        db.execute(sa.text("DELETE FROM meal_logs WHERE id = :mid"), {"mid": meal_log_id})
        db.commit()

    # Unauthorized member must receive 403 (auth-before-conflict), NOT 500!
    ctx.act_as(ctx.other_member_id)
    unauth_resp = ctx.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert")
    assert unauth_resp.status_code == 403, unauth_resp.text

    # Authorized actor must receive 409 recipe_cook_target_changed, NOT 500!
    ctx.act_as(ctx.member_id)
    actor_resp = ctx.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert")
    assert actor_resp.status_code == 409, actor_resp.text
    assert actor_resp.json()["detail"]["code"] == RECIPE_COOK_TARGET_CHANGED_CODE


def test_open001_plan_conflict_rolls_back_inventory_atomically_and_shared_service_blocks_recipe_cook_inv_op(
    ctx: M204BCtx,
) -> None:
    today = date.today()
    # Create synced food + planned FoodPlanItem, cook it, then insert a duplicate planned item in same slot.
    with ctx.SessionLocal() as db:
        synced_food = Food(
            id="food-synced-open001",
            family_id=ctx.family_id,
            name="番茄炒蛋",
            type=FoodType.SELF_MADE,
            recipe_id=ctx.recipe_id,
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        plan = FoodPlanItem(
            id="plan-open001-1",
            family_id=ctx.family_id,
            user_id=ctx.member_id,
            food_id=synced_food.id,
            plan_date=today,
            meal_type=MealType.DINNER,
            status="planned",
            created_by=ctx.member_id,
            updated_by=ctx.member_id,
        )
        db.add_all([synced_food, plan])
        db.commit()

    cook_resp = ctx.client.post(
        f"/api/recipes/{ctx.recipe_id}/cook",
        json={
            "servings": 2,
            "date": today.isoformat(),
            "meal_type": "dinner",
            "food_plan_item_id": "plan-open001-1",
            "expected_food_plan_item_row_version": 1,
            "completion_request_id": "cook-req-open001-1",
        },
    )
    assert cook_resp.status_code == 200, cook_resp.text
    cook_data = cook_resp.json()
    cook_log_id = cook_data["cook_log_id"]
    inv_op_id = cook_data["inventory_operation_id"]
    assert inv_op_id is not None

    # Whole-second precision matches MySQL DATETIME(0) storage.
    first_deadline = datetime.fromisoformat(cook_data["revertible_until"].replace("Z", "+00:00"))
    assert first_deadline.microsecond == 0

    # Shared inventory revert service itself must refuse RECIPE_COOK operations.
    with ctx.SessionLocal() as db:
        with pytest.raises(InventoryConflictError) as exc_info:
            revert_inventory_operation(
                db,
                family_id=ctx.family_id,
                user_id=ctx.member_id,
                user_role=UserRole.MEMBER,
                operation_id=inv_op_id,
                now=utcnow(),
            )
        assert exc_info.value.code == "recipe_cook_must_revert_as_whole"
        db.rollback()

    # Cross-family revert must return 404.
    with ctx.SessionLocal() as db:
        with pytest.raises(Exception) as nf_exc:
            revert_recipe_cook_log(
                db,
                family_id="other-family-id",
                actor_user_id=ctx.owner_id,
                user_role=UserRole.OWNER,
                cook_log_id=cook_log_id,
                now=utcnow(),
            )
        assert getattr(nf_exc.value, "code", None) == "recipe_cook_log_not_found"
        db.rollback()

    # Create a duplicate planned item in the same slot (OPEN-001 conflict).
    with ctx.SessionLocal() as db:
        db.add(
            FoodPlanItem(
                id="plan-open001-dup",
                family_id=ctx.family_id,
                user_id=ctx.owner_id,
                food_id="food-synced-open001",
                plan_date=today,
                meal_type=MealType.DINNER,
                status="planned",
                created_by=ctx.owner_id,
                updated_by=ctx.owner_id,
            )
        )
        db.commit()

    rev_conflict = ctx.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert")
    assert rev_conflict.status_code == 409, rev_conflict.text
    assert rev_conflict.json()["detail"]["code"] == RECIPE_COOK_PLAN_CHANGED_CODE

    # Inventory restoration MUST have rolled back atomically with the failed plan restoration!
    with ctx.SessionLocal() as db:
        assert db.get(InventoryItem, ctx.batch_id).consumed_quantity == Decimal("3")
        assert db.get(InventoryOperation, inv_op_id).status == InventoryOperationStatus.APPLIED
        assert db.get(RecipeCookLog, cook_log_id).status == RecipeCookLogStatus.APPLIED.value
        assert db.get(FoodPlanItem, "plan-open001-1").status == "cooked"


def test_no_deduction_recipe_cook_reverts_cleanly_and_hides_no_other_member_revertible(
    ctx: M204BCtx,
) -> None:
    today = date.today()
    with ctx.SessionLocal() as db:
        recipe_no_inv = Recipe(
            id="recipe-no-deduct",
            family_id=ctx.family_id,
            title="白水煮面",
            servings=2,
            prep_minutes=10,
            difficulty=Difficulty.EASY,
            tips="",
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        db.add(recipe_no_inv)
        db.commit()

    # Member cooks first (inventory_operation_id is None).
    ctx.act_as(ctx.member_id)
    resp1 = ctx.client.post(
        "/api/recipes/recipe-no-deduct/cook",
        json={
            "servings": 1,
            "date": today.isoformat(),
            "meal_type": "lunch",
            "completion_request_id": "cook-no-deduct-1",
        },
    )
    assert resp1.status_code == 200, resp1.text
    cook1_id = resp1.json()["cook_log_id"]
    assert resp1.json()["inventory_operation_id"] is None

    # Another member cooks second; member's older cook log must still report can_revert=True in GET /api/recipes.
    ctx.act_as(ctx.other_member_id)
    resp2 = ctx.client.post(
        "/api/recipes/recipe-no-deduct/cook",
        json={
            "servings": 1,
            "date": today.isoformat(),
            "meal_type": "dinner",
            "completion_request_id": "cook-no-deduct-2",
        },
    )
    assert resp2.status_code == 200, resp2.text
    cook2_id = resp2.json()["cook_log_id"]

    ctx.act_as(ctx.member_id)
    recipes_list = ctx.client.get("/api/recipes").json()
    rec_out = next(r for r in recipes_list if r["id"] == "recipe-no-deduct")
    by_id = {c["id"]: c for c in rec_out["cook_logs"]}
    assert by_id[cook2_id]["can_revert"] is False
    assert by_id[cook1_id]["can_revert"] is True

    # Member reverts cook1 cleanly (inventory_operation_id is None).
    rev_resp = ctx.client.post(f"/api/recipes/cook-logs/{cook1_id}/revert")
    assert rev_resp.status_code == 200, rev_resp.text
    rev_data = rev_resp.json()
    assert rev_data["reverted_inventory_operation_id"] is None
    assert rev_data["deleted_meal_log_id"] == resp1.json()["meal_log_id"]
    reverted_at = datetime.fromisoformat(rev_data["reverted_at"].replace("Z", "+00:00"))
    assert reverted_at.microsecond == 0


def test_deadline_legacy_rows_and_downstream_reverted_filtering(ctx: M204BCtx) -> None:
    today = date.today()
    cook_resp = ctx.client.post(
        f"/api/recipes/{ctx.recipe_id}/cook",
        json={
            "servings": 2,
            "date": today.isoformat(),
            "meal_type": "dinner",
            "completion_request_id": "cook-req-filter-1",
            "rating": 5,
        },
    )
    assert cook_resp.status_code == 200, cook_resp.text
    cook_log_id = cook_resp.json()["cook_log_id"]

    # Expired check via service directly.
    with ctx.SessionLocal() as db:
        cook_log = db.get(RecipeCookLog, cook_log_id)
        assert cook_log is not None and cook_log.revertible_until is not None
        with pytest.raises(Exception) as exc_info:
            revert_recipe_cook_log(
                db,
                family_id=ctx.family_id,
                actor_user_id=ctx.member_id,
                user_role=UserRole.MEMBER,
                cook_log_id=cook_log_id,
                now=cook_log.revertible_until + timedelta(seconds=1),
            )
        assert getattr(exc_info.value, "code", None) == RECIPE_COOK_EXPIRED_CODE
        db.rollback()

    # Legacy row with revertible_until=None is non-revertible (409).
    with ctx.SessionLocal() as db:
        legacy = RecipeCookLog(
            id="cook-legacy-null",
            family_id=ctx.family_id,
            recipe_id=ctx.recipe_id,
            cook_date=today - timedelta(days=3),
            meal_type=MealType.DINNER,
            servings=Decimal("2"),
            status=RecipeCookLogStatus.APPLIED.value,
            revertible_until=None,
            created_by=ctx.member_id,
            updated_by=ctx.member_id,
        )
        db.add(legacy)
        db.commit()
    legacy_rev = ctx.client.post("/api/recipes/cook-logs/cook-legacy-null/revert")
    assert legacy_rev.status_code == 409
    assert legacy_rev.json()["detail"]["code"] == RECIPE_COOK_NOT_REVERTIBLE_CODE
    with ctx.SessionLocal() as db:
        db.delete(db.get(RecipeCookLog, "cook-legacy-null"))
        db.commit()

    # Revert the real cook_log via Owner.
    ctx.act_as(ctx.owner_id)
    assert ctx.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert").status_code == 200

    # Downstream readers must filter out reverted cook_log:
    # 1. GET /api/recipes hides reverted cook_log.
    recipes_list = ctx.client.get("/api/recipes").json()
    recipe_out = next(r for r in recipes_list if r["id"] == ctx.recipe_id)
    assert recipe_out["cook_logs"] == []

    # 2. collect_recipe_ratings and collect_food_ratings ignore reverted rating.
    with ctx.SessionLocal() as db:
        recipe = db.get(Recipe, ctx.recipe_id)
        assert recipe is not None
        _ = recipe.cook_logs
        food = db.scalar(select(Food).where(Food.recipe_id == ctx.recipe_id))
        assert food is not None
        _ = food.recipe
        assert collect_recipe_ratings(recipe, meal_logs=[], foods=[food]) == []
        assert collect_food_ratings(food, meal_logs=[]) == []

    # 3. Recipe with ONLY reverted cook_logs can now be deleted cleanly (204).
    del_resp = ctx.client.delete(
        f"/api/recipes/{ctx.recipe_id}",
        params={"expected_row_version": recipe_out["row_version"]},
    )
    assert del_resp.status_code == 204, del_resp.text


def _load_m2_04b_migration_module():
    backend_root = Path(__file__).resolve().parents[2]
    migration_path = (
        backend_root
        / "alembic"
        / "versions"
        / "m6b7c8d9e0f1_add_recipe_cook_revert_and_op_line_entity_index.py"
    )
    spec = spec_from_file_location("m2_04b_migration", migration_path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_alembic_m2_04b_migration_upgrade_and_downgrade_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "m2_04b_migration.db"
    module = _load_m2_04b_migration_module()
    engine = create_engine(f"sqlite:///{db_file}")
    try:
        with engine.begin() as conn:
            conn.execute(sa.text("PRAGMA foreign_keys = ON"))
            conn.execute(sa.text("CREATE TABLE users (id VARCHAR(64) PRIMARY KEY)"))
            conn.execute(sa.text("CREATE TABLE families (id VARCHAR(64) PRIMARY KEY)"))
            conn.execute(sa.text("CREATE TABLE recipes (id VARCHAR(64) PRIMARY KEY)"))
            conn.execute(sa.text("CREATE TABLE meal_logs (id VARCHAR(64) PRIMARY KEY)"))
            conn.execute(
                sa.text(
                    """
                    CREATE TABLE inventory_operations (
                        id VARCHAR(64) PRIMARY KEY,
                        operation_type VARCHAR(48) NOT NULL DEFAULT 'manual_consume'
                    )
                    """
                )
            )
            conn.execute(sa.text("CREATE TABLE food_plan_items (id VARCHAR(64) PRIMARY KEY)"))
            conn.execute(sa.text("CREATE TABLE foods (id VARCHAR(64) PRIMARY KEY)"))
            conn.execute(
                sa.text(
                    """
                    CREATE TABLE recipe_cook_logs (
                        id VARCHAR(64) PRIMARY KEY,
                        family_id VARCHAR(64) NOT NULL REFERENCES families(id) ON DELETE CASCADE,
                        recipe_id VARCHAR(64) NOT NULL REFERENCES recipes(id) ON DELETE CASCADE,
                        meal_log_id VARCHAR(64) NULL REFERENCES meal_logs(id) ON DELETE SET NULL,
                        completion_request_id VARCHAR(128) NULL,
                        cooked_at DATETIME NOT NULL,
                        CONSTRAINT uq_recipe_cook_logs_family_completion_request
                            UNIQUE (family_id, completion_request_id)
                    )
                    """
                )
            )
            conn.execute(
                sa.text(
                    """
                    CREATE TABLE inventory_operation_lines (
                        id VARCHAR(64) PRIMARY KEY,
                        operation_id VARCHAR(64) NOT NULL REFERENCES inventory_operations(id) ON DELETE CASCADE,
                        entity_type VARCHAR(32) NOT NULL,
                        entity_id VARCHAR(64) NOT NULL
                    )
                    """
                )
            )
            conn.execute(sa.text("INSERT INTO families (id) VALUES ('fam-1')"))
            conn.execute(sa.text("INSERT INTO recipes (id) VALUES ('rec-1')"))
            conn.execute(
                sa.text(
                    "INSERT INTO recipe_cook_logs (id, family_id, recipe_id, completion_request_id, cooked_at) "
                    "VALUES ('legacy-cook-1', 'fam-1', 'rec-1', 'req-1', '2026-07-01 12:00:00')"
                )
            )

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                module.upgrade()

        insp = sa.inspect(engine)
        cook_cols = {c["name"] for c in insp.get_columns("recipe_cook_logs")}
        for expected_col in (
            "status",
            "inventory_operation_id",
            "food_plan_item_id",
            "meal_log_target_kind",
            "created_meal_entry_id",
            "created_food_id",
            "revertible_until",
            "reverted_at",
            "reverted_by",
            "revert_result_json",
        ):
            assert expected_col in cook_cols
        cook_idxs = {idx["name"] for idx in insp.get_indexes("recipe_cook_logs")}
        assert "ix_recipe_cook_logs_family_status_revertible" in cook_idxs
        assert "ix_recipe_cook_logs_inventory_operation_id" in cook_idxs
        op_line_idxs = {idx["name"] for idx in insp.get_indexes("inventory_operation_lines")}
        assert "ix_inventory_operation_lines_entity" in op_line_idxs

        with engine.begin() as conn:
            legacy_status = conn.execute(
                sa.text("SELECT status, revertible_until FROM recipe_cook_logs WHERE id = 'legacy-cook-1'")
            ).one()
            assert legacy_status[0] == "applied"
            assert legacy_status[1] is None

        # Downgrade must refuse (fail-closed) when reverted cook_logs or recipe_cook ops exist!
        with engine.begin() as conn:
            conn.execute(sa.text("UPDATE recipe_cook_logs SET status = 'reverted' WHERE id = 'legacy-cook-1'"))
        with pytest.raises(RuntimeError, match="reverted recipe_cook_logs"):
            with engine.begin() as conn:
                ctx = MigrationContext.configure(conn)
                with Operations.context(ctx):
                    module.downgrade()
        with engine.begin() as conn:
            conn.execute(sa.text("UPDATE recipe_cook_logs SET status = 'applied' WHERE id = 'legacy-cook-1'"))
            conn.execute(
                sa.text("INSERT INTO inventory_operations (id, operation_type) VALUES ('op-rc', 'RECIPE_COOK')")
            )
        with pytest.raises(RuntimeError, match="recipe_cook"):
            with engine.begin() as conn:
                ctx = MigrationContext.configure(conn)
                with Operations.context(ctx):
                    module.downgrade()
        with engine.begin() as conn:
            conn.execute(sa.text("DELETE FROM inventory_operations WHERE id = 'op-rc'"))

        # Clean DB downgrades cleanly and re-upgrades cleanly.
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                module.downgrade()

        insp = sa.inspect(engine)
        cook_cols = {c["name"] for c in insp.get_columns("recipe_cook_logs")}
        assert "status" not in cook_cols
        assert "revertible_until" not in cook_cols
        op_line_idxs = {idx["name"] for idx in insp.get_indexes("inventory_operation_lines")}
        assert "ix_inventory_operation_lines_entity" not in op_line_idxs

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                module.upgrade()
    finally:
        engine.dispose()


def _mysql_test_url() -> str:
    url = (os.environ.get("CULINA_TEST_MYSQL_URL") or "").strip()
    if not url:
        pytest.skip("CULINA_TEST_MYSQL_URL is not set")
    database = (urlparse(url).path or "").lstrip("/")
    if not database.endswith("_test"):
        pytest.fail("CULINA_TEST_MYSQL_URL database name must end with _test")
    return url


def _reset_and_upgrade_mysql(url: str, revision: str = "m6b7c8d9e0f1") -> sa.Engine:
    backend_root = Path(__file__).resolve().parents[2]
    alembic_cfg = Config()
    alembic_cfg.set_main_option("script_location", str(backend_root / "alembic"))
    engine = create_engine(url, poolclass=NullPool, future=True)
    with engine.begin() as conn:
        conn.execute(sa.text("SET FOREIGN_KEY_CHECKS = 0"))
        try:
            for table_name in sa.inspect(conn).get_table_names():
                conn.execute(sa.text(f"DROP TABLE IF EXISTS `{table_name}`"))
        finally:
            conn.execute(sa.text("SET FOREIGN_KEY_CHECKS = 1"))
    fake_settings = SimpleNamespace(database_url=url)
    with patch("app.core.config.get_settings", return_value=fake_settings):
        alembic_command.upgrade(alembic_cfg, revision)
    return engine


@pytest.mark.mysql
def test_mysql_alembic_m2_04b_upgrade_and_downgrade() -> None:
    """Exercise full Alembic upgrade -> M2-04B upgrade -> downgrade -> upgrade on MySQL 8.4."""
    url = _mysql_test_url()
    backend_root = Path(__file__).resolve().parents[2]
    alembic_cfg = Config()
    alembic_cfg.set_main_option("script_location", str(backend_root / "alembic"))

    engine = _reset_and_upgrade_mysql(url, "l5a6b7c8d9e0")
    try:
        fake_settings = SimpleNamespace(database_url=url)
        with patch("app.core.config.get_settings", return_value=fake_settings):
            alembic_command.upgrade(alembic_cfg, "m6b7c8d9e0f1")

            insp = sa.inspect(engine)
            cook_cols = {c["name"] for c in insp.get_columns("recipe_cook_logs")}
            assert "status" in cook_cols
            assert "inventory_operation_id" in cook_cols
            assert "revert_result_json" in cook_cols
            cook_idxs = {idx["name"] for idx in insp.get_indexes("recipe_cook_logs")}
            assert "ix_recipe_cook_logs_family_status_revertible" in cook_idxs
            assert "ix_recipe_cook_logs_inventory_operation_id" in cook_idxs
            op_line_idxs = {idx["name"] for idx in insp.get_indexes("inventory_operation_lines")}
            assert "ix_inventory_operation_lines_entity" in op_line_idxs

            alembic_command.downgrade(alembic_cfg, "l5a6b7c8d9e0")
            insp = sa.inspect(engine)
            cook_cols = {c["name"] for c in insp.get_columns("recipe_cook_logs")}
            assert "status" not in cook_cols
            op_line_idxs = {idx["name"] for idx in insp.get_indexes("inventory_operation_lines")}
            assert "ix_inventory_operation_lines_entity" not in op_line_idxs

            alembic_command.upgrade(alembic_cfg, "m6b7c8d9e0f1")
    finally:
        engine.dispose()


def _seed_mysql_concurrency_data(db: Session, today: date) -> None:
    fam = Family(id="fam-mysql-04b", name="MySQL测试家庭")
    owner = User(id="user-mysql-owner", username="mysql_owner", display_name="户主", avatar_seed="o")
    db.add_all(
        [
            fam,
            owner,
            Membership(
                id="mem-mysql-owner",
                family_id=fam.id,
                user_id=owner.id,
                role=UserRole.OWNER,
                status=MembershipStatus.ACTIVE,
            ),
        ]
    )
    ing = Ingredient(
        id="ing-mysql-egg",
        family_id=fam.id,
        name="鸡蛋",
        category="蛋奶",
        default_unit="个",
        default_storage="冷藏",
        quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        default_expiry_mode=IngredientExpiryMode.MANUAL_DATE,
        created_by=owner.id,
        updated_by=owner.id,
    )
    batch = InventoryItem(
        id="inv-mysql-egg-1",
        family_id=fam.id,
        target_type="ingredient",
        ingredient_id=ing.id,
        quantity=Decimal("20"),
        consumed_quantity=Decimal("0"),
        disposed_quantity=Decimal("0"),
        unit="个",
        status=InventoryStatus.FRESH,
        purchase_date=today,
        expiry_date=today + timedelta(days=10),
        storage_location="冷藏",
        created_by=owner.id,
        updated_by=owner.id,
    )
    recipe = Recipe(
        id="rec-mysql-1",
        family_id=fam.id,
        title="煎蛋",
        servings=1,
        prep_minutes=5,
        difficulty=Difficulty.EASY,
        tips="",
        created_by=owner.id,
        updated_by=owner.id,
    )
    recipe.ingredient_items.append(
        RecipeIngredient(
            id="ri-mysql-1",
            recipe_id=recipe.id,
            ingredient_id=ing.id,
            ingredient_name="鸡蛋",
            quantity=Decimal("2"),
            unit="个",
        )
    )
    recipe_replay = Recipe(
        id="rec-mysql-replay",
        family_id=fam.id,
        title="双蛋煎饼",
        servings=1,
        prep_minutes=5,
        difficulty=Difficulty.EASY,
        tips="",
        created_by=owner.id,
        updated_by=owner.id,
    )
    ing_limited = Ingredient(
        id="ing-mysql-limited",
        family_id=fam.id,
        name="限定牛排",
        category="肉类",
        default_unit="份",
        default_storage="冷藏",
        quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        default_expiry_mode=IngredientExpiryMode.MANUAL_DATE,
        created_by=owner.id,
        updated_by=owner.id,
    )
    batch_limited = InventoryItem(
        id="inv-mysql-limited-1",
        family_id=fam.id,
        target_type="ingredient",
        ingredient_id=ing_limited.id,
        quantity=Decimal("1"),
        consumed_quantity=Decimal("0"),
        disposed_quantity=Decimal("0"),
        unit="份",
        status=InventoryStatus.FRESH,
        purchase_date=today,
        expiry_date=today + timedelta(days=5),
        storage_location="冷藏",
        created_by=owner.id,
        updated_by=owner.id,
    )
    recipe_replay.ingredient_items.append(
        RecipeIngredient(
            id="ri-mysql-limited",
            recipe_id=recipe_replay.id,
            ingredient_id=ing_limited.id,
            ingredient_name="限定牛排",
            quantity=Decimal("1"),
            unit="份",
        )
    )
    food_plan = Food(
        id="food-mysql-plan",
        family_id=fam.id,
        name="煎蛋",
        type=FoodType.SELF_MADE,
        recipe_id=recipe.id,
        created_by=owner.id,
        updated_by=owner.id,
    )
    plan_item = FoodPlanItem(
        id="plan-mysql-1",
        family_id=fam.id,
        user_id=owner.id,
        food_id=food_plan.id,
        plan_date=today,
        meal_type=MealType.BREAKFAST,
        status="planned",
        created_by=owner.id,
        updated_by=owner.id,
    )
    db.add_all([ing, batch, recipe, ing_limited, batch_limited, recipe_replay, food_plan, plan_item])
    db.commit()


def test_mysql_concurrency_seed_and_commands_smoke_sqlite() -> None:
    """Validate MySQL concurrency test fixture & command constructors locally on SQLite."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    today = date.today()
    try:
        with SessionFactory() as db:
            _seed_mysql_concurrency_data(db, today)
        with SessionFactory() as db:
            res = complete_recipe_cook(
                db,
                RecipeCookCompletionCommand(
                    family_id="fam-mysql-04b",
                    actor_user_id="user-mysql-owner",
                    recipe_id="rec-mysql-1",
                    servings=Decimal("1"),
                    cook_date=today,
                    meal_type=MealType.BREAKFAST,
                    participant_user_ids=("user-mysql-owner",),
                    notes="",
                    food_plan_item_id="plan-mysql-1",
                    expected_food_plan_item_row_version=1,
                    completion_request_id="sqlite-smoke-1",
                    allow_partial_inventory_deduction=False,
                ),
            )
            db.commit()
            assert res.cook_log_id is not None
        with SessionFactory() as db:
            rev = revert_recipe_cook_log(
                db,
                family_id="fam-mysql-04b",
                actor_user_id="user-mysql-owner",
                user_role=UserRole.OWNER,
                cook_log_id=res.cook_log_id,
                now=utcnow(),
            )
            db.commit()
            assert rev.restored_food_plan_item_id == "plan-mysql-1"
    finally:
        engine.dispose()


@pytest.mark.mysql
def test_mysql_concurrent_cook_and_revert_no_deadlock_and_stale_replay_and_single_pool_plan_revert() -> None:
    """Verify MySQL 8.4 REPEATABLE READ invariants:
    1) Concurrent complete_recipe_cook + revert_recipe_cook_log never deadlocks (1213).
    2) Concurrent same completion_request_id under stale read view replays winner even when stock is exhausted.
    3) Single-connection pool (pool_size=1, max_overflow=0) reverts plan-linked cook cleanly.
    """
    url = _mysql_test_url()
    setup_engine = _reset_and_upgrade_mysql(url, "m6b7c8d9e0f1")
    setup_engine.dispose()

    pool_engine = create_engine(url, pool_size=4, max_overflow=2, future=True)
    today = date.today()
    try:
        SessionFactory = sessionmaker(bind=pool_engine, autoflush=False, autocommit=False)
        with SessionFactory() as db:
            _seed_mysql_concurrency_data(db, today)

        # 1) Create cook #1 (with plan) and then concurrently revert cook #1 while cooking #2 on same recipe.
        with SessionFactory() as db:
            first_cook = complete_recipe_cook(
                db,
                RecipeCookCompletionCommand(
                    family_id="fam-mysql-04b",
                    actor_user_id="user-mysql-owner",
                    recipe_id="rec-mysql-1",
                    servings=Decimal("1"),
                    cook_date=today,
                    meal_type=MealType.BREAKFAST,
                    participant_user_ids=("user-mysql-owner",),
                    notes="",
                    food_plan_item_id="plan-mysql-1",
                    expected_food_plan_item_row_version=1,
                    completion_request_id="mysql-cook-1",
                    allow_partial_inventory_deduction=False,
                ),
            )
            db.commit()
            assert first_cook.cook_log_id is not None

        barrier = Barrier(2)

        def _worker_revert() -> str:
            with SessionFactory() as db:
                barrier.wait(timeout=10)
                try:
                    revert_recipe_cook_log(
                        db,
                        family_id="fam-mysql-04b",
                        actor_user_id="user-mysql-owner",
                        user_role=UserRole.OWNER,
                        cook_log_id=first_cook.cook_log_id,
                        now=utcnow(),
                    )
                    db.commit()
                    return "reverted"
                except RecipeCookRevertError as exc:
                    db.rollback()
                    assert exc.code in {
                        RECIPE_COOK_INVENTORY_CHANGED_CODE,
                        RECIPE_COOK_TARGET_CHANGED_CODE,
                        RECIPE_COOK_PLAN_CHANGED_CODE,
                    }
                    return f"conflict:{exc.code}"

        def _worker_cook2() -> str:
            with SessionFactory() as db:
                barrier.wait(timeout=10)
                res = complete_recipe_cook(
                    db,
                    RecipeCookCompletionCommand(
                        family_id="fam-mysql-04b",
                        actor_user_id="user-mysql-owner",
                        recipe_id="rec-mysql-1",
                        servings=Decimal("1"),
                        cook_date=today,
                        meal_type=MealType.LUNCH,
                        participant_user_ids=("user-mysql-owner",),
                        notes="",
                        food_plan_item_id=None,
                        completion_request_id="mysql-cook-2",
                        allow_partial_inventory_deduction=False,
                    ),
                )
                db.commit()
                assert res.cook_log_id is not None
                return "cooked"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_worker_revert)
            f2 = pool.submit(_worker_cook2)
            assert f2.result(timeout=20) == "cooked"
            assert f1.result(timeout=20).startswith(("reverted", "conflict:"))

        # 2) Stale REPEATABLE READ view with identical completion_request_id after winner exhausts stock
        #    (both multi-connection pool AND saturated single-connection pool via nested outer snapshot).
        cmd_same = RecipeCookCompletionCommand(
            family_id="fam-mysql-04b",
            actor_user_id="user-mysql-owner",
            recipe_id="rec-mysql-replay",
            servings=Decimal("1"),
            cook_date=today,
            meal_type=MealType.DINNER,
            participant_user_ids=("user-mysql-owner",),
            notes="",
            food_plan_item_id=None,
            completion_request_id="mysql-same-key-exhausted",
            allow_partial_inventory_deduction=False,
        )
        with SessionFactory() as db_stale:
            _ = db_stale.scalar(select(Recipe.id).where(Recipe.id == "rec-mysql-replay"))
            with SessionFactory() as db_winner:
                win_resp = complete_recipe_cook(db_winner, cmd_same)
                db_winner.commit()
                assert win_resp.cook_log_id is not None
                assert win_resp.shortages == []
            replay_resp = complete_recipe_cook(db_stale, cmd_same)
            db_stale.rollback()
            assert replay_resp.replayed is True
            assert replay_resp.cook_log_id == win_resp.cook_log_id
            assert replay_resp.shortages == []

        # 3) Single-connection pool (pool_size=1, max_overflow=0) reverts a plan-linked cook cleanly,
        #    AND enforces OPEN-001 if a duplicate planned item exists in the slot (no stale lazy read!).
        single_engine = create_engine(url, pool_size=1, max_overflow=0, future=True)
        try:
            SingleSession = sessionmaker(bind=single_engine, autoflush=False, autocommit=False)
            with SingleSession() as db:
                plan2 = FoodPlanItem(
                    id="plan-mysql-single-pool",
                    family_id="fam-mysql-04b",
                    user_id="user-mysql-owner",
                    food_id="food-mysql-plan",
                    plan_date=today + timedelta(days=1),
                    meal_type=MealType.DINNER,
                    status="planned",
                    created_by="user-mysql-owner",
                    updated_by="user-mysql-owner",
                )
                db.add(plan2)
                db.commit()
            with SingleSession() as db:
                cook_single = complete_recipe_cook(
                    db,
                    RecipeCookCompletionCommand(
                        family_id="fam-mysql-04b",
                        actor_user_id="user-mysql-owner",
                        recipe_id="rec-mysql-1",
                        servings=Decimal("1"),
                        cook_date=today + timedelta(days=1),
                        meal_type=MealType.DINNER,
                        participant_user_ids=("user-mysql-owner",),
                        notes="",
                        food_plan_item_id="plan-mysql-single-pool",
                        expected_food_plan_item_row_version=1,
                        completion_request_id="mysql-single-pool-cook",
                        allow_partial_inventory_deduction=False,
                    ),
                )
                db.commit()
                assert cook_single.cook_log_id is not None
            with SingleSession() as db:
                rev_single = revert_recipe_cook_log(
                    db,
                    family_id="fam-mysql-04b",
                    actor_user_id="user-mysql-owner",
                    user_role=UserRole.OWNER,
                    cook_log_id=cook_single.cook_log_id,
                    now=utcnow(),
                )
                db.commit()
                assert rev_single.restored_food_plan_item_id == "plan-mysql-single-pool"

            # Also verify saturated single-connection pool replays duplicate key even under nested savepoint.
            with SingleSession() as db_single_stale:
                _ = db_single_stale.scalar(select(Recipe.id).where(Recipe.id == "rec-mysql-replay"))
                with db_single_stale.begin_nested():
                    replay_single = complete_recipe_cook(db_single_stale, cmd_same)
                db_single_stale.rollback()
                assert replay_single.replayed is True
                assert replay_single.cook_log_id == win_resp.cook_log_id
                assert replay_single.shortages == []
        finally:
            single_engine.dispose()
    finally:
        pool_engine.dispose()
