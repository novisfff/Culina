from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import math
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload

from app.core.enums import ActivityAction
from app.core.utils import create_id, utcnow
from app.models.domain import AIImageGenerationJob, Food, MediaAsset, Recipe, RecipeIngredient, RecipeStep
from app.schemas.recipes import CreateRecipeRequest, UpdateRecipeRequest
from app.services.activity import log_activity
from app.services.food_plan_writes import enqueue_meal_plan_reindex_for_food
from app.services.inventory_operation_locking import probe_committed_mysql_ids
from app.services.media import bind_media_assets, replace_media_assets, validate_media_assets_for_binding
from app.services.recipe_food_sync import ensure_food_for_recipe
from app.services.recipe_ingredient_refs import normalize_recipe_ingredient_items
from app.services.recipe_versions import RecipeConflictError, bump_recipe_collection, require_expected_recipe_version
from app.services.search.jobs import enqueue_search_index_job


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


def _attach_recipe_image_job(
    db: Session,
    *,
    family_id: str,
    job_id: str,
    recipe_id: str,
    bump_parent: bool = False,
    locked_recipe: Recipe | None = None,
) -> None:
    # Local import breaks the services -> ai.images -> ai -> ai_operations -> services cycle.
    from app.ai.images.jobs import attach_image_generation_job_to_entity

    try:
        attach_image_generation_job_to_entity(
            db,
            family_id=family_id,
            job_id=job_id,
            entity_type="recipe",
            entity_id=recipe_id,
            bump_parent=bump_parent,
            locked_target=locked_recipe,
        )
    except ValueError as exc:
        raise RecipeMediaJobNotFoundError(str(exc)) from exc


def _resolve_recipe_summary(
    activity_summary: str | Callable[[Recipe], str] | None,
    recipe: Recipe,
    default: str,
) -> str:
    if activity_summary is None:
        return default
    return activity_summary(recipe) if callable(activity_summary) else activity_summary


def _resolve_food_summary(
    activity_summary: str | Callable[[Food, bool], str] | None,
    food: Food,
    created: bool,
    default: str,
) -> str:
    if activity_summary is None:
        return default
    return activity_summary(food, created) if callable(activity_summary) else activity_summary


def _next_updated_at(previous: datetime | None) -> datetime:
    now = utcnow()
    if previous is None:
        return now
    current = previous if previous.tzinfo is not None else previous.replace(tzinfo=timezone.utc)
    if now <= current:
        return current + timedelta(microseconds=1)
    return now


def _delete_recipe_children_by_pk(
    db: Session,
    model: type[RecipeIngredient] | type[RecipeStep],
    *,
    recipe_id: str,
) -> None:
    """Delete child rows by PK under a held parent Recipe FOR UPDATE lock.

    Probes committed MySQL IDs so an already-open REPEATABLE READ snapshot cannot
    miss recently committed child rows, while deleting strictly by PRIMARY KEY
    avoids non-unique recipe_id secondary-index gap locks across concurrent recipes.
    """
    id_stmt = select(model.id).where(model.recipe_id == recipe_id)
    probed, probed_ids = probe_committed_mysql_ids(db, id_stmt)
    if probed:
        candidate_ids = sorted(
            {
                *(str(child_id) for child_id in db.scalars(id_stmt) if child_id),
                *probed_ids,
            }
        )
        if candidate_ids:
            db.execute(delete(model).where(model.id.in_(candidate_ids)))
    else:
        db.execute(delete(model).where(model.recipe_id == recipe_id))


