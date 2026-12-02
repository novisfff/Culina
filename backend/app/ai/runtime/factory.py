from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.ai.runtime.openai_chat import OpenAICompatibleChatProvider
from app.ai.runtime.openai_responses import OpenAIResponsesChatProvider
from app.ai.runtime.dashscope_chat import DashScopeChatProvider
from app.ai.runtime.types import BaseChatProvider
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.services.family_model_settings.resolver import (
    FamilyModelConfigurationResolver,
    LLMTier,
    build_dispatch_credential_resolver,
)
from app.services.family_model_settings.transport import ProviderTransport
from app.services.family_model_settings.types import ResolvedCapabilityBinding


@dataclass(frozen=True, slots=True)
class FamilyChatProviderSelection:
    """Chat providers reconstructed from one immutable family revision."""

    config_revision_id: str | None
    primary: BaseChatProvider
    fallback: BaseChatProvider | None = None
    fast: BaseChatProvider | None = None
    primary_binding: ResolvedCapabilityBinding | None = None
    fallback_binding: ResolvedCapabilityBinding | None = None
    fast_binding: ResolvedCapabilityBinding | None = None

    def provider_for_tier(self, tier: LLMTier = "primary") -> BaseChatProvider:
        if tier == "fast" and self.fast is not None:
            return self.fast
        return self.primary

    def binding_for_tier(self, tier: LLMTier = "primary") -> ResolvedCapabilityBinding | None:
        if tier == "fast" and self.fast_binding is not None:
            return self.fast_binding
        return self.primary_binding


class FixedChatProviderFactory:
    """Explicit test-only provider factory.

    Production code never accepts a global provider at application-service
    construction. Existing focused tests may still inject a deterministic
    provider through this factory without pretending it is family config.
    """

    def __init__(
        self,
        provider: BaseChatProvider,
        *,
        fast_provider: BaseChatProvider | None = None,
    ) -> None:
        self.provider = provider
        self.fast_provider = fast_provider

    def for_active_family(self, db: Session, *, family_id: str) -> FamilyChatProviderSelection:
        del db, family_id
        return FamilyChatProviderSelection(
            config_revision_id=None,
            primary=self.provider,
            fast=self.fast_provider,
        )

    def for_run_revision(
        self,
        db: Session,
        *,
        family_id: str,
        config_revision_id: str,
    ) -> FamilyChatProviderSelection:
        del db, family_id, config_revision_id
        return FamilyChatProviderSelection(
            config_revision_id=None,
            primary=self.provider,
            fast=self.fast_provider,
        )

    def for_revision_variant(
        self,
        db: Session,
        *,
        family_id: str,
        config_revision_id: str,
        variant_key: str,
    ) -> BaseChatProvider:
        del db, family_id, config_revision_id
        if variant_key == "fast" and self.fast_provider is not None:
            return self.fast_provider
        return self.provider


@dataclass(frozen=True, slots=True)
class RevisionBoundFamilyChatProviderFactory:
    """Expose one immutable configuration revision as a normal chat factory.

    Realtime cooking sessions can outlive a later Owner publication.  The
    workspace runner normally resolves an active family configuration when it
    starts a run, so this narrow wrapper redirects every resolution request to
    the session's captured revision instead.
    """

    delegate: "FamilyChatProviderFactory"
    config_revision_id: str

    def for_active_family(
        self,
        db: Session,
        *,
        family_id: str,
    ) -> FamilyChatProviderSelection:
        return self.delegate.for_run_revision(
            db,
            family_id=family_id,
            config_revision_id=self.config_revision_id,
        )

    def for_run_revision(
        self,
        db: Session,
        *,
        family_id: str,
        config_revision_id: str,
    ) -> FamilyChatProviderSelection:
        if config_revision_id != self.config_revision_id:
            raise ValueError("family_chat_revision_bound_factory_mismatch")
        return self.delegate.for_run_revision(
            db,
            family_id=family_id,
            config_revision_id=self.config_revision_id,
        )

    def for_revision_variant(
        self,
        db: Session,
        *,
        family_id: str,
        config_revision_id: str,
        variant_key: str,
    ) -> BaseChatProvider:
        if config_revision_id != self.config_revision_id:
            raise ValueError("family_chat_revision_bound_factory_mismatch")
        return self.delegate.for_revision_variant(
            db,
            family_id=family_id,
            config_revision_id=self.config_revision_id,
            variant_key=variant_key,
        )


