"""Billable, Owner-initiated probes for family model capabilities.

The probes are intentionally a closed registry.  They are not arbitrary
provider requests: a family-owned immutable binding snapshot supplies every
endpoint, model, credential scope and pricing identity, while the registry
supplies only a small, fixed protocol payload for each capability.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.enums import (
    FamilyModelConfigRevisionStatus,
    FamilyModelPricePurpose,
    ModelUsageAttributionKind,
    ModelUsageMeasurementStatus,
    ModelUsageOperationSource,
)
from app.core.utils import create_id, utcnow
from app.services.family_model_settings.formatting import format_decimal_fixed
from app.db.session import SessionLocal
from app.models.family_model_settings import (
    FamilyModelCapabilityBinding,
    FamilyModelConfigRevision,
)
from app.models.model_usage import ModelUsagePriceVersion
from app.repos.family_model_settings.configurations import (
    get_config_draft,
    get_config_revision,
    require_draft_version,
)
from app.repos.family_model_settings.idempotency import claim_operation, complete_operation
from app.repos.family_model_settings.profiles import (
    lock_family_model_settings,
)
from app.repos.model_usage.catalog import next_price_version_number
from app.services.ai_audio import cosyvoice
from app.services.ai_audio.dashscope_protocols import audio_binding_issue, is_cosyvoice_model, tts_output_format
from app.services.family_model_settings.adapter_registry import derive_dashscope_compatible_url
from app.services.family_model_settings.probe_contracts import (
    audio_preview,
    image_probe,
    inspect_embedding_probe_dimensions,
    inspect_llm_probe_reasoning,
    llm_probe,
    probe_response_detail,
    silence_wav,
)
from app.services.family_model_settings.reasoning_profile import (
    DeepEffortValue,
    FastEffortValue,
    ReasoningProtocolFlavor,
    StandardEffortValue,
    make_reasoning_profile_record,
    normalized_model_basename,
    summarize_reasoning_profile_zh,
)
from app.services.family_model_settings.credentials import (
    FamilyModelCredentialCipher,
    operation_request_fingerprint,
)
from app.services.family_model_settings.drafts import (
    _safe_payload_from_raw,
    persist_probed_llm_reasoning_profile,
)
from app.services.family_model_settings.errors import (
    FamilyModelDraftInvalid,
    FamilyModelOperationInProgress,
    FamilyModelProviderProtocolUnsupported,
    FamilyModelProviderTransportError,
    FamilyModelSecretUnavailable,
)
from app.services.family_model_settings.network_policy import ProviderNetworkPolicy
from app.services.family_model_settings.publishing import insert_family_price_rates
from app.services.family_model_settings.resolver import FamilyModelConfigurationResolver
from app.services.family_model_settings.transport import ProviderResponse, ProviderTransport
from app.services.family_model_settings.multipart import provider_multipart_form
from app.services.family_model_settings.types import (
    DispatchCredential,
    FamilyModelCapability,
    ResolvedCapabilityBinding,
)
from app.schemas.family_model_settings import (
    EmbeddingBindingDraft,
    FamilyModelConfigDraftPayload,
)
from app.services.family_model_settings.validation import (
    ValidatedCapabilityBinding,
    ValidatedFamilyPriceRate,
    price_checksum,
    validate_family_model_capability,
)
from app.services.model_usage.estimators import (
    estimate_embedding,
    estimate_image_generation,
    estimate_llm,
    estimate_rerank,
    estimate_stt,
    estimate_tts,
)
from app.services.model_usage.simple_recorder import (
    build_simple_usage_record_for_binding,
    record_simple_usage,
)
from app.services.model_usage.types import (
    UsageAttribution,
    UsageEstimate,
)


CapabilityTestStatus = Literal["succeeded", "failed", "blocked"]


@dataclass(frozen=True, slots=True)
class CapabilityTestCommand:
    family_id: str
    actor_user_id: str
    capability: FamilyModelCapability
    variant_key: str
    confirm_billable: bool
    idempotency_key: str
    base_draft_version_number: int | None = None
    provider_profile_id: str | None = None
    requested_model: str | None = None
    dimensions: int | None = None
    send_dimensions: bool | None = None


@dataclass(frozen=True, slots=True)
class CapabilityTestResult:
    capability: FamilyModelCapability
    variant_key: str
    status: CapabilityTestStatus
    detail: str
    checked_at: datetime
    # Ephemeral sample: excluded from the durable idempotency record. Replays do not resend.
    audio_preview_data_url: str | None = None
    detected_reasoning_profile: dict[str, object] | None = None
    detected_embedding_dimensions: int | None = None
    updated_draft_version_number: int | None = None

    def response_record(self) -> dict[str, object]:
        record: dict[str, object] = {
            "capability": self.capability,
            "variant_key": self.variant_key,
            "status": self.status,
            "detail": self.detail,
            "checked_at": self.checked_at.isoformat(),
        }
        if self.detected_reasoning_profile is not None:
            record["detected_reasoning_profile"] = dict(self.detected_reasoning_profile)
        if self.detected_embedding_dimensions is not None:
            record["detected_embedding_dimensions"] = self.detected_embedding_dimensions
        if self.updated_draft_version_number is not None:
            record["updated_draft_version_number"] = self.updated_draft_version_number
        return record

    @classmethod
    def from_response_record(cls, payload: object) -> "CapabilityTestResult":
        if not isinstance(payload, Mapping):
            raise FamilyModelOperationInProgress()
        try:
            capability = str(payload["capability"])
            variant_key = str(payload["variant_key"])
            status = str(payload["status"])
            detail = str(payload["detail"])
            checked_at = datetime.fromisoformat(
                str(payload["checked_at"]).replace("Z", "+00:00")
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise FamilyModelOperationInProgress() from exc
        if (
            capability not in _ALLOWED_VARIANTS
            or variant_key not in _ALLOWED_VARIANTS[capability]
            or status not in {"succeeded", "failed", "blocked"}
            or not detail
        ):
            raise FamilyModelOperationInProgress()
        raw_profile = payload.get("detected_reasoning_profile")
        detected_profile = dict(raw_profile) if isinstance(raw_profile, Mapping) else None
        raw_dimensions = payload.get("detected_embedding_dimensions")
        detected_dimensions = (
            raw_dimensions
            if isinstance(raw_dimensions, int) and not isinstance(raw_dimensions, bool) and raw_dimensions > 0
            else None
        )
        raw_version = payload.get("updated_draft_version_number")
        updated_version = (
            raw_version
            if isinstance(raw_version, int) and not isinstance(raw_version, bool)
            else None
        )
        return cls(
            capability=capability,  # type: ignore[arg-type]
            variant_key=variant_key,
            status=status,  # type: ignore[arg-type]
            detail=detail,
            checked_at=checked_at,
            detected_reasoning_profile=detected_profile,
            detected_embedding_dimensions=detected_dimensions,
            updated_draft_version_number=updated_version,
        )


@dataclass(frozen=True, slots=True)
class CapabilityTestDependencies:
    cipher: FamilyModelCredentialCipher
    network_policy: ProviderNetworkPolicy
    transport: ProviderTransport
    session_factory: Callable[[], Session] = SessionLocal
    now: Callable[[], datetime] = utcnow


_ALLOWED_VARIANTS: Mapping[str, frozenset[str]] = {
    "llm": frozenset({"primary", "fast"}),
    "image_generation": frozenset({"text", "reference"}),
    "stt": frozenset({"default"}),
    "tts": frozenset({"default"}),
    "embedding": frozenset({"search"}),
    "rerank": frozenset({"search"}),
}


def _binding_url(binding: ResolvedCapabilityBinding, suffix: str) -> str:
    """Append a registry-owned path without accepting a caller URL."""

    parsed = urlsplit(binding.endpoint.normalized_url)
    path = "/".join(
        part.strip("/") for part in (parsed.path, suffix) if part.strip("/")
    )
    return urlunsplit((parsed.scheme, parsed.netloc, f"/{path}", "", ""))


def _headers(
    binding: ResolvedCapabilityBinding,
    credential: DispatchCredential,
) -> dict[str, str]:
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if binding.auth_mode == "api_key":
        if not credential.api_key:
            raise FamilyModelSecretUnavailable()
        headers["Authorization"] = f"Bearer {credential.api_key}"
    return headers


def _openai_http_probe_request(binding: ResolvedCapabilityBinding) -> tuple[str, dict[str, object]]:
    """Return a minimal provider-owned operation for one HTTP capability.

    The request bodies are deliberately fixed and contain no household data.
    Both currently supported HTTP adapters accept a model identifier from the
    published binding; future adapters must be explicitly added here rather
    than inheriting a generic fallback.
    """

    if binding.capability == "llm":
        return llm_probe(binding)
    if binding.capability == "image_generation":
        return image_probe(binding)
    if binding.capability == "stt":
        fields = {"model": binding.requested_model}
        language = binding.options.get("language_hint")
        if language and language != "auto":
            fields["language"] = str(language)
        hotwords = binding.options.get("hotwords")
        if isinstance(hotwords, (list, tuple)) and hotwords:
            fields["prompt"] = "、".join(str(word) for word in hotwords if str(word).strip())
        return "audio/transcriptions", fields
    if binding.capability == "tts":
        tts_payload: dict[str, object] = {
            "model": binding.requested_model,
            "voice": binding.options.get("voice") or "alloy",
            "response_format": binding.options.get("output_format") or "mp3",
            "input": "能力测试。",
        }
        speed = binding.options.get("speed")
        if isinstance(speed, (int, float)) and not isinstance(speed, bool) and float(speed) != 1.0:
            tts_payload["speed"] = round(float(speed), 2)
        return "audio/speech", tts_payload
    if binding.capability == "embedding":
        emb_payload: dict[str, object] = {
            "model": binding.requested_model,
            "input": ["能力测试"],
        }
        if binding.options.get("send_dimensions", True) is not False:
            emb_payload["dimensions"] = binding.options["dimensions"]
        return "embeddings", emb_payload
    if binding.capability == "rerank":
        raw_path = binding.options.get("rerank_endpoint_path")
        suffix = (
            raw_path.strip().lstrip("/")
            if isinstance(raw_path, str) and raw_path.strip().lstrip("/") in {"rerank", "reranks"}
            else "rerank"
        )
        return suffix, {
            "model": binding.requested_model,
            "query": "番茄",
            "documents": ["番茄"],
            "top_n": 1,
        }
    raise FamilyModelProviderProtocolUnsupported()


def _dashscope_probe_request(binding: ResolvedCapabilityBinding) -> tuple[str, dict[str, object]]:
    """Return a native DashScope probe instead of assuming OpenAI wire paths."""

    model = binding.requested_model
    if binding.capability == "llm":
        return llm_probe(binding)
    if binding.capability == "image_generation":
        return image_probe(binding)
    if binding.capability == "stt":
        from app.services.ai_audio.dashscope_audio import _dashscope_stt_payload
        payload = _dashscope_stt_payload(model=model, audio_data_url="data:audio/wav;base64," + base64.b64encode(silence_wav()).decode(), content_type="audio/wav", sample_rate=16000)
        if binding.options.get("language_hint") and binding.options["language_hint"] != "auto":
            payload["parameters"]["language"] = binding.options["language_hint"]
        if binding.options.get("hotwords"):
            payload["parameters"]["hotwords"] = list(binding.options["hotwords"])
        return "services/aigc/multimodal-generation/generation", payload
    if binding.capability == "tts":
        if is_cosyvoice_model(model):
            # CosyVoice is selected by the runner before HTTP construction.
            raise FamilyModelProviderProtocolUnsupported()
        parameters: dict[str, object] = {
            "format": tts_output_format(model, binding.options.get("output_format")),
            "sample_rate": 24000,
        }
        speed = binding.options.get("speed")
        if isinstance(speed, (int, float)) and not isinstance(speed, bool) and float(speed) != 1.0:
            parameters["rate"] = round(float(speed), 2)
        return "services/aigc/multimodal-generation/generation", {
            "model": model,
            "input": {
                "text": "能力测试。",
                "voice": binding.options.get("voice") or "Cherry",
                "language_type": "Chinese",
            },
            "parameters": parameters,
        }
    if binding.capability == "embedding":
        emb_parameters: dict[str, object] = {"text_type": "query"}
        if binding.options.get("send_dimensions", True) is not False:
            emb_parameters["dimension"] = binding.options["dimensions"]
        return "services/embeddings/text-embedding/text-embedding", {
            "model": model,
            "input": {"texts": ["能力测试"]},
            "parameters": emb_parameters,
        }
    if binding.capability == "rerank":
        return "services/rerank/text-rerank/text-rerank", {
            "model": model,
            "input": {"query": "番茄", "documents": ["番茄"]},
            "parameters": {"top_n": 1},
        }
    raise FamilyModelProviderProtocolUnsupported()


def _http_probe_request(binding: ResolvedCapabilityBinding) -> tuple[str, dict[str, object]]:
    """Select a fixed probe that matches the resolved adapter protocol."""

    if binding.adapter_kind == "openai_compatible_http":
        return _openai_http_probe_request(binding)
    if binding.adapter_kind == "dashscope":
        return _dashscope_probe_request(binding)
    raise FamilyModelProviderProtocolUnsupported()


def _estimate(binding: ResolvedCapabilityBinding) -> UsageEstimate:
    if binding.capability == "llm":
        raw_cap = binding.options.get("max_output_tokens")
        output_cap = (
            int(raw_cap)
            if isinstance(raw_cap, int) and not isinstance(raw_cap, bool) and raw_cap > 0
            else 256
        )
        return estimate_llm(
            input_tokens=1024 if binding.options.get("supports_vision") else 256,
            cached_input_tokens=0,
            max_output_tokens=output_cap,
        )
    if binding.capability == "image_generation":
        return estimate_image_generation(image_count=1)
    if binding.capability == "stt":
        return estimate_stt(duration_seconds=Decimal("1"))
    if binding.capability == "tts":
        return estimate_tts(character_count=5)
    if binding.capability == "embedding":
        return estimate_embedding(token_count=4)
    if binding.capability == "rerank":
        return estimate_rerank(
            input_tokens=4,
            billing_scheme_key=binding.billing_scheme_key,
        )
    raise FamilyModelProviderProtocolUnsupported()


def _send_llm_probe_variant(
    *,
    binding: ResolvedCapabilityBinding,
    credential: DispatchCredential,
    transport: ProviderTransport,
    enable_thinking: bool | None = None,
    reasoning_effort: str | None = None,
    reasoning_summary: str | None = None,
) -> ProviderResponse:
    suffix, payload = llm_probe(
        binding,
        enable_thinking=enable_thinking,
        reasoning_effort=reasoning_effort,
        reasoning_summary=reasoning_summary,
    )
    headers = _headers(binding, credential)
    url = _binding_url(binding, suffix)
    if binding.adapter_kind == "dashscope":
        url = derive_dashscope_compatible_url(
            binding.endpoint.normalized_url,
            "chat/completions",
        )
    return transport.request("POST", url, headers=headers, json=payload)


def _is_probe_parameter_rejection(response: ProviderResponse) -> bool:
    return response.status_code in {400, 422}


def _is_probe_summary_rejection(response: ProviderResponse) -> bool:
    if not _is_probe_parameter_rejection(response):
        return False
    text = response.content.decode("utf-8", errors="ignore").lower()
    return any(token in text for token in ("summary", "reasoning.summary", "verified", "organization"))


@dataclass(slots=True)
class _LlmReasoningProbeOutcome:
    final_response: ProviderResponse
    billable_responses: list[ProviderResponse]
    detected_profile: dict[str, object] | None
    content_invalid: bool = False


def _run_llm_reasoning_probe(
    *,
    binding: ResolvedCapabilityBinding,
    credential: DispatchCredential,
    transport: ProviderTransport,
    now: datetime,
    billable_responses: list[ProviderResponse] | None = None,
) -> _LlmReasoningProbeOutcome:
    """Probe an LLM binding's supported reasoning tiers once during capability testing."""

    if billable_responses is None:
        billable_responses = []
    any_reasoning_text = False
    is_responses = (
        binding.adapter_kind != "dashscope"
        and binding.options.get("runtime_protocol") == "responses"
    )
    supports_summary = is_responses
    last_ok_response: ProviderResponse | None = None
    last_response: ProviderResponse | None = None

    def try_variant(
        *,
        enable_thinking: bool | None = None,
        reasoning_effort: str | None = None,
    ) -> tuple[bool, bool, bool]:
        """Return (succeeded, hard_stop, produced_reasoning).

        hard_stop=True means a non-parameter HTTP error or malformed 200 occurred
        and probing must abort immediately.
        """
        nonlocal any_reasoning_text, supports_summary, last_ok_response, last_response

        use_summary = (
            is_responses
            and supports_summary
            and reasoning_effort not in {None, "none", "no_think"}
        )
        resp = _send_llm_probe_variant(
            binding=binding,
            credential=credential,
            transport=transport,
            enable_thinking=enable_thinking,
            reasoning_effort=reasoning_effort,
            reasoning_summary="auto" if use_summary else None,
        )
        last_response = resp
        if use_summary and _is_probe_summary_rejection(resp):
            supports_summary = False
            resp = _send_llm_probe_variant(
                binding=binding,
                credential=credential,
                transport=transport,
                enable_thinking=enable_thinking,
                reasoning_effort=reasoning_effort,
                reasoning_summary=None,
            )
            last_response = resp

        if 200 <= resp.status_code < 300:
            billable_responses.append(resp)
            try:
                probe_response_detail(binding, resp, transport)
            except Exception:
                return False, True, False
            returns_text, has_tokens = inspect_llm_probe_reasoning(binding, resp)
            if returns_text:
                any_reasoning_text = True
            last_ok_response = resp
            return True, False, bool(returns_text or has_tokens)

        if _is_probe_parameter_rejection(resp):
            return False, False, False
        return False, True, False

    def abort_outcome() -> _LlmReasoningProbeOutcome:
        assert last_response is not None
        return _LlmReasoningProbeOutcome(
            final_response=last_response,
            billable_responses=billable_responses,
            detected_profile=None,
            content_invalid=200 <= last_response.status_code < 300,
        )

    def make_profile(
        *,
        supported: bool,
        protocol_flavor: ReasoningProtocolFlavor,
        fast_effort: FastEffortValue | None = None,
        standard_effort: StandardEffortValue | None = None,
        deep_effort: DeepEffortValue | None = None,
    ) -> _LlmReasoningProbeOutcome:
        assert last_ok_response is not None
        profile = make_reasoning_profile_record(
            provider_profile_id=binding.provider_profile_id,
            requested_model=binding.requested_model,
            runtime_protocol=str(binding.options.get("runtime_protocol") or "chat_completions"),
            supports_reasoning_effort=True,
            supported=supported,
            protocol_flavor=protocol_flavor,
            fast_effort=fast_effort,
            standard_effort=standard_effort,
            deep_effort=deep_effort,
            supports_summary=bool(is_responses and supports_summary and supported),
            returns_reasoning_text=bool(any_reasoning_text and supported),
            probed_at=now,
        )
        return _LlmReasoningProbeOutcome(
            final_response=last_ok_response,
            billable_responses=billable_responses,
            detected_profile=profile,
        )

    if binding.adapter_kind == "dashscope":
        ok, stop, _ = try_variant(enable_thinking=True, reasoning_effort="medium")
        if stop:
            return abort_outcome()
        if ok:
            fast_off_ok, stop, fast_off_reasoned = try_variant(enable_thinking=False)
            if stop:
                return abort_outcome()
            fast_val: FastEffortValue | None
            if fast_off_ok and not fast_off_reasoned:
                fast_val = "dashscope_off"
            else:
                low_ok, stop, _ = try_variant(enable_thinking=True, reasoning_effort="low")
                if stop:
                    return abort_outcome()
                fast_val = "low" if low_ok else None
            return make_profile(
                supported=True,
                protocol_flavor="dashscope_hybrid",
                fast_effort=fast_val,
                standard_effort="medium",
                deep_effort="high",
            )

        toggle_on_ok, stop, _ = try_variant(enable_thinking=True)
        if stop:
            return abort_outcome()
        if toggle_on_ok:
            toggle_off_ok, stop, toggle_off_reasoned = try_variant(enable_thinking=False)
            if stop:
                return abort_outcome()
            if toggle_off_ok and not toggle_off_reasoned:
                return make_profile(
                    supported=True,
                    protocol_flavor="dashscope_toggle",
                    fast_effort="dashscope_off",
                    standard_effort="dashscope_off",
                    deep_effort="dashscope_on",
                )
            return make_profile(supported=False, protocol_flavor="none")

        plain_ok, stop, _ = try_variant()
        if stop or not plain_ok:
            return abort_outcome()
        return make_profile(supported=False, protocol_flavor="none")

    flavor: ReasoningProtocolFlavor = "responses_reasoning" if is_responses else "reasoning_effort"
    base = normalized_model_basename(binding.requested_model)
    prefer_high_tier = base.startswith(("kimi-k3", "glm-5"))
    prefer_hy4 = base.startswith(("hy4", "hunyuan-4"))
    skip_none_first = prefer_high_tier or base.startswith(("gemini-3", "gemini-4"))

    standard_effort: StandardEffortValue | None = None
    deep_effort: DeepEffortValue | None = None
    supported = True
    med_rejected = False
    high_succeeded = False

    if prefer_high_tier:
        high_ok, stop, _ = try_variant(reasoning_effort="high")
        if stop:
            return abort_outcome()
        if high_ok:
            high_succeeded = True
            max_ok, stop, _ = try_variant(reasoning_effort="max")
            if stop:
                return abort_outcome()
            if max_ok:
                standard_effort = "high"
                deep_effort = "max"
            else:
                med_ok, stop, _ = try_variant(reasoning_effort="medium")
                if stop:
                    return abort_outcome()
                if med_ok:
                    standard_effort = "medium"
                    deep_effort = "high"
                else:
                    deep_effort = "high"
        else:
            supported = False
    elif prefer_hy4:
        high_ok, stop, _ = try_variant(reasoning_effort="high")
        if stop:
            return abort_outcome()
        if high_ok:
            high_succeeded = True
            deep_effort = "high"
        else:
            supported = False
    else:
        med_ok, stop, _ = try_variant(reasoning_effort="medium")
        if stop:
            return abort_outcome()
        if med_ok:
            standard_effort = "medium"
            deep_effort = "high"
        else:
            med_rejected = True
            high_ok, stop, _ = try_variant(reasoning_effort="high")
            if stop:
                return abort_outcome()
            if high_ok:
                high_succeeded = True
                max_ok, stop, _ = try_variant(reasoning_effort="max")
                if stop:
                    return abort_outcome()
                if max_ok:
                    standard_effort = "high"
                    deep_effort = "max"
                else:
                    deep_effort = "high"
            else:
                supported = False

    if not supported:
        plain_ok, stop, _ = try_variant()
        if stop or not plain_ok:
            return abort_outcome()
        return make_profile(supported=False, protocol_flavor="none")

    fast_candidates: tuple[FastEffortValue, ...] = (
        ("no_think", "none", "low")
        if prefer_hy4
        else ("low", "none")
        if skip_none_first
        else ("none", "low", "no_think")
    )
    fast_effort: FastEffortValue | None = None
    probed_enable_thinking_false = False
    for candidate in fast_candidates:
        cand_ok, stop, cand_reasoned = try_variant(reasoning_effort=candidate)
        if stop:
            return abort_outcome()
        if cand_ok:
            if candidate in {"none", "no_think"} and cand_reasoned:
                # Some OpenAI-compatible gateways silently accept reasoning_effort="none"
                # with HTTP 200 while still running full thinking. Verify with enable_thinking=False
                # before accepting any lower effort fallback.
                if not is_responses and not probed_enable_thinking_false:
                    probed_enable_thinking_false = True
                    off_ok, stop, off_reasoned = try_variant(enable_thinking=False)
                    if stop:
                        return abort_outcome()
                    if off_ok and not off_reasoned:
                        fast_effort = "enable_thinking_false"
                        break
                continue
            fast_effort = candidate
            break

    if fast_effort is None and not is_responses and not probed_enable_thinking_false:
        probed_enable_thinking_false = True
        off_ok, stop, off_reasoned = try_variant(enable_thinking=False)
        if stop:
            return abort_outcome()
        if off_ok and not off_reasoned:
            fast_effort = "enable_thinking_false"

    # For models that rejected `medium`, accepted `high`, and actually support disabling
    # thinking (`none` / `no_think` / `enable_thinking_false`), probe `low` as a fast
    # everyday `standard_effort` so default conversations do not burn `high` reasoning.
    if (
        not prefer_hy4
        and not prefer_high_tier
        and med_rejected
        and high_succeeded
        and standard_effort in {None, "high"}
        and fast_effort in {"none", "no_think", "enable_thinking_false"}
    ):
        low_std_ok, stop, _ = try_variant(reasoning_effort="low")
        if stop:
            return abort_outcome()
        if low_std_ok:
            standard_effort = "low"

    if standard_effort is None:
        if fast_effort is not None:
            standard_effort = fast_effort
        else:
            # Model only accepted `high`; cannot vary effort across tiers.
            return make_profile(supported=False, protocol_flavor="none")

    if fast_effort is None:
        # Fallback if no fast candidate succeeded: keep fast equal to standard (only standard/deep exposed).
        fast_effort = "low" if standard_effort == "low" else None

    return make_profile(
        supported=True,
        protocol_flavor=flavor,
        fast_effort=fast_effort,
        standard_effort=standard_effort,
        deep_effort=deep_effort,
    )


