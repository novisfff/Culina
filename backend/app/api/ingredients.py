from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.deps import get_current_auth
from app.core.enums import ActivityAction
from app.core.utils import create_id
from app.db.session import get_db
from app.db.transactions import commit_session
from app.models.domain import Ingredient
from app.repos.media import build_media_map, get_media_assets_for_entities
from app.schemas.ingredients import (
    CreateIngredientRequest,
    IngredientOut,
    IngredientTrackingModeTransitionRequest,
    UpdateIngredientRequest,
)
from app.services.activity import log_activity
from app.ai.images.jobs import attach_image_generation_job_to_entity
from app.services.ingredient_inventory_state import (
    TRACKING_TRANSITION_REQUIRED_MESSAGE,
    tracking_transition_required_detail,
    transition_ingredient_tracking_mode,
)
from app.services.ingredient_units import (
    UnitConversionError,
    assert_ingredient_units_change_safe,
    validate_unit_conversions,
)
from app.services.inventory_operation_locking import InventoryTargetNotFoundError, lock_inventory_targets
from app.services.inventory_versions import InventoryConflictError, conflict_detail, require_expected_version
from app.services.media import bind_media_assets, replace_media_assets
from app.services.search.hybrid import hybrid_search
from app.services.search.jobs import enqueue_search_index_job
from app.services.serializers import serialize_ingredient

router = APIRouter(tags=["ingredients"])


def _inventory_conflict_http(exc: InventoryConflictError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=conflict_detail(exc),
    )


