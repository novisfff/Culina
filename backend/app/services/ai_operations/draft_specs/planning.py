from __future__ import annotations

from typing import Any

from app.services.ai_contracts.attachments import validate_submitted_attachment_subset
from app.services.ai_contracts.draft_validation import (
    normalize_meal_log_draft,
    normalize_meal_plan_draft,
    normalize_shopping_list_draft,
)
from app.core.enums import ActivityHighlightKind
from app.services.activity import ActivityHighlight
from app.services.ai_operations.meal_logs import execute_meal_log_draft_receipt
from app.services.ai_operations.meal_plans import execute_meal_plan_draft_receipt
from app.services.ai_operations.recovery_loaders import (
    load_meal_log_current_value,
    load_meal_plan_current_value,
    load_shopping_list_current_value,
)
from app.services.ai_operations.registry_types import (
    DraftHighlightContext,
    DraftNormalizeContext,
    DraftOperationSpec,
    DraftResultMetadata,
)
from app.services.ai_operations.shopping import execute_shopping_list_draft_receipt
from app.services.ai_operations.draft_specs.common import (
    _base_config,
    _build_operation_copy,
    _spec,
    _validate_operation_list_value,
    _validate_single_target_operation_value,
    _version_identity,
)


def _meal_log_media_ids(payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return []
    meal_payload = payload.get("payload") if payload.get("action") in {"create", "update_details"} else payload
    if not isinstance(meal_payload, dict):
        return []
    return [str(media_id) for media_id in meal_payload.get("mediaIds") or []]


def _validate_meal_log_approval_value(original: Any, submitted: Any) -> None:
    _validate_single_target_operation_value(original, submitted)
    if isinstance(original, dict) and original.get("action") == "update_composition":
        if not isinstance(submitted, dict) or _version_identity(submitted.get("expectedRowVersion")) != _version_identity(original.get("expectedRowVersion")):
            raise ValueError("确认阶段不能修改餐食记录版本基线")
        original_payload = original.get("payload") if isinstance(original.get("payload"), dict) else {}
        submitted_payload = submitted.get("payload") if isinstance(submitted.get("payload"), dict) else {}
        if (
            original_payload.get("inventoryAdjustment") != "none"
            or submitted_payload.get("inventoryAdjustment") != "none"
        ):
            raise ValueError("餐食组成纠错不能修改历史库存策略")
    orig_inner = (
        original.get("payload")
        if isinstance(original, dict) and original.get("action") == "create" and isinstance(original.get("payload"), dict)
        else original
    )
    sub_inner = (
        submitted.get("payload")
        if isinstance(submitted, dict) and submitted.get("action") == "create" and isinstance(submitted.get("payload"), dict)
        else submitted
    )
    if isinstance(orig_inner, dict) and isinstance(sub_inner, dict) and (
        not isinstance(original, dict) or original.get("action") in {None, "", "create"}
    ):
        orig_plan_id = (
            str(orig_inner.get("planItemId") or orig_inner.get("plan_item_id") or orig_inner.get("food_plan_item_id") or "")
            or None
        )
        sub_plan_id = (
            str(sub_inner.get("planItemId") or sub_inner.get("plan_item_id") or sub_inner.get("food_plan_item_id") or "")
            or None
        )
        if orig_plan_id != sub_plan_id:
            raise ValueError("确认阶段不能修改关联菜单计划")
        if orig_plan_id is not None and (
            _version_identity(orig_inner.get("expectedPlanItemRowVersion"))
            != _version_identity(sub_inner.get("expectedPlanItemRowVersion"))
            or _version_identity(orig_inner.get("expected_plan_item_row_version"))
            != _version_identity(sub_inner.get("expected_plan_item_row_version"))
            or _version_identity(orig_inner.get("expected_food_plan_item_row_version"))
            != _version_identity(sub_inner.get("expected_food_plan_item_row_version"))
        ):
            raise ValueError("确认阶段不能修改关联菜单计划的版本基线")
        orig_foods = orig_inner.get("foods") if isinstance(orig_inner.get("foods"), list) else []
        sub_foods = sub_inner.get("foods") if isinstance(sub_inner.get("foods"), list) else []
        orig_stock_baselines = {
            (str(entry.get("foodId") or entry.get("food_id") or ""), str(entry.get("stockUnit") or "").strip()): (
                str(entry.get("stockDefaultUnit") or "").strip(),
                str(entry.get("stockConversionRatio") or "").strip(),
            )
            for entry in orig_foods
            if isinstance(entry, dict) and entry.get("deductStock") is True
        }
        for entry in sub_foods:
            if not isinstance(entry, dict) or entry.get("deductStock") is not True:
                continue
            key = (str(entry.get("foodId") or entry.get("food_id") or ""), str(entry.get("stockUnit") or "").strip())
            baseline = orig_stock_baselines.get(key)
            if baseline is None:
                continue
            sub_default_unit = str(entry.get("stockDefaultUnit") or "").strip()
            sub_ratio = str(entry.get("stockConversionRatio") or "").strip()
            if (sub_default_unit and baseline[0] and sub_default_unit != baseline[0]) or (
                sub_ratio and baseline[1] and sub_ratio != baseline[1]
            ):
                raise ValueError("确认阶段不能修改库存换算基线")
    validate_submitted_attachment_subset(
        original_media_ids=_meal_log_media_ids(original),
        submitted_media_ids=_meal_log_media_ids(submitted),
    )


def _validate_shopping_list_approval_value(original: Any, submitted: Any) -> None:
    _validate_operation_list_value(original, submitted)
    if (
        isinstance(original, dict)
        and isinstance(submitted, dict)
        and isinstance(original.get("operations"), list)
        and isinstance(submitted.get("operations"), list)
    ):
        for orig_op, sub_op in zip(original["operations"], submitted["operations"], strict=False):
            if not isinstance(orig_op, dict) or not isinstance(sub_op, dict):
                continue
            if orig_op.get("action") == "set_done" and sub_op.get("action") == "set_done":
                orig_payload = orig_op.get("payload") if isinstance(orig_op.get("payload"), dict) else {}
                sub_payload = sub_op.get("payload") if isinstance(sub_op.get("payload"), dict) else {}
                if orig_payload.get("done") is False and sub_payload.get("done") is True:
                    raise ValueError("确认阶段不能将恢复待买修改为标记已买")


def _approval_config_for_meal_plan(payload: dict[str, Any]) -> dict[str, str]:
    config = _base_config("meal_plan")
    if isinstance(payload.get("operations"), list):
        config.update(
            {
                "approval_type": "meal_plan.apply",
                "operation_type": "meal_plan.apply",
                **_build_operation_copy(
                    create_title="确认添加餐食计划",
                    update_title="确认修改餐食计划",
                    apply_title="确认应用餐食计划变更",
                    mixed_noun="计划调整",
                    create_instruction="确认后会把这些计划项加入家庭菜单计划。",
                    update_instruction="确认后会按草稿修改家庭菜单计划状态、日期或内容。",
                    apply_instruction="确认后会按草稿创建、修改或删除家庭餐食计划。",
                    create_approve_label="添加计划",
                    update_approve_label="修改计划",
                    apply_approve_label="应用计划变更",
                    payload=payload,
                ),
            }
        )
    return config


def _approval_config_for_shopping_list(payload: dict[str, Any]) -> dict[str, str]:
    config = _base_config("shopping_list")
    if isinstance(payload.get("operations"), list):
        config.update(
            {
                "approval_type": "shopping_list.apply",
                "operation_type": "shopping_list.apply",
                **_build_operation_copy(
                    create_title="确认添加购物清单",
                    update_title="确认修改购物清单",
                    apply_title="确认应用购物清单变更",
                    mixed_noun="清单调整",
                    create_instruction="确认后会把这些项目加入购物清单。",
                    update_instruction="确认后会按草稿修改待买数量、备注或完成状态。",
                    apply_instruction="确认后会按草稿创建、修改或删除购物清单项目。",
                    create_approve_label="添加清单",
                    update_approve_label="修改清单",
                    apply_approve_label="应用清单变更",
                    payload=payload,
                ),
            }
        )
    return config


def _approval_config_for_meal_log(payload: dict[str, Any]) -> dict[str, str]:
    config = _base_config("meal_log")
    action = str(payload.get("action") or "create")
    if action == "update_details":
        config.update(
            {
                "approval_type": "meal_log.update",
                "operation_type": "meal_log.update",
                "title": "确认补充餐食记录",
                "instruction": "确认后会更新参与人、备注、心情和媒体。",
                "approve_label": "更新记录",
                "reject_label": "暂不更新",
            }
        )
    elif action == "rate_food":
        config.update(
            {
                "approval_type": "meal_log.rate_food",
                "operation_type": "meal_log.rate_food",
                "title": "确认更新食物评分",
                "instruction": "确认后会更新这条餐食记录里的食物评分。",
                "approve_label": "更新评分",
                "reject_label": "暂不更新",
            }
        )
    elif action == "update_composition":
        config.update(
            {
                "approval_type": "meal_log.update_composition",
                "operation_type": "meal_log.update_composition",
                "title": "确认纠正餐食内容",
                "instruction": "确认后只会纠正这条餐食记录的食物、份数和备注；不会补回、追加或重新计算历史库存，也不会改变关联计划事实。",
                "approve_label": "确认纠正",
                "reject_label": "暂不修改",
            }
        )
    return config


def _normalize_shopping_list(context: DraftNormalizeContext) -> dict[str, Any]:
    return normalize_shopping_list_draft(
        context.db,
        family_id=context.family_id,
        conversation_id=context.conversation_id,
        payload=context.payload,
        phase=context.phase,
    )


def _normalize_meal_plan(context: DraftNormalizeContext) -> dict[str, Any]:
    return normalize_meal_plan_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        payload=context.payload,
        phase=context.phase,
    )


