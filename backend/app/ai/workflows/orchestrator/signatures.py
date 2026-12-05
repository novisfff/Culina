from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any


def tool_signature(name: str, payload: dict[str, Any] | None) -> str:
    return f"{name}:{json.dumps(payload or {}, sort_keys=True, ensure_ascii=False, default=str)}"


_READ_EPOCH_RESET_ARTIFACT_TYPES = frozenset(
    {
        "approval_decision",
        "operation_result",
        "changeset_approval_decision",
    }
)


def historical_tool_signatures(artifacts: Iterable[Any]) -> list[str]:
    """Extract read/tool call signatures from run artifacts since the latest mutation/approval boundary."""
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
