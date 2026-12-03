"""PR-H1-06 Parity Gate: native WorkspaceHarnessRunner + AgentLoopEngine + LangGraph removal."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, select, text

from app.ai.harness import load_suspended_run_state
from app.ai.runtime.single_turn import (
    ModelStreamEvent,
    SingleTurnModelProvider,
    SingleTurnRequest,
    SingleTurnResult,
    SingleTurnToolCall,
)
from app.models.domain import AIAgentRun, AIApprovalRequest, AIRunTapeEntry, AITaskDraft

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
                                "schemaVersion": "food_profile.v1",
                                "name": "清炒西兰花",
                                "type": "readyMade",
                                "category": "家常菜",
                                "suitable_meal_types": ["dinner"],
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

    def test_parity_drop_checkpoints_migration_closes_legacy_waiting_runs_and_roundtrips(self) -> None:
        migration_path = (
            Path(__file__).resolve().parents[2]
            / "alembic/versions/m6b7c8d9e0f1_drop_ai_graph_checkpoints_and_writes.py"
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
                        "CREATE TABLE ai_agent_runs ("
                        "id VARCHAR(64) PRIMARY KEY, "
                        "status VARCHAR(32) NOT NULL, "
                        "error TEXT, "
                        "execution_state TEXT NOT NULL, "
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
                        "INSERT INTO ai_agent_runs (id, status, error, execution_state, updated_at) VALUES "
                        "('legacy-wait-approval', 'waiting_approval', NULL, '{}', :ts), "
                        "('legacy-wait-input', 'waiting_input', NULL, '{}', :ts), "
                        "('native-wait-approval', 'waiting_approval', NULL, '{\"workflowState\":{\"run_id\":\"native-wait-approval\"},\"nextNode\":\"approval_interrupt\"}', :ts), "
                        "('done-run', 'completed', NULL, '{}', :ts)"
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

                # Downgrade recreates both tables + indexes, re-upgrade drops them cleanly.
                module.downgrade()
                tables_after_down = set(inspect(conn).get_table_names())
                self.assertIn("ai_graph_checkpoints", tables_after_down)
                self.assertIn("ai_graph_writes", tables_after_down)

                module.upgrade()
                tables_after_reup = set(inspect(conn).get_table_names())
                self.assertNotIn("ai_graph_checkpoints", tables_after_reup)
                self.assertNotIn("ai_graph_writes", tables_after_reup)
        finally:
            engine.dispose()
