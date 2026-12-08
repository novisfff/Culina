from __future__ import annotations

from collections import Counter
from typing import Any

from app.services.ai_operations.registry_types import (
    DEFAULT_DRAFT_RESULT_METADATA,
    ApprovalConfigBuilder,
    ApprovalValueValidator,
    BusinessEntityRecordsExtractor,
    DraftHighlightClassifier,
    DraftOperationSpec,
    DraftResultMetadata,
    ExecuteDraft,
    NormalizeDraft,
    PostExecuteHook,
    PreviewSummaryBuilder,
    RecoveryCurrentValueLoader,
    _allow_any_approval_value,
)


DRAFT_APPROVAL_BASE_CONFIGS: dict[str, dict[str, str]] = {
    "recipe": {
        "value_key": "draft",
        "widget": "textarea",
        "approval_type": "recipe.create",
        "operation_type": "recipe.create",
        "business_entity_type": "Recipe",
        "title": "确认创建菜谱",
        "instruction": "确认后会创建菜谱，并自动同步一个家常菜食物资料。",
        "approve_label": "创建菜谱",
        "reject_label": "暂不创建",
    },
    "recipe_cook": {
        "value_key": "draft",
        "widget": "textarea",
        "approval_type": "recipe.cook",
        "operation_type": "recipe.cook",
        "business_entity_type": "RecipeCookLog",
        "title": "确认完成做菜",
        "instruction": "确认后会按当前预览扣减库存，并自动记录这餐；有关联菜单时会同时完成菜单项。",
        "approve_label": "确认做菜",
        "reject_label": "暂不执行",
    },
    "shopping_list": {
        "value_key": "draft",
        "widget": "textarea",
        "approval_type": "shopping_list.apply",
        "operation_type": "shopping_list.apply",
        "business_entity_type": "ShoppingListItem",
        "title": "确认添加购物清单",
        "instruction": "确认后会把这些项目加入购物清单。",
        "approve_label": "添加清单",
        "reject_label": "暂不添加",
    },
    "inventory_intake": {
        "value_key": "draft",
        "widget": "inventory_intake_editor",
        "approval_type": "inventory_intake.apply",
        "operation_type": "inventory_intake.apply",
        "business_entity_type": "InventoryOperation",
        "title": "确认入库",
        "instruction": "确认后会统一登记库存，并按草稿更新关联采购项。",
        "approve_label": "确认入库",
        "reject_label": "暂不处理",
    },
    "meal_plan": {
        "value_key": "draft",
        "widget": "textarea",
        "approval_type": "meal_plan.apply",
        "operation_type": "meal_plan.apply",
        "business_entity_type": "FoodPlanItem",
        "title": "确认添加餐食计划",
        "instruction": "确认后会把这些计划项加入家庭菜单计划。",
        "approve_label": "添加计划",
        "reject_label": "暂不添加",
    },
    "meal_log": {
        "value_key": "draft",
        "widget": "textarea",
        "approval_type": "meal_log.create",
        "operation_type": "meal_log.create",
        "business_entity_type": "MealLog",
        "title": "确认创建餐食记录",
        "instruction": "确认后会创建餐食记录。未关联食物的条目会先创建可编辑的食物资料。",
        "approve_label": "记录餐食",
        "reject_label": "暂不记录",
    },
    "food_profile": {
        "value_key": "draft",
        "widget": "textarea",
        "approval_type": "food_profile.create",
        "operation_type": "food_profile.create",
        "business_entity_type": "Food",
        "title": "确认创建食物资料",
        "instruction": "确认后会把这份资料写入食物库。",
        "approve_label": "创建食物",
        "reject_label": "暂不创建",
    },
    "ingredient_profile": {
        "value_key": "draft",
        "widget": "textarea",
        "approval_type": "ingredient_profile.create",
        "operation_type": "ingredient_profile.create",
        "business_entity_type": "Ingredient",
        "title": "确认整理食材档案",
        "instruction": "确认后会创建或更新当前家庭的食材档案。",
        "approve_label": "确认写入食材",
        "reject_label": "暂不写入",
    },
    "inventory_operation": {
        "value_key": "draft",
        "widget": "textarea",
        "approval_type": "inventory.operation",
        "operation_type": "inventory.operation",
        "business_entity_type": "InventoryItem",
        "title": "确认处理库存",
        "instruction": "请核对食材、批次和数量。确认后会正式修改家庭库存。",
        "approve_label": "确认处理库存",
        "reject_label": "暂不处理",
    },
    "family_memory": {
        "value_key": "draft",
        "widget": "textarea",
        "approval_type": "family_memory.create",
        "operation_type": "family_memory.create",
        "business_entity_type": "FamilyMemory",
        "title": "确认让小灶记住这件事",
        "instruction": "请核对内容并明确选择「仅我可见」或「共享给全家」。过敏与长期忌口请维护在家庭/成员资料中。",
        "approve_label": "确认记住",
        "reject_label": "暂不记住",
    },
}


