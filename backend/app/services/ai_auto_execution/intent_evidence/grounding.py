from __future__ import annotations
from copy import deepcopy
from decimal import Decimal
import re
import unicodedata
from typing import Any

from fastapi.encoders import jsonable_encoder

from app.services.ai_auto_execution.policy_types import (
    CriticalEvidenceRequirement,
    IntentClarity,
    IntentEvidenceValidation,
    TrustedResolutionSource,
)
from app.services.ai_auto_execution.intent_evidence.constants import (
    _ACTION_GLOBAL_CANCEL_PATTERN,
    _CLARITY_VALUES,
    _ITEM_BOUNDARY_DELIMITER_PATTERN,
    _ITEM_ENTITY_TO_QTY_CONNECTOR,
    _ITEM_TRAILING_BOUNDARY,
    _NEGATION_PREFIX_PATTERN,
    _NEGATIVE_FAVORITE_PATTERNS,
    _NUMBER_TOKEN_SOURCE,
    _PLAN_LINK_EXCLUSION_PATTERN,
    _SERVINGS_PATTERN,
    _UNIT_PATTERN,
    _UNIT_TOKEN_SOURCE,
    _UNVERIFIABLE,
    _append_reason,
    _canonical_values_equal,
    _claimed_fields,
    _concrete_item_scope,
    _date_candidates,
    _date_value,
    _expand_field_aliases,
    _extract_quantity_unit_pairs,
    _field_leaf,
    _meal_type_value,
    _normalize_unit,
    _number_value,
    _quantity_value,
    _scope_action_key,
    _strip_trailing_sentence_punct,
    _text_value,
    normalize_intent_text,
)
from app.services.ai_auto_execution.intent_evidence.sources import _resolve_trusted_source
from app.services.ai_auto_execution.intent_evidence.clauses import (
    _allowed_clauses_for_meal_context,
    _command_polarity,
    _date_quote_has_unwrapped_occurrence,
    _explicit_action_value,
    _is_explicit_rating_cancellation,
    _parse_rating_token,
    _quote_allowed_in_action_clause,
    _quote_in_clause,
    _verified_target_entity_names,
    participant_mentioned_in_message,
)
from app.services.ai_auto_execution.intent_evidence.matchers import (
    _meal_plan_update_food_grounded_in_dest,
    _resolve_meal_plan_update_split,
    _target_id_grounded_in_message,
)


