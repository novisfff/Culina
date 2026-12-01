from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

from app.core.utils import utcnow
from tests.model_usage._usage_api_support import UsageApiContext, usage_api


SHANGHAI = ZoneInfo("Asia/Shanghai")


def test_family_overview_response_contract_keys(usage_api: UsageApiContext) -> None:
    usage_api.use_auth(usage_api.owner_a_id, usage_api.owner_a_membership_id)
    res = usage_api.client.get(
        "/api/model-usage/family/overview",
        params={"period": usage_api.period},
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    expected = {
        "family_id",
        "period",
        "scope",
        "source",
        "usage_mode",
        "request_count",
        "known_priced_cost_cny",
        "pricing_complete",
        "unpriced_event_count",
        "meter_totals",
    }
    assert expected <= set(payload)
    for removed in (
        "measurement_health",
        "family_budget_state",
        "monthly_budget_cny",
        "effective_spend_cny",
        "reserved_cost_cny",
        "hard_limit_enabled",
        "is_partial_period",
        "tracking_started_at",
    ):
        assert removed not in payload


def test_personal_overview_response_contract_keys(usage_api: UsageApiContext) -> None:
    usage_api.use_auth(usage_api.member_a_id, usage_api.member_a_membership_id)
    res = usage_api.client.get(
        "/api/model-usage/me/overview",
        params={"period": usage_api.period},
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    assert set(payload) == {
        "family_id",
        "period",
        "scope",
        "source",
        "usage_mode",
        "request_count",
        "known_priced_cost_cny",
        "pricing_complete",
        "unpriced_event_count",
        "total_cost_cny",
        "meter_totals",
    }


def test_daily_capability_cost_breakdown_contract(usage_api: UsageApiContext) -> None:
    usage_api.use_auth(usage_api.owner_a_id, usage_api.owner_a_membership_id)
    res = usage_api.client.get(
        "/api/model-usage/family/breakdown",
        params={"period": usage_api.period, "group_by": "daily_capability_cost"},
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["group_by"] == "daily_capability_cost"
    assert payload["source"] == "raw"
    assert len(payload["items"]) >= 1
    first = payload["items"][0]
    assert "local_day" in first
    assert "capability" in first
    assert "request_count" in first


def test_request_log_item_contract(usage_api: UsageApiContext) -> None:
    usage_api.use_auth(usage_api.owner_a_id, usage_api.owner_a_membership_id)
    today = utcnow().astimezone(SHANGHAI).date()
    res = usage_api.client.get(
        "/api/model-usage/family/requests",
        params={
            "date_from": (today - timedelta(days=1)).isoformat(),
            "date_to": (today + timedelta(days=1)).isoformat(),
        },
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["source"] == "raw"
    assert payload["usage_mode"] == "simple"
    item = payload["items"][0]
    assert {
        "id",
        "occurred_at",
        "capability",
        "provider",
        "requested_model",
        "billing_model",
        "pricing_status",
        "measurement_status",
        "subject_label",
        "meters",
    } <= set(item)
    assert "needs_review" not in item
    assert "reservation_id" not in item