def _run_http_probe(
    *,
    binding: ResolvedCapabilityBinding,
    credential: DispatchCredential,
    transport: ProviderTransport,
) -> ProviderResponse:
    if binding.adapter_kind == 'dashscope' and binding.capability == 'tts' and is_cosyvoice_model(binding.requested_model):
        raw_speed = binding.options.get('speed')
        speed = (
            round(float(raw_speed), 2)
            if isinstance(raw_speed, (int, float)) and not isinstance(raw_speed, bool)
            else 1.0
        )
        return cosyvoice.synthesize(
            binding, transport=transport, headers=_headers(binding, credential),
            text='能力测试。', voice=binding.options.get('voice'),
            output_format=binding.options.get('output_format') or 'mp3',
            speed=speed,
            timeout_seconds=20, max_audio_bytes=512 * 1024,
        )
    suffix, payload = _http_probe_request(binding)
    headers = _headers(binding, credential)
    url = _binding_url(binding, suffix)
    if binding.adapter_kind == "dashscope" and binding.capability == "llm":
        url = derive_dashscope_compatible_url(
            binding.endpoint.normalized_url,
            "chat/completions",
        )
    if binding.capability == "stt" and binding.adapter_kind == "openai_compatible_http":
        from app.services.ai_audio.openai_audio import _multipart_form
        body, content_type = _multipart_form(payload, filename="capability-test-silence.wav", payload=silence_wav(), media_type="audio/wav")
        headers["Content-Type"] = content_type
        return transport.request("POST", url, headers=headers, body=body)
    if (binding.capability == "image_generation" and binding.variant_key == "reference"
            and binding.adapter_kind == "openai_compatible_http"):
        from app.ai.images.generation import _uses_legacy_openai_image_style
        from app.services.family_model_settings.probe_contracts import REFERENCE_IMAGE
        legacy = _uses_legacy_openai_image_style(
            binding.requested_model,
            binding.options.get("openai_image_api_style"),
        )
        body, content_type = provider_multipart_form(
            {key: str(value) for key, value in payload.items()},
            filename="capability-reference.png", payload=base64.b64decode(REFERENCE_IMAGE.split(",", 1)[1]),
            media_type="image/png", file_field="image" if legacy else "image[]",
        )
        headers["Content-Type"] = content_type
        return transport.request("POST", url, headers=headers, body=body)
    return transport.request("POST", url, headers=headers, json=payload)


