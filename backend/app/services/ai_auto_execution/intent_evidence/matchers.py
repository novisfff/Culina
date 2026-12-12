from __future__ import annotations
import re
from typing import Any

from app.services.ai_auto_execution.policy_types import (
    CriticalEvidenceRequirement,
    TrustedResolutionSource,
)
from app.services.ai_auto_execution.intent_evidence.constants import (
    _DELETE_TARGET_NEGATION_PREFIX_PATTERN,
    _ENTITY_AFTER_BOUNDARY_PATTERN,
    _ENTITY_BEFORE_BOUNDARY_PATTERN,
    _GENERIC_PLAN_SLOT_STRIP_PATTERN,
    _NEGATION_PREFIX_PATTERN,
    _PLAN_UPDATE_DEST_AMBIGUITY_PATTERN,
    _PLAN_UPDATE_DIRECTION_SPLIT_PATTERN,
    _PURE_ANAPHORIC_TARGET_ACTION_STRIP_PATTERN,
    _TARGET_ITEM_SPLIT_PATTERN,
    _TARGET_LOCAL_KEEP_PATTERN,
    _claimed_fields,
    _concrete_item_scope,
    _date_candidates,
    _meal_type_candidates,
    _scope_action_key,
    normalize_intent_text,
)
from app.services.ai_auto_execution.intent_evidence.clauses import (
    _RECENT_MEAL_TEMPORAL_ALLOWED_ACTIONS,
    _imperative_patterns_for_expected_action,
    _matching_action_clause_indices,
    _split_message_clauses,
    _verified_target_entity_names,
)


def _collect_longer_entity_names(
    *,
    target_name: str,
    entity_id: str | None,
    trusted_sources: dict[str, TrustedResolutionSource],
    extra_trusted: TrustedResolutionSource | None = None,
) -> list[str]:
    if not target_name:
        return []
    sources_to_scan = list(trusted_sources.values())
    if extra_trusted is not None and all(id(src) != id(extra_trusted) for src in sources_to_scan):
        sources_to_scan.append(extra_trusted)
    longer: set[str] = set()
    for src in sources_to_scan:
        for other_id, other_facts in src.entity_values.items():
            if entity_id is not None and other_id == entity_id:
                continue
            other_name = normalize_intent_text(other_facts.get("text"))
            if other_name and target_name in other_name and other_name != target_name:
                longer.add(other_name)
        for missing_name in src.missing_names:
            normalized_missing = normalize_intent_text(missing_name)
            if normalized_missing and target_name in normalized_missing and normalized_missing != target_name:
                longer.add(normalized_missing)
    return sorted(longer, key=len, reverse=True)

def _find_grounded_entity_spans(
    text: str,
    *,
    target_name: str,
    longer_names: list[str],
    allow_cancel_verb: bool = False,
) -> list[tuple[int, int]]:
    if not text or not target_name:
        return []
    masked = text
    for longer in longer_names:
        masked = masked.replace(longer, " " * len(longer))
    negation_pattern = (
        _DELETE_TARGET_NEGATION_PREFIX_PATTERN
        if allow_cancel_verb
        else _NEGATION_PREFIX_PATTERN
    )
    spans: list[tuple[int, int]] = []
    for match in re.finditer(re.escape(target_name), masked):
        start, end = match.span()
        prefix = masked[:start]
        suffix = masked[end:]
        if not _ENTITY_BEFORE_BOUNDARY_PATTERN.search(prefix):
            continue
        if not _ENTITY_AFTER_BOUNDARY_PATTERN.match(suffix):
            continue
        if negation_pattern.search(text[:start]):
            continue
        segment_tail = _TARGET_ITEM_SPLIT_PATTERN.split(text[end:], maxsplit=1)[0]
        if _TARGET_LOCAL_KEEP_PATTERN.search(segment_tail):
            continue
        spans.append((start, end))
    return spans

def _is_generic_plan_slot_phrase(text: str) -> bool:
    residual = _GENERIC_PLAN_SLOT_STRIP_PATTERN.sub("", text).strip()
    return residual == ""

