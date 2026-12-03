from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Awaitable, Callable

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.encoders import jsonable_encoder
from fastapi.responses import Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai.runtime.factory import (
    FamilyChatProviderFactory,
    RevisionBoundFamilyChatProviderFactory,
)
from app.ai.workspace_service import AIApplicationService
from app.core.deps import bearer_scheme, get_current_auth
from app.core.security import AccessTokenInvalid, decode_access_token
from app.core.utils import create_id, utcnow
from app.db.session import SessionLocal, get_db
from app.db.transactions import commit_session
from app.models.domain import Membership, User
from app.repos.auth import get_active_membership, get_user_by_id
from app.services.auth_sessions import get_active_auth_session
from app.schemas.ai_audio import (
    AudioTranscriptionResponse,
    CookingAssistantVoiceStreamRequest,
    CookingRealtimeSessionRequest,
    CookingRealtimeSessionResponse,
    SpeechRequest as SpeechApiRequest,
)
from app.services.ai_audio.cooking_voice_stream import (
    stream_cooking_assistant_voice_events,
)
from app.services.ai_audio.providers import audio_capability_error
from app.services.ai_audio.realtime import (
    RealtimeVoiceSessionState,
    realtime_voice_session_store,
)
from app.services.ai_audio.schemas import (
    CookingRealtimeSessionRequest as ServiceCookingRealtimeSessionRequest,
    SpeechRequest,
    TranscriptionRequest,
)
from app.services.ai_audio.service import AIAudioService
from app.services.ai_audio.speech import sanitize_speech_text
from app.services.ai_audio.transcription import read_audio_upload
from app.services.family_model_settings.errors import FamilyModelSettingsError
from app.services.access_tickets import (
    AccessTicketInvalid,
    decode_realtime_websocket_ticket,
)


router = APIRouter(prefix="/api/ai", tags=["ai-audio"])


def get_ai_audio_service(
    db: Session = Depends(get_db),
    auth: tuple[User, Membership] = Depends(get_current_auth),
) -> AIAudioService:
    user, membership = auth
    return AIAudioService(
        db,
        family_id=membership.family_id,
        user_id=user.id,
    )


REALTIME_WEBSOCKET_SUBPROTOCOL = "culina-realtime"
REALTIME_TICKET_SUBPROTOCOL_PREFIX = "culina-ticket."


def _websocket_ticket(websocket: WebSocket) -> str | None:
    offered = [
        item.strip()
        for item in websocket.headers.get("sec-websocket-protocol", "").split(",")
    ]
    if REALTIME_WEBSOCKET_SUBPROTOCOL not in offered:
        return None
    ticket_protocol = next(
        (
            item
            for item in offered
            if item.startswith(REALTIME_TICKET_SUBPROTOCOL_PREFIX)
        ),
        None,
    )
    if ticket_protocol is None:
        return None
    return ticket_protocol.removeprefix(REALTIME_TICKET_SUBPROTOCOL_PREFIX) or None


def _validate_cooking_subject(subject: dict) -> None:
    extra = subject.get("extra") if isinstance(subject, dict) else None
    if (
        subject.get("source") != "recipe_cook_page"
        or not isinstance(extra, dict)
        or extra.get("surface") != "recipe_cook_page"
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid cooking voice subject",
        )


def _sse_event(event_type: str, data: dict) -> str:
    return (
        f"event: {event_type}\n"
        f"data: {json.dumps(jsonable_encoder(data), ensure_ascii=False)}\n\n"
    )


def _decode_audio_event(event: dict) -> tuple[bytes, str, str]:
    data = str(event.get("data") or "")
    if not data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Voice audio payload is empty",
        )
    content_type = str(event.get("mime_type") or "audio/webm")
    if data.startswith("data:"):
        header, _, data = data.partition(",")
        if ";" in header:
            content_type = header.removeprefix("data:").split(";", 1)[0] or content_type
    try:
        audio_bytes = base64.b64decode(data, validate=True)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Voice audio payload is invalid",
        ) from exc
    return audio_bytes, content_type, str(event.get("filename") or "voice.webm")


def _with_turn_id(payload: dict, *, turn_id: str, expose_turn_id: bool) -> dict:
    return {**payload, "turn_id": turn_id} if expose_turn_id and turn_id else payload


def _is_sqlite_static_pool(bind: object) -> bool:
    return (
        getattr(getattr(bind, "dialect", None), "name", None) == "sqlite"
        and isinstance(getattr(bind, "pool", None), StaticPool)
    )


