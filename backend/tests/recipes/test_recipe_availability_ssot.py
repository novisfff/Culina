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
    Family,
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

        # PATCH /api/recipes/{id} recomputes and embeds updated server availability.
        patched = self.client.patch(
            f"/api/recipes/{created_body['id']}",
            json={
                "title": "葱油拌面（精简版）",
                "servings": 2,
                "prep_minutes": 15,
                "difficulty": "easy",
                "ingredient_items": [
                    {"ingredient_id": "ing-scallion", "ingredient_name": "小葱", "quantity": 100, "unit": "g", "note": "爆香"},
                    {"ingredient_id": "ing-salt", "ingredient_name": "食盐", "quantity": 2, "unit": "g", "note": "调味"},
                ],
                "steps": [{"title": "拌面", "text": "热油泼葱花拌匀"}],
                "tips": "",
                "scene_tags": ["快手"],
                "media_ids": [],
                "expected_row_version": created_body["row_version"],
            },
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        patched_body = patched.json()
        self.assertIsNotNone(patched_body["availability"])
        self.assertEqual(patched_body["availability"]["availability"], "ready")
        self.assertEqual(patched_body["availability"]["ready_count"], 2)
        self.assertEqual(patched_body["availability"]["total_count"], 2)
        self.assertEqual(patched_body["availability"]["shortages"], [])

        # Archiving omits availability (returns None) cleanly on include_archived=true.
        archived = self.client.post(
            f"/api/recipes/{created_body['id']}/archive",
            json={"expected_row_version": patched_body["row_version"]},
        )
        self.assertEqual(archived.status_code, 200, archived.text)
        self.assertIsNone(archived.json()["availability"])

        listed_archived = self.client.get("/api/recipes?include_archived=true")
        self.assertEqual(listed_archived.status_code, 200, listed_archived.text)
        archived_row = next(item for item in listed_archived.json() if item["id"] == created_body["id"])
        self.assertIsNone(archived_row["availability"])

        # Restoring recomputes and embeds server availability again.
        restored = self.client.post(
            f"/api/recipes/{created_body['id']}/restore",
            json={"expected_row_version": archived.json()["row_version"]},
        )
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertIsNotNone(restored.json()["availability"])
        self.assertEqual(restored.json()["availability"]["availability"], "ready")

    def test_unit_conversion_error_degrades_only_affected_recipe_on_list_and_discovery(self) -> None:
        today = today_for_family(self.family.id)
        with self.SessionLocal() as db:
            # Start as not_track_quantity so recipe can use '把', then switch to track_quantity with incompatible default_unit 'g'.
            cilantro = Ingredient(
                id="ing-cilantro-mismatch",
                family_id=self.family.id,
                name="香菜",
                category="蔬菜",
                default_unit="g",
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                unit_conversions=[],
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            tomato = Ingredient(
                id="ing-tomato-ok",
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
            tomato_lot = InventoryItem(
                id="inv-tomato-ok",
                family_id=self.family.id,
                target_type=InventoryTargetType.INGREDIENT.value,
                ingredient_id=tomato.id,
                quantity=Decimal("4"),
                consumed_quantity=Decimal("0"),
                disposed_quantity=Decimal("0"),
                unit="个",
                purchase_date=today,
                expiry_date=today + timedelta(days=5),
                storage_location="冷藏",
                status=InventoryStatus.FRESH,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            broken_recipe = Recipe(
                id="rec-broken-unit",
                family_id=self.family.id,
                title="凉拌香菜",
                servings=2,
                prep_minutes=10,
                difficulty=Difficulty.EASY,
                tips="",
                scene_tags=[],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            healthy_recipe = Recipe(
                id="rec-healthy-tomato",
                family_id=self.family.id,
                title="糖拌番茄",
                servings=2,
                prep_minutes=5,
                difficulty=Difficulty.EASY,
                tips="",
                scene_tags=[],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([cilantro, tomato, tomato_lot, broken_recipe, healthy_recipe])
            db.add_all(
                [
                    RecipeIngredient(
                        id="ri-broken-1",
                        recipe_id=broken_recipe.id,
                        ingredient_id=cilantro.id,
                        ingredient_name="香菜",
                        quantity=Decimal("1"),
                        unit="把",
                        note="",
                        sort_order=0,
                    ),
                    RecipeIngredient(
                        id="ri-healthy-1",
                        recipe_id=healthy_recipe.id,
                        ingredient_id=tomato.id,
                        ingredient_name="番茄",
                        quantity=Decimal("2"),
                        unit="个",
                        note="",
                        sort_order=0,
                    ),
                ]
            )
            db.commit()

        listed = self.client.get("/api/recipes")
        self.assertEqual(listed.status_code, 200, listed.text)
        by_id = {item["id"]: item for item in listed.json()}
        self.assertIsNone(by_id["rec-broken-unit"]["availability"])
        self.assertIsNotNone(by_id["rec-healthy-tomato"]["availability"])
        self.assertEqual(by_id["rec-healthy-tomato"]["availability"]["availability"], "ready")

        sorted_list = self.client.get("/api/recipes?sort=availability")
        self.assertEqual(sorted_list.status_code, 200, sorted_list.text)
        self.assertEqual(len(sorted_list.json()), 2)

        discovery = self.client.get("/api/recipes/discovery")
        self.assertEqual(discovery.status_code, 200, discovery.text)
        ready_ids = [item["id"] for item in discovery.json()["ready"]["recipes"]]
        missing_ids = [item["id"] for item in discovery.json()["missing"]["recipes"]]
        self.assertIn("rec-healthy-tomato", ready_ids)
        self.assertIn("rec-broken-unit", missing_ids)

    def test_build_availability_map_enforces_family_isolation(self) -> None:
        today = today_for_family(self.family.id)
        with self.SessionLocal() as db:
            other_family = Family(id="fam-other-isolation", name="Other Kitchen", motto="", location="")
            egg_a = Ingredient(
                id="ing-egg-a",
                family_id=self.family.id,
                name="鸡蛋",
                category="蛋奶",
                default_unit="个",
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                unit_conversions=[],
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            # Foreign family inventory pointing at the same ingredient_id must never count for family A.
            foreign_lot = InventoryItem(
                id="inv-foreign-egg",
                family_id=other_family.id,
                target_type=InventoryTargetType.INGREDIENT.value,
                ingredient_id=egg_a.id,
                quantity=Decimal("10"),
                consumed_quantity=Decimal("0"),
                disposed_quantity=Decimal("0"),
                unit="个",
                purchase_date=today,
                expiry_date=today + timedelta(days=5),
                storage_location="冷藏",
                status=InventoryStatus.FRESH,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            recipe_a = Recipe(
                id="rec-family-a",
                family_id=self.family.id,
                title="水煮蛋",
                servings=1,
                prep_minutes=10,
                difficulty=Difficulty.EASY,
                tips="",
                scene_tags=[],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([other_family, egg_a, foreign_lot, recipe_a])
            db.add(
                RecipeIngredient(
                    id="ri-family-a-egg",
                    recipe_id=recipe_a.id,
                    ingredient_id=egg_a.id,
                    ingredient_name="鸡蛋",
                    quantity=Decimal("2"),
                    unit="个",
                    note="",
                    sort_order=0,
                )
            )
            db.commit()

            recipes = load_recipes_for_family(db, self.family.id)
            availability = build_availability_map(db, family_id=self.family.id, recipes=recipes, today=today)
            self.assertEqual(availability[recipe_a.id]["availability"], "missing")
            self.assertEqual(availability[recipe_a.id]["ready_count"], 0)
            self.assertEqual(len(availability[recipe_a.id]["shortages"]), 1)
            self.assertAlmostEqual(availability[recipe_a.id]["shortages"][0]["available_quantity"], 0.0, places=2)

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
