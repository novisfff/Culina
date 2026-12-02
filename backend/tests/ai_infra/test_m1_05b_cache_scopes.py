from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from pydantic import TypeAdapter, ValidationError

from ._support import AIAgentInfraTestCase

from app.core.enums import (
    Difficulty,
    FoodType,
    InventoryOperationChangeType,
    InventoryOperationEntityType,
    InventoryOperationStatus,
    InventoryOperationType,
    InventoryStatus,
    MealType,
    UserRole,
)
from app.models.domain import (
    AIOperation,
    Food,
    InventoryItem,
    InventoryOperation,
    InventoryOperationLine,
    MealLog,
    MealLogFood,
    Recipe,
    RecipeCookLog,
)
from app.schemas.ai import AIApprovalDecisionResponse, AIOperationResultCardDataDTO
from app.schemas.ai_auto_execution import AIOperationResultProjectionOut, AIRevertResponseDTO
from app.schemas.inventory_intake import InventoryIntakeItemRequest, InventoryIntakeRequest
from app.services.ai_auto_execution.policy_types import (
    AI_CACHE_SCOPES,
    VALID_AI_CACHE_SCOPES,
    normalize_ai_cache_scopes,
)
from app.services.ai_operations.commit_coordinator import DraftCommitCoordinator
from app.services.ai_operations.draft_specs.recipes import _execute_recipe, _execute_recipe_cook
from app.services.ai_operations.meal_logs import execute_meal_log_draft_receipt
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.ai_revert.adapters.inventory_operation_ref import InventoryOperationRefAdapter
from app.services.ai_revert.adapters.meal_rating import MealRatingRevertAdapter
from app.services.ai_revert.coordinator import (
    VALID_CACHE_SCOPES,
    AIRevertCoordinator,
    _normalize_cache_scopes,
)
from app.services.ai_revert.types import AIRevertContext, AIRevertResult
from app.services.inventory_intake import apply_inventory_intake


NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class M105BCacheScopesTestCase(AIAgentInfraTestCase):
    def test_single_source_of_truth_for_ai_cache_scopes(self) -> None:
        self.assertIn("recipe", AI_CACHE_SCOPES)
        self.assertEqual(VALID_AI_CACHE_SCOPES, frozenset(AI_CACHE_SCOPES))
        self.assertEqual(VALID_CACHE_SCOPES, VALID_AI_CACHE_SCOPES)

        projection = AIOperationResultProjectionOut(
            draft_id="draft-1",
            operation_id="op-1",
            result_status="completed",
            execution_mode="manual_approval",
            operation_status="completed",
            execution_explanation="已按你的确认执行。",
            revert_availability="unsupported",
            revertible_until=None,
            revert_blocked_code=None,
            server_now=NOW,
            entities=[],
            cache_scopes=["recipe", "food", "ai_conversation"],
        )
        self.assertEqual(projection.cache_scopes, ["recipe", "food", "ai_conversation"])

        card = AIOperationResultCardDataDTO(
            actionSummary="已创建菜谱",
            entityCount=1,
            entityCountLabel="1 个菜谱",
            workspaceLabel="菜谱库",
            workspaceHint="去菜谱库查看",
            cache_scopes=["recipe", "food", "ai_conversation"],
        )
        self.assertEqual(card.cache_scopes, ["recipe", "food", "ai_conversation"])

        revert_dto = AIRevertResponseDTO(
            projection=projection,
            result_card={
                "id": "operation-result:draft-1",
                "type": "operation_result",
                "title": "结果",
                "data": {},
            },
            cache_scopes=["recipe", "food", "ai_conversation"],
            server_now=NOW,
            replayed=False,
        )
        self.assertEqual(revert_dto.cache_scopes, ["recipe", "food", "ai_conversation"])

        decision_scopes_adapter = TypeAdapter(
            AIApprovalDecisionResponse.model_fields["cache_scopes"].annotation
        )
        self.assertEqual(
            decision_scopes_adapter.validate_python(["recipe", "food", "ai_conversation"]),
            ["recipe", "food", "ai_conversation"],
        )

        for bad_scope in ("not-a-scope", "recipes"):
            with self.assertRaises(ValidationError):
                AIOperationResultProjectionOut(
                    draft_id="draft-1",
                    operation_id="op-1",
                    result_status="completed",
                    execution_mode="manual_approval",
                    operation_status="completed",
                    execution_explanation="已按你的确认执行。",
                    revert_availability="unsupported",
                    revertible_until=None,
                    revert_blocked_code=None,
                    server_now=NOW,
                    entities=[],
                    cache_scopes=[bad_scope],  # type: ignore[list-item]
                )
            with self.assertRaises(ValidationError):
                AIOperationResultCardDataDTO(
                    actionSummary="已创建菜谱",
                    entityCount=1,
                    entityCountLabel="1 个菜谱",
                    workspaceLabel="菜谱库",
                    workspaceHint="去菜谱库查看",
                    cache_scopes=[bad_scope],  # type: ignore[list-item]
                )
            with self.assertRaises(ValidationError):
                decision_scopes_adapter.validate_python([bad_scope])
            self.assertEqual(
                _normalize_cache_scopes(["recipe", bad_scope]),
                ("recipe", "ai_conversation"),
            )
            self.assertEqual(
                normalize_ai_cache_scopes(["recipe", bad_scope, "recipe"]),
                ("recipe", "ai_conversation"),
            )

        self.assertEqual(normalize_ai_cache_scopes("not-a-list"), ("ai_conversation",))

        replayed_op = AIOperation(
            id="op-replay-scopes",
            family_id=self.family.id,
            draft_id="draft-1",
            operation_type="recipe.create",
            status="completed",
            result_json={
                "business_entity": {"id": "recipe-1"},
                "entity_ids": ["recipe-1"],
                "cache_scopes": ["recipe", "legacy_unknown", "recipe"],
            },
        )
        replayed_receipt = DraftCommitCoordinator._receipt_from_operation(replayed_op)
        self.assertEqual(replayed_receipt.cache_scopes, ("recipe", "ai_conversation"))

        AIRevertCoordinator._validate_adapter_result(
            AIRevertResult(
                result_json={},
                entities=(),
                cache_scopes=("recipe", "food", "ai_conversation"),
            )
        )
        with self.assertRaises(ValueError):
            AIRevertCoordinator._validate_adapter_result(
                AIRevertResult(
                    result_json={},
                    entities=(),
                    cache_scopes=("invalid_scope",),  # type: ignore[arg-type]
                )
            )

    def test_recipe_draft_specs_emit_recipe_scope_across_create_update_delete_and_cook(self) -> None:
        with self.SessionLocal() as db:
            recipe = Recipe(
                id="recipe-scope-test",
                family_id=self.family.id,
                title="清炒西蓝花",
                servings=2,
                prep_minutes=10,
                difficulty=Difficulty.EASY,
                tips="",
                scene_tags=[],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(recipe)
            db.commit()

            # Non-rename update -> ("recipe", "food", "ai_conversation")
            update_same_ctx = DraftExecuteContext(
                db=db,
                draft_type="recipe",
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "action": "update",
                    "targetId": recipe.id,
                    "before": {"title": "清炒西蓝花"},
                },
                operation_idempotency_key="m1-05b-upd-same",
            )
            with patch(
                "app.services.ai_operations.draft_specs.recipes.execute_recipe_draft",
                return_value=recipe,
            ):
                same_receipt = _execute_recipe(update_same_ctx)
            self.assertEqual(same_receipt.cache_scopes, ("recipe", "food", "ai_conversation"))

            # Rename update -> also includes "meal_plan" because synced Food.name changes
            renamed_recipe = Recipe(
                id=recipe.id,
                family_id=self.family.id,
                title="蒜蓉西蓝花",
                servings=2,
                prep_minutes=10,
                difficulty=Difficulty.EASY,
                tips="",
                scene_tags=[],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            renamed_recipe.created_at = NOW
            renamed_recipe.updated_at = NOW
            update_rename_ctx = DraftExecuteContext(
                db=db,
                draft_type="recipe",
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "action": "update",
                    "targetId": recipe.id,
                    "before": {"title": "清炒西蓝花"},
                },
                operation_idempotency_key="m1-05b-upd-rename",
            )
            with patch(
                "app.services.ai_operations.draft_specs.recipes.execute_recipe_draft",
                return_value=renamed_recipe,
            ):
                rename_receipt = _execute_recipe(update_rename_ctx)
            self.assertEqual(
                rename_receipt.cache_scopes,
                ("recipe", "food", "meal_plan", "ai_conversation"),
            )

            delete_ctx = DraftExecuteContext(
                db=db,
                draft_type="recipe",
                family_id=self.family.id,
                user_id=self.user.id,
                payload={"action": "delete", "targetId": recipe.id, "before": {"title": "清炒西蓝花"}},
                operation_idempotency_key="m1-05b-del",
            )
            with patch("app.services.ai_operations.draft_specs.recipes.execute_recipe_draft"):
                delete_receipt = _execute_recipe(delete_ctx)
            self.assertEqual(delete_receipt.cache_scopes, ("recipe", "food", "ai_conversation"))

            cook_ctx = DraftExecuteContext(
                db=db,
                draft_type="recipe_cook",
                family_id=self.family.id,
                user_id=self.user.id,
                payload={},
                operation_idempotency_key="m1-05b-cook",
            )
            with patch(
                "app.services.ai_operations.draft_specs.recipes.execute_recipe_cook_draft",
                return_value=(
                    {"plan_item_id": "plan-1", "consumed_items": [{"ingredient_id": "ing-1"}]},
                    ["cook-1"],
                ),
            ):
                cook_receipt = _execute_recipe_cook(cook_ctx)
            self.assertEqual(
                cook_receipt.cache_scopes,
                ("recipe", "meal_log", "meal_plan", "inventory", "ai_conversation"),
            )

    def test_meal_rating_and_revert_emit_recipe_scope_when_cook_log_rating_touched(self) -> None:
        with self.SessionLocal() as db:
            recipe = Recipe(
                id="recipe-rating-scope",
                family_id=self.family.id,
                title="红烧茄子",
                servings=2,
                prep_minutes=20,
                difficulty=Difficulty.MEDIUM,
                tips="",
                scene_tags=[],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            food = Food(
                id="food-rating-scope",
                family_id=self.family.id,
                name=recipe.title,
                type=FoodType.SELF_MADE,
                category="家常菜",
                recipe_id=recipe.id,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            meal_log = MealLog(
                id="meal-rating-scope",
                family_id=self.family.id,
                date=date(2026, 12, 1),
                meal_type=MealType.DINNER,
                participant_user_ids=[self.user.id],
                notes="",
                mood="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            entry = MealLogFood(
                id="entry-rating-scope",
                meal_log_id=meal_log.id,
                food_id=food.id,
                servings=Decimal("1"),
                rating=Decimal("4.0"),
                note="",
            )
            cook_log = RecipeCookLog(
                id="cook-rating-scope",
                family_id=self.family.id,
                recipe_id=recipe.id,
                meal_log_id=meal_log.id,
                cook_date=date(2026, 12, 1),
                meal_type=MealType.DINNER,
                servings=Decimal("2"),
                result_note="",
                adjustments="",
                rating=4,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([recipe, food, meal_log, entry, cook_log])
            db.commit()

            rate_receipt = execute_meal_log_draft_receipt(
                DraftExecuteContext(
                    db=db,
                    draft_type="meal_log",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "meal_log",
                        "schemaVersion": "meal_log_operation.v1",
                        "action": "rate_food",
                        "targetId": meal_log.id,
                        "expectedRowVersion": int(meal_log.row_version),
                        "before": {"foodEntryRatings": [{"id": entry.id, "rating": 4.0}]},
                        "payload": {"foodEntryRatings": [{"id": entry.id, "rating": None}]},
                    },
                    operation_idempotency_key="m1-05b-rate-clear",
                )
            )
            db.commit()
            self.assertEqual(rate_receipt.cache_scopes, ("meal_log", "recipe", "ai_conversation"))
            self.assertEqual(rate_receipt.revert_adapter_key, "meal_log.rating.v1")
            assert rate_receipt.revert_context is not None

            revert_result = MealRatingRevertAdapter().revert(
                AIRevertContext(
                    db=db,
                    operation=SimpleNamespace(
                        revert_context_json=rate_receipt.revert_context,
                        business_entity_ids=list(rate_receipt.entity_ids),
                    ),
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    now=NOW,
                )
            )
            db.commit()
            self.assertEqual(revert_result.cache_scopes, ("recipe", "meal_log", "ai_conversation"))

    def test_inventory_operation_ref_adapter_derives_cache_scopes_from_operation_lines(self) -> None:
        # 1. Real unmocked FOOD stock intake -> revert derives ("food", "inventory", "ai_conversation").
        with self.SessionLocal() as db:
            ready_food = Food(
                id="food-ready-revert-scope",
                family_id=self.family.id,
                name="盒装酸奶",
                type=FoodType.READY_MADE,
                category="乳品",
                default_unit="盒",
                default_storage="冷藏",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(ready_food)
            db.flush()
            db.add(
                InventoryItem(
                    id="inv-ready-revert-scope-initial",
                    family_id=self.family.id,
                    target_type="food",
                    ingredient_id=None,
                    food_id=ready_food.id,
                    quantity=Decimal("1"),
                    consumed_quantity=Decimal("0"),
                    disposed_quantity=Decimal("0"),
                    unit="盒",
                    entered_quantity=Decimal("1"),
                    entered_unit="盒",
                    status=InventoryStatus.FRESH,
                    purchase_date=date(2026, 11, 30),
                    storage_location="冷藏",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            db.commit()

            intake_result = apply_inventory_intake(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                business_date=date(2026, 12, 1),
                applied_at=NOW,
                revertible_until=NOW + timedelta(hours=1),
                request=InventoryIntakeRequest(
                    client_request_id="real-food-intake-scope-1",
                    intake_date=date(2026, 12, 1),
                    items=[
                        InventoryIntakeItemRequest(
                            line_id="food-line-1",
                            source_kind="direct",
                            action="stock_only",
                            target_kind="food",
                            target_id=ready_food.id,
                            expected_food_row_version=ready_food.row_version,
                            actual_quantity=Decimal("2"),
                            unit="盒",
                            storage_location="冷藏",
                        )
                    ],
                ),
            )
            db.commit()

            real_revert = InventoryOperationRefAdapter().revert(
                AIRevertContext(
                    db=db,
                    operation=SimpleNamespace(
                        revert_context_json={
                            "schema_version": 1,
                            "inventory_operation_id": intake_result.operation_id,
                        },
                        business_entity_ids=[ready_food.id],
                    ),
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    now=NOW + timedelta(minutes=5),
                )
            )
            db.commit()
            from app.services.food_inventory import load_food_stock_summary

            self.assertEqual(real_revert.cache_scopes, ("food", "inventory", "ai_conversation"))
            db.refresh(ready_food)
            self.assertEqual(
                load_food_stock_summary(db, family_id=self.family.id, food=ready_food, today=date(2026, 12, 1)).total_quantity,
                Decimal("1"),
            )

        # 2. Exhaustive matrix across operation line entity combinations.
        cases = (
            (
                "ingredient_only",
                (InventoryOperationEntityType.INVENTORY_ITEM,),
                ("inventory", "ai_conversation"),
            ),
            (
                "food_only",
                (InventoryOperationEntityType.FOOD,),
                ("food", "inventory", "ai_conversation"),
            ),
            (
                "shopping_and_inventory",
                (
                    InventoryOperationEntityType.SHOPPING_LIST_ITEM,
                    InventoryOperationEntityType.INVENTORY_ITEM,
                ),
                ("shopping_list", "inventory", "ai_conversation"),
            ),
            (
                "food_and_shopping",
                (
                    InventoryOperationEntityType.FOOD,
                    InventoryOperationEntityType.SHOPPING_LIST_ITEM,
                ),
                ("food", "shopping_list", "inventory", "ai_conversation"),
            ),
        )
        for suffix, entity_types, expected_scopes in cases:
            with self.subTest(case=suffix), self.SessionLocal() as db:
                op = InventoryOperation(
                    id=f"inv-op-scope-{suffix}",
                    family_id=self.family.id,
                    client_request_id=f"req-scope-{suffix}",
                    request_hash=f"hash-{suffix}",
                    operation_type=InventoryOperationType.SHOPPING_INTAKE,
                    status=InventoryOperationStatus.APPLIED,
                    actor_id=self.user.id,
                    summary_json={"title": "测试操作"},
                    applied_at=NOW,
                    revertible_until=NOW + timedelta(hours=1),
                )
                db.add(op)
                db.flush()
                for idx, entity_type in enumerate(entity_types):
                    db.add(
                        InventoryOperationLine(
                            id=f"line-{suffix}-{idx}",
                            operation_id=op.id,
                            sequence=idx,
                            entity_type=entity_type,
                            entity_id=f"entity-{suffix}-{idx}",
                            change_type=InventoryOperationChangeType.UPDATE,
                            before_snapshot={},
                            after_snapshot={},
                            change_metadata={},
                        )
                    )
                db.commit()

                fake_revert_result = SimpleNamespace(
                    model_dump=lambda mode="json": {"operation_id": op.id, "status": "reverted"},
                )
                ctx = AIRevertContext(
                    db=db,
                    operation=SimpleNamespace(
                        revert_context_json={"schema_version": 1, "inventory_operation_id": op.id},
                        business_entity_ids=[],
                    ),
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    now=NOW,
                )
                with patch(
                    "app.services.ai_revert.adapters.inventory_operation_ref.revert_inventory_operation",
                    return_value=fake_revert_result,
                ):
                    result = InventoryOperationRefAdapter().revert(ctx)
                self.assertEqual(result.cache_scopes, expected_scopes)

    def test_meal_rating_linked_recipe_without_cook_log_emits_recipe_cache_scope_on_commit_and_revert(
        self,
    ) -> None:
        with self.SessionLocal() as db:
            recipe = Recipe(
                id="recipe-rating-no-cook-log",
                family_id=self.family.id,
                title="红烧茄子",
                servings=2,
                prep_minutes=20,
                difficulty=Difficulty.EASY,
                tips="",
                scene_tags=[],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            linked_food = Food(
                id="food-linked-no-cook-log",
                family_id=self.family.id,
                name="红烧茄子",
                type=FoodType.SELF_MADE,
                category="家常菜",
                recipe_id=recipe.id,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            plain_food = Food(
                id="food-plain-no-recipe",
                family_id=self.family.id,
                name="白米饭",
                type=FoodType.READY_MADE,
                category="主食",
                recipe_id=None,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            meal_log = MealLog(
                id="meal-rating-no-cook-log",
                family_id=self.family.id,
                date=date(2026, 12, 1),
                meal_type=MealType.DINNER,
                participant_user_ids=[self.user.id],
                notes="",
                mood="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            linked_entry = MealLogFood(
                id="entry-linked-no-cook-log",
                meal_log_id=meal_log.id,
                food_id=linked_food.id,
                servings=Decimal("1"),
                rating=None,
                note="",
            )
            plain_entry = MealLogFood(
                id="entry-plain-no-recipe",
                meal_log_id=meal_log.id,
                food_id=plain_food.id,
                servings=Decimal("1"),
                rating=None,
                note="",
            )
            db.add_all([recipe, linked_food, plain_food, meal_log, linked_entry, plain_entry])
            db.commit()

            # 1. Rating a food linked to a recipe WITHOUT any RecipeCookLog emits "recipe" on commit and revert.
            linked_receipt = execute_meal_log_draft_receipt(
                DraftExecuteContext(
                    db=db,
                    draft_type="meal_log",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "meal_log",
                        "schemaVersion": "meal_log_operation.v1",
                        "action": "rate_food",
                        "targetId": meal_log.id,
                        "expectedRowVersion": int(meal_log.row_version),
                        "before": {"foodEntryRatings": [{"id": linked_entry.id, "rating": None}]},
                        "payload": {"foodEntryRatings": [{"id": linked_entry.id, "rating": 5.0}]},
                    },
                    operation_idempotency_key="m1-post-rate-linked-no-cook",
                )
            )
            db.commit()
            self.assertEqual(linked_receipt.cache_scopes, ("meal_log", "recipe", "ai_conversation"))
            assert linked_receipt.revert_context is not None

            linked_revert = MealRatingRevertAdapter().revert(
                AIRevertContext(
                    db=db,
                    operation=SimpleNamespace(
                        revert_context_json=linked_receipt.revert_context,
                        business_entity_ids=list(linked_receipt.entity_ids),
                    ),
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    now=NOW,
                )
            )
            db.commit()
            self.assertEqual(linked_revert.cache_scopes, ("recipe", "meal_log", "ai_conversation"))

            # 2. Rating a food with NO linked recipe emits only ("meal_log", "ai_conversation").
            db.refresh(meal_log)
            plain_receipt = execute_meal_log_draft_receipt(
                DraftExecuteContext(
                    db=db,
                    draft_type="meal_log",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "meal_log",
                        "schemaVersion": "meal_log_operation.v1",
                        "action": "rate_food",
                        "targetId": meal_log.id,
                        "expectedRowVersion": int(meal_log.row_version),
                        "before": {"foodEntryRatings": [{"id": plain_entry.id, "rating": None}]},
                        "payload": {"foodEntryRatings": [{"id": plain_entry.id, "rating": 4.0}]},
                    },
                    operation_idempotency_key="m1-post-rate-plain-no-recipe",
                )
            )
            db.commit()
            self.assertEqual(plain_receipt.cache_scopes, ("meal_log", "ai_conversation"))
            assert plain_receipt.revert_context is not None

            plain_revert = MealRatingRevertAdapter().revert(
                AIRevertContext(
                    db=db,
                    operation=SimpleNamespace(
                        revert_context_json=plain_receipt.revert_context,
                        business_entity_ids=list(plain_receipt.entity_ids),
                    ),
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    now=NOW,
                )
            )
            db.commit()
            self.assertEqual(plain_revert.cache_scopes, ("meal_log", "ai_conversation"))

    def test_meal_rating_clear_with_only_legacy_cook_log_rating_not_no_change_and_revertible(
        self,
    ) -> None:
        from app.services.ai_auto_execution.policies.meal_rating import MealRatingPolicy
        from app.services.ai_auto_execution.policy_types import (
            AutoExecutionPolicyContext,
            IntentEvidenceValidation,
        )
        from app.services.ai_revert.errors import AIRevertAdapterVersionUnsupported

        with self.SessionLocal() as db:
            recipe = Recipe(
                id="recipe-legacy-cook-only",
                family_id=self.family.id,
                title="红烧排骨",
                servings=2,
                prep_minutes=40,
                difficulty=Difficulty.MEDIUM,
                tips="",
                scene_tags=[],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            food = Food(
                id="food-legacy-cook-only",
                family_id=self.family.id,
                name="红烧排骨",
                type=FoodType.SELF_MADE,
                category="家常菜",
                recipe_id=recipe.id,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            meal_log = MealLog(
                id="meal-legacy-cook-only",
                family_id=self.family.id,
                date=date(2026, 12, 1),
                meal_type=MealType.DINNER,
                participant_user_ids=[self.user.id],
                notes="",
                mood="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            entry = MealLogFood(
                id="entry-legacy-cook-only",
                meal_log_id=meal_log.id,
                food_id=food.id,
                servings=Decimal("1"),
                rating=None,
                note="",
            )
            cook_log = RecipeCookLog(
                id="cook-legacy-only",
                family_id=self.family.id,
                recipe_id=recipe.id,
                meal_log_id=meal_log.id,
                cook_date=date(2026, 12, 1),
                meal_type=MealType.DINNER,
                servings=Decimal("2"),
                result_note="",
                adjustments="",
                rating=5,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([recipe, food, meal_log, entry, cook_log])
            db.commit()

            draft_payload = {
                "draftType": "meal_log",
                "schemaVersion": "meal_log_operation.v1",
                "action": "rate_food",
                "targetId": meal_log.id,
                "expectedRowVersion": int(meal_log.row_version),
                "before": {"foodEntryRatings": [{"id": entry.id, "rating": None}]},
                "payload": {"foodEntryRatings": [{"id": entry.id, "rating": None}]},
            }
            policy = MealRatingPolicy()
            evaluation = policy.evaluate(
                AutoExecutionPolicyContext(
                    db=db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    draft_type="meal_log",
                    payload=draft_payload,
                    evidence=IntentEvidenceValidation(
                        clarity="explicit",
                        normalized_evidence={},
                        verified_fields=frozenset(
                            {
                                "action",
                                "targetId",
                                "payload.foodEntryRatings[0].id",
                                "payload.foodEntryRatings[0].rating",
                            }
                        ),
                        verified_values={
                            "action": "meal_log.rate_food",
                            "targetId": meal_log.id,
                            "payload.foodEntryRatings[0].id": entry.id,
                            "payload.foodEntryRatings[0].rating": None,
                        },
                        reason_codes=(),
                    ),
                    authorization=SimpleNamespace(enabled=True),
                    auto_execution_attempted=False,
                    has_continuation=False,
                    is_composite=False,
                    has_external_side_effect=False,
                    registered_revert_adapters=frozenset({"meal_log.rating.v1"}),
                )
            )
            self.assertTrue(evaluation.allowed)
            self.assertFalse(evaluation.all_targets_satisfied)

            receipt = execute_meal_log_draft_receipt(
                DraftExecuteContext(
                    db=db,
                    draft_type="meal_log",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload=draft_payload,
                    operation_idempotency_key="m1-post-clear-legacy-cook-only",
                )
            )
            db.commit()
            self.assertEqual(receipt.cache_scopes, ("meal_log", "recipe", "ai_conversation"))
            self.assertEqual(receipt.revert_adapter_key, "meal_log.rating.v1")
            assert receipt.revert_context is not None
            self.assertEqual(receipt.revert_context["entries"], [])
            self.assertEqual(
                receipt.revert_context["cleared_cook_logs"],
                [{"cook_log_id": cook_log.id, "before_rating": 5}],
            )

            db.refresh(cook_log)
            self.assertIsNone(cook_log.rating)

            # Once cleared, a repeat evaluation sees all_targets_satisfied=True.
            repeat_eval = policy.evaluate(
                AutoExecutionPolicyContext(
                    db=db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    draft_type="meal_log",
                    payload=draft_payload,
                    evidence=IntentEvidenceValidation(
                        clarity="explicit",
                        normalized_evidence={},
                        verified_fields=frozenset(
                            {
                                "action",
                                "targetId",
                                "payload.foodEntryRatings[0].id",
                                "payload.foodEntryRatings[0].rating",
                            }
                        ),
                        verified_values={
                            "action": "meal_log.rate_food",
                            "targetId": meal_log.id,
                            "payload.foodEntryRatings[0].id": entry.id,
                            "payload.foodEntryRatings[0].rating": None,
                        },
                        reason_codes=(),
                    ),
                    authorization=SimpleNamespace(enabled=True),
                    auto_execution_attempted=False,
                    has_continuation=False,
                    is_composite=False,
                    has_external_side_effect=False,
                    registered_revert_adapters=frozenset({"meal_log.rating.v1"}),
                )
            )
            self.assertTrue(repeat_eval.allowed)
            self.assertTrue(repeat_eval.all_targets_satisfied)

            # Revert restores RecipeCookLog.rating even when entries == [].
            revert_result = MealRatingRevertAdapter().revert(
                AIRevertContext(
                    db=db,
                    operation=SimpleNamespace(
                        revert_context_json=receipt.revert_context,
                        business_entity_ids=list(receipt.entity_ids),
                    ),
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    now=NOW,
                )
            )
            db.commit()
            self.assertEqual(revert_result.cache_scopes, ("recipe", "meal_log", "ai_conversation"))
            db.refresh(cook_log)
            self.assertEqual(cook_log.rating, 5)

            # Empty entries with NO cleared_cook_logs remains unsupported.
            with self.assertRaises(AIRevertAdapterVersionUnsupported):
                MealRatingRevertAdapter().revert(
                    AIRevertContext(
                        db=db,
                        operation=SimpleNamespace(
                            revert_context_json={
                                "schema_version": 1,
                                "meal_log_id": meal_log.id,
                                "after_meal_log_row_version": int(meal_log.row_version),
                                "entries": [],
                            },
                            business_entity_ids=[meal_log.id],
                        ),
                        family_id=self.family.id,
                        actor_user_id=self.user.id,
                        actor_role=UserRole.OWNER,
                        now=NOW,
                    )
                )

    def test_simple_meal_create_and_revert_and_non_simple_create_emit_recipe_scope_when_rated(
        self,
    ) -> None:
        from app.models.domain import MealLogRecordOperation
        from app.services.ai_auto_execution.policies.meal_rating import MealRatingPolicy
        from app.services.ai_auto_execution.policy_registry import AutoExecutionPolicyRegistry
        from app.services.ai_auto_execution.policy_types import (
            AutoExecutionPolicyContext,
            EffectiveAuthorization,
            IntentEvidenceValidation,
        )
        from app.services.ai_operations.draft_specs.planning import _preview_meal_log
        from app.services.ai_revert.adapters.simple_meal import SimpleMealRevertAdapter
        from app.services.meal_log_record_history import revert_record_operation
        from app.services.meal_log_writes import probe_linked_rated_cook_log_recipe_ids

        # _preview_meal_log resolves nested payload.date for meal_log_operation.v1 action="create".
        self.assertEqual(
            _preview_meal_log(
                {
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "create",
                    "payload": {"date": "2026-12-01", "mealType": "dinner", "foods": []},
                }
            ),
            "创建餐食记录 · 2026-12-01",
        )

        with self.SessionLocal() as db:
            recipe = Recipe(
                id="recipe-simple-create-rated",
                family_id=self.family.id,
                title="可乐鸡翅",
                servings=2,
                prep_minutes=25,
                difficulty=Difficulty.EASY,
                tips="",
                scene_tags=[],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            linked_food = Food(
                id="food-simple-create-rated",
                family_id=self.family.id,
                name="可乐鸡翅",
                type=FoodType.SELF_MADE,
                category="家常菜",
                recipe_id=recipe.id,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([recipe, linked_food])
            db.commit()

            # 1. simple_create with rating on recipe-linked food emits "recipe" on commit and revert.
            simple_receipt = execute_meal_log_draft_receipt(
                DraftExecuteContext(
                    db=db,
                    draft_type="meal_log",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "meal_log",
                        "schemaVersion": "meal_log.v1",
                        "date": "2026-12-01",
                        "mealType": "dinner",
                        "participantUserIds": [self.user.id],
                        "foods": [
                            {
                                "foodId": linked_food.id,
                                "name": linked_food.name,
                                "foodType": FoodType.SELF_MADE.value,
                                "servings": 1,
                                "note": "",
                                "rating": 5.0,
                                "deductStock": False,
                            }
                        ],
                        "notes": "",
                        "mood": "",
                        "mediaIds": [],
                        "planItemId": None,
                        "expectedPlanItemRowVersion": None,
                    },
                    operation_idempotency_key="m1-post-simple-create-rated",
                    committed_at=NOW,
                    revertible_until=NOW + timedelta(hours=1),
                )
            )
            db.commit()
            self.assertEqual(simple_receipt.cache_scopes, ("meal_log", "recipe", "ai_conversation"))
            self.assertEqual(simple_receipt.revert_adapter_key, "meal_log.simple_create.v1")
            assert simple_receipt.revert_context is not None

            # Pre-cache MealLogRecordOperation in session A while session B reverts it concurrently.
            record_op_id = simple_receipt.revert_context["meal_log_record_operation_id"]
            stale_op = db.get(MealLogRecordOperation, record_op_id)
            assert stale_op is not None
            with self.SessionLocal() as other_db:
                revert_record_operation(
                    other_db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    user_role=UserRole.OWNER,
                    operation_id=record_op_id,
                    now=NOW,
                    require_pristine_target=True,
                )
                other_db.commit()

            # SimpleMealRevertAdapter must refresh via FOR UPDATE + populate_existing=True and replay.
            simple_revert = SimpleMealRevertAdapter().revert(
                AIRevertContext(
                    db=db,
                    operation=SimpleNamespace(
                        revert_context_json=simple_receipt.revert_context,
                        business_entity_ids=list(simple_receipt.entity_ids),
                    ),
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    now=NOW,
                )
            )
            db.commit()
            self.assertEqual(simple_revert.cache_scopes, ("recipe", "meal_log", "ai_conversation"))
            self.assertTrue(simple_revert.result_json.get("replayed"))

            # 2. Non-simple operation create with rating on recipe-linked food emits "recipe".
            op_create_receipt = execute_meal_log_draft_receipt(
                DraftExecuteContext(
                    db=db,
                    draft_type="meal_log",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "meal_log",
                        "schemaVersion": "meal_log_operation.v1",
                        "action": "create",
                        "payload": {
                            "date": "2026-12-01",
                            "mealType": "lunch",
                            "participantUserIds": [self.user.id],
                            "foods": [
                                {
                                    "foodId": linked_food.id,
                                    "name": linked_food.name,
                                    "foodType": FoodType.SELF_MADE.value,
                                    "servings": 1,
                                    "note": "",
                                    "rating": 4.5,
                                    "deductStock": False,
                                }
                            ],
                            "notes": "",
                            "mood": "",
                            "mediaIds": [],
                            "planItemId": None,
                            "expectedPlanItemRowVersion": None,
                        },
                    },
                    operation_idempotency_key="m1-post-op-create-rated",
                )
            )
            db.commit()
            self.assertEqual(op_create_receipt.cache_scopes, ("meal_log", "recipe", "ai_conversation"))

            # 3. Unprobed MySQL state fails closed to manual_confirmation (never auto_execute / no_change).
            unrated_meal = MealLog(
                id="meal-unprobed-clear-check",
                family_id=self.family.id,
                date=date(2026, 12, 1),
                meal_type=MealType.BREAKFAST,
                participant_user_ids=[self.user.id],
                notes="",
                mood="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            unrated_entry = MealLogFood(
                id="entry-unprobed-clear-check",
                meal_log_id=unrated_meal.id,
                food_id=linked_food.id,
                servings=Decimal("1"),
                note="",
                rating=None,
            )
            stale_cook_log = RecipeCookLog(
                id="cook-mysql-stale-snapshot-check",
                family_id=self.family.id,
                recipe_id=recipe.id,
                meal_log_id=unrated_meal.id,
                cook_date=date(2026, 12, 1),
                meal_type=MealType.BREAKFAST,
                servings=Decimal("1"),
                result_note="",
                adjustments="",
                rating=5,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([unrated_meal, unrated_entry, stale_cook_log])
            db.commit()

            clear_payload = {
                "draftType": "meal_log",
                "schemaVersion": "meal_log_operation.v1",
                "action": "rate_food",
                "targetId": unrated_meal.id,
                "expectedRowVersion": 1,
                "before": {"foodEntryRatings": [{"id": unrated_entry.id, "rating": None}]},
                "payload": {"foodEntryRatings": [{"id": unrated_entry.id, "rating": None}]},
            }
            policy_ctx = AutoExecutionPolicyContext(
                db=db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                draft_type="meal_log",
                payload=clear_payload,
                evidence=IntentEvidenceValidation(
                    clarity="explicit_complete",
                    normalized_evidence={},
                    verified_fields=frozenset(
                        {
                            "action",
                            "targetId",
                            "payload.foodEntryRatings[0].id",
                            "payload.foodEntryRatings[0].rating",
                        }
                    ),
                    verified_values={
                        "action": "meal_log.rate_food",
                        "targetId": unrated_meal.id,
                        "payload.foodEntryRatings[0].id": unrated_entry.id,
                        "payload.foodEntryRatings[0].rating": None,
                    },
                    reason_codes=(),
                ),
                authorization=EffectiveAuthorization(
                    enabled=True,
                    source="member_and_family_policy",
                    snapshot={},
                    reason_codes=(),
                ),
                auto_execution_attempted=False,
                has_continuation=False,
                is_composite=False,
                has_external_side_effect=False,
                registered_revert_adapters=frozenset({"meal_log.rating.v1"}),
            )
            registry = AutoExecutionPolicyRegistry([MealRatingPolicy()])
            with (
                patch(
                    "app.services.meal_log_writes.probe_committed_mysql_ids",
                    return_value=(False, []),
                ),
                patch(
                    "app.services.ai_auto_execution.policies.meal_rating.probe_committed_mysql_ids",
                    return_value=(False, []),
                ),
            ):
                decision = registry.evaluate(policy_ctx)
                self.assertEqual(decision.route, "manual_confirmation")
                self.assertEqual(decision.reason_codes, ("no_change_target_lock_unavailable",))
                self.assertFalse(MealRatingPolicy().lock_no_change_targets(policy_ctx))

            # 4. On MySQL with probed=True, trust committed probe instead of unioning stale snapshot.
            fake_mysql_bind = SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
            with (
                patch(
                    "app.services.meal_log_writes.probe_committed_mysql_ids",
                    return_value=(True, []),
                ),
                patch.object(db, "get_bind", return_value=fake_mysql_bind),
            ):
                probed, rated_recipe_ids = probe_linked_rated_cook_log_recipe_ids(
                    db,
                    family_id=self.family.id,
                    meal_log_id=unrated_meal.id,
                    recipe_ids=[recipe.id],
                )
                self.assertTrue(probed)
                self.assertEqual(rated_recipe_ids, set())
