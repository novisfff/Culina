from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.deps import get_current_auth
from app.db.session import get_db
from app.db.transactions import commit_session
from app.models.domain import Ingredient
from app.repos.media import build_media_map, get_media_assets_for_entities
from app.schemas.deletion import IngredientDeletionCheckOut
from app.schemas.ingredients import (
    CreateIngredientRequest,
    IngredientArchiveRequest,
    IngredientOut,
    IngredientTrackingModeTransitionRequest,
    UpdateIngredientRequest,
)
from app.services.entity_deletion import (
    EntityDeletionConflictError,
    EntityDeletionNotFoundError,
    check_ingredient_deletion,
    delete_ingredient_with_guard,
    entity_deletion_conflict_detail,
)
from app.services.ingredient_inventory_state import tracking_transition_required_detail
from app.services.ingredient_units import UnitConversionError
from app.services.ingredient_writes import (
    IngredientMediaJobNotFoundError,
    IngredientNotFoundError,
    IngredientTrackingModeMismatchError,
    create_ingredient as create_ingredient_record,
    transition_ingredient_tracking_mode_and_reindex,
    update_ingredient as update_ingredient_record,
)
from app.services.inventory_versions import STALE_INVENTORY_DETAIL, InventoryConflictError, conflict_detail
from app.services.search.hybrid import hybrid_search
from app.services.serializers import serialize_ingredient
from app.services.soft_archive import (
    SoftArchiveConflictError,
    SoftArchiveNotFoundError,
    archive_ingredient as archive_ingredient_record,
    restore_ingredient as restore_ingredient_record,
    soft_archive_conflict_detail,
)

router = APIRouter(tags=["ingredients"])


def _inventory_conflict_http(exc: InventoryConflictError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=conflict_detail(exc),
    )


def _ingredient_matches_query(ingredient: Ingredient, query_lower: str) -> bool:
    haystack = " ".join(
        part
        for part in (
            ingredient.name,
            ingredient.category,
            ingredient.default_storage,
            ingredient.notes,
        )
        if part
    ).lower()
    return query_lower in haystack


@router.get("/api/ingredients", response_model=list[IngredientOut])
def list_ingredients(
    q: str = Query(default="", max_length=100),
    include_archived: bool = Query(default=False),
    limit: int | None = Query(default=None, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[dict]:
    user, membership = auth
    query = q.strip()
    if query:
        search_limit = max(100, offset + (limit or 100)) if include_archived else (limit or 100)
        search_offset = 0 if include_archived else (offset if limit is not None else 0)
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
        ingredients_by_id: dict[str, Ingredient] = {}
        if ids:
            stmt = select(Ingredient).where(Ingredient.family_id == membership.family_id, Ingredient.id.in_(ids))
            if not include_archived:
                stmt = stmt.where(Ingredient.archived_at.is_(None))
            ingredients_by_id = {item.id: item for item in db.scalars(stmt)}
        ingredients = [ingredients_by_id[item_id] for item_id in ids if item_id in ingredients_by_id]
        if include_archived:
            query_lower = query.lower()
            archived_rows = list(
                db.scalars(
                    select(Ingredient)
                    .where(
                        Ingredient.family_id == membership.family_id,
                        Ingredient.archived_at.is_not(None),
                    )
                    .order_by(Ingredient.updated_at.desc(), Ingredient.id)
                )
            )
            ingredients.extend(
                item
                for item in archived_rows
                if item.id not in ingredients_by_id and _ingredient_matches_query(item, query_lower)
            )
            if offset:
                ingredients = ingredients[offset:]
            if limit is not None:
                ingredients = ingredients[:limit]
        if not ingredients:
            return []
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
    if not include_archived:
        statement = statement.where(Ingredient.archived_at.is_(None))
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
    user_id = user.id
    family_id = membership.family_id
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        ingredient = create_ingredient_record(
            db,
            family_id=family_id,
            user_id=user_id,
            payload=payload,
        )
    except UnitConversionError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except IngredientMediaJobNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    commit_session(db)
    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type="ingredient",
            entity_ids=[ingredient.id],
        )
    )
    return serialize_ingredient(ingredient, media_map)


