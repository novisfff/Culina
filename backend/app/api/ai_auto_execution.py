from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.deps import get_current_auth
from app.core.utils import utcnow
from app.db.session import get_db
from app.db.transactions import commit_session
from app.schemas.ai_auto_execution import (
    AIRevertConflictDetailDTO,
    AIRevertRequest,
    AIRevertResponseDTO,
)
from app.services.ai_operations.result_projection import serialize_ai_operation_result_projection
from app.services.ai_revert.coordinator import AIRevertCoordinator
from app.services.ai_revert.errors import AIRevertError
from app.services.ai_revert.types import AIRevertResponse


router = APIRouter(tags=["ai-auto-execution"])


def _revert_response_dto(response: AIRevertResponse) -> AIRevertResponseDTO:
    return AIRevertResponseDTO(
        projection=serialize_ai_operation_result_projection(response.projection),
        result_card=response.result_card,
        cache_scopes=list(response.cache_scopes),
        server_now=response.server_now,
        replayed=response.replayed,
    )


def _permanent_revert_conflict(exc: AIRevertError) -> HTTPException:
    if exc.response is None:
        raise RuntimeError("permanent AI revert conflict is missing its public response")
    response = _revert_response_dto(exc.response)
    detail = AIRevertConflictDetailDTO(
        **response.model_dump(),
        code=exc.code,
        message=exc.message,
    )
    return HTTPException(status_code=exc.status_code, detail=detail.model_dump(mode="json"))


@router.post(
    "/api/ai/operations/{operation_id}/revert",
    response_model=AIRevertResponseDTO,
)
def revert_ai_operation(
    operation_id: str,
    payload: AIRevertRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> AIRevertResponseDTO:
    user, membership = auth
    user_id = user.id
    family_id = membership.family_id
    user_role = membership.role
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        result = AIRevertCoordinator.revert(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            actor_role=user_role,
            operation_id=operation_id,
            client_request_id=payload.client_request_id,
            now=utcnow(),
        )
    except AIRevertError as exc:
        if exc.permanent_block and exc.response is not None:
            commit_session(db)
            exc.response = AIRevertCoordinator.hydrate_response(
                exc.response,
                server_now=utcnow(),
            )
            raise _permanent_revert_conflict(exc) from exc
        db.rollback()
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except Exception:
        db.rollback()
        raise
    commit_session(db)
    return _revert_response_dto(
        AIRevertCoordinator.hydrate_response(result, server_now=utcnow())
    )
