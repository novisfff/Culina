from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.services.ai_contracts.attachments import validate_submitted_attachment_subset
from app.services.ai_contracts.draft_validation import (
    normalize_recipe_cook_draft,
    normalize_recipe_draft_for_tools,
)
from app.core.enums import ActivityHighlightKind
from app.repos.media import get_recipe_media_map
from app.services.activity import ActivityHighlight
from app.services.ai_auto_execution.policy_types import AICacheScope, DraftExecutionReceipt
from app.services.ai_operations.recipe_cook import execute_recipe_cook_draft
from app.services.ai_operations.recipes import execute_recipe_draft
from app.services.ai_operations.recovery_loaders import load_recipe_current_value
from app.services.ai_operations.registry_types import (
    DraftExecuteContext,
    DraftHighlightContext,
    DraftNormalizeContext,
    DraftOperationSpec,
    DraftPostExecuteContext,
    DraftResultMetadata,
    default_business_entity_records as _default_business_entity_records,
)
from app.services.media_references import media_reference_id
from app.services.serializers import serialize_recipe
from app.services.ai_operations.draft_specs.common import _base_config, _spec, _validate_single_target_operation_value


RECIPE_COOK_APPROVAL_PROTECTED_FIELDS = (
    "draftType",
    "schemaVersion",
    "recipeId",
    "title",
    "expectedRowVersion",
    "before",
    "servings",
    "participantUserIds",
    "planItemId",
    "expectedPlanItemRowVersion",
    "allowPartialInventoryDeduction",
    "previewItems",
    "shortages",
    "inventoryBoundaries",
)


