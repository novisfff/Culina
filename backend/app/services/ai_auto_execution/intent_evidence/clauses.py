from __future__ import annotations
from decimal import Decimal
import re
from typing import Any

from app.services.ai_auto_execution.policy_types import (
    CriticalEvidenceRequirement,
    TrustedResolutionSource,
)
from app.services.ai_auto_execution.intent_evidence.constants import (
    _ACTION_CONDITION_OR_DEFER_PATTERN,
    _ACTION_GLOBAL_CANCEL_PATTERN,
    _ACTION_HEDGE_OR_RETROSPECT_PATTERN,
    _ACTION_INTENT_DESCRIPTION_PATTERN,
    _ACTION_META_OR_REPORTED_PATTERN,
    _ACTION_QUESTION_PATTERN,
    _ACTION_REQUEST_PREFIX_PATTERN,
    _ACTION_RETROSPECT_OR_HEDGE_WANT_PATTERN,
    _ACTION_STATE_DESCRIPTION_BASE_PATTERN,
    _ACTION_STATE_DESCRIPTION_PATTERN,
    _ACTION_WANT_TOKEN_PATTERN,
    _RECENT_MEAL_EVENT_MODIFIER_PATTERN,
    _RECENT_TEMPORAL_TOKEN_PATTERN,
    _CLAUSE_SPLIT_PATTERN,
    _COLLECTIVE_PARTICIPANT_PATTERN,
    _COMPLETED_ACTION_DESCRIPTION_PATTERN,
    _COMPLETED_ACTION_IN_CLAUSE_PATTERN,
    _FAVORITE_IMPERATIVE_PATTERNS,
    _INVENTORY_OR_SHOPPING_BACKGROUND_PATTERN,
    _NEGATION_PREFIX_PATTERN,
    _NEGATIVE_FAVORITE_PATTERNS,
    _PARTICIPANT_EXCLUSION_PATTERN,
    _PARTICIPANT_POST_NEGATION_PATTERN,
    _POLITE_WANT_PREFIX_PATTERN,
    _POSITIVE_ACTION_SPECS,
    _RATING_ACTION_PATTERN,
    _RATING_CANCELLATION_PATTERNS,
    _RATING_DOUBLE_OBJECT_POLARITY_PATTERN,
    _RATING_IMPERATIVE_PATTERNS,
    _RATING_POSITIVE_POLARITY_PATTERN,
    _RATING_TOKEN_PATTERN,
    _SENTENCE_CLAUSE_DELIMITER_PATTERN,
    _SERVINGS_PATTERN,
    _SHOPPING_COMPLETE_STOCKING_GUARD_PATTERN,
    _SOLO_PARTICIPANT_PATTERN,
    _UNVERIFIABLE,
    _date_value,
    _meal_type_value,
    _number_value,
    _spans_overlap,
    _strip_trailing_sentence_punct,
    normalize_intent_text,
)


def _split_message_clause_spans(text: str) -> list[tuple[str, int, int]]:
    if not text or not text.strip():
        return []
    # Split on sentence/clause delimiters including `!`/`！`/newlines, but NEVER
    # split on `:` / `：` so colon-wrapped headers/meta prompts cannot skip
    # the prefix before colon.
    spans: list[tuple[str, int, int]] = []
    start = 0
    for delim in _SENTENCE_CLAUSE_DELIMITER_PATTERN.finditer(text):
        end = delim.start()
        normalized = normalize_intent_text(text[start:end])
        if normalized:
            spans.append((normalized, start, end))
        start = delim.end()
    if start < len(text):
        normalized = normalize_intent_text(text[start:])
        if normalized:
            spans.append((normalized, start, len(text)))
    return spans

def _split_message_clauses(text: str) -> list[str]:
    return [clause for clause, _, _ in _split_message_clause_spans(text)]