def _base_config(draft_type: str) -> dict[str, str]:
    return dict(DRAFT_APPROVAL_BASE_CONFIGS[draft_type])


def _operation_action_counter(payload: dict[str, Any]) -> Counter[str]:
    return Counter(
        str(operation.get("action") or "")
        for operation in payload.get("operations") or []
        if isinstance(operation, dict) and str(operation.get("action") or "")
    )


def _version_identity(value: Any) -> tuple[type, Any]:
    if value is None:
        return (type(None), None)
    if isinstance(value, bool):
        return (bool, value)
    if isinstance(value, int):
        return (int, value)
    return (type(value), repr(value))


def is_pure_create_operation_list(operations: list[Any]) -> bool:
    return bool(operations) and all(
        isinstance(op, dict) and op.get("action") == "create"
        for op in operations
    )


def validate_pure_create_operations(submitted_operations: list[Any]) -> None:
    seen_op_ids: set[str] = set()
    for op in submitted_operations:
        if not isinstance(op, dict):
            raise ValueError("操作草稿项格式不正确")
        if (
            "target_id" in op
            or "operation_id" in op
            or op.get("action") != "create"
            or bool(op.get("targetId"))
            or op.get("expectedRowVersion") is not None
            or op.get("expected_row_version") is not None
            or op.get("before") is not None
        ):
            raise ValueError("确认阶段不能修改操作标识、类型、目标或版本基线")
        raw_op_id = op.get("operationId")
        if raw_op_id is not None:
            if not isinstance(raw_op_id, str) or not raw_op_id.strip():
                raise ValueError("操作草稿项格式不正确")
            if raw_op_id in seen_op_ids:
                raise ValueError("确认阶段不能包含重复的操作标识")
            seen_op_ids.add(raw_op_id)


def _validate_operation_list_value(
    original: Any,
    submitted: Any,
    *,
    allow_pure_create_edits: bool = False,
) -> None:
    if not isinstance(original, dict) or not isinstance(submitted, dict):
        raise ValueError("操作草稿格式不正确")
    original_has_ops = isinstance(original.get("operations"), list)
    submitted_has_ops = isinstance(submitted.get("operations"), list)
    if not original_has_ops:
        if submitted_has_ops:
            raise ValueError("确认阶段不能修改草稿结构类型")
        return
    if not submitted_has_ops:
        raise ValueError("确认阶段不能修改草稿结构类型")
    for key in ("draftType", "schemaVersion"):
        if original.get(key) is not None and str(original.get(key) or "") != str(submitted.get(key) or ""):
            raise ValueError("确认阶段不能修改草稿结构类型")

    orig_ops = original["operations"]
    sub_ops = submitted["operations"]
    if allow_pure_create_edits and is_pure_create_operation_list(orig_ops):
        validate_pure_create_operations(sub_ops)
        return

    def operation_key(operation: Any) -> tuple[str, str, str, tuple[type, Any], tuple[type, Any]]:
        if not isinstance(operation, dict):
            return ("", "", "", (type(None), None), (type(None), None))
        if "target_id" in operation or "operation_id" in operation:
            raise ValueError("确认阶段不能修改操作标识、类型、目标或版本基线")
        return (
            str(operation.get("operationId") or ""),
            str(operation.get("action") or ""),
            str(operation.get("targetId") or ""),
            _version_identity(operation.get("expectedRowVersion")),
            _version_identity(operation.get("expected_row_version")),
        )

    allowed = Counter(operation_key(operation) for operation in orig_ops)
    requested = Counter(operation_key(operation) for operation in sub_ops)
    if any(not operation_id or not action for operation_id, action, _, _, _ in requested):
        raise ValueError("操作草稿项格式不正确")
    if any(count > allowed.get(key, 0) for key, count in requested.items()):
        raise ValueError("确认阶段不能修改操作标识、类型、目标或版本基线")


