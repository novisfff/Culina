from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any


def tool_signature(name: str, payload: dict[str, Any] | None) -> str:
    return f"{name}:{json.dumps(payload or {}, sort_keys=True, ensure_ascii=False, default=str)}"


_READ_EPOCH_RESET_ARTIFACT_TYPES = frozenset(
    {
        "approval_decision",
        "ai_operation_result",
    }
)


def historical_tool_call_count(artifacts: Iterable[Any]) -> int:
    """Count all prior tool calls in the run for total per-run budget enforcement.

    Unlike `historical_tool_signatures`, this counter is never cleared across
    approval or operation boundaries so per-run total budgets stay monotonic.
    """
    count = 0
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            continue
        if str(artifact.get("type") or "").strip() != "tool_call":
            continue
        if str(artifact.get("signature") or "").strip():
            count += 1
    return count


def historical_tool_signatures(artifacts: Iterable[Any]) -> list[str]:
    """Extract read/tool call signatures since the latest approval/operation boundary.

    Used only for identical read-tool loop deduplication, NOT total per-run budget counting.
    """
    signatures: list[str] = []
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            continue
        artifact_type = str(artifact.get("type") or "").strip()
        if artifact_type in _READ_EPOCH_RESET_ARTIFACT_TYPES:
            signatures.clear()
            continue
        if artifact_type != "tool_call":
            continue
        signature = str(artifact.get("signature") or "").strip()
        if signature:
            signatures.append(signature)
    return signatures
