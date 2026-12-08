from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.services.ai_contracts.errors import ToolExecutionError
from app.ai.tools.base import ToolContext
from app.ai.tools.executor import ToolExecutor
from app.ai.tools.registry import build_workspace_tool_registry
from app.core.enums import (
    AIConversationVisibility,
    AiMode,
    Difficulty,
    FoodType,
    IngredientExpiryMode,
    InventoryStatus,
    MealType,
)
from app.models.domain import (
    AIConversation,
    Family,
    Food,
    FoodPlanItem,
    Ingredient,
    InventoryItem,
    MealLog,
    MealLogFood,
    Recipe,
    RecipeIngredient,
    ShoppingListItem,
    User,
)
from app.services.clock import today_for_family
from tests.ai_infra._support import AIAgentInfraTestCase


class BatchAndSnapshotToolsTestCase(AIAgentInfraTestCase):
    def _executor(self, db, *, conversation_id: str = "conv-batch", user_id: str | None = None) -> ToolExecutor:
        return ToolExecutor(
            build_workspace_tool_registry(),
            ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=user_id or self.user.id,
                conversation_id=conversation_id,
                run_id="run-batch-tools",
            ),
        )

    def test_kitchen_read_planning_snapshot_returns_composite_context_with_audience_and_family_isolation(self) -> None:
        today = today_for_family(self.family.id)
        with self.SessionLocal() as db:
            family = db.get(Family, self.family.id)
            assert family is not None
            family.food_preferences = ["清淡", "快手"]
            family.food_avoidances = ["花生"]

            # Other family data must never leak into snapshot
            other_family = Family(id="family-other-snap", name="隔壁家庭", food_preferences=["重辣"])
            other_user = User(id="user-other-snap", username="other_snap", display_name="邻居")
            db.add_all([other_family, other_user])
            db.flush()

            egg = self._add_egg_ingredient(db)
            tomato = Ingredient(
                id="ing-snap-tomato",
                family_id=self.family.id,
                name="番茄",
                category="蔬菜",
                default_unit="个",
                unit_conversions=[],
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                default_expiry_days=5,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            foreign_ing = Ingredient(
                id="ing-other-secret",
                family_id=other_family.id,
                name="机密松露",
                category="蔬菜",
                default_unit="克",
                unit_conversions=[],
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                notes="",
                created_by=other_user.id,
                updated_by=other_user.id,
            )
            db.add_all([tomato, foreign_ing])
            db.flush()

            db.add_all(
                [
                    InventoryItem(
                        id="inv-snap-tomato-exp",
                        family_id=self.family.id,
                        ingredient_id=tomato.id,
                        quantity=Decimal("3"),
                        unit="个",
                        status=InventoryStatus.EXPIRING,
                        purchase_date=today - timedelta(days=2),
                        expiry_date=today + timedelta(days=2),
                        low_stock_threshold=Decimal("1"),
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    ),
                    InventoryItem(
                        id="inv-snap-egg-low",
                        family_id=self.family.id,
                        ingredient_id=egg.id,
                        quantity=Decimal("2"),
                        unit="个",
                        status=InventoryStatus.FRESH,
                        purchase_date=today - timedelta(days=1),
                        expiry_date=today + timedelta(days=12),
                        low_stock_threshold=Decimal("4"),
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    ),
                    InventoryItem(
                        id="inv-other-secret",
                        family_id=other_family.id,
                        ingredient_id=foreign_ing.id,
                        quantity=Decimal("50"),
                        unit="克",
                        status=InventoryStatus.EXPIRING,
                        purchase_date=today,
                        expiry_date=today + timedelta(days=1),
                        created_by=other_user.id,
                        updated_by=other_user.id,
                    ),
                ]
            )

            food = Food(
                id="food-snap-egg-tomato",
                family_id=self.family.id,
                name="番茄炒蛋",
                type=FoodType.SELF_MADE,
                category="家常菜",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(food)
            db.flush()

            meal_log = MealLog(
                id="log-snap-1",
                family_id=self.family.id,
                date=today - timedelta(days=1),
                meal_type=MealType.DINNER,
                notes="昨晚吃得很清爽",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(meal_log)
            db.flush()
            db.add(
                MealLogFood(
                    id="log-food-snap-1",
                    meal_log_id=meal_log.id,
                    food_id=food.id,
                    servings=Decimal("1"),
                    rating=Decimal("5.0"),
                )
            )
            db.add(
                FoodPlanItem(
                    id="plan-snap-1",
                    family_id=self.family.id,
                    plan_date=today + timedelta(days=1),
                    meal_type=MealType.DINNER,
                    food_id=food.id,
                    status="planned",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            db.add_all(
                [
                    ShoppingListItem(
                        id="shop-snap-1",
                        family_id=self.family.id,
                        ingredient_id=egg.id,
                        title="鸡蛋",
                        quantity=Decimal("10"),
                        unit="个",
                        done=False,
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    ),
                    ShoppingListItem(
                        id="shop-other-secret",
                        family_id=other_family.id,
                        title="邻居秘密采购",
                        quantity=Decimal("1"),
                        unit="份",
                        done=False,
                        created_by=other_user.id,
                        updated_by=other_user.id,
                    ),
                ]
            )

            family_conv = AIConversation(
                id="conv-family-public",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                mode=AiMode.RECOMMENDATION,
                prompt="今晚吃什么",
                response="",
                title="全家公开会话",
                visibility=AIConversationVisibility.FAMILY,
                created_by=self.user.id,
            )
            private_conv = AIConversation(
                id="conv-member-private",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                mode=AiMode.RECOMMENDATION,
                prompt="今晚吃什么",
                response="",
                title="个人私有会话",
                visibility=AIConversationVisibility.PRIVATE,
                created_by=self.user.id,
            )
            db.add_all([family_conv, private_conv])
            db.commit()

            public_out = self._executor(db, conversation_id=family_conv.id).call("kitchen.read_planning_snapshot", {})
            self.assertEqual(public_out["audienceScope"], "family")
            self.assertEqual(public_out["today"], today.isoformat())
            self.assertEqual(public_out["family"]["preferences"], ["清淡", "快手"])
            self.assertEqual(public_out["family"]["avoidances"], ["花生"])
            self.assertGreaterEqual(public_out["inventory"]["expiringCount"], 1)
            self.assertGreaterEqual(public_out["inventory"]["lowStockCount"], 1)
            self.assertEqual(len(public_out["recentMeals"]), 1)
            self.assertEqual(public_out["recentMeals"][0]["foods"][0]["foodName"], "番茄炒蛋")
            self.assertEqual(len(public_out["upcomingPlans"]), 1)
            self.assertEqual(public_out["upcomingPlans"][0]["title"], "番茄炒蛋")
            self.assertEqual(public_out["pendingShopping"]["pendingCount"], 1)
            self.assertEqual(public_out["pendingShopping"]["items"][0]["title"], "鸡蛋")
            self.assertNotIn("card", public_out)
            serialized = str(public_out)
            self.assertNotIn("机密松露", serialized)
            self.assertNotIn("邻居秘密采购", serialized)

            private_out = self._executor(db, conversation_id=private_conv.id).call("kitchen.read_planning_snapshot", {})
            self.assertEqual(private_out["audienceScope"], "private")

            # Another member viewing or missing conversation fails closed to "family"
            other_member_out = self._executor(
                db, conversation_id=private_conv.id, user_id="someone-else"
            ).call("kitchen.read_planning_snapshot", {})
            self.assertEqual(other_member_out["audienceScope"], "family")

            missing_conv_out = self._executor(db, conversation_id="conv-does-not-exist").call(
                "kitchen.read_planning_snapshot", {}
            )
            self.assertEqual(missing_conv_out["audienceScope"], "family")

    def test_recipe_batch_preview_cook_ranks_expiring_and_enforces_family_scope(self) -> None:
        today = today_for_family(self.family.id)
        with self.SessionLocal() as db:
            other_family = Family(id="family-other-recipe", name="其他家庭")
            other_user = User(id="user-other-recipe", username="other_rec", display_name="其他用户")
            db.add_all([other_family, other_user])
            db.flush()

            egg = self._add_egg_ingredient(db)
            spinach = Ingredient(
                id="ing-batch-spinach",
                family_id=self.family.id,
                name="菠菜",
                category="蔬菜",
                default_unit="克",
                unit_conversions=[],
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                default_expiry_days=3,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            beef = Ingredient(
                id="ing-batch-beef",
                family_id=self.family.id,
                name="牛腩",
                category="肉类",
                default_unit="克",
                unit_conversions=[],
                default_storage="冷冻",
                default_expiry_mode=IngredientExpiryMode.NONE,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([spinach, beef])
            db.flush()

            # Spinach expires tomorrow (high priority); eggs expire in 15 days; beef is out of stock
            db.add_all(
                [
                    InventoryItem(
                        id="inv-batch-spinach",
                        family_id=self.family.id,
                        ingredient_id=spinach.id,
                        quantity=Decimal("400"),
                        unit="克",
                        status=InventoryStatus.EXPIRING,
                        purchase_date=today - timedelta(days=2),
                        expiry_date=today + timedelta(days=1),
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    ),
                    InventoryItem(
                        id="inv-batch-egg",
                        family_id=self.family.id,
                        ingredient_id=egg.id,
                        quantity=Decimal("10"),
                        unit="个",
                        status=InventoryStatus.FRESH,
                        purchase_date=today,
                        expiry_date=today + timedelta(days=15),
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    ),
                ]
            )

            rec_spinach = Recipe(
                id="rec-spinach-egg",
                family_id=self.family.id,
                title="菠菜炒蛋",
                servings=2,
                prep_minutes=10,
                difficulty=Difficulty.EASY,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            rec_egg_only = Recipe(
                id="rec-steamed-egg",
                family_id=self.family.id,
                title="蒸水蛋",
                servings=2,
                prep_minutes=15,
                difficulty=Difficulty.EASY,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            rec_beef = Recipe(
                id="rec-braised-beef",
                family_id=self.family.id,
                title="红烧牛腩",
                servings=2,
                prep_minutes=60,
                difficulty=Difficulty.MEDIUM,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            rec_foreign = Recipe(
                id="rec-foreign-secret",
                family_id=other_family.id,
                title="别人家私房菜",
                servings=2,
                prep_minutes=20,
                difficulty=Difficulty.EASY,
                created_by=other_user.id,
                updated_by=other_user.id,
            )
            db.add_all([rec_spinach, rec_egg_only, rec_beef, rec_foreign])
            db.flush()
            db.add_all(
                [
                    RecipeIngredient(
                        id="ri-1",
                        recipe_id=rec_spinach.id,
                        ingredient_id=spinach.id,
                        ingredient_name="菠菜",
                        quantity=Decimal("200"),
                        unit="克",
                        sort_order=1,
                    ),
                    RecipeIngredient(
                        id="ri-2",
                        recipe_id=rec_spinach.id,
                        ingredient_id=egg.id,
                        ingredient_name="鸡蛋",
                        quantity=Decimal("2"),
                        unit="个",
                        sort_order=2,
                    ),
                    RecipeIngredient(
                        id="ri-3",
                        recipe_id=rec_egg_only.id,
                        ingredient_id=egg.id,
                        ingredient_name="鸡蛋",
                        quantity=Decimal("2"),
                        unit="个",
                        sort_order=1,
                    ),
                    RecipeIngredient(
                        id="ri-4",
                        recipe_id=rec_beef.id,
                        ingredient_id=beef.id,
                        ingredient_name="牛腩",
                        quantity=Decimal("500"),
                        unit="克",
                        sort_order=1,
                    ),
                ]
            )
            db.commit()

            executor = self._executor(db)
            out = executor.call(
                "recipe.batch_preview_cook",
                {
                    "items": [
                        {"recipeId": rec_beef.id},
                        {"recipeId": rec_egg_only.id},
                        {"recipeId": rec_spinach.id, "servings": 4},
                        {"recipeId": "rec-missing-id"},
                    ],
                },
            )
            self.assertEqual(out["count"], 3)
            self.assertEqual(out["missingRecipeIds"], ["rec-missing-id"])
            # Spinach (canCookNow + expiring priority) ranks #1, steamed egg #2, beef (shortage) #3
            self.assertEqual(
                out["rankedRecipeIds"],
                [rec_spinach.id, rec_egg_only.id, rec_beef.id],
            )
            top = out["items"][0]
            self.assertTrue(top["canCookNow"])
            self.assertEqual(top["servings"], 4.0)
            self.assertGreater(top["expiringPriorityScore"], 0)
            self.assertEqual(top["expiringMatchCount"], 1)

            beef_row = out["items"][2]
            self.assertFalse(beef_row["canCookNow"])
            self.assertEqual(beef_row["shortageCount"], 1)
            self.assertEqual(beef_row["shortages"][0]["ingredientName"], "牛腩")

            # Cross-family recipe ID must raise family_scope_violation
            with pytest.raises(ToolExecutionError) as exc_info:
                executor.call(
                    "recipe.batch_preview_cook",
                    {"items": [{"recipeId": rec_egg_only.id}, {"recipeId": rec_foreign.id}]},
                )
            self.assertEqual(exc_info.value.code, "family_scope_violation")

            # > 20 items must be rejected by schema validation
            with pytest.raises(ToolExecutionError):
                executor.call(
                    "recipe.batch_preview_cook",
                    {"items": [{"recipeId": f"rec-{idx}"} for idx in range(21)]},
                )

    def test_ingredient_and_food_batch_resolve_handle_exact_semantic_missing_and_family_isolation(self) -> None:
        with self.SessionLocal() as db:
            other_family = Family(id="family-other-res", name="其他家庭")
            other_user = User(id="user-other-res", username="other_res", display_name="其他用户")
            db.add_all([other_family, other_user])
            db.flush()

            egg = self._add_egg_ingredient(db)
            foreign_ing = Ingredient(
                id="ing-other-family-res",
                family_id=other_family.id,
                name="黑松露",
                category="蔬菜",
                default_unit="克",
                unit_conversions=[],
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                notes="",
                created_by=other_user.id,
                updated_by=other_user.id,
            )
            takeout_food = Food(
                id="food-res-pasta",
                family_id=self.family.id,
                name="番茄肉酱意面",
                type=FoodType.TAKEOUT,
                category="主食",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            milk_food = Food(
                id="food-res-milk",
                family_id=self.family.id,
                name="盒装牛奶",
                type=FoodType.PACKAGED,
                category="饮品",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            foreign_food = Food(
                id="food-other-family-res",
                family_id=other_family.id,
                name="邻居奶茶",
                type=FoodType.TAKEOUT,
                category="饮品",
                created_by=other_user.id,
                updated_by=other_user.id,
            )
            db.add_all([foreign_ing, takeout_food, milk_food, foreign_food])
            db.commit()

            def fake_hybrid_search(_db, *, query, scopes, **_kwargs):
                if "ingredient" in scopes and query == "土鸡蛋":
                    return SimpleNamespace(
                        items=[
                            SimpleNamespace(
                                entity_type="ingredient",
                                entity_id=egg.id,
                                match_reason=["语义匹配"],
                            )
                        ]
                    )
                if "food" in scopes and query == "意面":
                    return SimpleNamespace(
                        items=[
                            SimpleNamespace(
                                entity_type="food",
                                entity_id=takeout_food.id,
                                match_reason=["语义匹配"],
                            )
                        ]
                    )
                return SimpleNamespace(items=[])

            executor = self._executor(db)
            with patch("app.ai.tools.catalog.resolution.hybrid_search", side_effect=fake_hybrid_search):
                ing_out = executor.call(
                    "catalog.resolve",
                    {"kind": "ingredient", "names": ["鸡蛋", "土鸡蛋", "黑松露"]},
                )
                self.assertEqual(ing_out["exactCount"], 1)
                self.assertEqual(ing_out["missingNames"], ["黑松露"])
                self.assertEqual(ing_out["results"][0]["status"], "exact")
                self.assertEqual(ing_out["results"][0]["candidates"][0]["id"], egg.id)
                self.assertEqual(ing_out["results"][1]["status"], "candidate")
                self.assertEqual(ing_out["results"][2]["status"], "missing")

                food_out = executor.call(
                    "catalog.resolve",
                    {"kind": "food", "names": ["番茄肉酱意面", "意面", "邻居奶茶"]},
                )
                self.assertEqual(food_out["exactCount"], 1)
                self.assertEqual(food_out["missingNames"], ["邻居奶茶"])
                self.assertEqual(food_out["results"][0]["status"], "exact")
                self.assertEqual(food_out["results"][0]["candidates"][0]["foodType"], "takeout")
                self.assertEqual(food_out["results"][1]["status"], "candidate")
                self.assertEqual(food_out["results"][2]["status"], "missing")

                # foodTypes filter narrows results cleanly
                filtered_out = executor.call(
                    "catalog.resolve",
                    {"kind": "food", "names": ["番茄肉酱意面", "盒装牛奶"], "foodTypes": ["packaged"]},
                )
                self.assertEqual(filtered_out["exactCount"], 1)
                self.assertEqual(filtered_out["missingNames"], ["番茄肉酱意面"])
                self.assertEqual(filtered_out["results"][1]["candidates"][0]["id"], milk_food.id)

    def test_batch_resolve_duplicate_exact_limit_one_stays_ambiguous_binds_str_and_widens_search(self) -> None:
        from sqlalchemy import event

        with self.SessionLocal() as db:
            yogurt_a = Food(
                id="food-dup-yogurt-a",
                family_id=self.family.id,
                name="原味酸奶",
                type=FoodType.PACKAGED,
                category="乳品",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            yogurt_b = Food(
                id="food-dup-yogurt-b",
                family_id=self.family.id,
                name="原味酸奶",
                type=FoodType.READY_MADE,
                category="乳品",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            packaged_drink = Food(
                id="food-sem-drink",
                family_id=self.family.id,
                name="燕麦奶盒装",
                type=FoodType.PACKAGED,
                category="饮品",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([yogurt_a, yogurt_b, packaged_drink])
            db.commit()

            observed_params: list[object] = []

            def _record_params(_conn, _cursor, _statement, parameters, _context, _executemany):
                if isinstance(parameters, dict):
                    observed_params.extend(parameters.values())
                elif isinstance(parameters, (list, tuple)):
                    observed_params.extend(parameters)

            search_calls: list[dict[str, object]] = []

            def fake_search(_db, *, query, scopes, limit, **_kwargs):
                search_calls.append({"query": query, "scopes": scopes, "limit": limit})
                return SimpleNamespace(
                    items=[
                        SimpleNamespace(
                            entity_type="food",
                            entity_id=packaged_drink.id,
                            match_reason=["语义匹配"],
                        )
                    ]
                )

            engine = db.get_bind()
            event.listen(engine, "before_cursor_execute", _record_params)
            try:
                executor = self._executor(db)
                with patch("app.ai.tools.catalog.resolution.hybrid_search", side_effect=fake_search):
                    # Duplicate exact matches MUST report 'ambiguous' even when limitPerItem=1
                    dup_out = executor.call(
                        "catalog.resolve",
                        {"kind": "food", "names": ["原味酸奶"], "limitPerItem": 1},
                    )
                    self.assertEqual(dup_out["exactCount"], 0)
                    self.assertEqual(dup_out["ambiguousNames"], ["原味酸奶"])
                    self.assertEqual(dup_out["results"][0]["status"], "ambiguous")
                    self.assertEqual(len(dup_out["results"][0]["candidates"]), 1)

                    # foodTypes filter binds plain str values (PyMySQL safe), widens search_limit, and dedupes repeated queries
                    filtered_out = executor.call(
                        "catalog.resolve",
                        {"kind": "food", "names": ["燕麦饮品", "燕麦饮品"], "foodTypes": ["packaged"], "limitPerItem": 1},
                    )
                    self.assertEqual(filtered_out["results"][0]["status"], "candidate")
                    self.assertEqual(filtered_out["results"][0]["candidates"][0]["id"], packaged_drink.id)
                    self.assertEqual(len(search_calls), 1)
                    self.assertGreaterEqual(int(search_calls[0]["limit"]), 20)
            finally:
                event.remove(engine, "before_cursor_execute", _record_params)

            # None of the SQL bound params may be a FoodType enum instance (must be exact `str`)
            self.assertFalse(any(isinstance(param, FoodType) for param in observed_params))
            self.assertIn("packaged", observed_params)

    def test_recipe_batch_preview_cook_avoids_n_plus_1_and_handles_unit_conversion_error(self) -> None:
        from sqlalchemy import event

        today = today_for_family(self.family.id)
        with self.SessionLocal() as db:
            egg = self._add_egg_ingredient(db)
            db.add(
                InventoryItem(
                    id="inv-batch-n1-egg",
                    family_id=self.family.id,
                    ingredient_id=egg.id,
                    quantity=Decimal("20"),
                    unit="个",
                    status=InventoryStatus.FRESH,
                    purchase_date=today,
                    expiry_date=today + timedelta(days=10),
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            recipe_ids: list[str] = []
            for idx in range(6):
                rec = Recipe(
                    id=f"rec-batch-n1-{idx}",
                    family_id=self.family.id,
                    title=f"鸡蛋菜谱{idx}",
                    servings=2,
                    prep_minutes=10,
                    difficulty=Difficulty.EASY,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(rec)
                db.flush()
                db.add(
                    RecipeIngredient(
                        id=f"ri-batch-n1-{idx}",
                        recipe_id=rec.id,
                        ingredient_id=egg.id,
                        ingredient_name="鸡蛋",
                        quantity=Decimal("2"),
                        unit="个",
                        sort_order=1,
                    )
                )
                recipe_ids.append(rec.id)

            bad_unit_rec = Recipe(
                id="rec-batch-bad-unit",
                family_id=self.family.id,
                title="单位不兼容菜谱",
                servings=2,
                prep_minutes=10,
                difficulty=Difficulty.EASY,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(bad_unit_rec)
            db.flush()
            db.add(
                RecipeIngredient(
                    id="ri-batch-bad-unit",
                    recipe_id=bad_unit_rec.id,
                    ingredient_id=egg.id,
                    ingredient_name="鸡蛋",
                    quantity=Decimal("100"),
                    unit="毫升",
                    sort_order=1,
                )
            )
            recipe_ids.append(bad_unit_rec.id)
            db.commit()

            query_count = 0

            def _count_queries(*_args):
                nonlocal query_count
                query_count += 1

            engine = db.get_bind()
            event.listen(engine, "before_cursor_execute", _count_queries)
            try:
                out = self._executor(db).call(
                    "recipe.batch_preview_cook",
                    {"items": [{"recipeId": rid} for rid in recipe_ids]},
                )
            finally:
                event.remove(engine, "before_cursor_execute", _count_queries)

            self.assertEqual(out["count"], 7)
            # Preloading eliminates N+1 queries (well under 10 SQL statements for 7 recipes)
            self.assertLessEqual(query_count, 8)
            bad_item = next(item for item in out["items"] if item["recipeId"] == bad_unit_rec.id)
            self.assertFalse(bad_item["canCookNow"])
            self.assertIn("conversionError", bad_item)
            self.assertEqual(out["rankedRecipeIds"][-1], bad_unit_rec.id)

    def test_kitchen_planning_snapshot_filters_cross_family_food_relations_and_sorts_by_title(self) -> None:
        today = today_for_family(self.family.id)
        with self.SessionLocal() as db:
            other_family = Family(id="family-other-rel", name="隔壁")
            other_user = User(id="user-other-rel", username="other_rel", display_name="隔壁")
            db.add_all([other_family, other_user])
            db.flush()

            foreign_food = Food(
                id="food-foreign-rel",
                family_id=other_family.id,
                name="隔壁绝密菜品",
                type=FoodType.SELF_MADE,
                category="家常菜",
                created_by=other_user.id,
                updated_by=other_user.id,
            )
            ing_a = Ingredient(
                id="ing-sort-z",
                family_id=self.family.id,
                name="A白菜",
                category="蔬菜",
                default_unit="棵",
                unit_conversions=[],
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            ing_b = Ingredient(
                id="ing-sort-a",
                family_id=self.family.id,
                name="B芹菜",
                category="蔬菜",
                default_unit="把",
                unit_conversions=[],
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([foreign_food, ing_a, ing_b])
            db.flush()

            # Deliberately give ing_b a lexicographically smaller ID so sorting by title (not id) decides order
            db.add_all(
                [
                    InventoryItem(
                        id="inv-sort-z",
                        family_id=self.family.id,
                        ingredient_id=ing_a.id,
                        quantity=Decimal("1"),
                        unit="棵",
                        status=InventoryStatus.EXPIRING,
                        purchase_date=today,
                        expiry_date=today + timedelta(days=2),
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    ),
                    InventoryItem(
                        id="inv-sort-a",
                        family_id=self.family.id,
                        ingredient_id=ing_b.id,
                        quantity=Decimal("1"),
                        unit="把",
                        status=InventoryStatus.EXPIRING,
                        purchase_date=today,
                        expiry_date=today + timedelta(days=2),
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    ),
                ]
            )
            meal_log = MealLog(
                id="log-cross-rel",
                family_id=self.family.id,
                date=today,
                meal_type=MealType.LUNCH,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(meal_log)
            db.flush()
            db.add(
                MealLogFood(
                    id="mlf-cross-rel",
                    meal_log_id=meal_log.id,
                    food_id=foreign_food.id,
                    servings=Decimal("1"),
                )
            )
            db.add(
                FoodPlanItem(
                    id="plan-cross-rel",
                    family_id=self.family.id,
                    plan_date=today + timedelta(days=1),
                    meal_type=MealType.LUNCH,
                    food_id=foreign_food.id,
                    note="自带便当",
                    status="planned",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            db.commit()

            out = self._executor(db).call("kitchen.read_planning_snapshot", {})
            self.assertNotIn("隔壁绝密菜品", str(out))
            self.assertEqual(out["recentMeals"][0]["foods"], [])
            self.assertEqual(out["upcomingPlans"][0]["title"], "自带便当")
            self.assertIsNone(out["upcomingPlans"][0]["foodId"])
            expiring_names = [item["name"] for item in out["inventory"]["expiringItems"]]
            self.assertIn("A白菜", expiring_names)
            self.assertIn("B芹菜", expiring_names)
            self.assertLess(expiring_names.index("A白菜"), expiring_names.index("B芹菜"))

    def test_round2_guards_cross_family_low_stock_presence_display_status_recipe_repeat_row_and_pagination(self) -> None:
        from app.core.enums import IngredientQuantityTrackingMode, InventoryAvailabilityLevel
        from app.models.domain import IngredientInventoryState

        today = today_for_family(self.family.id)
        with self.SessionLocal() as db:
            other_family = Family(id="family-other-r2", name="隔壁R2")
            other_user = User(id="user-other-r2", username="other_r2", display_name="隔壁R2")
            db.add_all([other_family, other_user])
            db.flush()

            foreign_ing = Ingredient(
                id="ing-foreign-r2",
                family_id=other_family.id,
                name="隔壁绝密海鲜",
                category="海鲜",
                default_unit="克",
                unit_conversions=[],
                default_storage="冷冻",
                default_expiry_mode=IngredientExpiryMode.NONE,
                notes="",
                created_by=other_user.id,
                updated_by=other_user.id,
            )
            presence_ing = Ingredient(
                id="ing-presence-r2",
                family_id=self.family.id,
                name="生抽",
                category="调味品",
                default_unit="瓶",
                unit_conversions=[],
                default_storage="常温",
                default_expiry_mode=IngredientExpiryMode.NONE,
                quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            egg = self._add_egg_ingredient(db)
            db.add_all([foreign_ing, presence_ing])
            db.flush()

            # 1. Cross-family ingredient attached to same-family low-stock batch & shopping item MUST NOT leak
            db.add_all(
                [
                    InventoryItem(
                        id="inv-cross-low-r2",
                        family_id=self.family.id,
                        ingredient_id=foreign_ing.id,
                        quantity=Decimal("1"),
                        unit="克",
                        low_stock_threshold=Decimal("5"),
                        status=InventoryStatus.FRESH,
                        purchase_date=today,
                        expiry_date=today + timedelta(days=20),
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    ),
                    ShoppingListItem(
                        id="shop-cross-r2",
                        family_id=self.family.id,
                        ingredient_id=foreign_ing.id,
                        title="待买条目",
                        quantity=Decimal("1"),
                        unit="份",
                        done=False,
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    ),
                    IngredientInventoryState(
                        id="state-presence-r2",
                        family_id=self.family.id,
                        ingredient_id=presence_ing.id,
                        availability_level=InventoryAvailabilityLevel.LOW,
                        updated_by=self.user.id,
                    ),
                    InventoryItem(
                        id="inv-one-egg-r2",
                        family_id=self.family.id,
                        ingredient_id=egg.id,
                        quantity=Decimal("1"),
                        unit="个",
                        status=InventoryStatus.FRESH,
                        purchase_date=today,
                        expiry_date=today + timedelta(days=10),
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    ),
                ]
            )

            # 2. Recipe with 2 rows for the same ingredient (1 satisfied, 1 short) + 1 cross-family ingredient row
            rec_dup_row = Recipe(
                id="rec-dup-egg-r2",
                family_id=self.family.id,
                title="双份蛋饼",
                servings=2,
                prep_minutes=10,
                difficulty=Difficulty.EASY,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(rec_dup_row)
            db.flush()
            db.add_all(
                [
                    RecipeIngredient(
                        id="ri-dup-1-r2",
                        recipe_id=rec_dup_row.id,
                        ingredient_id=egg.id,
                        ingredient_name="鸡蛋",
                        quantity=Decimal("1"),
                        unit="个",
                        sort_order=1,
                    ),
                    RecipeIngredient(
                        id="ri-dup-2-r2",
                        recipe_id=rec_dup_row.id,
                        ingredient_id=egg.id,
                        ingredient_name="鸡蛋",
                        quantity=Decimal("1"),
                        unit="个",
                        sort_order=2,
                    ),
                    RecipeIngredient(
                        id="ri-dup-foreign-r2",
                        recipe_id=rec_dup_row.id,
                        ingredient_id=foreign_ing.id,
                        ingredient_name="占位",
                        quantity=Decimal("10"),
                        unit="克",
                        sort_order=3,
                    ),
                ]
            )

            # 3. Internal multi-space duplicate names + rank-21 paginated foodTypes match
            oat_1 = Food(
                id="food-oat-1",
                family_id=self.family.id,
                name="Oat  Milk",
                type=FoodType.PACKAGED,
                category="饮品",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            oat_2 = Food(
                id="food-oat-2",
                family_id=self.family.id,
                name="Oat   Milk",
                type=FoodType.READY_MADE,
                category="饮品",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            rank21_food = Food(
                id="food-rank-21",
                family_id=self.family.id,
                name="第21名盒装豆奶",
                type=FoodType.PACKAGED,
                category="饮品",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            takeout_fillers = [
                Food(
                    id=f"food-filler-{idx}",
                    family_id=self.family.id,
                    name=f"外卖豆奶{idx}",
                    type=FoodType.TAKEOUT,
                    category="饮品",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                for idx in range(20)
            ]
            db.add_all([oat_1, oat_2, rank21_food, *takeout_fillers])
            db.commit()

            executor = self._executor(db)

            # Snapshot checks: no foreign low-stock leak, no foreign shopping ingredientId, non-expiring low-stock != "expiring"
            snap = executor.call("kitchen.read_planning_snapshot", {})
            self.assertNotIn("隔壁绝密海鲜", str(snap))
            self.assertNotIn(foreign_ing.id, str(snap))
            presence_item = next(
                (item for item in snap["inventory"]["availableHighlights"] if item["name"] == "生抽"),
                None,
            )
            self.assertIsNotNone(presence_item)
            self.assertIsNone(presence_item["expiryDate"])
            self.assertNotEqual(presence_item["displayStatus"], "expiring")

            # Batch recipe preview: 1st egg row satisfied, 2nd short -> matchedIngredientCount == 1; foreign shortage ID masked
            cook_out = executor.call("recipe.batch_preview_cook", {"items": [{"recipeId": rec_dup_row.id}]})
            cook_item = cook_out["items"][0]
            self.assertEqual(cook_item["matchedIngredientCount"], 1)
            self.assertEqual(cook_item["shortageCount"], 2)
            self.assertNotIn(foreign_ing.id, str(cook_out))

            # Internal whitespace duplicate exact match with limitPerItem=1 -> ambiguous!
            oat_out = executor.call(
                "catalog.resolve",
                {"kind": "food", "names": ["Oat Milk"], "limitPerItem": 1},
            )
            self.assertEqual(oat_out["results"][0]["status"], "ambiguous")
            self.assertEqual(oat_out["exactCount"], 0)
            self.assertEqual(oat_out["ambiguousNames"], ["Oat Milk"])

            # limitPerItem=1 semantic search fetches at least 2 candidates to detect ambiguity
            # AND foodTypes pagination finds candidate ranked #21 across page 2
            def paged_search(_db, *, query, scopes, limit, offset=0, **_kwargs):
                if query == "双语义":
                    all_items = [
                        SimpleNamespace(entity_type="food", entity_id=oat_1.id, match_reason=["语义"]),
                        SimpleNamespace(entity_type="food", entity_id=oat_2.id, match_reason=["语义"]),
                    ]
                    return SimpleNamespace(items=all_items[offset : offset + limit])
                if query == "豆奶":
                    all_items = [
                        SimpleNamespace(entity_type="food", entity_id=f"food-filler-{i}", match_reason=["语义"])
                        for i in range(20)
                    ] + [
                        SimpleNamespace(entity_type="food", entity_id=rank21_food.id, match_reason=["语义"])
                    ]
                    return SimpleNamespace(items=all_items[offset : offset + limit])
                return SimpleNamespace(items=[])

            with patch("app.ai.tools.catalog.resolution.hybrid_search", side_effect=paged_search):
                sem_amb = executor.call("catalog.resolve", {"kind": "food", "names": ["双语义"], "limitPerItem": 1})
                self.assertEqual(sem_amb["results"][0]["status"], "ambiguous")
                self.assertEqual(sem_amb["ambiguousNames"], ["双语义"])

                paginated = executor.call(
                    "catalog.resolve",
                    {"kind": "food", "names": ["豆奶"], "foodTypes": ["packaged"], "limitPerItem": 1},
                )
                self.assertTrue(paginated.get("filteredByFoodTypes"))
                self.assertEqual(paginated["results"][0]["status"], "candidate")
                self.assertEqual(paginated["results"][0]["candidates"][0]["id"], rank21_food.id)
