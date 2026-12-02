from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from threading import Lock
import time
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai.harness import (
    AIRunWorkerPool,
    AgentLoopEngine,
    BoundedToolDispatcher,
    ToolDispatchItem,
    append_tape_entry,
    load_run_tape,
)
from app.ai.runtime.single_turn import (
    ModelCapabilities,
    ModelStreamEvent,
    SingleTurnModelProvider,
    SingleTurnRequest,
    SingleTurnResult,
    SingleTurnToolCall,
)
from app.ai.tools.base import ToolDefinition
from app.ai.tools.registry import build_workspace_tool_registry
from app.core.enums import AIConversationVisibility, AiMode
from app.db.base import Base
from app.models.domain import (
    AIAgentRun,
    AIConversation,
    AIOperation,
    AIRunExecutionLease,
    AIRunTapeEntry,
    Family,
    User,
)
from app.services.ai_operations.execution_lease import claim_execution


class _ScriptedSingleTurnProvider(SingleTurnModelProvider):
    def __init__(self, turns: list[SingleTurnResult], *, on_call: Any = None) -> None:
        self.binding = None
        self.model_name = "scripted-single-turn"
        self.capabilities = ModelCapabilities(
            protocol="openai_chat",
            supports_vision=True,
            supports_prompt_cache=True,
            supports_temperature=True,
            supports_strict_tools=True,
            reasoning_mode="none",
            max_context_tokens=128_000,
            max_output_tokens=1024,
        )
        self.supports_vision = True
        self.prompt_cache_enabled = True
        self.max_output_tokens = 1024
        self._turns = list(turns)
        self._on_call = on_call
        self.requests: list[SingleTurnRequest] = []

    def stream_turn(self, request: SingleTurnRequest) -> Iterator[ModelStreamEvent]:
        self.requests.append(request)
        if self._on_call is not None:
            self._on_call(len(self.requests), request)
        result = self._turns.pop(0)
        if result.text:
            yield ModelStreamEvent(kind="text_delta", text=result.text)
        yield ModelStreamEvent(kind="turn_completed", result=result)


def _seed_run(session_factory) -> tuple[str, str, str, Any]:
    with session_factory() as db:
        family = Family(id="fam-eng", name="引擎测试家")
        user = User(id="user-eng", username="eng_user", display_name="小厨")
        conv = AIConversation(
            id="conv-eng",
            family_id=family.id,
            owner_user_id=user.id,
            mode=AiMode.RECOMMENDATION,
            prompt="今晚吃什么",
            response="",
            title="引擎测试会话",
            visibility=AIConversationVisibility.FAMILY,
            created_by=user.id,
        )
        run = AIAgentRun(
            id="run-eng",
            family_id=family.id,
            conversation_id=conv.id,
            agent_key="orchestrator",
            feature_key="ai_workspace_chat",
            status="running",
            created_by=user.id,
        )
        db.add_all([family, user, conv, run])
        db.commit()
        lease = claim_execution(db, family_id=family.id, run_id=run.id)
        db.commit()
        return family.id, conv.id, run.id, lease


def _memory_session_factory():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False, future=True)


def _tool_def(name: str, *, side_effect: str = "read", concurrency_mode: str = "parallel_safe") -> ToolDefinition:
    return ToolDefinition(
        name=name,
        display_name=name,
        description=name,
        input_schema={"type": "object"},
        output_schema={"type": "object"},
        permission="family:read",
        side_effect=side_effect,  # type: ignore[arg-type]
        concurrency_mode=concurrency_mode,  # type: ignore[arg-type]
        handler=lambda _c, _p: {"ok": True},
    )


