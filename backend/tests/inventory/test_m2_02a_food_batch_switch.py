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


def test_food_batch_rounding_clamp_and_exact_dispose_all(
    m2_02a_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    """Ensure conversion rounding never overflows remaining_quantity or leaves ghost dust on dispose(None)."""
    from app.services.food_inventory import build_food_consumption_plan
    from app.services.inventory_operations import dispose_food_inventory_quantity

    factory, client, ids = m2_02a_env
    with patch("app.api.foods.today_for_family", return_value=TODAY), patch(
        "app.services.food_inventory.today_for_family", return_value=TODAY
    ):
        # 1. Sub-unit conversion rounding clamp (ratio=0.167 -> 0.17 / 0.167 = 1.02 > 1.00 batch remaining)
        with factory() as db:
            food = Food(
                id="food-clamp-test",
                family_id=ids["family_id"],
                name="迷你饼干",
                type=FoodType.PACKAGED.value,
                category="零食",
                default_unit="袋",
                stock_unit="袋",
                default_storage="常温",
                storage_location="常温",
                unit_conversions=[{"unit": "盒", "ratio_to_default": 0.167}],
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
            batch = InventoryItem(
                id="inv-clamp-batch",
                family_id=ids["family_id"],
                target_type=InventoryTargetType.FOOD.value,
                ingredient_id=None,
                food_id=food.id,
                quantity=Decimal("1.00"),
                consumed_quantity=Decimal("0.00"),
                disposed_quantity=Decimal("0.00"),
                unit="盒",
                entered_quantity=Decimal("1.00"),
                entered_unit="盒",
                status=InventoryStatus.FRESH,
                purchase_date=TODAY,
                storage_location="常温",
                low_stock_threshold=Decimal("0"),
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
            db.add_all([food, batch])
            db.flush()

            _, _, deductions = build_food_consumption_plan(
                food=food,
                items=[batch],
                requested_quantity=Decimal("0.17"),
                unit="袋",
                today=TODAY,
            )
            assert len(deductions) == 1
            assert deductions[0].quantity == Decimal("1.00")
            batch.consumed_quantity += deductions[0].quantity
            db.flush()
            assert remaining_quantity(batch) == Decimal("0.00")
            db.rollback()

        # 2. dispose_food_inventory_quantity(quantity=None, unit='箱') on 5 盒 and 4 盒 (1 箱 = 12 盒)
        for qty_boxes in (Decimal("5"), Decimal("4")):
            milk = _create_packaged_milk(client, name=f"整箱清空{qty_boxes}")
            r = client.post(
                f"/api/foods/{milk['id']}/stock/restock",
                json={
                    "expected_row_version": milk["row_version"],
                    "quantity": float(qty_boxes),
                    "unit": "盒",
                    "storage_location": "冷藏",
                },
            )
            assert r.status_code == 200, r.text
            with factory() as db:
                food_obj = db.get(Food, milk["id"])
                assert food_obj is not None
                result = dispose_food_inventory_quantity(
                    db,
                    family_id=ids["family_id"],
                    user_id=ids["user_id"],
                    food=food_obj,
                    quantity=None,
                    unit="箱",
                    reason="全部过期",
                    today=TODAY,
                )
                db.commit()
                assert result["remaining_quantity"] == 0.0
                batches = list(
                    db.scalars(
                        select(InventoryItem).where(InventoryItem.food_id == food_obj.id)
                    )
                )
                assert len(batches) == 1
                assert remaining_quantity(batches[0]) == Decimal("0.00")
                assert food_obj.stock_quantity == Decimal("0.00")


def test_food_two_decimal_conversion_roundtrip_dust_and_shopping_remainder(
    m2_02a_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    """Verify 2-decimal converted stock round-trips cleanly across PATCH, reconcile, consume, and shopping intake."""
    from app.services.food_stock_quantity import format_food_stock_quantity

    factory, client, ids = m2_02a_env
    with patch("app.api.foods.today_for_family", return_value=TODAY), patch(
        "app.services.food_inventory.today_for_family", return_value=TODAY
    ), patch("app.api.inventory.today_for_family", return_value=TODAY):
        # 1. 0.5 箱 * 2.5 = 1.25 袋
        resp = client.post(
            "/api/foods",
            json={
                "name": "杂粮吐司",
                "type": "packaged",
                "category": "烘焙",
                "default_unit": "袋",
                "default_storage": "常温",
                "unit_conversions": [{"unit": "箱", "ratio_to_default": 2.5}],
            },
        )
        assert resp.status_code == 201, resp.text
        food = resp.json()

        restock = client.post(
            f"/api/foods/{food['id']}/stock/restock",
            json={
                "expected_row_version": food["row_version"],
                "quantity": 0.5,
                "unit": "箱",
                "storage_location": "常温",
            },
        )
        assert restock.status_code == 200, restock.text
        assert restock.json()["stock_quantity"] == 1.25

        # Notes-only PATCH echoing unchanged 1.25 succeeds (while arbitrary new 2.25 still fails 400).
        patch_echo = client.patch(
            f"/api/foods/{food['id']}",
            json={
                "name": "杂粮吐司",
                "type": "packaged",
                "category": "烘焙",
                "stock_quantity": 1.25,
                "stock_unit": "袋",
                "storage_location": "常温",
                "notes": "换算后两位小数原样回传",
                "expected_row_version": restock.json()["row_version"],
            },
        )
        assert patch_echo.status_code == 200, patch_echo.text
        assert patch_echo.json()["stock_quantity"] == 1.25

        patch_new_two_dec = client.patch(
            f"/api/foods/{food['id']}",
            json={
                "name": "杂粮吐司",
                "type": "packaged",
                "category": "烘焙",
                "stock_quantity": 2.25,
                "stock_unit": "袋",
                "storage_location": "常温",
                "expected_row_version": patch_echo.json()["row_version"],
            },
        )
        assert patch_new_two_dec.status_code == 400

        # Batch-native adjust_batches accepts 2-decimal 1.25 cleanly.
        with factory() as db:
            batch = db.scalar(select(InventoryItem).where(InventoryItem.food_id == food["id"]))
            assert batch is not None
            batch_id = batch.id
            batch_ver = int(batch.row_version)
        rec = client.post(
            "/api/inventory/reconciliations",
            json={
                "client_request_id": "rec-two-dec-echo",
                "scope": "all",
                "groups": [
                    {
                        "kind": "food",
                        "food_id": food["id"],
                        "expected_row_version": patch_echo.json()["row_version"],
                        "action": "adjust_batches",
                        "observed_batches": [
                            {"inventory_item_id": batch_id, "expected_row_version": batch_ver}
                        ],
                        "updates": [
                            {
                                "inventory_item_id": batch_id,
                                "expected_row_version": batch_ver,
                                "actual_remaining_quantity": "1.25",
                                "inventory_status": "fresh",
                                "purchase_date": TODAY.isoformat(),
                                "storage_location": "常温",
                                "notes": "实盘一致",
                            }
                        ],
                        "creates": [],
                    }
                ],
            },
        )
        assert rec.status_code == 200, rec.text

        # Arbitrary 2-decimal consume (0.05 out of 1.25) is rejected; exact full clear (1.25) succeeds!
        food_after_rec = client.get("/api/foods").json()
        cur = next(item for item in food_after_rec if item["id"] == food["id"])
        bad_partial = client.post(
            f"/api/foods/{food['id']}/stock/consume",
            json={
                "expected_row_version": cur["row_version"],
                "quantity": 0.05,
                "unit": "袋",
            },
        )
        assert bad_partial.status_code == 400
        assert "1 位小数" in bad_partial.json()["detail"]

        full_clear = client.post(
            f"/api/foods/{food['id']}/stock/consume",
            json={
                "expected_row_version": cur["row_version"],
                "quantity": 1.25,
                "unit": "袋",
            },
        )
        assert full_clear.status_code == 200, full_clear.text
        assert full_clear.json()["stock_quantity"] == 0

        # Sub-0.1 dust (0.05 袋) formats as "0.05袋" (not "0袋") and exact full clear clears it.
        assert format_food_stock_quantity(Decimal("0.05"), "袋") == "0.05袋"
        assert format_food_stock_quantity(Decimal("13.991"), "盒") == "13.9盒"
        with factory() as db:
            food_obj = db.get(Food, food["id"])
            assert food_obj is not None
            db.add(
                InventoryItem(
                    id="inv-dust-batch",
                    family_id=ids["family_id"],
                    target_type=InventoryTargetType.FOOD.value,
                    ingredient_id=None,
                    food_id=food_obj.id,
                    quantity=Decimal("0.05"),
                    consumed_quantity=Decimal("0.00"),
                    disposed_quantity=Decimal("0.00"),
                    unit="袋",
                    entered_quantity=Decimal("0.05"),
                    entered_unit="袋",
                    status=InventoryStatus.FRESH,
                    purchase_date=TODAY,
                    storage_location="常温",
                    created_by=ids["user_id"],
                    updated_by=ids["user_id"],
                )
            )
            db.commit()
            ver = int(food_obj.row_version)
        clear_dust = client.post(
            f"/api/foods/{food['id']}/stock/consume",
            json={"expected_row_version": ver, "quantity": 0.05, "unit": "袋"},
        )
        assert clear_dust.status_code == 200, clear_dust.text
        assert clear_dust.json()["stock_quantity"] == 0

        # 2. Partial food shopping intake quantizes remaining_planned_quantity to 1 decimal so merge works!
        milk = _create_packaged_milk(client, name="部分采购鲜奶")
        shop_resp = client.post(
            "/api/shopping-list",
            json={
                "title": "部分采购鲜奶",
                "food_id": milk["id"],
                "quantity": 1,
                "unit": "箱",
                "category": "乳制品",
            },
        )
        assert shop_resp.status_code == 201, shop_resp.text
        shop = shop_resp.json()

        with factory() as db:
            intake_res = apply_inventory_intake(
                db,
                family_id=ids["family_id"],
                user_id=ids["user_id"],
                business_date=TODAY,
                request=InventoryIntakeRequest.model_validate(
                    {
                        "client_request_id": "intake-partial-1dec",
                        "intake_date": TODAY.isoformat(),
                        "items": [
                            {
                                "line_id": "l1",
                                "source_kind": "shopping_item",
                                "shopping_item_id": shop["id"],
                                "expected_shopping_item_row_version": shop["row_version"],
                                "action": "stock_and_fulfill",
                                "target_kind": "food",
                                "target_id": milk["id"],
                                "expected_food_row_version": milk["row_version"],
                                "actual_quantity": "5",
                                "unit": "盒",
                                "storage_location": "冷藏",
                            }
                        ],
                    }
                ),
            )
            db.commit()
        item_res = intake_res.items[0]
        assert item_res.result == "partial"
        # 1 箱 (12 盒) - 5 盒 = 7 盒: switches shopping remainder to exact canonical unit '盒' (1-decimal)
        assert Decimal(str(item_res.remaining_planned_quantity)) == Decimal("7.0")
        with factory() as db:
            shop_row = db.get(ShoppingListItem, shop["id"])
            assert shop_row is not None
            assert shop_row.unit == "盒"
            assert Decimal(str(shop_row.quantity)) == Decimal("7.0")

        # Merging another 1 盒 onto the remaining 7.0 盒 shopping item succeeds cleanly!
        merge_resp = client.post(
            "/api/shopping-list",
            json={
                "title": "部分采购鲜奶",
                "food_id": milk["id"],
                "quantity": 1,
                "unit": "盒",
                "category": "乳制品",
            },
        )
        assert merge_resp.status_code == 201, merge_resp.text
        assert Decimal(str(merge_resp.json()["quantity"])) == Decimal("8.0")

        # 3. 1 组 = 3 盒: planned 1 组 fulfilled by 1 盒 × 3 finishes with done=True (zero rounding drift!)
        pack_food_resp = client.post(
            "/api/foods",
            json={
                "name": "三连杯酸奶",
                "type": "packaged",
                "category": "乳制品",
                "default_unit": "盒",
                "default_storage": "冷藏",
                "unit_conversions": [{"unit": "组", "ratio_to_default": 3}],
            },
        )
        assert pack_food_resp.status_code == 201, pack_food_resp.text
        pack_food = pack_food_resp.json()
        pack_shop = client.post(
            "/api/shopping-list",
            json={
                "title": "三连杯酸奶",
                "food_id": pack_food["id"],
                "quantity": 1,
                "unit": "组",
                "category": "乳制品",
            },
        ).json()
        for step_idx in range(1, 4):
            with factory() as db:
                f_cur = db.get(Food, pack_food["id"])
                s_cur = db.get(ShoppingListItem, pack_shop["id"])
                assert f_cur is not None and s_cur is not None
                step_res = apply_inventory_intake(
                    db,
                    family_id=ids["family_id"],
                    user_id=ids["user_id"],
                    business_date=TODAY,
                    request=InventoryIntakeRequest.model_validate(
                        {
                            "client_request_id": f"pack-third-step-{step_idx}",
                            "intake_date": TODAY.isoformat(),
                            "items": [
                                {
                                    "line_id": f"l-{step_idx}",
                                    "source_kind": "shopping_item",
                                    "shopping_item_id": s_cur.id,
                                    "expected_shopping_item_row_version": int(s_cur.row_version),
                                    "action": "stock_and_fulfill",
                                    "target_kind": "food",
                                    "target_id": f_cur.id,
                                    "expected_food_row_version": int(f_cur.row_version),
                                    "actual_quantity": "1",
                                    "unit": "盒",
                                    "storage_location": "冷藏",
                                }
                            ],
                        }
                    ),
                )
                db.commit()
                if step_idx < 3:
                    assert step_res.items[0].result == "partial"
                    assert step_res.items[0].remaining_planned_quantity == Decimal(str(3 - step_idx))
                else:
                    assert step_res.items[0].result == "stocked"
                    assert step_res.items[0].remaining_planned_quantity is None
        with factory() as db:
            final_shop = db.get(ShoppingListItem, pack_shop["id"])
            assert final_shop is not None and final_shop.done is True


def test_food_patch_unit_conversion_reaggregation_and_open_shopping_guard(
    m2_02a_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    """Verify full-form PATCH conversion, incompatible unit rejection, default_unit switch, and shopping guard."""
    factory, client, _ = m2_02a_env
    with patch("app.api.foods.today_for_family", return_value=TODAY), patch(
        "app.services.food_inventory.today_for_family", return_value=TODAY
    ):
        milk = _create_packaged_milk(client, name="换算测试奶")

        # 1. Full-form PATCH with explicit default_unit='盒', stock_unit='箱', stock_quantity=0.5 -> 6 盒
        full_form = client.patch(
            f"/api/foods/{milk['id']}",
            json={
                "name": "换算测试奶",
                "type": "packaged",
                "category": "乳制品",
                "default_unit": "盒",
                "stock_unit": "箱",
                "stock_quantity": 0.5,
                "storage_location": "冷藏",
                "expected_row_version": milk["row_version"],
            },
        )
        assert full_form.status_code == 200, full_form.text
        assert full_form.json()["stock_quantity"] == 6
        assert full_form.json()["stock_unit"] == "盒"

        # 2. Incompatible stock_unit='瓶' rejected with 400 (never silently swallowed)
        bad_unit = client.patch(
            f"/api/foods/{milk['id']}",
            json={
                "name": "换算测试奶",
                "type": "packaged",
                "category": "乳制品",
                "default_unit": "盒",
                "stock_unit": "瓶",
                "stock_quantity": 2,
                "storage_location": "冷藏",
                "expected_row_version": full_form.json()["row_version"],
            },
        )
        assert bad_unit.status_code == 400

        # 3. Single-batch default_unit change (6 盒 -> default_unit='包', 1 盒 = 2 包) echoing 6 盒 stays 12 包 (no shrinkage!)
        single_switch = client.patch(
            f"/api/foods/{milk['id']}",
            json={
                "name": "换算测试奶",
                "type": "packaged",
                "category": "乳制品",
                "default_unit": "包",
                "unit_conversions": [{"unit": "盒", "ratio_to_default": 2}],
                "stock_unit": "盒",
                "stock_quantity": 6,
                "storage_location": "冷藏",
                "expected_row_version": full_form.json()["row_version"],
            },
        )
        assert single_switch.status_code == 200, single_switch.text
        assert single_switch.json()["default_unit"] == "包"
        assert single_switch.json()["stock_quantity"] == 12

        # 4. Multi-batch default_unit change re-aggregates in new unit before diffing (2+3=5 盒 = 10 包 -> target 8 包 = 4 盒)
        multi = _create_packaged_milk(client, name="多批换主单位")
        r1 = client.post(
            f"/api/foods/{multi['id']}/stock/restock",
            json={"expected_row_version": multi["row_version"], "quantity": 2, "unit": "盒", "storage_location": "冷藏"},
        )
        r2 = client.post(
            f"/api/foods/{multi['id']}/stock/restock",
            json={"expected_row_version": r1.json()["row_version"], "quantity": 3, "unit": "盒", "storage_location": "冷藏"},
        )
        assert r1.status_code == 200 and r2.status_code == 200
        multi_switch = client.patch(
            f"/api/foods/{multi['id']}",
            json={
                "name": "多批换主单位",
                "type": "packaged",
                "category": "乳制品",
                "default_unit": "包",
                "unit_conversions": [{"unit": "盒", "ratio_to_default": 2}],
                "stock_unit": "包",
                "stock_quantity": 8,
                "storage_location": "冷藏",
                "expected_row_version": r2.json()["row_version"],
            },
        )
        assert multi_switch.status_code == 200, multi_switch.text
        assert multi_switch.json()["stock_quantity"] == 8
        assert multi_switch.json()["stock_unit"] == "包"
        with factory() as db:
            batches = list(db.scalars(select(InventoryItem).where(InventoryItem.food_id == multi["id"])))
            assert len(batches) == 2  # Consumed 1 盒 (2 包), did NOT add 3 包!
            assert sum((remaining_quantity(b) for b in batches), Decimal("0")) == Decimal("4.00")

        # 5. Open ShoppingListItem blocks removing its unit from Food profile
        shop_resp = client.post(
            "/api/shopping-list",
            json={"title": "多批换主单位", "food_id": multi["id"], "quantity": 2, "unit": "盒", "category": "乳制品"},
        )
        assert shop_resp.status_code == 201, shop_resp.text
        blocked = client.patch(
            f"/api/foods/{multi['id']}",
            json={
                "name": "多批换主单位",
                "type": "packaged",
                "category": "乳制品",
                "default_unit": "包",
                "unit_conversions": [],
                "stock_unit": "包",
                "stock_quantity": 8,
                "storage_location": "冷藏",
                "expected_row_version": multi_switch.json()["row_version"],
            },
        )
        assert blocked.status_code == 400
        assert "待买清单" in blocked.json()["detail"]


def test_free_text_shopping_intake_for_food_with_canonical_fen_unit(
    m2_02a_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    """Free-text shopping '2 份' for a Food whose canonical default_unit IS '份' (1 袋 = 2 份) fulfills completely on 1 袋."""
    factory, client, ids = m2_02a_env
    with patch("app.api.foods.today_for_family", return_value=TODAY), patch(
        "app.services.food_inventory.today_for_family", return_value=TODAY
    ):
        food_resp = client.post(
            "/api/foods",
            json={
                "name": "即食鸡胸肉",
                "type": "readyMade",
                "category": "肉蛋",
                "default_unit": "份",
                "default_storage": "冷藏",
                "unit_conversions": [{"unit": "袋", "ratio_to_default": 2}],
            },
        )
        assert food_resp.status_code == 201, food_resp.text
        food = food_resp.json()

        shop_resp = client.post(
            "/api/shopping-list",
            json={"title": "即食鸡胸肉", "quantity": 2, "unit": "份", "category": "肉蛋"},
        )
        assert shop_resp.status_code == 201, shop_resp.text
        shop = shop_resp.json()

        with factory() as db:
            intake = apply_inventory_intake(
                db,
                family_id=ids["family_id"],
                user_id=ids["user_id"],
                business_date=TODAY,
                request=InventoryIntakeRequest.model_validate(
                    {
                        "client_request_id": "intake-fen-canonical",
                        "intake_date": TODAY.isoformat(),
                        "items": [
                            {
                                "line_id": "l1",
                                "source_kind": "shopping_item",
                                "shopping_item_id": shop["id"],
                                "expected_shopping_item_row_version": shop["row_version"],
                                "action": "stock_and_fulfill",
                                "target_kind": "food",
                                "target_id": food["id"],
                                "expected_food_row_version": food["row_version"],
                                "actual_quantity": "1",
                                "unit": "袋",
                                "storage_location": "冷藏",
                            }
                        ],
                    }
                ),
            )
            db.commit()
            assert intake.items[0].result == "stocked"
            shop_row = db.get(ShoppingListItem, shop["id"])
            assert shop_row is not None and shop_row.done is True


def test_apply_inventory_quantity_operations_single_food_version_bump_and_actor(
    m2_02a_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    """Two consume ops on the same food in one batch advance food.row_version by EXACTLY 1 and set updated_by."""
    factory, client, ids = m2_02a_env
    with patch("app.api.foods.today_for_family", return_value=TODAY), patch(
        "app.services.food_inventory.today_for_family", return_value=TODAY
    ):
        milk = _create_packaged_milk(client, name="双操作同食物")
        r1 = client.post(
            f"/api/foods/{milk['id']}/stock/restock",
            json={"expected_row_version": milk["row_version"], "quantity": 3, "unit": "盒", "expiry_date": "2026-12-05", "storage_location": "冷藏"},
        )
        r2 = client.post(
            f"/api/foods/{milk['id']}/stock/restock",
            json={"expected_row_version": r1.json()["row_version"], "quantity": 4, "unit": "盒", "expiry_date": "2026-12-10", "storage_location": "冷藏"},
        )
        assert r1.status_code == 200 and r2.status_code == 200
        before_version = r2.json()["row_version"]

        with factory() as db:
            actor2 = User(id="user-m2-02a-member2", username="m2-member2", display_name="二厨", is_active=True)
            db.add(actor2)
            db.add(
                Membership(
                    id="mem-m2-02a-2",
                    family_id=ids["family_id"],
                    user_id=actor2.id,
                    role=UserRole.MEMBER,
                    status=MembershipStatus.ACTIVE,
                )
            )
            batches = list(
                db.scalars(
                    select(InventoryItem)
                    .where(InventoryItem.food_id == milk["id"])
                    .order_by(InventoryItem.expiry_date.asc())
                )
            )
            assert len(batches) == 2
            ledger = apply_inventory_quantity_operations(
                db,
                family_id=ids["family_id"],
                actor_user_id=actor2.id,
                operations=[
                    {
                        "operation_type": "consume",
                        "target_type": "food",
                        "food_id": milk["id"],
                        "inventory_item_id": batches[0].id,
                        "quantity": Decimal("1"),
                        "unit": "盒",
                        "today": TODAY,
                    },
                    {
                        "operation_type": "consume",
                        "target_type": "food",
                        "food_id": milk["id"],
                        "inventory_item_id": batches[1].id,
                        "quantity": Decimal("2"),
                        "unit": "盒",
                        "today": TODAY,
                    },
                ],
                client_request_id="qty-two-ops-same-food",
                now=datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc),
            )
            db.commit()

            food_after = db.get(Food, milk["id"])
            assert food_after is not None
            assert int(food_after.row_version) == before_version + 1
            assert food_after.updated_by == actor2.id
            assert food_after.stock_quantity == Decimal("4.00")

            guard = db.scalar(
                select(InventoryOperationLine).where(
                    InventoryOperationLine.operation_id == ledger.id,
                    InventoryOperationLine.entity_type == InventoryOperationEntityType.FOOD,
                )
            )
            assert guard is not None
            assert (guard.change_metadata or {}).get("role") == "collection_version_guard"
            assert guard.before_row_version == before_version
            assert guard.after_row_version == before_version + 1


def test_reconciliation_guards_legacy_hash_and_food_create_revert(
    m2_02a_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    """Verify legacy request hash parity, legacy un-batched guard, cross-scope conflict, and FOOD(CREATE) revert."""
    from app.core.enums import InventoryOperationChangeType, InventoryOperationType
    from app.schemas.inventory_operations import InventoryOperationDisplaySummary, InventoryReconciliationRequest
    from app.services.inventory_operation_history import (
        canonical_request_hash,
        record_operation_line,
        snapshot_food_inventory,
        snapshot_inventory_item,
        start_operation,
    )
    from app.services.inventory_reconciliation import _reconciliation_request_hash

    factory, client, ids = m2_02a_env
    with patch("app.api.foods.today_for_family", return_value=TODAY), patch(
        "app.services.food_inventory.today_for_family", return_value=TODAY
    ):
        # 1. Legacy confirm/set_stock request hash matches pre-M2-02A payload (without observed_batches/updates/creates)
        legacy_raw = {
            "client_request_id": "legacy-hash-check",
            "scope": "all",
            "storage_location": None,
            "groups": [
                {
                    "kind": "food",
                    "food_id": "food-legacy-hash",
                    "expected_row_version": 2,
                    "action": "set_stock",
                    "stock_quantity": Decimal("3"),
                    "stock_unit": "盒",
                    "expiry_date": None,
                    "storage_location": "冷藏",
                }
            ],
        }
        req_model = InventoryReconciliationRequest.model_validate(legacy_raw)
        assert _reconciliation_request_hash(req_model) == canonical_request_hash(legacy_raw)

        # 2. Legacy un-batched food (0 inventory_items, stock_quantity=3 in 冷冻)
        with factory() as db:
            legacy_food = Food(
                id="food-legacy-unbatched",
                family_id=ids["family_id"],
                name="旧版冷冻水饺",
                type=FoodType.READY_MADE.value,
                category="速冻",
                stock_quantity=Decimal("3.0"),
                stock_unit="袋",
                default_unit="袋",
                storage_location="冷冻",
                default_storage="冷冻",
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
            db.add(legacy_food)
            db.commit()

        # Batch-native confirm_all with observed_batches=[] MUST reject 409 scope_changed (never wipe legacy stock!)
        wipe_attempt = client.post(
            "/api/inventory/reconciliations",
            json={
                "client_request_id": "rec-legacy-confirm-all-block",
                "scope": "all",
                "groups": [
                    {
                        "kind": "food",
                        "food_id": "food-legacy-unbatched",
                        "expected_row_version": 1,
                        "action": "confirm_all",
                        "observed_batches": [],
                    }
                ],
            },
        )
        assert wipe_attempt.status_code == 409, wipe_attempt.text

        # Cross-location set_stock(0) in scope='refrigerated' on 冷冻-only legacy food MUST reject 409 (never wipe 冷冻!)
        cross_loc_legacy = client.post(
            "/api/inventory/reconciliations",
            json={
                "client_request_id": "rec-cross-loc-legacy",
                "scope": "refrigerated",
                "groups": [
                    {
                        "kind": "food",
                        "food_id": "food-legacy-unbatched",
                        "expected_row_version": 1,
                        "action": "set_stock",
                        "stock_quantity": 0,
                        "storage_location": "冷藏",
                    }
                ],
            },
        )
        assert cross_loc_legacy.status_code == 409, cross_loc_legacy.text
        with factory() as db:
            still_intact = db.get(Food, "food-legacy-unbatched")
            assert still_intact is not None and still_intact.stock_quantity == Decimal("3.00")

        # Cross-location set_stock(0) in scope='refrigerated' on batched 冷冻-only food MUST reject 409!
        frozen_food = _create_packaged_milk(client, name="冷冻批次元宵")
        r_f = client.post(
            f"/api/foods/{frozen_food['id']}/stock/restock",
            json={"expected_row_version": 1, "quantity": 2, "unit": "盒", "storage_location": "冷冻"},
        )
        assert r_f.status_code == 200
        cross_loc_batched = client.post(
            "/api/inventory/reconciliations",
            json={
                "client_request_id": "rec-cross-loc-batched",
                "scope": "refrigerated",
                "groups": [
                    {
                        "kind": "food",
                        "food_id": frozen_food["id"],
                        "expected_row_version": r_f.json()["row_version"],
                        "action": "set_stock",
                        "stock_quantity": 0,
                        "storage_location": "冷藏",
                    }
                ],
            },
        )
        assert cross_loc_batched.status_code == 409, cross_loc_batched.text

        # Empty-observed confirm_all on 0-batch empty food rejects 422 invalid_target
        empty_food = _create_packaged_milk(client, name="空库存食品")
        empty_confirm = client.post(
            "/api/inventory/reconciliations",
            json={
                "client_request_id": "rec-empty-confirm-all",
                "scope": "all",
                "groups": [
                    {
                        "kind": "food",
                        "food_id": empty_food["id"],
                        "expected_row_version": 1,
                        "action": "confirm_all",
                        "observed_batches": [],
                    }
                ],
            },
        )
        assert empty_confirm.status_code == 422, empty_confirm.text

        # 3. revert_inventory_operation on FOOD(CREATE) + INVENTORY_ITEM(CREATE) succeeds under autoflush=False
        with factory() as db:
            created_food = Food(
                id="food-revert-create",
                family_id=ids["family_id"],
                name="撤销新建食物",
                type=FoodType.PACKAGED.value,
                category="零食",
                default_unit="盒",
                stock_unit="盒",
                stock_quantity=Decimal("2.00"),
                default_storage="常温",
                storage_location="常温",
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
            created_batch = InventoryItem(
                id="inv-revert-create",
                family_id=ids["family_id"],
                target_type=InventoryTargetType.FOOD.value,
                ingredient_id=None,
                food_id=created_food.id,
                quantity=Decimal("2.00"),
                consumed_quantity=Decimal("0.00"),
                disposed_quantity=Decimal("0.00"),
                unit="盒",
                entered_quantity=Decimal("2.00"),
                entered_unit="盒",
                status=InventoryStatus.FRESH,
                purchase_date=TODAY,
                storage_location="常温",
                low_stock_threshold=Decimal("0"),
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
            db.add_all([created_food, created_batch])
            db.flush()
            op = start_operation(
                db,
                family_id=ids["family_id"],
                actor_id=ids["user_id"],
                operation_type=InventoryOperationType.SHOPPING_INTAKE,
                client_request_id="op-food-and-batch-create",
                request_hash="hash-food-batch-create",
                summary=InventoryOperationDisplaySummary(title="新建食物并入库", description="2 盒"),
            )
            record_operation_line(
                db,
                operation=op,
                sequence=1,
                entity_type=InventoryOperationEntityType.FOOD,
                entity_id=created_food.id,
                change_type=InventoryOperationChangeType.CREATE,
                before_snapshot=None,
                after_snapshot=snapshot_food_inventory(created_food),
                before_row_version=None,
                after_row_version=int(created_food.row_version),
            )
            record_operation_line(
                db,
                operation=op,
                sequence=2,
                entity_type=InventoryOperationEntityType.INVENTORY_ITEM,
                entity_id=created_batch.id,
                change_type=InventoryOperationChangeType.CREATE,
                before_snapshot=None,
                after_snapshot=snapshot_inventory_item(created_batch),
                before_row_version=None,
                after_row_version=int(created_batch.row_version),
            )
            db.commit()

            reverted = revert_inventory_operation(
                db,
                family_id=ids["family_id"],
                operation_id=op.id,
                user_id=ids["user_id"],
                user_role=UserRole.OWNER,
                now=utcnow(),
            )
            db.commit()
            assert reverted.status == InventoryOperationStatus.REVERTED
            assert db.get(InventoryItem, created_batch.id) is None
            assert db.get(Food, created_food.id) is None


def test_ai_food_low_stock_aggregation_and_meal_log_inventory_cache_scope(
    m2_02a_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    """Verify AI food low-stock aggregates usable stock in canonical unit and meal_log deductStock invalidates inventory."""
    from app.services.ai_operations.meal_logs import execute_meal_log_draft_receipt
    from app.services.ai_operations.registry_types import DraftExecuteContext

    factory, client, ids = m2_02a_env
    with patch("app.api.foods.today_for_family", return_value=TODAY), patch(
        "app.services.food_inventory.today_for_family", return_value=TODAY
    ), patch("app.ai.tools.catalog.inventory.today_for_family", return_value=TODAY):
        # 1. Multi-batch plenty (2 盒 + 6 盒 = 8 盒 > threshold 2) -> NOT low stock
        plenty = _create_packaged_milk(client, name="充足多批鲜奶")
        r1 = client.post(
            f"/api/foods/{plenty['id']}/stock/restock",
            json={"expected_row_version": 1, "quantity": 2, "unit": "盒", "expiry_date": "2026-12-10", "storage_location": "冷藏"},
        )
        r2 = client.post(
            f"/api/foods/{plenty['id']}/stock/restock",
            json={"expected_row_version": r1.json()["row_version"], "quantity": 6, "unit": "盒", "expiry_date": "2026-12-20", "storage_location": "冷藏"},
        )
        assert r1.status_code == 200 and r2.status_code == 200

        # 2. All-expired batch (5 盒 expired, threshold 2) -> usable=0 -> FLAGGED as low stock
        expired_only = _create_packaged_milk(client, name="全部过期低库奶")
        r_exp = client.post(
            f"/api/foods/{expired_only['id']}/stock/restock",
            json={"expected_row_version": 1, "quantity": 5, "unit": "盒", "expiry_date": "2026-11-20", "storage_location": "冷藏"},
        )
        assert r_exp.status_code == 200

        with factory() as db:
            # 3. Cross-unit batch (1 箱 = 12 盒 > threshold 2) -> NOT low stock
            box_food = Food(
                id="food-box-plenty",
                family_id=ids["family_id"],
                name="整箱存货奶",
                type=FoodType.PACKAGED.value,
                category="乳制品",
                default_unit="盒",
                stock_unit="盒",
                default_storage="常温",
                storage_location="常温",
                default_low_stock_threshold=Decimal("2.00"),
                unit_conversions=[{"unit": "箱", "ratio_to_default": 12}],
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
            box_batch = InventoryItem(
                id="inv-box-plenty",
                family_id=ids["family_id"],
                target_type=InventoryTargetType.FOOD.value,
                ingredient_id=None,
                food_id=box_food.id,
                quantity=Decimal("1.00"),
                consumed_quantity=Decimal("0.00"),
                disposed_quantity=Decimal("0.00"),
                unit="箱",
                entered_quantity=Decimal("1.00"),
                entered_unit="箱",
                status=InventoryStatus.FRESH,
                purchase_date=TODAY,
                expiry_date=date(2026, 12, 25),
                storage_location="常温",
                low_stock_threshold=Decimal("2.00"),
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
            # 4. Legacy un-batched low stock (stock_quantity=1 <= threshold 2) -> FLAGGED as low stock
            legacy_low = Food(
                id="food-legacy-low",
                family_id=ids["family_id"],
                name="旧版低库存酸奶",
                type=FoodType.PACKAGED.value,
                category="乳制品",
                default_unit="盒",
                stock_unit="盒",
                stock_quantity=Decimal("1.0"),
                default_storage="冷藏",
                storage_location="冷藏",
                default_low_stock_threshold=Decimal("2.00"),
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
            db.add_all([box_food, box_batch, legacy_low])
            db.commit()

            tool_ctx = ToolContext(
                db=db,
                family_id=ids["family_id"],
                user_id=ids["user_id"],
                conversation_id="conv-low-stock",
                run_id="run-low-stock",
            )
            low_stock = inventory_read_low_stock_items(tool_ctx, {"limit": 50})
            validate_json_value(low_stock, inventory_items_output_schema("low_stock"), location="low_stock")
            low_by_food = {item["foodId"]: item for item in low_stock["items"] if item["sourceType"] == "food"}

            assert plenty["id"] not in low_by_food
            assert box_food.id not in low_by_food
            assert expired_only["id"] in low_by_food
            assert low_by_food[expired_only["id"]]["quantity"] == "0"
            assert legacy_low.id in low_by_food
            assert low_by_food[legacy_low.id]["quantity"] == "1"

            # Available batches of plenty food must NOT be marked displayStatus="low_stock"
            avail = inventory_read_available_items(tool_ctx, {"limit": 50})
            plenty_avail = [item for item in avail["items"] if item["foodId"] == plenty["id"]]
            assert len(plenty_avail) == 2
            assert all(item["displayStatus"] != "low_stock" for item in plenty_avail)

            # 5. execute_meal_log_draft_receipt with deductStock=True includes both 'food' and 'inventory' scopes
            receipt = execute_meal_log_draft_receipt(
                DraftExecuteContext(
                    db=db,
                    draft_type="meal_log",
                    family_id=ids["family_id"],
                    user_id=ids["user_id"],
                    payload={
                        "date": TODAY.isoformat(),
                        "mealType": "breakfast",
                        "foods": [
                            {
                                "foodId": plenty["id"],
                                "servings": 1,
                                "deductStock": True,
                                "stockQuantity": "1",
                                "stockUnit": "盒",
                            }
                        ],
                    },
                    operation_idempotency_key="draft-meal-deduct",
                    conversation_id="conv-meal-deduct",
                    concurrency_strategy="lock_on_execute",
                )
            )
            assert "food" in receipt.cache_scopes
            assert "inventory" in receipt.cache_scopes
            db.rollback()


def test_stale_m2_01_backfill_row_reconciled_across_reads_and_writes(
    m2_02a_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    """Post-M2-01 legacy stock writes before PR-M2-02A deploy must NEVER resurrect stale M2-01 backfill quantities."""
    from app.services.food_inventory import deterministic_m2_food_batch_id

    factory, client, ids = m2_02a_env
    with patch("app.api.foods.today_for_family", return_value=TODAY), patch(
        "app.services.food_inventory.today_for_family", return_value=TODAY
    ), patch("app.api.inventory.today_for_family", return_value=TODAY), patch(
        "app.ai.tools.catalog.inventory.today_for_family", return_value=TODAY
    ):
        with factory() as db:
            # Food 1: M2-01 backfilled 5 盒 (inv-food-<id>, row_version=1), then legacy M2-01 consumed 3 盒 -> 2 盒.
            food_partial = Food(
                id="food-m2-upgrade-partial",
                family_id=ids["family_id"],
                name="升级窗口鲜奶",
                type=FoodType.PACKAGED.value,
                category="乳制品",
                stock_quantity=Decimal("2.0"),
                stock_unit="盒",
                default_unit="盒",
                storage_location="冷藏",
                default_storage="冷藏",
                expiry_date=date(2026, 12, 10),
                row_version=2,
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
            stale_batch_1 = InventoryItem(
                id=deterministic_m2_food_batch_id(food_partial.id),
                family_id=ids["family_id"],
                target_type=InventoryTargetType.FOOD.value,
                ingredient_id=None,
                food_id=food_partial.id,
                quantity=Decimal("5.00"),
                consumed_quantity=Decimal("0.00"),
                disposed_quantity=Decimal("0.00"),
                unit="盒",
                entered_quantity=Decimal("5.00"),
                entered_unit="盒",
                status=InventoryStatus.FRESH,
                purchase_date=TODAY,
                expiry_date=date(2026, 12, 10),
                storage_location="冷藏",
                low_stock_threshold=Decimal("0"),
                row_version=1,
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
            # Food 2: M2-01 backfilled 5 盒, then legacy M2-01 consumed ALL 5 盒 -> 0 盒.
            food_zeroed = Food(
                id="food-m2-upgrade-zeroed",
                family_id=ids["family_id"],
                name="升级窗口喝完酸奶",
                type=FoodType.PACKAGED.value,
                category="乳制品",
                stock_quantity=Decimal("0.0"),
                stock_unit="盒",
                default_unit="盒",
                storage_location="冷藏",
                default_storage="冷藏",
                expiry_date=None,
                row_version=2,
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
            stale_batch_2 = InventoryItem(
                id=deterministic_m2_food_batch_id(food_zeroed.id),
                family_id=ids["family_id"],
                target_type=InventoryTargetType.FOOD.value,
                ingredient_id=None,
                food_id=food_zeroed.id,
                quantity=Decimal("5.00"),
                consumed_quantity=Decimal("0.00"),
                disposed_quantity=Decimal("0.00"),
                unit="盒",
                entered_quantity=Decimal("5.00"),
                entered_unit="盒",
                status=InventoryStatus.FRESH,
                purchase_date=TODAY,
                expiry_date=date(2026, 12, 10),
                storage_location="冷藏",
                low_stock_threshold=Decimal("0"),
                row_version=1,
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
            db.add_all([food_partial, stale_batch_1, food_zeroed, stale_batch_2])
            db.commit()

        # 1. All read surfaces show 2 盒 (not 5!) for food_partial, and 0 / empty (not 5!) for food_zeroed.
        foods_map = {item["id"]: item for item in client.get("/api/foods").json()}
        assert foods_map["food-m2-upgrade-partial"]["stock_quantity"] == 2
        assert foods_map["food-m2-upgrade-zeroed"]["stock_quantity"] == 0

        overview_items = {item["source_id"]: item for item in client.get("/api/inventory/overview").json()["items"]}
        assert overview_items["food-m2-upgrade-partial"]["quantity"] == 2
        assert overview_items["food-m2-upgrade-zeroed"]["tone"] == "empty"

        rec_groups = {
            g["food_id"]: g
            for g in client.get("/api/inventory/reconciliation?scope=all").json()["groups"]
            if g["kind"] == "food"
        }
        assert Decimal(str(rec_groups["food-m2-upgrade-partial"]["stock_quantity"])) == Decimal("2")
        assert rec_groups["food-m2-upgrade-partial"]["batches"] == []
        assert "food-m2-upgrade-zeroed" not in rec_groups

        with factory() as db:
            tool_ctx = ToolContext(
                db=db,
                family_id=ids["family_id"],
                user_id=ids["user_id"],
                conversation_id="conv-upgrade",
                run_id="run-upgrade",
            )
            avail = inventory_read_available_items(tool_ctx, {"limit": 50})
            avail_by_food = {item["foodId"]: item for item in avail["items"] if item["sourceType"] == "food"}
            assert "food-m2-upgrade-partial" in avail_by_food
            assert avail_by_food["food-m2-upgrade-partial"]["quantity"] == "2盒"
            assert "food-m2-upgrade-zeroed" not in avail_by_food
            # Zeroed food must not be blocked from deletion by stale backfill row.
            assert_food_deletable(db, food_id="food-m2-upgrade-zeroed", family_id=ids["family_id"])

        # 2. Restocking +1 盒 reconciles stale backfill row in-place -> 2 + 1 = 3 盒 (NOT 6 盒!).
        restock_partial = client.post(
            "/api/foods/food-m2-upgrade-partial/stock/restock",
            json={
                "expected_row_version": foods_map["food-m2-upgrade-partial"]["row_version"],
                "quantity": 1,
                "unit": "盒",
                "expiry_date": "2026-12-20",
                "storage_location": "冷藏",
            },
        )
        assert restock_partial.status_code == 200, restock_partial.text
        assert restock_partial.json()["stock_quantity"] == 3

        # 3. Restocking +1 盒 on zeroed food -> 0 + 1 = 1 盒 (NOT 6 盒!).
        restock_zeroed = client.post(
            "/api/foods/food-m2-upgrade-zeroed/stock/restock",
            json={
                "expected_row_version": foods_map["food-m2-upgrade-zeroed"]["row_version"],
                "quantity": 1,
                "unit": "盒",
                "expiry_date": "2026-12-20",
                "storage_location": "冷藏",
            },
        )
        assert restock_zeroed.status_code == 200, restock_zeroed.text
        assert restock_zeroed.json()["stock_quantity"] == 1

        with factory() as db:
            b1 = db.get(InventoryItem, deterministic_m2_food_batch_id("food-m2-upgrade-partial"))
            b2 = db.get(InventoryItem, deterministic_m2_food_batch_id("food-m2-upgrade-zeroed"))
            assert b1 is not None and b1.quantity == Decimal("2.00") and int(b1.row_version) == 2
            assert b2 is not None and remaining_quantity(b2) == Decimal("0.00") and int(b2.row_version) == 2


def test_round2_regressions_filtered_m2_backfill_depleted_confirm_utc_date_and_unit_patch(
    m2_02a_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    """Cover Round 2 audit findings: filtered M2-01 multi-batch, depleted confirm, family today, omit-stock-unit PATCH, set_stock 2-dec echo."""
    from app.ai.tools.catalog.inventory import read_inventory
    from app.services.food_inventory import deterministic_m2_food_batch_id
    from app.services.food_stock import apply_food_inventory_confirm

    factory, client, ids = m2_02a_env
    with patch("app.api.foods.today_for_family", return_value=TODAY), patch(
        "app.services.food_inventory.today_for_family", return_value=TODAY
    ), patch("app.api.inventory.today_for_family", return_value=TODAY), patch(
        "app.ai.tools.catalog.inventory.today_for_family", return_value=TODAY
    ):
        # 1. PR-M2-01 migrated food (inv-food-<id>, row_version=1, 2 盒 expiring Dec 5 in 冷藏)
        #    gets a 2nd batch (4 盒 expiring Dec 25 in 冷冻).
        with factory() as db:
            migrated = Food(
                id="food-m2-multibatch",
                family_id=ids["family_id"],
                name="迁移多批鲜奶",
                type=FoodType.PACKAGED.value,
                category="乳制品",
                stock_quantity=Decimal("2.00"),
                stock_unit="盒",
                default_unit="盒",
                storage_location="冷藏",
                default_storage="冷藏",
                expiry_date=date(2026, 12, 5),
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
            migrated_batch = InventoryItem(
                id=deterministic_m2_food_batch_id(migrated.id),
                family_id=ids["family_id"],
                target_type=InventoryTargetType.FOOD.value,
                ingredient_id=None,
                food_id=migrated.id,
                quantity=Decimal("2.00"),
                consumed_quantity=Decimal("0.00"),
                disposed_quantity=Decimal("0.00"),
                unit="盒",
                entered_quantity=Decimal("2.00"),
                entered_unit="盒",
                status=InventoryStatus.FRESH,
                purchase_date=TODAY,
                expiry_date=date(2026, 12, 5),
                storage_location="冷藏",
                low_stock_threshold=Decimal("0"),
                row_version=1,
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
            db.add_all([migrated, migrated_batch])
            db.commit()

        r_second = client.post(
            "/api/foods/food-m2-multibatch/stock/restock",
            json={
                "expected_row_version": 1,
                "quantity": 4,
                "unit": "盒",
                "expiry_date": "2026-12-25",
                "storage_location": "冷冻",
            },
        )
        assert r_second.status_code == 200, r_second.text
        assert r_second.json()["stock_quantity"] == 6

        # Filtered AI tools MUST NOT drop valid inv-food-<id> batch!
        with factory() as db:
            tool_ctx = ToolContext(
                db=db,
                family_id=ids["family_id"],
                user_id=ids["user_id"],
                conversation_id="conv-r2",
                run_id="run-r2",
            )
            expiring = inventory_read_expiring_items(tool_ctx, {"days": 7, "limit": 20})
            assert [item["inventoryItemId"] for item in expiring["items"]] == [
                deterministic_m2_food_batch_id("food-m2-multibatch")
            ]
            summary = inventory_read_summary(tool_ctx, {"days": 7})
            assert any(
                item.get("inventoryItemId") == deterministic_m2_food_batch_id("food-m2-multibatch")
                for item in summary["items"]
            )
            limited = read_inventory(tool_ctx, limit=1)
            assert len(limited) == 1
            assert limited[0].id == deterministic_m2_food_batch_id("food-m2-multibatch")

        # Scoped reconciliation MUST aggregate ONLY scoped_batches (2 盒 in 冷藏, NOT 6 盒 in 冷冻)!
        rec_fridge = client.get("/api/inventory/reconciliation?scope=refrigerated").json()
        fridge_group = next(
            g for g in rec_fridge["groups"] if g["kind"] == "food" and g["food_id"] == "food-m2-multibatch"
        )
        assert Decimal(str(fridge_group["stock_quantity"])) == Decimal("2.00")
        assert fridge_group["storage_location"] == "冷藏"
        assert len(fridge_group["batches"]) == 1

        # 2. Depleted-batch confirm preserves Food.inventory_last_confirmed_at on summary reads.
        dep = _create_packaged_milk(client, name="耗尽再确认奶")
        r_d1 = client.post(
            f"/api/foods/{dep['id']}/stock/restock",
            json={"expected_row_version": 1, "quantity": 1, "unit": "盒", "storage_location": "冷藏"},
        )
        r_d2 = client.post(
            f"/api/foods/{dep['id']}/stock/consume",
            json={"expected_row_version": r_d1.json()["row_version"], "quantity": 1, "unit": "盒"},
        )
        assert r_d1.status_code == 200 and r_d2.status_code == 200
        with factory() as db:
            dep_food = db.get(Food, dep["id"])
            assert dep_food is not None
            apply_food_inventory_confirm(
                db,
                family_id=ids["family_id"],
                user_id=ids["user_id"],
                food=dep_food,
            )
            db.commit()
            dep_summary = load_food_stock_summary(db, family_id=ids["family_id"], food=dep_food, today=TODAY)
            assert dep_summary.last_confirmed_at is not None
            assert dep_summary.last_confirmed_by == ids["user_id"]

        # 3. apply_inventory_quantity_operations uses operation/family today (NOT UTC now.date()) for expiry cache sync!
        tz_food = _create_packaged_milk(client, name="跨零点过期奶")
        rt1 = client.post(
            f"/api/foods/{tz_food['id']}/stock/restock",
            json={"expected_row_version": 1, "quantity": 2, "unit": "盒", "expiry_date": "2026-12-02", "storage_location": "冷藏"},
        )
        rt2 = client.post(
            f"/api/foods/{tz_food['id']}/stock/restock",
            json={"expected_row_version": rt1.json()["row_version"], "quantity": 3, "unit": "盒", "expiry_date": "2026-12-10", "storage_location": "冷藏"},
        )
        assert rt1.status_code == 200 and rt2.status_code == 200
        with factory() as db:
            apply_inventory_quantity_operations(
                db,
                family_id=ids["family_id"],
                actor_user_id=ids["user_id"],
                operations=[
                    {
                        "operation_type": "consume",
                        "target_type": "food",
                        "food_id": tz_food["id"],
                        "quantity": Decimal("1"),
                        "unit": "盒",
                        "today": date(2026, 12, 3),
                    }
                ],
                client_request_id="qty-tz-business-date",
                # 17:00 UTC on Dec 2 = 01:00 Asia/Shanghai on Dec 3!
                now=datetime(2026, 12, 2, 17, 0, tzinfo=timezone.utc),
            )
            db.commit()
            tz_after = db.get(Food, tz_food["id"])
            assert tz_after is not None
            # Dec 2 batch is expired on Dec 3 -> mirrored expiry_date MUST be usable Dec 10, NOT Dec 2!
            assert tz_after.expiry_date == date(2026, 12, 10)

        # 4. PATCH omitting stock_unit while switching default_unit="组" (1 盒 = 0.5 组) with stock_quantity=6 keeps 12 盒 (6 组)!
        unit_food = _create_packaged_milk(client, name="省单位换主单位")
        ru1 = client.post(
            f"/api/foods/{unit_food['id']}/stock/restock",
            json={"expected_row_version": 1, "quantity": 12, "unit": "盒", "storage_location": "冷藏"},
        )
        assert ru1.status_code == 200
        patch_omit = client.patch(
            f"/api/foods/{unit_food['id']}",
            json={
                "name": "省单位换主单位",
                "type": "packaged",
                "category": "乳制品",
                "default_unit": "组",
                "unit_conversions": [{"unit": "盒", "ratio_to_default": 0.5}],
                "stock_quantity": 6,
                "storage_location": "冷藏",
                "expected_row_version": ru1.json()["row_version"],
            },
        )
        assert patch_omit.status_code == 200, patch_omit.text
        assert patch_omit.json()["stock_quantity"] == 6
        assert patch_omit.json()["default_unit"] == "组"
        with factory() as db:
            batch = db.scalar(select(InventoryItem).where(InventoryItem.food_id == unit_food["id"]))
            assert batch is not None and remaining_quantity(batch) == Decimal("12.00")

        # 5. Legacy reconciliation set_stock echoing unchanged 2-decimal 1.25 succeeds (while new 2.25 still fails 422).
        conv = client.post(
            "/api/foods",
            json={
                "name": "盘点回传两位小数",
                "type": "packaged",
                "category": "烘焙",
                "default_unit": "袋",
                "default_storage": "常温",
                "unit_conversions": [{"unit": "箱", "ratio_to_default": 2.5}],
            },
        ).json()
        rc = client.post(
            f"/api/foods/{conv['id']}/stock/restock",
            json={"expected_row_version": 1, "quantity": 0.5, "unit": "箱", "storage_location": "常温"},
        )
        assert rc.status_code == 200 and rc.json()["stock_quantity"] == 1.25
        rec_echo = client.post(
            "/api/inventory/reconciliations",
            json={
                "client_request_id": "rec-legacy-set-stock-echo-125",
                "scope": "all",
                "groups": [
                    {
                        "kind": "food",
                        "food_id": conv["id"],
                        "expected_row_version": rc.json()["row_version"],
                        "action": "set_stock",
                        "stock_quantity": "1.25",
                        "stock_unit": "袋",
                        "expiry_date": "2026-12-30",
                        "storage_location": "常温",
                    }
                ],
            },
        )
        assert rec_echo.status_code == 200, rec_echo.text
        with factory() as db:
            conv_after = db.get(Food, conv["id"])
            assert conv_after is not None and conv_after.stock_quantity == Decimal("1.25")
            assert conv_after.expiry_date == date(2026, 12, 30)
