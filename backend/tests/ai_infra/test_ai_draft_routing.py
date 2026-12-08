from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import json
from unittest.mock import patch

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from ._support import AIAgentInfraTestCase, FakeChatProvider

from app.services.ai_contracts.errors import AIConflictError, AIExecutionCancelled
from app.ai.runtime.provider import BaseChatProvider, ChatProviderResult
from app.ai.skills import SkillResult
from app.services.ai_contracts.draft_validation import (
    normalize_meal_log_draft,
    normalize_meal_plan_draft,
    normalize_shopping_list_draft,
)
from app.ai.harness.workspace_runner import WorkspaceHarnessRunner
from app.ai.workflows.runner_support.progressive_draft_publisher import ProgressiveDraftPublisher
from app.ai.workspace_service import AIApplicationService
from app.core.utils import utcnow
from app.core.enums import IngredientQuantityTrackingMode, MealType
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIConversation,
    AIConversationEvent,
    AIMessage,
    AIOperation,
    AIRunCancelRequest,
    AITaskDraft,
    AIUserApproval,
    Food,
    FoodPlanItem,
    MealLog,
    MealLogFood,
    ShoppingListItem,
)
from app.services.ai_timeline import AITimelineService
from app.services.ai_revert.registry import ai_revert_adapter_registry
from app.services.ai_auto_execution.policy_registry import auto_execution_policy_registry
from app.services.ai_auto_execution.policy_types import (
    EffectiveAuthorization,
    TrustedResolutionSource,
)
from app.services.ai_operations.routing import DraftRouteRequest, route_draft
from app.services.ai_operations.commit_coordinator import DraftCommitCoordinator
from app.services.ai_operations.approval_requests import create_retry_ai_approval
from app.services.ai_operations.executor import execute_ai_operation_draft
from app.services.serializers import serialize_ai_operation


REGISTERED_ADAPTERS = ai_revert_adapter_registry.keys


class PolicyFavoriteProvider(BaseChatProvider):
    model_name = "policy-favorite-model"

    def __init__(self, *, expected_row_version: int | None = None) -> None:
        self.expected_row_version = expected_row_version
        self.calls = 0

    def generate(self, *, system: str, user: str) -> ChatProviderResult:
        raise AssertionError("workspace route must use tool calling")

    def generate_with_tools(
        self,
        *,
        system,
        user,
        tools,
        tool_handler,
        message_handler=None,
        max_rounds=8,
        **kwargs,
    ) -> ChatProviderResult:
        del system, user, max_rounds, kwargs
        self.calls += 1
        tool_handler("skill.inject", {"skills": ["food_profile"], "reason": "收藏食物"})
        self.assert_tool_available(tools, "food_profile.create_draft")
        if message_handler is not None:
            message_handler("我来收藏这个食物。")
        draft = {
            "draftType": "food_profile",
            "schemaVersion": "food_profile_operation.v1",
            "action": "set_favorite",
            "targetId": "food-tomato",
            "payload": {"favorite": True},
        }
        evidence = {
            "intentClarity": "explicit_context_resolved",
            "sourceQuotes": [
                {
                    "fields": ["action", "payload.favorite"],
                    "text": "收藏这个",
                }
            ],
            "resolutionSources": [
                {
                    "fields": ["targetId"],
                    "kind": "current_ui_context",
                    "referenceId": "current-ui-context",
                    "entityId": "food-tomato",
                }
            ],
            "ambiguityCodes": [],
            "defaultedFields": [],
        }
        if self.expected_row_version is not None:
            draft["expectedRowVersion"] = self.expected_row_version
        operation_output = tool_handler(
            "food_profile.create_draft",
            {"draft": draft, "intentEvidence": evidence},
        )
        operation_result = operation_output.get("operation_result") if isinstance(operation_output, dict) else None
        if not isinstance(operation_result, dict):
            raise AssertionError("auto-routed draft must return operation_result to the provider")
        if message_handler is not None:
            message_handler("已根据当前结果完成收藏。")
        return ChatProviderResult(
            text="已根据当前结果完成收藏。",
            status="completed",
            model=self.model_name,
        )

    @staticmethod
    def assert_tool_available(tools, name: str) -> None:
        names = {definition.name for definition in tools()}
        if name not in names:
            raise AssertionError(f"missing tool: {name}")