def test_agent_loop_three_phase_transactions_commit_in_strict_order() -> None:
    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)
        observations: list[str] = []

        def on_model_call(step_idx: int, _req: SingleTurnRequest) -> None:
            with sf() as probe:
                lease_row = probe.get(AIRunExecutionLease, run_id)
                assert lease_row is not None
                # Tx A MUST have committed provider_started=True BEFORE upstream call
                assert lease_row.provider_started is True
                observations.append(f"model_step_{step_idx}_provider_started=True")

        def tool_handler(name: str, args: dict[str, Any], _p=None, call_id: str | None = None) -> dict[str, Any]:
            with sf() as probe:
                lease_row = probe.get(AIRunExecutionLease, run_id)
                assert lease_row is not None
                # Tx B MUST have persisted assistant_turn AND cleared provider_started BEFORE tool dispatch
                assert lease_row.provider_started is False
                tape = load_run_tape(probe, family_id=family_id, run_id=run_id)
                assert any(e.entry_type == "assistant_turn" for e in tape)
                observations.append(f"tool_{name}_{call_id}_after_tx_b")
            return {"tool": name, "args": args}

        provider = _ScriptedSingleTurnProvider(
            [
                SingleTurnResult(
                    text="",
                    tool_calls=[
                        SingleTurnToolCall(id="call_a", name="kitchen.read_planning_snapshot", model_name="kitchen_read_planning_snapshot", args={}),
                        SingleTurnToolCall(id="call_b", name="recipe.search", model_name="recipe_search", args={"query": "番茄"}),
                    ],
                ),
                SingleTurnResult(text="今晚推荐番茄炒蛋。"),
            ],
            on_call=on_model_call,
        )

        loop = AgentLoopEngine(
            session_factory=sf,
            provider=provider,
            lease=lease,
            family_id=family_id,
            run_id=run_id,
            conversation_id=conv_id,
            system_prompt_builder=lambda _s: "SYS",
            user_input_builder=lambda _s: "今晚吃什么",
            tools_provider=lambda _s: [
                _tool_def("kitchen.read_planning_snapshot"),
                _tool_def("recipe.search"),
            ],
            tool_handler=tool_handler,
        )
        res = loop.run()
        assert res.status == "completed"
        assert res.text == "今晚推荐番茄炒蛋。"
        assert res.step_count == 2
        assert observations == [
            "model_step_1_provider_started=True",
            "tool_kitchen.read_planning_snapshot_call_a_after_tx_b",
            "tool_recipe.search_call_b_after_tx_b",
            "model_step_2_provider_started=True",
        ]

        with sf() as probe:
            tape = load_run_tape(probe, family_id=family_id, run_id=run_id)
            assert [(e.seq, e.entry_type, e.tool_call_id) for e in tape] == [
                (1, "assistant_turn", None),
                (2, "tool_result", "call_a"),
                (3, "tool_result", "call_b"),
                (4, "assistant_turn", None),
            ]
            run_row = probe.get(AIAgentRun, run_id)
            assert run_row is not None and run_row.next_tape_seq == 4
    finally:
        engine_db.dispose()


