from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
import re
from typing import Literal, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import (
    MembershipStatus,
    ModelUsageCapability,
    ModelUsageMeter,
    ModelUsagePricingStatus,
    ModelUsageSubjectKind,
)
from app.core.utils import utcnow
from app.models.domain import Membership, User
from app.models.model_usage import (
    ModelUsageEvent,
    ModelUsageEventMeter,
    ModelUsageSubject,
)
from app.repos.model_usage.reporting import (
    event_meters_for_events,
    family_events_for_period,
    find_family_user_subject,
    subject_events_for_period,
)
from app.services.model_usage.decimal_math import quantize_money, quantize_quantity
from app.services.model_usage.periods import (
    BillingPeriod,
    SHANGHAI,
    require_aware_utc,
    shanghai_billing_period,
)
from app.services.model_usage.simple_recorder import ModelUsageMode, get_model_usage_mode


_MONTH_PATTERN = re.compile(r"^(?P<year>[1-9][0-9]{3})-(?P<month>0[1-9]|1[0-2])$")
ALLOWED_BREAKDOWN_GROUP_BY = frozenset(
    {
        "capability",
        "provider_model",
        "subject",
        "meter",
        "daily_capability_cost",
    }
)
PERSONAL_BREAKDOWN_GROUP_BY = frozenset(
    {"capability", "meter", "daily_capability_cost"}
)


@dataclass(frozen=True, slots=True)
class SimpleUsageAggregate:
    request_count: int
    known_priced_cost_cny: Decimal
    pricing_complete: bool
    unpriced_event_count: int
    meter_totals: dict[ModelUsageMeter, Decimal]

    @property
    def total_cost_cny(self) -> Decimal | None:
        return self.known_priced_cost_cny if self.pricing_complete else None


@dataclass(frozen=True, slots=True)
class UsageOverview:
    family_id: str
    scope: Literal["family", "me"]
    period: BillingPeriod
    source: Literal["raw"]
    usage_mode: ModelUsageMode
    aggregate: SimpleUsageAggregate


@dataclass(frozen=True, slots=True)
class UsageBreakdownItem:
    label: str
    aggregate: SimpleUsageAggregate
    capability: ModelUsageCapability | None = None
    provider: str | None = None
    billing_model: str | None = None
    meter: ModelUsageMeter | None = None
    meter_total: Decimal | None = None
    local_day: date | None = None


@dataclass(frozen=True, slots=True)
class UsageBreakdown:
    family_id: str
    scope: Literal["family", "me"]
    period: BillingPeriod
    source: Literal["raw"]
    usage_mode: ModelUsageMode
    group_by: str
    items: tuple[UsageBreakdownItem, ...]


def parse_local_month(value: str) -> BillingPeriod:
    match = _MONTH_PATTERN.fullmatch(value)
    if match is None:
        raise ValueError("model_usage_invalid_period")
    try:
        year = int(match.group("year"))
        month = int(match.group("month"))
        local_start = datetime(year, month, 1, tzinfo=SHANGHAI)
        next_local_start = datetime(
            year + int(month == 12),
            1 if month == 12 else month + 1,
            1,
            tzinfo=SHANGHAI,
        )
    except ValueError as exc:
        raise ValueError("model_usage_invalid_period") from exc
    return BillingPeriod(
        local_month=value,
        start_at=local_start.astimezone(timezone.utc),
        end_at=next_local_start.astimezone(timezone.utc),
    )


def _validate_period_not_future(period: BillingPeriod, *, now: datetime) -> None:
    current = shanghai_billing_period(now)
    if period.start_at > current.start_at:
        raise ValueError("model_usage_future_period_not_allowed")


def _utc_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _aggregate_events(
    events: Sequence[ModelUsageEvent],
    meters_by_event: dict[str, list[ModelUsageEventMeter]],
) -> SimpleUsageAggregate:
    known_cost = Decimal("0")
    unpriced_count = 0
    meter_totals: dict[ModelUsageMeter, Decimal] = defaultdict(lambda: Decimal("0"))
    for event in events:
        if (
            event.pricing_status is ModelUsagePricingStatus.PRICED
            and event.cost_cny is not None
        ):
            known_cost += event.cost_cny
        else:
            unpriced_count += 1
        for meter in meters_by_event.get(event.id, ()):
            meter_totals[meter.meter] += meter.quantity
    return SimpleUsageAggregate(
        request_count=len(events),
        known_priced_cost_cny=quantize_money(known_cost),
        pricing_complete=(unpriced_count == 0),
        unpriced_event_count=unpriced_count,
        meter_totals={
            meter: quantize_quantity(quantity)
            for meter, quantity in meter_totals.items()
        },
    )