def validate_intent_evidence(
    *,
    evidence: dict[str, Any] | None,
    current_message: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    trusted_sources: dict[str, TrustedResolutionSource],
    draft_type: str | None = None,
) -> IntentEvidenceValidation:
    normalized_evidence = deepcopy(evidence) if isinstance(evidence, dict) else {}
    raw_clarity = str(normalized_evidence.get("intentClarity") or "")
    clarity: IntentClarity = raw_clarity if raw_clarity in _CLARITY_VALUES else "inferred"  # type: ignore[assignment]
    if not normalized_evidence:
        return IntentEvidenceValidation(
            clarity=clarity,
            normalized_evidence={},
            verified_fields=frozenset(),
            verified_values={},
            reason_codes=("intent_evidence_missing",),
        )

    reason_codes: list[str] = []
    message = normalize_intent_text(current_message)
    quotes = [item for item in normalized_evidence.get("sourceQuotes") or [] if isinstance(item, dict)]
    sources = [item for item in normalized_evidence.get("resolutionSources") or [] if isinstance(item, dict)]
    defaulted_fields: set[str] = set()
    for item in normalized_evidence.get("defaultedFields") or []:
        if isinstance(item, str) and item:
            defaulted_fields.update(_expand_field_aliases(item))

    quote_containment: dict[int, bool] = {}
    for quote in quotes:
        quote_text = normalize_intent_text(quote.get("text"))
        matched = bool(quote_text) and quote_text in message
        quote_containment[id(quote)] = matched
        if not matched:
            _append_reason(reason_codes, "source_quote_mismatch")

    eligible_trusted_sources = {
        ref_id: trusted
        for ref_id, trusted in trusted_sources.items()
        if trusted.allowed_draft_types is None
        or (draft_type is not None and draft_type in trusted.allowed_draft_types)
    }
    source_trust: dict[int, TrustedResolutionSource | None] = {}
    for source in sources:
        trusted = _resolve_trusted_source(
            source=source,
            family_id=family_id,
            trusted_sources=trusted_sources,
            draft_type=draft_type,
        )
        source_trust[id(source)] = trusted
        if trusted is None:
            _append_reason(reason_codes, "resolution_source_untrusted")

    trusted_entity_names = _verified_target_entity_names(
        family_id=family_id,
        requirements=requirements,
        trusted_sources=eligible_trusted_sources,
    )
    verified_values: dict[str, Any] = {}
    for requirement in requirements:
        if requirement.field in defaulted_fields:
            _append_reason(reason_codes, "critical_default_used")
            continue

        claimed_quotes = [quote for quote in quotes if requirement.field in _claimed_fields(quote)]
        claimed_sources = [source for source in sources if requirement.field in _claimed_fields(source)]
        if not claimed_quotes and not claimed_sources:
            _append_reason(reason_codes, "intent_evidence_missing")
            continue

        verified = False
        unverifiable_reasons: list[str] = []
        for quote in claimed_quotes:
            if not quote_containment.get(id(quote), False):
                continue
            canonical = _canonical_from_quote(
                matcher_key=requirement.matcher_key,
                field=requirement.field,
                expected_value=requirement.expected_value,
                quote=normalize_intent_text(quote.get("text")),
                current_message=message,
                raw_message=unicodedata.normalize("NFC", str(current_message or "")),
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=eligible_trusted_sources,
                draft_type=draft_type,
            )
            if canonical is _UNVERIFIABLE:
                _append_reason(unverifiable_reasons, "source_value_unverifiable")
                continue
            if not _canonical_values_equal(requirement.matcher_key, canonical, requirement.expected_value):
                _append_reason(reason_codes, "source_value_mismatch")
                continue
            verified = True

        for source in claimed_sources:
            trusted = source_trust.get(id(source))
            if trusted is None:
                continue
            canonical = _canonical_from_resolution_source(
                matcher_key=requirement.matcher_key,
                field=requirement.field,
                source=source,
                trusted=trusted,
            )
            if canonical is _UNVERIFIABLE:
                _append_reason(unverifiable_reasons, "source_value_unverifiable")
                continue
            if not _canonical_values_equal(requirement.matcher_key, canonical, requirement.expected_value):
                _append_reason(reason_codes, "source_value_mismatch")
                continue
            if (
                requirement.matcher_key == "entity_id"
                and requirement.field.startswith("payload.participantUserIds[")
            ):
                display_name = normalize_intent_text(
                    (trusted.entity_values.get(str(canonical)) or {}).get("text")
                )
                if not participant_mentioned_in_message(
                    raw_message=unicodedata.normalize("NFC", str(current_message or "")),
                    display_name=display_name,
                    family_id=family_id,
                    requirements=requirements,
                    draft_type=draft_type,
                    trusted_entity_names=trusted_entity_names,
                ):
                    _append_reason(unverifiable_reasons, "source_value_unverifiable")
                    continue
            if (
                requirement.matcher_key == "entity_id"
                and requirement.field == "payload.planItemId"
                and _PLAN_LINK_EXCLUSION_PATTERN.search(message)
            ):
                _append_reason(unverifiable_reasons, "source_value_unverifiable")
                continue
            raw_nfc_message = unicodedata.normalize("NFC", str(current_message or ""))
            if (
                requirement.matcher_key == "entity_id"
                and requirement.field.endswith(".targetId")
                and trusted.kind == "tool_result"
                and not _target_id_grounded_in_message(
                    field=requirement.field,
                    entity_id=str(canonical),
                    trusted=trusted,
                    raw_message=raw_nfc_message,
                    family_id=family_id,
                    requirements=requirements,
                    sources=sources,
                    source_trust=source_trust,
                    trusted_sources=eligible_trusted_sources,
                )
            ):
                _append_reason(unverifiable_reasons, "source_value_unverifiable")
                continue
            if (
                requirement.matcher_key == "entity_id"
                and requirement.field.endswith(".payload.foodId")
                and trusted.kind != "conversation_artifact"
                and _scope_action_key(requirement.field, requirements) == "meal_plan.update"
                and not _meal_plan_update_food_grounded_in_dest(
                    field=requirement.field,
                    entity_id=str(canonical),
                    trusted=trusted,
                    raw_message=raw_nfc_message,
                    family_id=family_id,
                    requirements=requirements,
                    sources=sources,
                    source_trust=source_trust,
                    trusted_sources=eligible_trusted_sources,
                )
            ):
                _append_reason(unverifiable_reasons, "source_value_unverifiable")
                continue
            verified = True

        if verified:
            verified_values[requirement.field] = requirement.expected_value
        else:
            for reason in unverifiable_reasons:
                _append_reason(reason_codes, reason)

    if normalized_evidence.get("ambiguityCodes"):
        _append_reason(reason_codes, "ambiguity_present")

    return IntentEvidenceValidation(
        clarity=clarity,
        normalized_evidence=normalized_evidence,
        verified_fields=frozenset(verified_values),
        verified_values=verified_values,
        reason_codes=tuple(reason_codes),
    )

