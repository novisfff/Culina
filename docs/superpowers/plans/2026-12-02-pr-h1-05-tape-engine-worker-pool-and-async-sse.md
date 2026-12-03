# PR-H1-05 Implementation Plan — Tape Persistence, Two-Phase `AgentLoopEngine`, Bounded Concurrency Pool, `AIRunWorkerPool`, Async Live-Tail SSE & Trace Buffering/Pruning

> **Spec Reference**: `docs/superpowers/specs/2026-12-02-culina-agent-harness-v2-design.md` (§3.1, §3.2, §3.6, §4.1, §4.4, §6.1, §6.2, §9.1(4), §10.1, §11)
> **Branch**: `feature/pr-h1-05-tape-engine-worker-pool-and-async-sse` (branched off `main @ 579dd98f`, Alembic head `j3e4f5a6b7c8`)
> **Single-Track Principle**: Build the production-grade harness infrastructure and immediately delete the unbounded raw `Thread(daemon=True)` stream worker and synchronous one-shot SSE replay limitation; leave `PR-H1-06` cleanly positioned for Parity Gate verification and direct cutover/removal of LangGraph.

---

## 1. Deliverables & Architecture Map

### Task 1: Alembic Migration (`k4f5a6b7c8d9`) + ORM Models
- **Migration**: `backend/alembic/versions/k4f5a6b7c8d9_add_ai_run_tape_entries_and_run_state.py` (`down_revision = "j3e4f5a6b7c8"`):
  - Extend `ai_agent_runs`:
    - `execution_state: JSON NOT NULL` (3-step MySQL 8.0 + SQLite safe: `add_column(nullable=True)` → backfill `JSON_OBJECT()` / `'{}'` → `alter_column(nullable=False)` / `batch_alter_table`).
    - `next_tape_seq: BIGINT NOT NULL DEFAULT 0` (`server_default="0"`).
  - Create `ai_run_tape_entries`:
    - `id VARCHAR(64) PK`
    - `family_id VARCHAR(64) NOT NULL FK -> families.id ON DELETE CASCADE`
    - `run_id VARCHAR(64) NOT NULL FK -> ai_agent_runs.id ON DELETE CASCADE`
    - `conversation_id VARCHAR(64) NULL FK -> ai_conversations.id ON DELETE CASCADE`
    - `seq BIGINT NOT NULL`
    - `step_index INTEGER NOT NULL`
    - `entry_type VARCHAR(40) NOT NULL`
    - `role VARCHAR(24) NOT NULL`
    - `tool_call_id VARCHAR(128) NULL`
    - `tool_name VARCHAR(120) NULL`
    - `content_json JSON NOT NULL`
    - `summary_text VARCHAR(500) NULL`
    - `token_estimate INTEGER NOT NULL DEFAULT 0`
    - `is_offloadable BOOLEAN NOT NULL DEFAULT FALSE`
    - `created_at DATETIME(6) NOT NULL` (`DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql")`)
    - Constraints & indexes:
      - `UNIQUE(run_id, seq)` (`uq_ai_run_tape_entries_run_seq`)
      - `UNIQUE(run_id, tool_call_id)` (`uq_ai_run_tape_entries_run_tool_call_id`)
      - `INDEX(family_id, run_id, step_index)` (`ix_ai_run_tape_entries_family_run_step`)
      - `INDEX(conversation_id, created_at)` (`ix_ai_run_tape_entries_conversation_created`)
  - Clean `downgrade()` restoring prior schema.
- **ORM Models** (`backend/app/models/domain.py`):
  - Add `execution_state: Mapped[dict[str, Any]]` and `next_tape_seq: Mapped[int]` on `AIAgentRun`.
  - Add `AIRunTapeEntry(Base)` matching exact columns, constraints, and indexes.
- **TDD Verification**: `backend/tests/ai_infra/test_tape_migration.py` verifying upgrade, default values, unique constraints (including multiple NULL `tool_call_id` rows), downgrade, and re-upgrade roundtrip, plus `alembic heads` returning single head `k4f5a6b7c8d9`.

