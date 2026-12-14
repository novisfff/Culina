from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.domain import Food, MediaAsset
from app.services.media import active_media_asset_condition


def get_media_assets_for_family(db: Session, family_id: str) -> list[MediaAsset]:
    statement = select(MediaAsset).where(
        MediaAsset.family_id == family_id,
        active_media_asset_condition(),
    )
    return list(db.scalars(statement))


def get_media_assets_for_entities(
    db: Session,
    *,
    family_id: str,
    entity_type: str,
    entity_ids: list[str],
) -> list[MediaAsset]:
    ids = list(dict.fromkeys(entity_ids))
    if not ids:
        return []
    statement = select(MediaAsset).where(
        MediaAsset.family_id == family_id,
        MediaAsset.entity_type == entity_type,
        MediaAsset.entity_id.in_(ids),
    )
    return list(db.scalars(statement))


def get_media_assets_for_entity_types(
    db: Session,
    *,
    family_id: str,
    entity_types: Iterable[str],
    entity_ids: Iterable[str],
) -> list[MediaAsset]:
    types = list(dict.fromkeys(entity_type for entity_type in entity_types if entity_type))
    ids = list(dict.fromkeys(entity_id for entity_id in entity_ids if entity_id))
    if not types or not ids:
        return []
    statement = select(MediaAsset).where(
        MediaAsset.family_id == family_id,
        MediaAsset.entity_type.in_(types),
        MediaAsset.entity_id.in_(ids),
    )
    return list(db.scalars(statement))


def get_recipe_media_map(
    db: Session,
    *,
    family_id: str,
    recipe_ids: Iterable[str],
) -> dict[tuple[str, str], list[MediaAsset]]:
    """Return a media map covering both recipe covers (`recipe`) and step photos (`recipe_step`)."""
    return build_media_map(
        get_media_assets_for_entity_types(
            db,
            family_id=family_id,
            entity_types=("recipe", "recipe_step"),
            entity_ids=recipe_ids,
        )
    )


def build_media_map(assets: list[MediaAsset]) -> dict[tuple[str, str], list[MediaAsset]]:
    media_map: dict[tuple[str, str], list[MediaAsset]] = defaultdict(list)
    for asset in assets:
        if asset.entity_type and asset.entity_id:
            media_map[(asset.entity_type, asset.entity_id)].append(asset)
    return media_map


def populate_food_media_fallback(
    db: Session,
    *,
    family_id: str,
    media_map: dict[tuple[str, str], list[MediaAsset]],
    food_ids: Iterable[str],
    foods: Iterable[Food] | None = None,
) -> dict[tuple[str, str], list[MediaAsset]]:
    """Populate missing ``("food", food_id)`` entries from linked ``Food.recipe_id`` media.

    Direct food-owned ``MediaAsset`` rows always take precedence. Self-made foods synced
    from a recipe no longer store duplicated ``MediaAsset`` rows, so any food without its
    own media falls back to its linked recipe's authoritative media in a single batched
    query without mutating ORM objects.
    """

    unique_ids = list(dict.fromkeys(food_id for food_id in food_ids if food_id))
    missing_food_ids = [
        food_id for food_id in unique_ids if not media_map.get(("food", food_id))
    ]
    if not missing_food_ids:
        return media_map

    recipe_id_by_food_id: dict[str, str] = {}
    if foods is not None:
        missing_set = set(missing_food_ids)
        for food in foods:
            if food.id in missing_set and food.recipe_id:
                recipe_id_by_food_id[food.id] = food.recipe_id
    else:
        rows = db.execute(
            select(Food.id, Food.recipe_id).where(
                Food.family_id == family_id,
                Food.id.in_(missing_food_ids),
                Food.recipe_id.is_not(None),
            )
        ).all()
        recipe_id_by_food_id = {
            food_id: recipe_id
            for food_id, recipe_id in rows
            if recipe_id is not None
        }
    if not recipe_id_by_food_id:
        return media_map

    missing_recipe_ids = [
        recipe_id
        for recipe_id in dict.fromkeys(recipe_id_by_food_id.values())
        if not media_map.get(("recipe", recipe_id))
    ]
    recipe_media_map: dict[tuple[str, str], list[MediaAsset]] = (
        build_media_map(
            get_media_assets_for_entities(
                db,
                family_id=family_id,
                entity_type="recipe",
                entity_ids=missing_recipe_ids,
            )
        )
        if missing_recipe_ids
        else {}
    )
    for food_id, recipe_id in recipe_id_by_food_id.items():
        recipe_assets = media_map.get(("recipe", recipe_id)) or recipe_media_map.get(
            ("recipe", recipe_id)
        )
        if recipe_assets:
            media_map[("food", food_id)] = list(recipe_assets)
    return media_map


def get_food_media_map(
    db: Session,
    *,
    family_id: str,
    food_ids: Iterable[str],
    foods: Iterable[Food] | None = None,
) -> dict[tuple[str, str], list[MediaAsset]]:
    """Return a media map for foods with centralized ``food -> recipe`` fallback."""

    unique_ids = list(dict.fromkeys(food_id for food_id in food_ids if food_id))
    if not unique_ids:
        return {}
    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type="food",
            entity_ids=unique_ids,
        )
    )
    return populate_food_media_fallback(
        db,
        family_id=family_id,
        media_map=media_map,
        food_ids=unique_ids,
        foods=foods,
    )


def get_meal_log_food_media_map(
    db: Session,
    *,
    family_id: str,
    meal_logs: Iterable[object],
) -> dict[tuple[str, str], list[MediaAsset]]:
    """Build a food cover media map (with recipe fallback) for all entries in meal_logs."""
    food_ids: list[str] = []
    foods_by_id: dict[str, Food] = {}
    for meal_log in meal_logs:
        for entry in getattr(meal_log, "food_entries", None) or ():
            food_id = getattr(entry, "food_id", None)
            if food_id:
                food_ids.append(food_id)
                food = getattr(entry, "food", None)
                if isinstance(food, Food):
                    foods_by_id[food_id] = food
    if not food_ids:
        return {}
    return get_food_media_map(
        db,
        family_id=family_id,
        food_ids=food_ids,
        foods=list(foods_by_id.values()) or None,
    )
