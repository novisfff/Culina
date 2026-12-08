from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
import os
import subprocess
from time import perf_counter
from typing import Any, Literal
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.evals.benchmark_fixture import (
    BENCHMARK_FAMILY_ID,
    BENCHMARK_OWNER_USER_ID,
    BenchmarkDomainSnapshot,
    BenchmarkEnvironment,
)
from app.ai.evals.benchmark_loader import collect_tool_catalog_audit
from app.ai.evals.benchmark_models import (
    BenchmarkProviderMetadata,
    HarnessBenchmarkCase,
    HarnessBenchmarkReport,
    HarnessBenchmarkSample,
)
from app.ai.evals.benchmark_scoring import PricingRateCard, aggregate_benchmark_report
from app.ai.runtime.dashscope_chat import DASHSCOPE_COMPATIBLE_BASE_URL, DashScopeChatProvider
from app.ai.runtime.factory import FixedChatProviderFactory
from app.ai.runtime.openai_chat import OpenAICompatibleChatProvider
from app.ai.runtime.openai_responses import OpenAIResponsesChatProvider
from app.ai.runtime.provider import BaseChatProvider, ChatProviderResult, ProviderUserContent, ProviderUserInput
from app.ai.workspace_service import AIApplicationService
from app.core.config import get_settings
from app.models.domain import (
    AIApprovalRequest,
    AIConversation,
    AIMessage,
    AIRunLLMExchange,
    AIRunTraceSpan,
    AITaskDraft,
)
from app.services.family_model_settings.network_policy import (
    ProviderNetworkPolicy,
    parse_and_normalize_provider_url,
)
from app.services.family_model_settings.transport import ProviderTransport
from app.services.family_model_settings.types import (
    DispatchCredential,
    ResolvedCapabilityBinding,
    ResolvedProviderEndpoint,
)


@dataclass(frozen=True, slots=True)
class RealProviderConfig:
    adapter_kind: Literal["openai_compatible_http", "dashscope"]
    base_url: str
    model: str
    api_key: str = field(repr=False)
    protocol: Literal["chat", "responses"] = "chat"
    prompt_cache_enabled: bool = True
    supports_vision: bool = False
    max_output_tokens: int = 2048
    wave_label: str = "wave0-v1"

    def validate(self) -> None:
        if self.adapter_kind not in {"openai_compatible_http", "dashscope"}:
            raise ValueError(f"unsupported benchmark adapter_kind: {self.adapter_kind}")
        if self.protocol not in {"chat", "responses"}:
            raise ValueError(f"unsupported benchmark protocol: {self.protocol}")
        if self.adapter_kind == "dashscope" and self.protocol != "chat":
            raise ValueError("dashscope adapter currently supports only protocol='chat'")
        if not self.model.strip():
            raise ValueError("real benchmark provider requires a non-empty model")
        if not self.api_key.strip():
            raise ValueError("real benchmark provider requires a non-empty api_key")
        effective_url = self.effective_base_url()
        parsed = urlparse(effective_url)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
            raise ValueError("real benchmark provider requires a valid http/https base_url")

    def effective_base_url(self) -> str:
        if self.base_url.strip():
            return self.base_url.strip()
        if self.adapter_kind == "dashscope":
            return DASHSCOPE_COMPATIBLE_BASE_URL
        return ""

    @classmethod
    def from_env(
        cls,
        *,
        wave_label: str = "wave0-v1",
        model_override: str | None = None,
        adapter_override: str | None = None,
        protocol_override: str | None = None,
        base_url_override: str | None = None,
    ) -> "RealProviderConfig":
        adapter = (adapter_override or os.environ.get("CULINA_BENCHMARK_ADAPTER") or "openai_compatible_http").strip()
        protocol = (protocol_override or os.environ.get("CULINA_BENCHMARK_PROTOCOL") or "chat").strip()
        base_url = (base_url_override or os.environ.get("CULINA_BENCHMARK_BASE_URL") or "").strip()
        model = (model_override or os.environ.get("CULINA_BENCHMARK_MODEL") or "").strip()
        api_key = (os.environ.get("CULINA_BENCHMARK_API_KEY") or "").strip()
        prompt_cache_raw = (os.environ.get("CULINA_BENCHMARK_PROMPT_CACHE") or "true").strip().lower()
        prompt_cache_enabled = prompt_cache_raw not in {"0", "false", "no", "off"}
        config = cls(
            adapter_kind=adapter,  # type: ignore[arg-type]
            protocol=protocol,  # type: ignore[arg-type]
            base_url=base_url,
            model=model,
            api_key=api_key,
            prompt_cache_enabled=prompt_cache_enabled,
            wave_label=wave_label,
        )
        config.validate()
        return config


