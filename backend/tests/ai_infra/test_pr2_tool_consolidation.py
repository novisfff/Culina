from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock

from pydantic import ValidationError

from app.services.ai_contracts.errors import ToolExecutionError
from app.ai.observability import error_codes
from app.ai.runtime.tool_loop import _IMAGE_PRESERVING_PREREAD_TOOLS
from app.ai.skills import build_workspace_skill_registry
from app.ai.skills.state_schemas import InventoryOperationMissingIngredientState
from app.ai.tools import ToolContext, ToolExecutor, build_workspace_tool_registry
from app.ai.workflows.orchestrator.results import OrchestratorResultAssembler
from app.core.enums import (
    Difficulty,
    FoodType,
    IngredientExpiryMode,
    InventoryStatus,
    MealType,
)
from app.models.domain import (
    Food,
    FoodPlanItem,
    Ingredient,
    InventoryItem,
    MealLog,
    MealLogFood,
    Recipe,
    RecipeIngredient,
    ShoppingListItem,
)
from app.services.ai_contracts.draft_validation import normalize_food_profile_draft_for_tools
from app.services.ai_auto_execution.intent_evidence import trusted_sources_from_tool_output
from app.services.ai_auto_execution.policy_registry import auto_execution_policy_registry
from app.services.ai_auto_execution.policy_types import EffectiveAuthorization

from ._support import AIAgentInfraTestCase


