from __future__ import annotations

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from sqlalchemy import func, select

from ._support import *

from app.services.ai_contracts.draft_contracts import (
    AI_DRAFT_CONTRACTS_HEADER,
    ClientContractUpgradeRequired,
    DraftContractCapabilities,
    RECIPE_COOK_V2,
    accepted_recipe_cook_versions,
    generated_recipe_cook_version,
    parse_draft_contract_capabilities,
    recipe_cook_contracts_probe,
    select_recipe_cook_generation_version,
)
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.food import food_profile_create_draft
from app.ai.tools.catalog.meal_log import meal_log_create_draft
from app.ai.tools.catalog.meal_plan import meal_plan_create_draft
from app.ai.tools.catalog.shopping import shopping_list_create_draft
from app.ai.tools.catalog.recipe import recipe_create_cook_draft
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_contracts.errors import ApprovalRequired
from app.services.ai_contracts.draft_validation import normalize_recipe_cook_draft
from app.ai.workflows.orchestrator.draft_capture import capture_draft_output
from app.core.enums import Difficulty, FoodType, MealType
from app.models.domain import (
    AIOperation,
    Food,
    FoodPlanItem,
    InventoryItem,
    MealLog,
    Recipe,
    RecipeCookLog,
    RecipeIngredient,
)
from app.services.ai_operations.executor import (
    derive_child_operation_idempotency_key,
    execute_ai_operation_draft,
)
from app.services.ai_operations.recipe_cook import execute_recipe_cook_draft
from app.services.ai_operations.drafts import normalize_ai_draft_payload


