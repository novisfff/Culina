from __future__ import annotations

from typing import Any

from app.core.enums import ActivityHighlightKind
from app.services.activity import ActivityHighlight
from app.services.ai_operations.registry_types import (
    DraftHighlightContext,
    DraftOperationRegistry,
)


def reduce_activity_highlights(
    candidates: list[ActivityHighlight],
) -> ActivityHighlight | None:
    if not candidates:
        return None
    kinds = {candidate.kind for candidate in candidates}
    if len(kinds) != 1:
        return None
    kind = candidates[0].kind
    if len(candidates) == 1:
        return candidates[0]
    noun = {
        ActivityHighlightKind.SHOPPING: "组采购入库",
        ActivityHighlightKind.INVENTORY: "组库存处理",
        ActivityHighlightKind.MEAL_PLAN: "组菜单安排",
        ActivityHighlightKind.MEAL: "项餐食记录",
        ActivityHighlightKind.FAMILY: "项家庭协作",
    }[kind]
    return ActivityHighlight(kind=kind, summary=f"完成 {len(candidates)} {noun}")


def classify_approval_highlight(
    registry: DraftOperationRegistry,
    *,
    draft_type: str,
    submitted_payload: dict[str, Any],
    business_entity: dict[str, Any],
) -> ActivityHighlight | None:
    return registry.classify_highlight(
        DraftHighlightContext(
            draft_type=draft_type,
            submitted_payload=submitted_payload,
            business_entity=business_entity,
        )
    )
