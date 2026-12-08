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
from app.core.enums import AIConversationVisibility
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

    # Verify workspace runner modules no longer spawn raw `Thread(`
    harness_dir = Path(__file__).resolve().parents[2] / "app/ai/harness"
    for runner_file in sorted(harness_dir.glob("workspace_*.py")):
        runner_src = runner_file.read_text(encoding="utf-8")
        assert "from threading import Thread" not in runner_src, runner_file.name
        assert "Thread(" not in runner_src, runner_file.name

    # Verify read tools default to parallel_safe and draft/control tools default to serial_stateful
    reg = build_workspace_tool_registry()
    assert reg.get("kitchen.read_planning_snapshot").concurrency_mode == "parallel_safe"
    assert reg.get("recipe.batch_preview_cook").concurrency_mode == "parallel_safe"
    assert reg.get("inventory.read").concurrency_mode == "parallel_safe"
    assert reg.get("catalog.resolve").concurrency_mode == "parallel_safe"
    assert reg.get("shopping.read").concurrency_mode == "parallel_safe"
    assert reg.get("skill.inject").concurrency_mode == "serial_stateful"
    assert reg.get("meal_plan.create_draft").concurrency_mode == "serial_stateful"


def test_agent_loop_works_with_expire_on_commit_true_session_factory() -> None:
    """Production `SessionLocal` uses `expire_on_commit=True`; engine MUST NEVER leak ORM instances."""
    engine_db = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine_db)
    sf = sessionmaker(bind=engine_db, autoflush=False, autocommit=False, expire_on_commit=True, future=True)
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)
        provider = _ScriptedSingleTurnProvider(
            [
                SingleTurnResult(
                    text="",
                    tool_calls=[
                        SingleTurnToolCall(
                            id="call_exp_1",
                            name="recipe.search",
                            model_name="recipe_search",
                            args={"q": "番茄"},
                        )
                    ],
                ),
                SingleTurnResult(text="已使用 expire_on_commit=True 正常完成。"),
            ]
        )
        loop = AgentLoopEngine(
            session_factory=sf,
            provider=provider,
            lease=lease,
            family_id=family_id,
            run_id=run_id,
            conversation_id=conv_id,
            system_prompt_builder=lambda _s: "SYS",
            user_input_builder=lambda _s: "找番茄菜谱",
            tools_provider=lambda _s: [_tool_def("recipe.search")],
            tool_handler=lambda _n, _a, _p=None, _cid=None: {"recipes": ["番茄炒蛋"]},
        )
        res = loop.run()
        assert res.status == "completed"
        assert res.text == "已使用 expire_on_commit=True 正常完成。"
        assert res.step_count == 2
    finally:
        engine_db.dispose()


