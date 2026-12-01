from __future__ import annotations

from datetime import datetime
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.model_usage import (
    ModelUsageEvent,
    ModelUsageEventMeter,
    ModelUsageSubject,
)
from app.repos.model_usage.identity import find_user_subject


def find_family_user_subject(
    db: Session,
    *,
    family_id: str,
    user_id: str,
) -> ModelUsageSubject | None:
    return find_user_subject(db, family_id=family_id, user_id=user_id)


def family_events_for_period(
    db: Session,
    *,
    family_id: str,
    period_start: datetime,
    period_end: datetime,
) -> tuple[ModelUsageEvent, ...]:
    return tuple(
        db.scalars(
            select(ModelUsageEvent)
            .where(
                ModelUsageEvent.family_id == family_id,
                ModelUsageEvent.completed_at >= period_start,
                ModelUsageEvent.completed_at < period_end,
            )
            .order_by(ModelUsageEvent.completed_at, ModelUsageEvent.id)
        )
    )


def subject_events_for_period(
    db: Session,
    *,
    family_id: str,
    subject_id: str,
    period_start: datetime,
    period_end: datetime,
) -> tuple[ModelUsageEvent, ...]:
    return tuple(
        db.scalars(
            select(ModelUsageEvent)
            .where(
                ModelUsageEvent.family_id == family_id,
                ModelUsageEvent.subject_id == subject_id,
                ModelUsageEvent.completed_at >= period_start,
                ModelUsageEvent.completed_at < period_end,
            )
            .order_by(ModelUsageEvent.completed_at, ModelUsageEvent.id)
        )
    )


def event_meters_for_events(
    db: Session,
    *,
    event_ids: Sequence[str],
) -> tuple[ModelUsageEventMeter, ...]:
    if not event_ids:
        return ()
    return tuple(
        db.scalars(
            select(ModelUsageEventMeter)
            .where(ModelUsageEventMeter.event_id.in_(tuple(event_ids)))
            .order_by(ModelUsageEventMeter.event_id, ModelUsageEventMeter.meter_key)
        )
    )
