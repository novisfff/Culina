from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.ai_common import (
    ai_sse_response_headers,
    build_ai_service,
    commit_ai_session,
    discard_transient_chat_history,
    encode_ai_sse_event,
    finalize_chat_response,
    logger,
    project_and_encode_sse_event,
)
from app.api.ai_contracts import get_ai_draft_contract_capabilities
from app.core.deps import get_current_auth
from app.db.session import get_db
from app.schemas.ai import (
    AIChatRequest,
    AIChatResponse,
    AIRunCancellationResponse,
    AIRunRetryRequest,
    AIRunSteerRequest,
    AIRunSteerResponse,
    GenerateRecipeDraftRequest,
    GenerateRecipeDraftResponse,
)
from app.services.ai_contracts.draft_contracts import (
    ClientContractUpgradeRequired,
    DraftContractCapabilities,
)
from app.services.ai_contracts.errors import AIConflictError

router = APIRouter()


@router.post("/api/ai/chat", response_model=AIChatResponse)
def chat_ai(
    payload: AIChatRequest,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        result = build_ai_service(db).chat(
            family_id=membership.family_id,
            user_id=user.id,
            message=payload.message,
            conversation_id=payload.conversation_id,
            client_message_id=payload.client_message_id,
            client_run_id=payload.client_run_id,
            quick_task=payload.quick_task,
            subject=payload.subject.model_dump() if payload.subject else {},
            attachments=[attachment.model_dump() for attachment in payload.attachments],
            thinking_tier=payload.thinking_tier,
            generation_contracts=capabilities.values,
        )
    except ClientContractUpgradeRequired as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except AIConflictError as exc:
        logger.warning(
            "AI chat request rejected status=409 family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s error=%s",
            membership.family_id,
            user.id,
            payload.conversation_id,
            payload.client_message_id,
            payload.client_run_id,
            len(payload.message or ""),
            exc,
        )
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        logger.warning(
            "AI chat request rejected status=400 family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s error=%s",
            membership.family_id,
            user.id,
            payload.conversation_id,
            payload.client_message_id,
            payload.client_run_id,
            len(payload.message or ""),
            exc,
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except LookupError as exc:
        logger.warning(
            "AI chat request rejected status=404 family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s error=%s",
            membership.family_id,
            user.id,
            payload.conversation_id,
            payload.client_message_id,
            payload.client_run_id,
            len(payload.message or ""),
            exc,
        )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception:
        logger.exception(
            "AI chat request failed family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s",
            membership.family_id,
            user.id,
            payload.conversation_id,
            payload.client_message_id,
            payload.client_run_id,
            len(payload.message or ""),
        )
        raise
    if not payload.persist_history:
        discard_transient_chat_history(db, family_id=membership.family_id, response=result)
    return finalize_chat_response(
        db,
        response,
        family_id=membership.family_id,
        result=result,
        capabilities=capabilities,
    )


@router.post("/api/ai/chat/stream")
def stream_chat_ai(
    payload: AIChatRequest,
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
            for event, data in service.stream_chat(
                family_id=family_id,
                user_id=user_id,
                message=payload.message,
                conversation_id=payload.conversation_id,
                client_message_id=payload.client_message_id,
                client_run_id=payload.client_run_id,
                quick_task=payload.quick_task,
                subject=payload.subject.model_dump() if payload.subject else {},
                attachments=[attachment.model_dump() for attachment in payload.attachments],
                thinking_tier=payload.thinking_tier,
                generation_contracts=capabilities.values,
                discard_history_on_terminal=not payload.persist_history,
                emit_timeline_prelude=True,
            ):
                if event == "response" and db.in_transaction():
                    commit_ai_session(db)
                yield project_and_encode_sse_event(
                    db_bind,
                    family_id=family_id,
                    event=event,
                    data=data,
                    capabilities=capabilities,
                    include_event_id=True,
                )
        except ClientContractUpgradeRequired as exc:
            yield encode_ai_sse_event("error", {"detail": exc.to_detail(), "status": 409}, include_event_id=True)
            return
        except AIConflictError as exc:
            logger.warning(
                "AI stream chat request rejected status=409 family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s error=%s",
                family_id,
                user_id,
                payload.conversation_id,
                payload.client_message_id,
                payload.client_run_id,
                len(payload.message or ""),
                exc,
            )
            yield encode_ai_sse_event("error", {"detail": str(exc), "status": 409}, include_event_id=True)
            return
        except ValueError as exc:
            logger.warning(
                "AI stream chat request rejected status=400 family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s error=%s",
                family_id,
                user_id,
                payload.conversation_id,
                payload.client_message_id,
                payload.client_run_id,
                len(payload.message or ""),
                exc,
            )
            yield encode_ai_sse_event("error", {"detail": str(exc), "status": 400}, include_event_id=True)
            return
        except LookupError as exc:
            logger.warning(
                "AI stream chat request rejected status=404 family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s error=%s",
                family_id,
                user_id,
                payload.conversation_id,
                payload.client_message_id,
                payload.client_run_id,
                len(payload.message or ""),
                exc,
            )
            yield encode_ai_sse_event("error", {"detail": str(exc), "status": 404}, include_event_id=True)
            return
        except Exception:
            logger.exception(
                "AI stream chat request failed family_id=%s user_id=%s conversation_id=%s client_message_id=%s client_run_id=%s message_length=%s",
                family_id,
                user_id,
                payload.conversation_id,
                payload.client_message_id,
                payload.client_run_id,
                len(payload.message or ""),
            )
            yield encode_ai_sse_event(
                "error",
                {"detail": "AI 服务暂时不可用，请稍后重试。", "status": 500},
                include_event_id=True,
            )
            return

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers=ai_sse_response_headers(),
    )


@router.post("/api/ai/runs/{run_id}/cancel", response_model=AIRunCancellationResponse)
def cancel_ai_run(
    run_id: str,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    service = build_ai_service(db)
    try:
        service.record_run_cancellation(family_id=membership.family_id, user_id=user.id, run_id=run_id)
        commit_ai_session(db)
        result = service.apply_run_cancellation(family_id=membership.family_id, user_id=user.id, run_id=run_id)
        commit_ai_session(db)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if result["outcome"] == "run_not_cancellable":
        run_status = result["run"]["status"] if isinstance(result.get("run"), dict) else ""
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "run_not_cancellable",
                "run_status": run_status,
                "recovery_hint": "refresh",
            },
        )
    response.status_code = (
        status.HTTP_202_ACCEPTED
        if result["outcome"] == "cancel_requested"
        else status.HTTP_200_OK
    )
    return result


@router.post("/api/ai/runs/{run_id}/steer", response_model=AIRunSteerResponse)
def steer_ai_run(
    run_id: str,
    payload: AIRunSteerRequest,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        result = build_ai_service(db).enqueue_run_steer(
            family_id=membership.family_id,
            user_id=user.id,
            run_id=run_id,
            content=payload.content,
            client_message_id=payload.client_message_id,
        )
        if result.get("outcome") != "run_not_steerable":
            commit_ai_session(db)
        else:
            db.rollback()
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AIConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    if result.get("outcome") == "run_not_steerable":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "run_not_steerable",
                "run_status": str(result.get("run_status") or ""),
                "recovery_hint": "refresh",
            },
        )
    response.status_code = int(result.get("http_status") or status.HTTP_202_ACCEPTED)
    return {
        "outcome": result["outcome"],
        "steer": result["steer"],
        "run": result["run"],
    }


