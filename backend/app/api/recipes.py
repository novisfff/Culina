from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import NoReturn

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.exc import StaleDataError
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.deps import get_current_auth
from app.core.enums import Difficulty, MealType
from app.core.utils import utcnow
from app.db.session import get_db
from app.db.transactions import commit_session
from app.models.domain import AIOperation, Recipe, RecipeCookLog
from app.services.ai_revert.coordinator import AIRevertCoordinator
from app.services.ai_revert.errors import AIRevertError
from app.services.inventory_expiry_actions import STALE_INVENTORY_DETAIL
from app.repos.media import build_media_map, get_media_assets_for_entities
from app.schemas.recipes import (
    CookRecipePreviewRequest,
    CookRecipePreviewResponse,
    CookRecipeRequest,
    CookRecipeResponse,
    CreateRecipeRequest,
    RecipeArchiveRequest,
    RecipeAvailabilityOut,
    RecipeDiscoveryOut,
    RecipeOut,
    RecipeStatsOut,
    RevertRecipeCookLogResponse,
    UpdateRecipeRequest,
)
from app.services.clock import today_for_family
from app.services.food_plan_locking import FoodPlanConflict, food_plan_conflict_detail
from app.services.ingredient_units import UnitConversionError
from app.services.inventory_usage import build_cook_inventory_plan, recipe_availability_rank, recipe_availability_summary, serialize_cook_preview_item
from app.services.meal_log_references import MealLogReferenceError, meal_log_reference_error_detail
from app.services.meal_log_versions import MealLogConflictError, build_meal_log_conflict_detail
from app.services.recipe_cook_completion import (
    CompletionConflict,
    RecipeCookCompletionCommand,
    complete_recipe_cook,
)
from app.services.recipe_cook_revert import (
    RECIPE_COOK_EXPIRED_CODE,
    RECIPE_COOK_FORBIDDEN_CODE,
    RECIPE_COOK_INVENTORY_CHANGED_CODE,
    RECIPE_COOK_NOT_REVERTIBLE_CODE,
    RECIPE_COOK_PLAN_CHANGED_CODE,
    RECIPE_COOK_RETRYABLE_CONFLICT_CODE,
    RECIPE_COOK_TARGET_CHANGED_CODE,
    RecipeCookRevertError,
    RecipeCookRevertNotFoundError,
    RecipeCookRevertPermissionError,
    revert_recipe_cook_log,
)
from app.schemas.deletion import FoodRecipeDeletionCheckOut
from app.services.entity_deletion import EntityDeletionNotFoundError, check_recipe_deletion
from app.services.recipe_deletion import RecipeHasHistoryError, delete_recipe_with_guard, recipe_has_history_detail
from app.services.recipe_ingredient_refs import RecipeIngredientReferenceError, recipe_ingredient_reference_error_detail
from app.services.recipe_versions import (
    RECIPE_STALE_CODE,
    RECIPE_STALE_MESSAGE,
    RECIPE_STALE_RECOVERY_HINT,
    RecipeConflictError,
    recipe_conflict_detail,
)
from app.services.recipe_writes import (
    RecipeMediaJobNotFoundError,
    RecipeNotFoundError,
    create_recipe as create_recipe_record,
    update_recipe as update_recipe_record,
)
from app.services.search.hybrid import hybrid_search
from app.services.recipe_recommendations import build_availability_map, build_recipe_discovery, build_recipe_stats, load_recipes_for_family
from app.services.serializers import serialize_recipe
from app.services.soft_archive import (
    SoftArchiveConflictError,
    SoftArchiveNotFoundError,
    archive_recipe as archive_recipe_record,
    restore_recipe as restore_recipe_record,
    soft_archive_conflict_detail,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["recipes"])


def _load_recipe(db: Session, *, family_id: str, recipe_id: str, for_update: bool = False) -> Recipe:
    statement = (
        select(Recipe)
        .where(Recipe.family_id == family_id, Recipe.id == recipe_id)
        .options(selectinload(Recipe.ingredient_items), selectinload(Recipe.steps), selectinload(Recipe.foods), selectinload(Recipe.cook_logs))
    )
    if for_update:
        statement = statement.execution_options(populate_existing=True).with_for_update()
    recipe = db.scalar(statement)
    if recipe is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipe not found")
    return recipe


