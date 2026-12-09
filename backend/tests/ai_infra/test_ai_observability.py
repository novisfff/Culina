from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch


@dataclass
class _TestMessage:
    type: str
    content: Any = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    response_metadata: dict[str, Any] = field(default_factory=dict)
    usage_metadata: dict[str, Any] = field(default_factory=dict)
    additional_kwargs: dict[str, Any] = field(default_factory=dict)
    name: str | None = None
    id: str | None = None


def SystemMessage(*, content: Any = "", **kwargs: Any) -> _TestMessage:
    return _TestMessage(type="system", content=content, **kwargs)


def HumanMessage(*, content: Any = "", **kwargs: Any) -> _TestMessage:
    return _TestMessage(type="human", content=content, **kwargs)


def AIMessage(*, content: Any = "", tool_calls: list[dict[str, Any]] | None = None, **kwargs: Any) -> _TestMessage:
    return _TestMessage(type="ai", content=content, tool_calls=list(tool_calls or []), **kwargs)

from app.ai.observability.llm_exchange import LLMExchangeRecorder
from app.ai.observability.tracer import AIRunTracer
from app.ai.runtime.single_turn import SingleTurnRequest, canonical_messages_from_prompt
from app.ai.runtime.provider import (
    BaseChatProvider,
    ChatProviderResult,
    OpenAICompatibleChatProvider,
    OpenAIResponsesChatProvider,
    ProviderUserInput,
)
from app.ai.workflows.orchestrator.skill_runtime import _record_skill_injection_trace
from app.core.config import Settings
from app.core.enums import AIConversationVisibility
from app.core.utils import create_id, utcnow
from app.models.domain import AIRunLLMExchange, AIRunTraceSpan
from app.ai.workspace_service import AIApplicationService
from app.services.ai_operations.observability_retention import prune_expired_ai_observability

from ._support import (
    AIAgentInfraTestCase,
    make_transport_chat_provider,
    make_transport_responses_provider,
    patch_ai_workspace_provider,
)


