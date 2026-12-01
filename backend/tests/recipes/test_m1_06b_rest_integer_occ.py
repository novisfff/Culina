"""PR-M1-06B regression tests: REST integer OCC for recipes and plan completions."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import unittest
from unittest.mock import patch

from sqlalchemy import select
from sqlalchemy.orm.exc import StaleDataError

from app.core.enums import Difficulty, FoodType, InventoryStatus, MealType
from app.models.domain import Family, FoodPlanItem, InventoryItem, Recipe
from app.schemas.recipes import RecipeIngredientIn, RecipeStepIn, UpdateRecipeRequest
from app.services.recipe_cook_completion import (
    RecipeCookCompletionCommand,
    canonicalize_completion_command,
    hash_completion_command,
)
from app.services.recipe_versions import RECIPE_STALE_CODE, RecipeConflictError
from app.services.recipe_writes import update_recipe
from tests.recipes._support import RecipeApiTestCase


class M106BRestIntegerOccTestCase(RecipeApiTestCase):
    def _seed_full_inventory(self) -> None:
        with self.SessionLocal() as db:
            db.add_all(
                [
                    InventoryItem(
                        id="inv-06b-tomato",
                        family_id=self.family.id,
                        ingredient_id=self.tomato.id,
                        quantity=Decimal("4"),
                        consumed_quantity=Decimal("0"),
                        unit="个",
                        status=InventoryStatus.FRESH,
                        purchase_date=date(2026, 5, 14),
                        storage_location="冷藏",
                        notes="",
                        low_stock_threshold=Decimal("0"),
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    ),
                    InventoryItem(
                        id="inv-06b-egg",
                        family_id=self.family.id,
                        ingredient_id=self.egg.id,
                        quantity=Decimal("6"),
                        consumed_quantity=Decimal("0"),
                        unit="个",
                        status=InventoryStatus.FRESH,
                        purchase_date=date(2026, 5, 14),
                        storage_location="冷藏",
                        notes="",
                        low_stock_threshold=Decimal("0"),
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    ),
                ]
            )
            db.commit()

    def _recipe_patch_body(self, recipe: dict, *, title: str = "更新菜谱", expected_row_version: int | None = None) -> dict:
        body: dict = {
            "title": title,
            "servings": 2,
            "prep_minutes": 15,
            "difficulty": "easy",
            "ingredient_items": recipe["ingredient_items"],
            "steps": [{"text": "先炒鸡蛋再炒番茄"}],
            "tips": "",
            "scene_tags": ["家常菜"],
            "media_ids": [],
        }
        if expected_row_version is not None:
            body["expected_row_version"] = expected_row_version
        return body

    def test_patch_and_delete_recipe_enforce_required_and_matching_integer_row_version(self) -> None:
        recipe = self.create_recipe(auto_create_food=False, title="番茄炒蛋-06b")
        recipe_id = recipe["id"]
        self.assertEqual(recipe["row_version"], 1)

        # Missing expected_row_version on PATCH -> 422
        missing_patch = self.client.patch(
            f"/api/recipes/{recipe_id}",
            json=self._recipe_patch_body(recipe, title="无版本更新"),
        )
        self.assertEqual(missing_patch.status_code, 422, missing_patch.text)

        # Zero/invalid expected_row_version on PATCH -> 422
        zero_patch = self.client.patch(
            f"/api/recipes/{recipe_id}",
            json=self._recipe_patch_body(recipe, title="零版本更新", expected_row_version=0),
        )
        self.assertEqual(zero_patch.status_code, 422, zero_patch.text)

        # Stale expected_row_version on PATCH -> 409 recipe_stale with version metadata
        stale_patch = self.client.patch(
            f"/api/recipes/{recipe_id}",
            json=self._recipe_patch_body(recipe, title="过时更新", expected_row_version=99),
        )
        self.assertEqual(stale_patch.status_code, 409, stale_patch.text)
        stale_detail = stale_patch.json()["detail"]
        self.assertEqual(stale_detail["code"], RECIPE_STALE_CODE)
        self.assertEqual(stale_detail["expected_row_version"], 99)
        self.assertEqual(stale_detail["current_row_version"], 1)

        # Matching expected_row_version on PATCH -> 200 and increments row_version
        ok_patch = self.client.patch(
            f"/api/recipes/{recipe_id}",
            json=self._recipe_patch_body(recipe, title="新版番茄炒蛋", expected_row_version=1),
        )
        self.assertEqual(ok_patch.status_code, 200, ok_patch.text)
        self.assertEqual(ok_patch.json()["row_version"], 2)

        # Reusing version 1 on PATCH -> 409 recipe_stale
        reuse_patch = self.client.patch(
            f"/api/recipes/{recipe_id}",
            json=self._recipe_patch_body(recipe, title="再次旧版本", expected_row_version=1),
        )
        self.assertEqual(reuse_patch.status_code, 409, reuse_patch.text)
        self.assertEqual(reuse_patch.json()["detail"]["code"], RECIPE_STALE_CODE)
        self.assertEqual(reuse_patch.json()["detail"]["current_row_version"], 2)

        # Missing expected_row_version on DELETE -> 422
        missing_delete = self.client.delete(f"/api/recipes/{recipe_id}")
        self.assertEqual(missing_delete.status_code, 422, missing_delete.text)

        # Stale expected_row_version on DELETE -> 409 recipe_stale
        stale_delete = self.client.delete(
            f"/api/recipes/{recipe_id}",
            params={"expected_row_version": 1},
        )
        self.assertEqual(stale_delete.status_code, 409, stale_delete.text)
        self.assertEqual(stale_delete.json()["detail"]["code"], RECIPE_STALE_CODE)
        self.assertEqual(stale_delete.json()["detail"]["expected_row_version"], 1)
        self.assertEqual(stale_delete.json()["detail"]["current_row_version"], 2)

        # Matching expected_row_version on DELETE -> 204 and row is removed
        ok_delete = self.client.delete(
            f"/api/recipes/{recipe_id}",
            params={"expected_row_version": 2},
        )
        self.assertEqual(ok_delete.status_code, 204, ok_delete.text)
        with self.SessionLocal() as db:
            self.assertIsNone(db.get(Recipe, recipe_id))

    def test_complete_food_plan_item_requires_integer_row_version_and_detects_stale(self) -> None:
        food = self.client.post(
            "/api/foods",
            json={
                "name": "卤牛肉",
                "type": FoodType.READY_MADE.value,
                "category": "熟食",
                "flavor_tags": [],
                "scene_tags": [],
                "suitable_meal_types": ["dinner"],
            },
        )
        self.assertEqual(food.status_code, 201, food.text)
        plan = self.client.post(
            "/api/food-plan",
            json={"food_id": food.json()["id"], "plan_date": "2026-05-14", "meal_type": "dinner", "note": ""},
        )
        self.assertEqual(plan.status_code, 201, plan.text)
        plan_body = plan.json()
        self.assertEqual(plan_body["row_version"], 1)

        # Legacy timestamp-only payload rejected as 422
        legacy_resp = self.client.post(
            f"/api/food-plan/{plan_body['id']}/complete",
            json={"food_plan_item_base_updated_at": plan_body["updated_at"]},
        )
        self.assertEqual(legacy_resp.status_code, 422, legacy_resp.text)

        # Update plan once to bump row_version to 2
        patch_resp = self.client.patch(
            f"/api/food-plan/{plan_body['id']}",
            json={"note": "晚饭吃", "expected_row_version": 1},
        )
        self.assertEqual(patch_resp.status_code, 200, patch_resp.text)
        self.assertEqual(patch_resp.json()["row_version"], 2)

        # Stale integer version -> 409 food_plan_item_stale with version metadata
        stale_resp = self.client.post(
            f"/api/food-plan/{plan_body['id']}/complete",
            json={"expected_food_plan_item_row_version": 1},
        )
        self.assertEqual(stale_resp.status_code, 409, stale_resp.text)
        detail = stale_resp.json()["detail"]
        self.assertEqual(detail["code"], "food_plan_item_stale")
        self.assertEqual(detail["expected_row_version"], 1)
        self.assertEqual(detail["current_row_version"], 2)

        # Matching version -> 200
        ok_resp = self.client.post(
            f"/api/food-plan/{plan_body['id']}/complete",
            json={"expected_food_plan_item_row_version": 2},
        )
        self.assertEqual(ok_resp.status_code, 200, ok_resp.text)

    def test_cook_recipe_and_record_meal_enforce_paired_and_matching_plan_row_version(self) -> None:
        recipe = self.create_recipe(auto_create_food=True, title="青椒炒蛋-06b")
        food_id = next(item["id"] for item in self.client.get("/api/foods").json() if item["recipe_id"] == recipe["id"])
        self._seed_full_inventory()
        plan = self.client.post(
            "/api/food-plan",
            json={"food_id": food_id, "plan_date": "2026-05-14", "meal_type": "dinner", "note": ""},
        ).json()

        # 1. Cook with food_plan_item_id + legacy timestamp (no integer version) -> 422
        missing_ver = self.client.post(
            f"/api/recipes/{recipe['id']}/cook",
            json={
                "servings": 2,
                "date": "2026-05-14",
                "meal_type": "dinner",
                "completion_request_id": "cook-06b-missing-ver",
                "food_plan_item_id": plan["id"],
                "food_plan_item_base_updated_at": plan["updated_at"],
            },
        )
        self.assertEqual(missing_ver.status_code, 422, missing_ver.text)

        # 2. Cook with stray expected_food_plan_item_row_version without food_plan_item_id -> 422
        stray_ver = self.client.post(
            f"/api/recipes/{recipe['id']}/cook",
            json={
                "servings": 2,
                "date": "2026-05-14",
                "meal_type": "dinner",
                "completion_request_id": "cook-06b-stray-ver",
                "expected_food_plan_item_row_version": 1,
            },
        )
        self.assertEqual(stray_ver.status_code, 422, stray_ver.text)

        # 3. Cook with whitespace food_plan_item_id + stray version -> 422 (whitespace normalizes to None)
        blank_id = self.client.post(
            f"/api/recipes/{recipe['id']}/cook",
            json={
                "servings": 2,
                "date": "2026-05-14",
                "meal_type": "dinner",
                "completion_request_id": "cook-06b-blank-id",
                "food_plan_item_id": "   ",
                "expected_food_plan_item_row_version": 1,
            },
        )
        self.assertEqual(blank_id.status_code, 422, blank_id.text)

        # 4. Cook with stale expected_food_plan_item_row_version -> 409 food_plan_item_stale
        stale_cook = self.client.post(
            f"/api/recipes/{recipe['id']}/cook",
            json={
                "servings": 2,
                "date": "2026-05-14",
                "meal_type": "dinner",
                "completion_request_id": "cook-06b-stale",
                "food_plan_item_id": plan["id"],
                "expected_food_plan_item_row_version": 7,
            },
        )
        self.assertEqual(stale_cook.status_code, 409, stale_cook.text)
        self.assertEqual(stale_cook.json()["detail"]["code"], "food_plan_item_stale")
        self.assertEqual(stale_cook.json()["detail"]["expected_row_version"], 7)
        self.assertEqual(stale_cook.json()["detail"]["current_row_version"], 1)

        # 5. Record meal rejects legacy food_plan_item_base_updated_at (extra="forbid" -> 422)
        record_legacy = self.client.post(
            "/api/meal-logs/record",
            json={
                "client_request_id": "rec-06b-legacy",
                "date": "2026-05-14",
                "meal_type": "dinner",
                "target": {"kind": "new"},
                "entries": [{"food_id": food_id, "servings": 1}],
                "plan_item_completions": [
                    {
                        "food_plan_item_id": plan["id"],
                        "food_plan_item_base_updated_at": plan["updated_at"],
                    }
                ],
            },
        )
        self.assertEqual(record_legacy.status_code, 422, record_legacy.text)

        # 6. Record meal rejects stale expected_food_plan_item_row_version with 409 + version metadata
        record_stale = self.client.post(
            "/api/meal-logs/record",
            json={
                "client_request_id": "rec-06b-stale",
                "date": "2026-05-14",
                "meal_type": "dinner",
                "target": {"kind": "new"},
                "entries": [{"food_id": food_id, "servings": 1}],
                "plan_item_completions": [
                    {
                        "food_plan_item_id": plan["id"],
                        "expected_food_plan_item_row_version": 5,
                    }
                ],
            },
        )
        self.assertEqual(record_stale.status_code, 409, record_stale.text)
        self.assertEqual(record_stale.json()["detail"]["code"], "food_plan_item_stale")
        self.assertEqual(record_stale.json()["detail"]["expected_row_version"], 5)
        self.assertEqual(record_stale.json()["detail"]["current_row_version"], 1)

        # Matching expected_food_plan_item_row_version succeeds and bumps plan row_version
        ok_cook = self.client.post(
            f"/api/recipes/{recipe['id']}/cook",
            json={
                "servings": 2,
                "date": "2026-05-14",
                "meal_type": "dinner",
                "completion_request_id": "cook-06b-ok",
                "food_plan_item_id": plan["id"],
                "expected_food_plan_item_row_version": 1,
            },
        )
        self.assertEqual(ok_cook.status_code, 200, ok_cook.text)
        with self.SessionLocal() as db:
            refreshed = db.scalar(select(FoodPlanItem).where(FoodPlanItem.id == plan["id"]))
            assert refreshed is not None
            self.assertEqual(refreshed.status, "cooked")
            self.assertGreaterEqual(refreshed.row_version, 2)

    def test_cross_family_recipe_patch_and_delete_return_404_and_delete_zero_version_is_422(self) -> None:
        with self.SessionLocal() as db:
            other_family = Family(id="family-06b-other", name="其他家庭")
            other_recipe = Recipe(
                id="recipe-06b-other",
                family_id=other_family.id,
                title="别家菜谱",
                servings=2,
                prep_minutes=10,
                difficulty=Difficulty.EASY,
                tips="",
                scene_tags=[],
                row_version=1,
            )
            db.add_all([other_family, other_recipe])
            db.commit()

        zero_delete = self.client.delete(
            "/api/recipes/recipe-06b-other",
            params={"expected_row_version": 0},
        )
        self.assertEqual(zero_delete.status_code, 422, zero_delete.text)

        patch_other = self.client.patch(
            "/api/recipes/recipe-06b-other",
            json={
                "title": "越权修改",
                "servings": 2,
                "prep_minutes": 10,
                "difficulty": "easy",
                "ingredient_items": [
                    {
                        "ingredient_id": self.egg.id,
                        "ingredient_name": "鸡蛋",
                        "quantity": 2,
                        "unit": "个",
                        "note": "",
                    }
                ],
                "steps": [{"text": "翻炒"}],
                "tips": "",
                "scene_tags": [],
                "media_ids": [],
                "expected_row_version": 1,
            },
        )
        self.assertEqual(patch_other.status_code, 404, patch_other.text)

        delete_other = self.client.delete(
            "/api/recipes/recipe-06b-other",
            params={"expected_row_version": 1},
        )
        self.assertEqual(delete_other.status_code, 404, delete_other.text)

    def test_update_recipe_service_enforces_payload_expected_row_version_without_explicit_kwarg(self) -> None:
        recipe = self.create_recipe(auto_create_food=False, title="服务端版本检查")
        with self.SessionLocal() as db:
            with self.assertRaises(RecipeConflictError) as raised:
                update_recipe(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    recipe_id=recipe["id"],
                    payload=UpdateRecipeRequest(
                        title="旧版本更新",
                        servings=2,
                        prep_minutes=10,
                        difficulty=Difficulty.EASY,
                        ingredient_items=[
                            RecipeIngredientIn(
                                ingredient_id=self.egg.id,
                                ingredient_name="鸡蛋",
                                quantity=2,
                                unit="个",
                                note="",
                            )
                        ],
                        steps=[RecipeStepIn(text="翻炒")],
                        expected_row_version=99,
                    ),
                )
            self.assertEqual(raised.exception.code, RECIPE_STALE_CODE)
            self.assertEqual(raised.exception.expected_row_version, 99)
            self.assertEqual(raised.exception.current_row_version, 1)
            db.rollback()

    def test_complete_food_plan_item_maps_stale_data_error_to_409(self) -> None:
        food = self.client.post(
            "/api/foods",
            json={
                "name": "白切鸡",
                "type": FoodType.READY_MADE.value,
                "category": "熟食",
                "flavor_tags": [],
                "scene_tags": [],
                "suitable_meal_types": ["dinner"],
            },
        ).json()
        plan = self.client.post(
            "/api/food-plan",
            json={"food_id": food["id"], "plan_date": "2026-05-14", "meal_type": "dinner", "note": ""},
        ).json()
        with patch("app.api.recipe_meta.commit_session", side_effect=StaleDataError("stale commit")):
            resp = self.client.post(
                f"/api/food-plan/{plan['id']}/complete",
                json={"expected_food_plan_item_row_version": plan["row_version"]},
            )
        self.assertEqual(resp.status_code, 409, resp.text)
        self.assertEqual(resp.json()["detail"]["code"], "food_plan_item_stale")

    def test_completion_canonical_hash_preserves_direct_layout_and_distinguishes_plan_row_version(self) -> None:
        direct_cmd = RecipeCookCompletionCommand(
            completion_request_id="req-hash-direct",
            family_id=self.family.id,
            actor_user_id=self.user.id,
            recipe_id="recipe-1",
            cook_date=date(2026, 5, 14),
            meal_type=MealType.DINNER,
            servings=Decimal("2"),
            participant_user_ids=(self.user.id,),
            notes="",
            food_plan_item_id=None,
            food_plan_item_base_updated_at=None,
            expected_food_plan_item_row_version=None,
        )
        canonical_direct = canonicalize_completion_command(direct_cmd)
        self.assertNotIn("expected_food_plan_item_row_version", canonical_direct)

        plan_v1 = RecipeCookCompletionCommand(
            completion_request_id="req-hash-plan",
            family_id=self.family.id,
            actor_user_id=self.user.id,
            recipe_id="recipe-1",
            cook_date=date(2026, 5, 14),
            meal_type=MealType.DINNER,
            servings=Decimal("2"),
            participant_user_ids=(self.user.id,),
            notes="",
            food_plan_item_id="plan-1",
            expected_food_plan_item_row_version=1,
        )
        plan_v2 = RecipeCookCompletionCommand(
            completion_request_id="req-hash-plan",
            family_id=self.family.id,
            actor_user_id=self.user.id,
            recipe_id="recipe-1",
            cook_date=date(2026, 5, 14),
            meal_type=MealType.DINNER,
            servings=Decimal("2"),
            participant_user_ids=(self.user.id,),
            notes="",
            food_plan_item_id="plan-1",
            expected_food_plan_item_row_version=2,
        )
        self.assertEqual(canonicalize_completion_command(plan_v1)["expected_food_plan_item_row_version"], 1)
        self.assertNotEqual(hash_completion_command(plan_v1), hash_completion_command(plan_v2))


if __name__ == "__main__":
    unittest.main()