def _safe_recipe_availability(db: Session, *, family_id: str, recipe: Recipe) -> dict | None:
    if getattr(recipe, "archived_at", None) is not None:
        return None
    try:
        return recipe_availability_summary(
            db,
            family_id=family_id,
            recipe=recipe,
            today=today_for_family(family_id),
        )
    except UnitConversionError:
        logger.warning(
            "Skipping availability summary for recipe %s in family %s due to unit conversion error",
            recipe.id,
            family_id,
        )
        return None


def _serialize_discovery_section(
    recipes: list[Recipe],
    media_map: dict[tuple[str, str], list[object]],
    *,
    availability_by_recipe_id: dict[str, dict] | None = None,
    user_id: str | None = None,
    user_role: object | None = None,
    now: object | None = None,
) -> dict:
    return {
        "recipe_ids": [recipe.id for recipe in recipes],
        "recipes": [
            serialize_recipe(
                recipe,
                media_map,
                user_id=user_id,
                user_role=user_role,
                now=now,  # type: ignore[arg-type]
                availability=availability_by_recipe_id.get(recipe.id) if availability_by_recipe_id else None,
            )
            for recipe in recipes
        ],
    }


def _recipe_matches_query(recipe: Recipe, query: str) -> bool:
    if not query:
        return True
    haystack_parts = [
        recipe.title,
        recipe.tips,
        *(recipe.scene_tags or []),
        *(item.ingredient_name for item in recipe.ingredient_items),
        *(item.note for item in recipe.ingredient_items),
        *(step.title or "" for step in recipe.steps),
        *(step.summary for step in recipe.steps),
        *(step.text for step in recipe.steps),
        *(step.tip for step in recipe.steps),
        *(point for step in recipe.steps for point in (step.key_points or [])),
    ]
    return query in " ".join(part.lower() for part in haystack_parts if part).strip()


