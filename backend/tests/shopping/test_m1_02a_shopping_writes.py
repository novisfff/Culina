from __future__ import annotations

import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.ai.tools.draft_validation import normalize_shopping_list_draft
from app.core.enums import (
    ActivityAction,
    FoodType,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    UserRole,
)
from app.core.utils import utcnow
from app.models.domain import ActivityLog, Food, Ingredient, ShoppingListItem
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
                    "schemaVersion": "shopping_list.v1",
                    "items": [
                        {
                            "title": "番茄",
                            "ingredient_id": shopping_api_context.ingredient_id,
                            "quantity": 2,
                            "unit": "箱",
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
                    "schemaVersion": "shopping_list.v1",
                    "sourceDraftId": None,
                    "items": [
                        {
                            "title": "番茄",
                            "ingredient_id": shopping_api_context.ingredient_id,
                            "food_id": None,
                            "quantity": 0,
                            "unit": "个",
                            "quantity_mode": "track_quantity",
                            "display_label": None,
                            "reason": "",
                        }
                    ],
                },
                assert_updated_at_matches=_noop_updated_at,
            )

        with pytest.raises(ShoppingWriteValidationError, match="最多保留 1 位小数"):
            execute_shopping_list_draft(
                db,
                family_id=shopping_api_context.family_id,
                user_id=shopping_api_context.user_id,
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list.v1",
                    "sourceDraftId": None,
                    "items": [
                        {
                            "title": "希腊酸奶",
                            "ingredient_id": None,
                            "food_id": shopping_api_context.ready_food_id,
                            "quantity": 1.25,
                            "unit": "盒",
                            "quantity_mode": "track_quantity",
                            "display_label": None,
                            "reason": "",
                        }
                    ],
                },
                assert_updated_at_matches=_noop_updated_at,
            )

        with pytest.raises(ShoppingWriteValidationError, match="库存单位"):
            execute_shopping_list_draft(
                db,
                family_id=shopping_api_context.family_id,
                user_id=shopping_api_context.user_id,
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list.v1",
                    "sourceDraftId": None,
                    "items": [
                        {
                            "title": "希腊酸奶",
                            "ingredient_id": None,
                            "food_id": shopping_api_context.ready_food_id,
                            "quantity": 2,
                            "unit": "箱",
                            "quantity_mode": "track_quantity",
                            "display_label": None,
                            "reason": "",
                        }
                    ],
                },
                assert_updated_at_matches=_noop_updated_at,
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
            "schemaVersion": "shopping_list.v1",
            "sourceDraftId": None,
            "items": [
                {
                    "title": "番茄",
                    "quantity": 3,
                    "unit": "个",
                    "ingredient_id": shopping_api_context.ingredient_id,
                    "food_id": None,
                    "quantity_mode": "track_quantity",
                    "display_label": None,
                    "reason": "AI 补菜",
                },
                {
                    "title": "鸡蛋",
                    "quantity": 6,
                    "unit": "个",
                    "ingredient_id": egg.id,
                    "food_id": None,
                    "quantity_mode": "track_quantity",
                    "display_label": None,
                    "reason": "早餐",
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
                assert_updated_at_matches=_noop_updated_at,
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