def _recipe_media_ids(payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return []
    nested = payload.get("payload")
    if isinstance(nested, dict) and isinstance(nested.get("media_ids"), list):
        return [str(media_id) for media_id in nested["media_ids"] if media_id is not None]
    return []


def _recipe_step_media_ids(payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return []
    nested = payload.get("payload")
    if not isinstance(nested, dict) or not isinstance(nested.get("steps"), list):
        return []
    media_ids: list[str] = []
    for step in nested["steps"]:
        if not isinstance(step, dict) or not isinstance(step.get("step_images"), list):
            continue
        for entry in step["step_images"]:
            if not isinstance(entry, dict):
                continue
            media_id = entry.get("media_id") if "media_id" in entry else entry.get("mediaId")
            if media_id is not None and str(media_id).strip():
                media_ids.append(str(media_id).strip())
    return media_ids


def _canonicalize_recipe_before_for_approval(before: Any) -> Any:
    if not isinstance(before, dict):
        return before
    raw_steps = before.get("steps")
    if not isinstance(raw_steps, list):
        return before
    normalized_steps: list[Any] = []
    for step in raw_steps:
        if not isinstance(step, dict) or not isinstance(step.get("step_images"), list):
            normalized_steps.append(step)
            continue
        normalized_images: list[Any] = []
        for entry in step["step_images"]:
            if not isinstance(entry, dict):
                normalized_images.append(entry)
                continue
            normalized_images.append(
                {
                    **entry,
                    "image": media_reference_id(entry.get("image")),
                }
            )
        normalized_steps.append({**step, "step_images": normalized_images})
    return {**before, "steps": normalized_steps}


def _validate_recipe_approval_value(original: Any, submitted: Any) -> None:
    if (
        not isinstance(original, dict)
        or not isinstance(submitted, dict)
        or original.get("schemaVersion") != "recipe_operation.v1"
        or original.get("action") not in {"create", "update", "delete"}
        or not isinstance(submitted.get("payload"), dict)
    ):
        raise ValueError("菜谱草稿仅支持 recipe_operation.v1，请使用 action + payload 结构")
    _validate_single_target_operation_value(
        {**original, "before": _canonicalize_recipe_before_for_approval(original.get("before"))},
        {**submitted, "before": _canonicalize_recipe_before_for_approval(submitted.get("before"))},
    )
    original_cover_ids = _recipe_media_ids(original)
    validate_submitted_attachment_subset(
        original_media_ids=original_cover_ids,
        submitted_media_ids=_recipe_media_ids(submitted),
    )
    validate_submitted_attachment_subset(
        original_media_ids=[*original_cover_ids, *_recipe_step_media_ids(original)],
        submitted_media_ids=_recipe_step_media_ids(submitted),
    )


def _validate_recipe_cook_approval_value(original: Any, submitted: Any) -> None:
    if not isinstance(original, dict) or not isinstance(submitted, dict):
        raise ValueError("做菜草稿格式不正确")
    for alias in (
        "expected_row_version",
        "expected_plan_item_row_version",
        "expected_food_plan_item_row_version",
        "plan_item_id",
        "food_plan_item_id",
        "recipe_id",
        "allow_partial_inventory_deduction",
    ):
        if alias in submitted and submitted.get(alias) != original.get(alias):
            raise ValueError("菜谱目标、份数、关联计划或库存预览不能在确认阶段修改，请重新生成做菜草稿")
    for field in RECIPE_COOK_APPROVAL_PROTECTED_FIELDS:
        orig_val = original.get(field)
        sub_val = submitted.get(field)
        if field == "allowPartialInventoryDeduction":
            if orig_val is not None and not isinstance(orig_val, bool):
                raise ValueError("做菜草稿格式不正确")
            if sub_val is not None and not isinstance(sub_val, bool):
                raise ValueError("菜谱目标、份数、关联计划或库存预览不能在确认阶段修改，请重新生成做菜草稿")
            orig_bool = bool(orig_val) if orig_val is not None else False
            sub_bool = bool(sub_val) if sub_val is not None else False
            if orig_bool != sub_bool:
                raise ValueError("菜谱目标、份数、关联计划或库存预览不能在确认阶段修改，请重新生成做菜草稿")
            continue
        if orig_val != sub_val or (
            field in {"expectedRowVersion", "expectedPlanItemRowVersion"}
            and type(orig_val) is not type(sub_val)
        ):
            raise ValueError("菜谱目标、份数、关联计划或库存预览不能在确认阶段修改，请重新生成做菜草稿")


def _approval_config_for_recipe(payload: dict[str, Any]) -> dict[str, str]:
    config = _base_config("recipe")
    action = str(payload.get("action") or "create")
    if action == "update":
        config.update(
            {
                "value_key": "draft",
                "widget": "textarea",
                "approval_type": "recipe.update",
                "operation_type": "recipe.update",
                "title": "确认更新菜谱",
                "instruction": "确认后会更新当前家庭的菜谱资料，并同步关联家常菜。",
                "approve_label": "更新菜谱",
                "reject_label": "暂不更新",
            }
        )
    elif action == "delete":
        config.update(
            {
                "value_key": "draft",
                "widget": "textarea",
                "approval_type": "recipe.delete",
                "operation_type": "recipe.delete",
                "title": "确认删除菜谱",
                "instruction": "确认后会删除菜谱，并按现有业务规则处理同步食物和媒体绑定。",
                "approve_label": "删除菜谱",
                "reject_label": "暂不删除",
            }
        )
    return config


def _normalize_recipe(context: DraftNormalizeContext) -> dict[str, Any]:
    try:
        return normalize_recipe_draft_for_tools(
            context.db,
            family_id=context.family_id,
            payload=context.payload,
            phase=context.phase,
        )
    except ValidationError as exc:
        raise ValueError("菜谱草稿字段不完整或格式不正确") from exc


def _normalize_recipe_cook(context: DraftNormalizeContext) -> dict[str, Any]:
    try:
        normalized = normalize_recipe_cook_draft(
            context.db,
            family_id=context.family_id,
            user_id=context.user_id,
            payload=context.payload,
            phase=context.phase,
        )
        if context.phase == "approval":
            for field in RECIPE_COOK_APPROVAL_PROTECTED_FIELDS:
                if field == "allowPartialInventoryDeduction":
                    raw_val = context.payload.get(field)
                    normalized[field] = bool(raw_val) if isinstance(raw_val, bool) else False
                else:
                    normalized[field] = context.payload.get(field)
        return normalized
    except ValidationError as exc:
        raise ValueError("做菜草稿字段不完整或格式不正确") from exc


def _execute_recipe(context: DraftExecuteContext) -> DraftExecutionReceipt:
    payload = context.payload
    if payload.get("action") == "delete":
        recipe_id = str(payload.get("targetId"))
        before = (payload.get("before") or {}) if isinstance(payload.get("before"), dict) else {}
        title = str(before.get("title") or "")
        execute_recipe_draft(
            context.db,
            family_id=context.family_id,
            user_id=context.user_id,
            payload=payload,
        )
        return DraftExecutionReceipt(
            business_entity={"id": recipe_id, "title": title, "deleted": True},
            entity_ids=(recipe_id,),
            cache_scopes=("recipe", "food", "ai_conversation"),
            revert_adapter_key=None,
            revert_context=None,
        )
    before_title = (
        str((payload.get("before") or {}).get("title"))
        if payload.get("action") == "update"
        and isinstance(payload.get("before"), dict)
        and isinstance((payload.get("before") or {}).get("title"), str)
        else None
    )
    recipe = execute_recipe_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        payload=payload,
    )
    media_map = get_recipe_media_map(
        context.db,
        family_id=context.family_id,
        recipe_ids=[recipe.id],
    )
    scopes: list[AICacheScope] = ["recipe", "food"]
    if before_title is not None and recipe.title != before_title:
        scopes.append("meal_plan")
    scopes.append("ai_conversation")
    return DraftExecutionReceipt(
        business_entity=serialize_recipe(recipe, media_map),
        entity_ids=(recipe.id,),
        cache_scopes=tuple(scopes),
        revert_adapter_key=None,
        revert_context=None,
    )


def _execute_recipe_cook(context: DraftExecuteContext) -> DraftExecutionReceipt:
    business_entity, entity_ids = execute_recipe_cook_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        payload=context.payload,
        operation_idempotency_key=context.operation_idempotency_key,
        committed_at=context.committed_at,
        revertible_until=context.revertible_until,
    )
    scopes: list[AICacheScope] = ["recipe", "meal_log"]
    if business_entity.get("plan_item_id"):
        scopes.append("meal_plan")
    if business_entity.get("consumed_items"):
        scopes.append("inventory")
    scopes.append("ai_conversation")
    cook_log_id = entity_ids[0] if len(entity_ids) == 1 and str(entity_ids[0]).strip() else None
    return DraftExecutionReceipt(
        business_entity=business_entity,
        entity_ids=tuple(entity_ids),
        cache_scopes=tuple(scopes),
        revert_adapter_key="recipe_cook.v1" if cook_log_id else None,
        revert_context=(
            {"schema_version": 1, "recipe_cook_log_id": cook_log_id}
            if cook_log_id
            else None
        ),
    )


