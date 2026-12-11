from __future__ import annotations

import json

from app.services.family_model_settings.transport import ProviderResponse
from app.services.model_usage.subjects import ensure_user_subject
from tests.family_model_settings._support import FamilyModelApiContext, family_model_api  # noqa: F401


def _chat_tool_ok(
    *,
    reasoning_content: str | None = None,
    content: str | None = None,
    reasoning_tokens: int = 0,
) -> ProviderResponse:
    message: dict[str, object] = {
        "role": "assistant",
        "content": content,
        "tool_calls": [
            {
                "id": "call-1",
                "type": "function",
                "function": {
                    "name": "capability_check",
                    "arguments": json.dumps({"ok": True}),
                },
            }
        ],
    }
    if reasoning_content is not None:
        message["reasoning_content"] = reasoning_content
    body: dict[str, object] = {
        "id": "chat-ok",
        "choices": [{"index": 0, "message": message}],
    }
    if reasoning_tokens > 0:
        body["usage"] = {
            "prompt_tokens": 10,
            "completion_tokens": 12,
            "completion_tokens_details": {"reasoning_tokens": reasoning_tokens},
        }
    return ProviderResponse(200, {"content-type": "application/json"}, json.dumps(body).encode("utf-8"))


def _responses_tool_ok(*, summary_text: str | None = None) -> ProviderResponse:
    output: list[dict[str, object]] = []
    if summary_text:
        output.append(
            {
                "type": "reasoning",
                "id": "rs-1",
                "summary": [{"type": "summary_text", "text": summary_text}],
            }
        )
    output.append(
        {
            "type": "function_call",
            "id": "fc-1",
            "call_id": "call-1",
            "name": "capability_check",
            "arguments": json.dumps({"ok": True}),
        }
    )
    return ProviderResponse(
        200,
        {"content-type": "application/json"},
        json.dumps({"id": "resp-ok", "status": "completed", "output": output}).encode("utf-8"),
    )


def _http_400(message: str) -> ProviderResponse:
    return ProviderResponse(
        400,
        {"content-type": "application/json"},
        json.dumps({"error": {"type": "invalid_request_error", "message": message}}).encode("utf-8"),
    )


def _save_llm_draft(
    context: FamilyModelApiContext,
    *,
    profile_id: str,
    model: str,
    runtime_protocol: str = "chat_completions",
    supports_reasoning_effort: bool = True,
    fast_binding: dict[str, object] | None = None,
    base_version: int = 0,
    key: str = "reasoning-draft-1",
) -> int:
    bindings: list[dict[str, object]] = [
        {
            "capability": "llm",
            "variant_key": "primary",
            "enabled": True,
            "provider_profile_id": profile_id,
            "requested_model": model,
            "max_output_tokens": 256,
            "runtime_protocol": runtime_protocol,
            "supports_reasoning_effort": supports_reasoning_effort,
        }
    ]
    if fast_binding is not None:
        bindings.append(fast_binding)
    resp = context.client.put(
        "/api/family/model-settings/draft",
        json={
            "bindings": bindings,
            "price_rates": [],
            "change_note": "配置思考模型",
            "base_draft_version_number": base_version,
            "idempotency_key": key,
        },
    )
    assert resp.status_code == 200, resp.text
    with context.session_factory() as db:
        ensure_user_subject(db, family_id="family-a", user_id="owner-a")
        db.commit()
    return int(resp.json()["draft_version_number"])


