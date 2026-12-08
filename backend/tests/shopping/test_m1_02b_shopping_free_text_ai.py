from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.shopping import shopping_read_by_id, shopping_read_pending
from app.services.ai_contracts.draft_validation import normalize_shopping_list_draft
from app.core.enums import IngredientQuantityTrackingMode
from app.core.utils import utcnow
from app.models.domain import ActivityLog, ShoppingListItem
from app.services.ai_auto_execution.policy_registry import auto_execution_policy_registry
from app.services.ai_auto_execution.policy_types import (
    EffectiveAuthorization,
    TrustedResolutionSource,
)
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.ai_operations.shopping import execute_shopping_list_draft_receipt
from tests.shopping.test_shopping_list_api import ShoppingApiContext, shopping_api_context  # noqa: F401


def _noop_updated_at(*, actual, expected: str, label: str) -> None:
    return None


def test_shopping_read_tools_report_free_text_target_type(
    shopping_api_context: ShoppingApiContext,
) -> None:
    with shopping_api_context.SessionLocal() as db:
        free_text = ShoppingListItem(
            id="shopping-free-wrap",
            family_id=shopping_api_context.family_id,
            ingredient_id=None,
            food_id=None,
            title="保鲜膜",
            quantity=Decimal("1.00"),
            unit="卷",
            quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            display_label=None,
            reason="厨房耗材",
            done=False,
            created_by=shopping_api_context.user_id,
            updated_by=shopping_api_context.user_id,
        )
        food_item = ShoppingListItem(
            id="shopping-food-yogurt",
            family_id=shopping_api_context.family_id,
            ingredient_id=None,
            food_id=shopping_api_context.ready_food_id,
            title="希腊酸奶",
            quantity=Decimal("2.00"),
            unit="盒",
            quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            display_label=None,
            reason="早餐",
            done=False,
            created_by=shopping_api_context.user_id,
            updated_by=shopping_api_context.user_id,
        )
        db.add_all([free_text, food_item])
        db.commit()

        context = ToolContext(
            db=db,
            family_id=shopping_api_context.family_id,
            user_id=shopping_api_context.user_id,
            conversation_id="conv-free-text-read",
            run_id="run-free-text-read",
        )
        pending = shopping_read_pending(context, {"status": "pending"})
        target_type_by_id = {item["id"]: item["targetType"] for item in pending["items"]}
        assert target_type_by_id[shopping_api_context.item_id] == "ingredient"
        assert target_type_by_id[food_item.id] == "food"
        assert target_type_by_id[free_text.id] == "free_text"

        single = shopping_read_by_id(context, {"id": free_text.id})["item"]
        assert single["targetType"] == "free_text"
        assert single["ingredientId"] is None
        assert single["foodId"] is None
        assert single["title"] == "保鲜膜"


