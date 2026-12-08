from __future__ import annotations

import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.services.ai_contracts.draft_validation import normalize_shopping_list_draft
from app.core.enums import (
    ActivityAction,
    FoodType,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    UserRole,
)
from app.core.utils import utcnow
from app.models.domain import ActivityLog, Food, Ingredient, ShoppingListItem
from app.services.ai_auto_execution.policy_registry import auto_execution_policy_registry
from app.services.ai_auto_execution.policy_types import (
    AutoExecutionPolicyContext,
    EffectiveAuthorization,
    TrustedResolutionSource,
)
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.ai_operations.shopping import (
    execute_shopping_list_draft,
    execute_shopping_list_draft_receipt,
)
from app.services.ai_revert.adapters.shopping_safe_write import ShoppingSafeWriteRevertAdapter
from app.services.ai_revert.types import AIRevertContext
from app.services.shopping_writes import ShoppingWriteValidationError, merge_shopping_reasons
from tests.shopping.test_shopping_list_api import ShoppingApiContext, shopping_api_context  # noqa: F401


def _noop_updated_at(*, actual, expected: str, label: str) -> None:
    return None


def test_shopping_writes_and_api_import_without_circular_dependency() -> None:
    backend_root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": str(backend_root)}
    for module_name in (
        "app.services.shopping_writes",
        "app.api.shopping_list",
    ):
        result = subprocess.run(
            [sys.executable, "-c", f"import {module_name}"],
            cwd=str(backend_root),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, f"Standalone import failed for {module_name}:\n{result.stderr}"


def test_rest_create_merges_open_same_target_and_unit_and_dedups_reasons(
    shopping_api_context: ShoppingApiContext,
) -> None:
    # Existing open item: shopping-own (ingredient-own "番茄", qty=2, unit="个", reason="晚餐")
    merged_resp = shopping_api_context.client.post(
        "/api/shopping-list",
        json={
            "title": "番茄",
            "quantity": 3,
            "unit": "个",
            "ingredient_id": shopping_api_context.ingredient_id,
            "reason": "周末备菜",
        },
    )
    assert merged_resp.status_code == 201, merged_resp.text
    merged = merged_resp.json()
    assert merged["id"] == shopping_api_context.item_id
    assert merged["quantity"] == 5.0
    assert merged["unit"] == "个"
    assert merged["reason"] == "晚餐；周末备菜"
    assert merged["row_version"] == 2

    # Adding the exact same reason again does not duplicate the segment
    dedup_reason_resp = shopping_api_context.client.post(
        "/api/shopping-list",
        json={
            "title": "番茄",
            "quantity": 1,
            "unit": "个",
            "ingredient_id": shopping_api_context.ingredient_id,
            "reason": "晚餐",
        },
    )
    assert dedup_reason_resp.status_code == 201, dedup_reason_resp.text
    assert dedup_reason_resp.json()["id"] == shopping_api_context.item_id
    assert dedup_reason_resp.json()["quantity"] == 6.0
    assert dedup_reason_resp.json()["reason"] == "晚餐；周末备菜"

    # Explicit merge_strategy="separate" creates a distinct row
    separate_resp = shopping_api_context.client.post(
        "/api/shopping-list",
        json={
            "title": "番茄",
            "quantity": 2,
            "unit": "个",
            "ingredient_id": shopping_api_context.ingredient_id,
            "reason": "单独买",
            "merge_strategy": "separate",
        },
    )
    assert separate_resp.status_code == 201, separate_resp.text
    assert separate_resp.json()["id"] != shopping_api_context.item_id
    assert separate_resp.json()["quantity"] == 2.0

    # Adding a different supported unit does not merge into "个"
    with shopping_api_context.SessionLocal() as db:
        ingredient = db.get(Ingredient, shopping_api_context.ingredient_id)
        assert ingredient is not None
        ingredient.unit_conversions = [{"unit": "斤", "ratio_to_default": 3}]
        db.commit()

    diff_unit_resp = shopping_api_context.client.post(
        "/api/shopping-list",
        json={
            "title": "番茄",
            "quantity": 1.5,
            "unit": "斤",
            "ingredient_id": shopping_api_context.ingredient_id,
            "reason": "做汤",
        },
    )
    assert diff_unit_resp.status_code == 201, diff_unit_resp.text
    assert diff_unit_resp.json()["id"] != shopping_api_context.item_id
    assert diff_unit_resp.json()["unit"] == "斤"

    with shopping_api_context.SessionLocal() as db:
        merge_log = db.scalar(
            select(ActivityLog)
            .where(
                ActivityLog.family_id == shopping_api_context.family_id,
                ActivityLog.action == ActivityAction.UPDATE,
                ActivityLog.entity_type == "ShoppingListItem",
                ActivityLog.entity_id == shopping_api_context.item_id,
            )
            .order_by(ActivityLog.created_at.asc(), ActivityLog.id.asc())
        )
        assert merge_log is not None
        assert "合并待买 番茄" in merge_log.summary


def test_rest_create_merges_ready_food_and_presence_ingredient_and_skips_done_rows(
    shopping_api_context: ShoppingApiContext,
) -> None:
    # 1. Ready food merges with 0.1 stock precision preserved
    first_food = shopping_api_context.client.post(
        "/api/shopping-list",
        json={
            "title": "希腊酸奶",
            "quantity": 1.5,
            "unit": "盒",
            "food_id": shopping_api_context.ready_food_id,
            "reason": "早餐",
        },
    )
    assert first_food.status_code == 201, first_food.text
    second_food = shopping_api_context.client.post(
        "/api/shopping-list",
        json={
            "title": "希腊酸奶",
            "quantity": 0.5,
            "unit": "盒",
            "food_id": shopping_api_context.ready_food_id,
            "reason": "加餐",
        },
    )
    assert second_food.status_code == 201, second_food.text
    assert second_food.json()["id"] == first_food.json()["id"]
    assert second_food.json()["quantity"] == 2.0
    assert second_food.json()["reason"] == "早餐；加餐"

    # Marking it done prevents subsequent adds from merging into the completed row
    done_resp = shopping_api_context.client.patch(
        f"/api/shopping-list/{first_food.json()['id']}",
        json={"done": True, "expected_row_version": second_food.json()["row_version"]},
    )
    assert done_resp.status_code == 200, done_resp.text
    third_food = shopping_api_context.client.post(
        "/api/shopping-list",
        json={
            "title": "希腊酸奶",
            "quantity": 1,
            "unit": "盒",
            "food_id": shopping_api_context.ready_food_id,
            "reason": "新的一轮",
        },
    )
    assert third_food.status_code == 201, third_food.text
    assert third_food.json()["id"] != first_food.json()["id"]
    assert third_food.json()["done"] is False

    # 2. Presence-only (NOT_TRACK_QUANTITY) ingredient merges without inflating quantity above 1
    with shopping_api_context.SessionLocal() as db:
        salt = Ingredient(
            id="ingredient-presence-salt",
            family_id=shopping_api_context.family_id,
            name="食盐",
            category="调料",
            default_unit="g",
            unit_conversions=[],
            quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
            default_storage="常温",
            default_expiry_mode=IngredientExpiryMode.NONE,
            notes="",
            created_by=shopping_api_context.user_id,
            updated_by=shopping_api_context.user_id,
        )
        db.add(salt)
        db.commit()

    salt_1 = shopping_api_context.client.post(
        "/api/shopping-list",
        json={
            "title": "食盐",
            "unit": "份",
            "ingredient_id": "ingredient-presence-salt",
            "reason": "快用完了",
        },
    )
    assert salt_1.status_code == 201, salt_1.text
    salt_2 = shopping_api_context.client.post(
        "/api/shopping-list",
        json={
            "title": "食盐",
            "unit": "袋",
            "ingredient_id": "ingredient-presence-salt",
            "reason": "周末炖肉",
        },
    )
    assert salt_2.status_code == 201, salt_2.text
    assert salt_2.json()["id"] == salt_1.json()["id"]
    assert salt_2.json()["quantity"] == 1.0
    assert salt_2.json()["display_label"] == "需要补充"
    assert salt_2.json()["reason"] == "快用完了；周末炖肉"


def test_write_entry_validates_quantity_precision_and_units_for_rest_and_ai(
    shopping_api_context: ShoppingApiContext,
) -> None:
    # REST rejects unsupported ingredient unit
    bad_ing_unit = shopping_api_context.client.post(
        "/api/shopping-list",
        json={
            "title": "番茄",
            "quantity": 2,
            "unit": "箱",
            "ingredient_id": shopping_api_context.ingredient_id,
        },
    )
    assert bad_ing_unit.status_code == 422

    # REST rejects mismatched food stock_unit
    bad_food_unit = shopping_api_context.client.post(
        "/api/shopping-list",
        json={
            "title": "希腊酸奶",
            "quantity": 2,
            "unit": "箱",
            "food_id": shopping_api_context.ready_food_id,
        },
    )
    assert bad_food_unit.status_code == 422

    # REST rejects 2-decimal food quantity
    bad_food_precision = shopping_api_context.client.post(
        "/api/shopping-list",
        json={
            "title": "希腊酸奶",
            "quantity": 1.25,
            "unit": "盒",
            "food_id": shopping_api_context.ready_food_id,
        },
    )
    assert bad_food_precision.status_code == 422

    # AI normalization and execution enforce identical quantity/unit/precision rules
    with shopping_api_context.SessionLocal() as db:
        with pytest.raises(ValueError, match="不支持单位"):
            normalize_shopping_list_draft(
                db,
                family_id=shopping_api_context.family_id,
                conversation_id="conv-1",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-bad-unit",
                            "action": "create",
                            "payload": {
                                "title": "番茄",
                                "ingredient_id": shopping_api_context.ingredient_id,
                                "quantity": 2,
                                "unit": "箱",
                            },
                        }
                    ],
                },
            )

        with pytest.raises(ValueError, match="必须大于 0"):
            execute_shopping_list_draft(
                db,
                family_id=shopping_api_context.family_id,
                user_id=shopping_api_context.user_id,
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "sourceDraftId": None,
                    "operations": [
                        {
                            "operationId": "op-zero-qty",
                            "action": "create",
                            "payload": {
                                "title": "番茄",
                                "ingredient_id": shopping_api_context.ingredient_id,
                                "food_id": None,
                                "quantity": 0,
                                "unit": "个",
                                "quantity_mode": "track_quantity",
                                "display_label": None,
                                "reason": "",
                            },
                        }
                    ],
                },
            )

        with pytest.raises(ShoppingWriteValidationError, match="最多保留 1 位小数"):
            execute_shopping_list_draft(
                db,
                family_id=shopping_api_context.family_id,
                user_id=shopping_api_context.user_id,
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "sourceDraftId": None,
                    "operations": [
                        {
                            "operationId": "op-bad-prec",
                            "action": "create",
                            "payload": {
                                "title": "希腊酸奶",
                                "ingredient_id": None,
                                "food_id": shopping_api_context.ready_food_id,
                                "quantity": 1.25,
                                "unit": "盒",
                                "quantity_mode": "track_quantity",
                                "display_label": None,
                                "reason": "",
                            },
                        }
                    ],
                },
            )

        with pytest.raises(ShoppingWriteValidationError, match="库存单位"):
            execute_shopping_list_draft(
                db,
                family_id=shopping_api_context.family_id,
                user_id=shopping_api_context.user_id,
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "sourceDraftId": None,
                    "operations": [
                        {
                            "operationId": "op-bad-food-unit",
                            "action": "create",
                            "payload": {
                                "title": "希腊酸奶",
                                "ingredient_id": None,
                                "food_id": shopping_api_context.ready_food_id,
                                "quantity": 2,
                                "unit": "箱",
                                "quantity_mode": "track_quantity",
                                "display_label": None,
                                "reason": "",
                            },
                        }
                    ],
                },
            )