_DISALLOWED_META_ENTITY_CHARS = frozenset("「」『』“”\"‘’':：?？")
_BARE_META_ENTITY_PATTERN = re.compile(
    r"^(?:复述|总结|翻译|解释|举例|比如|例如|测试|演示)(?:一下|一遍|下|用|功能|模式)?$"
)
_REPORTED_SPEECH_ENTITY_STEM_PATTERN = re.compile(
    r"妈妈|爸爸|老婆|老公|孩子|朋友|同事|别人|微信|消息|网上|书上|说|问|写|发|提到|讲|看到"
)


def _verified_target_entity_names(
    *,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    trusted_sources: dict[str, TrustedResolutionSource] | None,
) -> tuple[str, ...]:
    """Return normalized DB entity names referenced by draft `entity_id` requirements.

    Only entities resolved from server-trusted tool/artifact sources belonging to
    the same family are included, and bare meta-keyword names, names containing
    quote/colon/question characters, or reported-speech stems are excluded so DB
    entity names can never mask meta-talk such as "帮我测试一下" or "妈妈说…".
    """
    if not trusted_sources or not requirements:
        return ()
    target_ids = {
        str(req.expected_value).strip()
        for req in requirements
        if req.matcher_key == "entity_id" and str(req.expected_value or "").strip()
    }
    if not target_ids:
        return ()
    names: set[str] = set()
    for trusted in trusted_sources.values():
        if trusted.family_id != family_id or trusted.kind not in {"tool_result", "conversation_artifact"}:
            continue
        for entity_id in target_ids:
            facts = trusted.entity_values.get(entity_id)
            if not isinstance(facts, dict):
                continue
            name = normalize_intent_text(facts.get("text"))
            if len(name) < 2:
                continue
            if any(ch in _DISALLOWED_META_ENTITY_CHARS for ch in name):
                continue
            if _BARE_META_ENTITY_PATTERN.fullmatch(name) or _ACTION_META_OR_REPORTED_PATTERN.fullmatch(name):
                continue
            if _REPORTED_SPEECH_ENTITY_STEM_PATTERN.search(name):
                continue
            names.add(name)
    return tuple(sorted(names, key=len, reverse=True))


def _mask_verified_entity_names_for_meta_guard(
    full_message: str,
    trusted_entity_names: tuple[str, ...],
) -> str:
    if not full_message or not trusted_entity_names:
        return full_message
    masked = normalize_intent_text(full_message)
    for name in trusted_entity_names:
        if name in masked:
            masked = masked.replace(name, "实体")
    return masked


def _fails_top_level_action_guard(
    full_message: str,
    *,
    trusted_entity_names: tuple[str, ...] = (),
) -> bool:
    if not full_message:
        return True
    if _ACTION_QUESTION_PATTERN.search(full_message):
        return True
    if _ACTION_CONDITION_OR_DEFER_PATTERN.search(full_message):
        return True
    meta_check_text = _mask_verified_entity_names_for_meta_guard(full_message, trusted_entity_names)
    if _ACTION_META_OR_REPORTED_PATTERN.search(meta_check_text):
        return True
    if _ACTION_INTENT_DESCRIPTION_PATTERN.search(full_message):
        return True
    if _ACTION_GLOBAL_CANCEL_PATTERN.search(full_message):
        return True
    if _ACTION_RETROSPECT_OR_HEDGE_WANT_PATTERN.search(full_message):
        return True
    if _ACTION_WANT_TOKEN_PATTERN.search(full_message) and _ACTION_HEDGE_OR_RETROSPECT_PATTERN.search(
        full_message
    ):
        return True
    return False

def _strip_clause_request_prefix(clause: str, *, allow_polite_want: bool) -> tuple[str, bool]:
    body = clause.strip()
    while prefix_match := _ACTION_REQUEST_PREFIX_PATTERN.match(body):
        body = body[prefix_match.end() :].lstrip("：:，,")
    used_polite_want = False
    if allow_polite_want:
        want_match = _POLITE_WANT_PREFIX_PATTERN.match(body)
        if want_match is not None:
            body = body[want_match.end() :].lstrip("，,")
            used_polite_want = True
            while prefix_match := _ACTION_REQUEST_PREFIX_PATTERN.match(body):
                body = body[prefix_match.end() :].lstrip("：:，,")
    return body, used_polite_want