class FamilyChatProviderFactory:
    """Build short-lived LLM providers from family-owned configuration only."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Session] = SessionLocal,
        resolver_factory: Callable[[Session], FamilyModelConfigurationResolver] | None = None,
        transport_factory: Callable[[FamilyModelConfigurationResolver], ProviderTransport] | None = None,
        settings_factory: Callable[[], object] = get_settings,
    ) -> None:
        self.session_factory = session_factory
        self._resolver_factory = resolver_factory or (lambda db: FamilyModelConfigurationResolver(db))
        self._transport_factory = transport_factory
        self._settings_factory = settings_factory

    def resolver(self, db: Session) -> FamilyModelConfigurationResolver:
        return self._resolver_factory(db)

    def for_active_family(self, db: Session, *, family_id: str) -> FamilyChatProviderSelection:
        resolver = self.resolver(db)
        primary = resolver.resolve_active(family_id, "llm", "primary")
        fallback = resolver.optional_revision_variant(
            family_id,
            primary.config_revision_id,
            "llm",
            "fallback",
        )
        fast = resolver.optional_revision_variant(
            family_id,
            primary.config_revision_id,
            "llm",
            "fast",
        )
        return self._build(resolver, primary=primary, fallback=fallback, fast=fast)

    def for_run_revision(
        self,
        db: Session,
        *,
        family_id: str,
        config_revision_id: str,
    ) -> FamilyChatProviderSelection:
        resolver = self.resolver(db)
        primary = resolver.resolve_revision(
            family_id,
            config_revision_id,
            "llm",
            "primary",
        )
        fallback = resolver.optional_revision_variant(
            family_id,
            config_revision_id,
            "llm",
            "fallback",
        )
        fast = resolver.optional_revision_variant(
            family_id,
            config_revision_id,
            "llm",
            "fast",
        )
        return self._build(resolver, primary=primary, fallback=fallback, fast=fast)

    def for_revision_variant(
        self,
        db: Session,
        *,
        family_id: str,
        config_revision_id: str,
        variant_key: str,
    ) -> BaseChatProvider:
        resolver = self.resolver(db)
        binding = resolver.resolve_revision(
            family_id,
            config_revision_id,
            "llm",
            variant_key,
        )
        return self._provider_for_binding(resolver, binding)

    def _build(
        self,
        resolver: FamilyModelConfigurationResolver,
        *,
        primary: ResolvedCapabilityBinding,
        fallback: ResolvedCapabilityBinding | None,
        fast: ResolvedCapabilityBinding | None = None,
    ) -> FamilyChatProviderSelection:
        primary_provider = self._provider_for_binding(resolver, primary)
        fallback_provider = (
            self._provider_for_binding(resolver, fallback) if fallback is not None else None
        )
        fast_provider = (
            self._provider_for_binding(resolver, fast) if fast is not None else None
        )
        if fallback_provider is not None:
            if type(primary_provider) is not type(fallback_provider):
                # The configuration schema currently has one LLM request
                # protocol per revision. Failing closed is safer than sending
                # a Responses payload to a Chat-Completions endpoint.
                raise ValueError("family_model_llm_fallback_protocol_mismatch")
            setattr(primary_provider, "fallback_provider", fallback_provider)
        return FamilyChatProviderSelection(
            config_revision_id=primary.config_revision_id,
            primary=primary_provider,
            fallback=fallback_provider,
            fast=fast_provider,
            primary_binding=primary,
            fallback_binding=fallback,
            fast_binding=fast,
        )

    def _provider_for_binding(
        self,
        resolver: FamilyModelConfigurationResolver,
        binding: ResolvedCapabilityBinding,
    ) -> BaseChatProvider:
        settings = self._settings_factory()
        transport = (
            self._transport_factory(resolver)
            if self._transport_factory is not None
            else ProviderTransport.from_settings(settings, policy=resolver.network_policy)
        )
        resolve_dispatch_credential = build_dispatch_credential_resolver(
            resolver,
            session_factory=self.session_factory,
            resolver_factory=self._resolver_factory,
            default_session_factory=SessionLocal,
        )
        constructor: type[OpenAICompatibleChatProvider] | type[OpenAIResponsesChatProvider] | type[DashScopeChatProvider]
        # Adapter-owned profile options are immutable. The public schema does
        # not expose this protocol knob yet, but keeping the choice bound to the
        # revision lets an already-published internal profile stay reproducible.
        if binding.adapter_kind == "dashscope":
            return DashScopeChatProvider(
                binding=binding,
                transport=transport,
                resolve_dispatch_credential=resolve_dispatch_credential,
                usage_session_factory=self.session_factory,
            )
        if binding.options.get("runtime_protocol") == "responses":
            constructor = OpenAIResponsesChatProvider
        else:
            constructor = OpenAICompatibleChatProvider
        return constructor(
            binding=binding,
            transport=transport,
            resolve_dispatch_credential=resolve_dispatch_credential,
            usage_session_factory=self.session_factory,
        )


def build_chat_provider(*args: Any, **kwargs: Any) -> BaseChatProvider:
    """Removed global-provider entry point.

    Keeping a hard failure instead of a silent environment fallback makes stale
    callers visible during the staged cutover.
    """

    del args, kwargs
    raise RuntimeError("family_chat_provider_factory_required")