def test_ai_create_merge_reverts_by_restoring_pre_merge_state_without_deleting_existing_item(
    shopping_api_context: ShoppingApiContext,
) -> None:
    with shopping_api_context.SessionLocal() as db:
        egg = Ingredient(
            id="ingredient-egg-revert",
            family_id=shopping_api_context.family_id,
            name="鸡蛋",
            category="蛋奶",
            default_unit="个",
            unit_conversions=[],
            default_storage="冷藏",
            default_expiry_mode=IngredientExpiryMode.NONE,
            notes="",
            created_by=shopping_api_context.user_id,
            updated_by=shopping_api_context.user_id,
        )
        db.add(egg)
        db.commit()

        # Batch add: tomato merges into pre-existing shopping-own (qty=2, reason="晚餐"),
        # while egg creates a brand-new row.
        payload = {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list_operation.v1",
            "sourceDraftId": None,
            "operations": [
                {
                    "operationId": "op-merge-tomato",
                    "action": "create",
                    "payload": {
                        "title": "番茄",
                        "quantity": 3,
                        "unit": "个",
                        "ingredient_id": shopping_api_context.ingredient_id,
                        "food_id": None,
                        "quantity_mode": "track_quantity",
                        "display_label": None,
                        "reason": "AI 补菜",
                    },
                },
                {
                    "operationId": "op-create-egg",
                    "action": "create",
                    "payload": {
                        "title": "鸡蛋",
                        "quantity": 6,
                        "unit": "个",
                        "ingredient_id": egg.id,
                        "food_id": None,
                        "quantity_mode": "track_quantity",
                        "display_label": None,
                        "reason": "早餐",
                    },
                },
            ],
        }
        receipt = execute_shopping_list_draft_receipt(
            DraftExecuteContext(
                db=db,
                family_id=shopping_api_context.family_id,
                user_id=shopping_api_context.user_id,
                draft_type="shopping_list",
                payload=payload,
                concurrency_strategy="insert",
                operation_idempotency_key="op-merge-revert-1",
                conversation_id="conv-merge-revert",
                committed_at=utcnow(),
                revertible_until=utcnow(),
            )
        )
        db.commit()

        assert receipt.revert_adapter_key == "shopping_list.safe_write.v1"
        assert receipt.revert_context is not None

        merged_tomato = db.get(ShoppingListItem, shopping_api_context.item_id)
        assert merged_tomato is not None
        assert merged_tomato.quantity == Decimal("5.00")
        assert merged_tomato.reason == "晚餐；AI 补菜"

        created_egg_id = next(item_id for item_id in receipt.entity_ids if item_id != shopping_api_context.item_id)
        assert db.get(ShoppingListItem, created_egg_id) is not None

        # Reverting must restore merged tomato back to 2/"晚餐" AND delete newly created egg
        adapter = ShoppingSafeWriteRevertAdapter()
        revert_result = adapter.revert(
            AIRevertContext(
                db=db,
                operation=SimpleNamespace(revert_context_json=receipt.revert_context),
                family_id=shopping_api_context.family_id,
                actor_user_id=shopping_api_context.user_id,
                actor_role=UserRole.OWNER,
                now=utcnow(),
            )
        )
        db.commit()

        assert revert_result.result_json == {"restored": True, "count": 2}
        ops_by_id = {entry["id"]: entry["operation"] for entry in revert_result.entities}
        assert ops_by_id[shopping_api_context.item_id] == "update"
        assert ops_by_id[created_egg_id] == "delete"

        restored_tomato = db.get(ShoppingListItem, shopping_api_context.item_id)
        assert restored_tomato is not None
        assert restored_tomato.quantity == Decimal("2.00")
        assert restored_tomato.unit == "个"
        assert restored_tomato.reason == "晚餐"
        assert db.get(ShoppingListItem, created_egg_id) is None


