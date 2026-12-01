from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.core.utils import utcnow
from tests.model_usage._usage_api_support import UsageApiContext, usage_api


SHANGHAI = ZoneInfo("Asia/Shanghai")


def test_family_overview_and_breakdowns_aggregate_raw_events(
    usage_api: UsageApiContext,
) -> None:
    usage_api.use_auth(usage_api.owner_a_id, usage_api.owner_a_membership_id)

    overview_res = usage_api.client.get(
        "/api/model-usage/family/overview",
        params={"period": usage_api.period},
    )
    assert overview_res.status_code == 200, overview_res.text
    overview = overview_res.json()
    assert overview["family_id"] == usage_api.family_a_id
    assert overview["scope"] == "family"
    assert overview["source"] == "raw"
    assert overview["usage_mode"] == "simple"
    assert overview["request_count"] == 3
    assert Decimal(overview["known_priced_cost_cny"]) == Decimal("2.000000000000")
    assert overview["pricing_complete"] is False
    assert overview["unpriced_event_count"] == 1
    assert "total_cost_cny" not in overview  # excluded when None

    cap_res = usage_api.client.get(
        "/api/model-usage/family/breakdown",
        params={"period": usage_api.period, "group_by": "capability"},
    )
    assert cap_res.status_code == 200, cap_res.text
    cap_items = {row["capability"]: row for row in cap_res.json()["items"]}
    assert cap_items["llm"]["request_count"] == 2
    assert Decimal(cap_items["llm"]["total_cost_cny"]) == Decimal("2.000000000000")
    assert cap_items["image_generation"]["request_count"] == 1
    assert cap_items["image_generation"]["pricing_complete"] is False

    subject_res = usage_api.client.get(
        "/api/model-usage/family/breakdown",
        params={"period": usage_api.period, "group_by": "subject"},
    )
    assert subject_res.status_code == 200, subject_res.text
    labels = {row["label"] for row in subject_res.json()["items"]}
    assert {"户主甲", "成员甲", usage_api.deleted_subject_label} == labels
    assert usage_api.secret_subject_key not in subject_res.text

    pm_res = usage_api.client.get(
        "/api/model-usage/family/breakdown",
        params={"period": usage_api.period, "group_by": "provider_model"},
    )
    assert pm_res.status_code == 200, pm_res.text
    providers = {(row["provider"], row["billing_model"]) for row in pm_res.json()["items"]}
    assert providers == {
        ("profile-openai-a", "gpt-4o"),
        ("profile-dashscope-a", "qwen-max"),
        ("profile-openai-a", "gpt-image-1"),
    }


def test_historical_month_queries_raw_events_directly(
    usage_api: UsageApiContext,
) -> None:
    usage_api.use_auth(usage_api.owner_a_id, usage_api.owner_a_membership_id)
    response = usage_api.client.get(
        "/api/model-usage/family/overview",
        params={"period": usage_api.previous_period},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["source"] == "raw"
    assert payload["request_count"] == 1
    assert Decimal(payload["total_cost_cny"]) == Decimal("0.300000000000")
    assert payload["pricing_complete"] is True


def test_personal_overview_and_requests_for_member_without_subject_returns_empty(
    usage_api: UsageApiContext,
) -> None:
    usage_api.use_auth(
        usage_api.member_no_subject_id,
        usage_api.member_no_subject_membership_id,
    )
    overview = usage_api.client.get(
        "/api/model-usage/me/overview",
        params={"period": usage_api.period},
    )
    assert overview.status_code == 200, overview.text
    data = overview.json()
    assert data["request_count"] == 0
    assert data["meter_totals"] == []

    today = utcnow().astimezone(SHANGHAI).date()
    reqs = usage_api.client.get(
        "/api/model-usage/me/requests",
        params={
            "date_from": (today - timedelta(days=1)).isoformat(),
            "date_to": (today + timedelta(days=1)).isoformat(),
        },
    )
    assert reqs.status_code == 200, reqs.text
    assert reqs.json()["total"] == 0
    assert reqs.json()["items"] == []


def test_family_request_logs_support_filters_and_pagination(
    usage_api: UsageApiContext,
) -> None:
    usage_api.use_auth(usage_api.owner_a_id, usage_api.owner_a_membership_id)
    today = utcnow().astimezone(SHANGHAI).date()
    params = {
        "date_from": (today - timedelta(days=1)).isoformat(),
        "date_to": (today + timedelta(days=1)).isoformat(),
    }

    all_res = usage_api.client.get("/api/model-usage/family/requests", params=params)
    assert all_res.status_code == 200, all_res.text
    assert all_res.json()["total"] == 3

    filtered = usage_api.client.get(
        "/api/model-usage/family/requests",
        params={**params, "provider": "profile-dashscope-a", "model": "qwen-max"},
    )
    assert filtered.status_code == 200, filtered.text
    items = filtered.json()["items"]
    assert len(items) == 1
    assert items[0]["id"] == "evt-member-llm"
    assert items[0]["subject_label"] == "成员甲"
    assert items[0]["provider_request_id"] == "req-member-secret-2"

    unpriced = usage_api.client.get(
        "/api/model-usage/family/requests",
        params={**params, "status": "unpriced"},
    )
    assert unpriced.status_code == 200, unpriced.text
    assert [row["id"] for row in unpriced.json()["items"]] == ["evt-deleted-image"]


def test_future_period_and_invalid_group_by_return_422(
    usage_api: UsageApiContext,
) -> None:
    usage_api.use_auth(usage_api.owner_a_id, usage_api.owner_a_membership_id)
    next_year = datetime.now(SHANGHAI).year + 1
    future = usage_api.client.get(
        "/api/model-usage/family/overview",
        params={"period": f"{next_year}-01"},
    )
    assert future.status_code == 422
    assert future.json()["detail"]["code"] == "model_usage_future_period_not_allowed"

    bad_group = usage_api.client.get(
        "/api/model-usage/family/breakdown",
        params={"period": usage_api.period, "group_by": "invalid_dim"},
    )
    assert bad_group.status_code == 422
    assert bad_group.json()["detail"]["code"] == "model_usage_invalid_group_by"


def test_deleted_policy_and_alert_endpoints_return_404(
    usage_api: UsageApiContext,
) -> None:
    usage_api.use_auth(usage_api.owner_a_id, usage_api.owner_a_membership_id)
    assert usage_api.client.get("/api/model-usage/policy").status_code == 404
    assert usage_api.client.put("/api/model-usage/policy", json={}).status_code == 404
    assert usage_api.client.get("/api/model-usage/alerts").status_code == 404
