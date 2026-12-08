"""Safe, family-scoped capability status for every signed-in member.

This module deliberately projects only operational capability state.  Provider
profiles, endpoint URLs, model names, price identities and credential metadata
remain Owner-only configuration data and must not be added to this response.
"""

from __future__ import annotations

from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import FamilyModelSearchProfileStatus
from app.models.family_model_settings import (
    FamilyModelCapabilityBinding,
    FamilySearchProfile,
)
from app.repos.family_model_settings.profiles import get_family_model_settings
from app.services.family_model_settings.reasoning_profile import (
    compute_member_thinking_capabilities,
)
from app.services.model_usage.simple_recorder import get_model_usage_mode
from app.services.search.vector_store import is_search_vector_backend_enabled


MemberCapabilityState = Literal[
    "available",
    "unavailable",
    "provisioning",
    "failed",
    "budget_blocked",
]

_CAPABILITIES = (
    "llm",
    "image_generation",
    "stt",
    "tts",
    "embedding",
    "rerank",
)


def _active_search_state(
    db: Session,
    *,
    family_id: str,
    active_search_profile_id: str | None,
) -> MemberCapabilityState:
    """Return a coarse Embedding state without leaking the profile identity."""

    profile: FamilySearchProfile | None = None
    if active_search_profile_id:
        profile = db.scalar(
            select(FamilySearchProfile).where(
                FamilySearchProfile.family_id == family_id,
                FamilySearchProfile.id == active_search_profile_id,
            )
        )
    if profile is None:
        # A first provision or replacement has no active pointer yet.  Members
        # may see that semantic search is being prepared, but not which model
        # or provider is doing that work.
        profile = db.scalar(
            select(FamilySearchProfile)
            .where(
                FamilySearchProfile.family_id == family_id,
                FamilySearchProfile.status.in_(
                    (
                        FamilyModelSearchProfileStatus.PROVISIONING,
                        FamilyModelSearchProfileStatus.FAILED,
                    )
                ),
            )
            .order_by(FamilySearchProfile.created_at.desc(), FamilySearchProfile.id.desc())
        )
    if profile is None:
        return "unavailable"
    if profile.status is FamilyModelSearchProfileStatus.ACTIVE:
        return "available"
    if profile.status is FamilyModelSearchProfileStatus.PROVISIONING:
        return "provisioning"
    if profile.status is FamilyModelSearchProfileStatus.FAILED:
        return "failed"
    return "unavailable"


def project_member_safe_ai_status(
    db: Session,
    *,
    family_id: str,
) -> dict[str, object]:
    """Project the active family configuration into a Member-safe contract.

    The input family id always comes from the authenticated membership.  This
    function never resolves an endpoint or decrypts a credential, so its
    output remains safe for any active family member.
    """

    states: dict[str, MemberCapabilityState] = {
        capability: "unavailable" for capability in _CAPABILITIES
    }
    settings = get_family_model_settings(db, family_id=family_id)
    usage_mode = get_model_usage_mode()
    if settings is None or settings.active_config_revision_id is None:
        return {
            "configured": False,
            "enabled": False,
            "supports_vision": False,
            "available_thinking_tiers": [],
            "default_thinking_tier": "standard",
            "supports_reasoning_preview": False,
            "status": "not_configured",
            "detail": "家庭 AI 服务尚未配置。",
            "capabilities": states,
            "usage_mode": usage_mode,
        }

    bindings = tuple(
        db.scalars(
            select(FamilyModelCapabilityBinding).where(
                FamilyModelCapabilityBinding.family_id == family_id,
                FamilyModelCapabilityBinding.config_revision_id
                == settings.active_config_revision_id,
            )
        )
    )
    primary_llm: FamilyModelCapabilityBinding | None = None
    fast_llm: FamilyModelCapabilityBinding | None = None
    for binding in bindings:
        capability = binding.capability.value
        if capability not in states:
            continue
        if capability == "embedding":
            # A published embedding binding becomes available only after the
            # matching family search profile is active.
            states[capability] = (
                _active_search_state(
                    db,
                    family_id=family_id,
                    active_search_profile_id=settings.active_search_profile_id,
                )
                if binding.enabled and is_search_vector_backend_enabled()
                else "unavailable"
            )
            continue
        if capability == "llm":
            if binding.variant_key == "primary":
                primary_llm = binding
                states["llm"] = "available" if binding.enabled else "unavailable"
            elif binding.variant_key == "fast":
                fast_llm = binding
            continue
        if binding.enabled:
            states[capability] = "available"

    enabled = states["llm"] == "available"
    supports_vision = bool(
        enabled
        and primary_llm is not None
        and isinstance(primary_llm.options_json, dict)
        and primary_llm.options_json.get("supports_vision") is True
    )
    (
        available_thinking_tiers,
        default_thinking_tier,
        supports_reasoning_preview,
    ) = compute_member_thinking_capabilities(
        primary_enabled=bool(enabled and primary_llm is not None),
        primary_provider_profile_id=primary_llm.provider_profile_id if primary_llm is not None else None,
        primary_requested_model=primary_llm.requested_model if primary_llm is not None else "",
        primary_options=primary_llm.options_json if primary_llm is not None else None,
        fast_enabled=bool(fast_llm is not None and fast_llm.enabled),
        fast_provider_profile_id=fast_llm.provider_profile_id if fast_llm is not None else None,
        fast_requested_model=fast_llm.requested_model if fast_llm is not None else "",
        fast_options=fast_llm.options_json if fast_llm is not None else None,
    )
    if enabled:
        status: Literal["ready", "not_configured", "disabled", "degraded"] = "ready"
        detail = "家庭 AI 服务已就绪。"
    elif any(state in {"failed", "budget_blocked"} for state in states.values()):
        status = "degraded"
        detail = "家庭 AI 服务部分不可用。"
    else:
        status = "disabled"
        detail = "家庭 AI 服务尚未启用。"

    return {
        "configured": True,
        "enabled": enabled,
        "supports_vision": supports_vision,
        "available_thinking_tiers": available_thinking_tiers,
        "default_thinking_tier": default_thinking_tier,
        "supports_reasoning_preview": supports_reasoning_preview,
        "status": status,
        "detail": detail,
        "capabilities": states,
        "usage_mode": usage_mode,
    }