@router.get("/api/recipes", response_model=list[RecipeOut])
def list_recipes(
    q: str | None = Query(default=None),
    scene: str | None = Query(default=None),
    difficulty: Difficulty | None = Query(default=None),
    sort: str = Query(default="updated"),
    availability: str | None = Query(default=None),
    include_archived: bool = Query(default=False),
    limit: int | None = Query(default=None, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[dict]:
    user, membership = auth
    normalized_q = (q or "").strip().lower()
    normalized_scene = (scene or "").strip()
    normalized_availability = (availability or "").strip()
    needs_python_pagination = bool(normalized_q or normalized_scene or normalized_availability or sort == "availability")

    if normalized_q:
        requested_window = offset + (limit or 100)
        search_result = hybrid_search(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            query=normalized_q,
            scopes=["recipe"],
            limit=max(100, requested_window * 4),
            offset=0,
        )
        recipe_ids = [item.entity_id for item in search_result.items if item.entity_type == "recipe"]
        recipes_by_id: dict[str, Recipe] = {}
        recipes: list[Recipe] = []
        if recipe_ids:
            statement = (
                select(Recipe)
                .where(Recipe.family_id == membership.family_id, Recipe.id.in_(recipe_ids))
                .options(selectinload(Recipe.ingredient_items), selectinload(Recipe.steps), selectinload(Recipe.cook_logs))
            )
            if not include_archived:
                statement = statement.where(Recipe.archived_at.is_(None))
            if difficulty is not None:
                statement = statement.where(Recipe.difficulty == difficulty)
            recipes_by_id = {recipe.id: recipe for recipe in db.scalars(statement)}
            recipes = [recipes_by_id[recipe_id] for recipe_id in recipe_ids if recipe_id in recipes_by_id]
        fallback_recipes = load_recipes_for_family(
            db,
            membership.family_id,
            difficulty=difficulty,
            defer_pagination=True,
            include_archived=include_archived,
        )
        recipes.extend(
            recipe
            for recipe in fallback_recipes
            if recipe.id not in recipes_by_id and _recipe_matches_query(recipe, normalized_q)
        )
    else:
        recipes = load_recipes_for_family(
            db,
            membership.family_id,
            difficulty=difficulty,
            sort=sort,
            limit=limit,
            offset=offset,
            defer_pagination=needs_python_pagination,
            include_archived=include_archived,
        )
    if normalized_scene:
        recipes = [recipe for recipe in recipes if normalized_scene in (recipe.scene_tags or [])]

    availability_map: dict[str, dict] = {}
    computed_availability = False
    if normalized_availability or sort == "availability":
        today = today_for_family(membership.family_id)
        active_recipes = [recipe for recipe in recipes if recipe.archived_at is None]
        availability_map = build_availability_map(
            db,
            family_id=membership.family_id,
            recipes=active_recipes,
            today=today,
        )
        computed_availability = True
    if normalized_availability:
        recipes = [recipe for recipe in recipes if availability_map.get(recipe.id, {}).get("availability") == normalized_availability]

    if needs_python_pagination and sort == "time":
        recipes.sort(key=lambda recipe: (recipe.prep_minutes, recipe.updated_at), reverse=False)
    elif needs_python_pagination and sort == "difficulty":
        difficulty_weight = {Difficulty.EASY: 0, Difficulty.MEDIUM: 1, Difficulty.HARD: 2}
        recipes.sort(key=lambda recipe: (difficulty_weight.get(recipe.difficulty, 9), recipe.prep_minutes, recipe.updated_at))
    elif sort == "availability":
        recipes.sort(key=lambda recipe: (recipe_availability_rank(availability_map.get(recipe.id, {}).get("availability", "missing")), recipe.prep_minutes, recipe.updated_at))
    elif needs_python_pagination and not normalized_q:
        recipes.sort(key=lambda recipe: recipe.updated_at, reverse=True)

    if needs_python_pagination and offset:
        recipes = recipes[offset:]
    if needs_python_pagination and limit is not None:
        recipes = recipes[:limit]

    if not computed_availability and recipes:
        active_page_recipes = [recipe for recipe in recipes if recipe.archived_at is None]
        if active_page_recipes:
            today = today_for_family(membership.family_id)
            availability_map = build_availability_map(
                db,
                family_id=membership.family_id,
                recipes=active_page_recipes,
                today=today,
            )

    media_map = build_media_map(get_media_assets_for_entities(db, family_id=membership.family_id, entity_type="recipe", entity_ids=[recipe.id for recipe in recipes]))
    now = utcnow()
    return [
        serialize_recipe(
            item,
            media_map,
            user_id=user.id,
            user_role=membership.role,
            now=now,
            availability=availability_map.get(item.id),
        )
        for item in recipes
    ]


@router.get("/api/recipes/discovery", response_model=RecipeDiscoveryOut)
def discover_recipes(
    limit: int = Query(default=6, ge=1, le=20),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    today = today_for_family(membership.family_id)
    recipes = load_recipes_for_family(db, membership.family_id)
    availability_by_recipe_id = build_availability_map(
        db,
        family_id=membership.family_id,
        recipes=recipes,
        today=today,
    )
    sections = build_recipe_discovery(
        db,
        family_id=membership.family_id,
        user_id=user.id,
        recipes=recipes,
        availability_by_recipe_id=availability_by_recipe_id,
        today=today,
        limit=limit,
    )
    section_recipe_ids = list({recipe.id for values in sections.values() for recipe in values})
    media_map = build_media_map(get_media_assets_for_entities(db, family_id=membership.family_id, entity_type="recipe", entity_ids=section_recipe_ids))
    now = utcnow()
    return {
        "recommended": _serialize_discovery_section(sections["recommended"], media_map, availability_by_recipe_id=availability_by_recipe_id, user_id=user.id, user_role=membership.role, now=now),
        "ready": _serialize_discovery_section(sections["ready"], media_map, availability_by_recipe_id=availability_by_recipe_id, user_id=user.id, user_role=membership.role, now=now),
        "quick": _serialize_discovery_section(sections["quick"], media_map, availability_by_recipe_id=availability_by_recipe_id, user_id=user.id, user_role=membership.role, now=now),
        "missing": _serialize_discovery_section(sections["missing"], media_map, availability_by_recipe_id=availability_by_recipe_id, user_id=user.id, user_role=membership.role, now=now),
    }


@router.get("/api/recipes/{recipe_id}/availability", response_model=RecipeAvailabilityOut)
def get_recipe_availability(
    recipe_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    _, membership = auth
    recipe = _load_recipe(db, family_id=membership.family_id, recipe_id=recipe_id)
    try:
        summary = recipe_availability_summary(db, family_id=membership.family_id, recipe=recipe, today=today_for_family(membership.family_id))
    except UnitConversionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {key: value for key, value in summary.items() if key != "plan_count"}


@router.get("/api/recipes/stats", response_model=RecipeStatsOut)
def get_recipe_stats(
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    limit: int = Query(default=10, ge=1, le=50),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    _, membership = auth
    return build_recipe_stats(db, family_id=membership.family_id, date_from=date_from, date_to=date_to, limit=limit)


def _raise_recipe_stale_http(db: Session, exc: StaleDataError) -> NoReturn:
    db.rollback()
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": RECIPE_STALE_CODE,
            "message": RECIPE_STALE_MESSAGE,
            "recovery_hint": RECIPE_STALE_RECOVERY_HINT,
        },
    ) from exc


@router.post("/api/recipes", response_model=RecipeOut, status_code=status.HTTP_201_CREATED)
def create_recipe(
    payload: CreateRecipeRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        result = create_recipe_record(
            db,
            family_id=family_id,
            user_id=user_id,
            payload=payload,
        )
    except RecipeConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=recipe_conflict_detail(exc),
        ) from exc
    except RecipeIngredientReferenceError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=recipe_ingredient_reference_error_detail(exc),
        ) from exc
    except RecipeMediaJobNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except StaleDataError as exc:
        _raise_recipe_stale_http(db, exc)

    recipe = result.recipe
    try:
        commit_session(db)
    except StaleDataError as exc:
        _raise_recipe_stale_http(db, exc)
    db.refresh(recipe)
    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type="recipe",
            entity_ids=[recipe.id],
        )
    )
    availability = _safe_recipe_availability(db, family_id=family_id, recipe=recipe)
    return serialize_recipe(recipe, media_map, availability=availability)


