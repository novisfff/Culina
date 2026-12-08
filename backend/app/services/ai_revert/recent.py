from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import UserRole
from app.models.domain import AIOperation, AIRunChangeset, AITaskDraft
from app.services.ai_auto_execution.policy_types import AICacheScope, normalize_ai_cache_scopes
from app.services.ai_operations.changeset_commit import _has_overlapping_revert_targets
from app.services.ai_operations.status import DRAFT_CANCELLED, normalize_draft_status
from app.services.ai_revert.adapters.family_memory import private_memory_subject_ids
from app.services.ai_revert.coordinator import AIRevertCoordinator


_DEFAULT_TITLES_BY_ADAPTER: dict[str, str] = {
    "food.favorite.v1": "食物收藏变更",
    "meal_log.rating.v1": "餐食评分变更",
    "shopping_list.safe_write.v1": "购物清单变更",
    "meal_log.simple_create.v1": "新增餐食记录",
    "meal_plan.simple_create.v1": "餐食计划变更",
    "inventory.operation_ref.v1": "库存变更",
    "recipe_cook.v1": "完成做菜记录",
    "family_memory.v1": "家庭记忆变更",
}

_DEFAULT_CACHE_SCOPES_BY_ADAPTER: dict[str, tuple[AICacheScope, ...]] = {
    "food.favorite.v1": ("food", "ai_conversation"),
    "meal_log.rating.v1": ("meal_log", "ai_conversation"),
    "shopping_list.safe_write.v1": ("shopping_list", "ai_conversation"),
    "meal_log.simple_create.v1": ("meal_log", "ai_conversation"),
    "meal_plan.simple_create.v1": ("meal_plan", "ai_conversation"),
    "inventory.operation_ref.v1": ("inventory", "shopping_list", "ai_conversation"),
    "recipe_cook.v1": ("recipe", "meal_log", "ai_conversation"),
    "family_memory.v1": ("family_memories", "ai_conversation"),
}


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _is_operation_structurally_revertible(operation: AIOperation, *, now: datetime) -> bool:
    if operation.status != "completed":
        return False
    if operation.revert_blocked_code is not None:
        return False
    adapter_key = str(operation.revert_adapter_key or "").strip()
    if not adapter_key or not AIRevertCoordinator.registry.supports(adapter_key):
        return False
    if not isinstance(operation.revert_context_json, dict) or not operation.revert_context_json:
        return False
    if operation.revertible_until is None:
        return False
    return _as_utc(operation.revertible_until) >= now


def _can_actor_revert_operation(
    operation: AIOperation,
    *,
    actor_user_id: str,
    actor_role: UserRole,
) -> bool:
    if operation.revert_adapter_key == "family_memory.v1":
        involves_private, subjects = private_memory_subject_ids(operation.revert_context_json)
        if involves_private:
            return bool(subjects) and subjects == {actor_user_id}
    return operation.actor_user_id == actor_user_id or actor_role == UserRole.OWNER


def _extract_operation_cache_scopes(operation: AIOperation) -> tuple[AICacheScope, ...]:
    result_json = operation.result_json
    if isinstance(result_json, dict):
        raw_scopes = result_json.get("cache_scopes") or result_json.get("cacheScopes")
        if isinstance(raw_scopes, (list, tuple)) and raw_scopes:
            return normalize_ai_cache_scopes(raw_scopes)
    adapter_key = str(operation.revert_adapter_key or "").strip()
    return _DEFAULT_CACHE_SCOPES_BY_ADAPTER.get(adapter_key, ("ai_conversation",))


