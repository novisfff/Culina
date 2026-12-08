from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.deps import get_current_auth
from app.core.utils import create_id
from app.db.session import get_db
from app.models.domain import Membership, User
from app.schemas.ai_audio import (
    AudioTranscriptionResponse,
    SpeechRequest as SpeechApiRequest,
)
from app.services.ai_audio.schemas import (
    SpeechRequest,
    TranscriptionRequest,
)
from app.services.ai_audio.service import AIAudioService
from app.services.ai_audio.speech import sanitize_speech_text
from app.services.ai_audio.transcription import read_audio_upload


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