def test_reason_merge_truncates_safely_within_255_chars() -> None:
    existing = "原因甲" * 60
    incoming = "原因乙" * 60
    merged = merge_shopping_reasons(existing, incoming)
    assert len(merged) <= 255
    assert merged.startswith("原因甲")


def test_ai_mixed_batch_excludes_unchanged_untracked_merge_from_revert_context(
    shopping_api_context: ShoppingApiContext,
) -> None:
    with shopping_api_context.SessionLocal() as db:
        salt = Ingredient(
            id="ingredient-salt-noop",
            family_id=shopping_api_context.family_id,
            name="食盐",
            category="调味",
            default_unit="袋",
            unit_conversions=[],
            quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
            default_storage="常温",
            default_expiry_mode=IngredientExpiryMode.NONE,
            notes="",
            created_by=shopping_api_context.user_id,
            updated_by=shopping_api_context.user_id,
        )
        egg = Ingredient(
            id="ingredient-egg-mixed",
            family_id=shopping_api_context.family_id,
            name="鸡蛋",
            category="蛋奶",
            default_unit="个",
            unit_conversions=[],
            quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            default_storage="冷藏",
            default_expiry_mode=IngredientExpiryMode.NONE,
            notes="",
            created_by=shopping_api_context.user_id,
            updated_by=shopping_api_context.user_id,
        )
        existing_salt = ShoppingListItem(
            id="shopping-salt-existing",
            family_id=shopping_api_context.family_id,
            ingredient_id=salt.id,
            title="食盐",
            quantity=Decimal("1.00"),
            unit="袋",
            quantity_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
            display_label="需要补充",
            reason="做饭用",
            done=False,
            created_by=shopping_api_context.user_id,
            updated_by=shopping_api_context.user_id,
        )
        db.add_all([salt, egg, existing_salt])
        db.commit()

        salt_payload = {
            "title": "食盐",
            "quantity": 1,
            "unit": "袋",
            "ingredient_id": salt.id,
            "food_id": None,
            "quantity_mode": "not_track_quantity",
            "display_label": "需要补充",
            "reason": "做饭用",
        }
        egg_payload = {
            "title": "鸡蛋",
            "quantity": 6,
            "unit": "个",
            "ingredient_id": egg.id,
            "food_id": None,
            "quantity_mode": "track_quantity",
            "display_label": None,
            "reason": "早餐",
        }
        for index, payload in enumerate(
            (
                {
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "sourceDraftId": None,
                    "operations": [
                        {"operationId": "op-salt", "action": "create", "payload": salt_payload},
                        {"operationId": "op-egg", "action": "create", "payload": egg_payload},
                    ],
                },
            ),
            start=1,
        ):
            receipt = execute_shopping_list_draft_receipt(
                DraftExecuteContext(
                    db=db,
                    family_id=shopping_api_context.family_id,
                    user_id=shopping_api_context.user_id,
                    draft_type="shopping_list",
                    payload=payload,
                    concurrency_strategy="insert",
                    operation_idempotency_key=f"op-mixed-noop-{index}",
                    conversation_id=f"conv-mixed-noop-{index}",
                    committed_at=utcnow(),
                    revertible_until=utcnow(),
                )
            )
            db.commit()

            assert receipt.revert_adapter_key == "shopping_list.safe_write.v1"
            assert receipt.revert_context is not None
            revert_ids = [rec["shopping_item_id"] for rec in receipt.revert_context["items"]]
            assert existing_salt.id not in revert_ids
            assert len(revert_ids) == 1
            created_egg_id = revert_ids[0]

            # User checks off pre-existing salt after AI batch; reverting newly added egg still succeeds.
            salt_row = db.get(ShoppingListItem, existing_salt.id)
            assert salt_row is not None
            salt_row.done = True
            salt_row.updated_by = shopping_api_context.user_id
            db.commit()

            adapter = ShoppingSafeWriteRevertAdapter()
            revert_result = adapter.revert(
                AIRevertContext(
                    db=db,
                    operation=SimpleNamespace(revert_context_json=receipt.revert_context),
                    family_id=shopping_api_context.family_id,
                    actor_user_id=shopping_api_context.user_id,
                    actor_role=UserRole.OWNER,
                    now=utcnow(),
                )
            )
            db.commit()

            assert revert_result.result_json == {"restored": True, "count": 1}
            assert [entry["id"] for entry in revert_result.entities] == [created_egg_id]
            assert db.get(ShoppingListItem, created_egg_id) is None
            salt_revert_logs = list(
                db.scalars(
                    select(ActivityLog).where(
                        ActivityLog.family_id == shopping_api_context.family_id,
                        ActivityLog.entity_id == existing_salt.id,
                        ActivityLog.summary == "撤销 AI 购物清单变更",
                    )
                )
            )
            assert salt_revert_logs == []

            # Reopen salt for second schema iteration
            salt_row.done = False
            db.commit()