def _normalize_meal_log(context: DraftNormalizeContext) -> dict[str, Any]:
    return normalize_meal_log_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        payload=context.payload,
        phase=context.phase,
    )


def _preview_shopping_list(payload: dict[str, Any]) -> str:
    if payload.get("operations"):
        return f"{len(payload.get('operations') or [])} 个购物清单操作"
    return f"{len(payload.get('items') or [])} 个待采购项"


def _preview_meal_plan(payload: dict[str, Any]) -> str:
    if payload.get("operations"):
        return f"{len(payload.get('operations') or [])} 个餐食计划操作"
    return f"{len(payload.get('items') or [])} 条计划项"


def _preview_meal_log(payload: dict[str, Any]) -> str:
    if payload.get("action"):
        before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
        nested = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
        action = str(payload.get("action") or "create")
        action_label = {"create": "创建", "update_details": "补充", "rate_food": "评分", "update_composition": "纠正组成"}.get(action, "处理")
        label = before.get("date") or payload.get("targetId") or payload.get("date") or nested.get("date")
        return f"{action_label}餐食记录 · {label}"
    return f"{payload.get('date')} · {payload.get('mealType')} · {len(payload.get('foods') or [])} 个食物项"


def _meal_plan_update_is_material(
    *,
    operation: dict[str, Any],
    submitted_operations_by_id: dict[str, dict[str, Any]],
) -> bool:
    """Align with REST: only food_id / plan_date / meal_type changes count."""
    operation_id = str(operation.get("operationId") or operation.get("operation_id") or "")
    submitted = submitted_operations_by_id.get(operation_id) if operation_id else None
    source = submitted if isinstance(submitted, dict) else operation
    before = source.get("before") if isinstance(source.get("before"), dict) else {}
    payload = source.get("payload") if isinstance(source.get("payload"), dict) else {}
    if not before and not payload:
        # Execute result only has action/item and no before snapshot.
        # Without material field evidence, keep historical behavior (count update).
        return True

    def _norm(value: Any) -> str:
        if hasattr(value, "value"):
            return str(value.value)
        if hasattr(value, "isoformat"):
            return value.isoformat()
        return str(value or "")

    before_material = (
        _norm(before.get("foodId") if "foodId" in before else before.get("food_id")),
        _norm(before.get("date") if "date" in before else before.get("plan_date")),
        _norm(before.get("mealType") if "mealType" in before else before.get("meal_type")),
    )
    after_material = (
        _norm(payload.get("foodId") if "foodId" in payload else payload.get("food_id")),
        _norm(payload.get("date") if "date" in payload else payload.get("plan_date")),
        _norm(payload.get("mealType") if "mealType" in payload else payload.get("meal_type")),
    )
    if not any(after_material):
        # Note/status-like payload with no material fields → not eligible.
        return False
    return before_material != after_material


