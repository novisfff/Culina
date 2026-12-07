from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.core.deps import get_current_auth
from app.core.enums import MealType
from app.core.utils import utcnow
from app.db.session import get_db
from app.db.transactions import commit_session
from app.models.domain import AIOperation, MealLogRecordOperation
from app.repos.meal_log_candidates import list_meal_log_candidates, serialize_meal_log_candidates
from app.repos.meal_log_record_operations import MealRecordIdempotencyError
from app.schemas.meal_recording import (
    MealLogCandidateOut,
    MealLogRecordOperationSummaryOut,
    RecordMealRequest,
    RecordMealResponse,
    RevertMealRecordResponse,
)
from app.services.ai_revert.coordinator import AIRevertCoordinator
from app.services.ai_revert.errors import AIRevertError
from app.services.meal_log_record_history import (
    MealRecordHistoryError,
    MealRecordHistoryNotFoundError,
    MealRecordHistoryPermissionError,
    list_active_record_operations,
    revert_record_operation,
)
from app.services.food_plan_locking import FoodPlanConflict, food_plan_conflict_detail
from app.services.ingredient_inventory_state import PresenceStateRequiredError
from app.services.inventory_versions import InventoryConflictError, conflict_detail as inventory_conflict_detail
from app.services.meal_log_references import MealLogReferenceError
from app.services.meal_log_versions import (
    MEAL_LOG_NOT_FOUND_CODE,
    MEAL_LOG_STALE_CODE,
    MEAL_LOG_STALE_RECOVERY_HINT,
    MealLogConflictError,
    build_meal_log_conflict_detail,
)
from app.services.meal_recording import (
    MealRecordValidationError,
    record_meal,
)

router = APIRouter(tags=["meal-log-recording"])


def _raise_meal_log_conflict(
    db: Session,
    *,
    family_id: str,
    meal_log_id: str | None,
    exc: MealLogConflictError,
) -> None:
    if exc.code == MEAL_LOG_NOT_FOUND_CODE or meal_log_id is None:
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