def _meal_plan_target_grounded_in_text(
    *,
    entity_id: str,
    trusted: TrustedResolutionSource,
    text: str,
    family_id: str,
    trusted_sources: dict[str, TrustedResolutionSource],
    allow_cancel_verb: bool = False,
) -> bool:
    if not text:
        return False
    facts = trusted.entity_values.get(entity_id) or {}
    target_name = normalize_intent_text(facts.get("text"))
    target_date = str(facts.get("date") or "").strip()
    target_meal_type = str(facts.get("meal_type") or "").strip()

    text_dates = _date_candidates(text, family_id=family_id)
    if text_dates is None:
        return False
    text_meals = _meal_type_candidates(text)

    sub_phrases = [
        part.strip()
        for part in _TARGET_ITEM_SPLIT_PATTERN.split(text)
        if part.strip()
    ] or [text]

    if target_name:
        longer_names = _collect_longer_entity_names(
            target_name=target_name,
            entity_id=entity_id,
            trusted_sources=trusted_sources,
            extra_trusted=trusted,
        )
        for sub in sub_phrases:
            if not _find_grounded_entity_spans(
                sub,
                target_name=target_name,
                longer_names=longer_names,
                allow_cancel_verb=allow_cancel_verb,
            ):
                continue
            sub_dates = _date_candidates(sub, family_id=family_id)
            if sub_dates is None:
                return False
            sub_meals = _meal_type_candidates(sub)
            if sub_dates:
                effective_dates = sub_dates
            elif len(text_dates) <= 1:
                effective_dates = text_dates
            else:
                continue
            if sub_meals:
                effective_meals = sub_meals
            elif len(text_meals) <= 1:
                effective_meals = text_meals
            else:
                continue
            if effective_dates and (not target_date or target_date not in effective_dates):
                continue
            if effective_meals and (not target_meal_type or target_meal_type not in effective_meals):
                continue
            return True

    # Slot-only grounding (when user specifies slot without naming any dish, e.g. "把明天午餐的计划删掉"):
    # require EVERY sub-phrase of `text` to be a generic plan slot phrase (so dish-named clauses
    # like "把明天午餐和后天晚餐的番茄炒蛋删掉" never leak into slot-only grounding for another dish)
    # and require a single unambiguous (date, mealType) pair inside one sub-phrase.
    negation_pattern = (
        _DELETE_TARGET_NEGATION_PREFIX_PATTERN
        if allow_cancel_verb
        else _NEGATION_PREFIX_PATTERN
    )
    if target_date and target_meal_type and all(_is_generic_plan_slot_phrase(sub) for sub in sub_phrases):
        for sub in sub_phrases:
            if _TARGET_LOCAL_KEEP_PATTERN.search(sub) or negation_pattern.search(sub):
                continue
            sub_dates = _date_candidates(sub, family_id=family_id)
            if sub_dates is None:
                continue
            sub_meals = _meal_type_candidates(sub)
            if (
                len(sub_dates) == 1
                and len(sub_meals) == 1
                and target_date in sub_dates
                and target_meal_type in sub_meals
            ):
                return True
    return False

def _is_pure_anaphoric_target_action_clause(clause: str) -> bool:
    return _PURE_ANAPHORIC_TARGET_ACTION_STRIP_PATTERN.sub("", clause).strip() == ""

def _matched_action_clauses_for_key(
    *,
    raw_message: str,
    action_key: str,
    allow_prev_anaphoric_clause: bool = False,
    trusted_entity_names: tuple[str, ...] = (),
) -> list[str]:
    patterns = _imperative_patterns_for_expected_action(action_key)
    if patterns is None:
        return []
    clauses = _split_message_clauses(raw_message)
    indices = _matching_action_clause_indices(
        full_message=raw_message,
        imperative_patterns=patterns,
        allow_recent_meal_temporal=action_key in _RECENT_MEAL_TEMPORAL_ALLOWED_ACTIONS,
        trusted_entity_names=trusted_entity_names,
    )
    matched = [clauses[idx] for idx in indices if 0 <= idx < len(clauses)]
    if (
        allow_prev_anaphoric_clause
        and len(indices) == 1
        and indices[0] > 0
        and _is_pure_anaphoric_target_action_clause(clauses[indices[0]])
    ):
        prev_clause = clauses[indices[0] - 1]
        if (
            ":" not in prev_clause
            and "：" not in prev_clause
            and not _TARGET_LOCAL_KEEP_PATTERN.search(prev_clause)
            and not _NEGATION_PREFIX_PATTERN.search(prev_clause)
        ):
            matched.append(prev_clause)
    return matched

def _resolve_meal_plan_update_split(
    *,
    field: str,
    raw_message: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    sources: list[dict[str, Any]],
    source_trust: dict[int, TrustedResolutionSource | None],
    trusted_sources: dict[str, TrustedResolutionSource],
) -> tuple[str, str, str] | None:
    scope = _concrete_item_scope(field)
    if scope is None:
        return None
    trusted_entity_names = _verified_target_entity_names(
        family_id=family_id,
        requirements=requirements,
        trusted_sources=trusted_sources,
    )
    matched_clauses = _matched_action_clauses_for_key(
        raw_message=raw_message,
        action_key="meal_plan.update",
        trusted_entity_names=trusted_entity_names,
    )
    if not matched_clauses:
        return None
    splits: list[tuple[str, str, str]] = []
    for clause in matched_clauses:
        matches = list(_PLAN_UPDATE_DIRECTION_SPLIT_PATTERN.finditer(clause))
        if len(matches) != 1:
            return None
        match = matches[0]
        source_side = clause[: match.start()].strip()
        dest_side = clause[match.end() :].strip()
        if not source_side or not dest_side or _PLAN_UPDATE_DEST_AMBIGUITY_PATTERN.search(dest_side):
            return None
        splits.append((clause, source_side, dest_side))

    target_field = f"{scope}.targetId"
    target_req = next((req for req in requirements if req.field == target_field), None)
    if target_req is None:
        return None
    target_id = str(target_req.expected_value or "")
    target_trusted_list = [
        trusted
        for source in sources
        if target_field in _claimed_fields(source)
        and str(source.get("entityId") or "") == target_id
        and (trusted := source_trust.get(id(source))) is not None
    ]
    if not target_trusted_list:
        return None

    matching_splits = [
        split
        for split in splits
        if any(
            _meal_plan_target_grounded_in_text(
                entity_id=target_id,
                trusted=target_trusted,
                text=split[1],
                family_id=family_id,
                trusted_sources=trusted_sources,
            )
            for target_trusted in target_trusted_list
        )
    ]
    return matching_splits[0] if len(matching_splits) == 1 else None