def validate_shopping_list_set_done_no_flip(original: Any, submitted: Any) -> None:
    """Forbid flipping any originally ``done=False`` shopping ``set_done`` op to ``done=True``.

    Compares multisets keyed by ``(operationId, targetId)`` rather than list index so
    subset selection and reordering of multi-operation drafts neither falsely reject
    untouched ``done=True`` items nor allow bypassing the flip guard.
    """
    if (
        not isinstance(original, dict)
        or not isinstance(submitted, dict)
        or not isinstance(original.get("operations"), list)
        or not isinstance(submitted.get("operations"), list)
    ):
        return

    def _set_done_true_counts(operations: list[Any]) -> Counter[tuple[str, str]]:
        counts: Counter[tuple[str, str]] = Counter()
        for op in operations:
            if not isinstance(op, dict) or op.get("action") != "set_done":
                continue
            op_payload = op.get("payload") if isinstance(op.get("payload"), dict) else {}
            if op_payload.get("done") is True:
                key = (str(op.get("operationId") or ""), str(op.get("targetId") or ""))
                counts[key] += 1
        return counts

    orig_true = _set_done_true_counts(original["operations"])
    sub_true = _set_done_true_counts(submitted["operations"])
    if any(count > orig_true.get(key, 0) for key, count in sub_true.items()):
        raise ValueError("确认阶段不能将恢复待买修改为标记已买")


def _validate_single_target_operation_value(original: Any, submitted: Any) -> None:
    if not isinstance(original, dict) or not isinstance(submitted, dict):
        raise ValueError("操作草稿格式不正确")
    for key in ("draftType", "schemaVersion", "action", "targetId"):
        if str(original.get(key) or "") != str(submitted.get(key) or ""):
            raise ValueError("确认阶段不能修改操作类型、目标或版本基线")
    if (
        _version_identity(original.get("expectedRowVersion")) != _version_identity(submitted.get("expectedRowVersion"))
        or _version_identity(original.get("expected_row_version")) != _version_identity(submitted.get("expected_row_version"))
        or "target_id" in submitted
    ):
        raise ValueError("确认阶段不能修改操作类型、目标或版本基线")
    if original.get("before") != submitted.get("before"):
        raise ValueError("确认阶段不能修改操作类型、目标或版本基线")


def _validate_ingredient_profile_value(original: Any, submitted: Any) -> None:
    if not isinstance(original, dict) or not isinstance(original.get("operations"), list) or not original["operations"]:
        raise ValueError("食材档案草稿仅支持 ingredient_profile_operation.v1，请提供非空 operations 列表")
    _validate_operation_list_value(original, submitted)


def _is_update_like_action(action: str) -> bool:
    return action in {"update", "set_status", "set_done"}


def _build_operation_copy(
    *,
    create_title: str,
    update_title: str,
    apply_title: str,
    mixed_noun: str,
    create_instruction: str,
    update_instruction: str,
    apply_instruction: str,
    create_approve_label: str,
    update_approve_label: str,
    apply_approve_label: str,
    payload: dict[str, Any],
) -> dict[str, str]:
    counts = _operation_action_counter(payload)
    total = sum(counts.values())
    if total <= 0:
        return {
            "title": apply_title,
            "instruction": apply_instruction,
            "approve_label": apply_approve_label,
            "reject_label": "暂不应用",
        }
    action_keys = set(counts)
    if action_keys == {"create"}:
        return {
            "title": create_title,
            "instruction": create_instruction,
            "approve_label": create_approve_label,
            "reject_label": "暂不添加",
        }
    if action_keys and all(_is_update_like_action(action) for action in action_keys):
        return {
            "title": update_title,
            "instruction": update_instruction,
            "approve_label": update_approve_label,
            "reject_label": "暂不修改",
        }
    if total > 1:
        return {
            "title": f"确认应用 {total} 项{mixed_noun}",
            "instruction": apply_instruction,
            "approve_label": apply_approve_label,
            "reject_label": "暂不应用",
        }
    return {
        "title": apply_title,
        "instruction": apply_instruction,
        "approve_label": apply_approve_label,
        "reject_label": "暂不应用",
    }


def _default_preview_summary(payload: dict[str, Any]) -> str:
    del payload
    return "AI 草稿"


def _spec(
    draft_type: str,
    *,
    normalize: NormalizeDraft,
    execute: ExecuteDraft,
    preview_summary: PreviewSummaryBuilder,
    after_success: PostExecuteHook | None = None,
    approval_config: ApprovalConfigBuilder | None = None,
    highlight_classifier: DraftHighlightClassifier | None = None,
    validate_approval_value: ApprovalValueValidator = _allow_any_approval_value,
    result_metadata: DraftResultMetadata = DEFAULT_DRAFT_RESULT_METADATA,
    business_entity_records: BusinessEntityRecordsExtractor | None = None,
    load_current_value: RecoveryCurrentValueLoader | None = None,
) -> DraftOperationSpec:
    return DraftOperationSpec(
        draft_type=draft_type,
        normalize=normalize,
        execute=execute,
        after_success=after_success,
        preview_summary=preview_summary or _default_preview_summary,
        approval_config=approval_config or (lambda payload, key=draft_type: _base_config(key)),
        highlight_classifier=highlight_classifier,
        validate_approval_value=validate_approval_value,
        result_metadata=result_metadata,
        business_entity_records=business_entity_records,
        load_current_value=load_current_value,
    )