def _verify_live_ws_auth_sync(
    session_factory: Callable[[], Session],
    *,
    auth_session_id: str | None,
    user_id: str,
    family_id: str,
) -> tuple[int, str] | None:
    """Re-check auth session, active membership, and must_change_password in a short DB session.

    Returns ``None`` when the caller is still authorized, or ``(ws_close_code, user_message)``
    when the session/member has been revoked, disabled, removed, or flagged for forced password change.
    """
    with session_factory() as check_db:
        if auth_session_id is not None:
            if (
                get_active_auth_session(
                    check_db,
                    session_id=auth_session_id,
                    user_id=user_id,
                )
                is None
            ):
                return 4401, "登录已失效，请重新登录"
        live_user = get_user_by_id(check_db, user_id)
        live_membership = get_active_membership(check_db, user_id)
        if live_user is None or live_membership is None:
            return 4401, "账号或家庭成员身份已失效，请重新登录"
        if getattr(live_user, "must_change_password", False):
            return 4403, "请先修改密码后再继续使用"
        if live_membership.family_id != family_id:
            return 4403, "家庭权限已变更，请重新连接"
    return None


def _session_factory_for_db(db: Session) -> tuple[Callable[[], Session], bool]:
    get_bind = getattr(db, "get_bind", None)
    if not callable(get_bind):
        return SessionLocal, False
    bind = get_bind()
    return (
        sessionmaker(bind=bind, autoflush=False, autocommit=False, future=True, class_=Session),
        _is_sqlite_static_pool(bind),
    )


async def _transcribe_voice_event(
    event: dict,
    *,
    session: RealtimeVoiceSessionState,
    audio_upload_max_bytes: int,
    resolve_realtime_provider: Callable[[], Awaitable[object]],
    send_json: Callable[[dict], Awaitable[None]],
    turn_id: str,
    expose_turn_id: bool,
    realtime_turn_id: str,
) -> str:
    audio_bytes, content_type, filename = _decode_audio_event(event)
    if len(audio_bytes) > audio_upload_max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail={"code": "audio_upload_too_large", "message": "音频文件过大"},
        )
    scope = session.realtime_usage_scope
    if scope is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "realtime_usage_unavailable", "message": "当前实时语音服务不可用，请改用文字。"},
        )
    provider = await resolve_realtime_provider()

    async def send_delta(delta: str) -> None:
        if not delta:
            return
        await send_json(
            _with_turn_id(
                {"type": "user_transcript_delta", "text": delta},
                turn_id=turn_id,
                expose_turn_id=expose_turn_id,
            )
        )

    result = await provider.transcribe_realtime_audio(
        TranscriptionRequest(
            audio_bytes=audio_bytes,
            filename=filename,
            content_type=content_type,
            surface="recipe_cook_page",
            family_id=session.family_id,
            user_id=session.user_id,
            operation_id=create_id("realtime-stt-operation"),
            metadata={
                "sample_rate": event.get("sample_rate"),
                "sample_width_bytes": event.get("sample_width_bytes"),
                "channels": event.get("channels"),
            },
        ),
        on_delta=send_delta,
        realtime_usage_scope=scope,
        realtime_turn_id=realtime_turn_id,
    )
    return result.text.strip()


def _reject_audio_provider_overrides(form: object) -> None:
    keys = set(form.keys()) if hasattr(form, "keys") else set()
    forbidden = {"provider", "model", "api_base", "endpoint", "api_key"}
    if keys & forbidden:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "audio_provider_override_forbidden",
                "message": "语音服务由家庭主理人统一配置。",
            },
        )


@router.post("/audio/transcriptions", response_model=AudioTranscriptionResponse)
async def transcribe_audio(
    raw_request: Request,
    file: UploadFile = File(...),
    surface: str = Form(...),
    language_hint: str | None = Form(default=None),
    sample_rate: int | None = Form(default=None),
    sample_width_bytes: int | None = Form(default=None),
    channels: int | None = Form(default=None),
    service: AIAudioService = Depends(get_ai_audio_service),
) -> AudioTranscriptionResponse:
    _reject_audio_provider_overrides(await raw_request.form())
    if surface not in {"main_ai", "recipe_cook_page"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid audio surface",
        )
    payload, content_type = await read_audio_upload(
        file,
        max_bytes=service.audio_upload_max_bytes,
    )
    result = service.transcribe(
        TranscriptionRequest(
            audio_bytes=payload,
            filename=file.filename or "audio",
            content_type=content_type,
            surface=surface,  # type: ignore[arg-type]
            language_hint=language_hint,
            family_id=service.family_id,
            user_id=service.user_id,
            operation_id=create_id("stt-operation"),
            metadata={
                "sample_rate": sample_rate,
                "sample_width_bytes": sample_width_bytes,
                "channels": channels,
            },
        )
    )
    return AudioTranscriptionResponse(
        text=result.text,
        language=result.language,
        duration_seconds=result.duration_seconds,
    )


