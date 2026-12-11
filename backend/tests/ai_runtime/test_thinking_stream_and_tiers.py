from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai.harness.engine import AgentLoopEngine
from app.ai.runtime.single_turn import (
    ModelCapabilities,
    ModelStreamEvent,
    OpenAIChatSingleTurnProvider,
    OpenAIResponsesSingleTurnProvider,
    SingleTurnRequest,
    SingleTurnResult,
)
from app.core.enums import AIConversationVisibility
from app.core.utils import create_id
from app.db.base import Base
from app.models.domain import AIAgentRun, AIConversation, Family, User
from app.services.ai_operations.execution_lease import claim_execution
from app.services.ai_timeline import AITimelineService
from app.services.family_model_settings.streaming import ProviderStreamResponse
from app.services.family_model_settings.transport import ProviderResponse
from app.services.family_model_settings.types import (
    DispatchCredential,
    ResolvedCapabilityBinding,
    ResolvedProviderEndpoint,
)
from tests.family_model_settings._support import FamilyModelApiContext, family_model_api  # noqa: F401


def _binding(*, model: str = "gpt-6", options: dict[str, Any] | None = None) -> ResolvedCapabilityBinding:
    return ResolvedCapabilityBinding(
        family_id="family-1",
        config_revision_id="rev-1",
        provider_profile_id="prof-1",
        provider_profile_version_id="ver-1",
        adapter_kind="openai_compatible_http",
        auth_mode="api_key",
        endpoint=ResolvedProviderEndpoint(
            normalized_url="https://api.example.com/v1",
            scheme="https",
            host="api.example.com",
            port=443,
            base_path="/v1",
            resolved_addresses=("93.184.216.34",),
            private_target=False,
        ),
        websocket_endpoint=None,
        requested_model=model,
        billing_model=model,
        capability="llm",
        variant_key="primary",
        billing_scheme_key="llm-split-v1",
        options=options or {"max_output_tokens": 256},
    )


def _cred_resolver():
    return lambda binding, secret_version_id: DispatchCredential(
        family_id=binding.family_id,
        provider_profile_id=binding.provider_profile_id,
        secret_version_id=secret_version_id,
        api_key="test-key",
    )


def _make_memory_db() -> tuple[Session, sessionmaker, Family, User]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    db = factory()
    family = Family(id="family-1", name="测试家庭")
    user = User(id="user-1", username="owner", display_name="主理人")
    db.add_all([family, user])
    db.commit()
    return db, factory, family, user


