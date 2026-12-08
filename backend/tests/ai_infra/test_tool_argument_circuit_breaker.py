from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.services.ai_contracts.errors import ToolExecutionError
from app.ai.harness import AgentLoopEngine, load_run_tape
from app.ai.observability import error_codes
from app.ai.runtime.single_turn import SingleTurnResult, SingleTurnToolCall
from app.ai.runtime.tool_argument_guard import (
    EXECUTION_STATE_KEY,
    TOOL_ARGUMENT_FAILURE_THRESHOLD,
    ToolArgumentCircuitBreaker,
    is_argument_failure,
)
from app.ai.runtime.tool_loop import run_single_turn_tool_loop
from app.models.domain import AIAgentRun, AIRunSteerMessage
from tests.ai_infra.test_agent_loop_engine import (
    _memory_session_factory,
    _ScriptedSingleTurnProvider,
    _seed_run,
    _tool_def,
)

TOOL = "meal_plan.recommend_today"


# --- Pure breaker semantics ----------------------------------------------------


def test_threshold_is_three() -> None:
    assert TOOL_ARGUMENT_FAILURE_THRESHOLD == 3


def test_opens_on_third_consecutive_argument_failure() -> None:
    guard = ToolArgumentCircuitBreaker()

    assert guard.record(TOOL, error_code=error_codes.TOOL_INPUT_VALIDATION_FAILED, failed=True) is False
    assert guard.record(TOOL, error_code=error_codes.TOOL_ARGUMENTS_INVALID_JSON, failed=True) is False
    assert guard.record(TOOL, error_code="invalid_entity_id", failed=True) is True
    assert guard.is_open(TOOL)
    assert guard.to_state() == {"threshold": 3, "streaks": {TOOL: 3}, "openTools": [TOOL]}


def test_success_resets_and_non_argument_failures_do_not_count() -> None:
    guard = ToolArgumentCircuitBreaker()
    guard.record(TOOL, error_code=error_codes.TOOL_INPUT_VALIDATION_FAILED, failed=True)
    guard.record(TOOL, error_code=error_codes.TOOL_INPUT_VALIDATION_FAILED, failed=True)
    guard.record(TOOL, error_code=None, failed=False)
    assert guard.attempts(TOOL) == 0

    for code in ("tool_handler_failed", "tool_execution_failed", "provider_stream_failed", None):
        guard.record(TOOL, error_code=code, failed=True)
    assert guard.attempts(TOOL) == 0
    assert not guard.is_open(TOOL)


def test_counters_are_per_tool() -> None:
    guard = ToolArgumentCircuitBreaker()
    for _ in range(2):
        guard.record("a.tool", error_code=error_codes.TOOL_INPUT_VALIDATION_FAILED, failed=True)
        guard.record("b.tool", error_code=error_codes.TOOL_INPUT_VALIDATION_FAILED, failed=True)
    assert not guard.is_open("a.tool") and not guard.is_open("b.tool")


def test_reset_streaks_keeps_open_circuits() -> None:
    guard = ToolArgumentCircuitBreaker()
    for _ in range(3):
        guard.record("a.tool", error_code=error_codes.TOOL_INPUT_VALIDATION_FAILED, failed=True)
    guard.record("b.tool", error_code=error_codes.TOOL_INPUT_VALIDATION_FAILED, failed=True)

    guard.reset_streaks()

    assert guard.is_open("a.tool")
    assert guard.attempts("b.tool") == 0


def test_state_round_trip_and_garbage_tolerance() -> None:
    restored = ToolArgumentCircuitBreaker.from_execution_state(
        {EXECUTION_STATE_KEY: {"streaks": {TOOL: 2, "bad": "x", "neg": -3}, "openTools": ["x.tool"]}}
    )
    assert restored.attempts(TOOL) == 2
    assert restored.attempts("neg") == 0
    assert restored.is_open("x.tool")
    assert ToolArgumentCircuitBreaker.from_execution_state({EXECUTION_STATE_KEY: "nope"}).to_state()["openTools"] == []