### Task 2: Event Tape Store (`backend/app/ai/harness/tape.py`)
- Strictly imports ONLY allowlisted ORM models (`AIAgentRun`, `AIRunTapeEntry`, `AIOperation`, `AITaskDraft`) to satisfy `test_ai_harness_never_imports_business_domain_orm_models`.
- Core operations (all `family_id`-scoped and respecting §3.6 global lock order `Lease -> Run -> ...`):
  - `append_tape_entry(...)`: locks `AIAgentRun` (`with_for_update()`), increments `run.next_tape_seq`, inserts `AIRunTapeEntry`, flushes and returns row; idempotent on existing `(run_id, tool_call_id)`.
  - `load_run_tape(db, *, family_id, run_id)` ordered by `seq ASC`.
  - `load_tape_entry_by_seq(db, *, family_id, run_id, seq)` (foundation for Wave 2 `workspace.read_tape_entry`).
  - `find_existing_tool_result(db, *, family_id, run_id, tool_call_id)` + `find_existing_side_effect_receipt(db, *, family_id, run_id, tool_call_id)` (looks up existing `AITaskDraft` / `AIOperation` matching `tool_call_id` to prevent duplicate side effects across crashes).
  - `find_unmatched_assistant_tool_calls(entries)` for Breakpoint 2 / 3 crash recovery.
  - `project_tape_to_messages(entries)` converting persisted Tape entries to canonical `SingleTurnModelProvider` multi-turn messages (preserving `reasoning_items`, `tool_calls`, `tool` results, and `user` outcome entries).
  - `estimate_json_tokens(payload)` helper for `token_estimate` tracking.

### Task 3: Tool Concurrency Mode & Process-Shared Bounded Read-Only Concurrency Pool (`backend/app/ai/harness/dispatcher.py`)
- **Settings (`backend/app/core/config.py`)**:
  - `ai_worker_max_concurrency: int = 6`
  - `ai_read_tool_global_max_concurrency: int = 4`
  - `ai_read_tool_per_run_max_concurrency: int = 3`
  - `ai_tape_retention_days: int = 7`
  - `ai_trace_batch_size: int = 8`
  - Validator ensuring positive values and `ai_read_tool_per_run_max_concurrency <= ai_read_tool_global_max_concurrency`.
- **Tool Metadata (`backend/app/ai/tools/base.py`, `backend/app/ai/tools/catalog/common.py`)**:
  - Add `concurrency_mode: Literal["parallel_safe", "serial_stateful"] = "serial_stateful"` to `ToolDefinition`.
  - Default `concurrency_mode = "parallel_safe"` for `side_effect == "read"` tools in `register_tool(...)` unless explicitly overridden, and `"serial_stateful"` for `"control"`, `"draft"`, `"write"`, and script tools.
- **`BoundedToolDispatcher` (`backend/app/ai/harness/dispatcher.py`)**:
  - Process-wide global `BoundedSemaphore` (`ai_read_tool_global_max_concurrency`, default `4`) + per-run concurrency cap (`ai_read_tool_per_run_max_concurrency`, default `3`).
  - Contiguous `parallel_safe` read calls in a single step batch execute concurrently via bounded executor with an **independent short-lived DB Session** per call (immediately closed in `finally`!).
  - Automatic SQLite `StaticPool` detection (`dialect.name == "sqlite" and isinstance(pool, StaticPool)`) degrades seamlessly to serial execution on the caller's session.
  - `serial_stateful` tools act as ordering barriers and execute serially in exact order.
  - Every result is returned strictly in **original model `tool_call_id` order**.

### Task 4: Two-Phase Step-Persisted `AgentLoopEngine` (`backend/app/ai/harness/engine.py`)
- **Budget & Profile Expansion (`backend/app/ai/workflows/orchestrator/profiles.py`)**:
  - Expand `OrchestratorBudgetConfig` with `soft_step_limit` and `hard_step_limit` (`main_workspace`: `soft_step_limit=24`, `hard_step_limit=40`, `max_total_tool_calls_per_run=100`, `max_business_skills_per_run=8`; `recipe_cook_page`: `soft_step_limit=6`, `hard_step_limit=8`, `max_business_skills_per_run=0`).