def test_crash_recovery_replays_only_missing_calls_and_reuses_side_effect_receipt() -> None:
    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)

        # Simulate crash after Tx B committed 3 tool calls:
        #   - call_1 already wrote tool_result to Tape (Breakpoint 2: partial batch)
        #   - call_2 already committed AIOperation receipt before crashing before Tape write (Breakpoint 3!)
        #   - call_3 has not executed yet
        with sf() as db:
            append_tape_entry(
                db,
                family_id=family_id,
                run_id=run_id,
                conversation_id=conv_id,
                step_index=1,
                entry_type="assistant_turn",
                role="assistant",
                content_json={
                    "text": "",
                    "reasoningItems": [],
                    "toolCalls": [
                        {"id": "call_1", "name": "recipe.search", "modelName": "recipe_search", "args": {"q": "a"}},
                        {"id": "call_2", "name": "shopping.create_draft", "modelName": "shopping_create_draft", "args": {"x": 1}},
                        {"id": "call_3", "name": "food.search", "modelName": "food_search", "args": {"q": "b"}},
                    ],
                },
            )
            append_tape_entry(
                db,
                family_id=family_id,
                run_id=run_id,
                conversation_id=conv_id,
                step_index=1,
                entry_type="tool_result",
                role="tool",
                tool_call_id="call_1",
                tool_name="recipe.search",
                content_json={"output": {"already": True}, "modelName": "recipe_search", "status": "completed"},
            )
            from app.models.domain import AITaskDraft

            draft = AITaskDraft(
                id="draft-committed-before-crash",
                family_id=family_id,
                conversation_id=conv_id,
                source_run_id=run_id,
                draft_type="shopping_list",
                payload={"items": []},
                payload_hash="hash-1",
                idempotency_key=f"draft:{run_id}:call_2",
                status="committed",
            )
            db.add(draft)
            db.flush()
            db.add(
                AIOperation(
                    id="op-committed-before-crash",
                    family_id=family_id,
                    draft_id=draft.id,
                    run_id=run_id,
                    operation_type="shopping_list.create",
                    business_entity_type="shopping_list",
                    business_entity_ids=["shop-1"],
                    status="completed",
                    idempotency_key=f"tool_call:{run_id}:call_2",
                    result_json={"created": True},
                )
            )
            run_row = db.get(AIAgentRun, run_id)
            assert run_row is not None
            run_row.execution_state = {"currentStepIndex": 1}
            db.commit()

        executed: list[str] = []

        def tool_handler(name: str, args: dict[str, Any], _p=None, call_id: str | None = None) -> dict[str, Any]:
            executed.append(f"{name}:{call_id}")
            return {"fresh": True}

        provider = _ScriptedSingleTurnProvider([SingleTurnResult(text="恢复完成，未重复写入。")])
        loop = AgentLoopEngine(
            session_factory=sf,
            provider=provider,
            lease=lease,
            family_id=family_id,
            run_id=run_id,
            conversation_id=conv_id,
            system_prompt_builder=lambda _s: "SYS",
            user_input_builder=lambda _s: "继续",
            tools_provider=lambda _s: [
                _tool_def("recipe.search"),
                _tool_def("shopping.create_draft", side_effect="draft", concurrency_mode="serial_stateful"),
                _tool_def("food.search"),
            ],
            tool_handler=tool_handler,
        )
        res = loop.run()
        assert res.status == "completed"
        # ONLY call_3 ran; call_1 was already in Tape and call_2 recovered from AIOperation receipt!
        assert executed == ["food.search:call_3"]
        with sf() as probe:
            tape = load_run_tape(probe, family_id=family_id, run_id=run_id)
            call_2_entry = next(e for e in tape if e.tool_call_id == "call_2")
            assert call_2_entry.content_json["output"]["recoveredFrom"] == "ai_operation"
            assert call_2_entry.content_json["output"]["operationId"] == "op-committed-before-crash"
    finally:
        engine_db.dispose()


def test_bounded_tool_dispatcher_parallel_caps_order_barrier_and_static_pool_fallback(tmp_path: Path) -> None:
    # 1. File-backed pooled engine: real bounded concurrency (global=4, per_run=3) + exact original order
    file_engine = create_engine(f"sqlite:///{tmp_path / 'pool.db'}")
    try:
        lock = Lock()
        active = 0
        peak = 0
        events: list[str] = []

        def parallel_read(item: ToolDispatchItem) -> dict[str, Any]:
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            # Earlier calls sleep LONGER so out-of-order completion still reassembles in original order
            delay = float(item.args.get("delay", 0.01))
            time.sleep(delay)
            with lock:
                events.append(f"done:{item.call_id}")
                active -= 1
            return {"call": item.call_id}

        def serial_call(name: str, args: dict[str, Any], _p=None, call_id: str | None = None) -> dict[str, Any]:
            with lock:
                events.append(f"serial:{call_id}")
            return {"serial": call_id}

        dispatcher = BoundedToolDispatcher(
            serial_handler=serial_call,
            parallel_read_handler=parallel_read,
            db_bind=file_engine,
            global_max_concurrency=4,
            per_run_max_concurrency=3,
        )
        read_def = _tool_def("recipe.search", side_effect="read", concurrency_mode="parallel_safe")
        ctrl_def = _tool_def("skill.inject", side_effect="control", concurrency_mode="serial_stateful")

        batch = [
            ToolDispatchItem("c1", "recipe.search", "recipe_search", {"delay": 0.08}, definition=read_def),
            ToolDispatchItem("c2", "recipe.search", "recipe_search", {"delay": 0.05}, definition=read_def),
            ToolDispatchItem("c3", "recipe.search", "recipe_search", {"delay": 0.02}, definition=read_def),
            ToolDispatchItem("c4", "recipe.search", "recipe_search", {"delay": 0.02}, definition=read_def),
            ToolDispatchItem("c5", "skill.inject", "skill_inject", {}, definition=ctrl_def),
            ToolDispatchItem("c6", "recipe.search", "recipe_search", {"delay": 0.02}, definition=read_def),
        ]
        results = dispatcher.dispatch_batch(batch)
        assert [r.call_id for r in results] == ["c1", "c2", "c3", "c4", "c5", "c6"]
        assert 2 <= peak <= 3
        # Serial barrier c5 MUST execute after all 4 preceding parallel reads finished
        assert events.index("serial:c5") >= 4

        # 2. SQLite StaticPool MUST degrade automatically to serial execution (peak == 1)
        static_engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        try:
            serial_calls: list[str] = []
            static_dispatcher = BoundedToolDispatcher(
                serial_handler=lambda n, a, _p=None, cid=None: (serial_calls.append(str(cid)), {"ok": True})[1],
                parallel_read_handler=lambda _item: (_ for _ in ()).throw(AssertionError("must not run parallel on StaticPool")),
                db_bind=static_engine,
            )
            static_res = static_dispatcher.dispatch_batch(batch[:3])
            assert serial_calls == ["c1", "c2", "c3"]
            assert [r.call_id for r in static_res] == ["c1", "c2", "c3"]
        finally:
            static_engine.dispose()
    finally:
        file_engine.dispose()


