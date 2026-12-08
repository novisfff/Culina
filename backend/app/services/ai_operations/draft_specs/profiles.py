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
    if isinstance(payload.get("operations"), list):
        for operation in payload["operations"]:
            if not isinstance(operation, dict):
                continue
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


def _validate_food_profile_approval_value(original: Any, submitted: Any) -> None:
    _validate_single_target_operation_value(original, submitted)
    _validate_profile_attachment_value(original, submitted)


def _validate_ingredient_profile_approval_value(original: Any, submitted: Any) -> None:
    _validate_ingredient_profile_value(original, submitted)
    if isinstance(original, dict) and original.get("action") == "transition_tracking_mode":
        if not isinstance(submitted, dict):
            raise ValueError("食材跟踪模式草稿格式不正确")
        original_payload = original.get("payload") if isinstance(original.get("payload"), dict) else {}
        submitted_payload = submitted.get("payload") if isinstance(submitted.get("payload"), dict) else {}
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
    _validate_profile_attachment_value(original, submitted)


def _approval_config_for_ingredient_profile(payload: dict[str, Any]) -> dict[str, str]:
    config = _base_config("ingredient_profile")
    operations = payload.get("operations")
    if isinstance(operations, list):
        total = len(operations)
        config.update(
            {
                "approval_type": "ingredient.create",
                "operation_type": "ingredient.create",
                "title": f"确认创建 {total} 个食材档案",
                "instruction": "确认后会批量创建当前家庭的食材档案，不会登记库存数量。",
                "approve_label": "创建食材",
                "reject_label": "暂不创建",
            }
        )
        return config
    action = str(payload.get("action") or "create")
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
    elif action == "update":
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
    else:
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
    if payload.get("action"):
        action = str(payload.get("action") or "create")
        item_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
        label = item_payload.get("name") or payload.get("targetId") or "食物资料"
        action_label = {"create": "创建", "update": "更新", "set_favorite": "收藏"}.get(action, "处理")
        return f"{action_label}食物 · {label}"
    return f"{payload.get('name')} · {payload.get('category')}"


def _preview_ingredient_profile(payload: dict[str, Any]) -> str:
    if isinstance(payload.get("operations"), list):
        return f"创建 {len(payload.get('operations') or [])} 个食材"
    raw_action = str(payload.get("action") or "create")
    item_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
    name = item_payload.get("name") or before.get("name") or "未命名食材"
    if raw_action == "transition_tracking_mode":
        return f"切换管理方式 · {name}"
    action = "更新" if raw_action == "update" else "创建"
    return f"{action}食材 · {name}"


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