@router.get("/api/ingredients", response_model=list[IngredientOut])
def list_ingredients(
    q: str = Query(default="", max_length=100),
    limit: int | None = Query(default=None, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[dict]:
    user, membership = auth
    query = q.strip()
    if query:
        search_limit = limit or 100
        search_offset = offset if limit is not None else 0
        search_result = hybrid_search(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            query=query,
            scopes=["ingredient"],
            limit=search_limit,
            offset=search_offset,
        )
        ids = [item.entity_id for item in search_result.items if item.entity_type == "ingredient"]
        if not ids:
            return []
        ingredients_by_id = {
            item.id: item
            for item in db.scalars(
                select(Ingredient).where(Ingredient.family_id == membership.family_id, Ingredient.id.in_(ids))
            )
        }
        ingredients = [ingredients_by_id[item_id] for item_id in ids if item_id in ingredients_by_id]
        media_map = build_media_map(
            get_media_assets_for_entities(
                db,
                family_id=membership.family_id,
                entity_type="ingredient",
                entity_ids=[item.id for item in ingredients],
            )
        )
        return [serialize_ingredient(item, media_map) for item in ingredients]

    statement = select(Ingredient).where(Ingredient.family_id == membership.family_id)
    statement = statement.order_by(Ingredient.updated_at.desc(), Ingredient.id)
    if limit is not None:
        statement = statement.offset(offset).limit(limit)
    ingredients = list(db.scalars(statement))
    media_map = build_media_map(get_media_assets_for_entities(db, family_id=membership.family_id, entity_type="ingredient", entity_ids=[item.id for item in ingredients]))
    return [serialize_ingredient(item, media_map) for item in ingredients]


@router.post("/api/ingredients", response_model=IngredientOut, status_code=status.HTTP_201_CREATED)
def create_ingredient(
    payload: CreateIngredientRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        unit_conversions = validate_unit_conversions(
            payload.default_unit,
            [item.model_dump() for item in payload.unit_conversions],
        )
    except UnitConversionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    ingredient = Ingredient(
        id=create_id("ingredient"),
        family_id=membership.family_id,
        name=payload.name,
        category=payload.category,
        default_unit=payload.default_unit,
        unit_conversions=unit_conversions,
        quantity_tracking_mode=payload.quantity_tracking_mode,
        default_storage=payload.default_storage,
        default_expiry_mode=payload.default_expiry_mode,
        default_expiry_days=payload.default_expiry_days,
        default_low_stock_threshold=payload.default_low_stock_threshold,
        notes=payload.notes,
        created_by=user.id,
        updated_by=user.id,
    )
    db.add(ingredient)
    db.flush()
    bind_media_assets(db, family_id=membership.family_id, media_ids=payload.media_ids, entity_type="ingredient", entity_id=ingredient.id)
    if payload.pending_image_job_id:
        try:
            attach_image_generation_job_to_entity(
                db,
                family_id=membership.family_id,
                job_id=payload.pending_image_job_id,
                entity_type="ingredient",
                entity_id=ingredient.id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    log_activity(
        db,
        family_id=membership.family_id,
        actor_id=user.id,
        action=ActivityAction.CREATE,
        entity_type="Ingredient",
        entity_id=ingredient.id,
        summary=f"新增食材 {ingredient.name}",
    )
    enqueue_search_index_job(db, family_id=membership.family_id, user_id=user.id, entity_type="ingredient", entity_id=ingredient.id, target_name=ingredient.name)
    commit_session(db)
    media_map = build_media_map(get_media_assets_for_entities(db, family_id=membership.family_id, entity_type="ingredient", entity_ids=[ingredient.id]))
    return serialize_ingredient(ingredient, media_map)


@router.patch("/api/ingredients/{ingredient_id}", response_model=IngredientOut)
def update_ingredient(
    ingredient_id: str,
    payload: UpdateIngredientRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        ingredient = lock_inventory_targets(
            db,
            family_id=membership.family_id,
            ingredient_ids=[ingredient_id],
        ).ingredients[ingredient_id]
        require_expected_version(
            ingredient,
            payload.expected_row_version,
            entity_type="ingredient",
            entity_id=ingredient.id,
        )
    except (InventoryTargetNotFoundError, KeyError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ingredient not found") from exc
    except InventoryConflictError as exc:
        raise _inventory_conflict_http(exc) from exc
    try:
        unit_conversions = validate_unit_conversions(
            payload.default_unit,
            [item.model_dump() for item in payload.unit_conversions],
        )
        assert_ingredient_units_change_safe(
            db,
            family_id=membership.family_id,
            ingredient=ingredient,
            new_default_unit=payload.default_unit,
            new_unit_conversions=unit_conversions,
        )
    except UnitConversionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if payload.quantity_tracking_mode != ingredient.quantity_tracking_mode:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=tracking_transition_required_detail(TRACKING_TRANSITION_REQUIRED_MESSAGE),
        )

    ingredient.name = payload.name
    ingredient.category = payload.category
    ingredient.default_unit = payload.default_unit
    ingredient.unit_conversions = unit_conversions
    ingredient.default_storage = payload.default_storage
    ingredient.default_expiry_mode = payload.default_expiry_mode
    ingredient.default_expiry_days = payload.default_expiry_days
    ingredient.default_low_stock_threshold = payload.default_low_stock_threshold
    ingredient.notes = payload.notes
    ingredient.updated_by = user.id
    replace_media_assets(
        db,
        family_id=membership.family_id,
        media_ids=payload.media_ids,
        entity_type="ingredient",
        entity_id=ingredient.id,
    )
    if payload.pending_image_job_id:
        try:
            attach_image_generation_job_to_entity(
                db,
                family_id=membership.family_id,
                job_id=payload.pending_image_job_id,
                entity_type="ingredient",
                entity_id=ingredient.id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    log_activity(
        db,
        family_id=membership.family_id,
        actor_id=user.id,
        action=ActivityAction.UPDATE,
        entity_type="Ingredient",
        entity_id=ingredient.id,
        summary=f"更新食材 {ingredient.name}",
    )
    enqueue_search_index_job(db, family_id=membership.family_id, user_id=user.id, entity_type="ingredient", entity_id=ingredient.id, target_name=ingredient.name)
    commit_session(db)
    media_map = build_media_map(get_media_assets_for_entities(db, family_id=membership.family_id, entity_type="ingredient", entity_ids=[ingredient.id]))
    return serialize_ingredient(ingredient, media_map)


@router.patch("/api/ingredients/{ingredient_id}/tracking-mode", response_model=IngredientOut)
def patch_ingredient_tracking_mode(
    ingredient_id: str,
    payload: IngredientTrackingModeTransitionRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        ingredient = transition_ingredient_tracking_mode(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            ingredient_id=ingredient_id,
            request=payload,
        )
    except InventoryConflictError as exc:
        raise _inventory_conflict_http(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    enqueue_search_index_job(
        db,
        family_id=membership.family_id,
        user_id=user.id,
        entity_type="ingredient",
        entity_id=ingredient.id,
        target_name=ingredient.name,
    )
    commit_session(db)
    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=membership.family_id,
            entity_type="ingredient",
            entity_ids=[ingredient.id],
        )
    )
    return serialize_ingredient(ingredient, media_map)