@router.get("/api/meal-logs/candidates", response_model=list[MealLogCandidateOut])
def get_meal_log_candidates(
    date: date = Query(...),
    meal_type: MealType = Query(...),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[dict]:
    _, membership = auth
    meal_logs = list_meal_log_candidates(
        db,
        family_id=membership.family_id,
        meal_date=date,
        meal_type=meal_type,
    )
    return serialize_meal_log_candidates(
        db,
        family_id=membership.family_id,
        meal_logs=meal_logs,
    )


@router.get(
    "/api/meal-logs/record-operations",
    response_model=list[MealLogRecordOperationSummaryOut],
)
def get_active_record_operations(
    active: bool = Query(...),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[MealLogRecordOperationSummaryOut]:
    if not active:
        return []
    user, membership = auth
    return list_active_record_operations(
        db,
        family_id=membership.family_id,
        actor_user_id=user.id,
        user_role=membership.role,
        now=utcnow(),
    )


@dataclass(frozen=True, slots=True)
class _LinkedAIMealOperationRef:
    id: str
    status: str
    revert_blocked_code: str | None
    revert_request_id: str | None


def _context_owns_meal_record_operation(revert_context_json: object, operation_id: str) -> bool:
    return (
        isinstance(revert_context_json, dict)
        and revert_context_json.get("meal_log_record_operation_id") == operation_id
    )


def _find_linked_ai_meal_operation(
    db: Session,
    *,
    family_id: str,
    operation_id: str,
) -> _LinkedAIMealOperationRef | None:
    """Unlocked discovery of any AI operation owning this MealLogRecordOperation.

    Checks both exact `client_request_id` and stripped `ai:` prefix (matching
    `meal_logs.py`'s `f"ai:{operation_idempotency_key}"`) via the unique index,
    then falls back to a lightweight scalar-projected window scan.
    """
    op_meta = db.execute(
        select(
            MealLogRecordOperation.client_request_id,
            MealLogRecordOperation.applied_at,
            MealLogRecordOperation.revertible_until,
        ).where(
            MealLogRecordOperation.family_id == family_id,
            MealLogRecordOperation.id == operation_id,
        )
    ).first()
    if op_meta is None:
        return None
    client_request_id, applied_at, revertible_until = op_meta
    if client_request_id:
        candidate_keys = (
            (client_request_id, client_request_id.removeprefix("ai:"))
            if client_request_id.startswith("ai:")
            else (client_request_id,)
        )
        fast_rows = db.execute(
            select(
                AIOperation.id,
                AIOperation.status,
                AIOperation.revert_blocked_code,
                AIOperation.revert_request_id,
                AIOperation.revert_adapter_key,
                AIOperation.revert_context_json,
            ).where(
                AIOperation.family_id == family_id,
                AIOperation.idempotency_key.in_(candidate_keys),
            )
        ).all()
        for fast in fast_rows:
            if (
                fast.revert_adapter_key == "meal_log.simple_create.v1"
                and _context_owns_meal_record_operation(fast.revert_context_json, operation_id)
            ):
                return _LinkedAIMealOperationRef(
                    id=fast.id,
                    status=fast.status,
                    revert_blocked_code=fast.revert_blocked_code,
                    revert_request_id=fast.revert_request_id,
                )

    time_filters = []
    if revertible_until is not None:
        time_filters.append(
            AIOperation.revertible_until.between(
                revertible_until - timedelta(seconds=5),
                revertible_until + timedelta(seconds=5),
            )
        )
    if applied_at is not None:
        time_filters.append(
            AIOperation.completed_at.between(
                applied_at - timedelta(minutes=10),
                applied_at + timedelta(minutes=10),
            )
        )
    fallback_stmt = (
        select(
            AIOperation.id,
            AIOperation.status,
            AIOperation.revert_blocked_code,
            AIOperation.revert_request_id,
            AIOperation.revert_context_json,
        )
        .where(
            AIOperation.family_id == family_id,
            AIOperation.revert_adapter_key == "meal_log.simple_create.v1",
            *([or_(*time_filters)] if time_filters else []),
        )
        .order_by(AIOperation.created_at.desc(), AIOperation.id.desc())
    )
    for row in db.execute(fallback_stmt):
        if _context_owns_meal_record_operation(row.revert_context_json, operation_id):
            return _LinkedAIMealOperationRef(
                id=row.id,
                status=row.status,
                revert_blocked_code=row.revert_blocked_code,
                revert_request_id=row.revert_request_id,
            )
    return None


def _raise_mapped_meal_ai_revert_error(db: Session, exc: AIRevertError) -> None:
    if exc.permanent_block:
        commit_session(db)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "meal_record_target_changed", "message": exc.message},
        ) from exc
    db.rollback()
    if exc.code == "revert_forbidden":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "meal_record_revert_forbidden", "message": "只有操作者或家庭管理员可以撤销"},
        ) from exc
    if exc.code == "revert_expired":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "meal_record_revert_expired", "message": "撤销时限已过，无法撤销"},
        ) from exc
    raise HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    ) from exc


