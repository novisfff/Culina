"""PR-H1-06 Parity Gate: native WorkspaceHarnessRunner + AgentLoopEngine + LangGraph removal."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import tempfile
from typing import Any
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.ai.harness import (
    WorkspaceHarnessRunner,
    load_suspended_run_state,
    persist_suspended_run_state,
)
from app.ai.runtime.single_turn import (
    ModelStreamEvent,
    SingleTurnModelProvider,
    SingleTurnRequest,
    SingleTurnResult,
    SingleTurnToolCall,
)
from app.ai.workspace_service import AIApplicationService
from app.core.enums import (
    AIConversationVisibility,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryStatus,
    MembershipStatus,
    UserRole,
)
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIConversation,
    AIRunExecutionLease,
    AIRunTapeEntry,
    AIRunTraceSpan,
    AITaskDraft,
    Base,
    Family,
    Ingredient,
    InventoryItem,
    Membership,
    User,
)
from app.services.ai_operations.execution_lease import ExecutionLeaseLost

from ._support import AIAgentInfraTestCase, patch_ai_workspace_provider


class _ScriptedSingleTurnProvider(SingleTurnModelProvider):
    """SingleTurnModelProvider exercising native AgentLoopEngine inside WorkspaceHarnessRunner."""

    def __init__(self, turns: list[list[ModelStreamEvent]]) -> None:
        super().__init__(model_name="parity-single-turn-model")
        self._turns = turns
        self.calls: list[SingleTurnRequest] = []

    def stream_turn(self, request: SingleTurnRequest) -> Iterator[ModelStreamEvent]:
        idx = len(self.calls)
        self.calls.append(request)
        if idx >= len(self._turns):
            yield ModelStreamEvent(kind="text_delta", text="完成。")
            yield ModelStreamEvent(
                kind="turn_completed",
                result=SingleTurnResult(
                    text="完成。",
                    token_usage={"prompt_tokens": 5, "completion_tokens": 3},
                    reported_model=self.model_name,
                ),
            )
            return
        yield from self._turns[idx]


def _tool_turn(*calls: tuple[str, str, dict[str, Any]]) -> list[ModelStreamEvent]:
    tool_calls = [
        SingleTurnToolCall(id=cid, name=name, model_name=name.replace(".", "__"), args=args)
        for cid, name, args in calls
    ]
    return [
        ModelStreamEvent(
            kind="turn_completed",
            result=SingleTurnResult(
                text="",
                tool_calls=tool_calls,
                reported_model="parity-single-turn-model",
            ),
        )
    ]


def _text_turn(*chunks: str, usage: dict[str, Any] | None = None) -> list[ModelStreamEvent]:
    events = [ModelStreamEvent(kind="text_delta", text=chunk) for chunk in chunks]
    full_text = "".join(chunks)
    events.append(
        ModelStreamEvent(
            kind="turn_completed",
            result=SingleTurnResult(
                text=full_text,
                chunks=list(chunks),
                token_usage=usage or {"prompt_tokens": 20, "completion_tokens": 10},
                reported_model="parity-single-turn-model",
            ),
        )
    )
    return events


class HarnessParityGateTestCase(AIAgentInfraTestCase):
    def test_parity_single_turn_provider_runs_native_agent_loop_with_tape_and_stream(self) -> None:
        provider = _ScriptedSingleTurnProvider(
            [
                _tool_turn(
                    ("call_inject_1", "skill.inject", {"skills": ["meal_plan"], "reason": "查看现有餐食计划"}),
                ),
                _tool_turn(
                    ("call_read_1", "kitchen.read_planning_snapshot", {}),
                    ("call_read_2", "meal_plan.read_existing", {}),
                ),
                _text_turn(
                    "已查看本周厨房快照，",
                    "可以按现有食材安排晚餐。",
                    usage={"prompt_tokens": 40, "completion_tokens": 20},
                ),
            ]
        )

        with patch_ai_workspace_provider(provider):
            with self.client.stream(
                "POST",
                "/api/ai/chat/stream",
                json={"message": "帮我看看今天晚餐怎么安排"},
            ) as response:
                self.assertEqual(response.status_code, 200)
                body = "".join(response.iter_text())

        self.assertIn("已查看本周厨房快照，", body)
        self.assertIn("可以按现有食材安排晚餐。", body)
        self.assertEqual(len(provider.calls), 3)

        with self.SessionLocal() as db:
            run = db.scalar(select(AIAgentRun).order_by(AIAgentRun.created_at.desc()))
            self.assertIsNotNone(run)
            assert run is not None
            self.assertEqual(run.status, "completed")
            self.assertEqual(
                (run.context_summary or {}).get("harness", {}).get("runtime"),
                "agent_loop",
            )
            tape = list(
                db.scalars(
                    select(AIRunTapeEntry)
                    .where(AIRunTapeEntry.run_id == run.id)
                    .order_by(AIRunTapeEntry.seq.asc())
                )
            )
            self.assertGreaterEqual(len(tape), 5)
            self.assertEqual([e.seq for e in tape], list(range(1, len(tape) + 1)))
            self.assertEqual(tape[0].entry_type, "assistant_turn")
            skill_injections = [e for e in tape if e.entry_type == "skill_injection"]
            self.assertEqual([e.tool_call_id for e in skill_injections], ["call_inject_1"])
            tool_results = [e for e in tape if e.entry_type == "tool_result"]
            self.assertEqual(
                [e.tool_call_id for e in tool_results],
                ["call_read_1", "call_read_2"],
            )
            self.assertEqual(tape[-1].entry_type, "assistant_turn")
            self.assertIn("可以按现有食材安排晚餐", str(tape[-1].content_json.get("text") or ""))

    def test_parity_human_input_pause_and_resume_persists_tape_and_execution_state(self) -> None:
        provider = _ScriptedSingleTurnProvider(
            [
                _tool_turn(
                    ("call_hi_inject", "skill.inject", {"skills": ["meal_plan"], "reason": "需要确认天数"}),
                ),
                _tool_turn(
                    (
                        "call_hi_req",
                        "human.request_input",
                        {
                            "question": "想安排几天的晚餐？",
                            "inputMode": "choice_or_text",
                            "options": [{"id": "3d", "label": "三天"}],
                            "sourceSkills": ["meal_plan"],
                            "resumeHint": {"expectedField": "days"},
                        },
                    ),
                ),
                _text_turn("好的，已按三天晚餐继续整理方案。"),
            ]
        )

        with patch_ai_workspace_provider(provider):
            first = self.client.post("/api/ai/chat", json={"message": "帮我安排晚餐"})
            self.assertEqual(first.status_code, 200, first.text)
            first_data = first.json()
            self.assertEqual(first_data["run"]["status"], "waiting_input")

            human_part = next(
                part
                for part in first_data["message"]["parts"]
                if part.get("type") == "human_input_request"
            )
            request_id = human_part["request"]["id"]

            with self.SessionLocal() as db:
                snap = load_suspended_run_state(
                    db,
                    family_id=self.family.id,
                    conversation_id=first_data["conversation_id"],
                    run_id=first_data["run"]["id"],
                )
                self.assertEqual(snap.next, ("human_input_interrupt",))
                self.assertEqual(snap.values.get("run_id"), first_data["run"]["id"])

            resumed = self.client.post(
                f"/api/ai/conversations/{first_data['conversation_id']}/human-input/{request_id}/response",
                json={"selected_option_ids": ["3d"]},
            )
            self.assertEqual(resumed.status_code, 200, resumed.text)
            resumed_data = resumed.json()
            self.assertEqual(resumed_data["run"]["id"], first_data["run"]["id"])
            self.assertEqual(resumed_data["run"]["status"], "completed")
            self.assertIn("已按三天晚餐继续整理方案", resumed_data["message"]["content"])

        with self.SessionLocal() as db:
            tape = list(
                db.scalars(
                    select(AIRunTapeEntry)
                    .where(AIRunTapeEntry.run_id == first_data["run"]["id"])
                    .order_by(AIRunTapeEntry.seq.asc())
                )
            )
            self.assertTrue(any(e.entry_type == "human_input_outcome" for e in tape))
            snap_after = load_suspended_run_state(
                db,
                family_id=self.family.id,
                conversation_id=first_data["conversation_id"],
                run_id=first_data["run"]["id"],
            )
            self.assertEqual(snap_after.next, ())

    def test_parity_approval_pause_ignores_legacy_after_approval_and_records_tape_outcome(self) -> None:
        provider = _ScriptedSingleTurnProvider(
            [
                _tool_turn(
                    ("call_food_inject", "skill.inject", {"skills": ["food_profile"], "reason": "新增食物"}),
                ),
                _tool_turn(
                    (
                        "call_food_draft",
                        "food_profile.create_draft",
                        {
                            "draft": {
                                "draftType": "food_profile",
                                "schemaVersion": "food_profile_operation.v1",
                                "action": "create",
                                "payload": {
                                    "name": "清炒西兰花",
                                    "type": "readyMade",
                                    "category": "家常菜",
                                    "suitable_meal_types": ["dinner"],
                                },
                            }
                        },
                    ),
                ),
                _text_turn("不应该被 legacy afterApproval 触发"),
            ]
        )

        with patch_ai_workspace_provider(provider):
            first = self.client.post("/api/ai/chat", json={"message": "新增一个食物：清炒西兰花"})
            self.assertEqual(first.status_code, 200, first.text)
            first_data = first.json()
            self.assertEqual(first_data["run"]["status"], "waiting_approval")
            approval = first_data["included"]["approvals"][0]

            # Inject legacy afterApproval without typed continuation: must be ignored.
            with self.SessionLocal() as db:
                draft = db.get(AITaskDraft, approval["draft_id"])
                assert draft is not None
                draft.ai_metadata = {
                    "afterApproval": {"continue": True, "instruction": "legacy should not fire"}
                }
                db.commit()

            with self.client.stream(
                "POST",
                f"/api/ai/conversations/{first_data['conversation_id']}/approvals/{approval['id']}/decision/stream",
                json={
                    "decision": "approved",
                    "draft_version": approval["draft_version"],
                    "values": approval["initial_values"],
                },
            ) as stream_resp:
                self.assertEqual(stream_resp.status_code, 200)
                body = "".join(stream_resp.iter_text())

        # Provider must NOT be called a 3rd time for legacy afterApproval!
        self.assertEqual(len(provider.calls), 2)
        self.assertNotIn("不应该被 legacy afterApproval 触发", body)

        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, first_data["run"]["id"])
            assert run is not None
            self.assertEqual(run.status, "completed")
            approval_row = db.get(AIApprovalRequest, approval["id"])
            assert approval_row is not None
            self.assertEqual(approval_row.status, "approved")
            outcomes = list(
                db.scalars(
                    select(AIRunTapeEntry).where(
                        AIRunTapeEntry.run_id == run.id,
                        AIRunTapeEntry.entry_type == "approval_outcome",
                    )
                )
            )
            self.assertEqual(len(outcomes), 1)
            self.assertEqual(outcomes[0].content_json.get("decision"), "approved")

    def test_parity_non_static_pool_parallel_reads_capture_cards_evidence_budget_and_traces(self) -> None:
        """Exercises `_parallel_read_handler` + `record_parallel_read_output` on a non-StaticPool file SQLite DB."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "parity_parallel.db"
            file_engine = create_engine(
                f"sqlite+pysqlite:///{db_path}",
                connect_args={"check_same_thread": False, "timeout": 1},
                future=True,
            )
            with file_engine.begin() as conn:
                conn.execute(text("PRAGMA journal_mode=WAL"))
            Base.metadata.create_all(file_engine)
            FileSessionLocal = sessionmaker(
                bind=file_engine,
                autoflush=False,
                autocommit=False,
                expire_on_commit=False,
                future=True,
                class_=Session,
            )
            try:
                with FileSessionLocal() as db:
                    fam = Family(id="fam-par", name="并行测试家庭", motto="", location="")
                    usr = User(
                        id="usr-par",
                        username="par_user",
                        display_name="小厨",
                        avatar_seed="",
                        is_active=True,
                    )
                    mem = Membership(
                        id="mem-par",
                        family_id=fam.id,
                        user_id=usr.id,
                        role=UserRole.OWNER,
                        status=MembershipStatus.ACTIVE,
                    )
                    ing = Ingredient(
                        id="ing-par-1",
                        family_id=fam.id,
                        name="牛奶",
                        category="乳品",
                        quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                        default_expiry_mode=IngredientExpiryMode.MANUAL_DATE,
                        created_by=usr.id,
                        updated_by=usr.id,
                    )
                    inv = InventoryItem(
                        id="inv-par-1",
                        family_id=fam.id,
                        ingredient_id=ing.id,
                        quantity=1,
                        unit="盒",
                        status=InventoryStatus.FRESH,
                        purchase_date=date.today() - timedelta(days=1),
                        expiry_date=date.today() + timedelta(days=5),
                        created_by=usr.id,
                        updated_by=usr.id,
                    )
                    db.add_all([fam, usr, mem, ing, inv])
                    db.commit()

                provider = _ScriptedSingleTurnProvider(
                    [
                        _tool_turn(
                            ("call_p_inject", "skill.inject", {"skills": ["inventory_analysis"], "reason": "查现有库存"}),
                        ),
                        _tool_turn(
                            ("call_p_avail", "inventory.read", {"view": "available"}),
                            ("call_p_snap_1", "kitchen.read_planning_snapshot", {}),
                            ("call_p_snap_2", "kitchen.read_planning_snapshot", {}),
                            # 3rd identical read exceeds max_same_read_tool_calls_per_run=2 and must be blocked
                            ("call_p_snap_3", "kitchen.read_planning_snapshot", {}),
                        ),
                        _text_turn("已为你整理现有库存与厨房现状。"),
                    ]
                )
                with FileSessionLocal() as db:
                    service = AIApplicationService(db, provider=provider)
                    result = WorkspaceHarnessRunner(service).invoke_user_message(
                        family_id="fam-par",
                        user_id="usr-par",
                        message="看看家里有哪些食材库存",
                    )

                self.assertEqual(result["run"]["status"], "completed")
                card_types = [card.get("type") for card in result["included"]["result_cards"]]
                self.assertIn("inventory_summary", card_types)

                with FileSessionLocal() as db:
                    run_id = result["run"]["id"]
                    tape = list(
                        db.scalars(
                            select(AIRunTapeEntry)
                            .where(AIRunTapeEntry.run_id == run_id)
                            .order_by(AIRunTapeEntry.seq.asc())
                        )
                    )
                    tool_results = {
                        e.tool_call_id: e.content_json
                        for e in tape
                        if e.entry_type == "tool_result" and e.tool_call_id
                    }
                    self.assertIn("call_p_avail", tool_results)
                    self.assertIn("call_p_snap_1", tool_results)
                    self.assertIn("call_p_snap_2", tool_results)
                    self.assertIn("call_p_snap_3", tool_results)
                    # `_intentEvidenceSource` preserved on parallel read outputs
                    avail_output = tool_results["call_p_avail"].get("output") or {}
                    self.assertIn("_intentEvidenceSource", avail_output)
                    # 3rd identical read blocked by duplicate-read budget
                    dup_output = tool_results["call_p_snap_3"].get("output") or {}
                    self.assertEqual(dup_output.get("code"), "tool_loop_detected", dup_output)

                    spans = list(
                        db.scalars(
                            select(AIRunTraceSpan).where(
                                AIRunTraceSpan.run_id == run_id,
                                AIRunTraceSpan.span_type == "tool_call",
                            )
                        )
                    )
                    span_names = {s.name for s in spans}
                    self.assertIn("inventory.read", span_names)
                    self.assertIn("kitchen.read_planning_snapshot", span_names)
            finally:
                file_engine.dispose()

    def test_parity_two_phase_fast_approval_and_stream_resume_with_typed_continuation_and_rejection(self) -> None:
        """Verifies POST .../decision followed by POST .../decision/stream under AgentLoopEngine."""
        # Case 1: Approved with typed continuation -> continues into meal_plan and completes without LookupError
        provider = _ScriptedSingleTurnProvider(
            [
                _tool_turn(
                    ("call_f_inject", "skill.inject", {"skills": ["food_profile"], "reason": "新增食物"}),
                ),
                _tool_turn(
                    (
                        "call_f_draft",
                        "food_profile.create_draft",
                        {
                            "draft": {
                                "draftType": "food_profile",
                                "schemaVersion": "food_profile_operation.v1",
                                "action": "create",
                                "payload": {
                                    "name": "蒸南瓜",
                                    "type": "readyMade",
                                    "category": "主食",
                                    "suitable_meal_types": ["dinner"],
                                },
                            }
                        },
                    ),
                ),
                _text_turn("已根据新增的蒸南瓜继续完成后续晚餐安排。"),
            ]
        )

        with patch_ai_workspace_provider(provider):
            first = self.client.post("/api/ai/chat", json={"message": "新增蒸南瓜并安排晚餐"})
            self.assertEqual(first.status_code, 200, first.text)
            first_data = first.json()
            self.assertEqual(first_data["run"]["status"], "waiting_approval")
            approval = first_data["included"]["approvals"][0]

            with self.SessionLocal() as db:
                draft = db.get(AITaskDraft, approval["draft_id"])
                assert draft is not None
                draft.ai_metadata = {
                    "continuation": {
                        "version": 1,
                        "workflowId": "wf-fast-approve-cont",
                        "stepKey": "step-food-approved",
                        "reasonCode": "post_approval_followup",
                        "nextSkillKey": "food_profile",
                        "resumeSkillKey": "meal_plan",
                        "stateSchema": "food_to_meal_plan.v1",
                        "state": {"foodName": "蒸南瓜"},
                    }
                }
                db.commit()

            # Phase 1: fast approval decision
            fast_resp = self.client.post(
                f"/api/ai/conversations/{first_data['conversation_id']}/approvals/{approval['id']}/decision",
                json={
                    "decision": "approved",
                    "draft_version": approval["draft_version"],
                    "values": approval["initial_values"],
                },
            )
            self.assertEqual(fast_resp.status_code, 200, fast_resp.text)

            # Phase 2: stream resume
            with self.client.stream(
                "POST",
                f"/api/ai/conversations/{first_data['conversation_id']}/approvals/{approval['id']}/decision/stream",
                json={
                    "decision": "approved",
                    "draft_version": approval["draft_version"],
                    "values": approval["initial_values"],
                },
            ) as stream_resp:
                self.assertEqual(stream_resp.status_code, 200)
                body = "".join(stream_resp.iter_text())

        self.assertIn("已根据新增的蒸南瓜继续完成后续晚餐安排。", body)
        self.assertEqual(len(provider.calls), 3)

        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, first_data["run"]["id"])
            assert run is not None
            self.assertEqual(run.status, "completed")
            self.assertNotIn("_streamResumeClaim", run.context_summary or {})
            outcomes = list(
                db.scalars(
                    select(AIRunTapeEntry).where(
                        AIRunTapeEntry.run_id == run.id,
                        AIRunTapeEntry.entry_type == "approval_outcome",
                    )
                )
            )
            self.assertEqual(len(outcomes), 1)
            self.assertEqual(outcomes[0].content_json.get("approvalId"), approval["id"])

        # Case 2: Rejected fast decision -> resumes cleanly without LookupError
        reject_provider = _ScriptedSingleTurnProvider(
            [
                _tool_turn(
                    ("call_r_inject", "skill.inject", {"skills": ["food_profile"], "reason": "新增食物"}),
                ),
                _tool_turn(
                    (
                        "call_r_draft",
                        "food_profile.create_draft",
                        {
                            "draft": {
                                "draftType": "food_profile",
                                "schemaVersion": "food_profile_operation.v1",
                                "action": "create",
                                "payload": {
                                    "name": "红烧排骨",
                                    "type": "readyMade",
                                    "category": "家常菜",
                                    "suitable_meal_types": ["dinner"],
                                },
                            }
                        },
                    ),
                ),
                _text_turn("好的，已取消新增红烧排骨。"),
            ]
        )
        with patch_ai_workspace_provider(reject_provider):
            first2 = self.client.post("/api/ai/chat", json={"message": "新增红烧排骨"})
            self.assertEqual(first2.status_code, 200, first2.text)
            first2_data = first2.json()
            approval2 = first2_data["included"]["approvals"][0]

            fast_rej = self.client.post(
                f"/api/ai/conversations/{first2_data['conversation_id']}/approvals/{approval2['id']}/decision",
                json={
                    "decision": "rejected",
                    "draft_version": approval2["draft_version"],
                    "values": approval2["initial_values"],
                },
            )
            self.assertEqual(fast_rej.status_code, 200, fast_rej.text)

            with self.client.stream(
                "POST",
                f"/api/ai/conversations/{first2_data['conversation_id']}/approvals/{approval2['id']}/decision/stream",
                json={
                    "decision": "rejected",
                    "draft_version": approval2["draft_version"],
                    "values": approval2["initial_values"],
                },
            ) as stream_resp2:
                self.assertEqual(stream_resp2.status_code, 200)
                body2 = "".join(stream_resp2.iter_text())

        self.assertIn("好的，已取消新增红烧排骨。", body2)
        with self.SessionLocal() as db:
            run2 = db.get(AIAgentRun, first2_data["run"]["id"])
            assert run2 is not None
            self.assertEqual(run2.status, "completed")
            self.assertNotIn("_streamResumeClaim", run2.context_summary or {})
            outcomes2 = list(
                db.scalars(
                    select(AIRunTapeEntry).where(
                        AIRunTapeEntry.run_id == run2.id,
                        AIRunTapeEntry.entry_type == "approval_outcome",
                    )
                )
            )
            self.assertEqual(len(outcomes2), 1)
            self.assertEqual(outcomes2[0].content_json.get("decision"), "rejected")

    def test_parity_persist_suspended_state_preserves_agent_loop_keys_across_cached_sessions(self) -> None:
        with self.SessionLocal() as db_a:
            conv = AIConversation(
                id="conv-stale-merge",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.PRIVATE,
                prompt="merge test",
                response="",
                created_by=self.user.id,
            )
            run = AIAgentRun(
                id="run-stale-merge",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="workspace_orchestrator",
                feature_key="ai_workspace_chat",
                intent="meal_plan",
                status="running",
                model="test",
                execution_state={},
                created_by=self.user.id,
            )
            db_a.add_all([conv, run])
            db_a.commit()
            # Keep stale `run` hydrated in db_a's Identity Map (`execution_state == {}`).
            self.assertEqual(run.execution_state, {})

            with self.SessionLocal() as db_b:
                run_b = db_b.get(AIAgentRun, "run-stale-merge")
                assert run_b is not None
                run_b.execution_state = {
                    "currentStepIndex": 3,
                    "totalToolCalls": 4,
                    "imagesOffloaded": True,
                }
                db_b.commit()

            persist_suspended_run_state(
                db_a,
                family_id=self.family.id,
                run_id="run-stale-merge",
                state={"run_id": "run-stale-merge", "agent_rounds": 1},
                next_node="approval_interrupt",
            )
            db_a.commit()

        with self.SessionLocal() as verify_db:
            final_run = verify_db.get(AIAgentRun, "run-stale-merge")
            assert final_run is not None
            self.assertEqual(final_run.execution_state.get("currentStepIndex"), 3)
            self.assertEqual(final_run.execution_state.get("totalToolCalls"), 4)
            self.assertTrue(final_run.execution_state.get("imagesOffloaded"))
            self.assertEqual(final_run.execution_state.get("nextNode"), "approval_interrupt")
            self.assertEqual(final_run.execution_state.get("workflowState", {}).get("agent_rounds"), 1)

    def test_parity_commit_stream_checkpoint_propagates_execution_lease_lost_and_pool_rejection_cleanup(self) -> None:
        with self.SessionLocal() as db:
            service = AIApplicationService(db, provider=_ScriptedSingleTurnProvider([]))
            runner = WorkspaceHarnessRunner(service)
            with patch.object(db, "commit", side_effect=ExecutionLeaseLost("lease stolen")):
                with self.assertRaises(ExecutionLeaseLost):
                    runner._commit_stream_checkpoint({"run_id": "r-1"}, run_status="running")

        # Worker pool saturation on WAITING_INPUT preserves waiting status & clears claim cleanly
        provider = _ScriptedSingleTurnProvider(
            [
                _tool_turn(
                    ("call_sat_inj", "skill.inject", {"skills": ["meal_plan"], "reason": "确认天数"}),
                ),
                _tool_turn(
                    (
                        "call_sat_req",
                        "human.request_input",
                        {
                            "question": "安排几天？",
                            "inputMode": "choice_or_text",
                            "options": [{"id": "3d", "label": "三天"}],
                            "sourceSkills": ["meal_plan"],
                        },
                    ),
                ),
            ]
        )
        with patch_ai_workspace_provider(provider):
            first = self.client.post("/api/ai/chat", json={"message": "安排晚餐"})
            self.assertEqual(first.status_code, 200, first.text)
            first_data = first.json()
            request_id = next(
                p["request"]["id"] for p in first_data["message"]["parts"] if p.get("type") == "human_input_request"
            )

            class _SaturatedPool:
                def submit(self, *_args, **_kwargs):
                    raise RuntimeError("ai_run_worker_pool_saturated")

            with patch("app.ai.harness.workspace_runner.get_ai_run_worker_pool", return_value=_SaturatedPool()):
                with self.client.stream(
                    "POST",
                    f"/api/ai/conversations/{first_data['conversation_id']}/human-input/{request_id}/response/stream",
                    json={"selected_option_ids": ["3d"]},
                ) as resp:
                    _ = "".join(resp.iter_text())

        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, first_data["run"]["id"])
            assert run is not None
            self.assertEqual(run.status, "waiting_input")
            self.assertNotIn("_streamResumeClaim", run.context_summary or {})

    def test_parity_drop_checkpoints_migration_closes_legacy_waiting_runs_and_roundtrips(self) -> None:
        migration_path = (
            Path(__file__).resolve().parents[2]
            / "alembic/versions/n7c8d9e0f1a2_drop_ai_graph_checkpoints_and_writes.py"
        )
        spec = spec_from_file_location("drop_checkpoints_migration", migration_path)
        assert spec is not None and spec.loader is not None
        module = module_from_spec(spec)
        spec.loader.exec_module(module)

        engine = create_engine("sqlite://")
        try:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "CREATE TABLE ai_conversations ("
                        "id VARCHAR(64) PRIMARY KEY, "
                        "context TEXT NOT NULL, "
                        "last_run_status VARCHAR(32), "
                        "updated_at TIMESTAMP"
                        ")"
                    )
                )
                conn.execute(
                    text(
                        "CREATE TABLE ai_agent_runs ("
                        "id VARCHAR(64) PRIMARY KEY, "
                        "conversation_id VARCHAR(64), "
                        "status VARCHAR(32) NOT NULL, "
                        "error TEXT, "
                        "context_summary TEXT NOT NULL, "
                        "execution_state TEXT NOT NULL, "
                        "updated_at TIMESTAMP"
                        ")"
                    )
                )
                conn.execute(
                    text(
                        "CREATE TABLE ai_task_drafts ("
                        "id VARCHAR(64) PRIMARY KEY, "
                        "status VARCHAR(32) NOT NULL, "
                        "updated_at TIMESTAMP"
                        ")"
                    )
                )
                conn.execute(
                    text(
                        "CREATE TABLE ai_approval_requests ("
                        "id VARCHAR(64) PRIMARY KEY, "
                        "run_id VARCHAR(64), "
                        "draft_id VARCHAR(64), "
                        "status VARCHAR(32) NOT NULL, "
                        "comment TEXT, "
                        "resolved_at TIMESTAMP, "
                        "updated_at TIMESTAMP"
                        ")"
                    )
                )
                conn.execute(
                    text(
                        "CREATE TABLE ai_messages ("
                        "id VARCHAR(64) PRIMARY KEY, "
                        "run_id VARCHAR(64), "
                        "status VARCHAR(32) NOT NULL, "
                        "parts TEXT NOT NULL, "
                        "updated_at TIMESTAMP"
                        ")"
                    )
                )
                conn.execute(
                    text(
                        "CREATE TABLE ai_graph_checkpoints ("
                        "id VARCHAR(191) PRIMARY KEY, thread_id VARCHAR(191) NOT NULL)"
                    )
                )
                conn.execute(
                    text(
                        "CREATE TABLE ai_graph_writes ("
                        "id VARCHAR(191) PRIMARY KEY, thread_id VARCHAR(191) NOT NULL)"
                    )
                )
                now_iso = datetime.now(UTC).isoformat()
                conn.execute(
                    text(
                        "INSERT INTO ai_conversations (id, context, last_run_status, updated_at) VALUES "
                        "('conv-leg-app', '{\"activeRunId\":\"legacy-wait-approval\"}', 'waiting_approval', :ts), "
                        "('conv-leg-inp', '{\"activeRunId\":\"legacy-wait-input\",\"taskState\":{\"pendingHumanInput\":{\"id\":\"req-1\"}}}', 'waiting_input', :ts), "
                        "('conv-native', '{\"activeRunId\":\"native-wait-approval\"}', 'waiting_approval', :ts)"
                    ),
                    {"ts": now_iso},
                )
                conn.execute(
                    text(
                        "INSERT INTO ai_agent_runs (id, conversation_id, status, error, context_summary, execution_state, updated_at) VALUES "
                        "('legacy-wait-approval', 'conv-leg-app', 'waiting_approval', NULL, '{}', '{}', :ts), "
                        "('legacy-wait-input', 'conv-leg-inp', 'waiting_input', NULL, '{\"pendingHumanInput\":{\"id\":\"req-1\"}}', '{}', :ts), "
                        "('native-wait-approval', 'conv-native', 'waiting_approval', NULL, '{}', '{\"workflowState\":{\"run_id\":\"native-wait-approval\"},\"nextNode\":\"approval_interrupt\"}', :ts), "
                        "('done-run', 'conv-native', 'completed', NULL, '{}', '{}', :ts)"
                    ),
                    {"ts": now_iso},
                )
                conn.execute(
                    text(
                        "INSERT INTO ai_task_drafts (id, status, updated_at) VALUES "
                        "('draft-leg', 'pending_confirmation', :ts), "
                        "('draft-leg-retry', 'pending_retry', :ts), "
                        "('draft-native', 'pending_confirmation', :ts)"
                    ),
                    {"ts": now_iso},
                )
                conn.execute(
                    text(
                        "INSERT INTO ai_approval_requests (id, run_id, draft_id, status, comment, resolved_at, updated_at) VALUES "
                        "('app-leg', 'legacy-wait-approval', 'draft-leg', 'pending', NULL, NULL, :ts), "
                        "('app-leg-retry', 'legacy-wait-approval', 'draft-leg-retry', 'pending', NULL, NULL, :ts), "
                        "('app-native', 'native-wait-approval', 'draft-native', 'pending', NULL, NULL, :ts)"
                    ),
                    {"ts": now_iso},
                )
                conn.execute(
                    text(
                        "INSERT INTO ai_messages (id, run_id, status, parts, updated_at) VALUES "
                        "('msg-leg-app', 'legacy-wait-approval', 'waiting_approval', '[{\"type\":\"approval_request\",\"approval\":{\"id\":\"app-leg\",\"status\":\"pending\"}}]', :ts), "
                        "('msg-leg-inp', 'legacy-wait-input', 'waiting_input', '[{\"type\":\"human_input_request\",\"status\":\"pending\",\"request\":{\"id\":\"req-1\"}}]', :ts), "
                        "('msg-native', 'native-wait-approval', 'waiting_approval', '[{\"type\":\"approval_request\",\"approval\":{\"id\":\"app-native\",\"status\":\"pending\"}}]', :ts)"
                    ),
                    {"ts": now_iso},
                )

                module.op = Operations(MigrationContext.configure(conn))
                module.upgrade()

                tables_after_up = set(inspect(conn).get_table_names())
                self.assertNotIn("ai_graph_checkpoints", tables_after_up)
                self.assertNotIn("ai_graph_writes", tables_after_up)

                rows = {
                    row[0]: (row[1], row[2])
                    for row in conn.execute(
                        text("SELECT id, status, error FROM ai_agent_runs")
                    ).fetchall()
                }
                self.assertEqual(rows["legacy-wait-approval"], ("failed", "引擎已升级，请重新发起"))
                self.assertEqual(rows["legacy-wait-input"], ("failed", "引擎已升级，请重新发起"))
                self.assertEqual(rows["native-wait-approval"], ("waiting_approval", None))
                self.assertEqual(rows["done-run"], ("completed", None))

                # Legacy pending approval & draft (including pending_retry) are cancelled; native ones preserved.
                approvals = dict(conn.execute(text("SELECT id, status FROM ai_approval_requests")).fetchall())
                self.assertEqual(approvals["app-leg"], "cancelled")
                self.assertEqual(approvals["app-leg-retry"], "cancelled")
                self.assertEqual(approvals["app-native"], "pending")
                drafts = dict(conn.execute(text("SELECT id, status FROM ai_task_drafts")).fetchall())
                self.assertEqual(drafts["draft-leg"], "cancelled")
                self.assertEqual(drafts["draft-leg-retry"], "cancelled")
                self.assertEqual(drafts["draft-native"], "pending_confirmation")

                # Legacy waiting assistant messages and their pending request parts are transitioned; native preserved.
                msgs = {
                    row[0]: (row[1], json.loads(row[2]) if isinstance(row[2], str) else row[2])
                    for row in conn.execute(text("SELECT id, status, parts FROM ai_messages")).fetchall()
                }
                self.assertEqual(msgs["msg-leg-app"][0], "failed")
                self.assertEqual(msgs["msg-leg-app"][1][0]["approval"]["status"], "cancelled")
                self.assertEqual(msgs["msg-leg-inp"][0], "failed")
                self.assertEqual(msgs["msg-leg-inp"][1][0]["status"], "cancelled")
                self.assertEqual(msgs["msg-native"][0], "waiting_approval")
                self.assertEqual(msgs["msg-native"][1][0]["approval"]["status"], "pending")

                # Legacy conversation activeRunId & taskState.pendingHumanInput are cleared; native preserved.
                convs = {
                    row[0]: (json.loads(row[1]) if isinstance(row[1], str) else row[1], row[2])
                    for row in conn.execute(text("SELECT id, context, last_run_status FROM ai_conversations")).fetchall()
                }
                self.assertNotIn("activeRunId", convs["conv-leg-app"][0])
                self.assertEqual(convs["conv-leg-app"][1], "failed")
                self.assertNotIn("pendingHumanInput", convs["conv-leg-inp"][0].get("taskState", {}))
                self.assertEqual(convs["conv-leg-inp"][1], "failed")
                self.assertEqual(convs["conv-native"][0].get("activeRunId"), "native-wait-approval")
                self.assertEqual(convs["conv-native"][1], "waiting_approval")

                # Downgrade recreates both tables + all indexes, even after partial interruption.
                module.downgrade()
                tables_after_down = set(inspect(conn).get_table_names())
                self.assertIn("ai_graph_checkpoints", tables_after_down)
                self.assertIn("ai_graph_writes", tables_after_down)

                # Simulate partial downgrade interrupted before index creation, then re-run downgrade.
                conn.execute(text("DROP INDEX ix_ai_graph_writes_checkpoint_id"))
                module.downgrade()
                write_indexes = {idx["name"] for idx in inspect(conn).get_indexes("ai_graph_writes")}
                self.assertIn("ix_ai_graph_writes_checkpoint_id", write_indexes)

                module.upgrade()
                tables_after_reup = set(inspect(conn).get_table_names())
                self.assertNotIn("ai_graph_checkpoints", tables_after_reup)
                self.assertNotIn("ai_graph_writes", tables_after_reup)
        finally:
            engine.dispose()

    def test_parity_round2_hardening_guards(self) -> None:
        from app.services.ai_contracts.errors import AIConflictError
        from app.ai.harness.tape import TapeEntrySnapshot, project_tape_to_messages
        from app.ai.tools.registry import build_workspace_tool_registry
        from app.ai.workflows.runner_support.human_input_resume_claim import (
            STREAM_APPROVAL_RESUME_CLAIM_KIND,
            claim_stream_resume,
        )

        # 1. meal_plan.propose_from_inventory reads prior context.tool_results -> must be serial_stateful.
        registry = build_workspace_tool_registry()
        self.assertEqual(
            registry.get("meal_plan.propose_from_inventory").concurrency_mode,
            "serial_stateful",
        )

        # 2. project_tape_to_messages defers out-of-order user entries until all pending tool_calls close.
        projected = project_tape_to_messages(
            [
                TapeEntrySnapshot(
                    id="e1",
                    seq=1,
                    step_index=1,
                    entry_type="assistant_turn",
                    role="assistant",
                    tool_call_id=None,
                    tool_name=None,
                    content_json={
                        "text": "",
                        "toolCalls": [
                            {"id": "c1", "name": "a.read", "modelName": "a__read", "args": {}},
                            {"id": "c2", "name": "b.read", "modelName": "b__read", "args": {}},
                        ],
                    },
                    summary_text=None,
                    token_estimate=10,
                    is_offloadable=False,
                ),
                TapeEntrySnapshot(
                    id="e2",
                    seq=2,
                    step_index=1,
                    entry_type="approval_outcome",
                    role="user",
                    tool_call_id=None,
                    tool_name=None,
                    content_json={"text": "用户已确认草稿。"},
                    summary_text=None,
                    token_estimate=5,
                    is_offloadable=False,
                ),
                TapeEntrySnapshot(
                    id="e3",
                    seq=3,
                    step_index=1,
                    entry_type="tool_result",
                    role="tool",
                    tool_call_id="c1",
                    tool_name="a.read",
                    content_json={"modelName": "a__read", "output": {"ok": True}},
                    summary_text=None,
                    token_estimate=5,
                    is_offloadable=False,
                ),
                TapeEntrySnapshot(
                    id="e4",
                    seq=4,
                    step_index=1,
                    entry_type="tool_result",
                    role="tool",
                    tool_call_id="c2",
                    tool_name="b.read",
                    content_json={"modelName": "b__read", "output": {"ok": True}},
                    summary_text=None,
                    token_estimate=5,
                    is_offloadable=False,
                ),
            ]
        )
        self.assertEqual([m["role"] for m in projected], ["assistant", "tool", "tool", "user"])
        self.assertEqual(projected[3]["content"], "用户已确认草稿。")

        # 3. apply_approval_decision_fast rejects concurrent mutations while _streamResumeClaim is active.
        provider = _ScriptedSingleTurnProvider(
            [
                _tool_turn(("call_c_inj", "skill.inject", {"skills": ["food_profile"], "reason": "新增食物"})),
                _tool_turn(
                    (
                        "call_c_draft",
                        "food_profile.create_draft",
                        {
                            "draft": {
                                "draftType": "food_profile",
                                "schemaVersion": "food_profile_operation.v1",
                                "action": "create",
                                "payload": {
                                    "name": "清蒸鱼",
                                    "type": "readyMade",
                                    "category": "家常菜",
                                    "suitable_meal_types": ["dinner"],
                                },
                            }
                        },
                    ),
                ),
            ]
        )
        with patch_ai_workspace_provider(provider):
            first = self.client.post("/api/ai/chat", json={"message": "新增食物清蒸鱼"})
            self.assertEqual(first.status_code, 200, first.text)
            first_data = first.json()
            approval = first_data["included"]["approvals"][0]

            with self.SessionLocal() as db:
                run = db.get(AIAgentRun, first_data["run"]["id"])
                assert run is not None
                claim_stream_resume(
                    db,
                    run=run,
                    kind=STREAM_APPROVAL_RESUME_CLAIM_KIND,
                    request_id=approval["id"],
                    user_id=self.user.id,
                    payload_hash="test-hash",
                )

            with self.SessionLocal() as db:
                runner = WorkspaceHarnessRunner(AIApplicationService(db, provider=provider))
                with self.assertRaises(AIConflictError):
                    runner.apply_approval_decision_fast(
                        family_id=self.family.id,
                        user_id=self.user.id,
                        conversation_id=first_data["conversation_id"],
                        approval_id=approval["id"],
                        decision="approved",
                        draft_version=approval["draft_version"],
                        values=approval["initial_values"],
                    )