def test_initial_recovery_handles_cancellation_breakpoint1_and_completed_final_turn() -> None:
    # 1. Breakpoint 1: provider_started=True MUST fail closed with execution_outcome_unknown without calling LLM
    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)
        with sf() as db:
            lease_row = db.get(AIRunExecutionLease, run_id)
            assert lease_row is not None
            lease_row.provider_started = True
            db.commit()
        provider = _ScriptedSingleTurnProvider([SingleTurnResult(text="should not run")])
        loop = AgentLoopEngine(
            session_factory=sf,
            provider=provider,
            lease=lease,
            family_id=family_id,
            run_id=run_id,
            conversation_id=conv_id,
            system_prompt_builder=lambda _s: "SYS",
            user_input_builder=lambda _s: "测试",
            tools_provider=lambda _s: [],
            tool_handler=lambda _n, _a, _p=None, _cid=None: {},
        )
        res = loop.run()
        assert res.status == "failed"
        assert res.error_code == "execution_outcome_unknown"
        assert len(provider.requests) == 0
    finally:
        engine_db.dispose()

    # 2. Completed final assistant_turn on Tape -> returns completed immediately without re-calling LLM
    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)
        with sf() as db:
            append_tape_entry(
                db,
                family_id=family_id,
                run_id=run_id,
                conversation_id=conv_id,
                step_index=1,
                entry_type="assistant_turn",
                role="assistant",
                content_json={"text": "已完成的最终回复", "toolCalls": []},
            )
            db.commit()
        provider = _ScriptedSingleTurnProvider([SingleTurnResult(text="should not run")])
        loop = AgentLoopEngine(
            session_factory=sf,
            provider=provider,
            lease=lease,
            family_id=family_id,
            run_id=run_id,
            conversation_id=conv_id,
            system_prompt_builder=lambda _s: "SYS",
            user_input_builder=lambda _s: "测试",
            tools_provider=lambda _s: [],
            tool_handler=lambda _n, _a, _p=None, _cid=None: {},
        )
        res = loop.run()
        assert res.status == "completed"
        assert res.text == "已完成的最终回复"
        assert len(provider.requests) == 0
    finally:
        engine_db.dispose()

    # 3. Cancelled run with unmatched tool_calls -> returns cancelled immediately without executing tools
    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)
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
                    "toolCalls": [{"id": "c1", "name": "recipe.search", "modelName": "recipe_search", "args": {}}],
                },
            )
            run_row = db.get(AIAgentRun, run_id)
            assert run_row is not None
            run_row.status = "cancelling"
            db.commit()
        executed: list[str] = []
        provider = _ScriptedSingleTurnProvider([])
        loop = AgentLoopEngine(
            session_factory=sf,
            provider=provider,
            lease=lease,
            family_id=family_id,
            run_id=run_id,
            conversation_id=conv_id,
            system_prompt_builder=lambda _s: "SYS",
            user_input_builder=lambda _s: "测试",
            tools_provider=lambda _s: [_tool_def("recipe.search")],
            tool_handler=lambda n, _a, _p=None, _cid=None: (executed.append(n), {})[1],
        )
        res = loop.run()
        assert res.status == "cancelled"
        assert executed == []
    finally:
        engine_db.dispose()


def test_mid_batch_human_input_interrupt_preserves_prefix_and_resumes_cleanly() -> None:
    from app.services.ai_contracts.errors import HumanInputRequired

    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)
        executed: list[str] = []

        def tool_handler(name: str, args: dict[str, Any], _p=None, call_id: str | None = None) -> dict[str, Any]:
            executed.append(f"{name}:{call_id}")
            if name == "human.request_input":
                raise HumanInputRequired({"question": "想吃辣的吗？"})
            return {"ok": True, "call": call_id}

        provider_1 = _ScriptedSingleTurnProvider(
            [
                SingleTurnResult(
                    text="",
                    tool_calls=[
                        SingleTurnToolCall(id="c_pre", name="recipe.search", model_name="recipe_search", args={"q": "鸡"}),
                        SingleTurnToolCall(id="c_ask", name="human.request_input", model_name="human_request_input", args={"q": "辣？"}),
                        SingleTurnToolCall(id="c_tail", name="food.search", model_name="food_search", args={"q": "椒"}),
                    ],
                )
            ]
        )
        loop_1 = AgentLoopEngine(
            session_factory=sf,
            provider=provider_1,
            lease=lease,
            family_id=family_id,
            run_id=run_id,
            conversation_id=conv_id,
            system_prompt_builder=lambda _s: "SYS",
            user_input_builder=lambda _s: "帮我选晚餐",
            tools_provider=lambda _s: [
                _tool_def("recipe.search"),
                _tool_def("human.request_input", side_effect="control", concurrency_mode="serial_stateful"),
                _tool_def("food.search"),
            ],
            tool_handler=tool_handler,
        )
        res_1 = loop_1.run()
        assert res_1.status == "waiting_input"
        assert res_1.pending_human_input == {"question": "想吃辣的吗？"}
        assert executed == ["recipe.search:c_pre", "human.request_input:c_ask"]

        with sf() as db:
            tape = load_run_tape(db, family_id=family_id, run_id=run_id)
            assert [(e.entry_type, e.tool_call_id, e.content_json.get("status")) for e in tape] == [
                ("assistant_turn", None, None),
                ("tool_result", "c_pre", "completed"),
                ("tool_result", "c_ask", "waiting_input"),
                ("tool_result", "c_tail", "skipped_due_to_interrupt"),
            ]
            # Append human answer and resume in a new engine instance
            append_tape_entry(
                db,
                family_id=family_id,
                run_id=run_id,
                conversation_id=conv_id,
                step_index=1,
                entry_type="human_input_outcome",
                role="user",
                content_json={"text": "微辣就可以"},
            )
            db.commit()

        executed.clear()
        provider_2 = _ScriptedSingleTurnProvider([SingleTurnResult(text="好的，推荐宫保鸡丁。")])
        loop_2 = AgentLoopEngine(
            session_factory=sf,
            provider=provider_2,
            lease=lease,
            family_id=family_id,
            run_id=run_id,
            conversation_id=conv_id,
            system_prompt_builder=lambda _s: "SYS",
            user_input_builder=lambda _s: "帮我选晚餐",
            tools_provider=lambda _s: [_tool_def("recipe.search")],
            tool_handler=tool_handler,
        )
        res_2 = loop_2.run()
        assert res_2.status == "completed"
        assert res_2.text == "好的，推荐宫保鸡丁。"
        # MUST NOT re-execute c_pre, c_ask, or c_tail on resume!
        assert executed == []
        # Verify strict OpenAI tool_call <-> tool_result pairing on resumed prompt
        sent_messages = provider_2.requests[0].messages
        tool_msgs = [m for m in sent_messages if m.get("role") == "tool"]
        assert [m["tool_call_id"] for m in tool_msgs] == ["c_pre", "c_ask", "c_tail"]
    finally:
        engine_db.dispose()