def _classify_meal_plan_highlight(context: DraftHighlightContext) -> ActivityHighlight | None:
    operations = context.business_entity.get("operations")
    submitted_operations = context.submitted_payload.get("operations")
    submitted_operations_by_id: dict[str, dict[str, Any]] = {}
    if isinstance(submitted_operations, list):
        for submitted in submitted_operations:
            if not isinstance(submitted, dict):
                continue
            operation_id = str(submitted.get("operationId") or submitted.get("operation_id") or "")
            if operation_id:
                submitted_operations_by_id[operation_id] = submitted
    if isinstance(operations, list):
        eligible_count = 0
        for operation in operations:
            if not isinstance(operation, dict):
                continue
            action = operation.get("action")
            if action in {"create", "delete"}:
                eligible_count += 1
            elif action == "update" and _meal_plan_update_is_material(
                operation=operation,
                submitted_operations_by_id=submitted_operations_by_id,
            ):
                eligible_count += 1
    else:
        items = context.business_entity.get("items")
        eligible_count = len(items) if isinstance(items, list) else 0
    if eligible_count == 0:
        return None
    return ActivityHighlight(
        kind=ActivityHighlightKind.MEAL_PLAN,
        summary=f"完成 {eligible_count} 项菜单安排",
    )


def _classify_meal_log_highlight(context: DraftHighlightContext) -> ActivityHighlight | None:
    action = str(context.submitted_payload.get("action") or "create")
    if action != "create" or not context.business_entity.get("id"):
        return None
    raw = context.business_entity.get("meal_type")
    if hasattr(raw, "value"):
        meal_type = str(raw.value)
    else:
        meal_type = str(raw or "")
    label = {"breakfast": "早餐", "lunch": "午餐", "dinner": "晚餐", "snack": "加餐"}.get(
        meal_type,
        "用餐",
    )
    return ActivityHighlight(
        kind=ActivityHighlightKind.MEAL,
        summary=f"记录了一次{label}",
    )