@router.patch("/api/ingredients/{ingredient_id}", response_model=IngredientOut)
def update_ingredient(
    ingredient_id: str,
    payload: UpdateIngredientRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        ingredient = update_ingredient_record(
            db,
            family_id=family_id,
            user_id=user_id,
            ingredient_id=ingredient_id,
            payload=payload,
            expected_row_version=payload.expected_row_version,
        )
        commit_session(db)
    except IngredientNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ingredient not found") from exc
    except InventoryConflictError as exc:
        db.rollback()
        raise _inventory_conflict_http(exc) from exc
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=STALE_INVENTORY_DETAIL) from exc
    except UnitConversionError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except IngredientTrackingModeMismatchError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=tracking_transition_required_detail(str(exc)),
        ) from exc
    except IngredientMediaJobNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type="ingredient",
            entity_ids=[ingredient.id],
        )
    )
    return serialize_ingredient(ingredient, media_map)


@router.patch("/api/ingredients/{ingredient_id}/tracking-mode", response_model=IngredientOut)
def patch_ingredient_tracking_mode(
    ingredient_id: str,
    payload: IngredientTrackingModeTransitionRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        ingredient = transition_ingredient_tracking_mode_and_reindex(
            db,
            family_id=family_id,
            user_id=user_id,
            ingredient_id=ingredient_id,
            request=payload,
        )
        commit_session(db)
    except InventoryConflictError as exc:
        db.rollback()
        raise _inventory_conflict_http(exc) from exc
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=STALE_INVENTORY_DETAIL) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type="ingredient",
            entity_ids=[ingredient.id],
        )
    )
    return serialize_ingredient(ingredient, media_map)


@router.post("/api/ingredients/{ingredient_id}/archive", response_model=IngredientOut)
def archive_ingredient(
    ingredient_id: str,
    payload: IngredientArchiveRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    try:
        ingredient = archive_ingredient_record(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            ingredient_id=ingredient_id,
            expected_row_version=payload.expected_row_version,
        )
        commit_session(db)
    except SoftArchiveNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ingredient not found") from exc
    except InventoryConflictError as exc:
        db.rollback()
        raise _inventory_conflict_http(exc) from exc
    except SoftArchiveConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=soft_archive_conflict_detail(exc),
        ) from exc
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=STALE_INVENTORY_DETAIL) from exc

    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type="ingredient",
            entity_ids=[ingredient.id],
        )
    )
    return serialize_ingredient(ingredient, media_map)


@router.post("/api/ingredients/{ingredient_id}/restore", response_model=IngredientOut)
def restore_ingredient(
    ingredient_id: str,
    payload: IngredientArchiveRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    try:
        ingredient = restore_ingredient_record(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            ingredient_id=ingredient_id,
            expected_row_version=payload.expected_row_version,
        )
        commit_session(db)
    except SoftArchiveNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ingredient not found") from exc
    except InventoryConflictError as exc:
        db.rollback()
        raise _inventory_conflict_http(exc) from exc
    except SoftArchiveConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=soft_archive_conflict_detail(exc),
        ) from exc
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=STALE_INVENTORY_DETAIL) from exc

    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type="ingredient",
            entity_ids=[ingredient.id],
        )
    )
    return serialize_ingredient(ingredient, media_map)


@router.get("/api/ingredients/{ingredient_id}/deletion-check", response_model=IngredientDeletionCheckOut)
def get_ingredient_deletion_check(
    ingredient_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> IngredientDeletionCheckOut:
    _, membership = auth
    try:
        return check_ingredient_deletion(
            db,
            family_id=membership.family_id,
            ingredient_id=ingredient_id,
        )
    except EntityDeletionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ingredient not found") from exc


@router.delete("/api/ingredients/{ingredient_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
def delete_ingredient(
    ingredient_id: str,
    expected_row_version: int = Query(..., ge=1),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> None:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    try:
        delete_ingredient_with_guard(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            ingredient_id=ingredient_id,
            expected_row_version=expected_row_version,
        )
        commit_session(db)
    except EntityDeletionNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ingredient not found") from exc
    except InventoryConflictError as exc:
        db.rollback()
        raise _inventory_conflict_http(exc) from exc
    except EntityDeletionConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=entity_deletion_conflict_detail(exc),
        ) from exc
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=STALE_INVENTORY_DETAIL) from exc
    return None