def test_shopping_safe_write_policy_handles_satisfied_and_partial_untracked_creates(
    shopping_api_context: ShoppingApiContext,
) -> None:
    with shopping_api_context.SessionLocal() as db:
        salt = Ingredient(
            id="ingredient-salt-policy",
            family_id=shopping_api_context.family_id,
            name="食盐",
            category="调味",
            default_unit="袋",
            unit_conversions=[],
            quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
            default_storage="常温",
            default_expiry_mode=IngredientExpiryMode.NONE,
            notes="",
            created_by=shopping_api_context.user_id,
            updated_by=shopping_api_context.user_id,
        )
        existing_salt = ShoppingListItem(
            id="shopping-salt-policy",
            family_id=shopping_api_context.family_id,
            ingredient_id=salt.id,
            title="食盐",
            quantity=Decimal("1.00"),
            unit="袋",
            quantity_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
            display_label="需要补充",
            reason="做饭用",
            done=False,
            created_by=shopping_api_context.user_id,
            updated_by=shopping_api_context.user_id,
        )
        db.add_all([salt, existing_salt])
        db.commit()

        auth = EffectiveAuthorization(
            enabled=True,
            source="catalog_default",
            snapshot={"source": "catalog_default"},
            reason_codes=(),
        )
        salt_item = {
            "title": "食盐",
            "quantity": 1,
            "unit": "袋",
            "ingredient_id": salt.id,
            "food_id": None,
            "quantity_mode": "not_track_quantity",
            "display_label": "需要补充",
            "reason": "做饭用",
        }
        tomato_item = {
            "title": "番茄",
            "quantity": 3,
            "unit": "个",
            "ingredient_id": shopping_api_context.ingredient_id,
            "food_id": None,
            "quantity_mode": "track_quantity",
            "display_label": None,
            "reason": "炒蛋",
        }

        def _eval_payload(payload: dict, facts: dict) -> tuple:
            fact_fields = list(facts.keys())
            action_fields = [f"operations[{i}].action" for i in range(len(payload["operations"]))]
            return auto_execution_policy_registry.evaluate_draft(
                db=db,
                family_id=shopping_api_context.family_id,
                actor_user_id=shopping_api_context.user_id,
                draft_type="shopping_list",
                payload=payload,
                evidence_input={
                    "intentClarity": "explicit_complete",
                    "sourceQuotes": [{"fields": action_fields, "text": "加入购物清单"}],
                    "resolutionSources": [
                        {
                            "fields": fact_fields,
                            "kind": "conversation_artifact",
                            "referenceId": "art-salt",
                            "entityId": "subj-salt",
                            "rowVersion": 1,
                        }
                    ],
                    "ambiguityCodes": [],
                    "defaultedFields": [],
                },
                current_message="把食盐和番茄加入购物清单",
                trusted_resolution_sources={
                    "art-salt": TrustedResolutionSource(
                        kind="conversation_artifact",
                        reference_id="art-salt",
                        family_id=shopping_api_context.family_id,
                        entity_versions={"subj-salt": 1},
                        entity_values={"subj-salt": facts},
                    )
                },
                authorization=auth,
                auto_execution_attempted=False,
                has_continuation=False,
                registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
            )

        # 1. Fully satisfied untracked create -> no_change (confirmed under lock)
        for payload, facts in (
            (
                {
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "sourceDraftId": None,
                    "operations": [{"operationId": "op-1", "action": "create", "payload": salt_item}],
                },
                {"operations[0].payload.ingredient_id": salt.id},
            ),
        ):
            evidence, decision = _eval_payload(payload, facts)
            assert decision.route == "no_change"
            locked_decision = auto_execution_policy_registry.recheck_no_change_under_lock(
                context=AutoExecutionPolicyContext(
                    db=db,
                    family_id=shopping_api_context.family_id,
                    actor_user_id=shopping_api_context.user_id,
                    draft_type="shopping_list",
                    payload=payload,
                    evidence=evidence,
                    authorization=auth,
                    auto_execution_attempted=False,
                    has_continuation=False,
                    registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
                ),
                expected_policy_key=decision.policy_key,
                expected_policy_version=decision.policy_version,
            )
            assert locked_decision.route == "no_change"

        # 2. Partially satisfied batch ([satisfied salt, new tomato]) -> manual_confirmation
        _, partial_decision = _eval_payload(
            {
                "draftType": "shopping_list",
                "schemaVersion": "shopping_list_operation.v1",
                "sourceDraftId": None,
                "operations": [
                    {"operationId": "op-p1", "action": "create", "payload": salt_item},
                    {"operationId": "op-p2", "action": "create", "payload": tomato_item},
                ],
            },
            {
                "operations[0].payload.ingredient_id": salt.id,
                "operations[1].payload.ingredient_id": shopping_api_context.ingredient_id,
                "operations[1].payload.quantity": 3,
                "operations[1].payload.unit": "个",
            },
        )
        assert partial_decision.route == "manual_confirmation"

        # 3. Untracked item with a brand-new reason -> auto_execute (will mutate notes)
        _, new_reason_decision = _eval_payload(
            {
                "draftType": "shopping_list",
                "schemaVersion": "shopping_list_operation.v1",
                "sourceDraftId": None,
                "operations": [{"operationId": "op-r1", "action": "create", "payload": {**salt_item, "reason": "腌肉用"}}],
            },
            {"operations[0].payload.ingredient_id": salt.id},
        )
        assert new_reason_decision.route == "auto_execute"

        # 4. If existing salt reason changed concurrently before lock_no_change_targets,
        #    recheck_no_change_under_lock must fail closed to manual_confirmation.
        stale_payload = {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list_operation.v1",
            "sourceDraftId": None,
            "operations": [{"operationId": "op-s1", "action": "create", "payload": salt_item}],
        }
        stale_evidence, stale_decision = _eval_payload(
            stale_payload,
            {"operations[0].payload.ingredient_id": salt.id},
        )
        assert stale_decision.route == "no_change"
        salt_row = db.get(ShoppingListItem, existing_salt.id)
        assert salt_row is not None
        salt_row.reason = "煲汤用"
        db.commit()
        degraded = auto_execution_policy_registry.recheck_no_change_under_lock(
            context=AutoExecutionPolicyContext(
                db=db,
                family_id=shopping_api_context.family_id,
                actor_user_id=shopping_api_context.user_id,
                draft_type="shopping_list",
                payload=stale_payload,
                evidence=stale_evidence,
                authorization=auth,
                auto_execution_attempted=False,
                has_continuation=False,
                registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
            ),
            expected_policy_key=stale_decision.policy_key,
            expected_policy_version=stale_decision.policy_version,
        )
        assert degraded.route == "manual_confirmation"
        assert "target_changed_before_no_change" in degraded.reason_codes