def intent_evidence_validation_record(validation: IntentEvidenceValidation) -> dict[str, Any]:
    return jsonable_encoder(
        {
            "clarity": validation.clarity,
            "normalized_evidence": deepcopy(validation.normalized_evidence),
            "verified_fields": sorted(validation.verified_fields),
            "verified_values": deepcopy(validation.verified_values),
            "reason_codes": list(validation.reason_codes),
        },
        custom_encoder={Decimal: str},
    )

def _canonical_from_resolution_source(
    *,
    matcher_key: str,
    field: str,
    source: dict[str, Any],
    trusted: TrustedResolutionSource,
) -> Any:
    entity_id = str(source.get("entityId") or "")
    facts = trusted.entity_values.get(entity_id) or {}
    if matcher_key == "entity_id":
        if trusted.kind == "conversation_artifact":
            return facts.get(field, _UNVERIFIABLE)
        return entity_id
    if matcher_key in {"explicit_action", "missing_purchasable", "plan_status"}:
        return _UNVERIFIABLE
    if field in facts:
        return facts[field]
    if trusted.kind == "tool_result" and field.startswith("payload.") and field.count(".") == 1:
        return facts.get(_field_leaf(field), facts.get(matcher_key, _UNVERIFIABLE))
    if trusted.kind != "tool_result" or "." in field or "[" in field:
        return _UNVERIFIABLE
    if matcher_key in facts:
        return facts[matcher_key]
    field_name = _field_leaf(field)
    return facts.get(field_name, _UNVERIFIABLE)

