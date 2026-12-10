from __future__ import annotations

import json
from copy import deepcopy
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from sqlalchemy import update

from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_contracts.draft_validation import (
    normalize_food_profile_draft_for_tools,
    normalize_ingredient_profile_draft,
    normalize_meal_log_draft,
    normalize_meal_plan_draft,
    normalize_recipe_cook_draft,
    normalize_recipe_draft_for_tools,
    normalize_shopping_list_draft,
)
from app.ai.tools.registry import build_workspace_tool_registry
from app.core.enums import Difficulty, FoodType, MealType
from app.core.utils import utcnow
from app.models.domain import (
    AIAgentRun,
    AIMessage,
    AIOperation,
    AITaskDraft,
    Food,
    FoodPlanItem,
    Ingredient,
    MealLog,
    MealLogFood,
    Recipe,
    RecipeIngredient,
    ShoppingListItem,
)
from app.services.ai_auto_execution.settings import resolve_effective_authorization
from app.services.ai_operations.commit_coordinator import (
    DraftCommitCoordinator,
    derive_draft_operation_idempotency_key,
    derive_draft_payload_hash,
)
from app.services.ai_contracts.occ import (
    assert_row_version_matches,
    parse_expected_row_version,
)
from app.services.ai_operations.executor import execute_ai_operation_draft
from app.services.ai_operations.registry import draft_operation_registry
from app.ai.workspace_service import AIApplicationService
from app.services.inventory_versions import InventoryConflictError
from app.services.meal_log_versions import MealLogConflictError
from app.services.recipe_cook_completion import (
    RecipeCookCompletionCommand,
    canonicalize_completion_command,
)

from ._support import AIAgentInfraTestCase, FakeChatProvider


