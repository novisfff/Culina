"""LLM reasoning capability profile helpers, probing order, and wire mapping.

This module is the single source of truth for:
- Binding target fingerprinting (so stale probed profiles are invalidated when a
  binding's provider, model, protocol, or toggle changes).
- Computing member-safe available thinking tiers without leaking provider/model
  identities.
- Resolving persisted probe profiles into concrete single-turn wire parameters
  at runtime (zero runtime 4xx probing).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

AiThinkingTier = Literal["fast", "standard", "deep"]
ReasoningProtocolFlavor = Literal[
    "none",
    "reasoning_effort",
    "responses_reasoning",
    "dashscope_hybrid",
    "dashscope_toggle",
]
FastEffortValue = Literal["none", "no_think", "low", "dashscope_off", "enable_thinking_false"]
StandardEffortValue = Literal["medium", "high", "none", "no_think", "low", "dashscope_off", "enable_thinking_false"]
DeepEffortValue = Literal["high", "max", "dashscope_on"]

_VALID_THINKING_TIERS: frozenset[str] = frozenset({"fast", "standard", "deep"})
_VALID_FLAVORS: frozenset[str] = frozenset(
    {
        "none",
        "reasoning_effort",
        "responses_reasoning",
        "dashscope_hybrid",
        "dashscope_toggle",
    }
)
_VALID_FAST_EFFORTS: frozenset[str] = frozenset(
    {"none", "no_think", "low", "dashscope_off", "enable_thinking_false"}
)
_VALID_STANDARD_EFFORTS: frozenset[str] = frozenset(
    {"medium", "high", "none", "no_think", "low", "dashscope_off", "enable_thinking_false"}
)
_VALID_DEEP_EFFORTS: frozenset[str] = frozenset({"high", "max", "dashscope_on"})


@dataclass(frozen=True, slots=True)
class ResolvedReasoningWireParams:
    enable_thinking: bool | None = None
    reasoning_effort: str | None = None
    reasoning_summary: str | None = None

    @property
    def active(self) -> bool:
        if self.enable_thinking is True:
            return True
        if self.reasoning_effort and self.reasoning_effort not in {"none", "no_think"}:
            return True
        return False

    @property
    def is_deep(self) -> bool:
        return self.reasoning_effort in {"high", "max"} or self.enable_thinking is True


def normalize_thinking_tier(value: object, *, default: AiThinkingTier = "standard") -> AiThinkingTier:
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in _VALID_THINKING_TIERS:
            return cleaned  # type: ignore[return-value]
    return default


def normalized_model_basename(model_name: str) -> str:
    cleaned = str(model_name or "").strip().lower()
    return cleaned.rsplit("/", 1)[-1] if "/" in cleaned else cleaned


def reasoning_profile_target_fingerprint(
    *,
    provider_profile_id: str | None,
    requested_model: str,
    runtime_protocol: str | None,
    supports_reasoning_effort: bool,
) -> str:
    payload = {
        "provider_profile_id": str(provider_profile_id or ""),
        "requested_model": str(requested_model or "").strip(),
        "runtime_protocol": str(runtime_protocol or "chat_completions"),
        "supports_reasoning_effort": bool(supports_reasoning_effort),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def valid_reasoning_profile_dict(
    *,
    provider_profile_id: str | None,
    requested_model: str,
    options: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(options, Mapping):
        return None
    if options.get("supports_reasoning_effort") is not True:
        return None
    raw = options.get("reasoning_profile")
    if not isinstance(raw, Mapping):
        return None
    expected_fp = reasoning_profile_target_fingerprint(
        provider_profile_id=provider_profile_id,
        requested_model=requested_model,
        runtime_protocol=str(options.get("runtime_protocol") or "chat_completions"),
        supports_reasoning_effort=True,
    )
    if str(raw.get("target_fingerprint") or "") != expected_fp:
        return None
    flavor = str(raw.get("protocol_flavor") or "")
    if flavor not in _VALID_FLAVORS:
        return None
    supported = raw.get("supported") is True
    fast_effort = raw.get("fast_effort")
    standard_effort = raw.get("standard_effort")
    deep_effort = raw.get("deep_effort")
    if fast_effort is not None and fast_effort not in _VALID_FAST_EFFORTS:
        return None
    if standard_effort is not None and standard_effort not in _VALID_STANDARD_EFFORTS:
        return None
    if deep_effort is not None and deep_effort not in _VALID_DEEP_EFFORTS:
        return None
    return {
        "target_fingerprint": expected_fp,
        "supported": supported,
        "protocol_flavor": flavor,
        "fast_effort": fast_effort,
        "standard_effort": standard_effort,
        "deep_effort": deep_effort,
        "supports_summary": bool(raw.get("supports_summary")),
        "returns_reasoning_text": bool(raw.get("returns_reasoning_text")),
        "probed_at": raw.get("probed_at"),
    }


def resolve_reasoning_wire_params(
    *,
    provider_profile_id: str | None,
    requested_model: str,
    options: Mapping[str, Any] | None,
    tier: AiThinkingTier,
) -> ResolvedReasoningWireParams:
    profile = valid_reasoning_profile_dict(
        provider_profile_id=provider_profile_id,
        requested_model=requested_model,
        options=options,
    )
    if profile is None or not profile["supported"]:
        return ResolvedReasoningWireParams()

    flavor = profile["protocol_flavor"]
    if tier == "fast":
        raw_effort = profile["fast_effort"] or profile["standard_effort"]
    elif tier == "deep":
        raw_effort = profile["deep_effort"] or profile["standard_effort"]
    else:
        raw_effort = profile["standard_effort"]
    if not isinstance(raw_effort, str) or not raw_effort:
        return ResolvedReasoningWireParams()

    if flavor == "dashscope_hybrid":
        if raw_effort == "dashscope_off":
            return ResolvedReasoningWireParams(enable_thinking=False)
        return ResolvedReasoningWireParams(
            enable_thinking=True,
            reasoning_effort=raw_effort,
        )

    if flavor == "dashscope_toggle":
        if raw_effort == "dashscope_off":
            return ResolvedReasoningWireParams(enable_thinking=False)
        return ResolvedReasoningWireParams(enable_thinking=True)

    if flavor == "responses_reasoning":
        if raw_effort in {"none", "no_think"}:
            return ResolvedReasoningWireParams(reasoning_effort=raw_effort)
        return ResolvedReasoningWireParams(
            reasoning_effort=raw_effort,
            reasoning_summary="auto" if profile["supports_summary"] else None,
        )

    if flavor == "reasoning_effort":
        if raw_effort == "enable_thinking_false":
            return ResolvedReasoningWireParams(enable_thinking=False)
        return ResolvedReasoningWireParams(reasoning_effort=raw_effort)

    return ResolvedReasoningWireParams()


def compute_member_thinking_capabilities(
    *,
    primary_enabled: bool,
    primary_provider_profile_id: str | None,
    primary_requested_model: str,
    primary_options: Mapping[str, Any] | None,
    fast_enabled: bool,
    fast_provider_profile_id: str | None,
    fast_requested_model: str,
    fast_options: Mapping[str, Any] | None,
) -> tuple[list[AiThinkingTier], AiThinkingTier, bool]:
    """Project active LLM bindings into Member-safe thinking tiers.

    Never exposes model IDs, provider names, or raw wire effort strings.
    Returns (available_thinking_tiers, default_thinking_tier, supports_reasoning_preview).
    """

    if not primary_enabled:
        return [], "standard", False

    primary_profile = valid_reasoning_profile_dict(
        provider_profile_id=primary_provider_profile_id,
        requested_model=primary_requested_model,
        options=primary_options,
    )
    has_fast_model = bool(
        fast_enabled
        and fast_provider_profile_id
        and str(fast_requested_model or "").strip()
    )

    std_params = resolve_reasoning_wire_params(
        provider_profile_id=primary_provider_profile_id,
        requested_model=primary_requested_model,
        options=primary_options,
        tier="standard",
    )
    deep_params = resolve_reasoning_wire_params(
        provider_profile_id=primary_provider_profile_id,
        requested_model=primary_requested_model,
        options=primary_options,
        tier="deep",
    )
    if has_fast_model:
        fast_sig: tuple[str, ResolvedReasoningWireParams] = (
            "fast_model",
            resolve_reasoning_wire_params(
                provider_profile_id=fast_provider_profile_id,
                requested_model=fast_requested_model,
                options=fast_options,
                tier="fast",
            ),
        )
    else:
        fast_sig = (
            "primary",
            resolve_reasoning_wire_params(
                provider_profile_id=primary_provider_profile_id,
                requested_model=primary_requested_model,
                options=primary_options,
                tier="fast",
            ),
        )
    std_sig: tuple[str, ResolvedReasoningWireParams] = ("primary", std_params)
    deep_sig: tuple[str, ResolvedReasoningWireParams] = ("primary", deep_params)

    has_fast_tier = fast_sig != std_sig
    has_deep_tier = bool(primary_profile and primary_profile["supported"] and deep_sig != std_sig)

    tiers: list[AiThinkingTier] = []
    if has_fast_tier:
        tiers.append("fast")
    if has_fast_tier or has_deep_tier:
        tiers.append("standard")
    if has_deep_tier:
        tiers.append("deep")

    supports_preview = bool(
        primary_profile
        and primary_profile["supported"]
        and primary_profile["returns_reasoning_text"]
    )
    return tiers, "standard", supports_preview


def format_reasoning_effort_label(effort: str | None) -> str:
    if effort in {"none", "no_think", "dashscope_off", "enable_thinking_false"}:
        return "关闭思考"
    if effort == "dashscope_on":
        return "开启思考"
    if effort:
        return effort
    return "默认"


def summarize_reasoning_profile_zh(profile: Mapping[str, Any]) -> str:
    if not profile.get("supported"):
        return "当前模型不支持思考强度调节，对话将按常规模式运行。"

    fast_effort = profile.get("fast_effort")
    standard_effort = profile.get("standard_effort")
    deep_effort = profile.get("deep_effort")

    labels: list[str] = []
    for effort in (fast_effort, standard_effort, deep_effort):
        if not isinstance(effort, str) or not effort:
            continue
        label = format_reasoning_effort_label(effort)
        if not labels or labels[-1] != label:
            labels.append(label)

    tier_summary = " / ".join(labels) if labels else "默认"
    if profile.get("returns_reasoning_text"):
        return f"已识别思考档位：{tier_summary}（支持展示思考过程）。"
    return f"已识别思考档位：{tier_summary}（服务未返回可读思考文本，对话时仅显示思考状态）。"


def make_reasoning_profile_record(
    *,
    provider_profile_id: str | None,
    requested_model: str,
    runtime_protocol: str | None,
    supports_reasoning_effort: bool,
    supported: bool,
    protocol_flavor: ReasoningProtocolFlavor,
    fast_effort: FastEffortValue | None = None,
    standard_effort: StandardEffortValue | None = None,
    deep_effort: DeepEffortValue | None = None,
    supports_summary: bool = False,
    returns_reasoning_text: bool = False,
    probed_at: datetime | None = None,
) -> dict[str, Any]:
    return {
        "target_fingerprint": reasoning_profile_target_fingerprint(
            provider_profile_id=provider_profile_id,
            requested_model=requested_model,
            runtime_protocol=runtime_protocol,
            supports_reasoning_effort=supports_reasoning_effort,
        ),
        "supported": supported,
        "protocol_flavor": protocol_flavor,
        "fast_effort": fast_effort,
        "standard_effort": standard_effort,
        "deep_effort": deep_effort,
        "supports_summary": supports_summary,
        "returns_reasoning_text": returns_reasoning_text,
        "probed_at": probed_at.isoformat() if probed_at is not None else None,
    }
