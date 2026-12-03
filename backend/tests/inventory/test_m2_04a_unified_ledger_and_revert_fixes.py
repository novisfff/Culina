from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.foods import router as foods_router
from app.api.inventory import router as inventory_router
from app.api.inventory_operations import router as inventory_operations_router
from app.api.meal_log_recording import router as meal_log_recording_router
from app.core.deps import get_current_auth
from app.core.enums import (
    AiMode,
    FoodType,
    IngredientQuantityTrackingMode,
    InventoryOperationStatus,
    InventoryOperationType,
    InventoryStatus,
    InventoryTargetType,
    MealType,
    MediaSource,
    MembershipStatus,
    UserRole,
)
from app.core.utils import utcnow
from app.db.base import Base
from app.db.session import get_db
from app.models.domain import (
    AIConversation,
    AIMessage,
    AIOperation,
    AITaskDraft,
    Family,
    Food,
    FoodPlanItem,
    Ingredient,
    InventoryItem,
    InventoryOperation,
    MealLog,
    MediaAsset,
    Membership,
    Recipe,
    RecipeCookLog,
    User,
)
from app.services.ai_operations.inventory import execute_inventory_operation_draft_with_ledger
from app.services.ai_revert.adapters.inventory_operation_ref import (
    InventoryOperationRefAdapter,
    _later_inventory_operation_is_dependency,
)
from app.services.ai_revert.adapters.simple_meal import SimpleMealRevertAdapter
from app.services.ai_revert.adapters.simple_plan import SimplePlanRevertAdapter
from app.services.ai_revert.coordinator import AIRevertCoordinator
from app.services.ai_revert.errors import AIRevertError
from app.services.ai_revert.types import AIRevertContext
from app.services.inventory_operation_history import (
    InventoryOperationPermissionError,
    revert_inventory_operation,
)
from app.services.inventory_operations import apply_inventory_quantity_operation
from app.services.inventory_usage import remaining_quantity
from app.services.revert_window import DOMAIN_REVERT_WINDOW, DOMAIN_REVERT_WINDOW_SECONDS


@dataclass
class M204ACtx:
    client: TestClient
    SessionLocal: sessionmaker
    engine: object
    family_id: str
    owner_id: str
    member_id: str
    other_member_id: str
    ingredient_id: str
    second_ingredient_id: str
    food_id: str
    second_food_id: str
    recipe_id: str
    actor_state: dict[str, str]