class PR2ToolConsolidationTestCase(AIAgentInfraTestCase):
    def _executor(self, db) -> ToolExecutor:
        return ToolExecutor(
            build_workspace_tool_registry(),
            ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-pr2",
                run_id="run-pr2",
            ),
        )

    def test_registry_count_and_deprecated_tools_and_scripts_removed(self) -> None:
        registry = build_workspace_tool_registry()
        names = {tool.name for tool in registry.list()}
        self.assertEqual(len(names), 37)

        for expected in ("inventory.read", "catalog.resolve", "shopping.read"):
            self.assertIn(expected, names)

        deprecated = (
            "inventory.read_summary",
            "inventory.read_available_items",
            "inventory.read_expiring_items",
            "inventory.read_expired_items",
            "inventory.read_low_stock_items",
            "ingredient.batch_resolve",
            "ingredient.resolve_candidates",
            "food.batch_resolve",
            "purchasable.resolve_candidates",
            "shopping.read_pending",
            "shopping.read_by_id",
            "meal_log.read_by_id",
            "meal_plan.read_by_id",
            "inventory.create_unit_conversion_operation_draft",
        )
        for old_name in deprecated:
            self.assertNotIn(old_name, names)

        skill_registry = build_workspace_skill_registry()
        for skill in skill_registry.list():
            self.assertFalse(hasattr(skill.manifest, "script_files"))
            for allowed in skill.manifest.tools:
                self.assertIn(allowed, names, f"{skill.manifest.key} references unknown tool {allowed}")

        recipe_cook = skill_registry.get("recipe_cook")
        self.assertNotIn("recipe.batch_preview_cook", recipe_cook.manifest.tools)

        self.assertIn("inventory.read", _IMAGE_PRESERVING_PREREAD_TOOLS)
        self.assertIn("shopping.read", _IMAGE_PRESERVING_PREREAD_TOOLS)
        self.assertNotIn("catalog.resolve", _IMAGE_PRESERVING_PREREAD_TOOLS)

    def test_inventory_read_all_five_views_and_multi_view_context_summary(self) -> None:
        today = date.today()
        with self.SessionLocal() as db:
            milk = Ingredient(
                id="ingredient-milk",
                family_id=self.family.id,
                name="鲜牛奶",
                category="乳制品",
                default_unit="盒",
                unit_conversions=[],
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                notes="",
            )
            expired_milk = InventoryItem(
                id="inventory-milk-expired",
                family_id=self.family.id,
                ingredient_id=milk.id,
                quantity=Decimal("1"),
                consumed_quantity=Decimal("0"),
                unit="盒",
                status=InventoryStatus.FRESH,
                purchase_date=today - timedelta(days=10),
                expiry_date=today - timedelta(days=2),
                storage_location="冷藏",
                low_stock_threshold=Decimal("2"),
            )
            low_salt = Ingredient(
                id="ingredient-salt",
                family_id=self.family.id,
                name="食盐",
                category="调味品",
                default_unit="袋",
                unit_conversions=[],
                default_storage="常温",
                default_expiry_mode=IngredientExpiryMode.NONE,
                notes="",
            )
            low_salt_batch = InventoryItem(
                id="inventory-salt-low",
                family_id=self.family.id,
                ingredient_id=low_salt.id,
                quantity=Decimal("1"),
                consumed_quantity=Decimal("0"),
                unit="袋",
                status=InventoryStatus.FRESH,
                purchase_date=today,
                expiry_date=None,
                storage_location="常温",
                low_stock_threshold=Decimal("2"),
            )
            db.add_all([milk, expired_milk, low_salt, low_salt_batch])
            db.commit()

            executor = self._executor(db)
            summary_out = executor.call("inventory.read", {})
            self.assertEqual(summary_out["queryFocus"], "overview")
            self.assertIn("count", summary_out)
            self.assertGreaterEqual(summary_out["availableCount"], 2)
            self.assertGreaterEqual(summary_out["expiringCount"], 1)
            self.assertGreaterEqual(summary_out["expiredCount"], 1)
            self.assertGreaterEqual(summary_out["lowStockCount"], 1)

            available_out = executor.call("inventory.read", {"view": "available", "limit": 50})
            self.assertEqual(available_out["queryFocus"], "available")
            self.assertGreaterEqual(available_out["count"], 2)

            expiring_out = executor.call("inventory.read", {"view": "expiring", "days": 7, "limit": 50})
            self.assertEqual(expiring_out["queryFocus"], "expiring")
            self.assertGreaterEqual(expiring_out["count"], 1)

            expired_out = executor.call("inventory.read", {"view": "expired", "limit": 50})
            self.assertEqual(expired_out["queryFocus"], "expired")
            self.assertEqual(expired_out["count"], 1)
            self.assertEqual(expired_out["items"][0]["name"], "鲜牛奶")

            low_stock_out = executor.call("inventory.read", {"view": "low_stock", "limit": 50})
            self.assertEqual(low_stock_out["queryFocus"], "low_stock")
            self.assertGreaterEqual(low_stock_out["count"], 1)

            builder = OrchestratorResultAssembler(MagicMock())
            merged = builder.program_context_summary(
                {
                    "inventory.read": [
                        available_out,
                        expiring_out,
                        low_stock_out,
                    ]
                }
            )
            self.assertEqual(merged["inventoryItemCount"], available_out["count"])
            self.assertEqual(merged["expiringItemCount"], expiring_out["count"])
            self.assertEqual(merged["lowStockItemCount"], low_stock_out["count"])

    def test_catalog_resolve_preserves_duplicate_order_food_type_filter_and_validation(self) -> None:
        with self.SessionLocal() as db:
            ready_food = Food(
                id="food-milk-box",
                family_id=self.family.id,
                name="盒装牛奶",
                type=FoodType.PACKAGED,
                category="乳制品",
                flavor_tags=[],
                scene="早餐",
                notes="",
            )
            db.add(ready_food)
            db.commit()

            executor = self._executor(db)

            # 1:1 duplicate name order on ingredient
            ing_res = executor.call(
                "catalog.resolve",
                {"kind": "ingredient", "names": ["番茄", "番茄", "未知食材XYZ"]},
            )
            self.assertEqual(ing_res["kind"], "ingredient")
            self.assertEqual([item["index"] for item in ing_res["results"]], [0, 1, 2])
            self.assertEqual(ing_res["results"][0]["status"], "exact")
            self.assertEqual(ing_res["results"][1]["status"], "exact")
            self.assertEqual(ing_res["results"][2]["status"], "missing")

            # foodTypes rejected when kind != food
            for invalid_kind in ("ingredient", "purchasable"):
                with self.assertRaises(ToolExecutionError) as ctx:
                    executor.call(
                        "catalog.resolve",
                        {"kind": invalid_kind, "names": ["番茄"], "foodTypes": ["selfMade"]},
                    )
                self.assertEqual(ctx.exception.code, error_codes.TOOL_INPUT_VALIDATION_FAILED)

            # kind=food without filter produces trusted source; with foodTypes fails closed
            unfiltered_food = executor.call(
                "catalog.resolve",
                {"kind": "food", "names": ["番茄小炒"]},
            )
            self.assertNotIn("filteredByFoodTypes", unfiltered_food)
            trusted = trusted_sources_from_tool_output(
                tool_name="catalog.resolve",
                tool_call_id="call-unfiltered",
                output=unfiltered_food,
                family_id=self.family.id,
            )
            self.assertIn("call-unfiltered", trusted)

            filtered_food = executor.call(
                "catalog.resolve",
                {"kind": "food", "names": ["番茄小炒"], "foodTypes": ["selfMade"]},
            )
            self.assertTrue(filtered_food["filteredByFoodTypes"])
            trusted_filtered = trusted_sources_from_tool_output(
                tool_name="catalog.resolve",
                tool_call_id="call-filtered",
                output=filtered_food,
                family_id=self.family.id,
            )
            self.assertEqual(trusted_filtered, {})

            # kind=purchasable resolves both ingredients and foods in 1:1 order
            purch_res = executor.call(
                "catalog.resolve",
                {"kind": "purchasable", "names": ["番茄", "盒装牛奶", "番茄"]},
            )
            self.assertEqual(purch_res["kind"], "purchasable")
            self.assertEqual([item["index"] for item in purch_res["results"]], [0, 1, 2])
            self.assertEqual(purch_res["results"][0]["status"], "exact")
            self.assertEqual(purch_res["results"][1]["status"], "exact")
            self.assertEqual(purch_res["results"][2]["status"], "exact")

    def test_shopping_read_ids_default_status_missing_ids_and_family_isolation(self) -> None:
        with self.SessionLocal() as db:
            pending = ShoppingListItem(
                id="shop-pending",
                family_id=self.family.id,
                title="鸡蛋",
                quantity=Decimal("12"),
                unit="个",
                done=False,
                reason="",
            )
            done_item = ShoppingListItem(
                id="shop-done",
                family_id=self.family.id,
                title="面包",
                quantity=Decimal("1"),
                unit="袋",
                done=True,
                reason="",
            )
            other_family_item = ShoppingListItem(
                id="shop-other",
                family_id=self.other_family.id,
                title="其他家庭牛奶",
                quantity=Decimal("1"),
                unit="盒",
                done=False,
                reason="",
            )
            db.add_all([pending, done_item, other_family_item])
            db.commit()

            executor = self._executor(db)

            # Default without ids -> pending only
            default_out = executor.call("shopping.read", {})
            self.assertEqual([item["id"] for item in default_out["items"]], ["shop-pending"])

            # With ids and omitted status -> defaults to "all", finds done item + reports missingIds
            by_ids = executor.call("shopping.read", {"ids": ["shop-done", "shop-other", "shop-missing"]})
            self.assertEqual([item["id"] for item in by_ids["items"]], ["shop-done"])
            self.assertEqual(by_ids["missingIds"], ["shop-other", "shop-missing"])

            # Explicit status="pending" with ids respects filter and does NOT misreport done item as missing
            by_ids_pending = executor.call(
                "shopping.read",
                {"ids": ["shop-pending", "shop-done", "shop-missing"], "status": "pending"},
            )
            self.assertEqual([item["id"] for item in by_ids_pending["items"]], ["shop-pending"])
            self.assertEqual(by_ids_pending["missingIds"], ["shop-missing"])

            # Existing done item filtered out by status="pending" must not raise or appear in missingIds
            only_done_filtered = executor.call(
                "shopping.read",
                {"ids": ["shop-done"], "status": "pending"},
            )
            self.assertEqual(only_done_filtered["items"], [])
            self.assertEqual(only_done_filtered["missingIds"], [])

            # Paginated ids must not misreport second-page existing items as missing
            paged = executor.call(
                "shopping.read",
                {"ids": ["shop-pending", "shop-done"], "limit": 1},
            )
            self.assertEqual(paged["count"], 1)
            self.assertTrue(paged["hasMore"])
            self.assertEqual(paged["missingIds"], [])

            # None exist in family -> unknown_entity_id
            with self.assertRaises(ToolExecutionError) as ctx:
                executor.call("shopping.read", {"ids": ["shop-other"]})
            self.assertEqual(ctx.exception.code, "unknown_entity_id")

    def test_meal_log_and_meal_plan_read_ids_date_validation_and_missing_ids(self) -> None:
        today = date.today()
        with self.SessionLocal() as db:
            log = MealLog(
                id="log-1",
                family_id=self.family.id,
                date=today,
                meal_type=MealType.DINNER,
                notes="晚餐记录",
            )
            log_food = MealLogFood(
                id="log-food-1",
                meal_log_id=log.id,
                food_id="food-tomato",
                servings=Decimal("1"),
                note="",
            )
            other_log = MealLog(
                id="log-other",
                family_id=self.other_family.id,
                date=today,
                meal_type=MealType.DINNER,
                notes="他家记录",
            )
            other_food = Food(
                id="food-other",
                family_id=self.other_family.id,
                name="他家菜",
                type=FoodType.SELF_MADE,
                category="家常菜",
                flavor_tags=[],
                scene="晚餐",
                notes="",
            )
            plan = FoodPlanItem(
                id="plan-1",
                family_id=self.family.id,
                plan_date=today,
                meal_type=MealType.DINNER,
                food_id="food-tomato",
                note="",
            )
            other_plan = FoodPlanItem(
                id="plan-other",
                family_id=self.other_family.id,
                plan_date=today,
                meal_type=MealType.DINNER,
                food_id="food-other",
                note="",
            )
            db.add_all([log, log_food, other_log, other_food, plan, other_plan])
            db.commit()

            executor = self._executor(db)

            # meal_log rejects category and invalid dates
            with self.assertRaises(ToolExecutionError) as ctx_cat:
                executor.call("meal_log.read_recent", {"category": "家常菜"})
            self.assertEqual(ctx_cat.exception.code, error_codes.TOOL_INPUT_VALIDATION_FAILED)

            with self.assertRaises(ToolExecutionError) as ctx_date:
                executor.call("meal_log.read_recent", {"dateFrom": "2026-99-99"})
            self.assertEqual(ctx_date.exception.code, error_codes.TOOL_INPUT_VALIDATION_FAILED)

            # meal_log ids partial + all missing
            log_out = executor.call("meal_log.read_recent", {"ids": ["log-1", "log-other"]})
            self.assertEqual([item["id"] for item in log_out["items"]], ["log-1"])
            self.assertEqual(log_out["missingIds"], ["log-other"])

            # meal_log ids with non-matching filter must not misreport existing log as missing
            log_filtered = executor.call(
                "meal_log.read_recent",
                {"ids": ["log-1", "log-other"], "mealType": "breakfast"},
            )
            self.assertEqual(log_filtered["items"], [])
            self.assertEqual(log_filtered["missingIds"], ["log-other"])

            with self.assertRaises(ToolExecutionError) as ctx_log_missing:
                executor.call("meal_log.read_recent", {"ids": ["log-other"]})
            self.assertEqual(ctx_log_missing.exception.code, "unknown_entity_id")

            # meal_plan accepts date, rejects invalid date, returns missingIds / unknown_entity_id
            plan_by_date = executor.call("meal_plan.read_existing", {"date": today.isoformat()})
            self.assertEqual([item["id"] for item in plan_by_date["items"]], ["plan-1"])

            with self.assertRaises(ToolExecutionError) as ctx_plan_date:
                executor.call("meal_plan.read_existing", {"date": "not-a-date"})
            self.assertEqual(ctx_plan_date.exception.code, error_codes.TOOL_INPUT_VALIDATION_FAILED)

            plan_by_ids = executor.call("meal_plan.read_existing", {"ids": ["plan-1", "plan-other"]})
            self.assertEqual([item["id"] for item in plan_by_ids["items"]], ["plan-1"])
            self.assertEqual(plan_by_ids["missingIds"], ["plan-other"])

            # meal_plan ids with non-matching mealType or query must not misreport existing plan as missing
            plan_filtered = executor.call(
                "meal_plan.read_existing",
                {"ids": ["plan-1", "plan-other"], "mealType": "breakfast"},
            )
            self.assertEqual(plan_filtered["items"], [])
            self.assertEqual(plan_filtered["missingIds"], ["plan-other"])

            plan_query_filtered = executor.call(
                "meal_plan.read_existing",
                {"ids": ["plan-1", "plan-other"], "query": "完全不匹配的菜名XYZ"},
            )
            self.assertEqual(plan_query_filtered["items"], [])
            self.assertEqual(plan_query_filtered["missingIds"], ["plan-other"])

            with self.assertRaises(ToolExecutionError) as ctx_plan_missing:
                executor.call("meal_plan.read_existing", {"ids": ["plan-other"]})
            self.assertEqual(ctx_plan_missing.exception.code, "unknown_entity_id")

    def test_recipe_batch_preview_cook_items_schema_and_planning_snapshot_calendar(self) -> None:
        with self.SessionLocal() as db:
            recipe = Recipe(
                id="recipe-tomato",
                family_id=self.family.id,
                title="番茄炒蛋",
                servings=2,
                prep_minutes=15,
                difficulty=Difficulty.EASY,
                tips="",
                scene_tags=[],
            )
            rec_ing = RecipeIngredient(
                id="ri-tomato",
                recipe_id=recipe.id,
                ingredient_id="ingredient-tomato",
                ingredient_name="番茄",
                quantity=Decimal("2"),
                unit="个",
                note="",
                sort_order=0,
            )
            db.add_all([recipe, rec_ing])
            db.commit()

            executor = self._executor(db)

            preview = executor.call(
                "recipe.batch_preview_cook",
                {"items": [{"recipeId": recipe.id, "servings": 2}]},
            )
            self.assertEqual(preview["count"], 1)
            self.assertEqual(preview["items"][0]["recipeId"], recipe.id)

            with self.assertRaises(ToolExecutionError) as ctx_legacy:
                executor.call(
                    "recipe.batch_preview_cook",
                    {"recipeIds": [recipe.id], "servingsMap": {recipe.id: 2}},
                )
            self.assertEqual(ctx_legacy.exception.code, error_codes.TOOL_INPUT_VALIDATION_FAILED)

            snapshot = executor.call("kitchen.read_planning_snapshot", {})
            calendar = snapshot["upcomingCalendar"]
            self.assertEqual(len(calendar), 14)
            self.assertEqual(calendar[0]["date"], snapshot["today"])
            valid_weekdays = {"周一", "周二", "周三", "周四", "周五", "周六", "周日"}
            for offset, entry in enumerate(calendar):
                expected_date = (date.fromisoformat(snapshot["today"]) + timedelta(days=offset)).isoformat()
                self.assertEqual(entry["date"], expected_date)
                self.assertIn(entry["weekday"], valid_weekdays)

    def test_inventory_operation_state_schema_forbids_restock(self) -> None:
        valid = InventoryOperationMissingIngredientState(
            targetName="番茄",
            operation="consume",
            instruction="消耗2个番茄",
        )
        self.assertEqual(valid.operation, "consume")
        with self.assertRaises(ValidationError):
            InventoryOperationMissingIngredientState(
                targetName="番茄",
                operation="restock",  # type: ignore[arg-type]
                instruction="入库2个番茄",
            )

    def test_catalog_resolve_purchasable_cannot_bypass_disambiguation_for_food_drafts(self) -> None:
        with self.SessionLocal() as db:
            yogurt_self = Food(
                id="food-yogurt-self",
                family_id=self.family.id,
                name="酸奶",
                type=FoodType.SELF_MADE,
                category="饮品",
                flavor_tags=[],
                scene="早餐",
                notes="",
            )
            yogurt_pkg = Food(
                id="food-yogurt-pkg",
                family_id=self.family.id,
                name="酸奶",
                type=FoodType.PACKAGED,
                category="饮品",
                flavor_tags=[],
                scene="早餐",
                notes="",
                default_unit="盒",
            )
            db.add_all([yogurt_self, yogurt_pkg])
            db.commit()

            executor = self._executor(db)
            purchasable_out = executor.call(
                "catalog.resolve",
                {"kind": "purchasable", "names": ["酸奶"]},
            )
            self.assertEqual(purchasable_out["results"][0]["status"], "exact")
            self.assertEqual(purchasable_out["results"][0]["candidates"][0]["id"], "food-yogurt-pkg")

            trusted = trusted_sources_from_tool_output(
                tool_name="catalog.resolve",
                tool_call_id="call-purchasable-yogurt",
                output=purchasable_out,
                family_id=self.family.id,
            )
            self.assertIn("call-purchasable-yogurt", trusted)
            self.assertEqual(
                trusted["call-purchasable-yogurt"].allowed_draft_types,
                frozenset({"shopping_list"}),
            )

            # Build a real normalized food_profile set_favorite draft so every other
            # policy check passes and ONLY the resolution-source trust gate decides.
            food_draft_payload = normalize_food_profile_draft_for_tools(
                db,
                family_id=self.family.id,
                payload={
                    "draftType": "food_profile",
                    "schemaVersion": "food_profile_operation.v1",
                    "action": "set_favorite",
                    "targetId": "food-yogurt-pkg",
                    "expectedRowVersion": yogurt_pkg.row_version,
                    "payload": {"favorite": True},
                },
            )

            # Attempting to auto-execute food_profile (food.set_favorite) using
            # kind="purchasable" resolution must fail closed to manual_confirmation.
            evidence_input = {
                "intentClarity": "explicit_context_resolved",
                "sourceQuotes": [{"fields": ["action", "payload.favorite"], "text": "收藏酸奶"}],
                "resolutionSources": [
                    {
                        "fields": ["targetId"],
                        "kind": "tool_result",
                        "referenceId": "call-purchasable-yogurt",
                        "entityId": "food-yogurt-pkg",
                    }
                ],
                "defaultedFields": [],
                "ambiguityCodes": [],
            }
            evidence, decision = auto_execution_policy_registry.evaluate_draft(
                db=db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                draft_type="food_profile",
                payload=food_draft_payload,
                evidence_input=evidence_input,
                current_message="收藏酸奶",
                trusted_resolution_sources=trusted,
                authorization=EffectiveAuthorization(
                    enabled=True,
                    source="catalog_default",
                    snapshot={},
                    reason_codes=(),
                ),
                auto_execution_attempted=False,
                has_continuation=False,
                registered_revert_adapters=frozenset({"food.favorite.v1"}),
            )
            self.assertEqual(decision.route, "manual_confirmation")
            self.assertEqual(
                decision.reason_codes,
                ("resolution_source_untrusted", "intent_evidence_missing"),
            )
            self.assertIn("resolution_source_untrusted", evidence.reason_codes)

            # Control group: the exact same food_profile draft with a trusted
            # food.read_by_id source auto-executes cleanly with zero reason codes,
            # proving the rejection above comes strictly from purchasable scoping.
            food_read_out = executor.call("food.read_by_id", {"id": "food-yogurt-pkg"})
            food_read_trusted = trusted_sources_from_tool_output(
                tool_name="food.read_by_id",
                tool_call_id="call-food-read-yogurt",
                output=food_read_out,
                family_id=self.family.id,
            )
            control_evidence, control_decision = auto_execution_policy_registry.evaluate_draft(
                db=db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                draft_type="food_profile",
                payload=food_draft_payload,
                evidence_input={
                    "intentClarity": "explicit_context_resolved",
                    "sourceQuotes": [{"fields": ["action", "payload.favorite"], "text": "收藏酸奶"}],
                    "resolutionSources": [
                        {
                            "fields": ["targetId"],
                            "kind": "tool_result",
                            "referenceId": "call-food-read-yogurt",
                            "entityId": "food-yogurt-pkg",
                        }
                    ],
                    "defaultedFields": [],
                    "ambiguityCodes": [],
                },
                current_message="收藏酸奶",
                trusted_resolution_sources=food_read_trusted,
                authorization=EffectiveAuthorization(
                    enabled=True,
                    source="catalog_default",
                    snapshot={},
                    reason_codes=(),
                ),
                auto_execution_attempted=False,
                has_continuation=False,
                registered_revert_adapters=frozenset({"food.favorite.v1"}),
            )
            self.assertEqual(control_decision.route, "auto_execute")
            self.assertEqual(control_decision.reason_codes, ())
            self.assertEqual(control_evidence.reason_codes, ())

            # End-to-end positive case: the same catalog.resolve(kind="purchasable")
            # source remains trusted for shopping_list auto-execution through
            # auto_execution_policy_registry.evaluate_draft.
            shopping_draft_out = executor.call(
                "shopping.create_draft",
                {
                    "draft": {
                        "draftType": "shopping_list",
                        "schemaVersion": "shopping_list_operation.v1",
                        "operations": [
                            {
                                "operationId": "op-pr2-yogurt",
                                "action": "create",
                                "payload": {
                                    "foodId": "food-yogurt-pkg",
                                    "title": "酸奶",
                                    "quantity": 2,
                                    "unit": "盒",
                                },
                            }
                        ],
                    }
                },
            )
            shopping_evidence, shopping_decision = auto_execution_policy_registry.evaluate_draft(
                db=db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                draft_type="shopping_list",
                payload=shopping_draft_out["draft"],
                evidence_input={
                    "intentClarity": "explicit_context_resolved",
                    "sourceQuotes": [
                        {
                            "fields": [
                                "operations[0].action",
                                "operations[0].payload.quantity",
                                "operations[0].payload.unit",
                            ],
                            "text": "买2盒酸奶加入购物清单",
                        }
                    ],
                    "resolutionSources": [
                        {
                            "fields": ["operations[0].payload.food_id", "operations[0].payload.title"],
                            "kind": "tool_result",
                            "referenceId": "call-purchasable-yogurt",
                            "entityId": "food-yogurt-pkg",
                        }
                    ],
                    "defaultedFields": [],
                    "ambiguityCodes": [],
                },
                current_message="买2盒酸奶加入购物清单",
                trusted_resolution_sources=trusted,
                authorization=EffectiveAuthorization(
                    enabled=True,
                    source="catalog_default",
                    snapshot={},
                    reason_codes=(),
                ),
                auto_execution_attempted=False,
                has_continuation=False,
                registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
            )
            self.assertEqual(shopping_decision.route, "auto_execute")
            self.assertEqual(shopping_decision.reason_codes, ())
            self.assertEqual(shopping_evidence.reason_codes, ())

            # Missing/unknown kind on catalog.resolve fails closed.
            missing_kind = trusted_sources_from_tool_output(
                tool_name="catalog.resolve",
                tool_call_id="call-missing-kind",
                output={"results": purchasable_out["results"]},
                family_id=self.family.id,
            )
            self.assertEqual(missing_kind, {})
