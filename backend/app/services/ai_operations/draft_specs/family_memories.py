from __future__ import annotations

from typing import Any

from app.services.ai_operations.draft_specs.common import _base_config, _spec, _version_identity
from app.services.ai_operations.family_memories import (
    execute_family_memory_draft_receipt,
    normalize_family_memory_draft,
)
from app.services.ai_operations.registry_types import (
    DraftNormalizeContext,
    DraftOperationSpec,
    DraftResultMetadata,
)


def _validate_family_memory_approval_value(original: Any, submitted: Any) -> None:
    if not isinstance(original, dict) or not isinstance(submitted, dict):
        raise ValueError("家庭记忆草稿格式不正确。")
    orig_action = str(original.get("action") or "create")
    sub_action = str(submitted.get("action") or "create")
    if orig_action != sub_action:
        raise ValueError("确认阶段不能修改记忆操作类型。")
    if orig_action in {"update", "delete"}:
        if str(original.get("targetId") or "") != str(submitted.get("targetId") or ""):
            raise ValueError("确认阶段不能修改目标记忆条目。")
        if _version_identity(original.get("expectedRowVersion")) != _version_identity(
            submitted.get("expectedRowVersion")
        ):
            raise ValueError("确认阶段不能修改记忆版本基线。")


def _approval_config_for_family_memory(payload: dict[str, Any]) -> dict[str, str]:
    config = _base_config("family_memory")
    action = str(payload.get("action") or "create")
    if action == "update":
        config.update(
            {
                "approval_type": "family_memory.update",
                "operation_type": "family_memory.update",
                "title": "确认更新小灶记住的事",
                "instruction": "请核对更新后的内容与可见范围，确认后即生效。",
                "approve_label": "确认更新",
                "reject_label": "暂不更新",
            }
        )
    elif action == "delete":
        config.update(
            {
                "approval_type": "family_memory.delete",
                "operation_type": "family_memory.delete",
                "title": "确认遗忘这条记忆",
                "instruction": "确认后小灶将不再参考这条记忆，之后可随时重新添加。",
                "approve_label": "确认删除",
                "reject_label": "保留记忆",
            }
        )
    return config


def _normalize_family_memory(context: DraftNormalizeContext) -> dict[str, Any]:
    return normalize_family_memory_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        conversation_id=context.conversation_id,
        payload=context.payload,
        phase=context.phase,
    )


def _preview_family_memory(payload: dict[str, Any]) -> str:
    action = str(payload.get("action") or "create")
    scope_label = "全家共享" if payload.get("scope") == "family" else "仅我可见"
    content = str(payload.get("content") or "").strip()
    snippet = content if len(content) <= 28 else f"{content[:27]}…"
    action_label = {"create": "记住", "update": "更新记忆", "delete": "删除记忆"}.get(action, "记忆")
    return f"{action_label}（{scope_label}）· {snippet or '未填写内容'}"


def family_memory_operation_specs() -> list[DraftOperationSpec]:
    return [
        _spec(
            "family_memory",
            normalize=_normalize_family_memory,
            execute=execute_family_memory_draft_receipt,
            approval_config=_approval_config_for_family_memory,
            preview_summary=_preview_family_memory,
            validate_approval_value=_validate_family_memory_approval_value,
            result_metadata=DraftResultMetadata(
                workspace_label="小灶记住的事",
                count_noun="条记忆",
                fallback_label="家庭记忆",
            ),
        )
    ]
