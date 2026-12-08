from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.services.ai_contracts.attachments import validate_submitted_attachment_subset
from app.services.ai_contracts.draft_validation import (
    normalize_food_profile_draft_for_tools,
    normalize_ingredient_profile_draft,
)
from app.repos.media import build_media_map, get_media_assets_for_entities
from app.services.ai_auto_execution.policy_types import DraftExecutionReceipt
from app.services.ai_operations.foods import execute_food_profile_draft_receipt
from app.services.ai_operations.ingredients import execute_ingredient_profile_draft
from app.services.ai_operations.recovery_loaders import (
    load_food_profile_current_value,
    load_ingredient_profile_current_value,
)
from app.services.ai_operations.registry_types import (
    DraftExecuteContext,
    DraftNormalizeContext,
    DraftOperationSpec,
    DraftResultMetadata,
)
from app.services.serializers import serialize_ingredient
from app.services.ai_operations.draft_specs.common import (
    _base_config,
    _spec,
    _validate_ingredient_profile_value,
    _validate_single_target_operation_value,
    _version_identity,
)


def _profile_media_ids(payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return []
    collected: list[str] = []
    if isinstance(payload.get("media_ids"), list):
        collected.extend(str(media_id) for media_id in payload["media_ids"] if media_id is not None)
    nested = payload.get("payload")
    if isinstance(nested, dict) and isinstance(nested.get("media_ids"), list):
        collected.extend(str(media_id) for media_id in nested["media_ids"] if media_id is not None)
    return collected


def _extract_single_operation_media_ids(operation: Any) -> list[str]:
    if not isinstance(operation, dict):
        return []
    collected: list[str] = []
    if isinstance(operation.get("media_ids"), list):
        collected.extend(str(media_id) for media_id in operation["media_ids"] if media_id is not None)
    op_payload = operation.get("payload")
    if isinstance(op_payload, dict) and isinstance(op_payload.get("media_ids"), list):
        collected.extend(str(media_id) for media_id in op_payload["media_ids"] if media_id is not None)
    return collected


def _validate_profile_attachment_value(original: Any, submitted: Any) -> None:
    validate_submitted_attachment_subset(
        original_media_ids=_profile_media_ids(original),
        submitted_media_ids=_profile_media_ids(submitted),
    )


def validate_ingredient_profile_operation_attachments(original: Any, submitted: Any) -> None:
    """Validate per-operation attachment subsets and reject cross-operation media reuse."""
    if (
        not isinstance(original, dict)
        or not isinstance(original.get("operations"), list)
        or not isinstance(submitted, dict)
        or not isinstance(submitted.get("operations"), list)
    ):
        raise ValueError("食材档案草稿格式不正确")
    # Reject any smuggled top-level media_ids outside operations[].
    top_level_submitted_media = _profile_media_ids(submitted)
    if top_level_submitted_media:
        validate_submitted_attachment_subset(
            original_media_ids=[],
            submitted_media_ids=top_level_submitted_media,
        )

    def _op_match_key(operation: Any) -> tuple[str, str, str]:
        if not isinstance(operation, dict):
            return ("", "", "")
        return (
            str(operation.get("operationId") or ""),
            str(operation.get("action") or ""),
            str(operation.get("targetId") or ""),
        )

    orig_media_queues: dict[tuple[str, str, str], list[list[str]]] = {}
    for orig_op in original["operations"]:
        key = _op_match_key(orig_op)
        orig_media_queues.setdefault(key, []).append(_extract_single_operation_media_ids(orig_op))

    seen_submitted_media_ids: set[str] = set()
    for sub_op in submitted["operations"]:
        key = _op_match_key(sub_op)
        queue = orig_media_queues.get(key)
        orig_op_media = queue.pop(0) if queue else []
        sub_op_media = _extract_single_operation_media_ids(sub_op)
        validate_submitted_attachment_subset(
            original_media_ids=orig_op_media,
            submitted_media_ids=sub_op_media,
        )
        normalized_op_media = {media_id.strip() for media_id in sub_op_media if media_id.strip()}
        if normalized_op_media & seen_submitted_media_ids:
            raise ValueError("同一附件不能同时绑定到多个食材档案")
        seen_submitted_media_ids.update(normalized_op_media)


def _validate_food_profile_approval_value(original: Any, submitted: Any) -> None:
    if (
        not isinstance(original, dict)
        or not isinstance(submitted, dict)
        or original.get("schemaVersion") != "food_profile_operation.v1"
        or original.get("action") not in {"create", "update", "set_favorite"}
        or not isinstance(submitted.get("payload"), dict)
    ):
        raise ValueError("食物资料草稿仅支持 food_profile_operation.v1，请使用 action + payload 结构")
    _validate_single_target_operation_value(original, submitted)
    _validate_profile_attachment_value(original, submitted)


def validate_ingredient_transition_boundaries(original: Any, submitted: Any) -> None:
    """Validate immutable tracking-transition boundaries inside `ingredient_profile_operation.v1` operations."""
    if not isinstance(original, dict) or not isinstance(original.get("operations"), list):
        return
    orig_transitions = [
        op
        for op in original["operations"]
        if isinstance(op, dict) and op.get("action") == "transition_tracking_mode"
    ]
    if not orig_transitions:
        return
    if not isinstance(submitted, dict) or not isinstance(submitted.get("operations"), list):
        raise ValueError("食材跟踪模式草稿格式不正确")

    def _observed_batches_identity(value: Any) -> Any:
        if not isinstance(value, list):
            return (type(value), repr(value))
        return [
            (
                str(item.get("inventory_item_id") or "") if isinstance(item, dict) else repr(item),
                _version_identity(item.get("expected_row_version")) if isinstance(item, dict) else None,
                sorted(item.keys()) if isinstance(item, dict) else None,
            )
            for item in value
        ]

    sub_by_op_id = {
        str(op.get("operationId") or ""): op
        for op in submitted["operations"]
        if isinstance(op, dict) and str(op.get("operationId") or "")
    }
    for orig_op in orig_transitions:
        op_id = str(orig_op.get("operationId") or "")
        sub_op = sub_by_op_id.get(op_id)
        if not isinstance(sub_op, dict):
            continue
        original_payload = orig_op.get("payload") if isinstance(orig_op.get("payload"), dict) else {}
        submitted_payload = sub_op.get("payload") if isinstance(sub_op.get("payload"), dict) else {}
        if (
            original_payload.get("target_mode") != submitted_payload.get("target_mode")
            or _version_identity(original_payload.get("expected_ingredient_row_version"))
            != _version_identity(submitted_payload.get("expected_ingredient_row_version"))
            or _version_identity(original_payload.get("expected_state_row_version"))
            != _version_identity(submitted_payload.get("expected_state_row_version"))
            or _observed_batches_identity(original_payload.get("observed_batches"))
            != _observed_batches_identity(submitted_payload.get("observed_batches"))
        ):
            raise ValueError("确认阶段不能修改跟踪模式目标或并发边界")


def _validate_ingredient_profile_approval_value(original: Any, submitted: Any) -> None:
    if (
        not isinstance(original, dict)
        or original.get("schemaVersion") != "ingredient_profile_operation.v1"
        or not isinstance(original.get("operations"), list)
        or not original["operations"]
    ):
        raise ValueError("食材档案草稿仅支持 ingredient_profile_operation.v1，请提供非空 operations 列表")
    _validate_ingredient_profile_value(original, submitted)
    validate_ingredient_transition_boundaries(original, submitted)
    validate_ingredient_profile_operation_attachments(original, submitted)


def _approval_config_for_ingredient_profile(payload: dict[str, Any]) -> dict[str, str]:
    config = _base_config("ingredient_profile")
    operations = payload.get("operations") if isinstance(payload.get("operations"), list) else []
    total = len(operations)
    if total == 1 and isinstance(operations[0], dict):
        action = str(operations[0].get("action") or "create")
        if action == "transition_tracking_mode":
            config.update(
                {
                    "approval_type": "ingredient.transition_tracking_mode",
                    "operation_type": "ingredient.transition_tracking_mode",
                    "title": "确认切换数量记录方式",
                    "instruction": "确认后会按所选库存表示原子切换数量记录方式；目标、库存批次和版本边界不能在确认阶段修改。",
                    "approve_label": "确认切换",
                    "reject_label": "暂不切换",
                }
            )
            return config
        if action == "update":
            config.update(
                {
                    "approval_type": "ingredient.update",
                    "operation_type": "ingredient.update",
                    "title": "确认更新食材档案",
                    "instruction": "确认后会更新当前家庭的食材档案。",
                    "approve_label": "更新食材",
                    "reject_label": "暂不更新",
                }
            )
            return config
        config.update(
            {
                "approval_type": "ingredient.create",
                "operation_type": "ingredient.create",
                "title": "确认创建食材档案",
                "instruction": "确认后会创建当前家庭的食材档案。",
                "approve_label": "创建食材",
                "reject_label": "暂不创建",
            }
        )
        return config
    actions = {str(op.get("action") or "") for op in operations if isinstance(op, dict)}
    if actions == {"update"}:
        config.update(
            {
                "approval_type": "ingredient.update",
                "operation_type": "ingredient.update",
                "title": f"确认更新 {total} 个食材档案",
                "instruction": "确认后会批量更新当前家庭的食材档案。",
                "approve_label": "更新食材",
                "reject_label": "暂不更新",
            }
        )
        return config
    config.update(
        {
            "approval_type": "ingredient.create",
            "operation_type": "ingredient.create",
            "title": f"确认创建 {total} 个食材档案" if actions == {"create"} else f"确认处理 {total} 个食材档案",
            "instruction": "确认后会批量处理当前家庭的食材档案，不会登记库存数量。",
            "approve_label": "创建食材" if actions == {"create"} else "确认写入食材",
            "reject_label": "暂不创建" if actions == {"create"} else "暂不写入",
        }
    )
    return config


def _approval_config_for_food_profile(payload: dict[str, Any]) -> dict[str, str]:
    config = _base_config("food_profile")
    action = str(payload.get("action") or "create")
    if action == "update":
        config.update(
            {
                "approval_type": "food.update",
                "operation_type": "food.update",
                "title": "确认更新食物资料",
                "instruction": "确认后会更新当前家庭的食物资料。",
                "approve_label": "更新食物",
                "reject_label": "暂不更新",
            }
        )
    elif action == "set_favorite":
        favorite = bool((payload.get("payload") or {}).get("favorite"))
        config.update(
            {
                "approval_type": "food.favorite",
                "operation_type": "food.favorite",
                "title": "确认更新收藏状态",
                "instruction": f"确认后会将该食物{'加入' if favorite else '移出'}收藏。",
                "approve_label": "确认更新收藏",
                "reject_label": "暂不更新",
            }
        )
    return config


def _normalize_food_profile(context: DraftNormalizeContext) -> dict[str, Any]:
    try:
        return normalize_food_profile_draft_for_tools(
            context.db,
            family_id=context.family_id,
            payload=context.payload,
            phase=context.phase,
        )
    except ValidationError as exc:
        raise ValueError("食物资料草稿字段不完整或格式不正确") from exc


def _normalize_ingredient_profile(context: DraftNormalizeContext) -> dict[str, Any]:
    try:
        return normalize_ingredient_profile_draft(
            context.db,
            family_id=context.family_id,
            payload=context.payload,
            phase=context.phase,
        )
    except ValidationError as exc:
        raise ValueError("食材档案草稿字段不完整或格式不正确") from exc


def _execute_ingredient_profile(context: DraftExecuteContext) -> DraftExecutionReceipt:
    ingredient_result = execute_ingredient_profile_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        payload=context.payload,
    )
    if isinstance(ingredient_result, list):
        ingredient_ids = [ingredient.id for ingredient in ingredient_result]
        media_map = build_media_map(
            get_media_assets_for_entities(
                context.db,
                family_id=context.family_id,
                entity_type="ingredient",
                entity_ids=ingredient_ids,
            )
        )
        return DraftExecutionReceipt(
            business_entity={
                "items": [serialize_ingredient(ingredient, media_map) for ingredient in ingredient_result]
            },
            entity_ids=tuple(ingredient_ids),
            cache_scopes=("inventory", "ai_conversation"),
            revert_adapter_key=None,
            revert_context=None,
        )
    media_map = build_media_map(
        get_media_assets_for_entities(
            context.db,
            family_id=context.family_id,
            entity_type="ingredient",
            entity_ids=[ingredient_result.id],
        )
    )
    return DraftExecutionReceipt(
        business_entity=serialize_ingredient(ingredient_result, media_map),
        entity_ids=(ingredient_result.id,),
        cache_scopes=("inventory", "ai_conversation"),
        revert_adapter_key=None,
        revert_context=None,
    )


