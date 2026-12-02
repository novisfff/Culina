from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.ai.harness.tape import append_tape_entry
from app.ai.observability.tracer import AIRunTracer
from app.core.enums import AIConversationVisibility, AiMode
from app.core.utils import utcnow
from app.models.domain import (
    AIAgentRun,
    AIConversation,
    AIRunExecutionLease,
    AIRunLLMExchange,
    AIRunTapeEntry,
    AIRunTraceSpan,
)
from app.services.ai_operations.execution_lease import ExecutionFence, ExecutionLeaseLost, claim_execution
from app.services.ai_operations.observability_retention import prune_expired_ai_observability
from tests.ai_infra._support import AIAgentInfraTestCase


class TraceBufferingAndPruningTestCase(AIAgentInfraTestCase):
    def _seed_run(self, db, *, run_id: str, status: str = "running") -> tuple[AIConversation, AIAgentRun]:
        conv = AIConversation(
            id=f"conv-{run_id}",
            family_id=self.family.id,
            owner_user_id=self.user.id,
            mode=AiMode.RECOMMENDATION,
            prompt="测试",
            response="",
            title="Trace 测试",
            visibility=AIConversationVisibility.FAMILY,
            created_by=self.user.id,
        )
        run = AIAgentRun(
            id=run_id,
            family_id=self.family.id,
            conversation_id=conv.id,
            agent_key="orchestrator",
            feature_key="ai_workspace_chat",
            status=status,
            created_by=self.user.id,
        )
        db.add_all([conv, run])
        db.commit()
        return conv, run

    def test_tracer_batches_non_critical_spans_and_inherits_execution_fence(self) -> None:
        with self.SessionLocal() as db:
            conv, run = self._seed_run(db, run_id="run-trace-batch")
            lease = claim_execution(db, family_id=self.family.id, run_id=run.id)
            db.commit()

            fence = ExecutionFence(db, lease)
            fence.install()
            try:
                tracer = AIRunTracer(
                    db=db,
                    family_id=self.family.id,
                    run_id=run.id,
                    conversation_id=conv.id,
                    user_id=self.user.id,
                    batch_size=4,
                )
                with tracer.start_span("orchestrator_round", "round-1") as root:
                    for idx in range(6):
                        with tracer.start_span("tool_call", f"tool-{idx}", parent_span_id=root.span_id):
                            pass
                # 1 commit for root start + 1 commit at batch_size=4 + 1 commit for root finish + 1 commit for remaining 2 = 4 commits
                # (vs 14 separate commits without batching!)
                self.assertLessEqual(tracer.durable_commit_count, 5)
            finally:
                fence.remove()

            persisted = list(
                db.scalars(
                    select(AIRunTraceSpan).where(
                        AIRunTraceSpan.family_id == self.family.id,
                        AIRunTraceSpan.run_id == run.id,
                    )
                )
            )
            self.assertEqual(len(persisted), 7)

            # Revoke lease ownership -> fenced-out worker MUST NOT commit phantom trace rows
            lease_row = db.get(AIRunExecutionLease, run.id)
            assert lease_row is not None
            lease_row.worker_id = None
            db.commit()

            db.info["ai_execution_lease"] = lease
            try:
                fenced_tracer = AIRunTracer(
                    db=db,
                    family_id=self.family.id,
                    run_id=run.id,
                    conversation_id=conv.id,
                    user_id=self.user.id,
                )
                with self.assertRaises(ExecutionLeaseLost):
                    fenced_tracer._commit_durable_span(
                        AIRunTraceSpan(
                            id="span-phantom",
                            family_id=self.family.id,
                            run_id=run.id,
                            conversation_id=conv.id,
                            trace_id="t-phantom",
                            span_id="span-phantom",
                            span_type="test",
                            name="phantom",
                            status="completed",
                            started_at=utcnow(),
                            input_summary={},
                            output_summary={},
                            payload={},
                        )
                    )
            finally:
                db.info.pop("ai_execution_lease", None)

            self.assertIsNone(db.get(AIRunTraceSpan, "span-phantom"))

    def test_prune_expired_ai_observability_removes_old_terminal_records_and_keeps_active_tape(self) -> None:
        old_ts = utcnow() - timedelta(days=15)
        fresh_ts = utcnow() - timedelta(days=1)

        with self.SessionLocal() as db:
            conv_done, run_done = self._seed_run(db, run_id="run-old-done", status="completed")
            conv_active, run_active = self._seed_run(db, run_id="run-old-waiting", status="waiting_approval")

            old_span = AIRunTraceSpan(
                id="span-old",
                family_id=self.family.id,
                run_id=run_done.id,
                conversation_id=conv_done.id,
                trace_id="trace-old",
                span_id="span-old",
                span_type="tool_call",
                name="old",
                status="completed",
                started_at=old_ts,
                input_summary={},
                output_summary={},
                payload={},
            )
            fresh_span = AIRunTraceSpan(
                id="span-fresh",
                family_id=self.family.id,
                run_id=run_done.id,
                conversation_id=conv_done.id,
                trace_id="trace-fresh",
                span_id="span-fresh",
                span_type="tool_call",
                name="fresh",
                status="completed",
                started_at=fresh_ts,
                input_summary={},
                output_summary={},
                payload={},
            )
            old_ex = AIRunLLMExchange(
                id="ex-old",
                family_id=self.family.id,
                run_id=run_done.id,
                conversation_id=conv_done.id,
                trace_id="trace-old",
                provider_round=1,
                attempt_index=1,
                mode="stream",
                model="gpt-4o",
                status="completed",
                started_at=old_ts,
                request_messages=[],
                request_tools=[],
                request_options={},
                response_message={},
                response_tool_calls=[],
                stream_chunks=[],
                token_usage={},
            )
            db.add_all([old_span, fresh_span, old_ex])

            done_tape = append_tape_entry(
                db,
                family_id=self.family.id,
                run_id=run_done.id,
                conversation_id=conv_done.id,
                step_index=1,
                entry_type="assistant_turn",
                role="assistant",
                content_json={"text": "old done"},
            )
            done_tape.created_at = old_ts
            active_tape = append_tape_entry(
                db,
                family_id=self.family.id,
                run_id=run_active.id,
                conversation_id=conv_active.id,
                step_index=1,
                entry_type="assistant_turn",
                role="assistant",
                content_json={"text": "still waiting approval"},
            )
            active_tape.created_at = old_ts
            db.commit()

            deleted = prune_expired_ai_observability(db, trace_retention_days=7, tape_retention_days=7)
            self.assertEqual(deleted, {"trace_spans": 1, "llm_exchanges": 1, "tape_entries": 1})
            self.assertIsNone(db.get(AIRunTraceSpan, "span-old"))
            self.assertIsNotNone(db.get(AIRunTraceSpan, "span-fresh"))
            self.assertIsNone(db.get(AIRunLLMExchange, "ex-old"))
            self.assertIsNone(db.get(AIRunTapeEntry, done_tape.id))
            # Waiting run tape entry MUST NEVER be pruned
            self.assertIsNotNone(db.get(AIRunTapeEntry, active_tape.id))