def _safe_result(
    command: CapabilityTestCommand,
    *,
    status: CapabilityTestStatus,
    now: datetime,
    detail: str | None = None,
) -> CapabilityTestResult:
    default_detail = {
        "succeeded": "能力测试已完成。",
        "failed": "服务已响应，但未完成本次能力测试。",
        "blocked": "本次测试受家庭用量额度限制，未发起服务调用。",
    }[status]
    return CapabilityTestResult(
        capability=command.capability,
        variant_key=command.variant_key,
        status=status,
        detail=detail or default_detail,
        checked_at=now,
    )


_SAFE_DIAGNOSTIC_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,119}$")
_DIAGNOSTIC_SECRET_RE = re.compile(
    r"(?i)(?:bearer\s+|api[_ -]?key\s*[:=]\s*|token\s*[:=]\s*|secret\s*[:=]\s*|password\s*[:=]\s*)[^\s,;]+"
)
_DIAGNOSTIC_URL_RE = re.compile(r"https?://[^\s,;]+", re.IGNORECASE)
_DIAGNOSTIC_REQUEST_RE = re.compile(
    r'(?i)(?:"?(?:input|prompt|messages|text)"?\s*[:=])'
    r'(?:\[[^\]]*\]|\{[^}]*\}|"[^"]*"|[^,;]+)'
)
_DIAGNOSTIC_SECRET_VALUE_RE = re.compile(r"(?i)^(?:sk|rk|pk|api)[-_][A-Za-z0-9_-]{8,}$")