def _standalone_title_and_summary(operation: AIOperation, draft: AITaskDraft) -> tuple[str, str]:
    adapter_key = str(operation.revert_adapter_key or "").strip()
    if adapter_key == "family_memory.v1":
        involves_private, _ = private_memory_subject_ids(operation.revert_context_json)
        action = (
            str(operation.revert_context_json.get("action") or "")
            if isinstance(operation.revert_context_json, dict)
            else ""
        )
        if involves_private:
            action_labels = {
                "create": "新增个人记忆",
                "update": "更新个人记忆",
                "delete": "删除个人记忆",
            }
            return "个人记忆", action_labels.get(action, "个人记忆变更")
        action_labels = {
            "create": "新增家庭记忆",
            "update": "更新家庭记忆",
            "delete": "删除家庭记忆",
        }
        return action_labels.get(action, "家庭记忆变更"), "家庭共享记忆"

    default_title = _DEFAULT_TITLES_BY_ADAPTER.get(adapter_key, "AI 操作")
    payload = draft.payload if isinstance(draft.payload, dict) else {}
    if adapter_key == "food.favorite.v1":
        nested_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
        before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
        favorite = payload.get("favorite")
        if favorite is None:
            favorite = nested_payload.get("favorite")
        name = str(payload.get("name") or nested_payload.get("name") or before.get("name") or "").strip()
        verb = "收藏" if favorite is True else ("取消收藏" if favorite is False else "调整收藏")
        return (f"{verb}「{name}」" if name else f"{verb}食物"), ("自动执行" if operation.execution_mode == "policy_auto" else "手动确认")
    if adapter_key == "shopping_list.safe_write.v1":
        items = payload.get("items") if isinstance(payload.get("items"), list) else None
        ops = payload.get("operations") if isinstance(payload.get("operations"), list) else None
        count = len(items) if items is not None else (len(ops) if ops is not None else 1)
        mode = (
            str(operation.revert_context_json.get("mode") or "")
            if isinstance(operation.revert_context_json, dict)
            else ""
        )
        mode_labels = {
            "add": "加入购物清单",
            "update": "调整购物清单",
            "restore": "恢复待买项",
            "complete": "划掉待买杂项",
            "delete": "删除购物项",
        }
        base = mode_labels.get(mode, "购物清单变更")
        return (f"{base}（{count} 项）" if count > 1 else base), (
            "自动执行" if operation.execution_mode == "policy_auto" else "手动确认"
        )
    if adapter_key == "meal_log.simple_create.v1":
        nested_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
        foods = payload.get("foods") if isinstance(payload.get("foods"), list) else (
            nested_payload.get("foods") if isinstance(nested_payload.get("foods"), list) else []
        )
        names = [str(item.get("name") or "").strip() for item in foods if isinstance(item, dict) and str(item.get("name") or "").strip()]
        if names:
            preview = "、".join(names[:2]) + (f"等 {len(names)} 项" if len(names) > 2 else "")
            return f"记录餐食：{preview}", ("自动执行" if operation.execution_mode == "policy_auto" else "手动确认")
    if adapter_key == "meal_plan.simple_create.v1":
        items = payload.get("items") if isinstance(payload.get("items"), list) else None
        ops = payload.get("operations") if isinstance(payload.get("operations"), list) else None
        mode = (
            str(operation.revert_context_json.get("mode") or "add")
            if isinstance(operation.revert_context_json, dict)
            else "add"
        )
        if items is not None:
            names = [
                str(item.get("title") or item.get("foodName") or item.get("name") or "").strip()
                for item in items
                if isinstance(item, dict)
                and str(item.get("title") or item.get("foodName") or item.get("name") or "").strip()
            ]
            verb = "安排计划"
        elif ops is not None:
            names = []
            for op in ops:
                if not isinstance(op, dict):
                    continue
                op_payload = op.get("payload") if isinstance(op.get("payload"), dict) else {}
                before = op.get("before") if isinstance(op.get("before"), dict) else {}
                name = str(
                    op_payload.get("title")
                    or before.get("title")
                    or before.get("foodName")
                    or op_payload.get("foodName")
                    or ""
                ).strip()
                if name:
                    names.append(name)
            if mode == "set_status":
                target_status = ""
                if ops and isinstance(ops[0], dict) and isinstance(ops[0].get("payload"), dict):
                    target_status = str(ops[0]["payload"].get("status") or "")
                verb = "跳过计划" if target_status == "skipped" else "恢复计划"
            else:
                verb = {
                    "add": "安排计划",
                    "update": "调整计划",
                    "delete": "移除计划",
                }.get(mode, "调整计划")
        else:
            names = []
            verb = "餐食计划变更"
        if names:
            preview = "、".join(names[:2]) + (f"等 {len(names)} 项" if len(names) > 2 else "")
            return f"{verb}：{preview}", ("自动执行" if operation.execution_mode == "policy_auto" else "手动确认")
        return verb, ("自动执行" if operation.execution_mode == "policy_auto" else "手动确认")
    if adapter_key == "recipe_cook.v1":
        recipe_name = str(payload.get("recipeName") or payload.get("title") or "").strip()
        return (f"完成做菜：{recipe_name}" if recipe_name else default_title), "手动确认"
    return default_title, ("自动执行" if operation.execution_mode == "policy_auto" else "手动确认")