def _canonical_from_quote(
    *,
    matcher_key: str,
    field: str,
    expected_value: Any,
    quote: str,
    current_message: str,
    raw_message: str | None = None,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    sources: list[dict[str, Any]],
    source_trust: dict[int, TrustedResolutionSource | None],
    trusted_sources: dict[str, TrustedResolutionSource] | None = None,
    draft_type: str | None = None,
) -> Any:
    clause_source = raw_message if raw_message is not None else current_message
    trusted_entity_names = _verified_target_entity_names(
        family_id=family_id,
        requirements=requirements,
        trusted_sources=trusted_sources,
    )
    if matcher_key == "explicit_action":
        return _explicit_action_value(
            quote,
            str(expected_value),
            request_context=clause_source,
            trusted_entity_names=trusted_entity_names,
        )
    if matcher_key == "entity_id":
        return _UNVERIFIABLE
    if matcher_key == "missing_purchasable":
        if not _quote_allowed_in_action_clause(
            quote=quote,
            current_message=clause_source,
            requirements=requirements,
            trusted_entity_names=trusted_entity_names,
        ):
            return _UNVERIFIABLE
        expected_name = normalize_intent_text(expected_value)
        if not expected_name or expected_name not in quote:
            return _UNVERIFIABLE
        all_trusted = [
            trusted
            for trusted in (trusted_sources or {}).values()
            if trusted is not None and trusted.family_id == family_id
        ]
        if not any(expected_name in trusted.missing_names for trusted in all_trusted):
            return _UNVERIFIABLE
        if any(
            normalize_intent_text(facts.get("text")) == expected_name
            for trusted in all_trusted
            for facts in trusted.entity_values.values()
        ):
            return _UNVERIFIABLE
        cleaned_quote = _strip_trailing_sentence_punct(quote)
        if _ITEM_BOUNDARY_DELIMITER_PATTERN.search(cleaned_quote.replace(expected_name, " ")):
            return _UNVERIFIABLE
        name_index = quote.find(expected_name)
        if name_index >= 0 and _NEGATION_PREFIX_PATTERN.search(quote[:name_index]):
            return _UNVERIFIABLE
        return expected_name
    if matcher_key == "boolean_direction":
        if _ACTION_GLOBAL_CANCEL_PATTERN.search(current_message):
            return _UNVERIFIABLE
        polarity = _command_polarity(
            current_message or quote,
            positive_patterns=(
                r"收藏",
                r"设为完成",
                r"设为已完成",
                r"标记完成",
                r"标记为?已完成",
                r"标为?已完成",
                r"标成已完成",
                r"标记为?已买",
                r"标为?已买",
                r"标成已买",
                r"划掉",
                r"勾掉",
                r"勾选",
                r"开启",
            ),
            negative_patterns=(
                *_NEGATIVE_FAVORITE_PATTERNS,
                r"取消完成",
                r"恢复未完成",
                r"恢复待买",
                r"重新加入",
                r"设为未完成",
                r"关闭",
            ),
        )
        if polarity == "negative":
            return False
        if polarity == "positive":
            return True
        return _UNVERIFIABLE
    if matcher_key == "plan_status":
        if _ACTION_GLOBAL_CANCEL_PATTERN.search(current_message):
            return _UNVERIFIABLE
        polarity = _command_polarity(
            current_message or quote,
            positive_patterns=(
                r"恢复(?:为|成)?(?:待做|计划中?)",
                r"恢复[^，,。；;:：！!\r\n]{0,20}(?:餐食|菜单)?计划",
                r"改回(?:待做|计划中?)",
                r"设为(?:待做|计划中?)",
                r"重新(?:启用|恢复|开启)(?:(?:菜单|餐食)?计划)?",
            ),
            negative_patterns=(
                r"跳过",
                r"略过",
                r"设为已?跳过",
                r"标记为?已?跳过",
                r"标为?已?跳过",
            ),
        )
        if polarity == "positive":
            return "planned"
        if polarity == "negative":
            return "skipped"
        return _UNVERIFIABLE
    if matcher_key == "rating":
        if expected_value is None:
            return (
                None
                if _is_explicit_rating_cancellation(
                    quote,
                    request_context=clause_source,
                    trusted_entity_names=trusted_entity_names,
                )
                else _UNVERIFIABLE
            )
        if not _quote_allowed_in_action_clause(
            quote=quote,
            current_message=clause_source,
            requirements=requirements,
            trusted_entity_names=trusted_entity_names,
        ):
            return _UNVERIFIABLE
        parsed_rating = _parse_rating_token(quote)
        return parsed_rating[0] if parsed_rating is not None else _UNVERIFIABLE
    if matcher_key == "quantity":
        if _concrete_item_scope(field) is not None:
            if not _quote_allowed_in_action_clause(
                quote=quote,
                current_message=clause_source,
                requirements=requirements,
                trusted_entity_names=trusted_entity_names,
            ):
                return _UNVERIFIABLE
            return _canonical_from_bound_item_tuple(
                field=field,
                matcher_key=matcher_key,
                quote=quote,
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=trusted_sources,
            )
        number = _quantity_value(quote)
        return number if number is not None else _UNVERIFIABLE
    if matcher_key == "unit":
        if _concrete_item_scope(field) is not None:
            if not _quote_allowed_in_action_clause(
                quote=quote,
                current_message=clause_source,
                requirements=requirements,
                trusted_entity_names=trusted_entity_names,
            ):
                return _UNVERIFIABLE
            return _canonical_from_bound_item_tuple(
                field=field,
                matcher_key=matcher_key,
                quote=quote,
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=trusted_sources,
            )
        matches = {_normalize_unit(value) for value in _UNIT_PATTERN.findall(quote)}
        return next(iter(matches)) if len(matches) == 1 else _UNVERIFIABLE
    if matcher_key == "date":
        if _scope_action_key(field, requirements) == "meal_plan.update":
            split = _resolve_meal_plan_update_split(
                field=field,
                raw_message=clause_source,
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=trusted_sources or {},
            )
            if split is None:
                return _UNVERIFIABLE
            _, _, dest_side = split
            if not _quote_in_clause(quote, dest_side):
                return _UNVERIFIABLE
            quote_date = _date_value(quote, family_id=family_id)
            if quote_date is _UNVERIFIABLE:
                return _UNVERIFIABLE
            dest_date = _date_value(dest_side, family_id=family_id)
            if (
                dest_date is _UNVERIFIABLE
                or dest_date != quote_date
                or not _date_quote_has_unwrapped_occurrence(quote, dest_side)
            ):
                return _UNVERIFIABLE
            return quote_date
        allowed_clauses = _allowed_clauses_for_meal_context(
            matcher_key="date",
            quote=quote,
            current_message=clause_source,
            family_id=family_id,
            requirements=requirements,
            draft_type=draft_type,
            trusted_entity_names=trusted_entity_names,
        )
        if not allowed_clauses:
            return _UNVERIFIABLE
        quote_date = _date_value(quote, family_id=family_id)
        if quote_date is _UNVERIFIABLE:
            return _UNVERIFIABLE
        for clause in allowed_clauses:
            clause_candidates = _date_candidates(clause, family_id=family_id)
            if (
                clause_candidates is None
                or quote_date not in clause_candidates
                or not _date_quote_has_unwrapped_occurrence(quote, clause)
            ):
                return _UNVERIFIABLE
        return quote_date
    if matcher_key == "meal_type":
        if _scope_action_key(field, requirements) == "meal_plan.update":
            split = _resolve_meal_plan_update_split(
                field=field,
                raw_message=clause_source,
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=trusted_sources or {},
            )
            if split is None:
                return _UNVERIFIABLE
            _, _, dest_side = split
            if not _quote_in_clause(quote, dest_side):
                return _UNVERIFIABLE
            quote_meal = _meal_type_value(quote)
            dest_meal = _meal_type_value(dest_side)
            if quote_meal is _UNVERIFIABLE or dest_meal is _UNVERIFIABLE or quote_meal != dest_meal:
                return _UNVERIFIABLE
            return quote_meal
        if not _allowed_clauses_for_meal_context(
            matcher_key="meal_type",
            quote=quote,
            current_message=clause_source,
            family_id=family_id,
            requirements=requirements,
            draft_type=draft_type,
            trusted_entity_names=trusted_entity_names,
        ):
            return _UNVERIFIABLE
        return _meal_type_value(quote)
    if matcher_key == "servings":
        if not _allowed_clauses_for_meal_context(
            matcher_key="servings",
            quote=quote,
            current_message=clause_source,
            family_id=family_id,
            requirements=requirements,
            draft_type=draft_type,
            trusted_entity_names=trusted_entity_names,
        ):
            return _UNVERIFIABLE
        matches = {
            parsed
            for match in _SERVINGS_PATTERN.finditer(quote)
            if (parsed := _number_value(match.group("number"))) is not None
        }
        return next(iter(matches)) if len(matches) == 1 else _UNVERIFIABLE
    if matcher_key == "text":
        if not _quote_allowed_in_action_clause(
            quote=quote,
            current_message=clause_source,
            requirements=requirements,
            trusted_entity_names=trusted_entity_names,
        ):
            return _UNVERIFIABLE
        plan_update_dest: str | None = None
        if _scope_action_key(field, requirements) == "meal_plan.update":
            split = _resolve_meal_plan_update_split(
                field=field,
                raw_message=clause_source,
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=trusted_sources or {},
            )
            if split is None:
                return _UNVERIFIABLE
            update_clause, _, plan_update_dest = split
            if not _quote_in_clause(quote, update_clause):
                return _UNVERIFIABLE
        scope = _concrete_item_scope(field)
        if scope is not None and any(
            req.matcher_key in {"entity_id", "missing_purchasable"} and _concrete_item_scope(req.field) == scope
            for req in requirements
        ):
            result_text = _canonical_from_bound_item_text(
                field=field,
                quote=quote,
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=trusted_sources,
            )
        else:
            result_text = _text_value(quote)
        if plan_update_dest is not None:
            if result_text is _UNVERIFIABLE or normalize_intent_text(result_text) not in plan_update_dest:
                return _UNVERIFIABLE
        return result_text
    return _UNVERIFIABLE