class AIDraftRoutingTestCase(AIAgentInfraTestCase):
    def test_workspace_runner_wires_the_production_revert_registry(self) -> None:
        with self.SessionLocal() as db:
            runner = WorkspaceHarnessRunner(AIApplicationService(db, provider=FakeChatProvider()))

            self.assertEqual(
                runner.progressive_draft_publisher.registered_revert_adapters,
                ai_revert_adapter_registry.keys,
            )

    def _seed_route(self, *, suffix: str, favorite: bool = True) -> tuple[DraftRouteRequest, str]:
        with self.SessionLocal() as db:
            food = db.get(Food, "food-tomato")
            assert food is not None
            conversation = AIApplicationService(db, provider=FakeChatProvider())._get_or_create_conversation(
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=None,
                prompt="收藏这个",
                quick_task=None,
            )
            message = AIMessage(
                id=f"route-message-{suffix}",
                family_id=self.family.id,
                conversation_id=conversation.id,
                role="assistant",
                content="",
                content_type="parts",
                parts=[],
                status="running",
                created_by=self.user.id,
            )
            run = AIAgentRun(
                id=f"route-run-{suffix}",
                family_id=self.family.id,
                conversation_id=conversation.id,
                message_id=message.id,
                agent_key="workspace_orchestrator",
                feature_key="ai_workspace_chat",
                intent="food_profile",
                input_summary="收藏这个",
                context_summary={},
                output_summary="",
                status="running",
                model="fake-model",
                input={"prompt": "收藏这个"},
                output={},
                tool_calls=[],
                created_by=self.user.id,
            )
            message.run_id = run.id
            db.add_all([message, run])
            db.flush()
            payload = {
                "draftType": "food_profile",
                "schemaVersion": "food_profile_operation.v1",
                "action": "set_favorite",
                "targetId": food.id,
                "expectedRowVersion": int(food.row_version),
                "before": {
                    "id": food.id,
                    "favorite": bool(food.favorite),
                },
                "payload": {"favorite": favorite},
            }
            evidence = {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [{"fields": ["action"], "text": "收藏这个"}],
                "resolutionSources": [
                    {
                        "fields": ["targetId", "payload.favorite"],
                        "kind": "conversation_artifact",
                        "referenceId": f"route-source-{suffix}",
                        "entityId": food.id,
                        "rowVersion": 1,
                    }
                ],
                "ambiguityCodes": [],
                "defaultedFields": [],
            }
            request = DraftRouteRequest(
                family_id=self.family.id,
                actor_user_id=self.user.id,
                conversation_id=conversation.id,
                message_id=message.id,
                run_id=run.id,
                draft_type="food_profile",
                payload=payload,
                intent_evidence_input=evidence,
                schema_version="food_profile_operation.v1",
                tool_name="food.create_draft",
                skill_approval_policy="draft_then_policy",
                current_message="收藏这个",
                trusted_resolution_sources={
                    f"route-source-{suffix}": TrustedResolutionSource(
                        kind="conversation_artifact",
                        reference_id=f"route-source-{suffix}",
                        family_id=self.family.id,
                        entity_versions={food.id: 1},
                        entity_values={
                            food.id: {
                                "targetId": food.id,
                                "payload.favorite": favorite,
                            }
                        },
                    )
                },
                continuation={},
            )
            db.commit()
            return request, run.id

    def _route(self, request: DraftRouteRequest, **kwargs):
        with self.SessionLocal() as db:
            route_kwargs = {
                "registered_revert_adapters": REGISTERED_ADAPTERS,
                **kwargs,
            }
            outcome = route_draft(
                db,
                request,
                **route_kwargs,
            )
            db.commit()
            return outcome

    def _policy_request(
        self,
        *,
        suffix: str,
        draft_type: str,
        payload: dict,
        action_key: str,
        current_message: str,
    ) -> tuple[DraftRouteRequest, str]:
        request, run_id = self._seed_route(suffix=suffix)
        source_id = f"route-policy-source-{suffix}"
        subject_id = f"route-policy-subject-{suffix}"
        with self.SessionLocal() as db:
            policy = auto_execution_policy_registry.resolve_policy(
                draft_type=draft_type,
                payload=payload,
            )
            assert policy is not None
            requirements = policy.evidence_requirements(
                db=db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                payload=payload,
            )
            db.commit()
        action_fields = [item.field for item in requirements if item.matcher_key == "explicit_action"]
        fact_requirements = [item for item in requirements if item.matcher_key != "explicit_action"]
        facts = {item.field: item.expected_value for item in fact_requirements}
        evidence = {
            "intentClarity": "explicit_complete",
            "sourceQuotes": [{"fields": action_fields, "text": current_message}],
            "resolutionSources": [{
                "fields": [item.field for item in fact_requirements],
                "kind": "conversation_artifact",
                "referenceId": source_id,
                "entityId": subject_id,
                "rowVersion": 1,
            }],
            "ambiguityCodes": [],
            "defaultedFields": [],
        }
        return replace(
            request,
            draft_type=draft_type,
            payload=payload,
            intent_evidence_input=evidence,
            schema_version=str(payload.get("schemaVersion") or ""),
            tool_name=f"{action_key}.create_draft",
            current_message=current_message,
            trusted_resolution_sources={
                source_id: TrustedResolutionSource(
                    kind="conversation_artifact",
                    reference_id=source_id,
                    family_id=self.family.id,
                    entity_versions={subject_id: 1},
                    entity_values={subject_id: facts},
                )
            },
        ), run_id

    def _seed_rating_no_change_request(self, *, suffix: str) -> tuple[DraftRouteRequest, str, str]:
        with self.SessionLocal() as db:
            meal = MealLog(
                id=f"route-rating-meal-{suffix}",
                family_id=self.family.id,
                date=date.today(),
                meal_type=MealType.DINNER,
                participant_user_ids=[self.user.id],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            entry = MealLogFood(
                id=f"route-rating-entry-{suffix}",
                meal_log_id=meal.id,
                food_id="food-tomato",
                servings=Decimal("1"),
                rating=Decimal("3"),
            )
            db.add_all([meal, entry])
            db.flush()
            payload = normalize_meal_log_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "rate_food",
                    "targetId": meal.id,
                    "expectedRowVersion": int(meal.row_version),
                    "payload": {"foodEntryRatings": [{"id": entry.id, "rating": 3}]},
                },
            )
            db.commit()
        request, run_id = self._policy_request(
            suffix=suffix,
            draft_type="meal_log",
            payload=payload,
            action_key="meal_log.rate_food",
            current_message="给这些食物打 3 分",
        )
        return request, run_id, entry.id

    def _seed_shopping_no_change_request(self, *, suffix: str) -> tuple[DraftRouteRequest, str, str]:
        with self.SessionLocal() as db:
            item = ShoppingListItem(
                id=f"route-shopping-item-{suffix}",
                family_id=self.family.id,
                ingredient_id="ingredient-tomato",
                title="番茄",
                quantity=Decimal("2"),
                unit="个",
                quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                reason="晚餐",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(item)
            db.flush()
            payload = normalize_shopping_list_draft(
                db,
                family_id=self.family.id,
                conversation_id=f"route-shopping-conversation-{suffix}",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [{
                        "operationId": f"route-shopping-operation-{suffix}",
                        "action": "update",
                        "targetId": item.id,
                        "expectedRowVersion": int(item.row_version),
                        "payload": {
                            "title": item.title,
                            "ingredient_id": item.ingredient_id,
                            "food_id": item.food_id,
                            "quantity": 2,
                            "unit": item.unit,
                            "reason": item.reason,
                        },
                    }],
                },
            )
            db.commit()
        request, run_id = self._policy_request(
            suffix=suffix,
            draft_type="shopping_list",
            payload=payload,
            action_key="shopping_list.safe_write",
            current_message="修改购物项",
        )
        return request, run_id, item.id

    def _seed_plan_no_change_request(self, *, suffix: str) -> tuple[DraftRouteRequest, str, str]:
        plan_date = date.today() + timedelta(days=7)
        with self.SessionLocal() as db:
            payload = normalize_meal_plan_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-route-plan-1",
                            "action": "create",
                            "payload": {
                                "date": plan_date.isoformat(),
                                "mealType": "dinner",
                                "title": "番茄小炒",
                                "foodId": "food-tomato",
                            },
                        }
                    ],
                },
            )
            plan = FoodPlanItem(
                id=f"route-plan-item-{suffix}",
                family_id=self.family.id,
                user_id=self.user.id,
                food_id="food-tomato",
                plan_date=plan_date,
                meal_type=MealType.DINNER,
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(plan)
            db.commit()
        request, run_id = self._policy_request(
            suffix=suffix,
            draft_type="meal_plan",
            payload=payload,
            action_key="meal_plan.simple_create",
            current_message="把这些安排到计划",
        )
        return request, run_id, plan.id

    def _assert_no_change_route(self, request: DraftRouteRequest, run_id: str) -> None:
        outcome = self._route(request)
        self.assertEqual(outcome.status, "no_change")
        self.assertIsNone(outcome.operation_id)
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            assert run is not None
            self.assertTrue(run.auto_execution_attempted)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 0)

    def _route_after_final_evaluation_mutation(
        self,
        request: DraftRouteRequest,
        *,
        mutate,
    ):
        class MutatingPolicyRegistry:
            def __init__(self) -> None:
                self.evaluation_count = 0

            def resolve_policy(self, **kwargs):
                return auto_execution_policy_registry.resolve_policy(**kwargs)

            def evaluate_draft(self, **kwargs):
                self.evaluation_count += 1
                result = auto_execution_policy_registry.evaluate_draft(**kwargs)
                if self.evaluation_count == 1:
                    mutate(kwargs["db"])
                    kwargs["db"].flush()
                return result

            def recheck_no_change_under_lock(self, **kwargs):
                return auto_execution_policy_registry.recheck_no_change_under_lock(**kwargs)

        return self._route(request, policy_registry=MutatingPolicyRegistry())

    def _assert_race_routes_manual(self, request: DraftRouteRequest, run_id: str, *, mutate) -> None:
        outcome = self._route_after_final_evaluation_mutation(request, mutate=mutate)
        self.assertEqual(outcome.status, "waiting_approval")
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            assert run is not None
            self.assertFalse(run.auto_execution_attempted)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 1)

    def test_manual_policy_creates_exactly_one_approval(self) -> None:
        request, _run_id = self._seed_route(suffix="manual")
        request = replace(request, skill_approval_policy="draft_then_confirm")

        first = self._route(request)
        second = self._route(request)

        self.assertEqual(first.status, "waiting_approval")
        self.assertEqual(second.approval_id, first.approval_id)
        with self.SessionLocal() as db:
            self.assertEqual(db.scalar(select(func.count(AITaskDraft.id))), 1)
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 1)
            self.assertEqual(db.scalar(select(func.count(AIUserApproval.id))), 0)
            draft = db.scalar(select(AITaskDraft))
            self.assertIsNotNone(draft)
            assert draft is not None
            self.assertEqual(draft.status, "pending_confirmation")

    def test_auto_route_creates_no_approval_and_commits_once(self) -> None:
        request, run_id = self._seed_route(suffix="auto")

        first = self._route(request)
        replay = self._route(request)

        self.assertEqual(first.status, "auto_executed")
        self.assertEqual(replay.operation_id, first.operation_id)
        with self.SessionLocal() as db:
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIUserApproval.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 1)
            run = db.get(AIAgentRun, run_id)
            food = db.get(Food, "food-tomato")
            assert run is not None and food is not None
            self.assertTrue(run.auto_execution_attempted)
            self.assertEqual(run.auto_operation_id, first.operation_id)
            self.assertTrue(food.favorite)

    def test_missing_adapter_from_real_runner_scope_fails_closed_to_confirmation(self) -> None:
        request, run_id = self._seed_route(suffix="missing-adapter")

        outcome = self._route(request, registered_revert_adapters=frozenset())

        self.assertEqual(outcome.status, "waiting_approval")
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            draft = db.get(AITaskDraft, outcome.draft_id)
            assert run is not None and draft is not None
            self.assertFalse(run.auto_execution_attempted)
            self.assertIn("revert_adapter_missing", draft.policy_reason_codes)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 1)

    def test_terminal_route_replay_skips_policy_evaluation(self) -> None:
        request, _run_id = self._seed_route(suffix="replay-policy")
        first = self._route(request)

        with (
            patch.object(
                auto_execution_policy_registry,
                "resolve_policy",
                side_effect=AssertionError("policy resolved during replay"),
            ),
            patch.object(
                auto_execution_policy_registry,
                "evaluate_draft",
                side_effect=AssertionError("policy evaluated during replay"),
            ),
        ):
            replay = self._route(request)

        self.assertEqual(replay.status, "auto_executed")
        self.assertEqual(replay.operation_id, first.operation_id)

    def test_no_change_persists_result_and_consumes_attempt_slot(self) -> None:
        with self.SessionLocal() as db:
            food = db.get(Food, "food-tomato")
            assert food is not None
            food.favorite = True
            db.commit()
        request, run_id = self._seed_route(suffix="no-change")

        outcome = self._route(request)

        self.assertEqual(outcome.status, "no_change")
        self.assertIsNone(outcome.operation_id)
        with self.SessionLocal() as db:
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 0)
            run = db.get(AIAgentRun, run_id)
            draft = db.get(AITaskDraft, outcome.draft_id)
            message = db.get(AIMessage, request.message_id)
            assert run is not None and draft is not None and message is not None
            self.assertTrue(run.auto_execution_attempted)
            self.assertEqual(draft.status, "no_change")
            self.assertTrue(any(part.get("type") == "result_card" for part in message.parts))

    def test_no_change_target_change_under_final_lock_downgrades_without_consuming_attempt(self) -> None:
        with self.SessionLocal() as db:
            food = db.get(Food, "food-tomato")
            assert food is not None
            food.favorite = True
            db.commit()
        request, run_id = self._seed_route(suffix="no-change-target-race")

        class MutatingPolicyRegistry:
            def __init__(self) -> None:
                self.evaluation_count = 0

            def resolve_policy(self, **kwargs):
                return auto_execution_policy_registry.resolve_policy(**kwargs)

            def evaluate_draft(self, **kwargs):
                self.evaluation_count += 1
                result = auto_execution_policy_registry.evaluate_draft(**kwargs)
                if self.evaluation_count == 1:
                    food = kwargs["db"].get(Food, request.payload["targetId"])
                    assert food is not None
                    food.favorite = False
                    food.updated_at = food.updated_at + timedelta(seconds=1)
                    kwargs["db"].flush()
                return result

            def recheck_no_change_under_lock(self, **kwargs):
                return auto_execution_policy_registry.recheck_no_change_under_lock(**kwargs)

        outcome = self._route(request, policy_registry=MutatingPolicyRegistry())

        self.assertEqual(outcome.status, "waiting_approval")
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            draft = db.get(AITaskDraft, outcome.draft_id)
            assert run is not None and draft is not None
            self.assertFalse(run.auto_execution_attempted)
            self.assertEqual(draft.execution_route, "manual_confirmation")
            self.assertIn("target_changed_before_no_change", draft.policy_reason_codes)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 1)

    def test_rating_no_change_is_proven_under_target_lock(self) -> None:
        request, run_id, _entry_id = self._seed_rating_no_change_request(suffix="rating-no-change")

        self._assert_no_change_route(request, run_id)

    def test_rating_no_change_race_routes_manual_without_consuming_attempt(self) -> None:
        request, run_id, entry_id = self._seed_rating_no_change_request(suffix="rating-race")

        def mutate(db) -> None:
            entry = db.get(MealLogFood, entry_id)
            assert entry is not None
            entry.rating = Decimal("4")

        self._assert_race_routes_manual(request, run_id, mutate=mutate)

    def test_shopping_no_change_is_proven_under_target_lock(self) -> None:
        request, run_id, _item_id = self._seed_shopping_no_change_request(suffix="shopping-no-change")

        self._assert_no_change_route(request, run_id)

    def test_shopping_no_change_race_routes_manual_without_consuming_attempt(self) -> None:
        request, run_id, item_id = self._seed_shopping_no_change_request(suffix="shopping-race")

        def mutate(db) -> None:
            item = db.get(ShoppingListItem, item_id)
            assert item is not None
            item.quantity = Decimal("3")

        self._assert_race_routes_manual(request, run_id, mutate=mutate)

    def test_simple_plan_no_change_is_proven_under_target_lock(self) -> None:
        request, run_id, _plan_id = self._seed_plan_no_change_request(suffix="plan-no-change")

        self._assert_no_change_route(request, run_id)

    def test_simple_plan_no_change_race_routes_manual_without_consuming_attempt(self) -> None:
        request, run_id, plan_id = self._seed_plan_no_change_request(suffix="plan-race")

        def mutate(db) -> None:
            plan = db.get(FoodPlanItem, plan_id)
            assert plan is not None
            plan.status = "cooked"

        self._assert_race_routes_manual(request, run_id, mutate=mutate)

    def test_final_authorization_failure_downgrades_before_business_write(self) -> None:
        request, _run_id = self._seed_route(suffix="downgrade")

        def authorization_resolver(*args, **kwargs):
            return EffectiveAuthorization(
                enabled=False,
                source=None,
                snapshot={"source": None},
                reason_codes=("action_not_allowed",),
            )

        outcome = self._route(request, authorization_resolver=authorization_resolver)

        self.assertEqual(outcome.status, "waiting_approval")
        with self.SessionLocal() as db:
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 1)
            self.assertFalse(db.get(Food, "food-tomato").favorite)

    def test_second_auto_attempt_routes_to_manual(self) -> None:
        request, run_id = self._seed_route(suffix="second")
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            assert run is not None
            run.auto_execution_attempted = True
            db.commit()

        outcome = self._route(request)

        self.assertEqual(outcome.status, "waiting_approval")
        with self.SessionLocal() as db:
            draft = db.get(AITaskDraft, outcome.draft_id)
            assert draft is not None
            self.assertIn("auto_execution_already_attempted", draft.policy_reason_codes)

    def test_recoverable_domain_validation_error_degrades_to_editable_approval(self) -> None:
        request, run_id = self._seed_route(suffix="validation-degrade")
        raw_secret = "RAW-INTERNAL-VALIDATION-DETAIL"

        with patch(
            "app.services.ai_operations.commit_coordinator.execute_ai_operation_draft",
            side_effect=ValueError(raw_secret),
        ):
            outcome = self._route(request)

        self.assertEqual(outcome.status, "waiting_approval")
        self.assertIsNotNone(outcome.approval_id)
        self.assertIsNone(outcome.operation_id)
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            draft = db.get(AITaskDraft, outcome.draft_id)
            approval = db.get(AIApprovalRequest, outcome.approval_id)
            assert run is not None and draft is not None and approval is not None
            self.assertTrue(run.auto_execution_attempted)
            self.assertIsNone(run.auto_operation_id)
            self.assertEqual(draft.status, "pending_confirmation")
            self.assertEqual(draft.execution_route, "manual_confirmation")
            self.assertIn("policy_commit_validation_degraded", draft.policy_reason_codes)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 1)
            failure_summary = approval.request_payload.get("failureSummary")
            self.assertIsInstance(failure_summary, dict)
            self.assertNotIn(raw_secret, json.dumps(failure_summary, ensure_ascii=False))
            summaries = failure_summary.get("failedOperationSummaries") or []
            self.assertEqual(len(summaries), 1)
            self.assertEqual(summaries[0]["targetId"], "food-tomato")
            self.assertEqual(summaries[0]["currentValue"]["id"], "food-tomato")
            self.assertTrue(summaries[0]["recoveryHint"])

            # Because the inner savepoint rolled back with zero failed AIOperation,
            # subsequent manual approval on the same draft version succeeds cleanly.
            value_key = approval.field_schema[0]["name"]
            service = AIApplicationService(db, provider=FakeChatProvider())
            decided = service.decide_approval(
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=request.conversation_id,
                approval_id=approval.id,
                decision="approved",
                draft_version=draft.version,
                values={value_key: dict(draft.payload)},
            )
            db.commit()
            self.assertEqual(decided["draft"]["status"], "executed")
            self.assertEqual(decided["operation"]["status"], "completed")
            self.assertTrue(db.get(Food, "food-tomato").favorite)

    def test_stale_row_version_conflict_degrades_to_approval_with_current_value_and_preserves_occ(self) -> None:
        request, run_id = self._seed_route(suffix="conflict-degrade")
        raw_secret = "PRIVATE-STALE-ROW-VERSION-DETAIL"

        with self.SessionLocal() as db:
            food = db.get(Food, "food-tomato")
            assert food is not None
            food.row_version += 1
            db.commit()

        with patch(
            "app.services.ai_operations.commit_coordinator.execute_ai_operation_draft",
            side_effect=AIConflictError(raw_secret),
        ):
            outcome = self._route(request)

        self.assertEqual(outcome.status, "waiting_approval")
        self.assertIsNotNone(outcome.approval_id)
        self.assertIsNone(outcome.operation_id)
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            draft = db.get(AITaskDraft, outcome.draft_id)
            approval = db.get(AIApprovalRequest, outcome.approval_id)
            assert run is not None and draft is not None and approval is not None
            self.assertTrue(run.auto_execution_attempted)
            self.assertIsNone(run.auto_operation_id)
            self.assertEqual(draft.status, "pending_confirmation")
            self.assertEqual(draft.execution_route, "manual_confirmation")
            self.assertIn("policy_commit_conflict_degraded", draft.policy_reason_codes)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 1)
            failure_summary = approval.request_payload.get("failureSummary")
            self.assertIsInstance(failure_summary, dict)
            self.assertNotIn(raw_secret, json.dumps(failure_summary, ensure_ascii=False))
            summaries = failure_summary.get("failedOperationSummaries") or []
            self.assertEqual(len(summaries), 1)
            self.assertEqual(summaries[0]["targetId"], "food-tomato")
            self.assertEqual(summaries[0]["currentValue"]["id"], "food-tomato")
            self.assertEqual(summaries[0]["currentValue"]["label"], "番茄小炒")
            self.assertIn("变化", summaries[0]["recoveryHint"])

            # Replaying the exact same route returns the same approval without re-attempting commit.
            replayed = route_draft(
                db,
                request,
                registered_revert_adapters=REGISTERED_ADAPTERS,
            )
            self.assertEqual(replayed.status, "waiting_approval")
            self.assertEqual(replayed.approval_id, outcome.approval_id)

            # Strict OCC still blocks forging expectedRowVersion; user can safely reject after inspecting currentValue.
            food = db.get(Food, "food-tomato")
            assert food is not None
            value_key = approval.field_schema[0]["name"]
            service = AIApplicationService(db, provider=FakeChatProvider())
            with self.assertRaisesRegex(ValueError, "版本基线"):
                service.decide_approval(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=request.conversation_id,
                    approval_id=approval.id,
                    decision="approved",
                    draft_version=draft.version,
                    values={value_key: {**draft.payload, "expectedRowVersion": int(food.row_version)}},
                )
            rejected = service.decide_approval(
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=request.conversation_id,
                approval_id=approval.id,
                decision="rejected",
                draft_version=draft.version,
                values={value_key: dict(draft.payload)},
            )
            db.commit()
            self.assertEqual(rejected["draft"]["status"], "rejected")
            self.assertFalse(db.get(Food, "food-tomato").favorite)

    def test_idempotency_key_reused_conflict_stays_execution_failed_without_approval(self) -> None:
        from app.repos.meal_log_record_operations import (
            IDEMPOTENCY_KEY_REUSED_CODE,
            IDEMPOTENCY_KEY_REUSED_MESSAGE,
            RECORD_OPERATION_REVERTED_CODE,
            RECORD_OPERATION_REVERTED_MESSAGE,
            MealRecordIdempotencyError,
        )

        for suffix, exc, expected_code in (
            (
                "idempotency-reused-ai-conflict",
                AIConflictError(
                    "相同请求标识已用于不同内容",
                    code="idempotency_key_reused",
                    recovery_hint="请重新生成新的草稿后再提交",
                ),
                "idempotency_key_reused",
            ),
            (
                "idempotency-reused-meal-ledger",
                MealRecordIdempotencyError(
                    IDEMPOTENCY_KEY_REUSED_CODE,
                    IDEMPOTENCY_KEY_REUSED_MESSAGE,
                ),
                "idempotency_key_reused",
            ),
            (
                "record-reverted-meal-ledger",
                MealRecordIdempotencyError(
                    RECORD_OPERATION_REVERTED_CODE,
                    RECORD_OPERATION_REVERTED_MESSAGE,
                ),
                "record_operation_reverted",
            ),
        ):
            with self.subTest(suffix=suffix):
                request, run_id = self._seed_route(suffix=suffix)
                with patch(
                    "app.services.ai_operations.commit_coordinator.execute_ai_operation_draft",
                    side_effect=exc,
                ):
                    outcome = self._route(request)

                self.assertEqual(outcome.status, "execution_failed")
                with self.SessionLocal() as db:
                    run = db.get(AIAgentRun, run_id)
                    draft = db.get(AITaskDraft, outcome.draft_id)
                    operation = db.get(AIOperation, outcome.operation_id)
                    assert run is not None and draft is not None and operation is not None
                    self.assertTrue(run.auto_execution_attempted)
                    self.assertEqual(draft.status, "execution_failed")
                    self.assertEqual(operation.error_code, expected_code)
                    self.assertEqual(
                        db.scalar(
                            select(func.count(AIApprovalRequest.id)).where(
                                AIApprovalRequest.draft_id == draft.id
                            )
                        ),
                        0,
                    )

    def test_conjunction_cross_item_shopping_quote_degrades_to_manual_without_writing_item(self) -> None:
        from app.models.domain import Ingredient, ShoppingListItem

        with self.SessionLocal() as db:
            tomato = db.get(Ingredient, "ingredient-tomato")
            assert tomato is not None
            conversation = AIApplicationService(db, provider=FakeChatProvider())._get_or_create_conversation(
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=None,
                prompt="买番茄和 2 个苹果",
                quick_task=None,
            )
            message = AIMessage(
                id="route-message-conjunction-shopping",
                family_id=self.family.id,
                conversation_id=conversation.id,
                role="assistant",
                content="",
                content_type="parts",
                parts=[],
                status="running",
                created_by=self.user.id,
            )
            run = AIAgentRun(
                id="route-run-conjunction-shopping",
                family_id=self.family.id,
                conversation_id=conversation.id,
                message_id=message.id,
                agent_key="workspace_orchestrator",
                feature_key="ai_workspace_chat",
                intent="shopping_list",
                input_summary="买番茄和 2 个苹果",
                context_summary={},
                output_summary="",
                status="running",
                model="fake-model",
                input={"prompt": "买番茄和 2 个苹果"},
                output={},
                tool_calls=[],
                created_by=self.user.id,
            )
            message.run_id = run.id
            db.add_all([message, run])
            db.commit()
            request = DraftRouteRequest(
                family_id=self.family.id,
                actor_user_id=self.user.id,
                conversation_id=conversation.id,
                message_id=message.id,
                run_id=run.id,
                draft_type="shopping_list",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-conj-1",
                            "action": "create",
                            "payload": {
                                "title": tomato.name,
                                "ingredient_id": tomato.id,
                                "food_id": None,
                                "quantity": 2,
                                "unit": "个",
                                "quantity_mode": "track_quantity",
                                "display_label": None,
                                "reason": "",
                            },
                        }
                    ],
                    "sourceDraftId": None,
                },
                intent_evidence_input={
                    "intentClarity": "explicit_complete",
                    "sourceQuotes": [
                        {
                            "fields": ["action", "operations[0].payload.quantity", "operations[0].payload.unit"],
                            "text": "买番茄和 2 个苹果",
                        }
                    ],
                    "resolutionSources": [
                        {
                            "fields": ["operations[0].payload.ingredient_id"],
                            "kind": "tool_result",
                            "referenceId": "call-resolve-tomato",
                            "entityId": tomato.id,
                            "rowVersion": int(tomato.row_version),
                        }
                    ],
                    "ambiguityCodes": [],
                    "defaultedFields": [],
                },
                schema_version="shopping_list_operation.v1",
                tool_name="shopping.create_draft",
                skill_approval_policy="draft_then_policy",
                current_message="买番茄和 2 个苹果",
                trusted_resolution_sources={
                    "call-resolve-tomato": TrustedResolutionSource(
                        kind="tool_result",
                        reference_id="call-resolve-tomato",
                        family_id=self.family.id,
                        entity_versions={tomato.id: int(tomato.row_version)},
                        entity_values={tomato.id: {"entity_id": tomato.id, "text": tomato.name}},
                    )
                },
                continuation={},
            )

        outcome = self._route(request)
        self.assertEqual(outcome.status, "waiting_approval")
        with self.SessionLocal() as db:
            draft = db.get(AITaskDraft, outcome.draft_id)
            assert draft is not None
            self.assertNotIn("action_not_allowed", draft.policy_reason_codes)
            self.assertEqual(
                db.scalar(
                    select(func.count(ShoppingListItem.id)).where(
                        ShoppingListItem.family_id == self.family.id,
                        ShoppingListItem.ingredient_id == "ingredient-tomato",
                    )
                ),
                0,
            )

    def test_failed_route_is_checkpointed_and_published_once_without_raw_exception(self) -> None:
        request, _run_id = self._seed_route(suffix="failure-checkpoint")
        sentinel = "PRIVATE-DOMAIN-FAILURE-failure-checkpoint"
        checkpointed = False
        emitted_events: list[tuple[bool, dict]] = []

        with self.SessionLocal() as db:
            service = AIApplicationService(db, provider=FakeChatProvider())

            def commit_stream_checkpoint(_state, *, run_status):
                nonlocal checkpointed
                self.assertEqual(run_status, "execution_failed")
                db.flush()
                message = db.get(AIMessage, request.message_id)
                assert message is not None
                failure_parts = [
                    part
                    for part in message.parts
                    if part.get("type") == "result_card"
                    and part.get("card", {}).get("data", {}).get("errorCode")
                ]
                self.assertEqual(len(failure_parts), 1)
                db.commit()
                checkpointed = True
                return True

            def progress_writer(event: dict) -> None:
                emitted_events.append((checkpointed, event))

            publisher = ProgressiveDraftPublisher(
                db=db,
                service=service,
                cancel_requested=lambda _run_id: False,
                commit_stream_checkpoint=commit_stream_checkpoint,
                optional_stream_writer=lambda: object(),
                persistent_progress_writer=lambda _writer, _state: progress_writer,
                registered_revert_adapters=REGISTERED_ADAPTERS,
            )
            publish = publisher.create_publisher(
                {
                    "family_id": request.family_id,
                    "user_id": request.actor_user_id,
                    "conversation_id": request.conversation_id,
                    "run_id": request.run_id,
                    "assistant_message_id": request.message_id,
                    "message": request.current_message,
                }
            )
            with patch(
                "app.services.ai_operations.commit_coordinator.execute_ai_operation_draft",
                side_effect=RuntimeError(sentinel),
            ):
                published = publish(
                    {
                        "draft_type": request.draft_type,
                        "payload": request.payload,
                        "schema_version": request.schema_version,
                        "tool": request.tool_name,
                        "skill_approval_policy": request.skill_approval_policy,
                        "intent_evidence_input": request.intent_evidence_input,
                        "trusted_resolution_sources": request.trusted_resolution_sources,
                        "continuation": request.continuation,
                    }
                )

            self.assertEqual(published["route_status"], "execution_failed")
            self.assertEqual(len(emitted_events), 1)
            self.assertTrue(emitted_events[0][0])
            self.assertEqual(emitted_events[0][1]["event"], "message_part")
            message = db.get(AIMessage, request.message_id)
            operation = db.get(AIOperation, published["operation_id"])
            assert message is not None and operation is not None
            failure_parts = [
                part
                for part in message.parts
                if part.get("type") == "result_card"
                and part.get("card", {}).get("data", {}).get("errorCode")
            ]
            failure_artifacts = [
                artifact
                for artifact in (message.message_metadata or {}).get("artifacts") or []
                if artifact.get("type") == "ai_operation_result" and artifact.get("status") == "failed"
            ]
            self.assertEqual(len(failure_parts), 1)
            self.assertEqual(len(failure_artifacts), 1)
            self.assertEqual(failure_artifacts[0]["id"], f"ai_operation_result:{published['draft_id']}")
            self.assertEqual(failure_artifacts[0]["kind"], "operation_result")
            self.assertEqual(failure_parts[0]["card"]["data"]["errorCode"], "draft_commit_domain_failed")
            self.assertTrue(failure_parts[0]["card"]["data"]["recoveryHint"])
            public_and_persisted_surface = json.dumps(
                {
                    "operation": serialize_ai_operation(operation),
                    "message_content": message.content,
                    "message_parts": message.parts,
                    "message_artifacts": (message.message_metadata or {}).get("artifacts"),
                    "route_outcome": published["route_outcome"],
                },
                ensure_ascii=False,
                default=str,
            )
            self.assertNotIn(sentinel, public_and_persisted_surface)
            self.assertEqual(operation.error_message, "操作未能完成，请稍后重新生成草稿")

    def test_cancellation_wins_before_draft_or_business_write(self) -> None:
        request, run_id = self._seed_route(suffix="cancel")
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            assert run is not None
            run.status = "cancelling"
            db.add(
                AIRunCancelRequest(
                    family_id=self.family.id,
                    run_id=run.id,
                    requested_by=self.user.id,
                    status="requested",
                    outcome_code="cancel_requested",
                )
            )
            db.commit()

        with self.assertRaises(AIExecutionCancelled):
            self._route(request)

        with self.SessionLocal() as db:
            self.assertEqual(db.scalar(select(func.count(AITaskDraft.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 0)

    def test_continuation_is_always_manual_and_does_not_consume_attempt(self) -> None:
        request, run_id = self._seed_route(suffix="continuation")
        request = replace(request, continuation={"workflowId": "wf", "stepKey": "one"})

        outcome = self._route(request)

        self.assertEqual(outcome.status, "waiting_approval")
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            draft = db.get(AITaskDraft, outcome.draft_id)
            assert run is not None and draft is not None
            self.assertFalse(run.auto_execution_attempted)
            self.assertIn("continuation_not_allowed", draft.policy_reason_codes)

    def test_route_rejects_intent_evidence_inside_committed_payload(self) -> None:
        request, _run_id = self._seed_route(suffix="embedded-evidence")
        request = replace(
            request,
            payload={**request.payload, "intentEvidence": request.intent_evidence_input},
        )

        with self.assertRaisesRegex(AIConflictError, "意图证据"):
            self._route(request)

        with self.SessionLocal() as db:
            self.assertEqual(db.scalar(select(func.count(AITaskDraft.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 0)

    def test_malformed_draft_without_route_or_approval_keeps_guard(self) -> None:
        request, _run_id = self._seed_route(suffix="malformed")
        with self.SessionLocal() as db:
            runner = WorkspaceHarnessRunner(AIApplicationService(db, provider=FakeChatProvider()))
            result = SkillResult(
                text="",
                drafts=[
                    {
                        "draft_type": request.draft_type,
                        "payload": request.payload,
                        "schema_version": request.schema_version,
                        "draft_id": "missing-routed-draft",
                        "route_status": "auto_executed",
                    }
                ],
                status="completed",
            )

            with self.assertRaisesRegex(RuntimeError, "没有创建确认请求"):
                runner.orchestrator_node.next_state_resolver.resolve(
                    {
                        "family_id": request.family_id,
                        "user_id": request.actor_user_id,
                        "conversation_id": request.conversation_id,
                        "run_id": request.run_id,
                        "assistant_message_id": request.message_id,
                        "message": request.current_message,
                    },
                    result=result,
                    finish_graph_span=lambda *_args, **_kwargs: None,
                )

    def test_final_persister_never_recreates_approval_for_auto_draft(self) -> None:
        request, _run_id = self._seed_route(suffix="persister")
        outcome = self._route(request)
        with self.SessionLocal() as db:
            runner = WorkspaceHarnessRunner(AIApplicationService(db, provider=FakeChatProvider()))
            persisted = runner.assistant_result_persister.persist(
                {
                    "family_id": request.family_id,
                    "user_id": request.actor_user_id,
                    "conversation_id": request.conversation_id,
                    "run_id": request.run_id,
                    "assistant_message_id": request.message_id,
                    "message": request.current_message,
                },
                SkillResult(
                    text="已收藏。",
                    drafts=[
                        {
                            "draft_type": request.draft_type,
                            "payload": request.payload,
                            "schema_version": request.schema_version,
                            "draft_id": outcome.draft_id,
                            "operation_id": outcome.operation_id,
                        }
                    ],
                    status="completed",
                ),
                skill_key=None,
            )
            db.commit()
            self.assertEqual(persisted.status, "completed")
            self.assertEqual(persisted.approval_ids, [])
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 0)

    def test_final_persister_keeps_live_timeline_order_around_auto_execution_result(self) -> None:
        request, _run_id = self._seed_route(suffix="persister-timeline")
        with self.SessionLocal() as db:
            AITimelineService(db).append_part(
                family_id=request.family_id,
                conversation_id=request.conversation_id,
                run_id=request.run_id,
                message_id=request.message_id,
                part={
                    "id": "live-explanation",
                    "type": "text",
                    "text": "我会把你选中的食物设为收藏。",
                },
                created_by=request.actor_user_id,
            )
            db.commit()
        outcome = self._route(request)
        with self.SessionLocal() as db:
            runner = WorkspaceHarnessRunner(AIApplicationService(db, provider=FakeChatProvider()))
            runner.assistant_result_persister.persist(
                {
                    "family_id": request.family_id,
                    "user_id": request.actor_user_id,
                    "conversation_id": request.conversation_id,
                    "run_id": request.run_id,
                    "assistant_message_id": request.message_id,
                    "message": request.current_message,
                },
                SkillResult(
                    text="我会把你选中的食物设为收藏。",
                    streamed_text_part_id="live-explanation",
                    drafts=[
                        {
                            "draft_type": request.draft_type,
                            "payload": request.payload,
                            "schema_version": request.schema_version,
                            "draft_id": outcome.draft_id,
                            "operation_id": outcome.operation_id,
                        }
                    ],
                    status="completed",
                ),
                skill_key=None,
            )
            db.commit()
            persisted_message = db.get(AIMessage, request.message_id)
            assert persisted_message is not None

            visible_part_types = [
                part.get("type")
                for part in persisted_message.parts
                if part.get("type") in {"text", "result_card"}
            ]
            self.assertEqual(visible_part_types, ["text", "result_card"])
            self.assertEqual(sum(part.get("type") == "result_card" for part in persisted_message.parts), 1)
            events = list(
                db.scalars(
                    select(AIConversationEvent)
                    .where(AIConversationEvent.conversation_id == request.conversation_id)
                    .order_by(AIConversationEvent.sequence.asc())
                )
            )
            self.assertEqual(
                [(event.event_type, event.part_id) for event in events[:2]],
                [
                    ("part.appended", "live-explanation"),
                    ("part.appended", f"operation-result-part:{outcome.draft_id}"),
                ],
            )

    def test_final_persister_never_recreates_approval_for_no_change_draft(self) -> None:
        with self.SessionLocal() as db:
            food = db.get(Food, "food-tomato")
            assert food is not None
            food.favorite = True
            db.commit()
        request, _run_id = self._seed_route(suffix="persister-no-change")
        outcome = self._route(request)

        with self.SessionLocal() as db:
            runner = WorkspaceHarnessRunner(AIApplicationService(db, provider=FakeChatProvider()))
            persisted = runner.assistant_result_persister.persist(
                {
                    "family_id": request.family_id,
                    "user_id": request.actor_user_id,
                    "conversation_id": request.conversation_id,
                    "run_id": request.run_id,
                    "assistant_message_id": request.message_id,
                    "message": request.current_message,
                },
                SkillResult(
                    text="当前已经收藏。",
                    drafts=[
                        {
                            "draft_type": request.draft_type,
                            "payload": request.payload,
                            "schema_version": request.schema_version,
                            "draft_id": outcome.draft_id,
                        }
                    ],
                    status="completed",
                ),
                skill_key=None,
            )
            db.commit()

            self.assertEqual(persisted.status, "completed")
            self.assertEqual(persisted.approval_ids, [])
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 0)
            message = db.get(AIMessage, request.message_id)
            assert message is not None
            self.assertEqual(sum(part.get("type") == "result_card" for part in message.parts), 1)

    def test_full_runner_auto_route_fills_server_version_and_finishes_without_pending_card(self) -> None:
        with self.SessionLocal() as db:
            food = db.get(Food, "food-tomato")
            assert food is not None
            provider = PolicyFavoriteProvider()
            runner = WorkspaceHarnessRunner(AIApplicationService(db, provider=provider))
            runner.skill_registry.get("food_profile").manifest.approval_policy = "draft_then_policy"

            response = runner.invoke_user_message(
                family_id=self.family.id,
                user_id=self.user.id,
                message="收藏这个",
                subject={"source": "food_page", "food_id": food.id},
            )
            db.commit()

            self.assertEqual(response["run"]["status"], "completed")
            self.assertEqual(response["included"]["approvals"], [])
            self.assertTrue(db.get(Food, food.id).favorite)
            self.assertFalse(
                any(part.get("type") in {"draft", "approval_request"} for part in response["message"]["parts"])
            )
            self.assertTrue(
                any(part.get("type") == "result_card" for part in response["message"]["parts"])
            )
            visible_text = "".join(
                str(part.get("text") or "")
                for part in response["message"]["parts"]
                if part.get("type") == "text"
            )
            self.assertIn("已根据当前结果完成收藏。", visible_text)
            self.assertNotIn("符合服务端开放的低风险规则", visible_text)

    def test_policy_auto_favorite_uses_idempotent_set_after_unrelated_food_change(self) -> None:
        request, run_id = self._seed_route(suffix="favorite-unrelated-change", favorite=True)
        with self.SessionLocal() as db:
            food = db.get(Food, "food-tomato")
            assert food is not None
            food.notes = "用户在草稿生成后补充的备注"
            food.updated_at = food.updated_at + timedelta(seconds=1)
            db.commit()

        outcome = self._route(request)

        self.assertEqual(outcome.status, "auto_executed")
        self.assertEqual(outcome.operation_id is not None, True)
        with self.SessionLocal() as db:
            food = db.get(Food, "food-tomato")
            assert food is not None
            self.assertTrue(food.favorite)
            run = db.get(AIAgentRun, run_id)
            assert run is not None
            self.assertEqual(run.auto_operation_id, outcome.operation_id)

    def test_policy_pending_retry_recovers_same_run_without_prompt_replay(self) -> None:
        request, run_id = self._seed_route(suffix="retry-auto")
        transient = OperationalError("UPDATE foods", {}, Exception(2006, "server has gone away"))
        with patch(
            "app.services.ai_operations.commit_coordinator.execute_ai_operation_draft",
            side_effect=transient,
        ):
            outcome = self._route(request)
        self.assertEqual(outcome.status, "execution_failed")
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            draft = db.get(AITaskDraft, outcome.draft_id)
            assert run is not None and draft is not None
            run.status = "failed"
            expected_hash = draft.payload_hash
            db.commit()
            service = AIApplicationService(db, provider=FakeChatProvider())
            with patch.object(service, "chat", side_effect=AssertionError("provider replayed")):
                response = service.retry_run(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    run_id=run_id,
                )
            db.commit()
            self.assertEqual(response["run"]["id"], run_id)
            self.assertEqual(db.get(AITaskDraft, draft.id).payload_hash, expected_hash)
            self.assertEqual(db.scalar(select(func.count(AITaskDraft.id))), 1)
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 0)

    def test_policy_non_retryable_database_failure_is_terminal_and_never_replays_prompt(self) -> None:
        request, run_id = self._seed_route(suffix="non-retryable-terminal")
        sentinel = "PRIVATE-NON-RETRYABLE-SQL"
        non_retryable = OperationalError(
            f"SELECT {sentinel} FROM foods",
            {},
            Exception(1054, sentinel),
        )
        with patch(
            "app.services.ai_operations.commit_coordinator.execute_ai_operation_draft",
            side_effect=non_retryable,
        ):
            try:
                outcome = self._route(request)
            except OperationalError as exc:
                self.fail(f"non-retryable OperationalError escaped auto routing: {exc.__class__.__name__}")

        self.assertEqual(outcome.status, "execution_failed")
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            draft = db.get(AITaskDraft, outcome.draft_id)
            operation = db.get(AIOperation, outcome.operation_id)
            message = db.get(AIMessage, request.message_id)
            assert run is not None and draft is not None and operation is not None and message is not None
            self.assertEqual(draft.status, "execution_failed")
            self.assertEqual(operation.status, "failed")
            self.assertEqual(operation.error_code, "draft_commit_database_error")
            self.assertEqual(operation.error_message, "数据库写入失败，请稍后重试")
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 0)
            persisted_surface = json.dumps(
                {
                    "operation": serialize_ai_operation(operation),
                    "message_parts": message.parts,
                    "message_artifacts": (message.message_metadata or {}).get("artifacts"),
                    "projection": outcome.projection,
                },
                ensure_ascii=False,
                default=str,
            )
            self.assertNotIn(sentinel, persisted_surface)

            run.status = "failed"
            db.commit()
            service = AIApplicationService(db, provider=FakeChatProvider())
            with patch.object(service, "chat", side_effect=AssertionError("provider replayed")):
                response = service.retry_run(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    run_id=run_id,
                )

            self.assertEqual(response["run"]["id"], run_id)
            self.assertEqual(response["message"]["id"], request.message_id)
            self.assertEqual(db.scalar(select(func.count(AIAgentRun.id))), 1)
            self.assertEqual(db.scalar(select(func.count(AITaskDraft.id))), 1)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 1)
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 0)

    def test_terminalization_second_failure_blocks_retry_when_pending_draft_survives(self) -> None:
        request, run_id = self._seed_route(suffix="terminalization-pending-blocked")
        terminal_error = OperationalError(
            "UPDATE foods",
            {},
            Exception(1054, "terminal write failed"),
        )
        second_error = OperationalError(
            "INSERT ai_operations",
            {},
            Exception(1054, "terminalization failed"),
        )
        from app.services.ai_operations import routing

        real_create_draft = routing._create_draft

        def create_and_commit_draft(db, **kwargs):
            draft = real_create_draft(db, **kwargs)
            db.commit()
            return draft

        with (
            patch.object(routing, "_create_draft", side_effect=create_and_commit_draft),
            patch(
                "app.services.ai_operations.commit_coordinator.execute_ai_operation_draft",
                side_effect=terminal_error,
            ),
            patch.object(
                routing.DraftCommitCoordinator,
                "_persist_failed_execution",
                side_effect=second_error,
            ),
            self.assertRaises(AIConflictError),
        ):
            self._route(request)

        self._assert_terminalization_blocked_retry(
            request=request,
            run_id=run_id,
            expected_draft_count=1,
        )

    def test_terminalization_second_failure_blocks_retry_after_draft_rollback(self) -> None:
        request, run_id = self._seed_route(suffix="terminalization-rollback-blocked")
        terminal_error = OperationalError(
            "UPDATE foods",
            {},
            Exception(1054, "terminal write failed"),
        )
        second_error = OperationalError(
            "INSERT ai_operations",
            {},
            Exception(1054, "terminalization failed"),
        )
        with (
            patch(
                "app.services.ai_operations.commit_coordinator.execute_ai_operation_draft",
                side_effect=terminal_error,
            ),
            patch.object(
                DraftCommitCoordinator,
                "_persist_failed_execution",
                side_effect=second_error,
            ),
            self.assertRaises(AIConflictError),
        ):
            self._route(request)

        self._assert_terminalization_blocked_retry(
            request=request,
            run_id=run_id,
            expected_draft_count=0,
        )

    def test_full_runner_fences_auto_execution_when_independent_blocker_write_fails(self) -> None:
        run_id = "route-run-full-terminalization-fallback"
        with self.SessionLocal() as db:
            food = db.get(Food, "food-tomato")
            assert food is not None
            expected_row_version = int(food.row_version)
            provider = PolicyFavoriteProvider(expected_row_version=expected_row_version)
            runner = WorkspaceHarnessRunner(AIApplicationService(db, provider=provider))
            runner.skill_registry.get("food_profile").manifest.approval_policy = "draft_then_policy"
            terminal_error = OperationalError(
                "UPDATE foods",
                {},
                Exception(1054, "terminal write failed"),
            )
            terminalization_error = OperationalError(
                "INSERT ai_operations",
                {},
                Exception(1054, "terminalization failed"),
            )

            def fail_independent_blocker_write(session, **_kwargs):
                session.rollback()
                return False

            with (
                patch(
                    "app.services.ai_operations.commit_coordinator.execute_ai_operation_draft",
                    side_effect=terminal_error,
                ),
                patch.object(
                    DraftCommitCoordinator,
                    "_persist_failed_execution",
                    side_effect=terminalization_error,
                ),
                patch(
                    "app.services.ai_operations.commit_coordinator.persist_run_auto_execution_blocked_after_rollback",
                    side_effect=fail_independent_blocker_write,
                ),
            ):
                response = runner.invoke_user_message(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    message="收藏这个",
                    client_run_id=run_id,
                    subject={"source": "food_page", "food_id": food.id},
                )

            self.assertEqual(provider.calls, 1)
            assistant_message_id = response["message"]["id"]
            persisted_run = db.get(AIAgentRun, run_id)
            assistant_message = db.get(AIMessage, assistant_message_id)
            conversation = db.get(AIConversation, persisted_run.conversation_id) if persisted_run else None
            assert persisted_run is not None and assistant_message is not None and conversation is not None
            blocked = (persisted_run.context_summary or {}).get("autoExecutionBlocked")
            blocked_parts = [
                part
                for part in assistant_message.parts or []
                if isinstance(part, dict)
                and isinstance(part.get("card"), dict)
                and part["card"].get("data", {}).get("errorCode") == "draft_terminalization_failed"
            ]
            self.assertTrue(persisted_run.auto_execution_attempted)
            self.assertEqual(persisted_run.status, "failed")
            self.assertEqual(persisted_run.error_code, "draft_terminalization_failed")
            self.assertEqual(
                blocked,
                {
                    "errorCode": "draft_terminalization_failed",
                    "message": "自动执行结果未能安全保存，已停止继续重试",
                    "recoveryHint": "retry_later_or_contact_support",
                },
            )
            self.assertEqual((persisted_run.output or {}).get("autoExecutionBlocked"), blocked)
            self.assertEqual(len((persisted_run.output or {}).get("cards", [])), 1)
            self.assertEqual(assistant_message.status, "failed")
            self.assertEqual(len(blocked_parts), 1)
            self.assertEqual(conversation.last_run_status, "failed")
            self.assertNotIn("activeRunId", conversation.context or {})
            self.assertEqual(db.scalar(select(func.count(AITaskDraft.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 0)

            counts_before = {
                model.__name__: db.scalar(select(func.count(model.id)))
                for model in (AIAgentRun, AIMessage, AITaskDraft, AIApprovalRequest, AIOperation)
            }
            provider.calls = 0
            retry_response = AIApplicationService(db, provider=provider).retry_run(
                family_id=self.family.id,
                user_id=self.user.id,
                run_id=run_id,
            )
            counts_after = {
                model.__name__: db.scalar(select(func.count(model.id)))
                for model in (AIAgentRun, AIMessage, AITaskDraft, AIApprovalRequest, AIOperation)
            }
            self.assertEqual(provider.calls, 0)
            self.assertEqual(retry_response["run"]["id"], run_id)
            self.assertEqual(retry_response["message"]["id"], assistant_message_id)
            self.assertEqual(counts_after, counts_before)

    def test_full_runner_keeps_prepared_run_active_when_failure_fence_commit_fails(self) -> None:
        run_id = "route-run-full-terminalization-fallback-rollback"
        conversation_id: str | None = None
        commit_patcher = None
        with self.SessionLocal() as db:
            food = db.get(Food, "food-tomato")
            assert food is not None
            expected_row_version = int(food.row_version)
            provider = PolicyFavoriteProvider(expected_row_version=expected_row_version)
            runner = WorkspaceHarnessRunner(AIApplicationService(db, provider=provider))
            runner.skill_registry.get("food_profile").manifest.approval_policy = "draft_then_policy"
            terminal_error = OperationalError(
                "UPDATE foods",
                {},
                Exception(1054, "terminal write failed"),
            )
            terminalization_error = OperationalError(
                "INSERT ai_operations",
                {},
                Exception(1054, "terminalization failed"),
            )
            fence_commit_error = OperationalError(
                "UPDATE ai_agent_runs",
                {},
                Exception(2006, "failure fence commit unavailable"),
            )

            def fail_independent_blocker_write(session, **_kwargs):
                nonlocal commit_patcher
                session.rollback()
                commit_patcher = patch.object(session, "commit", side_effect=fence_commit_error)
                commit_patcher.start()
                return False

            try:
                with (
                    patch(
                        "app.services.ai_operations.commit_coordinator.execute_ai_operation_draft",
                        side_effect=terminal_error,
                    ),
                    patch.object(
                        DraftCommitCoordinator,
                        "_persist_failed_execution",
                        side_effect=terminalization_error,
                    ),
                    patch(
                        "app.services.ai_operations.commit_coordinator.persist_run_auto_execution_blocked_after_rollback",
                        side_effect=fail_independent_blocker_write,
                    ),
                    self.assertRaisesRegex(
                        RuntimeError,
                        "AI 运行失败状态无法安全保存，请稍后重试",
                    ),
                ):
                    runner.invoke_user_message(
                        family_id=self.family.id,
                        user_id=self.user.id,
                        message="收藏这个",
                        client_run_id=run_id,
                        subject={"source": "food_page", "food_id": food.id},
                    )
            finally:
                if commit_patcher is not None:
                    commit_patcher.stop()

        with self.SessionLocal() as db:
            persisted_run = db.get(AIAgentRun, run_id)
            assert persisted_run is not None and persisted_run.conversation_id is not None
            conversation_id = persisted_run.conversation_id
            self.assertEqual(persisted_run.status, "running")
            self.assertFalse(persisted_run.auto_execution_attempted)
            self.assertNotIn("autoExecutionBlocked", persisted_run.context_summary or {})
            self.assertEqual(db.scalar(select(func.count(AIAgentRun.id))), 1)
            self.assertEqual(db.scalar(select(func.count(AIMessage.id))), 2)
            self.assertEqual(db.scalar(select(func.count(AITaskDraft.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 0)

            recovered_provider = PolicyFavoriteProvider(expected_row_version=expected_row_version)
            service = AIApplicationService(db, provider=recovered_provider)
            with self.assertRaisesRegex(ValueError, "只有失败、fallback 或已取消的任务可以重试"):
                service.retry_run(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    run_id=run_id,
                )
            with self.assertRaisesRegex(AIConflictError, "当前会话已有 AI 任务正在处理中"):
                service.chat(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation_id,
                    message="再试一次",
                )
            self.assertEqual(recovered_provider.calls, 0)
            self.assertEqual(db.scalar(select(func.count(AIAgentRun.id))), 1)
            self.assertEqual(db.scalar(select(func.count(AIMessage.id))), 2)
            self.assertEqual(db.scalar(select(func.count(AITaskDraft.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 0)

    def _assert_terminalization_blocked_retry(
        self,
        *,
        request: DraftRouteRequest,
        run_id: str,
        expected_draft_count: int,
    ) -> None:
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            assert run is not None
            run.status = "failed"
            db.commit()
            counts_before = {
                model.__name__: db.scalar(select(func.count(model.id)))
                for model in (AIAgentRun, AIMessage, AITaskDraft, AIApprovalRequest, AIOperation)
            }
            service = AIApplicationService(db, provider=FakeChatProvider())
            with patch.object(service, "chat", side_effect=AssertionError("provider replayed")) as replay:
                response = service.retry_run(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    run_id=run_id,
                )
            replay.assert_not_called()
            db.commit()

            persisted_run = db.get(AIAgentRun, run_id)
            assert persisted_run is not None
            blocked = (persisted_run.context_summary or {}).get("autoExecutionBlocked")
            self.assertTrue(persisted_run.auto_execution_attempted)
            self.assertEqual(persisted_run.status, "failed")
            self.assertEqual(persisted_run.error_code, "draft_terminalization_failed")
            self.assertEqual(blocked.get("errorCode"), "draft_terminalization_failed")
            self.assertEqual(blocked.get("recoveryHint"), "retry_later_or_contact_support")
            self.assertEqual(response["run"]["id"], run_id)
            self.assertEqual(response["message"]["id"], request.message_id)
            cards = response["included"]["result_cards"]
            blocked_cards = [
                card
                for card in cards
                if card.get("data", {}).get("errorCode") == "draft_terminalization_failed"
            ]
            self.assertEqual(len(blocked_cards), 1)
            self.assertEqual(
                blocked_cards[0]["data"]["recoveryHint"],
                "retry_later_or_contact_support",
            )
            self.assertEqual(db.scalar(select(func.count(AITaskDraft.id))), expected_draft_count)
            counts_after = {
                model.__name__: db.scalar(select(func.count(model.id)))
                for model in (AIAgentRun, AIMessage, AITaskDraft, AIApprovalRequest, AIOperation)
            }
            self.assertEqual(counts_after, counts_before)

    def test_duplicate_policy_retry_executes_domain_write_once(self) -> None:
        request, run_id = self._seed_route(suffix="retry-duplicate")
        transient = OperationalError("UPDATE foods", {}, Exception(2006, "server has gone away"))
        with patch(
            "app.services.ai_operations.commit_coordinator.execute_ai_operation_draft",
            side_effect=transient,
        ):
            outcome = self._route(request)
        self.assertEqual(outcome.status, "execution_failed")

        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            assert run is not None
            run.status = "failed"
            db.commit()
            service = AIApplicationService(db, provider=FakeChatProvider())
            with (
                patch.object(service, "chat", side_effect=AssertionError("provider replayed")),
                patch(
                    "app.services.ai_operations.commit_coordinator.execute_ai_operation_draft",
                    wraps=execute_ai_operation_draft,
                ) as execute,
            ):
                first = service.retry_run(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    run_id=run_id,
                )
                db.commit()
                second = service.retry_run(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    run_id=run_id,
                )
                db.commit()

            self.assertEqual(first["run"]["id"], run_id)
            self.assertEqual(second["run"]["id"], run_id)
            self.assertEqual(execute.call_count, 1)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 1)
            self.assertEqual(db.scalar(select(func.count(AITaskDraft.id))), 1)
            self.assertEqual(db.scalar(select(func.count(AIApprovalRequest.id))), 0)

    def test_retry_completed_operation_replays_persisted_result(self) -> None:
        request, run_id = self._seed_route(suffix="retry-completed")
        outcome = self._route(request)
        self.assertEqual(outcome.status, "auto_executed")

        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            assert run is not None
            run.status = "completed"
            db.commit()
            service = AIApplicationService(db, provider=FakeChatProvider())
            with patch.object(service, "chat", side_effect=AssertionError("provider replayed")):
                response = service.retry_run(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    run_id=run_id,
                )

            self.assertEqual(response["run"]["id"], run_id)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 1)
            self.assertEqual(db.scalar(select(func.count(AITaskDraft.id))), 1)

    def test_retry_reverted_operation_replays_persisted_result(self) -> None:
        request, run_id = self._seed_route(suffix="retry-reverted")
        outcome = self._route(request)
        self.assertEqual(outcome.status, "auto_executed")

        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            draft = db.get(AITaskDraft, outcome.draft_id)
            operation = db.get(AIOperation, outcome.operation_id)
            assert run is not None and draft is not None and operation is not None
            run.status = "completed"
            draft.status = "reverted"
            operation.status = "reverted"
            db.commit()
            service = AIApplicationService(db, provider=FakeChatProvider())
            with patch.object(service, "chat", side_effect=AssertionError("provider replayed")):
                response = service.retry_run(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    run_id=run_id,
                )

            self.assertEqual(response["run"]["id"], run_id)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 1)
            self.assertEqual(db.scalar(select(func.count(AITaskDraft.id))), 1)

    def test_retry_no_change_replays_persisted_result(self) -> None:
        with self.SessionLocal() as db:
            food = db.get(Food, "food-tomato")
            assert food is not None
            food.favorite = True
            db.commit()
        request, run_id = self._seed_route(suffix="retry-no-change")
        outcome = self._route(request)
        self.assertEqual(outcome.status, "no_change")

        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            assert run is not None
            run.status = "completed"
            db.commit()
            service = AIApplicationService(db, provider=FakeChatProvider())
            with patch.object(service, "chat", side_effect=AssertionError("provider replayed")):
                response = service.retry_run(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    run_id=run_id,
                )

            self.assertEqual(response["run"]["id"], run_id)
            self.assertEqual(db.scalar(select(func.count(AIOperation.id))), 0)
            self.assertEqual(db.scalar(select(func.count(AITaskDraft.id))), 1)

    def test_manual_pending_retry_retains_retry_approval_without_prompt_replay(self) -> None:
        request, run_id = self._seed_route(suffix="retry-manual")
        request = replace(request, skill_approval_policy="draft_then_confirm")
        outcome = self._route(request)
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            draft = db.get(AITaskDraft, outcome.draft_id)
            original = db.get(AIApprovalRequest, outcome.approval_id)
            assert run is not None and draft is not None and original is not None
            run.status = "failed"
            draft.status = "pending_retry"
            original.status = "approved"
            original.decision = "approved"
            retry = create_retry_ai_approval(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=request.conversation_id,
                message_id=request.message_id,
                run_id=run_id,
                draft=draft,
                values=original.initial_values,
                error_message="临时失败",
            )
            db.commit()
            service = AIApplicationService(db, provider=FakeChatProvider())
            with patch.object(service, "chat", side_effect=AssertionError("provider replayed")):
                response = service.retry_run(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    run_id=run_id,
                )
            self.assertEqual(response["run"]["id"], run_id)
            self.assertIn(retry.id, [item["id"] for item in response["included"]["approvals"]])

    def test_retry_without_draft_keeps_original_prompt_replay(self) -> None:
        request, run_id = self._seed_route(suffix="retry-prompt")
        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            assert run is not None
            run.status = "failed"
            db.commit()
            service = AIApplicationService(db, provider=FakeChatProvider())
            expected = {"run": {"id": "new-run"}}
            with patch.object(service, "chat", return_value=expected) as replay:
                response = service.retry_run(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    run_id=run_id,
                )
            self.assertEqual(response, expected)
            replay.assert_called_once()

    def test_draft_publish_span_records_route_status_reason_codes_and_error_code(self) -> None:
        from datetime import timedelta

        from app.api.inventory_operations import _find_linked_ai_operation
        from app.api.meal_log_recording import _find_linked_ai_meal_operation
        from app.core.enums import InventoryOperationStatus, InventoryOperationType
        from app.models.domain import InventoryOperation, MealLogRecordOperation
        from app.core.utils import utcnow

        finished_spans: list[dict] = []

        class _FakeSpan:
            def finish(self, **kwargs):
                finished_spans.append(kwargs)

        class _FakeTracer:
            def start_span(self, *_args, **_kwargs):
                return _FakeSpan()

        # 1. auto_executed -> span status="completed" with policy telemetry
        auto_request, _ = self._seed_route(suffix="span-auto")
        with self.SessionLocal() as db:
            service = AIApplicationService(db)
            publisher = ProgressiveDraftPublisher(
                db=db,
                service=service,
                cancel_requested=lambda _run_id: False,
                commit_stream_checkpoint=lambda _state, **_kw: (db.commit() or True),
                optional_stream_writer=lambda: None,
                persistent_progress_writer=lambda _writer, _state: None,
                registered_revert_adapters=REGISTERED_ADAPTERS,
            )
            publish = publisher.create_publisher(
                {
                    "family_id": auto_request.family_id,
                    "user_id": auto_request.actor_user_id,
                    "conversation_id": auto_request.conversation_id,
                    "run_id": auto_request.run_id,
                    "assistant_message_id": auto_request.message_id,
                    "message": auto_request.current_message,
                },
                tracer=_FakeTracer(),
            )
            publish(
                {
                    "draft_type": auto_request.draft_type,
                    "payload": auto_request.payload,
                    "schema_version": auto_request.schema_version,
                    "tool": auto_request.tool_name,
                    "skill_approval_policy": auto_request.skill_approval_policy,
                    "intent_evidence_input": auto_request.intent_evidence_input,
                    "trusted_resolution_sources": auto_request.trusted_resolution_sources,
                    "continuation": auto_request.continuation,
                }
            )
        self.assertEqual(finished_spans[-1]["status"], "completed")
        self.assertIsNone(finished_spans[-1]["error_code"])
        auto_summary = finished_spans[-1]["output_summary"]
        self.assertEqual(auto_summary["routeStatus"], "auto_executed")
        self.assertEqual(auto_summary["executionRoute"], "policy_auto")
        self.assertEqual(auto_summary["policyKey"], "food.set_favorite")
        self.assertEqual(auto_summary["policyReasonCodes"], [])
        self.assertTrue(auto_summary["operationId"])

        # 2. waiting_approval -> span status="waiting" with policyReasonCodes surfaced first
        manual_request, _ = self._seed_route(suffix="span-manual")
        manual_request = replace(manual_request, intent_evidence_input=None)
        with self.SessionLocal() as db:
            service = AIApplicationService(db)
            publisher = ProgressiveDraftPublisher(
                db=db,
                service=service,
                cancel_requested=lambda _run_id: False,
                commit_stream_checkpoint=lambda _state, **_kw: (db.commit() or True),
                optional_stream_writer=lambda: None,
                persistent_progress_writer=lambda _writer, _state: None,
                registered_revert_adapters=REGISTERED_ADAPTERS,
            )
            publish = publisher.create_publisher(
                {
                    "family_id": manual_request.family_id,
                    "user_id": manual_request.actor_user_id,
                    "conversation_id": manual_request.conversation_id,
                    "run_id": manual_request.run_id,
                    "assistant_message_id": manual_request.message_id,
                    "message": manual_request.current_message,
                },
                tracer=_FakeTracer(),
            )
            publish(
                {
                    "draft_type": manual_request.draft_type,
                    "payload": manual_request.payload,
                    "schema_version": manual_request.schema_version,
                    "tool": manual_request.tool_name,
                    "skill_approval_policy": manual_request.skill_approval_policy,
                    "intent_evidence_input": None,
                    "trusted_resolution_sources": manual_request.trusted_resolution_sources,
                    "continuation": manual_request.continuation,
                }
            )
        self.assertEqual(finished_spans[-1]["status"], "waiting")
        manual_summary = finished_spans[-1]["output_summary"]
        self.assertEqual(manual_summary["routeStatus"], "waiting_approval")
        self.assertEqual(manual_summary["executionRoute"], "manual_confirmation")
        self.assertIn("intent_evidence_missing", manual_summary["policyReasonCodes"])
        self.assertEqual(
            list(manual_summary.keys())[:5],
            ["routeStatus", "executionRoute", "policyKey", "intentClarity", "policyReasonCodes"],
        )

        # 3. execution_failed -> span status="failed" + sanitized error_code
        with self.SessionLocal() as db:
            food = db.get(Food, str(auto_request.payload["targetId"]))
            assert food is not None
            food.favorite = False
            db.commit()
        fail_request, _ = self._seed_route(suffix="span-failed")
        with self.SessionLocal() as db:
            service = AIApplicationService(db)
            publisher = ProgressiveDraftPublisher(
                db=db,
                service=service,
                cancel_requested=lambda _run_id: False,
                commit_stream_checkpoint=lambda _state, **_kw: (db.commit() or True),
                optional_stream_writer=lambda: None,
                persistent_progress_writer=lambda _writer, _state: None,
                registered_revert_adapters=REGISTERED_ADAPTERS,
            )
            publish = publisher.create_publisher(
                {
                    "family_id": fail_request.family_id,
                    "user_id": fail_request.actor_user_id,
                    "conversation_id": fail_request.conversation_id,
                    "run_id": fail_request.run_id,
                    "assistant_message_id": fail_request.message_id,
                    "message": fail_request.current_message,
                },
                tracer=_FakeTracer(),
            )
            with patch(
                "app.services.ai_operations.commit_coordinator.execute_ai_operation_draft",
                side_effect=RuntimeError("boom-secret"),
            ):
                publish(
                    {
                        "draft_type": fail_request.draft_type,
                        "payload": fail_request.payload,
                        "schema_version": fail_request.schema_version,
                        "tool": fail_request.tool_name,
                        "skill_approval_policy": fail_request.skill_approval_policy,
                        "intent_evidence_input": fail_request.intent_evidence_input,
                        "trusted_resolution_sources": fail_request.trusted_resolution_sources,
                        "continuation": fail_request.continuation,
                    }
                )
        self.assertEqual(finished_spans[-1]["status"], "failed")
        self.assertEqual(finished_spans[-1]["error_code"], "draft_commit_domain_failed")

        # 4. REST linked AIOperation lookup: ai: prefix fast path + delayed retry fallback
        from app.core.enums import MealLogRecordStatus, MealLogRecordTargetKind

        now = utcnow()
        t_created = now - timedelta(minutes=25)
        t_applied = now
        t_deadline = now + timedelta(hours=1)
        with self.SessionLocal() as db:
            meal_ai_op = AIOperation(
                id="ai_op-meal-prefix-fast",
                family_id=self.family.id,
                run_id=auto_request.run_id,
                draft_id=str(auto_summary["draftId"]),
                actor_user_id=self.user.id,
                operation_type="meal_log.create",
                business_entity_type="MealLog",
                status="completed",
                execution_mode="policy_auto",
                authorization_source="catalog_default",
                idempotency_key="ai-draft:meal-prefix-hash",
                revert_adapter_key="meal_log.simple_create.v1",
                revert_context_json={"schema_version": 1, "meal_log_record_operation_id": "mrec-prefix-1"},
                created_at=t_created - timedelta(hours=3),
                # Place timestamps outside the fallback scan windows so only the
                # `ai:` prefix unique-index fast path can resolve this row.
                completed_at=t_applied - timedelta(hours=2),
                revertible_until=t_deadline - timedelta(hours=2),
            )
            meal_rec = MealLogRecordOperation(
                id="mrec-prefix-1",
                family_id=self.family.id,
                created_by=self.user.id,
                client_request_id="ai:ai-draft:meal-prefix-hash",
                request_hash="hash-prefix-1",
                status=MealLogRecordStatus.APPLIED,
                target_kind=MealLogRecordTargetKind.NEW,
                meal_log_id="meal-log-prefix-1",
                created_entry_ids_json=[],
                created_food_ids_json=[],
                result_json={},
                applied_at=t_applied,
                revertible_until=t_deadline,
            )
            inv_ai_op = AIOperation(
                id="ai_op-inv-delayed-retry",
                family_id=self.family.id,
                run_id=manual_request.run_id,
                draft_id=str(manual_summary["draftId"]),
                actor_user_id=self.user.id,
                operation_type="inventory_intake.create",
                business_entity_type="InventoryOperation",
                status="completed",
                execution_mode="manual_approval",
                authorization_source="approval_request",
                idempotency_key="ai-draft:inv-delayed-hash",
                revert_adapter_key="inventory.operation_ref.v1",
                revert_context_json={"schema_version": 1, "inventory_operation_id": "inv-op-delayed-1"},
                created_at=t_created,  # >25m earlier than applied_at (simulates DRAFT_PENDING_RETRY)
                completed_at=t_applied,
                revertible_until=t_deadline,
            )
            inv_op = InventoryOperation(
                id="inv-op-delayed-1",
                family_id=self.family.id,
                actor_id=self.user.id,
                operation_type=InventoryOperationType.SHOPPING_INTAKE,
                status=InventoryOperationStatus.APPLIED,
                client_request_id="ai-inventory-intake-legacy-client-id",
                request_hash="hash-inv-delayed-1",
                summary_json={},
                applied_at=t_applied,
                revertible_until=t_deadline,
            )
            db.add_all([meal_ai_op, meal_rec, inv_ai_op, inv_op])
            db.commit()

            found_meal = _find_linked_ai_meal_operation(db, family_id=self.family.id, operation_id="mrec-prefix-1")
            assert found_meal is not None
            self.assertEqual(found_meal.id, "ai_op-meal-prefix-fast")

            found_inv = _find_linked_ai_operation(db, family_id=self.family.id, operation_id="inv-op-delayed-1")
            assert found_inv is not None
            self.assertEqual(found_inv.id, "ai_op-inv-delayed-retry")
