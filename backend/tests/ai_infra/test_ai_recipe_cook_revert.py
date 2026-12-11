from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm.exc import StaleDataError

from ._support import AIAgentInfraTestCase

from app.core.enums import (
    Difficulty,
    MealType,
    RecipeCookLogStatus,
)
from app.models.domain import (
    AIMessage,
    AIOperation,
    Food,
    FoodPlanItem,
    InventoryItem,
    MealLog,
    Recipe,
    RecipeCookLog,
    RecipeIngredient,
)
from app.services.ai_contracts.draft_validation import normalize_recipe_cook_draft
from app.services.ai_operations.registry import draft_operation_registry
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.ai_operations.result_projection import (
    build_operation_result_card,
    operation_result_artifacts,
    project_ai_operation_result,
    upsert_message_operation_result,
)
from app.services.ai_revert.coordinator import AIRevertCoordinator
from app.services.ai_revert.errors import AIRevertError
from app.services.recipe_cook_completion import (
    RecipeCookCompletionCommand,
    canonicalize_completion_command,
    hash_completion_command,
)


NOW = datetime(2026, 8, 24, 10, 0, 0, 123456, tzinfo=UTC)


class AIRecipeCookRevertTest(AIAgentInfraTestCase):
    def _seed_recipe_and_plan(
        self,
        db,
        *,
        suffix: str,
        with_ingredient: bool = True,
        with_plan: bool = True,
    ) -> tuple[Recipe, FoodPlanItem | None, InventoryItem | None]:
        recipe = Recipe(
            id=f"recipe-cook-rev-{suffix}",
            family_id=self.family.id,
            title=f"番茄炒蛋-{suffix}",
            difficulty=Difficulty.EASY,
            servings=2,
            prep_minutes=15,
            created_by=self.user.id,
            updated_by=self.user.id,
        )
        db.add(recipe)
        db.flush()

        inv_item: InventoryItem | None = None
        if with_ingredient:
            db.add(
                RecipeIngredient(
                    recipe_id=recipe.id,
                    ingredient_id="ingredient-tomato",
                    ingredient_name="番茄",
                    quantity=Decimal("2"),
                    unit="个",
                    note="",
                )
            )
            inv_item = db.get(InventoryItem, "inventory-tomato")
            assert inv_item is not None
            inv_item.quantity = Decimal("10")
            db.flush()

        plan_item: FoodPlanItem | None = None
        if with_plan:
            food = db.get(Food, "food-tomato")
            assert food is not None
            food.recipe_id = recipe.id
            plan_item = FoodPlanItem(
                id=f"plan-cook-rev-{suffix}",
                family_id=self.family.id,
                food_id=food.id,
                plan_date=date(2026, 8, 24),
                meal_type=MealType.DINNER,
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(plan_item)
            db.flush()
        db.commit()
        return recipe, plan_item, inv_item

    def _build_payload(
        self,
        db,
        *,
        recipe: Recipe,
        plan_item: FoodPlanItem | None = None,
        inv_item: InventoryItem | None = None,
    ) -> dict:
        del inv_item
        raw: dict = {
            "draftType": "recipe_cook",
            "schemaVersion": "recipe_cook_operation.v2",
            "recipeId": recipe.id,
            "servings": 2,
            "date": date(2026, 8, 24).isoformat(),
            "mealType": "dinner",
            "participantUserIds": [self.user.id],
            "notes": "",
            "resultNote": "",
            "adjustments": "",
        }
        if plan_item is not None:
            raw["planItemId"] = plan_item.id
        return normalize_recipe_cook_draft(
            db,
            family_id=self.family.id,
            user_id=self.user.id,
            payload=raw,
            phase="proposal",
        )

    def _execute_and_persist(
        self,
        db,
        *,
        payload: dict,
        suffix: str,
        actor_user_id: str | None = None,
        with_revert_adapter: bool = True,
    ) -> tuple[AIOperation, str, str]:
        actor = actor_user_id or self.user.id
        idem_key = f"ai-draft:recipe-cook-rev-{suffix}"
        deadline = NOW + timedelta(hours=1)
        receipt = draft_operation_registry.execute(
            DraftExecuteContext(
                db=db,
                draft_type="recipe_cook",
                family_id=self.family.id,
                user_id=actor,
                payload=payload,
                operation_idempotency_key=idem_key,
                conversation_id=f"conv-cook-rev-{suffix}",
                committed_at=NOW,
                revertible_until=deadline,
            )
        )
        _service, draft, _approval = self._create_ai_approval_for_test(
            db,
            draft_type="recipe_cook",
            payload=payload,
            suffix=f"cook-rev-{suffix}",
        )
        draft.status = "executed"
        op = AIOperation(
            id=f"ai_op-cook-rev-{suffix}",
            family_id=self.family.id,
            draft_id=draft.id,
            actor_user_id=actor,
            operation_type="recipe_cook.create",
            status="completed",
            execution_mode="manual_approval",
            authorization_source="approval_request",
            committed_payload_json=jsonable_encoder(payload),
            result_json=jsonable_encoder(receipt.business_entity),
            business_entity_type="RecipeCookLog",
            business_entity_ids=list(receipt.entity_ids),
            idempotency_key=idem_key,
            completed_at=NOW,
            revert_adapter_key=receipt.revert_adapter_key if with_revert_adapter else None,
            revert_context_json=receipt.revert_context if with_revert_adapter else None,
            revertible_until=deadline if with_revert_adapter else None,
        )
        db.add(op)
        db.flush()
        projection = project_ai_operation_result(
            draft=draft,
            operation=op,
            entities=(
                {
                    "id": receipt.entity_ids[0],
                    "label": payload["title"],
                    "entityType": "recipe_cook",
                    "operation": "cook",
                },
            ),
            cache_scopes=receipt.cache_scopes,
            server_now=NOW,
        )
        card = build_operation_result_card(
            projection,
            title="已完成做菜",
            workspace_label="做菜记录",
        )
        if draft.message_id:
            upsert_message_operation_result(
                db,
                message_id=draft.message_id,
                projection=projection,
                card=card,
                artifacts=operation_result_artifacts(projection, card=card),
            )
        db.commit()
        return op, receipt.entity_ids[0], draft.message_id or ""

    def test_completion_command_hash_is_unchanged_by_committed_at_and_revertible_until(self) -> None:
        base = RecipeCookCompletionCommand(
            completion_request_id="req-1",
            family_id="fam-1",
            actor_user_id="user-1",
            recipe_id="rec-1",
            cook_date=date(2026, 8, 24),
            meal_type=MealType.DINNER,
            servings=Decimal("2"),
            participant_user_ids=("user-1",),
            notes="",
            food_plan_item_id=None,
        )
        with_window = RecipeCookCompletionCommand(
            completion_request_id="req-2",
            family_id="fam-1",
            actor_user_id="user-1",
            recipe_id="rec-1",
            cook_date=date(2026, 8, 24),
            meal_type=MealType.DINNER,
            servings=Decimal("2"),
            participant_user_ids=("user-1",),
            notes="",
            food_plan_item_id=None,
            committed_at=NOW,
            revertible_until=NOW + timedelta(hours=1),
        )
        self.assertEqual(canonicalize_completion_command(base), canonicalize_completion_command(with_window))
        self.assertEqual(hash_completion_command(base), hash_completion_command(with_window))
        self.assertNotIn("committed_at", canonicalize_completion_command(with_window))
        self.assertNotIn("revertible_until", canonicalize_completion_command(with_window))

    def test_ai_revert_restores_inventory_plan_meal_and_preserves_microsecond_deadline(self) -> None:
        with self.SessionLocal() as db:
            recipe, plan_item, inv_item = self._seed_recipe_and_plan(db, suffix="ai-revert")
            payload = self._build_payload(db, recipe=recipe, plan_item=plan_item, inv_item=inv_item)
            op, cook_log_id, message_id = self._execute_and_persist(db, payload=payload, suffix="ai-revert")

            cook_log = db.get(RecipeCookLog, cook_log_id)
            assert cook_log is not None
            self.assertEqual(op.revert_adapter_key, "recipe_cook.v1")
            self.assertEqual(op.revert_context_json, {"schema_version": 1, "recipe_cook_log_id": cook_log_id})
            # Microsecond precision preserved between AIOperation and RecipeCookLog.
            self.assertEqual(
                cook_log.revertible_until.replace(tzinfo=UTC),
                op.revertible_until.replace(tzinfo=UTC),
            )
            inv_after_cook = db.get(InventoryItem, "inventory-tomato")
            assert inv_after_cook is not None
            self.assertEqual(inv_after_cook.quantity - inv_after_cook.consumed_quantity, Decimal("8"))
            self.assertEqual(db.get(FoodPlanItem, plan_item.id).status, "cooked")
            meal_log_id = cook_log.meal_log_id
            assert meal_log_id is not None

        with patch("app.api.ai_auto_execution.utcnow", return_value=NOW + timedelta(minutes=10)):
            resp = self.client.post(
                f"/api/ai/operations/{op.id}/revert",
                json={"client_request_id": "rev-ai-cook-1"},
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["projection"]["result_status"], "reverted")
        self.assertIn("recipe", body["cache_scopes"])
        self.assertIn("meal_log", body["cache_scopes"])
        self.assertIn("meal_plan", body["cache_scopes"])
        self.assertIn("inventory", body["cache_scopes"])
        self.assertIn("ai_conversation", body["cache_scopes"])

        with self.SessionLocal() as db:
            self.assertEqual(db.get(RecipeCookLog, cook_log_id).status, RecipeCookLogStatus.REVERTED.value)
            inv_after_revert = db.get(InventoryItem, "inventory-tomato")
            assert inv_after_revert is not None
            self.assertEqual(inv_after_revert.quantity - inv_after_revert.consumed_quantity, Decimal("10"))
            self.assertEqual(db.get(FoodPlanItem, plan_item.id).status, "planned")
            self.assertIsNone(db.get(MealLog, meal_log_id))
            msg = db.get(AIMessage, message_id)
            assert msg is not None
            self.assertEqual(msg.parts[-1]["card"]["data"]["result_status"], "reverted")

        # Subsequent REST revert against the same cook_log replays cleanly with replayed=True.
        with patch("app.api.recipes.utcnow", return_value=NOW + timedelta(minutes=11)):
            rest_replay = self.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert")
        self.assertEqual(rest_replay.status_code, 200, rest_replay.text)
        self.assertTrue(rest_replay.json()["replayed"])

    def test_rest_revert_synchronizes_ai_operation_and_replayed_flag(self) -> None:
        with self.SessionLocal() as db:
            recipe, plan_item, inv_item = self._seed_recipe_and_plan(db, suffix="rest-sync")
            payload = self._build_payload(db, recipe=recipe, plan_item=plan_item, inv_item=inv_item)
            op, cook_log_id, message_id = self._execute_and_persist(db, payload=payload, suffix="rest-sync")

        with patch("app.api.recipes.utcnow", return_value=NOW + timedelta(minutes=5)):
            first = self.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert")
            second = self.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert")

        self.assertEqual(first.status_code, 200, first.text)
        self.assertFalse(first.json()["replayed"])
        self.assertEqual(second.status_code, 200, second.text)
        self.assertTrue(second.json()["replayed"])

        with self.SessionLocal() as db:
            stored_op = db.get(AIOperation, op.id)
            assert stored_op is not None
            self.assertEqual(stored_op.status, "reverted")
            msg = db.get(AIMessage, message_id)
            assert msg is not None
            self.assertEqual(msg.parts[-1]["card"]["data"]["result_status"], "reverted")

    def test_legacy_or_continuation_cook_log_without_adapter_reverts_directly_via_rest(self) -> None:
        with self.SessionLocal() as db:
            recipe, _, _ = self._seed_recipe_and_plan(
                db, suffix="legacy-no-adapter", with_ingredient=False, with_plan=False
            )
            payload = self._build_payload(db, recipe=recipe)
            op, cook_log_id, _ = self._execute_and_persist(
                db, payload=payload, suffix="legacy-no-adapter", with_revert_adapter=False
            )

        with patch("app.api.recipes.utcnow", return_value=NOW + timedelta(minutes=5)):
            resp = self.client.post(f"/api/recipes/cook-logs/{cook_log_id}/revert")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["status"], "reverted")
        with self.SessionLocal() as db:
            # AIOperation without recipe_cook.v1 was not touched by REST fallback.
            self.assertEqual(db.get(AIOperation, op.id).status, "completed")

    def test_error_mapping_covers_expired_forbidden_dependency_target_and_retryable(self) -> None:
        # 1. Expired (non-permanent 409)
        with self.SessionLocal() as db:
            recipe, _, _ = self._seed_recipe_and_plan(db, suffix="expired", with_ingredient=False, with_plan=False)
            payload = self._build_payload(db, recipe=recipe)
            op_exp, _, _ = self._execute_and_persist(db, payload=payload, suffix="expired")
            with self.assertRaises(AIRevertError) as exc_exp:
                AIRevertCoordinator.revert(
                    db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=self.membership.role,
                    operation_id=op_exp.id,
                    client_request_id="req-cook-exp",
                    now=NOW + timedelta(hours=1, seconds=1),
                )
            self.assertEqual(exc_exp.exception.code, "revert_expired")
            self.assertFalse(exc_exp.exception.permanent_block)

        # 2. Target changed (meal_log edited -> permanent 409)
        with self.SessionLocal() as db:
            recipe2, _, _ = self._seed_recipe_and_plan(db, suffix="target", with_ingredient=False, with_plan=False)
            payload2 = self._build_payload(db, recipe=recipe2)
            op_tgt, cook_id_2, _ = self._execute_and_persist(db, payload=payload2, suffix="target")
            cook2 = db.get(RecipeCookLog, cook_id_2)
            assert cook2 is not None and cook2.meal_log_id
            meal2 = db.get(MealLog, cook2.meal_log_id)
            assert meal2 is not None
            meal2.notes = "被后续编辑"
            meal2.row_version = int(meal2.row_version) + 1
            db.commit()
            with self.assertRaises(AIRevertError) as exc_tgt:
                AIRevertCoordinator.revert(
                    db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=self.membership.role,
                    operation_id=op_tgt.id,
                    client_request_id="req-cook-tgt",
                    now=NOW + timedelta(minutes=5),
                )
            self.assertEqual(exc_tgt.exception.code, "revert_target_changed")
            self.assertTrue(exc_tgt.exception.permanent_block)

        # 3. Dependency exists (inventory mutated -> permanent 409)
        with self.SessionLocal() as db:
            recipe3, _, inv3 = self._seed_recipe_and_plan(db, suffix="dep", with_ingredient=True, with_plan=False)
            payload3 = self._build_payload(db, recipe=recipe3, inv_item=inv3)
            op_dep, _, _ = self._execute_and_persist(db, payload=payload3, suffix="dep")
            inv_row = db.get(InventoryItem, "inventory-tomato")
            assert inv_row is not None
            inv_row.consumed_quantity = Decimal(inv_row.consumed_quantity) + Decimal("1")
            inv_row.row_version = int(inv_row.row_version) + 1
            db.commit()
            with self.assertRaises(AIRevertError) as exc_dep:
                AIRevertCoordinator.revert(
                    db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=self.membership.role,
                    operation_id=op_dep.id,
                    client_request_id="req-cook-dep",
                    now=NOW + timedelta(minutes=5),
                )
            self.assertEqual(exc_dep.exception.code, "revert_dependency_exists")
            self.assertTrue(exc_dep.exception.permanent_block)

        # 4. Retryable StaleDataError -> revert_lock_conflict (non-permanent 409)
        with self.SessionLocal() as db:
            recipe4, _, _ = self._seed_recipe_and_plan(db, suffix="stale", with_ingredient=False, with_plan=False)
            payload4 = self._build_payload(db, recipe=recipe4)
            op_stale, _, _ = self._execute_and_persist(db, payload=payload4, suffix="stale")
            with patch(
                "app.services.ai_revert.adapters.recipe_cook.revert_recipe_cook_log",
                side_effect=StaleDataError("stale"),
            ):
                with self.assertRaises(AIRevertError) as exc_stale:
                    AIRevertCoordinator.revert(
                        db,
                        family_id=self.family.id,
                        actor_user_id=self.user.id,
                        actor_role=self.membership.role,
                        operation_id=op_stale.id,
                        client_request_id="req-cook-stale",
                        now=NOW + timedelta(minutes=5),
                    )
            self.assertEqual(exc_stale.exception.code, "revert_lock_conflict")
            self.assertFalse(exc_stale.exception.permanent_block)
            # Non-permanent error must not mark operation blocked.
            self.assertIsNone(db.get(AIOperation, op_stale.id).revert_blocked_code)

        # 5. Forbidden non-actor member -> 403 revert_forbidden
        other_user, other_membership = self.create_family_member(user_id="user-cook-rev-other")
        self.authenticate_as(other_user.id, other_membership.id)
        with patch("app.api.ai_auto_execution.utcnow", return_value=NOW + timedelta(minutes=5)):
            forbid_resp = self.client.post(
                f"/api/ai/operations/{op_stale.id}/revert",
                json={"client_request_id": "req-cook-forbid"},
            )
        self.assertEqual(forbid_resp.status_code, 403, forbid_resp.text)
        self.assertEqual(forbid_resp.json()["detail"]["code"], "revert_forbidden")

    def test_rest_plan_conflict_and_concurrent_ai_permanent_block_return_exact_domain_codes(self) -> None:
        # 1. Plan-changed conflict returns exact `recipe_cook_plan_changed` on BOTH initial & replay REST calls.
        with self.SessionLocal() as db:
            recipe, plan_item, _ = self._seed_recipe_and_plan(
                db, suffix="plan-conflict", with_ingredient=False, with_plan=True
            )
            assert plan_item is not None
            payload = self._build_payload(db, recipe=recipe, plan_item=plan_item)
            _op_plan, cook_plan_id, _ = self._execute_and_persist(db, payload=payload, suffix="plan-conflict")
            # Bump plan_item so restoring it hits recipe_cook_plan_changed.
            plan_row = db.get(FoodPlanItem, plan_item.id)
            assert plan_row is not None
            plan_row.status = "skipped"
            plan_row.row_version = int(plan_row.row_version) + 1
            db.commit()

        with patch("app.api.recipes.utcnow", return_value=NOW + timedelta(minutes=5)):
            first = self.client.post(f"/api/recipes/cook-logs/{cook_plan_id}/revert")
            second = self.client.post(f"/api/recipes/cook-logs/{cook_plan_id}/revert")
        self.assertEqual(first.status_code, 409, first.text)
        self.assertEqual(first.json()["detail"]["code"], "recipe_cook_plan_changed")
        self.assertEqual(second.status_code, 409, second.text)
        self.assertEqual(second.json()["detail"]["code"], "recipe_cook_plan_changed")

        # 2. Concurrent AI permanent block followed by REST revert replays exact domain code
        # (never leaks AI internal `operation_not_revertible`).
        with self.SessionLocal() as db:
            recipe2, plan_item2, _ = self._seed_recipe_and_plan(
                db, suffix="concurrent-block", with_ingredient=False, with_plan=True
            )
            assert plan_item2 is not None
            payload2 = self._build_payload(db, recipe=recipe2, plan_item=plan_item2)
            op_conc, cook_conc_id, _ = self._execute_and_persist(db, payload=payload2, suffix="concurrent-block")
            plan_row2 = db.get(FoodPlanItem, plan_item2.id)
            assert plan_row2 is not None
            plan_row2.status = "skipped"
            plan_row2.row_version = int(plan_row2.row_version) + 1
            db.commit()

        # AI endpoint triggers permanent block with its own client_request_id.
        with patch("app.api.ai_auto_execution.utcnow", return_value=NOW + timedelta(minutes=6)):
            ai_block = self.client.post(
                f"/api/ai/operations/{op_conc.id}/revert",
                json={"client_request_id": "ai-client-concurrent-block"},
            )
        self.assertEqual(ai_block.status_code, 409, ai_block.text)
        self.assertEqual(ai_block.json()["detail"]["code"], "revert_dependency_exists")

        # Subsequent REST revert (different default request id) MUST return recipe_cook_plan_changed.
        with patch("app.api.recipes.utcnow", return_value=NOW + timedelta(minutes=7)):
            rest_after_ai = self.client.post(f"/api/recipes/cook-logs/{cook_conc_id}/revert")
        self.assertEqual(rest_after_ai.status_code, 409, rest_after_ai.text)
        self.assertEqual(rest_after_ai.json()["detail"]["code"], "recipe_cook_plan_changed")

        # 3. Deleted inventory batch (RECIPE_COOK_NOT_REVERTIBLE_CODE without missing metadata)
        # maps to revert_target_changed on AI endpoint instead of revert_adapter_version_unsupported.
        with self.SessionLocal() as db:
            recipe3, _, inv3 = self._seed_recipe_and_plan(
                db, suffix="deleted-batch", with_ingredient=True, with_plan=False
            )
            payload3 = self._build_payload(db, recipe=recipe3, inv_item=inv3)
            op_del, _, _ = self._execute_and_persist(db, payload=payload3, suffix="deleted-batch")
            from app.services.recipe_cook_revert import (
                RECIPE_COOK_NOT_REVERTIBLE_CODE,
                RecipeCookRevertError,
            )

            with patch(
                "app.services.ai_revert.adapters.recipe_cook.revert_recipe_cook_log",
                side_effect=RecipeCookRevertError(
                    RECIPE_COOK_NOT_REVERTIBLE_CODE,
                    "库存批次已被删除，无法撤销",
                ),
            ):
                with self.assertRaises(AIRevertError) as exc_del:
                    AIRevertCoordinator.revert(
                        db,
                        family_id=self.family.id,
                        actor_user_id=self.user.id,
                        actor_role=self.membership.role,
                        operation_id=op_del.id,
                        client_request_id="req-cook-deleted-batch",
                        now=NOW + timedelta(minutes=8),
                    )
            self.assertEqual(exc_del.exception.code, "revert_target_changed")
            self.assertEqual(exc_del.exception.domain_code, RECIPE_COOK_NOT_REVERTIBLE_CODE)

    def test_recipe_cook_partial_deduction_skips_zero_stock_seasoning_and_reverts(self) -> None:
        from app.core.enums import IngredientExpiryMode, IngredientQuantityTrackingMode
        from app.models.domain import Ingredient

        with self.SessionLocal() as db:
            salt = Ingredient(
                id="ingredient-cook-partial-salt",
                family_id=self.family.id,
                name="细盐",
                category="调料",
                default_unit="克",
                unit_conversions=[],
                default_storage="常温",
                default_expiry_mode=IngredientExpiryMode.NONE,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            scallion = Ingredient(
                id="ingredient-cook-partial-scallion",
                family_id=self.family.id,
                name="葱花",
                category="配料",
                default_unit="把",
                unit_conversions=[],
                quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([salt, scallion])
            db.flush()

            recipe, plan_item, inv_item = self._seed_recipe_and_plan(
                db, suffix="partial-skip", with_ingredient=True, with_plan=True
            )
            assert inv_item is not None and plan_item is not None
            db.add_all(
                [
                    RecipeIngredient(
                        recipe_id=recipe.id,
                        ingredient_id=salt.id,
                        ingredient_name="细盐",
                        quantity=Decimal("3"),
                        unit="克",
                        note="",
                    ),
                    RecipeIngredient(
                        recipe_id=recipe.id,
                        ingredient_id=scallion.id,
                        ingredient_name="葱花",
                        quantity=Decimal("1"),
                        unit="把",
                        note="",
                    ),
                ]
            )
            db.commit()

            payload = normalize_recipe_cook_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "recipe_cook",
                    "schemaVersion": "recipe_cook_operation.v2",
                    "recipeId": recipe.id,
                    "servings": 2,
                    "date": date(2026, 8, 24).isoformat(),
                    "mealType": "dinner",
                    "planItemId": plan_item.id,
                    "allowPartialInventoryDeduction": True,
                },
                phase="proposal",
            )
            self.assertIs(payload["allowPartialInventoryDeduction"], True)
            self.assertEqual(len(payload["previewItems"]), 1)
            self.assertEqual(payload["previewItems"][0]["ingredient_id"], "ingredient-tomato")
            shortage_ids = {item["ingredient_id"] for item in payload["shortages"]}
            self.assertEqual(shortage_ids, {salt.id, scallion.id})
            boundary_by_id = {b["ingredientId"]: b for b in payload["inventoryBoundaries"]}
            self.assertEqual(
                set(boundary_by_id),
                {"ingredient-tomato", salt.id, scallion.id},
            )
            self.assertEqual(boundary_by_id[salt.id]["batches"], [])
            self.assertIsNone(boundary_by_id[scallion.id]["stateId"])

            op, cook_log_id, _ = self._execute_and_persist(
                db, payload=payload, suffix="partial-skip"
            )
            db.expire_all()
            inv_after = db.get(InventoryItem, inv_item.id)
            assert inv_after is not None
            self.assertEqual(inv_after.quantity - inv_after.consumed_quantity, Decimal("8"))
            cook_before_revert = db.get(RecipeCookLog, cook_log_id)
            assert cook_before_revert is not None and cook_before_revert.meal_log_id is not None
            meal_log_id = cook_before_revert.meal_log_id
            self.assertIsNotNone(db.get(MealLog, meal_log_id))

            reverted = AIRevertCoordinator.revert(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                actor_role=self.membership.role,
                operation_id=op.id,
                client_request_id="req-partial-skip-revert",
                now=NOW + timedelta(minutes=10),
            )
            self.assertEqual(reverted.projection.result_status, "reverted")
            db.expire_all()
            inv_reverted = db.get(InventoryItem, inv_item.id)
            assert inv_reverted is not None
            self.assertEqual(inv_reverted.quantity - inv_reverted.consumed_quantity, Decimal("10"))
            self.assertIsNone(db.get(MealLog, meal_log_id))
            cook_row = db.get(RecipeCookLog, cook_log_id)
            assert cook_row is not None
            self.assertEqual(cook_row.status, RecipeCookLogStatus.REVERTED.value)

    def test_recipe_cook_partial_deduction_all_zero_stock_commits_and_reverts(self) -> None:
        from app.core.enums import IngredientExpiryMode
        from app.models.domain import Ingredient

        with self.SessionLocal() as db:
            pepper = Ingredient(
                id="ingredient-cook-all-zero-pepper",
                family_id=self.family.id,
                name="黑胡椒",
                category="调料",
                default_unit="克",
                unit_conversions=[],
                default_storage="常温",
                default_expiry_mode=IngredientExpiryMode.NONE,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(pepper)
            db.flush()

            recipe, _, _ = self._seed_recipe_and_plan(
                db, suffix="all-zero", with_ingredient=False, with_plan=False
            )
            db.add(
                RecipeIngredient(
                    recipe_id=recipe.id,
                    ingredient_id=pepper.id,
                    ingredient_name="黑胡椒",
                    quantity=Decimal("2"),
                    unit="克",
                    note="",
                )
            )
            db.commit()

            payload = normalize_recipe_cook_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "recipe_cook",
                    "schemaVersion": "recipe_cook_operation.v2",
                    "recipeId": recipe.id,
                    "servings": 2,
                    "date": date(2026, 8, 24).isoformat(),
                    "mealType": "dinner",
                    "allowPartialInventoryDeduction": True,
                },
                phase="proposal",
            )
            self.assertEqual(payload["previewItems"], [])
            self.assertEqual(len(payload["shortages"]), 1)
            self.assertEqual(len(payload["inventoryBoundaries"]), 1)
            self.assertEqual(payload["inventoryBoundaries"][0]["ingredientId"], pepper.id)
            self.assertEqual(payload["inventoryBoundaries"][0]["batches"], [])

            op, cook_log_id, _ = self._execute_and_persist(
                db, payload=payload, suffix="all-zero"
            )
            cook_before_revert = db.get(RecipeCookLog, cook_log_id)
            assert cook_before_revert is not None and cook_before_revert.meal_log_id is not None
            meal_log_id = cook_before_revert.meal_log_id
            self.assertIsNotNone(db.get(MealLog, meal_log_id))

            reverted = AIRevertCoordinator.revert(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                actor_role=self.membership.role,
                operation_id=op.id,
                client_request_id="req-all-zero-revert",
                now=NOW + timedelta(minutes=12),
            )
            self.assertEqual(reverted.projection.result_status, "reverted")
            self.assertIsNone(db.get(MealLog, meal_log_id))
            cook_row = db.get(RecipeCookLog, cook_log_id)
            assert cook_row is not None
            self.assertEqual(cook_row.status, RecipeCookLogStatus.REVERTED.value)

    def test_recipe_cook_approval_rejects_partial_flag_tampering_and_accepts_legacy_none(self) -> None:
        from app.services.ai_operations.draft_specs.recipes import (
            RECIPE_COOK_APPROVAL_PROTECTED_FIELDS,
            _validate_recipe_cook_approval_value,
        )

        self.assertIn("allowPartialInventoryDeduction", RECIPE_COOK_APPROVAL_PROTECTED_FIELDS)
        with self.SessionLocal() as db:
            recipe, _, _ = self._seed_recipe_and_plan(
                db, suffix="tamper-partial", with_ingredient=True, with_plan=False
            )
            original = self._build_payload(db, recipe=recipe)

        # Tampering False -> True or alias or non-bool must be rejected.
        with self.assertRaises(ValueError):
            _validate_recipe_cook_approval_value(
                original, {**original, "allowPartialInventoryDeduction": True}
            )
        with self.assertRaises(ValueError):
            _validate_recipe_cook_approval_value(
                original, {**original, "allow_partial_inventory_deduction": True}
            )
        with self.assertRaises(ValueError):
            _validate_recipe_cook_approval_value(
                original, {**original, "allowPartialInventoryDeduction": 1}
            )
        with self.assertRaises(ValueError):
            _validate_recipe_cook_approval_value(
                {**original, "allowPartialInventoryDeduction": True},
                {**original, "allowPartialInventoryDeduction": False},
            )

        # Legacy draft omitting allowPartialInventoryDeduction accepts omitted or False, rejects True.
        legacy_original = {k: v for k, v in original.items() if k != "allowPartialInventoryDeduction"}
        _validate_recipe_cook_approval_value(legacy_original, dict(legacy_original))
        _validate_recipe_cook_approval_value(
            legacy_original, {**legacy_original, "allowPartialInventoryDeduction": False}
        )
        with self.assertRaises(ValueError):
            _validate_recipe_cook_approval_value(
                legacy_original, {**legacy_original, "allowPartialInventoryDeduction": True}
            )

    def test_recipe_cook_partial_available_stock_deducts_available_reverts_and_blocks_concurrent_restock(self) -> None:
        from app.core.enums import IngredientExpiryMode, IngredientQuantityTrackingMode, InventoryAvailabilityLevel, InventoryStatus
        from app.models.domain import Ingredient, IngredientInventoryState
        from app.services.ai_contracts.errors import AIConflictError

        # 1. Partial available stock (0 < available=2 < required=5): deducts available 2, commits, and reverts 2 back!
        with self.SessionLocal() as db:
            recipe, plan_item, inv_item = self._seed_recipe_and_plan(
                db, suffix="partial-avail", with_ingredient=True, with_plan=True
            )
            assert inv_item is not None and plan_item is not None
            inv_item.quantity = Decimal("2")
            inv_item.consumed_quantity = Decimal("0")
            db.commit()

            # Recipe default servings=2 needs 2 tomatoes; cooking servings=5 needs 5 tomatoes -> available=2, missing=3.
            payload = normalize_recipe_cook_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "recipe_cook",
                    "schemaVersion": "recipe_cook_operation.v2",
                    "recipeId": recipe.id,
                    "servings": 5,
                    "date": date(2026, 8, 24).isoformat(),
                    "mealType": "dinner",
                    "planItemId": plan_item.id,
                    "allowPartialInventoryDeduction": True,
                },
                phase="proposal",
            )
            self.assertEqual(len(payload["previewItems"]), 1)
            self.assertEqual(payload["previewItems"][0]["batches"][0]["quantity"], 2.0)
            self.assertIn("库存不足", payload["previewItems"][0]["deduction_note"])
            self.assertEqual(len(payload["shortages"]), 1)
            self.assertEqual(payload["shortages"][0]["available_quantity"], 2.0)
            self.assertEqual(payload["shortages"][0]["missing_quantity"], 3.0)

            op, cook_log_id, _ = self._execute_and_persist(
                db, payload=payload, suffix="partial-avail"
            )
            db.expire_all()
            inv_after = db.get(InventoryItem, inv_item.id)
            assert inv_after is not None
            self.assertEqual(inv_after.quantity - inv_after.consumed_quantity, Decimal("0"))
            cook_row = db.get(RecipeCookLog, cook_log_id)
            assert cook_row is not None and cook_row.meal_log_id is not None
            meal_log_id = cook_row.meal_log_id

            reverted = AIRevertCoordinator.revert(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                actor_role=self.membership.role,
                operation_id=op.id,
                client_request_id="req-partial-avail-revert",
                now=NOW + timedelta(minutes=10),
            )
            self.assertEqual(reverted.projection.result_status, "reverted")
            db.expire_all()
            inv_restored = db.get(InventoryItem, inv_item.id)
            assert inv_restored is not None
            self.assertEqual(inv_restored.quantity - inv_restored.consumed_quantity, Decimal("2"))
            self.assertIsNone(db.get(MealLog, meal_log_id))

        # 2. Concurrent restock of 0-stock ingredient + concurrent presence update between proposal and execute
        # MUST raise AIConflictError via OCC boundaries & preview/shortage expectation validation!
        with self.SessionLocal() as db:
            ginger = Ingredient(
                id="ingredient-occ-restock-ginger",
                family_id=self.family.id,
                name="生姜",
                category="调料",
                default_unit="克",
                unit_conversions=[],
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            coriander = Ingredient(
                id="ingredient-occ-presence-coriander",
                family_id=self.family.id,
                name="香菜",
                category="配料",
                default_unit="把",
                unit_conversions=[],
                quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([ginger, coriander])
            db.flush()

            recipe_occ, _, _ = self._seed_recipe_and_plan(
                db, suffix="occ-restock", with_ingredient=False, with_plan=False
            )
            db.add_all(
                [
                    RecipeIngredient(
                        recipe_id=recipe_occ.id,
                        ingredient_id=ginger.id,
                        ingredient_name="生姜",
                        quantity=Decimal("5"),
                        unit="克",
                        note="",
                    ),
                    RecipeIngredient(
                        recipe_id=recipe_occ.id,
                        ingredient_id=coriander.id,
                        ingredient_name="香菜",
                        quantity=Decimal("1"),
                        unit="把",
                        note="",
                    ),
                ]
            )
            db.commit()

            draft_payload = normalize_recipe_cook_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "recipe_cook",
                    "schemaVersion": "recipe_cook_operation.v2",
                    "recipeId": recipe_occ.id,
                    "servings": 2,
                    "date": date(2026, 8, 24).isoformat(),
                    "mealType": "dinner",
                    "allowPartialInventoryDeduction": True,
                },
                phase="proposal",
            )

            # Simulate concurrent restock of 0-stock ginger before approval executes.
            db.add(
                InventoryItem(
                    id="inv-occ-restock-ginger",
                    family_id=self.family.id,
                    ingredient_id=ginger.id,
                    quantity=Decimal("50"),
                    consumed_quantity=Decimal("0"),
                    disposed_quantity=Decimal("0"),
                    unit="克",
                    entered_quantity=Decimal("50"),
                    entered_unit="克",
                    status=InventoryStatus.FRESH,
                    purchase_date=date(2026, 8, 24),
                    expiry_date=None,
                    storage_location="冷藏",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            db.commit()

            with self.assertRaises(AIConflictError):
                draft_operation_registry.execute(
                    DraftExecuteContext(
                        db=db,
                        draft_type="recipe_cook",
                        family_id=self.family.id,
                        user_id=self.user.id,
                        payload=draft_payload,
                        operation_idempotency_key="ai-draft:occ-restock-ginger",
                        conversation_id="conv-occ-restock",
                        committed_at=NOW,
                        revertible_until=NOW + timedelta(hours=1),
                    )
                )
            db.rollback()

            # Now remove ginger batch and simulate concurrent presence state becoming sufficient.
            extra_batch = db.get(InventoryItem, "inv-occ-restock-ginger")
            if extra_batch is not None:
                db.delete(extra_batch)
            db.add(
                IngredientInventoryState(
                    id="state-occ-coriander",
                    family_id=self.family.id,
                    ingredient_id=coriander.id,
                    availability_level=InventoryAvailabilityLevel.SUFFICIENT,
                    inventory_status=InventoryStatus.FRESH,
                    purchase_date=date(2026, 8, 24),
                    expiry_date=None,
                    storage_location="冷藏",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            db.commit()

            with self.assertRaises(AIConflictError):
                draft_operation_registry.execute(
                    DraftExecuteContext(
                        db=db,
                        draft_type="recipe_cook",
                        family_id=self.family.id,
                        user_id=self.user.id,
                        payload=draft_payload,
                        operation_idempotency_key="ai-draft:occ-presence-coriander",
                        conversation_id="conv-occ-presence",
                        committed_at=NOW,
                        revertible_until=NOW + timedelta(hours=1),
                    )
                )