def _resolve_bound_item_names(
    *,
    field: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    sources: list[dict[str, Any]],
    source_trust: dict[int, TrustedResolutionSource | None],
    trusted_sources: dict[str, TrustedResolutionSource] | None = None,
) -> tuple[str, set[str]] | None:
    scope = _concrete_item_scope(field)
    if scope is None:
        return None
    all_trusted_sources: list[TrustedResolutionSource] = [
        trusted
        for trusted in (trusted_sources or {}).values()
        if trusted is not None and trusted.family_id == family_id
    ]
    seen_trusted_ids = {id(trusted) for trusted in all_trusted_sources}
    for trusted in source_trust.values():
        if trusted is not None and trusted.family_id == family_id and id(trusted) not in seen_trusted_ids:
            all_trusted_sources.append(trusted)
            seen_trusted_ids.add(id(trusted))

    identity_requirements = [
        requirement
        for requirement in requirements
        if requirement.matcher_key == "entity_id" and _concrete_item_scope(requirement.field) == scope
    ]
    missing_requirements = [
        requirement
        for requirement in requirements
        if requirement.matcher_key == "missing_purchasable" and _concrete_item_scope(requirement.field) == scope
    ]
    if identity_requirements and missing_requirements:
        return None

    if missing_requirements:
        if len(missing_requirements) != 1:
            return None
        canonical_name = normalize_intent_text(missing_requirements[0].expected_value)
        if not canonical_name:
            return None
        if not any(canonical_name in trusted.missing_names for trusted in all_trusted_sources):
            return None
        if any(
            normalize_intent_text(facts.get("text")) == canonical_name
            for trusted in all_trusted_sources
            for facts in trusted.entity_values.values()
        ):
            return None
        other_trusted_names = {
            name
            for trusted in all_trusted_sources
            for facts in trusted.entity_values.values()
            if (name := normalize_intent_text(facts.get("text"))) and name != canonical_name
        } | {
            other_missing
            for trusted in all_trusted_sources
            for other_missing in trusted.missing_names
            if other_missing != canonical_name
        }
        return canonical_name, other_trusted_names

    entity_ids = {str(requirement.expected_value) for requirement in identity_requirements}
    if len(identity_requirements) != 1 or len(entity_ids) != 1:
        return None
    identity_field = identity_requirements[0].field
    entity_id = next(iter(entity_ids))
    canonical_names: set[str] = set()
    for source in sources:
        if identity_field not in _claimed_fields(source) or str(source.get("entityId") or "") != entity_id:
            continue
        trusted = source_trust.get(id(source))
        if trusted is None:
            continue
        name = normalize_intent_text((trusted.entity_values.get(entity_id) or {}).get("text"))
        if name:
            canonical_names.add(name)
    if len(canonical_names) != 1:
        return None
    canonical_name = next(iter(canonical_names))
    matching_entity_ids = {
        candidate_id
        for trusted in all_trusted_sources
        for candidate_id, facts in trusted.entity_values.items()
        if normalize_intent_text(facts.get("text")) == canonical_name
    }
    if matching_entity_ids != {entity_id}:
        return None
    other_trusted_names = {
        name
        for trusted in all_trusted_sources
        for candidate_id, facts in trusted.entity_values.items()
        if candidate_id != entity_id
        and (name := normalize_intent_text(facts.get("text")))
        and name != canonical_name
    } | {
        other_missing
        for trusted in all_trusted_sources
        for other_missing in trusted.missing_names
        if other_missing != canonical_name
    }
    return canonical_name, other_trusted_names

