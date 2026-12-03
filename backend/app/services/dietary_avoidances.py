from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import MembershipStatus
from app.models.domain import Family, Food, Ingredient, Membership, Recipe

_ASCII_WORD_TERM_RE = re.compile(r"^[a-z0-9]+(?:[\s_-]+[a-z0-9]+)*$")
# Strict dietary omission prefixes (safe across coordinated lists like "不放香菜和花生").
_ZH_OMISSION_PREFIX = (
    r"(?:不放|不要|不加|不含|不吃|未放|未加|免|无|避开|避忌|忌|严禁|禁用)"
    r"\s*(?:任何|一点|少许|放|加)?"
)
# Prep removal verbs ("去/去除/去掉/剔除"): only count as omission when NOT followed by a
# culinary anatomy/part suffix like "去虾线", "去花生皮", "去鱼鳞", "去蛋壳", "去蟹腮".
_ZH_REMOVE_PREFIX = r"(?:去除|去掉|剔除|去)\s*(?:任何|一点|少许)?"
_ZH_CULINARY_PART_SUFFIX = r"(?:内脏|[线皮壳鳞鳃腮核籽蒂根骨头尾黄白筋膜腥毛须脚爪刺])"
_ZH_COORD_ITEM = r"[^，,。；;！!？?\s和与及、或但可加放撒配用]{1,12}"
_ZH_COORD_BRIDGE = rf"(?:(?:{_ZH_COORD_ITEM})?\s*(?:和|与|及|、|或)\s*)+"
_EN_NEGATION_PREFIX = r"(?:no|without|free\s+of|avoid(?:ing)?|omit(?:ting)?)\s+"
_EN_COORD_BRIDGE = r"(?:[a-z0-9_-]+\s*(?:,|and|or)\s*)+"


def _merge_unique_terms(groups: Iterable[Iterable[str] | None]) -> tuple[str, ...]:
    merged: list[str] = []
    seen_folded: set[str] = set()
    for group in groups:
        if not group:
            continue
        for raw in group:
            term = str(raw or "").strip()
            if not term:
                continue
            folded = term.casefold()
            if folded in seen_folded:
                continue
            seen_folded.add(folded)
            merged.append(term)
    return tuple(merged)