@router.patch("/api/recipes/{recipe_id}", response_model=RecipeOut)
def update_recipe(
    recipe_id: str,
    payload: UpdateRecipeRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    user_role = membership.role
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        result = update_recipe_record(
            db,
            family_id=family_id,
            user_id=user_id,
            recipe_id=recipe_id,
            payload=payload,
            expected_row_version=payload.expected_row_version,
        )
    except RecipeNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipe not found") from exc
    except RecipeConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=recipe_conflict_detail(exc),
        ) from exc
    except RecipeIngredientReferenceError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=recipe_ingredient_reference_error_detail(exc),
        ) from exc
    except RecipeMediaJobNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except StaleDataError as exc:
        _raise_recipe_stale_http(db, exc)

    recipe = result.recipe
    try:
        commit_session(db)
    except StaleDataError as exc:
        _raise_recipe_stale_http(db, exc)
    db.refresh(recipe)
    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type="recipe",
            entity_ids=[recipe.id],
        )
    )
    availability = _safe_recipe_availability(db, family_id=family_id, recipe=recipe)
    return serialize_recipe(recipe, media_map, user_id=user_id, user_role=user_role, now=utcnow(), availability=availability)


@router.get("/api/recipes/{recipe_id}/deletion-check", response_model=FoodRecipeDeletionCheckOut)
def get_recipe_deletion_check(
    recipe_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> FoodRecipeDeletionCheckOut:
    _, membership = auth
    try:
        return check_recipe_deletion(
            db,
            family_id=membership.family_id,
            recipe_id=recipe_id,
        )
    except EntityDeletionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipe not found") from exc


@router.delete("/api/recipes/{recipe_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
def delete_recipe(
    recipe_id: str,
    expected_row_version: int = Query(..., ge=1),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> None:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        delete_recipe_with_guard(
            db,
            family_id=family_id,
            actor_id=user_id,
            recipe_id=recipe_id,
            expected_row_version=expected_row_version,
        )
    except LookupError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipe not found") from exc
    except RecipeConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=recipe_conflict_detail(exc),
        ) from exc
    except RecipeHasHistoryError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=recipe_has_history_detail(exc),
        ) from exc
    except StaleDataError as exc:
        _raise_recipe_stale_http(db, exc)
    try:
        commit_session(db)
    except StaleDataError as exc:
        _raise_recipe_stale_http(db, exc)
    return None


@router.post("/api/recipes/{recipe_id}/cook-preview", response_model=CookRecipePreviewResponse)
def preview_cook_recipe(
    recipe_id: str,
    payload: CookRecipePreviewRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    _, membership = auth
    recipe = _load_recipe(db, family_id=membership.family_id, recipe_id=recipe_id)
    if recipe.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "recipe_archived", "message": f"菜谱“{recipe.title}”已归档，请先恢复后再预览做菜"},
        )
    try:
        consumption_plan, shortages = build_cook_inventory_plan(
            db,
            family_id=membership.family_id,
            recipe=recipe,
            servings=payload.servings,
            today=today_for_family(membership.family_id),
            allow_partial_deduction=payload.allow_partial_inventory_deduction,
        )
    except UnitConversionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {
        "recipe_id": recipe.id,
        "preview_items": [serialize_cook_preview_item(plan) for plan in consumption_plan]
        if payload.allow_partial_inventory_deduction or not shortages
        else [],
        "shortages": shortages,
    }