def _canonical_from_bound_item_text(
    *,
    field: str,
    quote: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    sources: list[dict[str, Any]],
    source_trust: dict[int, TrustedResolutionSource | None],
    trusted_sources: dict[str, TrustedResolutionSource] | None = None,
) -> Any:
    resolved = _resolve_bound_item_names(
        field=field,
        family_id=family_id,
        requirements=requirements,
        sources=sources,
        source_trust=source_trust,
        trusted_sources=trusted_sources,
    )
    if resolved is None:
        return _UNVERIFIABLE
    canonical_name, other_trusted_names = resolved
    if not canonical_name or canonical_name not in quote:
        return _UNVERIFIABLE
    for other_name in other_trusted_names:
        if other_name and other_name not in canonical_name and other_name in quote:
            return _UNVERIFIABLE
    cleaned_quote = _strip_trailing_sentence_punct(quote)
    if _ITEM_BOUNDARY_DELIMITER_PATTERN.search(cleaned_quote.replace(canonical_name, " ")):
        return _UNVERIFIABLE
    name_index = cleaned_quote.find(canonical_name)
    if name_index >= 0 and _NEGATION_PREFIX_PATTERN.search(cleaned_quote[:name_index]):
        return _UNVERIFIABLE
    escaped_name = re.escape(canonical_name)
    bound_field_match = re.fullmatch(
        rf"(?:请帮(?:我|忙)|请(?:你|您)?|帮(?:我|忙)|麻烦(?:你|您)?|劳驾|给我)?\s*"
        rf"(?:把|将|给)?\s*{escaped_name}\s*(?:的)?\s*(?:名称|标题|备注|原因)\s*"
        rf"(?:修改为|改成|改为|调整为|设为|是|为)\s*(.+)",
        cleaned_quote,
    )
    if bound_field_match is None:
        return _UNVERIFIABLE
    raw_value = bound_field_match.group(1).strip()
    if not raw_value or _NEGATION_PREFIX_PATTERN.search(cleaned_quote[: bound_field_match.start(1)]):
        return _UNVERIFIABLE
    return _text_value(raw_value)