def test_annotations_and_intercept_output() -> None:
    guard = ToolArgumentCircuitBreaker()
    guard.record(TOOL, error_code=error_codes.TOOL_INPUT_VALIDATION_FAILED, failed=True)
    first = guard.annotate_failure(TOOL, {"status": "failed", "recoverable": True}, opened=False)
    assert first == {"status": "failed", "recoverable": True, "attempt": 1, "maxAttempts": 3}

    guard.record(TOOL, error_code=error_codes.TOOL_INPUT_VALIDATION_FAILED, failed=True)
    opened = guard.record(TOOL, error_code=error_codes.TOOL_INPUT_VALIDATION_FAILED, failed=True)
    third = guard.annotate_failure(TOOL, {"status": "failed", "recoverable": True}, opened=opened)
    assert third["circuitOpen"] is True and third["recoverable"] is False and third["attempt"] == 3
    assert "Do not call it again" in third["instruction"]

    intercepted = guard.circuit_open_output(TOOL)
    assert intercepted["code"] == error_codes.TOOL_CIRCUIT_OPEN
    assert not is_argument_failure(intercepted["code"])


# --- AgentLoopEngine integration (durable path) --------------------------------


def _failing_handler(calls: list[str], *, fail_pattern: list[bool] | None = None):
    def handler(name: str, args: dict[str, Any], _p=None, call_id: str | None = None) -> dict[str, Any]:
        index = len(calls)
        calls.append(str(call_id))
        should_fail = fail_pattern[index] if fail_pattern is not None and index < len(fail_pattern) else True
        if should_fail:
            raise ToolExecutionError(
                f"{name} input.recommendations must be array, got string",
                code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
            )
        return {"card": {"id": "c", "type": "today_recommendation", "title": "今日吃什么", "data": {}}}

    return handler


def _call(call_id: str, **extra: Any) -> SingleTurnToolCall:
    return SingleTurnToolCall(
        id=call_id,
        name=TOOL,
        model_name="meal_plan_recommend_today",
        args={"recommendations": "[]"},
        **extra,
    )


def _engine(sf, lease, family_id, conv_id, run_id, provider, handler, previews: list[tuple[str, str]] | None = None):
    def preview(name: str, key: str, status: str) -> str:
        if previews is not None:
            previews.append((name, status))
        return f"evt-{key}"

    return AgentLoopEngine(
        session_factory=sf,
        provider=provider,
        lease=lease,
        family_id=family_id,
        run_id=run_id,
        conversation_id=conv_id,
        system_prompt_builder=lambda _s: "SYS",
        user_input_builder=lambda _s: "今晚吃什么",
        tools_provider=lambda _s: [_tool_def(TOOL)],
        tool_handler=handler,
        tool_preview_handler=preview,
    )


def _tool_outputs(sf, family_id: str, run_id: str) -> list[dict[str, Any]]:
    with sf() as probe:
        tape = load_run_tape(probe, family_id=family_id, run_id=run_id)
        return [entry.content_json["output"] for entry in tape if entry.entry_type == "tool_result"]


def _guard_state(sf, run_id: str) -> dict[str, Any]:
    with sf() as probe:
        run = probe.scalar(select(AIAgentRun).where(AIAgentRun.id == run_id))
        return dict((run.execution_state or {}).get(EXECUTION_STATE_KEY) or {})


def test_engine_opens_circuit_after_three_failures_and_intercepts_further_calls() -> None:
    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)
        handler_calls: list[str] = []
        previews: list[tuple[str, str]] = []
        provider = _ScriptedSingleTurnProvider(
            [
                SingleTurnResult(text="", tool_calls=[_call("c1")]),
                SingleTurnResult(text="", tool_calls=[_call("c2")]),
                SingleTurnResult(text="", tool_calls=[_call("c3")]),
                SingleTurnResult(text="", tool_calls=[_call("c4")]),
                SingleTurnResult(text="推荐你试试烤冷面。"),
            ]
        )
        result = _engine(sf, lease, family_id, conv_id, run_id, provider, _failing_handler(handler_calls), previews).run()

        assert result.status == "completed"
        assert result.text == "推荐你试试烤冷面。"
        assert handler_calls == ["c1", "c2", "c3"]  # c4 intercepted, never executed

        outputs = _tool_outputs(sf, family_id, run_id)
        assert [o.get("attempt") for o in outputs[:3]] == [1, 2, 3]
        assert [o.get("maxAttempts") for o in outputs[:3]] == [3, 3, 3]
        assert outputs[2]["circuitOpen"] is True and outputs[2]["recoverable"] is False
        assert outputs[3]["code"] == error_codes.TOOL_CIRCUIT_OPEN
        assert ("meal_plan.recommend_today", "circuit_open") in previews

        # The tool stays visible to the model (no hiding).
        assert all(any(t.name == TOOL for t in req.tools) for req in provider.requests)
        assert _guard_state(sf, run_id)["openTools"] == [TOOL]
    finally:
        engine_db.dispose()