def test_merge_rejects_legacy_two_decimal_ready_food_without_silent_truncation(
    shopping_api_context: ShoppingApiContext,
) -> None:
    with shopping_api_context.SessionLocal() as db:
        legacy_yogurt = ShoppingListItem(
            id="shopping-legacy-yogurt",
            family_id=shopping_api_context.family_id,
            food_id=shopping_api_context.ready_food_id,
            title="希腊酸奶",
            quantity=Decimal("1.25"),
            unit="盒",
            quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            reason="历史AI写入",
            done=False,
            created_by=shopping_api_context.user_id,
            updated_by=shopping_api_context.user_id,
        )
        db.add(legacy_yogurt)
        db.commit()

    response = shopping_api_context.client.post(
        "/api/shopping-list",
        json={
            "title": "希腊酸奶",
            "quantity": 0.1,
            "unit": "盒",
            "food_id": shopping_api_context.ready_food_id,
            "reason": "再补一点",
        },
    )
    assert response.status_code == 422
    assert "已有采购数量" in response.json()["detail"]

    with shopping_api_context.SessionLocal() as db:
        preserved = db.get(ShoppingListItem, "shopping-legacy-yogurt")
        assert preserved is not None
        assert preserved.quantity == Decimal("1.25")
        assert preserved.reason == "历史AI写入"