_RECENT_MEAL_TEMPORAL_ALLOWED_ACTIONS: frozenset[str] = frozenset(
    {"meal_log.simple_create", "meal_log.rate_food", "rate_food"}
)


def _has_disallowed_state_description(
    clause: str,
    *,
    allow_recent_meal_temporal: bool = False,
) -> bool:
    if _ACTION_STATE_DESCRIPTION_BASE_PATTERN.search(clause):
        return True
    if not _RECENT_TEMPORAL_TOKEN_PATTERN.search(clause):
        return False
    if not allow_recent_meal_temporal:
        return True
    for match in _RECENT_TEMPORAL_TOKEN_PATTERN.finditer(clause):
        if _RECENT_MEAL_EVENT_MODIFIER_PATTERN.match(clause, match.start()) is None:
            return True
    return False


def _clause_matches_imperative(
    clause: str,
    *,
    imperative_patterns: tuple[str, ...],
    full_message_has_want: bool,
    allow_recent_meal_temporal: bool = False,
) -> bool:
    stripped = clause.strip()
    if not stripped:
        return False
    # Never treat colon-bearing clauses (e.g. "备忘：买牛奶", "备注：冰箱还剩2盒牛奶")
    # as executable imperative clauses.
    if ":" in stripped or "：" in stripped:
        return False
    if _has_disallowed_state_description(
        stripped,
        allow_recent_meal_temporal=allow_recent_meal_temporal,
    ):
        return False
    body, used_polite_want = _strip_clause_request_prefix(
        stripped,
        allow_polite_want=full_message_has_want,
    )
    body = body.rstrip("。.!！~～ ")
    if not body:
        return False
    # If the full message used "我想/我想要", only allow it as a leading polite
    # request prefix directly on this action clause (never buried inside a clause).
    if "想" in body:
        return False
    if full_message_has_want and not used_polite_want and _ACTION_WANT_TOKEN_PATTERN.search(stripped):
        return False
    if _COMPLETED_ACTION_DESCRIPTION_PATTERN.match(body):
        return False
    if _COMPLETED_ACTION_IN_CLAUSE_PATTERN.search(body):
        return False
    if not any(re.match(pattern, body) is not None for pattern in imperative_patterns):
        return False
    if imperative_patterns is _RATING_IMPERATIVE_PATTERNS and _RATING_TOKEN_PATTERN.search(body):
        rating_polarity = _command_polarity(
            body,
            positive_patterns=(_RATING_POSITIVE_POLARITY_PATTERN,),
            negative_patterns=(r"(?:取消|撤销)(?:评分|打分)", *_RATING_CANCELLATION_PATTERNS),
        )
        if rating_polarity != "positive":
            return False
    return True

def _imperative_patterns_for_expected_action(expected: str) -> tuple[str, ...] | None:
    if expected.startswith("set_favorite:"):
        return _FAVORITE_IMPERATIVE_PATTERNS
    if expected in {"rate_food", "meal_log.rate_food"}:
        return _RATING_IMPERATIVE_PATTERNS
    spec = _POSITIVE_ACTION_SPECS.get(expected)
    return spec[0] if spec is not None else None

def _matching_action_clause_indices(
    *,
    full_message: str,
    imperative_patterns: tuple[str, ...],
    quote: str | None = None,
    allow_recent_meal_temporal: bool = False,
    trusted_entity_names: tuple[str, ...] = (),
) -> list[int]:
    if _fails_top_level_action_guard(full_message, trusted_entity_names=trusted_entity_names):
        return []
    clauses = _split_message_clauses(full_message)
    if not clauses:
        return []
    full_message_has_want = bool(_ACTION_WANT_TOKEN_PATTERN.search(full_message))
    matched: list[int] = []
    for idx, clause in enumerate(clauses):
        if not _clause_matches_imperative(
            clause,
            imperative_patterns=imperative_patterns,
            full_message_has_want=full_message_has_want,
            allow_recent_meal_temporal=allow_recent_meal_temporal,
        ):
            continue
        if quote is not None and not (quote in clause or clause in quote):
            continue
        matched.append(idx)
    # If the full message used "我想/我想要", it must belong to one of the
    # matched action clauses, not an unrelated background clause.
    if full_message_has_want and not any(
        _ACTION_WANT_TOKEN_PATTERN.search(clauses[idx]) for idx in matched
    ):
        return []
    return matched

