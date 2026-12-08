from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.services.ai_contracts.draft_validation import (
    normalize_inventory_operation_draft,
    normalize_meal_log_draft,
)
from app.core.deps import get_current_auth
from app.core.enums import (
    FoodType,
    IngredientQuantityTrackingMode,
    InventoryOperationStatus,
    InventoryStatus,
    InventoryTargetType,
    MealType,
    MembershipStatus,
    UserRole,
)
from app.core.utils import utcnow
from app.db.session import get_db
from app.main import app
from app.models.domain import (
    AIConversation,
    AIMessage,
    Base,
    Family,
    Food,
    FoodPlanItem,
    Ingredient,
    InventoryItem,
    InventoryOperation,
    MealLogRecordOperation,
    Membership,
    User,
)
from app.schemas.meal_recording import RecordMealRequest
from app.services.ai_auto_execution.policies.simple_meal import SimpleMealPolicy
from app.services.ai_auto_execution.policy_types import (
    AutoExecutionPolicyContext,
    EffectiveAuthorization,
    IntentEvidenceValidation,
)
from app.services.ai_operations.draft_specs.inventory import (
    _execute_inventory_operation,
    _validate_inventory_operation_value,
)
from app.services.ai_operations.experience import create_inventory_quick_draft_from_card
from app.services.ai_operations.inventory import refresh_inventory_result_card
from app.services.ai_operations.meal_logs import execute_meal_log_draft
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.clock import today_for_family
from app.services.inventory_operation_history import revert_inventory_operation
from app.services.inventory_usage import remaining_quantity
from app.services.meal_recording import canonical_record_request_hash


@pytest.fixture()
def m2_02b_ctx() -> Iterator[dict]:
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
    today = today_for_family("family-02b")
    with SessionLocal() as db:
        family = Family(id="family-02b", name="测试家庭", motto="", location="")
        user = User(id="user-02b", username="owner02b", display_name="测试家长")
        membership = Membership(
            id="member-02b",
            family_id=family.id,
            user_id=user.id,
            role=UserRole.OWNER,
            status=MembershipStatus.ACTIVE,
            created_by=user.id,
            updated_by=user.id,
        )
        linked_ing = Ingredient(
            id="ing-linked-milk",
            family_id=family.id,
            name="鲜奶原料",
            category="乳制品",
            default_unit="盒",
            default_storage="冷藏",
            quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            created_by=user.id,
            updated_by=user.id,
        )
        presence_ing = Ingredient(
            id="ing-presence-sauce",
            family_id=family.id,
            name="酱油",
            category="调味",
            default_unit="瓶",
            default_storage="常温",
            quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
            created_by=user.id,
            updated_by=user.id,
        )
        milk_food = Food(
            id="food-milk",
            family_id=family.id,
            name="低温鲜奶",
            type=FoodType.PACKAGED.value,
            category="乳制品",
            default_unit="盒",
            default_storage="冷藏",
            linked_ingredient_id=linked_ing.id,
            unit_conversions=[{"unit": "箱", "ratio_to_default": 2}],
            created_by=user.id,
            updated_by=user.id,
        )
        homemade_food = Food(
            id="food-homemade",
            family_id=family.id,
            name="番茄炒蛋",
            type=FoodType.SELF_MADE.value,
            category="家常菜",
            default_unit="份",
            default_storage="",
            linked_ingredient_id=presence_ing.id,
            created_by=user.id,
            updated_by=user.id,
        )
        unlinked_food = Food(
            id="food-unlinked",
            family_id=family.id,
            name="苏打饼干",
            type=FoodType.PACKAGED.value,
            category="零食",
            default_unit="包",
            default_storage="常温",
            created_by=user.id,
            updated_by=user.id,
        )
        milk_batch_early = InventoryItem(
            id="inv-milk-early",
            family_id=family.id,
            target_type=InventoryTargetType.FOOD.value,
            ingredient_id=None,
            food_id=milk_food.id,
            quantity=Decimal("2.00"),
            consumed_quantity=Decimal("0.00"),
            disposed_quantity=Decimal("0.00"),
            unit="盒",
            entered_quantity=Decimal("2.00"),
            entered_unit="盒",
            status=InventoryStatus.FRESH,
            purchase_date=today - timedelta(days=2),
            expiry_date=today + timedelta(days=2),
            storage_location="冷藏",
            created_by=user.id,
            updated_by=user.id,
        )
        milk_batch_late = InventoryItem(
            id="inv-milk-late",
            family_id=family.id,
            target_type=InventoryTargetType.FOOD.value,
            ingredient_id=None,
            food_id=milk_food.id,
            quantity=Decimal("3.00"),
            consumed_quantity=Decimal("0.00"),
            disposed_quantity=Decimal("0.00"),
            unit="盒",
            entered_quantity=Decimal("3.00"),
            entered_unit="盒",
            status=InventoryStatus.FRESH,
            purchase_date=today - timedelta(days=1),
            expiry_date=today + timedelta(days=10),
            storage_location="冷藏",
            created_by=user.id,
            updated_by=user.id,
        )
        biscuit_batch = InventoryItem(
            id="inv-biscuit-1",
            family_id=family.id,
            target_type=InventoryTargetType.FOOD.value,
            ingredient_id=None,
            food_id=unlinked_food.id,
            quantity=Decimal("3.00"),
            consumed_quantity=Decimal("0.00"),
            disposed_quantity=Decimal("0.00"),
            unit="包",
            entered_quantity=Decimal("3.00"),
            entered_unit="包",
            status=InventoryStatus.FRESH,
            purchase_date=today - timedelta(days=1),
            expiry_date=today + timedelta(days=20),
            storage_location="常温",
            created_by=user.id,
            updated_by=user.id,
        )
        ing_batch = InventoryItem(
            id="inv-linked-ing-1",
            family_id=family.id,
            target_type=InventoryTargetType.INGREDIENT.value,
            ingredient_id=linked_ing.id,
            food_id=None,
            quantity=Decimal("6.00"),
            consumed_quantity=Decimal("0.00"),
            disposed_quantity=Decimal("0.00"),
            unit="盒",
            entered_quantity=Decimal("6.00"),
            entered_unit="盒",
            status=InventoryStatus.FRESH,
            purchase_date=today - timedelta(days=1),
            expiry_date=today + timedelta(days=5),
            storage_location="冷藏",
            created_by=user.id,
            updated_by=user.id,
        )
        plan_item = FoodPlanItem(
            id="plan-milk-breakfast",
            family_id=family.id,
            user_id=user.id,
            food_id=milk_food.id,
            plan_date=today,
            meal_type=MealType.BREAKFAST,
            note="早餐牛奶",
            status="planned",
            created_by=user.id,
            updated_by=user.id,
        )
        db.add_all(
            [
                family,
                user,
                membership,
                linked_ing,
                presence_ing,
                milk_food,
                homemade_food,
                unlinked_food,
                milk_batch_early,
                milk_batch_late,
                biscuit_batch,
                ing_batch,
                plan_item,
            ]
        )
        db.commit()

    def override_db() -> Iterator[Session]:
        with SessionLocal() as session:
            yield session

    def override_auth() -> tuple[User, Membership]:
        with SessionLocal() as session:
            user_row = session.get(User, "user-02b")
            member_row = session.get(Membership, "member-02b")
            assert user_row is not None and member_row is not None
            return user_row, member_row

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_auth] = override_auth
    try:
        yield {
            "client": TestClient(app),
            "SessionLocal": SessionLocal,
            "family_id": "family-02b",
            "user_id": "user-02b",
            "today": today,
        }
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_record_meal_hash_backward_compatibility_and_default_no_deduct(m2_02b_ctx: dict) -> None:
    today = m2_02b_ctx["today"]
    client: TestClient = m2_02b_ctx["client"]
    SessionLocal = m2_02b_ctx["SessionLocal"]

    req_default = RecordMealRequest.model_validate(
        {
            "client_request_id": "req-plain-1",
            "date": today.isoformat(),
            "meal_type": "breakfast",
            "target": {"kind": "new"},
            "entries": [{"food_id": "food-milk", "servings": 1}],
        }
    )
    req_explicit_false = RecordMealRequest.model_validate(
        {
            "client_request_id": "req-plain-2",
            "date": today.isoformat(),
            "meal_type": "breakfast",
            "target": {"kind": "new"},
            "entries": [
                {
                    "food_id": "food-milk",
                    "servings": 1,
                    "deduct_food_stock": False,
                    "deduct_linked_ingredient": False,
                }
            ],
        }
    )
    assert canonical_record_request_hash(req_default) == canonical_record_request_hash(req_explicit_false)

    resp = client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "req-no-deduct",
            "date": today.isoformat(),
            "meal_type": "breakfast",
            "target": {"kind": "new"},
            "entries": [{"food_id": "food-milk", "servings": 1}],
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["operation"]["inventory_operation_id"] is None

    with SessionLocal() as db:
        early = db.get(InventoryItem, "inv-milk-early")
        assert early is not None and remaining_quantity(early) == Decimal("2.00")