def test_standard_model_probe_detects_none_medium_high_and_persists_profile(
    family_model_api: FamilyModelApiContext,
) -> None:
    profile = family_model_api.create_profile(idempotency_key="probe-std-profile")
    draft_ver = _save_llm_draft(family_model_api, profile_id=profile["id"], model="gpt-6-astra")

    # Before probing, member status must NOT expose thinking tiers yet.
    family_model_api.use_member()
    before_status = family_model_api.client.get("/api/ai/status").json()
    assert before_status["available_thinking_tiers"] == []
    assert before_status["supports_reasoning_preview"] is False

    family_model_api.use_owner()
    family_model_api.transport.responses.extend(
        [
            _chat_tool_ok(reasoning_content="先确认工具参数"),
            _chat_tool_ok(),
        ]
    )
    tested = family_model_api.client.post(
        "/api/family/model-settings/capabilities/llm/test",
        json={
            "variant_key": "primary",
            "confirm_billable": True,
            "base_draft_version_number": draft_ver,
            "idempotency_key": "probe-std-test-1",
        },
    )
    assert tested.status_code == 200, tested.text
    data = tested.json()
    assert data["status"] == "succeeded"
    detected = data["detected_reasoning_profile"]
    assert detected is not None
    assert detected["supported"] is True
    assert detected["protocol_flavor"] == "reasoning_effort"
    assert detected["fast_effort"] == "none"
    assert detected["standard_effort"] == "medium"
    assert detected["deep_effort"] == "high"
    assert detected["returns_reasoning_text"] is True
    assert data["updated_draft_version_number"] == draft_ver + 1

    # Verify probe payloads used max_completion_tokens for gpt-6 and tested medium + none.
    assert family_model_api.transport.calls[0][3]["reasoning_effort"] == "medium"
    assert "max_completion_tokens" in family_model_api.transport.calls[0][3]
    assert family_model_api.transport.calls[1][3]["reasoning_effort"] == "none"

    # Member status now exposes all 3 tiers cleanly with zero model/provider leak.
    family_model_api.use_member()
    after_status = family_model_api.client.get("/api/ai/status").json()
    assert after_status["available_thinking_tiers"] == ["fast", "standard", "deep"]
    assert after_status["default_thinking_tier"] == "standard"
    assert after_status["supports_reasoning_preview"] is True
    assert "gpt-6" not in json.dumps(after_status)

    # Changing requested_model invalidates the saved reasoning_profile automatically.
    family_model_api.use_owner()
    _save_llm_draft(
        family_model_api,
        profile_id=profile["id"],
        model="gpt-6-mini",
        base_version=data["updated_draft_version_number"],
        key="probe-std-change-model",
    )
    family_model_api.use_member()
    stale_status = family_model_api.client.get("/api/ai/status").json()
    assert stale_status["available_thinking_tiers"] == []


def test_kimi_or_glm5_custom_alias_probe_detects_low_high_max(
    family_model_api: FamilyModelApiContext,
) -> None:
    profile = family_model_api.create_profile(idempotency_key="probe-kimi-profile")
    # Even under an opaque custom proxy alias, rejecting medium triggers high/max/low probing.
    draft_ver = _save_llm_draft(family_model_api, profile_id=profile["id"], model="my-private-proxy-alias")
    family_model_api.transport.responses.extend(
        [
            _http_400("unsupported reasoning_effort: medium"),
            _chat_tool_ok(reasoning_content="GLM/Kimi high 思考"),
            _chat_tool_ok(reasoning_content="GLM/Kimi max 思考"),
            _http_400("thinking cannot be disabled"),  # none rejected
            _chat_tool_ok(reasoning_content="GLM/Kimi low 思考"),
        ]
    )
    tested = family_model_api.client.post(
        "/api/family/model-settings/capabilities/llm/test",
        json={
            "variant_key": "primary",
            "confirm_billable": True,
            "base_draft_version_number": draft_ver,
            "idempotency_key": "probe-kimi-test-1",
        },
    )
    assert tested.status_code == 200, tested.text
    detected = tested.json()["detected_reasoning_profile"]
    assert detected["supported"] is True
    assert detected["fast_effort"] == "low"
    assert detected["standard_effort"] == "high"
    assert detected["deep_effort"] == "max"
    assert detected["returns_reasoning_text"] is True


