from sqlalchemy import func

from app.ai.tools.base import ToolResult

from ._support import *


class ShoppingStockContinuationProvider(BaseChatProvider):
    model_name = "shopping-stock-continuation"

    def __init__(self, *, item_id: str, expected_row_version: int) -> None:
        self.item_id = item_id
        self.expected_row_version = expected_row_version
        self.calls = 0
        self.ready_continuation: dict | None = None
        self.current_artifacts: list[dict] = []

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
        del system, max_rounds
        payload = decode_provider_user_payload(user)
        self.calls += 1
        if self.calls == 1:
            tool_handler(
                "skill.inject",
                {"skills": ["shopping_list"], "reason": "确认已购项目"},
            )
            available = {tool.name for tool in (tools() if callable(tools) else tools)}
            assert "shopping.create_draft" in available
            draft_result = tool_handler(
                "shopping.create_draft",
                {
                    "draft": {
                        "draftType": "shopping_list",
                        "schemaVersion": "shopping_list_operation.v1",
                        "operations": [
                            {
                                "action": "set_done",
                                "targetId": self.item_id,
                                "expectedRowVersion": self.expected_row_version,
                                "payload": {"done": True, "reason": "已采购"},
                            }
                        ],
                    }
                },
            )
            assert "draft" in draft_result, draft_result
            return ChatProviderResult(
                text="先确认把番茄标记为已采购。",
                status="waiting_approval",
                model=self.model_name,
            )

        artifacts = payload.get("currentRunArtifacts") or []
        self.current_artifacts = artifacts
        self.ready_continuation = next(
            (
                artifact
                for artifact in reversed(artifacts)
                if isinstance(artifact, dict)
                and artifact.get("type") == "workflow.continuation"
                and artifact.get("status") == "ready"
            ),
            None,
        )
        if self.ready_continuation is None:
            return ChatProviderResult(
                text="未收到入库续接。",
                status="completed",
                model=self.model_name,
            )
        available = {tool.name for tool in (tools() if callable(tools) else tools)}
        assert "inventory.create_operation_draft" in available
        state = self.ready_continuation["payload"]["state"]
        ingredient = tool_handler(
            "ingredient.read_by_id",
            {"id": state["ingredientId"]},
        )["item"]
        tool_handler(
            "inventory.create_operation_draft",
            {
                "draft": {
                    "draftType": "inventory_operation",
                    "schemaVersion": "inventory_operation.v1",
                    "source": {"shoppingItemId": state["shoppingItemId"]},
                    "operations": [
                        {
                            "action": "restock",
                            "ingredientId": ingredient["id"],
                            "ingredientName": ingredient["name"],
                            "quantity": float(state["quantity"]),
                            "unit": state["unit"],
                            "purchaseDate": date.today().isoformat(),
                            "storageLocation": ingredient["default_storage"],
                            "status": "fresh",
                            "reason": "购物完成后入库",
                        }
                    ],
                }
            },
        )
        return ChatProviderResult(
            text="购物项已完成，库存入库仍需单独确认。",
            status="waiting_approval",
            model=self.model_name,
        )


class ShoppingFoodStockContinuationProvider(BaseChatProvider):
    model_name = "shopping-food-stock-continuation"

    def __init__(self, *, item_id: str, expected_row_version: int) -> None:
        self.item_id = item_id
        self.expected_row_version = expected_row_version
        self.calls = 0
        self.ready_continuation: dict | None = None
        self.read_food_id: str | None = None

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
        del system, max_rounds
        payload = decode_provider_user_payload(user)
        self.calls += 1
        if self.calls == 1:
            tool_handler(
                "skill.inject",
                {"skills": ["shopping_list"], "reason": "确认已购食物"},
            )
            available = {tool.name for tool in (tools() if callable(tools) else tools)}
            assert "shopping.create_draft" in available
            draft_result = tool_handler(
                "shopping.create_draft",
                {
                    "draft": {
                        "draftType": "shopping_list",
                        "schemaVersion": "shopping_list_operation.v1",
                        "operations": [
                            {
                                "action": "set_done",
                                "targetId": self.item_id,
                                "expectedRowVersion": self.expected_row_version,
                                "payload": {"done": True, "reason": "已采购"},
                            }
                        ],
                    }
                },
            )
            assert "draft" in draft_result, draft_result
            return ChatProviderResult(
                text="先确认把牛奶标记为已采购。",
                status="waiting_approval",
                model=self.model_name,
            )

        artifacts = payload.get("currentRunArtifacts") or []
        self.ready_continuation = next(
            (
                artifact
                for artifact in reversed(artifacts)
                if isinstance(artifact, dict)
                and artifact.get("type") == "workflow.continuation"
                and artifact.get("status") == "ready"
            ),
            None,
        )
        assert self.ready_continuation is not None, artifacts
        available = {tool.name for tool in (tools() if callable(tools) else tools)}
        assert "food_profile.create_draft" in available
        state = self.ready_continuation["payload"]["state"]
        self.read_food_id = state["foodId"]
        food = tool_handler("food.read_by_id", {"id": self.read_food_id})["item"]
        next_quantity = Decimal(str(food["stock_quantity"] or 0)) + Decimal(state["quantity"])
        expected_row_version = int(food["rowVersion"])
        tool_handler(
            "food_profile.create_draft",
            {
                "draft": {
                    "draftType": "food_profile",
                    "schemaVersion": "food_profile_operation.v1",
                    "action": "update",
                    "targetId": food["id"],
                    "expectedRowVersion": expected_row_version,
                    "payload": {
                        "name": food["name"],
                        "type": food["type"],
                        "category": food["category"],
                        "flavor_tags": food["flavor_tags"],
                        "scene_tags": food["scene_tags"],
                        "suitable_meal_types": food["suitable_meal_types"],
                        "source_name": food["source_name"],
                        "purchase_source": food["purchase_source"],
                        "scene": food["scene"],
                        "notes": food["notes"],
                        "routine_note": food["routine_note"],
                        "price": food["price"],
                        "rating": food["rating"],
                        "repurchase": food["repurchase"],
                        "expiry_date": food["expiry_date"],
                        "stock_quantity": float(next_quantity),
                        "stock_unit": state["unit"],
                        "storage_location": food["storage_location"],
                        "favorite": food["favorite"],
                        "recipe_id": food["recipe_id"],
                        "media_ids": [],
                    },
                }
            },
        )
        return ChatProviderResult(
            text="购物项已完成，食物库存更新仍需单独确认。",
            status="waiting_approval",
            model=self.model_name,
        )


