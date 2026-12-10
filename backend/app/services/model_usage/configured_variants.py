from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core.enums import ModelUsageCapability, ModelUsageMeter
from app.models.family_model_settings import FamilyModelCapabilityBinding
from app.repos.family_model_settings.configurations import list_enabled_bindings
from app.repos.family_model_settings.profiles import get_provider_profile_version
from app.services.family_model_settings.adapter_registry import AdapterDefinition, adapter_definition
from app.services.model_usage.errors import ModelUsageContractError


class PriceManifestError(ModelUsageContractError):
    default_code = "invalid_price_manifest"


@dataclass(frozen=True, slots=True)
class ConfiguredUsageVariant:
    provider: str
    billing_model: str
    capability: ModelUsageCapability
    variant_key: str
    billing_scheme_key: str
    billable_meters: frozenset[ModelUsageMeter]
    produced_meters: frozenset[ModelUsageMeter]

    @property
    def identity(self) -> tuple[str, str, ModelUsageCapability, str, str]:
        return (
            self.provider,
            self.billing_model,
            self.capability,
            self.variant_key,
            self.billing_scheme_key,
        )


_BILLABLE_METERS_BY_CAPABILITY: dict[
    ModelUsageCapability, frozenset[ModelUsageMeter]
] = {
    ModelUsageCapability.LLM: frozenset(
        {
            ModelUsageMeter.UNCACHED_INPUT_TOKENS,
            ModelUsageMeter.CACHED_INPUT_TOKENS,
            ModelUsageMeter.OUTPUT_TOKENS,
        }
    ),
    ModelUsageCapability.IMAGE_GENERATION: frozenset(
        {ModelUsageMeter.GENERATED_IMAGES}
    ),
    ModelUsageCapability.STT: frozenset({ModelUsageMeter.AUDIO_INPUT_SECONDS}),
    ModelUsageCapability.TTS: frozenset({ModelUsageMeter.TTS_CHARACTERS}),
    ModelUsageCapability.EMBEDDING: frozenset({ModelUsageMeter.EMBEDDING_TOKENS}),
    ModelUsageCapability.RERANK: frozenset({ModelUsageMeter.INPUT_TOKENS}),
}

_PRODUCED_METERS_BY_CAPABILITY: dict[
    ModelUsageCapability, frozenset[ModelUsageMeter]
] = {
    ModelUsageCapability.LLM: frozenset(
        {
            ModelUsageMeter.INPUT_TOKENS,
            ModelUsageMeter.UNCACHED_INPUT_TOKENS,
            ModelUsageMeter.CACHED_INPUT_TOKENS,
            ModelUsageMeter.OUTPUT_TOKENS,
            ModelUsageMeter.TOTAL_TOKENS,
        }
    ),
    ModelUsageCapability.IMAGE_GENERATION: frozenset(
        {ModelUsageMeter.GENERATED_IMAGES}
    ),
    ModelUsageCapability.STT: frozenset({ModelUsageMeter.AUDIO_INPUT_SECONDS}),
    ModelUsageCapability.TTS: frozenset({ModelUsageMeter.TTS_CHARACTERS}),
    ModelUsageCapability.EMBEDDING: frozenset(
        {ModelUsageMeter.EMBEDDING_TOKENS, ModelUsageMeter.REQUEST_UNITS}
    ),
    ModelUsageCapability.RERANK: frozenset(
        {ModelUsageMeter.INPUT_TOKENS, ModelUsageMeter.RERANK_REQUESTS}
    ),
}


def billable_meters_for_binding(
    capability: ModelUsageCapability,
    billing_scheme_key: str | None = None,
) -> frozenset[ModelUsageMeter]:
    if (
        capability is ModelUsageCapability.RERANK
        and billing_scheme_key == "rerank-request-v1"
    ):
        return frozenset({ModelUsageMeter.RERANK_REQUESTS})
    return _BILLABLE_METERS_BY_CAPABILITY[capability]


def validate_configured_variant(
    variant: ConfiguredUsageVariant,
) -> ConfiguredUsageVariant:
    if not variant.provider or not variant.billing_model or not variant.variant_key:
        raise PriceManifestError("configured_variant_identity_required")
    if not variant.billing_scheme_key or not variant.billable_meters:
        raise PriceManifestError("configured_variant_scheme_required")
    if not variant.billable_meters <= variant.produced_meters:
        raise PriceManifestError("billable_meter_not_produced")
    return variant


def configured_variant_from_binding(
    binding: FamilyModelCapabilityBinding,
    definition: AdapterDefinition,
) -> ConfiguredUsageVariant:
    """Build one stable ledger variant from an immutable capability binding.

    A provider profile's opaque, family-owned ID is deliberately the ledger
    provider identity.  Endpoint and credential changes therefore cannot
    accidentally merge usage from two families or two provider profiles that
    happen to use the same adapter kind.
    """

    if (
        not binding.enabled
        or binding.provider_profile_id is None
        or binding.provider_profile_version_id is None
        or not binding.requested_model
        or not binding.billing_scheme_key
    ):
        raise PriceManifestError("configured_binding_identity_required")
    if (
        binding.capability.value not in definition.capabilities
        or binding.billing_scheme_key
        not in definition.billing_schemes.get(binding.capability.value, ())
    ):
        # The caller validates the actual profile auth mode as well.  Keeping
        # this structural check here makes a corrupted immutable binding fail
        # closed even when no provider request is attempted.
        raise PriceManifestError("configured_binding_adapter_unsupported")

    billable = billable_meters_for_binding(
        binding.capability,
        binding.billing_scheme_key,
    )
    produced = _PRODUCED_METERS_BY_CAPABILITY[binding.capability]
    return ConfiguredUsageVariant(
        provider=binding.provider_profile_id,
        billing_model=binding.requested_model,
        capability=binding.capability,
        variant_key=binding.variant_key,
        billing_scheme_key=binding.billing_scheme_key,
        billable_meters=billable,
        produced_meters=produced,
    )


def configured_usage_variants(
    db: Session,
    *,
    family_id: str,
    config_revision_id: str,
) -> tuple[ConfiguredUsageVariant, ...]:
    """Return enabled family variants for one immutable configuration revision.

    The function intentionally accepts neither ``Settings`` nor a provider
    environment name.  Runtime callers must choose a family/revision before
    they can obtain a billable provider identity.
    """

    variants: list[ConfiguredUsageVariant] = []
    for binding in list_enabled_bindings(
        db,
        family_id=family_id,
        config_revision_id=config_revision_id,
    ):
        if (
            binding.provider_profile_id is None
            or binding.provider_profile_version_id is None
        ):
            raise PriceManifestError("configured_binding_identity_required")
        profile_version = get_provider_profile_version(
            db,
            family_id=family_id,
            profile_id=binding.provider_profile_id,
            profile_version_id=binding.provider_profile_version_id,
        )
        if profile_version is None:
            raise PriceManifestError("configured_binding_profile_not_found")
        definition = adapter_definition(profile_version.adapter_kind)
        if not definition.supports(
            capability=binding.capability.value,
            auth_mode=profile_version.auth_mode,
            billing_scheme_key=binding.billing_scheme_key,
        ):
            raise PriceManifestError("configured_binding_adapter_unsupported")
        variants.append(
            validate_configured_variant(configured_variant_from_binding(binding, definition))
        )
    return tuple(variants)
