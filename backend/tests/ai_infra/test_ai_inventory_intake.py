import json
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from app.services.ai_contracts.errors import ApprovalRequired
from app.ai.runtime.provider import BaseChatProvider, ChatProviderResult
from app.ai.skills.registry import build_workspace_skill_registry
from app.ai.tools import ToolContext, ToolExecutor, build_workspace_tool_registry
from app.ai.workspace_service import AIApplicationService
from sqlalchemy import func, select

from app.models.domain import Food, Ingredient, InventoryItem, InventoryOperation, ShoppingListItem
from app.core.enums import FoodType, IngredientExpiryMode, InventoryStatus
from app.services.ai_operations.drafts import normalize_ai_draft_payload
from app.services.ai_operations.executor import execute_ai_operation_draft
from app.services.ai_operations.registry import draft_operation_registry
from app.services.ai_operations.inventory_intake import (
    execute_inventory_intake_draft,
    validate_inventory_intake_approval_value,
)
from app.services.ai_operations.registry_types import DraftExecuteContext

from ._support import AIAgentInfraTestCase


class AIInventoryIntakeTestCase(AIAgentInfraTestCase):
    def _executor(self, db):
        return ToolExecutor(
            build_workspace_tool_registry(),
            ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conversation-inventory-intake",
                run_id="run-inventory-intake",
            ),
        )

    def _shopping_item(self, db, *, item_id: str, ingredient_id: str = "ingredient-tomato", title: str = "番茄", quantity: str = "3") -> ShoppingListItem:
        ingredient = db.get(Ingredient, ingredient_id)
        assert ingredient is not None
        item = ShoppingListItem(
            id=item_id,
            family_id=self.family.id,
            ingredient_id=ingredient.id,
            title=title,
            quantity=Decimal(quantity),
            unit="个",
            reason="补货",
            done=False,
            created_by=self.user.id,
            updated_by=self.user.id,
        )
        db.add(item)
        db.flush()
        return item

    def _ready_food(self, db, *, food_id: str = "food-ready-beef", name: str = "卤牛肉") -> Food:
        food = Food(
            id=food_id,
            family_id=self.family.id,
            name=name,
            type=FoodType.READY_MADE,
            category="熟食",
            default_unit="份",
            default_storage="冷藏",
            flavor_tags=[],
            scene="",
            notes="",
        )
        db.add(food)
        db.flush()
        db.add(
            InventoryItem(
                id=f"inv-{food_id}",
                family_id=self.family.id,
                target_type="food",
                ingredient_id=None,
                food_id=food_id,
                quantity=Decimal("1"),
                consumed_quantity=Decimal("0"),
                disposed_quantity=Decimal("0"),
                unit="份",
                entered_quantity=Decimal("1"),
                entered_unit="份",
                status=InventoryStatus.FRESH,
                purchase_date=date.today(),
                storage_location="冷藏",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
        )
        db.flush()
        return food

    def _base_draft(
        self,
        *,
        items: list[dict],
        ignored_items: list[dict] | None = None,
        intake_date: str | None = None,
        source_type: str = "receipt_image",
        intake_date_source: str = "receipt",
        source_reference: dict | None = None,
    ) -> dict:
        return {
            "draftType": "inventory_intake",
            "schemaVersion": "inventory_intake.v1",
            "sourceType": source_type,
            "sourceReference": source_reference if source_reference is not None else {"mediaId": "media_xxx"},
            "intakeDate": intake_date or date.today().isoformat(),
            "intakeDateSource": intake_date_source,
            "items": items,
            "ignoredItems": ignored_items or [],
        }

    def test_registry_exposes_only_inventory_intake_draft(self) -> None:
        self.assertTrue(draft_operation_registry.supports("inventory_intake"))
        self.assertFalse(draft_operation_registry.supports("shopping_intake"))
        definition = build_workspace_tool_registry().get("inventory.create_intake_draft")
        self.assertEqual(definition.draft_types, ["inventory_intake"])
        self.assertEqual(definition.side_effect, "draft")
        self.assertTrue(definition.requires_confirmation)

    def test_old_shopping_intake_draft_is_not_registered(self) -> None:
        self.assertFalse(draft_operation_registry.supports("shopping_intake"))
        registry = build_workspace_tool_registry()
        tool_names = {tool.name for tool in registry.list()}
        self.assertNotIn("shopping.create_intake_draft", tool_names)
        self.assertIn("inventory.create_intake_draft", tool_names)

    def test_normalizer_stamps_shopping_target_and_versions(self) -> None:
        with self.SessionLocal() as db:
            ingredient = db.get(Ingredient, "ingredient-tomato")
            assert ingredient is not None
            item = self._shopping_item(db, item_id="shopping-ai-intake-tomato")

            result = self._executor(db).call(
                "inventory.create_intake_draft",
                {
                    "draft": self._base_draft(
                        items=[
                            {
                                "lineId": "line-1",
                                "sourceLineId": "receipt-1",
                                "sourceText": "番茄 2个",
                                "sourceKind": "shopping_item",
                                "action": "stock_and_fulfill",
                                "shoppingItemId": item.id,
                                "targetKind": "exact_ingredient",
                                "targetId": ingredient.id,
                                "enteredQuantity": "2",
                                "enteredUnit": "个",
                                "inventoryStatus": "fresh",
                                "storageLocation": "冷藏",
                                "notes": "",
                            }
                        ]
                    )
                },
            )

            draft = result["draft"]
            normalized = draft["items"][0]
            self.assertEqual(draft["draftType"], "inventory_intake")
            self.assertEqual(draft["schemaVersion"], "inventory_intake.v1")
            self.assertTrue(draft["clientRequestId"].startswith("ai-inventory-intake-"))
            self.assertEqual(normalized["shoppingItemId"], item.id)
            self.assertEqual(normalized["expectedShoppingItemRowVersion"], item.row_version)
            self.assertEqual(normalized["title"], item.title)
            self.assertEqual(normalized["plannedQuantity"], "3")
            self.assertEqual(normalized["plannedUnit"], "个")
            self.assertEqual(normalized["targetId"], ingredient.id)
            self.assertEqual(normalized["expectedIngredientRowVersion"], ingredient.row_version)
            self.assertEqual(normalized["actualQuantity"], "2")
            self.assertEqual(normalized["actualUnit"], "个")
            self.assertIsInstance(normalized["before"], dict)
            self.assertIsInstance(normalized["impact"], dict)

    def test_normalizer_stamps_direct_food_target_and_versions(self) -> None:
        with self.SessionLocal() as db:
            food = self._ready_food(db)

            result = self._executor(db).call(
                "inventory.create_intake_draft",
                {
                    "draft": self._base_draft(
                        source_type="gift",
                        intake_date_source="user_explicit",
                        items=[
                            {
                                "lineId": "line-food",
                                "sourceLineId": "gift-1",
                                "sourceText": "卤牛肉 1份",
                                "sourceKind": "direct",
                                "action": "stock_only",
                                "targetKind": "food",
                                "targetId": food.id,
                                "enteredQuantity": "1",
                                "enteredUnit": "份",
                                "storageLocation": "冷藏",
                                "notes": "朋友送来",
                            }
                        ],
                    )
                },
            )

            draft = result["draft"]
            normalized = draft["items"][0]
            self.assertEqual(normalized["sourceKind"], "direct")
            self.assertEqual(normalized["action"], "stock_only")
            self.assertEqual(normalized["targetKind"], "food")
            self.assertEqual(normalized["targetId"], food.id)
            self.assertEqual(normalized["expectedFoodRowVersion"], food.row_version)
            self.assertIsNone(normalized["shoppingItemId"])
            self.assertEqual(normalized["actualQuantity"], "1")
            self.assertEqual(normalized["actualUnit"], "份")
            self.assertIsInstance(normalized["before"], dict)

    def test_normalizer_keeps_ignored_items_read_only(self) -> None:
        with self.SessionLocal() as db:
            ingredient = db.get(Ingredient, "ingredient-tomato")
            assert ingredient is not None
            item = self._shopping_item(db, item_id="shopping-ai-intake-ignored")

            draft = self._executor(db).call(
                "inventory.create_intake_draft",
                {
                    "draft": self._base_draft(
                        items=[
                            {
                                "lineId": "line-1",
                                "sourceLineId": "receipt-1",
                                "sourceText": "番茄 2个",
                                "sourceKind": "shopping_item",
                                "action": "stock_and_fulfill",
                                "shoppingItemId": item.id,
                                "targetKind": "exact_ingredient",
                                "targetId": ingredient.id,
                                "enteredQuantity": "2",
                                "enteredUnit": "个",
                                "inventoryStatus": "fresh",
                                "storageLocation": "冷藏",
                            }
                        ],
                        ignored_items=[
                            {
                                "sourceLineId": "receipt-4",
                                "sourceText": "垃圾袋 1个",
                                "displayName": "垃圾袋",
                                "reasonCode": "non_inventory_item",
                                "reason": "非食品库存对象，本次不会入库",
                            }
                        ],
                    )
                },
            )["draft"]

            self.assertEqual(len(draft["ignoredItems"]), 1)
            ignored = draft["ignoredItems"][0]
            self.assertEqual(ignored["sourceLineId"], "receipt-4")
            self.assertEqual(ignored["displayName"], "垃圾袋")
            self.assertEqual(ignored["reasonCode"], "non_inventory_item")

            submitted = {
                **draft,
                "ignoredItems": [
                    {
                        **ignored,
                        "reason": "尝试修改只读忽略项",
                        "displayName": "被改名",
                    }
                ],
            }
            with self.assertRaisesRegex(ValueError, "忽略|只读|不能修改"):
                validate_inventory_intake_approval_value(draft, submitted)

    def test_normalizer_rejects_ambiguous_or_unresolved_rows(self) -> None:
        with self.SessionLocal() as db:
            item = self._shopping_item(db, item_id="shopping-ai-intake-ambiguous")
            # Blocker markers are rejected before approval; schema also forbids matchLevel.
            with self.assertRaisesRegex(ValueError, "歧义|未解决|目标|候选|unknown fields|matchLevel"):
                self._executor(db).call(
                    "inventory.create_intake_draft",
                    {
                        "draft": self._base_draft(
                            items=[
                                {
                                    "lineId": "line-1",
                                    "sourceLineId": "receipt-1",
                                    "sourceText": "番茄",
                                    "sourceKind": "shopping_item",
                                    "action": "stock_and_fulfill",
                                    "shoppingItemId": item.id,
                                    "targetKind": "exact_ingredient",
                                    "matchLevel": "ambiguous",
                                }
                            ]
                        )
                    },
                )

            with self.assertRaisesRegex(ValueError, "目标|未解决|不能为空"):
                self._executor(db).call(
                    "inventory.create_intake_draft",
                    {
                        "draft": self._base_draft(
                            items=[
                                {
                                    "lineId": "line-2",
                                    "sourceLineId": "receipt-2",
                                    "sourceText": "未知食材",
                                    "sourceKind": "direct",
                                    "action": "stock_only",
                                    "targetKind": "exact_ingredient",
                                }
                            ]
                        )
                    },
                )

            from app.services.ai_operations.inventory_intake import normalize_inventory_intake_draft
            from app.services.ai_operations.registry_types import DraftNormalizeContext

            with self.assertRaisesRegex(ValueError, "歧义|未解决|候选"):
                normalize_inventory_intake_draft(
                    DraftNormalizeContext(
                        db=db,
                        draft_type="inventory_intake",
                        family_id=self.family.id,
                        user_id=self.user.id,
                        conversation_id="conversation-inventory-intake",
                        payload=self._base_draft(
                            items=[
                                {
                                    "lineId": "line-3",
                                    "sourceLineId": "receipt-3",
                                    "sourceText": "番茄",
                                    "sourceKind": "shopping_item",
                                    "action": "stock_and_fulfill",
                                    "shoppingItemId": item.id,
                                    "targetKind": "exact_ingredient",
                                    "targetId": "ingredient-tomato",
                                    "matchLevel": "ambiguous",
                                    "matchReason": "多个候选",
                                }
                            ]
                        ),
                    )
                )

    def test_inventory_intake_draft_rejects_more_than_thirty_original_lines(self) -> None:
        with self.SessionLocal() as db:
            ingredient = db.get(Ingredient, "ingredient-tomato")
            assert ingredient is not None
            item = self._shopping_item(db, item_id="shopping-ai-intake-thirty")
            items = [
                {
                    "lineId": f"line-{index}",
                    "sourceLineId": f"source-{index}",
                    "sourceText": f"番茄 {index}",
                    "sourceKind": "shopping_item" if index == 0 else "direct",
                    "action": "stock_and_fulfill" if index == 0 else "skip",
                    "shoppingItemId": item.id if index == 0 else None,
                    "targetKind": "exact_ingredient" if index == 0 else "none",
                    "targetId": ingredient.id if index == 0 else None,
                    "enteredQuantity": "1" if index == 0 else None,
                    "enteredUnit": "个" if index == 0 else None,
                    "inventoryStatus": "fresh" if index == 0 else None,
                    "storageLocation": "冷藏" if index == 0 else None,
                }
                for index in range(20)
            ]
            ignored = [
                {
                    "sourceLineId": f"ignored-{index}",
                    "sourceText": f"垃圾袋 {index}",
                    "displayName": f"垃圾袋{index}",
                    "reasonCode": "non_inventory_item",
                    "reason": "非食品",
                }
                for index in range(11)
            ]
            with self.assertRaisesRegex(ValueError, "30"):
                self._executor(db).call(
                    "inventory.create_intake_draft",
                    {"draft": self._base_draft(items=items, ignored_items=ignored)},
                )

    def test_approval_allows_action_quantity_date_storage_expiry_status_and_notes(self) -> None:
        with self.SessionLocal() as db:
            ingredient = db.get(Ingredient, "ingredient-tomato")
            assert ingredient is not None
            item = self._shopping_item(db, item_id="shopping-ai-intake-editable")
            draft = self._executor(db).call(
                "inventory.create_intake_draft",
                {
                    "draft": self._base_draft(
                        items=[
                            {
                                "lineId": "line-1",
                                "sourceLineId": "receipt-1",
                                "sourceText": "番茄 2个",
                                "sourceKind": "shopping_item",
                                "action": "stock_and_fulfill",
                                "shoppingItemId": item.id,
                                "targetKind": "exact_ingredient",
                                "targetId": ingredient.id,
                                "enteredQuantity": "2",
                                "enteredUnit": "个",
                                "inventoryStatus": "fresh",
                                "storageLocation": "冷藏",
                                "notes": "",
                            }
                        ]
                    )
                },
            )["draft"]

            # Editable stock fields remain mutable on approval.
            stock_submitted = {
                **draft,
                "intakeDate": draft["intakeDate"],
                "items": [
                    {
                        **draft["items"][0],
                        "enteredQuantity": "1",
                        "enteredUnit": "个",
                        "inventoryStatus": "opened",
                        "storageLocation": "冷冻",
                        "expiryDate": (date.today()).isoformat(),
                        "notes": "用户修改备注",
                        "action": "stock_and_fulfill",
                    }
                ],
            }
            validate_inventory_intake_approval_value(draft, stock_submitted)
            stock_payload = normalize_ai_draft_payload(
                db,
                draft_type="inventory_intake",
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conversation-inventory-intake",
                payload=stock_submitted,
                phase="approval",
            )
            stock_row = stock_payload["items"][0]
            self.assertEqual(stock_row["enteredQuantity"], "1")
            self.assertEqual(stock_row["actualQuantity"], "1")
            self.assertEqual(stock_row["inventoryStatus"], "opened")
            self.assertEqual(stock_row["storageLocation"], "冷冻")
            self.assertEqual(stock_row["notes"], "用户修改备注")
            self.assertEqual(stock_row["action"], "stock_and_fulfill")
            self.assertEqual(stock_row["targetKind"], draft["items"][0]["targetKind"])
            self.assertEqual(stock_row["targetId"], draft["items"][0]["targetId"])
            self.assertEqual(stock_row["expectedShoppingItemRowVersion"], draft["items"][0]["expectedShoppingItemRowVersion"])
            self.assertEqual(stock_row["expectedIngredientRowVersion"], draft["items"][0]["expectedIngredientRowVersion"])
            self.assertEqual(stock_row["before"], draft["items"][0]["before"])

            # Action may change to fulfill_without_stock while target identity stays immutable.
            fulfill_submitted = {
                **draft,
                "intakeDate": draft["intakeDate"],
                "items": [
                    {
                        **draft["items"][0],
                        "action": "fulfill_without_stock",
                        "notes": "改成仅完成采购",
                    }
                ],
            }
            validate_inventory_intake_approval_value(draft, fulfill_submitted)
            fulfill_payload = normalize_ai_draft_payload(
                db,
                draft_type="inventory_intake",
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conversation-inventory-intake",
                payload=fulfill_submitted,
                phase="approval",
            )
            fulfill_row = fulfill_payload["items"][0]
            self.assertEqual(fulfill_row["action"], "fulfill_without_stock")
            self.assertEqual(fulfill_row["targetKind"], draft["items"][0]["targetKind"])
            self.assertEqual(fulfill_row["targetId"], draft["items"][0]["targetId"])
            self.assertEqual(fulfill_row["notes"], "改成仅完成采购")
            self.assertIsNone(fulfill_row.get("actualQuantity"))
            self.assertIsNone(fulfill_row.get("storageLocation"))
            self.assertTrue(fulfill_row["impact"]["fulfillsShopping"])
            self.assertFalse(fulfill_row["impact"]["stocksInventory"])

            # Action may also change to skip when another executable row remains;
            # skipping every row is rejected before commit.
            skip_all_submitted = {
                **draft,
                "items": [
                    {
                        **draft["items"][0],
                        "action": "skip",
                        "notes": "本次跳过",
                    }
                ],
            }
            validate_inventory_intake_approval_value(draft, skip_all_submitted)
            with self.assertRaisesRegex(ValueError, "skip|跳过|至少|可执行"):
                normalize_ai_draft_payload(
                    db,
                    draft_type="inventory_intake",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conversation-inventory-intake",
                    payload=skip_all_submitted,
                    phase="approval",
                )

            food = self._ready_food(db, food_id="food-ready-skip-editable")
            two_row_draft = self._executor(db).call(
                "inventory.create_intake_draft",
                {
                    "draft": self._base_draft(
                        items=[
                            {
                                "lineId": "line-1",
                                "sourceLineId": "receipt-1",
                                "sourceText": "番茄 2个",
                                "sourceKind": "shopping_item",
                                "action": "stock_and_fulfill",
                                "shoppingItemId": item.id,
                                "targetKind": "exact_ingredient",
                                "targetId": ingredient.id,
                                "enteredQuantity": "2",
                                "enteredUnit": "个",
                                "inventoryStatus": "fresh",
                                "storageLocation": "冷藏",
                                "notes": "",
                            },
                            {
                                "lineId": "line-2",
                                "sourceLineId": "receipt-2",
                                "sourceText": "卤牛肉 1份",
                                "sourceKind": "direct",
                                "action": "stock_only",
                                "targetKind": "food",
                                "targetId": food.id,
                                "enteredQuantity": "1",
                                "enteredUnit": "份",
                                "storageLocation": "冷藏",
                                "notes": "",
                            },
                        ]
                    )
                },
            )["draft"]
            skip_submitted = {
                **two_row_draft,
                "items": [
                    {
                        **two_row_draft["items"][0],
                        "action": "skip",
                        "notes": "本次跳过",
                    },
                    two_row_draft["items"][1],
                ],
            }
            validate_inventory_intake_approval_value(two_row_draft, skip_submitted)
            skip_payload = normalize_ai_draft_payload(
                db,
                draft_type="inventory_intake",
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conversation-inventory-intake",
                payload=skip_submitted,
                phase="approval",
            )
            skip_row = skip_payload["items"][0]
            self.assertEqual(skip_row["action"], "skip")
            self.assertEqual(skip_row["targetKind"], two_row_draft["items"][0]["targetKind"])
            self.assertTrue(skip_row["impact"]["skips"])

    def test_approval_rejects_source_identity_target_version_and_before_changes(self) -> None:
        with self.SessionLocal() as db:
            ingredient = db.get(Ingredient, "ingredient-tomato")
            assert ingredient is not None
            item = self._shopping_item(db, item_id="shopping-ai-intake-immutable")
            draft = self._executor(db).call(
                "inventory.create_intake_draft",
                {
                    "draft": self._base_draft(
                        items=[
                            {
                                "lineId": "line-1",
                                "sourceLineId": "receipt-1",
                                "sourceText": "番茄 2个",
                                "sourceKind": "shopping_item",
                                "action": "stock_and_fulfill",
                                "shoppingItemId": item.id,
                                "targetKind": "exact_ingredient",
                                "targetId": ingredient.id,
                                "enteredQuantity": "2",
                                "enteredUnit": "个",
                                "inventoryStatus": "fresh",
                                "storageLocation": "冷藏",
                            }
                        ]
                    )
                },
            )["draft"]

            for field, value in {
                "clientRequestId": "ai-inventory-intake-forged",
                "sourceType": "manual_text",
                "intakeDateSource": "user_explicit",
                "sourceReference": {"mediaId": "other"},
            }.items():
                submitted = {**draft, field: value}
                with self.assertRaisesRegex(ValueError, "不能修改|只读|确认阶段"):
                    validate_inventory_intake_approval_value(draft, submitted)

            for field, value in {
                "lineId": "line-forged",
                "sourceLineId": "forged",
                "sourceText": "改写来源",
                "sourceKind": "direct",
                "shoppingItemId": "shopping-other",
                "expectedShoppingItemRowVersion": 999,
                "targetKind": "food",
                "targetId": "food-other",
                "expectedIngredientRowVersion": 999,
                "plannedQuantity": "9",
                "plannedUnit": "箱",
                "before": {"forged": True},
            }.items():
                submitted = {
                    **draft,
                    "items": [{**draft["items"][0], field: value}],
                }
                with self.assertRaisesRegex(ValueError, "不能修改|确认阶段|目标|版本|来源"):
                    validate_inventory_intake_approval_value(draft, submitted)

    def test_approval_rejects_added_or_removed_rows(self) -> None:
        with self.SessionLocal() as db:
            ingredient = db.get(Ingredient, "ingredient-tomato")
            assert ingredient is not None
            item = self._shopping_item(db, item_id="shopping-ai-intake-rows")
            draft = self._executor(db).call(
                "inventory.create_intake_draft",
                {
                    "draft": self._base_draft(
                        items=[
                            {
                                "lineId": "line-1",
                                "sourceLineId": "receipt-1",
                                "sourceText": "番茄 2个",
                                "sourceKind": "shopping_item",
                                "action": "stock_and_fulfill",
                                "shoppingItemId": item.id,
                                "targetKind": "exact_ingredient",
                                "targetId": ingredient.id,
                                "enteredQuantity": "2",
                                "enteredUnit": "个",
                                "inventoryStatus": "fresh",
                                "storageLocation": "冷藏",
                            }
                        ]
                    )
                },
            )["draft"]

            with self.assertRaisesRegex(ValueError, "添加|删除|行"):
                validate_inventory_intake_approval_value(
                    draft,
                    {
                        **draft,
                        "items": [
                            draft["items"][0],
                            {
                                **draft["items"][0],
                                "lineId": "line-2",
                                "sourceLineId": "receipt-2",
                            },
                        ],
                    },
                )

            with self.assertRaisesRegex(ValueError, "添加|删除|行"):
                validate_inventory_intake_approval_value(draft, {**draft, "items": []})

    def test_executor_filters_skip_and_calls_service_once(self) -> None:
        with self.SessionLocal() as db:
            ingredient = db.get(Ingredient, "ingredient-tomato")
            assert ingredient is not None
            item = self._shopping_item(db, item_id="shopping-ai-intake-skip-filter", quantity="2")
            draft = self._executor(db).call(
                "inventory.create_intake_draft",
                {
                    "draft": self._base_draft(
                        items=[
                            {
                                "lineId": "line-1",
                                "sourceLineId": "receipt-1",
                                "sourceText": "番茄 2个",
                                "sourceKind": "shopping_item",
                                "action": "stock_and_fulfill",
                                "shoppingItemId": item.id,
                                "targetKind": "exact_ingredient",
                                "targetId": ingredient.id,
                                "enteredQuantity": "2",
                                "enteredUnit": "个",
                                "inventoryStatus": "fresh",
                                "storageLocation": "冷藏",
                            },
                            {
                                "lineId": "line-2",
                                "sourceLineId": "receipt-2",
                                "sourceText": "暂不处理",
                                "sourceKind": "direct",
                                "action": "skip",
                                "targetKind": "none",
                            },
                        ]
                    )
                },
            )["draft"]

            inventory_count_before = db.scalar(select(func.count()).select_from(InventoryItem))
            with patch(
                "app.services.ai_operations.inventory_intake.apply_inventory_intake",
                wraps=__import__(
                    "app.services.inventory_intake", fromlist=["apply_inventory_intake"]
                ).apply_inventory_intake,
            ) as mocked:
                receipt = execute_ai_operation_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    draft_type="inventory_intake",
                    payload=draft,
                    operation_idempotency_key="ai-approval-inventory-intake-execute",
                    conversation_id="conversation-inventory-intake",
                )
                business_entity = receipt.business_entity
                entity_ids = receipt.entity_ids
                self.assertEqual(mocked.call_count, 1)
                request = mocked.call_args.kwargs["request"]
                self.assertEqual(len(request.items), 1)
                self.assertEqual(request.items[0].line_id, "line-1")
                self.assertEqual(request.items[0].source_kind, "shopping_item")

            db.flush()
            self.assertTrue(item.done)
            self.assertEqual(
                db.scalar(select(func.count()).select_from(InventoryItem)),
                inventory_count_before + 1,
            )
            self.assertIsNotNone(db.get(InventoryOperation, business_entity["operation_id"]))
            self.assertIn(item.id, entity_ids)
            self.assertEqual(business_entity["items"][0]["title"], "番茄 · 2 个 · 冷藏")
            self.assertEqual(business_entity["items"][0]["_operation"], "stock_and_fulfill")

    def test_executor_rejects_all_skip(self) -> None:
        with self.SessionLocal() as db:
            all_skip_draft = self._base_draft(
                items=[
                    {
                        "lineId": "line-1",
                        "sourceLineId": "receipt-1",
                        "sourceText": "跳过",
                        "sourceKind": "direct",
                        "action": "skip",
                        "targetKind": "none",
                    }
                ]
            )
            with self.assertRaisesRegex(ValueError, "skip|跳过|至少|可执行"):
                self._executor(db).call(
                    "inventory.create_intake_draft",
                    {"draft": all_skip_draft},
                )
            with self.assertRaisesRegex(ValueError, "skip|跳过|至少|可执行"):
                execute_inventory_intake_draft(
                    DraftExecuteContext(
                        db=db,
                        draft_type="inventory_intake",
                        family_id=self.family.id,
                        user_id=self.user.id,
                        payload={
                            **all_skip_draft,
                            "clientRequestId": "ai-inventory-intake-all-skip",
                        },
                        operation_idempotency_key="ai-approval-inventory-intake-all-skip",
                        conversation_id="conversation-inventory-intake",
                    )
                )

    def test_approval_stock_to_fulfill_without_stock_executes(self) -> None:
        with self.SessionLocal() as db:
            ingredient = db.get(Ingredient, "ingredient-tomato")
            assert ingredient is not None
            item = self._shopping_item(db, item_id="shopping-ai-intake-fulfill-action", quantity="2")
            draft = self._executor(db).call(
                "inventory.create_intake_draft",
                {
                    "draft": self._base_draft(
                        items=[
                            {
                                "lineId": "line-1",
                                "sourceLineId": "receipt-1",
                                "sourceText": "番茄 2个",
                                "sourceKind": "shopping_item",
                                "action": "stock_and_fulfill",
                                "shoppingItemId": item.id,
                                "targetKind": "exact_ingredient",
                                "targetId": ingredient.id,
                                "enteredQuantity": "2",
                                "enteredUnit": "个",
                                "inventoryStatus": "fresh",
                                "storageLocation": "冷藏",
                            }
                        ]
                    )
                },
            )["draft"]

            submitted = {
                **draft,
                "items": [
                    {
                        **draft["items"][0],
                        "action": "fulfill_without_stock",
                        "notes": "只完成采购不入库",
                    }
                ],
            }
            validate_inventory_intake_approval_value(draft, submitted)
            approval_payload = normalize_ai_draft_payload(
                db,
                draft_type="inventory_intake",
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conversation-inventory-intake",
                payload=submitted,
                phase="approval",
            )
            self.assertEqual(approval_payload["items"][0]["action"], "fulfill_without_stock")
            # Display immutables may keep original target identity.
            self.assertEqual(approval_payload["items"][0]["targetKind"], "exact_ingredient")
            self.assertEqual(approval_payload["items"][0]["targetId"], ingredient.id)

            inventory_count_before = db.scalar(select(func.count()).select_from(InventoryItem))
            with patch(
                "app.services.ai_operations.inventory_intake.apply_inventory_intake",
                wraps=__import__(
                    "app.services.inventory_intake", fromlist=["apply_inventory_intake"]
                ).apply_inventory_intake,
            ) as mocked:
                receipt = execute_ai_operation_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    draft_type="inventory_intake",
                    payload=approval_payload,
                    operation_idempotency_key="ai-approval-inventory-intake-fulfill-only",
                    conversation_id="conversation-inventory-intake",
                )
                business_entity = receipt.business_entity
                entity_ids = receipt.entity_ids
                self.assertEqual(mocked.call_count, 1)
                request = mocked.call_args.kwargs["request"]
                self.assertEqual(len(request.items), 1)
                service_item = request.items[0]
                self.assertEqual(service_item.action, "fulfill_without_stock")
                self.assertEqual(service_item.target_kind, "none")
                self.assertIsNone(service_item.target_id)
                self.assertIsNone(service_item.actual_quantity)
                self.assertIsNone(service_item.storage_location)
                self.assertIsNone(service_item.expiry_date)
                self.assertIsNone(service_item.inventory_status)

            db.flush()
            self.assertTrue(item.done)
            self.assertEqual(
                db.scalar(select(func.count()).select_from(InventoryItem)),
                inventory_count_before,
            )
            self.assertIsNotNone(db.get(InventoryOperation, business_entity["operation_id"]))
            self.assertIn(item.id, entity_ids)

    def test_approval_stock_to_skip_is_filtered_from_service(self) -> None:
        with self.SessionLocal() as db:
            ingredient = db.get(Ingredient, "ingredient-tomato")
            assert ingredient is not None
            item = self._shopping_item(db, item_id="shopping-ai-intake-skip-action", quantity="2")
            food = self._ready_food(db, food_id="food-ready-skip-action")
            draft = self._executor(db).call(
                "inventory.create_intake_draft",
                {
                    "draft": self._base_draft(
                        items=[
                            {
                                "lineId": "line-1",
                                "sourceLineId": "receipt-1",
                                "sourceText": "番茄 2个",
                                "sourceKind": "shopping_item",
                                "action": "stock_and_fulfill",
                                "shoppingItemId": item.id,
                                "targetKind": "exact_ingredient",
                                "targetId": ingredient.id,
                                "enteredQuantity": "2",
                                "enteredUnit": "个",
                                "inventoryStatus": "fresh",
                                "storageLocation": "冷藏",
                            },
                            {
                                "lineId": "line-2",
                                "sourceLineId": "receipt-2",
                                "sourceText": "卤牛肉 1份",
                                "sourceKind": "direct",
                                "action": "stock_only",
                                "targetKind": "food",
                                "targetId": food.id,
                                "enteredQuantity": "1",
                                "enteredUnit": "份",
                                "storageLocation": "冷藏",
                            },
                        ]
                    )
                },
            )["draft"]

            submitted = {
                **draft,
                "items": [
                    {
                        **draft["items"][0],
                        "action": "skip",
                        "notes": "这行跳过",
                    },
                    draft["items"][1],
                ],
            }
            validate_inventory_intake_approval_value(draft, submitted)
            approval_payload = normalize_ai_draft_payload(
                db,
                draft_type="inventory_intake",
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conversation-inventory-intake",
                payload=submitted,
                phase="approval",
            )
            self.assertEqual(approval_payload["items"][0]["action"], "skip")
            self.assertEqual(approval_payload["summary"]["skipCount"], 1)
            self.assertEqual(approval_payload["summary"]["executableCount"], 1)

            with patch(
                "app.services.ai_operations.inventory_intake.apply_inventory_intake",
                wraps=__import__(
                    "app.services.inventory_intake", fromlist=["apply_inventory_intake"]
                ).apply_inventory_intake,
            ) as mocked:
                execute_ai_operation_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    draft_type="inventory_intake",
                    payload=approval_payload,
                    operation_idempotency_key="ai-approval-inventory-intake-skip-filter",
                    conversation_id="conversation-inventory-intake",
                )
                request = mocked.call_args.kwargs["request"]
                self.assertEqual(len(request.items), 1)
                self.assertEqual(request.items[0].line_id, "line-2")
                self.assertEqual(request.items[0].action, "stock_only")

            db.flush()
            self.assertFalse(item.done)

    def test_approval_recomputes_default_expiry_when_intake_date_changes(self) -> None:
        with self.SessionLocal() as db:
            ingredient = db.get(Ingredient, "ingredient-tomato")
            assert ingredient is not None
            ingredient.default_expiry_mode = IngredientExpiryMode.DAYS
            ingredient.default_expiry_days = 7
            db.flush()

            item = self._shopping_item(db, item_id="shopping-ai-intake-expiry-shift", quantity="2")
            original_intake = date.today() - timedelta(days=3)
            draft = self._executor(db).call(
                "inventory.create_intake_draft",
                {
                    "draft": self._base_draft(
                        intake_date=original_intake.isoformat(),
                        items=[
                            {
                                "lineId": "line-1",
                                "sourceLineId": "receipt-1",
                                "sourceText": "番茄 2个",
                                "sourceKind": "shopping_item",
                                "action": "stock_and_fulfill",
                                "shoppingItemId": item.id,
                                "targetKind": "exact_ingredient",
                                "targetId": ingredient.id,
                                "enteredQuantity": "2",
                                "enteredUnit": "个",
                                "inventoryStatus": "fresh",
                                "storageLocation": "冷藏",
                            }
                        ],
                    )
                },
            )["draft"]
            self.assertEqual(draft["intakeDate"], original_intake.isoformat())
            self.assertEqual(
                draft["items"][0]["expiryDate"],
                (original_intake + timedelta(days=7)).isoformat(),
            )
            self.assertEqual(draft["intakeDateSource"], "receipt")

            new_intake = date.today()
            submitted = {
                **draft,
                "intakeDate": new_intake.isoformat(),
                "items": [
                    {
                        **draft["items"][0],
                        # omit explicit expiry so default can recompute against new intakeDate
                        "expiryDate": None,
                    }
                ],
            }
            validate_inventory_intake_approval_value(draft, submitted)
            approval_payload = normalize_ai_draft_payload(
                db,
                draft_type="inventory_intake",
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conversation-inventory-intake",
                payload=submitted,
                phase="approval",
            )
            self.assertEqual(approval_payload["intakeDate"], new_intake.isoformat())
            self.assertEqual(approval_payload["intakeDateSource"], "receipt")
            self.assertEqual(
                approval_payload["items"][0]["expiryDate"],
                (new_intake + timedelta(days=7)).isoformat(),
            )

            # Explicit expiry is preserved and validated against the new intake date.
            explicit_expiry = new_intake + timedelta(days=2)
            explicit_submitted = {
                **draft,
                "intakeDate": new_intake.isoformat(),
                "items": [
                    {
                        **draft["items"][0],
                        "expiryDate": explicit_expiry.isoformat(),
                    }
                ],
            }
            explicit_payload = normalize_ai_draft_payload(
                db,
                draft_type="inventory_intake",
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conversation-inventory-intake",
                payload=explicit_submitted,
                phase="approval",
            )
            self.assertEqual(explicit_payload["items"][0]["expiryDate"], explicit_expiry.isoformat())

            with self.assertRaisesRegex(ValueError, "保质期不能早于入库日期"):
                normalize_ai_draft_payload(
                    db,
                    draft_type="inventory_intake",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conversation-inventory-intake",
                    payload={
                        **draft,
                        "intakeDate": new_intake.isoformat(),
                        "items": [
                            {
                                **draft["items"][0],
                                "expiryDate": (new_intake - timedelta(days=1)).isoformat(),
                            }
                        ],
                    },
                    phase="approval",
                )

    def test_inventory_intake_approval_uses_new_type_schema_and_widget(self) -> None:
        with self.SessionLocal() as db:
            ingredient = db.get(Ingredient, "ingredient-tomato")
            assert ingredient is not None
            item = self._shopping_item(db, item_id="shopping-ai-intake-approval-meta", quantity="2")
            service, draft, approval = self._create_ai_approval_for_test(
                db,
                draft_type="inventory_intake",
                suffix="inventory-intake-full",
                payload=self._base_draft(
                    items=[
                        {
                            "lineId": "line-1",
                            "sourceLineId": "receipt-1",
                            "sourceText": "番茄 2个",
                            "sourceKind": "shopping_item",
                            "action": "stock_and_fulfill",
                            "shoppingItemId": item.id,
                            "targetKind": "exact_ingredient",
                            "targetId": ingredient.id,
                            "enteredQuantity": "2",
                            "enteredUnit": "个",
                            "inventoryStatus": "fresh",
                            "storageLocation": "冷藏",
                        }
                    ]
                ),
            )

            self.assertEqual(approval.approval_type, "inventory_intake.apply")
            self.assertEqual(approval.field_schema[0]["widget"], "inventory_intake_editor")
            config = draft_operation_registry.approval_config_for_payload("inventory_intake", draft.payload)
            self.assertEqual(config["title"], "确认入库")
            self.assertEqual(config["approve_label"], "确认入库")
            self.assertEqual(config["reject_label"], "暂不处理")
            self.assertEqual(config["business_entity_type"], "InventoryOperation")

            result = self._approve_ai_approval_for_test(
                service,
                draft=draft,
                approval=approval,
            )
            db.flush()
            self.assertEqual(result["operation"]["status"], "completed")
            self.assertTrue(item.done)
            self.assertEqual(
                db.scalar(
                    select(func.count())
                    .select_from(InventoryOperation)
                    .where(InventoryOperation.operation_type == "shopping_intake")
                ),
                1,
            )

    def test_inventory_skill_allows_purchasable_resolution_and_no_intake_resolver(self) -> None:
        inventory = build_workspace_skill_registry().get("inventory_analysis").manifest
        tool_names = {tool.name for tool in build_workspace_tool_registry().list()}

        self.assertIn("catalog.resolve", inventory.tools)
        self.assertIn("shopping.read", inventory.tools)
        self.assertIn("food.read_by_id", inventory.tools)
        self.assertIn("inventory.create_intake_draft", inventory.tools)
        self.assertNotIn("inventory.resolve_intake_lines", inventory.tools)
        self.assertNotIn("inventory.preview_intake_candidates", inventory.tools)
        self.assertNotIn("inventory_intake_candidates", inventory.output_types)
        self.assertNotIn("inventory.preview_intake_candidates", inventory.completion_policy.terminal_tools)
        self.assertIn("catalog.resolve", inventory.completion_policy.followup_required_tools)
        self.assertIn("inventory_intake", inventory.draft_types)
        self.assertEqual(inventory.draft_contract["inventory_intake"]["schemaVersion"], "inventory_intake.v1")
        self.assertNotIn("inventory.resolve_intake_lines", tool_names)

    def test_old_intake_preview_and_shopping_draft_tools_are_absent(self) -> None:
        tool_names = {tool.name for tool in build_workspace_tool_registry().list()}
        shopping = build_workspace_skill_registry().get("shopping_list").manifest
        skill_text = (
            build_workspace_skill_registry().get("inventory_analysis").instructions
        )

        self.assertNotIn("inventory.preview_intake_candidates", tool_names)
        self.assertNotIn("shopping.preview_intake_candidates", tool_names)
        self.assertNotIn("shopping.create_intake_draft", tool_names)
        self.assertNotIn("inventory.resolve_intake_lines", tool_names)
        self.assertIn("inventory.create_intake_draft", tool_names)
        self.assertNotIn("shopping.preview_intake_candidates", shopping.tools)
        self.assertNotIn("shopping.create_intake_draft", shopping.tools)
        self.assertNotIn("shopping_intake", shopping.draft_types)
        self.assertNotIn("inventory.preview_intake_candidates", skill_text)
        self.assertNotIn("shopping.preview_intake_candidates", skill_text)
        self.assertIn('catalog.resolve(kind="purchasable"', skill_text)
        self.assertIn("inventory.create_intake_draft", skill_text)
        self.assertIn("九步合同", skill_text)

    def test_purchase_flow_reads_pending_then_batch_resolves_every_source_line(self) -> None:
        class PurchaseOrchestrationProvider(BaseChatProvider):
            model_name = "inventory-intake-purchase-orchestration"

            def __init__(self) -> None:
                self.tool_calls: list[tuple[str, dict]] = []

            def generate(self, *, system: str, user: str) -> ChatProviderResult:
                raise AssertionError("workspace orchestrator should use generate_with_tools")

            def generate_with_tools(
                self,
                *,
                system: str,
                user: str,
                tools,
                tool_handler,
                message_handler=None,
                max_rounds: int = 8,
            ) -> ChatProviderResult:
                del system, user, message_handler, max_rounds
                tool_handler("skill.inject", {"skills": ["inventory_analysis"], "reason": "小票入库"})
                available = {tool.name for tool in tools()}
                assert "shopping.read" in available
                assert "catalog.resolve" in available
                assert "inventory.create_intake_draft" in available
                assert "inventory.preview_intake_candidates" not in available
                assert "inventory.resolve_intake_lines" not in available

                pending = tool_handler("shopping.read", {"status": "pending", "limit": 50})
                self.tool_calls.append(("shopping.read", {"status": "pending"}))
                assert pending["count"] >= 1

                resolve_payload = {
                    "kind": "purchasable",
                    "names": ["番茄", "牛奶", "垃圾袋"],
                }
                resolved = tool_handler("catalog.resolve", resolve_payload)
                self.tool_calls.append(("catalog.resolve", resolve_payload))
                assert len(resolved["results"]) == 3
                assert [item["index"] for item in resolved["results"]] == [0, 1, 2]

                tomato = next(item for item in pending["items"] if item["title"] == "番茄")
                tomato_result = resolved["results"][0]
                assert tomato_result["status"] == "exact"
                assert tomato_result["candidates"][0]["id"] == tomato["ingredientId"]

                draft_payload = {
                        "draft": {
                            "draftType": "inventory_intake",
                            "schemaVersion": "inventory_intake.v1",
                            "sourceType": "receipt_image",
                            "sourceReference": {"mediaId": "media_receipt"},
                            "intakeDate": date.today().isoformat(),
                            "intakeDateSource": "receipt",
                            "items": [
                                {
                                    "lineId": "line-tomato",
                                    "sourceLineId": "receipt-tomato",
                                    "sourceText": "番茄 2个",
                                    "sourceKind": "shopping_item",
                                    "action": "stock_and_fulfill",
                                    "shoppingItemId": tomato["id"],
                                    "targetKind": "exact_ingredient",
                                    "targetId": tomato["ingredientId"],
                                    "enteredQuantity": "2",
                                    "enteredUnit": "个",
                                    "inventoryStatus": "fresh",
                                    "storageLocation": "冷藏",
                                },
                                {
                                    "lineId": "line-milk",
                                    "sourceLineId": "receipt-milk",
                                    "sourceText": "牛奶 1袋",
                                    "sourceKind": "direct",
                                    "action": "stock_only",
                                    "targetKind": "food",
                                    "targetId": "food-ready-milk-extra",
                                    "enteredQuantity": "1",
                                    "enteredUnit": "份",
                                    "storageLocation": "冷藏",
                                },
                            ],
                            "ignoredItems": [
                                {
                                    "sourceLineId": "receipt-bags",
                                    "sourceText": "垃圾袋 1个",
                                    "displayName": "垃圾袋",
                                    "reasonCode": "non_inventory_item",
                                    "reason": "非食品库存对象，本次不会入库",
                                }
                            ],
                        }
                    }
                self.tool_calls.append(("inventory.create_intake_draft", draft_payload["draft"]))
                try:
                    draft_result = tool_handler("inventory.create_intake_draft", draft_payload)
                    assert "error" not in draft_result, draft_result
                except ApprovalRequired:
                    pass
                return ChatProviderResult(
                    text="已整理小票入库确认。",
                    status="waiting_approval",
                    model=self.model_name,
                )

        with self.SessionLocal() as db:
            ingredient = db.get(Ingredient, "ingredient-tomato")
            assert ingredient is not None
            self._shopping_item(db, item_id="shopping-orch-tomato", ingredient_id=ingredient.id, title="番茄", quantity="3")
            self._ready_food(db, food_id="food-ready-milk-extra", name="牛奶")
            db.commit()
            provider = PurchaseOrchestrationProvider()
            service = AIApplicationService(db, provider=provider)
            result = service.chat(
                family_id=self.family.id,
                user_id=self.user.id,
                message="按这张小票整理番茄、牛奶和垃圾袋入库",
            )

        self.assertIn(result["run"]["status"], {"waiting_approval", "completed"})
        self.assertEqual([name for name, _ in provider.tool_calls[:2]], ["shopping.read", "catalog.resolve"])
        self.assertEqual(provider.tool_calls[1][1]["names"][0], "番茄")
        self.assertEqual(len(provider.tool_calls[1][1]["names"]), 3)
        self.assertEqual(provider.tool_calls[2][0], "inventory.create_intake_draft")
        self.assertEqual(len([name for name, _ in provider.tool_calls if name == "catalog.resolve"]), 1)

    def test_purchase_flow_joins_pending_and_candidate_by_real_target_id(self) -> None:
        with self.SessionLocal() as db:
            ingredient = db.get(Ingredient, "ingredient-tomato")
            assert ingredient is not None
            item = self._shopping_item(
                db,
                item_id="shopping-join-target",
                ingredient_id=ingredient.id,
                title="新鲜番茄",
                quantity="4",
            )
            executor = self._executor(db)
            pending = executor.call("shopping.read", {"status": "pending", "limit": 50})
            resolved = executor.call(
                "catalog.resolve",
                {"kind": "purchasable", "names": ["番茄"]},
            )
            pending_item = next(row for row in pending["items"] if row["id"] == item.id)
            exact = resolved["results"][0]
            self.assertEqual(exact["status"], "exact")
            self.assertEqual(exact["candidates"][0]["id"], pending_item["ingredientId"])
            self.assertEqual(pending_item["title"], "新鲜番茄")
            # Name alone would not match; real ingredientId is the join key.
            self.assertNotEqual(pending_item["title"], exact["name"])

            draft = executor.call(
                "inventory.create_intake_draft",
                {
                    "draft": self._base_draft(
                        items=[
                            {
                                "lineId": "line-1",
                                "sourceLineId": "source-tomato",
                                "sourceText": "番茄 2个",
                                "sourceKind": "shopping_item",
                                "action": "stock_and_fulfill",
                                "shoppingItemId": item.id,
                                "targetKind": "exact_ingredient",
                                "targetId": exact["candidates"][0]["id"],
                                "enteredQuantity": "2",
                                "enteredUnit": "个",
                                "inventoryStatus": "fresh",
                                "storageLocation": "冷藏",
                            }
                        ]
                    )
                },
            )["draft"]
            self.assertEqual(draft["items"][0]["shoppingItemId"], item.id)
            self.assertEqual(draft["items"][0]["targetId"], ingredient.id)

    def test_gift_flow_keeps_same_name_pending_item_untouched(self) -> None:
        class GiftOrchestrationProvider(BaseChatProvider):
            model_name = "inventory-intake-gift-orchestration"

            def __init__(self, *, shopping_item_id: str) -> None:
                self.shopping_item_id = shopping_item_id
                self.pending_before: list[dict] | None = None
                self.created_draft: dict | None = None

            def generate(self, *, system: str, user: str) -> ChatProviderResult:
                raise AssertionError("workspace orchestrator should use generate_with_tools")

            def generate_with_tools(
                self,
                *,
                system: str,
                user: str,
                tools,
                tool_handler,
                message_handler=None,
                max_rounds: int = 8,
            ) -> ChatProviderResult:
                del system, user, message_handler, max_rounds
                tool_handler("skill.inject", {"skills": ["inventory_analysis"], "reason": "赠送入库"})
                tools()
                # Gift/non-purchase: do not auto-use same-name pending.
                resolved = tool_handler(
                    "catalog.resolve",
                    {"kind": "purchasable", "names": ["番茄"]},
                )
                assert "error" not in resolved, resolved
                exact = resolved["results"][0]
                assert exact["status"] == "exact"
                draft_payload = {
                        "draft": {
                            "draftType": "inventory_intake",
                            "schemaVersion": "inventory_intake.v1",
                            "sourceType": "gift",
                            "sourceReference": {},
                            "intakeDate": date.today().isoformat(),
                            "intakeDateSource": "user_explicit",
                            "items": [
                                {
                                    "lineId": "line-gift",
                                    "sourceLineId": "gift-tomato",
                                    "sourceText": "朋友送的番茄 2个",
                                    "sourceKind": "direct",
                                    "action": "stock_only",
                                    "targetKind": "exact_ingredient",
                                    "targetId": exact["candidates"][0]["id"],
                                    "enteredQuantity": "2",
                                    "enteredUnit": "个",
                                    "inventoryStatus": "fresh",
                                    "storageLocation": "冷藏",
                                }
                            ],
                            "ignoredItems": [],
                        }
                    }
                self.created_draft = draft_payload["draft"]
                try:
                    tool_handler("inventory.create_intake_draft", draft_payload)
                except ApprovalRequired:
                    pass
                return ChatProviderResult(
                    text="已整理赠送入库确认。",
                    status="waiting_approval",
                    model=self.model_name,
                )

        with self.SessionLocal() as db:
            item = self._shopping_item(db, item_id="shopping-gift-pending", title="番茄", quantity="5")
            db.commit()
            provider = GiftOrchestrationProvider(shopping_item_id=item.id)
            service = AIApplicationService(db, provider=provider)
            result = service.chat(
                family_id=self.family.id,
                user_id=self.user.id,
                message="朋友送了 2 个番茄，帮我直接入库，不要动采购清单",
            )
            db.refresh(item)
            self.assertFalse(item.done)
            self.assertEqual(item.quantity, Decimal("5"))
            self.assertIsNotNone(provider.created_draft)
            self.assertEqual(provider.created_draft["items"][0]["sourceKind"], "direct")
            self.assertIsNone(provider.created_draft["items"][0].get("shoppingItemId"))
            self.assertIn(result["run"]["status"], {"waiting_approval", "completed"})

    def test_exact_extra_purchase_becomes_direct_stock_only(self) -> None:
        with self.SessionLocal() as db:
            food = self._ready_food(db, food_id="food-extra-milk", name="盒装牛奶")
            executor = self._executor(db)
            pending = executor.call("shopping.read", {"status": "pending", "limit": 50})
            self.assertEqual(pending["count"], 0)
            resolved = executor.call(
                "catalog.resolve",
                {"kind": "purchasable", "names": ["盒装牛奶"]},
            )
            exact = resolved["results"][0]
            self.assertEqual(exact["status"], "exact")
            self.assertEqual(exact["candidates"][0]["id"], food.id)

            draft = executor.call(
                "inventory.create_intake_draft",
                {
                    "draft": self._base_draft(
                        source_type="manual_text",
                        intake_date_source="user_explicit",
                        items=[
                            {
                                "lineId": "line-extra",
                                "sourceLineId": "extra-milk",
                                "sourceText": "盒装牛奶 1份",
                                "sourceKind": "direct",
                                "action": "stock_only",
                                "targetKind": "food",
                                "targetId": food.id,
                                "enteredQuantity": "1",
                                "enteredUnit": "份",
                                "storageLocation": "冷藏",
                            }
                        ],
                    )
                },
            )["draft"]
            self.assertEqual(draft["items"][0]["sourceKind"], "direct")
            self.assertEqual(draft["items"][0]["action"], "stock_only")
            self.assertIsNone(draft["items"][0]["shoppingItemId"])
            self.assertEqual(
                db.scalar(select(func.count()).select_from(ShoppingListItem).where(ShoppingListItem.family_id == self.family.id)),
                0,
            )

    def test_non_inventory_hint_with_exact_candidate_is_not_ignored(self) -> None:
        class NonInventoryHintProvider(BaseChatProvider):
            model_name = "inventory-intake-non-inventory-hint"

            def __init__(self) -> None:
                self.tool_calls: list[tuple[str, dict]] = []
                self.created_draft: dict | None = None

            def generate(self, *, system: str, user: str) -> ChatProviderResult:
                raise AssertionError("workspace orchestrator should use generate_with_tools")

            def generate_with_tools(
                self,
                *,
                system: str,
                user: str,
                tools,
                tool_handler,
                message_handler=None,
                max_rounds: int = 8,
            ) -> ChatProviderResult:
                del system, user, message_handler, max_rounds
                tool_handler("skill.inject", {"skills": ["inventory_analysis"], "reason": "小票入库"})
                tools()
                # Model-side evidence: itemKind=non_inventory. That hint never bypasses resolve.
                model_line_evidence = {
                    "clientKey": "maybe-trash",
                    "name": "番茄",
                    "itemKind": "non_inventory",
                    "reason": "模型猜测是非库存杂项",
                }
                assert model_line_evidence["itemKind"] == "non_inventory"
                resolve_payload = {
                    "kind": "purchasable",
                    "names": [model_line_evidence["name"]],
                }
                resolved = tool_handler("catalog.resolve", resolve_payload)
                self.tool_calls.append(("catalog.resolve", resolve_payload))
                assert "error" not in resolved, resolved
                exact = resolved["results"][0]
                assert exact["status"] == "exact", exact
                assert exact["candidates"], exact
                # Exact Ingredient/Food must become an intake item, not ignoredItems.
                draft_payload = {
                    "draft": {
                        "draftType": "inventory_intake",
                        "schemaVersion": "inventory_intake.v1",
                        "sourceType": "receipt_image",
                        "sourceReference": {"mediaId": "media_non_inventory_hint"},
                        "intakeDate": date.today().isoformat(),
                        "intakeDateSource": "receipt",
                        "items": [
                            {
                                "lineId": "line-1",
                                "sourceLineId": "maybe-trash",
                                "sourceText": "番茄 1个",
                                "sourceKind": "direct",
                                "action": "stock_only",
                                "targetKind": "exact_ingredient",
                                "targetId": exact["candidates"][0]["id"],
                                "enteredQuantity": "1",
                                "enteredUnit": "个",
                                "inventoryStatus": "fresh",
                                "storageLocation": "冷藏",
                            }
                        ],
                        "ignoredItems": [],
                    }
                }
                self.created_draft = draft_payload["draft"]
                self.tool_calls.append(("inventory.create_intake_draft", draft_payload["draft"]))
                try:
                    draft_result = tool_handler("inventory.create_intake_draft", draft_payload)
                    assert "error" not in draft_result, draft_result
                    self.created_draft = draft_result["draft"]
                except ApprovalRequired:
                    pass
                return ChatProviderResult(
                    text="番茄虽有非库存提示，但匹配到真实食材，已纳入入库确认。",
                    status="waiting_approval",
                    model=self.model_name,
                )

        with self.SessionLocal() as db:
            ingredient = db.get(Ingredient, "ingredient-tomato")
            assert ingredient is not None
            ingredient_id = ingredient.id
            provider = NonInventoryHintProvider()
            service = AIApplicationService(db, provider=provider)
            result = service.chat(
                family_id=self.family.id,
                user_id=self.user.id,
                message="小票上有一行番茄，模型先标成非库存，也请核对入库",
            )

        self.assertIn(result["run"]["status"], {"waiting_approval", "completed"})
        self.assertEqual(
            [name for name, _ in provider.tool_calls],
            ["catalog.resolve", "inventory.create_intake_draft"],
        )
        resolve_payload = provider.tool_calls[0][1]
        self.assertEqual(resolve_payload["names"][0], "番茄")
        self.assertIsNotNone(provider.created_draft)
        draft = provider.created_draft
        self.assertEqual(len(draft["items"]), 1)
        self.assertEqual(draft["items"][0]["targetId"], ingredient_id)
        self.assertEqual(draft["items"][0]["action"], "stock_only")
        self.assertEqual(draft["ignoredItems"], [])
        self.assertNotIn(
            "maybe-trash",
            {item.get("sourceLineId") for item in draft["ignoredItems"]},
        )

    def test_thirty_rows_use_one_batch_call_and_more_than_thirty_requests_smaller_batch(self) -> None:
        class ThirtyRowProvider(BaseChatProvider):
            model_name = "inventory-intake-thirty-rows"

            def __init__(self, *, row_count: int) -> None:
                self.row_count = row_count
                self.resolve_calls = 0
                self.human_requested = False
                self.draft_created = False

            def generate(self, *, system: str, user: str) -> ChatProviderResult:
                raise AssertionError("workspace orchestrator should use generate_with_tools")

            def generate_with_tools(
                self,
                *,
                system: str,
                user: str,
                tools,
                tool_handler,
                message_handler=None,
                max_rounds: int = 8,
            ) -> ChatProviderResult:
                del system, user, message_handler, max_rounds
                tool_handler("skill.inject", {"skills": ["inventory_analysis"], "reason": "批量入库"})
                tools()
                if self.row_count > 30:
                    self.human_requested = True
                    tool_handler(
                        "human.request_input",
                        {
                            "question": "本次识别超过 30 行，请选择最多 30 行或拆成更小批次后再入库。",
                            "inputMode": "text",
                            "options": [],
                            "required": True,
                            "sourceSkills": ["inventory_analysis"],
                        },
                    )
                    return ChatProviderResult(
                        text="请先缩小批次。",
                        status="waiting_input",
                        model=self.model_name,
                    )

                tool_handler("catalog.resolve", {"kind": "purchasable", "names": ["番茄"] * self.row_count})
                self.resolve_calls += 1
                # Only create a draft for a single resolved representative row in this infra case.
                try:
                    tool_handler(
                        "inventory.create_intake_draft",
                        {
                            "draft": {
                                "draftType": "inventory_intake",
                                "schemaVersion": "inventory_intake.v1",
                                "sourceType": "manual_text",
                                "sourceReference": {},
                                "intakeDate": date.today().isoformat(),
                                "intakeDateSource": "user_explicit",
                                "items": [
                                    {
                                        "lineId": "line-1",
                                        "sourceLineId": "row-0",
                                        "sourceText": "番茄 1个",
                                        "sourceKind": "direct",
                                        "action": "stock_only",
                                        "targetKind": "exact_ingredient",
                                        "targetId": "ingredient-tomato",
                                        "enteredQuantity": "1",
                                        "enteredUnit": "个",
                                        "inventoryStatus": "fresh",
                                        "storageLocation": "冷藏",
                                    }
                                ],
                                "ignoredItems": [],
                            }
                        },
                    )
                except ApprovalRequired:
                    pass
                self.draft_created = True
                return ChatProviderResult(
                    text="已整理入库确认。",
                    status="waiting_approval",
                    model=self.model_name,
                )

        with self.SessionLocal() as db:
            provider_ok = ThirtyRowProvider(row_count=30)
            ok = AIApplicationService(db, provider=provider_ok).chat(
                family_id=self.family.id,
                user_id=self.user.id,
                message="这 30 行都要入库",
            )
            self.assertEqual(provider_ok.resolve_calls, 1)
            self.assertTrue(provider_ok.draft_created)
            self.assertIn(ok["run"]["status"], {"waiting_approval", "completed"})

            provider_too_many = ThirtyRowProvider(row_count=31)
            blocked = AIApplicationService(db, provider=provider_too_many).chat(
                family_id=self.family.id,
                user_id=self.user.id,
                message="这 31 行都要入库",
            )
            self.assertEqual(provider_too_many.resolve_calls, 0)
            self.assertTrue(provider_too_many.human_requested)
            self.assertFalse(provider_too_many.draft_created)
            self.assertEqual(blocked["run"]["status"], "waiting_input")

    def test_all_resolved_rows_create_one_inventory_intake_draft(self) -> None:
        class OneDraftProvider(BaseChatProvider):
            model_name = "inventory-intake-one-draft"

            def __init__(self) -> None:
                self.draft_calls = 0
                self.last_draft: dict | None = None

            def generate(self, *, system: str, user: str) -> ChatProviderResult:
                raise AssertionError("workspace orchestrator should use generate_with_tools")

            def generate_with_tools(
                self,
                *,
                system: str,
                user: str,
                tools,
                tool_handler,
                message_handler=None,
                max_rounds: int = 8,
            ) -> ChatProviderResult:
                del system, user, message_handler, max_rounds
                tool_handler("skill.inject", {"skills": ["inventory_analysis"], "reason": "统一入库"})
                tools()
                pending = tool_handler("shopping.read", {"status": "pending", "limit": 50})
                tomato = next(item for item in pending["items"] if item["title"] == "番茄")
                resolved = tool_handler(
                    "catalog.resolve",
                    {
                        "kind": "purchasable",
                        "names": ["番茄", "卤牛肉", "垃圾袋"],
                    },
                )
                tomato_id = resolved["results"][0]["candidates"][0]["id"]
                beef_id = resolved["results"][1]["candidates"][0]["id"]
                draft_payload = {
                        "draft": {
                            "draftType": "inventory_intake",
                            "schemaVersion": "inventory_intake.v1",
                            "sourceType": "receipt_image",
                            "sourceReference": {"mediaId": "media_mixed"},
                            "intakeDate": date.today().isoformat(),
                            "intakeDateSource": "receipt",
                            "items": [
                                {
                                    "lineId": "line-1",
                                    "sourceLineId": "src-tomato",
                                    "sourceText": "番茄 2个",
                                    "sourceKind": "shopping_item",
                                    "action": "stock_and_fulfill",
                                    "shoppingItemId": tomato["id"],
                                    "targetKind": "exact_ingredient",
                                    "targetId": tomato_id,
                                    "enteredQuantity": "2",
                                    "enteredUnit": "个",
                                    "inventoryStatus": "fresh",
                                    "storageLocation": "冷藏",
                                },
                                {
                                    "lineId": "line-2",
                                    "sourceLineId": "src-beef",
                                    "sourceText": "卤牛肉 1份",
                                    "sourceKind": "direct",
                                    "action": "stock_only",
                                    "targetKind": "food",
                                    "targetId": beef_id,
                                    "enteredQuantity": "1",
                                    "enteredUnit": "份",
                                    "storageLocation": "冷藏",
                                },
                            ],
                            "ignoredItems": [
                                {
                                    "sourceLineId": "src-bags",
                                    "sourceText": "垃圾袋",
                                    "displayName": "垃圾袋",
                                    "reasonCode": "non_inventory_item",
                                    "reason": "非食品库存对象，本次不会入库",
                                }
                            ],
                        }
                    }
                self.last_draft = draft_payload["draft"]
                try:
                    tool_handler("inventory.create_intake_draft", draft_payload)
                except ApprovalRequired:
                    pass
                self.draft_calls += 1
                return ChatProviderResult(
                    text="已生成一份统一入库确认。",
                    status="waiting_approval",
                    model=self.model_name,
                )

        with self.SessionLocal() as db:
            self._shopping_item(db, item_id="shopping-one-draft-tomato", title="番茄", quantity="2")
            self._ready_food(db, food_id="food-ready-beef-one", name="卤牛肉")
            db.commit()
            provider = OneDraftProvider()
            result = AIApplicationService(db, provider=provider).chat(
                family_id=self.family.id,
                user_id=self.user.id,
                message="按小票把番茄、卤牛肉入库，垃圾袋忽略",
            )

        self.assertEqual(provider.draft_calls, 1)
        self.assertIsNotNone(provider.last_draft)
        self.assertEqual(provider.last_draft["draftType"], "inventory_intake")
        self.assertEqual(len(provider.last_draft["items"]), 2)
        self.assertEqual(len(provider.last_draft["ignoredItems"]), 1)
        self.assertIn(result["run"]["status"], {"waiting_approval", "completed"})


