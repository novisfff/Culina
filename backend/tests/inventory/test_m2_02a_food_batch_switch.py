from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai.kitchen.context import load_agent_context
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.inventory import (
    INVENTORY_SUMMARY_OUTPUT,
    inventory_items_output_schema,
    inventory_read_available_items,
    inventory_read_expired_items,
    inventory_read_expiring_items,
    inventory_read_low_stock_items,
    inventory_read_summary,
)
from app.ai.tools.draft_validation import normalize_meal_log_draft
from app.ai.tools.validation import validate_json_value
from app.core.deps import get_current_auth
from app.core.enums import (
    FoodType,
    IngredientQuantityTrackingMode,
    InventoryConfirmationSource,
    InventoryOperationEntityType,
    InventoryOperationStatus,
    InventoryStatus,
    InventoryTargetType,
    MembershipStatus,
    UserRole,
)
from app.core.utils import utcnow
from app.db.base import Base
from app.db.session import get_db
from app.main import app as fastapi_app
from app.models.domain import (
    Family,
    Food,
    InventoryItem,
    InventoryOperation,
    InventoryOperationLine,
    Membership,
    SearchIndexJob,
    ShoppingListItem,
    User,
)
from app.schemas.inventory_intake import InventoryIntakeRequest
from app.services.ai_revert.adapters.inventory_operation_ref import InventoryOperationRefAdapter
from app.services.ai_revert.types import AIRevertContext
from app.services.food_inventory import load_food_stock_summary
from app.services.inventory_intake import apply_inventory_intake
from app.services.inventory_operation_history import revert_inventory_operation
from app.services.inventory_operations import apply_inventory_quantity_operations
from app.services.inventory_usage import remaining_quantity
from app.services.meal_log_foods import can_delete_record_created_food, create_minimal_meal_food
from app.services.recipe_deletion import FoodHasHistoryError, assert_food_deletable
from app.services.search.hybrid import _load_food_business_signals


TODAY = date(2026, 12, 2)


@pytest.fixture
def m2_02a_env() -> Iterator[tuple[sessionmaker[Session], TestClient, dict[str, str]]]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

    with factory() as db:
        family = Family(id="fam-m2-02a", name="批次测试家庭")
        owner = User(
            id="user-m2-02a",
            username="m2-02a-owner",
            display_name="主厨",
            is_active=True,
        )
        membership = Membership(
            id="mem-m2-02a",
            family_id=family.id,
            user_id=owner.id,
            role=UserRole.OWNER,
            status=MembershipStatus.ACTIVE,
        )
        db.add_all([family, owner, membership])
        db.commit()

    def _override_db() -> Iterator[Session]:
        with factory() as session:
            yield session

    def _override_auth():
        with factory() as session:
            u = session.get(User, "user-m2-02a")
            m = session.get(Membership, "mem-m2-02a")
            assert u is not None and m is not None
            return u, m

    fastapi_app.dependency_overrides[get_db] = _override_db
    fastapi_app.dependency_overrides[get_current_auth] = _override_auth
    try:
        client = TestClient(fastapi_app)
        yield factory, client, {"family_id": "fam-m2-02a", "user_id": "user-m2-02a"}
    finally:
        fastapi_app.dependency_overrides.clear()
        engine.dispose()