def test_hard_step_limit_rejects_cleanly_and_tx_c_merges_concurrent_state() -> None:
    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)

        def mutating_tool(_n: str, _a: dict[str, Any], _p=None, _cid: str | None = None) -> dict[str, Any]:
            with sf() as db:
                row = db.get(AIAgentRun, run_id)
                assert row is not None
                st = dict(row.execution_state or {})
                st["toolSidecarKey"] = "preserved"
                row.execution_state = st
                db.commit()
            return {"ok": True}

        provider = _ScriptedSingleTurnProvider(
            [
                SingleTurnResult(
                    text="",
                    tool_calls=[
                        SingleTurnToolCall(id="c1", name="recipe.search", model_name="recipe_search", args={})
                    ],
                ),
                SingleTurnResult(
                    text="",
                    tool_calls=[
                        SingleTurnToolCall(id="c2", name="recipe.search", model_name="recipe_search", args={"x": 2})
                    ],
                ),
            ]
        )
        loop = AgentLoopEngine(
            session_factory=sf,
            provider=provider,
            lease=lease,
            family_id=family_id,
            run_id=run_id,
            conversation_id=conv_id,
            system_prompt_builder=lambda _s: "SYS",
            user_input_builder=lambda _s: "测试",
            tools_provider=lambda _s: [_tool_def("recipe.search")],
            tool_handler=mutating_tool,
            soft_step_limit=1,
            hard_step_limit=2,
        )
        res = loop.run()
        assert res.status == "failed"
        assert res.error_code == "max_steps_exceeded"
        assert res.execution_state.get("toolSidecarKey") == "preserved"

        # Calling again when already at hard_step_limit must reject BEFORE flipping provider_started=True
        res_again = loop.run()
        assert res_again.status == "failed"
        assert res_again.error_code == "max_steps_exceeded"
        with sf() as probe:
            lease_row = probe.get(AIRunExecutionLease, run_id)
            run_row = probe.get(AIAgentRun, run_id)
            assert lease_row is not None and lease_row.provider_started is False
            assert run_row is not None and run_row.execution_state.get("currentStepIndex") == 2
    finally:
        engine_db.dispose()