@router.post(
    "/api/meal-logs/record-operations/{operation_id}/revert",
    response_model=RevertMealRecordResponse,
)
def post_revert_record_operation(
    operation_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> RevertMealRecordResponse:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    user_role = membership.role
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    now = utcnow()
    linked_ai_op = _find_linked_ai_meal_operation(
        db,
        family_id=family_id,
        operation_id=operation_id,
    )
    if linked_ai_op is not None:
        linked_ai_op_id = linked_ai_op.id
        revert_request_id = (
            linked_ai_op.revert_request_id
            if (linked_ai_op.status == "reverted" or linked_ai_op.revert_blocked_code)
            and linked_ai_op.revert_request_id
            else f"meal-record-op-revert:{operation_id}"
        )
        if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
            db.rollback()
        try:
            AIRevertCoordinator.revert(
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
                    and latest_ai_op.status == "reverted"
                    and not latest_ai_op.revert_blocked_code
                    and latest_ai_op.revert_request_id
                    and latest_ai_op.revert_request_id != revert_request_id
                ):
                    latest_req_id = latest_ai_op.revert_request_id
                    db.rollback()
                    try:
                        AIRevertCoordinator.revert(
                            db,
                            family_id=family_id,
                            actor_user_id=user_id,
                            actor_role=user_role,
                            operation_id=linked_ai_op_id,
                            client_request_id=latest_req_id,
                            now=now,
                        )
                    except AIRevertError as retry_exc:
                        _raise_mapped_meal_ai_revert_error(db, retry_exc)
                else:
                    _raise_mapped_meal_ai_revert_error(db, exc)
            else:
                _raise_mapped_meal_ai_revert_error(db, exc)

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
            return RevertMealRecordResponse.model_validate(stored_revert)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "operation_not_revertible", "message": "操作撤销结果不可用"},
        )

    try:
        result = revert_record_operation(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            user_role=user_role,
            operation_id=operation_id,
            now=now,
            require_pristine_target=True,
        )
        commit_session(db)
        return result
    except MealRecordHistoryNotFoundError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except MealRecordHistoryPermissionError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except MealRecordHistoryError as exc:
        db.rollback()
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except Exception:
        db.rollback()
        raise


@router.post("/api/meal-logs/record", response_model=RecordMealResponse)
def post_record_meal(
    payload: RecordMealRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> RecordMealResponse:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    meal_log_id_for_conflict: str | None = (
        payload.target.meal_log_id if payload.target.kind == "existing" else None
    )
    try:
        result = record_meal(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            request=payload,
            now=utcnow(),
        )
        commit_session(db)
        return result
    except MealRecordIdempotencyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": exc.code,
                "message": exc.message,
                "current": None,
                "recovery_hint": "use_new_request_id",
            },
        ) from exc
    except MealRecordValidationError as exc:
        db.rollback()
        if exc.code == "meal_log_food_not_found":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": exc.code, "message": exc.message},
            ) from exc
        if exc.code == "food_archived":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": exc.code, "message": exc.message},
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except FoodPlanConflict as exc:
        db.rollback()
        status_code = (
            status.HTTP_404_NOT_FOUND
            if exc.code == "food_plan_item_not_found"
            else status.HTTP_409_CONFLICT
        )
        raise HTTPException(
            status_code=status_code,
            detail=food_plan_conflict_detail(exc),
        ) from exc
    except MealLogReferenceError as exc:
        db.rollback()
        status_code = (
            status.HTTP_404_NOT_FOUND
            if exc.code in {"meal_log_food_not_found", "meal_log_participant_not_found"}
            else status.HTTP_422_UNPROCESSABLE_ENTITY
        )
        raise HTTPException(
            status_code=status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except MealLogConflictError as exc:
        db.rollback()
        _raise_meal_log_conflict(
            db,
            family_id=family_id,
            meal_log_id=meal_log_id_for_conflict,
            exc=exc,
        )
    except InventoryConflictError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=inventory_conflict_detail(exc),
        ) from exc
    except PresenceStateRequiredError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "presence_state_required", "message": str(exc)},
        ) from exc
    except StaleDataError as exc:
        db.rollback()
        if meal_log_id_for_conflict is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": MEAL_LOG_STALE_CODE,
                    "message": "这顿饭刚被家人更新，请刷新后确认",
                    "current": None,
                    "recovery_hint": MEAL_LOG_STALE_RECOVERY_HINT,
                },
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=build_meal_log_conflict_detail(
                db,
                family_id=family_id,
                meal_log_id=meal_log_id_for_conflict,
                code=MEAL_LOG_STALE_CODE,
                recovery_hint=MEAL_LOG_STALE_RECOVERY_HINT,
            ),
        ) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