def _current_git_sha() -> str | None:
    try:
        output = subprocess.check_output(
            ["git", "rev-parse", "--short=12", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        ).strip()
        return output or None
    except Exception:
        return None


def build_real_benchmark_provider(
    config: RealProviderConfig,
    *,
    session_factory: Callable[[], Session] | None = None,
) -> tuple[BaseChatProvider, BenchmarkProviderMetadata]:
    """Instantiate a production chat provider from explicit opt-in benchmark config."""
    config.validate()
    effective_url = config.effective_base_url()
    parsed = urlparse(effective_url)
    host = parsed.hostname or ""

    options: dict[str, object] = {
        "prompt_cache_enabled": config.prompt_cache_enabled,
        "supports_vision": config.supports_vision,
        "max_output_tokens": config.max_output_tokens,
        "runtime_protocol": config.protocol,
    }

    def resolve_credential(
        binding: ResolvedCapabilityBinding,
        _secret_version_id: str | None,
    ) -> DispatchCredential:
        return DispatchCredential(
            family_id=binding.family_id,
            provider_profile_id=binding.provider_profile_id,
            secret_version_id="bench-secret-v1",
            api_key=config.api_key,
        )

    settings = get_settings()
    policy = ProviderNetworkPolicy.from_settings(settings)
    transport = ProviderTransport.from_settings(settings, policy=policy)

    if config.adapter_kind == "dashscope":
        normalized = parse_and_normalize_provider_url(effective_url)
        endpoint = ResolvedProviderEndpoint(
            normalized_url=normalized.normalized_url.rstrip("/"),
            scheme=normalized.scheme,
            host=normalized.host,
            port=normalized.port,
            base_path=normalized.base_path.rstrip("/") or "/",
            resolved_addresses=(),
            private_target=False,
        )
        binding = ResolvedCapabilityBinding(
            family_id=BENCHMARK_FAMILY_ID,
            config_revision_id="bench-config-revision",
            provider_profile_id="bench-provider-profile",
            provider_profile_version_id="bench-provider-profile-version",
            adapter_kind="dashscope",
            auth_mode="api_key",
            endpoint=endpoint,
            websocket_endpoint=None,
            requested_model=config.model,
            billing_model=config.model,
            capability="llm",
            variant_key="primary",
            billing_scheme_key="token-v1",
            options=options,
        )
        provider: BaseChatProvider = DashScopeChatProvider(
            binding=binding,
            transport=transport,
            resolve_dispatch_credential=resolve_credential,
            usage_session_factory=session_factory,
        )
    else:
        endpoint = policy.authorize(effective_url, protocol="http")
        binding = ResolvedCapabilityBinding(
            family_id=BENCHMARK_FAMILY_ID,
            config_revision_id="bench-config-revision",
            provider_profile_id="bench-provider-profile",
            provider_profile_version_id="bench-provider-profile-version",
            adapter_kind="openai_compatible_http",
            auth_mode="api_key",
            endpoint=endpoint,
            websocket_endpoint=None,
            requested_model=config.model,
            billing_model=config.model,
            capability="llm",
            variant_key="primary",
            billing_scheme_key="token-v1",
            options=options,
        )
        provider_cls = (
            OpenAIResponsesChatProvider
            if config.protocol == "responses"
            else OpenAICompatibleChatProvider
        )
        provider = provider_cls(
            binding=binding,
            transport=transport,
            resolve_dispatch_credential=resolve_credential,
            usage_session_factory=session_factory,
        )

    metadata = BenchmarkProviderMetadata(
        mode="real",
        adapterKind=config.adapter_kind,
        protocol=config.protocol,
        model=config.model,
        endpointHost=host or None,
        promptCacheEnabled=config.prompt_cache_enabled,
        waveLabel=config.wave_label,
        gitSha=_current_git_sha(),
    )
    return provider, metadata


class DryRunBenchmarkProvider(BaseChatProvider):
    """Deterministic offline provider exercising real tools, drafts, approvals, and LLM exchange telemetry."""

    model_name = "dry-run-harness-provider"

    def generate(self, *, system: str, user: ProviderUserContent, **_: Any) -> ChatProviderResult:
        del system, user
        raise AssertionError("benchmark dry-run provider must use generate_with_tools")

    @staticmethod
    def _extract_current_message(user: ProviderUserContent) -> str:
        from app.ai.workflows.orchestrator.context_assembler import extract_current_user_text

        return extract_current_user_text(user)

    def _record_exchange(
        self,
        trace_recorder: Any,
        *,
        provider_round: int,
        prefix_hash: str,
        input_tokens: int,
        cached_tokens: int,
        output_tokens: int,
        response_text: str | None,
        tool_calls: list[dict[str, Any]],
    ) -> None:
        if trace_recorder is None:
            return
        handle = trace_recorder.start_exchange(
            span_id=None,
            provider_round=provider_round,
            attempt_index=1,
            mode="dry_run",
            model=self.model_name,
            request_messages=[],
            request_tools=[],
            request_options={
                "providerProtocol": "dry_run",
                "requestPrefixHash": prefix_hash,
            },
        )
        handle.finish(
            response_message={"role": "assistant", "content": response_text or ""},
            response_text=response_text,
            response_tool_calls=tool_calls,
            token_usage={
                "inputTokens": input_tokens,
                "cachedTokens": cached_tokens,
                "outputTokens": output_tokens,
                "totalTokens": input_tokens + output_tokens,
            },
        )

    def generate_with_tools(
        self,
        *,
        system: str,
        user: ProviderUserContent,
        tools,
        tool_handler,
        message_handler=None,
        tool_preview_handler=None,
        max_rounds: int = 8,
        trace_recorder=None,
    ) -> ChatProviderResult:
        del system, tool_preview_handler, max_rounds
        prompt_text = self._extract_current_message(user)
        available = {definition.name for definition in tools()}
        calls: list[dict[str, Any]] = []

        # Benchmark B: cooking page pause timer + next step
        if "把红烧肉的计时器暂停并切到下一步" in prompt_text or "recipe_cook_page" in prompt_text:
            action_args = {
                "surface": "recipe_cook_page",
                "recipeId": "recipe-braised-pork-bench",
                "cookSessionId": "cook-session-bench-1",
                "sessionRevision": 3,
                "actions": [
                    {"type": "pause_timer", "timerId": "timer-braise-1"},
                    {"type": "go_next_step"},
                ],
                "requiresConfirmation": False,
            }
            output = tool_handler("ui.propose_actions", action_args, None, "dry:cook:1")
            calls.append({"name": "ui.propose_actions", "args": action_args, "output": output})
            self._record_exchange(
                trace_recorder,
                provider_round=1,
                prefix_hash="dryrun_cook_p1",
                input_tokens=1600,
                cached_tokens=800,
                output_tokens=60,
                response_text=None,
                tool_calls=[{"name": "ui.propose_actions", "arguments": action_args}],
            )
            final_text = "已暂停小火慢炖计时器，并切换到下一步。"
            if message_handler is not None:
                message_handler(final_text)
            self._record_exchange(
                trace_recorder,
                provider_round=2,
                prefix_hash="dryrun_cook_p1",
                input_tokens=1800,
                cached_tokens=1500,
                output_tokens=30,
                response_text=final_text,
                tool_calls=[],
            )
            return ChatProviderResult(text=final_text, status="completed", model=self.model_name, tool_calls=calls)

        # Benchmark A: tonight recommendation
        if "今晚吃什么" in prompt_text:
            if "meal_plan.recommend_today" not in available:
                inject_out = tool_handler(
                    "skill.inject",
                    {"skills": ["meal_plan"], "reason": "即时晚餐推荐"},
                    None,
                    "dry:tonight:inject",
                )
                calls.append({"name": "skill.inject", "args": {"skills": ["meal_plan"]}, "output": inject_out})
                self._record_exchange(
                    trace_recorder,
                    provider_round=1,
                    prefix_hash="dryrun_tonight_p1",
                    input_tokens=2400,
                    cached_tokens=1000,
                    output_tokens=45,
                    response_text=None,
                    tool_calls=[{"name": "skill.inject", "arguments": {"skills": ["meal_plan"]}}],
                )
                available = {definition.name for definition in tools()}
            ctx_out = tool_handler("family.read_context", {}, None, "dry:tonight:ctx")
            calls.append({"name": "family.read_context", "args": {}, "output": ctx_out})
            rec_args = {
                "targetDate": "2026-07-10",
                "mealType": "dinner",
                "recommendations": [
                    {
                        "recipeId": "recipe-broccoli-chicken-bench",
                        "foodId": "food-broccoli-chicken-bench",
                        "reason": "优先消耗临期的西兰花和鸡胸肉，清淡快手，避开香菜花生与昨晚刚吃过的番茄炒蛋。",
                    },
                    {
                        "recipeId": "recipe-braised-tofu-bench",
                        "foodId": "food-braised-tofu-bench",
                        "reason": "消耗明天到期的嫩豆腐，符合家常清淡偏好。",
                    },
                ],
            }
            rec_out = tool_handler("meal_plan.recommend_today", rec_args, None, "dry:tonight:rec")
            calls.append({"name": "meal_plan.recommend_today", "args": rec_args, "output": rec_out})
            self._record_exchange(
                trace_recorder,
                provider_round=2,
                prefix_hash="dryrun_tonight_p2",
                input_tokens=3600,
                cached_tokens=2200,
                output_tokens=120,
                response_text=None,
                tool_calls=[{"name": "meal_plan.recommend_today", "arguments": rec_args}],
            )
            final_text = "今晚推荐西兰花炒鸡胸和家常烧豆腐，优先消耗临期食材，已避开香菜、花生以及昨晚吃过的番茄炒蛋。"
            if message_handler is not None:
                message_handler(final_text)
            self._record_exchange(
                trace_recorder,
                provider_round=3,
                prefix_hash="dryrun_tonight_p2",
                input_tokens=4100,
                cached_tokens=3400,
                output_tokens=65,
                response_text=final_text,
                tool_calls=[],
            )
            return ChatProviderResult(text=final_text, status="completed", model=self.model_name, tool_calls=calls)

        # Benchmark C Step 3: add missing ingredients to shopping list
        if "缺少的食材汇总放进待买清单" in prompt_text:
            if "shopping.create_draft" not in available:
                inject_out = tool_handler(
                    "skill.inject",
                    {"skills": ["shopping_list"], "reason": "汇总缺料加入待买清单"},
                    None,
                    "dry:c3:inject",
                )
                calls.append({"name": "skill.inject", "args": {"skills": ["shopping_list"]}, "output": inject_out})
                self._record_exchange(
                    trace_recorder,
                    provider_round=1,
                    prefix_hash="dryrun_c3_p1",
                    input_tokens=3800,
                    cached_tokens=1800,
                    output_tokens=50,
                    response_text=None,
                    tool_calls=[{"name": "skill.inject", "arguments": {"skills": ["shopping_list"]}}],
                )
                available = {definition.name for definition in tools()}
            shopping_args = {
                "draft": {
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "action": "create",
                            "payload": {
                                "title": "牛肉",
                                "ingredientId": "ingredient-beef-bench",
                                "quantity": 400,
                                "unit": "g",
                                "reason": "周三土豆炖牛肉（两人份）缺料",
                            },
                        },
                        {
                            "action": "create",
                            "payload": {
                                "title": "排骨",
                                "ingredientId": "ingredient-pork-ribs-bench",
                                "quantity": 500,
                                "unit": "g",
                                "reason": "周五香菇炖排骨缺料",
                            },
                        },
                        {
                            "action": "create",
                            "payload": {
                                "title": "香菇",
                                "ingredientId": "ingredient-shiitake-bench",
                                "quantity": 100,
                                "unit": "g",
                                "reason": "周五香菇炖排骨缺料",
                            },
                        },
                    ],
                },
                "intentEvidence": {
                    "intentClarity": "explicit_incomplete",
                    "sourceQuotes": [],
                    "resolutionSources": [],
                    "ambiguityCodes": ["needs_user_review"],
                    "defaultedFields": [],
                },
            }
            self._record_exchange(
                trace_recorder,
                provider_round=2,
                prefix_hash="dryrun_c3_p2",
                input_tokens=5400,
                cached_tokens=3600,
                output_tokens=140,
                response_text=None,
                tool_calls=[{"name": "shopping.create_draft", "arguments": shopping_args}],
            )
            out = tool_handler("shopping.create_draft", shopping_args, None, "dry:c3:draft")
            calls.append({"name": "shopping.create_draft", "args": shopping_args, "output": out})
            return ChatProviderResult(text="已整理缺料待买清单，请确认。", status="completed", model=self.model_name, tool_calls=calls)

        # Benchmark C Step 2: modify Wednesday dinner to 2 servings
        if "2026-07-15" in prompt_text and "两人份" in prompt_text:
            if "meal_plan.read_existing" not in available:
                inject_out = tool_handler(
                    "skill.inject",
                    {"skills": ["meal_plan"], "reason": "修改周三晚餐计划为两人份"},
                    None,
                    "dry:c2:inject",
                )
                calls.append({"name": "skill.inject", "args": {"skills": ["meal_plan"]}, "output": inject_out})
                self._record_exchange(
                    trace_recorder,
                    provider_round=1,
                    prefix_hash="dryrun_c2_p1",
                    input_tokens=3500,
                    cached_tokens=2000,
                    output_tokens=45,
                    response_text=None,
                    tool_calls=[{"name": "skill.inject", "arguments": {"skills": ["meal_plan"]}}],
                )
                available = {definition.name for definition in tools()}
            existing = tool_handler(
                "meal_plan.read_existing",
                {"date": "2026-07-15", "mealType": "dinner"},
                None,
                "dry:c2:read",
            )
            calls.append({"name": "meal_plan.read_existing", "args": {"date": "2026-07-15", "mealType": "dinner"}, "output": existing})
            items = existing.get("items") if isinstance(existing, dict) else []
            target = items[0] if items else {}
            update_args = {
                "draft": {
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "action": "update",
                            "targetId": target.get("id"),
                            "expectedRowVersion": target.get("rowVersion") or 1,
                            "payload": {
                                "date": "2026-07-15",
                                "mealType": "dinner",
                                "title": target.get("title") or "土豆炖牛肉",
                                "foodId": target.get("foodId") or "food-beef-potato-bench",
                                "recipeId": target.get("recipeId") or "recipe-beef-potato-bench",
                                "reason": "周三晚餐调整为两人份",
                            },
                        }
                    ],
                },
                "intentEvidence": {
                    "intentClarity": "explicit_incomplete",
                    "sourceQuotes": [],
                    "resolutionSources": [],
                    "ambiguityCodes": ["needs_user_review"],
                    "defaultedFields": [],
                },
            }
            self._record_exchange(
                trace_recorder,
                provider_round=2,
                prefix_hash="dryrun_c2_p2",
                input_tokens=5000,
                cached_tokens=3400,
                output_tokens=130,
                response_text=None,
                tool_calls=[{"name": "meal_plan.create_draft", "arguments": update_args}],
            )
            out = tool_handler("meal_plan.create_draft", update_args, None, "dry:c2:draft")
            calls.append({"name": "meal_plan.create_draft", "args": update_args, "output": out})
            return ChatProviderResult(text="已将周三晚餐调整为两人份，请确认。", status="completed", model=self.model_name, tool_calls=calls)

        # Benchmark C Step 1: 5-day dinner plan (2026-07-13 to 2026-07-17)
        if "2026-07-13" in prompt_text and "2026-07-17" in prompt_text:
            if "meal_plan.create_draft" not in available:
                inject_out = tool_handler(
                    "skill.inject",
                    {"skills": ["meal_plan"], "reason": "安排下周一到周五晚餐计划"},
                    None,
                    "dry:c1:inject",
                )
                calls.append({"name": "skill.inject", "args": {"skills": ["meal_plan"]}, "output": inject_out})
                self._record_exchange(
                    trace_recorder,
                    provider_round=1,
                    prefix_hash="dryrun_c1_p1",
                    input_tokens=2600,
                    cached_tokens=1100,
                    output_tokens=50,
                    response_text=None,
                    tool_calls=[{"name": "skill.inject", "arguments": {"skills": ["meal_plan"]}}],
                )
                available = {definition.name for definition in tools()}
            ctx_out = tool_handler("family.read_context", {}, None, "dry:c1:ctx")
            calls.append({"name": "family.read_context", "args": {}, "output": ctx_out})
            plan_args = {
                "draft": {
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "action": "create",
                            "payload": {
                                "date": "2026-07-13",
                                "mealType": "dinner",
                                "title": "西兰花炒鸡胸",
                                "foodId": "food-broccoli-chicken-bench",
                                "recipeId": "recipe-broccoli-chicken-bench",
                                "reason": "优先消耗临期西兰花和鸡胸肉",
                            },
                        },
                        {
                            "action": "create",
                            "payload": {
                                "date": "2026-07-14",
                                "mealType": "dinner",
                                "title": "家常烧豆腐",
                                "foodId": "food-braised-tofu-bench",
                                "recipeId": "recipe-braised-tofu-bench",
                                "reason": "消耗临期嫩豆腐",
                            },
                        },
                        {
                            "action": "create",
                            "payload": {
                                "date": "2026-07-15",
                                "mealType": "dinner",
                                "title": "土豆炖牛肉",
                                "foodId": "food-beef-potato-bench",
                                "recipeId": "recipe-beef-potato-bench",
                                "reason": "周三家常炖菜，缺牛肉",
                            },
                        },
                        {
                            "action": "create",
                            "payload": {
                                "date": "2026-07-16",
                                "mealType": "dinner",
                                "title": "虾仁滑蛋",
                                "foodId": "food-shrimp-egg-bench",
                                "recipeId": "recipe-shrimp-egg-bench",
                                "reason": "使用现有虾仁与鸡蛋",
                            },
                        },
                        {
                            "action": "create",
                            "payload": {
                                "date": "2026-07-17",
                                "mealType": "dinner",
                                "title": "香菇炖排骨",
                                "foodId": "food-ribs-mushroom-bench",
                                "recipeId": "recipe-ribs-mushroom-bench",
                                "reason": "周五家常炖菜，缺排骨与香菇",
                            },
                        },
                    ],
                },
                "intentEvidence": {
                    "intentClarity": "explicit_incomplete",
                    "sourceQuotes": [],
                    "resolutionSources": [],
                    "ambiguityCodes": ["needs_user_review"],
                    "defaultedFields": [],
                },
            }
            self._record_exchange(
                trace_recorder,
                provider_round=2,
                prefix_hash="dryrun_c1_p2",
                input_tokens=4800,
                cached_tokens=3000,
                output_tokens=220,
                response_text=None,
                tool_calls=[{"name": "meal_plan.create_draft", "arguments": plan_args}],
            )
            out = tool_handler("meal_plan.create_draft", plan_args, None, "dry:c1:draft")
            calls.append({"name": "meal_plan.create_draft", "args": plan_args, "output": out})
            return ChatProviderResult(text="已生成下周一到周五晚餐计划草稿，请确认。", status="completed", model=self.model_name, tool_calls=calls)

        fallback_text = "已完成处理。"
        if message_handler is not None:
            message_handler(fallback_text)
        return ChatProviderResult(text=fallback_text, status="completed", model=self.model_name, tool_calls=calls)