def test_side_effect_receipt_recovers_linked_operation_via_draft_source_tool_call_id() -> None:
    from app.ai.harness.tape import find_existing_side_effect_receipt
    from app.models.domain import AITaskDraft

    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, _lease = _seed_run(sf)
        with sf() as db:
            draft = AITaskDraft(
                id="draft-real-key",
                family_id=family_id,
                conversation_id=conv_id,
                source_run_id=run_id,
                draft_type="shopping_list",
                payload={"items": [{"name": "番茄"}]},
                payload_hash="hash-real",
                idempotency_key="ai-draft-seed:1",
                status="committed",
                ai_metadata={"sourceToolCallId": "call_real_op_1"},
            )
            db.add(draft)
            db.flush()
            op = AIOperation(
                id="op-real-key",
                family_id=family_id,
                draft_id=draft.id,
                run_id=run_id,
                operation_type="shopping_list.create",
                business_entity_type="shopping_list",
                business_entity_ids=["shop-99"],
                status="completed",
                # Production AIOperation idempotency key format: ai-draft:{draft.id}:{version}
                idempotency_key=f"ai-draft:{draft.id}:1",
                result_json={"added": 1},
            )
            db.add(op)
            db.commit()

            receipt = find_existing_side_effect_receipt(
                db,
                family_id=family_id,
                run_id=run_id,
                tool_call_id="call_real_op_1",
            )
            assert receipt is not None
            assert receipt["recoveredFrom"] == "ai_operation"
            assert receipt["operationId"] == "op-real-key"
            assert receipt["draftId"] == "draft-real-key"
    finally:
        engine_db.dispose()


def test_dispatcher_reraises_tool_budget_hard_stop_in_parallel_and_worker_pool_saturation(tmp_path: Path) -> None:
    from threading import Event
    from app.services.ai_contracts.errors import ToolBudgetHardStop

    file_engine = create_engine(f"sqlite:///{tmp_path / 'disp_hard_stop.db'}")
    try:
        read_def = _tool_def("recipe.search", side_effect="read", concurrency_mode="parallel_safe")
        single_used_parallel: list[str] = []

        def parallel_handler(item: ToolDispatchItem) -> dict[str, Any]:
            single_used_parallel.append(item.call_id)
            if item.call_id == "c_stop":
                raise ToolBudgetHardStop({"code": "tool_budget_exhausted"})
            return {"ok": True}

        dispatcher = BoundedToolDispatcher(
            serial_handler=lambda _n, _a, _p=None, _cid=None: (_ for _ in ()).throw(AssertionError("should use parallel_read_handler")),
            parallel_read_handler=parallel_handler,
            db_bind=file_engine,
            global_max_concurrency=2,
            per_run_max_concurrency=2,
        )
        # Single parallel_safe read call still uses parallel_read_handler + semaphore
        single_res = dispatcher.dispatch_batch(
            [ToolDispatchItem("c_one", "recipe.search", "recipe_search", {}, definition=read_def)]
        )
        assert [r.call_id for r in single_res] == ["c_one"]
        assert single_used_parallel == ["c_one"]

        # Multi-item parallel chunk propagates ToolBudgetHardStop without swallowing it
        outcome = dispatcher.dispatch_batch_with_outcome(
            [
                ToolDispatchItem("c_ok", "recipe.search", "recipe_search", {}, definition=read_def),
                ToolDispatchItem("c_stop", "recipe.search", "recipe_search", {}, definition=read_def),
            ]
        )
        assert isinstance(outcome.interrupt, ToolBudgetHardStop)
        assert outcome.interrupt_item is not None and outcome.interrupt_item.call_id == "c_stop"
        assert [r.call_id for r in outcome.results] == ["c_ok"]
    finally:
        file_engine.dispose()

    # Worker pool bounded queue admission fails fast with ai_run_worker_pool_saturated
    gate = Event()
    started = Event()
    pool = AIRunWorkerPool(max_workers=1, max_queued=1)
    try:
        def _block() -> str:
            started.set()
            gate.wait(timeout=5)
            return "done"

        f1 = pool.submit(_block)
        assert started.wait(timeout=2)
        f2 = pool.submit(lambda: "queued")
        with pytest.raises(RuntimeError, match="ai_run_worker_pool_saturated"):
            pool.submit(lambda: "rejected")
        gate.set()
        assert f1.result(timeout=5) == "done"
        assert f2.result(timeout=5) == "queued"
    finally:
        gate.set()
        pool.shutdown(wait=True)


