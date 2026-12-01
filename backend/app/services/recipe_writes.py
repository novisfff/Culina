from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.ai.images.jobs import attach_image_generation_job_to_entity
from app.core.enums import ActivityAction
from app.core.utils import create_id
from app.models.domain import Food, Recipe, RecipeIngredient, RecipeStep
from app.schemas.recipes import CreateRecipeRequest, UpdateRecipeRequest
from app.services.activity import log_activity
from app.services.food_plan_writes import enqueue_meal_plan_reindex_for_food
from app.services.media import bind_media_assets, replace_media_assets
from app.services.recipe_food_sync import ensure_food_for_recipe
from app.services.recipe_ingredient_refs import normalize_recipe_ingredient_items
from app.services.search.jobs import enqueue_search_index_job

RecipeWriteSource = Literal["rest", "ai"]


class UpdatedAtValidator(Protocol):
    def __call__(self, *, actual: datetime | None, expected: str, label: str) -> None: ...


class RecipeNotFoundError(LookupError):
    """Raised when a Recipe does not exist or belongs to another family."""


class RecipeMediaJobNotFoundError(ValueError):
    """Raised when pending_image_job_id does not exist or cannot attach to the recipe."""


@dataclass(frozen=True, slots=True)
class RecipeWriteResult:
    recipe: Recipe
    synced_food: Food
    synced_food_created: bool
    normalized_ingredients: tuple[dict[str, Any], ...] = ()


def _normalize_scene_tags(tags: list[str]) -> list[str]:
    return list(dict.fromkeys(tag.strip() for tag in tags if tag.strip()))


def _write_recipe_children(
    db: Session,
    *,
    recipe: Recipe,
    normalized_ingredients: list[dict],
    payload: CreateRecipeRequest | UpdateRecipeRequest,
    clear_existing: bool,
) -> None:
    if clear_existing:
        recipe.ingredient_items.clear()
        recipe.steps.clear()
        db.flush()

    for index, item in enumerate(normalized_ingredients):
        db.add(
            RecipeIngredient(
                id=create_id("recipe-ingredient"),
                recipe_id=recipe.id,
                ingredient_id=item["ingredient_id"],
                ingredient_name=item["ingredient_name"],
                quantity=Decimal(str(item["quantity"])),
                unit=item["unit"],
                note=item["note"],
                sort_order=index,
            )
        )

    for index, step in enumerate([value for value in payload.steps if value.text.strip()]):
        db.add(
            RecipeStep(
                id=create_id("step"),
                recipe_id=recipe.id,
                title=step.title.strip() or None,
                text=step.text.strip(),
                icon=step.icon.strip() or "pan",
                summary=step.summary.strip(),
                estimated_minutes=(
                    step.estimated_minutes
                    if step.estimated_minutes and step.estimated_minutes > 0
                    else None
                ),
                tip=step.tip.strip(),
                key_points=[item.strip() for item in step.key_points if item.strip()],
                sort_order=index,
            )
        )


def _reload_recipe_for_output(db: Session, *, family_id: str, recipe_id: str) -> Recipe:
    refreshed = db.scalar(
        select(Recipe)
        .where(Recipe.family_id == family_id, Recipe.id == recipe_id)
        .options(
            selectinload(Recipe.ingredient_items),
            selectinload(Recipe.steps),
            selectinload(Recipe.cook_logs),
        )
        .execution_options(populate_existing=True)
    )
    assert refreshed is not None
    return refreshed


def create_recipe(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: CreateRecipeRequest,
    source: RecipeWriteSource = "rest",
) -> RecipeWriteResult:
    """Create a Recipe, its children, synced Food, media/image bindings, activity, and search jobs.

    Never commits; caller owns the surrounding transaction boundary.
    """
    normalized_ingredients = normalize_recipe_ingredient_items(
        db,
        family_id=family_id,
        items=payload.ingredient_items,
    )
    recipe = Recipe(
        id=create_id("recipe"),
        family_id=family_id,
        title=payload.title,
        servings=payload.servings,
        prep_minutes=payload.prep_minutes,
        difficulty=payload.difficulty,
        tips=payload.tips,
        scene_tags=_normalize_scene_tags(payload.scene_tags),
        created_by=user_id,
        updated_by=user_id,
    )
    db.add(recipe)
    db.flush()
    _write_recipe_children(
        db,
        recipe=recipe,
        normalized_ingredients=normalized_ingredients,
        payload=payload,
        clear_existing=False,
    )

    bind_media_assets(
        db,
        family_id=family_id,
        media_ids=payload.media_ids,
        entity_type="recipe",
        entity_id=recipe.id,
    )
    synced_food, synced_food_created = ensure_food_for_recipe(
        db,
        family_id=family_id,
        user_id=user_id,
        recipe=recipe,
        recipe_media_ids=payload.media_ids,
        sync_media=True,
    )
    if payload.pending_image_job_id:
        try:
            attach_image_generation_job_to_entity(
                db,
                family_id=family_id,
                job_id=payload.pending_image_job_id,
                entity_type="recipe",
                entity_id=recipe.id,
            )
        except ValueError as exc:
            raise RecipeMediaJobNotFoundError(str(exc)) from exc

    if source == "ai":
        recipe_summary = f"AI 创建菜谱 {recipe.title}"
        food_summary = f"AI {'自动创建' if synced_food_created else '关联'}家常菜 {synced_food.name}"
    else:
        recipe_summary = f"新增菜谱 {recipe.title}"
        food_summary = f"{'自动创建' if synced_food_created else '关联'}家常菜 {synced_food.name}"

    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.CREATE,
        entity_type="Recipe",
        entity_id=recipe.id,
        summary=recipe_summary,
    )
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.CREATE if synced_food_created else ActivityAction.UPDATE,
        entity_type="Food",
        entity_id=synced_food.id,
        summary=food_summary,
    )
    db.flush()
    enqueue_search_index_job(
        db,
        family_id=family_id,
        user_id=user_id,
        entity_type="recipe",
        entity_id=recipe.id,
        target_name=recipe.title,
    )
    enqueue_search_index_job(
        db,
        family_id=family_id,
        user_id=user_id,
        entity_type="food",
        entity_id=synced_food.id,
        target_name=synced_food.name,
    )
    reloaded = _reload_recipe_for_output(db, family_id=family_id, recipe_id=recipe.id)
    return RecipeWriteResult(
        recipe=reloaded,
        synced_food=synced_food,
        synced_food_created=synced_food_created,
        normalized_ingredients=tuple(normalized_ingredients),
    )