def _completion_conflict_detail(exc: CompletionConflict) -> dict[str, str]:
    return {"code": exc.code, "message": exc.message}


def _raise_completion_conflict(exc: CompletionConflict) -> None:
    if exc.code == "recipe_not_found":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipe not found") from exc
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=_completion_conflict_detail(exc),
    ) from exc


def _raise_meal_log_reference_error(exc: MealLogReferenceError) -> None:
    if exc.code == "food_archived":
        status_code = status.HTTP_409_CONFLICT
    elif exc.code in {"meal_log_food_not_found", "meal_log_participant_not_found"}:
        status_code = status.HTTP_404_NOT_FOUND
    else:
        status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    raise HTTPException(status_code=status_code, detail=meal_log_reference_error_detail(exc)) from exc


def _raise_food_plan_conflict(exc: FoodPlanConflict) -> None:
    if exc.code == "food_plan_item_not_found":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Food plan item not found") from exc
    if exc.code in {
        "food_plan_item_already_completed",
        "food_plan_item_stale",
        "food_plan_targets_changed",
        "food_plan_food_mismatch",
        "food_plan_item_not_planned",
    }:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=food_plan_conflict_detail(exc)) from exc
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=food_plan_conflict_detail(exc)) from exc


@router.post("/api/recipes/{recipe_id}/cook", response_model=CookRecipeResponse)
def cook_recipe(
    recipe_id: str,
    payload: CookRecipeRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    command = RecipeCookCompletionCommand(
        completion_request_id=payload.completion_request_id,
        family_id=family_id,
        actor_user_id=user_id,
        recipe_id=recipe_id,
        cook_date=payload.date or today_for_family(family_id),
        meal_type=payload.meal_type or MealType.DINNER,
        servings=Decimal(str(payload.servings)),
        participant_user_ids=tuple(payload.participant_user_ids),
        notes=payload.notes,
        food_plan_item_id=payload.food_plan_item_id,
        expected_food_plan_item_row_version=payload.expected_food_plan_item_row_version,
        result_note=payload.result_note.strip(),
        adjustments=payload.adjustments.strip(),
        rating=payload.rating,
        allow_partial_inventory_deduction=payload.allow_partial_inventory_deduction,
        target_meal_log_id=payload.target_meal_log_id,
        expected_meal_log_row_version=payload.expected_meal_log_row_version,
    )
    try:
        result = complete_recipe_cook(db, command)
        commit_session(db)
    except CompletionConflict as exc:
        db.rollback()
        _raise_completion_conflict(exc)
    except FoodPlanConflict as exc:
        db.rollback()
        _raise_food_plan_conflict(exc)
    except MealLogConflictError as exc:
        db.rollback()
        detail = build_meal_log_conflict_detail(
            db,
            family_id=family_id,
            meal_log_id=payload.target_meal_log_id or "",
            code=exc.code,
            recovery_hint=exc.recovery_hint,
            message=exc.message,
        )
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail) from exc
    except MealLogReferenceError as exc:
        db.rollback()
        _raise_meal_log_reference_error(exc)
    except UnitConversionError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except StaleDataError as exc:
        db.rollback()
        # When a target MealLog was part of the cook write, prefer the full meal-log
        # conflict payload so clients can reconfirm the meal target. Inventory-only
        # staleness keeps the inventory detail string.
        if payload.target_meal_log_id:
            detail = build_meal_log_conflict_detail(
                db,
                family_id=family_id,
                meal_log_id=payload.target_meal_log_id,
                code="meal_log_stale",
                recovery_hint="refresh_and_review",
                message=None,
            )
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail) from exc
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=STALE_INVENTORY_DETAIL,
        ) from exc
    return result.model_dump(mode="json")