def test_no_progress_sliding_window_injects_correction_note() -> None:
    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)
        # 6 consecutive failing steps followed by step 7 finishing after receiving correction note
        turns = [
            SingleTurnResult(
                text="",
                tool_calls=[
                    SingleTurnToolCall(id=f"c{i}", name="recipe.search", model_name="recipe_search", args={"q": "x"})
                ],
            )
            for i in range(1, 7)
        ] + [SingleTurnResult(text="已更换策略，请你补充具体食材。")]

        provider = _ScriptedSingleTurnProvider(turns)
        loop = AgentLoopEngine(
            session_factory=sf,
            provider=provider,
            lease=lease,
            family_id=family_id,
            run_id=run_id,
            conversation_id=conv_id,
            system_prompt_builder=lambda _s: "SYS",
            user_input_builder=lambda _s: "帮我查菜谱",
            tools_provider=lambda _s: [_tool_def("recipe.search")],
            tool_handler=lambda _n, _a, _p=None, _cid=None: {"status": "failed", "error": "boom", "code": "err"},
            no_progress_window=6,
        )
        res = loop.run()
        assert res.status == "completed"
        assert res.no_progress_interventions == 1
        # Step 7 prompt MUST contain the injected corrective system_note
        step7_messages = provider.requests[-1].messages
        assert any("已连续多步工具调用失败或未产生新进展" in str(m.get("content") or "") for m in step7_messages)
    finally:
        engine_db.dispose()


def test_worker_pool_bounded_and_runner_has_no_raw_daemon_thread() -> None:
    pool = AIRunWorkerPool(max_workers=2)
    try:
        lock = Lock()
        active = 0
        peak = 0

        def work(idx: int) -> int:
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.03)
            with lock:
                active -= 1
            return idx * 2

        futures = [pool.submit(work, i) for i in range(6)]
        assert [f.result(timeout=5) for f in futures] == [0, 2, 4, 6, 8, 10]
        assert peak <= 2
    finally:
        pool.shutdown(wait=True)
    assert pool.is_stopped is True
    with pytest.raises(RuntimeError, match="ai_run_worker_pool_stopped"):
        pool.submit(lambda: 1)

    # Verify runner.py no longer spawns raw `Thread(`
    runner_src = (Path(__file__).resolve().parents[2] / "app/ai/workflows/runner.py").read_text(encoding="utf-8")
    assert "from threading import Thread" not in runner_src
    assert "Thread(" not in runner_src

    # Verify read tools default to parallel_safe and draft/control tools default to serial_stateful
    reg = build_workspace_tool_registry()
    assert reg.get("kitchen.read_planning_snapshot").concurrency_mode == "parallel_safe"
    assert reg.get("recipe.batch_preview_cook").concurrency_mode == "parallel_safe"
    assert reg.get("skill.inject").concurrency_mode == "serial_stateful"
    assert reg.get("meal_plan.create_draft").concurrency_mode == "serial_stateful"
