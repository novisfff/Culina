from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from types import MappingProxyType
from typing import Mapping, Sequence

from app.core.enums import (
    ModelUsageAttributionKind,
    ModelUsageCapability,
    ModelUsageMeter,
    ModelUsageMeterRole,
    ModelUsageOperationSource,
    ModelUsageQuantitySource,
)
from app.services.model_usage.decimal_math import quantize_quantity
from app.services.model_usage.errors import ModelUsageContractError


@dataclass(frozen=True, slots=True)
class CapabilityMeterContract:
    capability: ModelUsageCapability
    meter: ModelUsageMeter
    canonical_unit: str
    integer_only: bool


def _meter_contract(
    capability: ModelUsageCapability,
    meter: ModelUsageMeter,
    canonical_unit: str,
    *,
    integer_only: bool = True,
) -> CapabilityMeterContract:
    return CapabilityMeterContract(
        capability=capability,
        meter=meter,
        canonical_unit=canonical_unit,
        integer_only=integer_only,
    )


_CAPABILITY_METERS: tuple[CapabilityMeterContract, ...] = (
    _meter_contract(ModelUsageCapability.LLM, ModelUsageMeter.INPUT_TOKENS, "tokens"),
    _meter_contract(ModelUsageCapability.LLM, ModelUsageMeter.UNCACHED_INPUT_TOKENS, "tokens"),
    _meter_contract(ModelUsageCapability.LLM, ModelUsageMeter.CACHED_INPUT_TOKENS, "tokens"),
    _meter_contract(ModelUsageCapability.LLM, ModelUsageMeter.OUTPUT_TOKENS, "tokens"),
    _meter_contract(ModelUsageCapability.LLM, ModelUsageMeter.TOTAL_TOKENS, "tokens"),
    _meter_contract(ModelUsageCapability.LLM, ModelUsageMeter.REQUEST_UNITS, "requests"),
    _meter_contract(ModelUsageCapability.EMBEDDING, ModelUsageMeter.EMBEDDING_TOKENS, "tokens"),
    _meter_contract(ModelUsageCapability.EMBEDDING, ModelUsageMeter.REQUEST_UNITS, "requests"),
    _meter_contract(ModelUsageCapability.RERANK, ModelUsageMeter.INPUT_TOKENS, "tokens"),
    _meter_contract(ModelUsageCapability.RERANK, ModelUsageMeter.RERANK_REQUESTS, "requests"),
    _meter_contract(ModelUsageCapability.RERANK, ModelUsageMeter.RERANK_DOCUMENTS, "documents"),
    _meter_contract(ModelUsageCapability.RERANK, ModelUsageMeter.REQUEST_UNITS, "requests"),
    _meter_contract(
        ModelUsageCapability.STT,
        ModelUsageMeter.AUDIO_INPUT_SECONDS,
        "seconds",
        integer_only=False,
    ),
    _meter_contract(ModelUsageCapability.STT, ModelUsageMeter.AUDIO_INPUT_TOKENS, "tokens"),
    _meter_contract(ModelUsageCapability.STT, ModelUsageMeter.REQUEST_UNITS, "requests"),
    _meter_contract(
        ModelUsageCapability.TTS,
        ModelUsageMeter.AUDIO_OUTPUT_SECONDS,
        "seconds",
        integer_only=False,
    ),
    _meter_contract(ModelUsageCapability.TTS, ModelUsageMeter.AUDIO_OUTPUT_TOKENS, "tokens"),
    _meter_contract(ModelUsageCapability.TTS, ModelUsageMeter.TTS_CHARACTERS, "characters"),
    _meter_contract(ModelUsageCapability.TTS, ModelUsageMeter.TTS_TOKENS, "tokens"),
    _meter_contract(ModelUsageCapability.TTS, ModelUsageMeter.REQUEST_UNITS, "requests"),
    _meter_contract(
        ModelUsageCapability.REALTIME_AUDIO,
        ModelUsageMeter.AUDIO_INPUT_SECONDS,
        "seconds",
        integer_only=False,
    ),
    _meter_contract(
        ModelUsageCapability.REALTIME_AUDIO,
        ModelUsageMeter.AUDIO_OUTPUT_SECONDS,
        "seconds",
        integer_only=False,
    ),
    _meter_contract(ModelUsageCapability.REALTIME_AUDIO, ModelUsageMeter.AUDIO_INPUT_TOKENS, "tokens"),
    _meter_contract(ModelUsageCapability.REALTIME_AUDIO, ModelUsageMeter.AUDIO_OUTPUT_TOKENS, "tokens"),
    _meter_contract(ModelUsageCapability.REALTIME_AUDIO, ModelUsageMeter.TTS_CHARACTERS, "characters"),
    _meter_contract(ModelUsageCapability.REALTIME_AUDIO, ModelUsageMeter.REQUEST_UNITS, "requests"),
    _meter_contract(
        ModelUsageCapability.IMAGE_GENERATION,
        ModelUsageMeter.GENERATED_IMAGES,
        "images",
    ),
    _meter_contract(ModelUsageCapability.IMAGE_GENERATION, ModelUsageMeter.REQUEST_UNITS, "requests"),
)