def _resolve_action_clause_spans(
    *,
    current_message: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    trusted_entity_names: tuple[str, ...] = (),
) -> tuple[list[tuple[str, int, int]], list[int]]:
    clause_spans = _split_message_clause_spans(current_message)
    if len(clause_spans) <= 1:
        return clause_spans, [0] if clause_spans else []
    action_requirements = [req for req in requirements if req.matcher_key == "explicit_action"]
    if action_requirements:
        indices: set[int] = set()
        for req in action_requirements:
            expected_action = str(req.expected_value)
            patterns = _imperative_patterns_for_expected_action(expected_action)
            if patterns is None:
                continue
            indices.update(
                _matching_action_clause_indices(
                    full_message=current_message,
                    imperative_patterns=patterns,
                    allow_recent_meal_temporal=expected_action in _RECENT_MEAL_TEMPORAL_ALLOWED_ACTIONS,
                    trusted_entity_names=trusted_entity_names,
                )
            )
        return clause_spans, sorted(indices)
    all_patterns = (
        _FAVORITE_IMPERATIVE_PATTERNS
        + _RATING_IMPERATIVE_PATTERNS
        + tuple(
            pattern
            for spec in _POSITIVE_ACTION_SPECS.values()
            for pattern in spec[0]
        )
    )
    indices_list = _matching_action_clause_indices(
        full_message=current_message,
        imperative_patterns=all_patterns,
        trusted_entity_names=trusted_entity_names,
    )
    return clause_spans, indices_list

def _quote_in_clause(quote: str, clause: str) -> bool:
    cleaned = _strip_trailing_sentence_punct(quote)
    return bool(cleaned) and cleaned in clause

def _date_quote_has_unwrapped_occurrence(quote: str, clause: str) -> bool:
    cleaned = _strip_trailing_sentence_punct(quote)
    if not cleaned:
        return False
    starts_with_digit = cleaned[0].isdigit()
    starts_with_houtian = cleaned.startswith("后天")
    starts_with_week = cleaned.startswith(("周", "这周", "本周", "下周"))
    for match in re.finditer(re.escape(cleaned), clause):
        prefix = clause[: match.start()]
        suffix = clause[match.end() :]
        if starts_with_digit and re.search(r"(?:[0-9]|年\s*)$", prefix):
            continue
        if starts_with_houtian and prefix.endswith("大"):
            continue
        if starts_with_week and re.search(r"[上下前每]\s*$", prefix):
            continue
        if re.match(r"^[0-9日号]", suffix):
            continue
        return True
    return False

def _quote_allowed_in_action_clause(
    *,
    quote: str,
    current_message: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    trusted_entity_names: tuple[str, ...] = (),
) -> bool:
    clause_spans, action_indices = _resolve_action_clause_spans(
        current_message=current_message,
        requirements=requirements,
        trusted_entity_names=trusted_entity_names,
    )
    if len(clause_spans) <= 1:
        if clause_spans and (":" in clause_spans[0][0] or "：" in clause_spans[0][0]):
            # Do not allow smuggling values from after a colon note/header.
            colon_pos = min(
                (pos for sep in (":", "：") if (pos := clause_spans[0][0].find(sep)) >= 0),
                default=-1,
            )
            if colon_pos >= 0 and _quote_in_clause(quote, clause_spans[0][0][colon_pos + 1 :]):
                prefix_before_colon = clause_spans[0][0][:colon_pos].strip()
                if not _ACTION_REQUEST_PREFIX_PATTERN.fullmatch(prefix_before_colon):
                    return False
        return True
    if not action_indices:
        return False
    return any(_quote_in_clause(quote, clause_spans[idx][0]) for idx in action_indices)

