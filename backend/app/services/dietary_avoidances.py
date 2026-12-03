from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import MembershipStatus
from app.models.domain import Family, Food, Ingredient, Membership, Recipe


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


def match_avoidance_terms(
    texts: Iterable[str | None],
    avoidances: Sequence[str],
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
        if term.casefold() in haystack and term not in matched:
            matched.append(term)
    return matched


def ingredient_matches_avoidances(
    ingredient: Ingredient,
    avoidances: Sequence[str],
) -> list[str]:
    if not avoidances:
        return []
    return match_avoidance_terms(
        [ingredient.name, ingredient.category, ingredient.notes],
        avoidances,
    )


def recipe_matches_avoidances(
    recipe: Recipe,
    avoidances: Sequence[str],
    *,
    ingredient_lookup: Mapping[str, Ingredient] | None = None,
) -> list[str]:
    if not avoidances:
        return []
    texts: list[str | None] = [recipe.title, recipe.tips]
    for item in recipe.ingredient_items or ():
        texts.append(item.ingredient_name)
        texts.append(item.note)
        if item.ingredient_id and ingredient_lookup is not None:
            ing = ingredient_lookup.get(item.ingredient_id)
            if ing is not None:
                texts.append(ing.name)
                texts.append(ing.category)
    return match_avoidance_terms(texts, avoidances)


def food_matches_avoidances(
    food: Food,
    avoidances: Sequence[str],
    *,
    ingredient_lookup: Mapping[str, Ingredient] | None = None,
) -> list[str]:
    if not avoidances:
        return []
    texts: list[str | None] = [
        food.name,
        food.category,
        food.notes,
        food.routine_note,
        *(food.flavor_tags or ()),
        *(food.scene_tags or ()),
    ]
    if food.linked_ingredient_id and ingredient_lookup is not None:
        linked_ing = ingredient_lookup.get(food.linked_ingredient_id)
        if linked_ing is not None:
            texts.append(linked_ing.name)
            texts.append(linked_ing.category)
    matched = match_avoidance_terms(texts, avoidances)
    if food.recipe is not None:
        for term in recipe_matches_avoidances(
            food.recipe,
            avoidances,
            ingredient_lookup=ingredient_lookup,
        ):
            if term not in matched:
                matched.append(term)
    return matched