def test_recovery_pauses_on_pending_draft_and_strips_internal_revert_context() -> None:
    from app.ai.harness.tape import find_existing_side_effect_receipt
    from app.models.domain import AITaskDraft

    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)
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
                    "toolCalls": [
                        {"id": "c_draft", "name": "shopping.create_draft", "modelName": "shopping_create_draft", "args": {}},
                        {"id": "c_tail", "name": "food.search", "modelName": "food_search", "args": {}},
                    ],
                },
            )
            draft = AITaskDraft(
                id="draft-pending-crash",
                family_id=family_id,
                conversation_id=conv_id,
                source_run_id=run_id,
                draft_type="shopping_list",
                payload={"items": [{"name": "牛奶"}]},
                payload_hash="h-pend",
                idempotency_key="k-pend",
                status="pending_confirmation",
                ai_metadata={"sourceToolCallId": "c_draft"},
            )
            db.add(draft)
            # Also seed an AIOperation with private revert_context to test receipt sanitization
            draft_op = AITaskDraft(
                id="draft-done-priv",
                family_id=family_id,
                conversation_id=conv_id,
                source_run_id=run_id,
                draft_type="shopping_list",
                payload={},
                payload_hash="h-priv",
                idempotency_key="k-priv",
                status="committed",
                ai_metadata={"sourceToolCallId": "c_priv"},
            )
            db.add(draft_op)
            db.flush()
            db.add(
                AIOperation(
                    id="op-priv",
                    family_id=family_id,
                    draft_id=draft_op.id,
                    run_id=run_id,
                    operation_type="shopping_list.create",
                    business_entity_type="shopping_list",
                    business_entity_ids=["s1"],
                    status="completed",
                    idempotency_key=f"ai-draft:{draft_op.id}:1",
                    result_json={
                        "added": 1,
                        "revert_context": {"secret": "internal"},
                        "revert_adapter_key": "shopping_v1",
                        "_internal": True,
                    },
                )
            )
            db.commit()

            priv_receipt = find_existing_side_effect_receipt(
                db,
                family_id=family_id,
                run_id=run_id,
                tool_call_id="c_priv",
            )
            assert priv_receipt is not None
            assert priv_receipt["result"] == {"added": 1}

        executed: list[str] = []
        provider = _ScriptedSingleTurnProvider([SingleTurnResult(text="should NOT be called")])
        loop = AgentLoopEngine(
            session_factory=sf,
            provider=provider,
            lease=lease,
            family_id=family_id,
            run_id=run_id,
            conversation_id=conv_id,
            system_prompt_builder=lambda _s: "SYS",
            user_input_builder=lambda _s: "加牛奶",
            tools_provider=lambda _s: [
                _tool_def("shopping.create_draft", side_effect="draft", concurrency_mode="serial_stateful"),
                _tool_def("food.search"),
            ],
            tool_handler=lambda n, _a, _p=None, cid=None: (executed.append(f"{n}:{cid}"), {})[1],
        )
        res = loop.run()
        assert res.status == "waiting_approval"
        assert res.pending_approval is not None and res.pending_approval["draftId"] == "draft-pending-crash"
        assert executed == []
        assert len(provider.requests) == 0

        # Re-entering loop BEFORE an approval_outcome is appended MUST stay waiting_approval!
        res_again = loop.run()
        assert res_again.status == "waiting_approval"
        assert len(provider.requests) == 0
    finally:
        engine_db.dispose()