class RecipeShortageShoppingProvider(BaseChatProvider):
    model_name = "recipe-shortage-shopping"

    def __init__(self, *, recipe_id: str) -> None:
        self.recipe_id = recipe_id
        self.calls = 0
        self.read_ingredient_ids: list[str] = []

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
        del system, max_rounds
        payload = decode_provider_user_payload(user)
        self.calls += 1
        if self.calls == 1:
            tool_handler("skill.inject", {"skills": ["recipe_cook"], "reason": "预览菜谱缺料"})
            available = {tool.name for tool in (tools() if callable(tools) else tools)}
            assert "recipe.preview_cook" in available
            result = tool_handler(
                "recipe.preview_cook",
                {"recipeId": self.recipe_id, "servings": 2},
            )
            assert result.get("card", {}).get("type") == "recipe_shortage", result
            return ChatProviderResult(
                text="这道菜有缺料，可以先加入购物清单。",
                status="completed",
                model=self.model_name,
            )

        if self.calls == 2:
            artifact = next(
                item
                for item in reversed(payload.get("artifacts") or [])
                if item.get("type") == "recipe_shortage"
            )
            continuation = artifact["payload"]["continuation"]
            tool_handler("skill.inject", {"skills": ["shopping_list"], "reason": "生成缺料购物建议"})
            available = {tool.name for tool in (tools() if callable(tools) else tools)}
            assert "shopping.create_draft" in available
            pending = tool_handler("shopping.read", {"limit": 50})
            assert "error" not in pending, pending
            pending_ids = {
                item.get("ingredientId")
                for item in pending.get("items") or []
                if isinstance(item, dict)
            }
            items = []
            for shortage in continuation["state"]["shortages"]:
                ingredient_id = shortage["ingredientId"]
                ingredient = tool_handler("ingredient.read_by_id", {"id": ingredient_id})["item"]
                self.read_ingredient_ids.append(ingredient["id"])
                if ingredient_id in pending_ids:
                    continue
                item = {
                    "ingredientId": ingredient["id"],
                    "title": ingredient["name"],
                    "reason": "菜谱缺料",
                }
                if shortage["shortageType"] == "presence":
                    item.update(
                        {
                            "quantityMode": "not_track_quantity",
                            "displayLabel": "需要补充",
                        }
                    )
                else:
                    item.update(
                        {
                            "quantity": float(shortage["quantity"]),
                            "unit": shortage["unit"],
                        }
                    )
                items.append(item)
            tool_handler(
                "shopping.create_draft",
                {
                    "draft": {
                        "draftType": "shopping_list",
                        "schemaVersion": "shopping_list_operation.v1",
                        "operations": [
                            {"operationId": f"op-shortage-{idx}", "action": "create", "payload": item}
                            for idx, item in enumerate(items)
                        ],
                    }
                },
            )
            return ChatProviderResult(
                text="已整理缺料购物清单，确认后才会加入待采购。",
                status="waiting_approval",
                model=self.model_name,
            )

        return ChatProviderResult(
            text="购物清单已确认，本次不会自动重试做菜。",
            status="completed",
            model=self.model_name,
        )