def test_record_meal_deducts_food_and_linked_ingredient_and_reverts_atomically(
    m2_02b_ctx: dict,
) -> None:
    today = m2_02b_ctx["today"]
    client: TestClient = m2_02b_ctx["client"]
    SessionLocal = m2_02b_ctx["SessionLocal"]

    payload = {
        "client_request_id": "req-deduct-both",
        "date": today.isoformat(),
        "meal_type": "breakfast",
        "target": {"kind": "new"},
        "entries": [
            {
                "food_id": "food-milk",
                "servings": 1,
                "deduct_food_stock": True,
                "deduct_quantity": 3,
                "deduct_unit": "盒",
                "deduct_linked_ingredient": True,
            }
        ],
    }
    resp = client.post("/api/meal-logs/record", json=payload)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    op_id = body["operation"]["id"]
    inv_op_id = body["operation"]["inventory_operation_id"]
    assert inv_op_id

    # Idempotent replay must NOT double-deduct.
    replay = client.post("/api/meal-logs/record", json=payload)
    assert replay.status_code == 200, replay.text
    assert replay.json()["outcome"] == "replayed"
    assert replay.json()["operation"]["inventory_operation_id"] == inv_op_id

    with SessionLocal() as db:
        early = db.get(InventoryItem, "inv-milk-early")
        late = db.get(InventoryItem, "inv-milk-late")
        ing_batch = db.get(InventoryItem, "inv-linked-ing-1")
        food = db.get(Food, "food-milk")
        inv_op = db.get(InventoryOperation, inv_op_id)
        record_op = db.get(MealLogRecordOperation, op_id)
        from app.services.food_inventory import load_food_stock_summary

        assert early is not None and remaining_quantity(early) == Decimal("0.00")
        assert late is not None and remaining_quantity(late) == Decimal("2.00")
        assert ing_batch is not None and remaining_quantity(ing_batch) == Decimal("3.00")
        assert food is not None and load_food_stock_summary(db, family_id="family-02b", food=food, today=today).total_quantity == Decimal("2.00")
        assert inv_op is not None and inv_op.status == InventoryOperationStatus.APPLIED
        assert record_op is not None and record_op.inventory_operation_id == inv_op_id

    # Revert meal record -> atomically restores food batches + linked ingredient batch.
    rev = client.post(f"/api/meal-logs/record-operations/{op_id}/revert")
    assert rev.status_code == 200, rev.text
    rev_body = rev.json()
    assert rev_body["status"] == "reverted"
    assert rev_body["reverted_inventory_operation_id"] == inv_op_id

    with SessionLocal() as db:
        early = db.get(InventoryItem, "inv-milk-early")
        late = db.get(InventoryItem, "inv-milk-late")
        ing_batch = db.get(InventoryItem, "inv-linked-ing-1")
        food = db.get(Food, "food-milk")
        inv_op = db.get(InventoryOperation, inv_op_id)
        assert early is not None and remaining_quantity(early) == Decimal("2.00")
        assert late is not None and remaining_quantity(late) == Decimal("3.00")
        assert ing_batch is not None and remaining_quantity(ing_batch) == Decimal("6.00")
        assert food is not None and load_food_stock_summary(db, family_id="family-02b", food=food, today=today).total_quantity == Decimal("5.00")
        assert inv_op is not None and inv_op.status == InventoryOperationStatus.REVERTED


