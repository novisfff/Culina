# PR-H1-03 Implementation Plan: Stateless `SingleTurnModelProvider`, `ModelCapabilities`, DashScope Transport Unification & Optional `llm:fast` Routing

> **For agentic workers:** Execute every task in strict TDD order inside worktree `/Users/zyf/IdeaProjects/Culina/.worktrees/ai-harness-v2` on branch `feature/pr-h1-03-single-turn-provider-and-transport`. Keep all 8 safety invariants from Spec §1.3 intact (especially zero write tools, family isolation, and never auto-resending already-dispatched billable LLM calls).

**Goal:** Deliver `PR-H1-03` from [2026-12-02-culina-agent-harness-v2-design.md](../specs/2026-12-02-culina-agent-harness-v2-design.md) (§4.2, §4.3, §11):
1. Introduce stateless single-step `SingleTurnModelProvider` + `ModelCapabilities` (`openai_chat`, `openai_responses`, `dashscope_chat`, plus reserved `anthropic_messages` / `gemini_native` literals):
   - Remove hardcoded `temperature=0` (and `temperature=0.5`) whenever `not capabilities.supports_temperature` or `capabilities.reasoning_mode != "none"`.
   - Preserve and roundtrip protocol-native `reasoning_items` (OpenAI Responses `type=="reasoning"` items with `id`/`summary`/`encrypted_content`; Chat Completions `reasoning_content` for DeepSeek-R1/Qwen3 thinking) on same-protocol subsequent steps, and automatically strip foreign/cross-protocol reasoning items.
   - Support `ModelCapabilities.supports_strict_tools` with `strict` parameter support in tool formatting (`tooling.py`).
   - Emit standardized stream events (`reasoning_delta`, `text_delta`, `tool_call_preview`, `turn_completed`).
2. Extract ONE shared protocol-agnostic outer loop (`run_single_turn_tool_loop` in `tool_loop.py`) driving `SingleTurnModelProvider.stream_turn(...)` for legacy `BaseChatProvider.generate_with_tools(...)`, deleting duplicated `for _round` loops and duplicated stream parsers from `openai_chat.py` and `openai_responses.py`.
3. Unify `DashScopeChatProvider` onto `ProviderTransport` / `DeferredBindingTransport` with `/api/v1` → `/compatible-mode/v1` endpoint path mapping (preserving authorized scheme/host/port, DNS/IP pinning, TLS, proxy, cancellation, and response size limit), and delete `import openai` + raw `openai.OpenAI(...)` bypass.
4. Delete legacy `api_base`, `api_key`, `timeout_seconds`, `self.openai_client`, `self.client`, and zombie `STREAM_TOOL_CALL_RETRY_COUNT` retry branches from `openai_chat.py` & `openai_responses.py`; migrate affected legacy tests onto `ProviderTransport` test doubles.
5. Add backend optional `llm:fast` resolver fallback (`FamilyModelConfigurationResolver.resolve_llm_tier`, `FamilyChatProviderSelection.fast` / `provider_for_tier("fast")` / `binding_for_tier("fast")`), routing `recipe_cook_page` runs to `"fast"` (automatically falling back to `"primary"` when `llm:fast` is not configured, with zero DB migrations).

**Tech Stack:** Python 3.12, SQLAlchemy 2, pytest, `ProviderTransport` / `DeferredBindingTransport`.

---

## Mandatory Deletion Checklist (Spec §11)

- [ ] Delete `import openai` and raw `openai.OpenAI(...)` client bypass in `backend/app/ai/runtime/dashscope_chat.py`.
- [ ] Delete legacy `api_base`, `api_key`, `timeout_seconds` init parameters and `self.openai_client` / `self.client` SDK fallback paths in `backend/app/ai/runtime/openai_chat.py` and `backend/app/ai/runtime/openai_responses.py`.
- [ ] Delete duplicated `for _round` loops, duplicated SSE/chunk parsers, and dead `STREAM_TOOL_CALL_RETRY_COUNT` retry loop from `backend/app/ai/runtime/openai_chat.py` and `backend/app/ai/runtime/openai_responses.py`.

---

## File Map