def _is_pure_anaphoric_meal_log_clause(clause: str, *, family_id: str) -> bool:
    if _date_value(clause, family_id=family_id) is not _UNVERIFIABLE:
        return False
    if _meal_type_value(clause) is not _UNVERIFIABLE:
        return False
    if _SERVINGS_PATTERN.search(clause):
        return False
    return True


def _is_compatible_anaphoric_meal_log_clause(
    action_clause: str,
    prev_clause: str | None,
    *,
    family_id: str,
) -> bool:
    """Allow an anaphoric meal-log clause that omits date/servings and either omits
    mealType or reiterates the exact same mealType already stated in `prev_clause`
    (e.g. "这是我刚才加餐吃的1份番茄炒蛋，帮我记一餐加餐").
    """
    if _date_value(action_clause, family_id=family_id) is not _UNVERIFIABLE:
        return False
    if _SERVINGS_PATTERN.search(action_clause):
        return False
    action_meal = _meal_type_value(action_clause)
    if action_meal is _UNVERIFIABLE:
        return True
    if not prev_clause:
        return False
    return _meal_type_value(prev_clause) == action_meal

def _allowed_clauses_for_meal_context(
    *,
    matcher_key: str,
    quote: str,
    current_message: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    draft_type: str | None,
    trusted_entity_names: tuple[str, ...] = (),
) -> tuple[str, ...]:
    clause_spans, action_indices = _resolve_action_clause_spans(
        current_message=current_message,
        requirements=requirements,
        trusted_entity_names=trusted_entity_names,
    )
    if len(clause_spans) <= 1:
        if clause_spans and (":" in clause_spans[0][0] or "：" in clause_spans[0][0]):
            colon_pos = min(
                (pos for sep in (":", "：") if (pos := clause_spans[0][0].find(sep)) >= 0),
                default=-1,
            )
            if colon_pos >= 0 and _quote_in_clause(quote, clause_spans[0][0][colon_pos + 1 :]):
                prefix_before_colon = clause_spans[0][0][:colon_pos].strip()
                if not _ACTION_REQUEST_PREFIX_PATTERN.fullmatch(prefix_before_colon):
                    return ()
        return (clause_spans[0][0],) if clause_spans else (quote,)
    matching_action_clauses = tuple(
        clause_spans[idx][0]
        for idx in action_indices
        if _quote_in_clause(quote, clause_spans[idx][0])
    )
    if matching_action_clauses:
        return matching_action_clauses

    is_meal_log = draft_type == "meal_log" or any(
        req.matcher_key == "explicit_action" and str(req.expected_value) == "meal_log.simple_create"
        for req in requirements
    )
    if not is_meal_log or not action_indices:
        return ()
    # Only allow a single contiguous anaphoric action chain (for example one
    # initial "帮我记一餐" followed directly by a resumed clarification reply
    # "记录并同步"); non-contiguous action clauses indicate multiple separate
    # meal commands and MUST fail closed so context/participants cannot leak.
    if action_indices != list(range(action_indices[0], action_indices[0] + len(action_indices))):
        return ()
    first_action_idx = action_indices[0]
    if first_action_idx == 0:
        return ()
    prev_clause, prev_start, _ = clause_spans[first_action_idx - 1]
    if not all(
        _is_compatible_anaphoric_meal_log_clause(
            clause_spans[idx][0],
            prev_clause if idx == first_action_idx else None,
            family_id=family_id,
        )
        for idx in action_indices
    ):
        return ()
    if ":" in prev_clause or "：" in prev_clause:
        return ()
    if _INVENTORY_OR_SHOPPING_BACKGROUND_PATTERN.search(prev_clause):
        return ()
    if _has_disallowed_state_description(prev_clause, allow_recent_meal_temporal=True):
        return ()
    _, _, action_end = clause_spans[first_action_idx]
    # Quote MUST fall strictly inside the exact character span covering only
    # the immediately preceding meal clause and the first anaphoric action clause.
    allowed_window = normalize_intent_text(current_message[prev_start:action_end])
    if not _quote_in_clause(quote, allowed_window):
        return ()
    normalized_full = normalize_intent_text(current_message)
    if matcher_key == "date":
        if _date_value(normalized_full, family_id=family_id) is _UNVERIFIABLE:
            return ()
        return (allowed_window,)
    if matcher_key == "meal_type":
        if _meal_type_value(normalized_full) is _UNVERIFIABLE:
            return ()
        return (allowed_window,)
    if matcher_key == "servings":
        all_servings = {
            parsed
            for match in _SERVINGS_PATTERN.finditer(normalized_full)
            if (parsed := _number_value(match.group("number"))) is not None
        }
        return (allowed_window,) if len(all_servings) == 1 else ()
    return ()