def _create_packaged_milk(client: TestClient, *, name: str = "巴氏鲜奶") -> dict:
    resp = client.post(
        "/api/foods",
        json={
            "name": name,
            "type": "packaged",
            "category": "乳制品",
            "suitable_meal_types": ["breakfast"],
            "source_name": "山姆",
            "purchase_source": "山姆",
            "notes": "早餐常备",
            "default_unit": "盒",
            "default_storage": "冷藏",
            "default_low_stock_threshold": 2,
            "unit_conversions": [{"unit": "箱", "ratio_to_default": 12}],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_multi_batch_food_restock_fefo_consume_reveals_next_expiry_and_protects_note_patch(
    m2_02a_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    factory, client, _ = m2_02a_env

    with patch("app.api.foods.today_for_family", return_value=TODAY), patch(
        "app.services.food_inventory.today_for_family", return_value=TODAY
    ), patch("app.api.inventory.today_for_family", return_value=TODAY):
        created = _create_packaged_milk(client)
        food_id = created["id"]
        assert created["row_version"] == 1

        # Batch 1: 2 盒 expiring 2026-12-05
        r1 = client.post(
            f"/api/foods/{food_id}/stock/restock",
            json={
                "expected_row_version": created["row_version"],
                "quantity": 2,
                "unit": "盒",
                "expiry_date": "2026-12-05",
                "storage_location": "冷藏",
                "note": "第一批",
            },
        )
        assert r1.status_code == 200, r1.text
        b1_food = r1.json()
        assert b1_food["row_version"] == 2
        assert b1_food["stock_quantity"] == 2
        assert b1_food["expiry_date"] == "2026-12-05"

        # Batch 2: 0.5 箱 (= 6 盒) expiring 2026-12-20
        r2 = client.post(
            f"/api/foods/{food_id}/stock/restock",
            json={
                "expected_row_version": b1_food["row_version"],
                "quantity": 0.5,
                "unit": "箱",
                "expiry_date": "2026-12-20",
                "storage_location": "冷藏",
                "note": "第二批整箱拆装",
            },
        )
        assert r2.status_code == 200, r2.text
        b2_food = r2.json()
        assert b2_food["row_version"] == 3
        assert b2_food["stock_quantity"] == 8
        assert b2_food["stock_unit"] == "盒"
        assert b2_food["expiry_date"] == "2026-12-05"

        # Overview shows 2 separate concrete batch rows with both food_row_version and batch_row_version.
        overview_resp = client.get("/api/inventory/overview?scope=food")
        assert overview_resp.status_code == 200, overview_resp.text
        food_rows = [row for row in overview_resp.json()["items"] if row["source_id"] == food_id]
        assert len(food_rows) == 2
        assert all(row["inventory_item_id"] is not None for row in food_rows)
        assert all(row["row_version"] == 3 for row in food_rows)
        assert all(row["food_row_version"] == 3 for row in food_rows)
        assert all(row["batch_row_version"] == 1 for row in food_rows)
        assert {row["expiry_date"] for row in food_rows} == {"2026-12-05", "2026-12-20"}

        # Legacy PATCH editing only notes must NOT disturb the 2 batches and must bump row_version once.
        patch_resp = client.patch(
            f"/api/foods/{food_id}",
            json={
                "name": "巴氏鲜奶",
                "type": "packaged",
                "category": "乳制品",
                "suitable_meal_types": ["breakfast"],
                "source_name": "山姆",
                "purchase_source": "山姆",
                "notes": "只改备注不破坏多批次",
                "stock_quantity": 8,
                "stock_unit": "盒",
                "storage_location": "冷藏",
                "expiry_date": "2026-12-05",
                "expected_row_version": b2_food["row_version"],
            },
        )
        assert patch_resp.status_code == 200, patch_resp.text
        patched = patch_resp.json()
        assert patched["row_version"] == 4
        assert patched["stock_quantity"] == 8
        assert patched["expiry_date"] == "2026-12-05"
        with factory() as db:
            batches = list(
                db.scalars(
                    select(InventoryItem)
                    .where(
                        InventoryItem.target_type == InventoryTargetType.FOOD.value,
                        InventoryItem.food_id == food_id,
                    )
                    .order_by(InventoryItem.expiry_date.asc())
                )
            )
            assert [(remaining_quantity(b), b.expiry_date) for b in batches] == [
                (Decimal("2.00"), date(2026, 12, 5)),
                (Decimal("6.00"), date(2026, 12, 20)),
            ]

        # FEFO consume 2 盒 depletes batch 1 and AUTOMATICALLY reveals batch 2 expiry (2026-12-20)!
        consume_resp = client.post(
            f"/api/foods/{food_id}/stock/consume",
            json={
                "expected_row_version": patched["row_version"],
                "quantity": 2,
                "unit": "盒",
                "note": "先喝早到期那批",
            },
        )
        assert consume_resp.status_code == 200, consume_resp.text
        after_consume = consume_resp.json()
        assert after_consume["row_version"] == 5
        assert after_consume["stock_quantity"] == 6
        assert after_consume["expiry_date"] == "2026-12-20"

        # Add an already-expired batch (2026-11-28, 1 盒): consume prefers fresh batch 2; dispose prefers expired batch!
        expired_restock = client.post(
            f"/api/foods/{food_id}/stock/restock",
            json={
                "expected_row_version": after_consume["row_version"],
                "quantity": 1,
                "unit": "盒",
                "expiry_date": "2026-11-28",
                "storage_location": "冷藏",
            },
        )
        assert expired_restock.status_code == 200, expired_restock.text
        after_exp_add = expired_restock.json()
        assert after_exp_add["stock_quantity"] == 7
        assert after_exp_add["expiry_date"] == "2026-12-20"  # earliest usable expiry

        c2 = client.post(
            f"/api/foods/{food_id}/stock/consume",
            json={
                "expected_row_version": after_exp_add["row_version"],
                "quantity": 1,
                "unit": "盒",
            },
        )
        assert c2.status_code == 200, c2.text
        with factory() as db:
            active = {
                b.expiry_date: remaining_quantity(b)
                for b in db.scalars(
                    select(InventoryItem).where(
                        InventoryItem.target_type == InventoryTargetType.FOOD.value,
                        InventoryItem.food_id == food_id,
                    )
                )
                if remaining_quantity(b) > 0
            }
            assert active == {
                date(2026, 11, 28): Decimal("1.00"),
                date(2026, 12, 20): Decimal("5.00"),
            }

        d1 = client.post(
            f"/api/foods/{food_id}/stock/dispose",
            json={
                "expected_row_version": c2.json()["row_version"],
                "quantity": 1,
                "unit": "盒",
                "reason": "已过期销毁",
            },
        )
        assert d1.status_code == 200, d1.text
        with factory() as db:
            active_after_dispose = {
                b.expiry_date: remaining_quantity(b)
                for b in db.scalars(
                    select(InventoryItem).where(
                        InventoryItem.target_type == InventoryTargetType.FOOD.value,
                        InventoryItem.food_id == food_id,
                    )
                )
                if remaining_quantity(b) > 0
            }
            assert active_after_dispose == {date(2026, 12, 20): Decimal("5.00")}


def test_food_shopping_intake_with_unit_conversion_partial_and_revert(
    m2_02a_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    factory, client, ids = m2_02a_env
    food_payload = _create_packaged_milk(client, name="入库鲜奶")
    food_id = food_payload["id"]

    with factory() as db:
        shopping = ShoppingListItem(
            id="shop-food-milk",
            family_id=ids["family_id"],
            food_id=food_id,
            title="入库鲜奶",
            quantity=Decimal("12"),
            unit="盒",
            quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            reason="补货",
            done=False,
            created_by=ids["user_id"],
            updated_by=ids["user_id"],
        )
        db.add(shopping)
        db.commit()

        req = InventoryIntakeRequest.model_validate(
            {
                "client_request_id": "m2-02a-food-intake-conv",
                "intake_date": "2026-12-02",
                "items": [
                    {
                        "line_id": "milk-half-box",
                        "source_kind": "shopping_item",
                        "action": "stock_and_fulfill",
                        "shopping_item_id": shopping.id,
                        "expected_shopping_item_row_version": shopping.row_version,
                        "target_kind": "food",
                        "target_id": food_id,
                        "expected_food_row_version": 1,
                        "actual_quantity": "0.5",
                        "unit": "箱",
                        "expiry_date": "2026-12-15",
                        "storage_location": "冷藏",
                    }
                ],
            }
        )
        res = apply_inventory_intake(
            db,
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            request=req,
            business_date=TODAY,
            user_role=UserRole.OWNER,
        )
        db.commit()

        assert len(res.items) == 1
        item_res = res.items[0]
        assert item_res.result == "partial"
        assert item_res.remaining_planned_quantity == Decimal("6.00")
        assert item_res.food_id == food_id
        assert item_res.inventory_item_id is not None

        batch = db.get(InventoryItem, item_res.inventory_item_id)
        assert batch is not None
        assert batch.target_type == InventoryTargetType.FOOD.value
        assert batch.food_id == food_id
        assert batch.ingredient_id is None
        assert batch.quantity == Decimal("6.00")
        assert batch.unit == "盒"
        assert batch.entered_quantity == Decimal("0.50")
        assert batch.entered_unit == "箱"
        assert batch.last_confirmation_source == InventoryConfirmationSource.SHOPPING_INTAKE

        food = db.get(Food, food_id)
        assert food is not None
        assert food.row_version == 2
        assert food.stock_quantity == Decimal("6.00")
        assert food.expiry_date == date(2026, 12, 15)

        lines = list(
            db.scalars(
                select(InventoryOperationLine)
                .where(InventoryOperationLine.operation_id == res.operation_id)
                .order_by(InventoryOperationLine.sequence.asc())
            )
        )
        assert [line.entity_type for line in lines] == [
            InventoryOperationEntityType.INVENTORY_ITEM,
            InventoryOperationEntityType.SHOPPING_LIST_ITEM,
            InventoryOperationEntityType.FOOD,
        ]
        assert lines[2].change_metadata == {"role": "collection_version_guard"}

        # Revert restores shopping quantity=12, deletes the created batch, syncs Food, and bumps row_version by 1.
        reverted = revert_inventory_operation(
            db,
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            user_role=UserRole.OWNER,
            operation_id=res.operation_id,
            now=utcnow(),
        )
        db.commit()
        assert reverted.status == InventoryOperationStatus.REVERTED
        assert db.get(InventoryItem, item_res.inventory_item_id) is None
        db.refresh(shopping)
        db.refresh(food)
        assert shopping.done is False
        assert shopping.quantity == Decimal("12.00")
        assert food.row_version == 3
        assert food.stock_quantity == Decimal("0.00")
        assert food.expiry_date is None
        assert food.inventory_last_confirmed_at is None
        jobs = list(
            db.scalars(
                select(SearchIndexJob).where(
                    SearchIndexJob.family_id == ids["family_id"],
                    SearchIndexJob.entity_type == "food",
                    SearchIndexJob.entity_id == food_id,
                )
            )
        )
        assert len(jobs) >= 1


def test_food_reconciliation_batch_native_actions_expired_count_scope_conflict_and_revert(
    m2_02a_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    factory, client, ids = m2_02a_env

    with patch("app.api.foods.today_for_family", return_value=TODAY), patch(
        "app.api.inventory_reconciliation.today_for_family", return_value=TODAY
    ), patch("app.services.food_inventory.today_for_family", return_value=TODAY):
        food_payload = _create_packaged_milk(client, name="盘点鲜奶")
        food_id = food_payload["id"]

        with patch("app.api.foods.today_for_family", return_value=date(2026, 11, 20)):
            r1 = client.post(
                f"/api/foods/{food_id}/stock/restock",
                json={
                    "expected_row_version": 1,
                    "quantity": 1,
                    "unit": "盒",
                    "expiry_date": "2026-11-29",  # expired relative to 2026-12-02
                    "storage_location": "冷藏",
                },
            )
            assert r1.status_code == 200
        r2 = client.post(
            f"/api/foods/{food_id}/stock/restock",
            json={
                "expected_row_version": r1.json()["row_version"],
                "quantity": 3,
                "unit": "盒",
                "expiry_date": "2026-12-10",  # fresh
                "storage_location": "冷藏",
            },
        )
        assert r2.status_code == 200

        recon_get = client.get("/api/inventory/reconciliation?scope=refrigerated")
        assert recon_get.status_code == 200, recon_get.text
        recon_body = recon_get.json()
        assert recon_body["summary"]["expired_physical_batches"] == 1
        food_group = next(g for g in recon_body["groups"] if g["kind"] == "food" and g["food_id"] == food_id)
        assert food_group["default_unit"] == "盒"
        assert food_group["unit_conversions"] == [{"unit": "箱", "ratio_to_default": 12.0}]
        assert len(food_group["batches"]) == 2
        assert Decimal(str(food_group["stock_quantity"])) == Decimal("4.00")

        # 1. Batch-native adjust_batches: zero out expired batch + create a new 0.5 箱 (= 6 盒) batch.
        exp_batch = next(b for b in food_group["batches"] if b["expiry_date"] == "2026-11-29")
        fresh_batch = next(b for b in food_group["batches"] if b["expiry_date"] == "2026-12-10")
        adjust_resp = client.post(
            "/api/inventory/reconciliations",
            json={
                "client_request_id": "m2-02a-recon-adjust-1",
                "scope": "refrigerated",
                "groups": [
                    {
                        "kind": "food",
                        "food_id": food_id,
                        "expected_row_version": food_group["row_version"],
                        "action": "adjust_batches",
                        "observed_batches": [
                            {"inventory_item_id": b["inventory_item_id"], "expected_row_version": b["row_version"]}
                            for b in food_group["batches"]
                        ],
                        "updates": [
                            {
                                "inventory_item_id": exp_batch["inventory_item_id"],
                                "expected_row_version": exp_batch["row_version"],
                                "actual_remaining_quantity": "0",
                                "inventory_status": "fresh",
                                "purchase_date": exp_batch["purchase_date"],
                                "expiry_date": exp_batch["expiry_date"],
                                "storage_location": "冷藏",
                                "notes": "已丢弃",
                            }
                        ],
                        "creates": [
                            {
                                "client_line_id": "new-box-line",
                                "actual_remaining_quantity": "0.5",
                                "unit": "箱",
                                "inventory_status": "fresh",
                                "purchase_date": "2026-12-02",
                                "expiry_date": "2026-12-25",
                                "storage_location": "冷藏",
                                "notes": "新开一箱",
                            }
                        ],
                    }
                ],
            },
        )
        assert adjust_resp.status_code == 200, adjust_resp.text
        adjust_op_id = adjust_resp.json()["operation_id"]

        with factory() as db:
            food = db.get(Food, food_id)
            assert food is not None
            # row_version advanced by EXACTLY 1 (3 -> 4), never double-bumped!
            assert food.row_version == food_group["row_version"] + 1
            summary = load_food_stock_summary(db, family_id=ids["family_id"], food=food, today=TODAY)
            assert summary.active_batch_count == 2
            assert summary.total_quantity == Decimal("9.00")  # 3 + 6
            assert summary.earliest_expiry_date == date(2026, 12, 10)
            fresh_row = db.get(InventoryItem, fresh_batch["inventory_item_id"])
            assert fresh_row is not None and fresh_row.last_confirmed_at is not None

        # 2. Scope conflict check: submitting stale observed_batches (missing the newly created batch) returns 409 scope_changed.
        stale_scope = client.post(
            "/api/inventory/reconciliations",
            json={
                "client_request_id": "m2-02a-recon-scope-conflict",
                "scope": "refrigerated",
                "groups": [
                    {
                        "kind": "food",
                        "food_id": food_id,
                        "expected_row_version": food_group["row_version"] + 1,
                        "action": "confirm_all",
                        "observed_batches": [
                            {"inventory_item_id": fresh_batch["inventory_item_id"], "expected_row_version": fresh_batch["row_version"] + 1}
                        ],
                    }
                ],
            },
        )
        assert stale_scope.status_code == 409, stale_scope.text
        assert stale_scope.json()["detail"]["code"] == "scope_changed"

        # 3. Revert adjust_batches restores expired batch (1 盒), deletes created 6 盒 batch, bumps row_version by 1.
        with factory() as db:
            revert_res = revert_inventory_operation(
                db,
                family_id=ids["family_id"],
                user_id=ids["user_id"],
                user_role=UserRole.OWNER,
                operation_id=adjust_op_id,
                now=utcnow(),
            )
            db.commit()
            assert revert_res.status == InventoryOperationStatus.REVERTED
            food = db.get(Food, food_id)
            assert food is not None
            assert food.row_version == food_group["row_version"] + 2
            restored_summary = load_food_stock_summary(db, family_id=ids["family_id"], food=food, today=TODAY)
            assert restored_summary.active_batch_count == 2
            assert restored_summary.total_quantity == Decimal("4.00")

        # 4. Batch-native set_absent clears all active batches cleanly.
        recon_get_2 = client.get("/api/inventory/reconciliation?scope=refrigerated").json()
        food_group_2 = next(g for g in recon_get_2["groups"] if g["kind"] == "food" and g["food_id"] == food_id)
        absent_resp = client.post(
            "/api/inventory/reconciliations",
            json={
                "client_request_id": "m2-02a-recon-absent",
                "scope": "refrigerated",
                "groups": [
                    {
                        "kind": "food",
                        "food_id": food_id,
                        "expected_row_version": food_group_2["row_version"],
                        "action": "set_absent",
                        "observed_batches": [
                            {"inventory_item_id": b["inventory_item_id"], "expected_row_version": b["row_version"]}
                            for b in food_group_2["batches"]
                        ],
                    }
                ],
            },
        )
        assert absent_resp.status_code == 200, absent_resp.text
        with factory() as db:
            food = db.get(Food, food_id)
            assert food is not None
            assert food.stock_quantity == Decimal("0.00")
            assert (food.storage_location or "") == ""


def test_unified_quantity_ledger_food_consume_and_ai_revert_adapter_scope(
    m2_02a_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    factory, client, ids = m2_02a_env

    with patch("app.api.foods.today_for_family", return_value=TODAY), patch(
        "app.services.food_inventory.today_for_family", return_value=TODAY
    ):
        food_payload = _create_packaged_milk(client, name="账本酸奶")
        food_id = food_payload["id"]
        r1 = client.post(
            f"/api/foods/{food_id}/stock/restock",
            json={"expected_row_version": 1, "quantity": 2, "unit": "盒", "expiry_date": "2026-12-05", "storage_location": "冷藏"},
        )
        r2 = client.post(
            f"/api/foods/{food_id}/stock/restock",
            json={"expected_row_version": r1.json()["row_version"], "quantity": 4, "unit": "盒", "expiry_date": "2026-12-18", "storage_location": "冷藏"},
        )
        assert r1.status_code == 200 and r2.status_code == 200

        with factory() as db:
            ledger = apply_inventory_quantity_operations(
                db,
                family_id=ids["family_id"],
                actor_user_id=ids["user_id"],
                operations=[
                    {
                        "operation_type": "consume",
                        "target_type": "food",
                        "food_id": food_id,
                        "quantity": Decimal("3"),
                        "unit": "盒",
                        "note": "统一账本扣减跨两批",
                    }
                ],
                client_request_id="m2-02a-ledger-food-1",
                now=datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc),
            )
            db.commit()

            food = db.get(Food, food_id)
            assert food is not None
            assert food.stock_quantity == Decimal("3.00")
            assert food.expiry_date == date(2026, 12, 18)

            adapter = InventoryOperationRefAdapter()
            ctx = AIRevertContext(
                db=db,
                operation=SimpleNamespace(
                    revert_context_json={
                        "schema_version": 1,
                        "inventory_operation_id": ledger.id,
                    }
                ),  # type: ignore[arg-type]
                family_id=ids["family_id"],
                actor_user_id=ids["user_id"],
                actor_role=UserRole.OWNER,
                now=datetime(2026, 12, 2, 10, 5, tzinfo=timezone.utc),
            )
            receipt = adapter.revert(ctx)
            db.commit()

            assert "food" in receipt.cache_scopes
            assert "inventory" in receipt.cache_scopes
            db.refresh(food)
            assert food.stock_quantity == Decimal("6.00")
            assert food.expiry_date == date(2026, 12, 5)


def test_recommendations_search_signals_deletion_guards_and_ai_tools_for_food_batches(
    m2_02a_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    factory, client, ids = m2_02a_env

    with patch("app.api.foods.today_for_family", return_value=TODAY), patch(
        "app.services.food_inventory.today_for_family", return_value=TODAY
    ), patch("app.ai.tools.catalog.inventory.today_for_family", return_value=TODAY):
        # Food A: 1 expired batch + 1 fresh batch expiring in 2 days (remains eligible & boosted!)
        food_mixed = _create_packaged_milk(client, name="混批鲜奶")
        r_exp = client.post(
            f"/api/foods/{food_mixed['id']}/stock/restock",
            json={"expected_row_version": 1, "quantity": 1, "unit": "盒", "expiry_date": "2026-11-28", "storage_location": "冷藏"},
        )
        r_fresh = client.post(
            f"/api/foods/{food_mixed['id']}/stock/restock",
            json={"expected_row_version": r_exp.json()["row_version"], "quantity": 1, "unit": "盒", "expiry_date": "2026-12-04", "storage_location": "冷藏"},
        )
        assert r_exp.status_code == 200 and r_fresh.status_code == 200

        # Food B: all batches expired (excluded from recommendations!)
        food_all_exp = _create_packaged_milk(client, name="全过期酸奶")
        r_b = client.post(
            f"/api/foods/{food_all_exp['id']}/stock/restock",
            json={"expected_row_version": 1, "quantity": 2, "unit": "盒", "expiry_date": "2026-11-25", "storage_location": "冷藏"},
        )
        assert r_b.status_code == 200

        # Food C: threshold configured (default_low_stock_threshold=2) with 0 stock (depleted low-stock alert!)
        food_depleted = _create_packaged_milk(client, name="断货燕麦奶")

        # 1. Recommendations
        rec_resp = client.get("/api/foods/recommendations?now=2026-12-02T07:30:00&meal_type=breakfast")
        assert rec_resp.status_code == 200, rec_resp.text
        rec_items = {item["food"]["id"]: item for item in rec_resp.json()["items"]}
        assert food_mixed["id"] in rec_items
        assert any("2 天内到期" in reason for reason in rec_items[food_mixed["id"]]["reasons"])
        assert food_all_exp["id"] not in rec_items

        # 2. Type-change guard & deletion guards
        type_change = client.patch(
            f"/api/foods/{food_mixed['id']}",
            json={
                "name": "混批鲜奶",
                "type": "takeout",
                "category": "外卖",
                "expected_row_version": r_fresh.json()["row_version"],
            },
        )
        assert type_change.status_code == 400
        assert "在库批次" in type_change.json()["detail"]

        with factory() as db:
            mixed_obj = db.get(Food, food_mixed["id"])
            assert mixed_obj is not None
            with pytest.raises(FoodHasHistoryError):
                assert_food_deletable(db, food_id=mixed_obj.id, family_id=ids["family_id"])
            minimal_ready = create_minimal_meal_food(
                db,
                family_id=ids["family_id"],
                user_id=ids["user_id"],
                name="即食最小食物",
                food_type=FoodType.READY_MADE,
            )
            assert can_delete_record_created_food(db, minimal_ready) is True
            db.add(
                InventoryItem(
                    id="inv-minimal-ready-guard",
                    family_id=ids["family_id"],
                    target_type=InventoryTargetType.FOOD.value,
                    ingredient_id=None,
                    food_id=minimal_ready.id,
                    quantity=Decimal("1.00"),
                    consumed_quantity=Decimal("0.00"),
                    disposed_quantity=Decimal("0.00"),
                    unit="份",
                    status=InventoryStatus.FRESH,
                    purchase_date=TODAY,
                    storage_location="冷藏",
                    created_by=ids["user_id"],
                    updated_by=ids["user_id"],
                )
            )
            db.flush()
            assert can_delete_record_created_food(db, minimal_ready) is False
            db.rollback()

            # 3. Search business signals
            signals = _load_food_business_signals(
                db,
                family_id=ids["family_id"],
                food_ids=[food_mixed["id"], food_all_exp["id"]],
                today=TODAY,
            )
            assert signals[("food", food_mixed["id"])].inventory_available is True
            assert signals[("food", food_mixed["id"])].days_until_expiry == 2
            assert signals[("food", food_all_exp["id"])].inventory_available is False
            assert signals[("food", food_all_exp["id"])].days_until_expiry == -7

            # 4. AI read tools + load_agent_context + schema validation
            agent_ctx = load_agent_context(
                db,
                family_id=ids["family_id"],
                mode=None,
                subject={},
                include_inventory=True,
                include_meal_logs=False,
            )
            assert len(agent_ctx.inventory_items) == 3

            tool_ctx = ToolContext(
                db=db,
                family_id=ids["family_id"],
                user_id=ids["user_id"],
                conversation_id="conv-m2-02a",
                run_id="run-m2-02a",
            )
            avail = inventory_read_available_items(tool_ctx, {"limit": 20})
            expiring = inventory_read_expiring_items(tool_ctx, {"days": 7, "limit": 20})
            expired = inventory_read_expired_items(tool_ctx, {"limit": 20})
            low_stock = inventory_read_low_stock_items(tool_ctx, {"limit": 20})
            summary = inventory_read_summary(tool_ctx, {"days": 7})

            validate_json_value(avail, inventory_items_output_schema("available"), location="available")
            validate_json_value(expiring, inventory_items_output_schema("expiring"), location="expiring")
            validate_json_value(expired, inventory_items_output_schema("expired"), location="expired")
            validate_json_value(low_stock, inventory_items_output_schema("low_stock"), location="low_stock")
            validate_json_value(summary, INVENTORY_SUMMARY_OUTPUT, location="summary")

            assert len(avail["items"]) == 3
            assert all(item["sourceType"] == "food" and item["inventoryItemId"] is not None for item in avail["items"])
            assert [item["foodId"] for item in expiring["items"]] == [food_mixed["id"]]
            assert len(expired["items"]) == 2
            # Low-stock includes both active low-stock food batches (<=2) AND depleted food C (default_low_stock_threshold=2)
            low_stock_food_ids = {item["foodId"] for item in low_stock["items"] if item["sourceType"] == "food"}
            assert food_depleted["id"] in low_stock_food_ids
            assert food_mixed["id"] in low_stock_food_ids
            assert summary["foodStockCount"] == 3
            assert summary["expiringCount"] == 1
            assert summary["expiredCount"] == 2

            # 5. normalize_meal_log_draft reads live batch stock even if legacy Food.stock_quantity were stale.
            mixed_obj.stock_quantity = Decimal("0.00")
            db.flush()
            draft = normalize_meal_log_draft(
                db,
                family_id=ids["family_id"],
                user_id=ids["user_id"],
                payload={
                    "date": "2026-12-02",
                    "mealType": "breakfast",
                    "foods": [
                        {
                            "foodId": food_mixed["id"],
                            "servings": 1,
                            "deductStock": True,
                            "stockQuantity": "2",
                            "stockUnit": "盒",
                        }
                    ],
                },
                phase="proposal",
            )
            assert draft["foods"][0]["stockCurrentQuantity"] == "2"
            assert draft["foods"][0]["stockAfterQuantity"] == "0"
            db.rollback()