@router.get("/api/ai/runs/{run_id}/cancellation", response_model=AIRunCancellationResponse)
def get_ai_run_cancellation(
    run_id: str,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        result = build_ai_service(db).get_run_cancellation(
            family_id=membership.family_id,
            user_id=user.id,
            run_id=run_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if result["outcome"] == "run_not_cancellable":
        run_status = result["run"]["status"] if isinstance(result.get("run"), dict) else ""
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "run_not_cancellable",
                "run_status": run_status,
                "recovery_hint": "refresh",
            },
        )
    response.status_code = (
        status.HTTP_202_ACCEPTED
        if result["outcome"] == "cancel_requested"
        else status.HTTP_200_OK
    )
    return result


@router.post("/api/ai/runs/{run_id}/retry", response_model=AIChatResponse)
def retry_ai_run(
    run_id: str,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        result = build_ai_service(db).retry_run(
            family_id=membership.family_id,
            user_id=user.id,
            run_id=run_id,
            generation_contracts=capabilities.values,
        )
    except ClientContractUpgradeRequired as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AIConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return finalize_chat_response(
        db,
        response,
        family_id=membership.family_id,
        result=result,
        capabilities=capabilities,
    )


@router.post("/api/ai/runs/{run_id}/retry/stream")
def stream_retry_ai_run(
    run_id: str,
    payload: AIRunRetryRequest | None = Body(default=None),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> StreamingResponse:
    user, membership = auth
    family_id = membership.family_id
    user_id = user.id
    service = build_ai_service(db)
    try:
        mode, prepared = service.prepare_retry_run(
            family_id=family_id,
            user_id=user_id,
            run_id=run_id,
        )
    except ClientContractUpgradeRequired as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except LookupError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AIConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    if mode == "draft_replay":
        commit_ai_session(db)
    else:
        # Release any FOR UPDATE row lock held during draft recovery inspection
        # before entering the streaming chat lifecycle.
        db.rollback()

    db_bind = db.get_bind()
    client_run_id = payload.client_run_id if payload else None
    thinking_tier = payload.thinking_tier if payload else None

    def generate():
        try:
            if mode == "draft_replay":
                yield project_and_encode_sse_event(
                    db_bind,
                    family_id=family_id,
                    event="response",
                    data=prepared,
                    capabilities=capabilities,
                    include_event_id=True,
                )
                return

            stream_service = build_ai_service(db)
            for event, data in stream_service.stream_chat(
                family_id=family_id,
                user_id=user_id,
                message=prepared["message"],
                conversation_id=prepared["conversation_id"],
                client_message_id=prepared["client_message_id"],
                client_run_id=client_run_id,
                quick_task=prepared["quick_task"],
                subject=prepared["subject"],
                thinking_tier=thinking_tier,
                generation_contracts=capabilities.values,
                emit_timeline_prelude=True,
            ):
                if event == "response" and db.in_transaction():
                    commit_ai_session(db)
                yield project_and_encode_sse_event(
                    db_bind,
                    family_id=family_id,
                    event=event,
                    data=data,
                    capabilities=capabilities,
                    include_event_id=True,
                )
        except ClientContractUpgradeRequired as exc:
            db.rollback()
            yield encode_ai_sse_event("error", {"detail": exc.to_detail(), "status": 409}, include_event_id=True)
            return
        except AIConflictError as exc:
            db.rollback()
            logger.warning(
                "AI stream retry request rejected status=409 family_id=%s user_id=%s source_run_id=%s client_run_id=%s error=%s",
                family_id,
                user_id,
                run_id,
                client_run_id,
                exc,
            )
            yield encode_ai_sse_event("error", {"detail": str(exc), "status": 409}, include_event_id=True)
            return
        except ValueError as exc:
            db.rollback()
            logger.warning(
                "AI stream retry request rejected status=409 family_id=%s user_id=%s source_run_id=%s client_run_id=%s error=%s",
                family_id,
                user_id,
                run_id,
                client_run_id,
                exc,
            )
            yield encode_ai_sse_event("error", {"detail": str(exc), "status": 409}, include_event_id=True)
            return
        except LookupError as exc:
            db.rollback()
            logger.warning(
                "AI stream retry request rejected status=404 family_id=%s user_id=%s source_run_id=%s client_run_id=%s error=%s",
                family_id,
                user_id,
                run_id,
                client_run_id,
                exc,
            )
            yield encode_ai_sse_event("error", {"detail": str(exc), "status": 404}, include_event_id=True)
            return
        except Exception:
            db.rollback()
            logger.exception(
                "AI stream retry request failed family_id=%s user_id=%s source_run_id=%s client_run_id=%s",
                family_id,
                user_id,
                run_id,
                client_run_id,
            )
            yield encode_ai_sse_event(
                "error",
                {"detail": "AI 服务暂时不可用，请稍后重试。", "status": 500},
                include_event_id=True,
            )
            return

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers=ai_sse_response_headers(),
    )


@router.post("/api/ai/messages/{message_id}/parts/{part_id}/regenerate", response_model=AIChatResponse)
def regenerate_ai_message_part(
    message_id: str,
    part_id: str,
    response: Response,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
    capabilities: DraftContractCapabilities = Depends(get_ai_draft_contract_capabilities),
) -> dict:
    user, membership = auth
    try:
        result = build_ai_service(db).regenerate_part(
            family_id=membership.family_id,
            user_id=user.id,
            message_id=message_id,
            part_id=part_id,
            generation_contracts=capabilities.values,
        )
    except ClientContractUpgradeRequired as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.to_detail()) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AIConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return finalize_chat_response(
        db,
        response,
        family_id=membership.family_id,
        result=result,
        capabilities=capabilities,
    )


@router.post("/api/ai/recipes/draft", response_model=GenerateRecipeDraftResponse)
def generate_recipe_draft(
    payload: GenerateRecipeDraftRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    has_minimum_input = bool(
        payload.title.strip()
        or payload.prompt.strip()
        or payload.ingredient_ids
        or any(item.strip() for item in payload.extra_ingredients)
    )
    if not has_minimum_input:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请先填写菜名、添加至少一个食材，或写一句补充说明。",
        )
    user, membership = auth
    result = build_ai_service(db).generate_recipe_draft(
        family_id=membership.family_id,
        user_id=user.id,
        prompt=payload.prompt,
        subject={
            "title": payload.title,
            "ingredientIds": payload.ingredient_ids,
            "extraIngredients": payload.extra_ingredients,
            "servings": payload.servings,
            "prepMinutes": payload.prep_minutes,
            "difficulty": payload.difficulty.value if payload.difficulty else None,
            "sceneTags": payload.scene_tags,
        },
        generate_image=payload.generate_image,
    )
    commit_ai_session(db)
    return result
