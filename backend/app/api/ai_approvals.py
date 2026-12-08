from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.ai_auto_execution import permanent_revert_conflict_exception
from app.api.ai_common import (
    ai_facade_attr,
    ai_sse_response_headers,
    ai_utcnow,
    apply_client_aware_headers,
    build_ai_service,
    commit_ai_session,
    encode_ai_sse_event,
    finalize_chat_response,
    logger,
    project_and_encode_sse_event,
    rehydrate_ai_media,
)
from app.api.ai_contracts import get_ai_draft_contract_capabilities
from app.core.deps import get_current_auth
from app.db.session import get_db
from app.schemas.ai import (
    AIApprovalDecisionRequest,
    AIApprovalDecisionResponse,
    AIApprovalRequestDTO,
    AIChangesetRevertRequest,
    AIChangesetRevertResponse,
    AIChatResponse,
    AIHumanInputResponseRequest,
)
from app.services.ai_client_projection import project_ai_decision_response
from app.services.ai_contracts.draft_contracts import (
    ClientContractUpgradeRequired,
    DraftContractCapabilities,
)
from app.services.ai_contracts.errors import AIConflictError, ChangesetCommitConflictError
from app.services.ai_operations.result_projection import hydrate_operation_result_server_now
from app.services.ai_revert.coordinator import AIRevertCoordinator
from app.services.ai_revert.errors import AIRevertError

router = APIRouter()