from datetime import date as _date
from decimal import Decimal as _Decimal

import pytest
from pydantic import ValidationError

from app.ai.skills.state_schemas import (
    CONTINUATION_STATE_ADAPTERS,
    validate_continuation_state,
)


def _base_intake_line(
    *,
    source_line_id: str = "line-1",
    source_order: int = 0,
    name: str = "番茄",
    disposition: str = "ready",
    **overrides,
) -> dict:
    row = {
        "sourceLineId": source_line_id,
        "sourceOrder": source_order,
        "rawText": f"{name} 2个",
        "name": name,
        "quantity": "2",
        "unit": "个",
        "itemKind": "inventory",
        "disposition": disposition,
    }
    row.update(overrides)
    return row


def _base_intake_state(*, lines: list[dict] | None = None, **overrides) -> dict:
    payload = {
        "sourceType": "receipt_image",
        "sourceReference": {"mediaId": "media_xxx"},
        "purchaseIntent": "purchase",
        "dateEvidence": {
            "userDate": None,
            "userSaidToday": False,
            "receiptDate": _date.today().isoformat(),
        },
        "intakeDate": _date.today().isoformat(),
        "intakeDateSource": "receipt",
        "lines": lines
        or [
            _base_intake_line(
                selectedTargetKind="exact_ingredient",
                selectedTargetId="ingredient-tomato",
                resolvedSourceKind="shopping_item",
                selectedShoppingItemId="shopping-tomato",
                confirmedAction="stock_and_fulfill",
                confirmedQuantity="2",
                confirmedUnit="个",
            )
        ],
        "ignoredItems": [],
        "currentBlocker": None,
        "pendingBlockers": [],
    }
    payload.update(overrides)
    return payload


