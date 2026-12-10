from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import logging
from typing import Any, Callable, Literal, Sequence

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.enums import (
    ModelUsageCapability,
    ModelUsageExecutionCertainty,
    ModelUsageMeasurementStatus,
    ModelUsageMeter,
    ModelUsageMeterRole,
    ModelUsagePricingStatus,
    ModelUsageProviderOutcome,
    ModelUsageQuantitySource,
)
from app.core.utils import create_id, utcnow
from app.db.session import SessionLocal
from app.models.family_model_settings import FamilyModelSettings, FamilySearchProfile
from app.models.model_usage import (
    ModelUsageEvent,
    ModelUsageEventMeter,
    ModelUsagePriceRate,
    ModelUsagePriceVersion,
)
from app.repos.model_usage.catalog import (
    get_candidate_search_price_version,
    get_complete_active_family_price_version,
    list_active_family_price_versions,
    price_rates_for_variant,
)
from app.services.family_model_settings.types import (
    ResolvedCapabilityBinding,
    ResolvedSearchProfile,
)
from app.services.model_usage.decimal_math import (
    CNY_QUANTUM,
    exact_line_cost,
    quantize_quantity,
)
from app.services.model_usage.periods import require_aware_utc, shanghai_billing_period
from app.services.model_usage.subjects import resolve_subject
from app.services.model_usage.types import UsageAttribution, UsageMeterQuantity

logger = logging.getLogger(__name__)

ModelUsageMode = Literal["off", "simple"]


def get_model_usage_mode(settings: Any | None = None) -> ModelUsageMode:
    resolved = settings if settings is not None else get_settings()
    raw = str(getattr(resolved, "model_usage_mode", "simple") or "simple").strip().lower()
    return "off" if raw == "off" else "simple"


def is_model_usage_enabled(settings: Any | None = None) -> bool:
    return get_model_usage_mode(settings) == "simple"


@dataclass(frozen=True, slots=True)
class SimpleUsageRecord:
    attribution: UsageAttribution
    capability: ModelUsageCapability
    provider: str
    requested_model: str
    reported_model: str | None = None
    billing_model: str | None = None
    variant_key: str = "default"
    billing_scheme_key: str = ""
    config_revision_id: str | None = None
    provider_profile_id: str | None = None
    provider_profile_version_id: str | None = None
    search_profile_id: str | None = None
    price_version_id: str | None = None
    meters: tuple[UsageMeterQuantity, ...] = ()
    provider_outcome: ModelUsageProviderOutcome = ModelUsageProviderOutcome.SUCCEEDED
    execution_certainty: ModelUsageExecutionCertainty = (
        ModelUsageExecutionCertainty.CONFIRMED_EXECUTED
    )
    measurement_status: ModelUsageMeasurementStatus = ModelUsageMeasurementStatus.EXACT
    provider_request_id: str | None = None
    attempt_key: str | None = None
    dispatched_at: datetime | None = None
    completed_at: datetime | None = None
    estimation_reason: str | None = None
    stable_error_code: str | None = None