class _StreamTransport:
    def __init__(self, sse_lines: list[bytes] | None = None, response: ProviderResponse | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._sse_lines = sse_lines or []
        self._response = response

    def request(self, method: str, url: str, *, headers=None, json=None, body=None) -> ProviderResponse:
        self.calls.append({"method": method, "url": url, "json": json})
        assert self._response is not None
        return self._response

    @contextmanager
    def stream_request(self, method: str, url: str, *, headers=None, json=None, body=None):
        self.calls.append({"method": method, "url": url, "json": json})
        yield ProviderStreamResponse(
            status_code=200,
            headers={"content-type": "text/event-stream"},
            chunks=iter(self._sse_lines),
            max_bytes=1024 * 1024,
            abort=lambda: None,
        )


def test_chat_stream_splits_cross_chunk_think_tags_into_reasoning_and_text() -> None:
    sse_chunks = [
        f'data: {json.dumps({"id": "c1", "model": "hy4", "choices": [{"delta": {"content": "<thi"}}]})}\n\n'.encode(),
        f'data: {json.dumps({"id": "c1", "choices": [{"delta": {"content": "nk>先看看"}}]})}\n\n'.encode(),
        f'data: {json.dumps({"id": "c1", "choices": [{"delta": {"content": "冰箱里的番茄</thi"}}]})}\n\n'.encode(),
        f'data: {json.dumps({"id": "c1", "choices": [{"delta": {"content": "nk>\n\n今晚做番茄炒蛋"}}]})}\n\n'.encode(),
        b"data: [DONE]\n\n",
    ]
    transport = _StreamTransport(sse_lines=sse_chunks)
    provider = OpenAIChatSingleTurnProvider(
        binding=_binding(model="hy4"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_cred_resolver(),
    )
    events = list(
        provider.stream_turn(
            SingleTurnRequest(
                messages=[{"role": "user", "content": "今晚吃什么"}],
                stream=True,
                reasoning_effort="high",
            )
        )
    )
    reasoning = "".join(ev.text for ev in events if ev.kind == "reasoning_delta")
    visible = "".join(ev.text for ev in events if ev.kind == "text_delta")
    assert reasoning == "先看看冰箱里的番茄"
    assert visible == "今晚做番茄炒蛋"
    completed = [ev.result for ev in events if ev.kind == "turn_completed"][0]
    assert completed is not None
    assert completed.reasoning_text == "先看看冰箱里的番茄"
    assert completed.text == "今晚做番茄炒蛋"
    assert transport.calls[0]["json"]["reasoning_effort"] == "high"


def test_explicit_none_and_responses_summary_wire_payloads() -> None:
    chat_resp = ProviderResponse(
        200,
        {"content-type": "application/json"},
        json.dumps({"id": "c-none", "choices": [{"message": {"role": "assistant", "content": "好"}}]}).encode(),
    )
    chat_transport = _StreamTransport(response=chat_resp)
    chat_provider = OpenAIChatSingleTurnProvider(
        binding=_binding(model="gpt-6-astra"),
        transport=chat_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_cred_resolver(),
    )
    chat_provider.complete_turn(
        SingleTurnRequest(
            messages=[{"role": "user", "content": "hi"}],
            stream=False,
            reasoning_effort="none",
            send_explicit_none_effort=True,
        )
    )
    chat_payload = chat_transport.calls[0]["json"]
    assert chat_payload["reasoning_effort"] == "none"
    assert "max_completion_tokens" in chat_payload

    resp_ok = ProviderResponse(
        200,
        {"content-type": "application/json"},
        json.dumps(
            {
                "id": "r-high",
                "status": "completed",
                "output": [
                    {"type": "reasoning", "id": "rs-1", "summary": [{"type": "summary_text", "text": "评估库存"}]},
                    {"type": "message", "content": [{"type": "output_text", "text": "建议煮面"}]},
                ],
            }
        ).encode(),
    )
    resp_transport = _StreamTransport(response=resp_ok)
    resp_provider = OpenAIResponsesSingleTurnProvider(
        binding=_binding(model="gpt-6-astra", options={"max_output_tokens": 256, "runtime_protocol": "responses"}),
        transport=resp_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_cred_resolver(),
    )
    events = list(
        resp_provider.stream_turn(
            SingleTurnRequest(
                messages=[{"role": "user", "content": "hi"}],
                stream=False,
                reasoning_effort="high",
                reasoning_summary="auto",
            )
        )
    )
    resp_payload = resp_transport.calls[0]["json"]
    assert resp_payload["reasoning"] == {"effort": "high", "summary": "auto"}
    assert resp_payload["include"] == ["reasoning.encrypted_content"]
    assert any(ev.kind == "reasoning_delta" and ev.text == "评估库存" for ev in events)


def test_timeline_reasoning_delta_does_not_pollute_message_content() -> None:
    db, _factory, family, user = _make_memory_db()
    try:
        conv = AIConversation(
            id=create_id("ai_conv"),
            family_id=family.id,
            owner_user_id=user.id,
            visibility=AIConversationVisibility.PRIVATE,
            prompt="测试",
            response="",
            context={},
            created_by=user.id,
        )
        db.add(conv)
        db.flush()
        timeline = AITimelineService(db)
        created = timeline.create_message(
            family_id=family.id,
            conversation_id=conv.id,
            role="assistant",
            status="running",
            created_by=user.id,
        )
        msg_id = created.message_id
        assert msg_id is not None

        m1 = timeline.append_reasoning_delta(
            family_id=family.id,
            conversation_id=conv.id,
            message_id=msg_id,
            part_id="reasoning-1",
            delta="第一步：",
            created_by=user.id,
        )
        assert m1.event.event_type == "part.appended"
        m2 = timeline.append_reasoning_delta(
            family_id=family.id,
            conversation_id=conv.id,
            message_id=msg_id,
            part_id="reasoning-1",
            delta="检查冰箱",
            created_by=user.id,
        )
        assert m2.event.event_type == "part.delta"
        m3 = timeline.upsert_part(
            family_id=family.id,
            conversation_id=conv.id,
            message_id=msg_id,
            part={"id": "reasoning-1", "type": "reasoning", "text": "第一步：检查冰箱", "status": "done", "duration_ms": 1450},
            created_by=user.id,
        )
        assert m3.message is not None
        assert m3.message.content == ""
        timeline.append_text_delta(
            family_id=family.id,
            conversation_id=conv.id,
            message_id=msg_id,
            part_id="text-1",
            delta="今晚可以炒青菜。",
            created_by=user.id,
        )
        snapshot = timeline.snapshot(family_id=family.id, conversation_id=conv.id)
        assistant = snapshot.messages[0]
        assert assistant["content"] == "今晚可以炒青菜。"
        assert assistant["parts"][0] == {
            "id": "reasoning-1",
            "type": "reasoning",
            "text": "第一步：检查冰箱",
            "status": "done",
            "duration_ms": 1450,
        }
    finally:
        db.close()


def test_agent_loop_engine_emits_reasoning_delta_and_done_before_text() -> None:
    db, factory, family, user = _make_memory_db()
    try:
        conv = AIConversation(
            id=create_id("ai_conv"),
            family_id=family.id,
            owner_user_id=user.id,
            visibility=AIConversationVisibility.PRIVATE,
            prompt="测试",
            response="",
            context={},
            created_by=user.id,
        )
        db.add(conv)
        run = AIAgentRun(
            id=create_id("agent_run"),
            family_id=family.id,
            conversation_id=conv.id,
            agent_key="workspace_orchestrator",
            feature_key="ai_workspace_chat",
            intent="",
            input_summary="测试",
            context_summary={},
            output_summary="",
            status="running",
            model="fake-model",
            input={},
            output={},
            tool_calls=[],
            execution_state={},
            created_by=user.id,
        )
        db.add(run)
        db.flush()
        lease = claim_execution(db, family_id=family.id, run_id=run.id)
        db.commit()

        class _FakeReasoningProvider:
            model_name = "fake-model"
            trace_protocol_name = "responses"
            capabilities = ModelCapabilities(
                protocol="openai_responses",
                supports_vision=False,
                supports_prompt_cache=False,
                supports_temperature=False,
                supports_strict_tools=True,
                reasoning_mode="openai_reasoning_effort",
                max_context_tokens=128000,
                max_output_tokens=256,
            )
            seen_requests: list[SingleTurnRequest] = []

            def effective_strict_tools(self, strict_tools: bool) -> bool:
                return False

            def stream_turn(self, request: SingleTurnRequest) -> Iterator[ModelStreamEvent]:
                self.seen_requests.append(request)
                yield ModelStreamEvent(kind="reasoning_delta", text="思考片段1")
                yield ModelStreamEvent(kind="reasoning_delta", text="思考片段2")
                yield ModelStreamEvent(kind="text_delta", text="最终答复")
                yield ModelStreamEvent(
                    kind="turn_completed",
                    result=SingleTurnResult(
                        text="最终答复",
                        reasoning_text="思考片段1思考片段2",
                        tool_calls=[],
                        chunks=["最终答复"],
                    ),
                )

        order: list[tuple[Any, ...]] = []
        provider = _FakeReasoningProvider()
        engine = AgentLoopEngine(
            session_factory=factory,
            provider=provider,  # type: ignore[arg-type]
            lease=lease,
            family_id=family.id,
            run_id=run.id,
            conversation_id=conv.id,
            system_prompt_builder=lambda _s: "sys",
            user_input_builder=lambda _s: "usr",
            tools_provider=lambda _s: [],
            tool_handler=lambda _name, _args: {},
            message_handler=lambda delta: order.append(("text", delta)),
            reasoning_delta_handler=lambda step, delta: order.append(("reasoning_delta", step, delta)),
            reasoning_done_handler=lambda step, text, dur: order.append(("reasoning_done", step, text, dur >= 0)),
            reasoning_effort="high",
            reasoning_summary="auto",
        )
        result = engine.run()
        assert result.status == "completed"
        assert provider.seen_requests[0].reasoning_effort == "high"
        assert provider.seen_requests[0].reasoning_summary == "auto"
        assert order == [
            ("reasoning_delta", 1, "思考片段1"),
            ("reasoning_delta", 1, "思考片段2"),
            ("reasoning_done", 1, "思考片段1思考片段2", True),
            ("text", "最终答复"),
        ]
    finally:
        db.close()


def test_patch_conversation_thinking_tier_persists_and_enforces_visibility(
    family_model_api: FamilyModelApiContext,
) -> None:
    with family_model_api.session_factory() as db:
        private_conv = AIConversation(
            id="conv-private-tier",
            family_id="family-a",
            owner_user_id="owner-a",
            visibility=AIConversationVisibility.PRIVATE,
            prompt="私人问题",
            response="",
            context={},
            created_by="owner-a",
        )
        shared_conv = AIConversation(
            id="conv-family-tier",
            family_id="family-a",
            owner_user_id="owner-a",
            visibility=AIConversationVisibility.FAMILY,
            prompt="家庭共享问题",
            response="",
            context={},
            created_by="owner-a",
        )
        db.add_all([private_conv, shared_conv])
        db.commit()

    # Owner updates private conversation thinking_tier -> persisted cleanly.
    res = family_model_api.client.patch(
        "/api/ai/conversations/conv-private-tier/thinking-tier",
        json={"thinking_tier": "deep"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["context"]["thinking_tier"] == "deep"

    # Member cannot access owner's private conversation -> 404.
    family_model_api.use_member()
    denied = family_model_api.client.patch(
        "/api/ai/conversations/conv-private-tier/thinking-tier",
        json={"thinking_tier": "fast"},
    )
    assert denied.status_code == 404

    # Member CAN update thinking_tier on a FAMILY-visible conversation.
    allowed = family_model_api.client.patch(
        "/api/ai/conversations/conv-family-tier/thinking-tier",
        json={"thinking_tier": "fast"},
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["context"]["thinking_tier"] == "fast"


def test_cancelled_or_failed_run_closes_reasoning_part_in_engine_and_timeline() -> None:
    import pytest
    from app.services.ai_contracts.errors import AIExecutionCancelled
    from app.services.ai_contracts.timeline import reduce_message_snapshot

    db, factory, family, user = _make_memory_db()
    try:
        conv = AIConversation(
            id=create_id("ai_conv"),
            family_id=family.id,
            owner_user_id=user.id,
            visibility=AIConversationVisibility.PRIVATE,
            prompt="中途取消测试",
            response="",
            context={},
            created_by=user.id,
        )
        db.add(conv)
        run = AIAgentRun(
            id=create_id("agent_run"),
            family_id=family.id,
            conversation_id=conv.id,
            agent_key="workspace_orchestrator",
            feature_key="ai_workspace_chat",
            intent="",
            input_summary="测试",
            context_summary={},
            output_summary="",
            status="running",
            model="fake-model",
            input={},
            output={},
            tool_calls=[],
            execution_state={},
            created_by=user.id,
        )
        db.add(run)
        db.flush()
        lease = claim_execution(db, family_id=family.id, run_id=run.id)
        db.commit()

        class _CancellingReasoningProvider:
            model_name = "fake-model"
            trace_protocol_name = "chat_completions"
            capabilities = ModelCapabilities(
                protocol="openai_chat",
                supports_vision=False,
                supports_prompt_cache=False,
                supports_temperature=False,
                supports_strict_tools=True,
                reasoning_mode="chat_reasoning_content",
                max_context_tokens=128000,
                max_output_tokens=256,
            )

            def effective_strict_tools(self, strict_tools: bool) -> bool:
                return False

            def stream_turn(self, request: SingleTurnRequest) -> Iterator[ModelStreamEvent]:
                yield ModelStreamEvent(kind="reasoning_delta", text="正在思考一半")
                raise AIExecutionCancelled("user cancelled")

        closed_events: list[tuple[int, str, bool]] = []
        engine = AgentLoopEngine(
            session_factory=factory,
            provider=_CancellingReasoningProvider(),  # type: ignore[arg-type]
            lease=lease,
            family_id=family.id,
            run_id=run.id,
            conversation_id=conv.id,
            system_prompt_builder=lambda _s: "sys",
            user_input_builder=lambda _s: "usr",
            tools_provider=lambda _s: [],
            tool_handler=lambda _name, _args: {},
            reasoning_delta_handler=lambda _step, _delta: None,
            reasoning_done_handler=lambda step, text, dur: closed_events.append((step, text, dur >= 0)),
        )
        with pytest.raises(AIExecutionCancelled):
            engine.run()
        assert closed_events == [(1, "正在思考一半", True)]

        # TimelineWriter.terminal + reduce_message_snapshot must close lingering thinking parts.
        timeline = AITimelineService(db)
        created = timeline.create_message(
            family_id=family.id,
            conversation_id=conv.id,
            role="assistant",
            run_id=run.id,
            created_by=user.id,
        )
        assert created.message_id is not None
        e1 = timeline.append_reasoning_delta(
            family_id=family.id,
            conversation_id=conv.id,
            message_id=created.message_id,
            part_id="reasoning-open",
            delta="突然中断的思考",
            run_id=run.id,
            created_by=user.id,
        )
        e2 = timeline.terminal(
            family_id=family.id,
            conversation_id=conv.id,
            message_id=created.message_id,
            status="cancelled",
            run_id=run.id,
            created_by=user.id,
        )
        assert e2.message is not None
        assert e2.message.parts[0]["status"] == "done"
        assert e2.event.payload["message"]["parts"][0]["status"] == "done"

        replayed: list[dict[str, Any]] = []
        replayed = reduce_message_snapshot(replayed, e1.event)
        replayed = reduce_message_snapshot(replayed, e2.event)
        assert replayed[0]["status"] == "done"
    finally:
        db.close()


def test_chat_stream_flushes_think_buffer_before_tool_preview_and_explicit_reasoning() -> None:
    sse_lines = [
        b'data: {"id":"c1","model":"hybrid-m","choices":[{"index":0,"delta":{"content":"<thi"}}]}\n\n',
        'data: {"id":"c1","model":"hybrid-m","choices":[{"index":0,"delta":{"reasoning_content":"显式思考"}}]}\n\n'.encode("utf-8"),
        'data: {"id":"c1","model":"hybrid-m","choices":[{"index":0,"delta":{"content":"正文"}}]}\n\n'.encode("utf-8"),
        b"data: [DONE]\n\n",
    ]
    transport = _StreamTransport(sse_lines=sse_lines)
    provider = OpenAIChatSingleTurnProvider(
        binding=_binding(model="hybrid-m"),
        transport=transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_cred_resolver(),
    )
    events = list(provider.stream_turn(SingleTurnRequest(messages=[{"role": "user", "content": "hi"}])))
    kinds_and_text = [(e.kind, e.text) for e in events if e.kind in {"reasoning_delta", "text_delta"}]
    # Buffered "<thi" prefix must not be silently dropped when explicit reasoning_content arrives.
    assert ("text_delta", "<thi") in kinds_and_text
    assert ("reasoning_delta", "显式思考") in kinds_and_text
    assert ("text_delta", "正文") in kinds_and_text

    sse_tool_lines = [
        'data: {"id":"c2","model":"tool-think","choices":[{"index":0,"delta":{"content":"<think>先查库</th"}}]}\n\n'.encode("utf-8"),
        b'data: {"id":"c2","model":"tool-think","choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_1","function":{"name":"read_fridge","arguments":"{}"}}]}}]}\n\n',
        b"data: [DONE]\n\n",
    ]
    transport2 = _StreamTransport(sse_lines=sse_tool_lines)
    provider2 = OpenAIChatSingleTurnProvider(
        binding=_binding(model="tool-think"),
        transport=transport2,  # type: ignore[arg-type]
        resolve_dispatch_credential=_cred_resolver(),
    )
    tool_events = list(provider2.stream_turn(SingleTurnRequest(messages=[{"role": "user", "content": "hi"}])))
    event_kinds = [e.kind for e in tool_events if e.kind != "turn_completed"]
    # Trailing buffered reasoning must flush BEFORE tool_call_preview, never after!
    assert event_kinds.index("tool_call_preview") == len(event_kinds) - 1


def test_recipe_cook_page_forces_fast_thinking_tier_even_when_standard_passed() -> None:
    from types import SimpleNamespace
    from app.ai.workflows.runner_support.user_message_preparer import UserMessagePreparer

    db, _factory, family, user = _make_memory_db()
    try:
        conv = AIConversation(
            id=create_id("ai_conv"),
            family_id=family.id,
            owner_user_id=user.id,
            visibility=AIConversationVisibility.PRIVATE,
            prompt="主会话",
            response="",
            context={"thinking_tier": "deep"},
            created_by=user.id,
        )
        db.add(conv)
        db.commit()

        class _FakeSelection:
            config_revision_id = "rev-1"
            primary = SimpleNamespace(model_name="primary-model")
            fast = SimpleNamespace(model_name="fast-model")

            def provider_for_tier(self, tier: str, **_kwargs: Any) -> Any:
                return self.fast if tier == "fast" else self.primary

        class _FakeProviderFactory:
            def for_active_family(self, _db: Any, *, family_id: str) -> Any:
                del family_id
                return _FakeSelection()

        preparer = UserMessagePreparer(
            db=db,
            provider_factory=_FakeProviderFactory(),
            json_record=lambda value: value,
        )
        prepared = preparer.prepare(
            family_id=family.id,
            user_id=user.id,
            conversation_id=conv.id,
            prompt="下一步倒计时 2 分钟",
            message_summary="下一步倒计时 2 分钟",
            client_message_id="msg-cook-fast-1",
            client_run_id="run-cook-fast-1",
            quick_task=None,
            subject={"source": "recipe_cook_page", "surface": "recipe_cook_page"},
            attachments=[],
            thinking_tier="standard",
        )
        assert prepared.thinking_tier == "fast"
        run = db.get(AIAgentRun, prepared.run_id)
        assert run is not None
        assert run.input.get("thinkingTier") == "fast"
        assert run.model == "fast-model"
        db.refresh(conv)
        # Cooking-mode runs must not overwrite a conversation's stored thinking_tier.
        assert conv.context.get("thinking_tier") == "deep"
    finally:
        db.close()


def test_sse_keepalive_sentinel_emits_comment_frame_without_db_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    from app.ai.harness import workspace_streaming
    from app.ai.harness.workspace_streaming import _WorkspaceStreamingMixin
    from app.api.ai_common import project_and_encode_sse_event
    from app.services.ai_contracts.draft_contracts import DraftContractCapabilities

    # 1. project_and_encode_sse_event short-circuits "_keepalive" with zero DB/rehydration work.
    encoded = project_and_encode_sse_event(
        None,
        family_id="family-unused",
        event="_keepalive",
        data={},
        capabilities=DraftContractCapabilities(values=frozenset()),
    )
    assert encoded == ": keepalive\n\n"

    # 2. _stream_harness_events emits ("_keepalive", {}) on queue timeout and still delivers real events.
    monkeypatch.setattr(workspace_streaming, "_STREAM_KEEPALIVE_TIMEOUT_SECONDS", 0.02)

    class _DummyRunner(_WorkspaceStreamingMixin):
        service = None
        _direct_stream_sink = None
        db = SimpleNamespace(commit=lambda: None, rollback=lambda: None)

    runner = _DummyRunner()

    def _slow_graph_stream(_r: Any) -> Iterator[dict[str, Any]]:
        time.sleep(0.06)
        yield {"ok": True}

    with ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(workspace_streaming, "get_ai_run_worker_pool", lambda: pool)
        items = list(
            runner._stream_harness_events(
                _slow_graph_stream,
                handle_update=lambda _r, chunk: iter([("response", chunk)]),
                seen_event_ids=set(),
                on_disconnect=lambda: None,
                runner_factory=lambda: runner,
            )
        )
    assert ("_keepalive", {}) in items
    assert items[-1] == ("response", {"ok": True})