def _meal_plan_update_food_grounded_in_dest(
    *,
    field: str,
    entity_id: str,
    trusted: TrustedResolutionSource,
    raw_message: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    sources: list[dict[str, Any]],
    source_trust: dict[int, TrustedResolutionSource | None],
    trusted_sources: dict[str, TrustedResolutionSource],
) -> bool:
    split = _resolve_meal_plan_update_split(
        field=field,
        raw_message=raw_message,
        family_id=family_id,
        requirements=requirements,
        sources=sources,
        source_trust=source_trust,
        trusted_sources=trusted_sources,
    )
    if split is None:
        return False
    _, _, dest_side = split
    food_name = normalize_intent_text((trusted.entity_values.get(entity_id) or {}).get("text"))
    if not food_name:
        return False
    longer_names = _collect_longer_entity_names(
        target_name=food_name,
        entity_id=entity_id,
        trusted_sources=trusted_sources,
        extra_trusted=trusted,
    )
    if not _find_grounded_entity_spans(
        dest_side,
        target_name=food_name,
        longer_names=longer_names,
    ):
        return False
    # Fail closed if any competing trusted entity is also grounded in dest_side.
    competing_names: set[str] = set()
    sources_to_scan = list(trusted_sources.values())
    if all(id(src) != id(trusted) for src in sources_to_scan):
        sources_to_scan.append(trusted)
    for src in sources_to_scan:
        for other_id, other_facts in src.entity_values.items():
            if other_id == entity_id:
                continue
            other_name = normalize_intent_text(other_facts.get("text"))
            if other_name and other_name != food_name and other_name not in food_name:
                competing_names.add(other_name)
    for other_name in competing_names:
        other_longer = _collect_longer_entity_names(
            target_name=other_name,
            entity_id=None,
            trusted_sources=trusted_sources,
            extra_trusted=trusted,
        )
        if _find_grounded_entity_spans(
            dest_side,
            target_name=other_name,
            longer_names=other_longer,
        ):
            return False
    return True

def _target_id_grounded_in_message(
    *,
    field: str,
    entity_id: str,
    trusted: TrustedResolutionSource,
    raw_message: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    sources: list[dict[str, Any]],
    source_trust: dict[int, TrustedResolutionSource | None],
    trusted_sources: dict[str, TrustedResolutionSource],
) -> bool:
    action_key = _scope_action_key(field, requirements)
    if action_key is None:
        return True
    if action_key == "meal_plan.update":
        return (
            _resolve_meal_plan_update_split(
                field=field,
                raw_message=raw_message,
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=trusted_sources,
            )
            is not None
        )
    trusted_entity_names = _verified_target_entity_names(
        family_id=family_id,
        requirements=requirements,
        trusted_sources=trusted_sources,
    )
    if action_key in {"shopping_list.delete", "set_done:true"}:
        facts = trusted.entity_values.get(entity_id) or {}
        target_name = normalize_intent_text(facts.get("text"))
        if not target_name:
            return False
        matched_clauses = _matched_action_clauses_for_key(
            raw_message=raw_message,
            action_key=action_key,
            allow_prev_anaphoric_clause=True,
            trusted_entity_names=trusted_entity_names,
        )
        if not matched_clauses:
            return False
        longer_names = _collect_longer_entity_names(
            target_name=target_name,
            entity_id=entity_id,
            trusted_sources=trusted_sources,
            extra_trusted=trusted,
        )
        return any(
            bool(
                _find_grounded_entity_spans(
                    clause,
                    target_name=target_name,
                    longer_names=longer_names,
                )
            )
            for clause in matched_clauses
        )
    if action_key in {
        "meal_plan.delete",
        "meal_plan.set_status:skipped",
        "meal_plan.set_status:planned",
    }:
        matched_clauses = _matched_action_clauses_for_key(
            raw_message=raw_message,
            action_key=action_key,
            allow_prev_anaphoric_clause=True,
            trusted_entity_names=trusted_entity_names,
        )
        if not matched_clauses:
            return False
        return any(
            _meal_plan_target_grounded_in_text(
                entity_id=entity_id,
                trusted=trusted,
                text=clause,
                family_id=family_id,
                trusted_sources=trusted_sources,
                allow_cancel_verb=(action_key == "meal_plan.delete"),
            )
            for clause in matched_clauses
        )
    return True