class AIDraftContractsTestCase(AIAgentInfraTestCase):
    def _assert_intent_evidence_survives_selected_tool_capture(
        self,
        *,
        tool_name: str,
        handler,
        draft_payload: dict,
        suffix: str,
    ) -> None:
        evidence = {
            "intentClarity": "explicit_incomplete",
            "sourceQuotes": [{"fields": ["action"], "text": "请生成这份草稿"}],
            "resolutionSources": [],
            "ambiguityCodes": ["critical_value_missing"],
            "defaultedFields": [],
        }
        tool_payload = {"draft": dict(draft_payload), "intentEvidence": evidence}
        with self.SessionLocal() as db:
            conversation = AIConversation(
                id=f"conversation-evidence-{suffix}",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.PRIVATE,
                prompt="请生成这份草稿",
                response="",
                context={"workspace": True},
                title="证据测试",
                summary="",
                status="active",
                created_by=self.user.id,
            )
            message = AIMessage(
                id=f"message-evidence-{suffix}",
                family_id=self.family.id,
                conversation_id=conversation.id,
                role="assistant",
                content="",
                content_type="parts",
                parts=[],
                status="running",
                created_by=self.user.id,
            )
            db.add_all([conversation, message])
            db.flush()
            context = ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conversation.id,
                run_id=f"run-evidence-{suffix}",
            )
            output = handler(context, tool_payload)
            self.assertNotIn("intentEvidence", output["draft"])

            class InjectionManager:
                @staticmethod
                def draft_type_from_tool_output(_tool_name, draft, _active_skill_keys):
                    return str(draft["draftType"])

            state = SimpleNamespace(
                active_skill_keys=[],
                draft_created_this_call=False,
                draft_input_keys_this_call=set(),
                published_drafts_by_key={},
                draft_outputs=[],
            )
            service = AIApplicationService(db, provider=FakeChatProvider())

            def publish(record):
                draft, approval = service._create_draft_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    run_id=None,
                    draft_payload=record,
                )
                return {"draft_id": draft.id, "approval_id": approval.id}

            with self.assertRaises(ApprovalRequired):
                capture_draft_output(
                    state=state,
                    injection_manager=InjectionManager(),
                    tool_name=tool_name,
                    tool_payload=tool_payload,
                    output=output,
                    continuation={},
                    progressive_draft_publisher=publish,
                    current_message="请生成这份草稿",
                    family_id=self.family.id,
                    trusted_resolution_sources={},
                )

            stored = db.get(AITaskDraft, state.draft_outputs[0]["draft_id"])
            assert stored is not None
            self.assertEqual(stored.intent_clarity, "explicit_incomplete")
            self.assertEqual(stored.intent_evidence_json["normalized_evidence"], evidence)
            self.assertEqual(stored.intent_evidence_json["verified_fields"], [])
            self.assertEqual(stored.intent_evidence_json["verified_values"], {})
            self.assertIn("ambiguity_present", stored.intent_evidence_json["reason_codes"])
            self.assertNotIn("intentEvidence", stored.payload)

    def test_food_draft_intent_evidence_is_separate_from_business_payload(self) -> None:
        with self.SessionLocal() as db:
            food = db.get(Food, "food-tomato")
            assert food is not None
            expected_row_version = int(food.row_version)
        self._assert_intent_evidence_survives_selected_tool_capture(
            tool_name="food_profile.create_draft",
            handler=food_profile_create_draft,
            suffix="food",
            draft_payload={
                "draftType": "food_profile",
                "schemaVersion": "food_profile_operation.v1",
                "action": "set_favorite",
                "targetId": "food-tomato",
                "expectedRowVersion": expected_row_version,
                "payload": {"favorite": True},
            },
        )

    def test_meal_log_draft_intent_evidence_is_separate_from_business_payload(self) -> None:
        self._assert_intent_evidence_survives_selected_tool_capture(
            tool_name="meal_log.create_draft",
            handler=meal_log_create_draft,
            suffix="meal-log",
            draft_payload={
                "draftType": "meal_log",
                "schemaVersion": "meal_log_operation.v1",
                "action": "create",
                "payload": {
                    "date": date.today().isoformat(),
                    "mealType": "dinner",
                    "foods": [{"foodId": "food-tomato", "name": "任意", "servings": 1, "note": ""}],
                    "notes": "",
                },
            },
        )

    def test_meal_plan_draft_intent_evidence_is_separate_from_business_payload(self) -> None:
        self._assert_intent_evidence_survives_selected_tool_capture(
            tool_name="meal_plan.create_draft",
            handler=meal_plan_create_draft,
            suffix="meal-plan",
            draft_payload={
                "draftType": "meal_plan",
                "schemaVersion": "meal_plan_operation.v1",
                "operations": [
                    {
                        "operationId": "op-contract-plan-1",
                        "action": "create",
                        "payload": {
                            "date": date.today().isoformat(),
                            "mealType": "dinner",
                            "title": "任意",
                            "foodId": "food-tomato",
                        },
                    }
                ],
            },
        )

    def test_shopping_draft_intent_evidence_is_separate_from_business_payload(self) -> None:
        self._assert_intent_evidence_survives_selected_tool_capture(
            tool_name="shopping.create_draft",
            handler=shopping_list_create_draft,
            suffix="shopping",
            draft_payload={
                "draftType": "shopping_list",
                "schemaVersion": "shopping_list_operation.v1",
                "operations": [
                    {
                        "operationId": "op-contract-shop-1",
                        "action": "create",
                        "payload": {
                            "title": "任意",
                            "ingredient_id": "ingredient-tomato",
                            "quantity": 1,
                            "unit": "个",
                        },
                    }
                ],
            },
        )

    def test_accepts_and_generates_v2_only(self) -> None:
        self.assertEqual(
            accepted_recipe_cook_versions(),
            {"recipe_cook_operation.v2"},
        )
        self.assertEqual(generated_recipe_cook_version(), "recipe_cook_operation.v2")

    def test_deployment_gate_matrix_probe(self) -> None:
        """Probe: accepted={v2}, generated=v2, projection version present."""
        probe = recipe_cook_contracts_probe()
        self.assertEqual(
            set(probe["accepted_versions"]),
            {"recipe_cook_operation.v2"},
        )
        self.assertEqual(probe["generated_version"], "recipe_cook_operation.v2")
        self.assertEqual(probe["projection_version"], 1)

    def test_capability_parser_accepts_known_tokens_only(self) -> None:
        capabilities = parse_draft_contract_capabilities(
            " recipe_cook_operation.v2,unknown.v9,recipe_cook_operation.v1 "
        )
        # Retired v1 token and unknown tokens are ignored; only v2 is recognized.
        self.assertEqual(
            capabilities.values,
            frozenset({"recipe_cook_operation.v2"}),
        )
        self.assertEqual(
            capabilities.recipe_cook_versions,
            frozenset({"recipe_cook_operation.v2"}),
        )
        self.assertEqual(parse_draft_contract_capabilities(None).values, frozenset())
        self.assertEqual(parse_draft_contract_capabilities("").values, frozenset())

    def test_select_recipe_cook_generation_version_rejects_v1_generation(self) -> None:
        empty = DraftContractCapabilities(values=frozenset())
        capable = DraftContractCapabilities(values=frozenset({RECIPE_COOK_V2}))
        with self.assertRaises(ClientContractUpgradeRequired):
            select_recipe_cook_generation_version(empty, generated_version="recipe_cook_operation.v1")
        with self.assertRaises(ClientContractUpgradeRequired):
            select_recipe_cook_generation_version(capable, generated_version="recipe_cook_operation.v1")

    def test_select_recipe_cook_generation_version_requires_v2_capability(self) -> None:
        empty = DraftContractCapabilities(values=frozenset())
        with self.assertRaises(ClientContractUpgradeRequired) as raised:
            select_recipe_cook_generation_version(empty, generated_version=RECIPE_COOK_V2)
        self.assertEqual(raised.exception.code, "client_contract_upgrade_required")

        capable = DraftContractCapabilities(values=frozenset({RECIPE_COOK_V2}))
        self.assertEqual(
            select_recipe_cook_generation_version(capable, generated_version=RECIPE_COOK_V2),
            RECIPE_COOK_V2,
        )

    def test_recipe_create_cook_draft_gates_before_normalize(self) -> None:
        with self.SessionLocal() as db:
            self._seed_cook_recipe(db, recipe_id="recipe-gate-capability")
            db.commit()
            context = ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conversation-gate",
                run_id="run-gate",
                generation_contracts=frozenset(),
            )
            with patch(
                "app.ai.tools.catalog.recipe.select_recipe_cook_generation_version",
                side_effect=ClientContractUpgradeRequired(),
            ):
                with self.assertRaises(ClientContractUpgradeRequired):
                    recipe_create_cook_draft(
                        context,
                        {
                            "draft": {
                                "recipeId": "recipe-gate-capability",
                                "servings": 1,
                                "date": date.today().isoformat(),
                                "mealType": "dinner",
                            }
                        },
                    )

    def test_recipe_cook_contracts_probe_is_non_secret(self) -> None:
        probe = recipe_cook_contracts_probe()
        self.assertEqual(
            probe["accepted_versions"],
            ["recipe_cook_operation.v2"],
        )
        self.assertEqual(probe["generated_version"], "recipe_cook_operation.v2")
        self.assertEqual(probe["projection_version"], 1)

    def test_ai_status_and_registry_expose_recipe_cook_contracts(self) -> None:
        status = self.client.get("/api/ai/status")
        self.assertEqual(status.status_code, 200, status.text)
        self.assertEqual(
            status.json()["recipe_cook_contracts"]["generated_version"],
            "recipe_cook_operation.v2",
        )
        registry = self.client.get("/api/ai/registry")
        self.assertEqual(registry.status_code, 200, registry.text)
        self.assertIn("recipe_cook_operation.v2", registry.json()["recipe_cook_contracts"]["accepted_versions"])

    def test_chat_propagates_generation_contracts_into_tool_context(self) -> None:
        captured: list[frozenset[str]] = []
        original_init = ToolContext.__init__

        def spy_init(self, *args, **kwargs):
            captured.append(frozenset(kwargs.get("generation_contracts") or ()))
            return original_init(self, *args, **kwargs)

        with patch.object(ToolContext, "__init__", spy_init):
            response = self.client.post(
                "/api/ai/chat",
                json={"message": "库存怎么样"},
                headers={
                    AI_DRAFT_CONTRACTS_HEADER: "recipe_cook_operation.v2",
                },
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers.get("Cache-Control"), "private, no-store")
        self.assertIn(
            AI_DRAFT_CONTRACTS_HEADER.lower(),
            {field.strip().lower() for field in response.headers.get("Vary", "").split(",")},
        )
        self.assertTrue(captured)
        self.assertIn(
            frozenset({"recipe_cook_operation.v2"}),
            captured,
        )

    def test_generation_entrypoint_service_methods_forward_current_request_capability(self) -> None:
        contracts = frozenset({"recipe_cook_operation.v2"})
        with self.SessionLocal() as db:
            service = AIApplicationService(db, provider=FakeChatProvider())
            with patch(
                "app.ai.harness.workspace_runner.WorkspaceHarnessRunner.invoke_user_message",
                return_value={"ok": True},
            ) as invoke:
                service.chat(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    message="hello",
                    generation_contracts=contracts,
                )
                self.assertEqual(invoke.call_args.kwargs["generation_contracts"], contracts)

            with patch(
                "app.ai.harness.workspace_runner.WorkspaceHarnessRunner.stream_user_message",
                return_value=iter([]),
            ) as stream:
                list(
                    service.stream_chat(
                        family_id=self.family.id,
                        user_id=self.user.id,
                        message="hello",
                        generation_contracts=contracts,
                    )
                )
                self.assertEqual(stream.call_args.kwargs["generation_contracts"], contracts)

            with patch(
                "app.ai.harness.workspace_runner.WorkspaceHarnessRunner.resume_human_input",
                return_value={"ok": True},
            ) as resume_hi, patch.object(service, "_require_conversation"):
                service.respond_human_input(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conversation-capability",
                    request_id="request-1",
                    selected_option_ids=["a"],
                    text=None,
                    generation_contracts=contracts,
                )
                self.assertEqual(resume_hi.call_args.kwargs["generation_contracts"], contracts)

            with patch(
                "app.ai.harness.workspace_runner.WorkspaceHarnessRunner.stream_resume_human_input",
                return_value=iter([]),
            ) as stream_hi, patch.object(service, "_require_conversation"):
                list(
                    service.stream_human_input_response(
                        family_id=self.family.id,
                        user_id=self.user.id,
                        conversation_id="conversation-capability",
                        request_id="request-1",
                        selected_option_ids=["a"],
                        text=None,
                        generation_contracts=contracts,
                    )
                )
                self.assertEqual(stream_hi.call_args.kwargs["generation_contracts"], contracts)

            with patch(
                "app.ai.harness.workspace_runner.WorkspaceHarnessRunner.apply_approval_decision_fast",
                return_value={"ok": True},
            ) as decide, patch.object(service, "_require_conversation"):
                service.decide_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conversation-capability",
                    approval_id="approval-1",
                    decision="approved",
                    draft_version=1,
                    values={},
                    generation_contracts=contracts,
                )
                self.assertEqual(decide.call_args.kwargs["generation_contracts"], contracts)

            with patch(
                "app.ai.harness.workspace_runner.WorkspaceHarnessRunner.stream_resume_approval",
                return_value=iter([]),
            ) as stream_approval, patch.object(service, "_require_conversation"):
                list(
                    service.stream_approval_decision(
                        family_id=self.family.id,
                        user_id=self.user.id,
                        conversation_id="conversation-capability",
                        approval_id="approval-1",
                        decision="approved",
                        draft_version=1,
                        values={},
                        generation_contracts=contracts,
                    )
                )
                self.assertEqual(stream_approval.call_args.kwargs["generation_contracts"], contracts)

    def test_resume_state_overrides_suspended_generation_contracts(self) -> None:
        from app.ai.harness.workspace_runner import WorkspaceHarnessRunner

        merged = WorkspaceHarnessRunner._merge_resumed_state(
            {"run_id": "run-1", "generation_contracts": ["recipe_cook_operation.v1"]},
            generation_contracts=frozenset({"recipe_cook_operation.v2"}),
        )
        self.assertEqual(merged["generation_contracts"], ["recipe_cook_operation.v2"])
        self.assertEqual(merged["run_id"], "run-1")

    def _seed_cook_recipe(self, db, *, recipe_id: str = "recipe-contract-cook", quantity: int = 1) -> Recipe:
        recipe = Recipe(
            id=recipe_id,
            family_id=self.family.id,
            title="合同番茄快炒",
            servings=2,
            prep_minutes=10,
            difficulty=Difficulty.EASY,
            tips="",
            scene_tags=["家常菜"],
            created_by=self.user.id,
            updated_by=self.user.id,
        )
        db.add(recipe)
        db.flush()
        db.add(
            RecipeIngredient(
                id=f"{recipe_id}-ingredient",
                recipe_id=recipe.id,
                ingredient_id="ingredient-tomato",
                ingredient_name="番茄",
                quantity=quantity,
                unit="个",
                note="切块",
                sort_order=0,
            )
        )
        db.flush()
        return recipe

    def _count_side_effects(self, db) -> int:
        cook_logs = db.scalar(select(func.count()).select_from(RecipeCookLog)) or 0
        meal_logs = db.scalar(select(func.count()).select_from(MealLog)) or 0
        return int(cook_logs) + int(meal_logs)

    def test_v1_schema_is_rejected_by_normalizer(self) -> None:
        with self.SessionLocal() as db:
            self._seed_cook_recipe(db, recipe_id="recipe-v1-reject")
            db.commit()

        with self.SessionLocal() as db:
            with self.assertRaises(ValueError) as raised:
                normalize_recipe_cook_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "schemaVersion": "recipe_cook_operation.v1",
                        "recipeId": "recipe-v1-reject",
                        "servings": 1,
                        "date": date.today().isoformat(),
                        "mealType": "dinner",
                        "createMealLog": True,
                    },
                )
            self.assertIn("不支持的做菜草稿版本", str(raised.exception))

    def test_ai_execute_rejects_missing_inventory_boundary_versions(self) -> None:
        with self.SessionLocal() as db:
            self._seed_cook_recipe(db, recipe_id="recipe-v2-missing-boundary")
            db.commit()

        with self.SessionLocal() as db:
            draft = normalize_recipe_cook_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "schemaVersion": "recipe_cook_operation.v2",
                    "recipeId": "recipe-v2-missing-boundary",
                    "servings": 1,
                    "date": date.today().isoformat(),
                    "mealType": "dinner",
                },
            )
            # Strip OCC versions after normalize to simulate a tampered draft.
            draft["inventoryBoundaries"] = [
                {
                    "ingredientId": draft["inventoryBoundaries"][0]["ingredientId"],
                    "batches": [{"inventoryItemId": "inventory-tomato"}],
                }
            ]
            with self.assertRaises(AIConflictError) as raised:
                execute_recipe_cook_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload=draft,
                    operation_idempotency_key="approval-missing-boundary:recipe.cook:v1",
                )
            self.assertIn("库存并发校验", str(raised.exception))


    def test_ai_plan_cook_execute_requires_expected_plan_item_row_version(self) -> None:
        """Plan-source AI execute must hard-require OCC version, matching REST final contract."""
        from app.services.ai_contracts.errors import AIConflictError
        from app.services.ai_operations.recipe_cook import recipe_cook_command_from_ai_payload

        with self.assertRaises(AIConflictError) as raised:
            recipe_cook_command_from_ai_payload(
                family_id=self.family.id,
                user_id=self.user.id,
                completion_request_id="ai-plan-missing-base",
                payload={
                    "recipeId": "recipe-any",
                    "servings": 2,
                    "planItemId": "plan-item-1",
                    "inventoryBoundaries": [],
                    "previewItems": [],
                    "shortages": [],
                },
            )
        self.assertIn("expectedPlanItemRowVersion", str(raised.exception))

    def test_v2_rejects_create_meal_log_field(self) -> None:
        with self.SessionLocal() as db:
            self._seed_cook_recipe(db, recipe_id="recipe-v2-reject")
            db.commit()

        with self.SessionLocal() as db:
            with self.assertRaises(ValueError) as raised:
                normalize_recipe_cook_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "schemaVersion": "recipe_cook_operation.v2",
                        "recipeId": "recipe-v2-reject",
                        "servings": 1,
                        "date": date.today().isoformat(),
                        "mealType": "dinner",
                        "createMealLog": True,
                    },
                )
            self.assertIn("createMealLog", str(raised.exception))

    def test_v2_normalizes_and_executes_without_create_meal_log(self) -> None:
        with self.SessionLocal() as db:
            self._seed_cook_recipe(db, recipe_id="recipe-v2-exec")
            db.commit()

        with self.SessionLocal() as db:
            draft = normalize_recipe_cook_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "schemaVersion": "recipe_cook_operation.v2",
                    "recipeId": "recipe-v2-exec",
                    "servings": 1,
                    "date": date.today().isoformat(),
                    "mealType": "dinner",
                },
            )
            self.assertEqual(draft["schemaVersion"], "recipe_cook_operation.v2")
            self.assertNotIn("createMealLog", draft)
            result, ids = execute_recipe_cook_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload=draft,
                operation_idempotency_key="approval-v2:recipe.cook:v1",
            )
            db.commit()
            self.assertTrue(result["meal_log_id"])
            self.assertIn(result["cook_log_id"], ids)

    def test_recipe_cook_retry_reuses_failed_operation_completion_key(self) -> None:
        with self.SessionLocal() as db:
            recipe = self._seed_cook_recipe(db, recipe_id="recipe-retry-direct")
            food = Food(
                id="food-retry-direct",
                family_id=self.family.id,
                name=recipe.title,
                type=FoodType.SELF_MADE,
                category="家常菜",
                flavor_tags=[],
                scene_tags=["家常菜"],
                suitable_meal_types=["dinner"],
                source_name="自家菜谱",
                purchase_source="",
                scene="晚餐",
                notes="",
                routine_note="",
                recipe_id=recipe.id,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(food)
            db.flush()
            plan_item = FoodPlanItem(
                id="plan-retry-direct",
                family_id=self.family.id,
                user_id=self.user.id,
                food_id=food.id,
                plan_date=date.today(),
                meal_type=MealType.DINNER,
                note="重试计划",
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(plan_item)
            db.commit()

            draft_payload = {
                "draftType": "recipe_cook",
                "schemaVersion": "recipe_cook_operation.v2",
                "recipeId": recipe.id,
                "servings": 1,
                "date": date.today().isoformat(),
                "mealType": "dinner",
                "planItemId": plan_item.id,
            }
            service, draft, approval = self._create_ai_approval_for_test(
                db,
                draft_type="recipe_cook",
                payload=draft_payload,
                suffix="retry-direct",
            )

            with patch(
                "app.services.ai_operations.commit_coordinator.classify_approval_highlight",
                side_effect=RuntimeError("post-execute artifact failure"),
            ):
                first = self._approve_ai_approval_for_test(service, draft=draft, approval=approval)

            self.assertEqual(first["operation"]["status"], "failed")
            self.assertEqual(first["draft"]["status"], "pending_retry")
            failed_operation = db.get(AIOperation, first["operation"]["id"])
            self.assertIsNotNone(failed_operation)
            failed_key = failed_operation.idempotency_key
            # Business write succeeded before post-execute failure.
            self.assertEqual(db.scalar(select(func.count()).select_from(RecipeCookLog)), 1)
            cook_log = db.scalar(select(RecipeCookLog))
            self.assertEqual(cook_log.completion_request_id, failed_key)

            retry_approval = db.get(type(approval), first["approval"]["id"])
            assert retry_approval is not None
            db.refresh(draft)
            retry = self._approve_ai_approval_for_test(service, draft=draft, approval=retry_approval)
            self.assertEqual(retry["operation"]["id"], failed_operation.id)
            self.assertEqual(retry["operation"]["status"], "completed")
            self.assertEqual(retry["business_entity"]["meal_log_id"], cook_log.meal_log_id)
            self.assertEqual(retry["business_entity"]["cook_log_id"], cook_log.id)
            self.assertEqual(db.scalar(select(func.count()).select_from(RecipeCookLog)), 1)
            self.assertEqual(db.scalar(select(func.count()).select_from(MealLog)), 1)

    def test_pr5a_planning_domains_reject_legacy_v1_and_preserve_pure_create_approval_edits(self) -> None:
        from app.services.ai_contracts.draft_validation import (
            normalize_meal_log_draft,
            normalize_meal_plan_draft,
            normalize_shopping_list_draft,
        )
        from app.services.ai_operations.registry import draft_operation_registry

        with self.SessionLocal() as db:
            # 1. Legacy v1 schemas & flat/items shapes are strictly rejected across all 3 domains.
            with self.assertRaisesRegex(ValueError, "shopping_list_operation.v1"):
                normalize_shopping_list_draft(
                    db,
                    family_id=self.family.id,
                    conversation_id="conv-pr5a-legacy",
                    payload={
                        "draftType": "shopping_list",
                        "schemaVersion": "shopping_list.v1",
                        "items": [{"title": "番茄", "ingredient_id": "ingredient-tomato", "quantity": 1, "unit": "个"}],
                    },
                )
            with self.assertRaisesRegex(ValueError, "meal_plan_operation.v1"):
                normalize_meal_plan_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "meal_plan",
                        "schemaVersion": "meal_plan.v1",
                        "items": [
                            {"date": date.today().isoformat(), "mealType": "dinner", "title": "番茄小炒", "foodId": "food-tomato"}
                        ],
                    },
                )
            with self.assertRaisesRegex(ValueError, "meal_log_operation.v1"):
                normalize_meal_log_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "meal_log",
                        "schemaVersion": "meal_log.v1",
                        "date": date.today().isoformat(),
                        "mealType": "dinner",
                        "foods": [{"foodId": "food-tomato", "servings": 1}],
                    },
                )

        # 2. Pure-create shopping_list & meal_plan approvals allow adding/removing create operations.
        pure_shop_orig = {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list_operation.v1",
            "operations": [
                {"operationId": "op-1", "action": "create", "payload": {"title": "番茄", "quantity": 1, "unit": "个"}}
            ],
        }
        pure_shop_added = {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list_operation.v1",
            "operations": [
                {"operationId": "op-1", "action": "create", "payload": {"title": "番茄", "quantity": 1, "unit": "个"}},
                {"action": "create", "payload": {"title": "鸡蛋", "quantity": 6, "unit": "个"}},
            ],
        }
        draft_operation_registry.validate_approval_value("shopping_list", pure_shop_orig, pure_shop_added)

        # Pure-create cannot inject a mutation action or targetId during approval.
        with self.assertRaisesRegex(ValueError, "确认阶段不能修改"):
            draft_operation_registry.validate_approval_value(
                "shopping_list",
                pure_shop_orig,
                {
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {"operationId": "op-1", "action": "delete", "targetId": "shop-1", "payload": {}}
                    ],
                },
            )
        with self.assertRaisesRegex(ValueError, "确认阶段不能修改"):
            draft_operation_registry.validate_approval_value(
                "shopping_list",
                pure_shop_orig,
                {
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {"action": "create", "targetId": "shop-1", "payload": {"title": "番茄", "quantity": 1, "unit": "个"}}
                    ],
                },
            )

        pure_plan_orig = {
            "draftType": "meal_plan",
            "schemaVersion": "meal_plan_operation.v1",
            "operations": [
                {
                    "operationId": "op-plan-1",
                    "action": "create",
                    "payload": {"date": date.today().isoformat(), "mealType": "dinner", "foodId": "food-tomato"},
                }
            ],
        }
        pure_plan_added = {
            "draftType": "meal_plan",
            "schemaVersion": "meal_plan_operation.v1",
            "operations": [
                *pure_plan_orig["operations"],
                {
                    "action": "create",
                    "payload": {"date": date.today().isoformat(), "mealType": "lunch", "foodId": "food-tomato"},
                },
            ],
        }
        draft_operation_registry.validate_approval_value("meal_plan", pure_plan_orig, pure_plan_added)

        # Mutation drafts strictly forbid adding/removing operations or altering targetId/version.
        mut_plan_orig = {
            "draftType": "meal_plan",
            "schemaVersion": "meal_plan_operation.v1",
            "operations": [
                {
                    "operationId": "op-upd-1",
                    "action": "update",
                    "targetId": "plan-1",
                    "expectedRowVersion": 1,
                    "payload": {"date": date.today().isoformat(), "mealType": "dinner", "foodId": "food-tomato"},
                }
            ],
        }
        with self.assertRaisesRegex(ValueError, "操作草稿项格式不正确"):
            draft_operation_registry.validate_approval_value(
                "meal_plan",
                mut_plan_orig,
                {
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        *mut_plan_orig["operations"],
                        {
                            "action": "create",
                            "payload": {"date": date.today().isoformat(), "mealType": "lunch", "foodId": "food-tomato"},
                        },
                    ],
                },
            )
        with self.assertRaisesRegex(ValueError, "确认阶段不能修改"):
            draft_operation_registry.validate_approval_value(
                "meal_plan",
                mut_plan_orig,
                {
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        *mut_plan_orig["operations"],
                        {
                            "operationId": "op-extra-2",
                            "action": "create",
                            "payload": {"date": date.today().isoformat(), "mealType": "lunch", "foodId": "food-tomato"},
                        },
                    ],
                },
            )

        # 3. meal_log approval validator fails closed on legacy flat meal_log.v1 payloads.
        with self.assertRaisesRegex(ValueError, "meal_log_operation.v1"):
            draft_operation_registry.validate_approval_value(
                "meal_log",
                {"draftType": "meal_log", "schemaVersion": "meal_log.v1", "foods": []},
                {"draftType": "meal_log", "schemaVersion": "meal_log.v1", "foods": []},
            )

    def test_pr5b_profiles_and_recipe_single_track_operation_contracts(self) -> None:
        from app.services.ai_contracts.draft_validation import (
            normalize_food_profile_draft_for_tools,
            normalize_ingredient_profile_draft,
            normalize_recipe_draft_for_tools,
        )
        from app.services.ai_operations.foods import execute_food_profile_draft
        from app.services.ai_operations.ingredients import execute_ingredient_profile_draft
        from app.services.ai_operations.recipes import execute_recipe_draft
        from app.services.ai_operations.registry import draft_operation_registry

        # 1. Legacy v1 & flat top-level shapes are strictly rejected in normalizers & executors.
        with self.SessionLocal() as db:
            with self.assertRaisesRegex(ValueError, "food_profile_operation.v1"):
                normalize_food_profile_draft_for_tools(
                    db,
                    family_id=self.family.id,
                    payload={"draftType": "food_profile", "schemaVersion": "food_profile.v1", "name": "酸奶", "type": "readyMade", "category": "饮品"},
                )
            with self.assertRaisesRegex(ValueError, "food_profile_operation.v1"):
                execute_food_profile_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={"draftType": "food_profile", "schemaVersion": "food_profile.v1", "name": "酸奶", "type": "readyMade", "category": "饮品"},
                )
            with self.assertRaisesRegex(ValueError, "ingredient_profile_operation.v1"):
                normalize_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    payload={
                        "draftType": "ingredient_profile",
                        "schemaVersion": "ingredient_profile.v1",
                        "action": "create",
                        "payload": {"name": "芹菜", "category": "蔬菜", "default_unit": "把", "default_storage": "冷藏", "default_expiry_mode": "none"},
                    },
                )
            with self.assertRaisesRegex(ValueError, "ingredient_profile_operation.v1"):
                execute_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "ingredient_profile",
                        "schemaVersion": "ingredient_profile_operation.v1",
                        "action": "create",
                        "payload": {"name": "芹菜", "category": "蔬菜", "default_unit": "把", "default_storage": "冷藏", "default_expiry_mode": "none"},
                    },
                )
            with self.assertRaisesRegex(ValueError, "recipe_operation.v1"):
                normalize_recipe_draft_for_tools(
                    db,
                    family_id=self.family.id,
                    payload={
                        "draftType": "recipe",
                        "schemaVersion": "recipe.v1",
                        "title": "旧版番茄蛋",
                        "servings": 2,
                        "prep_minutes": 10,
                        "difficulty": "easy",
                        "ingredient_items": [{"ingredient_id": "ingredient-tomato", "ingredient_name": "番茄", "quantity": 2, "unit": "个"}],
                        "steps": [{"text": "翻炒出锅"}],
                    },
                )
            with self.assertRaisesRegex(ValueError, "recipe_operation.v1"):
                execute_recipe_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={"draftType": "recipe", "schemaVersion": "recipe.v1", "title": "旧版番茄蛋"},
                )

            # 2. ingredient_profile_operation.v1 operations[] supports 1..5 mixed create+update,
            # rejects empty / >5 / multi-op transition_tracking_mode.
            tomato = db.get(Ingredient, "ingredient-tomato")
            assert tomato is not None
            with self.assertRaisesRegex(ValueError, "非空 operations"):
                normalize_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    payload={"draftType": "ingredient_profile", "schemaVersion": "ingredient_profile_operation.v1", "operations": []},
                )
            with self.assertRaisesRegex(ValueError, "不能超过 5 项"):
                normalize_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    payload={
                        "draftType": "ingredient_profile",
                        "schemaVersion": "ingredient_profile_operation.v1",
                        "operations": [
                            {
                                "action": "create",
                                "payload": {
                                    "name": f"批量食材{i}",
                                    "category": "蔬菜",
                                    "default_unit": "克",
                                    "default_storage": "冷藏",
                                    "default_expiry_mode": "none",
                                },
                            }
                            for i in range(6)
                        ],
                    },
                )
            with self.assertRaisesRegex(ValueError, "单条"):
                normalize_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    payload={
                        "draftType": "ingredient_profile",
                        "schemaVersion": "ingredient_profile_operation.v1",
                        "operations": [
                            {
                                "action": "transition_tracking_mode",
                                "targetId": tomato.id,
                                "expectedRowVersion": int(tomato.row_version),
                                "payload": {
                                    "target_mode": "not_track_quantity",
                                    "presence_resolution": {"availability_level": "sufficient", "inventory_status": "fresh", "storage_location": "冷藏"},
                                },
                            },
                            {
                                "action": "create",
                                "payload": {"name": "香葱", "category": "蔬菜", "default_unit": "把", "default_storage": "冷藏", "default_expiry_mode": "none"},
                            },
                        ],
                    },
                )

            mixed_ing = normalize_ingredient_profile_draft(
                db,
                family_id=self.family.id,
                payload={
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile_operation.v1",
                    "operations": [
                        {
                            "action": "create",
                            "payload": {"name": "香葱", "category": "蔬菜", "default_unit": "把", "default_storage": "冷藏", "default_expiry_mode": "none"},
                        },
                        {
                            "action": "update",
                            "targetId": tomato.id,
                            "expectedRowVersion": int(tomato.row_version),
                            "payload": {
                                "name": "番茄",
                                "category": "蔬菜",
                                "default_unit": tomato.default_unit,
                                "default_storage": tomato.default_storage,
                                "default_expiry_mode": "none",
                                "notes": "批量同步备注",
                            },
                        },
                    ],
                },
            )
            executed = execute_ingredient_profile_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload=mixed_ing,
            )
            self.assertIsInstance(executed, list)
            assert isinstance(executed, list)
            self.assertEqual(len(executed), 2)
            self.assertEqual(executed[0].name, "香葱")
            self.assertEqual(executed[1].notes, "批量同步备注")

        # 3. recipe approval config uniformly uses value_key="draft" & widget="textarea" (no recipe_draft_editor).
        recipe_cfg = draft_operation_registry.approval_config_for_payload(
            "recipe",
            {"draftType": "recipe", "schemaVersion": "recipe_operation.v1", "action": "create", "payload": {"title": "炒青菜"}},
        )
        self.assertEqual(recipe_cfg["value_key"], "draft")
        self.assertEqual(recipe_cfg["widget"], "textarea")

        # 4. Approval validators fail closed on legacy v1 shapes for all 3 domains.
        with self.assertRaisesRegex(ValueError, "food_profile_operation.v1"):
            draft_operation_registry.validate_approval_value(
                "food_profile",
                {"draftType": "food_profile", "schemaVersion": "food_profile.v1", "name": "酸奶"},
                {"draftType": "food_profile", "schemaVersion": "food_profile.v1", "name": "酸奶"},
            )
        with self.assertRaisesRegex(ValueError, "ingredient_profile_operation.v1"):
            draft_operation_registry.validate_approval_value(
                "ingredient_profile",
                {"draftType": "ingredient_profile", "schemaVersion": "ingredient_profile.v1", "action": "create", "payload": {}},
                {"draftType": "ingredient_profile", "schemaVersion": "ingredient_profile.v1", "action": "create", "payload": {}},
            )
        with self.assertRaisesRegex(ValueError, "recipe_operation.v1"):
            draft_operation_registry.validate_approval_value(
                "recipe",
                {"draftType": "recipe", "schemaVersion": "recipe.v1", "title": "旧菜谱"},
                {"draftType": "recipe", "schemaVersion": "recipe.v1", "title": "旧菜谱"},
            )

        # 5. Standalone POST /api/ai/recipes/draft unwraps recipe_operation.v1 create into flat AIRecipeDraftOut.
        class _StandaloneRecipeOpProvider(BaseChatProvider):
            model_name = "standalone-recipe-op-v1"

            def generate(self, *, system: str, user: str) -> ChatProviderResult:
                raise AssertionError("must call generate_with_tools")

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
                del system, user, tools, message_handler, max_rounds
                draft = {
                    "draftType": "recipe",
                    "schemaVersion": "recipe_operation.v1",
                    "action": "create",
                    "payload": {
                        "title": "单轨番茄汤",
                        "servings": 2,
                        "prep_minutes": 15,
                        "difficulty": "easy",
                        "ingredient_items": [
                            {"ingredient_id": "ingredient-tomato", "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": "切块"}
                        ],
                        "steps": [
                            {"title": "备菜", "text": "番茄洗净切块备用。", "icon": "tomato", "summary": "切块", "estimated_minutes": 4, "tip": "", "key_points": []},
                            {"title": "煮汤", "text": "炒出番茄汁后加水煮沸 8 分钟。", "icon": "pan", "summary": "煮汤", "estimated_minutes": 8, "tip": "", "key_points": []},
                            {"title": "出锅", "text": "加盐调味后关火装碗。", "icon": "plate", "summary": "装碗", "estimated_minutes": 3, "tip": "", "key_points": []},
                        ],
                        "tips": "趁热喝。",
                        "scene_tags": ["汤羹"],
                    },
                }
                output = tool_handler("recipe.create_draft", {"draft": draft})
                return ChatProviderResult(
                    text=None,
                    status="completed",
                    model=self.model_name,
                    tool_calls=[{"name": "recipe.create_draft", "args": {"draft": draft}, "output": output}],
                )

        with patch_ai_workspace_provider(_StandaloneRecipeOpProvider()):
            resp = self.client.post(
                "/api/ai/recipes/draft",
                json={"title": "单轨番茄汤", "prompt": "快手汤", "ingredient_ids": ["ingredient-tomato"], "generate_image": False},
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["draft"]["title"], "单轨番茄汤")
        self.assertEqual(body["draft"]["ingredient_items"][0]["ingredient_id"], "ingredient-tomato")
        self.assertNotIn("action", body["draft"])
        self.assertNotIn("payload", body["draft"])

    def test_pr5b_r1_multi_op_ingredient_hardening(self) -> None:
        from app.models.domain import AITaskDraft
        from app.services.ai_contracts.draft_validation import normalize_ingredient_profile_draft
        from app.services.ai_operations.artifacts import build_operation_result_entities
        from app.services.ai_operations.changeset_commit import (
            _build_runtime_conflict_entry,
            _validate_changeset_item_approval_value,
        )
        from app.services.ai_operations.ingredients import execute_ingredient_profile_draft
        from app.services.ai_operations.registry import draft_operation_registry
        from app.services.ai_operations.staging_changeset import run_draft_dry_run
        from app.services.inventory_operation_locking import lock_inventory_targets as real_lock_targets

        # 1. Per-op media_ids subset validation & cross-op duplicate rejection (standalone + changeset + normalize).
        orig_multi = {
            "draftType": "ingredient_profile",
            "schemaVersion": "ingredient_profile_operation.v1",
            "operations": [
                {
                    "operationId": "op-upd-a",
                    "action": "update",
                    "targetId": "ingredient-tomato",
                    "expectedRowVersion": 1,
                    "payload": {
                        "name": "番茄",
                        "category": "蔬菜",
                        "default_unit": "个",
                        "default_storage": "冷藏",
                        "default_expiry_mode": "none",
                        "media_ids": ["media-a"],
                    },
                },
                {
                    "operationId": "op-create-b",
                    "action": "create",
                    "payload": {
                        "name": "香菜",
                        "category": "蔬菜",
                        "default_unit": "把",
                        "default_storage": "冷藏",
                        "default_expiry_mode": "none",
                        "media_ids": [],
                    },
                },
            ],
        }
        # Moving media-a from op-1 to op-2 must be rejected in BOTH standalone and changeset validation.
        stolen_media = {
            **orig_multi,
            "operations": [
                {**orig_multi["operations"][0], "payload": {**orig_multi["operations"][0]["payload"], "media_ids": []}},
                {**orig_multi["operations"][1], "payload": {**orig_multi["operations"][1]["payload"], "media_ids": ["media-a"]}},
            ],
        }
        with self.assertRaisesRegex(ValueError, "invalid_current_attachment"):
            draft_operation_registry.validate_approval_value("ingredient_profile", orig_multi, stolen_media)
        with self.assertRaisesRegex(ValueError, "invalid_current_attachment"):
            _validate_changeset_item_approval_value("ingredient_profile", orig_multi, stolen_media)

        # Duplicate media_id across two operations in the same draft must be rejected on normalize & approval.
        orig_both_allowed = {
            **orig_multi,
            "operations": [
                orig_multi["operations"][0],
                {**orig_multi["operations"][1], "payload": {**orig_multi["operations"][1]["payload"], "media_ids": ["media-a"]}},
            ],
        }
        with self.assertRaisesRegex(ValueError, "同一附件不能同时绑定"):
            draft_operation_registry.validate_approval_value("ingredient_profile", orig_both_allowed, orig_both_allowed)
        with self.assertRaisesRegex(ValueError, "同一附件不能同时绑定"):
            _validate_changeset_item_approval_value("ingredient_profile", orig_both_allowed, orig_both_allowed)
        with self.SessionLocal() as db:
            with self.assertRaisesRegex(ValueError, "同一附件不能同时绑定"):
                normalize_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    payload={
                        "draftType": "ingredient_profile",
                        "schemaVersion": "ingredient_profile_operation.v1",
                        "operations": [
                            {
                                "action": "create",
                                "payload": {
                                    "name": "香葱A",
                                    "category": "蔬菜",
                                    "default_unit": "把",
                                    "default_storage": "冷藏",
                                    "default_expiry_mode": "none",
                                    "media_ids": ["media-shared"],
                                },
                            },
                            {
                                "action": "create",
                                "payload": {
                                    "name": "香葱B",
                                    "category": "蔬菜",
                                    "default_unit": "把",
                                    "default_storage": "冷藏",
                                    "default_expiry_mode": "none",
                                    "media_ids": ["media-shared"],
                                },
                            },
                        ],
                    },
                )
        # Dropping media-a from op-1 cleanly stays valid.
        dropped_media = {
            **orig_multi,
            "operations": [
                {**orig_multi["operations"][0], "payload": {**orig_multi["operations"][0]["payload"], "media_ids": []}},
                orig_multi["operations"][1],
            ],
        }
        draft_operation_registry.validate_approval_value("ingredient_profile", orig_multi, dropped_media)
        _validate_changeset_item_approval_value("ingredient_profile", orig_multi, dropped_media)

        # 2. Multi-update execute_ingredient_profile_draft pre-locks all update target IDs before mutating.
        with self.SessionLocal() as db:
            ing_a = Ingredient(
                id="ingredient-lock-a",
                family_id=self.family.id,
                name="测试食材A",
                category="蔬菜",
                default_unit="克",
                default_storage="冷藏",
                default_expiry_mode="none",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            ing_z = Ingredient(
                id="ingredient-lock-z",
                family_id=self.family.id,
                name="测试食材Z",
                category="蔬菜",
                default_unit="克",
                default_storage="冷藏",
                default_expiry_mode="none",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([ing_a, ing_z])
            db.commit()

            lock_calls: list[list[str]] = []

            def _spy_lock(session, *, family_id, ingredient_ids=(), **kwargs):
                lock_calls.append(list(ingredient_ids))
                return real_lock_targets(session, family_id=family_id, ingredient_ids=ingredient_ids, **kwargs)

            reverse_update_payload = normalize_ingredient_profile_draft(
                db,
                family_id=self.family.id,
                payload={
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-z",
                            "action": "update",
                            "targetId": ing_z.id,
                            "expectedRowVersion": int(ing_z.row_version),
                            "payload": {
                                "name": "测试食材Z",
                                "category": "蔬菜",
                                "default_unit": "克",
                                "default_storage": "冷藏",
                                "default_expiry_mode": "none",
                                "notes": "改Z",
                            },
                        },
                        {
                            "operationId": "op-a",
                            "action": "update",
                            "targetId": ing_a.id,
                            "expectedRowVersion": int(ing_a.row_version),
                            "payload": {
                                "name": "测试食材A",
                                "category": "蔬菜",
                                "default_unit": "克",
                                "default_storage": "冷藏",
                                "default_expiry_mode": "none",
                                "notes": "改A",
                            },
                        },
                    ],
                },
            )
            with patch("app.services.ai_operations.ingredients.lock_inventory_targets", side_effect=_spy_lock):
                updated = execute_ingredient_profile_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload=reverse_update_payload,
                )
            self.assertIsInstance(updated, list)
            self.assertGreaterEqual(len(lock_calls), 1)
            self.assertEqual(set(lock_calls[0]), {ing_a.id, ing_z.id})

            # 4. Changeset locked Dry-Run & runtime conflict fallback pinpoint stale op-2 (not op-1).
            db.commit()
            db.refresh(ing_a)
            db.refresh(ing_z)
            fresh_a_rv = int(ing_a.row_version)
            stale_z_rv = int(ing_z.row_version)
            ing_z.notes = "外部成员抢先修改"
            ing_z.row_version = stale_z_rv + 1
            db.commit()
            db.refresh(ing_z)

            stale_multi_payload = {
                "draftType": "ingredient_profile",
                "schemaVersion": "ingredient_profile_operation.v1",
                "operations": [
                    {
                        "operationId": "op-fresh-a",
                        "action": "update",
                        "targetId": ing_a.id,
                        "expectedRowVersion": fresh_a_rv,
                        "payload": {
                            "name": "测试食材A",
                            "category": "蔬菜",
                            "default_unit": "克",
                            "default_storage": "冷藏",
                            "default_expiry_mode": "none",
                        },
                    },
                    {
                        "operationId": "op-stale-z",
                        "action": "update",
                        "targetId": ing_z.id,
                        "expectedRowVersion": stale_z_rv,
                        "payload": {
                            "name": "测试食材Z",
                            "category": "蔬菜",
                            "default_unit": "克",
                            "default_storage": "冷藏",
                            "default_expiry_mode": "none",
                        },
                    },
                ],
            }
            dry_run = run_draft_dry_run(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-dry-run-ing",
                draft_type="ingredient_profile",
                payload=stale_multi_payload,
                phase="approval",
                locked=True,
            )
            self.assertEqual(dry_run.status, "error")
            stale_diags = [d for d in dry_run.diagnostics if d.get("code") == "stale_row_version"]
            self.assertEqual(len(stale_diags), 1)
            self.assertEqual(stale_diags[0]["operationId"], "op-stale-z")
            self.assertEqual(stale_diags[0]["targetId"], ing_z.id)
            self.assertEqual(stale_diags[0]["expectedRowVersion"], stale_z_rv)
            self.assertEqual(stale_diags[0]["currentRowVersion"], int(ing_z.row_version))

            fake_draft = AITaskDraft(
                id="draft-conflict-test",
                family_id=self.family.id,
                conversation_id="conv-dry-run-ing",
                draft_type="ingredient_profile",
                changeset_seq=1,
            )
            runtime_conflict = _build_runtime_conflict_entry(
                db,
                family_id=self.family.id,
                draft=fake_draft,
                payload=stale_multi_payload,
                error_code="draft_commit_domain_conflict",
                error_message="目标状态已变化，请刷新最新状态后重试",
            )
            self.assertEqual(runtime_conflict["operationId"], "op-stale-z")
            self.assertEqual(runtime_conflict["targetId"], ing_z.id)
            self.assertEqual(runtime_conflict["expectedRowVersion"], stale_z_rv)
            self.assertEqual(runtime_conflict["currentRowVersion"], int(ing_z.row_version))

            # Non-syncable conflicts (transition_tracking_mode stale & ingredient_archived) MUST omit
            # currentRowVersion / currentValue so frontend never offers broken in-place sync.
            stale_transition_payload = {
                "draftType": "ingredient_profile",
                "schemaVersion": "ingredient_profile_operation.v1",
                "operations": [
                    {
                        "operationId": "op-stale-tr",
                        "action": "transition_tracking_mode",
                        "targetId": ing_z.id,
                        "expectedRowVersion": stale_z_rv,
                        "before": {"name": "测试食材Z", "quantity_tracking_mode": "track_quantity"},
                        "payload": {
                            "expected_ingredient_row_version": stale_z_rv,
                            "target_mode": "not_track_quantity",
                            "expected_state_row_version": None,
                            "observed_batches": [],
                            "presence_resolution": {
                                "availability_level": "sufficient",
                                "inventory_status": "fresh",
                                "storage_location": "冷藏",
                            },
                        },
                    }
                ],
            }
            tr_dry_run = run_draft_dry_run(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-dry-run-ing",
                draft_type="ingredient_profile",
                payload=stale_transition_payload,
                phase="approval",
                locked=True,
            )
            self.assertEqual(tr_dry_run.status, "error")
            self.assertEqual(tr_dry_run.diagnostics[0]["code"], "stale_row_version")
            self.assertNotIn("currentRowVersion", tr_dry_run.diagnostics[0])
            self.assertNotIn("currentValue", tr_dry_run.diagnostics[0])
            self.assertNotIn("应用最新状态", tr_dry_run.diagnostics[0]["recoveryHint"])

            tr_runtime_conflict = _build_runtime_conflict_entry(
                db,
                family_id=self.family.id,
                draft=fake_draft,
                payload=stale_transition_payload,
                error_code="draft_commit_domain_conflict",
                error_message="目标状态已变化，请刷新最新状态后重试",
            )
            self.assertNotIn("currentRowVersion", tr_runtime_conflict)
            self.assertNotIn("currentValue", tr_runtime_conflict)
            self.assertNotIn("应用最新状态", tr_runtime_conflict["recoveryHint"])

            from app.core.utils import utcnow

            ing_z.archived_at = utcnow()
            db.commit()
            archived_dry_run = run_draft_dry_run(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-dry-run-ing",
                draft_type="ingredient_profile",
                payload=stale_multi_payload,
                phase="approval",
                locked=True,
            )
            archived_diags = [d for d in archived_dry_run.diagnostics if d.get("code") == "ingredient_archived"]
            self.assertEqual(len(archived_diags), 1)
            self.assertNotIn("currentRowVersion", archived_diags[0])
            self.assertNotIn("currentValue", archived_diags[0])
            archived_runtime_conflict = _build_runtime_conflict_entry(
                db,
                family_id=self.family.id,
                draft=fake_draft,
                payload=stale_multi_payload,
                error_code="ingredient_archived",
                error_message="目标已归档",
            )
            self.assertEqual(archived_runtime_conflict["operationId"], "op-stale-z")
            self.assertNotIn("currentRowVersion", archived_runtime_conflict)
            self.assertNotIn("currentValue", archived_runtime_conflict)
            self.assertNotIn("应用最新状态", archived_runtime_conflict["recoveryHint"])

        # 3. Result entity labels for transition_tracking_mode, .retry, and mixed [create, update].
        transition_entities = build_operation_result_entities(
            draft_type="ingredient_profile",
            approval_type="ingredient.transition_tracking_mode.retry",
            draft_payload={
                "draftType": "ingredient_profile",
                "schemaVersion": "ingredient_profile_operation.v1",
                "operations": [{"operationId": "op-tr", "action": "transition_tracking_mode", "targetId": "ingredient-tomato"}],
            },
            business_artifacts=[
                {"entityId": "ingredient-tomato", "summary": "番茄", "businessEntityType": "Ingredient", "payload": {"id": "ingredient-tomato", "name": "番茄"}}
            ],
        )
        self.assertEqual(transition_entities[0]["operation"], "transition_tracking_mode")
        self.assertEqual(transition_entities[0]["operationLabel"], "切换管理方式")

        mixed_entities = build_operation_result_entities(
            draft_type="ingredient_profile",
            approval_type="ingredient.create",
            draft_payload={
                "draftType": "ingredient_profile",
                "schemaVersion": "ingredient_profile_operation.v1",
                "operations": [
                    {"operationId": "op-1", "action": "create", "payload": {"name": "香葱"}},
                    {"operationId": "op-2", "action": "update", "targetId": "ingredient-tomato", "payload": {"name": "番茄"}},
                ],
            },
            business_artifacts=[
                {"entityId": "ing-new", "summary": "香葱", "businessEntityType": "Ingredient", "payload": {"id": "ing-new", "name": "香葱"}},
                {"entityId": "ingredient-tomato", "summary": "番茄", "businessEntityType": "Ingredient", "payload": {"id": "ingredient-tomato", "name": "番茄"}},
            ],
        )
        self.assertEqual(mixed_entities[0]["operation"], "create")
        self.assertEqual(mixed_entities[0]["operationLabel"], "新增")
        self.assertEqual(mixed_entities[1]["operation"], "update")
        self.assertEqual(mixed_entities[1]["operationLabel"], "更新")

        # 4. Non-create/non-update meal_plan apply title uses natural Chinese "确认调整餐食计划".
        from app.services.ai_operations.draft_specs.planning import _approval_config_for_meal_plan

        delete_meal_plan_config = _approval_config_for_meal_plan(
            {
                "operations": [
                    {"operationId": "op-1", "action": "delete", "targetId": "plan-1"},
                ]
            }
        )
        self.assertEqual(delete_meal_plan_config["title"], "确认调整餐食计划")
        update_meal_plan_config = _approval_config_for_meal_plan(
            {
                "operations": [
                    {"operationId": "op-2", "action": "update", "targetId": "plan-1", "payload": {}},
                ]
            }
        )
        self.assertEqual(update_meal_plan_config["title"], "确认修改餐食计划")


if __name__ == "__main__":
    unittest.main()