def _canonical_from_bound_item_tuple(
    *,
    field: str,
    matcher_key: str,
    quote: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    sources: list[dict[str, Any]],
    source_trust: dict[int, TrustedResolutionSource | None],
    trusted_sources: dict[str, TrustedResolutionSource] | None = None,
) -> Any:
    scope = _concrete_item_scope(field)
    if scope is None:
        return _UNVERIFIABLE
    all_trusted_sources: list[TrustedResolutionSource] = [
        trusted
        for trusted in (trusted_sources or {}).values()
        if trusted is not None and trusted.family_id == family_id
    ]
    seen_trusted_ids = {id(trusted) for trusted in all_trusted_sources}
    for trusted in source_trust.values():
        if trusted is not None and trusted.family_id == family_id and id(trusted) not in seen_trusted_ids:
            all_trusted_sources.append(trusted)
            seen_trusted_ids.add(id(trusted))

    identity_requirements = [
        requirement
        for requirement in requirements
        if requirement.matcher_key == "entity_id" and _concrete_item_scope(requirement.field) == scope
    ]
    missing_requirements = [
        requirement
        for requirement in requirements
        if requirement.matcher_key == "missing_purchasable" and _concrete_item_scope(requirement.field) == scope
    ]

    if identity_requirements and missing_requirements:
        return _UNVERIFIABLE

    if missing_requirements:
        if len(missing_requirements) != 1:
            return _UNVERIFIABLE
        canonical_name = normalize_intent_text(missing_requirements[0].expected_value)
        if not canonical_name:
            return _UNVERIFIABLE
        if not any(canonical_name in trusted.missing_names for trusted in all_trusted_sources):
            return _UNVERIFIABLE
        if any(
            normalize_intent_text(facts.get("text")) == canonical_name
            for trusted in all_trusted_sources
            for facts in trusted.entity_values.values()
        ):
            return _UNVERIFIABLE
        other_trusted_names = {
            name
            for trusted in all_trusted_sources
            for facts in trusted.entity_values.values()
            if (name := normalize_intent_text(facts.get("text"))) and name != canonical_name
        } | {
            other_missing
            for trusted in all_trusted_sources
            for other_missing in trusted.missing_names
            if other_missing != canonical_name
        }
        bound = _bound_item_quantity_unit(
            quote,
            canonical_name=canonical_name,
            other_trusted_names=other_trusted_names,
        )
        if bound is None:
            return _UNVERIFIABLE
        quantity, unit = bound
        return quantity if matcher_key == "quantity" else unit

    entity_ids = {str(requirement.expected_value) for requirement in identity_requirements}
    if len(identity_requirements) != 1 or len(entity_ids) != 1:
        return _UNVERIFIABLE

    identity_field = identity_requirements[0].field
    entity_id = next(iter(entity_ids))
    canonical_names: set[str] = set()
    for source in sources:
        if identity_field not in _claimed_fields(source) or str(source.get("entityId") or "") != entity_id:
            continue
        trusted = source_trust.get(id(source))
        if trusted is None:
            continue
        name = normalize_intent_text((trusted.entity_values.get(entity_id) or {}).get("text"))
        if name:
            canonical_names.add(name)
    if len(canonical_names) != 1:
        return _UNVERIFIABLE

    canonical_name = next(iter(canonical_names))
    matching_entity_ids = {
        candidate_id
        for trusted in all_trusted_sources
        for candidate_id, facts in trusted.entity_values.items()
        if normalize_intent_text(facts.get("text")) == canonical_name
    }
    if matching_entity_ids != {entity_id}:
        return _UNVERIFIABLE

    other_trusted_names = {
        name
        for trusted in all_trusted_sources
        for candidate_id, facts in trusted.entity_values.items()
        if candidate_id != entity_id
        and (name := normalize_intent_text(facts.get("text")))
        and name != canonical_name
    } | {
        other_missing
        for trusted in all_trusted_sources
        for other_missing in trusted.missing_names
        if other_missing != canonical_name
    }
    bound = _bound_item_quantity_unit(
        quote,
        canonical_name=canonical_name,
        other_trusted_names=other_trusted_names,
    )
    if bound is None:
        return _UNVERIFIABLE
    quantity, unit = bound
    return quantity if matcher_key == "quantity" else unit