def update_recipe(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    recipe_id: str,
    payload: UpdateRecipeRequest,
    source: RecipeWriteSource = "rest",
    base_updated_at: str | None = None,
    assert_updated_at_matches: UpdatedAtValidator | None = None,
) -> RecipeWriteResult:
    """Lock Recipe FOR UPDATE (Recipe -> Food order), update fields/children/media/food, and reindex.

    Never commits; caller owns the surrounding transaction boundary.
    """
    recipe = db.scalar(
        select(Recipe)
        .where(Recipe.family_id == family_id, Recipe.id == recipe_id)
        .options(
            selectinload(Recipe.ingredient_items),
            selectinload(Recipe.steps),
            selectinload(Recipe.foods),
            selectinload(Recipe.cook_logs),
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if recipe is None:
        raise RecipeNotFoundError("菜谱不存在或已被删除")
    if assert_updated_at_matches is not None:
        assert_updated_at_matches(
            actual=recipe.updated_at,
            expected=str(base_updated_at),
            label=f"菜谱 {recipe.title}",
        )

    # Validate ingredient references before clearing existing children.
    normalized_ingredients = normalize_recipe_ingredient_items(
        db,
        family_id=family_id,
        items=payload.ingredient_items,
    )

    previous_title = recipe.title
    previous_recipe_scene_tags = list(recipe.scene_tags or [])
    recipe.title = payload.title
    recipe.servings = payload.servings
    recipe.prep_minutes = payload.prep_minutes
    recipe.difficulty = payload.difficulty
    recipe.tips = payload.tips
    recipe.scene_tags = _normalize_scene_tags(payload.scene_tags)
    recipe.updated_by = user_id

    _write_recipe_children(
        db,
        recipe=recipe,
        normalized_ingredients=normalized_ingredients,
        payload=payload,
        clear_existing=True,
    )
    replace_media_assets(
        db,
        family_id=family_id,
        media_ids=payload.media_ids,
        entity_type="recipe",
        entity_id=recipe.id,
    )
    synced_food, synced_food_created = ensure_food_for_recipe(
        db,
        family_id=family_id,
        user_id=user_id,
        recipe=recipe,
        recipe_media_ids=payload.media_ids,
        sync_media=True,
        previous_recipe_scene_tags=previous_recipe_scene_tags,
    )
    if payload.pending_image_job_id:
        try:
            attach_image_generation_job_to_entity(
                db,
                family_id=family_id,
                job_id=payload.pending_image_job_id,
                entity_type="recipe",
                entity_id=recipe.id,
            )
        except ValueError as exc:
            raise RecipeMediaJobNotFoundError(str(exc)) from exc

    if source == "ai":
        recipe_summary = f"AI 更新菜谱 {recipe.title}"
        food_summary = f"{'AI 补建' if synced_food_created else 'AI 同步更新'}家常菜 {synced_food.name}"
    else:
        recipe_summary = f"更新菜谱 {recipe.title}"
        food_summary = f"{'补建' if synced_food_created else '同步更新'}家常菜 {synced_food.name}"

    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="Recipe",
        entity_id=recipe.id,
        summary=recipe_summary,
    )
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.CREATE if synced_food_created else ActivityAction.UPDATE,
        entity_type="Food",
        entity_id=synced_food.id,
        summary=food_summary,
    )
    db.flush()
    enqueue_search_index_job(
        db,
        family_id=family_id,
        user_id=user_id,
        entity_type="recipe",
        entity_id=recipe.id,
        target_name=recipe.title,
    )
    enqueue_search_index_job(
        db,
        family_id=family_id,
        user_id=user_id,
        entity_type="food",
        entity_id=synced_food.id,
        target_name=synced_food.name,
    )
    if recipe.title != previous_title:
        enqueue_meal_plan_reindex_for_food(
            db,
            family_id=family_id,
            user_id=user_id,
            food_id=synced_food.id,
            target_name=synced_food.name,
        )
    reloaded = _reload_recipe_for_output(db, family_id=family_id, recipe_id=recipe.id)
    return RecipeWriteResult(
        recipe=reloaded,
        synced_food=synced_food,
        synced_food_created=synced_food_created,
    )