def test_inventory_intake_missing_target_state_round_trips_json() -> None:
    state = _base_intake_state(
        lines=[
            _base_intake_line(
                disposition="missing_target",
                selectedTargetKind=None,
                selectedTargetId=None,
            )
        ],
        currentMissingSourceLineId="line-1",
        currentBlocker={"sourceLineId": "line-1", "reasonCode": "target_missing"},
    )
    validated = validate_continuation_state("inventory_intake_missing_target.v1", state)
    assert validated["currentMissingSourceLineId"] == "line-1"
    assert validated["lines"][0]["disposition"] == "missing_target"
    again = validate_continuation_state("inventory_intake_missing_target.v1", validated)
    assert again == validated


def test_inventory_intake_continuation_state_round_trips_json() -> None:
    state = _base_intake_state(
        lines=[
            _base_intake_line(
                source_line_id="line-egg",
                source_order=0,
                name="鸡蛋",
                disposition="ready",
                selectedTargetKind="exact_ingredient",
                selectedTargetId="ingredient-egg",
                resolvedSourceKind="shopping_item",
                selectedShoppingItemId="shopping-egg",
                confirmedAction="stock_and_fulfill",
                confirmedQuantity="12",
                confirmedUnit="个",
            ),
            _base_intake_line(
                source_line_id="line-salmon",
                source_order=1,
                name="三文鱼",
                quantity="1",
                unit="kg",
                disposition="pending",
                selectedTargetKind="exact_ingredient",
                selectedTargetId="ingredient-salmon",
            ),
        ],
        currentBlocker={"sourceLineId": "line-salmon", "reasonCode": "unit_mismatch"},
        pendingBlockers=[{"sourceLineId": "line-salmon", "reasonCode": "conversion_quantity_missing"}],
    )
    validated = validate_continuation_state("inventory_intake_continuation.v1", state)
    assert "currentMissingSourceLineId" not in validated
    assert validated["currentBlocker"]["reasonCode"] == "unit_mismatch"
    again = validate_continuation_state("inventory_intake_continuation.v1", validated)
    assert again == validated