def list_conversation_revertible_operations(
    db: Session,
    *,
    family_id: str,
    conversation_id: str,
    actor_user_id: str,
    actor_role: UserRole,
    now: datetime,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Return active 1-hour revertible operations strictly scoped to one conversation.

    - Reuses `AITaskDraft.conversation_id` index (zero schema migration).
    - Groups child operations belonging to an `AIRunChangeset` into one atomic
      changeset entry (omitted if any child is blocked/expired/non-revertible).
    - Enforces actor authorization and private `family_memory` isolation.
    """
    now_utc = _as_utc(now)
    rows = list(
        db.execute(
            select(AIOperation, AITaskDraft)
            .join(AITaskDraft, AIOperation.draft_id == AITaskDraft.id)
            .where(
                AITaskDraft.family_id == family_id,
                AITaskDraft.conversation_id == conversation_id,
                AIOperation.family_id == family_id,
                AIOperation.status == "completed",
                AIOperation.revert_blocked_code.is_(None),
                AIOperation.revert_adapter_key.is_not(None),
                AIOperation.revertible_until.is_not(None),
                AIOperation.revertible_until >= now_utc,
            )
            .order_by(AIOperation.completed_at.desc(), AIOperation.id.desc())
        ).all()
    )

    standalone_entries: list[dict[str, Any]] = []
    changeset_ids: list[str] = []
    seen_changeset_ids: set[str] = set()

    for operation, draft in rows:
        if draft.changeset_id is not None:
            if draft.changeset_id not in seen_changeset_ids:
                seen_changeset_ids.add(draft.changeset_id)
                changeset_ids.append(draft.changeset_id)
            continue
        if not _is_operation_structurally_revertible(operation, now=now_utc):
            continue
        if not _can_actor_revert_operation(
            operation,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        ):
            continue
        cache_scopes = _extract_operation_cache_scopes(operation)
        title, summary = _standalone_title_and_summary(operation, draft)
        high_impact = (
            "inventory" in cache_scopes
            or str(operation.revert_adapter_key or "") in {"inventory.operation_ref.v1", "recipe_cook.v1"}
        )
        completed_at = _as_utc(operation.completed_at or operation.created_at)
        assert operation.revertible_until is not None
        standalone_entries.append(
            {
                "kind": "operation",
                "operation_id": operation.id,
                "draft_id": draft.id,
                "changeset_id": None,
                "title": title,
                "summary": summary,
                "execution_mode": operation.execution_mode,
                "completed_at": completed_at,
                "revertible_until": _as_utc(operation.revertible_until),
                "high_impact": high_impact,
                "item_count": 1,
                "cache_scopes": list(cache_scopes),
            }
        )

    changeset_entries: list[dict[str, Any]] = []
    if changeset_ids:
        changesets_by_id = {
            cs.id: cs
            for cs in db.scalars(
                select(AIRunChangeset).where(
                    AIRunChangeset.family_id == family_id,
                    AIRunChangeset.conversation_id == conversation_id,
                    AIRunChangeset.id.in_(changeset_ids),
                    AIRunChangeset.status == "committed",
                )
            )
        }
        if changesets_by_id:
            all_child_drafts = list(
                db.scalars(
                    select(AITaskDraft)
                    .where(
                        AITaskDraft.family_id == family_id,
                        AITaskDraft.changeset_id.in_(list(changesets_by_id.keys())),
                    )
                    .order_by(AITaskDraft.changeset_seq.asc(), AITaskDraft.id.asc())
                )
            )
            drafts_by_changeset: dict[str, list[AITaskDraft]] = {}
            for child_draft in all_child_drafts:
                if child_draft.changeset_id:
                    drafts_by_changeset.setdefault(child_draft.changeset_id, []).append(child_draft)

            child_draft_ids = [d.id for d in all_child_drafts]
            ops_by_draft_id: dict[str, list[AIOperation]] = {}
            if child_draft_ids:
                for op in db.scalars(
                    select(AIOperation)
                    .where(
                        AIOperation.family_id == family_id,
                        AIOperation.draft_id.in_(child_draft_ids),
                    )
                    .order_by(AIOperation.created_at.desc(), AIOperation.id.desc())
                ):
                    if op.draft_id:
                        ops_by_draft_id.setdefault(op.draft_id, []).append(op)

            for cs_id, changeset in changesets_by_id.items():
                child_drafts = drafts_by_changeset.get(cs_id) or []
                if not child_drafts:
                    continue
                child_pairs: list[tuple[AITaskDraft, AIOperation]] = []
                all_valid = True
                for child_draft in child_drafts:
                    candidates = ops_by_draft_id.get(child_draft.id) or []
                    if (
                        normalize_draft_status(child_draft.status) == DRAFT_CANCELLED
                        and not candidates
                    ):
                        # Unchecked child drafts skipped during partial-selection changeset
                        # commit do not participate in changeset revert.
                        continue
                    completed_op = next(
                        (op for op in candidates if op.status == "completed"),
                        None,
                    )
                    if (
                        completed_op is None
                        or not _is_operation_structurally_revertible(completed_op, now=now_utc)
                        or not _can_actor_revert_operation(
                            completed_op,
                            actor_user_id=actor_user_id,
                            actor_role=actor_role,
                        )
                    ):
                        all_valid = False
                        break
                    child_pairs.append((child_draft, completed_op))
                if not all_valid or not child_pairs:
                    continue
                if _has_overlapping_revert_targets([op for _, op in child_pairs]):
                    continue
                primary_draft, primary_op = child_pairs[0]
                earliest_deadline = min(
                    _as_utc(op.revertible_until)
                    for _, op in child_pairs
                    if op.revertible_until is not None
                )
                latest_completed = max(
                    _as_utc(op.completed_at or op.created_at)
                    for _, op in child_pairs
                )
                merged_scopes: list[str] = []
                for _, op in child_pairs:
                    merged_scopes.extend(_extract_operation_cache_scopes(op))
                normalized_scopes = normalize_ai_cache_scopes(merged_scopes)
                cs_title = str(changeset.title or "").strip() or "组合方案执行"
                changeset_entries.append(
                    {
                        "kind": "changeset",
                        "operation_id": primary_op.id,
                        "draft_id": primary_draft.id,
                        "changeset_id": changeset.id,
                        "title": cs_title,
                        "summary": f"组合方案 · 共 {len(child_pairs)} 项变更",
                        "execution_mode": "manual_approval",
                        "completed_at": latest_completed,
                        "revertible_until": earliest_deadline,
                        "high_impact": True,
                        "item_count": len(child_pairs),
                        "cache_scopes": list(normalized_scopes),
                    }
                )

    combined = [*standalone_entries, *changeset_entries]
    combined.sort(key=lambda item: (item["completed_at"], item["operation_id"]), reverse=True)
    return combined[: max(1, min(int(limit), 20))]