def test_merge_preserves_existing_title_so_revert_restores_exact_pre_merge_row(
    shopping_api_context: ShoppingApiContext,
) -> None:
    with shopping_api_context.SessionLocal() as db:
        tomato = db.get(Ingredient, shopping_api_context.ingredient_id)
        assert tomato is not None
        tomato.name = "小番茄"
        db.commit()

        payload = {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list_operation.v1",
            "sourceDraftId": None,
            "operations": [
                {
                    "operationId": "op-preserve-title",
                    "action": "create",
                    "payload": {
                        "title": "小番茄",
                        "quantity": 3,
                        "unit": "个",
                        "ingredient_id": shopping_api_context.ingredient_id,
                        "food_id": None,
                        "quantity_mode": "track_quantity",
                        "display_label": None,
                        "reason": "沙拉",
                    },
                }
            ],
        }
        receipt = execute_shopping_list_draft_receipt(
            DraftExecuteContext(
                db=db,
                family_id=shopping_api_context.family_id,
                user_id=shopping_api_context.user_id,
                draft_type="shopping_list",
                payload=payload,
                concurrency_strategy="insert",
                operation_idempotency_key="op-title-preserve",
                conversation_id="conv-title-preserve",
                committed_at=utcnow(),
                revertible_until=utcnow(),
            )
        )
        db.commit()

        assert receipt.revert_adapter_key == "shopping_list.safe_write.v1"
        assert receipt.revert_context is not None
        merged = db.get(ShoppingListItem, shopping_api_context.item_id)
        assert merged is not None
        assert merged.title == "番茄"
        assert merged.quantity == Decimal("5.00")

        ShoppingSafeWriteRevertAdapter().revert(
            AIRevertContext(
                db=db,
                operation=SimpleNamespace(revert_context_json=receipt.revert_context),
                family_id=shopping_api_context.family_id,
                actor_user_id=shopping_api_context.user_id,
                actor_role=UserRole.OWNER,
                now=utcnow(),
            )
        )
        db.commit()

        restored = db.get(ShoppingListItem, shopping_api_context.item_id)
        assert restored is not None
        assert restored.title == "番茄"
        assert restored.quantity == Decimal("2.00")
        assert restored.reason == "晚餐"