def test_inventory_intake_state_preserves_source_date_confidence_package_and_ignored_rows() -> None:
    state = _base_intake_state(
        lines=[
            _base_intake_line(
                source_line_id="line-egg",
                source_order=0,
                name="鸡蛋",
                quantity="1",
                unit="盒",
                packageCount="1",
                packageUnit="盒",
                confidence="0.91",
                packageConversion={
                    "sourceQuantity": "1",
                    "sourceUnit": "盒",
                    "targetQuantity": "10",
                    "targetUnit": "个",
                    "evidence": "user_confirmed_once",
                },
                confirmedAction="stock_and_fulfill",
                confirmedQuantity="10",
                confirmedUnit="个",
                selectedTargetKind="exact_ingredient",
                selectedTargetId="ingredient-egg",
                resolvedSourceKind="shopping_item",
                selectedShoppingItemId="shopping-egg",
            ),
            _base_intake_line(
                source_line_id="line-bag",
                source_order=1,
                name="垃圾袋",
                quantity=None,
                unit=None,
                itemKind="non_inventory",
                disposition="ignored",
            ),
        ],
        ignoredItems=[
            {
                "sourceLineId": "line-bag",
                "reasonCode": "non_inventory_item",
                "reason": "非食品耗材",
            }
        ],
        dateEvidence={
            "userDate": "2026-07-20",
            "userSaidToday": False,
            "receiptDate": "2026-07-19",
        },
        intakeDate="2026-07-20",
        intakeDateSource="user",
    )
    validated = validate_continuation_state("inventory_intake_continuation.v1", state)
    assert validated["dateEvidence"]["userDate"] == "2026-07-20"
    assert validated["dateEvidence"]["receiptDate"] == "2026-07-19"
    assert validated["lines"][0]["confidence"] == "0.91"
    assert validated["lines"][0]["packageConversion"]["targetQuantity"] == "10"
    assert validated["ignoredItems"][0]["reasonCode"] == "non_inventory_item"
    assert "currentMissingSourceLineId" not in validated