@dataclass(frozen=True, slots=True)
class _LinkedAICookOperationRef:
    id: str
    status: str
    revert_blocked_code: str | None
    revert_request_id: str | None


def _find_linked_ai_cook_operation(
    db: Session,
    *,
    family_id: str,
    cook_log_id: str,
) -> _LinkedAICookOperationRef | None:
    """O(1) lookup of an AI operation owning this RecipeCookLog via completion_request_id.

    Only delegates to AIRevertCoordinator when the operation carries the
    `recipe_cook.v1` revert adapter and its revert context explicitly owns
    `cook_log_id`, leaving pre-deploy, continuation, and non-AI cook logs on
    the direct domain revert path.
    """
    completion_request_id = db.scalar(
        select(RecipeCookLog.completion_request_id).where(
            RecipeCookLog.family_id == family_id,
            RecipeCookLog.id == cook_log_id,
        )
    )
    if not completion_request_id:
        return None
    row = db.execute(
        select(
            AIOperation.id,
            AIOperation.status,
            AIOperation.revert_blocked_code,
            AIOperation.revert_request_id,
            AIOperation.revert_adapter_key,
            AIOperation.revert_context_json,
        ).where(
            AIOperation.family_id == family_id,
            AIOperation.idempotency_key == completion_request_id,
        )
    ).first()
    if (
        row is None
        or row.revert_adapter_key != "recipe_cook.v1"
        or not isinstance(row.revert_context_json, dict)
        or row.revert_context_json.get("recipe_cook_log_id") != cook_log_id
    ):
        return None
    return _LinkedAICookOperationRef(
        id=row.id,
        status=row.status,
        revert_blocked_code=row.revert_blocked_code,
        revert_request_id=row.revert_request_id,
    )


_KNOWN_RECIPE_COOK_BLOCK_CODES = frozenset(
    {
        RECIPE_COOK_PLAN_CHANGED_CODE,
        RECIPE_COOK_INVENTORY_CHANGED_CODE,
        RECIPE_COOK_TARGET_CHANGED_CODE,
        RECIPE_COOK_NOT_REVERTIBLE_CODE,
    }
)