def test_tx_b_cancellation_lease_mismatch_long_call_id_and_pool_cancel_futures() -> None:
    from threading import Event

    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)

        # 1. Mismatched lease MUST raise ValueError immediately
        with pytest.raises(ValueError, match="ExecutionLease mismatch"):
            AgentLoopEngine(
                session_factory=sf,
                provider=_ScriptedSingleTurnProvider([]),
                lease=lease,
                family_id="other-family",
                run_id=run_id,
                conversation_id=conv_id,
                system_prompt_builder=lambda _s: "SYS",
                user_input_builder=lambda _s: "x",
                tools_provider=lambda _s: [],
                tool_handler=lambda _n, _a, _p=None, _cid=None: {},
            )

        # 2. Cancellation committed during model turn stops at Tx B without dispatching tools
        def cancel_during_turn(_idx: int, _req: SingleTurnRequest) -> None:
            with sf() as db:
                row = db.get(AIAgentRun, run_id)
                assert row is not None
                row.status = "cancelling"
                db.commit()

        executed: list[str] = []
        provider = _ScriptedSingleTurnProvider(
            [
                SingleTurnResult(
                    text="",
                    tool_calls=[
                        SingleTurnToolCall(id="x" * 150, name="recipe.search", model_name="recipe_search", args={})
                    ],
                )
            ],
            on_call=cancel_during_turn,
        )
        loop = AgentLoopEngine(
            session_factory=sf,
            provider=provider,
            lease=lease,
            family_id=family_id,
            run_id=run_id,
            conversation_id=conv_id,
            system_prompt_builder=lambda _s: "SYS",
            user_input_builder=lambda _s: "x",
            tools_provider=lambda _s: [_tool_def("recipe.search")],
            tool_handler=lambda n, _a, _p=None, _cid=None: (executed.append(n), {})[1],
        )
        res = loop.run()
        assert res.status == "cancelled"
        assert executed == []
    finally:
        engine_db.dispose()

    # 3. Overlong (>128) or trailing-space provider tool_call_id is safely remapped before Tx B
    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)
        provider = _ScriptedSingleTurnProvider(
            [
                SingleTurnResult(
                    text="",
                    tool_calls=[
                        SingleTurnToolCall(id="a" * 140, name="recipe.search", model_name="recipe_search", args={}),
                        SingleTurnToolCall(id="call_pad ", name="food.search", model_name="food_search", args={}),
                    ],
                ),
                SingleTurnResult(text="完成"),
            ]
        )
        loop = AgentLoopEngine(
            session_factory=sf,
            provider=provider,
            lease=lease,
            family_id=family_id,
            run_id=run_id,
            conversation_id=conv_id,
            system_prompt_builder=lambda _s: "SYS",
            user_input_builder=lambda _s: "x",
            tools_provider=lambda _s: [_tool_def("recipe.search"), _tool_def("food.search")],
            tool_handler=lambda _n, _a, _p=None, _cid=None: {"ok": True},
        )
        res = loop.run()
        assert res.status == "completed"
        with sf() as probe:
            tape = load_run_tape(probe, family_id=family_id, run_id=run_id)
            result_ids = [e.tool_call_id for e in tape if e.entry_type == "tool_result"]
            assert result_ids == ["tool_call_1", "tool_call_2"]
    finally:
        engine_db.dispose()

    # 4. AIRunWorkerPool shutdown(cancel_futures=True) decrements active_count to 0 cleanly
    gate = Event()
    started = Event()
    pool = AIRunWorkerPool(max_workers=1, max_queued=2)
    f1 = pool.submit(lambda: (started.set(), gate.wait(timeout=5))[1])
    assert started.wait(timeout=2)
    f2 = pool.submit(lambda: "queued_to_cancel")
    gate.set()
    pool.shutdown(wait=True, cancel_futures=True)
    assert f1.done()
    assert f2.done()
    assert pool.active_count == 0