- **3-Phase Short-Transaction State Machine (`AgentLoopEngine`)**:
  - **Transaction A (`StepPrepare`)**: short fenced session (`ExecutionFence`) locks `AIRunExecutionLease` → checks `cancellation_wins` → marks `lease.provider_started = True` → advances `execution_state.currentStepIndex` → commits & closes DB session BEFORE any upstream HTTP call!
  - **Model Turn (Zero DB lock/connection held)**: builds canonical messages from Layer-0 `system` + Layer-1 `ContextAssembler` + Tape entries + Layer-2 `<runtime_context>` (with extraction-aware single image offloading matching `tool_loop.py`), invokes `SingleTurnModelProvider.stream_turn(...)`, forwards `text_delta` callbacks without holding any DB session.
  - **Transaction B (`PersistAssistant`)**: short fenced session immediately persists `assistant_turn` (text, `reasoning_items`, complete `tool_calls` with stable `tool_call_id`s) to `ai_run_tape_entries`, clears `lease.provider_started = False`, persists `execution_state`, and **commits BEFORE dispatching ANY tool**!
  - **Tool Dispatch**: dispatches `tool_calls` via `BoundedToolDispatcher` with `(run_id, tool_call_id)` idempotency lookup (skipping already-recorded tool results on resume/recovery). Handles control-flow interrupts (`ApprovalRequired`, `HumanInputRequired`, `AIExecutionCancelled`, `ToolBudgetHardStop`) cleanly.
  - **Transaction C (`PersistToolResults`)**: short fenced session writes every `tool_result` (and `skill_injection`) in original `tool_call_id` order to `ai_run_tape_entries`, updates `execution_state` (`injectedSkills`, `injectionHistory`, `budgetUsage`, `noProgressStreak`, `pendingApproval`, `pendingHumanInput`), and commits!
  - **No-Progress Sliding Window Guard (Spec §6.2)**: tracks consecutive steps where all tool calls failed or returned unchanged duplicate results; after 6 consecutive no-progress steps, injects a corrective `system_note` into Tape instructing the model to switch strategy or ask the user via `human.request_input`, and enforces `soft_step_limit` finalization + `hard_step_limit` stop.

### Task 5: Bounded `AIRunWorkerPool` (`backend/app/ai/harness/worker_pool.py`) + Remove Raw `Thread(daemon=True)`
- Bounded `ThreadPoolExecutor(max_workers=settings.ai_worker_max_concurrency, thread_name_prefix="ai-run-worker")` managed by `AIRunWorkerPool` with graceful `shutdown(wait=True)` wired into FastAPI `lifespan` (`backend/app/main.py`).
- Replace the raw `Thread(target=consume_stream_graph_worker, daemon=True)` in `backend/app/ai/workflows/runner.py` with `get_ai_run_worker_pool().submit(...)`!

### Task 6: In-Process Async `ConversationEventBroker` + True Async Live-Tail SSE
- **`ConversationEventBroker` (`backend/app/services/ai_event_broker.py`)**:
  - Lives in `app.services` (zero imports of `app.ai` — preserves AST layer boundaries!).
  - Thread-safe subscription registry keyed by `(family_id, conversation_id)` storing `(asyncio.AbstractEventLoop, asyncio.Event)`.
  - `publish(family_id, conversation_id, sequence)` wakes all matching async subscribers via `loop.call_soon_threadsafe(event.set)`.
- **Commit-Before-Notify Hook in `AITimelineService` (`backend/app/services/ai_timeline.py`)**:
  - `_add_event(...)` queues `(family_id, conversation_id, sequence)` in `session.info["_ai_broker_pending_events"]` and attaches a one-time SQLAlchemy `after_commit` / `after_rollback` listener on the Session.
  - On `after_commit`: drains and publishes to `ConversationEventBroker` (guarantees commit strictly precedes SSE wakeup!).
  - On `after_rollback`: clears pending notifications (zero phantom wakeups!).
- **Async Live-Tail SSE Endpoint (`backend/app/api/ai.py`)**:
  - Upgrade `GET /api/ai/conversations/{conversation_id}/events/stream` to **`async def`** with `follow: bool = Query(default=True)`.
  - Uses a short-lived DB Session ONLY during auth/access check & event fetch, closing the session BEFORE yielding/waiting on `ConversationEventBroker` (**0 DB connections held while waiting**!).
  - Supports both FastAPI `dependency_overrides[get_db]` (in tests) and production `SessionLocal`.
  - When `follow=True` and the conversation has an active (`pending`/`running`/`cancelling`) run: waits on `ConversationEventBroker` with 1.5s fallback status poll and 15s `: keepalive\n\n` SSE heartbeat until a terminal event is emitted, no active run remains, or the client disconnects (`await request.is_disconnected()`).
  - When no active run exists or `follow=False`: replays committed events after `cursor` (`after_sequence` / `Last-Event-ID`) and closes immediately (100% backward-compatible with replay-only clients/tests).

