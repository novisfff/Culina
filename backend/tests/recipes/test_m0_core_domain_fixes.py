from __future__ import annotations

from datetime import date, datetime, timezone

from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.inventory import (
    inventory_read_available_items,
    inventory_read_expiring_items,
    inventory_read_summary,
)
from app.models.domain import ActivityLog
from app.core.enums import ActivityAction
from app.services.inventory_overview import build_inventory_overview

from ._support import RecipeApiTestCase


class M0CoreDomainFixesTestCase(RecipeApiTestCase):
    def _create_ingredient(self, **overrides) -> dict:
        payload = {
            "name": "五花肉",
            "category": "肉禽",
            "default_unit": "克",
            "unit_conversions": [{"unit": "斤", "ratio_to_default": 500}],
            "default_storage": "冷藏",
            "default_expiry_mode": "none",
            "notes": "",
            "media_ids": [],
        }
        payload.update(overrides)
        response = self.client.post("/api/ingredients", json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_recipe_creation_converts_supported_unit_and_rejects_unsupported_unit(self) -> None:
        pork = self._create_ingredient()
        good = self.client.post(
            "/api/recipes",
            json={
                "title": "红烧肉",
                "servings": 2,
                "prep_minutes": 45,
                "difficulty": "medium",
                "tips": "",
                "scene_tags": [],
                "ingredient_items": [
                    {
                        "ingredient_id": pork["id"],
                        "ingredient_name": pork["name"],
                        "quantity": 2,
                        "unit": "斤",
                        "note": "",
                    }
                ],
                "steps": [{"text": "炖煮"}],
                "media_ids": [],
            },
        )
        self.assertEqual(good.status_code, 201, good.text)
        item = good.json()["ingredient_items"][0]
        self.assertEqual(item["quantity"], 1000.0)
        self.assertEqual(item["unit"], "克")

        bad = self.client.post(
            "/api/recipes",
            json={
                "title": "未知单位菜谱",
                "servings": 2,
                "prep_minutes": 10,
                "difficulty": "easy",
                "tips": "",
                "scene_tags": [],
                "ingredient_items": [
                    {
                        "ingredient_id": pork["id"],
                        "ingredient_name": pork["name"],
                        "quantity": 2,
                        "unit": "箱",
                        "note": "",
                    }
                ],
                "steps": [{"text": "炒"}],
                "media_ids": [],
            },
        )
        self.assertEqual(bad.status_code, 422, bad.text)
        self.assertEqual(bad.json()["detail"]["items"][0]["reason"], "unsupported_unit")

    def test_ingredient_unit_edit_blocked_when_referenced_by_recipe_or_open_shopping(self) -> None:
        pork = self._create_ingredient()
        recipe = self.client.post(
            "/api/recipes",
            json={
                "title": "家常炒肉",
                "servings": 2,
                "prep_minutes": 15,
                "difficulty": "easy",
                "tips": "",
                "scene_tags": [],
                "ingredient_items": [
                    {
                        "ingredient_id": pork["id"],
                        "ingredient_name": pork["name"],
                        "quantity": 300,
                        "unit": "克",
                        "note": "",
                    }
                ],
                "steps": [{"text": "炒熟"}],
                "media_ids": [],
            },
        )
        self.assertEqual(recipe.status_code, 201, recipe.text)

        shopping = self.client.post(
            "/api/shopping-list",
            json={
                "ingredient_id": pork["id"],
                "title": pork["name"],
                "quantity": 1,
                "unit": "斤",
                "reason": "周末做菜",
            },
        )
        self.assertEqual(shopping.status_code, 201, shopping.text)

        # Removing '斤' while referenced by open shopping item must be rejected.
        remove_conv = self.client.patch(
            f"/api/ingredients/{pork['id']}",
            json={
                "name": pork["name"],
                "category": pork["category"],
                "default_unit": "克",
                "unit_conversions": [],
                "default_storage": pork["default_storage"],
                "default_expiry_mode": "none",
                "notes": "",
                "media_ids": [],
                "expected_row_version": pork["row_version"],
            },
        )
        self.assertEqual(remove_conv.status_code, 400, remove_conv.text)
        self.assertIn("斤", remove_conv.json()["detail"])

        # Changing default_unit away from '克' while referenced by recipe must be rejected.
        change_default = self.client.patch(
            f"/api/ingredients/{pork['id']}",
            json={
                "name": pork["name"],
                "category": pork["category"],
                "default_unit": "份",
                "unit_conversions": [{"unit": "斤", "ratio_to_default": 1}],
                "default_storage": pork["default_storage"],
                "default_expiry_mode": "none",
                "notes": "",
                "media_ids": [],
                "expected_row_version": pork["row_version"],
            },
        )
        self.assertEqual(change_default.status_code, 400, change_default.text)
        self.assertIn("克", change_default.json()["detail"])

    def test_zero_stock_food_clears_expiry_and_is_excluded_from_ai_and_overview_expiring(self) -> None:
        created = self.client.post(
            "/api/foods",
            json={
                "name": "纯牛奶",
                "type": "packaged",
                "category": "乳制品",
                "default_unit": "盒",
                "default_storage": "冷藏",
                "suitable_meal_types": ["breakfast"],
                "favorite": False,
                "media_ids": [],
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        restocked = self.client.post(
            f"/api/foods/{created.json()['id']}/stock/restock",
            json={
                "quantity": 1,
                "unit": "盒",
                "expiry_date": "2026-11-10",
                "storage_location": "冷藏",
                "expected_row_version": created.json()["row_version"],
            },
        )
        self.assertEqual(restocked.status_code, 200, restocked.text)
        food = restocked.json()

        consumed = self.client.post(
            f"/api/foods/{food['id']}/stock/consume",
            json={
                "quantity": 1,
                "unit": "盒",
                "expected_row_version": food["row_version"],
            },
        )
        self.assertEqual(consumed.status_code, 200, consumed.text)
        self.assertEqual(consumed.json()["stock_quantity"], 0)
        self.assertIsNone(consumed.json()["expiry_date"])

        # Also create an already-zero food (no active stock batches).
        legacy_empty = self.client.post(
            "/api/foods",
            json={
                "name": "旧酸奶",
                "type": "packaged",
                "category": "乳制品",
                "default_unit": "杯",
                "default_storage": "冷藏",
                "suitable_meal_types": ["breakfast"],
                "favorite": False,
                "media_ids": [],
            },
        )
        self.assertEqual(legacy_empty.status_code, 201, legacy_empty.text)

        with self.SessionLocal() as db:
            overview = build_inventory_overview(
                db,
                family_id=self.family.id,
                scope="all",
                query="",
                today=date(2026, 11, 9),
            )
            self.assertEqual(overview["summary"]["expiring_count"], 0)

            ctx = ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-test",
                run_id="run-test",
            )
            available = inventory_read_available_items(ctx, {})
            self.assertEqual(available["count"], 0)
            expiring = inventory_read_expiring_items(ctx, {"days": 7})
            self.assertEqual(expiring["count"], 0)
            summary = inventory_read_summary(ctx, {"days": 7})
            self.assertEqual(summary["availableCount"], 0)
            self.assertEqual(summary["foodStockCount"], 0)
            self.assertEqual(summary["expiringCount"], 0)

    def test_free_text_shopping_intake_binds_without_fen_unit_deadlock(self) -> None:
        pork = self._create_ingredient(unit_conversions=[])
        milk = self.client.post(
            "/api/foods",
            json={
                "name": "盒装牛奶",
                "type": "packaged",
                "category": "乳制品",
                "stock_quantity": 2,
                "stock_unit": "盒",
                "storage_location": "冷藏",
                "suitable_meal_types": ["breakfast"],
                "favorite": False,
                "media_ids": [],
            },
        ).json()

        free_pork = self.client.post(
            "/api/shopping-list",
            json={"title": "五花肉", "quantity": 1, "unit": "份", "reason": "手写"},
        ).json()
        free_milk = self.client.post(
            "/api/shopping-list",
            json={"title": "盒装牛奶", "quantity": 1, "unit": "份", "reason": "手写"},
        ).json()

        intake = self.client.post(
            "/api/shopping-list/intakes",
            json={
                "client_request_id": "m0-free-text-intake-1",
                "purchase_date": "2026-11-09",
                "items": [
                    {
                        "shopping_item_id": free_pork["id"],
                        "expected_shopping_item_row_version": free_pork["row_version"],
                        "action": "stock_and_fulfill",
                        "target_kind": "exact_ingredient",
                        "target_id": pork["id"],
                        "expected_ingredient_row_version": pork["row_version"],
                        "actual_quantity": 500,
                        "unit": "克",
                        "inventory_status": "fresh",
                        "storage_location": "冷藏",
                    },
                    {
                        "shopping_item_id": free_milk["id"],
                        "expected_shopping_item_row_version": free_milk["row_version"],
                        "action": "stock_and_fulfill",
                        "target_kind": "food",
                        "target_id": milk["id"],
                        "expected_food_row_version": milk["row_version"],
                        "actual_quantity": 2,
                        "unit": "盒",
                        "storage_location": "冷藏",
                    },
                ],
            },
        )
        self.assertEqual(intake.status_code, 200, intake.text)
        self.assertEqual(len(intake.json()["items"]), 2)

        # Explicit non-placeholder unit (e.g. "箱") must NOT be silently rewritten to "盒".
        explicit_box = self.client.post(
            "/api/shopping-list",
            json={"title": "盒装牛奶", "quantity": 2, "unit": "箱", "reason": "手写整箱"},
        ).json()
        foods = self.client.get("/api/foods").json()
        refreshed_milk = next(item for item in foods if item["id"] == milk["id"])
        bad_intake = self.client.post(
            "/api/shopping-list/intakes",
            json={
                "client_request_id": "m0-free-text-explicit-unit-mismatch",
                "purchase_date": "2026-11-09",
                "items": [
                    {
                        "shopping_item_id": explicit_box["id"],
                        "expected_shopping_item_row_version": explicit_box["row_version"],
                        "action": "stock_and_fulfill",
                        "target_kind": "food",
                        "target_id": milk["id"],
                        "expected_food_row_version": refreshed_milk["row_version"],
                        "actual_quantity": 2,
                        "unit": "盒",
                        "storage_location": "冷藏",
                    }
                ],
            },
        )
        self.assertEqual(bad_intake.status_code, 422, bad_intake.text)
        self.assertEqual(bad_intake.json()["detail"]["code"], "incompatible_unit")
        shopping_items = self.client.get("/api/shopping-list").json()
        preserved = next(item for item in shopping_items if item["id"] == explicit_box["id"])
        self.assertEqual(preserved["unit"], "箱")
        self.assertFalse(preserved["done"])

    def test_recipe_unit_conversion_rejects_underflow_to_zero_without_poisoning_list(self) -> None:
        flour = self._create_ingredient(
            name="高筋面粉",
            default_unit="千克",
            unit_conversions=[{"unit": "克", "ratio_to_default": 0.001}],
        )
        underflow = self.client.post(
            "/api/recipes",
            json={
                "title": "极微量测试",
                "servings": 1,
                "prep_minutes": 10,
                "difficulty": "easy",
                "tips": "",
                "scene_tags": [],
                "ingredient_items": [
                    {
                        "ingredient_id": flour["id"],
                        "ingredient_name": flour["name"],
                        "quantity": 1,
                        "unit": "克",
                        "note": "",
                    }
                ],
                "steps": [{"text": "搅拌"}],
                "media_ids": [],
            },
        )
        self.assertEqual(underflow.status_code, 422, underflow.text)
        self.assertEqual(underflow.json()["detail"]["items"][0]["reason"], "quantity_below_precision")

        # Recipe list must remain healthy (HTTP 200) and contain no poisoned zero-quantity row.
        listing = self.client.get("/api/recipes")
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(listing.json(), [])

    def test_presence_only_recipe_ingredient_canonicalizes_sub_precision_quantity(self) -> None:
        salt = self.client.post(
            "/api/ingredients",
            json={
                "name": "精制盐",
                "category": "调料",
                "default_unit": "千克",
                "unit_conversions": [],
                "quantity_tracking_mode": "not_track_quantity",
                "default_storage": "常温",
                "default_expiry_mode": "none",
                "default_expiry_days": None,
                "default_low_stock_threshold": None,
                "notes": "",
                "media_ids": [],
            },
        ).json()

        created = self.client.post(
            "/api/recipes",
            json={
                "title": "清炒时蔬",
                "servings": 2,
                "prep_minutes": 10,
                "difficulty": "easy",
                "tips": "",
                "scene_tags": [],
                "ingredient_items": [
                    {
                        "ingredient_id": salt["id"],
                        "ingredient_name": salt["name"],
                        "quantity": 0.003,
                        "unit": "千克",
                        "note": "少许",
                    }
                ],
                "steps": [{"text": "调味"}],
                "media_ids": [],
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["ingredient_items"][0]["quantity"], 1.0)

        listing = self.client.get("/api/recipes")
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(len(listing.json()), 1)

    def test_free_text_cross_unit_settlement_preserves_planned_unit_and_remainder(self) -> None:
        flour = self._create_ingredient(
            name="高筋面粉",
            default_unit="千克",
            unit_conversions=[{"unit": "克", "ratio_to_default": 0.001}],
        )
        # Case 1: Placeholder "1 份" adopts canonical default_unit "千克"; stocking 500 克 leaves 0.5 千克 open.
        placeholder_item = self.client.post(
            "/api/shopping-list",
            json={"title": "高筋面粉", "quantity": 1, "unit": "份", "reason": "手写"},
        ).json()
        partial_res = self.client.post(
            "/api/shopping-list/intakes",
            json={
                "client_request_id": "m0-free-text-cross-unit-partial",
                "purchase_date": "2026-11-09",
                "items": [
                    {
                        "shopping_item_id": placeholder_item["id"],
                        "expected_shopping_item_row_version": placeholder_item["row_version"],
                        "action": "stock_and_fulfill",
                        "target_kind": "exact_ingredient",
                        "target_id": flour["id"],
                        "expected_ingredient_row_version": flour["row_version"],
                        "actual_quantity": 500,
                        "unit": "克",
                        "inventory_status": "fresh",
                        "storage_location": "常温",
                    }
                ],
            },
        )
        self.assertEqual(partial_res.status_code, 200, partial_res.text)
        self.assertEqual(partial_res.json()["items"][0]["result"], "partial")
        shopping_after_partial = next(
            row for row in self.client.get("/api/shopping-list").json() if row["id"] == placeholder_item["id"]
        )
        self.assertFalse(shopping_after_partial["done"])
        self.assertAlmostEqual(shopping_after_partial["quantity"], 0.5, places=4)
        self.assertEqual(shopping_after_partial["unit"], "千克")

        # Case 2: Explicit "2 千克" stocked as 2000 克 completes and preserves "2 千克" (never corrupted to "2 克").
        explicit_item = self.client.post(
            "/api/shopping-list",
            json={"title": "高筋面粉", "quantity": 2, "unit": "千克", "reason": "手写"},
        ).json()
        flour_latest = next(
            row for row in self.client.get("/api/ingredients").json() if row["id"] == flour["id"]
        )
        completed_res = self.client.post(
            "/api/shopping-list/intakes",
            json={
                "client_request_id": "m0-free-text-cross-unit-complete",
                "purchase_date": "2026-11-09",
                "items": [
                    {
                        "shopping_item_id": explicit_item["id"],
                        "expected_shopping_item_row_version": explicit_item["row_version"],
                        "action": "stock_and_fulfill",
                        "target_kind": "exact_ingredient",
                        "target_id": flour["id"],
                        "expected_ingredient_row_version": flour_latest["row_version"],
                        "actual_quantity": 2000,
                        "unit": "克",
                        "inventory_status": "fresh",
                        "storage_location": "常温",
                    }
                ],
            },
        )
        self.assertEqual(completed_res.status_code, 200, completed_res.text)
        self.assertEqual(completed_res.json()["items"][0]["result"], "completed")
        shopping_after_complete = next(
            row for row in self.client.get("/api/shopping-list").json() if row["id"] == explicit_item["id"]
        )
        self.assertTrue(shopping_after_complete["done"])
        self.assertAlmostEqual(shopping_after_complete["quantity"], 2.0, places=4)
        self.assertEqual(shopping_after_complete["unit"], "千克")

    def test_editing_notes_on_presence_ingredient_with_fen_shopping_item_succeeds(self) -> None:
        salt_res = self.client.post(
            "/api/ingredients",
            json={
                "name": "食用盐",
                "category": "调料",
                "default_unit": "袋",
                "unit_conversions": [],
                "quantity_tracking_mode": "not_track_quantity",
                "default_storage": "常温",
                "default_expiry_mode": "none",
                "default_expiry_days": None,
                "default_low_stock_threshold": None,
                "notes": "原备注",
                "media_ids": [],
            },
        )
        self.assertEqual(salt_res.status_code, 201, salt_res.text)
        salt = salt_res.json()

        shop_res = self.client.post(
            "/api/shopping-list",
            json={
                "title": "食用盐",
                "ingredient_id": salt["id"],
                "quantity": 1,
                "unit": "份",
                "reason": "快用完了",
            },
        )
        self.assertEqual(shop_res.status_code, 201, shop_res.text)

        updated = self.client.patch(
            f"/api/ingredients/{salt['id']}",
            json={
                "name": salt["name"],
                "category": salt["category"],
                "default_unit": salt["default_unit"],
                "unit_conversions": salt["unit_conversions"],
                "quantity_tracking_mode": "not_track_quantity",
                "default_storage": salt["default_storage"],
                "default_expiry_mode": salt["default_expiry_mode"],
                "default_expiry_days": salt["default_expiry_days"],
                "default_low_stock_threshold": salt["default_low_stock_threshold"],
                "notes": "更新后的备注",
                "media_ids": [],
                "expected_row_version": salt["row_version"],
            },
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["notes"], "更新后的备注")

    def test_complete_food_plan_rejects_recipe_backed_food_and_meal_log_rejects_non_positive_servings(self) -> None:
        pork = self._create_ingredient()
        recipe = self.client.post(
            "/api/recipes",
            json={
                "title": "回锅肉",
                "servings": 2,
                "prep_minutes": 20,
                "difficulty": "easy",
                "tips": "",
                "scene_tags": [],
                "ingredient_items": [
                    {
                        "ingredient_id": pork["id"],
                        "ingredient_name": pork["name"],
                        "quantity": 200,
                        "unit": "克",
                        "note": "",
                    }
                ],
                "steps": [{"text": "翻炒"}],
                "media_ids": [],
            },
        ).json()
        foods = self.client.get("/api/foods").json()
        synced_food = next(item for item in foods if item["recipe_id"] == recipe["id"])

        plan = self.client.post(
            "/api/food-plan",
            json={"food_id": synced_food["id"], "plan_date": "2026-11-09", "meal_type": "dinner"},
        ).json()
        complete = self.client.post(
            f"/api/food-plan/{plan['id']}/complete",
            json={"expected_food_plan_item_row_version": plan["row_version"]},
        )
        self.assertEqual(complete.status_code, 400, complete.text)
        self.assertEqual(complete.json()["detail"]["code"], "food_plan_recipe_requires_cook")

        bad_meal = self.client.post(
            "/api/meal-logs",
            json={
                "date": "2026-11-09",
                "meal_type": "dinner",
                "food_entries": [{"food_id": synced_food["id"], "servings": 0}],
                "participant_user_ids": [self.user.id],
                "notes": "",
                "mood": "",
                "media_ids": [],
            },
        )
        self.assertEqual(bad_meal.status_code, 422, bad_meal.text)

    def test_activity_logs_date_filter_uses_family_timezone(self) -> None:
        # 2026-11-09 01:00 Asia/Shanghai == 2026-11-08 17:00 UTC
        with self.SessionLocal() as db:
            db.add(
                ActivityLog(
                    id="act-tz-boundary",
                    family_id=self.family.id,
                    actor_id=self.user.id,
                    action=ActivityAction.CREATE,
                    entity_type="Food",
                    entity_id="food-1",
                    summary="凌晨操作",
                    created_at=datetime(2026, 11, 8, 17, 0, 0),
                )
            )
            db.commit()

        nov9 = self.client.get(
            "/api/activity-logs",
            params={"start_date": "2026-11-09", "end_date": "2026-11-09"},
        )
        self.assertEqual(nov9.status_code, 200, nov9.text)
        self.assertIn("act-tz-boundary", [item["id"] for item in nov9.json()])

        nov8 = self.client.get(
            "/api/activity-logs",
            params={"start_date": "2026-11-08", "end_date": "2026-11-08"},
        )
        self.assertEqual(nov8.status_code, 200, nov8.text)
        self.assertNotIn("act-tz-boundary", [item["id"] for item in nov8.json()])
