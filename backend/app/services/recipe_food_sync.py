from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.enums import FoodType, MealType
from app.core.utils import create_id
from app.models.domain import Food, MediaAsset, Recipe
from app.services.food_writes import merge_food_tags
from app.services.media import replace_media_assets


def _lock_food_by_id(db: Session, *, family_id: str, food_id: str) -> Food | None:
    return db.scalar(
        select(Food)
        .where(Food.id == food_id, Food.family_id == family_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )


def ensure_food_for_recipe(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    recipe: Recipe,
    recipe_media_ids: list[str] | None = None,
    sync_media: bool = False,
    allow_orphan_rebind: bool = True,
    previous_recipe_scene_tags: list[str] | None = None,
) -> tuple[Food, bool]:
    """Return the self-made Food linked to recipe, creating one when missing.

    Locking follows the global ``Recipe -> Food`` order and locks existing Food
    rows strictly by primary key (with ``populate_existing=True``) so concurrent
    inserts for distinct recipes never take gap locks on ``foods`` under MySQL
    ``REPEATABLE READ``, and preloaded session rows never carry stale versions.

    When ``allow_orphan_rebind`` is True (legacy default), an unlinked self-made
    Food with the same name may be adopted under a primary-key row lock without
    wiping its existing profile metadata. Completion holds inventory locks and
    must pass False so an unlocked orphan is never rebound under a race.
    """
    # Coordinate per-recipe Food creation/sync on the existing Recipe PK row
    # (record lock only; zero gap lock on foods).
    db.scalar(
        select(Recipe.id)
        .where(Recipe.id == recipe.id, Recipe.family_id == family_id)
        .with_for_update()
    )

    food: Food | None = None
    created = False
    adopted_orphan = False

    linked_food_id = db.scalar(
        select(Food.id).where(
            Food.family_id == family_id,
            Food.recipe_id == recipe.id,
            Food.type == FoodType.SELF_MADE.value,
        )
    )
    if linked_food_id is not None:
        candidate = _lock_food_by_id(db, family_id=family_id, food_id=linked_food_id)
        if (
            candidate is not None
            and candidate.recipe_id == recipe.id
            and candidate.type == FoodType.SELF_MADE.value
        ):
            food = candidate

    if food is None and allow_orphan_rebind:
        tried_orphan_ids: set[str] = set()
        while True:
            orphan_stmt = (
                select(Food.id)
                .where(
                    Food.family_id == family_id,
                    Food.recipe_id.is_(None),
                    Food.type == FoodType.SELF_MADE.value,
                    Food.name == recipe.title,
                )
                .order_by(Food.updated_at.desc(), Food.id.asc())
                .limit(1)
            )
            if tried_orphan_ids:
                orphan_stmt = orphan_stmt.where(Food.id.notin_(tried_orphan_ids))
            orphan_food_id = db.scalar(orphan_stmt)
            if orphan_food_id is None:
                break
            tried_orphan_ids.add(orphan_food_id)
            candidate = _lock_food_by_id(db, family_id=family_id, food_id=orphan_food_id)
            if (
                candidate is not None
                and candidate.recipe_id is None
                and candidate.type == FoodType.SELF_MADE.value
                and candidate.name == recipe.title
            ):
                food = candidate
                adopted_orphan = True
                break

    if food is None:
        new_food = Food(
            id=create_id("food"),
            family_id=family_id,
            type=FoodType.SELF_MADE.value,
            favorite=False,
            recipe_id=recipe.id,
            name=recipe.title,
            category="家常菜",
            source_name="家庭厨房",
            purchase_source="家庭厨房",
            flavor_tags=[],
            scene_tags=merge_food_tags(recipe.scene_tags),
            suitable_meal_types=[MealType.DINNER.value],
            scene="日常",
            notes=recipe.tips,
            routine_note="",
            created_by=user_id,
            updated_by=user_id,
        )
        try:
            with db.begin_nested():
                db.add(new_food)
                db.flush()
            food = new_food
            created = True
        except IntegrityError:
            # A competing transaction committed a Food for this recipe after our
            # REPEATABLE READ snapshot started. Now that the unique recipe_id
            # row exists, a locking read acquires a record lock and reloads it.
            food = db.scalar(
                select(Food)
                .where(
                    Food.family_id == family_id,
                    Food.recipe_id == recipe.id,
                    Food.type == FoodType.SELF_MADE.value,
                )
                .execution_options(populate_existing=True)
                .with_for_update()
            )
            if food is None:
                raise

    if not created:
        changed = False
        if food.recipe_id != recipe.id:
            food.recipe_id = recipe.id
            changed = True
        if food.name != recipe.title:
            food.name = recipe.title
            changed = True

        if adopted_orphan:
            if not food.category:
                food.category = "家常菜"
                changed = True
            if not food.source_name:
                food.source_name = "家庭厨房"
                changed = True
            if not food.purchase_source:
                food.purchase_source = "家庭厨房"
                changed = True
            next_scene_tags = merge_food_tags(recipe.scene_tags, food.scene_tags)
            if next_scene_tags != list(food.scene_tags or []):
                food.scene_tags = next_scene_tags
                changed = True
        else:
            current_scene_tags = list(food.scene_tags or [])
            new_recipe_tags = merge_food_tags(recipe.scene_tags)
            if previous_recipe_scene_tags is not None:
                prev_recipe_tags = merge_food_tags(previous_recipe_scene_tags)
                prev_recipe_tag_set = set(prev_recipe_tags)
                new_recipe_tag_set = set(new_recipe_tags)
                if prev_recipe_tag_set == new_recipe_tag_set:
                    next_scene_tags = current_scene_tags
                else:
                    removed_recipe_tags = prev_recipe_tag_set - new_recipe_tag_set
                    profile_tags = set(
                        merge_food_tags(
                            food.scene.split("、") if food.scene and food.scene != "日常" else [],
                            food.flavor_tags,
                        )
                    )
                    preserved_tags = [
                        tag
                        for tag in current_scene_tags
                        if tag not in removed_recipe_tags or tag in profile_tags
                    ]
                    next_scene_tags = merge_food_tags(preserved_tags, new_recipe_tags)
            else:
                next_scene_tags = merge_food_tags(current_scene_tags, new_recipe_tags)

            if next_scene_tags != current_scene_tags:
                food.scene_tags = next_scene_tags
                changed = True

        if changed:
            food.updated_by = user_id

    if sync_media:
        replace_media_assets(db, family_id=family_id, media_ids=[], entity_type="food", entity_id=food.id)
        if recipe_media_ids:
            recipe_media = list(db.scalars(select(MediaAsset).where(MediaAsset.family_id == family_id, MediaAsset.id.in_(recipe_media_ids))))
            for asset in recipe_media:
                db.add(
                    MediaAsset(
                        id=create_id("photo"),
                        family_id=asset.family_id,
                        name=asset.name,
                        url=asset.url,
                        file_path=asset.file_path,
                        source=asset.source,
                        alt=asset.alt,
                        generation_mode=asset.generation_mode,
                        reference_media_id=asset.reference_media_id,
                        style_key=asset.style_key,
                        prompt_version=asset.prompt_version,
                        variants=asset.variants,
                        entity_type="food",
                        entity_id=food.id,
                        created_by=user_id,
                    )
                )

    db.flush()
    return food, created
