from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

from fastapi.encoders import jsonable_encoder


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def hydrate_operation_result_server_now(
    payload: dict[str, Any],
    server_now: datetime,
) -> dict[str, Any]:
    hydrated = copy.deepcopy(payload)
    response_now = as_utc(server_now)
    encoded_now = jsonable_encoder(response_now)
    _hydrate_operation_result_payload(
        hydrated,
        response_now=response_now,
        encoded_now=encoded_now,
    )
    return hydrated


def _hydrate_operation_result_payload(
    payload: Any,
    *,
    response_now: datetime,
    encoded_now: str,
) -> None:
    if isinstance(payload, list):
        for value in payload:
            _hydrate_operation_result_payload(
                value,
                response_now=response_now,
                encoded_now=encoded_now,
            )
        return
    if not isinstance(payload, dict):
        return
    if payload.get("type") == "operation_result" and isinstance(payload.get("data"), dict):
        data = payload["data"]
        if data.get("draft_id") or data.get("draftId"):
            data["server_now"] = encoded_now
            _expire_revert_availability(data, response_now=response_now)
    if (
        payload.get("draft_id")
        and payload.get("result_status")
        and payload.get("execution_mode")
        and "server_now" in payload
    ):
        payload["server_now"] = encoded_now
        _expire_revert_availability(payload, response_now=response_now)
    for value in payload.values():
        _hydrate_operation_result_payload(
            value,
            response_now=response_now,
            encoded_now=encoded_now,
        )


def _expire_revert_availability(
    record: dict[str, Any],
    *,
    response_now: datetime,
) -> None:
    if (
        record.get("result_status") != "completed"
        or record.get("revert_availability") != "available"
    ):
        return
    raw_deadline = record.get("revertible_until")
    if isinstance(raw_deadline, datetime):
        deadline = raw_deadline
    elif isinstance(raw_deadline, str) and raw_deadline:
        try:
            deadline = datetime.fromisoformat(raw_deadline.replace("Z", "+00:00"))
        except ValueError:
            return
    else:
        return
    if response_now > as_utc(deadline):
        record["revert_availability"] = "expired"
