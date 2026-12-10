"""Generic `$ref` DAG Changeset validation, Kahn topological sort, and runtime substitution (PR-H2-03).

Supports cross-domain atomic changesets (`bundle_kind = "generic_ref_dag"`) across:
  ingredient_profile -> recipe -> meal_plan / shopping_list
  food_profile -> meal_plan / shopping_list / inventory_intake

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

import copy
import heapq
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.domain import AIOperation, AITaskDraft, Food

BUNDLE_KIND_PLAN_AND_SHOPPING = "plan_and_shopping"
BUNDLE_KIND_GENERIC_REF_DAG = "generic_ref_dag"
CHANGESET_APPROVAL_TYPE_V1 = "changeset.plan_and_shopping"
CHANGESET_APPROVAL_TYPE_DAG = "changeset.generic_ref_dag"

ALLOWED_V1_BUNDLE_DRAFT_TYPES = frozenset({"meal_plan", "shopping_list"})
ALLOWED_DAG_BUNDLE_DRAFT_TYPES = frozenset(
    {
        "ingredient_profile",
        "food_profile",
        "recipe",
        "meal_plan",
        "meal_log",
        "shopping_list",
        "inventory_intake",
    }
)
ELIGIBLE_REF_PRODUCER_DRAFT_TYPES = frozenset(
    {"ingredient_profile", "food_profile", "recipe", "meal_plan"}
)

REF_TOKEN_PREFIX = "$ref:"
TEMP_REF_KEY_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")
REF_TOKEN_RE = re.compile(r"^\$ref:([a-zA-Z][a-zA-Z0-9_-]{0,63})(?:\.([a-zA-Z0-9_]+))?$")


@dataclass(frozen=True, slots=True)
class PayloadRefOccurrence:
    path: str
    field_name: str
    token: str
    ref_key: str | None
    ref_attr: str | None
    allowed_producer_types: frozenset[str] | None
    syntax_error: str | None = None
    target_kind_hint: str | None = None


@dataclass(frozen=True, slots=True)
class DagValidationResult:
    ordered_drafts: list[AITaskDraft] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    effective_depends_by_draft_id: dict[str, list[str]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.conflicts


def approval_type_for_bundle_kind(bundle_kind: str | None) -> str:
    if bundle_kind == BUNDLE_KIND_GENERIC_REF_DAG:
        return CHANGESET_APPROVAL_TYPE_DAG
    return CHANGESET_APPROVAL_TYPE_V1


def validate_temp_ref_key(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("tempRefKey 必须是字符串")
    cleaned = raw.strip()
    if not cleaned:
        return None
    if not TEMP_REF_KEY_RE.fullmatch(cleaned):
        raise ValueError("tempRefKey 格式无效，仅允许字母开头及字母/数字/_/-，最长 64 字符")
    return cleaned


def normalize_depends_on_refs(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("dependsOnRefs 必须是字符串数组")
    normalized: list[str] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, str):
            raise ValueError("dependsOnRefs 数组元素必须是字符串")
        cleaned = entry.strip()
        if cleaned.startswith(REF_TOKEN_PREFIX):
            key, _attr = parse_ref_token(cleaned)
            cleaned = key
        validated = validate_temp_ref_key(cleaned)
        if validated is None:
            raise ValueError("dependsOnRefs 不能包含空引用键")
        if validated not in seen:
            seen.add(validated)
            normalized.append(validated)
    return normalized


def is_ref_token(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(REF_TOKEN_PREFIX)


def parse_ref_token(token: str) -> tuple[str, str | None]:
    match = REF_TOKEN_RE.fullmatch(token.strip())
    if not match:
        raise ValueError(f"无效的变更集引用语法：{token}")
    return match.group(1), match.group(2)


def has_payload_refs(value: Any) -> bool:
    if isinstance(value, str):
        return value.startswith(REF_TOKEN_PREFIX)
    if isinstance(value, dict):
        return any(has_payload_refs(v) for v in value.values())
    if isinstance(value, list):
        return any(has_payload_refs(item) for item in value)
    return False


def is_create_producer_draft(draft_type: str, payload: Mapping[str, Any] | None) -> bool:
    """Return True iff the draft creates entity(ies) eligible to be referenced via `$ref:`."""
    if draft_type not in ELIGIBLE_REF_PRODUCER_DRAFT_TYPES:
        return False
    if not isinstance(payload, Mapping):
        return False
    if draft_type in {"ingredient_profile", "meal_plan"}:
        ops = payload.get("operations")
        return isinstance(ops, list) and bool(ops) and all(
            isinstance(op, Mapping) and str(op.get("action") or "") == "create"
            for op in ops
        )
    if draft_type in {"food_profile", "recipe"}:
        action = str(payload.get("action") or "").strip()
        return action == "create"
    return False


def _allowed_producers_for_location(
    *,
    draft_type: str,
    path_segments: tuple[str, ...],
    field_name: str,
    parent_obj: Mapping[str, Any],
) -> tuple[frozenset[str] | None, str | None]:
    """Return `(allowed_producer_draft_types, target_kind_hint)` or `(None, None)` if disallowed."""
    if draft_type == "recipe":
        if field_name == "ingredient_id" and path_segments == ("payload", "ingredient_items", "[]", "ingredient_id"):
            return frozenset({"ingredient_profile"}), "ingredient"
        return None, None

    if draft_type == "food_profile":
        if field_name == "linked_ingredient_id" and path_segments == ("payload", "linked_ingredient_id"):
            return frozenset({"ingredient_profile"}), "ingredient"
        if field_name in {"recipe_id", "recipeId"} and path_segments in {
            ("payload", "recipe_id"),
            ("payload", "recipeId"),
        }:
            return frozenset({"recipe"}), "recipe"
        return None, None

    if draft_type == "meal_plan":
        if field_name in {"foodId", "food_id"} and path_segments in {
            ("operations", "[]", "payload", "foodId"),
            ("operations", "[]", "payload", "food_id"),
        }:
            return frozenset({"food_profile", "recipe"}), "food"
        if field_name in {"recipeId", "recipe_id"} and path_segments in {
            ("operations", "[]", "payload", "recipeId"),
            ("operations", "[]", "payload", "recipe_id"),
        }:
            return frozenset({"recipe"}), "recipe"
        if field_name in {"ingredientId", "ingredient_id"} and path_segments in {
            ("operations", "[]", "payload", "missingIngredientItems", "[]", "ingredientId"),
            ("operations", "[]", "payload", "missingIngredientItems", "[]", "ingredient_id"),
        }:
            return frozenset({"ingredient_profile"}), "ingredient"
        return None, None

    if draft_type == "meal_log":
        if field_name in {"foodId", "food_id"} and path_segments in {
            ("payload", "foods", "[]", "foodId"),
            ("payload", "foods", "[]", "food_id"),
        }:
            return frozenset({"food_profile", "recipe"}), "food"
        if field_name in {"planItemId", "plan_item_id"} and path_segments in {
            ("payload", "planItemId"),
            ("payload", "plan_item_id"),
        }:
            return frozenset({"meal_plan"}), "meal_plan"
        return None, None

    if draft_type == "shopping_list":
        if field_name in {"ingredient_id", "ingredientId"} and path_segments in {
            ("operations", "[]", "payload", "ingredient_id"),
            ("operations", "[]", "payload", "ingredientId"),
        }:
            return frozenset({"ingredient_profile"}), "ingredient"
        if field_name in {"food_id", "foodId"} and path_segments in {
            ("operations", "[]", "payload", "food_id"),
            ("operations", "[]", "payload", "foodId"),
        }:
            return frozenset({"food_profile"}), "food"
        return None, None

    if draft_type == "inventory_intake":
        if field_name == "targetId" and path_segments == ("items", "[]", "targetId"):
            item_action = str(parent_obj.get("action") or "").strip()
            target_kind = str(parent_obj.get("targetKind") or "").strip()
            if item_action != "stock_only":
                return None, None
            if target_kind in {"exact_ingredient", "presence_ingredient"}:
                return frozenset({"ingredient_profile"}), "ingredient"
            if target_kind == "food":
                return frozenset({"food_profile"}), "food"
        return None, None

    return None, None


def extract_payload_refs(draft_type: str, payload: Any) -> list[PayloadRefOccurrence]:
    """Recursively locate all `$ref:` tokens inside `payload` and check allowlisted field paths."""
    occurrences: list[PayloadRefOccurrence] = []

    def _walk(
        node: Any,
        *,
        norm_segments: tuple[str, ...],
        display_path: str,
        parent_obj: Mapping[str, Any] | None,
        field_name: str,
    ) -> None:
        if isinstance(node, str) and node.startswith(REF_TOKEN_PREFIX):
            allowed, target_hint = (
                _allowed_producers_for_location(
                    draft_type=draft_type,
                    path_segments=norm_segments,
                    field_name=field_name,
                    parent_obj=parent_obj,
                )
                if parent_obj is not None
                else (None, None)
            )
            try:
                key, attr = parse_ref_token(node)
                syntax_err = None
            except ValueError as exc:
                key, attr = None, None
                syntax_err = str(exc)
            occurrences.append(
                PayloadRefOccurrence(
                    path=display_path,
                    field_name=field_name,
                    token=node,
                    ref_key=key,
                    ref_attr=attr,
                    allowed_producer_types=allowed,
                    syntax_error=syntax_err,
                    target_kind_hint=target_hint,
                )
            )
            return
        if isinstance(node, Mapping):
            for key, value in node.items():
                key_str = str(key)
                next_display = f"{display_path}.{key_str}" if display_path else key_str
                _walk(
                    value,
                    norm_segments=(*norm_segments, key_str),
                    display_path=next_display,
                    parent_obj=node,
                    field_name=key_str,
                )
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                next_display = f"{display_path}[{idx}]"
                _walk(
                    item,
                    norm_segments=(*norm_segments, "[]"),
                    display_path=next_display,
                    parent_obj=parent_obj,
                    field_name=field_name,
                )

    _walk(payload, norm_segments=(), display_path="", parent_obj=None, field_name="")
    return occurrences


def _dag_conflict(
    draft: AITaskDraft,
    *,
    code: str,
    message: str,
    recovery_hint: str,
    target_id: str | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "draftId": draft.id,
        "draftType": draft.draft_type,
        "seq": int(draft.changeset_seq or 0),
        "code": code,
        "message": message,
        "recoveryHint": recovery_hint,
    }
    if target_id:
        record["targetId"] = target_id
    return record


_PRODUCER_ATTR_ENTITY_KIND: dict[tuple[str, str], str] = {
    ("ingredient_profile", "id"): "ingredient",
    ("ingredient_profile", "ingredient_id"): "ingredient",
    ("food_profile", "id"): "food",
    ("food_profile", "food_id"): "food",
    ("recipe", "id"): "recipe",
    ("recipe", "recipe_id"): "recipe",
    ("recipe", "food_id"): "food",
    ("meal_plan", "id"): "meal_plan",
    ("meal_plan", "plan_item_id"): "meal_plan",
}


def validate_ref_occurrence_against_producer(
    occ: PayloadRefOccurrence,
    *,
    producer_draft_type: str,
    producer_payload: Mapping[str, Any] | None = None,
) -> tuple[str, str] | None:
    """Validate that a `$ref:<key>[.<attr>]` token is compatible with its producer draft and field.

    Returns `(error_code, message)` on mismatch, or `None` when valid.
    """
    if occ.allowed_producer_types is None or producer_draft_type not in occ.allowed_producer_types:
        return (
            "incompatible_ref_type",
            f"字段 {occ.path} 不能引用类型为 {producer_draft_type} 的前置草稿「{occ.ref_key}」。",
        )
    expected_kind = occ.target_kind_hint
    producer_ops = (
        producer_payload.get("operations")
        if isinstance(producer_payload, Mapping) and isinstance(producer_payload.get("operations"), list)
        else None
    )
    if occ.ref_attr is None:
        if (
            producer_draft_type in {"ingredient_profile", "meal_plan"}
            and producer_ops is not None
            and len(producer_ops) > 1
        ):
            entity_label = "食材" if producer_draft_type == "ingredient_profile" else "餐食计划"
            return (
                "incompatible_ref_type",
                f"前置草稿「{occ.ref_key}」批量产出了 {len(producer_ops)} 项{entity_label}，字段 {occ.path} 请使用 $ref:{occ.ref_key}.0 等索引引用。",
            )
        return None
    if occ.ref_attr.isdigit():
        idx = int(occ.ref_attr)
        if producer_draft_type not in {"ingredient_profile", "meal_plan"} or (
            producer_payload is not None and producer_ops is None
        ):
            return (
                "incompatible_ref_type",
                f"前置草稿「{occ.ref_key}」（{producer_draft_type}）不支持批量数字索引引用「{occ.token}」。",
            )
        if producer_ops is not None and idx >= len(producer_ops):
            return (
                "incompatible_ref_type",
                f"引用索引「{occ.token}」超出前置草稿「{occ.ref_key}」的批量项数（共 {len(producer_ops)} 项）。",
            )
        indexed_kind = "ingredient" if producer_draft_type == "ingredient_profile" else "meal_plan"
        indexed_label = "食材" if producer_draft_type == "ingredient_profile" else "餐食计划"
        if expected_kind and expected_kind != indexed_kind:
            return (
                "incompatible_ref_type",
                f"字段 {occ.path} 期望 {expected_kind} 类型引用，不能使用{indexed_label}索引「{occ.token}」。",
            )
        return None
    emitted_kind = _PRODUCER_ATTR_ENTITY_KIND.get((producer_draft_type, occ.ref_attr))
    if emitted_kind is None:
        return (
            "incompatible_ref_type",
            f"类型为 {producer_draft_type} 的前置草稿「{occ.ref_key}」不支持属性后缀「.{occ.ref_attr}」（{occ.token}）。",
        )
    if expected_kind and emitted_kind != expected_kind:
        return (
            "incompatible_ref_type",
            f"字段 {occ.path} 期望 {expected_kind} ID，但「{occ.token}」产出的是 {emitted_kind} ID。",
        )
    return None


def validate_and_sort_changeset_dag(
    drafts: Sequence[AITaskDraft],
    *,
    selected_draft_ids: set[str] | None = None,
    payload_overrides: Mapping[str, dict[str, Any]] | None = None,
    strict_missing_refs: bool = True,
) -> DagValidationResult:
    """Validate `$ref` DAG edges across a changeset and compute Kahn topological commit order."""
    all_drafts = list(drafts)
    selected_ids = (
        set(selected_draft_ids)
        if selected_draft_ids is not None
        else {d.id for d in all_drafts if bool(d.selected_for_commit)}
    )
    selected_drafts = [d for d in all_drafts if d.id in selected_ids]

    conflicts: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    effective_depends_by_draft_id: dict[str, list[str]] = {}

    def _payload_for(draft: AITaskDraft) -> dict[str, Any]:
        if payload_overrides and draft.id in payload_overrides:
            return payload_overrides[draft.id]
        return draft.payload if isinstance(draft.payload, dict) else {}

    # 1. Index producers across ALL active drafts in the changeset.
    producers_by_key: dict[str, AITaskDraft] = {}
    for draft in all_drafts:
        raw_key = draft.temp_ref_key
        if raw_key is None or str(raw_key).strip() == "":
            continue
        try:
            key = validate_temp_ref_key(raw_key)
        except ValueError as exc:
            if draft.id in selected_ids:
                conflicts.append(
                    _dag_conflict(
                        draft,
                        code="invalid_temp_ref_key",
                        message=str(exc),
                        recovery_hint="请修正草稿引用键格式后重新提交。",
                    )
                )
            continue
        assert key is not None
        if key in producers_by_key:
            other = producers_by_key[key]
            if draft.id in selected_ids or other.id in selected_ids:
                conflicts.append(
                    _dag_conflict(
                        draft,
                        code="duplicate_temp_ref_key",
                        message=f"组合方案单中存在重复的产出引用键「{key}」。",
                        recovery_hint="请修改其中一项的引用键或取消勾选重复项后再提交。",
                        target_id=key,
                    )
                )
            continue
        if not is_create_producer_draft(draft.draft_type, _payload_for(draft)):
            if draft.id in selected_ids:
                conflicts.append(
                    _dag_conflict(
                        draft,
                        code="invalid_ref_producer",
                        message=f"引用键「{key}」只能绑定在新建食材、食物、菜谱或餐食计划草稿上。",
                        recovery_hint="请调整组合方案单中的依赖定义后重试。",
                        target_id=key,
                    )
                )
            continue
        producers_by_key[key] = draft

    # 2. Validate every selected draft's payload `$ref:` tokens and explicit `depends_on_refs`.
    selected_by_id = {d.id: d for d in selected_drafts}
    deps_by_draft_id: dict[str, set[str]] = {d.id: set() for d in selected_drafts}
    dependents_by_draft_id: dict[str, list[str]] = {d.id: [] for d in selected_drafts}

    for draft in selected_drafts:
        payload = _payload_for(draft)
        occurrences = extract_payload_refs(draft.draft_type, payload)
        referenced_keys_ordered: list[str] = []
        seen_ref_keys: set[str] = set()

        def _remember_ref(k: str) -> None:
            if k not in seen_ref_keys:
                seen_ref_keys.add(k)
                referenced_keys_ordered.append(k)

        try:
            raw_explicit = (
                draft.ai_metadata.get("explicit_depends_on_refs")
                if isinstance(draft.ai_metadata, dict) and "explicit_depends_on_refs" in draft.ai_metadata
                else (draft.depends_on_refs or [])
            )
            declared_deps = normalize_depends_on_refs(raw_explicit)
        except ValueError as exc:
            conflicts.append(
                _dag_conflict(
                    draft,
                    code="invalid_depends_on_refs",
                    message=str(exc),
                    recovery_hint="请重新生成草稿依赖后再提交。",
                )
            )
            declared_deps = []

        for occ in occurrences:
            if occ.syntax_error:
                conflicts.append(
                    _dag_conflict(
                        draft,
                        code="invalid_ref_syntax",
                        message=f"字段 {occ.path} 包含无效引用：{occ.syntax_error}",
                        recovery_hint="请修正引用语法或取消勾选此项。",
                        target_id=occ.token,
                    )
                )
                continue
            if occ.allowed_producer_types is None:
                conflicts.append(
                    _dag_conflict(
                        draft,
                        code="unsupported_ref_field",
                        message=f"字段 {occ.path} 不支持使用临时引用「{occ.token}」。",
                        recovery_hint="仅新建关联外键支持 $ref 引用，请改为真实实体 ID 或取消勾选此项。",
                        target_id=occ.token,
                    )
                )
                continue
            assert occ.ref_key is not None
            _remember_ref(occ.ref_key)

            producer = producers_by_key.get(occ.ref_key)
            if producer is None:
                if strict_missing_refs:
                    conflicts.append(
                        _dag_conflict(
                            draft,
                            code="missing_ref",
                            message=f"引用的前置草稿「{occ.ref_key}」在当前组合方案单中不存在。",
                            recovery_hint="请先暂存对应前置草稿，或取消勾选此项后再提交。",
                            target_id=occ.ref_key,
                        )
                    )
                else:
                    warnings.append(
                        {
                            "severity": "warning",
                            "code": "unresolved_ref_pending",
                            "message": f"引用的前置草稿「{occ.ref_key}」尚未暂存，请在提交前补齐。",
                            "recoveryHint": f"请暂存 tempRefKey=\"{occ.ref_key}\" 的前置草稿后再调用 changeset.submit。",
                            "targetId": occ.ref_key,
                        }
                    )
                continue
            if producer.id == draft.id:
                conflicts.append(
                    _dag_conflict(
                        draft,
                        code="cycle_detected",
                        message=f"草稿项不能引用自身产出键「{occ.ref_key}」。",
                        recovery_hint="请修正依赖关系或取消勾选此项。",
                        target_id=occ.ref_key,
                    )
                )
                continue
            attr_mismatch = validate_ref_occurrence_against_producer(
                occ,
                producer_draft_type=producer.draft_type,
                producer_payload=_payload_for(producer),
            )
            if attr_mismatch is not None:
                err_code, err_msg = attr_mismatch
                conflicts.append(
                    _dag_conflict(
                        draft,
                        code=err_code,
                        message=err_msg,
                        recovery_hint="请核对前置草稿类型及引用属性后缀，或取消勾选此项。",
                        target_id=occ.ref_key,
                    )
                )
                continue
            if producer.id not in selected_by_id:
                conflicts.append(
                    _dag_conflict(
                        draft,
                        code="deselected_dependency",
                        message=(
                            f"当前项依赖前置项「{producer.preview_summary or occ.ref_key}」，但该前置项未勾选执行。"
                        ),
                        recovery_hint="请重新勾选该前置项，或一并取消勾选当前依赖项后再提交。",
                        target_id=producer.id,
                    )
                )
                continue
            deps_by_draft_id[draft.id].add(producer.id)

        for dep_key in declared_deps:
            _remember_ref(dep_key)
            producer = producers_by_key.get(dep_key)
            if producer is None:
                if strict_missing_refs:
                    # Avoid duplicate missing_ref if already reported via payload occurrence.
                    if not any(
                        c["draftId"] == draft.id and c["code"] == "missing_ref" and c.get("targetId") == dep_key
                        for c in conflicts
                    ):
                        conflicts.append(
                            _dag_conflict(
                                draft,
                                code="missing_ref",
                                message=f"声明依赖的前置草稿「{dep_key}」在当前组合方案单中不存在。",
                                recovery_hint="请补齐对应前置草稿，或取消勾选此项后再提交。",
                                target_id=dep_key,
                            )
                        )
                else:
                    if not any(w.get("targetId") == dep_key for w in warnings):
                        warnings.append(
                            {
                                "severity": "warning",
                                "code": "unresolved_ref_pending",
                                "message": f"声明依赖的前置草稿「{dep_key}」尚未暂存，请在提交前补齐。",
                                "recoveryHint": f"请暂存 tempRefKey=\"{dep_key}\" 的前置草稿后再调用 changeset.submit。",
                                "targetId": dep_key,
                            }
                        )
                continue
            if producer.id == draft.id:
                if not any(c["draftId"] == draft.id and c["code"] == "cycle_detected" for c in conflicts):
                    conflicts.append(
                        _dag_conflict(
                            draft,
                            code="cycle_detected",
                            message=f"草稿项不能依赖自身「{dep_key}」。",
                            recovery_hint="请修正依赖关系或取消勾选此项。",
                            target_id=dep_key,
                        )
                    )
                continue
            if producer.id not in selected_by_id:
                if not any(
                    c["draftId"] == draft.id
                    and c["code"] == "deselected_dependency"
                    and c.get("targetId") == producer.id
                    for c in conflicts
                ):
                    conflicts.append(
                        _dag_conflict(
                            draft,
                            code="deselected_dependency",
                            message=(
                                f"当前项依赖前置项「{producer.preview_summary or dep_key}」，但该前置项未勾选执行。"
                            ),
                            recovery_hint="请重新勾选该前置项，或一并取消勾选当前依赖项后再提交。",
                            target_id=producer.id,
                        )
                    )
                continue
            deps_by_draft_id[draft.id].add(producer.id)

        effective_depends_by_draft_id[draft.id] = referenced_keys_ordered

    # 2.5 Implicit stock-ordering edges: ensure any selected `inventory_intake`
    # stocking a food target commits BEFORE any selected `meal_log(deductStock=True)`
    # consuming that exact food target (concrete foodId or same `$ref:<key>`).
    def _food_target_key(raw_target: Any) -> tuple[str, str] | None:
        token = str(raw_target or "").strip()
        if not token:
            return None
        if is_ref_token(token):
            try:
                ref_key, _attr = parse_ref_token(token)
                return ("ref", ref_key)
            except ValueError:
                return None
        return ("id", token)

    intake_ids_by_food_target: dict[tuple[str, str], list[str]] = {}
    for draft in selected_drafts:
        if draft.draft_type != "inventory_intake":
            continue
        intake_payload = _payload_for(draft)
        items = intake_payload.get("items") if isinstance(intake_payload.get("items"), list) else []
        for item in items:
            if not isinstance(item, dict):
                continue
            if str(item.get("targetKind") or "").strip() != "food":
                continue
            if str(item.get("action") or "").strip() not in {"stock_only", "complete_and_stock"}:
                continue
            target_key = _food_target_key(item.get("targetId"))
            if target_key is not None:
                intake_ids_by_food_target.setdefault(target_key, []).append(draft.id)

    if intake_ids_by_food_target:
        for draft in selected_drafts:
            if draft.draft_type != "meal_log":
                continue
            log_payload = _payload_for(draft)
            inner = log_payload.get("payload") if isinstance(log_payload.get("payload"), dict) else {}
            foods = inner.get("foods") if isinstance(inner.get("foods"), list) else []
            for entry in foods:
                if not isinstance(entry, dict) or entry.get("deductStock") is not True:
                    continue
                target_key = _food_target_key(entry.get("foodId") or entry.get("food_id"))
                if target_key is None:
                    continue
                for intake_draft_id in intake_ids_by_food_target.get(target_key, ()):
                    if intake_draft_id != draft.id:
                        deps_by_draft_id[draft.id].add(intake_draft_id)

    # 3. Kahn topological sort with deterministic `(changeset_seq, draft.id)` priority.
    in_degree: dict[str, int] = {}
    for draft in selected_drafts:
        parents = deps_by_draft_id[draft.id]
        in_degree[draft.id] = len(parents)
        for parent_id in parents:
            dependents_by_draft_id[parent_id].append(draft.id)

    heap: list[tuple[int, str]] = [
        (d.changeset_seq if d.changeset_seq is not None else 999999, d.id)
        for d in selected_drafts
        if in_degree[d.id] == 0
    ]
    heapq.heapify(heap)

    ordered: list[AITaskDraft] = []
    while heap:
        _, current_id = heapq.heappop(heap)
        ordered.append(selected_by_id[current_id])
        for child_id in dependents_by_draft_id[current_id]:
            in_degree[child_id] -= 1
            if in_degree[child_id] == 0:
                child = selected_by_id[child_id]
                heapq.heappush(
                    heap,
                    (child.changeset_seq if child.changeset_seq is not None else 999999, child.id),
                )

    if len(ordered) < len(selected_drafts):
        ordered_ids = {d.id for d in ordered}
        for draft in selected_drafts:
            if draft.id not in ordered_ids:
                if not any(c["draftId"] == draft.id and c["code"] == "cycle_detected" for c in conflicts):
                    conflicts.append(
                        _dag_conflict(
                            draft,
                            code="cycle_detected",
                            message="组合方案单中检测到循环依赖，无法确定原子提交顺序。",
                            recovery_hint="请取消勾选形成环路的条目，或重新生成无环依赖方案。",
                            target_id=draft.temp_ref_key or draft.id,
                        )
                    )

    return DagValidationResult(
        ordered_drafts=ordered if not conflicts else [],
        conflicts=conflicts,
        warnings=warnings,
        effective_depends_by_draft_id=effective_depends_by_draft_id,
    )


def _resolve_single_ref_value(
    *,
    token: str,
    field_name: str,
    target_kind_hint: str | None,
    resolved_refs: Mapping[str, Mapping[str, Any]],
) -> str:
    key, attr = parse_ref_token(token)
    entry = resolved_refs.get(key)
    if entry is None:
        raise ValueError(f"引用的前置草稿「{key}」尚未提交，无法解析 {token}")

    ids = entry.get("ids")
    if attr is not None:
        if attr.isdigit():
            idx = int(attr)
            if not isinstance(ids, (list, tuple)) or idx >= len(ids) or not str(ids[idx] or "").strip():
                raise ValueError(f"引用索引 {token} 超出前置草稿产出范围")
            return str(ids[idx])
        value = entry.get(attr)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"前置草稿「{key}」未产出属性 {attr}（{token}）")
        return value

    # Unindexed `$ref:<key>`: forbid ambiguous multi-entity batch producer!
    if isinstance(ids, (list, tuple)) and len(ids) > 1:
        raise ValueError(
            f"前置草稿「{key}」批量产出了 {len(ids)} 个实体，无法直接使用 {token}，请拆分为单条草稿或使用 $ref:{key}.0 索引。"
        )

    entity_type = str(entry.get("entity_type") or "")
    if target_kind_hint == "food" or field_name in {"foodId", "food_id"}:
        food_id = entry.get("food_id") or (entry.get("id") if entity_type == "food" else None)
        if isinstance(food_id, str) and food_id.strip():
            return food_id
        raise ValueError(f"前置草稿「{key}」未产出可用的食物 ID（{token}）")

    if target_kind_hint == "recipe" or field_name in {"recipeId", "recipe_id"}:
        recipe_id = entry.get("recipe_id") or (entry.get("id") if entity_type == "recipe" else None)
        if isinstance(recipe_id, str) and recipe_id.strip():
            return recipe_id
        raise ValueError(f"前置草稿「{key}」未产出可用的菜谱 ID（{token}）")

    if target_kind_hint == "ingredient" or field_name in {"ingredientId", "ingredient_id", "linked_ingredient_id"}:
        ingredient_id = entry.get("ingredient_id") or (entry.get("id") if entity_type == "ingredient" else None)
        if isinstance(ingredient_id, str) and ingredient_id.strip():
            return ingredient_id
        raise ValueError(f"前置草稿「{key}」未产出可用的食材 ID（{token}）")

    if target_kind_hint == "meal_plan" or field_name in {"planItemId", "plan_item_id"}:
        plan_item_id = entry.get("plan_item_id") or (entry.get("id") if entity_type == "meal_plan" else None)
        if isinstance(plan_item_id, str) and plan_item_id.strip():
            return plan_item_id
        raise ValueError(f"前置草稿「{key}」未产出可用的餐食计划 ID（{token}）")

    primary_id = entry.get("id")
    if not isinstance(primary_id, str) or not primary_id.strip():
        raise ValueError(f"前置草稿「{key}」未产出有效实体 ID（{token}）")
    return primary_id


def substitute_payload_refs(
    draft_type: str,
    payload: dict[str, Any],
    resolved_refs: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Deep-copy `payload` and substitute all allowlisted `$ref:` tokens with real committed IDs.

    Fails closed if any `$ref:` token sits in a disallowed field or remains unresolved.
    """
    cloned = copy.deepcopy(payload)

    def _replace(
        node: Any,
        *,
        norm_segments: tuple[str, ...],
        parent_obj: Mapping[str, Any] | None,
        field_name: str,
    ) -> Any:
        if isinstance(node, str) and node.startswith(REF_TOKEN_PREFIX):
            allowed, target_hint = (
                _allowed_producers_for_location(
                    draft_type=draft_type,
                    path_segments=norm_segments,
                    field_name=field_name,
                    parent_obj=parent_obj,
                )
                if parent_obj is not None
                else (None, None)
            )
            if allowed is None:
                raise ValueError(f"字段 {field_name or '<root>'} 不支持临时引用 {node}")
            return _resolve_single_ref_value(
                token=node,
                field_name=field_name,
                target_kind_hint=target_hint,
                resolved_refs=resolved_refs,
            )
        if isinstance(node, dict):
            return {
                k: _replace(
                    v,
                    norm_segments=(*norm_segments, str(k)),
                    parent_obj=node,
                    field_name=str(k),
                )
                for k, v in node.items()
            }
        if isinstance(node, list):
            return [
                _replace(
                    item,
                    norm_segments=(*norm_segments, "[]"),
                    parent_obj=parent_obj,
                    field_name=field_name,
                )
                for item in node
            ]
        return node

    substituted = _replace(cloned, norm_segments=(), parent_obj=None, field_name="")
    if has_payload_refs(substituted):
        raise ValueError("变更集引用未能完全解析，已中止提交")
    return substituted