def test_record_meal_revert_handles_already_reverted_inventory_and_detects_modified_batch(
    m2_02b_ctx: dict,
) -> None:
    today = m2_02b_ctx["today"]
    client: TestClient = m2_02b_ctx["client"]
    SessionLocal = m2_02b_ctx["SessionLocal"]

    # Case 1: inventory operation already reverted independently -> meal revert succeeds idempotently.
    resp1 = client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "req-pre-reverted",
            "date": today.isoformat(),
            "meal_type": "lunch",
            "target": {"kind": "new"},
            "entries": [{"food_id": "food-unlinked", "servings": 1, "deduct_food_stock": True}],
        },
    )
    assert resp1.status_code == 200, resp1.text
    op1_id = resp1.json()["operation"]["id"]
    inv_op1_id = resp1.json()["operation"]["inventory_operation_id"]
    with SessionLocal() as db:
        revert_inventory_operation(
            db,
            family_id="family-02b",
            user_id="user-02b",
            user_role=UserRole.OWNER,
            operation_id=inv_op1_id,
            now=utcnow(),
        )
        db.commit()
    rev1 = client.post(f"/api/meal-logs/record-operations/{op1_id}/revert")
    assert rev1.status_code == 200, rev1.text
    with SessionLocal() as db:
        biscuit = db.get(InventoryItem, "inv-biscuit-1")
        assert biscuit is not None and remaining_quantity(biscuit) == Decimal("3.00")

    # Case 2: batch modified concurrently after meal record -> meal revert returns 409 without deleting meal.
    resp2 = client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "req-modified-after",
            "date": today.isoformat(),
            "meal_type": "dinner",
            "target": {"kind": "new"},
            "entries": [{"food_id": "food-unlinked", "servings": 1, "deduct_food_stock": True}],
        },
    )
    assert resp2.status_code == 200, resp2.text
    op2_id = resp2.json()["operation"]["id"]
    with SessionLocal() as db:
        biscuit = db.get(InventoryItem, "inv-biscuit-1")
        assert biscuit is not None
        biscuit.notes = "later edit"
        db.commit()
    rev2 = client.post(f"/api/meal-logs/record-operations/{op2_id}/revert")
    assert rev2.status_code == 409, rev2.text


def test_record_meal_deduction_validation_guards(m2_02b_ctx: dict) -> None:
    today = m2_02b_ctx["today"]
    client: TestClient = m2_02b_ctx["client"]

    # Stray deduct_quantity without deduct flag -> 422
    r1 = client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "req-guard-1",
            "date": today.isoformat(),
            "meal_type": "breakfast",
            "target": {"kind": "new"},
            "entries": [{"food_id": "food-milk", "servings": 1, "deduct_quantity": 1}],
        },
    )
    assert r1.status_code == 422

    # selfMade food cannot deduct_food_stock -> 422
    r2 = client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "req-guard-2",
            "date": today.isoformat(),
            "meal_type": "breakfast",
            "target": {"kind": "new"},
            "entries": [{"food_id": "food-homemade", "servings": 1, "deduct_food_stock": True}],
        },
    )
    assert r2.status_code == 422

    # unlinked food cannot deduct_linked_ingredient -> 422
    r3 = client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "req-guard-3",
            "date": today.isoformat(),
            "meal_type": "breakfast",
            "target": {"kind": "new"},
            "entries": [{"food_id": "food-unlinked", "servings": 1, "deduct_linked_ingredient": True}],
        },
    )
    assert r3.status_code == 422

    # presence-only linked ingredient -> 422
    r4 = client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "req-guard-4",
            "date": today.isoformat(),
            "meal_type": "breakfast",
            "target": {"kind": "new"},
            "entries": [{"food_id": "food-homemade", "servings": 1, "deduct_linked_ingredient": True}],
        },
    )
    assert r4.status_code == 422


def test_complete_food_plan_deducts_stock_and_replay_does_not_double_deduct(
    m2_02b_ctx: dict,
) -> None:
    client: TestClient = m2_02b_ctx["client"]
    SessionLocal = m2_02b_ctx["SessionLocal"]

    payload = {
        "expected_food_plan_item_row_version": 1,
        "deduct_food_stock": True,
        "deduct_quantity": 2,
        "deduct_unit": "盒",
        "deduct_linked_ingredient": True,
    }
    resp = client.post("/api/food-plan/plan-milk-breakfast/complete", json=payload)
    assert resp.status_code == 200, resp.text

    # Replaying completion must return existing meal without deducting again!
    replay = client.post("/api/food-plan/plan-milk-breakfast/complete", json=payload)
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == resp.json()["id"]

    with SessionLocal() as db:
        early = db.get(InventoryItem, "inv-milk-early")
        late = db.get(InventoryItem, "inv-milk-late")
        ing_batch = db.get(InventoryItem, "inv-linked-ing-1")
        food = db.get(Food, "food-milk")
        from app.services.food_inventory import load_food_stock_summary

        assert early is not None and remaining_quantity(early) == Decimal("0.00")
        assert late is not None and remaining_quantity(late) == Decimal("3.00")
        assert ing_batch is not None and remaining_quantity(ing_batch) == Decimal("4.00")
        assert food is not None and load_food_stock_summary(db, family_id="family-02b", food=food, today=m2_02b_ctx["today"]).total_quantity == Decimal("3.00")
        ops = list(db.scalars(select(InventoryOperation).where(InventoryOperation.family_id == "family-02b")))
        assert len(ops) == 1