def _recipe_cook_business_entity_records(entity_payload: Any, entity_type: str) -> list[dict[str, Any]]:
    if (
        isinstance(entity_payload, dict)
        and entity_type == "RecipeCookLog"
        and isinstance(entity_payload.get("cook_log"), dict)
    ):
        return [entity_payload["cook_log"]]
    return _default_business_entity_records(entity_payload, entity_type)


def _preview_recipe(payload: dict[str, Any]) -> str:
    action = str(payload.get("action") or "create")
    if action == "create":
        recipe_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
        return f"创建菜谱 · {recipe_payload.get('title') or '未命名菜谱'}"
    before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
    action_label = {"update": "更新", "delete": "删除"}.get(action, "处理")
    return f"{action_label}菜谱 · {before.get('title') or payload.get('targetId') or '菜谱'}"


def _preview_recipe_cook(payload: dict[str, Any]) -> str:
    shortages = payload.get("shortages") or []
    suffix = " · 库存不足" if shortages else ""
    return f"做菜 · {payload.get('title') or '菜谱'} · {payload.get('servings')} 份{suffix}"


def _classify_recipe_cook_highlight(context: DraftHighlightContext) -> ActivityHighlight | None:
    cook_log = context.business_entity.get("cook_log")
    meal_log = context.business_entity.get("meal_log")
    meal_log_id = context.business_entity.get("meal_log_id")
    if not isinstance(cook_log, dict) and not isinstance(meal_log, dict):
        return None
    title = str(
        context.business_entity.get("title")
        or context.submitted_payload.get("title")
        or "一道菜"
    ).strip()
    recorded_meal = isinstance(meal_log, dict) or bool(meal_log_id)
    summary = f"完成 {title} 并记录用餐" if recorded_meal else f"完成 {title}"
    return ActivityHighlight(
        kind=ActivityHighlightKind.MEAL,
        summary=summary,
    )


def recipe_operation_specs() -> list[DraftOperationSpec]:
    return [
        _spec(
            "recipe",
            normalize=_normalize_recipe,
            execute=_execute_recipe,
            approval_config=_approval_config_for_recipe,
            preview_summary=_preview_recipe,
            validate_approval_value=_validate_recipe_approval_value,
            result_metadata=DraftResultMetadata(
                workspace_label="菜谱库",
                count_noun="个菜谱",
                fallback_label="菜谱",
            ),
            load_current_value=load_recipe_current_value,
        ),
        _spec(
            "recipe_cook",
            normalize=_normalize_recipe_cook,
            execute=_execute_recipe_cook,
            preview_summary=_preview_recipe_cook,
            validate_approval_value=_validate_recipe_cook_approval_value,
            highlight_classifier=_classify_recipe_cook_highlight,
            business_entity_records=_recipe_cook_business_entity_records,
            result_metadata=DraftResultMetadata(
                workspace_label="做菜记录",
                count_noun="条做菜记录",
                fallback_label="做菜记录",
                default_action="cook",
            ),
        ),
    ]