def test_engine_success_resets_streak() -> None:
    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)
        handler_calls: list[str] = []
        provider = _ScriptedSingleTurnProvider(
            [SingleTurnResult(text="", tool_calls=[_call(f"c{i}")]) for i in range(1, 6)]
            + [SingleTurnResult(text="好了")]
        )
        handler = _failing_handler(handler_calls, fail_pattern=[True, True, False, True, True])
        result = _engine(sf, lease, family_id, conv_id, run_id, provider, handler).run()

        assert result.status == "completed"
        assert len(handler_calls) == 5
        state = _guard_state(sf, run_id)
        assert state["openTools"] == []
        assert state["streaks"] == {TOOL: 2}
    finally:
        engine_db.dispose()


def test_engine_reports_unparseable_arguments_without_executing() -> None:
    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)
        handler_calls: list[str] = []
        provider = _ScriptedSingleTurnProvider(
            [
                SingleTurnResult(
                    text="",
                    tool_calls=[_call("c1", args_error="Expecting ',' delimiter at line 1 column 60 (char 59 of 120)")],
                ),
                SingleTurnResult(text="抱歉，我直接告诉你推荐。"),
            ]
        )
        result = _engine(sf, lease, family_id, conv_id, run_id, provider, _failing_handler(handler_calls)).run()

        assert result.status == "completed"
        assert handler_calls == []
        output = _tool_outputs(sf, family_id, run_id)[0]
        assert output["code"] == error_codes.TOOL_ARGUMENTS_INVALID_JSON
        assert output["attempt"] == 1
        assert "char 59" in output["error"]
        assert _guard_state(sf, run_id)["streaks"] == {TOOL: 1}
    finally:
        engine_db.dispose()


def test_engine_honours_persisted_open_circuit_after_resume() -> None:
    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)
        with sf() as db:
            run = db.get(AIAgentRun, run_id)
            run.execution_state = {EXECUTION_STATE_KEY: {"streaks": {TOOL: 3}, "openTools": [TOOL]}}
            db.commit()
        handler_calls: list[str] = []
        provider = _ScriptedSingleTurnProvider(
            [SingleTurnResult(text="", tool_calls=[_call("c1")]), SingleTurnResult(text="文字推荐")]
        )
        result = _engine(sf, lease, family_id, conv_id, run_id, provider, _failing_handler(handler_calls)).run()

        assert result.status == "completed"
        assert handler_calls == []
        assert _tool_outputs(sf, family_id, run_id)[0]["code"] == error_codes.TOOL_CIRCUIT_OPEN
    finally:
        engine_db.dispose()


def test_engine_steer_resets_consecutive_counter() -> None:
    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)

        def on_call(step: int, _req: Any) -> None:
            if step == 2:
                with sf() as db:
                    db.add(
                        AIRunSteerMessage(
                            id="steer-guard-1",
                            family_id=family_id,
                            run_id=run_id,
                            conversation_id=conv_id,
                            user_id="user-eng",
                            client_message_id="cm-guard-1",
                            content="只要家里有的",
                            status="queued",
                        )
                    )
                    db.commit()

        handler_calls: list[str] = []
        provider = _ScriptedSingleTurnProvider(
            [SingleTurnResult(text="", tool_calls=[_call(f"c{i}")]) for i in range(1, 5)]
            + [SingleTurnResult(text="好")],
            on_call=on_call,
        )
        result = _engine(sf, lease, family_id, conv_id, run_id, provider, _failing_handler(handler_calls)).run()

        assert result.status == "completed"
        assert len(handler_calls) == 4  # never tripped: 2 failures, steer reset, 2 failures
        state = _guard_state(sf, run_id)
        assert state["openTools"] == []
        assert state["streaks"] == {TOOL: 2}
    finally:
        engine_db.dispose()