def test_hy4_two_tier_probe_and_no_placebo_button_rule(
    family_model_api: FamilyModelApiContext,
) -> None:
    profile = family_model_api.create_profile(idempotency_key="probe-hy4-profile")
    draft_ver = _save_llm_draft(family_model_api, profile_id=profile["id"], model="hy4-flash")
    family_model_api.transport.responses.extend(
        [
            _chat_tool_ok(reasoning_content="混元思考"),  # high
            _chat_tool_ok(),  # no_think
        ]
    )
    tested = family_model_api.client.post(
        "/api/family/model-settings/capabilities/llm/test",
        json={
            "variant_key": "primary",
            "confirm_billable": True,
            "base_draft_version_number": draft_ver,
            "idempotency_key": "probe-hy4-test-1",
        },
    )
    assert tested.status_code == 200, tested.text
    detected = tested.json()["detected_reasoning_profile"]
    assert detected["fast_effort"] == "no_think"
    assert detected["standard_effort"] == "no_think"
    assert detected["deep_effort"] == "high"
    assert family_model_api.transport.calls[0][3]["reasoning_effort"] == "high"
    assert family_model_api.transport.calls[1][3]["reasoning_effort"] == "no_think"

    # Without llm:fast, fast and standard behave identically -> expose ONLY standard & deep!
    family_model_api.use_member()
    status = family_model_api.client.get("/api/ai/status").json()
    assert status["available_thinking_tiers"] == ["standard", "deep"]


def test_responses_probe_detects_summary_rejection_and_disables_summary(
    family_model_api: FamilyModelApiContext,
) -> None:
    profile = family_model_api.create_profile(idempotency_key="probe-resp-profile")
    draft_ver = _save_llm_draft(
        family_model_api,
        profile_id=profile["id"],
        model="gpt-5.2",
        runtime_protocol="responses",
    )
    family_model_api.transport.responses.extend(
        [
            _http_400("Your organization must be verified to request reasoning.summary"),
            _responses_tool_ok(summary_text=None),  # retry medium without summary
            _http_400("reasoning.effort none is not supported with function tools"),  # none rejected
            _responses_tool_ok(summary_text=None),  # low ok
        ]
    )
    tested = family_model_api.client.post(
        "/api/family/model-settings/capabilities/llm/test",
        json={
            "variant_key": "primary",
            "confirm_billable": True,
            "base_draft_version_number": draft_ver,
            "idempotency_key": "probe-resp-test-1",
        },
    )
    assert tested.status_code == 200, tested.text
    detected = tested.json()["detected_reasoning_profile"]
    assert detected["protocol_flavor"] == "responses_reasoning"
    assert detected["supports_summary"] is False
    assert detected["returns_reasoning_text"] is False
    assert detected["fast_effort"] == "low"
    assert detected["standard_effort"] == "medium"
    assert detected["deep_effort"] == "high"
    # First call tried summary="auto", second retried without summary.
    assert family_model_api.transport.calls[0][3]["reasoning"] == {"effort": "medium", "summary": "auto"}
    assert family_model_api.transport.calls[1][3]["reasoning"] == {"effort": "medium"}