def test_ai_free_text_shopping_draft_normalizes_and_always_requires_manual_confirmation(
    shopping_api_context: ShoppingApiContext,
) -> None:
    with shopping_api_context.SessionLocal() as db:
        normalized = normalize_shopping_list_draft(
            db,
            family_id=shopping_api_context.family_id,
            conversation_id="conv-free-text-draft",
            payload={
                "draftType": "shopping_list",
                "schemaVersion": "shopping_list_operation.v1",
                "operations": [
                    {"operationId": "op-free-1", "action": "create", "payload": {"title": " 保鲜膜 ", "reason": "厨房消耗品"}},
                    {
                        "operationId": "op-free-2",
                        "action": "create",
                        "payload": {
                            "title": "洗洁精",
                            "quantityMode": "not_track_quantity",
                            "displayLabel": "快用完了",
                            "reason": "刷碗",
                        },
                    },
                ],
            },
        )
        first = normalized["operations"][0]["payload"]
        second = normalized["operations"][1]["payload"]
        assert first == {
            "title": "保鲜膜",
            "quantity": 1.0,
            "unit": "份",
            "ingredient_id": None,
            "food_id": None,
            "quantity_mode": "track_quantity",
            "display_label": None,
            "reason": "厨房消耗品",
        }
        assert second == {
            "title": "洗洁精",
            "quantity": 1.0,
            "unit": "份",
            "ingredient_id": None,
            "food_id": None,
            "quantity_mode": "not_track_quantity",
            "display_label": "快用完了",
            "reason": "刷碗",
        }

        with pytest.raises(ValueError, match="只能选择一个采购对象"):
            normalize_shopping_list_draft(
                db,
                family_id=shopping_api_context.family_id,
                conversation_id="conv-free-text-draft",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-conflict-1",
                            "action": "create",
                            "payload": {
                                "title": "冲突项",
                                "ingredient_id": shopping_api_context.ingredient_id,
                                "food_id": shopping_api_context.ready_food_id,
                                "quantity": 1,
                                "unit": "个",
                            },
                        }
                    ],
                },
            )

        # Free-text items must never bypass manual confirmation via auto-execution.
        auth = EffectiveAuthorization(
            enabled=True,
            source="catalog_default",
            snapshot={"source": "catalog_default"},
            reason_codes=(),
        )
        _, decision = auto_execution_policy_registry.evaluate_draft(
            db=db,
            family_id=shopping_api_context.family_id,
            actor_user_id=shopping_api_context.user_id,
            draft_type="shopping_list",
            payload=normalized,
            evidence_input={
                "intentClarity": "explicit_complete",
                "sourceQuotes": [{"fields": ["action"], "text": "加入购物清单"}],
                "resolutionSources": [],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            current_message="把保鲜膜和洗洁精加入购物清单",
            trusted_resolution_sources={
                "art-1": TrustedResolutionSource(
                    kind="conversation_artifact",
                    reference_id="art-1",
                    family_id=shopping_api_context.family_id,
                    entity_versions={},
                    entity_values={},
                )
            },
            authorization=auth,
            auto_execution_attempted=False,
            has_continuation=False,
            registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
        )
        assert decision.route == "manual_confirmation"


def test_ai_free_text_shopping_draft_executes_create_and_update_cleanly(
    shopping_api_context: ShoppingApiContext,
) -> None:
    with shopping_api_context.SessionLocal() as db:
        create_payload = normalize_shopping_list_draft(
            db,
            family_id=shopping_api_context.family_id,
            conversation_id="conv-free-exec",
            payload={
                "draftType": "shopping_list",
                "schemaVersion": "shopping_list_operation.v1",
                "operations": [
                    {
                        "operationId": "op-free-exec-1",
                        "action": "create",
                        "payload": {"title": "保鲜膜", "quantity": 2, "unit": "卷", "reason": "厨房耗材"},
                    }
                ],
            },
        )
        create_receipt = execute_shopping_list_draft_receipt(
            DraftExecuteContext(
                db=db,
                family_id=shopping_api_context.family_id,
                user_id=shopping_api_context.user_id,
                draft_type="shopping_list",
                payload=create_payload,
                concurrency_strategy="entity_version",
                operation_idempotency_key="op-free-create",
                conversation_id="conv-free-exec",
                committed_at=utcnow(),
                revertible_until=utcnow(),
            )
        )
        db.commit()

        assert create_receipt.revert_adapter_key == "shopping_list.safe_write.v1"
        assert create_receipt.revert_context is not None
        assert create_receipt.revert_context["mode"] == "add"
        assert len(create_receipt.entity_ids) == 1
        created_id = create_receipt.entity_ids[0]
        created_item = db.get(ShoppingListItem, created_id)
        assert created_item is not None
        assert created_item.ingredient_id is None
        assert created_item.food_id is None
        assert created_item.title == "保鲜膜"
        assert created_item.quantity == Decimal("2.00")
        assert created_item.unit == "卷"
        assert create_receipt.business_entity["operations"][0]["item"]["target_type"] == "free_text"

        # Update free-text item via shopping_list_operation.v1 (stays free_text and manual-only).
        update_payload = normalize_shopping_list_draft(
            db,
            family_id=shopping_api_context.family_id,
            conversation_id="conv-free-exec",
            payload={
                "draftType": "shopping_list",
                "schemaVersion": "shopping_list_operation.v1",
                "operations": [
                    {
                        "operationId": "op-update-free",
                        "action": "update",
                        "targetId": created_id,
                        "expectedRowVersion": created_item.row_version,
                        "payload": {
                            "title": "加厚保鲜膜",
                            "quantity": 3,
                            "unit": "卷",
                            "reason": "换大号",
                        },
                    }
                ],
            },
        )
        update_receipt = execute_shopping_list_draft_receipt(
            DraftExecuteContext(
                db=db,
                family_id=shopping_api_context.family_id,
                user_id=shopping_api_context.user_id,
                draft_type="shopping_list",
                payload=update_payload,
                concurrency_strategy="entity_version",
                operation_idempotency_key="op-free-update",
                conversation_id="conv-free-exec",
                committed_at=utcnow(),
                revertible_until=utcnow(),
            )
        )
        db.commit()

        assert update_receipt.revert_adapter_key is None
        assert update_receipt.revert_context is None
        updated_item = db.get(ShoppingListItem, created_id)
        assert updated_item is not None
        assert updated_item.title == "加厚保鲜膜"
        assert updated_item.quantity == Decimal("3.00")
        assert updated_item.reason == "换大号"
        logs = list(
            db.scalars(
                select(ActivityLog).where(
                    ActivityLog.family_id == shopping_api_context.family_id,
                    ActivityLog.entity_id == created_id,
                )
            )
        )
        assert len(logs) == 2


def test_ai_free_text_restore_requires_manual_confirmation_even_in_mixed_batch(
    shopping_api_context: ShoppingApiContext,
) -> None:
    with shopping_api_context.SessionLocal() as db:
        bound_done = ShoppingListItem(
            id="shopping-bound-done",
            family_id=shopping_api_context.family_id,
            ingredient_id=shopping_api_context.ingredient_id,
            food_id=None,
            title="鸡蛋",
            quantity=Decimal("1.00"),
            unit="盒",
            quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            display_label=None,
            reason="早餐",
            done=True,
            created_by=shopping_api_context.user_id,
            updated_by=shopping_api_context.user_id,
        )
        free_done = ShoppingListItem(
            id="shopping-free-done",
            family_id=shopping_api_context.family_id,
            ingredient_id=None,
            food_id=None,
            title="保鲜膜",
            quantity=Decimal("1.00"),
            unit="卷",
            quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            display_label=None,
            reason="厨房耗材",
            done=True,
            created_by=shopping_api_context.user_id,
            updated_by=shopping_api_context.user_id,
        )
        db.add_all([bound_done, free_done])
        db.commit()

        auth = EffectiveAuthorization(
            enabled=True,
            source="catalog_default",
            snapshot={"source": "catalog_default"},
            reason_codes=(),
        )
        trusted_sources = {
            "art-restore": TrustedResolutionSource(
                kind="conversation_artifact",
                reference_id="art-restore",
                family_id=shopping_api_context.family_id,
                entity_versions={
                    bound_done.id: bound_done.updated_at.isoformat(),
                    free_done.id: free_done.updated_at.isoformat(),
                },
                entity_values={
                    bound_done.id: {"title": "鸡蛋", "done": True},
                    free_done.id: {"title": "保鲜膜", "done": True},
                },
            )
        }

        # Single free-text restore and mixed (bound + free-text) restore must both route to manual_confirmation.
        for targets in ([free_done], [bound_done, free_done]):
            restore_payload = normalize_shopping_list_draft(
                db,
                family_id=shopping_api_context.family_id,
                conversation_id="conv-free-restore",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "operationId": f"op-restore-{row.id}",
                            "action": "set_done",
                            "targetId": row.id,
                            "expectedRowVersion": row.row_version,
                            "payload": {"done": False, "reason": ""},
                        }
                        for row in targets
                    ],
                },
            )
            _, decision = auto_execution_policy_registry.evaluate_draft(
                db=db,
                family_id=shopping_api_context.family_id,
                actor_user_id=shopping_api_context.user_id,
                draft_type="shopping_list",
                payload=restore_payload,
                evidence_input={
                    "intentClarity": "explicit_complete",
                    "sourceQuotes": [
                        {
                            "fields": [f"operations[{i}].action", f"operations[{i}].payload.done"],
                            "text": "恢复待买",
                        }
                        for i in range(len(targets))
                    ],
                    "resolutionSources": [
                        {"field": f"operations[{i}].targetId", "source": "art-restore", "entityId": row.id}
                        for i, row in enumerate(targets)
                    ],
                    "ambiguityCodes": [],
                    "defaultedFields": [],
                },
                current_message="把鸡蛋和保鲜膜恢复待买",
                trusted_resolution_sources=trusted_sources,
                authorization=auth,
                auto_execution_attempted=False,
                has_continuation=False,
                registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
            )
            assert decision.route == "manual_confirmation"

        # Manual execution of a mixed restore batch containing free-text must not capture auto-revert context.
        mixed_payload = normalize_shopping_list_draft(
            db,
            family_id=shopping_api_context.family_id,
            conversation_id="conv-free-restore",
            payload={
                "draftType": "shopping_list",
                "schemaVersion": "shopping_list_operation.v1",
                "operations": [
                    {
                        "operationId": "op-restore-bound",
                        "action": "set_done",
                        "targetId": bound_done.id,
                        "expectedRowVersion": bound_done.row_version,
                        "payload": {"done": False, "reason": ""},
                    },
                    {
                        "operationId": "op-restore-free",
                        "action": "set_done",
                        "targetId": free_done.id,
                        "expectedRowVersion": free_done.row_version,
                        "payload": {"done": False, "reason": ""},
                    },
                ],
            },
        )
        restore_receipt = execute_shopping_list_draft_receipt(
            DraftExecuteContext(
                db=db,
                family_id=shopping_api_context.family_id,
                user_id=shopping_api_context.user_id,
                draft_type="shopping_list",
                payload=mixed_payload,
                concurrency_strategy="entity_version",
                operation_idempotency_key="op-mixed-restore",
                conversation_id="conv-free-restore",
                committed_at=utcnow(),
                revertible_until=utcnow(),
            )
        )
        db.commit()
        assert restore_receipt.revert_adapter_key is None
        assert restore_receipt.revert_context is None
        assert db.get(ShoppingListItem, free_done.id).done is False
        assert db.get(ShoppingListItem, bound_done.id).done is False


