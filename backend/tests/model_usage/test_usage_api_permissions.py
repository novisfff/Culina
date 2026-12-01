from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

from app.core.utils import utcnow
from tests.model_usage._usage_api_support import UsageApiContext, usage_api


SHANGHAI = ZoneInfo("Asia/Shanghai")


def test_member_cannot_access_family_usage_endpoints(
    usage_api: UsageApiContext,
) -> None:
    usage_api.use_auth(usage_api.member_a_id, usage_api.member_a_membership_id)
    today = utcnow().astimezone(SHANGHAI).date()

    assert (
        usage_api.client.get(
            "/api/model-usage/family/overview",
            params={"period": usage_api.period},
        ).status_code
        == 403
    )
    assert (
        usage_api.client.get(
            "/api/model-usage/family/breakdown",
            params={"period": usage_api.period, "group_by": "capability"},
        ).status_code
        == 403
    )
    assert (
        usage_api.client.get(
            "/api/model-usage/family/requests",
            params={
                "date_from": today.isoformat(),
                "date_to": today.isoformat(),
            },
        ).status_code
        == 403
    )


def test_member_personal_endpoints_strip_provider_model_cost_and_other_members(
    usage_api: UsageApiContext,
) -> None:
    usage_api.use_auth(usage_api.member_a_id, usage_api.member_a_membership_id)
    today = utcnow().astimezone(SHANGHAI).date()

    overview = usage_api.client.get(
        "/api/model-usage/me/overview",
        params={"period": usage_api.period},
    )
    assert overview.status_code == 200, overview.text
    overview_json = overview.json()
    assert overview_json["request_count"] == 1
    for secret in (
        "profile-dashscope-a",
        "qwen-max",
        "gpt-4o",
        "户主甲",
        usage_api.secret_subject_key,
    ):
        assert secret not in overview.text

    breakdown = usage_api.client.get(
        "/api/model-usage/me/breakdown",
        params={"period": usage_api.period, "group_by": "capability"},
    )
    assert breakdown.status_code == 200, breakdown.text
    assert breakdown.json()["items"][0]["capability"] == "llm"
    assert "provider" not in breakdown.json()["items"][0]
    assert "billing_model" not in breakdown.json()["items"][0]

    for forbidden_group in ("provider_model", "subject"):
        res = usage_api.client.get(
            "/api/model-usage/me/breakdown",
            params={"period": usage_api.period, "group_by": forbidden_group},
        )
        assert res.status_code == 422
        assert res.json()["detail"]["code"] == "model_usage_personal_group_by_not_allowed"

    reqs = usage_api.client.get(
        "/api/model-usage/me/requests",
        params={
            "date_from": (today - timedelta(days=1)).isoformat(),
            "date_to": (today + timedelta(days=1)).isoformat(),
        },
    )
    assert reqs.status_code == 200, reqs.text
    items = reqs.json()["items"]
    assert len(items) == 1
    assert items[0]["id"] == "evt-member-llm"
    for forbidden_key in (
        "provider",
        "requested_model",
        "billing_model",
        "provider_request_id",
        "subject_label",
        "cost_cny",
    ):
        assert forbidden_key not in items[0]

    for filter_param in ({"provider": "profile-dashscope-a"}, {"model": "qwen-max"}):
        res = usage_api.client.get(
            "/api/model-usage/me/requests",
            params={
                "date_from": (today - timedelta(days=1)).isoformat(),
                "date_to": (today + timedelta(days=1)).isoformat(),
                **filter_param,
            },
        )
        assert res.status_code == 422
        assert res.json()["detail"]["code"] == "model_usage_personal_filter_not_allowed"


def test_cross_family_isolation_on_all_endpoints(
    usage_api: UsageApiContext,
) -> None:
    usage_api.use_auth(usage_api.owner_a_id, usage_api.owner_a_membership_id)
    today = utcnow().astimezone(SHANGHAI).date()

    overview = usage_api.client.get(
        "/api/model-usage/family/overview",
        params={"period": usage_api.period},
    )
    assert "secret-b-model" not in overview.text
    assert "99." not in overview.text

    reqs = usage_api.client.get(
        "/api/model-usage/family/requests",
        params={
            "date_from": (today - timedelta(days=1)).isoformat(),
            "date_to": (today + timedelta(days=1)).isoformat(),
        },
    )
    assert "evt-family-b" not in reqs.text
    assert "profile-secret-b" not in reqs.text