def test_dashscope_hybrid_probe_and_non_reasoning_fallback(
    family_model_api: FamilyModelApiContext,
) -> None:
    ds_profile = family_model_api.create_profile(
        adapter_kind="dashscope",
        api_base_url="https://dashscope.aliyuncs.com/api/v1",
        idempotency_key="probe-ds-profile",
    )
    draft_ver = _save_llm_draft(
        family_model_api,
        profile_id=ds_profile["id"],
        model="qwen4-max",
        key="probe-ds-draft-1",
    )
    family_model_api.transport.responses.extend(
        [
            _chat_tool_ok(reasoning_content="通义思考过程"),
            _chat_tool_ok(),
        ]
    )
    tested = family_model_api.client.post(
        "/api/family/model-settings/capabilities/llm/test",
        json={
            "variant_key": "primary",
            "confirm_billable": True,
            "base_draft_version_number": draft_ver,
            "idempotency_key": "probe-ds-test-1",
        },
    )
    assert tested.status_code == 200, tested.text
    detected = tested.json()["detected_reasoning_profile"]
    assert detected["protocol_flavor"] == "dashscope_hybrid"
    assert detected["fast_effort"] == "dashscope_off"
    assert detected["standard_effort"] == "medium"
    assert detected["deep_effort"] == "high"
    assert family_model_api.transport.calls[0][3]["enable_thinking"] is True
    assert family_model_api.transport.calls[0][3]["reasoning_effort"] == "medium"
    assert family_model_api.transport.calls[1][3]["enable_thinking"] is False

    # Non-reasoning model rejecting both reasoning_effort and enable_thinking falls back cleanly.
    plain_profile = family_model_api.create_profile(
        display_name="普通模型服务",
        idempotency_key="probe-plain-profile",
    )
    plain_ver = _save_llm_draft(
        family_model_api,
        profile_id=plain_profile["id"],
        model="legacy-chat-mini",
        base_version=tested.json()["updated_draft_version_number"],
        key="probe-plain-draft-1",
    )
    family_model_api.transport.responses.extend(
        [
            _http_400("unknown parameter: reasoning_effort"),  # medium
            _http_400("unknown parameter: reasoning_effort"),  # high
            _chat_tool_ok(),  # plain fallback ok
        ]
    )
    plain_tested = family_model_api.client.post(
        "/api/family/model-settings/capabilities/llm/test",
        json={
            "variant_key": "primary",
            "confirm_billable": True,
            "base_draft_version_number": plain_ver,
            "idempotency_key": "probe-plain-test-1",
        },
    )
    assert plain_tested.status_code == 200, plain_tested.text
    plain_detected = plain_tested.json()["detected_reasoning_profile"]
    assert plain_detected["supported"] is False
    assert plain_detected["protocol_flavor"] == "none"
    family_model_api.use_member()
    assert family_model_api.client.get("/api/ai/status").json()["available_thinking_tiers"] == []


def test_dashscope_hybrid_fast_failure_falls_back_to_standard_and_reuses_revision_on_price_save(
    family_model_api: FamilyModelApiContext,
) -> None:
    from app.models.family_model_settings import FamilyModelSettings
    from app.services.family_model_settings.reasoning_profile import (
        resolve_reasoning_wire_params,
        summarize_reasoning_profile_zh,
    )

    ds_profile = family_model_api.create_profile(
        adapter_kind="dashscope",
        api_base_url="https://dashscope.aliyuncs.com/api/v1",
        idempotency_key="probe-ds-nofast-profile",
    )
    draft_ver = _save_llm_draft(
        family_model_api,
        profile_id=ds_profile["id"],
        model="qwen-reasoning-nofast",
        key="probe-ds-nofast-draft-1",
    )
    # Step 1 (medium) succeeds, but both enable_thinking=False and low return HTTP 400.
    family_model_api.transport.responses.extend(
        [
            _chat_tool_ok(reasoning_content="深度推演"),
            _http_400("enable_thinking cannot be false"),
            _http_400("reasoning_effort low is not supported"),
        ]
    )
    tested = family_model_api.client.post(
        "/api/family/model-settings/capabilities/llm/test",
        json={
            "variant_key": "primary",
            "confirm_billable": True,
            "base_draft_version_number": draft_ver,
            "idempotency_key": "probe-ds-nofast-test-1",
        },
    )
    assert tested.status_code == 200, tested.text
    body = tested.json()
    detected = body["detected_reasoning_profile"]
    assert detected["protocol_flavor"] == "dashscope_hybrid"
    assert detected.get("fast_effort") is None
    assert detected["standard_effort"] == "medium"
    assert detected["deep_effort"] == "high"
    # Owner summary must not claim "默认" for unprobed fast_effort=None.
    summary = summarize_reasoning_profile_zh(detected)
    assert "默认" not in summary
    assert "medium / high" in summary
    # Runtime fallback for "fast" must use verified standard_effort, not empty wire params.
    wire_fast = resolve_reasoning_wire_params(
        provider_profile_id=ds_profile["id"],
        requested_model="qwen-reasoning-nofast",
        options={
            "supports_reasoning_effort": True,
            "runtime_protocol": "chat_completions",
            "reasoning_profile": detected,
        },
        tier="fast",
    )
    assert wire_fast.enable_thinking is True
    assert wire_fast.reasoning_effort == "medium"

    # Member status must expose ONLY standard & deep (no placebo fast tier).
    family_model_api.use_member()
    status = family_model_api.client.get("/api/ai/status").json()
    assert status["available_thinking_tiers"] == ["standard", "deep"]

    # Price-only save with nested None (fast_effort=None) in reasoning_profile must reuse active revision.
    family_model_api.use_owner()
    with family_model_api.session_factory() as db:
        settings = db.get(FamilyModelSettings, "family-a")
        assert settings is not None
        probed_revision_id = settings.active_config_revision_id
    current_draft = family_model_api.client.get("/api/family/model-settings/draft").json()
    resaved = family_model_api.client.put(
        "/api/family/model-settings/draft",
        json={
            "bindings": current_draft["payload"]["bindings"],
            "price_rates": [
                {
                    "capability": "llm",
                    "variant_key": "primary",
                    "meter": "uncached_input_tokens",
                    "unit_price": "0.02",
                    "unit_quantity": 1000,
                    "source_currency": "CNY",
                    "fx_to_cny": "1",
                },
                {
                    "capability": "llm",
                    "variant_key": "primary",
                    "meter": "cached_input_tokens",
                    "unit_price": "0.005",
                    "unit_quantity": 1000,
                    "source_currency": "CNY",
                    "fx_to_cny": "1",
                },
                {
                    "capability": "llm",
                    "variant_key": "primary",
                    "meter": "output_tokens",
                    "unit_price": "0.04",
                    "unit_quantity": 1000,
                    "source_currency": "CNY",
                    "fx_to_cny": "1",
                },
            ],
            "change_note": "仅更新价格",
            "base_draft_version_number": current_draft["draft_version_number"],
            "idempotency_key": "probe-ds-nofast-price-save-1",
        },
    )
    assert resaved.status_code == 200, resaved.text
    with family_model_api.session_factory() as db:
        settings = db.get(FamilyModelSettings, "family-a")
        assert settings is not None
        assert settings.active_config_revision_id == probed_revision_id