def test_engine_skips_trailing_synthetic_bad_args_after_interrupt() -> None:
    from app.services.ai_contracts.errors import ApprovalRequired

    engine_db, sf = _memory_session_factory()
    try:
        family_id, conv_id, run_id, lease = _seed_run(sf)
        previews: list[tuple[str, str]] = []

        def interrupt_handler(name: str, args: dict[str, Any], _p=None, call_id: str | None = None) -> dict[str, Any]:
            if name == "meal_plan.create_draft":
                raise ApprovalRequired("approval required", draft={"id": "draft-1", "status": "pending"})
            return {"ok": True}

        provider = _ScriptedSingleTurnProvider(
            [
                SingleTurnResult(
                    text="",
                    tool_calls=[
                        SingleTurnToolCall(
                            id="c_draft",
                            name="meal_plan.create_draft",
                            model_name="meal_plan_create_draft",
                            args={"draft": {}},
                        ),
                        _call("c_bad_after", args_error="Expecting ',' delimiter at line 1 column 2 (char 1 of 4)"),
                    ],
                )
            ]
        )
        engine = AgentLoopEngine(
            session_factory=sf,
            provider=provider,
            lease=lease,
            family_id=family_id,
            run_id=run_id,
            conversation_id=conv_id,
            system_prompt_builder=lambda _s: "SYS",
            user_input_builder=lambda _s: "安排晚餐",
            tools_provider=lambda _s: [
                _tool_def("meal_plan.create_draft", side_effect="draft", concurrency_mode="serial"),
                _tool_def(TOOL),
            ],
            tool_handler=interrupt_handler,
            tool_preview_handler=lambda name, key, status: previews.append((name, status)) or f"evt-{key}",
        )
        result = engine.run()

        assert result.status == "waiting_approval"
        outputs = _tool_outputs(sf, family_id, run_id)
        assert outputs[0]["status"] == "waiting_approval"
        assert outputs[1]["status"] == "skipped"
        assert outputs[1]["reason"] == "interrupted_by_prior_tool_call"
        assert (TOOL, "failed") not in previews
        assert _guard_state(sf, run_id) == {}
    finally:
        engine_db.dispose()


# --- Legacy in-process tool loop -----------------------------------------------


def _drive(generator):
    try:
        while True:
            next(generator)
    except StopIteration as stop:
        return stop.value


def test_legacy_tool_loop_applies_same_breaker() -> None:
    handler_calls: list[str] = []
    provider = _ScriptedSingleTurnProvider(
        [SingleTurnResult(text="", tool_calls=[_call(f"c{i}")]) for i in range(1, 5)]
        + [SingleTurnResult(text="文字推荐")]
    )
    result = _drive(
        run_single_turn_tool_loop(
            provider,
            system="SYS",
            user="今晚吃什么",
            tools=lambda: [_tool_def(TOOL)],
            tool_handler=_failing_handler(handler_calls),
            max_rounds=8,
        )
    )

    assert result.status == "completed"
    assert handler_calls == ["c1", "c2", "c3"]
    tool_messages = [m for m in provider.requests[-1].messages if m.get("role") == "tool"]
    assert '"circuitOpen": true' in tool_messages[2]["content"]
    assert error_codes.TOOL_CIRCUIT_OPEN in tool_messages[3]["content"]


def test_legacy_tool_loop_reports_unparseable_arguments() -> None:
    handler_calls: list[str] = []
    provider = _ScriptedSingleTurnProvider(
        [
            SingleTurnResult(text="", tool_calls=[_call("c1", args_error="Expecting value (char 0 of 3)")]),
            SingleTurnResult(text="好"),
        ]
    )
    result = _drive(
        run_single_turn_tool_loop(
            provider,
            system="SYS",
            user="hi",
            tools=lambda: [_tool_def(TOOL)],
            tool_handler=_failing_handler(handler_calls),
        )
    )

    assert result.status == "completed"
    assert handler_calls == []
    tool_message = next(m for m in provider.requests[-1].messages if m.get("role") == "tool")
    assert error_codes.TOOL_ARGUMENTS_INVALID_JSON in tool_message["content"]