@router.get("/api/ai/conversations/{conversation_id}/approvals/pending", response_model=list[AIApprovalRequestDTO])
def list_pending_ai_approvals(
    conversation_id: str,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> list[dict]:
    user, membership = auth
    try:
        approvals = build_ai_service(db).pending_approvals(
            family_id=membership.family_id,
            user_id=user.id,
            conversation_id=conversation_id,
            viewer_capabilities=capabilities,
        )
    except ClientContractUpgradeRequired as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    apply_client_aware_headers(response)
    return rehydrate_ai_media(
        db,
        family_id=membership.family_id,
        payload=approvals,
    )


@router.post(
    "/api/ai/conversations/{conversation_id}/approvals/{approval_id}/decision",
    response_model=AIApprovalDecisionResponse,
)
def decide_ai_approval(
    conversation_id: str,
    approval_id: str,
    payload: AIApprovalDecisionRequest,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        result = build_ai_service(db).decide_approval(
            family_id=membership.family_id,
            user_id=user.id,
            conversation_id=conversation_id,
            approval_id=approval_id,
            decision=payload.decision,
            draft_version=payload.draft_version,
            changeset_version=getattr(payload, "changeset_version", None),
            values=payload.values,
            comment=payload.comment,
            generation_contracts=capabilities.values,
            viewer_capabilities=capabilities,
        )
    except ClientContractUpgradeRequired as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except ChangesetCommitConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except PermissionError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AIConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    commit_ai_session(db)
    apply_client_aware_headers(response)
    response_now = ai_utcnow()
    project_fn = ai_facade_attr("project_ai_decision_response", project_ai_decision_response)
    return rehydrate_ai_media(
        db,
        family_id=membership.family_id,
        payload=hydrate_operation_result_server_now(
            project_fn(result, capabilities),
            response_now,
        ),
    )


@router.post("/api/ai/conversations/{conversation_id}/human-input/{request_id}/response", response_model=AIChatResponse)
def respond_ai_human_input(
    conversation_id: str,
    request_id: str,
    payload: AIHumanInputResponseRequest,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        result = build_ai_service(db).respond_human_input(
            family_id=membership.family_id,
            user_id=user.id,
            conversation_id=conversation_id,
            request_id=request_id,
            selected_option_ids=payload.selected_option_ids,
            text=payload.text,
            generation_contracts=capabilities.values,
        )
    except ClientContractUpgradeRequired as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except AIConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return finalize_chat_response(
        db,
        response,
        family_id=membership.family_id,
        result=result,
        capabilities=capabilities,
    )


@router.post("/api/ai/conversations/{conversation_id}/human-input/{request_id}/response/stream")
def stream_ai_human_input_response(
    conversation_id: str,
    request_id: str,
    payload: AIHumanInputResponseRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> StreamingResponse:
    user, membership = auth
    family_id = membership.family_id
    user_id = user.id
    db_bind = db.get_bind()

    def generate():
        try:
            service = build_ai_service(db)
            for event, data in service.stream_human_input_response(
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                request_id=request_id,
                selected_option_ids=payload.selected_option_ids,
                text=payload.text,
                generation_contracts=capabilities.values,
            ):
                if event == "response" and db.in_transaction():
                    commit_ai_session(db)
                yield project_and_encode_sse_event(
                    db_bind,
                    family_id=family_id,
                    event=event,
                    data=data,
                    capabilities=capabilities,
                )
        except ClientContractUpgradeRequired as exc:
            yield encode_ai_sse_event("error", {"detail": exc.to_detail(), "status": 409})
            return
        except AIConflictError as exc:
            yield encode_ai_sse_event("error", {"detail": str(exc), "status": 409})
            return
        except ValueError as exc:
            yield encode_ai_sse_event("error", {"detail": str(exc), "status": 400})
            return
        except LookupError as exc:
            yield encode_ai_sse_event("error", {"detail": str(exc), "status": 404})
            return
        except Exception:
            logger.exception(
                "AI human input stream failed family_id=%s user_id=%s conversation_id=%s request_id=%s",
                family_id,
                user_id,
                conversation_id,
                request_id,
            )
            yield encode_ai_sse_event("error", {"detail": "AI 服务暂时不可用，请稍后重试。", "status": 500})
            return

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers=ai_sse_response_headers(),
    )


@router.post("/api/ai/conversations/{conversation_id}/approvals/{approval_id}/decision/stream")
def stream_ai_approval_decision(
    conversation_id: str,
    approval_id: str,
    payload: AIApprovalDecisionRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> StreamingResponse:
    user, membership = auth
    family_id = membership.family_id
    user_id = user.id
    db_bind = db.get_bind()

    def generate():
        try:
            service = build_ai_service(db)
            for event, data in service.stream_approval_decision(
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                approval_id=approval_id,
                decision=payload.decision,
                draft_version=payload.draft_version,
                changeset_version=getattr(payload, "changeset_version", None),
                values=payload.values,
                comment=payload.comment,
                generation_contracts=capabilities.values,
                viewer_capabilities=capabilities,
            ):
                if event == "response" and db.in_transaction():
                    commit_ai_session(db)
                yield project_and_encode_sse_event(
                    db_bind,
                    family_id=family_id,
                    event=event,
                    data=data,
                    capabilities=capabilities,
                )
        except ClientContractUpgradeRequired as exc:
            yield encode_ai_sse_event("error", {"detail": exc.to_detail(), "status": 409})
            return
        except ChangesetCommitConflictError as exc:
            if db.in_transaction():
                db.rollback()
            yield encode_ai_sse_event("error", {"detail": exc.to_detail(), "status": 409})
            return
        except PermissionError as exc:
            if db.in_transaction():
                db.rollback()
            yield encode_ai_sse_event("error", {"detail": str(exc), "status": 403})
            return
        except LookupError as exc:
            yield encode_ai_sse_event("error", {"detail": str(exc), "status": 404})
            return
        except AIConflictError as exc:
            yield encode_ai_sse_event("error", {"detail": str(exc), "status": 409})
            return
        except ValueError as exc:
            yield encode_ai_sse_event("error", {"detail": str(exc), "status": 409})
            return
        except Exception:
            logger.exception(
                "AI approval decision stream failed family_id=%s user_id=%s conversation_id=%s approval_id=%s",
                family_id,
                user_id,
                conversation_id,
                approval_id,
            )
            yield encode_ai_sse_event("error", {"detail": "AI 服务暂时不可用，请稍后重试。", "status": 500})
            return

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers=ai_sse_response_headers(),
    )


@router.post("/api/ai/changesets/{changeset_id}/revert", response_model=AIChangesetRevertResponse)
def revert_ai_changeset(
    changeset_id: str,
    payload: AIChangesetRevertRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()
    try:
        result = build_ai_service(db).revert_changeset(
            family_id=membership.family_id,
            actor_user_id=user.id,
            actor_role=membership.role,
            changeset_id=changeset_id,
            client_request_id=payload.client_request_id,
        )
    except AIRevertError as exc:
        if exc.permanent_block:
            commit_ai_session(db)
            if exc.response is not None:
                exc.response = AIRevertCoordinator.hydrate_response(
                    exc.response,
                    server_now=ai_utcnow(),
                )
                raise permanent_revert_conflict_exception(exc) from exc
        else:
            db.rollback()
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except LookupError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise
    commit_ai_session(db)
    response_now = ai_utcnow()
    result["server_now"] = response_now
    if isinstance(result.get("result_card"), dict):
        result["result_card"] = hydrate_operation_result_server_now(
            result["result_card"],
            response_now,
        )
    return result