def test_mid_probe_transport_error_still_records_earlier_billable_usage(
    family_model_api: FamilyModelApiContext,
) -> None:
    from sqlalchemy import select
    from app.models.model_usage import ModelUsageEvent

    profile = family_model_api.create_profile(idempotency_key="probe-mid-err-profile")
    draft_ver = _save_llm_draft(
        family_model_api,
        profile_id=profile["id"],
        model="gpt-6-mid-err",
        key="probe-mid-err-draft",
    )

    class _FlakyResponseQueue(list):
        def pop(self, index: int = -1):  # type: ignore[override]
            item = super().pop(index)
            if isinstance(item, BaseException):
                raise item
            return item

    original_responses = family_model_api.transport.responses
    family_model_api.transport.responses = _FlakyResponseQueue(
        [
            _chat_tool_ok(reasoning_content="第一步成功"),
            TimeoutError("simulated upstream timeout on probe step 2"),
        ]
    )
    try:
        res = family_model_api.client.post(
            "/api/family/model-settings/capabilities/llm/test",
            json={
                "variant_key": "primary",
                "confirm_billable": True,
                "base_draft_version_number": draft_ver,
                "idempotency_key": "probe-mid-err-test-1",
            },
        )
        assert res.status_code == 503, res.text
    finally:
        family_model_api.transport.responses = original_responses

    with family_model_api.session_factory() as db:
        events = list(db.scalars(select(ModelUsageEvent).where(ModelUsageEvent.family_id == "family-a")))
        assert len(events) >= 1


