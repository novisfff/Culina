from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.exc import StaleDataError
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from app.core.deps import get_current_auth
from app.core.enums import ActivityAction, ActivityHighlightKind
from app.db.session import get_db
from app.db.transactions import commit_session
from app.ai.images.jobs import attach_image_generation_job_to_entity
from app.models.domain import AIImageGenerationJob, Food, MealLog, MealLogFood
from app.repos.media import build_media_map, get_food_media_map, get_media_assets_for_entities
from app.schemas.deletion import MealLogDeletionCheckOut
from app.schemas.meal_logs import (
    CreateMealLogRequest,
    MealLogOut,
    UpdateMealCompositionRequest,
    UpdateMealLogRequest,
)
from app.services.entity_deletion import (
    EntityDeletionNotFoundError,
    check_meal_log_deletion,
    delete_meal_log_with_guard,
)
from app.services.activity import ActivityHighlight, log_activity
from app.services.clock import today_for_family
from app.services.inventory_versions import (
    STALE_INVENTORY_DETAIL,
)
from app.services.inventory_operation_locking import InventoryTargetNotFoundError
from app.services.meal_log_composition import (
    MEAL_LOG_FOOD_NOT_FOUND_CODE,
    MealCompositionValidationError,
    update_meal_composition,
)
from app.services.meal_log_references import (
    MealLogReferenceError,
    lock_and_validate_meal_log_references,
    meal_log_reference_error_detail,
)
from app.services.meal_log_versions import (
    MEAL_LOG_NOT_FOUND_CODE,
    MEAL_LOG_STALE_CODE,
    MEAL_LOG_STALE_RECOVERY_HINT,
    MealLogConflictError,
    build_meal_log_conflict_detail,
    bump_meal_log_collection,
    lock_meal_log_write_targets,
    require_meal_log_version,
)
from app.services.meal_log_writes import (
    MEAL_LOG_ENTRY_NOT_FOUND_CODE,
    MealEntryRatingUpdate,
    MealEntryWrite,
    append_meal_log_entries,
    apply_meal_log_entry_ratings,
    canonicalize_meal_rating,
    create_meal_log_with_entries,
)
from app.services.media import bind_media_assets, replace_media_assets
from app.services.search.jobs import enqueue_search_index_job
from app.services.serializers import serialize_meal_log

router = APIRouter(tags=["meal-logs"])

MEAL_TYPE_LABELS = {
    "breakfast": "早餐",
    "lunch": "午餐",
    "dinner": "晚餐",
    "snack": "加餐/夜宵",
}


def _commit_meal_log_session(db: Session) -> None:
    try:
        commit_session(db)
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=STALE_INVENTORY_DETAIL,
        ) from exc


def _raise_meal_log_conflict(
    db: Session,
    *,
    family_id: str,
    meal_log_id: str,
    exc: MealLogConflictError,
) -> None:
    if exc.code == MEAL_LOG_NOT_FOUND_CODE:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meal log not found") from exc
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=build_meal_log_conflict_detail(
            db,
            family_id=family_id,
            meal_log_id=meal_log_id,
            code=exc.code,
            recovery_hint=exc.recovery_hint,
            message=exc.message,
        ),
    ) from exc


def _commit_versioned_meal_log_session(
    db: Session,
    *,
    family_id: str,
    meal_log_id: str,
) -> None:
    try:
        commit_session(db)
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=build_meal_log_conflict_detail(
                db,
                family_id=family_id,
                meal_log_id=meal_log_id,
                code=MEAL_LOG_STALE_CODE,
                recovery_hint=MEAL_LOG_STALE_RECOVERY_HINT,
            ),
        ) from exc


def _load_meal_food_media_map(
    db: Session,
    *,
    family_id: str,
    logs: list[MealLog],
) -> dict[tuple[str, str], list]:
    foods_by_id: dict[str, Food] = {}
    food_ids: list[str] = []
    for log in logs:
        for entry in log.food_entries:
            if entry.food_id:
                food_ids.append(entry.food_id)
                if entry.food is not None:
                    foods_by_id[entry.food_id] = entry.food
    unique_ids = list(dict.fromkeys(food_ids))
    if not unique_ids:
        return {}
    return get_food_media_map(
        db,
        family_id=family_id,
        food_ids=unique_ids,
        foods=list(foods_by_id.values()) or None,
    )


def _raise_meal_log_reference_error(exc: MealLogReferenceError) -> None:
    if exc.code == "food_archived":
        status_code = status.HTTP_409_CONFLICT
    elif exc.code in {"meal_log_food_not_found", "meal_log_participant_not_found"}:
        status_code = status.HTTP_404_NOT_FOUND
    else:
        status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    raise HTTPException(status_code=status_code, detail=meal_log_reference_error_detail(exc)) from exc


