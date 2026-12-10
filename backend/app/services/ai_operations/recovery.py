from __future__ import annotations

import re
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from app.services.ai_operations.registry import draft_operation_registry


def build_failure_summary(
    db: Session,
    *,
    family_id: str,
    draft_type: str,
    payload: dict[str, Any],
    error_message: str,
    error_code: str | None = None,
    recovery_hint: str | None = None,
    field_errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    summary: dict[str, Any] = {"errorMessage": error_message}
    if recovery_hint and recovery_hint.strip():
        summary["recoveryHint"] = recovery_hint.strip()
    items = payload.get("items")
    if draft_type == "inventory_intake" and isinstance(items, list):
        field_errors_by_line: dict[str, list[str]] = {}
        for err in field_errors or []:
            if not isinstance(err, dict):
                continue
            lid = str(err.get("line_id") or "").strip()
            msg = str(err.get("message") or "").strip()
            if lid and msg:
                field_errors_by_line.setdefault(lid, []).append(msg)
        active_items = [
            item
            for item in items
            if isinstance(item, dict) and str(item.get("action") or "") != "skip"
        ]
        selected_items = (
            [item for item in active_items if str(item.get("lineId") or "") in field_errors_by_line]
            if field_errors_by_line
            else active_items
        )
        if selected_items:
            summary["failedOperationIds"] = [
                str(item.get("lineId") or "")
                for item in selected_items
                if str(item.get("lineId") or "").strip()
            ]
            summary["failedOperationSummaries"] = [
                _inventory_intake_failure_record(
                    item=item,
                    error_message=(
                        "；".join(field_errors_by_line.get(str(item.get("lineId") or ""), []))
                        or error_message
                    ),
                    error_code=error_code,
                    recovery_hint_override=recovery_hint,
                )
                for item in selected_items
            ]
        return summary
    operations = payload.get("operations")
    if not isinstance(operations, list):
        target_id = str(payload.get("targetId") or payload.get("recipeId") or "").strip()
        action = str(payload.get("action") or ("cook" if draft_type == "recipe_cook" else "")).strip()
        if target_id or action:
            normalized_op = (
                {**payload, "targetId": target_id, "action": action}
                if draft_type == "recipe_cook"
                else payload
            )
            summary["failedOperationSummaries"] = [
                operation_failure_record(
                    db,
                    family_id=family_id,
                    draft_type=draft_type,
                    operation=normalized_op,
                    error_message=error_message,
                    error_code=error_code,
                    recovery_hint_override=recovery_hint,
                )
            ]
        return summary
    failed_operation_id = extract_failed_operation_id(error_message)
    selected = [
        operation
        for operation in operations
        if isinstance(operation, dict)
        and (failed_operation_id is None or str(operation.get("operationId") or "") == failed_operation_id)
    ]
    if not selected and failed_operation_id:
        selected = [{"operationId": failed_operation_id}]
    if not selected:
        return summary
    summary["failedOperationIds"] = [
        str(operation.get("operationId") or "")
        for operation in selected
        if str(operation.get("operationId") or "").strip()
    ]
    summary["failedOperationSummaries"] = [
        operation_failure_record(
            db,
            family_id=family_id,
            draft_type=draft_type,
            operation=operation,
            error_message=error_message,
            error_code=error_code,
            recovery_hint_override=recovery_hint,
        )
        for operation in selected
    ]
    return summary


def _inventory_intake_failure_record(
    *,
    item: dict[str, Any],
    error_message: str,
    error_code: str | None = None,
    recovery_hint_override: str | None = None,
) -> dict[str, Any]:
    title = str(item.get("title") or item.get("sourceText") or item.get("targetId") or "入库项").strip()
    action = str(item.get("action") or "stock_only")
    action_label = {
        "stock_and_fulfill": "采购并入库",
        "fulfill_without_stock": "仅完成采购",
        "stock_only": "直接入库",
    }.get(action, "入库")
    if recovery_hint_override and recovery_hint_override.strip():
        hint = recovery_hint_override.strip()
    elif error_code == "draft_commit_validation_failed" and error_message:
        hint = f"{error_message}，请补充完整信息后重新生成草稿。"
    else:
        hint = draft_operation_registry.recovery_hint("inventory_intake")
    return {
        "operationId": item.get("lineId"),
        "action": action,
        "targetId": item.get("targetId"),
        "summary": f"{action_label} {title}",
        "currentValue": None,
        "recoveryHint": hint,
    }


def extract_failed_operation_id(error_message: str) -> str | None:
    match = re.search(r"操作\s+([A-Za-z0-9_-]+)\s+失败", error_message)
    return match.group(1) if match else None


def operation_failure_record(
    db: Session,
    *,
    family_id: str,
    draft_type: str,
    operation: dict[str, Any],
    error_message: str,
    error_code: str | None = None,
    recovery_hint_override: str | None = None,
) -> dict[str, Any]:
    payload = operation.get("payload") if isinstance(operation.get("payload"), dict) else {}
    before = operation.get("before") if isinstance(operation.get("before"), dict) else {}
    title = (
        payload.get("title")
        or payload.get("name")
        or before.get("title")
        or before.get("food_name")
        or before.get("name")
        or operation.get("targetId")
        or "未命名对象"
    )
    action = str(operation.get("action") or "")
    action_label = {
        "create": "新增",
        "update": "更新",
        "update_details": "更新详情",
        "update_composition": "调整组成",
        "delete": "删除",
        "set_status": "状态变更",
        "set_done": "状态变更",
        "set_favorite": "收藏状态",
        "rate_food": "评分",
        "transition_tracking_mode": "切换记录方式",
    }.get(action, action or "操作")
    has_conflict = error_code == "draft_commit_domain_conflict" or any(
        marker in error_message for marker in ("冲突", "更新", "版本", "expectedRowVersion", "变化")
    )
    current_value = load_operation_current_value(
        db,
        family_id=family_id,
        draft_type=draft_type,
        target_id=str(operation.get("targetId") or ""),
    )
    resolved_recovery_hint = (
        recovery_hint_override.strip()
        if isinstance(recovery_hint_override, str) and recovery_hint_override.strip()
        else operation_recovery_hint(
            draft_type=draft_type,
            action=action,
            has_conflict=has_conflict,
            has_current_value=current_value is not None,
        )
    )
    return {
        "operationId": operation.get("operationId"),
        "action": action,
        "targetId": operation.get("targetId"),
        "summary": f"{action_label} {title}",
        "currentValue": jsonable_encoder(current_value) if current_value is not None else None,
        "recoveryHint": resolved_recovery_hint,
    }


def operation_recovery_hint(*, draft_type: str, action: str, has_conflict: bool, has_current_value: bool) -> str:
    if has_conflict and has_current_value:
        return "当前业务值已经变化，建议先核对下面的最新内容；如果只是时间或状态被别人改过，请按最新值调整草稿后重试。"
    if action == "delete":
        return "如果目标已经不存在，无需再次删除；可以直接放弃这条草稿，或重新整理剩余操作。"
    return draft_operation_registry.recovery_hint(draft_type)


def load_operation_current_value(
    db: Session,
    *,
    family_id: str,
    draft_type: str,
    target_id: str,
) -> dict[str, Any] | None:
    return draft_operation_registry.load_current_value(
        db,
        family_id=family_id,
        draft_type=draft_type,
        target_id=target_id,
    )
