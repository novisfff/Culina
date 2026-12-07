from __future__ import annotations

import copy

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.deps import get_current_auth
from app.core.utils import utcnow
from app.db.session import get_db
from app.db.transactions import commit_session
from app.schemas.ai_auto_execution import (
    AIAutoExecutionPreferenceOut,
    AIAutoExecutionPreferenceUpdateRequest,
    AIOperationResultProjectionOut,
    AIRevertConflictDetailDTO,
    AIRevertRequest,
    AIRevertResponseDTO,
    AIRevertibleOperationItemOut,
    AIRevertibleOperationsOut,
)
from app.services.ai_auto_execution.settings import (
    get_member_auto_execution_preference,
    update_member_auto_execution_preference,
)
from app.services.ai_contracts.access import require_ai_conversation_access
from app.services.ai_operations.result_projection import serialize_ai_operation_result_projection
from app.services.ai_revert.coordinator import AIRevertCoordinator
from app.services.ai_revert.errors import AIRevertError
from app.services.ai_revert.recent import list_conversation_revertible_operations
from app.services.ai_revert.types import AIRevertResponse


router = APIRouter(tags=["ai-auto-execution"])


def _revert_response_dto(response: AIRevertResponse) -> AIRevertResponseDTO:
    projection_out = AIOperationResultProjectionOut.model_validate(
        serialize_ai_operation_result_projection(response.projection)
    )
    # Keep embedded result_card.data UTC timestamps strictly byte-identical to
    # Pydantic's canonical JSON serialization (`Z` suffix) so fail-closed
    # frontend contract checks match `projection` and `result_card.data`.
    projection_json = projection_out.model_dump(mode="json")
    result_card = copy.deepcopy(response.result_card)
    if isinstance(result_card, dict) and isinstance(result_card.get("data"), dict):
        result_card["data"]["server_now"] = projection_json["server_now"]
        result_card["data"]["revertible_until"] = projection_json["revertible_until"]
    return AIRevertResponseDTO(
        projection=projection_out,
        result_card=result_card,
        cache_scopes=list(response.cache_scopes),
        server_now=response.server_now,
        replayed=response.replayed,
    )


def permanent_revert_conflict_exception(exc: AIRevertError) -> HTTPException:
    if exc.response is None:
        raise RuntimeError("permanent AI revert conflict is missing its public response")
    response = _revert_response_dto(exc.response)
    detail = AIRevertConflictDetailDTO(
        **response.model_dump(),
        code=exc.code,
        message=exc.message,
    )
    return HTTPException(status_code=exc.status_code, detail=detail.model_dump(mode="json"))


def _permanent_revert_conflict(exc: AIRevertError) -> HTTPException:
    return permanent_revert_conflict_exception(exc)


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


@router.get(
    "/api/ai/auto-execution/preference",
    response_model=AIAutoExecutionPreferenceOut,
)
def get_auto_execution_preference(
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> AIAutoExecutionPreferenceOut:
    user, membership = auth
    enabled, updated_at = get_member_auto_execution_preference(
        db,
        family_id=membership.family_id,
        user_id=user.id,
    )
    return AIAutoExecutionPreferenceOut(enabled=enabled, updated_at=updated_at)


@router.put(
    "/api/ai/auto-execution/preference",
    response_model=AIAutoExecutionPreferenceOut,
)
def update_auto_execution_preference(
    payload: AIAutoExecutionPreferenceUpdateRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> AIAutoExecutionPreferenceOut:
    user, membership = auth
    family_id = membership.family_id
    user_id = user.id
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        enabled, updated_at = update_member_auto_execution_preference(
            db,
            family_id=family_id,
            user_id=user_id,
            enabled=payload.enabled,
        )
    except PermissionError as exc:
        db.rollback()
        raise HTTPException(
            status_code=403,
            detail={"code": "member_inactive", "message": str(exc)},
        ) from exc
    except Exception:
        db.rollback()
        raise
    commit_session(db)
    return AIAutoExecutionPreferenceOut(enabled=enabled, updated_at=updated_at)


@router.get(
    "/api/ai/conversations/{conversation_id}/revertible-operations",
    response_model=AIRevertibleOperationsOut,
)
def get_conversation_revertible_operations(
    conversation_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> AIRevertibleOperationsOut:
    user, membership = auth
    try:
        require_ai_conversation_access(
            db,
            family_id=membership.family_id,
            conversation_id=conversation_id,
            user_id=user.id,
            capability="view",
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    now = utcnow()
    raw_items = list_conversation_revertible_operations(
        db,
        family_id=membership.family_id,
        conversation_id=conversation_id,
        actor_user_id=user.id,
        actor_role=membership.role,
        now=now,
    )
    return AIRevertibleOperationsOut(
        items=[AIRevertibleOperationItemOut.model_validate(item) for item in raw_items],
        server_now=now,
    )