def _preview_food_profile(payload: dict[str, Any]) -> str:
    action = str(payload.get("action") or "create")
    item_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
    label = item_payload.get("name") or before.get("name") or payload.get("targetId") or "食物资料"
    action_label = {"create": "创建", "update": "更新", "set_favorite": "收藏"}.get(action, "处理")
    return f"{action_label}食物 · {label}"


def _preview_ingredient_profile(payload: dict[str, Any]) -> str:
    operations = payload.get("operations") if isinstance(payload.get("operations"), list) else []
    if len(operations) == 1 and isinstance(operations[0], dict):
        op = operations[0]
        raw_action = str(op.get("action") or "create")
        item_payload = op.get("payload") if isinstance(op.get("payload"), dict) else {}
        before = op.get("before") if isinstance(op.get("before"), dict) else {}
        name = item_payload.get("name") or before.get("name") or "未命名食材"
        if raw_action == "transition_tracking_mode":
            return f"切换管理方式 · {name}"
        action = "更新" if raw_action == "update" else "创建"
        return f"{action}食材 · {name}"
    actions = {str(op.get("action") or "") for op in operations if isinstance(op, dict)}
    if actions == {"update"}:
        return f"更新 {len(operations)} 个食材"
    if actions == {"create"}:
        return f"创建 {len(operations)} 个食材"
    return f"处理 {len(operations)} 个食材"


def profile_operation_specs() -> list[DraftOperationSpec]:
    return [
        _spec(
            "food_profile",
            normalize=_normalize_food_profile,
            execute=execute_food_profile_draft_receipt,
            approval_config=_approval_config_for_food_profile,
            preview_summary=_preview_food_profile,
            validate_approval_value=_validate_food_profile_approval_value,
            result_metadata=DraftResultMetadata(
                workspace_label="食物库",
                count_noun="个食物",
                fallback_label="食物",
            ),
            load_current_value=load_food_profile_current_value,
        ),
        _spec(
            "ingredient_profile",
            normalize=_normalize_ingredient_profile,
            execute=_execute_ingredient_profile,
            approval_config=_approval_config_for_ingredient_profile,
            preview_summary=_preview_ingredient_profile,
            validate_approval_value=_validate_ingredient_profile_approval_value,
            result_metadata=DraftResultMetadata(
                workspace_label="食材库",
                count_noun="个食材",
                fallback_label="食材",
            ),
            load_current_value=load_ingredient_profile_current_value,
        ),
    ]