@pytest.fixture
def ctx() -> Iterator[M204ACtx]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    with SessionLocal() as db:
        family = Family(id="fam-m2-04a", name="测试家庭")
        owner = User(
            id="user-owner",
            username="owner",
            display_name="户主",
        )
        member = User(
            id="user-member",
            username="member",
            display_name="成员甲",
        )
        other_member = User(
            id="user-other",
            username="other",
            display_name="成员乙",
        )
        db.add_all([family, owner, member, other_member])
        db.flush()
        db.add_all(
            [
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
        ing1 = Ingredient(
            id="ing-egg",
            family_id=family.id,
            name="鸡蛋",
            category="蛋奶",
            default_unit="个",
            quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            default_storage="冷藏",
            created_by=owner.id,
            updated_by=owner.id,
        )
        ing2 = Ingredient(
            id="ing-milk",
            family_id=family.id,
            name="牛奶",
            category="蛋奶",
            default_unit="ml",
            quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            default_storage="冷藏",
            created_by=owner.id,
            updated_by=owner.id,
        )
        food1 = Food(
            id="food-dumpling",
            family_id=family.id,
            name="速冻水饺",
            type=FoodType.READY_MADE,
            category="主食",
            default_unit="袋",
            default_storage="冷冻",
            created_by=owner.id,
            updated_by=owner.id,
        )
        food2 = Food(
            id="food-noodle",
            family_id=family.id,
            name="番茄鸡蛋面",
            type=FoodType.SELF_MADE,
            category="主食",
            default_unit="份",
            default_storage="",
            created_by=owner.id,
            updated_by=owner.id,
        )
        db.add_all([ing1, ing2, food1, food2])
        db.commit()

    actor_state = {"user_id": "user-owner"}

    def override_get_db() -> Iterator[Session]:
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def override_get_current_auth() -> tuple[User, Membership]:
        with SessionLocal() as db:
            user = db.get(User, actor_state["user_id"])
            membership = db.scalar(
                select(Membership).where(
                    Membership.family_id == "fam-m2-04a",
                    Membership.user_id == actor_state["user_id"],
                )
            )
            assert user is not None and membership is not None
            db.expunge(user)
            db.expunge(membership)
            return user, membership

    test_app = FastAPI()
    test_app.include_router(inventory_router)
    test_app.include_router(inventory_operations_router)
    test_app.include_router(foods_router)
    test_app.include_router(meal_log_recording_router)
    test_app.dependency_overrides[get_db] = override_get_db
    test_app.dependency_overrides[get_current_auth] = override_get_current_auth
    try:
        with TestClient(test_app) as client:
            yield M204ACtx(
                client=client,
                SessionLocal=SessionLocal,
                engine=engine,
                family_id="fam-m2-04a",
                owner_id="user-owner",
                member_id="user-member",
                other_member_id="user-other",
                ingredient_id="ing-egg",
                second_ingredient_id="ing-milk",
                food_id="food-dumpling",
                second_food_id="food-noodle",
                recipe_id="recipe-noodle",
                actor_state=actor_state,
            )
    finally:
        test_app.dependency_overrides.clear()
        engine.dispose()


def _latest_op(db: Session, family_id: str) -> InventoryOperation:
    op = db.scalar(
        select(InventoryOperation)
        .where(InventoryOperation.family_id == family_id)
        .order_by(InventoryOperation.applied_at.desc(), InventoryOperation.id.desc())
        .limit(1)
    )
    assert op is not None
    return op


def test_unified_one_hour_revert_window_constant_and_boundary(ctx: M204ACtx) -> None:
    assert DOMAIN_REVERT_WINDOW_SECONDS == 3600
    assert DOMAIN_REVERT_WINDOW == timedelta(hours=1)

    now = datetime(2026, 8, 24, 9, 0, tzinfo=timezone.utc)
    with ctx.SessionLocal() as db:
        item = InventoryItem(
            id="inv-win-1",
            family_id=ctx.family_id,
            target_type=InventoryTargetType.INGREDIENT.value,
            ingredient_id=ctx.ingredient_id,
            quantity=Decimal("10"),
            consumed_quantity=Decimal("0"),
            disposed_quantity=Decimal("0"),
            unit="个",
            status=InventoryStatus.FRESH,
            purchase_date=date(2026, 8, 24),
            storage_location="冷藏",
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        db.add(item)
        db.commit()

        op = apply_inventory_quantity_operation(
            db,
            family_id=ctx.family_id,
            actor_user_id=ctx.owner_id,
            operation_type="consume",
            ingredient_id=ctx.ingredient_id,
            inventory_item_id=item.id,
            quantity=Decimal("2"),
            unit="个",
            client_request_id="win-test-1",
            now=now,
        )
        db.commit()
        op_id = op.id

        # 61 minutes -> expired.
        from app.services.inventory_versions import InventoryConflictError

        with pytest.raises(InventoryConflictError) as expired_exc:
            revert_inventory_operation(
                db,
                family_id=ctx.family_id,
                user_id=ctx.owner_id,
                user_role=UserRole.OWNER,
                operation_id=op_id,
                now=now + timedelta(minutes=61),
            )
        assert expired_exc.value.code == "operation_expired"
        db.rollback()

        # 59 minutes -> allowed and reverts cleanly!
        reverted = revert_inventory_operation(
            db,
            family_id=ctx.family_id,
            user_id=ctx.owner_id,
            user_role=UserRole.OWNER,
            operation_id=op_id,
            now=now + timedelta(minutes=59),
        )
        db.commit()
        assert reverted.status == InventoryOperationStatus.REVERTED
        db.expire_all()
        refreshed = db.get(InventoryItem, item.id)
        assert refreshed is not None and refreshed.consumed_quantity == Decimal("0")


def test_all_eight_direct_rest_inventory_writes_record_and_revert_ledgers(ctx: M204ACtx) -> None:
    today = date.today()
    past_expiry = today - timedelta(days=2)
    future_expiry = today + timedelta(days=5)

    # 1. POST /api/inventory -> BATCH_CREATE + idempotency + hash conflict + revert
    create_payload = {
        "ingredient_id": ctx.ingredient_id,
        "quantity": 6,
        "unit": "个",
        "status": "fresh",
        "purchase_date": today.isoformat(),
        "expiry_date": future_expiry.isoformat(),
        "storage_location": "冷藏",
        "notes": "刚买",
        "low_stock_threshold": 2,
        "client_request_id": "rest-create-1",
    }
    res1 = ctx.client.post("/api/inventory", json=create_payload)
    assert res1.status_code == 201, res1.text
    created_item = res1.json()
    # Replay same client_request_id + same payload -> returns same batch without duplicate.
    replay1 = ctx.client.post("/api/inventory", json=create_payload)
    assert replay1.status_code == 201, replay1.text
    assert replay1.json()["id"] == created_item["id"]
    # Different payload + same client_request_id -> structured 409 idempotency_key_reused.
    conflict1 = ctx.client.post("/api/inventory", json={**create_payload, "quantity": 9})
    assert conflict1.status_code == 409, conflict1.text
    assert conflict1.json()["detail"]["code"] == "idempotency_key_reused"

    with ctx.SessionLocal() as db:
        op = _latest_op(db, ctx.family_id)
        assert op.operation_type == InventoryOperationType.BATCH_CREATE
        op_id = op.id

    rev1 = ctx.client.post(f"/api/inventory/operations/{op_id}/revert")
    assert rev1.status_code == 200, rev1.text
    assert rev1.json()["status"] == "reverted"
    with ctx.SessionLocal() as db:
        assert db.get(InventoryItem, created_item["id"]) is None
    # Retrying a reverted client_request_id returns 409 operation_reverted.
    reverted_retry = ctx.client.post("/api/inventory", json=create_payload)
    assert reverted_retry.status_code == 409

    # Recreate batch (non-expired) for consume, dispose, expiry-date, dispose-expired
    batch_res = ctx.client.post(
        "/api/inventory",
        json={
            "ingredient_id": ctx.ingredient_id,
            "quantity": 10,
            "unit": "个",
            "status": "fresh",
            "purchase_date": (today - timedelta(days=5)).isoformat(),
            "expiry_date": future_expiry.isoformat(),
            "storage_location": "冷藏",
        },
    )
    assert batch_res.status_code == 201, batch_res.text
    batch = batch_res.json()

    # 2. POST /api/inventory/consume -> CONSUME + idempotency + revert
    consume_payload = {
        "ingredient_id": ctx.ingredient_id,
        "quantity": 3,
        "unit": "个",
        "client_request_id": "rest-consume-1",
    }
    res2 = ctx.client.post("/api/inventory/consume", json=consume_payload)
    assert res2.status_code == 200, res2.text
    assert res2.json()["consumed_quantity"] == 3.0
    replay2 = ctx.client.post("/api/inventory/consume", json=consume_payload)
    assert replay2.status_code == 200
    assert replay2.json() == res2.json()
    with ctx.SessionLocal() as db:
        op = _latest_op(db, ctx.family_id)
        assert op.operation_type == InventoryOperationType.CONSUME
        op_id = op.id
        assert db.get(InventoryItem, batch["id"]).consumed_quantity == Decimal("3")
    assert ctx.client.post(f"/api/inventory/operations/{op_id}/revert").status_code == 200
    with ctx.SessionLocal() as db:
        refreshed = db.get(InventoryItem, batch["id"])
        assert refreshed is not None and refreshed.consumed_quantity == Decimal("0")
        batch_rv = int(refreshed.row_version)

    # 3. POST /api/inventory/dispose -> DISPOSE + idempotency + revert
    dispose_payload = {
        "inventory_item_id": batch["id"],
        "expected_row_version": batch_rv,
        "quantity": 2,
        "unit": "个",
        "reason": "破损",
        "client_request_id": "rest-dispose-1",
    }
    res3 = ctx.client.post("/api/inventory/dispose", json=dispose_payload)
    assert res3.status_code == 200, res3.text
    assert res3.json()["remaining_quantity"] == 8.0
    replay3 = ctx.client.post("/api/inventory/dispose", json=dispose_payload)
    assert replay3.status_code == 200
    assert replay3.json() == res3.json()
    with ctx.SessionLocal() as db:
        op = _latest_op(db, ctx.family_id)
        assert op.operation_type == InventoryOperationType.DISPOSE
        op_id = op.id
    assert ctx.client.post(f"/api/inventory/operations/{op_id}/revert").status_code == 200
    with ctx.SessionLocal() as db:
        refreshed = db.get(InventoryItem, batch["id"])
        assert refreshed is not None and refreshed.disposed_quantity == Decimal("0")
        batch_rv = int(refreshed.row_version)

    # 4. PATCH /api/inventory/{id}/expiry-date -> EXPIRY_ADJUST (no-op keeps idempotency row, hidden from history) + revert
    visible_ops_before_noop = len(ctx.client.get("/api/inventory/operations", params={"limit": 50}).json())
    noop_res = ctx.client.patch(
        f"/api/inventory/{batch['id']}/expiry-date",
        json={"expiry_date": future_expiry.isoformat(), "expected_row_version": batch_rv},
    )
    assert noop_res.status_code == 200, noop_res.text
    assert (
        len(ctx.client.get("/api/inventory/operations", params={"limit": 50}).json())
        == visible_ops_before_noop
    )

    res4 = ctx.client.patch(
        f"/api/inventory/{batch['id']}/expiry-date",
        json={
            "expiry_date": past_expiry.isoformat(),
            "expected_row_version": batch_rv,
            "client_request_id": "rest-expiry-1",
        },
    )
    assert res4.status_code == 200, res4.text
    assert res4.json()["expiry_date"] == past_expiry.isoformat()
    replay4 = ctx.client.patch(
        f"/api/inventory/{batch['id']}/expiry-date",
        json={
            "expiry_date": past_expiry.isoformat(),
            "expected_row_version": batch_rv,
            "client_request_id": "rest-expiry-1",
        },
    )
    assert replay4.status_code == 200
    with ctx.SessionLocal() as db:
        op = _latest_op(db, ctx.family_id)
        assert op.operation_type == InventoryOperationType.EXPIRY_ADJUST
        op_id = op.id
    assert ctx.client.post(f"/api/inventory/operations/{op_id}/revert").status_code == 200
    with ctx.SessionLocal() as db:
        refreshed = db.get(InventoryItem, batch["id"])
        assert refreshed is not None and refreshed.expiry_date == future_expiry
        batch_rv = int(refreshed.row_version)

    # Set expiry to past_expiry so we can test dispose-expired cleanly.
    exp_prep = ctx.client.patch(
        f"/api/inventory/{batch['id']}/expiry-date",
        json={"expiry_date": past_expiry.isoformat(), "expected_row_version": batch_rv},
    )
    assert exp_prep.status_code == 200
    batch_rv = exp_prep.json()["row_version"]

    # 5. POST /api/inventory/dispose-expired (ingredient) -> DISPOSE + revert
    dispose_exp_payload = {
        "ingredient_id": ctx.ingredient_id,
        "items": [{"inventory_item_id": batch["id"], "expected_row_version": batch_rv}],
        "client_request_id": "rest-dispose-exp-1",
    }
    res5 = ctx.client.post("/api/inventory/dispose-expired", json=dispose_exp_payload)
    assert res5.status_code == 200, res5.text
    assert res5.json()["disposed_count"] == 1
    replay5 = ctx.client.post("/api/inventory/dispose-expired", json=dispose_exp_payload)
    assert replay5.status_code == 200 and replay5.json() == res5.json()
    with ctx.SessionLocal() as db:
        op = _latest_op(db, ctx.family_id)
        assert op.operation_type == InventoryOperationType.DISPOSE
        op_id = op.id
        assert remaining_quantity(db.get(InventoryItem, batch["id"])) == Decimal("0")
    assert ctx.client.post(f"/api/inventory/operations/{op_id}/revert").status_code == 200
    with ctx.SessionLocal() as db:
        assert remaining_quantity(db.get(InventoryItem, batch["id"])) == Decimal("10")

    # 6. POST /api/foods/{food_id}/stock/restock -> RESTOCK + idempotency + revert
    with ctx.SessionLocal() as db:
        food_rv = int(db.get(Food, ctx.food_id).row_version)
    restock_payload = {
        "quantity": 4,
        "unit": "袋",
        "expiry_date": past_expiry.isoformat(),
        "storage_location": "冷冻",
        "expected_row_version": food_rv,
        "client_request_id": "rest-food-restock-1",
    }
    res6 = ctx.client.post(f"/api/foods/{ctx.food_id}/stock/restock", json=restock_payload)
    assert res6.status_code == 200, res6.text
    assert res6.json()["stock_quantity"] == 4.0
    replay6 = ctx.client.post(f"/api/foods/{ctx.food_id}/stock/restock", json=restock_payload)
    assert replay6.status_code == 200 and replay6.json()["stock_quantity"] == 4.0
    with ctx.SessionLocal() as db:
        op = _latest_op(db, ctx.family_id)
        assert op.operation_type == InventoryOperationType.RESTOCK
        op_id = op.id
    assert ctx.client.post(f"/api/inventory/operations/{op_id}/revert").status_code == 200
    with ctx.SessionLocal() as db:
        food_batches = list(
            db.scalars(select(InventoryItem).where(InventoryItem.food_id == ctx.food_id))
        )
        assert food_batches == []
        food_rv = int(db.get(Food, ctx.food_id).row_version)

    # Restock again for food consume, food dispose, and food expiry-date/dispose-expired
    res_seed_food = ctx.client.post(
        f"/api/foods/{ctx.food_id}/stock/restock",
        json={
            "quantity": 5,
            "unit": "袋",
            "expiry_date": past_expiry.isoformat(),
            "storage_location": "冷冻",
            "expected_row_version": food_rv,
        },
    )
    assert res_seed_food.status_code == 200, res_seed_food.text
    food_rv = res_seed_food.json()["row_version"]

    # 7. POST /api/foods/{food_id}/stock/consume -> CONSUME + revert
    food_consume_payload = {
        "quantity": 2,
        "unit": "袋",
        "note": "宵夜",
        "expected_row_version": food_rv,
        "client_request_id": "rest-food-consume-1",
    }
    res7 = ctx.client.post(f"/api/foods/{ctx.food_id}/stock/consume", json=food_consume_payload)
    assert res7.status_code == 200, res7.text
    assert res7.json()["stock_quantity"] == 3.0
    replay7 = ctx.client.post(f"/api/foods/{ctx.food_id}/stock/consume", json=food_consume_payload)
    assert replay7.status_code == 200 and replay7.json()["stock_quantity"] == 3.0
    with ctx.SessionLocal() as db:
        op = _latest_op(db, ctx.family_id)
        assert op.operation_type == InventoryOperationType.CONSUME
        op_id = op.id
    assert ctx.client.post(f"/api/inventory/operations/{op_id}/revert").status_code == 200
    with ctx.SessionLocal() as db:
        food_batch = db.scalar(select(InventoryItem).where(InventoryItem.food_id == ctx.food_id))
        assert food_batch is not None and remaining_quantity(food_batch) == Decimal("5")
        food_rv = int(db.get(Food, ctx.food_id).row_version)

    # 8. POST /api/foods/{food_id}/stock/dispose -> DISPOSE + revert
    food_dispose_payload = {
        "quantity": 1,
        "unit": "袋",
        "reason": "漏气",
        "expected_row_version": food_rv,
        "client_request_id": "rest-food-dispose-1",
    }
    res8 = ctx.client.post(f"/api/foods/{ctx.food_id}/stock/dispose", json=food_dispose_payload)
    assert res8.status_code == 200, res8.text
    assert res8.json()["stock_quantity"] == 4.0
    replay8 = ctx.client.post(f"/api/foods/{ctx.food_id}/stock/dispose", json=food_dispose_payload)
    assert replay8.status_code == 200 and replay8.json()["stock_quantity"] == 4.0
    with ctx.SessionLocal() as db:
        op = _latest_op(db, ctx.family_id)
        assert op.operation_type == InventoryOperationType.DISPOSE
        op_id = op.id
    assert ctx.client.post(f"/api/inventory/operations/{op_id}/revert").status_code == 200
    with ctx.SessionLocal() as db:
        food_batch = db.scalar(select(InventoryItem).where(InventoryItem.food_id == ctx.food_id))
        assert food_batch is not None and remaining_quantity(food_batch) == Decimal("5")
        food_batch_id = food_batch.id
        food_batch_rv = int(food_batch.row_version)

    # 9. Food batch expiry-date + dispose-expired also record and revert cleanly!
    res_fexp = ctx.client.patch(
        f"/api/inventory/{food_batch_id}/expiry-date",
        json={"expiry_date": future_expiry.isoformat(), "expected_row_version": food_batch_rv},
    )
    assert res_fexp.status_code == 200, res_fexp.text
    with ctx.SessionLocal() as db:
        op = _latest_op(db, ctx.family_id)
        assert op.operation_type == InventoryOperationType.EXPIRY_ADJUST
        op_id = op.id
    assert ctx.client.post(f"/api/inventory/operations/{op_id}/revert").status_code == 200
    with ctx.SessionLocal() as db:
        food_batch = db.get(InventoryItem, food_batch_id)
        assert food_batch is not None and food_batch.expiry_date == past_expiry
        food_batch_rv = int(food_batch.row_version)

    res_fdisp = ctx.client.post(
        "/api/inventory/dispose-expired",
        json={
            "food_id": ctx.food_id,
            "items": [{"inventory_item_id": food_batch_id, "expected_row_version": food_batch_rv}],
        },
    )
    assert res_fdisp.status_code == 200, res_fdisp.text
    with ctx.SessionLocal() as db:
        op = _latest_op(db, ctx.family_id)
        assert op.operation_type == InventoryOperationType.DISPOSE
        op_id = op.id
    assert ctx.client.post(f"/api/inventory/operations/{op_id}/revert").status_code == 200
    with ctx.SessionLocal() as db:
        assert remaining_quantity(db.get(InventoryItem, food_batch_id)) == Decimal("5")


def test_mixed_ai_consume_and_dispose_records_adjustment_ledger_and_reverts(ctx: M204ACtx) -> None:
    now = utcnow()
    with ctx.SessionLocal() as db:
        egg_batch = InventoryItem(
            id="inv-mix-egg",
            family_id=ctx.family_id,
            target_type=InventoryTargetType.INGREDIENT.value,
            ingredient_id=ctx.ingredient_id,
            quantity=Decimal("6"),
            consumed_quantity=Decimal("0"),
            disposed_quantity=Decimal("0"),
            unit="个",
            status=InventoryStatus.FRESH,
            purchase_date=date.today(),
            storage_location="冷藏",
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        milk_batch = InventoryItem(
            id="inv-mix-milk",
            family_id=ctx.family_id,
            target_type=InventoryTargetType.INGREDIENT.value,
            ingredient_id=ctx.second_ingredient_id,
            quantity=Decimal("500"),
            consumed_quantity=Decimal("0"),
            disposed_quantity=Decimal("0"),
            unit="ml",
            status=InventoryStatus.FRESH,
            purchase_date=date.today(),
            storage_location="冷藏",
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        db.add_all([egg_batch, milk_batch])
        db.commit()
        egg_ing = db.get(Ingredient, ctx.ingredient_id)
        milk_ing = db.get(Ingredient, ctx.second_ingredient_id)
        assert egg_ing is not None and milk_ing is not None

        payload = {
            "operations": [
                {
                    "action": "consume",
                    "targetType": "ingredient",
                    "ingredientId": egg_ing.id,
                    "expectedIngredientRowVersion": int(egg_ing.row_version),
                    "quantityTrackingMode": "track_quantity",
                    "stateId": None,
                    "expectedStateRowVersion": None,
                    "inventoryItemId": egg_batch.id,
                    "expectedInventoryItemRowVersion": int(egg_batch.row_version),
                    "batchOptions": [{"id": egg_batch.id, "rowVersion": int(egg_batch.row_version)}],
                    "quantity": 2,
                    "unit": "个",
                },
                {
                    "action": "dispose",
                    "targetType": "ingredient",
                    "ingredientId": milk_ing.id,
                    "expectedIngredientRowVersion": int(milk_ing.row_version),
                    "quantityTrackingMode": "track_quantity",
                    "stateId": None,
                    "expectedStateRowVersion": None,
                    "inventoryItemId": milk_batch.id,
                    "expectedInventoryItemRowVersion": int(milk_batch.row_version),
                    "batchOptions": [{"id": milk_batch.id, "rowVersion": int(milk_batch.row_version)}],
                    "quantity": 100,
                    "unit": "ml",
                    "reason": "变酸",
                },
            ]
        }
        entity, entity_ids, ledger = execute_inventory_operation_draft_with_ledger(
            db,
            family_id=ctx.family_id,
            user_id=ctx.owner_id,
            payload=payload,
            client_request_id="ai-mixed-consume-dispose-1",
            committed_at=now,
            revertible_until=now + DOMAIN_REVERT_WINDOW,
        )
        db.commit()
        assert ledger is not None
        assert ledger.operation_type == InventoryOperationType.ADJUSTMENT
        assert len(entity["operations"]) == 2
        assert set(entity_ids) == {egg_batch.id, milk_batch.id}

        db.expire_all()
        assert db.get(InventoryItem, egg_batch.id).consumed_quantity == Decimal("2")
        assert db.get(InventoryItem, milk_batch.id).disposed_quantity == Decimal("100")

        reverted = revert_inventory_operation(
            db,
            family_id=ctx.family_id,
            user_id=ctx.owner_id,
            user_role=UserRole.OWNER,
            operation_id=ledger.id,
            now=now + timedelta(minutes=10),
        )
        db.commit()
        assert reverted.status == InventoryOperationStatus.REVERTED
        db.expire_all()
        assert db.get(InventoryItem, egg_batch.id).consumed_quantity == Decimal("0")
        assert db.get(InventoryItem, milk_batch.id).disposed_quantity == Decimal("0")


def test_revert_inventory_operation_enforces_auth_before_reverted_replay(ctx: M204ACtx) -> None:
    ctx.actor_state["user_id"] = ctx.owner_id
    res = ctx.client.post(
        "/api/inventory",
        json={
            "ingredient_id": ctx.ingredient_id,
            "quantity": 3,
            "unit": "个",
            "status": "fresh",
            "purchase_date": date.today().isoformat(),
            "storage_location": "冷藏",
        },
    )
    assert res.status_code == 201
    with ctx.SessionLocal() as db:
        op_id = _latest_op(db, ctx.family_id).id

    # Owner reverts cleanly.
    first = ctx.client.post(f"/api/inventory/operations/{op_id}/revert")
    assert first.status_code == 200
    # Owner replay succeeds.
    owner_replay = ctx.client.post(f"/api/inventory/operations/{op_id}/revert")
    assert owner_replay.status_code == 200

    # Non-actor Member MUST receive 403 even though status is already REVERTED!
    ctx.actor_state["user_id"] = ctx.member_id
    member_replay = ctx.client.post(f"/api/inventory/operations/{op_id}/revert")
    assert member_replay.status_code == 403


def test_meal_record_pristine_guard_allows_plan_and_existing_photo_and_blocks_later_edits(
    ctx: M204ACtx,
) -> None:
    today = date.today()
    # Seed stock for food1 + plan item for food1.
    with ctx.SessionLocal() as db:
        food1 = db.get(Food, ctx.food_id)
        assert food1 is not None
        stock_item = InventoryItem(
            id="inv-food-plan-1",
            family_id=ctx.family_id,
            target_type=InventoryTargetType.FOOD.value,
            food_id=ctx.food_id,
            quantity=Decimal("4"),
            consumed_quantity=Decimal("0"),
            disposed_quantity=Decimal("0"),
            unit="袋",
            status=InventoryStatus.FROZEN,
            purchase_date=today,
            storage_location="冷冻",
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        plan = FoodPlanItem(
            id="plan-self-1",
            family_id=ctx.family_id,
            user_id=ctx.owner_id,
            food_id=ctx.food_id,
            plan_date=today,
            meal_type=MealType.DINNER,
            status="planned",
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        db.add_all([stock_item, plan])
        db.commit()

    # 1. Recording a meal that completes its own plan item + deducts stock CAN revert cleanly!
    rec1 = ctx.client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "rec-plan-self-1",
            "date": today.isoformat(),
            "meal_type": "dinner",
            "target": {"kind": "new"},
            "entries": [
                {
                    "food_id": ctx.food_id,
                    "servings": 1,
                    "deduct_food_stock": True,
                    "deduct_quantity": 1,
                    "deduct_unit": "袋",
                }
            ],
            "plan_item_completions": [
                {"food_plan_item_id": "plan-self-1", "expected_food_plan_item_row_version": 1}
            ],
        },
    )
    assert rec1.status_code == 200, rec1.text
    op1_id = rec1.json()["operation"]["id"]
    rev1 = ctx.client.post(f"/api/meal-logs/record-operations/{op1_id}/revert")
    assert rev1.status_code == 200, rev1.text
    with ctx.SessionLocal() as db:
        plan_reloaded = db.get(FoodPlanItem, "plan-self-1")
        assert plan_reloaded is not None and plan_reloaded.status == "planned"
        plan_rv_after_revert = int(plan_reloaded.row_version)
        assert db.get(InventoryItem, "inv-food-plan-1").consumed_quantity == Decimal("0")

    # 2. Existing meal with pre-existing photo + pre-existing completed plan -> append a new dish -> revert cleanly!
    rec_base = ctx.client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "rec-base-photo",
            "date": today.isoformat(),
            "meal_type": "dinner",
            "target": {"kind": "new"},
            "entries": [{"food_id": ctx.food_id, "servings": 1}],
            "plan_item_completions": [
                {
                    "food_plan_item_id": "plan-self-1",
                    "expected_food_plan_item_row_version": plan_rv_after_revert,
                }
            ],
        },
    )
    assert rec_base.status_code == 200, rec_base.text
    base_meal_id = rec_base.json()["meal_log"]["id"]
    base_rv = rec_base.json()["meal_log"]["row_version"]
    with ctx.SessionLocal() as db:
        db.add(
            MediaAsset(
                id="pre-photo-1",
                family_id=ctx.family_id,
                name="pre.jpg",
                url="/media/pre.jpg",
                file_path="pre.jpg",
                source=MediaSource.UPLOAD,
                alt="lunch",
                entity_type="meal_log",
                entity_id=base_meal_id,
                created_by=ctx.owner_id,
            )
        )
        db.commit()

    rec_append = ctx.client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "rec-append-photo",
            "date": today.isoformat(),
            "meal_type": "dinner",
            "target": {
                "kind": "existing",
                "meal_log_id": base_meal_id,
                "expected_row_version": base_rv,
            },
            "entries": [{"food_id": ctx.second_food_id, "servings": 1}],
        },
    )
    assert rec_append.status_code == 200, rec_append.text
    append_op_id = rec_append.json()["operation"]["id"]
    rev_append = ctx.client.post(f"/api/meal-logs/record-operations/{append_op_id}/revert")
    assert rev_append.status_code == 200, rev_append.text
    assert len(rev_append.json()["meal_log"]["food_entries"]) == 1
    assert rev_append.json()["meal_log"]["food_entries"][0]["food_id"] == ctx.food_id

    # 3. Later rating/notes modification blocks REST revert AND rolls back linked inventory deduction!
    rec_edit = ctx.client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "rec-later-edit",
            "date": today.isoformat(),
            "meal_type": "breakfast",
            "target": {"kind": "new"},
            "entries": [
                {
                    "food_id": ctx.food_id,
                    "servings": 1,
                    "deduct_food_stock": True,
                    "deduct_quantity": 1,
                    "deduct_unit": "袋",
                }
            ],
        },
    )
    assert rec_edit.status_code == 200, rec_edit.text
    edit_meal_id = rec_edit.json()["meal_log"]["id"]
    edit_op_id = rec_edit.json()["operation"]["id"]
    with ctx.SessionLocal() as db:
        meal = db.get(MealLog, edit_meal_id)
        assert meal is not None
        meal.notes = "后来家人补充备注"
        meal.row_version += 1
        db.commit()

    blocked_edit = ctx.client.post(f"/api/meal-logs/record-operations/{edit_op_id}/revert")
    assert blocked_edit.status_code == 409, blocked_edit.text
    assert blocked_edit.json()["detail"]["code"] == "meal_record_target_changed"
    # Verify rollback: meal still exists AND linked inventory deduction was NOT reverted!
    with ctx.SessionLocal() as db:
        assert db.get(MealLog, edit_meal_id) is not None
        assert db.get(InventoryItem, "inv-food-plan-1").consumed_quantity == Decimal("1")