def test_ai_meal_log_deduct_stock_uses_unified_batches_and_simple_policy_denies(
    m2_02b_ctx: dict,
) -> None:
    today = m2_02b_ctx["today"]
    SessionLocal = m2_02b_ctx["SessionLocal"]

    with SessionLocal() as db:
        normalized = normalize_meal_log_draft(
            db,
            family_id="family-02b",
            user_id="user-02b",
            payload={
                "draftType": "meal_log",
                "schemaVersion": "meal_log_operation.v1",
                "action": "create",
                "payload": {
                    "date": today.isoformat(),
                    "mealType": "breakfast",
                    "participantUserIds": ["user-02b"],
                    "foods": [
                        {
                            "foodId": "food-milk",
                            "servings": 1,
                            "deductStock": True,
                            "stockQuantity": 1,
                            "stockUnit": "箱",  # 1 箱 = 2 盒 via Food.unit_conversions
                        }
                    ],
                    "notes": "喝奶",
                    "mood": "",
                    "mediaIds": [],
                },
            },
            phase="proposal",
        )
        assert normalized["payload"]["foods"][0]["stockUnit"] == "箱"
        assert normalized["payload"]["foods"][0]["stockCurrentQuantity"] == "2.5"
        assert normalized["payload"]["foods"][0]["stockAfterQuantity"] == "1.5"

        # SimpleMealPolicy must deny auto-execution whenever deductStock is True.
        policy = SimpleMealPolicy()
        evaluation = policy.evaluate(
            AutoExecutionPolicyContext(
                db=db,
                family_id="family-02b",
                actor_user_id="user-02b",
                draft_type="meal_log",
                payload=normalized,
                evidence=IntentEvidenceValidation(
                    clarity="clear",
                    normalized_evidence={},
                    verified_fields=frozenset(),
                    verified_values={},
                ),
                authorization=EffectiveAuthorization(
                    enabled=True,
                    source="member_override",
                    snapshot={},
                    reason_codes=(),
                ),
                auto_execution_attempted=True,
                has_continuation=False,
                registered_revert_adapters=frozenset({"meal_log.simple_create.v1"}),
            )
        )
        assert not evaluation.allowed

        meal_payload, _ids = execute_meal_log_draft(
            db,
            family_id="family-02b",
            user_id="user-02b",
            payload=normalized,
        )
        db.commit()
        assert meal_payload["id"]

        early = db.get(InventoryItem, "inv-milk-early")
        late = db.get(InventoryItem, "inv-milk-late")
        food = db.get(Food, "food-milk")
        from app.services.food_inventory import load_food_stock_summary

        assert early is not None and remaining_quantity(early) == Decimal("0.00")
        assert late is not None and remaining_quantity(late) == Decimal("3.00")
        assert food is not None and load_food_stock_summary(db, family_id="family-02b", food=food, today=m2_02b_ctx["today"]).total_quantity == Decimal("3.00")
        ops = list(db.scalars(select(InventoryOperation).where(InventoryOperation.family_id == "family-02b")))
        assert len(ops) == 1


def test_ai_inventory_operation_food_consume_dispose_approval_and_quick_card(
    m2_02b_ctx: dict,
) -> None:
    SessionLocal = m2_02b_ctx["SessionLocal"]

    with SessionLocal() as db:
        # 1. Normalize food consume draft (auto FEFO)
        consume_draft = normalize_inventory_operation_draft(
            db,
            family_id="family-02b",
            payload={
                "draftType": "inventory_operation",
                "schemaVersion": "inventory_operation.v1",
                "operations": [
                    {
                        "action": "consume",
                        "targetType": "food",
                        "foodId": "food-milk",
                        "quantity": 3,
                        "unit": "盒",
                    }
                ],
            },
        )
        op = consume_draft["operations"][0]
        assert op["targetType"] == "food"
        assert op["foodId"] == "food-milk"
        assert op["foodName"] == "低温鲜奶"
        assert op["expectedFoodRowVersion"] == 1
        assert [b["id"] for b in op["batchOptions"]] == ["inv-milk-early", "inv-milk-late"]

        # 2. Tampering foodId or expectedFoodRowVersion at approval is rejected.
        tampered = {
            **consume_draft,
            "operations": [{**op, "expectedFoodRowVersion": 99}],
        }
        with pytest.raises(ValueError, match="并发校验信息"):
            _validate_inventory_operation_value(consume_draft, tampered)

        # 3. Execute food consume draft via draft spec -> emits 'food' cache scope + ledger + revertable.
        receipt = _execute_inventory_operation(
            DraftExecuteContext(
                db=db,
                family_id="family-02b",
                user_id="user-02b",
                draft_type="inventory_operation",
                payload=consume_draft,
                operation_idempotency_key="ai-inv-food-op-1",
                concurrency_strategy="entity_version",
                committed_at=utcnow(),
                revertible_until=utcnow() + timedelta(hours=1),
            )
        )
        db.commit()
        assert "food" in receipt.cache_scopes
        assert "inventory" in receipt.cache_scopes
        assert receipt.revert_adapter_key == "inventory.operation_ref.v1"
        assert receipt.revert_context is not None
        inv_op_id = receipt.revert_context["inventory_operation_id"]

        early = db.get(InventoryItem, "inv-milk-early")
        late = db.get(InventoryItem, "inv-milk-late")
        food = db.get(Food, "food-milk")
        from app.services.food_inventory import load_food_stock_summary

        assert early is not None and remaining_quantity(early) == Decimal("0.00")
        assert late is not None and remaining_quantity(late) == Decimal("2.00")
        assert food is not None and load_food_stock_summary(db, family_id="family-02b", food=food, today=m2_02b_ctx["today"]).total_quantity == Decimal("2.00")

        # 4. Revert restores both batches and food mirror.
        revert_inventory_operation(
            db,
            family_id="family-02b",
            user_id="user-02b",
            user_role=UserRole.OWNER,
            operation_id=inv_op_id,
            now=utcnow(),
        )
        db.commit()
        assert remaining_quantity(db.get(InventoryItem, "inv-milk-early")) == Decimal("2.00")
        assert remaining_quantity(db.get(InventoryItem, "inv-milk-late")) == Decimal("3.00")
        reverted_food = db.get(Food, "food-milk")
        assert reverted_food is not None and load_food_stock_summary(db, family_id="family-02b", food=reverted_food, today=m2_02b_ctx["today"]).total_quantity == Decimal("5.00")

        # 5. Dispose food batch + refresh inventory result card
        dispose_draft = normalize_inventory_operation_draft(
            db,
            family_id="family-02b",
            payload={
                "draftType": "inventory_operation",
                "schemaVersion": "inventory_operation.v1",
                "operations": [
                    {
                        "action": "dispose",
                        "targetType": "food",
                        "foodId": "food-milk",
                        "inventoryItemId": "inv-milk-early",
                        "quantity": 2,
                        "unit": "盒",
                        "reason": "开封变质",
                    }
                ],
            },
        )
        dispose_receipt = _execute_inventory_operation(
            DraftExecuteContext(
                db=db,
                family_id="family-02b",
                user_id="user-02b",
                draft_type="inventory_operation",
                payload=dispose_draft,
                operation_idempotency_key="ai-inv-food-op-2",
                concurrency_strategy="entity_version",
                committed_at=utcnow(),
                revertible_until=utcnow() + timedelta(hours=1),
            )
        )
        conv = AIConversation(
            id="conv-card",
            family_id="family-02b",
            owner_user_id="user-02b",
            prompt="库存",
            response="",
            created_by="user-02b",
            title="库存",
        )
        msg = AIMessage(
            id="msg-card",
            conversation_id=conv.id,
            family_id="family-02b",
            role="assistant",
            content="库存情况",
            parts=[
                {
                    "id": "part-card-1",
                    "type": "card",
                    "card": {
                        "id": "card-inv-1",
                        "type": "inventory_summary",
                        "title": "库存总览",
                        "data": {
                            "items": [
                                {
                                    "id": "inv-milk-late",
                                    "sourceType": "food",
                                    "foodId": "food-milk",
                                    "ingredientId": None,
                                    "inventoryItemId": "inv-milk-late",
                                    "name": "低温鲜奶",
                                    "quantity": "3",
                                    "unit": "盒",
                                    "storageLocation": "冷藏",
                                }
                            ]
                        },
                    },
                }
            ],
            created_by="user-02b",
        )
        db.add_all([conv, msg])
        db.flush()
        refresh_inventory_result_card(
            db,
            family_id="family-02b",
            message_id=msg.id,
            result=dispose_receipt.business_entity,
            user_id="user-02b",
        )
        db.commit()

        # 6. Quick draft from food card item: restock -> inventory_intake(food), consume -> inventory_operation(food)
        captured_drafts: list[dict] = []

        def fake_create_draft_approval(**kwargs):
            from app.models.domain import AIApprovalRequest, AITaskDraft

            captured_drafts.append(kwargs["draft_payload"])
            draft = AITaskDraft(
                id=f"draft-quick-{len(captured_drafts)}",
                conversation_id=conv.id,
                family_id="family-02b",
                draft_type=kwargs["draft_payload"]["draft_type"],
                schema_version=kwargs["draft_payload"]["schema_version"],
                payload=kwargs["draft_payload"]["payload"],
                status="pending",
                created_by="user-02b",
                updated_by="user-02b",
            )
            approval = AIApprovalRequest(
                id=f"approval-quick-{len(captured_drafts)}",
                conversation_id=conv.id,
                family_id="family-02b",
                draft_id=draft.id,
                draft_version=1,
                draft_schema_version=kwargs["draft_payload"]["schema_version"],
                approval_type="inventory.apply",
                status="pending",
                request_payload={},
                field_schema=[],
                initial_values={},
                created_by="user-02b",
                updated_by="user-02b",
            )
            return draft, approval

        create_inventory_quick_draft_from_card(
            db,
            family_id="family-02b",
            user_id="user-02b",
            message_id=msg.id,
            part_id="part-card-1",
            card_id="card-inv-1",
            item_id="inv-milk-late",
            action="restock",
            create_draft_approval=fake_create_draft_approval,
        )
        create_inventory_quick_draft_from_card(
            db,
            family_id="family-02b",
            user_id="user-02b",
            message_id=msg.id,
            part_id="part-card-1",
            card_id="card-inv-1",
            item_id="inv-milk-late",
            action="consume",
            create_draft_approval=fake_create_draft_approval,
        )
        assert captured_drafts[0]["draft_type"] == "inventory_intake"
        assert captured_drafts[0]["payload"]["items"][0]["targetKind"] == "food"
        assert captured_drafts[0]["payload"]["items"][0]["targetId"] == "food-milk"
        assert captured_drafts[1]["draft_type"] == "inventory_operation"
        assert captured_drafts[1]["payload"]["operations"][0]["targetType"] == "food"
        assert captured_drafts[1]["payload"]["operations"][0]["foodId"] == "food-milk"