def _mapped_cook_permanent_block_code(
    *,
    ai_code: str | None,
    domain_code: str | None,
) -> str:
    if domain_code in _KNOWN_RECIPE_COOK_BLOCK_CODES:
        return domain_code
    if ai_code == "revert_adapter_version_unsupported":
        return RECIPE_COOK_NOT_REVERTIBLE_CODE
    if ai_code == "revert_dependency_exists":
        return RECIPE_COOK_INVENTORY_CHANGED_CODE
    return RECIPE_COOK_TARGET_CHANGED_CODE


def _raise_mapped_cook_ai_revert_error(db: Session, exc: AIRevertError) -> NoReturn:
    if exc.permanent_block:
        commit_session(db)
        mapped_code = _mapped_cook_permanent_block_code(
            ai_code=exc.code,
            domain_code=exc.domain_code,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": mapped_code, "message": exc.message},
        ) from exc
    db.rollback()
    if exc.code == "revert_forbidden":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": RECIPE_COOK_FORBIDDEN_CODE, "message": "只有操作者或家庭管理员可以撤销"},
        ) from exc
    if exc.code == "revert_expired":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": RECIPE_COOK_EXPIRED_CODE, "message": "撤销时限已过，无法撤销"},
        ) from exc
    if exc.code == "revert_lock_conflict":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": RECIPE_COOK_RETRYABLE_CONFLICT_CODE, "message": exc.message},
        ) from exc
    if exc.code == "operation_not_revertible":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": RECIPE_COOK_NOT_REVERTIBLE_CODE, "message": exc.message},
        ) from exc
    raise HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    ) from exc


@router.post("/api/recipes/cook-logs/{cook_log_id}/revert", response_model=RevertRecipeCookLogResponse)
def revert_cook_log(
    cook_log_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> RevertRecipeCookLogResponse:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    user_role = membership.role
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    now = utcnow()
    linked_ai_op = _find_linked_ai_cook_operation(
        db,
        family_id=family_id,
        cook_log_id=cook_log_id,
    )
    if linked_ai_op is not None:
        linked_ai_op_id = linked_ai_op.id
        revert_request_id = (
            linked_ai_op.revert_request_id
            if (linked_ai_op.status == "reverted" or linked_ai_op.revert_blocked_code)
            and linked_ai_op.revert_request_id
            else f"recipe-cook-revert:{cook_log_id}"
        )
        if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
            db.rollback()
        try:
            revert_response = AIRevertCoordinator.revert(
                db,
                family_id=family_id,
                actor_user_id=user_id,
                actor_role=user_role,
                operation_id=linked_ai_op_id,
                client_request_id=revert_request_id,
                now=now,
            )
        except AIRevertError as exc:
            if exc.code == "operation_not_revertible" and not exc.permanent_block:
                db.rollback()
                latest_ai_op = db.scalar(
                    select(AIOperation).where(
                        AIOperation.family_id == family_id,
                        AIOperation.id == linked_ai_op_id,
                    )
                )
                if (
                    latest_ai_op is not None
                    and latest_ai_op.revert_request_id
                    and latest_ai_op.revert_request_id != revert_request_id
                    and (
                        (latest_ai_op.status == "reverted" and not latest_ai_op.revert_blocked_code)
                        or bool(latest_ai_op.revert_blocked_code)
                    )
                ):
                    latest_req_id = latest_ai_op.revert_request_id
                    db.rollback()
                    try:
                        revert_response = AIRevertCoordinator.revert(
                            db,
                            family_id=family_id,
                            actor_user_id=user_id,
                            actor_role=user_role,
                            operation_id=linked_ai_op_id,
                            client_request_id=latest_req_id,
                            now=now,
                        )
                    except AIRevertError as retry_exc:
                        _raise_mapped_cook_ai_revert_error(db, retry_exc)
                elif latest_ai_op is not None and latest_ai_op.revert_blocked_code:
                    stored_domain_code = (
                        latest_ai_op.revert_result_json.get("domain_code")
                        if isinstance(latest_ai_op.revert_result_json, dict)
                        and isinstance(latest_ai_op.revert_result_json.get("domain_code"), str)
                        else None
                    )
                    mapped_code = _mapped_cook_permanent_block_code(
                        ai_code=latest_ai_op.revert_blocked_code,
                        domain_code=stored_domain_code,
                    )
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail={"code": mapped_code, "message": exc.message},
                    ) from exc
                else:
                    _raise_mapped_cook_ai_revert_error(db, exc)
            else:
                _raise_mapped_cook_ai_revert_error(db, exc)

        commit_session(db)
        committed_ai_op = db.scalar(
            select(AIOperation).where(
                AIOperation.family_id == family_id,
                AIOperation.id == linked_ai_op_id,
            )
        )
        stored_revert = (
            (committed_ai_op.revert_result_json or {}).get("result_json")
            if committed_ai_op is not None
            else None
        )
        if isinstance(stored_revert, dict):
            return RevertRecipeCookLogResponse.model_validate(stored_revert).model_copy(
                update={"replayed": revert_response.replayed}
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": RECIPE_COOK_NOT_REVERTIBLE_CODE, "message": "做菜撤销结果不可用"},
        )

    try:
        result = revert_recipe_cook_log(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            user_role=user_role,
            cook_log_id=cook_log_id,
            now=now,
        )
        commit_session(db)
        return result
    except RecipeCookRevertNotFoundError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except RecipeCookRevertPermissionError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except RecipeCookRevertError as exc:
        db.rollback()
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except MealLogConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "recipe_cook_target_changed", "message": exc.message},
        ) from exc
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "recipe_cook_revert_retryable", "message": "数据刚发生变化，请刷新后重试"},
        ) from exc
    except Exception:
        db.rollback()
        raise