def _safe_diagnostic_code(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not _SAFE_DIAGNOSTIC_CODE_RE.fullmatch(value):
        return None
    return None if _DIAGNOSTIC_SECRET_VALUE_RE.fullmatch(value) else value


def _safe_diagnostic_text(
    value: object,
    *,
    max_length: int = 240,
    sensitive_values: Sequence[str] = (),
) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.replace("\r", " ").replace("\n", " ").split())
    text = _DIAGNOSTIC_SECRET_RE.sub("[redacted]", text)
    text = _DIAGNOSTIC_URL_RE.sub("[provider-url]", text)
    text = _DIAGNOSTIC_REQUEST_RE.sub("request=[redacted]", text)
    for sensitive in sensitive_values:
        if sensitive:
            text = text.replace(sensitive, "[request-content]")
    return text[:max_length] or None


def _provider_failure_detail(response: ProviderResponse) -> str:
    """Project an allow-listed, bounded provider error into the Owner UI."""

    detail = f"模型服务拒绝了请求（HTTP {response.status_code}）"
    try:
        body = response.json()
    except Exception:
        body = None
    candidates: list[Mapping[str, object]] = []
    if isinstance(body, Mapping):
        candidates.append(body)
        nested = body.get("error")
        if isinstance(nested, Mapping):
            candidates.insert(0, nested)
    code: str | None = None
    message: str | None = None
    for candidate in candidates:
        if code is None:
            for key in ("code", "type", "error_code"):
                code = _safe_diagnostic_code(candidate.get(key))
                if code:
                    break
        if message is None:
            for key in ("message", "detail", "error_message"):
                message = _safe_diagnostic_text(candidate.get(key))
                if message:
                    break
        if code and message:
            break
    if code:
        detail += f"：{code}"
    if message:
        detail += f"，{message}"
    return _safe_diagnostic_text(detail) or "模型服务拒绝了请求，请检查模型配置。"