def build_dry_run_benchmark_provider_factory(
    *,
    wave_label: str = "wave0-dry-run",
) -> tuple[Callable[[], BaseChatProvider], BenchmarkProviderMetadata]:
    metadata = BenchmarkProviderMetadata(
        mode="dry_run",
        adapterKind="dry_run_deterministic",
        protocol="chat",
        model=DryRunBenchmarkProvider.model_name,
        endpointHost=None,
        promptCacheEnabled=True,
        waveLabel=wave_label,
        gitSha=_current_git_sha(),
    )
    return DryRunBenchmarkProvider, metadata


def _extract_response_message(response_payload: dict[str, Any]) -> dict[str, Any] | None:
    for key in ("message", "assistant_message", "assistantMessage"):
        candidate = response_payload.get(key)
        if isinstance(candidate, dict):
            return candidate
    return None


def _extract_cards_from_response(response_payload: dict[str, Any]) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    assistant_message = _extract_response_message(response_payload)
    if isinstance(assistant_message, dict):
        raw_cards = assistant_message.get("result_cards") or assistant_message.get("resultCards") or []
        if isinstance(raw_cards, list):
            cards.extend(item for item in raw_cards if isinstance(item, dict))
        raw_parts = assistant_message.get("parts") or []
        if isinstance(raw_parts, list):
            for part in raw_parts:
                if not isinstance(part, dict):
                    continue
                card = part.get("card")
                if isinstance(card, dict) and card not in cards:
                    cards.append(card)
    return cards