def test_deepseek_silent_none_falls_back_to_enable_thinking_false_and_probes_low_standard(
    family_model_api: FamilyModelApiContext,
) -> None:
    from app.services.family_model_settings.reasoning_profile import (
        resolve_reasoning_wire_params,
        summarize_reasoning_profile_zh,
    )

    profile = family_model_api.create_profile(idempotency_key="probe-ds-compat-profile")
    draft_ver = _save_llm_draft(
        family_model_api,
        profile_id=profile["id"],
        model="deepseek-v4.1-flash",
        key="probe-ds-compat-draft",
    )
    # 1. medium -> 400
    # 2. high -> 200 with reasoning
    # 3. max -> 200 with reasoning
    # 4. none -> 200 BUT gateway silently still outputs reasoning_content!
    # 5. enable_thinking=False -> 200 without reasoning -> fast_effort="enable_thinking_false"
    # 6. low -> 200 with light reasoning -> upgrades standard_effort="low"
    family_model_api.transport.responses.extend(
        [
            _http_400("unsupported reasoning_effort: medium"),
            _chat_tool_ok(reasoning_content="high 思考"),
            _chat_tool_ok(reasoning_content="max 思考"),
            _chat_tool_ok(reasoning_content="网关静默忽略 none 仍在思考"),
            _chat_tool_ok(),
            _chat_tool_ok(reasoning_content="low 轻量思考"),
        ]
    )
    tested = family_model_api.client.post(
        "/api/family/model-settings/capabilities/llm/test",
        json={
            "variant_key": "primary",
            "confirm_billable": True,
            "base_draft_version_number": draft_ver,
            "idempotency_key": "probe-ds-compat-test-1",
        },
    )
    assert tested.status_code == 200, tested.text
    detected = tested.json()["detected_reasoning_profile"]
    assert detected["supported"] is True
    assert detected["protocol_flavor"] == "reasoning_effort"
    assert detected["fast_effort"] == "enable_thinking_false"
    assert detected["standard_effort"] == "low"
    assert detected["deep_effort"] == "max"
    assert detected["returns_reasoning_text"] is True
    assert "关闭思考 / low / max" in summarize_reasoning_profile_zh(detected)

    # Verify wire calls: call #5 sent enable_thinking=False, call #6 sent reasoning_effort="low".
    assert family_model_api.transport.calls[4][3].get("enable_thinking") is False
    assert "reasoning_effort" not in family_model_api.transport.calls[4][3]
    assert family_model_api.transport.calls[5][3].get("reasoning_effort") == "low"

    wire_fast = resolve_reasoning_wire_params(
        provider_profile_id=profile["id"],
        requested_model="deepseek-v4.1-flash",
        options={
            "supports_reasoning_effort": True,
            "runtime_protocol": "chat_completions",
            "reasoning_profile": detected,
        },
        tier="fast",
    )
    assert wire_fast.enable_thinking is False
    assert wire_fast.reasoning_effort is None
    assert wire_fast.active is False

    wire_std = resolve_reasoning_wire_params(
        provider_profile_id=profile["id"],
        requested_model="deepseek-v4.1-flash",
        options={
            "supports_reasoning_effort": True,
            "runtime_protocol": "chat_completions",
            "reasoning_profile": detected,
        },
        tier="standard",
    )
    assert wire_std.reasoning_effort == "low"
    assert wire_std.enable_thinking is None

    family_model_api.use_member()
    status = family_model_api.client.get("/api/ai/status").json()
    assert status["available_thinking_tiers"] == ["fast", "standard", "deep"]


def test_honest_none_without_max_probes_low_as_standard_effort(
    family_model_api: FamilyModelApiContext,
) -> None:
    profile = family_model_api.create_profile(idempotency_key="probe-honest-none-profile")
    draft_ver = _save_llm_draft(
        family_model_api,
        profile_id=profile["id"],
        model="custom-reasoner-v2",
        key="probe-honest-none-draft",
    )
    family_model_api.transport.responses.extend(
        [
            _http_400("unsupported reasoning_effort: medium"),
            _chat_tool_ok(reasoning_content="high 思考"),
            _http_400("unsupported reasoning_effort: max"),
            _chat_tool_ok(),  # none genuinely suppressed reasoning
            _chat_tool_ok(reasoning_content="low 轻量思考"),
        ]
    )
    tested = family_model_api.client.post(
        "/api/family/model-settings/capabilities/llm/test",
        json={
            "variant_key": "primary",
            "confirm_billable": True,
            "base_draft_version_number": draft_ver,
            "idempotency_key": "probe-honest-none-test-1",
        },
    )
    assert tested.status_code == 200, tested.text
    detected = tested.json()["detected_reasoning_profile"]
    assert detected["fast_effort"] == "none"
    assert detected["standard_effort"] == "low"
    assert detected["deep_effort"] == "high"