### New Files
- `backend/app/ai/runtime/single_turn.py` — `ProviderProtocol`, `ReasoningMode`, `ModelCapabilities`, `infer_model_capabilities`, `SingleTurnToolCall`, `SingleTurnResult`, `ModelStreamEvent`, `SingleTurnRequest`, `filter_reasoning_items_for_protocol`, `SingleTurnModelProvider`, `OpenAIChatSingleTurnProvider`, `DashScopeChatSingleTurnProvider`, `OpenAIResponsesSingleTurnProvider`.
- `backend/tests/ai_runtime/test_single_turn_provider.py` — Comprehensive TDD suite covering `ModelCapabilities` inference, temperature omission on reasoning models (`o3`, `gpt-5`, `deepseek-reasoner`, `qwq`, Qwen3 `enable_thinking`), protocol-native reasoning item preservation/roundtrip & cross-protocol stripping, `supports_strict_tools` + `strict_tools` gating, `tool_call_preview` / `reasoning_delta` / `text_delta` / `turn_completed` events, DashScope `ProviderTransport` URL mapping & live streaming/cancellation, legacy kwarg removal, and `llm:fast` resolver/factory/`recipe_cook_page` routing.

### Modified Production Files
- `backend/app/ai/runtime/family_transport.py` — Add `dashscope_compatible_endpoint_url(...)` and optional `endpoint_url_builder` hook on `DeferredBindingTransport`.
- `backend/app/ai/runtime/tooling.py` — Support `strict: bool = False` in `chat_tool_definition_to_model_tool` and `responses_tool_definition_to_model_tool`.
- `backend/app/ai/runtime/execution_guard.py` — Guard `"stream_turn"` alongside `"stream_generate"`, `"generate"`, `"generate_with_tools"`.
- `backend/app/ai/runtime/tool_loop.py` — Add shared `run_single_turn_tool_loop(...)` driving `SingleTurnModelProvider.stream_turn(...)` with canonical messages and reasoning-item preservation across steps.
- `backend/app/ai/runtime/openai_chat.py` — Slim to thin `BaseChatProvider` facade delegating to `OpenAIChatSingleTurnProvider` + `run_single_turn_tool_loop`; remove `api_base`/`api_key`/`timeout_seconds`/`openai_client`/duplicate loop/zombie retries.
- `backend/app/ai/runtime/openai_responses.py` — Slim to thin `BaseChatProvider` facade delegating to `OpenAIResponsesSingleTurnProvider` + `run_single_turn_tool_loop`; remove `api_base`/`api_key`/`timeout_seconds`/`client`/duplicate loop.
- `backend/app/ai/runtime/dashscope_chat.py` — Rebuild on `DashScopeChatSingleTurnProvider` + `ProviderTransport`; delete `import openai` and raw `openai.OpenAI(...)`.
- `backend/app/ai/runtime/provider.py` & `backend/app/ai/runtime/__init__.py` — Export `ModelCapabilities`, `ModelStreamEvent`, `SingleTurnModelProvider`, `SingleTurnRequest`, `SingleTurnResult`, `SingleTurnToolCall`, `infer_model_capabilities`, and concrete single-turn providers.
- `backend/app/services/family_model_settings/resolver.py` — Add `LLMTier = Literal["primary", "fast"]` and `FamilyModelConfigurationResolver.resolve_llm_tier(...)`.
- `backend/app/ai/runtime/factory.py` — Resolve optional `llm:fast` alongside `primary`/`fallback`, expose `fast`/`fast_binding`/`provider_for_tier`/`binding_for_tier` on `FamilyChatProviderSelection`, support `fast_provider` on `FixedChatProviderFactory`, and pass `transport=transport` to `DashScopeChatProvider`.
- `backend/app/ai/workflows/runner.py` & `backend/app/ai/workflows/runner_support/user_message_preparer.py` — Route `recipe_cook_page` runs to `"fast"` tier via `selection.provider_for_tier(tier)` (falling back to `"primary"` when unconfigured).
- `backend/app/ai/evals/benchmark_runner.py` — Pass `ProviderTransport` to `DashScopeChatProvider` and normalize endpoint URL via `parse_and_normalize_provider_url`.