def test_inventory_intake_state_preserves_conversion_fulfill_without_stock_and_skip_decisions() -> None:
    state = _base_intake_state(
        lines=[
            _base_intake_line(
                source_line_id="line-salmon",
                source_order=0,
                name="三文鱼",
                quantity="1",
                unit="kg",
                packageConversion={
                    "sourceQuantity": "1",
                    "sourceUnit": "kg",
                    "targetQuantity": "2",
                    "targetUnit": "块",
                    "evidence": "user_confirmed_once",
                },
                confirmedAction="stock_and_fulfill",
                confirmedQuantity="2",
                confirmedUnit="块",
                selectedTargetKind="exact_ingredient",
                selectedTargetId="ingredient-salmon",
                resolvedSourceKind="shopping_item",
                selectedShoppingItemId="shopping-salmon",
            ),
            _base_intake_line(
                source_line_id="line-milk",
                source_order=1,
                name="牛奶",
                confirmedAction="fulfill_without_stock",
                confirmedQuantity="1",
                confirmedUnit="盒",
                selectedTargetKind="exact_ingredient",
                selectedTargetId="ingredient-milk",
                resolvedSourceKind="shopping_item",
                selectedShoppingItemId="shopping-milk",
            ),
            _base_intake_line(
                source_line_id="line-skip",
                source_order=2,
                name="香菜",
                disposition="skipped",
                confirmedAction="skip",
            ),
        ],
    )
    validated = validate_continuation_state("inventory_intake_continuation.v1", state)
    assert validated["lines"][0]["packageConversion"]["evidence"] == "user_confirmed_once"
    assert validated["lines"][1]["confirmedAction"] == "fulfill_without_stock"
    assert validated["lines"][2]["confirmedAction"] == "skip"
    assert validated["lines"][2]["disposition"] == "skipped"


