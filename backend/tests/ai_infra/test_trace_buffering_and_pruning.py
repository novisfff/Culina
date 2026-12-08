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
            self.assertEqual(
            deleted,
            {"trace_spans": 1, "llm_exchanges": 1, "tape_entries": 1, "steer_messages": 0},
        )
            self.assertIsNone(db.get(AIRunTraceSpan, "span-old"))
            self.assertIsNotNone(db.get(AIRunTraceSpan, "span-fresh"))
            self.assertIsNone(db.get(AIRunLLMExchange, "ex-old"))
            self.assertIsNone(db.get(AIRunTapeEntry, done_tape.id))
            # Waiting run tape entry MUST NEVER be pruned
            self.assertIsNotNone(db.get(AIRunTapeEntry, active_tape.id))

    def test_tracer_reuses_outer_fence_without_cross_session_relock_and_retains_buffer_on_error(self) -> None:
        from sqlalchemy import event

        with self.SessionLocal() as db:
            conv, run = self._seed_run(db, run_id="run-outer-fence")
            lease = claim_execution(db, family_id=self.family.id, run_id=run.id)
            db.commit()

            fence = ExecutionFence(db, lease)
            fence.install()
            try:
                # Simulate outer transaction holding FOR UPDATE X-lock on lease row
                fence.check(force=True)
                self.assertTrue(fence.holds_active_tx_lock)

                tracer = AIRunTracer(
                    db=db,
                    family_id=self.family.id,
                    run_id=run.id,
                    conversation_id=conv.id,
                    user_id=self.user.id,
                    batch_size=2,
                )

                # Monitor SQL executed during durable tracer commit to ensure no second
                # session attempts `FOR UPDATE` on `ai_run_execution_leases`.
                durable_lease_locks: list[str] = []

                def _capture_sql(_conn, _cursor, statement, _params, _ctx, _execmany) -> None:
                    if "ai_run_execution_leases" in statement and "FOR UPDATE" in statement.upper():
                        durable_lease_locks.append(statement)

                engine = db.get_bind()
                event.listen(engine, "before_cursor_execute", _capture_sql)
                try:
                    with tracer.start_span("tool_call", "t-1"):
                        pass
                    with tracer.start_span("tool_call", "t-2"):
                        pass
                finally:
                    event.remove(engine, "before_cursor_execute", _capture_sql)

                self.assertEqual(durable_lease_locks, [])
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
            self.assertEqual(len(persisted), 2)

    def test_zero_retention_days_disables_pruning_and_conversation_cleanup_purges_tape(self) -> None:
        from app.services.ai_operations.conversation_cleanup import purge_ai_conversation_user_data

        old_ts = utcnow() - timedelta(days=30)
        with self.SessionLocal() as db:
            conv, run = self._seed_run(db, run_id="run-zero-retain", status="completed")
            run.execution_state = {"currentStepIndex": 3}
            entry = append_tape_entry(
                db,
                family_id=self.family.id,
                run_id=run.id,
                conversation_id=conv.id,
                step_index=1,
                entry_type="assistant_turn",
                role="assistant",
                content_json={"text": "retain me"},
            )
            entry.created_at = old_ts
            db.commit()

            deleted = prune_expired_ai_observability(db, trace_retention_days=0, tape_retention_days=0)
            self.assertEqual(
            deleted,
            {"trace_spans": 0, "llm_exchanges": 0, "tape_entries": 0, "steer_messages": 0},
        )
            self.assertIsNotNone(db.get(AIRunTapeEntry, entry.id))

            # Conversation purge must delete AIRunTapeEntry rows and reset run execution_state/next_tape_seq
            purge_ai_conversation_user_data(db, family_id=self.family.id, conversation_id=conv.id)
            db.commit()
            self.assertIsNone(db.get(AIRunTapeEntry, entry.id))
            refreshed = db.get(AIAgentRun, run.id)
            assert refreshed is not None
            self.assertEqual(refreshed.execution_state, {})
            self.assertEqual(refreshed.next_tape_seq, 0)

    def test_execution_fence_holds_active_tx_lock_after_savepoint_and_concurrent_flush_serialized(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        from sqlalchemy import event

        with self.SessionLocal() as db:
            conv, run = self._seed_run(db, run_id="run-savepoint-fence")
            lease = claim_execution(db, family_id=self.family.id, run_id=run.id)
            db.commit()

            fence = ExecutionFence(db, lease)
            fence.install()
            try:
                # Acquire lease lock INSIDE a nested SAVEPOINT then release the SAVEPOINT.
                with db.begin_nested():
                    fence.check(force=True)
                # Outer tx STILL holds InnoDB X-lock on lease row after SAVEPOINT ends!
                self.assertTrue(db.in_transaction())
                self.assertTrue(fence.holds_active_tx_lock)

                tracer = AIRunTracer(
                    db=db,
                    family_id=self.family.id,
                    run_id=run.id,
                    conversation_id=conv.id,
                    user_id=self.user.id,
                    batch_size=10,
                    buffered=True,
                )
                durable_lease_locks: list[str] = []

                def _capture_sql(_conn, _cursor, statement, _params, _ctx, _execmany) -> None:
                    if "ai_run_execution_leases" in statement and "FOR UPDATE" in statement.upper():
                        durable_lease_locks.append(statement)

                engine = db.get_bind()
                event.listen(engine, "before_cursor_execute", _capture_sql)
                try:
                    with tracer.start_span("tool_call", "sp-1"):
                        pass
                    with tracer.start_span("tool_call", "sp-2"):
                        pass
                    # Concurrent flush() calls must serialize cleanly with zero InvalidRequestError
                    with ThreadPoolExecutor(max_workers=4) as pool:
                        futs = [pool.submit(tracer.flush) for _ in range(4)]
                        counts = [f.result(timeout=5) for f in futs]
                    self.assertEqual(sum(counts), 2)
                finally:
                    event.remove(engine, "before_cursor_execute", _capture_sql)

                # Must re-verify on self.db (not second-connection FOR UPDATE)
                self.assertEqual(durable_lease_locks, [])
            finally:
                fence.remove()

    def test_prune_cli_rejects_non_positive_batch_size_and_handles_disabled_retention(self) -> None:
        import io
        from contextlib import redirect_stdout
        from types import SimpleNamespace
        from unittest.mock import patch

        from app.core.utils import create_id
        from scripts import prune_ai_trace_records

        for bad_size in ("0", "-1"):
            with self.assertRaises(SystemExit) as ctx:
                prune_ai_trace_records.parse_args(["--batch-size", bad_size])
            self.assertNotEqual(ctx.exception.code, 0)

        old_ts = utcnow() - timedelta(days=30)
        with self.SessionLocal() as db:
            conv, run = self._seed_run(db, run_id="run-cli-prune", status="completed")
            for idx in range(3):
                db.add(
                    AIRunTraceSpan(
                        id=create_id("ai_span"),
                        family_id=self.family.id,
                        run_id=run.id,
                        conversation_id=conv.id,
                        trace_id="trace-cli-prune",
                        span_id=f"span-cli-{idx}",
                        span_type="tool_call",
                        name="inventory.read",
                        status="completed",
                        started_at=old_ts,
                        ended_at=old_ts,
                    )
                )
            db.commit()

        # Disabled retention (<= 0) must report 0 even on --dry-run
        disabled_out = io.StringIO()
        with (
            patch.object(prune_ai_trace_records, "SessionLocal", self.SessionLocal),
            patch.object(
                prune_ai_trace_records,
                "get_settings",
                return_value=SimpleNamespace(ai_trace_retention_days=0),
            ),
            redirect_stdout(disabled_out),
        ):
            prune_ai_trace_records.main(["--dry-run"])
        self.assertIn("retention_days=0 trace_spans=0 llm_exchanges=0 dry_run=true", disabled_out.getvalue())

        # Positive batch-size=2 deletes all 3 expired spans across 2 iterations and terminates
        live_out = io.StringIO()
        with (
            patch.object(prune_ai_trace_records, "SessionLocal", self.SessionLocal),
            patch.object(
                prune_ai_trace_records,
                "get_settings",
                return_value=SimpleNamespace(ai_trace_retention_days=7),
            ),
            redirect_stdout(live_out),
        ):
            prune_ai_trace_records.main(["--batch-size", "2"])
        self.assertIn("retention_days=7 trace_spans=3 llm_exchanges=0 dry_run=false", live_out.getvalue())