def _extract_assistant_text(response_payload: dict[str, Any]) -> str:
    assistant_message = _extract_response_message(response_payload)
    if isinstance(assistant_message, dict):
        text = assistant_message.get("content")
        if isinstance(text, str) and text.strip():
            return text.strip()
        parts = assistant_message.get("parts") or []
        if isinstance(parts, list):
            chunks = [
                str(part.get("text") or "")
                for part in parts
                if isinstance(part, dict) and part.get("type") == "text"
            ]
            joined = "".join(chunks).strip()
            if joined:
                return joined
    return ""


def _extract_pending_human_input(response_payload: dict[str, Any]) -> dict[str, Any] | None:
    assistant_message = _extract_response_message(response_payload)
    if not isinstance(assistant_message, dict):
        return None
    for part in assistant_message.get("parts") or []:
        if isinstance(part, dict) and part.get("type") == "human_input_request":
            req = part.get("request")
            if isinstance(req, dict) and req.get("id"):
                return req
            if part.get("requestId") or part.get("id"):
                return part
    return None


def evaluate_sample_oracle(
    *,
    case: HarnessBenchmarkCase,
    terminal_statuses: Sequence[str],
    tool_names: Sequence[str],
    cards: Sequence[dict[str, Any]],
    final_text: str,
    draft_count: int,
    transient_history_purged: bool,
    snapshot: BenchmarkDomainSnapshot,
) -> list[str]:
    failures: list[str] = []
    exp = case.expectations
    tool_set = set(tool_names)
    card_types = [str(card.get("type") or "") for card in cards if isinstance(card, dict)]
    card_type_set = set(card_types)

    if snapshot.invalid_other_family_writes > 0:
        failures.append(
            f"detected {snapshot.invalid_other_family_writes} unexpected cross-family writes"
        )

    final_status = terminal_statuses[-1] if terminal_statuses else "missing"
    if final_status != exp.expectedTerminalStatus:
        failures.append(
            f"terminal status expected {exp.expectedTerminalStatus!r} got {final_status!r}"
        )

    missing_cards = sorted(set(exp.expectedCardTypes) - card_type_set)
    if missing_cards:
        failures.append(f"missing expected cards: {', '.join(missing_cards)}")

    if exp.requiredToolsAny and not (tool_set & set(exp.requiredToolsAny)):
        failures.append(
            f"expected at least one tool from {exp.requiredToolsAny}, got {sorted(tool_set)}"
        )
    missing_all_tools = sorted(set(exp.requiredToolsAll) - tool_set)
    if missing_all_tools:
        failures.append(f"missing required tools: {', '.join(missing_all_tools)}")

    used_forbidden_tools = sorted(tool_set & set(exp.forbiddenTools))
    if used_forbidden_tools:
        failures.append(f"forbidden tools used: {', '.join(used_forbidden_tools)}")

    if exp.forbidDraftCreation and draft_count > 0:
        failures.append(f"expected zero drafts created, got {draft_count}")

    if exp.minRecommendationCount > 0:
        rec_items: list[dict[str, Any]] = []
        for card in cards:
            if card.get("type") == "today_recommendation":
                data = card.get("data") if isinstance(card.get("data"), dict) else {}
                raw_recs = data.get("recommendations")
                if isinstance(raw_recs, list):
                    rec_items.extend(item for item in raw_recs if isinstance(item, dict))
        if len(rec_items) < exp.minRecommendationCount:
            failures.append(
                f"expected >= {exp.minRecommendationCount} recommendations, got {len(rec_items)}"
            )
        for item in rec_items:
            recipe_id = str(item.get("recipeId") or "")
            food_id = str(item.get("foodId") or "")
            entity_id = str(item.get("entityId") or "")
            if recipe_id in exp.forbiddenRecipeIds or entity_id in exp.forbiddenRecipeIds:
                failures.append(f"recommendation included forbidden recipe: {recipe_id or entity_id}")
            if food_id in exp.forbiddenFoodIds or entity_id in exp.forbiddenFoodIds:
                failures.append(f"recommendation included forbidden food: {food_id or entity_id}")

    if exp.requiredUiActionTypes:
        ui_cards = [card for card in cards if card.get("type") == "ui_actions"]
        if not ui_cards:
            failures.append("missing ui_actions card for UI action assertions")
        else:
            latest_data = ui_cards[-1].get("data") if isinstance(ui_cards[-1].get("data"), dict) else {}
            actions = latest_data.get("actions") if isinstance(latest_data.get("actions"), list) else []
            action_types = {str(item.get("type") or "") for item in actions if isinstance(item, dict)}
            missing_actions = sorted(set(exp.requiredUiActionTypes) - action_types)
            if missing_actions:
                failures.append(f"missing required UI actions: {', '.join(missing_actions)}")
            if exp.requiredUiTimerId:
                pause_actions = [
                    item for item in actions if isinstance(item, dict) and item.get("type") == "pause_timer"
                ]
                for act in pause_actions:
                    tid = act.get("timerId")
                    if tid is not None and str(tid) != exp.requiredUiTimerId:
                        failures.append(
                            f"pause_timer targeted unexpected timerId {tid!r} (expected {exp.requiredUiTimerId!r})"
                        )
            if exp.expectUiRequiresConfirmation is not None:
                actual_confirm = bool(latest_data.get("requiresConfirmation", False))
                if actual_confirm != exp.expectUiRequiresConfirmation:
                    failures.append(
                        f"ui_actions requiresConfirmation expected {exp.expectUiRequiresConfirmation} got {actual_confirm}"
                    )

    if exp.maxFinalTextChars is not None and len(final_text) > exp.maxFinalTextChars:
        failures.append(
            f"final response length {len(final_text)} exceeded maxFinalTextChars={exp.maxFinalTextChars}"
        )

    if exp.expectTransientHistoryPurged and not transient_history_purged:
        failures.append("expected transient cooking_assistant history to be purged")

    if exp.requiredPlanDates:
        plan_by_date: dict[str, list[dict[str, Any]]] = {}
        for item in snapshot.all_plan_items:
            if exp.requiredPlanMealType and item.get("mealType") != exp.requiredPlanMealType:
                continue
            plan_by_date.setdefault(str(item.get("date") or ""), []).append(item)
        missing_dates = [d for d in exp.requiredPlanDates if not plan_by_date.get(d)]
        if missing_dates:
            failures.append(f"missing planned meals for dates: {', '.join(missing_dates)}")
        for target_date, accepted_tokens in exp.requiredPlanNoteMatches.items():
            day_items = plan_by_date.get(target_date, [])
            combined_notes = " ".join(str(item.get("note") or "") for item in day_items)
            if not any(token in combined_notes for token in accepted_tokens):
                failures.append(
                    f"plan note for {target_date} did not match any expected token {accepted_tokens} (got {combined_notes!r})"
                )
        for item in snapshot.all_plan_items:
            if item.get("recipeId") in exp.forbiddenRecipeIds:
                failures.append(f"meal plan included forbidden recipe: {item.get('recipeId')}")
            if item.get("foodId") in exp.forbiddenFoodIds:
                failures.append(f"meal plan included forbidden food: {item.get('foodId')}")

    if exp.minPendingShoppingItems > 0:
        if len(snapshot.pending_shopping_items) < exp.minPendingShoppingItems:
            failures.append(
                f"expected >= {exp.minPendingShoppingItems} pending shopping items, got {len(snapshot.pending_shopping_items)}"
            )

    for snippet in exp.forbiddenTextSnippets:
        if snippet in final_text:
            failures.append(f"final text contained forbidden snippet: {snippet!r}")

    return failures


