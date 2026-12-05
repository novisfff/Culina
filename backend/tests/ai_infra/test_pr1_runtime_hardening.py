"""PR 1 regression tests: runtime hardening, idempotency, wrapper validation, lossless draft repair & gating."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from unittest.mock import MagicMock

import pytest
from pydantic import BaseModel, Field

from app.ai.errors import ToolExecutionError
from app.ai.observability import error_codes
from app.ai.runtime.tool_argument_guard import (
    ToolArgumentCircuitBreaker,
    invalid_arguments_output,
    is_argument_failure,
)
from app.ai.runtime.tooling import build_model_tool_parameters, tool_error_message
from app.ai.skills import build_workspace_skill_registry
from app.ai.skills.base import SkillContext
from app.ai.tools import build_workspace_tool_registry
from app.ai.tools.argument_repair import repair_mode_for_side_effect, repair_tool_arguments
from app.ai.tools.base import ToolContext, ToolDefinition, timed_call
from app.ai.tools.catalog.intent import plan_update
from app.ai.tools.catalog.meal_plan import TODAY_RECOMMENDATION_INPUT
from app.ai.tools.catalog.workspace import workspace_read_tape_entry
from app.ai.tools.executor import ToolExecutor
from app.ai.tools.validation import collect_validation_issues, expected_shape_for_issues
from app.ai.workflows.orchestrator.context_assembler import visible_tools
from app.ai.workflows.orchestrator.draft_capture import prepare_tool_payload
from app.ai.workflows.orchestrator.profiles import (
    COOKING_ASSISTANT_PROFILE,
    MAIN_WORKSPACE_PROFILE,
    OrchestratorBudgetConfig,
)
from app.ai.workflows.orchestrator.prompts import DEFAULT_ORCHESTRATOR_PROMPT, build_orchestrator_system_prompt
from app.ai.workflows.orchestrator.signatures import historical_tool_signatures
from app.ai.workflows.orchestrator.skill_injection import SkillInjectionManager
from app.ai.workflows.orchestrator.skill_runtime import execute_skill_injection
from app.ai.workflows.orchestrator.state import OrchestratorRunState
from app.ai.workflows.orchestrator.tools import OrchestratorToolGateway
from app.models.domain import AIRunTapeEntry
from app.services.ai_operations.routing import DraftRouteRequest, _draft_idempotency_key


def _make_state(**overrides) -> OrchestratorRunState:
    base_budget = OrchestratorBudgetConfig(max_business_skills_per_run=4)
    defaults = dict(
        active_skill_keys=["meal_plan"],
        profile_key="main_workspace",
        response_style="markdown_friendly",
        capability_policy=MAIN_WORKSPACE_PROFILE.capability_policy,
        base_budget_config=base_budget,
        budget_config=base_budget,
        injection_history=[],
        trace_round_index=1,
        message_id="msg-1",
        part_id="part-1",
        historical_tool_signatures=[],
    )
    defaults.update(overrides)
    return OrchestratorRunState(**defaults)


def _make_skill_context(registry=None) -> SkillContext:
    reg = registry or build_workspace_tool_registry()
    tool_ctx = ToolContext(
        db=MagicMock(),
        family_id="fam-1",
        user_id="user-1",
        conversation_id="conv-1",
        run_id="run-1",
    )
    return SkillContext(
        db=tool_ctx.db,
        family_id="fam-1",
        user_id="user-1",
        conversation_id="conv-1",
        run_id="run-1",
        conversation=[],
        current_message="测试",
        tool_executor=ToolExecutor(reg, tool_ctx),
    )


def test_draft_idempotency_key_separates_distinct_tool_call_ids() -> None:
    req1 = DraftRouteRequest(
        family_id="fam-1",
        actor_user_id="user-1",
        conversation_id="conv-1",
        message_id="msg-1",
        run_id="run-1",
        draft_type="meal_plan",
        payload={"draftType": "meal_plan", "items": []},
        intent_evidence_input=None,
        schema_version="meal_plan.v1",
        tool_name="meal_plan.create_draft",
        skill_approval_policy="draft_then_confirm",
        current_message="安排晚餐",
        trusted_resolution_sources={},
        continuation={},
        source_tool_call_id="call-1",
    )
    req2 = replace(req1, source_tool_call_id="call-2")
    req_legacy_0 = replace(req1, source_tool_call_id=None)

    assert _draft_idempotency_key(req1) != _draft_idempotency_key(req2)
    assert _draft_idempotency_key(req_legacy_0, attempt=0) != _draft_idempotency_key(req_legacy_0, attempt=1)


def test_temp_ref_key_only_exposed_on_eligible_producer_draft_tools() -> None:
    reg = build_workspace_tool_registry()
    for producer in ("ingredient_profile.create_draft", "food_profile.create_draft", "recipe.create_draft"):
        _, params = build_model_tool_parameters(reg.get(producer))
        assert "tempRefKey" in params["properties"]
        assert "pattern" in params["properties"]["tempRefKey"]

    for consumer in ("meal_plan.create_draft", "shopping.create_draft", "inventory.create_intake_draft"):
        _, params = build_model_tool_parameters(reg.get(consumer))
        assert "stageInChangeset" in params["properties"]
        assert "dependsOnRefs" in params["properties"]
        assert "tempRefKey" not in params["properties"]


def test_prepare_tool_payload_rejects_bad_wrapper_keys_and_invalid_combinations() -> None:
    reg = build_workspace_tool_registry()
    meal_plan_def = reg.get("meal_plan.create_draft")
    recipe_def = reg.get("recipe.create_draft")
    meal_log_def = reg.get("meal_log.create_draft")

    # 1. Non-producer draft rejects tempRefKey
    with pytest.raises(ToolExecutionError) as exc_info:
        prepare_tool_payload(
            payload={"draft": {"draftType": "meal_plan"}, "tempRefKey": "plan_1"},
            execution_definition=meal_plan_def,
        )
    assert exc_info.value.code == error_codes.TOOL_INPUT_VALIDATION_FAILED
    assert "tempRefKey" in str(exc_info.value)

    # 2. Non-DAG draft rejects stageInChangeset
    with pytest.raises(ToolExecutionError) as exc_info:
        prepare_tool_payload(
            payload={"draft": {"draftType": "meal_log"}, "stageInChangeset": True},
            execution_definition=meal_log_def,
        )
    assert exc_info.value.code == error_codes.TOOL_INPUT_VALIDATION_FAILED

    # 3. Unknown / misspelled top-level wrapper key (e.g. intent_evidence) is rejected, not dropped
    with pytest.raises(ToolExecutionError) as exc_info:
        prepare_tool_payload(
            payload={"draft": {"draftType": "meal_plan"}, "intent_evidence": {"intentClarity": "explicit_complete"}},
            execution_definition=meal_plan_def,
        )
    assert exc_info.value.code == error_codes.TOOL_INPUT_VALIDATION_FAILED
    assert exc_info.value.details and exc_info.value.details["issues"][0]["path"] == "intent_evidence"

    # 4. Non-policy draft rejects non-null intentEvidence cleanly
    with pytest.raises(ToolExecutionError) as exc_info:
        prepare_tool_payload(
            payload={"draft": {"draftType": "recipe"}, "intentEvidence": {"intentClarity": "explicit_complete"}},
            execution_definition=recipe_def,
        )
    assert exc_info.value.code == error_codes.TOOL_INPUT_VALIDATION_FAILED

    # 5. Continuation + stageInChangeset are mutually exclusive
    with pytest.raises(ToolExecutionError) as exc_info:
        prepare_tool_payload(
            payload={
                "draft": {"draftType": "recipe"},
                "stageInChangeset": True,
                "continuation": {"workflowId": "wf-1"},
            },
            execution_definition=recipe_def,
        )
    assert exc_info.value.code == error_codes.TOOL_INPUT_VALIDATION_FAILED
    assert "continuation" in str(exc_info.value)


def test_lossless_draft_repair_supports_whole_float_bool_case_optional_null_and_unique_keys() -> None:
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["draft"],
        "properties": {
            "draft": {
                "type": "object",
                "additionalProperties": False,
                "required": ["prep_minutes"],
                "properties": {
                    "prep_minutes": {"type": "integer"},
                    "favorite": {"type": "boolean"},
                    "notes": {"type": "string"},
                    "nullable_rating": {"type": ["integer", "null"]},
                },
            },
            "intentEvidence": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"intentClarity": {"type": "string"}},
            },
        },
    }
    args = {
        "draft": {
            "prepMinutes": 15.0,
            "favorite": "True",
            "notes": None,
            "nullable_rating": None,
        },
        # Misspelled intent_evidence must NEVER be silently renamed into DECODE_ONLY intentEvidence
        "intent_evidence": {"intentClarity": "explicit_complete"},
    }
    res = repair_tool_arguments(args, schema, mode=repair_mode_for_side_effect("draft"))
    assert res.args["draft"] == {"prep_minutes": 15, "favorite": True, "nullable_rating": None}
    assert "intent_evidence" in res.args
    assert "intentEvidence" not in res.args


def test_timed_call_preserves_structured_pydantic_and_custom_details() -> None:
    class _MiniModel(BaseModel):
        count: int = Field(ge=1)

    def _pydantic_handler(_ctx: ToolContext, _payload: dict) -> dict:
        _MiniModel.model_validate({"count": "bad"})
        return {}

    defn = ToolDefinition(
        name="demo.draft",
        display_name="Demo",
        description="Demo",
        input_schema={"type": "object"},
        output_schema={"type": "object"},
        permission="ai:draft",
        side_effect="draft",
        handler=_pydantic_handler,
    )
    ctx = ToolContext(db=MagicMock(), family_id="f", user_id="u", conversation_id="c", run_id="r")
    result = timed_call(defn, ctx, {})

    assert result.status == "failed"
    assert result.error_code == error_codes.TOOL_INPUT_VALIDATION_FAILED
    assert "errors.pydantic.dev" not in (result.error or "")
    assert "_MiniModel" not in (result.error or "")
    assert result.error_details is not None
    assert result.error_details["issues"][0]["path"] == "count"


def test_expected_shape_for_issues_targets_nested_parent_on_wide_draft() -> None:
    reg = build_workspace_tool_registry()
    intake_schema = reg.get("inventory.create_intake_draft").input_schema
    bad_payload = {
        "draft": {
            "draftType": "inventory_intake",
            "schemaVersion": "inventory_intake.v1",
            "sourceType": "manual_text",
            "intakeDate": "2026-12-05",
            "intakeDateSource": "user_explicit",
            "ignoredItems": [],
            "items": [
                {
                    "lineId": "l1",
                    "sourceLineId": "l1",
                    "sourceText": "鸡蛋",
                    "sourceKind": "direct",
                    "action": "INVALID_ACTION",
                    "targetKind": "exact_ingredient",
                }
            ],
        }
    }
    issues = collect_validation_issues(bad_payload, intake_schema, location="intake input")
    shapes = expected_shape_for_issues(intake_schema, issues)
    assert "draft.items[].action" in shapes
    assert "stock_only" in shapes["draft.items[].action"]


def test_circuit_breaker_covers_continuation_and_eof_truncation_hint() -> None:
    assert is_argument_failure("invalid_continuation_state")
    assert is_argument_failure("recipe_unresolved_ingredients")
    assert is_argument_failure("invalid_tool_payload")

    eof_out = invalid_arguments_output(
        "meal_plan.create_draft",
        "Unterminated string starting at: line 1 column 980 (char 979 of 1024)",
    )
    assert "truncated" in eof_out["hint"].lower()


def test_plan_update_backfills_label_and_title_in_replace_and_patch_modes() -> None:
    reg = build_workspace_tool_registry()
    manager = SkillInjectionManager(build_workspace_skill_registry())
    ctx = _make_skill_context(reg)
    state = _make_state(
        plan_state={
            "title": "五天晚餐规划",
            "steps": [
                {"id": "ctx", "label": "核查库存与菜谱", "status": "in_progress", "detail": None},
                {"id": "draft", "label": "生成餐食计划草稿", "status": "pending", "detail": None},
                {"id": "old", "label": "旧步骤", "status": "pending", "detail": None},
            ],
        }
    )
    gateway = OrchestratorToolGateway(context=ctx, injection_manager=manager, state=state)
    gateway.refresh_tools()

    # Replace mode omits title and label on existing ids, and drops obsolete "old" step
    out = gateway.call_tool(
        "plan.update",
        {
            "steps": [
                {"id": "ctx", "status": "completed", "detail": "已完成核查"},
                {"id": "draft", "status": "in_progress"},
            ]
        },
    )
    assert out["plan"]["title"] == "五天晚餐规划"
    assert [s["id"] for s in out["plan"]["steps"]] == ["ctx", "draft"]
    assert out["plan"]["steps"][0]["label"] == "核查库存与菜谱"
    assert out["plan"]["steps"][1]["label"] == "生成餐食计划草稿"

    # Patch mode updates only one step in-place while preserving other steps
    out_patch = gateway.call_tool(
        "plan.update",
        {
            "mode": "patch",
            "steps": [{"id": "draft", "status": "completed", "detail": "已暂存"}],
        },
    )
    assert [s["id"] for s in out_patch["plan"]["steps"]] == ["ctx", "draft"]
    assert out_patch["plan"]["steps"][1]["status"] == "completed"


def test_monotonic_conditional_tool_gating_in_visible_tools() -> None:
    manager = SkillInjectionManager(build_workspace_skill_registry())
    ctx = _make_skill_context()
    state = _make_state(active_skill_keys=["meal_plan"])
    raw_tools, _ = manager.tool_definitions(state.active_skill_keys, ctx, state.capability_policy)

    initial_names = {t.name for t in visible_tools(raw_tools, injection_manager=manager, state=state)}
    assert "workspace.read_tape_entry" not in initial_names
    assert "workspace.read_artifact" not in initial_names
    assert "changeset.update_item" not in initial_names
    assert "changeset.submit" not in initial_names

    # Monotonic unlock: even if active_changeset_id resets to None after ever_had_active_changeset=True,
    # changeset tools stay visible for KV-cache stability.
    state.has_offloaded_tape_entries = True
    state.has_readable_artifacts = True
    state.ever_had_active_changeset = True
    state.active_changeset_id = None
    unlocked_names = {t.name for t in visible_tools(raw_tools, injection_manager=manager, state=state)}
    assert "workspace.read_tape_entry" in unlocked_names
    assert "workspace.read_artifact" in unlocked_names
    assert "changeset.submit" in unlocked_names


def test_historical_tool_signatures_resets_after_approval_decision() -> None:
    artifacts = [
        {"type": "tool_call", "signature": "inventory.read_available_items:{}"},
        {"type": "tool_call", "signature": "inventory.read_available_items:{}"},
        {"type": "approval_decision", "status": "approved"},
        {"type": "tool_call", "signature": "food.search:{}"},
    ]
    assert historical_tool_signatures(artifacts) == ["food.search:{}"]


def test_unknown_skill_returns_allowed_skills_and_cook_page_prompt_omits_snapshot() -> None:
    manager = SkillInjectionManager(build_workspace_skill_registry())
    ctx = _make_skill_context()
    state = _make_state(active_skill_keys=[])
    out = execute_skill_injection(
        payload={"skills": ["inventory-analysis"]},
        context=ctx,
        injection_manager=manager,
        state=state,
    )
    assert out["code"] == "unknown_skill"
    assert "inventory_analysis" in out["allowedSkills"]

    cook_prompt = build_orchestrator_system_prompt(
        config=DEFAULT_ORCHESTRATOR_PROMPT,
        context=ctx,
        catalog_records=[],
        injected_skill_records=[],
        injected_skill_instruction_sections=[],
        allowed_draft_types=[],
        profile_state=COOKING_ASSISTANT_PROFILE.to_state(),
        include_catalog_records=False,
        include_dynamic_injection_contract=False,
    )
    assert "kitchen.read_planning_snapshot" not in cook_prompt


def test_recommend_today_allows_more_than_3_evidence_items_in_schema() -> None:
    issues = collect_validation_issues(
        {
            "recommendations": [
                {
                    "foodId": "food-1",
                    "recipeId": "",
                    "reason": "优先消耗库存",
                    "evidence": [
                        {"label": "鸡蛋"},
                        {"label": "番茄"},
                        {"label": "葱"},
                        {"label": "油"},
                    ],
                }
            ]
        },
        TODAY_RECOMMENDATION_INPUT,
        location="recommend input",
    )
    assert issues == []


from app.core.utils import create_id
from app.models.domain import AIAgentRun, AIConversation, AIMessage, AITaskDraft
from app.services.ai_operations.routing import route_draft
from app.services.ai_operations.staging_changeset import StagingChangesetService
from app.services.ai_operations.status import DRAFT_REJECTED

from ._support import AIAgentInfraTestCase


class PR1RuntimeHardeningIntegrationTests(AIAgentInfraTestCase):
    def _seed_run_and_message(self, db, *, suffix: str) -> tuple[AIConversation, AIAgentRun, AIMessage]:
        conversation = AIConversation(
            id=f"conv-pr1-{suffix}",
            family_id=self.family.id,
            mode="workspace",
            prompt="",
            response="",
            title="PR1 test",
            created_by=self.user.id,
        )
        run = AIAgentRun(
            id=f"run-pr1-{suffix}",
            family_id=self.family.id,
            conversation_id=conversation.id,
            agent_key="workspace_orchestrator",
            feature_key="ai_workspace_chat",
            intent="shopping_list",
            input_summary="买菜",
            context_summary={},
            output_summary="",
            status="running",
            model="fake",
            input={"prompt": "买菜"},
            output={},
            tool_calls=[],
            created_by=self.user.id,
        )
        message = AIMessage(
            id=f"msg-pr1-{suffix}",
            family_id=self.family.id,
            conversation_id=conversation.id,
            run_id=run.id,
            role="assistant",
            content="",
            parts=[],
            message_metadata={},
            created_by=self.user.id,
        )
        run.message_id = message.id
        db.add_all([conversation, run, message])
        db.commit()
        return conversation, run, message

    def _shopping_payload(self, title: str) -> dict:
        return {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list.v1",
            "items": [
                {
                    "title": title,
                    "ingredient_id": None,
                    "food_id": None,
                    "quantity": 1,
                    "unit": "个",
                    "quantity_mode": "track_quantity",
                    "display_label": None,
                    "reason": "",
                }
            ],
            "sourceDraftId": None,
        }

    def test_rejected_draft_replan_with_and_without_source_tool_call_id(self) -> None:
        with self.SessionLocal() as db:
            conv, run, msg = self._seed_run_and_message(db, suffix="callid")
            req1 = DraftRouteRequest(
                family_id=self.family.id,
                actor_user_id=self.user.id,
                conversation_id=conv.id,
                message_id=msg.id,
                run_id=run.id,
                draft_type="shopping_list",
                payload=self._shopping_payload("鸡蛋"),
                intent_evidence_input=None,
                schema_version="shopping_list.v1",
                tool_name="shopping.create_draft",
                skill_approval_policy="draft_then_confirm",
                current_message="买鸡蛋",
                trusted_resolution_sources={},
                continuation={},
                source_tool_call_id="call-draft-1",
            )
            out1 = route_draft(db, req1)
            db.commit()
            d1 = db.get(AITaskDraft, out1.draft_id)
            self.assertIsNotNone(d1)
            assert d1 is not None
            self.assertEqual(d1.source_tool_call_id, "call-draft-1")

            # Same call_id replays cleanly
            replay1 = route_draft(db, req1)
            self.assertEqual(replay1.draft_id, out1.draft_id)

            # Reject draft 1 and replan with a new tool_call_id in the SAME run
            d1.status = DRAFT_REJECTED
            db.commit()
            req2 = replace(
                req1,
                payload=self._shopping_payload("番茄"),
                source_tool_call_id="call-draft-2",
            )
            out2 = route_draft(db, req2)
            db.commit()
            self.assertNotEqual(out2.draft_id, out1.draft_id)
            self.assertNotEqual(out2.approval_id, out1.approval_id)

            # Fallback without source_tool_call_id also allocates a fresh unique key after rejection
            conv2, run2, msg2 = self._seed_run_and_message(db, suffix="legacy")
            leg1 = DraftRouteRequest(
                family_id=self.family.id,
                actor_user_id=self.user.id,
                conversation_id=conv2.id,
                message_id=msg2.id,
                run_id=run2.id,
                draft_type="shopping_list",
                payload=self._shopping_payload("苹果"),
                intent_evidence_input=None,
                schema_version="shopping_list.v1",
                tool_name="shopping.create_draft",
                skill_approval_policy="draft_then_confirm",
                current_message="买苹果",
                trusted_resolution_sources={},
                continuation={},
                source_tool_call_id=None,
            )
            lout1 = route_draft(db, leg1)
            db.commit()
            ld1 = db.get(AITaskDraft, lout1.draft_id)
            assert ld1 is not None
            ld1.status = DRAFT_REJECTED
            db.commit()

            leg2 = replace(leg1, payload=self._shopping_payload("香蕉"))
            lout2 = route_draft(db, leg2)
            db.commit()
            self.assertNotEqual(lout2.draft_id, lout1.draft_id)

    def test_remove_staged_producer_refreshes_dependent_draft_diagnostics(self) -> None:
        with self.SessionLocal() as db:
            conv, run, msg = self._seed_run_and_message(db, suffix="dag-rm")
            prod = StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv.id,
                run_id=run.id,
                message_id=msg.id,
                draft_type="ingredient_profile",
                payload={
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile.v1",
                    "action": "create",
                    "payload": {
                        "name": "新海苔",
                        "category": "干货",
                        "default_unit": "包",
                        "default_storage": "常温",
                        "default_expiry_mode": "none",
                        "quantity_tracking_mode": "track_quantity",
                    },
                },
                schema_version="ingredient_profile.v1",
                source_tool_call_id="call-ing",
                tool_name="ingredient_profile.create_draft",
                temp_ref_key="ing_nori",
            )
            dep = StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv.id,
                run_id=run.id,
                message_id=msg.id,
                draft_type="shopping_list",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list.v1",
                    "items": [
                        {
                            "title": "新海苔",
                            "ingredientId": "$ref:ing_nori",
                            "quantity": 2,
                            "unit": "包",
                            "quantity_mode": "track_quantity",
                            "reason": "",
                        }
                    ],
                },
                schema_version="shopping_list.v1",
                source_tool_call_id="call-shop",
                tool_name="shopping.create_draft",
                depends_on_refs=["ing_nori"],
            )
            db.commit()
            dep_draft = db.get(AITaskDraft, dep["itemDraftId"])
            assert dep_draft is not None
            self.assertEqual(dep_draft.dry_run_status, "valid")

            StagingChangesetService.remove_staged_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                run_id=run.id,
                item_draft_id=prod["itemDraftId"],
            )
            db.commit()
            db.refresh(dep_draft)
            self.assertEqual(dep_draft.dry_run_status, "error")
            self.assertTrue(
                any(d.get("code") == "missing_ref" for d in (dep_draft.dry_run_diagnostics or []))
            )

    def test_workspace_read_tape_entry_accepts_tape_seq_alias(self) -> None:
        with self.SessionLocal() as db:
            conv, run, _msg = self._seed_run_and_message(db, suffix="tape")
            entry = AIRunTapeEntry(
                id=create_id("ai_tape"),
                family_id=self.family.id,
                conversation_id=conv.id,
                run_id=run.id,
                seq=2,
                step_index=1,
                entry_type="tool_result",
                role="tool",
                tool_name="food.search",
                tool_call_id="call-search-1",
                content_json={"output": {"items": [{"id": "food-1", "name": "番茄炒蛋"}], "count": 1}},
                summary_text="1 项",
                is_offloadable=True,
                token_estimate=120,
            )
            db.add(entry)
            db.commit()
            ctx = ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv.id,
                run_id=run.id,
            )
            out = workspace_read_tape_entry(ctx, {"tapeSeq": 2})
            self.assertEqual(out["tapeSeq"], 2)
            self.assertEqual(out["output"]["count"], 1)