class AIProductClosedLoopsTestCase(AIAgentInfraTestCase):
    def _inventory_intake_executor(self, db):
        return ToolExecutor(
            build_workspace_tool_registry(),
            ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conversation-intake-preview",
                run_id="run-intake-preview",
            ),
        )

    def test_inventory_intake_uses_existing_resolve_candidates_without_preview_tool(self) -> None:
        with self.SessionLocal() as db:
            executor = self._inventory_intake_executor(db)
            registry = build_workspace_tool_registry()
            tool_names = {tool.name for tool in registry.list()}
            self.assertNotIn("inventory.preview_intake_candidates", tool_names)
            self.assertNotIn("shopping.preview_intake_candidates", tool_names)
            self.assertIn("catalog.resolve", tool_names)
            self.assertIn("inventory.create_intake_draft", tool_names)

            before_count = db.scalar(select(func.count()).select_from(InventoryItem))
            resolved = executor.call(
                "catalog.resolve",
                {"kind": "purchasable", "names": ["番茄"]},
            )
            self.assertEqual(resolved["results"][0]["status"], "exact")
            self.assertEqual(resolved["results"][0]["candidates"][0]["id"], "ingredient-tomato")
            self.assertEqual(db.scalar(select(func.count()).select_from(InventoryItem)), before_count)

            with self.assertRaises(KeyError):
                executor.call(
                    "inventory.preview_intake_candidates",
                    {
                        "items": [
                            {
                                "ingredientId": "ingredient-tomato",
                                "quantity": "2",
                                "unit": "个",
                            }
                        ],
                        "unresolvedLabels": [],
                    },
                )

    def test_inventory_intake_missing_ingredient_state_preserves_resolved_candidates(self) -> None:
        from app.ai.skills.state_schemas import validate_continuation_state

        state = validate_continuation_state(
            "inventory_missing_ingredient.v1",
            {
                "currentLabel": "紫苏",
                "pendingLabels": ["香菜"],
                "resolvedItems": [
                    {
                        "ingredientId": "ingredient-tomato",
                        "quantity": "2",
                        "unit": "个",
                    }
                ],
            },
        )

        self.assertEqual(state["currentLabel"], "紫苏")
        self.assertEqual(state["resolvedItems"][0]["ingredientId"], "ingredient-tomato")

    def test_inventory_backed_meal_idea_card_uses_only_real_ingredient_ids(self) -> None:
        with self.SessionLocal() as db:
            executor = self._inventory_intake_executor(db)
            food = db.get(Food, "food-tomato")
            assert food is not None
            db.delete(food)
            db.flush()
            self.assertEqual(executor.call("food.search", {"limit": 24})["count"], 0)
            self.assertEqual(executor.call("recipe.search", {"limit": 24})["count"], 0)

            result = executor.call(
                "meal_plan.propose_from_inventory",
                {
                    "title": "番茄清汤",
                    "ingredientIds": ["ingredient-tomato", "ingredient-tomato"],
                    "reason": "现有番茄库存可以先做一道清爽汤品",
                    "preparationSummary": "番茄切块后煮出汤汁。",
                },
            )

            card = result["card"]
            self.assertEqual(card["type"], "meal_idea_proposal")
            self.assertEqual(card["data"]["ingredientIds"], ["ingredient-tomato"])
            self.assertNotIn("foodId", card["data"])
            self.assertNotIn("recipeId", card["data"])
            self.assertTrue(card["data"]["ingredients"][0]["available"])
            from app.ai.workflows.result_cards import validate_result_cards

            self.assertEqual(validate_result_cards([card])[0]["type"], "meal_idea_proposal")
            with self.assertRaisesRegex(Exception, "extra_forbidden|Extra inputs"):
                validate_result_cards(
                    [
                        {
                            **card,
                            "data": {**card["data"], "recipeId": "recipe-made-up"},
                        }
                    ]
                )

    def test_inventory_backed_meal_idea_rejects_when_library_search_found_candidates(self) -> None:
        with self.SessionLocal() as db:
            executor = self._inventory_intake_executor(db)
            self.assertGreater(executor.call("food.search", {"limit": 24})["count"], 0)
            self.assertEqual(executor.call("recipe.search", {"limit": 24})["count"], 0)

            with self.assertRaisesRegex(ValueError, "library_candidates_available"):
                executor.call(
                    "meal_plan.propose_from_inventory",
                    {
                        "title": "番茄清汤",
                        "ingredientIds": ["ingredient-tomato"],
                        "reason": "使用现有库存",
                    },
                )

    def test_inventory_backed_meal_idea_rejects_failed_library_search_results(self) -> None:
        with self.SessionLocal() as db:
            executor = self._inventory_intake_executor(db)
            executor.results.extend(
                [
                    ToolResult(
                        name=name,
                        input={"limit": 24},
                        permission="read",
                        side_effect="read",
                        output={},
                        status="failed",
                        error="search_failed",
                    )
                    for name in ("food.search", "recipe.search")
                ]
            )

            with self.assertRaisesRegex(ValueError, "library_search_required"):
                executor.call(
                    "meal_plan.propose_from_inventory",
                    {
                        "title": "番茄清汤",
                        "ingredientIds": ["ingredient-tomato"],
                        "reason": "使用现有库存",
                    },
                )

    def test_inventory_backed_meal_idea_rejects_unknown_ingredient_id(self) -> None:
        with self.SessionLocal() as db:
            executor = self._inventory_intake_executor(db)

            with self.assertRaisesRegex(ValueError, "ingredient_not_found"):
                executor.call(
                    "meal_plan.propose_from_inventory",
                    {
                        "title": "不存在的菜",
                        "ingredientIds": ["ingredient-secret"],
                        "reason": "不应跨家庭读取",
                    },
                )

    def test_inventory_backed_meal_idea_rejects_when_no_selected_ingredient_is_available(self) -> None:
        with self.SessionLocal() as db:
            food = db.get(Food, "food-tomato")
            assert food is not None
            db.delete(food)
            inventory_item = db.get(InventoryItem, "inventory-tomato")
            assert inventory_item is not None
            inventory_item.consumed_quantity = inventory_item.quantity
            db.flush()
            executor = self._inventory_intake_executor(db)
            self.assertEqual(executor.call("food.search", {"limit": 24})["count"], 0)
            self.assertEqual(executor.call("recipe.search", {"limit": 24})["count"], 0)

            with self.assertRaisesRegex(ValueError, "inventory_not_available"):
                executor.call(
                    "meal_plan.propose_from_inventory",
                    {
                        "title": "番茄清汤",
                        "ingredientIds": ["ingredient-tomato"],
                        "reason": "尝试使用当前库存",
                    },
                )

    def test_meal_plan_prefers_real_library_candidate_over_inventory_idea(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "今晚吃什么？", "quick_task": "today_recommendation"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, response.json()["run"]["id"])
            assert run is not None
            tool_names = [item["name"] for item in run.tool_calls]
        self.assertIn("food.search", tool_names)
        self.assertIn("recipe.search", tool_names)
        self.assertIn("meal_plan.recommend_today", tool_names)
        self.assertNotIn("meal_plan.propose_from_inventory", tool_names)

    def test_product_loop_subjects_reject_tampered_shapes(self) -> None:
        from app.schemas.ai import AISubjectIn

        valid = AISubjectIn.model_validate(
            {
                "source": "meal_idea_proposal",
                "ingredient_ids": ["ingredient-tomato"],
                "extra": {
                    "mealIdea": {
                        "schemaVersion": "meal_idea_subject.v1",
                        "title": "番茄清汤",
                        "ingredientIds": ["ingredient-tomato"],
                        "reason": "使用当前库存",
                        "preparationSummary": "煮汤",
                    }
                },
            }
        )
        self.assertEqual(valid.extra["mealIdea"]["ingredientIds"], ["ingredient-tomato"])

        with self.assertRaisesRegex(Exception, "ingredient_ids must match"):
            AISubjectIn.model_validate(
                {
                    "source": "meal_idea_proposal",
                    "ingredient_ids": ["ingredient-secret"],
                    "extra": {
                        "mealIdea": {
                            "schemaVersion": "meal_idea_subject.v1",
                            "title": "番茄清汤",
                            "ingredientIds": ["ingredient-tomato"],
                            "reason": "使用当前库存",
                        }
                    },
                }
            )

    def test_inventory_intake_candidate_subject_is_rejected_at_api_boundary(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={
                "message": "把选中的采购项加入库存",
                "subject": {
                    "source": "inventory_intake_candidates",
                    "extra": {
                        "intakeCandidates": [
                            {
                                "ingredientId": "ingredient-tomato",
                                "quantity": "1",
                                "unit": "个",
                            }
                        ],
                        "unresolvedLabels": [],
                    },
                },
            },
        )
        self.assertIn(response.status_code, {400, 422}, response.text)
        detail = str(response.json().get("detail") or response.text)
        self.assertTrue(
            "已下线" in detail or "统一入库" in detail or "inventory_intake" in detail,
            detail,
        )

    def test_inventory_intake_candidate_subject_schema_is_rejected(self) -> None:
        from app.schemas.ai import AISubjectIn
        from pydantic import ValidationError

        with self.assertRaises((ValidationError, ValueError)):
            AISubjectIn.model_validate(
                {
                    "source": "inventory_intake_candidates",
                    "extra": {
                        "intakeCandidates": [{"ingredientId": "ingredient-tomato"}],
                        "unresolvedLabels": [],
                    },
                }
            )

    @staticmethod
    def _meal_log_stock_payload(food: Food, *, quantity: str = "1", unit: str = "份") -> dict:
        return {
            "draftType": "meal_log",
            "schemaVersion": "meal_log_operation.v1",
            "action": "create",
            "payload": {
                "date": date.today().isoformat(),
                "mealType": "dinner",
                "participantUserIds": [],
                "foods": [
                    {
                        "foodId": food.id,
                        "name": food.name,
                        "servings": 1,
                        "note": "",
                        "deductStock": True,
                        "stockQuantity": quantity,
                        "stockUnit": unit,
                    }
                ],
                "notes": "AI 餐食记录",
                "mood": "",
                "mediaIds": [],
            },
        }

    def test_approved_meal_log_can_consume_ready_food_stock(self) -> None:
        from app.services.food_inventory import load_food_stock_summary

        with self.SessionLocal() as db:
            food = Food(
                id="food-meal-stock-ready",
                family_id=self.family.id,
                name="即食鸡胸",
                type=FoodType.READY_MADE,
                category="即食",
                flavor_tags=[],
                scene_tags=["晚餐"],
                suitable_meal_types=["dinner"],
                scene="晚餐",
                notes="",
                routine_note="",
                default_unit="份",
                default_storage="冷藏",
                favorite=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(food)
            db.flush()
            db.add(
                InventoryItem(
                    id="inv-meal-stock-ready",
                    family_id=self.family.id,
                    target_type="food",
                    ingredient_id=None,
                    food_id=food.id,
                    quantity=Decimal("3"),
                    consumed_quantity=Decimal("0"),
                    disposed_quantity=Decimal("0"),
                    unit="份",
                    entered_quantity=Decimal("3"),
                    entered_unit="份",
                    status=InventoryStatus.FRESH,
                    purchase_date=date.today(),
                    storage_location="冷藏",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            db.flush()
            service, draft, approval = self._create_ai_approval_for_test(
                db,
                draft_type="meal_log",
                payload=self._meal_log_stock_payload(food),
                suffix="meal-stock-success",
            )
            self.assertEqual(
                draft.payload["payload"]["foods"][0],
                {
                    "foodId": food.id,
                    "name": food.name,
                    "foodType": "readyMade",
                    "servings": 1.0,
                    "note": "",
                    "rating": None,
                    "deductStock": True,
                    "stockQuantity": "1",
                    "stockUnit": "份",
                    "stockCurrentQuantity": "3",
                    "stockAfterQuantity": "2",
                },
            )

            result = self._approve_ai_approval_for_test(service, draft=draft, approval=approval)

            self.assertEqual(result["operation"]["status"], "completed")
            db.refresh(food)
            self.assertEqual(
                load_food_stock_summary(db, family_id=self.family.id, food=food, today=date.today()).total_quantity,
                Decimal("2"),
            )
            self.assertEqual(db.scalar(select(func.count()).select_from(MealLog)), 1)

    def test_ready_food_in_meal_log_does_not_consume_stock_by_default(self) -> None:
        from app.services.food_inventory import load_food_stock_summary

        with self.SessionLocal() as db:
            food = Food(
                id="food-meal-stock-default-off",
                family_id=self.family.id,
                name="常温牛奶",
                type=FoodType.PACKAGED,
                category="乳品",
                flavor_tags=[],
                scene_tags=["早餐"],
                suitable_meal_types=["breakfast"],
                scene="早餐",
                notes="",
                routine_note="",
                default_unit="盒",
                default_storage="常温",
                favorite=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(food)
            db.flush()
            db.add(
                InventoryItem(
                    id="inv-meal-stock-default-off",
                    family_id=self.family.id,
                    target_type="food",
                    ingredient_id=None,
                    food_id=food.id,
                    quantity=Decimal("6"),
                    consumed_quantity=Decimal("0"),
                    disposed_quantity=Decimal("0"),
                    unit="盒",
                    entered_quantity=Decimal("6"),
                    entered_unit="盒",
                    status=InventoryStatus.FRESH,
                    purchase_date=date.today(),
                    storage_location="常温",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            db.flush()
            payload = self._meal_log_stock_payload(food, unit="盒")
            payload["payload"]["foods"][0].pop("deductStock")
            payload["payload"]["foods"][0].pop("stockQuantity")
            payload["payload"]["foods"][0].pop("stockUnit")
            service, draft, approval = self._create_ai_approval_for_test(
                db,
                draft_type="meal_log",
                payload=payload,
                suffix="meal-stock-default-off",
            )

            result = self._approve_ai_approval_for_test(service, draft=draft, approval=approval)

            self.assertEqual(result["operation"]["status"], "completed")
            db.refresh(food)
            self.assertEqual(
                load_food_stock_summary(db, family_id=self.family.id, food=food, today=date.today()).total_quantity,
                Decimal("6"),
            )
            self.assertFalse(draft.payload["payload"]["foods"][0]["deductStock"])

    def test_meal_log_rejects_ready_food_stock_unit_mismatch(self) -> None:
        with self.SessionLocal() as db:
            food = Food(
                id="food-meal-stock-unit",
                family_id=self.family.id,
                name="速食燕麦杯",
                type=FoodType.INSTANT,
                category="早餐",
                flavor_tags=[],
                scene_tags=["早餐"],
                suitable_meal_types=["breakfast"],
                scene="早餐",
                notes="",
                routine_note="",
                default_unit="杯",
                default_storage="常温",
                favorite=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(food)
            db.flush()
            db.add(
                InventoryItem(
                    id="inv-meal-stock-unit",
                    family_id=self.family.id,
                    target_type="food",
                    ingredient_id=None,
                    food_id=food.id,
                    quantity=Decimal("2"),
                    consumed_quantity=Decimal("0"),
                    disposed_quantity=Decimal("0"),
                    unit="杯",
                    entered_quantity=Decimal("2"),
                    entered_unit="杯",
                    status=InventoryStatus.FRESH,
                    purchase_date=date.today(),
                    storage_location="常温",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            db.flush()

            with self.assertRaisesRegex(ValueError, "当前库存单位是 杯"):
                self._create_ai_approval_for_test(
                    db,
                    draft_type="meal_log",
                    payload=self._meal_log_stock_payload(food, unit="份"),
                    suffix="meal-stock-unit",
                )

    def test_meal_log_rejects_stock_deduction_for_recipe_food(self) -> None:
        with self.SessionLocal() as db:
            food = db.get(Food, "food-tomato")
            assert food is not None

            with self.assertRaisesRegex(ValueError, "只有成品、速食或包装食品"):
                self._create_ai_approval_for_test(
                    db,
                    draft_type="meal_log",
                    payload=self._meal_log_stock_payload(food),
                    suffix="meal-stock-recipe-food",
                )

    def test_meal_log_and_ready_food_deduction_roll_back_together(self) -> None:
        from app.services.food_inventory import load_food_stock_summary

        with self.SessionLocal() as db:
            food = Food(
                id="food-meal-stock-race",
                family_id=self.family.id,
                name="盒装酸奶",
                type=FoodType.READY_MADE,
                category="乳品",
                flavor_tags=[],
                scene_tags=["早餐"],
                suitable_meal_types=["breakfast"],
                scene="早餐",
                notes="",
                routine_note="",
                default_unit="盒",
                default_storage="冷藏",
                favorite=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(food)
            db.flush()
            batch = InventoryItem(
                id="inv-meal-stock-race",
                family_id=self.family.id,
                target_type="food",
                ingredient_id=None,
                food_id=food.id,
                quantity=Decimal("3"),
                consumed_quantity=Decimal("0"),
                disposed_quantity=Decimal("0"),
                unit="盒",
                entered_quantity=Decimal("3"),
                entered_unit="盒",
                status=InventoryStatus.FRESH,
                purchase_date=date.today(),
                storage_location="冷藏",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(batch)
            db.flush()
            service, draft, approval = self._create_ai_approval_for_test(
                db,
                draft_type="meal_log",
                payload=self._meal_log_stock_payload(food, unit="盒"),
                suffix="meal-stock-rollback",
            )
            batch.consumed_quantity = Decimal("3")
            db.flush()

            result = self._approve_ai_approval_for_test(service, draft=draft, approval=approval)

            self.assertEqual(result["operation"]["status"], "failed")
            self.assertEqual(db.scalar(select(func.count()).select_from(MealLog)), 0)
            db.refresh(food)
            self.assertEqual(
                load_food_stock_summary(db, family_id=self.family.id, food=food, today=date.today()).total_quantity,
                Decimal("0"),
            )
            self.assertEqual(result["draft"]["status"], "execution_failed")
            self.assertEqual(result["operation"]["error_code"], "draft_commit_validation_failed")
            self.assertEqual(result["operation"]["error_message"], "当前最多只能处理 0盒")
            self.assertEqual(result["approval"]["status"], "approved")
            self.assertFalse(result["approval"]["approval_type"].endswith(".retry"))

    def test_recipe_shortage_card_preserves_quantitative_and_presence_ids(self) -> None:
        from app.ai.tools.catalog.recipe import recipe_preview_cook
        from app.ai.workflows.compact_context import compact_artifacts

        with self.SessionLocal() as db:
            herb = Ingredient(
                id="ingredient-presence-herb",
                family_id=self.family.id,
                name="香菜",
                category="调味",
                default_unit="份",
                unit_conversions=[],
                quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                notes="",
            )
            recipe = Recipe(
                id="recipe-shortage-shopping",
                family_id=self.family.id,
                title="番茄香菜汤",
                servings=2,
                prep_minutes=15,
                difficulty=Difficulty.EASY,
                tips="",
                scene_tags=["家常菜"],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([herb, recipe])
            db.flush()
            db.add_all(
                [
                    RecipeIngredient(
                        id="recipe-shortage-tomato",
                        recipe_id=recipe.id,
                        ingredient_id="ingredient-tomato",
                        ingredient_name="番茄",
                        quantity=Decimal("5"),
                        unit="个",
                        note="",
                        sort_order=0,
                    ),
                    RecipeIngredient(
                        id="recipe-shortage-herb",
                        recipe_id=recipe.id,
                        ingredient_id=herb.id,
                        ingredient_name=herb.name,
                        quantity=Decimal("1"),
                        unit="份",
                        note="少许",
                        sort_order=1,
                    ),
                ]
            )
            db.flush()
            result = recipe_preview_cook(
                ToolContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=None,
                    run_id="run-recipe-shortage",
                ),
                {"recipeId": recipe.id, "servings": 2},
            )

        card = result["card"]
        self.assertEqual(card["type"], "recipe_shortage")
        continuation = card["data"]["continuation"]
        self.assertEqual(continuation["stateSchema"], "recipe_shortage_to_shopping.v1")
        self.assertEqual(continuation["nextSkillKey"], "shopping_list")
        self.assertEqual(continuation["state"]["recipeId"], recipe.id)
        shortages = continuation["state"]["shortages"]
        self.assertEqual(
            {row["ingredientId"] for row in shortages},
            {"ingredient-tomato", herb.id},
        )
        tomato = next(row for row in shortages if row["ingredientId"] == "ingredient-tomato")
        self.assertEqual(tomato["shortageType"], "quantity")
        self.assertEqual(tomato["quantity"], "2")
        self.assertEqual(tomato["unit"], "个")
        presence = next(row for row in shortages if row["ingredientId"] == herb.id)
        self.assertEqual(presence["shortageType"], "presence")
        self.assertNotIn("quantity", presence)
        self.assertNotIn("unit", presence)

        compacted = compact_artifacts(
            [
                {
                    "id": card["id"],
                    "type": card["type"],
                    "kind": "result_card",
                    "status": "proposed",
                    "payload": card["data"],
                }
            ]
        )[0]
        compact_continuation = compacted["payload"]["continuation"]
        self.assertEqual(compact_continuation["stateSchema"], "recipe_shortage_to_shopping.v1")
        self.assertEqual(compact_continuation["state"], continuation["state"])

    def test_recipe_shortage_normal_turn_creates_shopping_only_after_approval(self) -> None:
        with self.SessionLocal() as db:
            herb = Ingredient(
                id="ingredient-e2e-presence-herb",
                family_id=self.family.id,
                name="香菜",
                category="调味",
                default_unit="份",
                unit_conversions=[],
                quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                default_storage="冷藏",
                default_expiry_mode=IngredientExpiryMode.NONE,
                notes="",
            )
            recipe = Recipe(
                id="recipe-e2e-shortage-shopping",
                family_id=self.family.id,
                title="番茄香菜汤",
                servings=2,
                prep_minutes=15,
                difficulty=Difficulty.EASY,
                tips="",
                scene_tags=["家常菜"],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([herb, recipe])
            db.flush()
            db.add_all(
                [
                    RecipeIngredient(
                        id="recipe-e2e-shortage-tomato",
                        recipe_id=recipe.id,
                        ingredient_id="ingredient-tomato",
                        ingredient_name="番茄",
                        quantity=Decimal("5"),
                        unit="个",
                        note="",
                        sort_order=0,
                    ),
                    RecipeIngredient(
                        id="recipe-e2e-shortage-herb",
                        recipe_id=recipe.id,
                        ingredient_id=herb.id,
                        ingredient_name=herb.name,
                        quantity=Decimal("1"),
                        unit="份",
                        note="少许",
                        sort_order=1,
                    ),
                ]
            )
            db.commit()
            provider = RecipeShortageShoppingProvider(recipe_id=recipe.id)

        with patch_ai_workspace_provider(provider):
            preview_response = self.client.post(
                "/api/ai/chat",
                json={"message": "预览番茄香菜汤够不够做"},
            )
            self.assertEqual(preview_response.status_code, 200, preview_response.text)
            preview_data = preview_response.json()
            self.assertEqual(
                [card["type"] for card in preview_data["included"]["result_cards"]],
                ["recipe_shortage"],
            )
            shopping_response = self.client.post(
                "/api/ai/chat",
                json={
                    "message": "把缺少的食材加入购物清单",
                    "conversation_id": preview_data["conversation_id"],
                },
            )
            self.assertEqual(shopping_response.status_code, 200, shopping_response.text)
            shopping_data = shopping_response.json()
            approval = shopping_data["included"]["approvals"][0]

            with self.SessionLocal() as db:
                self.assertEqual(db.scalar(select(func.count()).select_from(ShoppingListItem)), 0)
                self.assertEqual(db.scalar(select(func.count()).select_from(RecipeCookLog)), 0)
                inventory = db.get(InventoryItem, "inventory-tomato")
                assert inventory is not None
                self.assertEqual(inventory.consumed_quantity, Decimal("0"))

            with self.client.stream(
                "POST",
                f"/api/ai/conversations/{shopping_data['conversation_id']}/approvals/{approval['id']}/decision/stream",
                json={
                    "decision": "approved",
                    "draft_version": approval["draft_version"],
                    "values": approval["initial_values"],
                },
            ) as stream_response:
                self.assertEqual(stream_response.status_code, 200)
                "".join(stream_response.iter_text())

        self.assertEqual(provider.calls, 3)
        self.assertEqual(
            set(provider.read_ingredient_ids),
            {"ingredient-tomato", herb.id},
        )
        with self.SessionLocal() as db:
            shopping_items = list(db.scalars(select(ShoppingListItem).order_by(ShoppingListItem.title)))
            self.assertEqual(len(shopping_items), 2)
            presence = next(item for item in shopping_items if item.ingredient_id == herb.id)
            self.assertEqual(
                presence.quantity_mode,
                IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
            )
            self.assertEqual(presence.display_label, "需要补充")
            self.assertEqual(db.scalar(select(func.count()).select_from(RecipeCookLog)), 0)
            inventory = db.get(InventoryItem, "inventory-tomato")
            assert inventory is not None
            self.assertEqual(inventory.consumed_quantity, Decimal("0"))

    def test_old_shopping_to_stock_builders_are_removed(self) -> None:
        import app.ai.workflows.orchestrator.product_continuations as product_continuations

        self.assertFalse(hasattr(product_continuations, "build_shopping_to_stock_continuation"))
        self.assertFalse(hasattr(product_continuations, "build_shopping_to_stock_continuation_from_decision"))
        self.assertFalse(
            any(
                name.startswith("shopping_to_stock")
                for name in dir(product_continuations)
            )
        )

    def test_approval_handler_does_not_build_shopping_to_stock_continuation(self) -> None:
        from app.ai.workflows.orchestrator.profiles import (
            MAIN_WORKSPACE_PROFILE,
            OrchestratorBudgetConfig,
        )

        with self.SessionLocal() as db:
            item = ShoppingListItem(
                id="shopping-handler-done",
                family_id=self.family.id,
                ingredient_id="ingredient-tomato",
                title="番茄",
                quantity=Decimal("2"),
                unit="盒",
                reason="",
                done=True,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(item)
            db.flush()
            runner = WorkspaceHarnessRunner(
                AIApplicationService(db, provider=FakeChatProvider())
            )
            state = {
                "run_id": "run-shopping-stock",
                "family_id": self.family.id,
                "orchestrator_profile": {
                    "capabilityPolicy": MAIN_WORKSPACE_PROFILE.capability_policy.to_state(),
                    "budgetConfig": OrchestratorBudgetConfig().to_state(),
                },
                "injected_skill_keys": ["shopping_list"],
                "injection_history": [],
            }
            decision = {
                "approval": {"id": "approval-handler-stock", "decision": "approved"},
                "draft": {
                    "draft_type": "shopping_list",
                    "payload": {
                        "operations": [
                            {
                                "action": "set_done",
                                "targetId": item.id,
                                "payload": {"done": True},
                            }
                        ]
                    },
                },
                "operation": {
                    "status": "completed",
                    "business_entity_ids": [item.id],
                },
            }

            artifact = runner.approval_resume_handler._consume_resume_artifact(
                state=state,
                serialized=decision,
            )

        self.assertIsNone(artifact)

    def test_shopping_draft_rejects_completing_multiple_stock_targets_at_once(self) -> None:
        with self.SessionLocal() as db:
            first = ShoppingListItem(
                id="shopping-batch-done-first",
                family_id=self.family.id,
                ingredient_id="ingredient-tomato",
                title="番茄",
                quantity=Decimal("2"),
                unit="个",
                reason="",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            second = ShoppingListItem(
                id="shopping-batch-done-second",
                family_id=self.family.id,
                ingredient_id="ingredient-tomato",
                title="备用番茄",
                quantity=Decimal("1"),
                unit="盒",
                reason="",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([first, second])
            db.flush()
            executor = self._inventory_intake_executor(db)

            bad_payload = {
                "draft": {
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "action": "set_done",
                            "targetId": item.id,
                            "expectedRowVersion": int(item.row_version),
                            "payload": {"done": True},
                        }
                        for item in (first, second)
                    ],
                }
            }
            # Catalog-bound set_done(done=True) is rejected pointing to inventory_analysis
            # (pure free-text daily goods are allowed through the schema).
            with self.assertRaisesRegex(ValueError, "inventory_analysis"):
                executor.call("shopping.create_draft", bad_payload)
            # ...and the handler itself keeps defense-in-depth rejection pointing to inventory_analysis.
            from app.ai.tools.catalog.shopping import shopping_list_create_draft

            with self.assertRaisesRegex(ValueError, "inventory_analysis"):
                shopping_list_create_draft(executor.context, bad_payload)

    def test_new_shopping_completion_rejects_legacy_two_approval_provider(self) -> None:
        with self.SessionLocal() as db:
            item = ShoppingListItem(
                id="shopping-e2e-stock",
                family_id=self.family.id,
                ingredient_id="ingredient-tomato",
                title="番茄",
                quantity=Decimal("2"),
                unit="个",
                reason="晚餐",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(item)
            db.commit()
            provider = ShoppingStockContinuationProvider(
                item_id=item.id,
                expected_row_version=int(item.row_version),
            )

        with patch_ai_workspace_provider(provider):
            response = self.client.post(
                "/api/ai/chat",
                json={"message": "番茄买到了，标记完成后准备入库"},
            )
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            self.assertEqual(data["included"]["approvals"], [])
            self.assertEqual(data["run"]["status"], "failed")
            with self.SessionLocal() as db:
                unchanged = db.get(ShoppingListItem, item.id)
                assert unchanged is not None
                self.assertFalse(unchanged.done)

    def test_new_food_completion_rejects_legacy_two_approval_provider(self) -> None:
        from app.services.food_inventory import load_food_stock_summary

        with self.SessionLocal() as db:
            food = Food(
                id="food-shopping-e2e-milk",
                family_id=self.family.id,
                name="盒装牛奶",
                type=FoodType.READY_MADE,
                category="饮品",
                flavor_tags=[],
                scene_tags=["早餐"],
                suitable_meal_types=["breakfast"],
                scene="早餐",
                notes="",
                routine_note="",
                default_unit="盒",
                default_storage="冷藏",
                favorite=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            item = ShoppingListItem(
                id="shopping-e2e-food-stock",
                family_id=self.family.id,
                food_id=food.id,
                title=food.name,
                quantity=Decimal("3"),
                unit="盒",
                reason="早餐",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([food, item])
            db.flush()
            db.add(
                InventoryItem(
                    id="inv-shopping-e2e-milk",
                    family_id=self.family.id,
                    target_type="food",
                    ingredient_id=None,
                    food_id=food.id,
                    quantity=Decimal("1"),
                    consumed_quantity=Decimal("0"),
                    disposed_quantity=Decimal("0"),
                    unit="盒",
                    entered_quantity=Decimal("1"),
                    entered_unit="盒",
                    status=InventoryStatus.FRESH,
                    purchase_date=date.today(),
                    storage_location="冷藏",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            db.commit()
            provider = ShoppingFoodStockContinuationProvider(
                item_id=item.id,
                expected_row_version=int(item.row_version),
            )

        with patch_ai_workspace_provider(provider):
            response = self.client.post(
                "/api/ai/chat",
                json={"message": "牛奶买到了，标记完成后准备入库"},
            )
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            self.assertEqual(data["included"]["approvals"], [])
            self.assertEqual(data["run"]["status"], "failed")
            with self.SessionLocal() as db:
                unchanged_item = db.get(ShoppingListItem, item.id)
                unchanged_food = db.get(Food, food.id)
                assert unchanged_item is not None and unchanged_food is not None
                self.assertFalse(unchanged_item.done)
                self.assertEqual(
                    load_food_stock_summary(db, family_id=self.family.id, food=unchanged_food, today=date.today()).total_quantity,
                    Decimal("1"),
                )