def test_inventory_intake_missing_target_state_rejects_invalid_calendar_date() -> None:
    state = _base_intake_state(
        intakeDate="2026-02-30",
        currentMissingSourceLineId="line-1",
    )
    with pytest.raises((ValidationError, ValueError)):
        validate_continuation_state("inventory_intake_missing_target.v1", state)


def test_inventory_intake_state_accepts_thirty_and_rejects_thirty_one_original_lines() -> None:
    thirty = [
        _base_intake_line(source_line_id=f"line-{idx}", source_order=idx, name=f"食材{idx}")
        for idx in range(30)
    ]
    ok = _base_intake_state(lines=thirty)
    validated = validate_continuation_state("inventory_intake_continuation.v1", ok)
    assert len(validated["lines"]) == 30

    thirty_one = thirty + [
        _base_intake_line(source_line_id="line-30", source_order=30, name="溢出")
    ]
    bad = _base_intake_state(lines=thirty_one)
    with pytest.raises(ValidationError):
        validate_continuation_state("inventory_intake_continuation.v1", bad)


def test_inventory_intake_state_rejects_unknown_or_duplicate_source_line_references() -> None:
    duplicate_ids = _base_intake_state(
        lines=[
            _base_intake_line(source_line_id="line-1", source_order=0),
            _base_intake_line(source_line_id="line-1", source_order=1, name="重复"),
        ],
    )
    with pytest.raises(ValidationError):
        validate_continuation_state("inventory_intake_continuation.v1", duplicate_ids)

    unknown_blocker = _base_intake_state(
        currentBlocker={"sourceLineId": "missing-line", "reasonCode": "unit_mismatch"},
    )
    with pytest.raises(ValidationError):
        validate_continuation_state("inventory_intake_continuation.v1", unknown_blocker)

    unknown_ignored = _base_intake_state(
        ignoredItems=[
            {
                "sourceLineId": "ghost",
                "reasonCode": "non_inventory_item",
                "reason": "ghost",
            }
        ],
    )
    with pytest.raises(ValidationError):
        validate_continuation_state("inventory_intake_continuation.v1", unknown_ignored)

    ignored_not_disposition = _base_intake_state(
        lines=[_base_intake_line(disposition="ready")],
        ignoredItems=[
            {
                "sourceLineId": "line-1",
                "reasonCode": "non_inventory_item",
                "reason": "not ignored disposition",
            }
        ],
    )
    with pytest.raises(ValidationError):
        validate_continuation_state("inventory_intake_continuation.v1", ignored_not_disposition)