def extract_resolved_ref_entry(
    db: Session,
    *,
    family_id: str,
    draft: AITaskDraft,
    operation: AIOperation,
    entity_ids: Sequence[str] | None = None,
) -> dict[str, Any] | None:
    """Build the resolved `$ref` lookup entry for a just-committed producer draft."""
    if not draft.temp_ref_key:
        return None
    ids = [str(item).strip() for item in (entity_ids or operation.business_entity_ids or []) if str(item).strip()]
    if not ids:
        raise ValueError(f"前置草稿「{draft.temp_ref_key}」执行成功但未返回实体 ID")

    primary_id = ids[0]
    if draft.draft_type == "ingredient_profile":
        return {
            "id": primary_id,
            "ingredient_id": primary_id,
            "ids": ids,
            "entity_type": "ingredient",
        }
    if draft.draft_type == "food_profile":
        return {
            "id": primary_id,
            "food_id": primary_id,
            "ids": ids,
            "entity_type": "food",
        }
    if draft.draft_type == "recipe":
        synced_food_id = db.scalar(
            select(Food.id)
            .where(
                Food.family_id == family_id,
                Food.recipe_id == primary_id,
                Food.archived_at.is_(None),
            )
            .order_by(Food.created_at.asc(), Food.id.asc())
            .limit(1)
        )
        return {
            "id": primary_id,
            "recipe_id": primary_id,
            "food_id": str(synced_food_id) if synced_food_id else None,
            "ids": ids,
            "entity_type": "recipe",
        }
    if draft.draft_type == "meal_plan":
        ordered_plan_ids: list[str] = []
        result_json = operation.result_json if isinstance(operation.result_json, dict) else {}
        biz = result_json.get("business_entity") if isinstance(result_json.get("business_entity"), dict) else {}
        ops = biz.get("operations") if isinstance(biz.get("operations"), list) else []
        for op_entry in ops:
            if not isinstance(op_entry, dict):
                continue
            item_dict = op_entry.get("item") if isinstance(op_entry.get("item"), dict) else None
            pid = str(item_dict.get("id") or "").strip() if item_dict else ""
            if pid:
                ordered_plan_ids.append(pid)
        effective_ids = ordered_plan_ids or ids
        return {
            "id": effective_ids[0],
            "plan_item_id": effective_ids[0],
            "ids": effective_ids,
            "entity_type": "meal_plan",
        }
    return {
        "id": primary_id,
        "ids": ids,
        "entity_type": draft.draft_type,
    }