def resolve_subject_labels(
    db: Session,
    *,
    family_id: str,
    subject_ids: set[str],
) -> dict[str, str]:
    if not subject_ids:
        return {}
    subjects = tuple(
        db.scalars(
            select(ModelUsageSubject).where(
                ModelUsageSubject.family_id == family_id,
                ModelUsageSubject.id.in_(subject_ids),
            )
        )
    )
    user_ids = tuple(
        subject.user_id for subject in subjects if subject.user_id is not None
    )
    active_user_ids = (
        set(
            db.scalars(
                select(Membership.user_id).where(
                    Membership.family_id == family_id,
                    Membership.user_id.in_(user_ids),
                    Membership.status == MembershipStatus.ACTIVE,
                )
            )
        )
        if user_ids
        else set()
    )
    users = (
        {
            user.id: user.display_name
            for user in db.scalars(select(User).where(User.id.in_(user_ids)))
        }
        if user_ids
        else {}
    )
    labels: dict[str, str] = {}
    for subject in subjects:
        if subject.subject_kind is ModelUsageSubjectKind.SYSTEM:
            labels[subject.id] = "系统"
        elif subject.anonymized_label:
            labels[subject.id] = subject.anonymized_label
        elif subject.user_id not in active_user_ids:
            labels[subject.id] = "已退出成员"
        else:
            labels[subject.id] = users.get(subject.user_id or "", "家庭成员")
    return labels


def _load_meters_by_event(
    db: Session,
    events: Sequence[ModelUsageEvent],
) -> dict[str, list[ModelUsageEventMeter]]:
    meters = event_meters_for_events(db, event_ids=[event.id for event in events])
    grouped: dict[str, list[ModelUsageEventMeter]] = defaultdict(list)
    for row in meters:
        grouped[row.event_id].append(row)
    return grouped


def get_family_usage_overview(
    db: Session,
    *,
    family_id: str,
    period: str,
    now: datetime | None = None,
) -> UsageOverview:
    resolved_now = require_aware_utc(now or utcnow())
    billing_period = parse_local_month(period)
    _validate_period_not_future(billing_period, now=resolved_now)
    events = family_events_for_period(
        db,
        family_id=family_id,
        period_start=billing_period.start_at,
        period_end=billing_period.end_at,
    )
    meters_by_event = _load_meters_by_event(db, events)
    return UsageOverview(
        family_id=family_id,
        scope="family",
        period=billing_period,
        source="raw",
        usage_mode=get_model_usage_mode(),
        aggregate=_aggregate_events(events, meters_by_event),
    )


def get_personal_usage_overview(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    period: str,
    now: datetime | None = None,
) -> UsageOverview:
    resolved_now = require_aware_utc(now or utcnow())
    billing_period = parse_local_month(period)
    _validate_period_not_future(billing_period, now=resolved_now)
    subject = find_family_user_subject(db, family_id=family_id, user_id=user_id)
    events: tuple[ModelUsageEvent, ...] = (
        subject_events_for_period(
            db,
            family_id=family_id,
            subject_id=subject.id,
            period_start=billing_period.start_at,
            period_end=billing_period.end_at,
        )
        if subject is not None
        else ()
    )
    meters_by_event = _load_meters_by_event(db, events)
    return UsageOverview(
        family_id=family_id,
        scope="me",
        period=billing_period,
        source="raw",
        usage_mode=get_model_usage_mode(),
        aggregate=_aggregate_events(events, meters_by_event),
    )