@router.get("/api/meal-logs", response_model=list[MealLogOut])
def list_meal_logs(
    response: Response,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=100_000),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[dict]:
    _, membership = auth
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="date_from 不能晚于 date_to",
        )
    conditions = [MealLog.family_id == membership.family_id]
    if date_from is not None:
        conditions.append(MealLog.date >= date_from)
    if date_to is not None:
        conditions.append(MealLog.date <= date_to)

    total = int(db.scalar(select(func.count(MealLog.id)).where(*conditions)) or 0)
    if offset >= total:
        response.headers["X-Total-Count"] = str(total)
        response.headers["X-Has-More"] = "false"
        return []
    logs = list(
        db.scalars(
            select(MealLog)
            .where(*conditions)
            .options(
                selectinload(MealLog.food_entries).selectinload(MealLogFood.food),
            )
            .order_by(MealLog.date.desc(), MealLog.created_at.desc(), MealLog.id.desc())
            .offset(offset)
            .limit(limit)
        )
    )
    response.headers["X-Total-Count"] = str(total)
    response.headers["X-Has-More"] = "true" if (offset + len(logs)) < total else "false"
    if not logs:
        return []
    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=membership.family_id,
            entity_type="meal_log",
            entity_ids=[item.id for item in logs],
        )
    )
    food_media_map = _load_meal_food_media_map(db, family_id=membership.family_id, logs=logs)
    return [serialize_meal_log(item, media_map, food_media_map=food_media_map) for item in logs]


@router.get("/api/meal-logs/{meal_log_id}", response_model=MealLogOut)
def get_meal_log(
    meal_log_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    _, membership = auth
    meal_log = db.scalar(
        select(MealLog)
        .where(
            MealLog.family_id == membership.family_id,
            MealLog.id == meal_log_id,
        )
        .options(
            selectinload(MealLog.food_entries).selectinload(MealLogFood.food),
        )
    )
    if meal_log is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="餐食记录不存在或不属于当前家庭",
        )
    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=membership.family_id,
            entity_type="meal_log",
            entity_ids=[meal_log.id],
        )
    )
    food_media_map = _load_meal_food_media_map(db, family_id=membership.family_id, logs=[meal_log])
    return serialize_meal_log(meal_log, media_map, food_media_map=food_media_map)