@router.post("/audio/speech")
def synthesize_speech(
    request: SpeechApiRequest,
    service: AIAudioService = Depends(get_ai_audio_service),
) -> Response:
    if request.surface != "recipe_cook_page":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only recipe cook page speech is supported",
        )
    speech_result = service.synthesize(
        SpeechRequest(
            text=sanitize_speech_text(request.text),
            surface=request.surface,
            voice=request.voice,
            family_id=service.family_id,
            user_id=service.user_id,
            operation_id=create_id("tts-operation"),
        )
    )
    if not speech_result.audio_bytes:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="语音合成结果为空",
        )
    return Response(
        content=speech_result.audio_bytes,
        media_type=speech_result.content_type,
    )


@router.post("/audio/cooking/assistant/stream")
async def stream_cooking_assistant_voice(
    request: CookingAssistantVoiceStreamRequest,
    service: AIAudioService = Depends(get_ai_audio_service),
) -> StreamingResponse:
    _validate_cooking_subject(request.subject)
    runtime = service.prepare_cooking_voice_stream(
        ServiceCookingRealtimeSessionRequest(
            family_id=service.family_id,
            user_id=service.user_id,
            recipe_id=str(request.subject.get("recipe_id") or "voice-stream"),
            cook_session_id=str(request.subject.get("cook_session_id") or "voice-stream"),
            session_revision=int(request.subject.get("session_revision") or 0),
            subject=request.subject,
        )
    )
    scope = runtime.session.realtime_usage_scope
    if scope is None:  # pragma: no cover - service always attaches one
        raise HTTPException(status_code=503, detail="Realtime usage unavailable")
    route_started_at = time.perf_counter()
    provider_factory = RevisionBoundFamilyChatProviderFactory(
        FamilyChatProviderFactory(), runtime.session.config_revision_id
    )
    family_id = service.family_id
    user_id = service.user_id
    stream_session_factory, is_sqlite_static_pool = _session_factory_for_db(service.db)
    if not is_sqlite_static_pool and hasattr(service.db, "close"):
        # Handshake preparation finished; release the request-thread DB
        # connection before entering the long-running SSE generator.
        service.db.close()

    async def event_stream():
        try:
            yield _sse_event(
                "assistant_audio_trace",
                {"stage": "backend_sse_stream_start", "elapsed_ms": int((time.perf_counter() - route_started_at) * 1000)},
            )
            async for event in stream_cooking_assistant_voice_events(
                service.db,
                family_id=family_id,
                user_id=user_id,
                message=request.message,
                subject=request.subject,
                realtime_provider=runtime.provider,
                realtime_usage_scope=scope,
                realtime_turn_id=create_id("realtime-turn"),
                provider_factory=provider_factory,
                client_message_id=request.client_message_id,
                client_run_id=request.client_run_id,
                db_session_factory=stream_session_factory,
            ):
                event_type = str(event.get("type") or "message")
                if event_type in {"progress", "message_delta", "message_part", "response"}:
                    payload = event.get("data") if isinstance(event.get("data"), dict) else {}
                elif event_type == "error":
                    payload = {"detail": str(event.get("detail") or "小灶回复失败")}
                else:
                    payload = {key: value for key, value in event.items() if key != "type"}
                yield _sse_event(event_type, payload)
        finally:
            await scope.record_session_usage_once(completion_reason="sse_stream_end")

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post(
    "/realtime/cooking/session",
    response_model=CookingRealtimeSessionResponse,
)
def create_cooking_realtime_session(
    request: CookingRealtimeSessionRequest,
    http_request: Request,
    service: AIAudioService = Depends(get_ai_audio_service),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> CookingRealtimeSessionResponse:
    _validate_cooking_subject(request.subject)
    auth_session_id: str | None = getattr(http_request.state, "auth_session_id", None)
    if auth_session_id is None and credentials is not None:
        try:
            auth_session_id = decode_access_token(credentials.credentials).session_id
        except AccessTokenInvalid as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "access_token_invalid", "message": "登录已失效，请重新登录"},
            ) from exc
    session = service.create_cooking_session(
        ServiceCookingRealtimeSessionRequest(
            family_id=service.family_id,
            user_id=service.user_id,
            recipe_id=request.recipe_id,
            cook_session_id=request.cook_session_id,
            session_revision=request.session_revision,
            subject=request.subject,
            auth_session_id=auth_session_id,
        )
    )
    return CookingRealtimeSessionResponse(
        session_id=session.session_id,
        websocket_url=session.websocket_url,
        websocket_ticket=session.websocket_ticket,
        websocket_ticket_expires_at=session.websocket_ticket_expires_at.isoformat(),
        expires_at=session.expires_at.isoformat(),
    )