def build_simple_usage_record_for_binding(
    *,
    binding: ResolvedCapabilityBinding | ResolvedSearchProfile,
    attribution: UsageAttribution,
    meters: Sequence[UsageMeterQuantity],
    provider_outcome: ModelUsageProviderOutcome = ModelUsageProviderOutcome.SUCCEEDED,
    execution_certainty: ModelUsageExecutionCertainty = (
        ModelUsageExecutionCertainty.CONFIRMED_EXECUTED
    ),
    measurement_status: ModelUsageMeasurementStatus = ModelUsageMeasurementStatus.EXACT,
    reported_model: str | None = None,
    provider_request_id: str | None = None,
    attempt_key: str | None = None,
    dispatched_at: datetime | None = None,
    completed_at: datetime | None = None,
    estimation_reason: str | None = None,
    stable_error_code: str | None = None,
    price_version_id: str | None = None,
) -> SimpleUsageRecord:
    if isinstance(binding, ResolvedSearchProfile):
        return SimpleUsageRecord(
            attribution=attribution,
            capability=ModelUsageCapability.EMBEDDING,
            provider=binding.provider_profile_id,
            requested_model=binding.embedding_model,
            reported_model=reported_model,
            billing_model=binding.embedding_model,
            variant_key="search",
            billing_scheme_key="embedding-token-v1",
            config_revision_id=None,
            provider_profile_id=binding.provider_profile_id,
            provider_profile_version_id=binding.provider_profile_version_id,
            search_profile_id=binding.search_profile_id,
            price_version_id=price_version_id,
            meters=tuple(meters),
            provider_outcome=provider_outcome,
            execution_certainty=execution_certainty,
            measurement_status=measurement_status,
            provider_request_id=provider_request_id,
            attempt_key=attempt_key,
            dispatched_at=dispatched_at,
            completed_at=completed_at,
            estimation_reason=estimation_reason,
            stable_error_code=stable_error_code,
        )
    return SimpleUsageRecord(
        attribution=attribution,
        capability=ModelUsageCapability(binding.capability),
        provider=binding.provider_profile_id,
        requested_model=binding.requested_model,
        reported_model=reported_model,
        billing_model=binding.billing_model or binding.requested_model,
        variant_key=binding.variant_key,
        billing_scheme_key=binding.billing_scheme_key,
        config_revision_id=binding.config_revision_id,
        provider_profile_id=binding.provider_profile_id,
        provider_profile_version_id=binding.provider_profile_version_id,
        search_profile_id=None,
        price_version_id=price_version_id,
        meters=tuple(meters),
        provider_outcome=provider_outcome,
        execution_certainty=execution_certainty,
        measurement_status=measurement_status,
        provider_request_id=provider_request_id,
        attempt_key=attempt_key,
        dispatched_at=dispatched_at,
        completed_at=completed_at,
        estimation_reason=estimation_reason,
        stable_error_code=stable_error_code,
    )


def _resolve_price_version(
    db: Session,
    record: SimpleUsageRecord,
) -> ModelUsagePriceVersion | None:
    family_id = record.attribution.family_id
    if record.price_version_id:
        version = db.get(ModelUsagePriceVersion, record.price_version_id)
        if version is not None and (version.family_id is None or version.family_id == family_id):
            return version
    if record.search_profile_id:
        search_profile = db.scalar(
            select(FamilySearchProfile).where(
                FamilySearchProfile.family_id == family_id,
                FamilySearchProfile.id == record.search_profile_id,
            )
        )
        candidate_price_version_id = (
            search_profile.candidate_price_version_id
            if search_profile is not None
            else None
        )
        if candidate_price_version_id:
            candidate = get_candidate_search_price_version(
                db,
                family_id=family_id,
                search_profile_id=record.search_profile_id,
                price_version_id=candidate_price_version_id,
            )
            if candidate is not None:
                return candidate
            direct = db.get(ModelUsagePriceVersion, candidate_price_version_id)
            if direct is not None and direct.family_id == family_id:
                return direct
        settings_row = db.scalar(
            select(FamilyModelSettings).where(FamilyModelSettings.family_id == family_id)
        )
        if settings_row is not None and settings_row.active_price_version_id:
            active_version = db.get(ModelUsagePriceVersion, settings_row.active_price_version_id)
            if active_version is not None and active_version.family_id == family_id:
                return active_version
    if record.config_revision_id:
        settings_row = db.scalar(
            select(FamilyModelSettings).where(FamilyModelSettings.family_id == family_id)
        )
        if (
            settings_row is not None
            and settings_row.active_config_revision_id == record.config_revision_id
            and settings_row.active_price_version_id
        ):
            active_version = get_complete_active_family_price_version(
                db,
                family_id=family_id,
                config_revision_id=record.config_revision_id,
                price_version_id=settings_row.active_price_version_id,
            )
            if active_version is not None:
                return active_version
        versions = list_active_family_price_versions(
            db,
            family_id=family_id,
            config_revision_id=record.config_revision_id,
        )
        if versions:
            return versions[0]
    return None


