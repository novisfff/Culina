from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from app.ai.tools import ToolContext, ToolExecutor, build_workspace_tool_registry
from app.core.enums import (
    AIConversationVisibility,
    FoodType,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryStatus,
)
from app.models.domain import AIConversation, Food, Ingredient, InventoryItem, ShoppingListItem
from app.services.ai_operations.drafts import normalize_ai_draft_payload
from app.services.ai_operations.executor import execute_ai_operation_draft

from ._support import AIAgentInfraTestCase


class AIDraftWriteReadinessContractTests(AIAgentInfraTestCase):
    def _executor(self, db, *, conversation_id: str = "conversation-write-readiness") -> ToolExecutor:
        return ToolExecutor(
            build_workspace_tool_registry(),
            ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conversation_id,
                run_id="run-write-readiness",
            ),
        )

    def _create_instant_food(
        self,
        db,
        *,
        food_id: str,
        name: str = "空刻意面",
        default_unit: str = "份",
        default_storage: str = "",
        with_batch_storage: str | None = None,
    ) -> Food:
        food = Food(
            id=food_id,
            family_id=self.family.id,
            name=name,
            type=FoodType.INSTANT,
            category="速食",
            default_unit=default_unit,
            default_storage=default_storage,
            flavor_tags=[],
            scene="",
            notes="",
        )
        db.add(food)
        db.flush()
        if with_batch_storage is not None:
            db.add(
                InventoryItem(
                    id=f"inv-{food_id}",
                    family_id=self.family.id,
                    target_type="food",
                    ingredient_id=None,
                    food_id=food.id,
                    quantity=Decimal("1"),
                    consumed_quantity=Decimal("0"),
                    disposed_quantity=Decimal("0"),
                    unit=default_unit,
                    entered_quantity=Decimal("1"),
                    entered_unit=default_unit,
                    status=InventoryStatus.FRESH,
                    purchase_date=date.today(),
                    storage_location=with_batch_storage,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            db.flush()
        return food

    def _create_ingredient(
        self,
        db,
        *,
        ingredient_id: str,
        name: str,
        default_unit: str = "个",
        default_storage: str = "",
        expiry_mode: IngredientExpiryMode = IngredientExpiryMode.NONE,
        tracking_mode: IngredientQuantityTrackingMode = IngredientQuantityTrackingMode.TRACK_QUANTITY,
    ) -> Ingredient:
        ingredient = Ingredient(
            id=ingredient_id,
            family_id=self.family.id,
            name=name,
            category="蔬菜",
            default_unit=default_unit,
            default_storage=default_storage,
            default_expiry_mode=expiry_mode,
            quantity_tracking_mode=tracking_mode,
            unit_conversions=[],
            created_by=self.user.id,
            updated_by=self.user.id,
        )
        db.add(ingredient)
        db.flush()
        return ingredient

    def _intake_draft(self, items: list[dict], *, ignored_items: list[dict] | None = None) -> dict:
        return {
            "draftType": "inventory_intake",
            "schemaVersion": "inventory_intake.v1",
            "sourceType": "manual_text",
            "sourceReference": None,
            "intakeDate": date.today().isoformat(),
            "intakeDateSource": "family_today",
            "items": items,
            "ignoredItems": ignored_items or [],
        }

    def test_intake_proposal_rejects_food_without_storage_when_profile_has_no_default(self) -> None:
        with self.SessionLocal() as db:
            food = self._create_instant_food(db, food_id="food-kongke-empty", default_storage="")
            with self.assertRaisesRegex(ValueError, "空刻意面.*存放位置"):
                self._executor(db).call(
                    "inventory.create_intake_draft",
                    {
                        "draft": self._intake_draft(
                            [
                                {
                                    "lineId": "line-1",
                                    "sourceLineId": "line-1",
                                    "sourceText": "空刻意面 5 份",
                                    "sourceKind": "direct",
                                    "action": "stock_only",
                                    "targetKind": "food",
                                    "targetId": food.id,
                                    "enteredQuantity": "5",
                                    "enteredUnit": "份",
                                    "storageLocation": "",
                                }
                            ]
                        )
                    },
                )

    def test_intake_proposal_inherits_food_default_storage_and_executes_unmodified(self) -> None:
        with self.SessionLocal() as db:
            food = self._create_instant_food(db, food_id="food-kongke-ambient", default_storage="常温")
            proposal = self._executor(db).call(
                "inventory.create_intake_draft",
                {
                    "draft": self._intake_draft(
                        [
                            {
                                "lineId": "line-1",
                                "sourceLineId": "line-1",
                                "sourceText": "空刻意面 5 份",
                                "sourceKind": "direct",
                                "action": "stock_only",
                                "targetKind": "food",
                                "targetId": food.id,
                                "enteredQuantity": "5",
                                "enteredUnit": "份",
                            }
                        ]
                    )
                },
            )["draft"]
            self.assertEqual(proposal["items"][0]["storageLocation"], "常温")

            approval_payload = normalize_ai_draft_payload(
                db,
                draft_type="inventory_intake",
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conversation-write-readiness",
                payload=proposal,
                phase="approval",
            )
            receipt = execute_ai_operation_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                draft_type="inventory_intake",
                payload=approval_payload,
                operation_idempotency_key="op-write-ready-food-inherit",
                conversation_id="conversation-write-readiness",
            )
            self.assertEqual(len(receipt.business_entity["items"]), 1)

    def test_intake_approval_rejects_cleared_food_storage_before_commit(self) -> None:
        with self.SessionLocal() as db:
            food = self._create_instant_food(db, food_id="food-kongke-clear", default_storage="常温")
            proposal = self._executor(db).call(
                "inventory.create_intake_draft",
                {
                    "draft": self._intake_draft(
                        [
                            {
                                "lineId": "line-1",
                                "sourceLineId": "line-1",
                                "sourceText": "空刻意面 5 份",
                                "sourceKind": "direct",
                                "action": "stock_only",
                                "targetKind": "food",
                                "targetId": food.id,
                                "enteredQuantity": "5",
                                "enteredUnit": "份",
                                "storageLocation": "常温",
                            }
                        ]
                    )
                },
            )["draft"]
            cleared = {
                **proposal,
                "items": [{**proposal["items"][0], "storageLocation": ""}],
            }
            with self.assertRaisesRegex(ValueError, "空刻意面.*存放位置不能为空"):
                normalize_ai_draft_payload(
                    db,
                    draft_type="inventory_intake",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conversation-write-readiness",
                    payload=cleared,
                    phase="approval",
                )

    def test_intake_proposal_rejects_missing_ingredient_storage_manual_expiry_bad_unit_and_duplicates(self) -> None:
        with self.SessionLocal() as db:
            no_storage_ing = self._create_ingredient(
                db,
                ingredient_id="ing-no-storage",
                name="青椒",
                default_storage="",
            )
            with self.assertRaisesRegex(ValueError, "青椒.*存放位置"):
                self._executor(db).call(
                    "inventory.create_intake_draft",
                    {
                        "draft": self._intake_draft(
                            [
                                {
                                    "lineId": "line-1",
                                    "sourceLineId": "line-1",
                                    "sourceText": "青椒 2个",
                                    "sourceKind": "direct",
                                    "action": "stock_only",
                                    "targetKind": "exact_ingredient",
                                    "targetId": no_storage_ing.id,
                                    "enteredQuantity": "2",
                                    "enteredUnit": "个",
                                }
                            ]
                        )
                    },
                )

            manual_expiry_ing = self._create_ingredient(
                db,
                ingredient_id="ing-manual-expiry",
                name="鲜牛奶",
                default_unit="盒",
                default_storage="冷藏",
                expiry_mode=IngredientExpiryMode.MANUAL_DATE,
            )
            with self.assertRaisesRegex(ValueError, "鲜牛奶.*到期日"):
                self._executor(db).call(
                    "inventory.create_intake_draft",
                    {
                        "draft": self._intake_draft(
                            [
                                {
                                    "lineId": "line-1",
                                    "sourceLineId": "line-1",
                                    "sourceText": "鲜牛奶 1盒",
                                    "sourceKind": "direct",
                                    "action": "stock_only",
                                    "targetKind": "exact_ingredient",
                                    "targetId": manual_expiry_ing.id,
                                    "enteredQuantity": "1",
                                    "enteredUnit": "盒",
                                }
                            ]
                        )
                    },
                )

            # With expiryDate supplied and default_storage inherited, proposal passes & commits cleanly.
            valid_manual = self._executor(db).call(
                "inventory.create_intake_draft",
                {
                    "draft": self._intake_draft(
                        [
                            {
                                "lineId": "line-1",
                                "sourceLineId": "line-1",
                                "sourceText": "鲜牛奶 1盒",
                                "sourceKind": "direct",
                                "action": "stock_only",
                                "targetKind": "exact_ingredient",
                                "targetId": manual_expiry_ing.id,
                                "enteredQuantity": "1",
                                "enteredUnit": "盒",
                                "expiryDate": (date.today() + timedelta(days=5)).isoformat(),
                            }
                        ]
                    )
                },
            )["draft"]
            self.assertEqual(valid_manual["items"][0]["storageLocation"], "冷藏")

            # Incompatible unit rejected at proposal time.
            with self.assertRaisesRegex(ValueError, "鲜牛奶.*单位|换算"):
                self._executor(db).call(
                    "inventory.create_intake_draft",
                    {
                        "draft": self._intake_draft(
                            [
                                {
                                    "lineId": "line-1",
                                    "sourceLineId": "line-1",
                                    "sourceText": "鲜牛奶 1箱",
                                    "sourceKind": "direct",
                                    "action": "stock_only",
                                    "targetKind": "exact_ingredient",
                                    "targetId": manual_expiry_ing.id,
                                    "enteredQuantity": "1",
                                    "enteredUnit": "箱",
                                    "expiryDate": (date.today() + timedelta(days=5)).isoformat(),
                                }
                            ]
                        )
                    },
                )

            # Duplicate food target rejected at proposal time.
            dup_food = self._create_instant_food(db, food_id="food-dup-check", name="拌面", default_storage="常温")
            with self.assertRaisesRegex(ValueError, "重复的食物目标"):
                self._executor(db).call(
                    "inventory.create_intake_draft",
                    {
                        "draft": self._intake_draft(
                            [
                                {
                                    "lineId": "line-1",
                                    "sourceLineId": "line-1",
                                    "sourceText": "拌面 1份",
                                    "sourceKind": "direct",
                                    "action": "stock_only",
                                    "targetKind": "food",
                                    "targetId": dup_food.id,
                                    "enteredQuantity": "1",
                                    "enteredUnit": "份",
                                    "storageLocation": "常温",
                                },
                                {
                                    "lineId": "line-2",
                                    "sourceLineId": "line-2",
                                    "sourceText": "拌面 2份",
                                    "sourceKind": "direct",
                                    "action": "stock_only",
                                    "targetKind": "food",
                                    "targetId": dup_food.id,
                                    "enteredQuantity": "2",
                                    "enteredUnit": "份",
                                    "storageLocation": "常温",
                                },
                            ]
                        )
                    },
                )

            # Food quantity precision violation rejected at proposal time.
            with self.assertRaisesRegex(ValueError, "拌面|小数|精度|0.5|数量"):
                self._executor(db).call(
                    "inventory.create_intake_draft",
                    {
                        "draft": self._intake_draft(
                            [
                                {
                                    "lineId": "line-1",
                                    "sourceLineId": "line-1",
                                    "sourceText": "拌面 1.234份",
                                    "sourceKind": "direct",
                                    "action": "stock_only",
                                    "targetKind": "food",
                                    "targetId": dup_food.id,
                                    "enteredQuantity": "1.234",
                                    "enteredUnit": "份",
                                    "storageLocation": "常温",
                                }
                            ]
                        )
                    },
                )

            # Ignored-only draft with zero executable items rejected at proposal time.
            with self.assertRaisesRegex(ValueError, "至少需要一项可执行"):
                self._executor(db).call(
                    "inventory.create_intake_draft",
                    {
                        "draft": self._intake_draft(
                            [],
                            ignored_items=[
                                {
                                    "sourceLineId": "line-1",
                                    "sourceText": "垃圾袋",
                                    "displayName": "垃圾袋",
                                    "reasonCode": "non_inventory_item",
                                    "reason": "非食品",
                                }
                            ],
                        )
                    },
                )

    def test_cross_draft_proposal_to_approval_to_execute_golden_paths(self) -> None:
        with self.SessionLocal() as db:
            conv = AIConversation(
                id="conv-golden-readiness",
                family_id=self.family.id,
                title="write readiness",
                prompt="write readiness",
                response="",
                visibility=AIConversationVisibility.FAMILY,
                created_by=self.user.id,
            )
            db.add(conv)
            db.flush()

            food = self._create_instant_food(
                db,
                food_id="food-golden-ready",
                name="即食鸡胸肉",
                default_storage="冷藏",
                with_batch_storage="冷藏",
            )
            shopping = ShoppingListItem(
                id="shop-golden-tomato",
                family_id=self.family.id,
                ingredient_id="ingredient-tomato",
                title="番茄",
                quantity=Decimal("2"),
                unit="个",
                reason="补货",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(shopping)
            db.flush()

            cases: list[tuple[str, dict]] = [
                (
                    "inventory_intake",
                    self._intake_draft(
                        [
                            {
                                "lineId": "line-1",
                                "sourceLineId": "line-1",
                                "sourceText": "番茄 2个",
                                "sourceKind": "shopping_item",
                                "action": "stock_and_fulfill",
                                "shoppingItemId": shopping.id,
                                "targetKind": "exact_ingredient",
                                "targetId": "ingredient-tomato",
                                "enteredQuantity": "2",
                                "enteredUnit": "个",
                                "storageLocation": "冷藏",
                            },
                            {
                                "lineId": "line-2",
                                "sourceLineId": "line-2",
                                "sourceText": "即食鸡胸肉 2份",
                                "sourceKind": "direct",
                                "action": "stock_only",
                                "targetKind": "food",
                                "targetId": food.id,
                                "enteredQuantity": "2",
                                "enteredUnit": "份",
                            },
                        ]
                    ),
                ),
                (
                    "food_profile",
                    {
                        "draftType": "food_profile",
                        "schemaVersion": "food_profile_operation.v1",
                        "action": "create",
                        "payload": {
                            "name": "全麦吐司",
                            "type": "packaged",
                            "category": "早餐",
                            "default_unit": "袋",
                            "default_storage": "常温",
                        },
                    },
                ),
                (
                    "ingredient_profile",
                    {
                        "draftType": "ingredient_profile",
                        "schemaVersion": "ingredient_profile_operation.v1",
                        "operations": [
                            {
                                "action": "create",
                                "payload": {
                                    "name": "黄瓜",
                                    "category": "蔬菜",
                                    "default_unit": "根",
                                    "default_storage": "冷藏",
                                },
                            }
                        ],
                    },
                ),
                (
                    "inventory_operation",
                    {
                        "draftType": "inventory_operation",
                        "schemaVersion": "inventory_operation.v1",
                        "operations": [
                            {
                                "action": "consume",
                                "targetType": "food",
                                "foodId": food.id,
                                "quantity": 1,
                                "unit": "份",
                                "reason": "午餐吃掉",
                            }
                        ],
                    },
                ),
                (
                    "shopping_list",
                    {
                        "draftType": "shopping_list",
                        "schemaVersion": "shopping_list_operation.v1",
                        "operations": [
                            {
                                "action": "create",
                                "payload": {
                                    "title": "番茄",
                                    "ingredientId": "ingredient-tomato",
                                    "quantity": 3,
                                    "unit": "个",
                                    "reason": "周末做菜",
                                },
                            }
                        ],
                    },
                ),
                (
                    "meal_plan",
                    {
                        "draftType": "meal_plan",
                        "schemaVersion": "meal_plan_operation.v1",
                        "operations": [
                            {
                                "action": "create",
                                "payload": {
                                    "date": date.today().isoformat(),
                                    "mealType": "dinner",
                                    "title": food.name,
                                    "foodId": food.id,
                                    "reason": "快手晚餐",
                                },
                            }
                        ],
                    },
                ),
                (
                    "meal_log",
                    {
                        "draftType": "meal_log",
                        "schemaVersion": "meal_log_operation.v1",
                        "action": "create",
                        "payload": {
                            "date": date.today().isoformat(),
                            "mealType": "lunch",
                            "foods": [{"foodId": food.id, "name": food.name, "servings": 1}],
                        },
                    },
                ),
                (
                    "family_memory",
                    {
                        "draftType": "family_memory",
                        "schemaVersion": "family_memory.v1",
                        "action": "create",
                        "scope": "family",
                        "category": "preference",
                        "content": "平时偏好清淡少油的家常菜",
                    },
                ),
            ]

            for index, (draft_type, raw_payload) in enumerate(cases):
                with self.subTest(draft_type=draft_type):
                    proposal = normalize_ai_draft_payload(
                        db,
                        draft_type=draft_type,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        conversation_id=conv.id,
                        payload=raw_payload,
                        phase="proposal",
                    )
                    approved = normalize_ai_draft_payload(
                        db,
                        draft_type=draft_type,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        conversation_id=conv.id,
                        payload=proposal,
                        phase="approval",
                    )
                    receipt = execute_ai_operation_draft(
                        db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        draft_type=draft_type,
                        payload=approved,
                        operation_idempotency_key=f"op-golden-{draft_type}-{index}",
                        conversation_id=conv.id,
                    )
                    self.assertTrue(receipt.entity_ids, f"{draft_type} should persist entities")