def test_ai_revert_coordinator_lock_order_non_permanent_errors_and_sql_filters(
    ctx: M204ACtx,
) -> None:
    now = utcnow()
    # Seed conversation, message, draft, operation, and inventory op for AIRevertCoordinator tests.
    with ctx.SessionLocal() as db:
        item = InventoryItem(
            id="inv-ai-rev-1",
            family_id=ctx.family_id,
            target_type=InventoryTargetType.INGREDIENT.value,
            ingredient_id=ctx.ingredient_id,
            quantity=Decimal("5"),
            consumed_quantity=Decimal("0"),
            disposed_quantity=Decimal("0"),
            unit="个",
            status=InventoryStatus.FRESH,
            purchase_date=date.today(),
            storage_location="冷藏",
            created_by=ctx.member_id,
            updated_by=ctx.member_id,
        )
        other_item = InventoryItem(
            id="inv-ai-rev-unrelated",
            family_id=ctx.family_id,
            target_type=InventoryTargetType.INGREDIENT.value,
            ingredient_id=ctx.second_ingredient_id,
            quantity=Decimal("500"),
            consumed_quantity=Decimal("0"),
            disposed_quantity=Decimal("0"),
            unit="ml",
            status=InventoryStatus.FRESH,
            purchase_date=date.today(),
            storage_location="冷藏",
            created_by=ctx.member_id,
            updated_by=ctx.member_id,
        )
        db.add_all([item, other_item])
        db.flush()

        inv_op = apply_inventory_quantity_operation(
            db,
            family_id=ctx.family_id,
            actor_user_id=ctx.member_id,
            operation_type="consume",
            ingredient_id=ctx.ingredient_id,
            inventory_item_id=item.id,
            quantity=Decimal("1"),
            unit="个",
            client_request_id="ai-inv-op-1",
            now=now,
            revertible_until=now + DOMAIN_REVERT_WINDOW,
        )
        # An unrelated later operation on another ingredient must NOT be treated as a dependency!
        apply_inventory_quantity_operation(
            db,
            family_id=ctx.family_id,
            actor_user_id=ctx.member_id,
            operation_type="consume",
            ingredient_id=ctx.second_ingredient_id,
            inventory_item_id=other_item.id,
            quantity=Decimal("100"),
            unit="ml",
            client_request_id="ai-inv-op-unrelated",
            now=now + timedelta(seconds=5),
            revertible_until=now + DOMAIN_REVERT_WINDOW,
        )

        conv = AIConversation(
            id="conv-rev-1",
            family_id=ctx.family_id,
            owner_user_id=ctx.member_id,
            mode=AiMode.INVENTORY_QA,
            prompt="消耗鸡蛋",
            response="已记录",
            title="测试会话",
        )
        msg = AIMessage(
            id="msg-rev-1",
            family_id=ctx.family_id,
            conversation_id=conv.id,
            role="assistant",
            content="已记录",
            parts=[
                {
                    "type": "card",
                    "id": "operation-result:draft-rev-1",
                    "title": "消耗库存",
                    "data": {
                        "draft_id": "draft-rev-1",
                        "draftId": "draft-rev-1",
                        "operation_id": "aiop-rev-1",
                        "operationId": "aiop-rev-1",
                        "workspaceLabel": "库存",
                        "entities": [],
                    },
                }
            ],
        )
        draft = AITaskDraft(
            id="draft-rev-1",
            family_id=ctx.family_id,
            conversation_id=conv.id,
            message_id=msg.id,
            draft_type="inventory_operation",
            status="committed",
            payload={},
            payload_hash="hash-draft-rev-1",
            idempotency_key="idem-draft-rev-1",
        )
        ai_op = AIOperation(
            id="aiop-rev-1",
            family_id=ctx.family_id,
            draft_id=draft.id,
            actor_user_id=ctx.member_id,
            operation_type="inventory_operation",
            status="completed",
            execution_mode="policy_auto",
            authorization_source="server_policy",
            authorization_snapshot_json={},
            policy_key="inventory_consume",
            policy_version="1",
            policy_reason_codes=[],
            committed_payload_json={},
            result_json={"cache_scopes": ["inventory", "ai_conversation"]},
            business_entity_type="inventory_operation",
            business_entity_ids=[item.id],
            idempotency_key="idem-aiop-rev-1",
            revert_adapter_key="inventory.operation_ref.v1",
            revert_context_json={"schema_version": 1, "inventory_operation_id": inv_op.id},
            revertible_until=now + DOMAIN_REVERT_WINDOW,
            completed_at=now,
        )
        db.add_all([conv, msg, draft, ai_op])
        db.commit()

        # 1. Verify _later_inventory_operation_is_dependency filters in SQL and ignores unrelated ingredient!
        sql_statements: list[str] = []

        def _capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
            sql_statements.append(statement)

        event.listen(ctx.engine, "before_cursor_execute", _capture_sql)
        try:
            refreshed_inv_op = db.get(InventoryOperation, inv_op.id)
            assert refreshed_inv_op is not None
            is_dep = _later_inventory_operation_is_dependency(
                AIRevertContext(
                    db=db,
                    operation=ai_op,
                    family_id=ctx.family_id,
                    actor_user_id=ctx.member_id,
                    actor_role=UserRole.MEMBER,
                    now=now + timedelta(minutes=1),
                ),
                refreshed_inv_op,
            )
            assert is_dep is False
        finally:
            event.remove(ctx.engine, "before_cursor_execute", _capture_sql)

        dep_queries = [s for s in sql_statements if "inventory_operation_lines" in s]
        assert dep_queries and "entity_type IN" in dep_queries[-1] and "entity_id IN" in dep_queries[-1]

        # 2. Verify adapter maps InventoryOperationPermissionError -> non-permanent 403 revert_forbidden!
        adapter = InventoryOperationRefAdapter()
        with pytest.raises(AIRevertError) as forbidden_exc:
            adapter.revert(
                AIRevertContext(
                    db=db,
                    operation=ai_op,
                    family_id=ctx.family_id,
                    actor_user_id=ctx.other_member_id,
                    actor_role=UserRole.MEMBER,
                    now=now + timedelta(minutes=1),
                )
            )
        assert forbidden_exc.value.code == "revert_forbidden"
        assert forbidden_exc.value.status_code == 403
        assert forbidden_exc.value.permanent_block is False

        # 3. Verify adapter maps expired underlying inventory op -> non-permanent 409 revert_expired!
        with pytest.raises(AIRevertError) as expired_exc:
            adapter.revert(
                AIRevertContext(
                    db=db,
                    operation=ai_op,
                    family_id=ctx.family_id,
                    actor_user_id=ctx.member_id,
                    actor_role=UserRole.MEMBER,
                    now=now + timedelta(minutes=61),
                )
            )
        assert expired_exc.value.code == "revert_expired"
        assert expired_exc.value.status_code == 409
        assert expired_exc.value.permanent_block is False

        # 4. Verify non-actor member calling AIRevertCoordinator gets 403 and NEVER sets revert_blocked_code!
        with pytest.raises(AIRevertError) as coord_forbidden:
            AIRevertCoordinator.revert(
                db,
                family_id=ctx.family_id,
                actor_user_id=ctx.other_member_id,
                actor_role=UserRole.MEMBER,
                operation_id=ai_op.id,
                client_request_id="rev-req-denied",
                now=now + timedelta(minutes=5),
            )
        assert coord_forbidden.value.code == "revert_forbidden"
        assert coord_forbidden.value.status_code == 403
        db.rollback()

        db.expire_all()
        reloaded_op = db.get(AIOperation, ai_op.id)
        assert reloaded_op is not None and reloaded_op.revert_blocked_code is None

        # 5. Verify AIRevertCoordinator locks AITaskDraft BEFORE AIOperation, and original actor can still revert!
        coord_sql: list[str] = []

        def _capture_coord(_conn, _cursor, statement, _parameters, _context, _executemany):
            coord_sql.append(statement)

        event.listen(ctx.engine, "before_cursor_execute", _capture_coord)
        try:
            response = AIRevertCoordinator.revert(
                db,
                family_id=ctx.family_id,
                actor_user_id=ctx.member_id,
                actor_role=UserRole.MEMBER,
                operation_id=ai_op.id,
                client_request_id="rev-req-ok",
                now=now + timedelta(minutes=5),
            )
            db.commit()
        finally:
            event.remove(ctx.engine, "before_cursor_execute", _capture_coord)

        assert response.projection.operation_status == "reverted"
        # First query discovers draft_id (select ai_operations.id, ai_operations.draft_id),
        # second locks ai_task_drafts, third locks full ai_operations row!
        draft_idx = next(i for i, sql in enumerate(coord_sql) if "FROM ai_task_drafts" in sql)
        op_full_idx = next(
            i
            for i, sql in enumerate(coord_sql)
            if "FROM ai_operations" in sql and "ai_operations.status" in sql
        )
        assert draft_idx < op_full_idx