def _price_meters(
    *,
    meters: Sequence[UsageMeterQuantity],
    rates_by_meter: dict[ModelUsageMeter, ModelUsagePriceRate],
) -> tuple[
    ModelUsagePricingStatus,
    Decimal | None,
    list[tuple[UsageMeterQuantity, ModelUsagePriceRate | None, Decimal | None]],
]:
    if not meters:
        return ModelUsagePricingStatus.UNPRICED, None, []

    priced_lines: list[tuple[UsageMeterQuantity, ModelUsagePriceRate | None, Decimal | None]] = []
    total_cost = Decimal("0")
    all_billable_priced = True
    has_billable = False

    for line in meters:
        rate = rates_by_meter.get(line.meter)
        effective_rate = rate
        # Blank cached input price (unit_price_cny is None) falls back to the
        # binding's uncached input rate; explicit 0 remains free.
        if (
            line.meter is ModelUsageMeter.CACHED_INPUT_TOKENS
            and (effective_rate is None or effective_rate.unit_price_cny is None)
        ):
            fallback_rate = rates_by_meter.get(ModelUsageMeter.UNCACHED_INPUT_TOKENS)
            if fallback_rate is not None and fallback_rate.unit_price_cny is not None:
                effective_rate = fallback_rate
        line_cost: Decimal | None = None
        if line.meter_role is ModelUsageMeterRole.BILLABLE:
            has_billable = True
            if (
                effective_rate is not None
                and effective_rate.unit_price_cny is not None
                and effective_rate.unit_quantity > 0
            ):
                line_cost = exact_line_cost(
                    line.quantity,
                    effective_rate.unit_price_cny,
                    effective_rate.unit_quantity,
                )
                total_cost += line_cost
            else:
                all_billable_priced = False
        priced_lines.append((line, effective_rate, line_cost))

    if has_billable and all_billable_priced:
        return (
            ModelUsagePricingStatus.PRICED,
            total_cost.quantize(CNY_QUANTUM, rounding=ROUND_HALF_UP),
            priced_lines,
        )
    return ModelUsagePricingStatus.UNPRICED, None, priced_lines


def _persist_simple_usage(db: Session, record: SimpleUsageRecord) -> str:
    completed_at = require_aware_utc(record.completed_at or utcnow())
    dispatched_at = require_aware_utc(record.dispatched_at or completed_at)
    period = shanghai_billing_period(completed_at)
    subject = resolve_subject(db, record.attribution)

    attempt_key = record.attempt_key or create_id("simple-usage")
    billing_model = record.billing_model or record.requested_model
    price_version = _resolve_price_version(db, record)
    rates_by_meter: dict[ModelUsageMeter, ModelUsagePriceRate] = {}
    canonical_billing_model = billing_model
    if price_version is not None:
        aliases = price_version.model_aliases_json or {}
        canonical_billing_model = aliases.get(
            f"{record.provider}:{billing_model}",
            billing_model,
        )
        rates = price_rates_for_variant(
            db,
            price_version_id=price_version.id,
            provider=record.provider,
            billing_model=canonical_billing_model,
            capability=record.capability,
            variant_key=record.variant_key,
        )
        rates_by_meter = {rate.meter: rate for rate in rates}

    pricing_status, total_cost_cny, priced_lines = _price_meters(
        meters=record.meters,
        rates_by_meter=rates_by_meter,
    )
    fingerprint = hashlib.sha256(
        f"{record.attribution.family_id}:{attempt_key}:{record.capability.value}:{canonical_billing_model}".encode(
            "utf-8"
        )
    ).hexdigest()

    event_kwargs: dict[str, Any] = {
        "id": create_id("usage-event"),
        "recovery_source": "simple",
        "attempt_key": attempt_key,
        "fingerprint": fingerprint,
        "client_attempt_id": attempt_key[:160],
        "family_id": record.attribution.family_id,
        "subject_id": subject.id,
        "subject_key": subject.subject_key,
        "capability": record.capability,
        "provider": record.provider,
        "requested_model": record.requested_model,
        "reported_model": record.reported_model,
        "billing_model": canonical_billing_model,
        "variant_key": record.variant_key,
        "billing_scheme_key": record.billing_scheme_key or "simple",
        "pricing_status": pricing_status,
        "config_revision_id": record.config_revision_id,
        "provider_profile_id": record.provider_profile_id,
        "provider_profile_version_id": record.provider_profile_version_id,
        "search_profile_id": record.search_profile_id,
        "price_version_id": price_version.id if price_version is not None else None,
        "price_snapshot_checksum": (
            price_version.manifest_checksum if price_version is not None else None
        ),
        "period_start": period.start_at,
        "period_end": period.end_at,
        "provider_outcome": record.provider_outcome,
        "execution_certainty": record.execution_certainty,
        "measurement_status": record.measurement_status,
        "cost_cny": total_cost_cny,
        "provider_request_id": record.provider_request_id,
        "dispatched_at": dispatched_at,
        "completed_at": completed_at,
        "estimation_reason": record.estimation_reason,
        "stable_error_code": record.stable_error_code,
    }
    event = ModelUsageEvent(**event_kwargs)
    db.add(event)
    db.flush()

    seen_keys: set[str] = set()
    for line, rate, line_cost in priced_lines:
        meter_key = line.meter.value
        if meter_key in seen_keys:
            continue
        seen_keys.add(meter_key)
        db.add(
            ModelUsageEventMeter(
                id=create_id("usage-event-meter"),
                event_id=event.id,
                meter_key=meter_key,
                meter=line.meter,
                meter_role=line.meter_role,
                quantity=quantize_quantity(line.quantity),
                quantity_source=line.quantity_source,
                unit_quantity=rate.unit_quantity if rate is not None else None,
                source_unit_price=rate.unit_price if rate is not None else None,
                source_currency=rate.source_currency if rate is not None else None,
                fx_to_cny=rate.fx_to_cny if rate is not None else None,
                unit_price_cny=rate.unit_price_cny if rate is not None else None,
                cost_cny=line_cost,
            )
        )
    db.flush()
    return event.id