def collect_effective_family_dietary_context(
    db: Session,
    *,
    family_id: str,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return deduplicated (preferences, avoidances) merged from Family + ACTIVE Memberships."""
    family = db.get(Family, family_id)
    active_memberships = list(
        db.scalars(
            select(Membership)
            .where(
                Membership.family_id == family_id,
                Membership.status == MembershipStatus.ACTIVE,
            )
            .order_by(Membership.created_at.asc(), Membership.id.asc())
        )
    )
    preferences = _merge_unique_terms(
        [
            getattr(family, "food_preferences", None) if family is not None else None,
            *(getattr(member, "food_preferences", None) for member in active_memberships),
        ]
    )
    avoidances = _merge_unique_terms(
        [
            getattr(family, "food_avoidances", None) if family is not None else None,
            *(getattr(member, "food_avoidances", None) for member in active_memberships),
        ]
    )
    return preferences, avoidances


def collect_effective_family_avoidances(
    db: Session,
    *,
    family_id: str,
) -> tuple[str, ...]:
    _, avoidances = collect_effective_family_dietary_context(db, family_id=family_id)
    return avoidances


def load_ingredients_for_avoidance_check(
    db: Session,
    *,
    family_id: str,
    ingredient_ids: Iterable[str | None],
) -> dict[str, Ingredient]:
    unique_ids = sorted({str(item).strip() for item in ingredient_ids if item and str(item).strip()})
    if not unique_ids:
        return {}
    rows = list(
        db.scalars(
            select(Ingredient).where(
                Ingredient.family_id == family_id,
                Ingredient.id.in_(unique_ids),
            )
        )
    )
    return {item.id: item for item in rows}


def _term_pattern(folded_term: str) -> str:
    escaped = re.escape(folded_term)
    if _ASCII_WORD_TERM_RE.match(folded_term):
        # Match ASCII words on alphanumeric boundaries (and simple plural -s)
        # so "egg" does not match "eggplant" and "nut" does not match "coconut".
        return rf"(?<![a-z0-9]){escaped}s?(?![a-z0-9])"
    return escaped


def _strip_negated_mentions(text: str, folded_term: str) -> str:
    pattern = _term_pattern(folded_term)
    # 1. Strict omission phrases including coordinated lists: "不放香菜", "不放香菜和花生", "无花生、香菜".
    zh_omission_re = re.compile(
        rf"{_ZH_OMISSION_PREFIX}\s*(?:{_ZH_COORD_BRIDGE})?{pattern}"
    )
    # 2. Prep removal verbs ("去/去除/去掉/剔除"): only strip when NOT followed by a culinary part
    #    (so "去香菜" is stripped, while "去虾线" / "去花生皮" / "去鱼鳞" / "去蛋壳" remain positive matches).
    zh_remove_re = re.compile(
        rf"{_ZH_REMOVE_PREFIX}\s*{pattern}(?!{_ZH_CULINARY_PART_SUFFIX})"
    )
    # 3. English negation forms including coordinated lists and "-free" suffixes.
    en_negation_re = re.compile(
        rf"(?:(?<![a-z0-9]){_EN_NEGATION_PREFIX}(?:{_EN_COORD_BRIDGE})?{pattern})|"
        rf"(?:{pattern}[\s-]+free(?![a-z0-9]))"
    )
    candidate = text
    # Iteratively strip coordinated lists so e.g. "不放香菜和花生" strips both terms cleanly.
    for _ in range(3):
        updated = zh_omission_re.sub(" ", candidate)
        updated = zh_remove_re.sub(" ", updated)
        updated = en_negation_re.sub(" ", updated)
        if updated == candidate:
            break
        candidate = updated
    return candidate


def _text_matches_term(haystack: str, folded_term: str, *, respect_negation: bool) -> bool:
    candidate = _strip_negated_mentions(haystack, folded_term) if respect_negation else haystack
    return re.search(_term_pattern(folded_term), candidate) is not None


def match_avoidance_terms(
    texts: Iterable[str | None],
    avoidances: Sequence[str],
    *,
    respect_negation: bool = False,
) -> list[str]:
    if not avoidances:
        return []
    haystack_parts = [str(part).strip().casefold() for part in texts if part and str(part).strip()]
    if not haystack_parts:
        return []
    haystack = " ".join(haystack_parts)
    matched: list[str] = []
    for raw_term in avoidances:
        term = str(raw_term or "").strip()
        if not term:
            continue
        if _text_matches_term(haystack, term.casefold(), respect_negation=respect_negation) and term not in matched:
            matched.append(term)
    return matched


def _append_unique(target: list[str], terms: Iterable[str]) -> None:
    for term in terms:
        if term not in target:
            target.append(term)


def ingredient_matches_avoidances(
    ingredient: Ingredient,
    avoidances: Sequence[str],
) -> list[str]:
    if not avoidances:
        return []
    matched = match_avoidance_terms(
        [ingredient.name, ingredient.category],
        avoidances,
        respect_negation=False,
    )
    _append_unique(
        matched,
        match_avoidance_terms(
            [ingredient.notes],
            avoidances,
            respect_negation=True,
        ),
    )
    return matched


def recipe_matches_avoidances(
    recipe: Recipe,
    avoidances: Sequence[str],
    *,
    ingredient_lookup: Mapping[str, Ingredient] | None = None,
) -> list[str]:
    if not avoidances:
        return []
    strict_texts: list[str | None] = [recipe.title]
    free_texts: list[str | None] = [recipe.tips]
    matched: list[str] = []
    for item in recipe.ingredient_items or ():
        strict_texts.append(item.ingredient_name)
        free_texts.append(item.note)
        if item.ingredient_id and ingredient_lookup is not None:
            ing = ingredient_lookup.get(item.ingredient_id)
            if ing is not None:
                _append_unique(matched, ingredient_matches_avoidances(ing, avoidances))
    _append_unique(matched, match_avoidance_terms(strict_texts, avoidances, respect_negation=False))
    _append_unique(matched, match_avoidance_terms(free_texts, avoidances, respect_negation=True))
    return matched


def food_matches_avoidances(
    food: Food,
    avoidances: Sequence[str],
    *,
    ingredient_lookup: Mapping[str, Ingredient] | None = None,
) -> list[str]:
    if not avoidances:
        return []
    strict_texts: list[str | None] = [
        food.name,
        food.category,
        *(food.flavor_tags or ()),
        *(food.scene_tags or ()),
    ]
    free_texts: list[str | None] = [
        food.notes,
        food.routine_note,
    ]
    matched = match_avoidance_terms(strict_texts, avoidances, respect_negation=False)
    _append_unique(matched, match_avoidance_terms(free_texts, avoidances, respect_negation=True))
    if food.linked_ingredient_id and ingredient_lookup is not None:
        linked_ing = ingredient_lookup.get(food.linked_ingredient_id)
        if linked_ing is not None:
            _append_unique(matched, ingredient_matches_avoidances(linked_ing, avoidances))
    if food.recipe is not None:
        _append_unique(
            matched,
            recipe_matches_avoidances(
                food.recipe,
                avoidances,
                ingredient_lookup=ingredient_lookup,
            ),
        )
    return matched