def _explicit_action_value(
    quote: str,
    expected: str,
    *,
    request_context: str,
    trusted_entity_names: tuple[str, ...] = (),
) -> Any:
    full_message = (request_context or quote).strip()
    if expected.startswith("set_favorite:"):
        if not _is_explicit_action_request(
            quote,
            request_context=request_context,
            imperative_patterns=_FAVORITE_IMPERATIVE_PATTERNS,
            trusted_entity_names=trusted_entity_names,
        ):
            return _UNVERIFIABLE
        quote_polarity = _command_polarity(
            quote,
            positive_patterns=(r"收藏",),
            negative_patterns=_NEGATIVE_FAVORITE_PATTERNS,
        )
        full_polarity = _command_polarity(
            full_message,
            positive_patterns=(r"收藏",),
            negative_patterns=_NEGATIVE_FAVORITE_PATTERNS,
        )
        if quote_polarity is None or quote_polarity != full_polarity:
            return _UNVERIFIABLE
        if full_polarity == "negative":
            return "set_favorite:false"
        if full_polarity == "positive":
            return "set_favorite:true"
        return _UNVERIFIABLE
    if expected in {"rate_food", "meal_log.rate_food"}:
        if not _is_explicit_action_request(
            quote,
            request_context=request_context,
            imperative_patterns=_RATING_IMPERATIVE_PATTERNS,
            allow_recent_meal_temporal=True,
            trusted_entity_names=trusted_entity_names,
        ):
            return _UNVERIFIABLE
        if _is_explicit_rating_cancellation(
            quote,
            request_context=request_context,
            trusted_entity_names=trusted_entity_names,
        ):
            return expected
        parsed_rating = _parse_rating_token(quote)
        if parsed_rating is None:
            return _UNVERIFIABLE
        action_span = _rating_action_span(quote, rating_span=parsed_rating[1])
        if action_span is None:
            return _UNVERIFIABLE
        positive_rating_patterns = (re.escape(quote[action_span[0] : action_span[1]]),)
        full_positive_rating_patterns = (
            *positive_rating_patterns,
            _RATING_POSITIVE_POLARITY_PATTERN,
            _RATING_DOUBLE_OBJECT_POLARITY_PATTERN,
            r"(?:打分|评分|给分)",
        )
        negative_rating_patterns = (r"(?:取消|撤销)(?:评分|打分)", *_RATING_CANCELLATION_PATTERNS)
        quote_polarity = _command_polarity(
            quote,
            positive_patterns=positive_rating_patterns,
            negative_patterns=negative_rating_patterns,
        )
        full_polarity = _command_polarity(
            full_message,
            positive_patterns=full_positive_rating_patterns,
            negative_patterns=negative_rating_patterns,
        )
        return expected if quote_polarity == "positive" and full_polarity == "positive" else _UNVERIFIABLE
    spec = _POSITIVE_ACTION_SPECS.get(expected)
    if spec is None:
        return _UNVERIFIABLE
    if expected == "set_done:true" and _SHOPPING_COMPLETE_STOCKING_GUARD_PATTERN.search(full_message):
        return _UNVERIFIABLE
    imperative_patterns, positive_patterns, negative_patterns = spec
    if not _is_explicit_action_request(
        quote,
        request_context=request_context,
        imperative_patterns=imperative_patterns,
        allow_recent_meal_temporal=expected in _RECENT_MEAL_TEMPORAL_ALLOWED_ACTIONS,
        trusted_entity_names=trusted_entity_names,
    ):
        return _UNVERIFIABLE
    quote_polarity = _command_polarity(
        quote,
        positive_patterns=positive_patterns,
        negative_patterns=negative_patterns,
    )
    full_polarity = _command_polarity(
        full_message,
        positive_patterns=positive_patterns,
        negative_patterns=negative_patterns,
    )
    return expected if quote_polarity == "positive" and full_polarity == "positive" else _UNVERIFIABLE