@router.post("/api/meal-logs", response_model=MealLogOut, status_code=status.HTTP_201_CREATED)
def create_meal_log(
    payload: CreateMealLogRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    if payload.pending_image_job_id:
        # Acquire AIImageGenerationJob lock before Food/MediaAsset locks to preserve
        # global AIImageGenerationJob -> Food -> MealLog -> MediaAsset lock order.
        db.scalar(
            select(AIImageGenerationJob.id)
            .where(
                AIImageGenerationJob.family_id == membership.family_id,
                AIImageGenerationJob.id == payload.pending_image_job_id,
            )
            .with_for_update()
        )
    try:
        references = lock_and_validate_meal_log_references(
            db,
            family_id=membership.family_id,
            actor_user_id=user.id,
            food_ids=[entry.food_id for entry in payload.food_entries],
            participant_user_ids=payload.participant_user_ids,
        )
        meal_log, _ = create_meal_log_with_entries(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            date=payload.date,
            meal_type=payload.meal_type,
            entries=[
                MealEntryWrite(
                    food_id=item.food_id,
                    servings=Decimal(str(item.servings)),
                    note=item.note,
                    rating=canonicalize_meal_rating(item.rating),
                )
                for item in payload.food_entries
            ],
            participant_user_ids=list(references.participant_user_ids),
            notes=payload.notes,
            mood=payload.mood,
        )
    except MealLogReferenceError as exc:
        db.rollback()
        _raise_meal_log_reference_error(exc)

    bind_media_assets(db, family_id=membership.family_id, media_ids=payload.media_ids, entity_type="meal_log", entity_id=meal_log.id)
    if payload.pending_image_job_id:
        try:
            # Create has no outer bump; bind may bump once when it attaches media.
            # Keep bump_parent=True so a succeeded job still advances collection once.
            attach_image_generation_job_to_entity(
                db,
                family_id=membership.family_id,
                job_id=payload.pending_image_job_id,
                entity_type="meal_log",
                entity_id=meal_log.id,
                bump_parent=True,
                locked_target=meal_log,
            )
        except ValueError as exc:
            db.rollback()
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    log_activity(
        db,
        family_id=membership.family_id,
        actor_id=user.id,
        action=ActivityAction.CREATE,
        entity_type="MealLog",
        entity_id=meal_log.id,
        summary=f"记录了{'今天' if payload.date == today_for_family(membership.family_id) else payload.date.isoformat()}的{MEAL_TYPE_LABELS.get(payload.meal_type.value, payload.meal_type.value)}",
        highlight=ActivityHighlight(
            kind=ActivityHighlightKind.MEAL,
            summary=f"记录了{MEAL_TYPE_LABELS.get(meal_log.meal_type.value, meal_log.meal_type.value)}",
        ),
    )
    commit_session(db)
    db.refresh(meal_log)
    media_map = build_media_map(get_media_assets_for_entities(db, family_id=membership.family_id, entity_type="meal_log", entity_ids=[meal_log.id]))
    food_media_map = _load_meal_food_media_map(db, family_id=membership.family_id, logs=[meal_log])
    return serialize_meal_log(meal_log, media_map, food_media_map=food_media_map)


@router.patch("/api/meal-logs/{meal_log_id}/composition", response_model=MealLogOut)
def patch_meal_log_composition(
    meal_log_id: str,
    payload: UpdateMealCompositionRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        meal_log = update_meal_composition(
            db,
            family_id=membership.family_id,
            actor_user_id=user.id,
            meal_log_id=meal_log_id,
            expected_row_version=payload.expected_row_version,
            food_entries=payload.food_entries,
        )
        _commit_versioned_meal_log_session(
            db,
            family_id=membership.family_id,
            meal_log_id=meal_log.id,
        )
        db.refresh(meal_log)
        media_map = build_media_map(
            get_media_assets_for_entities(
                db,
                family_id=membership.family_id,
                entity_type="meal_log",
                entity_ids=[meal_log.id],
            )
        )
        food_media_map = _load_meal_food_media_map(db, family_id=membership.family_id, logs=[meal_log])
        return serialize_meal_log(meal_log, media_map, food_media_map=food_media_map)
    except MealCompositionValidationError as exc:
        db.rollback()
        if exc.code == "food_archived":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": exc.code, "message": exc.message},
            ) from exc
        if exc.code == MEAL_LOG_FOOD_NOT_FOUND_CODE:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": exc.code, "message": exc.message},
            ) from exc
        if exc.code == "meal_log_entry_not_found":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": exc.code, "message": exc.message},
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except InventoryTargetNotFoundError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": MEAL_LOG_FOOD_NOT_FOUND_CODE,
                "message": "食物不存在或不属于当前家庭",
            },
        ) from exc
    except MealLogReferenceError as exc:
        db.rollback()
        _raise_meal_log_reference_error(exc)
    except MealLogConflictError as exc:
        db.rollback()
        _raise_meal_log_conflict(
            db,
            family_id=membership.family_id,
            meal_log_id=meal_log_id,
            exc=exc,
        )