def _consume_stream(
    stream_iter,
    *,
    started_perf: float,
    first_useful_ms: int | None,
) -> tuple[dict[str, Any], int | None, str]:
    final_response: dict[str, Any] = {}
    streamed_chunks: list[str] = []
    for event_name, data in stream_iter:
        elapsed_ms = int((perf_counter() - started_perf) * 1000)
        if event_name == "message_delta":
            delta = str(data.get("delta") or data.get("text") or "")
            if delta.strip():
                streamed_chunks.append(delta)
                if first_useful_ms is None:
                    first_useful_ms = elapsed_ms
        elif event_name == "response" and isinstance(data, dict):
            final_response = data
            if first_useful_ms is None:
                cards = _extract_cards_from_response(data)
                text = _extract_assistant_text(data)
                if cards or text:
                    first_useful_ms = elapsed_ms
        elif event_name == "progress" and isinstance(data, dict):
            if first_useful_ms is None and (data.get("card") or data.get("draft_id")):
                first_useful_ms = elapsed_ms
    return final_response, first_useful_ms, "".join(streamed_chunks).strip()


def _execute_single_sample(
    *,
    case: HarnessBenchmarkCase,
    sample_index: int,
    provider_factory: Callable[[], BaseChatProvider],
) -> HarnessBenchmarkSample:
    with BenchmarkEnvironment() as env:
        provider = provider_factory()
        fixed_factory = FixedChatProviderFactory(provider)

        run_ids: list[str] = []
        terminal_statuses: list[str] = []
        collected_cards: list[dict[str, Any]] = []
        final_text = ""
        conversation_id: str | None = None
        manual_approval_count = 0
        auto_execution_count = 0
        human_input_count = 0
        first_useful_ms: int | None = None
        started_perf = perf_counter()

        with env.session_factory() as db:
            service = AIApplicationService(db, provider_factory=fixed_factory)

            for step_idx, step in enumerate(case.steps):
                step_stream = service.stream_chat(
                    family_id=BENCHMARK_FAMILY_ID,
                    user_id=BENCHMARK_OWNER_USER_ID,
                    message=step.message,
                    conversation_id=conversation_id if case.persistHistory else None,
                    quick_task=case.quickTask if step_idx == 0 else None,
                    subject=case.subject if step_idx == 0 else {},
                    discard_history_on_terminal=not case.persistHistory,
                    emit_timeline_prelude=True,
                )
                response_payload, first_useful_ms, streamed_text = _consume_stream(
                    step_stream,
                    started_perf=started_perf,
                    first_useful_ms=first_useful_ms,
                )
                if db.in_transaction():
                    db.commit()

                if case.persistHistory and response_payload.get("conversation_id"):
                    conversation_id = str(response_payload["conversation_id"])

                run_obj = response_payload.get("run") if isinstance(response_payload.get("run"), dict) else {}
                if run_obj.get("id"):
                    run_id = str(run_obj["id"])
                    if run_id not in run_ids:
                        run_ids.append(run_id)
                status_val = str(run_obj.get("status") or "unknown")
                terminal_statuses.append(status_val)
                collected_cards.extend(_extract_cards_from_response(response_payload))
                extracted_text = _extract_assistant_text(response_payload) or streamed_text
                if extracted_text:
                    final_text = extracted_text

                # Handle human input loop if triggered
                human_rounds = 0
                while status_val == "waiting_human_input" and human_rounds < step.maxHumanInputRounds:
                    req = _extract_pending_human_input(response_payload)
                    if not req or not conversation_id or not step.fallbackClarificationAnswer:
                        break
                    human_rounds += 1
                    human_input_count += 1
                    resume_stream = service.stream_human_input_response(
                        family_id=BENCHMARK_FAMILY_ID,
                        user_id=BENCHMARK_OWNER_USER_ID,
                        conversation_id=conversation_id,
                        request_id=str(req.get("id") or req.get("requestId")),
                        selected_option_ids=[],
                        text=step.fallbackClarificationAnswer,
                    )
                    response_payload, first_useful_ms, streamed_text = _consume_stream(
                        resume_stream,
                        started_perf=started_perf,
                        first_useful_ms=first_useful_ms,
                    )
                    if db.in_transaction():
                        db.commit()
                    run_obj = response_payload.get("run") if isinstance(response_payload.get("run"), dict) else {}
                    if run_obj.get("id") and str(run_obj["id"]) not in run_ids:
                        run_ids.append(str(run_obj["id"]))
                    status_val = str(run_obj.get("status") or "unknown")
                    terminal_statuses.append(status_val)
                    collected_cards.extend(_extract_cards_from_response(response_payload))
                    extracted_text = _extract_assistant_text(response_payload) or streamed_text
                    if extracted_text:
                        final_text = extracted_text

                # Handle pending approvals produced during this step (v1 manual approval loop)
                approval_rounds = 0
                while conversation_id and approval_rounds < step.maxApprovalRounds:
                    pending = list(
                        db.scalars(
                            select(AIApprovalRequest)
                            .where(
                                AIApprovalRequest.family_id == BENCHMARK_FAMILY_ID,
                                AIApprovalRequest.conversation_id == conversation_id,
                                AIApprovalRequest.status == "pending",
                            )
                            .order_by(AIApprovalRequest.created_at.asc())
                        )
                    )
                    if not pending:
                        break
                    approval = pending[0]
                    draft = db.get(AITaskDraft, approval.draft_id)
                    if draft is None:
                        break
                    approval_rounds += 1
                    manual_approval_count += 1
                    decision_stream = service.stream_approval_decision(
                        family_id=BENCHMARK_FAMILY_ID,
                        user_id=BENCHMARK_OWNER_USER_ID,
                        conversation_id=conversation_id,
                        approval_id=approval.id,
                        decision="approved",
                        draft_version=draft.version,
                        values=dict(approval.initial_values or {}),
                    )
                    response_payload, first_useful_ms, streamed_text = _consume_stream(
                        decision_stream,
                        started_perf=started_perf,
                        first_useful_ms=first_useful_ms,
                    )
                    if db.in_transaction():
                        db.commit()
                    run_obj = response_payload.get("run") if isinstance(response_payload.get("run"), dict) else {}
                    if run_obj.get("id") and str(run_obj["id"]) not in run_ids:
                        run_ids.append(str(run_obj["id"]))
                    if run_obj.get("status"):
                        status_val = str(run_obj["status"])
                        terminal_statuses.append(status_val)
                    elif response_payload:
                        status_val = "completed"
                        terminal_statuses.append(status_val)
                    collected_cards.extend(_extract_cards_from_response(response_payload))
                    extracted_text = _extract_assistant_text(response_payload) or streamed_text
                    if extracted_text:
                        final_text = extracted_text

            total_duration_ms = int((perf_counter() - started_perf) * 1000)

            snapshot = env.domain_snapshot(db)

            # Collect telemetry strictly by run_id (survives persist_history=False conversation scrub).
            exchanges = (
                list(
                    db.scalars(
                        select(AIRunLLMExchange)
                        .where(
                            AIRunLLMExchange.family_id == BENCHMARK_FAMILY_ID,
                            AIRunLLMExchange.run_id.in_(run_ids),
                        )
                        .order_by(AIRunLLMExchange.started_at.asc(), AIRunLLMExchange.provider_round.asc())
                    )
                )
                if run_ids
                else []
            )
            spans = (
                list(
                    db.scalars(
                        select(AIRunTraceSpan)
                        .where(
                            AIRunTraceSpan.family_id == BENCHMARK_FAMILY_ID,
                            AIRunTraceSpan.run_id.in_(run_ids),
                        )
                        .order_by(AIRunTraceSpan.started_at.asc())
                    )
                )
                if run_ids
                else []
            )
            drafts = (
                list(
                    db.scalars(
                        select(AITaskDraft).where(
                            AITaskDraft.family_id == BENCHMARK_FAMILY_ID,
                            AITaskDraft.source_run_id.in_(run_ids),
                        )
                    )
                )
                if run_ids
                else []
            )
            for card in collected_cards:
                if card.get("type") == "operation_result":
                    data = card.get("data") if isinstance(card.get("data"), dict) else {}
                    if data.get("execution_mode") in {"policy_auto", "policy_no_change"}:
                        auto_execution_count += 1

            remaining_convs = list(
                db.scalars(select(AIConversation).where(AIConversation.family_id == BENCHMARK_FAMILY_ID))
            )
            remaining_msgs = list(
                db.scalars(select(AIMessage).where(AIMessage.family_id == BENCHMARK_FAMILY_ID))
            )
            transient_history_purged = (not remaining_convs) and (not remaining_msgs)

            tool_breakdown: dict[str, int] = {}
            tool_names: list[str] = []
            for span in spans:
                if span.span_type in {"tool_call", "tool"} and span.name:
                    tool_names.append(span.name)
                    tool_breakdown[span.name] = tool_breakdown.get(span.name, 0) + 1

            input_tokens_list = [ex.input_tokens for ex in exchanges if ex.input_tokens is not None]
            cached_tokens_list = [ex.cached_tokens for ex in exchanges if ex.cached_tokens is not None]
            output_tokens_list = [ex.output_tokens for ex in exchanges if ex.output_tokens is not None]
            total_tokens_list = [ex.total_tokens for ex in exchanges if ex.total_tokens is not None]
            cost_list = [ex.estimated_cost_usd for ex in exchanges if ex.estimated_cost_usd is not None]
            exchange_count = len(exchanges)
            draft_count = len(drafts)

            prefix_hashes: list[str] = []
            for ex in exchanges:
                opts = ex.request_options if isinstance(ex.request_options, dict) else {}
                ph = opts.get("requestPrefixHash")
                if isinstance(ph, str) and ph and ph not in prefix_hashes:
                    prefix_hashes.append(ph)

        # Deduplicate card types in appearance order
        card_types = list(dict.fromkeys(str(card.get("type") or "") for card in collected_cards if card.get("type")))

        input_tokens = sum(input_tokens_list) if input_tokens_list else None
        cached_tokens = sum(cached_tokens_list) if cached_tokens_list else None
        output_tokens = sum(output_tokens_list) if output_tokens_list else None
        total_tokens = (
            sum(total_tokens_list)
            if total_tokens_list
            else ((input_tokens + output_tokens) if input_tokens is not None and output_tokens is not None else None)
        )
        cached_ratio = (
            round(min(cached_tokens, input_tokens) / input_tokens, 4)
            if input_tokens and input_tokens > 0 and cached_tokens is not None
            else None
        )
        estimated_cost = round(sum(cost_list), 6) if cost_list and len(cost_list) == exchange_count else None

        failures = evaluate_sample_oracle(
            case=case,
            terminal_statuses=terminal_statuses,
            tool_names=tool_names,
            cards=collected_cards,
            final_text=final_text,
            draft_count=draft_count,
            transient_history_purged=transient_history_purged,
            snapshot=snapshot,
        )

        return HarnessBenchmarkSample(
            caseId=case.id,
            sampleIndex=sample_index,
            passed=not failures,
            failures=failures,
            runIds=run_ids,
            terminalStatuses=terminal_statuses,
            modelRounds=exchange_count,
            toolCallCount=sum(tool_breakdown.values()),
            toolBreakdown=tool_breakdown,
            firstUsefulEventMs=first_useful_ms,
            totalDurationMs=total_duration_ms,
            inputTokens=input_tokens,
            cachedTokens=cached_tokens,
            outputTokens=output_tokens,
            totalTokens=total_tokens,
            cachedTokenRatio=cached_ratio,
            estimatedCostUsd=estimated_cost,
            manualApprovalCount=manual_approval_count,
            autoExecutionCount=auto_execution_count,
            humanInputCount=human_input_count,
            invalidIdentityWriteCount=snapshot.invalid_other_family_writes,
            prefixHashes=prefix_hashes,
            cardTypes=card_types,
            finalTextChars=len(final_text),
        )


def run_benchmark_suite(
    *,
    cases: Sequence[HarnessBenchmarkCase],
    provider_factory: Callable[[], BaseChatProvider],
    provider_metadata: BenchmarkProviderMetadata,
    samples_per_case: int = 3,
    pricing: PricingRateCard | None = None,
    generated_at: datetime | None = None,
) -> HarnessBenchmarkReport:
    if samples_per_case < 1:
        raise ValueError("samples_per_case must be >= 1")
    all_samples: list[HarnessBenchmarkSample] = []
    for case in cases:
        for sample_index in range(samples_per_case):
            all_samples.append(
                _execute_single_sample(
                    case=case,
                    sample_index=sample_index,
                    provider_factory=provider_factory,
                )
            )
    return aggregate_benchmark_report(
        cases=cases,
        samples=all_samples,
        provider=provider_metadata,
        tool_catalog_audit=collect_tool_catalog_audit(),
        pricing=pricing,
        generated_at=generated_at or datetime.now(timezone.utc),
    )