def _is_explicit_action_request(
    quote: str,
    *,
    request_context: str | None = None,
    imperative_patterns: tuple[str, ...],
    allow_recent_meal_temporal: bool = False,
    trusted_entity_names: tuple[str, ...] = (),
) -> bool:
    full_message = (request_context or quote).strip()
    if not full_message:
        return False
    return bool(
        _matching_action_clause_indices(
            full_message=full_message,
            imperative_patterns=imperative_patterns,
            quote=quote.strip() or None,
            allow_recent_meal_temporal=allow_recent_meal_temporal,
            trusted_entity_names=trusted_entity_names,
        )
    )

def _command_polarity(
    quote: str,
    *,
    positive_patterns: tuple[str, ...],
    negative_patterns: tuple[str, ...] = (),
) -> str | None:
    polarities: set[str] = set()
    for clause in (part.strip() for part in _CLAUSE_SPLIT_PATTERN.split(quote)):
        if not clause:
            continue
        negative_spans = [
            match.span()
            for pattern in negative_patterns
            for match in re.finditer(pattern, clause)
        ]
        if negative_spans:
            polarities.add("negative")
        for pattern in positive_patterns:
            for match in re.finditer(pattern, clause):
                if any(_spans_overlap(match.span(), negative_span) for negative_span in negative_spans):
                    continue
                prefix = clause[: match.start()]
                polarities.add("negative" if _NEGATION_PREFIX_PATTERN.search(prefix) else "positive")
    if len(polarities) != 1:
        return None
    return next(iter(polarities))

def _parse_rating_token(quote: str) -> tuple[Decimal, tuple[int, int]] | None:
    matches = list(_RATING_TOKEN_PATTERN.finditer(quote))
    if len(matches) != 1:
        return None
    match = matches[0]
    value = Decimal(match.group("number"))
    if value < Decimal("0") or value > Decimal("5"):
        return None
    return value, match.span()

def _is_explicit_rating_cancellation(
    quote: str,
    *,
    request_context: str | None = None,
    trusted_entity_names: tuple[str, ...] = (),
) -> bool:
    full_message = (request_context or quote).strip()
    if not _is_explicit_action_request(
        quote,
        request_context=request_context,
        imperative_patterns=(
            *_RATING_CANCELLATION_PATTERNS,
            r"(?:把|将)?[^，,。；;:：]{1,24}(?:取消|清除|删除|去掉).{0,12}(?:评分|打分)",
            r"(?:把|将)?[^，,。；;:：]{1,24}(?:评分|打分).{0,8}(?:清空|取消|删除)",
        ),
        allow_recent_meal_temporal=True,
        trusted_entity_names=trusted_entity_names,
    ):
        return False
    if _RATING_TOKEN_PATTERN.search(full_message):
        return False
    cancellation_spans = [
        match.span()
        for pattern in _RATING_CANCELLATION_PATTERNS
        for match in re.finditer(pattern, full_message)
    ]
    if not cancellation_spans:
        return False
    polarity = _command_polarity(
        full_message,
        positive_patterns=_RATING_CANCELLATION_PATTERNS,
    )
    if polarity != "positive":
        return False
    return not any(
        not any(_spans_overlap(action_match.span(), cancellation_span) for cancellation_span in cancellation_spans)
        for action_match in _RATING_ACTION_PATTERN.finditer(full_message)
    )

def _rating_action_span(quote: str, *, rating_span: tuple[int, int]) -> tuple[int, int] | None:
    for action_match in reversed(list(_RATING_ACTION_PATTERN.finditer(quote))):
        if action_match.end() > rating_span[0]:
            continue
        between = quote[action_match.end() : rating_span[0]]
        if len(between) <= 12 and not re.search(r"[，,。；;：:]", between):
            return action_match.start(), rating_span[1]
    return None