@router.websocket("/realtime/cooking/sessions/{session_id}/ws")
async def cooking_realtime_session_ws(
    websocket: WebSocket,
    session_id: str,
    db: Session = Depends(get_db),
) -> None:
    try:
        claims = decode_realtime_websocket_ticket(_websocket_ticket(websocket) or "")
    except AccessTicketInvalid:
        await websocket.close(code=4401)
        return
    if claims.session_id != session_id:
        await websocket.close(code=4401)
        return
    if claims.auth_session_id is not None:
        auth_session = get_active_auth_session(
            db,
            session_id=claims.auth_session_id,
            user_id=claims.user_id,
        )
        if auth_session is None:
            await websocket.close(code=4401)
            return
    user = get_user_by_id(db, claims.user_id)
    membership = get_active_membership(db, claims.user_id)
    if user is None or membership is None:
        await websocket.close(code=4401)
        return
    if getattr(user, "must_change_password", False):
        await websocket.close(code=4403)
        return
    if membership.family_id != claims.family_id:
        await websocket.close(code=4403)
        return
    try:
        session = realtime_voice_session_store.consume_connection_ticket(
            session_id,
            family_id=membership.family_id,
            user_id=user.id,
            ticket_id=claims.ticket_id,
        )
    except HTTPException as exc:
        close_code = 4401 if exc.status_code == status.HTTP_401_UNAUTHORIZED else 4404
        await websocket.close(code=close_code)
        return
    family_id = membership.family_id
    user_id = user.id
    service = AIAudioService(db, family_id=family_id, user_id=user_id)
    audio_upload_max_bytes = service.audio_upload_max_bytes
    try:
        provider = service.realtime_runtime_for_session(session)
    except FamilyModelSettingsError as exc:
        await websocket.accept(subprotocol=REALTIME_WEBSOCKET_SUBPROTOCOL)
        await websocket.send_json({"type": "error", "message": audio_capability_error(exc).detail["message"]})
        await websocket.close(code=1011)
        return

    scope = session.realtime_usage_scope
    if scope is None:
        await websocket.close(code=1011)
        return
    ws_session_factory, is_sqlite_static_pool = _session_factory_for_db(db)
    if not is_sqlite_static_pool:
        # Release the handshake DB connection back to the pool so an idle or
        # long-lived WebSocket never pins a pooled SQLAlchemy connection.
        db.close()

    async def _verify_live_ws_auth() -> tuple[int, str] | None:
        if is_sqlite_static_pool:
            return _verify_live_ws_auth_sync(
                ws_session_factory,
                auth_session_id=claims.auth_session_id,
                user_id=user_id,
                family_id=family_id,
            )
        return await asyncio.to_thread(
            _verify_live_ws_auth_sync,
            ws_session_factory,
            auth_session_id=claims.auth_session_id,
            user_id=user_id,
            family_id=family_id,
        )

    def _resolve_realtime_provider_sync():
        with ws_session_factory() as stt_db:
            return AIAudioService(
                stt_db,
                family_id=family_id,
                user_id=user_id,
            ).realtime_runtime_for_session(session)

    async def _resolve_realtime_provider():
        if is_sqlite_static_pool:
            return _resolve_realtime_provider_sync()
        return await asyncio.to_thread(_resolve_realtime_provider_sync)

    def _record_cancellation_sync(run_id: str) -> None:
        with ws_session_factory() as cancel_db:
            cancellation = AIApplicationService(cancel_db)
            cancellation.record_run_cancellation(
                family_id=session.family_id,
                user_id=session.user_id,
                run_id=run_id,
            )
            commit_session(cancel_db)

    provider_factory = RevisionBoundFamilyChatProviderFactory(
        FamilyChatProviderFactory(), session.config_revision_id
    )
    send_lock = asyncio.Lock()

    async def send_json(payload: dict) -> None:
        async with send_lock:
            await websocket.send_json(payload)

    await websocket.accept(subprotocol=REALTIME_WEBSOCKET_SUBPROTOCOL)
    await send_json(
        {
            "type": "status",
            "status": "listening",
            "session_id": session.session_id,
            "expires_at": session.expires_at.isoformat(),
        }
    )
    active_turn_id = ""
    current_turn_task: asyncio.Task[None] | None = None
    socket_closed = False
    session_torn_down = False

    async def cancel_current_turn(
        *,
        reason: str,
        finalize_session: bool = False,
    ) -> None:
        nonlocal active_turn_id, current_turn_task
        run_id = active_turn_id
        if run_id:
            if is_sqlite_static_pool:
                _record_cancellation_sync(run_id)
            else:
                await asyncio.to_thread(_record_cancellation_sync, run_id)
        active_turn_id = ""
        if current_turn_task is not None and not current_turn_task.done():
            current_turn_task.cancel()
            try:
                await current_turn_task
            except asyncio.CancelledError:
                pass
        current_turn_task = None
        if finalize_session:
            await scope.record_session_usage_once(completion_reason=reason)

    async def teardown_session(*, reason: str, notify_client: bool) -> None:
        del notify_client
        nonlocal session_torn_down
        if session_torn_down:
            return
        session_torn_down = True
        try:
            await cancel_current_turn(
                reason=reason,
                finalize_session=True,
            )
        finally:
            realtime_voice_session_store.close(session_id)

    async def run_agent_turn(
        *,
        text: str,
        turn_id: str,
        metering_turn_id: str,
        expose_turn_id: bool,
    ) -> None:
        nonlocal active_turn_id
        if not text:
            active_turn_id = ""
            await send_json(_with_turn_id({"type": "status", "status": "listening"}, turn_id=turn_id, expose_turn_id=expose_turn_id))
            return
        await send_json(_with_turn_id({"type": "user_transcript_done", "text": text}, turn_id=turn_id, expose_turn_id=expose_turn_id))
        await send_json(_with_turn_id({"type": "status", "status": "thinking"}, turn_id=turn_id, expose_turn_id=expose_turn_id))
        speaking_sent = False
        last_auth_check_at = time.monotonic()
        try:
            async for voice_event in stream_cooking_assistant_voice_events(
                db,
                family_id=session.family_id,
                user_id=session.user_id,
                message=text,
                subject=session.subject,
                realtime_provider=provider,
                realtime_usage_scope=scope,
                realtime_turn_id=metering_turn_id,
                provider_factory=provider_factory,
                client_run_id=turn_id,
                db_session_factory=ws_session_factory,
            ):
                if active_turn_id != turn_id:
                    break
                now_mono = time.monotonic()
                if now_mono - last_auth_check_at >= 0.5:
                    last_auth_check_at = now_mono
                    mid_turn_auth_failure = await _verify_live_ws_auth()
                    if mid_turn_auth_failure is not None:
                        close_code, error_message = mid_turn_auth_failure
                        active_turn_id = ""
                        if not socket_closed:
                            await send_json({"type": "error", "message": error_message})
                            socket_closed = True
                            try:
                                await websocket.close(code=close_code)
                            except Exception:
                                pass
                        break
                event_type = str(voice_event.get("type") or "")
                if event_type in {"progress", "message_delta", "message_part", "response"}:
                    continue
                # Always re-verify right before emitting user-visible assistant speech/actions.
                pre_emit_failure = await _verify_live_ws_auth()
                if pre_emit_failure is not None:
                    close_code, error_message = pre_emit_failure
                    active_turn_id = ""
                    if not socket_closed:
                        await send_json({"type": "error", "message": error_message})
                        socket_closed = True
                        try:
                            await websocket.close(code=close_code)
                        except Exception:
                            pass
                    break
                last_auth_check_at = time.monotonic()
                if not speaking_sent and event_type in {
                    "assistant_transcript_delta",
                    "assistant_audio_start",
                    "assistant_audio_done",
                    "ui_actions",
                }:
                    speaking_sent = True
                    await send_json(_with_turn_id({"type": "status", "status": "speaking"}, turn_id=turn_id, expose_turn_id=expose_turn_id))
                await send_json(_with_turn_id(voice_event, turn_id=turn_id, expose_turn_id=expose_turn_id))
        finally:
            if active_turn_id == turn_id:
                active_turn_id = ""
                await send_json(_with_turn_id({"type": "status", "status": "listening"}, turn_id=turn_id, expose_turn_id=expose_turn_id))

    async def run_audio_turn(
        *,
        event: dict,
        turn_id: str,
        metering_turn_id: str,
        expose_turn_id: bool,
    ) -> None:
        nonlocal active_turn_id
        await send_json(_with_turn_id({"type": "status", "status": "transcribing"}, turn_id=turn_id, expose_turn_id=expose_turn_id))
        try:
            text = await _transcribe_voice_event(
                event,
                session=session,
                audio_upload_max_bytes=audio_upload_max_bytes,
                resolve_realtime_provider=_resolve_realtime_provider,
                send_json=send_json,
                turn_id=turn_id,
                expose_turn_id=expose_turn_id,
                realtime_turn_id=metering_turn_id,
            )
        except FamilyModelSettingsError as exc:
            detail = audio_capability_error(exc).detail
            await send_json(_with_turn_id({"type": "error", "message": detail["message"]}, turn_id=turn_id, expose_turn_id=expose_turn_id))
            active_turn_id = ""
        except HTTPException as exc:
            detail = exc.detail
            message = detail.get("message") if isinstance(detail, dict) else str(detail)
            await send_json(_with_turn_id({"type": "error", "message": message}, turn_id=turn_id, expose_turn_id=expose_turn_id))
            active_turn_id = ""
        else:
            if active_turn_id == turn_id:
                await run_agent_turn(
                    text=text,
                    turn_id=turn_id,
                    metering_turn_id=metering_turn_id,
                    expose_turn_id=expose_turn_id,
                )

    async def start_turn(event: dict) -> None:
        nonlocal active_turn_id, current_turn_task
        await cancel_current_turn(reason="replaced_by_new_turn")
        expose_turn_id = isinstance(event.get("turn_id"), str) and bool(str(event.get("turn_id")).strip())
        turn_id = str(event.get("turn_id") or create_id("voice_turn"))
        active_turn_id = turn_id
        metering_turn_id = create_id("realtime_turn")
        if event.get("type") == "audio_chunk_done":
            current_turn_task = asyncio.create_task(
                run_audio_turn(
                    event=event,
                    turn_id=turn_id,
                    metering_turn_id=metering_turn_id,
                    expose_turn_id=expose_turn_id,
                )
            )
        else:
            current_turn_task = asyncio.create_task(
                run_agent_turn(
                    text=str(event.get("text") or "").strip(),
                    turn_id=turn_id,
                    metering_turn_id=metering_turn_id,
                    expose_turn_id=expose_turn_id,
                )
            )

    disconnect_reason = "disconnect"
    try:
        while True:
            try:
                event = await websocket.receive_json()
            except (json.JSONDecodeError, ValueError):
                await send_json({"type": "error", "message": "Unsupported voice event"})
                continue
            if not isinstance(event, dict):
                await send_json({"type": "error", "message": "Unsupported voice event"})
                continue
            event_type = event.get("type")
            if event_type == "ping":
                await send_json({"type": "pong"})
            elif event_type == "hangup":
                disconnect_reason = "hangup"
                await teardown_session(reason="hangup", notify_client=True)
                await send_json({"type": "status", "status": "closed"})
                socket_closed = True
                await websocket.close(code=1000)
                return
            elif event_type == "cancel_turn":
                await cancel_current_turn(reason="client_cancel")
                await send_json({"type": "turn_cancelled", "turn_id": str(event.get("turn_id") or "")})
            elif event_type in {"audio_chunk_done", "user_transcript_done"}:
                auth_failure = await _verify_live_ws_auth()
                if auth_failure is not None:
                    close_code, error_message = auth_failure
                    disconnect_reason = "auth_revoked"
                    await teardown_session(reason="auth_revoked", notify_client=True)
                    await send_json({"type": "error", "message": error_message})
                    socket_closed = True
                    await websocket.close(code=close_code)
                    return
                if utcnow() >= session.expires_at:
                    disconnect_reason = "session_expired"
                    await teardown_session(reason="session_expired", notify_client=True)
                    await send_json({"type": "error", "message": "实时语音会话已到期，请重新连接"})
                    socket_closed = True
                    await websocket.close(code=1000)
                    return
                await start_turn(event)
            else:
                await send_json({"type": "error", "message": "Unsupported voice event"})
    except WebSocketDisconnect:
        socket_closed = True
        disconnect_reason = "disconnect"
    finally:
        await teardown_session(reason=disconnect_reason, notify_client=False)
