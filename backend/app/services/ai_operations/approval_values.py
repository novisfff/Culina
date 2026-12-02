from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from app.models.domain import AIApprovalRequest, AITaskDraft
from app.services.ai_operations.registry import draft_operation_registry
from app.services.ai_operations.drafts import normalize_ai_draft_payload


ResolveUserId = Callable[[str], str | None]


def validate_rejection_values(approval: AIApprovalRequest, values: dict[str, Any]) -> dict[str, Any]:
    allowed = {field["name"] for field in approval.field_schema if isinstance(field.get("name"), str)}
    unknown = set(values) - allowed
    if unknown:
        raise ValueError(f"确认表单包含未知字段：{', '.join(sorted(unknown))}")
    return {}


def _inherit_meal_log_stock_baselines(original: Any, submitted: Any) -> Any:
    if not isinstance(original, dict) or not isinstance(submitted, dict):
        return submitted
    orig_inner = original.get("payload") if original.get("action") == "create" and isinstance(original.get("payload"), dict) else original
    sub_inner = submitted.get("payload") if submitted.get("action") == "create" and isinstance(submitted.get("payload"), dict) else submitted
    if not isinstance(orig_inner, dict) or not isinstance(sub_inner, dict):
        return submitted
    orig_foods = orig_inner.get("foods")
    sub_foods = sub_inner.get("foods")
    if not isinstance(orig_foods, list) or not isinstance(sub_foods, list):
        return submitted
    baselines: dict[tuple[str, str], tuple[Any, Any]] = {}
    for entry in orig_foods:
        if not isinstance(entry, dict) or entry.get("deductStock") is not True:
            continue
        fid = str(entry.get("foodId") or entry.get("food_id") or "")
        unit = str(entry.get("stockUnit") or "").strip()
        if fid and unit:
            baselines[(fid, unit)] = (
                entry.get("stockDefaultUnit") or unit,
                entry.get("stockConversionRatio") if entry.get("stockConversionRatio") is not None else "1",
            )
    if not baselines:
        return submitted
    next_foods: list[Any] = []
    changed = False
    for entry in sub_foods:
        if not isinstance(entry, dict) or entry.get("deductStock") is not True:
            next_foods.append(entry)
            continue
        fid = str(entry.get("foodId") or entry.get("food_id") or "")
        unit = str(entry.get("stockUnit") or "").strip()
        baseline = baselines.get((fid, unit))
        if baseline is None:
            next_foods.append(entry)
            continue
        updated = dict(entry)
        if not updated.get("stockDefaultUnit") and baseline[0]:
            updated["stockDefaultUnit"] = baseline[0]
            changed = True
        if updated.get("stockConversionRatio") is None and baseline[1] is not None:
            updated["stockConversionRatio"] = baseline[1]
            changed = True
        next_foods.append(updated)
    if not changed:
        return submitted
    if submitted.get("action") == "create" and isinstance(submitted.get("payload"), dict):
        return {**submitted, "payload": {**sub_inner, "foods": next_foods}}
    return {**submitted, "foods": next_foods}


def validate_approval_values(
    db: Session,
    *,
    approval: AIApprovalRequest,
    draft: AITaskDraft,
    values: dict[str, Any],
    resolve_user_id: ResolveUserId,
    enforce_required: bool = True,
) -> dict[str, Any]:
    fields = [field for field in approval.field_schema if isinstance(field.get("name"), str)]
    allowed = {field["name"] for field in fields}
    unknown = set(values) - allowed
    if unknown:
        raise ValueError(f"确认表单包含未知字段：{', '.join(sorted(unknown))}")
    for field in fields:
        _validate_approval_field(field, values, enforce_required=enforce_required)
    if not draft_operation_registry.supports(draft.draft_type):
        raise ValueError("暂不支持的草稿类型")
    config = draft_operation_registry.approval_config_for_payload(draft.draft_type, draft.payload)
    value_key = config["value_key"]
    draft_value = values.get(value_key, draft.payload)
    draft_operation_registry.validate_approval_value(draft.draft_type, draft.payload, draft_value)
    if draft.draft_type == "meal_log":
        draft_value = _inherit_meal_log_stock_baselines(draft.payload, draft_value)
    return {
        value_key: normalize_ai_draft_payload(
            db,
            draft_type=draft.draft_type,
            family_id=draft.family_id,
            user_id=resolve_user_id(draft.conversation_id),
            conversation_id=draft.conversation_id,
            payload=draft_value,
            phase="approval",
        )
    }


def _validate_approval_field(field: dict[str, Any], values: dict[str, Any], *, enforce_required: bool) -> None:
    name = str(field["name"])
    if enforce_required and field.get("required") and name not in values:
        raise ValueError(f"{field.get('label') or name} 不能为空")
    if name not in values:
        return
    value = values[name]
    if enforce_required and field.get("required") and (value is None or value == "" or value == []):
        raise ValueError(f"{field.get('label') or name} 不能为空")
    if name in {"recipe", "draft"}:
        return

    expected_type = field.get("type")
    if expected_type == "string" and not isinstance(value, str):
        raise ValueError(f"{field.get('label') or name} 必须是文本")
    if expected_type == "number" and not isinstance(value, int | float):
        raise ValueError(f"{field.get('label') or name} 必须是数字")
    if expected_type == "integer" and not isinstance(value, int):
        raise ValueError(f"{field.get('label') or name} 必须是整数")
    if expected_type == "boolean" and not isinstance(value, bool):
        raise ValueError(f"{field.get('label') or name} 必须是布尔值")
    if expected_type == "array" and not isinstance(value, list):
        raise ValueError(f"{field.get('label') or name} 必须是数组")
    if expected_type == "object" and not isinstance(value, dict):
        raise ValueError(f"{field.get('label') or name} 必须是对象")

    widget = field.get("widget")
    if widget in {"select", "radio", "checkbox_group"}:
        allowed_values = {
            option.get("value") if isinstance(option, dict) else option
            for option in (field.get("options") or [])
        }
        submitted_values = value if isinstance(value, list) else [value]
        if allowed_values and any(item not in allowed_values for item in submitted_values):
            raise ValueError(f"{field.get('label') or name} 包含不支持的选项")
    if widget == "date" and isinstance(value, str):
        from datetime import date

        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{field.get('label') or name} 必须是有效日期") from exc
    if widget == "time" and isinstance(value, str):
        from datetime import time

        try:
            time.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{field.get('label') or name} 必须是有效时间") from exc