class M106CAIIntegerOCCTestCase(AIAgentInfraTestCase):
    def _seed_entities(self, db):
        food = db.get(Food, "food-tomato")
        ingredient = db.get(Ingredient, "ingredient-tomato")
        assert food is not None and ingredient is not None
        recipe = Recipe(
            id="recipe-m1-06c",
            family_id=self.family.id,
            title="番茄煎蛋",
            servings=2,
            prep_minutes=10,
            difficulty=Difficulty.EASY,
            tips="",
            scene_tags=["家常"],
            created_by=self.user.id,
            updated_by=self.user.id,
        )
        db.add(recipe)
        db.flush()
        synced_food = Food(
            id="food-recipe-m1-06c",
            family_id=self.family.id,
            name=recipe.title,
            type=FoodType.SELF_MADE,
            category="家常菜",
            recipe_id=recipe.id,
            created_by=self.user.id,
            updated_by=self.user.id,
        )
        db.add(synced_food)
        db.flush()
        plan = FoodPlanItem(
            id="plan-m1-06c",
            family_id=self.family.id,
            user_id=self.user.id,
            food_id=synced_food.id,
            plan_date=date.today(),
            meal_type=MealType.DINNER,
            status="planned",
            note="晚餐",
            created_by=self.user.id,
            updated_by=self.user.id,
        )
        shopping = ShoppingListItem(
            id="shopping-m1-06c",
            family_id=self.family.id,
            ingredient_id=ingredient.id,
            title="番茄",
            quantity=Decimal("2"),
            unit="个",
            reason="做菜",
            done=False,
            created_by=self.user.id,
            updated_by=self.user.id,
        )
        meal_log = MealLog(
            id="meal-log-m1-06c",
            family_id=self.family.id,
            date=date.today(),
            meal_type=MealType.DINNER,
            participant_user_ids=[self.user.id],
            notes="晚餐",
            mood="",
            created_by=self.user.id,
            updated_by=self.user.id,
        )
        db.add_all([plan, shopping, meal_log])
        db.flush()
        recipe_ingredient = RecipeIngredient(
            id="recipe-ing-m1-06c",
            recipe_id=recipe.id,
            ingredient_id=ingredient.id,
            ingredient_name=ingredient.name,
            quantity=Decimal("1"),
            unit=ingredient.default_unit,
            note="切块",
            sort_order=0,
        )
        entry = MealLogFood(
            id="meal-entry-m1-06c",
            meal_log_id=meal_log.id,
            food_id=food.id,
            servings=Decimal("1"),
            note="",
            rating=None,
        )
        db.add_all([recipe_ingredient, entry])
        db.flush()
        return food, ingredient, recipe, plan, shopping, meal_log, entry

    def test_workspace_tool_schemas_contain_no_legacy_timestamp_occ_fields(self) -> None:
        registry = build_workspace_tool_registry()
        for definition in registry.list():
            serialized = json.dumps(definition.input_schema, ensure_ascii=False)
            for forbidden in (
                "baseUpdatedAt",
                "base_updated_at",
                "planItemBaseUpdatedAt",
                "plan_item_base_updated_at",
            ):
                self.assertNotIn(forbidden, serialized, msg=f"{definition.name} leaked {forbidden}")

    def test_common_integer_version_helpers_reject_bool_zero_negative_and_non_int(self) -> None:
        for bad in (None, True, False, 0, -1, "1", 1.5, [1], {"v": 1}):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ValueError):
                    parse_expected_row_version(bad)
                with self.assertRaises(ValueError):
                    assert_row_version_matches(actual=1, expected=bad, label="测试对象")
        self.assertEqual(parse_expected_row_version(3), 3)
        assert_row_version_matches(actual=3, expected=3, label="测试对象")
        with self.assertRaises(AIConflictError):
            assert_row_version_matches(actual=4, expected=3, label="测试对象")

    def test_all_draft_normalizers_fail_closed_on_legacy_timestamp_and_invalid_versions(self) -> None:
        with self.SessionLocal() as db:
            food, ingredient, recipe, plan, shopping, meal_log, entry = self._seed_entities(db)

            # 1. Legacy timestamp fields must be rejected across all 7 normalizers,
            # even on low-risk actions where proposal phase would otherwise default expectedRowVersion.
            with self.assertRaisesRegex(ValueError, "不再支持旧时间戳并发字段"):
                normalize_food_profile_draft_for_tools(
                    db,
                    family_id=self.family.id,
                    payload={
                        "action": "set_favorite",
                        "targetId": food.id,
                        "baseUpdatedAt": food.updated_at.isoformat(),
                        "payload": {"favorite": True},
                    },
                )
            with self.assertRaisesRegex(ValueError, "不再支持旧时间戳并发字段"):
                normalize_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    payload={
                        "action": "delete",
                        "targetId": ingredient.id,
                        "baseUpdatedAt": ingredient.updated_at.isoformat(),
                        "payload": {"reason": "清理"},
                    },
                )
            with self.assertRaisesRegex(ValueError, "不再支持旧时间戳并发字段"):
                normalize_recipe_draft_for_tools(
                    db,
                    family_id=self.family.id,
                    payload={
                        "action": "delete",
                        "targetId": recipe.id,
                        "baseUpdatedAt": recipe.updated_at.isoformat(),
                        "payload": {"reason": "清理"},
                    },
                )
            with self.assertRaisesRegex(ValueError, "不再支持旧时间戳并发字段"):
                normalize_recipe_cook_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "recipeId": recipe.id,
                        "baseUpdatedAt": recipe.updated_at.isoformat(),
                        "servings": 1,
                        "date": date.today().isoformat(),
                        "mealType": "dinner",
                    },
                )
            with self.assertRaisesRegex(ValueError, "不再支持旧时间戳并发字段"):
                normalize_meal_plan_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "operations": [
                            {
                                "action": "set_status",
                                "targetId": plan.id,
                                "baseUpdatedAt": plan.updated_at.isoformat(),
                                "payload": {"status": "skipped"},
                            }
                        ]
                    },
                )
            with self.assertRaisesRegex(ValueError, "不再支持旧时间戳并发字段"):
                normalize_shopping_list_draft(
                    db,
                    family_id=self.family.id,
                    conversation_id="conv-legacy",
                    payload={
                        "operations": [
                            {
                                "action": "set_done",
                                "targetId": shopping.id,
                                "baseUpdatedAt": shopping.updated_at.isoformat(),
                                "payload": {"done": True},
                            }
                        ]
                    },
                )
            with self.assertRaisesRegex(ValueError, "不再支持旧时间戳并发字段"):
                normalize_meal_log_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "action": "rate_food",
                        "targetId": meal_log.id,
                        "baseUpdatedAt": meal_log.updated_at.isoformat(),
                        "payload": {"foodEntryRatings": [{"id": entry.id, "rating": 5}]},
                    },
                )
            with self.assertRaisesRegex(ValueError, "不再支持旧时间戳并发字段"):
                normalize_meal_log_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "date": date.today().isoformat(),
                        "mealType": "dinner",
                        "foods": [{"foodId": food.id, "name": food.name, "servings": 1}],
                        "planItemId": plan.id,
                        "planItemBaseUpdatedAt": plan.updated_at.isoformat(),
                    },
                )

            # 2. Invalid integer versions (bool, 0, negative, string) and alias mismatch must fail.
            for bad in (True, False, 0, -1, "1"):
                with self.subTest(bad=repr(bad)):
                    with self.assertRaisesRegex(ValueError, "expectedRowVersion"):
                        normalize_food_profile_draft_for_tools(
                            db,
                            family_id=self.family.id,
                            payload={
                                "action": "set_favorite",
                                "targetId": food.id,
                                "expectedRowVersion": bad,
                                "payload": {"favorite": True},
                            },
                        )
            with self.assertRaisesRegex(ValueError, "不一致"):
                normalize_food_profile_draft_for_tools(
                    db,
                    family_id=self.family.id,
                    payload={
                        "action": "set_favorite",
                        "targetId": food.id,
                        "expectedRowVersion": 1,
                        "expected_row_version": 2,
                        "payload": {"favorite": True},
                    },
                )

            # 3. Approval phase for recipe_cook must NOT refresh missing version baselines.
            with self.assertRaisesRegex(ValueError, "expectedRowVersion"):
                normalize_recipe_cook_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    phase="approval",
                    payload={
                        "recipeId": recipe.id,
                        "servings": 1,
                        "date": date.today().isoformat(),
                        "mealType": "dinner",
                    },
                )
            with self.assertRaisesRegex(ValueError, "expectedPlanItemRowVersion"):
                normalize_recipe_cook_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    phase="approval",
                    payload={
                        "recipeId": recipe.id,
                        "expectedRowVersion": int(recipe.row_version),
                        "planItemId": plan.id,
                        "servings": 1,
                        "date": date.today().isoformat(),
                        "mealType": "dinner",
                    },
                )

            # 4. Ingredient transition_tracking_mode syncs and validates top-level vs payload version.
            with self.assertRaisesRegex(ValueError, "不一致"):
                normalize_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    payload={
                        "draftType": "ingredient_profile",
                        "schemaVersion": "ingredient_profile_operation.v1",
                        "operations": [
                            {
                                "operationId": "op-trans-mismatch",
                                "action": "transition_tracking_mode",
                                "targetId": ingredient.id,
                                "expectedRowVersion": int(ingredient.row_version),
                                "payload": {
                                    "target_mode": "not_track_quantity",
                                    "expected_ingredient_row_version": int(ingredient.row_version) + 1,
                                    "presence_resolution": {
                                        "availability_level": "sufficient",
                                        "inventory_status": "fresh",
                                        "storage_location": "冷藏",
                                    },
                                },
                            }
                        ],
                    },
                )

    def test_approval_validators_block_version_tampering_bool_confusion_and_alias_injection(self) -> None:
        # 1. Single-target operation (food_profile / ingredient_profile / recipe / meal_log)
        single = {
            "draftType": "food_profile",
            "schemaVersion": "food_profile_operation.v1",
            "action": "set_favorite",
            "targetId": "food-1",
            "expectedRowVersion": 1,
            "before": {"favorite": False},
            "payload": {"favorite": True},
        }
        draft_operation_registry.validate_approval_value("food_profile", single, deepcopy(single))
        for mutated in (
            {**single, "expectedRowVersion": 2},
            {**single, "expectedRowVersion": True},
            {**single, "expected_row_version": 2},
            {**single, "target_id": "food-other"},
        ):
            with self.assertRaisesRegex(ValueError, "确认阶段不能修改"):
                draft_operation_registry.validate_approval_value("food_profile", single, mutated)

        # 2. Operation-list drafts (meal_plan / shopping_list)
        op_list = {
            "draftType": "meal_plan",
            "schemaVersion": "meal_plan_operation.v1",
            "operations": [
                {
                    "operationId": "op-1",
                    "action": "set_status",
                    "targetId": "plan-1",
                    "expectedRowVersion": 1,
                    "payload": {"status": "skipped"},
                }
            ],
        }
        draft_operation_registry.validate_approval_value("meal_plan", op_list, deepcopy(op_list))
        for mutated_op in (
            {**op_list["operations"][0], "expectedRowVersion": 2},
            {**op_list["operations"][0], "expectedRowVersion": True},
            {**op_list["operations"][0], "expected_row_version": 2},
            {**op_list["operations"][0], "target_id": "plan-2"},
            {**op_list["operations"][0], "operation_id": "op-2"},
        ):
            with self.assertRaisesRegex(ValueError, "确认阶段不能修改"):
                draft_operation_registry.validate_approval_value(
                    "meal_plan", op_list, {**op_list, "operations": [mutated_op]}
                )

        # 3. recipe_cook (bool vs int confusion + snake_case alias injection)
        cook = {
            "draftType": "recipe_cook",
            "schemaVersion": "recipe_cook_operation.v2",
            "recipeId": "recipe-1",
            "title": "番茄炒蛋",
            "expectedRowVersion": 1,
            "before": {},
            "servings": 2,
            "participantUserIds": ["user-1"],
            "planItemId": "plan-1",
            "expectedPlanItemRowVersion": 1,
            "previewItems": [],
            "shortages": [],
            "inventoryBoundaries": [],
        }
        draft_operation_registry.validate_approval_value("recipe_cook", cook, deepcopy(cook))
        for mutated in (
            {**cook, "expectedRowVersion": True},
            {**cook, "expectedPlanItemRowVersion": True},
            {**cook, "expectedPlanItemRowVersion": 2},
            {**cook, "expected_row_version": 2},
            {**cook, "expected_plan_item_row_version": 2},
            {**cook, "plan_item_id": "plan-2"},
        ):
            with self.assertRaisesRegex(ValueError, "不能在确认阶段修改"):
                draft_operation_registry.validate_approval_value("recipe_cook", cook, mutated)

        # 4. meal_log create with linked planItemId
        meal_create = {
            "draftType": "meal_log",
            "schemaVersion": "meal_log_operation.v1",
            "action": "create",
            "payload": {
                "date": date.today().isoformat(),
                "mealType": "dinner",
                "foods": [{"foodId": "food-1", "name": "番茄炒蛋", "servings": 1}],
                "planItemId": "plan-1",
                "expectedPlanItemRowVersion": 1,
                "mediaIds": [],
            },
        }
        draft_operation_registry.validate_approval_value("meal_log", meal_create, deepcopy(meal_create))
        for mutated_payload in (
            {**meal_create["payload"], "planItemId": "plan-2"},
            {**meal_create["payload"], "planItemId": None},
            {**meal_create["payload"], "expectedPlanItemRowVersion": 2},
            {**meal_create["payload"], "expectedPlanItemRowVersion": True},
            {**meal_create["payload"], "expected_plan_item_row_version": 2},
        ):
            mutated = {**meal_create, "payload": mutated_payload}
            with self.assertRaisesRegex(ValueError, "确认阶段不能修改"):
                draft_operation_registry.validate_approval_value("meal_log", meal_create, mutated)

    def test_executors_enforce_integer_occ_across_all_mutation_domains(self) -> None:
        with self.SessionLocal() as db:
            food, ingredient, recipe, plan, shopping, meal_log, entry = self._seed_entities(db)

            # 1. meal_log create linked to planItemId rejects stale expectedPlanItemRowVersion
            with self.assertRaises(AIConflictError):
                execute_ai_operation_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    draft_type="meal_log",
                    payload={
                        "draftType": "meal_log",
                        "schemaVersion": "meal_log_operation.v1",
                        "action": "create",
                        "payload": {
                            "date": date.today().isoformat(),
                            "mealType": "dinner",
                            "participantUserIds": [self.user.id],
                            "foods": [{"foodId": food.id, "name": food.name, "servings": 1}],
                            "notes": "",
                            "mood": "",
                            "mediaIds": [],
                            "planItemId": plan.id,
                            "expectedPlanItemRowVersion": int(plan.row_version) + 99,
                        },
                    },
                    operation_idempotency_key="m1-06c-meal-log-stale-plan",
                )

            # 2. recipe_cook rejects stale expectedPlanItemRowVersion even when recipe version matches
            with self.assertRaises(AIConflictError):
                execute_ai_operation_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    draft_type="recipe_cook",
                    payload={
                        "draftType": "recipe_cook",
                        "schemaVersion": "recipe_cook_operation.v2",
                        "recipeId": recipe.id,
                        "title": recipe.title,
                        "expectedRowVersion": int(recipe.row_version),
                        "before": {},
                        "servings": 1,
                        "date": date.today().isoformat(),
                        "mealType": "dinner",
                        "participantUserIds": [self.user.id],
                        "planItemId": plan.id,
                        "expectedPlanItemRowVersion": int(plan.row_version) + 99,
                        "previewItems": [],
                        "shortages": [],
                        "inventoryBoundaries": [],
                    },
                    operation_idempotency_key="m1-06c-cook-stale-plan",
                )

            # 3. meal_log update_composition preserves MealLogConflictError on stale version
            with self.assertRaises(MealLogConflictError):
                execute_ai_operation_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    draft_type="meal_log",
                    payload={
                        "draftType": "meal_log",
                        "schemaVersion": "meal_log_operation.v1",
                        "action": "update_composition",
                        "targetId": meal_log.id,
                        "expectedRowVersion": int(meal_log.row_version) + 99,
                        "before": {"foods": []},
                        "payload": {
                            "foods": [{"entryId": entry.id, "foodId": food.id, "servings": 1, "note": ""}],
                            "inventoryAdjustment": "none",
                        },
                    },
                    operation_idempotency_key="m1-06c-meal-comp-stale",
                )

            # 4. ingredient transition_tracking_mode preserves InventoryConflictError on stale version
            with self.assertRaises(InventoryConflictError):
                execute_ai_operation_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    draft_type="ingredient_profile",
                    payload={
                        "draftType": "ingredient_profile",
                        "schemaVersion": "ingredient_profile_operation.v1",
                        "operations": [
                            {
                                "operationId": "op-trans-stale",
                                "action": "transition_tracking_mode",
                                "targetId": ingredient.id,
                                "expectedRowVersion": int(ingredient.row_version) + 99,
                                "before": {},
                                "payload": {
                                    "target_mode": "not_track_quantity",
                                    "expected_ingredient_row_version": int(ingredient.row_version) + 99,
                                    "expected_state_row_version": None,
                                    "observed_batches": [],
                                    "presence_resolution": {
                                        "availability_level": "sufficient",
                                        "inventory_status": "fresh",
                                        "storage_location": "冷藏",
                                    },
                                    "exact_resolution": None,
                                },
                            }
                        ],
                    },
                    operation_idempotency_key="m1-06c-ing-transition-stale",
                )

            # 5. shopping_list, meal_plan, food_profile, recipe all reject stale integer versions
            for suffix, draft_type, stale_payload in (
                (
                    "shopping",
                    "shopping_list",
                    {
                        "draftType": "shopping_list",
                        "schemaVersion": "shopping_list_operation.v1",
                        "operations": [
                            {
                                "operationId": "op-shop-stale",
                                "action": "set_done",
                                "targetId": shopping.id,
                                "expectedRowVersion": int(shopping.row_version) + 99,
                                "payload": {"done": True},
                            }
                        ],
                    },
                ),
                (
                    "meal_plan",
                    "meal_plan",
                    {
                        "draftType": "meal_plan",
                        "schemaVersion": "meal_plan_operation.v1",
                        "operations": [
                            {
                                "operationId": "op-plan-stale",
                                "action": "set_status",
                                "targetId": plan.id,
                                "expectedRowVersion": int(plan.row_version) + 99,
                                "payload": {"status": "skipped"},
                            }
                        ],
                    },
                ),
                (
                    "food",
                    "food_profile",
                    {
                        "draftType": "food_profile",
                        "schemaVersion": "food_profile_operation.v1",
                        "action": "set_favorite",
                        "targetId": food.id,
                        "expectedRowVersion": int(food.row_version) + 99,
                        "before": {"favorite": bool(food.favorite)},
                        "payload": {"favorite": True},
                    },
                ),
                (
                    "recipe",
                    "recipe",
                    {
                        "draftType": "recipe",
                        "schemaVersion": "recipe_operation.v1",
                        "action": "delete",
                        "targetId": recipe.id,
                        "expectedRowVersion": int(recipe.row_version) + 99,
                        "before": {"title": recipe.title},
                        "payload": {"reason": "stale"},
                    },
                ),
            ):
                with self.subTest(domain=suffix):
                    with self.assertRaises(AIConflictError):
                        execute_ai_operation_draft(
                            db,
                            family_id=self.family.id,
                            user_id=self.user.id,
                            draft_type=draft_type,
                            payload=stale_payload,
                            operation_idempotency_key=f"m1-06c-stale-{suffix}",
                        )

    def _seed_pending_retry_favorite(self, db, *, suffix: str) -> tuple[Food, AIAgentRun, AITaskDraft]:
        now = utcnow()
        food = Food(
            id=f"food-retry-{suffix}",
            family_id=self.family.id,
            name=f"重试食物-{suffix}",
            type=FoodType.READY_MADE,
            category="测试",
            favorite=False,
            created_by=self.user.id,
            updated_by=self.user.id,
        )
        db.add(food)
        db.flush()
        service = AIApplicationService(db, provider=FakeChatProvider())
        conversation = service._get_or_create_conversation(
            family_id=self.family.id,
            user_id=self.user.id,
            conversation_id=None,
            prompt="收藏食物",
            quick_task=None,
        )
        message = AIMessage(
            id=f"msg-retry-{suffix}",
            family_id=self.family.id,
            conversation_id=conversation.id,
            role="assistant",
            content="",
            parts=[],
            status="failed",
            created_by=self.user.id,
        )
        run = AIAgentRun(
            id=f"run-retry-{suffix}",
            family_id=self.family.id,
            conversation_id=conversation.id,
            message_id=message.id,
            agent_key="workspace_orchestrator",
            feature_key="ai_workspace_chat",
            intent="food_profile",
            input_summary="收藏食物",
            context_summary={},
            output_summary="",
            status="failed",
            model="fake",
            input={"prompt": "收藏食物"},
            output={},
            tool_calls=[],
            auto_execution_attempted=True,
            created_by=self.user.id,
        )
        message.run_id = run.id
        payload = {
            "draftType": "food_profile",
            "schemaVersion": "food_profile_operation.v1",
            "action": "set_favorite",
            "targetId": food.id,
            "expectedRowVersion": int(food.row_version),
            "before": {"favorite": False},
            "payload": {"favorite": True},
        }
        draft = AITaskDraft(
            id=f"draft-retry-{suffix}",
            family_id=self.family.id,
            conversation_id=conversation.id,
            source_run_id=run.id,
            message_id=message.id,
            draft_type="food_profile",
            payload=payload,
            preview_summary="收藏食物",
            status="pending_retry",
            version=1,
            schema_version="food_profile_operation.v1",
            validation_errors=[],
            ai_metadata={},
            intent_clarity="explicit_complete",
            intent_evidence_json={
                "normalized_evidence": {},
                "verified_fields": ["action", "targetId", "payload.favorite"],
                "verified_values": {
                    "action": "set_favorite:true",
                    "targetId": food.id,
                    "payload.favorite": True,
                },
                "reason_codes": [],
            },
            payload_hash=derive_draft_payload_hash(payload),
            execution_route="policy_auto",
            policy_key="food.set_favorite",
            policy_version="food.set_favorite.v1",
            policy_reason_codes=[],
            idempotency_key=f"capture-retry-{suffix}",
            created_by=self.user.id,
            updated_by=self.user.id,
        )
        db.add_all([message, run, draft])
        db.flush()
        auth = resolve_effective_authorization(
            db,
            family_id=self.family.id,
            actor_user_id=self.user.id,
            action_key="food.set_favorite",
            policy_version="food.set_favorite.v1",
        )
        assert auth.source is not None
        op = AIOperation(
            id=f"op-retry-{suffix}",
            family_id=self.family.id,
            draft_id=draft.id,
            run_id=run.id,
            actor_user_id=self.user.id,
            operation_type="food.favorite",
            status="failed",
            execution_mode="policy_auto",
            authorization_source=auth.source,
            authorization_snapshot_json=dict(auth.snapshot),
            policy_key="food.set_favorite",
            policy_version="food.set_favorite.v1",
            policy_reason_codes=[],
            committed_payload_json=payload,
            business_entity_type="Food",
            business_entity_ids=[],
            idempotency_key=derive_draft_operation_idempotency_key(draft.id, draft.version),
            error_code="draft_commit_transient_database_error",
            error_message="temporary",
            failed_at=now,
        )
        db.add(op)
        run.auto_operation_id = op.id
        db.commit()
        return food, run, draft

    def test_retry_pending_locked_detects_stale_row_version_with_fresh_read_and_forces_entity_version(self) -> None:
        # Part A: Stale row_version bumped out-of-band is detected even when session identity map
        # holds an already-loaded stale Food instance (populate_existing=True).
        with self.SessionLocal() as db:
            food, run, draft = self._seed_pending_retry_favorite(db, suffix="fresh-read")
            cached_food = db.get(Food, food.id)
            assert cached_food is not None
            self.assertEqual(cached_food.row_version, 1)

            # Simulate concurrent external update bumping row_version in DB.
            with self.SessionLocal() as other_db:
                other_db.execute(
                    update(Food)
                    .where(Food.id == food.id)
                    .values(row_version=Food.row_version + 1, notes="并发修改")
                )
                other_db.commit()

            # Cached ORM object still sees version 1, yet retry must read fresh version 2 and reject!
            with self.assertRaisesRegex(AIConflictError, "自动执行目标或版本已变化"):
                DraftCommitCoordinator.retry_pending_locked(
                    db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    locked_run=run,
                    locked_draft=draft,
                    expected_payload_hash=draft.payload_hash,
                    now=utcnow(),
                )

        # Part B: Even if a concurrent update happens AFTER _recheck_policy_target and BEFORE the
        # domain executor's FOR UPDATE lock, retry forces concurrency_strategy="entity_version"
        # so the domain executor rejects the stale version instead of applying idempotent_set.
        with self.SessionLocal() as db:
            food, run, draft = self._seed_pending_retry_favorite(db, suffix="for-update-toctou")
            db.execute(
                update(Food)
                .where(Food.id == food.id)
                .values(row_version=Food.row_version + 1, notes="锁前抢先修改")
            )
            db.commit()

            captured_strategies: list[str] = []
            real_execute = execute_ai_operation_draft

            def spy_execute(*args, **kwargs):
                captured_strategies.append(str(kwargs.get("concurrency_strategy")))
                return real_execute(*args, **kwargs)

            with (
                patch.object(DraftCommitCoordinator, "_recheck_policy_target", return_value=None),
                patch(
                    "app.services.ai_operations.commit_coordinator.execute_ai_operation_draft",
                    side_effect=spy_execute,
                ),
            ):
                result = DraftCommitCoordinator.retry_pending_locked(
                    db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    locked_run=run,
                    locked_draft=draft,
                    expected_payload_hash=draft.payload_hash,
                    now=utcnow(),
                )
            self.assertEqual(captured_strategies, ["entity_version"])
            self.assertIsNotNone(result.projection)
            assert result.projection is not None
            self.assertEqual(result.projection.operation_status, "failed")
            db.commit()
            db.expire_all()
            operation = db.get(AIOperation, result.operation_id)
            assert operation is not None
            self.assertEqual(operation.status, "failed")
            self.assertEqual(operation.error_code, "draft_commit_domain_conflict")
            refreshed = db.get(Food, food.id)
            assert refreshed is not None
            self.assertFalse(refreshed.favorite)

    def test_canonicalize_completion_command_preserves_direct_cook_hash_contract(self) -> None:
        direct_cmd = RecipeCookCompletionCommand(
            completion_request_id="req-direct",
            family_id=self.family.id,
            actor_user_id=self.user.id,
            recipe_id="recipe-hash",
            cook_date=date(2026, 8, 24),
            meal_type=MealType.DINNER,
            servings=Decimal("2"),
            participant_user_ids=(self.user.id,),
            notes="",
            food_plan_item_id=None,
            expected_food_plan_item_row_version=None,
        )
        direct_canonical = canonicalize_completion_command(direct_cmd)
        self.assertIn("food_plan_item_base_updated_at", direct_canonical)
        self.assertIsNone(direct_canonical["food_plan_item_base_updated_at"])
        self.assertNotIn("expected_food_plan_item_row_version", direct_canonical)

        plan_cmd = RecipeCookCompletionCommand(
            completion_request_id="req-plan",
            family_id=self.family.id,
            actor_user_id=self.user.id,
            recipe_id="recipe-hash",
            cook_date=date(2026, 8, 24),
            meal_type=MealType.DINNER,
            servings=Decimal("2"),
            participant_user_ids=(self.user.id,),
            notes="",
            food_plan_item_id="plan-1",
            expected_food_plan_item_row_version=4,
        )
        plan_canonical = canonicalize_completion_command(plan_cmd)
        self.assertEqual(plan_canonical["expected_food_plan_item_row_version"], 4)

    def test_commit_coordinator_classifies_meal_log_and_ingredient_conflicts_as_domain_conflict(self) -> None:
        from sqlalchemy.orm.exc import StaleDataError

        with self.SessionLocal() as db:
            food, ingredient, _recipe, _plan, _shopping, meal_log, entry = self._seed_entities(db)
            db.commit()

            # 1. Stale meal_log.update_composition through real approval -> commit_coordinator
            service, draft, approval = self._create_ai_approval_for_test(
                db,
                draft_type="meal_log",
                payload={
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "update_composition",
                    "targetId": meal_log.id,
                    "expectedRowVersion": int(meal_log.row_version) + 99,
                    "before": {"foods": []},
                    "payload": {
                        "foods": [{"entryId": entry.id, "foodId": food.id, "servings": 1, "note": ""}],
                        "inventoryAdjustment": "none",
                    },
                },
                suffix="coord-meal-comp-stale",
            )
            result = self._approve_ai_approval_for_test(service, draft=draft, approval=approval)
            self.assertEqual(result["operation"]["error_code"], "draft_commit_domain_conflict")
            self.assertEqual(result["draft"]["status"], "execution_failed")
            self.assertEqual(result["approval"]["status"], "approved")
            self.assertFalse(result["approval"]["approval_type"].endswith(".retry"))
            self.assertIs(result["result_part"]["card"]["data"]["canRetryOriginal"], False)

            # 2. StaleDataError inside update_meal_composition maps to domain conflict, NOT database error
            service2, draft2, approval2 = self._create_ai_approval_for_test(
                db,
                draft_type="meal_log",
                payload={
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "update_composition",
                    "targetId": meal_log.id,
                    "expectedRowVersion": int(meal_log.row_version),
                    "before": {"foods": []},
                    "payload": {
                        "foods": [{"entryId": entry.id, "foodId": food.id, "servings": 1, "note": ""}],
                        "inventoryAdjustment": "none",
                    },
                },
                suffix="coord-meal-comp-staledata",
            )
            with patch(
                "app.services.ai_operations.meal_logs.update_meal_composition",
                side_effect=StaleDataError("stale row"),
            ):
                result2 = self._approve_ai_approval_for_test(service2, draft=draft2, approval=approval2)
            self.assertEqual(result2["operation"]["error_code"], "draft_commit_domain_conflict")
            self.assertEqual(result2["draft"]["status"], "execution_failed")
            self.assertFalse(result2["approval"]["approval_type"].endswith(".retry"))
            self.assertIs(result2["result_part"]["card"]["data"]["canRetryOriginal"], False)

            # 3. Stale ingredient_profile.transition_tracking_mode through real approval -> commit_coordinator
            service3, draft3, approval3 = self._create_ai_approval_for_test(
                db,
                draft_type="ingredient_profile",
                payload={
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-coord-trans-stale",
                            "action": "transition_tracking_mode",
                            "targetId": ingredient.id,
                            "expectedRowVersion": int(ingredient.row_version) + 99,
                            "before": {"quantity_tracking_mode": "track_quantity"},
                            "payload": {
                                "target_mode": "not_track_quantity",
                                "expected_ingredient_row_version": int(ingredient.row_version) + 99,
                                "expected_state_row_version": None,
                                "observed_batches": [],
                                "presence_resolution": {
                                    "availability_level": "sufficient",
                                    "inventory_status": "fresh",
                                    "storage_location": "冷藏",
                                },
                                "exact_resolution": None,
                            },
                        }
                    ],
                },
                suffix="coord-ing-transition-stale",
            )
            result3 = self._approve_ai_approval_for_test(service3, draft=draft3, approval=approval3)
            self.assertEqual(result3["operation"]["error_code"], "draft_commit_domain_conflict")
            self.assertEqual(result3["draft"]["status"], "execution_failed")
            self.assertFalse(result3["approval"]["approval_type"].endswith(".retry"))
            self.assertIs(result3["result_part"]["card"]["data"]["canRetryOriginal"], False)

    def test_shopping_list_multi_op_same_target_succeeds_and_delete_then_update_fails_closed(self) -> None:
        with self.SessionLocal() as db:
            _food, ingredient, _recipe, _plan, shopping, _meal_log, _entry = self._seed_entities(db)
            shopping.done = True
            db.flush()
            start_version = int(shopping.row_version)

            # 1. [set_done, update] on same targetId using same pre-batch expectedRowVersion succeeds atomically.
            receipt = execute_ai_operation_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                draft_type="shopping_list",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-1",
                            "action": "set_done",
                            "targetId": shopping.id,
                            "expectedRowVersion": start_version,
                            "payload": {"done": False},
                        },
                        {
                            "operationId": "op-2",
                            "action": "update",
                            "targetId": shopping.id,
                            "expectedRowVersion": start_version,
                            "payload": {
                                "title": shopping.title,
                                "ingredient_id": ingredient.id,
                                "food_id": None,
                                "quantity": 6,
                                "unit": shopping.unit,
                                "reason": "多步同项更新",
                            },
                        },
                    ],
                },
                operation_idempotency_key="m1-06c-shop-multi-op-ok",
            )
            db.flush()
            self.assertFalse(shopping.done)
            self.assertEqual(shopping.quantity, Decimal("6"))
            self.assertEqual(len(receipt.business_entity["operations"]), 2)

            # 2. [delete, update] on same targetId must fail closed instead of updating a deleted ghost ORM object.
            current_version = int(shopping.row_version)
            with self.assertRaisesRegex(AIConflictError, "不存在或已被删除"):
                execute_ai_operation_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    draft_type="shopping_list",
                    payload={
                        "draftType": "shopping_list",
                        "schemaVersion": "shopping_list_operation.v1",
                        "operations": [
                            {
                                "operationId": "op-del",
                                "action": "delete",
                                "targetId": shopping.id,
                                "expectedRowVersion": current_version,
                                "payload": {"reason": "删除"},
                            },
                            {
                                "operationId": "op-upd-after-del",
                                "action": "update",
                                "targetId": shopping.id,
                                "expectedRowVersion": current_version,
                                "payload": {
                                    "title": shopping.title,
                                    "ingredient_id": ingredient.id,
                                    "food_id": None,
                                    "quantity": 9,
                                    "unit": shopping.unit,
                                    "reason": "删后更新不应成功",
                                },
                            },
                        ],
                    },
                    operation_idempotency_key="m1-06c-shop-del-then-upd",
                )
            db.rollback()

    def test_legacy_plan_item_base_updated_at_is_rejected_in_both_phases_and_hides_internal_keys(self) -> None:
        with self.SessionLocal() as db:
            food, _ingredient, _recipe, _plan, _shopping, _meal_log, _entry = self._seed_entities(db)

            legacy_unlinked_create = {
                "draftType": "meal_log",
                "schemaVersion": "meal_log_operation.v1",
                "action": "create",
                "payload": {
                    "date": date.today().isoformat(),
                    "mealType": "dinner",
                    "participantUserIds": [self.user.id],
                    "foods": [{"foodId": food.id, "name": food.name, "servings": 1}],
                    "notes": "升级前草稿",
                    "mood": "",
                    "mediaIds": [],
                    "planItemId": None,
                    "planItemBaseUpdatedAt": None,
                },
            }
            # Both proposal and approval phases fail closed on any legacy timestamp field.
            with self.assertRaisesRegex(ValueError, "不再支持旧时间戳并发字段"):
                normalize_meal_log_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload=legacy_unlinked_create,
                    phase="proposal",
                )
            with self.assertRaises(ValueError) as unlinked_approval_err:
                normalize_meal_log_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload=legacy_unlinked_create,
                    phase="approval",
                )
            self.assertNotIn("planItemBaseUpdatedAt", str(unlinked_approval_err.exception))

            # Non-null legacy timestamp in approval phase fails closed WITHOUT leaking internal English key name.
            with self.assertRaises(ValueError) as raised:
                normalize_food_profile_draft_for_tools(
                    db,
                    family_id=self.family.id,
                    payload={
                        "action": "set_favorite",
                        "targetId": food.id,
                        "baseUpdatedAt": food.updated_at.isoformat(),
                        "payload": {"favorite": True},
                    },
                    phase="approval",
                )
            self.assertNotIn("baseUpdatedAt", str(raised.exception))
            self.assertIn("重新生成草稿", str(raised.exception))

    def test_recipe_cook_requires_expected_row_version_and_blocks_food_plan_item_id_alias(self) -> None:
        from app.services.ai_operations.recipe_cook import (
            execute_recipe_cook_draft,
            recipe_cook_command_from_ai_payload,
        )

        # 1. Approval validator blocks food_plan_item_id and expected_food_plan_item_row_version injection.
        cook = {
            "draftType": "recipe_cook",
            "schemaVersion": "recipe_cook_operation.v2",
            "recipeId": "recipe-1",
            "title": "番茄炒蛋",
            "expectedRowVersion": 1,
            "before": {},
            "servings": 2,
            "participantUserIds": ["user-1"],
            "planItemId": None,
            "expectedPlanItemRowVersion": None,
            "previewItems": [],
            "shortages": [],
            "inventoryBoundaries": [],
        }
        for alias, value in (
            ("food_plan_item_id", "plan-injected"),
            ("expected_food_plan_item_row_version", 1),
        ):
            with self.assertRaisesRegex(ValueError, "不能在确认阶段修改"):
                draft_operation_registry.validate_approval_value(
                    "recipe_cook", cook, {**cook, alias: value}
                )

        # 2. Command builder and executor reject missing expectedRowVersion instead of skipping recipe OCC.
        with self.assertRaisesRegex(AIConflictError, "expectedRowVersion"):
            recipe_cook_command_from_ai_payload(
                family_id=self.family.id,
                user_id=self.user.id,
                completion_request_id="req-missing-recipe-ver",
                payload={
                    "recipeId": "recipe-any",
                    "servings": 2,
                    "inventoryBoundaries": [],
                    "previewItems": [],
                    "shortages": [],
                },
            )
        with self.SessionLocal() as db:
            _food, _ingredient, recipe, _plan, _shopping, _meal_log, _entry = self._seed_entities(db)
            with self.assertRaisesRegex(AIConflictError, "expectedRowVersion"):
                execute_recipe_cook_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "recipe_cook",
                        "schemaVersion": "recipe_cook_operation.v2",
                        "recipeId": recipe.id,
                        "servings": 1,
                        "date": date.today().isoformat(),
                        "mealType": "dinner",
                        "inventoryBoundaries": [],
                        "previewItems": [],
                        "shortages": [],
                    },
                    operation_idempotency_key="req-exec-missing-recipe-ver",
                )

    def test_operation_list_shape_switch_double_key_conflicts_and_transition_bool_rejected(self) -> None:
        from pydantic import ValidationError
        from app.schemas.ingredients import IngredientTrackingModeTransitionRequest
        from app.services.ai_operations.recipe_cook import recipe_cook_command_from_ai_payload
        from app.services.food_plan_locking import FoodPlanConflict, _intent_from_operation

        # 1. _validate_operation_list_value rejects switching operations <-> items.
        op_draft = {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list_operation.v1",
            "operations": [
                {
                    "operationId": "op-1",
                    "action": "set_done",
                    "targetId": "item-1",
                    "expectedRowVersion": 1,
                    "payload": {"done": True},
                }
            ],
        }
        items_draft = {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list.v1",
            "items": [{"title": "鸡蛋", "quantity": 1, "unit": "盒"}],
        }
        with self.assertRaisesRegex(ValueError, "草稿结构"):
            draft_operation_registry.validate_approval_value("shopping_list", op_draft, items_draft)
        with self.assertRaisesRegex(ValueError, "草稿结构"):
            draft_operation_registry.validate_approval_value("shopping_list", items_draft, op_draft)

        # 2. Conflicting camel/snake double keys rejected across execution/locking/retry paths.
        with self.assertRaisesRegex(ValueError, "不一致"):
            recipe_cook_command_from_ai_payload(
                family_id=self.family.id,
                user_id=self.user.id,
                completion_request_id="req-double-key",
                payload={
                    "recipeId": "recipe-any",
                    "expectedRowVersion": 1,
                    "expected_row_version": 999,
                    "servings": 1,
                    "inventoryBoundaries": [],
                    "previewItems": [],
                    "shortages": [],
                },
            )
        with self.assertRaises(FoodPlanConflict):
            _intent_from_operation(
                {
                    "action": "set_status",
                    "targetId": "plan-1",
                    "expectedRowVersion": 1,
                    "expected_row_version": 999,
                    "payload": {"status": "skipped"},
                }
            )
        with self.SessionLocal() as db:
            food, ingredient, _recipe, _plan, _shopping, _meal_log, _entry = self._seed_entities(db)
            fake_draft = AITaskDraft(
                id="draft-double-key-retry",
                family_id=self.family.id,
                conversation_id="conv-1",
                draft_type="food_profile",
                payload={
                    "action": "set_favorite",
                    "targetId": food.id,
                    "expectedRowVersion": int(food.row_version),
                    "expected_row_version": int(food.row_version) + 99,
                },
                preview_summary="",
                status="pending_retry",
                version=1,
                schema_version="food_profile_operation.v1",
                validation_errors=[],
                ai_metadata={},
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            self.assertFalse(DraftCommitCoordinator._retry_target_versions_match(db, draft=fake_draft))

            # 3. transition_tracking_mode rejects bool (True == 1) in schema, normalizer, and approval validator.
            with self.assertRaises(ValidationError):
                IngredientTrackingModeTransitionRequest.model_validate(
                    {
                        "expected_ingredient_row_version": True,
                        "target_mode": "not_track_quantity",
                        "presence_resolution": {
                            "availability_level": "sufficient",
                            "inventory_status": "fresh",
                            "storage_location": "冷藏",
                        },
                    }
                )
            with self.assertRaises(ValidationError):
                IngredientTrackingModeTransitionRequest.model_validate(
                    {
                        "expected_ingredient_row_version": 1,
                        "target_mode": "not_track_quantity",
                        "observed_batches": [
                            {"inventory_item_id": "inv-1", "expected_row_version": True}
                        ],
                        "presence_resolution": {
                            "availability_level": "sufficient",
                            "inventory_status": "fresh",
                            "storage_location": "冷藏",
                        },
                    }
                )
            with self.assertRaisesRegex(ValueError, "expected_ingredient_row_version"):
                normalize_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    payload={
                        "draftType": "ingredient_profile",
                        "schemaVersion": "ingredient_profile_operation.v1",
                        "operations": [
                            {
                                "operationId": "op-bool-reject",
                                "action": "transition_tracking_mode",
                                "targetId": ingredient.id,
                                "expectedRowVersion": int(ingredient.row_version),
                                "payload": {
                                    "target_mode": "not_track_quantity",
                                    "expected_ingredient_row_version": True,
                                    "presence_resolution": {
                                        "availability_level": "sufficient",
                                        "inventory_status": "fresh",
                                        "storage_location": "冷藏",
                                    },
                                },
                            }
                        ],
                    },
                )
            original_transition = {
                "draftType": "ingredient_profile",
                "schemaVersion": "ingredient_profile_operation.v1",
                "operations": [
                    {
                        "operationId": "op-orig-trans",
                        "action": "transition_tracking_mode",
                        "targetId": ingredient.id,
                        "expectedRowVersion": 1,
                        "before": {"quantity_tracking_mode": "track_quantity"},
                        "payload": {
                            "target_mode": "not_track_quantity",
                            "expected_ingredient_row_version": 1,
                            "expected_state_row_version": 1,
                            "observed_batches": [{"inventory_item_id": "inv-1", "expected_row_version": 1}],
                        },
                    }
                ],
            }
            orig_op = original_transition["operations"][0]
            for field_name, tampered_payload in (
                ("expected_ingredient_row_version", {**orig_op["payload"], "expected_ingredient_row_version": True}),
                ("expected_state_row_version", {**orig_op["payload"], "expected_state_row_version": True}),
                ("observed_batches", {**orig_op["payload"], "observed_batches": [{"inventory_item_id": "inv-1", "expected_row_version": True}]}),
            ):
                with self.subTest(field=field_name):
                    with self.assertRaisesRegex(ValueError, "并发边界"):
                        draft_operation_registry.validate_approval_value(
                            "ingredient_profile",
                            original_transition,
                            {
                                **original_transition,
                                "operations": [{**orig_op, "payload": tampered_payload}],
                            },
                        )

    def test_meal_log_tool_schema_accepts_operation_create_and_update_composition(self) -> None:
        from app.ai.tools.validation import validate_json_value

        definition = build_workspace_tool_registry().get("meal_log.create_draft")
        validate_json_value(
            {
                "draft": {
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "create",
                    "payload": {
                        "date": date.today().isoformat(),
                        "mealType": "dinner",
                        "foods": [{"foodId": "food-1", "name": "番茄炒蛋", "servings": 1, "note": ""}],
                        "planItemId": "plan-1",
                        "expectedPlanItemRowVersion": 2,
                    },
                }
            },
            definition.input_schema,
            location="meal_log.create_draft input",
        )
        validate_json_value(
            {
                "draft": {
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "update_composition",
                    "targetId": "meal-log-1",
                    "expectedRowVersion": 3,
                    "payload": {
                        "foods": [{"entryId": "entry-1", "foodId": "food-1", "servings": 1.5}],
                        "inventoryAdjustment": "none",
                    },
                }
            },
            definition.input_schema,
            location="meal_log.create_draft input",
        )

    def test_meal_log_operation_create_passes_tool_executor_output_validation(self) -> None:
        from app.ai.tools.base import ToolContext
        from app.ai.tools.executor import ToolExecutor
        from app.services.ai_operations.meal_logs import execute_meal_log_draft

        with self.SessionLocal() as db:
            food = Food(
                id="food-op-create-tool",
                family_id=self.family.id,
                name="清炒西兰花",
                type=FoodType.SELF_MADE,
                category="家常菜",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(food)
            db.commit()

            executor = ToolExecutor(
                build_workspace_tool_registry(),
                ToolContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-op-create-tool",
                    run_id="run-op-create-tool",
                ),
            )
            result = executor.call(
                "meal_log.create_draft",
                {
                    "draft": {
                        "draftType": "meal_log",
                        "schemaVersion": "meal_log_operation.v1",
                        "action": "create",
                        "payload": {
                            "date": date.today().isoformat(),
                            "mealType": "dinner",
                            "foods": [
                                {
                                    "foodId": food.id,
                                    "name": food.name,
                                    "servings": 1,
                                    "note": "少盐",
                                }
                            ],
                        },
                    }
                },
            )
            draft = result["draft"]
            self.assertEqual(draft["schemaVersion"], "meal_log_operation.v1")
            self.assertEqual(draft["action"], "create")
            self.assertNotIn("draftType", draft["payload"])
            self.assertNotIn("schemaVersion", draft["payload"])
            self.assertEqual(result["itemCount"], 1)

            created_entity, entity_ids = execute_meal_log_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload=draft,
            )
            db.commit()
            self.assertEqual(len(entity_ids), 1)
            self.assertEqual(created_entity["food_entries"][0]["food_id"], food.id)
