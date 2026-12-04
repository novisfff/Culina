from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import event

from app.core.enums import (
    Difficulty,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryAvailabilityLevel,
    InventoryStatus,
    InventoryTargetType,
)
from app.models.domain import (
    Ingredient,
    IngredientInventoryState,
    InventoryItem,
    Recipe,
    RecipeIngredient,
)
from app.services.clock import today_for_family
from app.services.recipe_recommendations import build_availability_map, load_recipes_for_family
from tests.recipes._support import RecipeApiTestCase


class RecipeAvailabilitySsotTestCase(RecipeApiTestCase):
    def test_list_discovery_and_write_routes_embed_availability_with_recipe_ingredient_id(self) -> None:
        today = today_for_family(self.family.id)
        with self.SessionLocal() as db:
            scallion = Ingredient(
                id="ing-scallion",
                family_id=self.family.id,
                name="小葱",
                category="调料",
                default_unit="g",
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                unit_conversions=[{"unit": "kg", "ratio_to_default": 1000}],
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            salt = Ingredient(
                id="ing-salt",
                family_id=self.family.id,
                name="食盐",
                category="调料",
                default_unit="g",
                default_storage="常温",
                default_expiry_mode=IngredientExpiryMode.NONE,
                unit_conversions=[],
                quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            oil = Ingredient(
                id="ing-oil",
                family_id=self.family.id,
                name="香油",
                category="调料",
                default_unit="ml",
                default_storage="常温",
                default_expiry_mode=IngredientExpiryMode.NONE,
                unit_conversions=[],
                quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            # 0.12 kg = 120g scallion (enough for row 1 = 100g, short by 30g on row 2 = 50g)
            scallion_lot = InventoryItem(
                id="inv-scallion-1",
                family_id=self.family.id,
                target_type=InventoryTargetType.INGREDIENT.value,
                ingredient_id=scallion.id,
                quantity=Decimal("0.12"),
                consumed_quantity=Decimal("0"),
                disposed_quantity=Decimal("0"),
                unit="kg",
                purchase_date=today,
                expiry_date=today + timedelta(days=3),
                storage_location="冷藏",
                status=InventoryStatus.FRESH,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            # Expired batch must be ignored by server availability.
            expired_lot = InventoryItem(
                id="inv-scallion-expired",
                family_id=self.family.id,
                target_type=InventoryTargetType.INGREDIENT.value,
                ingredient_id=scallion.id,
                quantity=Decimal("500"),
                consumed_quantity=Decimal("0"),
                disposed_quantity=Decimal("0"),
                unit="g",
                purchase_date=today - timedelta(days=10),
                expiry_date=today - timedelta(days=1),
                storage_location="冷藏",
                status=InventoryStatus.FRESH,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            salt_state = IngredientInventoryState(
                id="state-salt",
                family_id=self.family.id,
                ingredient_id=salt.id,
                availability_level=InventoryAvailabilityLevel.SUFFICIENT,
                inventory_status=InventoryStatus.FRESH,
                storage_location="常温",
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            oil_state_absent = IngredientInventoryState(
                id="state-oil",
                family_id=self.family.id,
                ingredient_id=oil.id,
                availability_level=InventoryAvailabilityLevel.ABSENT,
                inventory_status=InventoryStatus.FRESH,
                storage_location="常温",
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([scallion, salt, oil, scallion_lot, expired_lot, salt_state, oil_state_absent])
            db.commit()

        created = self.client.post(
            "/api/recipes",
            json={
                "title": "葱油拌面",
                "servings": 2,
                "prep_minutes": 15,
                "difficulty": "easy",
                "ingredient_items": [
                    {"ingredient_id": "ing-scallion", "ingredient_name": "小葱", "quantity": 100, "unit": "g", "note": "爆香"},
                    {"ingredient_id": "ing-scallion", "ingredient_name": "小葱", "quantity": 50, "unit": "g", "note": "撒面"},
                    {"ingredient_id": "ing-salt", "ingredient_name": "食盐", "quantity": 2, "unit": "g", "note": "调味"},
                    {"ingredient_id": "ing-oil", "ingredient_name": "香油", "quantity": 5, "unit": "ml", "note": "淋香"},
                ],
                "steps": [{"title": "拌面", "text": "热油泼葱花拌匀"}],
                "tips": "",
                "scene_tags": ["快手"],
                "media_ids": [],
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        created_body = created.json()
        row_ids = [item["id"] for item in created_body["ingredient_items"]]
        self.assertIsNotNone(created_body["availability"])
        self.assertEqual(created_body["availability"]["availability"], "partial")
        self.assertEqual(created_body["availability"]["ready_count"], 2)
        self.assertEqual(created_body["availability"]["total_count"], 4)

        # Row 1 (100g) is reserved from 120g; ONLY row 2 (50g, missing 30g) and absent oil are short!
        shortages = created_body["availability"]["shortages"]
        self.assertEqual(len(shortages), 2)
        shortage_by_row = {item["recipe_ingredient_id"]: item for item in shortages}
        self.assertNotIn(row_ids[0], shortage_by_row)
        self.assertIn(row_ids[1], shortage_by_row)
        self.assertAlmostEqual(shortage_by_row[row_ids[1]]["available_quantity"], 20.0, places=2)
        self.assertAlmostEqual(shortage_by_row[row_ids[1]]["missing_quantity"], 30.0, places=2)
        self.assertEqual(shortage_by_row[row_ids[1]]["shortage_type"], "quantity")
        self.assertIn(row_ids[3], shortage_by_row)
        self.assertEqual(shortage_by_row[row_ids[3]]["shortage_type"], "presence")

        # GET /api/recipes returns the exact same server availability snapshot.
        listed = self.client.get("/api/recipes")
        self.assertEqual(listed.status_code, 200, listed.text)
        listed_recipe = next(item for item in listed.json() if item["id"] == created_body["id"])
        self.assertEqual(listed_recipe["availability"], created_body["availability"])

        # GET /api/recipes/discovery also embeds availability on each serialized recipe.
        discovery = self.client.get("/api/recipes/discovery")
        self.assertEqual(discovery.status_code, 200, discovery.text)
        disc_recipes = discovery.json()["missing"]["recipes"]
        disc_match = next(item for item in disc_recipes if item["id"] == created_body["id"])
        self.assertEqual(disc_match["availability"], created_body["availability"])

        # Archiving omits availability (returns None) cleanly on include_archived=true.
        archived = self.client.post(
            f"/api/recipes/{created_body['id']}/archive",
            json={"expected_row_version": created_body["row_version"]},
        )
        self.assertEqual(archived.status_code, 200, archived.text)
        self.assertIsNone(archived.json()["availability"])

        listed_archived = self.client.get("/api/recipes?include_archived=true")
        self.assertEqual(listed_archived.status_code, 200, listed_archived.text)
        archived_row = next(item for item in listed_archived.json() if item["id"] == created_body["id"])
        self.assertIsNone(archived_row["availability"])

    def test_build_availability_map_uses_constant_query_count_without_n_plus_1(self) -> None:
        today = today_for_family(self.family.id)
        with self.SessionLocal() as db:
            tracked = Ingredient(
                id="ing-batch-tracked",
                family_id=self.family.id,
                name="番茄",
                category="蔬菜",
                default_unit="个",
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                unit_conversions=[],
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            presence = Ingredient(
                id="ing-batch-presence",
                family_id=self.family.id,
                name="白糖",
                category="调料",
                default_unit="g",
                default_storage="常温",
                default_expiry_mode=IngredientExpiryMode.NONE,
                unit_conversions=[],
                quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([tracked, presence])
            for idx in range(12):
                recipe = Recipe(
                    id=f"rec-batch-{idx}",
                    family_id=self.family.id,
                    title=f"批量菜谱 {idx}",
                    servings=2,
                    prep_minutes=15,
                    difficulty=Difficulty.EASY,
                    tips="",
                    scene_tags=[],
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(recipe)
                db.add_all(
                    [
                        RecipeIngredient(
                            id=f"ri-batch-{idx}-a",
                            recipe_id=recipe.id,
                            ingredient_id=tracked.id,
                            ingredient_name="番茄",
                            quantity=Decimal("2"),
                            unit="个",
                            note="",
                            sort_order=0,
                        ),
                        RecipeIngredient(
                            id=f"ri-batch-{idx}-b",
                            recipe_id=recipe.id,
                            ingredient_id=presence.id,
                            ingredient_name="白糖",
                            quantity=Decimal("5"),
                            unit="g",
                            note="",
                            sort_order=1,
                        ),
                    ]
                )
            db.commit()

        def count_availability_queries(recipe_count: int) -> int:
            with self.SessionLocal() as db:
                recipes = load_recipes_for_family(db, self.family.id)[:recipe_count]
                executed: list[str] = []

                def on_execute(_conn, _cursor, statement, _params, _context, _executemany):
                    executed.append(statement)

                event.listen(db.get_bind(), "before_cursor_execute", on_execute)
                try:
                    result = build_availability_map(
                        db,
                        family_id=self.family.id,
                        recipes=recipes,
                        today=today,
                    )
                finally:
                    event.remove(db.get_bind(), "before_cursor_execute", on_execute)
                self.assertEqual(len(result), recipe_count)
                return len(executed)

        one_recipe_queries = count_availability_queries(1)
        twelve_recipes_queries = count_availability_queries(12)
        self.assertEqual(one_recipe_queries, twelve_recipes_queries)
        self.assertLessEqual(twelve_recipes_queries, 3)