class AIObservabilityTestCase(AIAgentInfraTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.llm_trace_settings_patcher = patch(
            "app.ai.observability.llm_exchange.get_settings",
            return_value=self._trace_settings(
                ai_trace_capture_llm_exchanges=True,
                ai_trace_capture_message_content=True,
            ),
        )
        self.llm_trace_settings_patcher.start()

    def tearDown(self) -> None:
        self.llm_trace_settings_patcher.stop()
        super().tearDown()

    def _trace_settings(self, **overrides):
        values = {
            "ai_trace_enabled": True,
            "ai_trace_capture_llm_exchanges": False,
            "ai_trace_capture_stream_chunks": False,
            "ai_trace_capture_image_bytes": False,
            "ai_trace_capture_message_content": False,
            "ai_trace_payload_mode": "redacted",
            "ai_trace_max_request_bytes": 1024 * 1024,
            "ai_trace_max_response_bytes": 1024 * 1024,
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_settings_default_do_not_capture_llm_exchange_content(self) -> None:
        settings = Settings(_env_file=None)
        self.assertFalse(settings.ai_trace_capture_llm_exchanges)
        self.assertFalse(settings.ai_trace_capture_message_content)

    def test_observability_trace_span_is_independent_but_exchange_keeps_family_config_snapshot(self) -> None:
        self.assertEqual(set(AIRunTraceSpan.__table__.foreign_keys), set())
        self.assertEqual(
            {str(foreign_key.column) for foreign_key in AIRunLLMExchange.__table__.foreign_keys},
            {
                "family_model_config_revisions.id",
                "family_model_provider_profiles.id",
                "family_model_provider_profile_versions.id",
            },
        )

    def test_agent_loop_logs_phase_perf_summary(self) -> None:
        with self.assertLogs("app.ai.harness.workspace_runner", level="INFO") as logs:
            response = self.client.post(
                "/api/ai/chat",
                json={"message": "随便聊聊", "client_run_id": "agent_run-observability-phase-perf"},
            )

        self.assertEqual(response.status_code, 200, response.text)
        output = "\n".join(logs.output)
        self.assertIn("AI harness prepare completed", output)
        self.assertIn("AI graph finalize perf summary", output)

    def test_openai_compatible_provider_defers_transport_until_a_family_binding_dispatches(self) -> None:
        provider = OpenAICompatibleChatProvider(
            model_name="debug-model",
        )

        self.assertFalse(hasattr(provider, "client"))
        self.assertFalse(hasattr(provider, "openai_client"))
        self.assertIsNone(provider._deferred_transport)

    def test_streaming_tool_usage_chunk_is_recorded_on_exchange(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-stream-usage"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]

        provider, transport = make_transport_chat_provider(
            lambda _req: [
                {
                    "choices": [
                        {
                            "delta": {
                                "content": "补货建议已整理。",
                                "tool_calls": None,
                            }
                        }
                    ],
                    "usage": None,
                },
                {
                    "choices": [],
                    "usage": {
                        "input_tokens": 41,
                        "output_tokens": 9,
                        "total_tokens": 50,
                        "input_token_details": {"cache_read": 7},
                    },
                },
            ],
            model_name="debug-model",
        )

        with self.SessionLocal() as db:
            recorder = LLMExchangeRecorder(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conversation_id,
                trace_id="ai_trace-stream-usage",
                user_id=self.user.id,
                span_id="ai_span-stream-usage",
            )
            result = provider.complete_turn(
                SingleTurnRequest(
                    messages=canonical_messages_from_prompt("系统", "用户", supports_vision=provider.supports_vision),
                    tools=[],
                    stream=True,
                    prompt_cache_options=provider._chat_completions_cache_request_options("系统", "用户", []),
                    trace_recorder=recorder,
                )
            )
            db.commit()

        self.assertEqual(result.text, "补货建议已整理。")
        self.assertEqual(transport.requests[0]["stream_options"], {"include_usage": True})
        exchange_response = self.client.get(f"/api/ai/runs/{run_id}/llm-exchanges")
        self.assertEqual(exchange_response.status_code, 200, exchange_response.text)
        exchange = exchange_response.json()["exchanges"][-1]
        self.assertEqual(exchange["traceId"], "ai_trace-stream-usage")
        self.assertEqual(exchange["inputTokens"], 41)
        self.assertEqual(exchange["outputTokens"], 9)
        self.assertEqual(exchange["totalTokens"], 50)
        self.assertEqual(exchange["cachedTokens"], 7)

    def test_openai_sdk_stream_usage_chunk_is_recorded_on_exchange(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-openai-sdk-stream-usage"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]

        provider, transport = make_transport_chat_provider(
            lambda _req: [
                {
                    "choices": [
                        {
                            "delta": {
                                "content": "补货建议已整理。",
                                "tool_calls": None,
                            }
                        }
                    ],
                    "usage": None,
                },
                {
                    "choices": [],
                    "usage": {
                        "prompt_tokens": 61,
                        "completion_tokens": 13,
                        "total_tokens": 74,
                        "prompt_tokens_details": {"cached_tokens": 5},
                    },
                },
            ],
            model_name="debug-model",
        )

        with self.SessionLocal() as db:
            recorder = LLMExchangeRecorder(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conversation_id,
                trace_id="ai_trace-openai-sdk-stream-usage",
                user_id=self.user.id,
                span_id="ai_span-openai-sdk-stream-usage",
            )
            result = provider.complete_turn(
                SingleTurnRequest(
                    messages=canonical_messages_from_prompt("系统", "用户", supports_vision=provider.supports_vision),
                    tools=[],
                    stream=True,
                    prompt_cache_options=provider._chat_completions_cache_request_options("系统", "用户", []),
                    trace_recorder=recorder,
                )
            )
            db.commit()

        self.assertEqual(result.text, "补货建议已整理。")
        self.assertEqual(transport.requests[0]["stream_options"], {"include_usage": True})
        exchange_response = self.client.get(f"/api/ai/runs/{run_id}/llm-exchanges")
        self.assertEqual(exchange_response.status_code, 200, exchange_response.text)
        exchange = exchange_response.json()["exchanges"][-1]
        self.assertEqual(exchange["traceId"], "ai_trace-openai-sdk-stream-usage")
        self.assertEqual(exchange["inputTokens"], 61)
        self.assertEqual(exchange["outputTokens"], 13)
        self.assertEqual(exchange["totalTokens"], 74)
        self.assertEqual(exchange["cachedTokens"], 5)

    def test_openai_responses_usage_and_cache_options_are_recorded_on_exchange(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-responses-usage"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]

        provider, transport = make_transport_responses_provider(
            lambda _req: [
                {"type": "response.output_text.delta", "delta": "补货建议已整理。"},
                {
                    "type": "response.completed",
                    "response": {
                        "output": [],
                        "usage": {
                            "input_tokens": 71,
                            "output_tokens": 11,
                            "total_tokens": 82,
                            "input_tokens_details": {"cached_tokens": 17},
                        },
                    },
                },
            ],
            model_name="gpt-5-mini",
        )

        with self.SessionLocal() as db:
            recorder = LLMExchangeRecorder(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conversation_id,
                trace_id="ai_trace-responses-usage",
                user_id=self.user.id,
                span_id="ai_span-responses-usage",
            )
            user_input = ProviderUserInput(text="用户", prefix_messages=["稳定上下文"])
            result = provider.complete_turn(
                SingleTurnRequest(
                    messages=canonical_messages_from_prompt("系统", user_input, supports_vision=provider.supports_vision),
                    tools=[],
                    stream=True,
                    prompt_cache_options=provider._responses_cache_request_options("系统", user_input, []),
                    trace_recorder=recorder,
                )
            )
            db.commit()

        self.assertEqual(result.text, "补货建议已整理。")
        self.assertEqual(transport.requests[0]["prompt_cache_retention"], "24h")
        exchange_response = self.client.get(f"/api/ai/runs/{run_id}/llm-exchanges")
        self.assertEqual(exchange_response.status_code, 200, exchange_response.text)
        exchange = exchange_response.json()["exchanges"][-1]
        self.assertEqual(exchange["traceId"], "ai_trace-responses-usage")
        self.assertEqual(exchange["inputTokens"], 71)
        self.assertEqual(exchange["outputTokens"], 11)
        self.assertEqual(exchange["totalTokens"], 82)
        self.assertEqual(exchange["cachedTokens"], 17)
        self.assertEqual(exchange["requestOptions"]["providerProtocol"], "responses")
        self.assertEqual(exchange["requestOptions"]["promptCacheRetention"], "24h")
        self.assertTrue(exchange["requestOptions"]["promptCacheKey"])
        self.assertTrue(exchange["requestOptions"]["systemHash"])
        self.assertTrue(exchange["requestOptions"]["stablePrefixHash"])
        self.assertTrue(exchange["requestOptions"]["toolsHash"])
        self.assertTrue(exchange["requestOptions"]["requestPrefixHash"])

    def test_sdk_object_token_usage_is_recorded_on_exchange(self) -> None:
        class UsageDetails:
            cached_tokens = 12

        class CompletionUsage:
            prompt_tokens = "87"
            completion_tokens = 23
            total_tokens = 110
            prompt_tokens_details = UsageDetails()

        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-object-usage"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]

        with self.SessionLocal() as db:
            recorder = LLMExchangeRecorder(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conversation_id,
                trace_id="ai_trace-object-usage",
                user_id=self.user.id,
                span_id="ai_span-object-usage",
            )
            exchange = recorder.start_exchange(
                span_id=None,
                provider_round=1,
                attempt_index=1,
                mode="generate",
                model="debug-model",
                request_messages=[HumanMessage(content="对象 usage")],
                request_tools=[],
                request_options={},
            )
            exchange.finish(
                response_message=SimpleNamespace(
                    content="对象 usage 响应",
                    response_metadata=SimpleNamespace(usage=CompletionUsage()),
                ),
                response_text="对象 usage 响应",
            )
            db.commit()

        exchange_response = self.client.get(f"/api/ai/runs/{run_id}/llm-exchanges")
        self.assertEqual(exchange_response.status_code, 200, exchange_response.text)
        exchange_payload = exchange_response.json()["exchanges"][-1]
        self.assertEqual(exchange_payload["traceId"], "ai_trace-object-usage")
        self.assertEqual(exchange_payload["inputTokens"], 87)
        self.assertEqual(exchange_payload["outputTokens"], 23)
        self.assertEqual(exchange_payload["totalTokens"], 110)
        self.assertEqual(exchange_payload["cachedTokens"], 12)

    def test_observability_failures_do_not_touch_business_session_or_raise(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-isolation"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]

        with self.SessionLocal() as db:
            tracer = AIRunTracer(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conversation_id,
                trace_id="ai_trace-isolation",
                user_id=self.user.id,
            )
            span = tracer.start_span("test", "durable only")
            self.assertIsNotNone(span.span_id)
            self.assertEqual(list(db.new), [])

            with patch.object(tracer, "_commit_durable_span", side_effect=RuntimeError("trace db failed")):
                failed_span = tracer.start_span("test", "db failure")
            self.assertIsNone(failed_span.span_id)
            self.assertEqual(list(db.new), [])

            with patch.object(tracer, "_clean_payload", side_effect=RuntimeError("redaction failed")):
                failed_span = tracer.start_span("test", "payload failure", payload={"bad": object()})
            self.assertIsNone(failed_span.span_id)
            self.assertEqual(list(db.new), [])

            recorder = LLMExchangeRecorder(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conversation_id,
                trace_id="ai_trace-isolation",
                user_id=self.user.id,
            )
            handle = recorder.start_exchange(
                span_id=span.span_id,
                provider_round=1,
                attempt_index=1,
                mode="stream",
                model="debug-model",
                request_messages=[HumanMessage(content="request")],
                request_tools=[],
                request_options={},
            )
            self.assertIsNotNone(handle.exchange)
            self.assertEqual(list(db.new), [])

            with patch.object(recorder, "serialize_message", side_effect=RuntimeError("serialize failed")):
                failed_exchange = recorder.start_exchange(
                    span_id=span.span_id,
                    provider_round=2,
                    attempt_index=1,
                    mode="stream",
                    model="debug-model",
                    request_messages=[HumanMessage(content="request")],
                    request_tools=[],
                    request_options={},
                )
            self.assertIsNone(failed_exchange.exchange)
            self.assertEqual(list(db.new), [])

            with patch.object(recorder, "_clean_response", side_effect=RuntimeError("response redaction failed")):
                handle.finish(response_message=AIMessage(content="response"), response_text="response")
            self.assertEqual(list(db.new), [])

    def test_trace_event_empty_status_defaults_to_completed(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-empty-status"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]

        with self.SessionLocal() as db:
            tracer = AIRunTracer(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conversation_id,
                trace_id="ai_trace-empty-status",
                user_id=self.user.id,
            )
            tracer.record_event("test", "empty status event", status=None)

        with self.SessionLocal() as db:
            span = db.query(AIRunTraceSpan).filter(AIRunTraceSpan.trace_id == "ai_trace-empty-status").one()
            self.assertEqual(span.status, "completed")

    def test_skill_injection_trace_defaults_to_completed(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-skill-injection-status"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]

        with self.SessionLocal() as db:
            tracer = AIRunTracer(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conversation_id,
                trace_id="ai_trace-skill-injection-status",
                user_id=self.user.id,
            )
            _record_skill_injection_trace(
                context=SimpleNamespace(
                    tracer=tracer,
                    trace_parent_span_id=None,
                ),
                state=SimpleNamespace(trace_round_index=1),
                payload={"requested": ["ingredient_profile"], "added": ["ingredient_profile"]},
            )

        with self.SessionLocal() as db:
            span = db.query(AIRunTraceSpan).filter(AIRunTraceSpan.trace_id == "ai_trace-skill-injection-status").one()
            self.assertEqual(span.span_type, "skill_injection")
            self.assertEqual(span.name, "skill.inject")
            self.assertEqual(span.status, "completed")

    def test_orchestrator_llm_exchanges_are_linked_to_trace_span(self) -> None:
        class TraceableProvider(BaseChatProvider):
            model_name = "traceable-provider"
            usage_attribution = None

            def generate(self, *, system: str, user: str, trace_recorder=None) -> ChatProviderResult:
                raise AssertionError("workspace orchestrator should use generate_with_tools")

            def generate_with_tools(
                self,
                *,
                system: str,
                user: str,
                tools,
                tool_handler,
                message_handler=None,
                max_rounds: int = 8,
                trace_recorder=None,
                usage_attribution=None,
            ) -> ChatProviderResult:
                del tools, tool_handler, max_rounds
                TraceableProvider.usage_attribution = usage_attribution
                text = "这是带 trace span 的回复。"
                if trace_recorder is not None:
                    exchange = trace_recorder.start_exchange(
                        span_id=None,
                        provider_round=1,
                        attempt_index=1,
                        mode="stream",
                        model=self.model_name,
                        request_messages=[
                            SystemMessage(content=system),
                            HumanMessage(content=user.text if isinstance(user, ProviderUserInput) else str(user)),
                        ],
                        request_tools=[],
                        request_options={"mode": "stream"},
                    )
                    exchange.finish(response_message=AIMessage(content=text), response_text=text, status="completed")
                if message_handler is not None:
                    message_handler(text)
                return ChatProviderResult(text=text, status="completed", model=self.model_name)

        with patch_ai_workspace_provider(TraceableProvider()):
            response = self.client.post(
                "/api/ai/chat",
                json={"message": "随便聊聊", "client_run_id": "agent_run-observability-span-link"},
            )
        self.assertEqual(response.status_code, 200, response.text)
        run_id = response.json()["run"]["id"]
        attribution = TraceableProvider.usage_attribution
        self.assertIsNotNone(attribution)
        self.assertEqual(attribution.family_id, self.family.id)
        self.assertEqual(attribution.actor_user_id, self.user.id)
        self.assertEqual(attribution.logical_operation_id, run_id)

        trace_response = self.client.get(f"/api/ai/runs/{run_id}/trace")
        self.assertEqual(trace_response.status_code, 200, trace_response.text)
        span_ids = {item["spanId"] for item in trace_response.json()["spans"]}
        round_span_ids = {
            item["spanId"]
            for item in trace_response.json()["spans"]
            if item["spanType"] == "orchestrator_round"
        }

        exchange_response = self.client.get(f"/api/ai/runs/{run_id}/llm-exchanges")
        self.assertEqual(exchange_response.status_code, 200, exchange_response.text)
        exchanges = exchange_response.json()["exchanges"]
        self.assertEqual(len(exchanges), 1)
        self.assertIn(exchanges[0]["spanId"], span_ids)
        self.assertIn(exchanges[0]["spanId"], round_span_ids)

    def test_ai_run_trace_api_returns_agent_loop_spans(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-trace"},
        )
        self.assertEqual(response.status_code, 200)
        run_id = response.json()["run"]["id"]

        trace_response = self.client.get(f"/api/ai/runs/{run_id}/trace")
        self.assertEqual(trace_response.status_code, 200)
        trace = trace_response.json()
        self.assertEqual(trace["runId"], run_id)
        self.assertTrue(trace["traceId"])
        span_types = {item["spanType"] for item in trace["spans"]}
        self.assertIn("run", span_types)
        self.assertIn("graph_node", span_types)
        self.assertIn("orchestrator_round", span_types)

        tree_response = self.client.get(f"/api/ai/runs/{run_id}/trace/tree")
        self.assertEqual(tree_response.status_code, 200)
        tree = tree_response.json()
        self.assertEqual(tree["runId"], run_id)
        self.assertTrue(tree["tree"])

    def test_llm_exchange_api_returns_full_text_request_and_response_with_image_redacted(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-exchange"},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]

        with self.SessionLocal() as db:
            recorder = LLMExchangeRecorder(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conversation_id,
                trace_id="ai_trace-test-exchange",
                user_id=self.user.id,
            )
            handle = recorder.start_exchange(
                span_id="ai_span-provider-test",
                provider_round=1,
                attempt_index=1,
                mode="stream",
                model="debug-model",
                request_messages=[
                    SystemMessage(content="系统提示完整内容"),
                    HumanMessage(
                        content=[
                            {"type": "text", "text": "用户最终发送给 AI 的完整内容"},
                            {
                                "type": "image_url",
                                "image_url": {"url": "data:image/png;base64,aGVsbG8="},
                            },
                        ]
                    ),
                ],
                request_tools=[
                    {
                        "type": "function",
                        "function": {
                            "name": "inventory_read_available_items",
                            "description": "读取库存",
                            "parameters": {"type": "object"},
                        },
                    }
                ],
                request_options={"temperature": 0, "toolCount": 1},
            )
            handle.finish(
                response_message=AIMessage(
                    content="AI 响应完整内容",
                    response_metadata={
                        "token_usage": {
                            "prompt_tokens": 120,
                            "completion_tokens": 34,
                            "total_tokens": 154,
                            "prompt_tokens_details": {"cached_tokens": 20},
                        }
                    },
                    tool_calls=[
                        {
                            "id": "tool-call-1",
                            "name": "inventory_read_available_items",
                            "args": {"limit": 5},
                        }
                    ],
                ),
                response_text="AI 响应完整内容",
                response_tool_calls=[
                    {
                        "id": "tool-call-1",
                        "name": "inventory.read_available_items",
                        "args": {"limit": 5},
                    }
                ],
                status="completed",
            )
            db.commit()

        exchange_response = self.client.get(f"/api/ai/runs/{run_id}/llm-exchanges")
        self.assertEqual(exchange_response.status_code, 200)
        payload = exchange_response.json()
        self.assertEqual(payload["runId"], run_id)
        self.assertEqual(len(payload["exchanges"]), 1)
        exchange = payload["exchanges"][0]
        self.assertEqual(exchange["responseText"], "AI 响应完整内容")
        self.assertEqual(exchange["responseToolCalls"][0]["name"], "inventory.read_available_items")
        self.assertTrue(exchange["requestDigest"])
        self.assertTrue(exchange["requestOriginalDigest"])
        self.assertGreater(exchange["requestOriginalBytes"], 0)
        self.assertGreater(exchange["requestBytes"], 0)
        self.assertFalse(exchange["requestTruncated"])
        self.assertTrue(exchange["responseDigest"])
        self.assertTrue(exchange["responseOriginalDigest"])
        self.assertGreater(exchange["responseOriginalBytes"], 0)
        self.assertGreater(exchange["responseBytes"], 0)
        self.assertFalse(exchange["responseTruncated"])
        self.assertEqual(exchange["inputTokens"], 120)
        self.assertEqual(exchange["outputTokens"], 34)
        self.assertEqual(exchange["totalTokens"], 154)
        self.assertEqual(exchange["cachedTokens"], 20)
        self.assertIsNone(exchange["estimatedCostUsd"])
        self.assertEqual(exchange["tokenUsage"]["inputTokens"], 120)
        self.assertIn("raw", exchange["tokenUsage"])
        self.assertIn("系统提示完整内容", exchange["requestMessages"][0]["content"])
        self.assertEqual(exchange["requestMessages"][1]["content"][0]["text"], "用户最终发送给 AI 的完整内容")
        image_url = exchange["requestMessages"][1]["content"][1]["image_url"]["url"]
        self.assertTrue(image_url["redacted"])
        self.assertEqual(image_url["contentType"], "image/png")

    def test_llm_exchange_content_capture_requires_explicit_setting(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-content-off"},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]

        with patch(
            "app.ai.observability.llm_exchange.get_settings",
            return_value=self._trace_settings(
                ai_trace_capture_llm_exchanges=True,
                ai_trace_capture_message_content=False,
            ),
        ):
            with self.SessionLocal() as db:
                recorder = LLMExchangeRecorder(
                    db=db,
                    family_id=self.family.id,
                    run_id=run_id,
                    conversation_id=conversation_id,
                    trace_id="ai_trace-content-off",
                    user_id=self.user.id,
                )
                handle = recorder.start_exchange(
                    span_id="ai_span-content-off",
                    provider_round=1,
                    attempt_index=1,
                    mode="stream",
                    model="debug-model",
                    request_messages=[
                        SystemMessage(content="系统提示不应落库"),
                        HumanMessage(content="用户正文不应落库"),
                    ],
                    request_tools=[],
                    request_options={},
                )
                handle.finish(
                    response_message=AIMessage(
                        content="响应正文不应落库",
                        tool_calls=[{"id": "tool-call-1", "name": "debug_tool", "args": {"secret": "参数不应落库"}}],
                    ),
                    response_text="响应正文不应落库",
                    response_tool_calls=[{"id": "tool-call-1", "name": "debug.tool", "args": {"value": "参数不应落库"}}],
                    stream_chunks=[{"index": 0, "text": "流式正文不应落库"}],
                    status="completed",
                )
                db.commit()

        exchange_response = self.client.get(f"/api/ai/runs/{run_id}/llm-exchanges")
        self.assertEqual(exchange_response.status_code, 200)
        exchanges = [
            item
            for item in exchange_response.json()["exchanges"]
            if item["traceId"] == "ai_trace-content-off"
        ]
        self.assertEqual(len(exchanges), 1)
        exchange = exchanges[0]
        self.assertIsNone(exchange["responseText"])
        self.assertEqual(exchange["requestMessages"][0]["content"]["type"], "string")
        self.assertEqual(exchange["responseMessage"]["content"]["type"], "string")
        self.assertEqual(exchange["responseToolCalls"][0]["args"]["type"], "object")
        serialized = str(exchange)
        self.assertNotIn("系统提示不应落库", serialized)
        self.assertNotIn("用户正文不应落库", serialized)
        self.assertNotIn("响应正文不应落库", serialized)
        self.assertNotIn("参数不应落库", serialized)

    def test_llm_exchange_api_orders_by_started_at_with_narrow_id_query_before_loading_payloads(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-exchange-order"},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]
        large_payload = "x" * 20000

        with self.SessionLocal() as db:
            db.add_all(
                [
                    AIRunLLMExchange(
                        id="ai-exchange-order-second",
                        family_id=self.family.id,
                        run_id=run_id,
                        conversation_id=conversation_id,
                        trace_id="ai_trace-exchange-order",
                        provider_round=2,
                        attempt_index=1,
                        mode="stream",
                        model="debug-model",
                        request_messages=[{"role": "user", "content": large_payload}],
                        request_tools=[],
                        request_options={},
                        request_digest="digest-second",
                        request_bytes=len(large_payload),
                        response_message={"content": large_payload},
                        response_text="第二轮",
                        response_tool_calls=[],
                        stream_chunks=[],
                        response_digest="response-digest-second",
                        response_bytes=len(large_payload),
                        status="completed",
                        duration_ms=20,
                        started_at=utcnow() - timedelta(minutes=2),
                    ),
                    AIRunLLMExchange(
                        id="ai-exchange-order-first",
                        family_id=self.family.id,
                        run_id=run_id,
                        conversation_id=conversation_id,
                        trace_id="ai_trace-exchange-order",
                        provider_round=1,
                        attempt_index=1,
                        mode="stream",
                        model="debug-model",
                        request_messages=[{"role": "user", "content": large_payload}],
                        request_tools=[],
                        request_options={},
                        request_digest="digest-first",
                        request_bytes=len(large_payload),
                        response_message={"content": large_payload},
                        response_text="第一轮",
                        response_tool_calls=[],
                        stream_chunks=[],
                        response_digest="response-digest-first",
                        response_bytes=len(large_payload),
                        status="completed",
                        duration_ms=10,
                        started_at=utcnow(),
                    ),
                ]
            )
            db.commit()

        exchange_response = self.client.get(f"/api/ai/runs/{run_id}/llm-exchanges")
        self.assertEqual(exchange_response.status_code, 200, exchange_response.text)
        payload = exchange_response.json()

        self.assertEqual(
            [item["responseText"] for item in payload["exchanges"]],
            ["第二轮", "第一轮"],
        )

    def test_llm_exchange_api_can_return_summary_then_detail_payload(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-exchange-summary"},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]

        with self.SessionLocal() as db:
            db.add(
                AIRunLLMExchange(
                    id="ai-exchange-summary-detail",
                    family_id=self.family.id,
                    run_id=run_id,
                    conversation_id=conversation_id,
                    trace_id="ai_trace-exchange-summary",
                    provider_round=1,
                    attempt_index=1,
                    mode="tools",
                    model="debug-model",
                    request_messages=[{"role": "user", "content": "原始输入应按需加载"}],
                    request_tools=[{"type": "function", "function": {"name": "ingredient.search"}}],
                    request_options={"temperature": 0},
                    request_digest="digest-summary",
                    request_bytes=120,
                    response_message={"content": "原始输出应按需加载"},
                    response_text="原始输出应按需加载",
                    response_tool_calls=[{"name": "ingredient.search", "args": {"query": "番茄"}}],
                    stream_chunks=[],
                    response_digest="response-digest-summary",
                    response_bytes=130,
                    status="completed",
                    duration_ms=10,
                    started_at=utcnow(),
                )
            )
            db.commit()

        summary_response = self.client.get(f"/api/ai/runs/{run_id}/llm-exchanges?includePayload=false")
        self.assertEqual(summary_response.status_code, 200, summary_response.text)
        summary = [item for item in summary_response.json()["exchanges"] if item["id"] == "ai-exchange-summary-detail"][0]
        self.assertFalse(summary["payloadIncluded"])
        self.assertEqual(summary["requestMessages"], [])
        self.assertEqual(summary["requestTools"], [])
        self.assertEqual(summary["responseMessage"], {})
        self.assertIsNone(summary["responseText"])
        self.assertEqual(summary["responseToolCalls"], [])
        self.assertEqual(summary["requestToolCount"], 1)
        self.assertEqual(summary["requestToolNames"], ["ingredient.search"])
        self.assertEqual(summary["responseToolCallCount"], 1)
        self.assertEqual(summary["responseToolCallNames"], ["ingredient.search"])

        detail_response = self.client.get(f"/api/ai/runs/{run_id}/llm-exchanges/ai-exchange-summary-detail")
        self.assertEqual(detail_response.status_code, 200, detail_response.text)
        detail = detail_response.json()
        self.assertTrue(detail["payloadIncluded"])
        self.assertEqual(detail["requestMessages"][0]["content"], "原始输入应按需加载")
        self.assertEqual(detail["responseText"], "原始输出应按需加载")
        self.assertEqual(detail["responseToolCalls"][0]["args"]["query"], "番茄")

    def test_stream_generate_empty_response_is_recorded_as_failed_exchange(self) -> None:
        class FakeCompletions:
            def create(self, **_kwargs):
                return iter(())

        class FakeOpenAIClient:
            def __init__(self) -> None:
                self.chat = SimpleNamespace(completions=FakeCompletions())

        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-empty-stream"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]

        provider, _transport = make_transport_chat_provider(
            lambda _req: [{"choices": [{"delta": {"content": ""}}]}],
            model_name="debug-model",
        )

        with self.SessionLocal() as db:
            recorder = LLMExchangeRecorder(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conversation_id,
                trace_id="ai_trace-empty-stream",
                user_id=self.user.id,
                span_id="ai_span-empty-stream",
            )
            chunks = list(provider.stream_generate(system="系统", user="用户", trace_recorder=recorder))
            db.commit()

        self.assertEqual(chunks, [])
        exchange_response = self.client.get(f"/api/ai/runs/{run_id}/llm-exchanges")
        self.assertEqual(exchange_response.status_code, 200, exchange_response.text)
        exchange = exchange_response.json()["exchanges"][-1]
        self.assertEqual(exchange["mode"], "stream_generate")
        self.assertEqual(exchange["spanId"], "ai_span-empty-stream")
        self.assertEqual(exchange["status"], "failed")
        self.assertEqual(exchange["errorCode"], "provider_empty_response")
        self.assertEqual(exchange["errorMessage"], "empty model response")

    def test_stream_generate_failure_is_recorded_without_blocking_fallback(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-stream-fallback"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]

        def _raise_stream_closed(_req):
            raise RuntimeError("stream transport closed")

        provider, _transport = make_transport_chat_provider(
            _raise_stream_closed,
            model_name="debug-model",
        )

        with self.SessionLocal() as db:
            recorder = LLMExchangeRecorder(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conversation_id,
                trace_id="ai_trace-stream-fallback",
                user_id=self.user.id,
                span_id="ai_span-stream-fallback",
            )
            with self.assertRaisesRegex(RuntimeError, "stream transport closed"):
                list(provider.stream_generate(system="系统", user="用户", trace_recorder=recorder))
            db.commit()

        exchange_response = self.client.get(f"/api/ai/runs/{run_id}/llm-exchanges")
        self.assertEqual(exchange_response.status_code, 200, exchange_response.text)
        exchanges = [item for item in exchange_response.json()["exchanges"] if item["traceId"] == "ai_trace-stream-fallback"]
        self.assertEqual(len(exchanges), 1)
        failed_stream = exchanges[0]
        self.assertEqual(failed_stream["status"], "failed")
        self.assertEqual(failed_stream["mode"], "stream_generate")
        self.assertEqual(failed_stream["errorMessage"], "stream transport closed")

    def test_durable_trace_writes_survive_business_session_rollback(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-durable-rollback"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]

        with self.SessionLocal() as db:
            tracer = AIRunTracer(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conversation_id,
                trace_id="ai_trace-durable-rollback",
                user_id=self.user.id,
            )
            span = tracer.start_span("test", "durable rollback")
            recorder = LLMExchangeRecorder(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conversation_id,
                trace_id=tracer.trace_id,
                user_id=self.user.id,
                span_id=span.span_id,
            )
            exchange = recorder.start_exchange(
                span_id=None,
                provider_round=1,
                attempt_index=1,
                mode="test",
                model="debug-model",
                request_messages=[HumanMessage(content="rollback request")],
                request_tools=[],
                request_options={},
            )
            exchange.finish(response_message=AIMessage(content="rollback response"), response_text="rollback response")
            span.finish()
            db.rollback()

        trace_response = self.client.get(f"/api/ai/runs/{run_id}/trace")
        self.assertEqual(trace_response.status_code, 200, trace_response.text)
        durable_spans = [item for item in trace_response.json()["spans"] if item["traceId"] == "ai_trace-durable-rollback"]
        self.assertEqual(len(durable_spans), 1)
        self.assertEqual(durable_spans[0]["status"], "completed")

        exchange_response = self.client.get(f"/api/ai/runs/{run_id}/llm-exchanges")
        self.assertEqual(exchange_response.status_code, 200, exchange_response.text)
        durable_exchanges = [item for item in exchange_response.json()["exchanges"] if item["traceId"] == "ai_trace-durable-rollback"]
        self.assertEqual(len(durable_exchanges), 1)
        self.assertEqual(durable_exchanges[0]["responseText"], "rollback response")

    def test_recipe_draft_provider_call_records_llm_exchange(self) -> None:
        class TraceableRecipeProvider(BaseChatProvider):
            model_name = "traceable-recipe-provider"
            usage_attribution = None

            def generate(self, *, system: str, user: str, trace_recorder=None) -> ChatProviderResult:
                raise AssertionError("recipe draft should use generate_with_tools")

            def generate_with_tools(
                self,
                *,
                system: str,
                user: str,
                tools,
                tool_handler,
                message_handler=None,
                max_rounds: int = 8,
                trace_recorder=None,
                usage_attribution=None,
            ) -> ChatProviderResult:
                del message_handler, max_rounds
                TraceableRecipeProvider.usage_attribution = usage_attribution
                draft = {
                    "draftType": "recipe",
                    "schemaVersion": "recipe_operation.v1",
                    "action": "create",
                    "payload": {
                        "title": "番茄炒蛋",
                        "servings": 2,
                        "prep_minutes": 15,
                        "difficulty": "easy",
                        "ingredient_items": [
                            {"ingredient_id": "ingredient-tomato", "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": "切块"},
                            {"ingredient_id": "ingredient-egg", "ingredient_name": "鸡蛋", "quantity": 3, "unit": "个", "note": "打散"},
                        ],
                        "steps": [
                            {"title": "备菜", "text": "番茄洗净切块，鸡蛋打散备用。", "icon": "tomato", "summary": "处理食材", "estimated_minutes": 5, "tip": "", "key_points": []},
                            {"title": "炒制", "text": "中火先炒鸡蛋，再炒番茄出汁后合并。", "icon": "pan", "summary": "炒熟食材", "estimated_minutes": 8, "tip": "", "key_points": []},
                            {"title": "调味", "text": "加盐调味，确认鸡蛋熟透后装盘。", "icon": "plate", "summary": "调味出锅", "estimated_minutes": 2, "tip": "", "key_points": []},
                        ],
                        "tips": "中火快炒。",
                        "scene_tags": ["家常"],
                    },
                }
                available_tools = tools()
                if trace_recorder is not None:
                    exchange = trace_recorder.start_exchange(
                        span_id=None,
                        provider_round=1,
                        attempt_index=1,
                        mode="stream",
                        model=self.model_name,
                        request_messages=[
                            SystemMessage(content=system),
                            HumanMessage(content=user.text if isinstance(user, ProviderUserInput) else str(user)),
                        ],
                        request_tools=[{"name": tool.name} for tool in available_tools],
                        request_options={"mode": "stream"},
                    )
                else:
                    exchange = None
                output = tool_handler("recipe.create_draft", {"draft": draft})
                if exchange is not None:
                    exchange.finish(
                        response_message=AIMessage(content="", tool_calls=[{"name": "recipe_create_draft", "args": {"draft": draft}, "id": "tool-1"}]),
                        response_text=None,
                        response_tool_calls=[{"name": "recipe.create_draft", "args": {"draft": draft}}],
                    )
                return ChatProviderResult(
                    text=None,
                    status="completed",
                    model=self.model_name,
                    tool_calls=[{"name": "recipe.create_draft", "args": {"draft": draft}, "output": output}],
                )

        with self.SessionLocal() as db:
            self._add_egg_ingredient(db)
            result = AIApplicationService(db, provider=TraceableRecipeProvider()).generate_recipe_draft(
                family_id=self.family.id,
                user_id=self.user.id,
                prompt="做个番茄炒蛋",
                subject={"title": "番茄炒蛋"},
                generate_image=False,
            )
            db.commit()
        attribution = TraceableRecipeProvider.usage_attribution
        self.assertIsNotNone(attribution)
        self.assertEqual(attribution.family_id, self.family.id)
        self.assertEqual(attribution.actor_user_id, self.user.id)
        self.assertEqual(attribution.logical_operation_id, result["agent_run_id"])

        self.assertEqual(result["status"], "completed")
        exchange_response = self.client.get(f"/api/ai/runs/{result['agent_run_id']}/llm-exchanges")
        self.assertEqual(exchange_response.status_code, 200, exchange_response.text)
        exchanges = exchange_response.json()["exchanges"]
        self.assertEqual(len(exchanges), 1)
        self.assertIn("家庭菜谱生成智能体", exchanges[0]["requestMessages"][0]["content"])
        self.assertEqual(exchanges[0]["responseToolCalls"][0]["name"], "recipe.create_draft")

    def test_trace_retention_prunes_only_expired_records(self) -> None:
        response = self.client.post(
            "/api/ai/chat",
            json={"message": "随便聊聊", "client_run_id": "agent_run-observability-retention"},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        run_id = data["run"]["id"]
        conversation_id = data["conversation_id"]
        old_started_at = utcnow() - timedelta(days=30)

        with self.SessionLocal() as db:
            db.add(
                AIRunTraceSpan(
                    id=create_id("ai_span"),
                    family_id=self.family.id,
                    run_id=run_id,
                    conversation_id=conversation_id,
                    trace_id="ai_trace-retention-old",
                    span_id="ai_span-retention-old",
                    span_type="run",
                    name="old",
                    status="completed",
                    started_at=old_started_at,
                    ended_at=old_started_at,
                    input_summary={},
                    output_summary={},
                    payload={},
                )
            )
            db.add(
                AIRunLLMExchange(
                    id=create_id("ai_llm_exchange"),
                    family_id=self.family.id,
                    run_id=run_id,
                    conversation_id=conversation_id,
                    trace_id="ai_trace-retention-old",
                    provider_round=1,
                    attempt_index=1,
                    mode="stream",
                    model="debug-model",
                    request_messages=[],
                    request_tools=[],
                    request_options={},
                    response_message={},
                    response_tool_calls=[],
                    stream_chunks=[],
                    status="completed",
                    started_at=old_started_at,
                    ended_at=old_started_at,
                )
            )
            db.commit()

        with self.SessionLocal() as db:
            result = prune_expired_ai_observability(db, trace_retention_days=7, tape_retention_days=0)
            self.assertGreaterEqual(result["trace_spans"], 1)
            self.assertEqual(result["llm_exchanges"], 1)
            remaining_current_spans = [
                span
                for span in db.query(AIRunTraceSpan).filter(AIRunTraceSpan.run_id == run_id).all()
                if span.trace_id != "ai_trace-retention-old"
            ]
            self.assertTrue(remaining_current_spans)

    def test_family_owner_cannot_open_another_members_private_trace(self) -> None:
        private_run = self._seed_visibility_run(
            "other-private-trace",
            owner_user_id="user-ai-two",
            visibility=AIConversationVisibility.PRIVATE,
        )
        response = self.client.get(f"/api/ai/runs/{private_run.id}/trace")
        self.assertEqual(response.status_code, 404, response.text)

    def test_same_second_initialize_span_stays_before_orchestrator_in_trace_tree(self) -> None:
        run = self._seed_visibility_run(
            "same-second-order",
            owner_user_id=self.user.id,
            visibility=AIConversationVisibility.FAMILY,
        )
        same_second = datetime(2026, 12, 9, 1, 40, 52, tzinfo=timezone.utc)
        with self.SessionLocal() as db:
            db.add_all(
                [
                    AIRunTraceSpan(
                        id="ai_span-0001orchestrator",
                        family_id=self.family.id,
                        run_id=run.id,
                        conversation_id=run.conversation_id,
                        trace_id="ai_trace-same-second",
                        span_id="ai_span-0001orchestrator",
                        parent_span_id=None,
                        span_type="graph_node",
                        name="orchestrator",
                        status="failed",
                        round_index=1,
                        started_at=same_second,
                        ended_at=same_second,
                        duration_ms=1044,
                        input_summary={},
                        output_summary={},
                        payload={},
                    ),
                    AIRunTraceSpan(
                        id="ai_span-ffffinitialize",
                        family_id=self.family.id,
                        run_id=run.id,
                        conversation_id=run.conversation_id,
                        trace_id="ai_trace-same-second",
                        span_id="ai_span-ffffinitialize",
                        parent_span_id=None,
                        span_type="run",
                        name="initialize",
                        status="completed",
                        round_index=None,
                        started_at=same_second,
                        ended_at=same_second,
                        duration_ms=8,
                        input_summary={},
                        output_summary={},
                        payload={},
                    ),
                ]
            )
            db.commit()

        tree_response = self.client.get(f"/api/ai/runs/{run.id}/trace/tree")
        self.assertEqual(tree_response.status_code, 200, tree_response.text)
        roots = tree_response.json()["tree"]
        self.assertEqual(
            [(node["spanType"], node["name"]) for node in roots[:2]],
            [("run", "initialize"), ("graph_node", "orchestrator")],
        )