def test_manual_draft_merging_duplicate_items_deduplicates_receipt_items(
    shopping_api_context: ShoppingApiContext,
) -> None:
    with shopping_api_context.SessionLocal() as db:
        business_entity, entity_ids = execute_shopping_list_draft(
            db,
            family_id=shopping_api_context.family_id,
            user_id=shopping_api_context.user_id,
            payload={
                "draftType": "shopping_list",
                "schemaVersion": "shopping_list_operation.v1",
                "sourceDraftId": None,
                "operations": [
                    {
                        "operationId": "op-dup-1",
                        "action": "create",
                        "payload": {
                            "title": "希腊酸奶",
                            "quantity": 2,
                            "unit": "盒",
                            "ingredient_id": None,
                            "food_id": shopping_api_context.ready_food_id,
                            "quantity_mode": "track_quantity",
                            "display_label": None,
                            "reason": "早餐",
                        },
                    },
                    {
                        "operationId": "op-dup-2",
                        "action": "create",
                        "payload": {
                            "title": "希腊酸奶",
                            "quantity": 3,
                            "unit": "盒",
                            "ingredient_id": None,
                            "food_id": shopping_api_context.ready_food_id,
                            "quantity_mode": "track_quantity",
                            "display_label": None,
                            "reason": "加餐",
                        },
                    },
                ],
            },
        )
        db.commit()

        assert len(entity_ids) == 1
        assert len(business_entity["operations"]) == 1
        assert business_entity["operations"][0]["item"]["id"] == entity_ids[0]
        assert business_entity["operations"][0]["item"]["quantity"] == 5.0
        assert business_entity["operations"][0]["item"]["reason"] == "早餐；加餐"


