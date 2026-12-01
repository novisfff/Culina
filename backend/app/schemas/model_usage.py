from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.core.enums import ModelUsageCapability, ModelUsageMeter


class ModelUsageMeterTotalOut(BaseModel):
    meter: ModelUsageMeter
    quantity: str


class ModelUsageOverviewBaseOut(BaseModel):
    family_id: str
    period: str
    source: Literal["raw"] = "raw"
    usage_mode: Literal["off", "simple"]
    request_count: int
    known_priced_cost_cny: str
    pricing_complete: bool
    unpriced_event_count: int
    total_cost_cny: str | None = None
    meter_totals: list[ModelUsageMeterTotalOut] = Field(default_factory=list)


class ModelUsagePersonalOverviewOut(ModelUsageOverviewBaseOut):
    scope: Literal["me"]


class ModelUsageFamilyOverviewOut(ModelUsageOverviewBaseOut):
    scope: Literal["family"]


class ModelUsageBreakdownItemBaseOut(BaseModel):
    label: str
    capability: ModelUsageCapability | None = None
    meter: ModelUsageMeter | None = None
    meter_total: str | None = None
    local_day: str | None = None
    request_count: int
    known_priced_cost_cny: str
    pricing_complete: bool
    unpriced_event_count: int
    total_cost_cny: str | None = None


class ModelUsagePersonalBreakdownItemOut(ModelUsageBreakdownItemBaseOut):
    """Member-safe aggregate item without provider or model identifiers."""


class ModelUsageFamilyBreakdownItemOut(ModelUsageBreakdownItemBaseOut):
    provider: str | None = None
    billing_model: str | None = None


class ModelUsageBreakdownBaseOut(BaseModel):
    family_id: str
    period: str
    source: Literal["raw"] = "raw"
    usage_mode: Literal["off", "simple"]


class ModelUsagePersonalBreakdownOut(ModelUsageBreakdownBaseOut):
    scope: Literal["me"]
    group_by: Literal["capability", "meter", "daily_capability_cost"]
    items: list[ModelUsagePersonalBreakdownItemOut] = Field(default_factory=list)


class ModelUsageFamilyBreakdownOut(ModelUsageBreakdownBaseOut):
    scope: Literal["family"]
    group_by: Literal[
        "capability",
        "provider_model",
        "subject",
        "meter",
        "daily_capability_cost",
    ]
    items: list[ModelUsageFamilyBreakdownItemOut] = Field(default_factory=list)


class ModelUsageRequestMeterOut(BaseModel):
    meter: ModelUsageMeter
    quantity: str


class ModelUsagePersonalRequestLogOut(BaseModel):
    id: str
    occurred_at: datetime
    capability: ModelUsageCapability
    measurement_status: str
    pricing_status: str
    meters: list[ModelUsageRequestMeterOut] = Field(default_factory=list)


class ModelUsageFamilyRequestLogOut(ModelUsagePersonalRequestLogOut):
    provider: str
    requested_model: str
    billing_model: str
    provider_request_id: str | None = None
    subject_label: str | None = None
    cost_cny: str | None = None


class ModelUsagePersonalRequestLogPageOut(BaseModel):
    family_id: str
    date_from: date
    date_to: date
    scope: Literal["me"]
    source: Literal["raw"] = "raw"
    usage_mode: Literal["off", "simple"]
    items: list[ModelUsagePersonalRequestLogOut] = Field(default_factory=list)
    total: int
    limit: int
    offset: int


class ModelUsageFamilyRequestLogPageOut(BaseModel):
    family_id: str
    date_from: date
    date_to: date
    scope: Literal["family"]
    source: Literal["raw"] = "raw"
    usage_mode: Literal["off", "simple"]
    items: list[ModelUsageFamilyRequestLogOut] = Field(default_factory=list)
    total: int
    limit: int
    offset: int