def record_simple_usage(
    record: SimpleUsageRecord,
    *,
    session_factory: Callable[[], Session] = SessionLocal,
    db: Session | None = None,
) -> str | None:
    """Persist one lightweight model-usage event without reservations, locks,
    or HMAC signing.

    Returns ``None`` immediately when ``MODEL_USAGE_MODE=off`` or if persistence
    fails (best-effort so usage accounting never breaks user requests).
    """
    if not is_model_usage_enabled():
        return None
    try:
        if db is not None:
            with db.begin_nested():
                return _persist_simple_usage(db, record)
        with session_factory() as session:
            with session.begin():
                return _persist_simple_usage(session, record)
    except IntegrityError:
        logger.debug(
            "Duplicate simple model usage event skipped family_id=%s attempt_key=%s",
            record.attribution.family_id,
            record.attempt_key,
        )
        return None
    except Exception:
        logger.warning(
            "Best-effort simple model usage record failed family_id=%s capability=%s",
            record.attribution.family_id,
            record.capability.value,
            exc_info=True,
        )
        return None


def simple_meter(
    meter: ModelUsageMeter,
    quantity: int | float | Decimal,
    *,
    role: ModelUsageMeterRole = ModelUsageMeterRole.BILLABLE,
    source: ModelUsageQuantitySource = ModelUsageQuantitySource.PROVIDER,
) -> UsageMeterQuantity:
    return UsageMeterQuantity(
        meter=meter,
        quantity=quantize_quantity(Decimal(str(quantity))),
        meter_role=role,
        quantity_source=source,
    )


def _extract_non_negative_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    if parsed < 0 or (isinstance(value, float) and value != parsed):
        return None
    return parsed


def _usage_field(raw: object, name: str, default: object = None) -> object:
    if isinstance(raw, Mapping):
        return raw.get(name, default)
    return getattr(raw, name, default)


def _nested_usage_field(raw: object, name: str, nested: str, default: object = None) -> object:
    container = _usage_field(raw, name, None)
    if container is None:
        return default
    return _usage_field(container, nested, default)