def test_reopen_completed_ingredient_item_with_reason_syncs_legacy_unit_and_validates_explicit_unit(
    shopping_api_context: ShoppingApiContext,
) -> None:
    with shopping_api_context.SessionLocal() as db:
        ingredient = db.get(Ingredient, shopping_api_context.ingredient_id)
        item = db.get(ShoppingListItem, shopping_api_context.item_id)
        assert ingredient is not None and item is not None
        item.done = True
        item.unit = "袋"
        item.quantity = Decimal("2.00")
        ingredient.default_unit = "克"
        ingredient.unit_conversions = []
        db.commit()
        row_version = int(item.row_version)

    # Reopening done=False alongside reason normalizes legacy unit "袋" -> "克".
    ok_res = shopping_api_context.client.patch(
        f"/api/shopping-list/{shopping_api_context.item_id}",
        json={
            "done": False,
            "reason": "周末做菜补买",
            "expected_row_version": row_version,
        },
    )
    assert ok_res.status_code == 200, ok_res.text
    body = ok_res.json()
    assert body["done"] is False
    assert body["unit"] == "克"
    assert body["reason"] == "周末做菜补买"

    # Re-complete with stale unit again, then explicitly submit an unsupported unit:
    # explicit unit must still be rejected.
    with shopping_api_context.SessionLocal() as db:
        item = db.get(ShoppingListItem, shopping_api_context.item_id)
        assert item is not None
        item.done = True
        item.unit = "袋"
        db.commit()
        next_version = int(item.row_version)

    bad_unit_res = shopping_api_context.client.patch(
        f"/api/shopping-list/{shopping_api_context.item_id}",
        json={
            "done": False,
            "reason": "改原因并填错单位",
            "unit": "升",
            "expected_row_version": next_version,
        },
    )
    assert bad_unit_res.status_code in {400, 422}, bad_unit_res.text
