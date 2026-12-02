from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import InventoryStatus, InventoryTargetType
from app.models.domain import ActivityLog, Food, InventoryItem, MealLogFood
from app.services.food_inventory import load_food_stock_summary
from app.services.food_plan_locking import lock_plan_item_after_food
from app.services.inventory_operations import create_food_inventory_batch

from ._support import RecipeApiTestCase


class RecipeFoodStockOperationsTestCase(RecipeApiTestCase):
    def _seed_ready_food(
        self,
        db: Session,
        *,
        stock_quantity: Decimal | None = Decimal("2"),
        stock_unit: str = "盒",
        storage_location: str = "冷藏",
        expiry_date: date | None = date(2026, 7, 10),
        **overrides,
    ) -> Food:
        food_id = str(overrides.get("id") or "food-stock-yogurt")
        values = {
            "id": food_id,
            "family_id": self.family.id,
            "name": "蓝莓酸奶",
            "type": "readyMade",
            "category": "饮品",
            "flavor_tags": [],
            "scene_tags": [],
            "suitable_meal_types": ["breakfast"],
            "source_name": "超市",
            "purchase_source": "盒马",
            "scene": "",
            "notes": "",
            "routine_note": "",
            "default_unit": stock_unit,
            "default_storage": storage_location,
            "favorite": False,
            "created_by": self.user.id,
            "updated_by": self.user.id,
        }
        values.update(overrides)
        food = Food(**values)
        db.add(food)
        db.flush()
        if stock_quantity is not None and stock_quantity > 0 and values["type"] in {"readyMade", "instant", "packaged"}:
            db.add(
                InventoryItem(
                    id=f"inv-{food_id}-init",
                    family_id=self.family.id,
                    target_type=InventoryTargetType.FOOD.value,
                    ingredient_id=None,
                    food_id=food.id,
                    quantity=stock_quantity,
                    consumed_quantity=Decimal("0"),
                    disposed_quantity=Decimal("0"),
                    unit=stock_unit or "份",
                    status=InventoryStatus.FRESH,
                    purchase_date=date(2026, 7, 1),
                    expiry_date=expiry_date,
                    storage_location=storage_location,
                    notes="",
                    low_stock_threshold=Decimal("0"),
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            db.flush()
        return food

    def test_food_stock_restock_consume_and_dispose(self) -> None:
        with self.SessionLocal() as db:
            self._seed_ready_food(db)
            db.commit()

        restock = self.client.post(
            "/api/foods/food-stock-yogurt/stock/restock",
            json={
                "expected_row_version": 1,
                "quantity": 3,
                "unit": "盒",
                "expiry_date": "2026-07-20",
                "purchase_source": "山姆",
                "storage_location": "冷冻",
                "note": "周末补货",
            },
        )
        self.assertEqual(restock.status_code, 200, restock.text)
        self.assertEqual(restock.json()["stock_quantity"], 5)
        self.assertEqual(restock.json()["stock_unit"], "盒")
        self.assertEqual(restock.json()["expiry_date"], "2026-07-10")
        self.assertEqual(restock.json()["purchase_source"], "山姆")
        self.assertEqual(restock.json()["storage_location"], "冷冻")

        consume = self.client.post(
            "/api/foods/food-stock-yogurt/stock/consume",
            json={"expected_row_version": 2, "quantity": 1, "unit": "盒", "note": "早餐吃掉"},
        )
        self.assertEqual(consume.status_code, 200, consume.text)
        self.assertEqual(consume.json()["stock_quantity"], 4)
        self.assertEqual(consume.json()["storage_location"], "冷冻")

        dispose = self.client.post(
            "/api/foods/food-stock-yogurt/stock/dispose",
            json={"expected_row_version": 3, "quantity": 2, "unit": "盒", "reason": "包装破损"},
        )
        self.assertEqual(dispose.status_code, 200, dispose.text)
        self.assertEqual(dispose.json()["stock_quantity"], 2)
        self.assertEqual(dispose.json()["storage_location"], "冷冻")

        with self.SessionLocal() as db:
            food = db.get(Food, "food-stock-yogurt")
            assert food is not None
            self.assertEqual(food.row_version, 4)

        with self.SessionLocal() as db:
            logs = list(
                db.scalars(
                    select(ActivityLog).where(
                        ActivityLog.entity_type == "Food",
                        ActivityLog.entity_id == "food-stock-yogurt",
                    )
                )
            )
        self.assertEqual([log.action for log in logs], ["update", "update", "update"])

    def test_food_stock_rejects_outside_food_and_overconsume(self) -> None:
        with self.SessionLocal() as db:
            self._seed_ready_food(
                db,
                id="food-stock-takeout",
                name="牛肉饭",
                type="takeout",
                stock_quantity=None,
                stock_unit="份",
            )
            self._seed_ready_food(db, id="food-stock-low", stock_quantity=Decimal("1"))
            db.commit()

        takeout_response = self.client.post(
            "/api/foods/food-stock-takeout/stock/consume",
            json={"expected_row_version": 1, "quantity": 1, "unit": "份"},
        )
        self.assertEqual(takeout_response.status_code, 400)
        self.assertEqual(takeout_response.json()["detail"], "只有成品、速食和包装食品支持食物库存操作")

        overconsume = self.client.post(
            "/api/foods/food-stock-low/stock/consume",
            json={"expected_row_version": 1, "quantity": 2, "unit": "盒"},
        )
        self.assertEqual(overconsume.status_code, 400)
        self.assertEqual(overconsume.json()["detail"], "当前最多只能处理 1盒")

    def test_food_stock_operations_reject_more_than_one_decimal(self) -> None:
        with self.SessionLocal() as db:
            self._seed_ready_food(db, id="food-stock-decimal", stock_quantity=Decimal("2"))
            db.commit()

        restock = self.client.post(
            "/api/foods/food-stock-decimal/stock/restock",
            json={"expected_row_version": 1, "quantity": 1.25, "unit": "盒"},
        )
        self.assertEqual(restock.status_code, 400)
        self.assertEqual(restock.json()["detail"], "库存数量最多保留 1 位小数")

        consume = self.client.post(
            "/api/foods/food-stock-decimal/stock/consume",
            json={"expected_row_version": 1, "quantity": 1.25, "unit": "盒"},
        )
        self.assertEqual(consume.status_code, 400)
        self.assertEqual(consume.json()["detail"], "库存数量最多保留 1 位小数")

    def test_food_stock_overconsume_uses_one_decimal_safe_max(self) -> None:
        with self.SessionLocal() as db:
            self._seed_ready_food(db, id="food-stock-hidden-decimal", stock_quantity=Decimal("140.95"))
            db.commit()

        response = self.client.post(
            "/api/foods/food-stock-hidden-decimal/stock/consume",
            json={"expected_row_version": 1, "quantity": 141, "unit": "盒"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], "当前最多只能处理 140.9盒")

    def test_record_meal_does_not_mutate_food_stock(self) -> None:
        with self.SessionLocal() as db:
            self._seed_ready_food(db, id="food-stock-quick", stock_quantity=Decimal("2"))
            db.commit()

        response = self.client.post(
            "/api/meal-logs/record",
            json={
                "client_request_id": "stock-record-1",
                "date": "2026-07-07",
                "meal_type": "breakfast",
                "target": {"kind": "new"},
                "new_foods": [],
                "entries": [{"food_id": "food-stock-quick", "servings": 1}],
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        with self.SessionLocal() as db:
            refreshed = db.get(Food, "food-stock-quick")
            assert refreshed is not None
            summary = load_food_stock_summary(db, family_id=self.family.id, food=refreshed, today=date(2026, 7, 7))
            self.assertEqual(summary.total_quantity, Decimal("2.00"))
            self.assertEqual(refreshed.row_version, 1)

        consume = self.client.post(
            "/api/foods/food-stock-quick/stock/consume",
            json={"expected_row_version": 1, "quantity": 1, "unit": "盒"},
        )
        self.assertEqual(consume.status_code, 200, consume.text)
        self.assertEqual(consume.json()["stock_quantity"], 1)

    def test_food_stock_consume_rejects_stale_food_version_atomically(self) -> None:
        with self.SessionLocal() as db:
            food = self._seed_ready_food(db, id="food-stock-quick-stale", stock_quantity=Decimal("2"))
            db.commit()
            create_food_inventory_batch(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                food=food,
                quantity=Decimal("1"),
                unit="盒",
                purchase_date=date(2026, 7, 7),
            )
            db.commit()
            db.refresh(food)
            self.assertEqual(food.row_version, 2)
            food_id = food.id

        # Record path never mutates stock even with a concurrent stock change.
        record = self.client.post(
            "/api/meal-logs/record",
            json={
                "client_request_id": "stock-stale-record-1",
                "date": "2026-07-07",
                "meal_type": "breakfast",
                "target": {"kind": "new"},
                "new_foods": [],
                "entries": [{"food_id": food_id, "servings": 1}],
            },
        )
        self.assertEqual(record.status_code, 200, record.text)

        response = self.client.post(
            f"/api/foods/{food_id}/stock/consume",
            json={"expected_row_version": 1, "quantity": 1, "unit": "盒"},
        )
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["detail"]["code"], "stale_version")
        with self.SessionLocal() as db:
            refreshed = db.get(Food, food_id)
            assert refreshed is not None
            summary = load_food_stock_summary(db, family_id=self.family.id, food=refreshed, today=date(2026, 7, 7))
            self.assertEqual(summary.total_quantity, Decimal("3.00"))
            meal_entries = list(db.scalars(select(MealLogFood).where(MealLogFood.food_id == food_id)))
            self.assertEqual(len(meal_entries), 1)

    def test_plan_complete_does_not_mutate_stock_and_replay_is_idempotent(self) -> None:
        with self.SessionLocal() as db:
            food = self._seed_ready_food(db, id="food-stock-replay", stock_quantity=Decimal("3"))
            db.commit()
            food_id = food.id

        plan_response = self.client.post(
            "/api/food-plan",
            json={"food_id": food_id, "plan_date": "2026-07-07", "meal_type": "breakfast", "note": "库存回放"},
        )
        self.assertEqual(plan_response.status_code, 201, plan_response.text)
        plan = plan_response.json()

        first_response = self.client.post(
            f"/api/food-plan/{plan['id']}/complete",
            json={"expected_food_plan_item_row_version": plan["row_version"]},
        )
        self.assertEqual(first_response.status_code, 200, first_response.text)

        # Plan complete is inventory-free; stock is an independent command.
        with self.SessionLocal() as db:
            refreshed = db.get(Food, food_id)
            assert refreshed is not None
            summary = load_food_stock_summary(db, family_id=self.family.id, food=refreshed, today=date(2026, 7, 7))
            self.assertEqual(summary.total_quantity, Decimal("3.00"))
            meal_entries = list(db.scalars(select(MealLogFood).where(MealLogFood.food_id == food_id)))
            self.assertEqual(len(meal_entries), 1)

        consume = self.client.post(
            f"/api/foods/{food_id}/stock/consume",
            json={"expected_row_version": 1, "quantity": 1, "unit": "盒"},
        )
        self.assertEqual(consume.status_code, 200, consume.text)
        self.assertEqual(consume.json()["stock_quantity"], 2)

        second_response = self.client.post(
            f"/api/food-plan/{plan['id']}/complete",
            json={"expected_food_plan_item_row_version": plan["row_version"]},
        )
        # Idempotent complete returns stored meal; stock remains from the independent consume.
        self.assertEqual(second_response.status_code, 200, second_response.text)
        self.assertEqual(second_response.json()["id"], first_response.json()["id"])

        with self.SessionLocal() as db:
            refreshed = db.get(Food, food_id)
            assert refreshed is not None
            summary = load_food_stock_summary(db, family_id=self.family.id, food=refreshed, today=date(2026, 7, 7))
            self.assertEqual(summary.total_quantity, Decimal("2.00"))

    def test_lock_plan_item_after_food_is_callable(self) -> None:
        self.assertTrue(callable(lock_plan_item_after_food))

    def test_food_stock_intake_and_restock_preserve_earliest_expiry(self) -> None:
        with self.SessionLocal() as db:
            food = self._seed_ready_food(
                db,
                id="food-stock-intake",
                stock_quantity=Decimal("2"),
                stock_unit="盒",
                expiry_date=date(2026, 7, 10),
                storage_location="冷藏",
            )
            db.commit()

            create_food_inventory_batch(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                food=food,
                quantity=Decimal("1"),
                unit="盒",
                expiry_date=date(2026, 7, 20),
                storage_location="冷冻",
                purchase_date=date(2026, 7, 5),
            )
            db.commit()
            summary = load_food_stock_summary(db, family_id=self.family.id, food=food, today=date(2026, 7, 5))
            self.assertEqual(summary.total_quantity, Decimal("3.00"))
            self.assertEqual(summary.earliest_expiry_date, date(2026, 7, 10))

            create_food_inventory_batch(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                food=food,
                quantity=Decimal("1"),
                unit="盒",
                expiry_date=date(2026, 8, 1),
                purchase_source=None,
                storage_location="冷藏",
                purchase_date=date(2026, 7, 5),
            )
            db.commit()
            summary2 = load_food_stock_summary(db, family_id=self.family.id, food=food, today=date(2026, 7, 5))
            self.assertEqual(summary2.total_quantity, Decimal("4.00"))
            self.assertEqual(summary2.earliest_expiry_date, date(2026, 7, 10))