def test_inventory_intake_missing_target_state_rejects_row_versions_and_extra_fields() -> None:
    state = _base_intake_state(currentMissingSourceLineId="line-1")
    state["rowVersions"] = {"shopping": 1}
    with pytest.raises(ValidationError):
        validate_continuation_state("inventory_intake_missing_target.v1", state)

    state = _base_intake_state(currentMissingSourceLineId="line-1")
    state["lines"][0]["expectedShoppingItemRowVersion"] = 3
    with pytest.raises(ValidationError):
        validate_continuation_state("inventory_intake_missing_target.v1", state)


def test_old_shopping_to_stock_state_is_removed() -> None:
    assert "shopping_to_stock.v1" not in CONTINUATION_STATE_ADAPTERS
    with pytest.raises(ValueError, match="Unknown continuation state schema"):
        validate_continuation_state(
            "shopping_to_stock.v1",
            {
                "shoppingItemId": "shopping-1",
                "targetType": "ingredient",
                "ingredientId": "ingredient-1",
                "quantity": "1",
                "unit": "个",
                "stockAction": "restock",
            },
        )


def test_old_ready_food_stock_handoff_state_is_removed() -> None:
    assert "ready_food_stock.v1" not in CONTINUATION_STATE_ADAPTERS
    with pytest.raises(ValueError, match="Unknown continuation state schema"):
        validate_continuation_state(
            "ready_food_stock.v1",
            {"targetName": "卤牛肉", "instruction": "入库"},
        )


