from __future__ import annotations

from decimal import Decimal

from app.services.model_usage.queries import (
    SimpleUsageAggregate,
    UsageBreakdown,
    UsageBreakdownItem,
    UsageOverview,
)


def decimal_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value, ".12f")


def serialize_cost_summary(aggregate: SimpleUsageAggregate) -> dict[str, object]:
    payload: dict[str, object] = {
        "request_count": aggregate.request_count,
        "known_priced_cost_cny": decimal_text(aggregate.known_priced_cost_cny),
        "pricing_complete": aggregate.pricing_complete,
        "unpriced_event_count": aggregate.unpriced_event_count,
    }
    if aggregate.pricing_complete:
        payload["total_cost_cny"] = decimal_text(aggregate.known_priced_cost_cny)
    return payload


def serialize_meter_totals(aggregate: SimpleUsageAggregate) -> list[dict[str, object]]:
    return [
        {
            "meter": meter,
            "quantity": decimal_text(quantity),
        }
        for meter, quantity in sorted(
            aggregate.meter_totals.items(), key=lambda item: item[0].value
        )
    ]


def _serialize_overview_base(overview: UsageOverview) -> dict[str, object]:
    return {
        "family_id": overview.family_id,
        "period": overview.period.local_month,
        "source": overview.source,
        "usage_mode": overview.usage_mode,
        **serialize_cost_summary(overview.aggregate),
        "meter_totals": serialize_meter_totals(overview.aggregate),
    }


def serialize_personal_overview(overview: UsageOverview) -> dict[str, object]:
    if overview.scope != "me":
        raise ValueError("model_usage_personal_overview_required")
    return {
        **_serialize_overview_base(overview),
        "scope": "me",
    }


def serialize_family_overview(overview: UsageOverview) -> dict[str, object]:
    if overview.scope != "family":
        raise ValueError("model_usage_family_overview_required")
    return {
        **_serialize_overview_base(overview),
        "scope": "family",
    }


def _serialize_breakdown_item(item: UsageBreakdownItem) -> dict[str, object]:
    return {
        "label": item.label,
        "capability": item.capability,
        "provider": item.provider,
        "billing_model": item.billing_model,
        "meter": item.meter,
        "meter_total": decimal_text(item.meter_total),
        "local_day": item.local_day.isoformat() if item.local_day is not None else None,
        **serialize_cost_summary(item.aggregate),
    }


def _serialize_personal_breakdown_item(item: UsageBreakdownItem) -> dict[str, object]:
    """Serialize only the aggregate fields safe for a Member view."""
    return {
        "label": item.label,
        "capability": item.capability,
        "meter": item.meter,
        "meter_total": decimal_text(item.meter_total),
        "local_day": item.local_day.isoformat() if item.local_day is not None else None,
        **serialize_cost_summary(item.aggregate),
    }


def serialize_usage_breakdown(breakdown: UsageBreakdown) -> dict[str, object]:
    if breakdown.scope != "family":
        raise ValueError("model_usage_family_breakdown_required")
    return {
        "family_id": breakdown.family_id,
        "scope": "family",
        "period": breakdown.period.local_month,
        "source": breakdown.source,
        "usage_mode": breakdown.usage_mode,
        "group_by": breakdown.group_by,
        "items": [_serialize_breakdown_item(item) for item in breakdown.items],
    }


def serialize_personal_usage_breakdown(breakdown: UsageBreakdown) -> dict[str, object]:
    if breakdown.scope != "me":
        raise ValueError("model_usage_personal_breakdown_required")
    if breakdown.group_by not in {"capability", "meter", "daily_capability_cost"}:
        raise ValueError("model_usage_personal_group_by_not_allowed")
    return {
        "family_id": breakdown.family_id,
        "scope": "me",
        "period": breakdown.period.local_month,
        "source": breakdown.source,
        "usage_mode": breakdown.usage_mode,
        "group_by": breakdown.group_by,
        "items": [_serialize_personal_breakdown_item(item) for item in breakdown.items],
    }