def test_ai_shopping_update_preserves_omitted_fields_and_honors_explicit_unbind(
    shopping_api_context: ShoppingApiContext,
) -> None:
    with shopping_api_context.SessionLocal() as db:
        free_item = ShoppingListItem(
            id="shopping-free-patch",
            family_id=shopping_api_context.family_id,
            ingredient_id=None,
            food_id=None,
            title="保鲜膜",
            quantity=Decimal("3.00"),
            unit="卷",
            quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            display_label=None,
            reason="厨房用",
            done=False,
            created_by=shopping_api_context.user_id,
            updated_by=shopping_api_context.user_id,
        )
        db.add(free_item)
        db.commit()

        # Partial free-text update: only changing title preserves quantity, unit, and reason.
        free_patch = normalize_shopping_list_draft(
            db,
            family_id=shopping_api_context.family_id,
            conversation_id="conv-patch",
            payload={
                "draftType": "shopping_list",
                "schemaVersion": "shopping_list_operation.v1",
                "operations": [
                    {
                        "operationId": "op-patch-free",
                        "action": "update",
                        "targetId": free_item.id,
                        "expectedRowVersion": free_item.row_version,
                        "payload": {"title": "加厚保鲜膜"},
                    }
                ],
            },
        )
        assert free_patch["operations"][0]["payload"] == {
            "title": "加厚保鲜膜",
            "quantity": 3.0,
            "unit": "卷",
            "ingredient_id": None,
            "food_id": None,
            "quantity_mode": "track_quantity",
            "display_label": None,
            "reason": "厨房用",
        }

        # Partial bound ingredient update: omitting ingredient_id & reason preserves binding and reason.
        bound_item = db.get(ShoppingListItem, shopping_api_context.item_id)
        assert bound_item is not None
        bound_item.reason = "做番茄炒蛋"
        db.commit()

        bound_patch = normalize_shopping_list_draft(
            db,
            family_id=shopping_api_context.family_id,
            conversation_id="conv-patch",
            payload={
                "draftType": "shopping_list",
                "schemaVersion": "shopping_list_operation.v1",
                "operations": [
                    {
                        "operationId": "op-patch-bound",
                        "action": "update",
                        "targetId": bound_item.id,
                        "expectedRowVersion": bound_item.row_version,
                        "payload": {"quantity": 5},
                    }
                ],
            },
        )
        assert bound_patch["operations"][0]["payload"]["ingredient_id"] == shopping_api_context.ingredient_id
        assert bound_patch["operations"][0]["payload"]["food_id"] is None
        assert bound_patch["operations"][0]["payload"]["quantity"] == 5.0
        assert bound_patch["operations"][0]["payload"]["unit"] == bound_item.unit
        assert bound_patch["operations"][0]["payload"]["reason"] == "做番茄炒蛋"

        # Explicit unbind (ingredient_id=None, food_id=None) and explicit reason="" both take effect.
        unbind_patch = normalize_shopping_list_draft(
            db,
            family_id=shopping_api_context.family_id,
            conversation_id="conv-patch",
            payload={
                "draftType": "shopping_list",
                "schemaVersion": "shopping_list_operation.v1",
                "operations": [
                    {
                        "operationId": "op-unbind-bound",
                        "action": "update",
                        "targetId": bound_item.id,
                        "expectedRowVersion": bound_item.row_version,
                        "payload": {
                            "ingredient_id": None,
                            "food_id": None,
                            "title": "散装小番茄",
                            "reason": "",
                        },
                    }
                ],
            },
        )
        assert unbind_patch["operations"][0]["payload"] == {
            "title": "散装小番茄",
            "quantity": float(bound_item.quantity),
            "unit": bound_item.unit,
            "ingredient_id": None,
            "food_id": None,
            "quantity_mode": bound_item.quantity_mode.value,
            "display_label": bound_item.display_label,
            "reason": "",
        }