@router.post("/api/recipes/{recipe_id}/archive", response_model=RecipeOut)
def archive_recipe(
    recipe_id: str,
    payload: RecipeArchiveRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    try:
        recipe = archive_recipe_record(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            recipe_id=recipe_id,
            expected_row_version=payload.expected_row_version,
        )
        commit_session(db)
    except SoftArchiveNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipe not found") from exc
    except RecipeConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=recipe_conflict_detail(exc),
        ) from exc
    except SoftArchiveConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=soft_archive_conflict_detail(exc),
        ) from exc
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": RECIPE_STALE_CODE,
                "message": RECIPE_STALE_MESSAGE,
                "recovery_hint": RECIPE_STALE_RECOVERY_HINT,
            },
        ) from exc

    loaded = _load_recipe(db, family_id=family_id, recipe_id=recipe.id)
    media_map = build_media_map(
        get_media_assets_for_entities(db, family_id=family_id, entity_type="recipe", entity_ids=[loaded.id])
    )
    availability = _safe_recipe_availability(db, family_id=family_id, recipe=loaded)
    return serialize_recipe(loaded, media_map, user_id=user_id, user_role=membership.role, now=utcnow(), availability=availability)


@router.post("/api/recipes/{recipe_id}/restore", response_model=RecipeOut)
def restore_recipe(
    recipe_id: str,
    payload: RecipeArchiveRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    try:
        recipe = restore_recipe_record(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            recipe_id=recipe_id,
            expected_row_version=payload.expected_row_version,
        )
        commit_session(db)
    except SoftArchiveNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recipe not found") from exc
    except RecipeConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=recipe_conflict_detail(exc),
        ) from exc
    except SoftArchiveConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=soft_archive_conflict_detail(exc),
        ) from exc
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": RECIPE_STALE_CODE,
                "message": RECIPE_STALE_MESSAGE,
                "recovery_hint": RECIPE_STALE_RECOVERY_HINT,
            },
        ) from exc

    loaded = _load_recipe(db, family_id=family_id, recipe_id=recipe.id)
    media_map = build_media_map(
        get_media_assets_for_entities(db, family_id=family_id, entity_type="recipe", entity_ids=[loaded.id])
    )
    availability = _safe_recipe_availability(db, family_id=family_id, recipe=loaded)
    return serialize_recipe(loaded, media_map, user_id=user_id, user_role=membership.role, now=utcnow(), availability=availability)
