from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from ._support import AIAgentInfraTestCase

from app.core.enums import (
    InventoryOperationChangeType,
    InventoryOperationEntityType,
    InventoryOperationStatus,
    InventoryOperationType,
    UserRole,
)
from app.models.domain import InventoryOperation, InventoryOperationLine
from app.schemas.ai import AIApprovalDecisionResponse, AIOperationResultCardDataDTO
from app.schemas.ai_auto_execution import AIOperationResultProjectionOut, AIRevertResponseDTO
from app.services.ai_auto_execution.policy_types import (
    AI_CACHE_SCOPES,
    VALID_AI_CACHE_SCOPES,
)
from app.services.ai_operations.draft_specs.recipes import _execute_recipe, _execute_recipe_cook
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.ai_revert.adapters.inventory_operation_ref import InventoryOperationRefAdapter
from app.services.ai_revert.coordinator import (
    VALID_CACHE_SCOPES,
    AIRevertCoordinator,
    _normalize_cache_scopes,
)
from app.services.ai_revert.types import AIRevertContext, AIRevertResult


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
            result_card={"id": "operation-result:draft-1", "type": "operation_result", "title": "结果", "data": {}},
            cache_scopes=["recipe", "food", "ai_conversation"],
            server_now=NOW,
            replayed=False,
        )
        self.assertEqual(revert_dto.cache_scopes, ["recipe", "food", "ai_conversation"])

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
            self.assertEqual(
                _normalize_cache_scopes(["recipe", bad_scope]),
                ("recipe", "ai_conversation"),
            )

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
        self.assertIn("cache_scopes", AIApprovalDecisionResponse.model_fields)

    def test_recipe_draft_specs_emit_recipe_scope_across_create_update_delete_and_cook(self) -> None:
        with self.SessionLocal() as db:
            delete_ctx = DraftExecuteContext(
                db=db,
                draft_type="recipe",
                family_id=self.family.id,
                user_id=self.user.id,
                payload={"action": "delete", "targetId": "recipe-del-1", "before": {"title": "清炒时蔬"}},
                assert_updated_at_matches=lambda **_kwargs: None,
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
                assert_updated_at_matches=lambda **_kwargs: None,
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

    def test_inventory_operation_ref_adapter_derives_cache_scopes_from_operation_lines(self) -> None:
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
                (InventoryOperationEntityType.SHOPPING_LIST_ITEM, InventoryOperationEntityType.INVENTORY_ITEM),
                ("shopping_list", "inventory", "ai_conversation"),
            ),
            (
                "food_and_shopping",
                (InventoryOperationEntityType.FOOD, InventoryOperationEntityType.SHOPPING_LIST_ITEM),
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