def _bound_item_quantity_unit(
    quote: str,
    *,
    canonical_name: str,
    other_trusted_names: set[str],
) -> tuple[Decimal, str] | None:
    """Bind a single (quantity, unit) pair to one resolved entity within one item phrase.

    Allows natural Chinese prefix modifiers and word order (e.g. "1 盒有机牛奶",
    "牛奶买 1 盒", "1 斤澳洲和牛") while failing closed on:
    - absent target name or compound-noun suffix mismatch (e.g. "牛肉干" != "牛肉");
    - multi-item conjunction/clause delimiters outside the target name (e.g. "买牛奶和 1 盒草莓");
    - competing trusted entities anywhere in the run's same-family trusted sources;
    - multiple quantity/unit pairs or negation prefixes.
    """
    if not canonical_name or canonical_name not in quote:
        return None
    for other_name in other_trusted_names:
        if other_name and other_name not in canonical_name and other_name in quote:
            return None
    cleaned_quote = _strip_trailing_sentence_punct(quote)
    if _ITEM_BOUNDARY_DELIMITER_PATTERN.search(cleaned_quote.replace(canonical_name, " ")):
        return None
    pairs = _extract_quantity_unit_pairs(quote)
    if len(pairs) != 1:
        return None
    quantity, unit, span = pairs[0]
    escaped_name = re.escape(canonical_name)
    qty_before_entity = re.compile(
        rf"(?:^|[\s:：]|买|购买|添加|加入|加进|放进|放到|记到|记进|录入|把|将|给)\s*"
        rf"(?P<number>{_NUMBER_TOKEN_SOURCE})\s*(?P<unit>{_UNIT_TOKEN_SOURCE})\s*"
        rf"[^\s和与及或、,，。；;：:]{{0,8}}?"
        rf"{escaped_name}{_ITEM_TRAILING_BOUNDARY}",
        re.IGNORECASE,
    )
    entity_before_qty = re.compile(
        rf"(?:^|[\s:：]|买|购买|添加|加入|加进|放进|放到|记到|记进|录入|把|将|给)\s*"
        rf"[^\s和与及或、,，。；;：:]{{0,6}}?"
        rf"{escaped_name}{_ITEM_ENTITY_TO_QTY_CONNECTOR}"
        rf"(?P<number>{_NUMBER_TOKEN_SOURCE})\s*(?P<unit>{_UNIT_TOKEN_SOURCE}){_ITEM_TRAILING_BOUNDARY}",
        re.IGNORECASE,
    )
    if qty_before_entity.search(quote) is None and entity_before_qty.search(quote) is None:
        return None
    if _NEGATION_PREFIX_PATTERN.search(quote[: span[0]]):
        return None
    name_index = quote.find(canonical_name)
    if name_index >= 0 and _NEGATION_PREFIX_PATTERN.search(quote[:name_index]):
        return None
    return quantity, unit
