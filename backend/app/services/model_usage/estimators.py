from __future__ import annotations

from decimal import Decimal

from app.core.enums import (
    ModelUsageMeter,
    ModelUsageMeterRole,
    ModelUsageQuantitySource,
)
from app.services.model_usage.decimal_math import quantize_quantity
from app.services.model_usage.errors import ModelUsageContractError
from app.services.model_usage.types import UsageEstimate, UsageMeterQuantity


def _positive_integer(value: int, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ModelUsageContractError(f"{field}_must_be_positive_integer")
    return value


def _non_negative_integer(value: int, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ModelUsageContractError(f"{field}_must_be_non_negative_integer")
    return value


def _quantity(
    meter: ModelUsageMeter,
    value: Decimal | int,
    *,
    role: ModelUsageMeterRole,
) -> UsageMeterQuantity:
    decimal = value if isinstance(value, Decimal) else Decimal(value)
    try:
        normalized = quantize_quantity(decimal)
    except (TypeError, ValueError) as exc:
        raise ModelUsageContractError("invalid_estimate_quantity") from exc
    return UsageMeterQuantity(
        meter=meter,
        quantity=normalized,
        meter_role=role,
        quantity_source=ModelUsageQuantitySource.ESTIMATED,
    )


def estimate_llm(
    *,
    input_tokens: int,
    cached_input_tokens: int,
    max_output_tokens: int | None,
) -> UsageEstimate:
    _positive_integer(input_tokens, field="input_tokens")
    _non_negative_integer(cached_input_tokens, field="cached_input_tokens")
    if cached_input_tokens > input_tokens:
        raise ModelUsageContractError("cached_input_exceeds_input")
    if max_output_tokens is None:
        raise ModelUsageContractError("llm_output_cap_required")
    _positive_integer(max_output_tokens, field="max_output_tokens")
    uncached = input_tokens - cached_input_tokens
    return UsageEstimate(
        meters=(
            _quantity(
                ModelUsageMeter.INPUT_TOKENS,
                input_tokens,
                role=ModelUsageMeterRole.INFORMATIONAL,
            ),
            _quantity(
                ModelUsageMeter.UNCACHED_INPUT_TOKENS,
                uncached,
                role=ModelUsageMeterRole.BILLABLE,
            ),
            _quantity(
                ModelUsageMeter.CACHED_INPUT_TOKENS,
                cached_input_tokens,
                role=ModelUsageMeterRole.BILLABLE,
            ),
            _quantity(
                ModelUsageMeter.OUTPUT_TOKENS,
                max_output_tokens,
                role=ModelUsageMeterRole.BILLABLE,
            ),
            _quantity(
                ModelUsageMeter.TOTAL_TOKENS,
                input_tokens + max_output_tokens,
                role=ModelUsageMeterRole.INFORMATIONAL,
            ),
        )
    )


def estimate_embedding(*, token_count: int) -> UsageEstimate:
    _positive_integer(token_count, field="token_count")
    return UsageEstimate(
        meters=(
            _quantity(ModelUsageMeter.EMBEDDING_TOKENS, token_count, role=ModelUsageMeterRole.BILLABLE),
            _quantity(ModelUsageMeter.REQUEST_UNITS, 1, role=ModelUsageMeterRole.INFORMATIONAL),
        )
    )


def estimate_rerank(
    *,
    input_tokens: int,
    billing_scheme_key: str = "rerank-token-v1",
) -> UsageEstimate:
    _positive_integer(input_tokens, field="input_tokens")
    if billing_scheme_key == "rerank-request-v1":
        return UsageEstimate(
            meters=(
                _quantity(
                    ModelUsageMeter.RERANK_REQUESTS,
                    1,
                    role=ModelUsageMeterRole.BILLABLE,
                ),
                _quantity(
                    ModelUsageMeter.INPUT_TOKENS,
                    input_tokens,
                    role=ModelUsageMeterRole.INFORMATIONAL,
                ),
            )
        )
    return UsageEstimate(
        meters=(
            _quantity(
                ModelUsageMeter.INPUT_TOKENS,
                input_tokens,
                role=ModelUsageMeterRole.BILLABLE,
            ),
        )
    )


def estimate_stt(*, duration_seconds: Decimal) -> UsageEstimate:
    if not isinstance(duration_seconds, Decimal) or duration_seconds <= 0:
        raise ModelUsageContractError("duration_seconds_must_be_positive")
    return UsageEstimate(
        meters=(
            _quantity(ModelUsageMeter.AUDIO_INPUT_SECONDS, duration_seconds, role=ModelUsageMeterRole.BILLABLE),
        )
    )


def estimate_tts(*, character_count: int) -> UsageEstimate:
    _positive_integer(character_count, field="character_count")
    return UsageEstimate(
        meters=(
            _quantity(ModelUsageMeter.TTS_CHARACTERS, character_count, role=ModelUsageMeterRole.BILLABLE),
        )
    )


def estimate_image_generation(
    *,
    image_count: int,
    include_request_fee: bool = False,
) -> UsageEstimate:
    _positive_integer(image_count, field="image_count")
    if not isinstance(include_request_fee, bool):
        raise ModelUsageContractError("image_request_fee_flag_invalid")
    meters = [
        _quantity(ModelUsageMeter.GENERATED_IMAGES, image_count, role=ModelUsageMeterRole.BILLABLE),
    ]
    if include_request_fee:
        meters.append(
            _quantity(ModelUsageMeter.REQUEST_UNITS, 1, role=ModelUsageMeterRole.BILLABLE)
        )
    return UsageEstimate(
        meters=tuple(meters)
    )