def test_inventory_skill_owns_intake_and_shopping_skill_does_not() -> None:
    registry = build_workspace_skill_registry()
    inventory = registry.get("inventory_analysis").manifest
    shopping = registry.get("shopping_list").manifest
    assert "catalog.resolve" in inventory.tools
    assert "inventory.resolve_intake_lines" not in inventory.tools
    assert "inventory.create_intake_draft" in inventory.tools
    assert inventory.draft_contract["inventory_intake"]["schemaVersion"] == "inventory_intake.v1"
    assert "inventory.create_unit_conversion_operation_draft" not in inventory.tools
    assert "ready_food_stock" not in inventory.handoffs
    assert "missing_intake_target" in inventory.handoffs
    assert inventory.handoffs["missing_intake_target"].state_schema == "inventory_intake_missing_target.v1"
    assert "inventory_intake_continuation.v1" in CONTINUATION_STATE_ADAPTERS
    assert "inventory_intake_missing_target.v1" in CONTINUATION_STATE_ADAPTERS
    assert "shopping.preview_intake_candidates" not in shopping.tools
    assert "shopping.create_intake_draft" not in shopping.tools
    assert "shopping_intake" not in shopping.draft_types
    assert "shopping_completed_ingredient" not in shopping.handoffs
    assert "shopping_completed_food" not in shopping.handoffs


def test_candidate_and_ambiguous_results_pause_with_full_typed_state() -> None:
    state = _base_intake_state(
        lines=[
            _base_intake_line(
                source_line_id="line-egg",
                source_order=0,
                name="鸡蛋",
                disposition="ready",
                selectedTargetKind="exact_ingredient",
                selectedTargetId="ingredient-egg",
                resolvedSourceKind="shopping_item",
                selectedShoppingItemId="shopping-egg",
                confirmedAction="stock_and_fulfill",
                confirmedQuantity="12",
                confirmedUnit="个",
            ),
            _base_intake_line(
                source_line_id="line-ambiguous",
                source_order=1,
                name="牛奶",
                disposition="pending",
            ),
            _base_intake_line(
                source_line_id="line-bag",
                source_order=2,
                name="垃圾袋",
                quantity=None,
                unit=None,
                itemKind="non_inventory",
                disposition="ignored",
            ),
        ],
        ignoredItems=[
            {
                "sourceLineId": "line-bag",
                "reasonCode": "non_inventory_item",
                "reason": "非食品库存对象，本次不会入库",
            }
        ],
        currentBlocker={"sourceLineId": "line-ambiguous", "reasonCode": "target_ambiguous"},
        pendingBlockers=[{"sourceLineId": "line-ambiguous", "reasonCode": "quantity_missing"}],
    )
    validated = validate_continuation_state("inventory_intake_continuation.v1", state)
    human_payload = {
        "question": "牛奶有多个候选，请选择目标。",
        "inputMode": "choice",
        "options": [{"id": "a", "label": "盒装牛奶"}],
        "allowMultiple": False,
        "required": True,
        "sourceSkills": ["inventory_analysis"],
        "resumeHint": {
            "questionType": "inventory_intake_resolution",
            "stateSchema": "inventory_intake_continuation.v1",
            "state": validated,
        },
    }
    assert human_payload["resumeHint"]["stateSchema"] == "inventory_intake_continuation.v1"
    restored = validate_continuation_state(
        human_payload["resumeHint"]["stateSchema"],
        human_payload["resumeHint"]["state"],
    )
    assert "currentMissingSourceLineId" not in restored
    assert restored["currentBlocker"]["reasonCode"] == "target_ambiguous"
    assert restored["pendingBlockers"][0]["reasonCode"] == "quantity_missing"
    assert restored["lines"][0]["sourceLineId"] == "line-egg"
    assert restored["lines"][0]["confirmedQuantity"] == "12"
    assert restored["lines"][0]["disposition"] == "ready"
    assert restored["lines"][1]["sourceLineId"] == "line-ambiguous"
    assert restored["lines"][2]["disposition"] == "ignored"
    assert restored["ignoredItems"][0]["sourceLineId"] == "line-bag"


def test_missing_candidate_routes_to_profile_ignore_or_skip_without_losing_other_rows() -> None:
    state = _base_intake_state(
        lines=[
            _base_intake_line(
                source_line_id="line-known",
                source_order=0,
                name="鸡蛋",
                disposition="ready",
                selectedTargetKind="exact_ingredient",
                selectedTargetId="ingredient-egg",
                confirmedAction="stock_and_fulfill",
                confirmedQuantity="12",
                confirmedUnit="个",
            ),
            _base_intake_line(
                source_line_id="line-missing",
                source_order=1,
                name="海带结",
                disposition="missing_target",
            ),
            _base_intake_line(
                source_line_id="line-bag",
                source_order=2,
                name="垃圾袋",
                itemKind="non_inventory",
                disposition="ignored",
            ),
            _base_intake_line(
                source_line_id="line-skip",
                source_order=3,
                name="未知酱料",
                disposition="skipped",
                confirmedAction="skip",
            ),
        ],
        ignoredItems=[
            {
                "sourceLineId": "line-bag",
                "reasonCode": "non_inventory_item",
                "reason": "非食品",
            }
        ],
        currentMissingSourceLineId="line-missing",
        currentBlocker={"sourceLineId": "line-missing", "reasonCode": "target_missing"},
    )
    validated = validate_continuation_state("inventory_intake_missing_target.v1", state)
    assert validated["lines"][0]["confirmedQuantity"] == "12"
    assert validated["lines"][1]["disposition"] == "missing_target"
    assert validated["lines"][2]["disposition"] == "ignored"
    assert validated["lines"][3]["confirmedAction"] == "skip"
    assert validated["currentMissingSourceLineId"] == "line-missing"


def test_unit_mismatch_collects_conversion_choice_then_positive_target_quantity() -> None:
    after_choice = _base_intake_state(
        lines=[
            _base_intake_line(
                source_line_id="line-salmon",
                source_order=0,
                name="三文鱼",
                quantity="1",
                unit="kg",
                disposition="pending",
                selectedTargetKind="exact_ingredient",
                selectedTargetId="ingredient-salmon",
            )
        ],
        currentBlocker={
            "sourceLineId": "line-salmon",
            "reasonCode": "conversion_quantity_missing",
        },
    )
    choice_state = validate_continuation_state("inventory_intake_continuation.v1", after_choice)
    assert choice_state["currentBlocker"]["reasonCode"] == "conversion_quantity_missing"
    assert "currentMissingSourceLineId" not in choice_state

    after_quantity = _base_intake_state(
        lines=[
            _base_intake_line(
                source_line_id="line-salmon",
                source_order=0,
                name="三文鱼",
                quantity="1",
                unit="kg",
                disposition="ready",
                selectedTargetKind="exact_ingredient",
                selectedTargetId="ingredient-salmon",
                packageConversion={
                    "sourceQuantity": "1",
                    "sourceUnit": "kg",
                    "targetQuantity": "2",
                    "targetUnit": "块",
                    "evidence": "user_confirmed_once",
                },
                confirmedAction="stock_and_fulfill",
                confirmedQuantity="2",
                confirmedUnit="块",
            )
        ],
        currentBlocker=None,
        pendingBlockers=[],
    )
    ready = validate_continuation_state("inventory_intake_continuation.v1", after_quantity)
    assert ready["lines"][0]["packageConversion"]["targetQuantity"] == "2"
    assert ready["currentBlocker"] is None
    assert "currentMissingSourceLineId" not in ready


def test_resume_preserves_prior_choices_and_continues_from_next_blocker() -> None:
    paused = _base_intake_state(
        lines=[
            _base_intake_line(
                source_line_id="line-egg",
                source_order=0,
                name="鸡蛋",
                disposition="ready",
                confirmedAction="stock_and_fulfill",
                confirmedQuantity="12",
                confirmedUnit="个",
                selectedTargetKind="exact_ingredient",
                selectedTargetId="ingredient-egg",
            ),
            _base_intake_line(
                source_line_id="line-salmon",
                source_order=1,
                name="三文鱼",
                disposition="pending",
                quantity="1",
                unit="kg",
            ),
        ],
        currentBlocker={"sourceLineId": "line-salmon", "reasonCode": "unit_mismatch"},
        pendingBlockers=[{"sourceLineId": "line-salmon", "reasonCode": "quantity_missing"}],
    )
    validated = validate_continuation_state("inventory_intake_continuation.v1", paused)
    assert "currentMissingSourceLineId" not in validated
    # apply conversion answer and move blocker
    validated["lines"][1]["packageConversion"] = {
        "sourceQuantity": "1",
        "sourceUnit": "kg",
        "targetQuantity": "2",
        "targetUnit": "块",
        "evidence": "user_confirmed_once",
    }
    validated["lines"][1]["confirmedQuantity"] = "2"
    validated["lines"][1]["confirmedUnit"] = "块"
    validated["lines"][1]["confirmedAction"] = "stock_and_fulfill"
    validated["lines"][1]["disposition"] = "ready"
    validated["currentBlocker"] = None
    validated["pendingBlockers"] = []
    resumed = validate_continuation_state("inventory_intake_continuation.v1", validated)
    assert resumed["lines"][0]["confirmedQuantity"] == "12"
    assert resumed["lines"][0]["disposition"] == "ready"
    assert resumed["lines"][1]["packageConversion"]["targetUnit"] == "块"
    assert resumed["currentBlocker"] is None
    assert "currentMissingSourceLineId" not in resumed