def normalize_llm_token_usage(raw_usage: object) -> tuple[UsageMeterQuantity, ...] | None:
    """Parse Chat Completions or Responses API token usage into canonical LLM meters."""
    if raw_usage is None:
        return None
    input_raw = _usage_field(raw_usage, "input_tokens")
    if input_raw is None:
        input_raw = _usage_field(raw_usage, "prompt_tokens")
    output_raw = _usage_field(raw_usage, "output_tokens")
    if output_raw is None:
        output_raw = _usage_field(raw_usage, "completion_tokens")

    input_tokens = _extract_non_negative_int(input_raw)
    output_tokens = _extract_non_negative_int(output_raw)
    if input_tokens is None or output_tokens is None:
        return None

    cached_raw = _nested_usage_field(raw_usage, "input_tokens_details", "cached_tokens")
    if cached_raw is None:
        cached_raw = _nested_usage_field(raw_usage, "input_token_details", "cache_read")
    if cached_raw is None:
        cached_raw = _nested_usage_field(raw_usage, "prompt_tokens_details", "cached_tokens")
    cached_tokens = _extract_non_negative_int(cached_raw) or 0
    if cached_tokens > input_tokens:
        cached_tokens = input_tokens
    uncached_tokens = input_tokens - cached_tokens
    total_tokens = input_tokens + output_tokens
    source = ModelUsageQuantitySource.PROVIDER
    return (
        simple_meter(
            ModelUsageMeter.INPUT_TOKENS,
            input_tokens,
            role=ModelUsageMeterRole.INFORMATIONAL,
            source=source,
        ),
        simple_meter(
            ModelUsageMeter.UNCACHED_INPUT_TOKENS,
            uncached_tokens,
            role=ModelUsageMeterRole.BILLABLE,
            source=source,
        ),
        simple_meter(
            ModelUsageMeter.CACHED_INPUT_TOKENS,
            cached_tokens,
            role=ModelUsageMeterRole.BILLABLE,
            source=source,
        ),
        simple_meter(
            ModelUsageMeter.OUTPUT_TOKENS,
            output_tokens,
            role=ModelUsageMeterRole.BILLABLE,
            source=source,
        ),
        simple_meter(
            ModelUsageMeter.TOTAL_TOKENS,
            total_tokens,
            role=ModelUsageMeterRole.INFORMATIONAL,
            source=source,
        ),
    )


def estimate_llm_output_tokens(
    output_text: str,
    tool_calls: Sequence[Mapping[str, Any]] = (),
) -> int:
    char_count = len(output_text or "")
    for call in tool_calls:
        if not isinstance(call, Mapping):
            continue
        name = call.get("name")
        if name:
            char_count += len(str(name))
        raw = call.get("_raw")
        raw_args = raw.get("arguments") if isinstance(raw, Mapping) else None
        if isinstance(raw_args, str) and raw_args:
            char_count += len(raw_args)
            continue
        args = call.get("args")
        if args is not None and args != {}:
            char_count += len(
                json.dumps(args, ensure_ascii=False, separators=(",", ":"), sort_keys=True, default=str)
            )
    if char_count <= 0:
        return 0
    return max(1, (char_count + 3) // 4)


def build_llm_usage_meters(
    raw_usage: object | None,
    *,
    estimated_input_tokens: int,
    estimated_output_tokens: int,
) -> tuple[tuple[UsageMeterQuantity, ...], ModelUsageMeasurementStatus, str | None]:
    exact = normalize_llm_token_usage(raw_usage)
    if exact is not None:
        return exact, ModelUsageMeasurementStatus.EXACT, None
    safe_input = max(1, int(estimated_input_tokens))
    safe_output = max(0, int(estimated_output_tokens))
    source = ModelUsageQuantitySource.ESTIMATED
    return (
        (
            simple_meter(
                ModelUsageMeter.INPUT_TOKENS,
                safe_input,
                role=ModelUsageMeterRole.INFORMATIONAL,
                source=source,
            ),
            simple_meter(
                ModelUsageMeter.UNCACHED_INPUT_TOKENS,
                safe_input,
                role=ModelUsageMeterRole.BILLABLE,
                source=source,
            ),
            simple_meter(
                ModelUsageMeter.CACHED_INPUT_TOKENS,
                0,
                role=ModelUsageMeterRole.BILLABLE,
                source=source,
            ),
            simple_meter(
                ModelUsageMeter.OUTPUT_TOKENS,
                safe_output,
                role=ModelUsageMeterRole.BILLABLE,
                source=source,
            ),
            simple_meter(
                ModelUsageMeter.TOTAL_TOKENS,
                safe_input + safe_output,
                role=ModelUsageMeterRole.INFORMATIONAL,
                source=source,
            ),
        ),
        ModelUsageMeasurementStatus.ESTIMATED,
        "provider_usage_missing",
    )