def test_round1_audit_regressions_subprecision_plan_replay_legacy_food_and_card_refresh(
    m2_02b_ctx: dict,
) -> None:
    client = m2_02b_ctx["client"]
    today = m2_02b_ctx["today"]
    SessionLocal = m2_02b_ctx["SessionLocal"]

    # 1. Sub-precision deduction (1 g from 1.25 kg -> 0.00 kg) returns 422 and writes zero InventoryOperations.
    with SessionLocal() as db:
        flour = Food(
            id="food-kg",
            family_id="family-02b",
            name="全麦面粉",
            type=FoodType.PACKAGED,
            category="粮油",
            flavor_tags=[],
            scene_tags=["早餐"],
            suitable_meal_types=["breakfast"],
            scene="早餐",
            notes="",
            routine_note="",
            default_unit="kg",
            default_storage="常温",
            unit_conversions=[{"unit": "g", "ratio_to_default": 0.001}],
            favorite=False,
            created_by="user-02b",
            updated_by="user-02b",
        )
        batch_kg = InventoryItem(
            id="inv-kg-1",
            family_id="family-02b",
            target_type=InventoryTargetType.FOOD.value,
            food_id="food-kg",
            quantity=Decimal("1.25"),
            consumed_quantity=Decimal("0"),
            disposed_quantity=Decimal("0"),
            unit="kg",
            status=InventoryStatus.FRESH,
            purchase_date=today - timedelta(days=1),
            expiry_date=today + timedelta(days=30),
            storage_location="常温",
            notes="",
            created_by="user-02b",
            updated_by="user-02b",
        )
        # Zero-batch ready food cannot generate AI consume draft (raises ValueError).
        legacy_biscuit = Food(
            id="food-legacy-only",
            family_id="family-02b",
            name="空库存饼干",
            type=FoodType.PACKAGED,
            category="零食",
            flavor_tags=[],
            scene_tags=["加餐"],
            suitable_meal_types=["snack"],
            scene="加餐",
            notes="",
            routine_note="",
            default_unit="包",
            default_storage="常温",
            favorite=False,
            created_by="user-02b",
            updated_by="user-02b",
        )
        plan_no_deduct = FoodPlanItem(
            id="plan-r1-replay",
            family_id="family-02b",
            food_id="food-milk",
            plan_date=today,
            meal_type=MealType.LUNCH,
            status="planned",
            note="",
            created_by="user-02b",
            updated_by="user-02b",
        )
        db.add_all([flour, batch_kg, legacy_biscuit, plan_no_deduct])
        db.commit()

    sub_resp = client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "req-subprecision-1",
            "date": today.isoformat(),
            "meal_type": "breakfast",
            "entries": [
                {
                    "food_id": "food-kg",
                    "servings": 1,
                    "deduct_food_stock": True,
                    "deduct_quantity": "1",
                    "deduct_unit": "g",
                }
            ],
        },
    )
    assert sub_resp.status_code == 422
    with SessionLocal() as db:
        assert len(list(db.scalars(select(InventoryOperation).where(InventoryOperation.family_id == "family-02b")))) == 0
        assert remaining_quantity(db.get(InventoryItem, "inv-kg-1")) == Decimal("1.25")

    # 2. Exact 2-decimal full-clear in AI meal_log draft (1.25 kg -> 0 kg) succeeds!
    with SessionLocal() as db:
        full_clear_draft = normalize_meal_log_draft(
            db,
            family_id="family-02b",
            user_id="user-02b",
            payload={
                "draftType": "meal_log",
                "schemaVersion": "meal_log_operation.v1",
                "action": "create",
                "payload": {
                    "date": today.isoformat(),
                    "mealType": "breakfast",
                    "participantUserIds": ["user-02b"],
                    "foods": [
                        {
                            "foodId": "food-kg",
                            "servings": 1,
                            "deductStock": True,
                            "stockQuantity": 1.25,
                            "stockUnit": "kg",
                        }
                    ],
                    "notes": "",
                    "mood": "",
                    "mediaIds": [],
                },
            },
            phase="proposal",
        )
        assert full_clear_draft["payload"]["foods"][0]["stockCurrentQuantity"] == "1.25"
        assert full_clear_draft["payload"]["foods"][0]["stockAfterQuantity"] == "0"

    # 3. Zero-batch food rejects AI consume draft after legacy column retirement.
    with SessionLocal() as db:
        with pytest.raises(ValueError, match="最多只能消费 0包"):
            normalize_inventory_operation_draft(
                db,
                family_id="family-02b",
                payload={
                    "draftType": "inventory_operation",
                    "schemaVersion": "inventory_operation.v1",
                    "operations": [
                        {
                            "action": "consume",
                            "targetType": "food",
                            "foodId": "food-legacy-only",
                            "quantity": 1,
                            "unit": "包",
                        }
                    ],
                },
            )

    # 4. Food plan completion replay rejects changed deduction intent with 409.
    first_complete = client.post(
        "/api/food-plan/plan-r1-replay/complete",
        json={
            "expected_food_plan_item_row_version": 1,
            "deduct_food_stock": False,
        },
    )
    assert first_complete.status_code == 200
    changed_intent = client.post(
        "/api/food-plan/plan-r1-replay/complete",
        json={
            "expected_food_plan_item_row_version": 1,
            "deduct_food_stock": True,
            "deduct_quantity": "2",
            "deduct_unit": "盒",
        },
    )
    assert changed_intent.status_code == 409

    # 5. Overview card with formatted display string "2盒" + food:<id> summary row refresh.
    with SessionLocal() as db:
        conv = AIConversation(
            id="conv-r1-card",
            family_id="family-02b",
            owner_user_id="user-02b",
            prompt="库存",
            response="",
            created_by="user-02b",
            title="库存",
        )
        msg = AIMessage(
            id="msg-r1-card",
            conversation_id=conv.id,
            family_id="family-02b",
            role="assistant",
            content="库存总览",
            parts=[
                {
                    "id": "part-r1-1",
                    "type": "card",
                    "card": {
                        "id": "card-r1-1",
                        "type": "inventory_summary",
                        "title": "库存总览",
                        "data": {
                            "items": [
                                {
                                    "id": "food:food-milk",
                                    "sourceType": "food",
                                    "foodId": "food-milk",
                                    "ingredientId": None,
                                    "inventoryItemId": "inv-milk-early",
                                    "name": "低温鲜奶",
                                    "quantity": "5盒",
                                    "unit": "盒",
                                    "storageLocation": "冷藏",
                                }
                            ]
                        },
                    },
                }
            ],
            created_by="user-02b",
        )
        db.add_all([conv, msg])
        db.flush()

        # Quick draft parses live ORM remaining_quantity instead of crashing on "5盒".
        captured: list[dict] = []

        def fake_create(**kwargs):
            from app.models.domain import AIApprovalRequest, AITaskDraft

            captured.append(kwargs["draft_payload"])
            d = AITaskDraft(
                id=f"d-r1-{len(captured)}",
                conversation_id=conv.id,
                family_id="family-02b",
                draft_type=kwargs["draft_payload"]["draft_type"],
                schema_version=kwargs["draft_payload"]["schema_version"],
                payload=kwargs["draft_payload"]["payload"],
                status="pending",
                created_by="user-02b",
                updated_by="user-02b",
            )
            a = AIApprovalRequest(
                id=f"a-r1-{len(captured)}",
                conversation_id=conv.id,
                family_id="family-02b",
                draft_id=d.id,
                draft_version=1,
                draft_schema_version=kwargs["draft_payload"]["schema_version"],
                approval_type="inventory.apply",
                status="pending",
                request_payload={},
                field_schema=[],
                initial_values={},
                created_by="user-02b",
                updated_by="user-02b",
            )
            return d, a

        create_inventory_quick_draft_from_card(
            db,
            family_id="family-02b",
            user_id="user-02b",
            message_id=msg.id,
            part_id="part-r1-1",
            card_id="card-r1-1",
            item_id="food:food-milk",
            action="dispose",
            create_draft_approval=fake_create,
        )
        assert captured[0]["payload"]["operations"][0]["quantity"] == 2.0

        # Consume 3 boxes across both batches -> refresh updates food:food-milk summary in place (no duplicate rows).
        consume_draft = normalize_inventory_operation_draft(
            db,
            family_id="family-02b",
            payload={
                "draftType": "inventory_operation",
                "schemaVersion": "inventory_operation.v1",
                "operations": [
                    {
                        "action": "consume",
                        "targetType": "food",
                        "foodId": "food-milk",
                        "quantity": 3,
                        "unit": "盒",
                    }
                ],
            },
        )
        receipt = _execute_inventory_operation(
            DraftExecuteContext(
                db=db,
                family_id="family-02b",
                user_id="user-02b",
                draft_type="inventory_operation",
                payload=consume_draft,
                operation_idempotency_key="ai-r1-card-refresh",
                concurrency_strategy="entity_version",
                committed_at=utcnow(),
                revertible_until=utcnow() + timedelta(hours=1),
            )
        )
        refresh_inventory_result_card(
            db,
            family_id="family-02b",
            message_id=msg.id,
            result=receipt.business_entity,
            user_id="user-02b",
        )
        db.commit()
        refreshed_msg = db.get(AIMessage, msg.id)
        assert refreshed_msg is not None
        card_items = refreshed_msg.parts[0]["card"]["data"]["items"]
        assert len(card_items) == 1
        assert card_items[0]["id"] == "food:food-milk"
        assert card_items[0]["quantity"] == "2"
        assert card_items[0]["lastOperation"]["quantity"] == 3.0