def _build_breakdown_items(
    db: Session,
    *,
    family_id: str,
    group_by: str,
    events: Sequence[ModelUsageEvent],
    meters_by_event: dict[str, list[ModelUsageEventMeter]],
) -> tuple[UsageBreakdownItem, ...]:
    if not events:
        return ()

    if group_by == "capability":
        groups: dict[ModelUsageCapability, list[ModelUsageEvent]] = defaultdict(list)
        for event in events:
            groups[event.capability].append(event)
        items = [
            UsageBreakdownItem(
                label=capability.value,
                capability=capability,
                aggregate=_aggregate_events(group_events, meters_by_event),
            )
            for capability, group_events in sorted(
                groups.items(), key=lambda entry: entry[0].value
            )
        ]
        return tuple(items)

    if group_by == "provider_model":
        pm_groups: dict[tuple[str, str], list[ModelUsageEvent]] = defaultdict(list)
        for event in events:
            pm_groups[(event.provider, event.billing_model)].append(event)
        items = [
            UsageBreakdownItem(
                label=f"{provider}:{billing_model}",
                provider=provider,
                billing_model=billing_model,
                aggregate=_aggregate_events(group_events, meters_by_event),
            )
            for (provider, billing_model), group_events in sorted(pm_groups.items())
        ]
        return tuple(items)

    if group_by == "subject":
        subj_groups: dict[str, list[ModelUsageEvent]] = defaultdict(list)
        for event in events:
            subj_groups[event.subject_id].append(event)
        labels = resolve_subject_labels(
            db,
            family_id=family_id,
            subject_ids=set(subj_groups),
        )
        items = [
            UsageBreakdownItem(
                label=labels.get(subject_id, "家庭成员"),
                aggregate=_aggregate_events(group_events, meters_by_event),
            )
            for subject_id, group_events in sorted(
                subj_groups.items(),
                key=lambda entry: (labels.get(entry[0], "家庭成员"), entry[0]),
            )
        ]
        return tuple(items)

    if group_by == "meter":
        meter_events: dict[ModelUsageMeter, list[ModelUsageEvent]] = defaultdict(list)
        meter_quantities: dict[ModelUsageMeter, Decimal] = defaultdict(lambda: Decimal("0"))
        meter_costs: dict[ModelUsageMeter, Decimal] = defaultdict(lambda: Decimal("0"))
        meter_unpriced: dict[ModelUsageMeter, int] = defaultdict(int)
        for event in events:
            for row in meters_by_event.get(event.id, ()):
                meter_events[row.meter].append(event)
                meter_quantities[row.meter] += row.quantity
                if row.cost_cny is not None:
                    meter_costs[row.meter] += row.cost_cny
                elif event.pricing_status is not ModelUsagePricingStatus.PRICED:
                    meter_unpriced[row.meter] += 1
        items = []
        for meter in sorted(meter_events, key=lambda item: item.value):
            qty = quantize_quantity(meter_quantities[meter])
            unpriced = meter_unpriced[meter]
            aggregate = SimpleUsageAggregate(
                request_count=len(meter_events[meter]),
                known_priced_cost_cny=quantize_money(meter_costs[meter]),
                pricing_complete=(unpriced == 0),
                unpriced_event_count=unpriced,
                meter_totals={meter: qty},
            )
            items.append(
                UsageBreakdownItem(
                    label=meter.value,
                    meter=meter,
                    meter_total=qty,
                    aggregate=aggregate,
                )
            )
        return tuple(items)

    if group_by == "daily_capability_cost":
        daily_groups: dict[tuple[date, ModelUsageCapability], list[ModelUsageEvent]] = defaultdict(
            list
        )
        for event in events:
            local_day = _utc_aware(event.completed_at).astimezone(SHANGHAI).date()
            daily_groups[(local_day, event.capability)].append(event)
        items = [
            UsageBreakdownItem(
                label=f"{local_day.isoformat()}:{capability.value}",
                capability=capability,
                local_day=local_day,
                aggregate=_aggregate_events(group_events, meters_by_event),
            )
            for (local_day, capability), group_events in sorted(
                daily_groups.items(),
                key=lambda entry: (entry[0][0], entry[0][1].value),
            )
        ]
        return tuple(items)

    raise ValueError("model_usage_invalid_group_by")


def get_family_usage_breakdown(
    db: Session,
    *,
    family_id: str,
    period: str,
    group_by: str,
    now: datetime | None = None,
) -> UsageBreakdown:
    if group_by not in ALLOWED_BREAKDOWN_GROUP_BY:
        raise ValueError("model_usage_invalid_group_by")
    resolved_now = require_aware_utc(now or utcnow())
    billing_period = parse_local_month(period)
    _validate_period_not_future(billing_period, now=resolved_now)
    events = family_events_for_period(
        db,
        family_id=family_id,
        period_start=billing_period.start_at,
        period_end=billing_period.end_at,
    )
    meters_by_event = _load_meters_by_event(db, events)
    items = _build_breakdown_items(
        db,
        family_id=family_id,
        group_by=group_by,
        events=events,
        meters_by_event=meters_by_event,
    )
    return UsageBreakdown(
        family_id=family_id,
        scope="family",
        period=billing_period,
        source="raw",
        usage_mode=get_model_usage_mode(),
        group_by=group_by,
        items=items,
    )


def get_personal_usage_breakdown(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    period: str,
    group_by: str,
    now: datetime | None = None,
) -> UsageBreakdown:
    if group_by not in ALLOWED_BREAKDOWN_GROUP_BY:
        raise ValueError("model_usage_invalid_group_by")
    if group_by not in PERSONAL_BREAKDOWN_GROUP_BY:
        raise ValueError("model_usage_personal_group_by_not_allowed")
    resolved_now = require_aware_utc(now or utcnow())
    billing_period = parse_local_month(period)
    _validate_period_not_future(billing_period, now=resolved_now)
    subject = find_family_user_subject(db, family_id=family_id, user_id=user_id)
    events: tuple[ModelUsageEvent, ...] = (
        subject_events_for_period(
            db,
            family_id=family_id,
            subject_id=subject.id,
            period_start=billing_period.start_at,
            period_end=billing_period.end_at,
        )
        if subject is not None
        else ()
    )
    meters_by_event = _load_meters_by_event(db, events)
    items = _build_breakdown_items(
        db,
        family_id=family_id,
        group_by=group_by,
        events=events,
        meters_by_event=meters_by_event,
    )
    return UsageBreakdown(
        family_id=family_id,
        scope="me",
        period=billing_period,
        source="raw",
        usage_mode=get_model_usage_mode(),
        group_by=group_by,
        items=items,
    )