CAPABILITY_METER_CONTRACTS: Mapping[
    tuple[ModelUsageCapability, ModelUsageMeter], CapabilityMeterContract
] = MappingProxyType(
    {(contract.capability, contract.meter): contract for contract in _CAPABILITY_METERS}
)


def capability_meter_contract(
    capability: ModelUsageCapability,
    meter: ModelUsageMeter,
) -> CapabilityMeterContract:
    return CAPABILITY_METER_CONTRACTS[(capability, meter)]


def validate_usage_meter_quantities(
    capability: ModelUsageCapability,
    meters: Sequence[UsageMeterQuantity],
) -> tuple[UsageMeterQuantity, ...]:
    seen: set[ModelUsageMeter] = set()
    validated: list[UsageMeterQuantity] = []
    for line in meters:
        if line.meter in seen:
            raise ModelUsageContractError("duplicate_usage_meter")
        seen.add(line.meter)
        try:
            contract = capability_meter_contract(capability, line.meter)
        except KeyError as exc:
            raise ModelUsageContractError("meter_not_supported_for_capability") from exc
        try:
            quantity = quantize_quantity(line.quantity)
        except (TypeError, ValueError, ArithmeticError) as exc:
            raise ModelUsageContractError("meter_quantity_invalid") from exc
        if quantity != line.quantity:
            raise ModelUsageContractError("meter_quantity_precision_invalid")
        if contract.integer_only and quantity != quantity.to_integral_value():
            raise ModelUsageContractError("meter_quantity_integer_required")
        validated.append(replace(line, quantity=quantity))
    return tuple(validated)


@dataclass(frozen=True, slots=True)
class UsageAttribution:
    family_id: str
    attribution_kind: ModelUsageAttributionKind
    actor_user_id: str | None
    operation_source: ModelUsageOperationSource
    logical_operation_id: str

    def __post_init__(self) -> None:
        if self.attribution_kind is ModelUsageAttributionKind.USER and not self.actor_user_id:
            raise ValueError("user attribution requires actor_user_id")
        if (
            self.attribution_kind is ModelUsageAttributionKind.SYSTEM
            and self.actor_user_id is not None
        ):
            raise ValueError("system attribution cannot carry actor_user_id")


@dataclass(frozen=True, slots=True)
class UsageContext:
    attribution: UsageAttribution
    capability: ModelUsageCapability
    provider: str
    requested_model: str
    billing_model: str
    variant_key: str
    operation_kind: str
    attempt_key: str
    client_attempt_id: str
    config_revision_id: str | None = None
    provider_profile_id: str | None = None
    provider_profile_version_id: str | None = None
    search_profile_id: str | None = None
    explicit_price_version_id: str | None = None

    def for_capability(self, capability: ModelUsageCapability) -> UsageContext:
        return replace(self, capability=capability)


@dataclass(frozen=True, slots=True)
class UsageMeterQuantity:
    meter: ModelUsageMeter
    quantity: Decimal
    meter_role: ModelUsageMeterRole
    quantity_source: ModelUsageQuantitySource


@dataclass(frozen=True, slots=True)
class UsageEstimate:
    meters: Sequence[UsageMeterQuantity]

    def __post_init__(self) -> None:
        object.__setattr__(self, "meters", tuple(self.meters))

    def quantity(self, meter: ModelUsageMeter) -> Decimal:
        return sum(
            (line.quantity for line in self.meters if line.meter is meter),
            Decimal("0"),
        )