def test_round2_audit_regressions_single_deduct_replay_conversion_drift_dispose_all_and_low_stock_card(
    m2_02b_ctx: dict,
) -> None:
    from app.services.ai_contracts.errors import AIConflictError
    from app.services.ai_operations.inventory import refresh_inventory_intake_result_card

    client = m2_02b_ctx["client"]
    today = m2_02b_ctx["today"]
    SessionLocal = m2_02b_ctx["SessionLocal"]

    with SessionLocal() as db:
        plan_food_only = FoodPlanItem(
            id="plan-r2-food-only",
            family_id="family-02b",
            food_id="food-milk",
            plan_date=today,
            meal_type=MealType.BREAKFAST,
            status="planned",
            note="",
            created_by="user-02b",
            updated_by="user-02b",
        )
        plan_ing_only = FoodPlanItem(
            id="plan-r2-ing-only",
            family_id="family-02b",
            food_id="food-milk",
            plan_date=today,
            meal_type=MealType.LUNCH,
            status="planned",
            note="",
            created_by="user-02b",
            updated_by="user-02b",
        )
        plan_both = FoodPlanItem(
            id="plan-r2-both",
            family_id="family-02b",
            food_id="food-milk",
            plan_date=today,
            meal_type=MealType.DINNER,
            status="planned",
            note="",
            created_by="user-02b",
            updated_by="user-02b",
        )
        db.add_all([plan_food_only, plan_ing_only, plan_both])
        db.commit()

    # 1. Single-deduction (food-only, ing-only) and double-deduction identical retries all return 200.
    r_food_1 = client.post(
        "/api/food-plan/plan-r2-food-only/complete",
        json={
            "expected_food_plan_item_row_version": 1,
            "deduct_food_stock": True,
            "deduct_quantity": "1",
            "deduct_unit": "盒",
        },
    )
    assert r_food_1.status_code == 200
    r_food_2 = client.post(
        "/api/food-plan/plan-r2-food-only/complete",
        json={
            "expected_food_plan_item_row_version": 1,
            "deduct_food_stock": True,
            "deduct_quantity": "1",
            "deduct_unit": "盒",
        },
    )
    assert r_food_2.status_code == 200
    assert r_food_2.json()["id"] == r_food_1.json()["id"]

    r_ing_1 = client.post(
        "/api/food-plan/plan-r2-ing-only/complete",
        json={
            "expected_food_plan_item_row_version": 1,
            "deduct_linked_ingredient": True,
            "deduct_quantity": "1",
            "deduct_unit": "盒",
        },
    )
    assert r_ing_1.status_code == 200
    r_ing_2 = client.post(
        "/api/food-plan/plan-r2-ing-only/complete",
        json={
            "expected_food_plan_item_row_version": 1,
            "deduct_linked_ingredient": True,
            "deduct_quantity": "1",
            "deduct_unit": "盒",
        },
    )
    assert r_ing_2.status_code == 200
    assert r_ing_2.json()["id"] == r_ing_1.json()["id"]

    r_both_1 = client.post(
        "/api/food-plan/plan-r2-both/complete",
        json={
            "expected_food_plan_item_row_version": 1,
            "deduct_food_stock": True,
            "deduct_linked_ingredient": True,
            "deduct_quantity": "1",
            "deduct_unit": "盒",
        },
    )
    assert r_both_1.status_code == 200
    # Unlinking linked_ingredient_id AFTER completion must still allow identical replay (200).
    with SessionLocal() as db:
        milk = db.get(Food, "food-milk")
        assert milk is not None
        milk.linked_ingredient_id = None
        db.commit()
    r_both_2 = client.post(
        "/api/food-plan/plan-r2-both/complete",
        json={
            "expected_food_plan_item_row_version": 1,
            "deduct_food_stock": True,
            "deduct_linked_ingredient": True,
            "deduct_quantity": "1",
            "deduct_unit": "盒",
        },
    )
    assert r_both_2.status_code == 200
    assert r_both_2.json()["id"] == r_both_1.json()["id"]

    # 2. AI meal log conversion-rate drift (1 箱 = 2 盒 -> 1 箱 = 4 盒) raises AIConflictError at approval & execution.
    with SessionLocal() as db:
        proposal = normalize_meal_log_draft(
            db,
            family_id="family-02b",
            user_id="user-02b",
            payload={
                "draftType": "meal_log",
                "schemaVersion": "meal_log_operation.v1",
                "action": "create",
                "payload": {
                    "date": today.isoformat(),
                    "mealType": "breakfast",
                    "participantUserIds": ["user-02b"],
                    "foods": [
                        {
                            "foodId": "food-milk",
                            "servings": 1,
                            "deductStock": True,
                            "stockQuantity": 1,
                            "stockUnit": "箱",
                        }
                    ],
                    "notes": "",
                    "mood": "",
                    "mediaIds": [],
                },
            },
            phase="proposal",
        )
        assert proposal["payload"]["foods"][0]["stockConversionRatio"] == "2"
        milk = db.get(Food, "food-milk")
        assert milk is not None
        milk.unit_conversions = [{"unit": "箱", "ratio_to_default": 4}]
        db.commit()

        with pytest.raises(AIConflictError, match="单位换算比例已变更"):
            normalize_meal_log_draft(
                db,
                family_id="family-02b",
                user_id="user-02b",
                payload=proposal,
                phase="approval",
            )
        with pytest.raises(AIConflictError, match="单位换算比例已变更"):
            execute_meal_log_draft(
                db,
                family_id="family-02b",
                user_id="user-02b",
                payload=proposal,
            )

    # 3. AI dispose entire batch in non-divisible secondary unit (1 箱 = 7 盒, 2 盒 remaining) clears exact batch.
    with SessionLocal() as db:
        biscuit = Food(
            id="food-r2-dispose",
            family_id="family-02b",
            name="苏打饼干",
            type=FoodType.PACKAGED,
            category="零食",
            flavor_tags=[],
            scene_tags=["加餐"],
            suitable_meal_types=["snack"],
            scene="加餐",
            notes="",
            routine_note="",
            default_unit="盒",
            default_storage="常温",
            unit_conversions=[{"unit": "箱", "ratio_to_default": 7}],
            favorite=False,
            created_by="user-02b",
            updated_by="user-02b",
        )
        batch_b = InventoryItem(
            id="inv-r2-dispose-1",
            family_id="family-02b",
            target_type=InventoryTargetType.FOOD.value,
            food_id="food-r2-dispose",
            quantity=Decimal("2"),
            consumed_quantity=Decimal("0"),
            disposed_quantity=Decimal("0"),
            unit="盒",
            status=InventoryStatus.FRESH,
            purchase_date=today - timedelta(days=2),
            expiry_date=today + timedelta(days=10),
            storage_location="常温",
            notes="",
            created_by="user-02b",
            updated_by="user-02b",
        )
        db.add_all([biscuit, batch_b])
        db.commit()

        dispose_all_draft = normalize_inventory_operation_draft(
            db,
            family_id="family-02b",
            payload={
                "draftType": "inventory_operation",
                "schemaVersion": "inventory_operation.v1",
                "operations": [
                    {
                        "action": "dispose",
                        "targetType": "food",
                        "foodId": "food-r2-dispose",
                        "inventoryItemId": "inv-r2-dispose-1",
                        "unit": "箱",
                        "reason": "整批受潮",
                    }
                ],
            },
        )
        assert dispose_all_draft["operations"][0]["disposeAll"] is True
        _execute_inventory_operation(
            DraftExecuteContext(
                db=db,
                family_id="family-02b",
                user_id="user-02b",
                draft_type="inventory_operation",
                payload=dispose_all_draft,
                operation_idempotency_key="ai-r2-dispose-all",
                concurrency_strategy="entity_version",
                committed_at=utcnow(),
                revertible_until=utcnow() + timedelta(hours=1),
            )
        )
        db.commit()
        assert remaining_quantity(db.get(InventoryItem, "inv-r2-dispose-1")) == Decimal("0.00")

    # 4. Low-stock card refresh ignores expired batch stock AND intake restock clears suggestedAction.
    with SessionLocal() as db:
        low_food = Food(
            id="food-r2-low",
            family_id="family-02b",
            name="酸奶杯",
            type=FoodType.READY_MADE,
            category="乳品",
            flavor_tags=[],
            scene_tags=["早餐"],
            suitable_meal_types=["breakfast"],
            scene="早餐",
            notes="",
            routine_note="",
            default_unit="盒",
            default_storage="冷藏",
            default_low_stock_threshold=Decimal("5"),
            favorite=False,
            created_by="user-02b",
            updated_by="user-02b",
        )
        usable_batch = InventoryItem(
            id="inv-r2-low-fresh",
            family_id="family-02b",
            target_type=InventoryTargetType.FOOD.value,
            food_id="food-r2-low",
            quantity=Decimal("4"),
            consumed_quantity=Decimal("0"),
            disposed_quantity=Decimal("0"),
            unit="盒",
            status=InventoryStatus.FRESH,
            purchase_date=today - timedelta(days=1),
            expiry_date=today + timedelta(days=15),
            storage_location="冷藏",
            notes="",
            created_by="user-02b",
            updated_by="user-02b",
        )
        expired_batch = InventoryItem(
            id="inv-r2-low-expired",
            family_id="family-02b",
            target_type=InventoryTargetType.FOOD.value,
            food_id="food-r2-low",
            quantity=Decimal("10"),
            consumed_quantity=Decimal("0"),
            disposed_quantity=Decimal("0"),
            unit="盒",
            status=InventoryStatus.FRESH,
            purchase_date=today - timedelta(days=10),
            expiry_date=today - timedelta(days=1),
            storage_location="冷藏",
            notes="",
            created_by="user-02b",
            updated_by="user-02b",
        )
        conv = AIConversation(
            id="conv-r2-low",
            family_id="family-02b",
            owner_user_id="user-02b",
            prompt="低库存",
            response="",
            created_by="user-02b",
            title="低库存",
        )
        msg = AIMessage(
            id="msg-r2-low",
            conversation_id=conv.id,
            family_id="family-02b",
            role="assistant",
            content="低库存提醒",
            parts=[
                {
                    "id": "part-r2-low",
                    "type": "card",
                    "card": {
                        "id": "card-r2-low",
                        "type": "inventory_summary",
                        "title": "低库存提醒",
                        "data": {
                            "queryFocus": "low_stock",
                            "items": [
                                {
                                    "id": "food:food-r2-low",
                                    "sourceType": "food",
                                    "foodId": "food-r2-low",
                                    "ingredientId": None,
                                    "inventoryItemId": None,
                                    "name": "酸奶杯",
                                    "quantity": "5",
                                    "unit": "盒",
                                    "displayStatus": "low_stock",
                                    "suggestedAction": "restock",
                                }
                            ],
                        },
                    },
                }
            ],
            created_by="user-02b",
        )
        db.add_all([low_food, usable_batch, expired_batch, conv, msg])
        db.commit()

        refresh_inventory_result_card(
            db,
            family_id="family-02b",
            message_id=msg.id,
            result={"operations": [{"operation": "consume", "food_id": "food-r2-low", "quantity": 1, "unit": "盒"}]},
            user_id="user-02b",
        )
        db.commit()
        refreshed = db.get(AIMessage, msg.id)
        assert refreshed is not None
        row = refreshed.parts[0]["card"]["data"]["items"][0]
        assert row["quantity"] == "4"
        assert row["displayStatus"] == "low_stock"
        assert row["suggestedAction"] == "restock"

        # Now restock 2 fresh boxes -> usable becomes 6 > threshold 5 -> suggestedAction cleared!
        usable_batch = db.get(InventoryItem, "inv-r2-low-fresh")
        assert usable_batch is not None
        usable_batch.quantity = Decimal("6")
        db.commit()
        refresh_inventory_intake_result_card(
            db,
            family_id="family-02b",
            message_id=msg.id,
            result={"items": [{"food_id": "food-r2-low", "entered_quantity": 2, "entered_unit": "盒"}]},
            user_id="user-02b",
        )
        db.commit()
        refreshed_after_intake = db.get(AIMessage, msg.id)
        assert refreshed_after_intake is not None
        row2 = refreshed_after_intake.parts[0]["card"]["data"]["items"][0]
        assert row2["quantity"] == "6"
        assert row2["displayStatus"] == "available"
        assert "suggestedAction" not in row2