def normalize_step_ingredients(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw in items:
        if isinstance(raw, dict):
            raw_name = raw.get("ingredient_name")
            raw_qty = raw.get("quantity")
            raw_unit = raw.get("unit")
            raw_note = raw.get("note")
        else:
            raw_name = getattr(raw, "ingredient_name", None)
            raw_qty = getattr(raw, "quantity", None)
            raw_unit = getattr(raw, "unit", "")
            raw_note = getattr(raw, "note", "")
        name = str(raw_name or "").strip()[:120]
        if not name:
            continue
        unit = str(raw_unit or "").strip()[:32]
        note = str(raw_note or "").strip()[:120]
        dedupe_key = (name.lower(), note.lower())
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        quantity: float | None = None
        if raw_qty is not None and not isinstance(raw_qty, bool):
            try:
                parsed = float(raw_qty)
            except (TypeError, ValueError):
                parsed = 0.0
            if math.isfinite(parsed) and parsed > 0:
                rounded = round(parsed, 4)
                if rounded > 0:
                    quantity = rounded
        normalized.append(
            {
                "ingredient_name": name,
                "quantity": quantity,
                "unit": unit,
                "note": note,
            }
        )
        if len(normalized) >= 24:
            break
    return normalized


_normalize_step_ingredients = normalize_step_ingredients

MAX_STEP_IMAGES = 3
MAX_STEP_IMAGE_CAPTION_LENGTH = 80


def normalize_step_images(items: Any) -> list[dict[str, str]]:
    if not isinstance(items, list):
        return []
    normalized: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for raw in items:
        if isinstance(raw, dict):
            raw_media_id = raw.get("media_id") if "media_id" in raw else raw.get("mediaId")
            raw_caption = raw.get("caption")
        else:
            raw_media_id = getattr(raw, "media_id", None)
            raw_caption = getattr(raw, "caption", "")
        media_id = str(raw_media_id or "").strip()[:64]
        if not media_id or media_id in seen_ids:
            continue
        seen_ids.add(media_id)
        caption = str(raw_caption or "").strip()[:MAX_STEP_IMAGE_CAPTION_LENGTH]
        normalized.append({"media_id": media_id, "caption": caption})
        if len(normalized) >= MAX_STEP_IMAGES:
            break
    return normalized


def collect_recipe_step_media_ids(steps: Any) -> list[str]:
    if not isinstance(steps, list):
        return []
    media_ids: list[str] = []
    seen: set[str] = set()
    for step in steps:
        raw_text = step.get("text") if isinstance(step, dict) else getattr(step, "text", "")
        if not str(raw_text or "").strip():
            continue
        raw_images = (
            step.get("step_images") if isinstance(step, dict) else getattr(step, "step_images", None)
        )
        for entry in normalize_step_images(raw_images):
            media_id = entry["media_id"]
            if media_id not in seen:
                seen.add(media_id)
                media_ids.append(media_id)
    return media_ids


def _sync_recipe_media_assets(
    db: Session,
    *,
    family_id: str,
    recipe_id: str,
    cover_media_ids: list[str],
    step_media_ids: list[str],
    replace: bool,
) -> None:
    cover_ids = list(dict.fromkeys(str(media_id).strip() for media_id in cover_media_ids if str(media_id).strip()))
    cover_id_set = set(cover_ids)
    step_only_ids = [
        media_id
        for media_id in dict.fromkeys(str(mid).strip() for mid in step_media_ids if str(mid).strip())
        if media_id not in cover_id_set
    ]
    # Validate and lock all incoming cover + step assets in deterministic ID order
    # before mutating any existing bindings so a bad/cross-family step media ID fails
    # atomically with 404 without detaching valid existing cover media.
    validate_media_assets_for_binding(
        db,
        family_id=family_id,
        media_ids=[*cover_ids, *step_only_ids],
    )
    if replace:
        replace_media_assets(
            db,
            family_id=family_id,
            media_ids=cover_ids,
            entity_type="recipe",
            entity_id=recipe_id,
        )
        # Flush cover detach/rebind before updating recipe_step bindings so assets
        # moving between cover and step roles see accurate in-transaction state.
        db.flush()
        replace_media_assets(
            db,
            family_id=family_id,
            media_ids=step_only_ids,
            entity_type="recipe_step",
            entity_id=recipe_id,
        )
    else:
        bind_media_assets(
            db,
            family_id=family_id,
            media_ids=cover_ids,
            entity_type="recipe",
            entity_id=recipe_id,
        )
        if cover_ids:
            # Flush cover bindings so ensure_food_for_recipe sees live recipe cover state.
            db.flush()
        bind_media_assets(
            db,
            family_id=family_id,
            media_ids=step_only_ids,
            entity_type="recipe_step",
            entity_id=recipe_id,
        )


def _write_recipe_children(
    db: Session,
    *,
    recipe: Recipe,
    normalized_ingredients: list[dict[str, Any]],
    payload: CreateRecipeRequest | UpdateRecipeRequest,
    clear_existing: bool,
) -> None:
    if clear_existing:
        _delete_recipe_children_by_pk(db, RecipeIngredient, recipe_id=recipe.id)
        _delete_recipe_children_by_pk(db, RecipeStep, recipe_id=recipe.id)
        db.expire(recipe, ["ingredient_items", "steps"])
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
                step_ingredients=_normalize_step_ingredients(getattr(step, "step_ingredients", None)),
                step_images=normalize_step_images(getattr(step, "step_images", None)),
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
    activity_summary: str | Callable[[Recipe], str] | None = None,
    synced_food_activity_summary: str | Callable[[Food, bool], str] | None = None,
) -> RecipeWriteResult:
    """Create a Recipe, its children, synced Food, media/image bindings, activity, and search jobs.

    Never commits; caller owns the surrounding transaction boundary.
    """
    if payload.pending_image_job_id:
        # Acquire AIImageGenerationJob lock before Recipe/Food/MediaAsset locks to
        # preserve global AIImageGenerationJob -> Recipe -> Food -> MediaAsset order.
        db.scalar(
            select(AIImageGenerationJob.id)
            .where(
                AIImageGenerationJob.family_id == family_id,
                AIImageGenerationJob.id == payload.pending_image_job_id,
            )
            .with_for_update()
        )
    normalized_ingredients = normalize_recipe_ingredient_items(
        db,
        family_id=family_id,
        items=payload.ingredient_items,
        lock_ingredients=True,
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

    _sync_recipe_media_assets(
        db,
        family_id=family_id,
        recipe_id=recipe.id,
        cover_media_ids=payload.media_ids,
        step_media_ids=collect_recipe_step_media_ids(payload.steps),
        replace=False,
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
        # Flush bound media assets before late-bind inspection under autoflush=False.
        # Keep bump_parent=False so a newly created recipe stays at row_version=1.
        db.flush()
        _attach_recipe_image_job(
            db,
            family_id=family_id,
            job_id=payload.pending_image_job_id,
            recipe_id=recipe.id,
            bump_parent=False,
            locked_recipe=recipe,
        )

    recipe_summary = _resolve_recipe_summary(activity_summary, recipe, f"新增菜谱 {recipe.title}")
    default_food_summary = (
        f"{'自动创建' if synced_food_created else '关联'}家常菜 {synced_food.name}"
    )
    food_summary = _resolve_food_summary(
        synced_food_activity_summary,
        synced_food,
        synced_food_created,
        default_food_summary,
    )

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
    payload: CreateRecipeRequest | UpdateRecipeRequest,
    expected_row_version: int | None = None,
    before_update_check: Callable[[Recipe], None] | None = None,
    activity_summary: str | Callable[[Recipe], str] | None = None,
    synced_food_activity_summary: str | Callable[[Food, bool], str] | None = None,
) -> RecipeWriteResult:
    """Lock AIImageGenerationJob (if any) -> Recipe -> Food, update fields/children/media/food, and reindex.

    Never commits; caller owns the surrounding transaction boundary.
    """
    if payload.pending_image_job_id:
        # Acquire AIImageGenerationJob lock before Recipe FOR UPDATE to preserve the
        # global AIImageGenerationJob -> Recipe -> Food -> MediaAsset lock order.
        db.scalar(
            select(AIImageGenerationJob.id)
            .where(
                AIImageGenerationJob.family_id == family_id,
                AIImageGenerationJob.id == payload.pending_image_job_id,
            )
            .with_for_update()
        )
    recipe = db.scalar(
        select(Recipe)
        .where(Recipe.family_id == family_id, Recipe.id == recipe_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if recipe is None:
        raise RecipeNotFoundError("菜谱不存在或已被删除")
    if recipe.archived_at is not None:
        raise RecipeConflictError(
            f"菜谱“{recipe.title}”已归档，请先恢复后再编辑",
            code="recipe_archived",
            recipe_id=recipe.id,
        )
    resolved_expected_version = (
        expected_row_version
        if expected_row_version is not None
        else (payload.expected_row_version if isinstance(payload, UpdateRecipeRequest) else None)
    )
    if resolved_expected_version is not None:
        require_expected_recipe_version(recipe, resolved_expected_version)
    if before_update_check is not None:
        before_update_check(recipe)

    # Validate ingredient references before deleting existing children.
    existing_ingredient_ids = {
        item.ingredient_id
        for item in recipe.ingredient_items
        if item.ingredient_id
    }
    normalized_ingredients = normalize_recipe_ingredient_items(
        db,
        family_id=family_id,
        items=payload.ingredient_items,
        allowed_archived_ingredient_ids=existing_ingredient_ids,
        lock_ingredients=True,
    )

    previous_title = recipe.title
    previous_recipe_scene_tags = list(recipe.scene_tags or [])
    initial_row_version = int(recipe.row_version)
    recipe.title = payload.title
    recipe.servings = payload.servings
    recipe.prep_minutes = payload.prep_minutes
    recipe.difficulty = payload.difficulty
    recipe.tips = payload.tips
    recipe.scene_tags = _normalize_scene_tags(payload.scene_tags)
    recipe.updated_by = user_id
    # Advance updated_at explicitly so child-only or media-only edits always invalidate stale tokens.
    recipe.updated_at = _next_updated_at(recipe.updated_at)

    _write_recipe_children(
        db,
        recipe=recipe,
        normalized_ingredients=normalized_ingredients,
        payload=payload,
        clear_existing=True,
    )
    previous_recipe_file_paths = {
        path
        for path in db.scalars(
            select(MediaAsset.file_path).where(
                MediaAsset.family_id == family_id,
                MediaAsset.entity_type == "recipe",
                MediaAsset.entity_id == recipe.id,
            )
        )
        if path
    }
    _sync_recipe_media_assets(
        db,
        family_id=family_id,
        recipe_id=recipe.id,
        cover_media_ids=payload.media_ids,
        step_media_ids=collect_recipe_step_media_ids(payload.steps),
        replace=True,
    )
    synced_food, synced_food_created = ensure_food_for_recipe(
        db,
        family_id=family_id,
        user_id=user_id,
        recipe=recipe,
        recipe_media_ids=payload.media_ids,
        sync_media=True,
        previous_recipe_scene_tags=previous_recipe_scene_tags,
        previous_recipe_file_paths=previous_recipe_file_paths,
    )
    if payload.pending_image_job_id:
        # Flush detached media assets before late-bind inspection under autoflush=False.
        # Outer writer owns the single logical row_version bump.
        db.flush()
        _attach_recipe_image_job(
            db,
            family_id=family_id,
            job_id=payload.pending_image_job_id,
            recipe_id=recipe.id,
            bump_parent=False,
            locked_recipe=recipe,
        )

    if int(recipe.row_version) == initial_row_version and not db.is_modified(recipe, include_collections=False):
        bump_recipe_collection(recipe, user_id=user_id)

    recipe_summary = _resolve_recipe_summary(activity_summary, recipe, f"更新菜谱 {recipe.title}")
    default_food_summary = (
        f"{'补建' if synced_food_created else '同步更新'}家常菜 {synced_food.name}"
    )
    food_summary = _resolve_food_summary(
        synced_food_activity_summary,
        synced_food,
        synced_food_created,
        default_food_summary,
    )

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
        normalized_ingredients=tuple(normalized_ingredients),
    )