@router.patch("/api/meal-logs/{meal_log_id}", response_model=MealLogOut)
def update_meal_log(
    meal_log_id: str,
    payload: UpdateMealLogRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    if payload.pending_image_job_id:
        # Acquire AIImageGenerationJob lock before Food -> MealLog FOR UPDATE to
        # preserve global AIImageGenerationJob -> Food -> MealLog -> MediaAsset order.
        db.scalar(
            select(AIImageGenerationJob.id)
            .where(
                AIImageGenerationJob.family_id == membership.family_id,
                AIImageGenerationJob.id == payload.pending_image_job_id,
            )
            .with_for_update()
        )
    try:
        locked = lock_meal_log_write_targets(
            db,
            family_id=membership.family_id,
            meal_log_id=meal_log_id,
        )
    except MealLogConflictError as exc:
        _raise_meal_log_conflict(
            db,
            family_id=membership.family_id,
            meal_log_id=meal_log_id,
            exc=exc,
        )

    meal_log = locked.meal_log
    try:
        # Expected row version is the first business check after all locks.
        require_meal_log_version(meal_log, payload.expected_row_version)
    except MealLogConflictError as exc:
        _raise_meal_log_conflict(
            db,
            family_id=membership.family_id,
            meal_log_id=meal_log_id,
            exc=exc,
        )

    initial_row_version = int(meal_log.row_version)
    if payload.participant_user_ids is not None or payload.food_entry_ratings is not None:
        # Rating-only updates re-validate actor foods but must not revalidate historical
        # participants (a departed family member would otherwise block ratings).
        if payload.participant_user_ids is not None:
            try:
                references = lock_and_validate_meal_log_references(
                    db,
                    family_id=membership.family_id,
                    actor_user_id=user.id,
                    food_ids=[entry.food_id for entry in meal_log.food_entries],
                    participant_user_ids=payload.participant_user_ids,
                    prelocked_foods=locked.foods_by_id,
                    allow_archived=True,
                    preserved_participant_user_ids=meal_log.participant_user_ids,
                )
            except MealLogReferenceError as exc:
                _raise_meal_log_reference_error(exc)
            meal_log.participant_user_ids = list(references.participant_user_ids)
        else:
            try:
                lock_and_validate_meal_log_references(
                    db,
                    family_id=membership.family_id,
                    actor_user_id=user.id,
                    food_ids=[entry.food_id for entry in meal_log.food_entries],
                    participant_user_ids=[user.id],
                    prelocked_foods=locked.foods_by_id,
                    allow_archived=True,
                )
            except MealLogReferenceError as exc:
                _raise_meal_log_reference_error(exc)
    if payload.notes is not None:
        meal_log.notes = payload.notes
    if payload.mood is not None:
        meal_log.mood = payload.mood
    meal_log.updated_by = user.id
    if payload.food_entry_ratings is not None:
        try:
            apply_meal_log_entry_ratings(
                db,
                meal_log=meal_log,
                ratings=[
                    MealEntryRatingUpdate(entry_id=item.id, rating=item.rating)
                    for item in payload.food_entry_ratings
                ],
                actor_user_id=user.id,
            )
        except MealLogReferenceError as exc:
            db.rollback()
            if exc.code == MEAL_LOG_ENTRY_NOT_FOUND_CODE:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Meal food entry not found",
                ) from exc
            _raise_meal_log_reference_error(exc)

    if payload.media_ids is not None:
        replace_media_assets(
            db,
            family_id=membership.family_id,
            media_ids=payload.media_ids,
            entity_type="meal_log",
            entity_id=meal_log.id,
        )
    if payload.pending_image_job_id:
        if payload.media_ids is not None:
            # Flush detached media assets before late-bind inspection under autoflush=False.
            db.flush()
        try:
            # Reuse the already-locked MealLog so outer edits are preserved and
            # row_version is bumped at most once across the PATCH transaction.
            attach_image_generation_job_to_entity(
                db,
                family_id=membership.family_id,
                job_id=payload.pending_image_job_id,
                entity_type="meal_log",
                entity_id=meal_log.id,
                bump_parent=False,
                locked_target=meal_log,
            )
        except ValueError as exc:
            db.rollback()
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    if int(meal_log.row_version) == initial_row_version and not db.is_modified(meal_log, include_collections=False):
        bump_meal_log_collection(meal_log, user_id=user.id)
    log_activity(
        db,
        family_id=membership.family_id,
        actor_id=user.id,
        action=ActivityAction.UPDATE,
        entity_type="MealLog",
        entity_id=meal_log.id,
        summary=f"补充了{MEAL_TYPE_LABELS.get(meal_log.meal_type.value, meal_log.meal_type.value)}记录",
    )
    _commit_versioned_meal_log_session(
        db,
        family_id=membership.family_id,
        meal_log_id=meal_log.id,
    )
    db.refresh(meal_log)
    media_map = build_media_map(get_media_assets_for_entities(db, family_id=membership.family_id, entity_type="meal_log", entity_ids=[meal_log.id]))
    food_media_map = _load_meal_food_media_map(db, family_id=membership.family_id, logs=[meal_log])
    return serialize_meal_log(meal_log, media_map, food_media_map=food_media_map)


@router.get("/api/meal-logs/{meal_log_id}/deletion-check", response_model=MealLogDeletionCheckOut)
def get_meal_log_deletion_check(
    meal_log_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> MealLogDeletionCheckOut:
    user, membership = auth
    try:
        return check_meal_log_deletion(
            db,
            family_id=membership.family_id,
            meal_log_id=meal_log_id,
            actor_user_id=user.id,
            user_role=membership.role,
        )
    except EntityDeletionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="餐食记录不存在或不属于当前家庭",
        ) from exc


@router.delete("/api/meal-logs/{meal_log_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
def delete_meal_log(
    meal_log_id: str,
    expected_row_version: int = Query(..., ge=1),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> None:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    try:
        delete_meal_log_with_guard(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            meal_log_id=meal_log_id,
            expected_row_version=expected_row_version,
        )
    except MealLogConflictError as exc:
        db.rollback()
        _raise_meal_log_conflict(
            db,
            family_id=family_id,
            meal_log_id=meal_log_id,
            exc=exc,
        )
    except StaleDataError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=build_meal_log_conflict_detail(
                db,
                family_id=family_id,
                meal_log_id=meal_log_id,
                code=MEAL_LOG_STALE_CODE,
                recovery_hint=MEAL_LOG_STALE_RECOVERY_HINT,
            ),
        ) from exc
    _commit_versioned_meal_log_session(
        db,
        family_id=family_id,
        meal_log_id=meal_log_id,
    )
    return None