def _allowed_meal_participant_clauses(
    *,
    raw_message: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    draft_type: str | None,
    trusted_entity_names: tuple[str, ...] = (),
) -> tuple[str, ...]:
    clause_spans, action_indices = _resolve_action_clause_spans(
        current_message=raw_message,
        requirements=requirements,
        trusted_entity_names=trusted_entity_names,
    )

    def _strip_disallowed_colon(clause: str) -> str | None:
        if ":" not in clause and "：" not in clause:
            return clause
        colon_pos = min(
            (pos for sep in (":", "：") if (pos := clause.find(sep)) >= 0),
            default=-1,
        )
        if colon_pos >= 0:
            prefix_before_colon = clause[:colon_pos].strip()
            if not _ACTION_REQUEST_PREFIX_PATTERN.fullmatch(prefix_before_colon):
                return None
        return clause

    if len(clause_spans) <= 1:
        clause = clause_spans[0][0] if clause_spans else normalize_intent_text(raw_message)
        cleaned = _strip_disallowed_colon(clause)
        return (cleaned,) if cleaned else ()

    if not action_indices:
        return ()

    is_meal_log = draft_type == "meal_log" or any(
        req.matcher_key == "explicit_action" and str(req.expected_value) == "meal_log.simple_create"
        for req in requirements
    )
    allowed: list[str] = []
    if (
        is_meal_log
        and action_indices
        and action_indices == list(range(action_indices[0], action_indices[0] + len(action_indices)))
        and action_indices[0] > 0
    ):
        first_action_idx = action_indices[0]
        prev_clause = clause_spans[first_action_idx - 1][0]
        if (
            all(
                _is_compatible_anaphoric_meal_log_clause(
                    clause_spans[idx][0],
                    prev_clause if idx == first_action_idx else None,
                    family_id=family_id,
                )
                for idx in action_indices
            )
            and ":" not in prev_clause
            and "：" not in prev_clause
            and not _INVENTORY_OR_SHOPPING_BACKGROUND_PATTERN.search(prev_clause)
            and not _has_disallowed_state_description(prev_clause, allow_recent_meal_temporal=True)
        ):
            allowed.append(prev_clause)
    for idx in action_indices:
        cleaned = _strip_disallowed_colon(clause_spans[idx][0])
        if cleaned:
            allowed.append(cleaned)
    return tuple(allowed)

def participant_mentioned_in_message(
    current_message: str | None = None,
    *,
    display_name: str,
    raw_message: str | None = None,
    family_id: str = "",
    requirements: tuple[CriticalEvidenceRequirement, ...] = (),
    draft_type: str | None = "meal_log",
    trusted_entity_names: tuple[str, ...] = (),
) -> bool:
    """Verify a non-actor meal participant is explicitly mentioned in the meal clause without exclusion."""
    source_text = raw_message if raw_message is not None else str(current_message or "")
    normalized_message = normalize_intent_text(source_text)
    if not normalized_message:
        return False
    if _PARTICIPANT_EXCLUSION_PATTERN.search(normalized_message):
        return False
    normalized_name = normalize_intent_text(display_name)
    if normalized_name:
        for match in re.finditer(re.escape(normalized_name), normalized_message):
            if _NEGATION_PREFIX_PATTERN.search(normalized_message[: match.start()]):
                return False
            if _PARTICIPANT_POST_NEGATION_PATTERN.match(normalized_message[match.end() :]):
                return False

    if requirements:
        allowed_clauses = _allowed_meal_participant_clauses(
            raw_message=source_text,
            family_id=family_id,
            requirements=requirements,
            draft_type=draft_type,
            trusted_entity_names=trusted_entity_names,
        )
    else:
        allowed_clauses = (normalized_message,)

    if not allowed_clauses:
        return False
    if _SOLO_PARTICIPANT_PATTERN.search(normalized_message):
        return False

    if normalized_name and any(normalized_name in clause for clause in allowed_clauses):
        return True
    return any(_COLLECTIVE_PARTICIPANT_PATTERN.search(clause) for clause in allowed_clauses)