def planning_operation_specs() -> list[DraftOperationSpec]:
    return [
        _spec(
            "shopping_list",
            normalize=_normalize_shopping_list,
            execute=execute_shopping_list_draft_receipt,
            approval_config=_approval_config_for_shopping_list,
            preview_summary=_preview_shopping_list,
            validate_approval_value=_validate_shopping_list_approval_value,
            result_metadata=DraftResultMetadata(
                workspace_label="购物清单",
                count_noun="项采购",
                fallback_label="采购项",
                recovery_hint="可以直接修改下面的草稿后重试；如果当前对象已不符合预期，也可以重新生成一版操作草稿。",
            ),
            load_current_value=load_shopping_list_current_value,
        ),
        _spec(
            "meal_plan",
            normalize=_normalize_meal_plan,
            execute=execute_meal_plan_draft_receipt,
            approval_config=_approval_config_for_meal_plan,
            preview_summary=_preview_meal_plan,
            validate_approval_value=_validate_operation_list_value,
            highlight_classifier=_classify_meal_plan_highlight,
            result_metadata=DraftResultMetadata(
                workspace_label="菜单计划",
                count_noun="条计划",
                fallback_label="菜单计划",
                recovery_hint="可以直接修改下面的草稿后重试；如果当前对象已不符合预期，也可以重新生成一版操作草稿。",
            ),
            load_current_value=load_meal_plan_current_value,
        ),
        _spec(
            "meal_log",
            normalize=_normalize_meal_log,
            execute=execute_meal_log_draft_receipt,
            approval_config=_approval_config_for_meal_log,
            preview_summary=_preview_meal_log,
            validate_approval_value=_validate_meal_log_approval_value,
            highlight_classifier=_classify_meal_log_highlight,
            result_metadata=DraftResultMetadata(
                workspace_label="餐食记录",
                count_noun="条餐食记录",
                fallback_label="餐食记录",
            ),
            load_current_value=load_meal_log_current_value,
        ),
    ]