### Updated Test Files
- `backend/tests/ai_runtime/test_dashscope_chat.py` — Migrate from `monkeypatch(openai.OpenAI)` to `ProviderTransport` + verify `/api/v1` → `/compatible-mode/v1` URL mapping, Authorization header, inline vision payload, and real streaming/cancellation via `gated_server`.
- `backend/tests/ai_infra/test_foundation.py` — Replace legacy `provider.openai_client` / `provider.client` injection with `ProviderTransport` test doubles; update the 4 obsolete auto-retry tests to assert Spec §1.3 Invariant #7 (zero automatic replay of sent billable requests).
- `backend/tests/ai_infra/test_ai_observability.py` — Remove legacy `api_base=`/`api_key=`/`openai_client`/`client` injection and migrate to `ProviderTransport` test doubles.
- `backend/tests/model_usage/test_simple_mode.py` — Remove legacy `api_key=` arg and private `_send_*_request` monkeypatches; drive via fake `ProviderTransport`.
- `backend/tests/ai_infra/test_family_llm_streaming.py` — Add `dashscope` protocol coverage alongside `chat` and `responses` for real streaming delta delivery, EOF non-replay, and idle-stream cancellation.

---

## Execution Tasks

### Task 1: Write Failing Unit Tests First (TDD Red)
1. Create `backend/tests/ai_runtime/test_single_turn_provider.py` testing:
   - `ModelCapabilities` exact schema & `infer_model_capabilities` for:
     - `gpt-4o` (`openai_chat`): `supports_temperature=True`, `supports_strict_tools=True`, `reasoning_mode="none"`.
     - `o3-mini` / `gpt-5` (`openai_responses`): `supports_temperature=False`, `supports_strict_tools=True`, `reasoning_mode="openai_reasoning_effort"`.
     - `deepseek-reasoner` / `qwq-32b` (`openai_chat` / `dashscope_chat`): `supports_temperature=False`, `reasoning_mode="chat_reasoning_content"`.
     - `qwen3-max` with `options={"enable_thinking": True}` (`dashscope_chat`): `supports_temperature=False`, `reasoning_mode="chat_reasoning_content"`.
     - Explicit `binding.options` overrides (`supports_temperature`, `supports_strict_tools`, `reasoning_mode`, `max_context_tokens`, `max_output_tokens`).
   - Temperature omission on reasoning models (`stream_turn` & `generate_with_tools` never send `"temperature"` in JSON body for `o3`/`gpt-5`/`deepseek-reasoner`/thinking Qwen3; non-reasoning models do).
   - Interleaved thinking preservation & cross-protocol stripping:
     - OpenAI Responses `type=="reasoning"` item (with `id`, `summary`, `encrypted_content`) captured in `SingleTurnResult.reasoning_items`, roundtripped verbatim BEFORE `function_call` in step 2, and stripped if passed to `openai_chat` / `dashscope_chat`.
     - Chat Completions / DashScope `delta.reasoning_content` emitted as `reasoning_delta`, captured in `SingleTurnResult.reasoning_items`, roundtripped as `assistant.reasoning_content` in same-protocol step 2, and stripped if passed to `openai_responses` or across `openai_chat` ↔ `dashscope_chat`.
   - `supports_strict_tools`:
     - When `strict_tools=True` and `capabilities.supports_strict_tools=True`, emitted tools have `strict: True` (`function.strict` in chat, top-level `strict` in responses).
     - When `strict_tools=True` and `capabilities.supports_strict_tools=False`, emitted tools safely degrade to non-strict (`strict` omitted in chat, `False` in responses).
   - Standardized stream events (`reasoning_delta`, `text_delta`, `tool_call_preview`, `turn_completed`) for Chat, DashScope, and Responses.
   - `DashScopeChatProvider` transport unification:
     - Zero `openai` import in `dashscope_chat.py`.
     - `/api/v1` → `/compatible-mode/v1/chat/completions`, `/compatible-mode/v1` stays `/compatible-mode/v1/chat/completions`, local `/v1` stays `/v1/chat/completions`.
     - Raises `ValueError("family_model_llm_transport_required")` if `binding` given without `transport` or `resolve_dispatch_credential`.
   - Legacy compat args (`api_base`, `api_key`, `timeout_seconds`) rejected with `TypeError`, and no `openai_client` / `client` attributes on providers.
   - `llm:fast` resolver fallback & `recipe_cook_page` routing:
     - `resolver.resolve_llm_tier(family_id, tier="fast")` returns `llm:fast` when enabled, and falls back to `llm:primary` when absent or disabled.
     - `FamilyChatProviderFactory` populates `selection.fast` when configured (`None` otherwise), `selection.provider_for_tier("fast")` returns `fast` or `primary`.
     - `WorkspaceGraphRunner._bind_provider_for_run` + `UserMessagePreparer` route `recipe_cook_page` runs to `"fast"` and normal workspace runs to `"primary"`.