def test_simple_meal_adapter_non_permanent_errors_and_simple_plan_no_n_plus_1(
    ctx: M204ACtx,
) -> None:
    today = date.today()
    now = utcnow()
    rec = ctx.client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "rec-simple-meal-err",
            "date": today.isoformat(),
            "meal_type": "dinner",
            "target": {"kind": "new"},
            "entries": [{"food_id": ctx.second_food_id, "servings": 1}],
        },
    )
    assert rec.status_code == 200
    rec_op_id = rec.json()["operation"]["id"]
    meal_log_id = rec.json()["meal_log"]["id"]

    with ctx.SessionLocal() as db:
        fake_ai_op = AIOperation(
            id="aiop-meal-err",
            family_id=ctx.family_id,
            draft_id="draft-meal-err",
            actor_user_id=ctx.owner_id,
            operation_type="meal_log",
            status="completed",
            execution_mode="policy_auto",
            authorization_source="server_policy",
            authorization_snapshot_json={},
            policy_key="meal_log",
            policy_version="1",
            policy_reason_codes=[],
            committed_payload_json={},
            result_json={},
            business_entity_type="meal_log",
            business_entity_ids=[meal_log_id],
            idempotency_key="idem-meal-err",
            revert_adapter_key="meal_log.simple_create.v1",
            revert_context_json={"schema_version": 1, "meal_log_record_operation_id": rec_op_id},
            revertible_until=now + DOMAIN_REVERT_WINDOW,
        )
        meal_adapter = SimpleMealRevertAdapter()

        # Non-actor member -> non-permanent 403 revert_forbidden.
        with pytest.raises(AIRevertError) as forbidden:
            meal_adapter.revert(
                AIRevertContext(
                    db=db,
                    operation=fake_ai_op,
                    family_id=ctx.family_id,
                    actor_user_id=ctx.member_id,
                    actor_role=UserRole.MEMBER,
                    now=now + timedelta(minutes=1),
                )
            )
        assert forbidden.value.code == "revert_forbidden"
        assert forbidden.value.status_code == 403
        assert forbidden.value.permanent_block is False

        # Expired -> non-permanent 409 revert_expired.
        with pytest.raises(AIRevertError) as expired:
            meal_adapter.revert(
                AIRevertContext(
                    db=db,
                    operation=fake_ai_op,
                    family_id=ctx.family_id,
                    actor_user_id=ctx.owner_id,
                    actor_role=UserRole.OWNER,
                    now=now + timedelta(minutes=65),
                )
            )
        assert expired.value.code == "revert_expired"
        assert expired.value.status_code == 409
        assert expired.value.permanent_block is False

        # Verify SimplePlanRevertAdapter eager-loads FoodPlanItem.food (zero N+1 queries!).
        p1 = FoodPlanItem(
            id="plan-n1-a",
            family_id=ctx.family_id,
            user_id=ctx.owner_id,
            food_id=ctx.food_id,
            plan_date=today,
            meal_type=MealType.LUNCH,
            status="planned",
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        p2 = FoodPlanItem(
            id="plan-n1-b",
            family_id=ctx.family_id,
            user_id=ctx.owner_id,
            food_id=ctx.second_food_id,
            plan_date=today,
            meal_type=MealType.DINNER,
            status="planned",
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        db.add_all([p1, p2])
        db.commit()
        p1_rv, p2_rv = int(p1.row_version), int(p2.row_version)
        db.expire_all()

        plan_ai_op = AIOperation(
            id="aiop-plan-n1",
            family_id=ctx.family_id,
            draft_id="draft-plan-n1",
            actor_user_id=ctx.owner_id,
            operation_type="meal_plan",
            status="completed",
            execution_mode="policy_auto",
            authorization_source="server_policy",
            authorization_snapshot_json={},
            policy_key="meal_plan",
            policy_version="1",
            policy_reason_codes=[],
            committed_payload_json={},
            result_json={},
            business_entity_type="food_plan_item",
            business_entity_ids=[p1.id, p2.id],
            idempotency_key="idem-plan-n1",
            revert_adapter_key="meal_plan.simple_create.v1",
            revert_context_json={
                "schema_version": 1,
                "items": [
                    {"food_plan_item_id": p1.id, "after_row_version": p1_rv},
                    {"food_plan_item_id": p2.id, "after_row_version": p2_rv},
                ],
            },
            revertible_until=now + DOMAIN_REVERT_WINDOW,
        )
        plan_sql: list[str] = []

        def _capture_plan(_conn, _cursor, statement, _parameters, _context, _executemany):
            plan_sql.append(statement)

        event.listen(ctx.engine, "before_cursor_execute", _capture_plan)
        try:
            plan_result = SimplePlanRevertAdapter().revert(
                AIRevertContext(
                    db=db,
                    operation=plan_ai_op,
                    family_id=ctx.family_id,
                    actor_user_id=ctx.owner_id,
                    actor_role=UserRole.OWNER,
                    now=now + timedelta(minutes=1),
                )
            )
            db.commit()
        finally:
            event.remove(ctx.engine, "before_cursor_execute", _capture_plan)

        assert plan_result.result_json == {"restored": True, "count": 2}
        # Expect exactly 1 SELECT FROM foods query (from lock_inventory_targets);
        # FoodPlanItem.food must be attached via set_committed_value with zero extra SELECTs.
        food_selects = [s for s in plan_sql if "FROM foods" in s]
        assert len(food_selects) == 1


def test_r1_audit_fixes_food_profile_restore_empty_meal_preserve_ai_sync_and_replay_snapshots(
    ctx: M204ACtx,
) -> None:
    today = date.today()
    now = utcnow()

    # 1. RESTOCK changing Food default_unit/default_storage/purchase_source restores all 3 on revert!
    with ctx.SessionLocal() as db:
        food = db.get(Food, ctx.food_id)
        assert food is not None
        food.default_unit = "袋"
        food.default_storage = ""
        food.purchase_source = ""
        db.commit()
        rv = int(food.row_version)

    res_restock = ctx.client.post(
        f"/api/foods/{ctx.food_id}/stock/restock",
        json={
            "quantity": 3,
            "unit": "盒",
            "storage_location": "冷藏",
            "purchase_source": "山姆",
            "expected_row_version": rv,
            "client_request_id": "r1-restock-profile",
        },
    )
    assert res_restock.status_code == 200, res_restock.text
    with ctx.SessionLocal() as db:
        food = db.get(Food, ctx.food_id)
        assert food is not None
        assert food.default_unit == "盒"
        assert food.default_storage == "冷藏"
        assert food.purchase_source == "山姆"
        restock_op_id = _latest_op(db, ctx.family_id).id

    assert ctx.client.post(f"/api/inventory/operations/{restock_op_id}/revert").status_code == 200
    with ctx.SessionLocal() as db:
        food = db.get(Food, ctx.food_id)
        assert food is not None
        assert food.default_unit == "袋"
        assert food.default_storage == ""
        assert food.purchase_source == ""

    # 2. Empty ingredient_id returns 404 (not 500) & consume without unit returns 400!
    assert (
        ctx.client.post(
            "/api/inventory",
            json={
                "ingredient_id": "",
                "quantity": 1,
                "unit": "个",
                "status": "fresh",
                "purchase_date": today.isoformat(),
                "storage_location": "冷藏",
            },
        ).status_code
        == 404
    )
    assert (
        ctx.client.post(
            "/api/inventory/consume",
            json={"ingredient_id": "", "quantity": 1, "unit": "个"},
        ).status_code
        == 404
    )
    assert (
        ctx.client.post(
            "/api/inventory/consume",
            json={"ingredient_id": ctx.ingredient_id, "quantity": 1},
        ).status_code
        == 400
    )

    # 3. Immutable first-response snapshot on replay (even after subsequent consume) + quantized entered_quantity!
    create_payload = {
        "ingredient_id": ctx.ingredient_id,
        "quantity": 6.123,
        "unit": "个",
        "status": "fresh",
        "purchase_date": today.isoformat(),
        "storage_location": "冷藏",
        "client_request_id": "r1-immutable-create",
    }
    first_create = ctx.client.post("/api/inventory", json=create_payload)
    assert first_create.status_code == 201, first_create.text
    assert first_create.json()["consumed_quantity"] == 0.0
    assert first_create.json()["entered_quantity"] == 6.12

    assert (
        ctx.client.post(
            "/api/inventory/consume",
            json={"ingredient_id": ctx.ingredient_id, "quantity": 1, "unit": "个"},
        ).status_code
        == 200
    )
    replay_create = ctx.client.post("/api/inventory", json=create_payload)
    assert replay_create.status_code == 201
    assert replay_create.json()["consumed_quantity"] == 0.0

    # 4. Reverting an append to a pre-existing EMPTY MealLog preserves the MealLog and its photo!
    with ctx.SessionLocal() as db:
        empty_meal = MealLog(
            id="meal-empty-existing",
            family_id=ctx.family_id,
            date=today,
            meal_type=MealType.SNACK,
            participant_user_ids=[ctx.owner_id],
            notes="历史空餐备注",
            mood="平静",
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        db.add(empty_meal)
        db.flush()
        db.add(
            MediaAsset(
                id="empty-meal-photo",
                family_id=ctx.family_id,
                name="empty.jpg",
                url="/media/empty.jpg",
                file_path="empty.jpg",
                source=MediaSource.UPLOAD,
                alt="snack",
                entity_type="meal_log",
                entity_id=empty_meal.id,
                created_by=ctx.owner_id,
            )
        )
        db.commit()
        empty_meal_rv = int(empty_meal.row_version)

    append_empty = ctx.client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "r1-append-empty-meal",
            "date": today.isoformat(),
            "meal_type": "snack",
            "target": {
                "kind": "existing",
                "meal_log_id": "meal-empty-existing",
                "expected_row_version": empty_meal_rv,
            },
            "entries": [{"food_id": ctx.second_food_id, "servings": 1}],
        },
    )
    assert append_empty.status_code == 200, append_empty.text
    append_op_id = append_empty.json()["operation"]["id"]

    rev_empty = ctx.client.post(f"/api/meal-logs/record-operations/{append_op_id}/revert")
    assert rev_empty.status_code == 200, rev_empty.text
    assert rev_empty.json()["meal_log"] is not None
    assert rev_empty.json()["meal_log"]["id"] == "meal-empty-existing"
    assert rev_empty.json()["meal_log"]["food_entries"] == []
    with ctx.SessionLocal() as db:
        assert db.get(MealLog, "meal-empty-existing") is not None
        photo = db.get(MediaAsset, "empty-meal-photo")
        assert photo is not None and photo.entity_id == "meal-empty-existing"

    # 5. list_active_record_operations prunes edited/rated meals so stale undo bars vanish!
    rec_rated = ctx.client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "r1-rated-active-check",
            "date": today.isoformat(),
            "meal_type": "lunch",
            "target": {"kind": "new"},
            "entries": [{"food_id": ctx.second_food_id, "servings": 1}],
        },
    )
    assert rec_rated.status_code == 200
    rated_op_id = rec_rated.json()["operation"]["id"]
    rated_meal_id = rec_rated.json()["meal_log"]["id"]
    active_before = ctx.client.get("/api/meal-logs/record-operations", params={"active": "true"})
    assert any(item["id"] == rated_op_id for item in active_before.json())

    with ctx.SessionLocal() as db:
        meal = db.get(MealLog, rated_meal_id)
        assert meal is not None
        meal.row_version += 1
        db.commit()
    active_after = ctx.client.get("/api/meal-logs/record-operations", params={"active": "true"})
    assert all(item["id"] != rated_op_id for item in active_after.json())

    # 6. Reverting an AI-created InventoryOperation via Inventory History syncs AIOperation & AITaskDraft!
    with ctx.SessionLocal() as db:
        batch = InventoryItem(
            id="inv-ai-sync-1",
            family_id=ctx.family_id,
            target_type=InventoryTargetType.INGREDIENT.value,
            ingredient_id=ctx.ingredient_id,
            quantity=Decimal("5"),
            consumed_quantity=Decimal("0"),
            disposed_quantity=Decimal("0"),
            unit="个",
            status=InventoryStatus.FRESH,
            purchase_date=today,
            storage_location="冷藏",
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        db.add(batch)
        db.flush()
        ai_key = "ai-draft:sync-test-key-1"
        inv_op = apply_inventory_quantity_operation(
            db,
            family_id=ctx.family_id,
            actor_user_id=ctx.owner_id,
            operation_type="consume",
            ingredient_id=ctx.ingredient_id,
            inventory_item_id=batch.id,
            quantity=Decimal("1"),
            unit="个",
            client_request_id=ai_key,
            now=now,
            revertible_until=now + DOMAIN_REVERT_WINDOW,
        )
        conv = AIConversation(
            id="conv-sync-1",
            family_id=ctx.family_id,
            owner_user_id=ctx.owner_id,
            mode=AiMode.INVENTORY_QA,
            prompt="消耗鸡蛋",
            response="已记录",
            title="同步测试",
        )
        msg = AIMessage(
            id="msg-sync-1",
            family_id=ctx.family_id,
            conversation_id=conv.id,
            role="assistant",
            content="已记录",
            parts=[
                {
                    "type": "card",
                    "id": "operation-result:draft-sync-1",
                    "title": "消耗库存",
                    "data": {
                        "draft_id": "draft-sync-1",
                        "draftId": "draft-sync-1",
                        "operation_id": "aiop-sync-1",
                        "operationId": "aiop-sync-1",
                        "workspaceLabel": "库存",
                        "entities": [],
                    },
                }
            ],
        )
        draft = AITaskDraft(
            id="draft-sync-1",
            family_id=ctx.family_id,
            conversation_id=conv.id,
            message_id=msg.id,
            draft_type="inventory_operation",
            status="committed",
            payload={},
            payload_hash="hash-draft-sync-1",
            idempotency_key="idem-draft-sync-1",
        )
        ai_op = AIOperation(
            id="aiop-sync-1",
            family_id=ctx.family_id,
            draft_id=draft.id,
            actor_user_id=ctx.owner_id,
            operation_type="inventory_operation",
            status="completed",
            execution_mode="policy_auto",
            authorization_source="server_policy",
            authorization_snapshot_json={},
            policy_key="inventory_consume",
            policy_version="1",
            policy_reason_codes=[],
            committed_payload_json={},
            result_json={"cache_scopes": ["inventory", "ai_conversation"]},
            business_entity_type="inventory_operation",
            business_entity_ids=[batch.id],
            idempotency_key=ai_key,
            revert_adapter_key="inventory.operation_ref.v1",
            revert_context_json={"schema_version": 1, "inventory_operation_id": inv_op.id},
            revertible_until=now + DOMAIN_REVERT_WINDOW,
            completed_at=now,
        )
        db.add_all([conv, msg, draft, ai_op])
        db.commit()
        sync_inv_op_id = inv_op.id

    sync_rev = ctx.client.post(f"/api/inventory/operations/{sync_inv_op_id}/revert")
    assert sync_rev.status_code == 200, sync_rev.text
    assert sync_rev.json()["status"] == "reverted"
    with ctx.SessionLocal() as db:
        assert db.get(AIOperation, "aiop-sync-1").status == "reverted"
        assert db.get(AITaskDraft, "draft-sync-1").status == "reverted"
        assert db.get(InventoryItem, "inv-ai-sync-1").consumed_quantity == Decimal("0")


def test_r2_ai_intake_sync_blocked_non_bypass_noop_expiry_and_tz_aware_meal_ops(
    ctx: M204ACtx,
) -> None:
    """Verify Round 2 fixes:
    1. AI inventory_intake (non-'ai-draft:' client_request_id) syncs AIOperation/AITaskDraft on REST revert.
    2. Already-blocked / unsupported-schema AI inventory op cannot bypass AIRevertCoordinator via REST revert.
    3. AI simple_meal syncs AIOperation/AITaskDraft when reverted via REST meal record revert.
    4. No-op PATCH /api/inventory/{id}/expiry-date retains idempotency key (409 on different expiry) and stays out of history.
    5. Active/replayed meal record operations always emit timezone-aware UTC revertible_until.
    """
    from app.models.domain import AIConversation, AIMessage, AIOperation, AITaskDraft
    from app.services.inventory_operations import apply_inventory_quantity_operations
    from app.services.revert_window import DOMAIN_REVERT_WINDOW

    now = utcnow()

    # 1. AI inventory_intake with client_request_id = "ai-inventory-intake-..."
    with ctx.SessionLocal() as db:
        ing = db.get(Ingredient, ctx.ingredient_id)
        batch_intake = InventoryItem(
            id="inv-ai-intake-1",
            family_id=ctx.family_id,
            target_type="ingredient",
            ingredient_id=ing.id,
            quantity=Decimal("8"),
            unit="个",
            status=InventoryStatus.FRESH,
            purchase_date=date.today(),
            storage_location="冰箱冷藏",
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        db.add(batch_intake)
        db.flush()
        inv_op_intake = apply_inventory_quantity_operations(
            db,
            family_id=ctx.family_id,
            actor_user_id=ctx.owner_id,
            operations=[
                {
                    "operation_type": "consume",
                    "target_type": "ingredient",
                    "ingredient_id": ing.id,
                    "inventory_item_id": batch_intake.id,
                    "quantity": Decimal("2"),
                    "unit": "个",
                    "note": "AI入库关联",
                }
            ],
            client_request_id="ai-inventory-intake-r2-test",
            now=now,
        )
        conv = AIConversation(
            id="conv-r2-1",
            family_id=ctx.family_id,
            owner_user_id=ctx.owner_id,
            mode=AiMode.INVENTORY_QA,
            prompt="入库测试",
            response="ok",
            title="r2",
        )
        msg = AIMessage(
            id="msg-r2-1",
            family_id=ctx.family_id,
            conversation_id=conv.id,
            role="assistant",
            content="ok",
            parts=[
                {
                    "type": "card",
                    "id": "operation-result:draft-r2-intake",
                    "title": "库存入库",
                    "data": {
                        "draft_id": "draft-r2-intake",
                        "draftId": "draft-r2-intake",
                        "operation_id": "aiop-r2-intake",
                        "operationId": "aiop-r2-intake",
                        "workspaceLabel": "库存",
                        "entities": [],
                    },
                },
                {
                    "type": "card",
                    "id": "operation-result:draft-r2-blk",
                    "title": "消耗库存",
                    "data": {
                        "draft_id": "draft-r2-blk",
                        "draftId": "draft-r2-blk",
                        "operation_id": "aiop-r2-blk",
                        "operationId": "aiop-r2-blk",
                        "workspaceLabel": "库存",
                        "entities": [],
                    },
                },
                {
                    "type": "card",
                    "id": "operation-result:draft-r2-meal",
                    "title": "记录餐食",
                    "data": {
                        "draft_id": "draft-r2-meal",
                        "draftId": "draft-r2-meal",
                        "operation_id": "aiop-r2-meal",
                        "operationId": "aiop-r2-meal",
                        "workspaceLabel": "餐食",
                        "entities": [],
                    },
                },
            ],
        )
        draft_intake = AITaskDraft(
            id="draft-r2-intake",
            family_id=ctx.family_id,
            conversation_id=conv.id,
            message_id=msg.id,
            draft_type="inventory_intake",
            status="committed",
            payload={},
            payload_hash="hash-r2-intake",
            idempotency_key="idem-r2-intake",
        )
        ai_op_intake = AIOperation(
            id="aiop-r2-intake",
            family_id=ctx.family_id,
            draft_id=draft_intake.id,
            actor_user_id=ctx.owner_id,
            operation_type="inventory_intake",
            status="completed",
            execution_mode="manual_approval",
            authorization_source="approval_request",
            authorization_snapshot_json={},
            committed_payload_json={},
            result_json={"operation_id": inv_op_intake.id, "cache_scopes": ["inventory", "ai_conversation"]},
            business_entity_type="inventory_operation",
            business_entity_ids=[batch_intake.id],
            idempotency_key="ai-draft:different-key-from-intake-client-request-id",
            revert_adapter_key="inventory.operation_ref.v1",
            revert_context_json={"schema_version": 1, "inventory_operation_id": inv_op_intake.id},
            revertible_until=now + DOMAIN_REVERT_WINDOW,
            completed_at=now,
        )
        db.add_all([conv, msg, draft_intake, ai_op_intake])
        db.commit()
        intake_inv_op_id = inv_op_intake.id

    r_intake = ctx.client.post(f"/api/inventory/operations/{intake_inv_op_id}/revert")
    assert r_intake.status_code == 200, r_intake.text
    assert r_intake.json()["status"] == "reverted"
    with ctx.SessionLocal() as db:
        assert db.get(AIOperation, "aiop-r2-intake").status == "reverted"
        assert db.get(AITaskDraft, "draft-r2-intake").status == "reverted"
        assert db.get(InventoryItem, "inv-ai-intake-1").consumed_quantity == Decimal("0")

    # 2. Unsupported-schema / blocked AI op cannot be bypassed through REST inventory revert.
    with ctx.SessionLocal() as db:
        batch_blk = InventoryItem(
            id="inv-ai-blk-1",
            family_id=ctx.family_id,
            target_type="ingredient",
            ingredient_id=ctx.ingredient_id,
            quantity=Decimal("6"),
            unit="个",
            status=InventoryStatus.FRESH,
            purchase_date=date.today(),
            storage_location="冰箱冷藏",
            created_by=ctx.owner_id,
            updated_by=ctx.owner_id,
        )
        db.add(batch_blk)
        db.flush()
        inv_op_blk = apply_inventory_quantity_operations(
            db,
            family_id=ctx.family_id,
            actor_user_id=ctx.owner_id,
            operations=[
                {
                    "operation_type": "consume",
                    "target_type": "ingredient",
                    "ingredient_id": ctx.ingredient_id,
                    "inventory_item_id": batch_blk.id,
                    "quantity": Decimal("1"),
                    "unit": "个",
                }
            ],
            client_request_id="ai-draft:r2-blocked-op",
            now=now,
        )
        draft_blk = AITaskDraft(
            id="draft-r2-blk",
            family_id=ctx.family_id,
            conversation_id="conv-r2-1",
            message_id="msg-r2-1",
            draft_type="inventory_operation",
            status="committed",
            payload={},
            payload_hash="hash-r2-blk",
            idempotency_key="idem-r2-blk",
        )
        ai_op_blk = AIOperation(
            id="aiop-r2-blk",
            family_id=ctx.family_id,
            draft_id=draft_blk.id,
            actor_user_id=ctx.owner_id,
            operation_type="inventory_operation",
            status="completed",
            execution_mode="policy_auto",
            authorization_source="server_policy",
            authorization_snapshot_json={},
            committed_payload_json={},
            result_json={"operation_id": inv_op_blk.id, "cache_scopes": ["inventory"]},
            business_entity_type="inventory_operation",
            business_entity_ids=[batch_blk.id],
            idempotency_key="ai-draft:r2-blocked-op",
            revert_adapter_key="inventory.operation_ref.v1",
            revert_context_json={"schema_version": 99, "inventory_operation_id": inv_op_blk.id},
            revertible_until=now + DOMAIN_REVERT_WINDOW,
            completed_at=now,
        )
        db.add_all([draft_blk, ai_op_blk])
        db.commit()
        blk_inv_op_id = inv_op_blk.id

    r_blk = ctx.client.post(f"/api/inventory/operations/{blk_inv_op_id}/revert")
    assert r_blk.status_code == 409, r_blk.text
    with ctx.SessionLocal() as db:
        assert db.get(InventoryOperation, blk_inv_op_id).status == InventoryOperationStatus.APPLIED
        assert db.get(InventoryItem, "inv-ai-blk-1").consumed_quantity == Decimal("1")

    # 3. AI simple_meal REST revert delegates to AIRevertCoordinator and syncs AIOperation/AITaskDraft.
    meal_rec = ctx.client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "ai-draft:r2-meal-sync",
            "date": date.today().isoformat(),
            "meal_type": "lunch",
            "target": {"kind": "new"},
            "entries": [{"food_id": ctx.food_id, "servings": 1}],
            "notes": "ai meal sync",
        },
    )
    assert meal_rec.status_code == 200, meal_rec.text
    meal_body = meal_rec.json()
    meal_op_id = meal_body["operation"]["id"]
    meal_log_id = meal_body["meal_log"]["id"]
    # 5. Timezone-aware UTC revertible_until on replay and active list (even after naive DB roundtrip).
    active_list = ctx.client.get("/api/meal-logs/record-operations", params={"active": True})
    assert active_list.status_code == 200
    active_item = next(item for item in active_list.json() if item["id"] == meal_op_id)
    assert active_item["revertible_until"].endswith("Z") or "+" in active_item["revertible_until"]

    with ctx.SessionLocal() as db:
        draft_meal = AITaskDraft(
            id="draft-r2-meal",
            family_id=ctx.family_id,
            conversation_id="conv-r2-1",
            message_id="msg-r2-1",
            draft_type="meal_log",
            status="committed",
            payload={},
            payload_hash="hash-r2-meal",
            idempotency_key="idem-r2-meal",
        )
        ai_op_meal = AIOperation(
            id="aiop-r2-meal",
            family_id=ctx.family_id,
            draft_id=draft_meal.id,
            actor_user_id=ctx.owner_id,
            operation_type="meal_log",
            status="completed",
            execution_mode="policy_auto",
            authorization_source="server_policy",
            authorization_snapshot_json={},
            committed_payload_json={},
            result_json={"cache_scopes": ["meal_log", "ai_conversation"]},
            business_entity_type="meal_log",
            business_entity_ids=[meal_log_id],
            idempotency_key="ai-draft:r2-meal-sync",
            revert_adapter_key="meal_log.simple_create.v1",
            revert_context_json={"schema_version": 1, "meal_log_record_operation_id": meal_op_id},
            revertible_until=now + DOMAIN_REVERT_WINDOW,
            completed_at=now,
        )
        db.add_all([draft_meal, ai_op_meal])
        db.commit()

    meal_rev = ctx.client.post(f"/api/meal-logs/record-operations/{meal_op_id}/revert")
    assert meal_rev.status_code == 200, meal_rev.text
    with ctx.SessionLocal() as db:
        assert db.get(AIOperation, "aiop-r2-meal").status == "reverted"
        assert db.get(AITaskDraft, "draft-r2-meal").status == "reverted"
        assert db.get(MealLog, meal_log_id) is None

    # 4. No-op expiry date update keeps idempotency key and omits ghost row from history.
    same_expiry = (date.today() + timedelta(days=5)).isoformat()
    other_expiry = (date.today() + timedelta(days=12)).isoformat()
    created_batch = ctx.client.post(
        "/api/inventory",
        json={
            "ingredient_id": ctx.ingredient_id,
            "quantity": 3,
            "unit": "个",
            "status": "fresh",
            "purchase_date": date.today().isoformat(),
            "expiry_date": same_expiry,
            "storage_location": "冰箱冷藏",
            "client_request_id": "req-r2-noop-seed",
        },
    )
    assert created_batch.status_code == 201, created_batch.text
    batch_id = created_batch.json()["id"]
    batch_ver = created_batch.json()["row_version"]

    noop_resp = ctx.client.patch(
        f"/api/inventory/{batch_id}/expiry-date",
        json={
            "expiry_date": same_expiry,
            "expected_row_version": batch_ver,
            "client_request_id": "req-r2-noop-expiry",
        },
    )
    assert noop_resp.status_code == 200, noop_resp.text
    assert noop_resp.json()["row_version"] == batch_ver

    # Reusing the same client_request_id with a different expiry must return 409 idempotency_key_reused.
    reused_resp = ctx.client.patch(
        f"/api/inventory/{batch_id}/expiry-date",
        json={
            "expiry_date": other_expiry,
            "expected_row_version": batch_ver,
            "client_request_id": "req-r2-noop-expiry",
        },
    )
    assert reused_resp.status_code == 409, reused_resp.text
    assert reused_resp.json()["detail"]["code"] == "idempotency_key_reused"

    # History excludes the no-op operation.
    ops_after_noop = ctx.client.get("/api/inventory/operations", params={"limit": 50}).json()
    assert all(op["summary"]["description"] != "鸡蛋 到期日无变化" for op in ops_after_noop)