def _complete_result(
    db: Session,
    *,
    claim,
    result: CapabilityTestResult,
    result_id: str | None,
) -> CapabilityTestResult:
    complete_operation(claim, result_id=result_id, response_json=result.response_record())
    db.commit()
    return result


def _draft_test_snapshot_checksum(
    binding: ValidatedCapabilityBinding,
    rates: tuple[ValidatedFamilyPriceRate, ...],
) -> str:
    payload = {
        "purpose": "family-model-draft-capability-test-v1",
        "binding": binding.checksum_record(),
        "rates": [
            rate.checksum_record()
            for rate in sorted(rates, key=lambda item: item.meter.value)
        ],
    }
    return hashlib.sha256(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _next_test_revision_number(db: Session, *, family_id: str) -> int:
    current = db.scalar(
        select(func.max(FamilyModelConfigRevision.version_number)).where(
            FamilyModelConfigRevision.family_id == family_id
        )
    )
    return int(current or 0) + 1


def _materialize_draft_test_binding(
    db: Session,
    command: CapabilityTestCommand,
    *,
    dependencies: CapabilityTestDependencies,
) -> ResolvedCapabilityBinding:
    assert command.base_draft_version_number is not None
    # A capability probe is scoped to one binding.  The old implementation
    # ran the complete-draft validator here, so an unrelated broken Embedding
    # (or price row) prevented an otherwise valid LLM/image/audio probe.  Read
    # the draft under the normal settings -> draft lock order, then validate
    # only the requested capability/variant without mutating global draft
    # validation state.
    settings = lock_family_model_settings(db, family_id=command.family_id)
    draft = get_config_draft(db, family_id=command.family_id, for_update=True)
    if draft is None:
        if (
            command.base_draft_version_number == 0
            and command.capability == "embedding"
            and command.provider_profile_id is not None
            and command.requested_model is not None
            and command.dimensions is not None
        ):
            payload = FamilyModelConfigDraftPayload(bindings=[], price_rates=[])
        else:
            raise FamilyModelDraftInvalid("family_model_capability_test_binding_incomplete")
    else:
        require_draft_version(draft, command.base_draft_version_number)
        payload, _payload_issues = _safe_payload_from_raw(draft.payload_json)

    target_binding = next(
        (
            binding
            for binding in payload.bindings
            if binding.capability == command.capability
            and binding.variant_key == command.variant_key
        ),
        None,
    )
    if (
        target_binding is None
        and command.capability == "embedding"
        and command.provider_profile_id is not None
        and command.requested_model is not None
        and command.dimensions is not None
    ):
        target_binding = EmbeddingBindingDraft(
            capability="embedding",
            variant_key="search",
            enabled=True,
            provider_profile_id=command.provider_profile_id,
            requested_model=command.requested_model,
            dimensions=command.dimensions,
            send_dimensions=True if command.send_dimensions is None else command.send_dimensions,
        )
    elif target_binding is not None:
        override: dict[str, object] = {}
        if command.provider_profile_id is not None:
            override["provider_profile_id"] = command.provider_profile_id
        if command.requested_model is not None:
            override["requested_model"] = command.requested_model
        if command.dimensions is not None and command.capability == "embedding":
            override["dimensions"] = command.dimensions
        if command.send_dimensions is not None and command.capability == "embedding":
            override["send_dimensions"] = command.send_dimensions
        if override:
            # Replacement probes intentionally test the candidate even when
            # the persisted draft still has the active binding locked or
            # disabled while the rebuild form is open.
            override["enabled"] = True
        if override:
            target_binding = target_binding.model_copy(update=override)

    target_bindings = (target_binding,) if target_binding is not None else ()
    target_rates = tuple(
        rate
        for rate in payload.price_rates
        if rate.capability == command.capability
        and rate.variant_key == command.variant_key
    )
    scoped_payload = payload.model_copy(
        update={
            "bindings": list(target_bindings),
            "price_rates": list(target_rates),
        }
    )
    validation = validate_family_model_capability(
        db,
        family_id=command.family_id,
        settings=settings,
        payload=scoped_payload,
        capability=command.capability,
        network_policy=dependencies.network_policy,
        draft_version_number=command.base_draft_version_number,
        enforce_search_identity=not any(
            value is not None
            for value in (
                command.provider_profile_id,
                command.requested_model,
                command.dimensions,
                command.send_dimensions,
            )
        ),
    )
    if validation.errors:
        # Do not expose provider details; the first stable domain code is
        # enough for the Owner to repair this one card.
        raise FamilyModelDraftInvalid(validation.errors[0].code)
    binding = next(
        (
            item
            for item in validation.bindings
            if item.capability.value == command.capability
            and item.variant_key == command.variant_key
            and item.enabled
            and item.provider_profile_id is not None
            and item.provider_profile_version_id is not None
            and item.requested_model
        ),
        None,
    )
    if binding is None:
        raise FamilyModelDraftInvalid(
            "family_model_capability_test_binding_incomplete"
        )

    rates = tuple(
        rate
        for rate in validation.price_rates
        if rate.capability is binding.capability
        and rate.variant_key == binding.variant_key
    )
    snapshot_checksum = _draft_test_snapshot_checksum(binding, rates)
    revision = db.scalar(
        select(FamilyModelConfigRevision).where(
            FamilyModelConfigRevision.family_id == command.family_id,
            FamilyModelConfigRevision.config_checksum == snapshot_checksum,
        )
    )
    if revision is None:
        # The draft may carry a legacy/stale base revision pointer.  Test
        # snapshots are disposable and must never copy that foreign ID into a
        # restrictive self-FK; prefer a verified family-owned active revision
        # and otherwise leave the parent unset.
        base_revision_id = validation.payload.base_config_revision_id
        if isinstance(base_revision_id, str):
            verified_base = get_config_revision(
                db,
                family_id=command.family_id,
                config_revision_id=base_revision_id,
            )
            base_revision_id = verified_base.id if verified_base is not None else None
        else:
            base_revision_id = None
        revision = FamilyModelConfigRevision(
            id=create_id("family-model-test-revision"),
            family_id=command.family_id,
            version_number=_next_test_revision_number(
                db, family_id=command.family_id
            ),
            base_revision_id=base_revision_id,
            config_checksum=snapshot_checksum,
            status=FamilyModelConfigRevisionStatus.SUPERSEDED,
            search_profile_id=None,
            change_note="能力测试配置快照",
            published_by=command.actor_user_id,
        )
        db.add(revision)
        db.flush()
        db.add(
            FamilyModelCapabilityBinding(
                id=create_id("family-model-test-binding"),
                family_id=command.family_id,
                config_revision_id=revision.id,
                capability=binding.capability,
                variant_key=binding.variant_key,
                enabled=True,
                provider_profile_id=binding.provider_profile_id,
                provider_profile_version_id=binding.provider_profile_version_id,
                requested_model=binding.requested_model,
                options_json=dict(binding.options),
                billing_scheme_key=binding.billing_scheme_key,
                identity_checksum=binding.identity_checksum,
            )
        )
        db.flush()

        supplied_meters = {rate.meter for rate in rates}
        if (
            supplied_meters == binding.billable_meters
            and len(rates) == len(binding.billable_meters)
        ):
            rate_checksum = price_checksum(rates)
            now = dependencies.now()
            price = ModelUsagePriceVersion(
                id=create_id("family-model-test-price"),
                family_id=command.family_id,
                config_revision_id=revision.id,
                base_price_version_id=None,
                purpose=FamilyModelPricePurpose.ACTIVE,
                published_by=command.actor_user_id,
                version_number=next_price_version_number(db),
                status="published",
                effective_from=now,
                reviewed_at=now,
                source_ref="family-model-draft-capability-test",
                change_note="能力测试价格快照",
                operator=command.actor_user_id,
                change_ticket=None,
                manifest_checksum=rate_checksum,
                model_aliases_json={
                    f"{rate.provider}:{alias}": rate.billing_model
                    for rate in rates
                    for alias in rate.reported_model_aliases
                },
                fx_rates_json={
                    "CNY": "1",
                    **{
                        rate.source_currency: format_decimal_fixed(rate.fx_to_cny)
                        for rate in rates
                    },
                },
            )
            db.add(price)
            db.flush()
            insert_family_price_rates(
                db,
                price_version=price,
                rates=rates,
            )

    resolver = FamilyModelConfigurationResolver(
        db,
        cipher=dependencies.cipher,
        network_policy=dependencies.network_policy,
    )
    return resolver.resolve_revision(
        command.family_id,
        revision.id,
        command.capability,
        command.variant_key,
    )


def run_family_capability_test(
    db: Session,
    command: CapabilityTestCommand,
    *,
    dependencies: CapabilityTestDependencies,
) -> CapabilityTestResult:
    """Run one confirmed billable test without exposing provider identity.

    The idempotency receipt is committed before the use-reservation reaches
    ``dispatching`` and before any external transport call.  Consequently a
    process crash after that point leaves a durable in-progress marker rather
    than allowing a same-key replay to send a second request.
    """

    if not command.confirm_billable:
        raise FamilyModelDraftInvalid("family_model_billable_test_confirmation_required")
    if (
        command.capability not in _ALLOWED_VARIANTS
        or command.variant_key not in _ALLOWED_VARIANTS[command.capability]
    ):
        raise FamilyModelDraftInvalid("family_model_capability_variant_invalid")

    resolver = FamilyModelConfigurationResolver(
        db,
        cipher=dependencies.cipher,
        network_policy=dependencies.network_policy,
    )
    binding = (
        resolver.resolve_active(
            command.family_id,
            command.capability,
            command.variant_key,
        )
        if command.base_draft_version_number is None
        else _materialize_draft_test_binding(
            db,
            command,
            dependencies=dependencies,
        )
    )
    fingerprint_for_key_id = lambda key_id: operation_request_fingerprint(
        dependencies.cipher.keyring,
        key_id=key_id,
        operation="family_model_capability_test",
        public_fields={
            "family_id": command.family_id,
            "capability": command.capability,
            "variant_key": command.variant_key,
            "config_revision_id": binding.config_revision_id,
            "provider_profile_id": binding.provider_profile_id,
            "provider_profile_version_id": binding.provider_profile_version_id,
        },
        secret_fields={},
    )
    claim = claim_operation(
        db,
        family_id=command.family_id,
        operation="family_model_capability_test",
        idempotency_key=command.idempotency_key,
        active_fingerprint_key_id=dependencies.cipher.active_key_id,
        fingerprint_for_key_id=fingerprint_for_key_id,
    )
    if claim.completed:
        return CapabilityTestResult.from_response_record(claim.receipt.response_json)
    if not claim.created_by_request:
        raise FamilyModelOperationInProgress()

    # This commit is the no-resend boundary.  Do not move it into the route's
    # normal final commit: remote provider work must never race an uncommitted
    # idempotency claim.
    db.commit()
    now = dependencies.now()
    credential: DispatchCredential | None = None
    provider_response: ProviderResponse | None = None
    reasoning_outcome: _LlmReasoningProbeOutcome | None = None
    probe_billable_responses: list[ProviderResponse] = []
    probe_llm_reasoning = (
        binding.capability == "llm"
        and binding.options.get("supports_reasoning_effort") is True
    )

    def _record_probe_billable_responses() -> str | None:
        last_event_id: str | None = None
        for idx, _resp in enumerate(probe_billable_responses):
            attempt_suffix = "" if idx == 0 else f":probe-{idx}"
            last_event_id = record_simple_usage(
                build_simple_usage_record_for_binding(
                    binding=binding,
                    attribution=UsageAttribution(
                        family_id=command.family_id,
                        attribution_kind=ModelUsageAttributionKind.USER,
                        actor_user_id=command.actor_user_id,
                        operation_source=ModelUsageOperationSource.INTERACTIVE,
                        logical_operation_id=f"family-model-capability-test:{claim.receipt.id}",
                    ),
                    meters=_estimate(binding).meters,
                    measurement_status=ModelUsageMeasurementStatus.ESTIMATED,
                    reported_model=binding.requested_model,
                    attempt_key=(
                        f"family-model-capability-test:{claim.receipt.id}:"
                        f"{binding.capability}:{binding.variant_key}{attempt_suffix}"
                    ),
                    dispatched_at=now,
                    completed_at=dependencies.now(),
                    estimation_reason="capability_test_probe",
                ),
                session_factory=dependencies.session_factory,
            )
        return last_event_id

    try:
        credential = resolver.resolve_dispatch_credential(binding, None)
        runner = CAPABILITY_TEST_RUNNERS[binding.capability]
        if probe_llm_reasoning:
            reasoning_outcome = _run_llm_reasoning_probe(
                binding=binding,
                credential=credential,
                transport=dependencies.transport,
                now=now,
                billable_responses=probe_billable_responses,
            )
            provider_response = reasoning_outcome.final_response
            response_status = provider_response.status_code
        else:
            provider_response = runner(
                binding=binding,
                credential=credential,
                transport=dependencies.transport,
            )
            response_status = provider_response.status_code
    except (FamilyModelSecretUnavailable, FamilyModelProviderProtocolUnsupported):
        result = _safe_result(command, status="failed", now=dependencies.now())
        return _complete_result(db, claim=claim, result=result, result_id=None)
    except Exception as exc:
        if probe_billable_responses:
            try:
                _record_probe_billable_responses()
            except Exception:
                pass
        raise FamilyModelProviderTransportError(
            "family_model_capability_test_transport_failed"
        ) from exc
    finally:
        credential = None

    # Record usage for any billable 2xx responses from a multi-step reasoning probe
    # even if a subsequent step failed with HTTP 4xx/5xx or malformed content.
    usage_event_id: str | None = None
    if probe_billable_responses:
        usage_event_id = _record_probe_billable_responses()

    if not 200 <= response_status < 300 and response_status not in {400, 401, 403, 404, 405, 406, 413, 415, 422, 429}:
        raise FamilyModelProviderTransportError("family_model_capability_test_transport_failed")

    if not 200 <= response_status < 300:
        result = _safe_result(
            command,
            status="failed",
            now=dependencies.now(),
            detail=_provider_failure_detail(provider_response)
            if provider_response is not None
            else None,
        )
        return _complete_result(db, claim=claim, result=result, result_id=usage_event_id)

    if reasoning_outcome is None:
        usage_event_id = record_simple_usage(
            build_simple_usage_record_for_binding(
                binding=binding,
                attribution=UsageAttribution(
                    family_id=command.family_id,
                    attribution_kind=ModelUsageAttributionKind.USER,
                    actor_user_id=command.actor_user_id,
                    operation_source=ModelUsageOperationSource.INTERACTIVE,
                    logical_operation_id=f"family-model-capability-test:{claim.receipt.id}",
                ),
                meters=_estimate(binding).meters,
                measurement_status=ModelUsageMeasurementStatus.ESTIMATED,
                reported_model=binding.requested_model,
                attempt_key=(
                    f"family-model-capability-test:{claim.receipt.id}:"
                    f"{binding.capability}:{binding.variant_key}"
                ),
                dispatched_at=now,
                completed_at=dependencies.now(),
                estimation_reason="capability_test_probe",
            ),
            session_factory=dependencies.session_factory,
        )

    # A 2xx request may have been billed even when its content is unusable.
    # Keep the recorded event, but never label that capability test successful.
    try:
        if reasoning_outcome is not None and reasoning_outcome.content_invalid:
            raise ValueError("probe_content_invalid")
        preview = None
        detected_embedding_dimensions: int | None = None
        if binding.capability == "tts" and provider_response is not None:
            preview = audio_preview(binding, provider_response, dependencies.transport)
        if binding.capability == "embedding" and provider_response is not None:
            detected_embedding_dimensions = inspect_embedding_probe_dimensions(
                binding, provider_response
            )
            configured_dimensions = int(binding.options["dimensions"])
            if (
                detected_embedding_dimensions is not None
                and detected_embedding_dimensions != configured_dimensions
            ):
                result = replace(
                    _safe_result(
                        command,
                        status="failed",
                        now=dependencies.now(),
                        detail=(
                            f"服务返回 {detected_embedding_dimensions} 维向量，"
                            f"与当前配置的 {configured_dimensions} 维不一致；"
                            f"可一键采用实测维度 {detected_embedding_dimensions} 维。"
                        ),
                    ),
                    detected_embedding_dimensions=detected_embedding_dimensions,
                )
                return _complete_result(db, claim=claim, result=result, result_id=usage_event_id)
        detail = (
            "已收到当前音色的音频数据。"
            if preview
            else probe_response_detail(binding, provider_response, dependencies.transport)
            if provider_response is not None
            else "能力测试已完成。"
        )
        detected_profile = (
            reasoning_outcome.detected_profile
            if reasoning_outcome is not None
            else None
        )
        updated_draft_version_number: int | None = None
        if detected_profile is not None:
            detail = f"{detail} {summarize_reasoning_profile_zh(detected_profile)}"
            if command.provider_profile_id is None and command.requested_model is None:
                try:
                    with db.begin_nested():
                        updated_draft_version_number = persist_probed_llm_reasoning_profile(
                            db,
                            family_id=command.family_id,
                            actor_user_id=command.actor_user_id,
                            variant_key=command.variant_key,
                            reasoning_profile=detected_profile,
                            idempotency_key=f"probe-reasoning-profile:{claim.receipt.id}",
                            cipher=dependencies.cipher,
                            network_policy=dependencies.network_policy,
                        )
                except Exception:
                    # Do not discard a valid probe result if the draft moved concurrently.
                    updated_draft_version_number = None
        result = replace(
            _safe_result(command, status="succeeded", now=dependencies.now(), detail=detail),
            audio_preview_data_url=preview,
            detected_reasoning_profile=detected_profile,
            detected_embedding_dimensions=detected_embedding_dimensions,
            updated_draft_version_number=updated_draft_version_number,
        )
    except Exception:
        result = _safe_result(
            command,
            status="failed",
            now=dependencies.now(),
            detail="服务已响应，但返回内容与功能配置不符。请检查模型能力、协议或向量维度；本次请求可能已计费。",
        )
    return _complete_result(db, claim=claim, result=result, result_id=usage_event_id)


# A named registry keeps capability additions reviewable.  Its values are the
# dispatch functions selected by ``run_family_capability_test``; callers never
# supply a function name, URL or payload.
CAPABILITY_TEST_RUNNERS: Mapping[FamilyModelCapability, Callable[..., object]] = {
    "llm": _run_http_probe,
    "image_generation": _run_http_probe,
    "stt": _run_http_probe,
    "tts": _run_http_probe,
    "embedding": _run_http_probe,
    "rerank": _run_http_probe,
}