### Task 7: `AIRunTracer` Batch Buffering, `ExecutionFence` Inheritance & Periodic Pruning
- **`AIRunTracer` (`backend/app/ai/observability/tracer.py`)**:
  - Non-critical finished spans buffer in memory up to `ai_trace_batch_size` (default `8`) and flush in a single short durable transaction; critical spans (`run`, `orchestrator_round`, `error`, `approval`, `auto_execution`), explicit `flush()`, and context exit flush immediately so tests and failure traces never lose events.
  - `_commit_durable_*` wraps durable commits in `inherited_execution_fence(self.db, durable_db)` so fenced-out stale workers cannot write trace rows after losing ownership!
- **Periodic Pruning (`backend/app/services/ai_operations/observability_retention.py` + `execution_worker.py`)**:
  - `prune_expired_ai_observability(db, *, trace_retention_days, tape_retention_days, batch_size)` deletes expired `AIRunTraceSpan`, `AIRunLLMExchange`, and terminal-run `AIRunTapeEntry` rows in bounded batches (strictly skipping non-terminal runs!).
  - Invoked on a throttled interval (default hourly) from `RunRecoveryWorker`.

---

## 2. Verification Plan (TDD)

1. `backend/tests/ai_infra/test_tape_migration.py`: Alembic migration upgrade/downgrade/re-upgrade, `ai_agent_runs` defaults, `ai_run_tape_entries` unique constraints & multi-NULL `tool_call_id`, single Alembic head check.
2. `backend/tests/ai_infra/test_agent_loop_engine.py`:
   - 3-phase short-transaction ordering (Tx A marks `provider_started=True` and commits BEFORE provider call; provider runs with zero active DB tx; Tx B persists `assistant_turn` + `tool_calls` and clears `provider_started=False` BEFORE any tool executes; Tx C persists `tool_result`s in original `tool_call_id` order).
   - Crash breakpoint recovery: (a) Tx B committed before tool execution, (b) half-completed tool batch with `(run_id, tool_call_id)` idempotency avoiding duplicate side-effect execution.
   - `BoundedToolDispatcher`: parallel execution of `parallel_safe` read tools on pooled engine respects global cap `4` & per-run cap `3`, closes each short session, preserves original `tool_call_id` order, acts as barrier around `serial_stateful` tools, and automatically falls back to serial on SQLite `StaticPool`.
   - No-progress 6-step sliding window injects corrective note + `soft_step_limit` finalization + `hard_step_limit` stop.
   - `AIRunWorkerPool` bounded concurrency, submission, and clean shutdown drain (and zero raw `Thread(daemon=True)` in `runner.py`).
3. `backend/tests/ai_infra/test_async_sse_and_broker.py`:
   - `ConversationEventBroker` commit-before-notify (rollback produces zero wakeups; commit wakes async subscriber immediately).
   - Async Live-Tail `GET /api/ai/conversations/{id}/events/stream`: streams newly committed events live while run is active, closes cleanly on terminal event, holds zero DB sessions during wait, respects `Last-Event-ID` & `after_sequence` & `require_ai_conversation_access` (404 on cross-family/private unauthorized access).
4. `backend/tests/ai_infra/test_trace_buffering_and_pruning.py`:
   - `AIRunTracer` batches non-critical spans into fewer durable commits, flushes on critical spans / `flush()`, and respects `ExecutionFence` (fenced-out worker raises/blocks trace write).
   - `prune_expired_ai_observability` prunes old trace/exchange/terminal-tape rows in batches while NEVER deleting tape entries of active/waiting runs.
5. Full local gates:
   - `PYTHONPATH=. python -m alembic heads` (single head `k4f5a6b7c8d9`)
   - `PYTHONPATH=. python scripts/run_ci_test_group.py ai`
   - `PYTHONPATH=. python -m pytest -q tests/ai_evals/`
   - `PYTHONPATH=. python scripts/run_ai_harness_benchmark.py run --mode dry-run --output ...`
   - `python -m compileall -q app`
   - `git diff --check`