2. Run pytest on `tests/ai_runtime/test_single_turn_provider.py` and confirm tests fail before implementation.

### Task 2: Transport URL Mapping, Tooling `strict`, and Execution Guard
1. Update `backend/app/ai/runtime/family_transport.py`:
   - Add `dashscope_compatible_endpoint_url(binding, suffix)`.
   - Add optional `endpoint_url_builder: Callable[[ResolvedCapabilityBinding, str], str] = binding_endpoint_url` on `DeferredBindingTransport` and use it in `request_json` and `_stream_json`.
2. Update `backend/app/ai/runtime/tooling.py`:
   - Add `strict: bool = False` keyword parameter to `chat_tool_definition_to_model_tool` and `responses_tool_definition_to_model_tool`.
3. Update `backend/app/ai/runtime/execution_guard.py`:
   - Guard `"stream_turn"` with generator ContextVar preservation identical to `"stream_generate"`.

### Task 3: Implement `single_turn.py` and Shared `tool_loop.py`
1. Create `backend/app/ai/runtime/single_turn.py` implementing:
   - `ModelCapabilities` + `infer_model_capabilities`
   - `SingleTurnToolCall`, `SingleTurnResult`, `ModelStreamEvent`, `SingleTurnRequest`
   - `filter_reasoning_items_for_protocol`, `canonical_messages_from_prompt`
   - `SingleTurnModelProvider` (dispatch guard, unsupported-param fallback, trace exchange recording, simple usage recording)
   - `OpenAIChatSingleTurnProvider`, `DashScopeChatSingleTurnProvider`, `OpenAIResponsesSingleTurnProvider`
2. Extend `backend/app/ai/runtime/tool_loop.py` with `run_single_turn_tool_loop(...)`.

### Task 4: Refactor `openai_chat.py`, `openai_responses.py`, `dashscope_chat.py`, `provider.py`, `__init__.py`
1. Rebuild `OpenAICompatibleChatProvider`, `OpenAIResponsesChatProvider`, and `DashScopeChatProvider` as thin facades over their `SingleTurnModelProvider` + `run_single_turn_tool_loop`.
2. Delete `api_base`, `api_key`, `timeout_seconds`, `openai_client`, `client`, `STREAM_TOOL_CALL_RETRY_COUNT`, and `dashscope_chat.py`'s `import openai` / `openai.OpenAI(...)`.
3. Export new single-turn APIs in `provider.py` and `__init__.py`.

### Task 5: Backend Optional `llm:fast` Resolver, Factory & `recipe_cook_page` Routing
1. Add `resolve_llm_tier(...)` to `FamilyModelConfigurationResolver` (`resolver.py`).
2. Extend `FamilyChatProviderSelection`, `FixedChatProviderFactory`, `FamilyChatProviderFactory` (`factory.py`) with optional `llm:fast` support and pass `transport` to `DashScopeChatProvider`.
3. Wire `UserMessagePreparer` and `WorkspaceGraphRunner._bind_provider_for_run` to select `"fast"` tier for `recipe_cook_page` runs (and `"primary"` otherwise).
4. Update `benchmark_runner.py` to pass `ProviderTransport` to `DashScopeChatProvider`.

### Task 6: Migrate Legacy Tests & Verify Everything Green
1. Update `tests/ai_runtime/test_dashscope_chat.py`, `tests/ai_infra/test_foundation.py`, `tests/ai_infra/test_ai_observability.py`, `tests/model_usage/test_simple_mode.py`, and `tests/ai_infra/test_family_llm_streaming.py`.
2. Run full verification gates:
   - `tests/ai_runtime/`
   - `tests/family_model_settings/`
   - `tests/model_usage/test_simple_mode.py`
   - `scripts/run_ci_test_group.py ai`
   - `tests/ai_evals/` + `scripts/check_ai_skill_eval_report.py`
   - `scripts/run_ai_harness_benchmark.py run --mode dry-run`
   - `python -m compileall -q app tests`
   - `git diff --check`
