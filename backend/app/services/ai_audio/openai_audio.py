from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.enums import (
    ModelUsageAttributionKind,
    ModelUsageMeter,
    ModelUsageOperationSource,
    ModelUsageQuantitySource,
)
from app.core.utils import utcnow
from app.db.session import SessionLocal
from app.services.ai_audio.config import (
    ResolvedAudioProviderConfig,
    binding_endpoint_url,
)
from app.services.ai_audio.providers import (
    AudioProviderDependencies,
    audio_provider_error,
)
from app.services.ai_audio.schemas import (
    SpeechRequest,
    SpeechResult,
    TranscriptionRequest,
    TranscriptionResult,
)
from app.services.ai_audio.speech import sanitize_speech_text
from app.services.ai_audio.transcription import normalize_transcript
from app.services.family_model_settings.errors import FamilyModelSettingsError
from app.services.family_model_settings.transport import ProviderResponse
from app.services.model_usage.errors import ModelUsageContractError
from app.services.model_usage.simple_recorder import (
    build_simple_usage_record_for_binding,
    record_simple_usage,
    simple_meter,
)
from app.services.model_usage.types import UsageAttribution


_CONFIRMED_NOT_EXECUTED_STATUS_CODES = frozenset(
    {400, 401, 403, 404, 405, 406, 413, 415, 422, 429}
)


class _ConfirmedAudioProviderFailure(RuntimeError):
    def __init__(self, *, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"audio provider returned HTTP {status_code}")


class _AmbiguousAudioProviderFailure(RuntimeError):
    pass


class _KnownNoSendAudioFailure(RuntimeError):
    def __init__(self, cause: Exception) -> None:
        self.cause = cause
        super().__init__(str(cause))


class OpenAIAudioProvider:
    """OpenAI-compatible STT/TTS using one immutable family binding."""

    def __init__(
        self,
        config: ResolvedAudioProviderConfig,
        *,
        dependencies: AudioProviderDependencies,
        session_factory: Callable[[], Session] = SessionLocal,
    ) -> None:
        binding = config.binding
        if (
            binding.adapter_kind != "openai_compatible_http"
            or binding.capability not in {"stt", "tts"}
        ):
            raise ModelUsageContractError("audio_binding_adapter_unsupported")
        self.config = config
        self.dependencies = dependencies
        self.session_factory = session_factory

    @property
    def binding(self):
        return self.config.binding

    def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult:
        if self.binding.capability != "stt":
            raise ModelUsageContractError("audio_stt_capability_mismatch")
        duration = _required_measured_duration(request)
        language = request.language_hint or self.config.language_hint
        fields: dict[str, str] = {"model": self.binding.requested_model}
        if language and language != "auto":
            fields["language"] = language
        body, content_type = _multipart_form(
            fields,
            filename=request.filename or "audio.webm",
            payload=request.audio_bytes,
            media_type=request.content_type,
        )
        dispatched_at = utcnow()
        try:
            response = self._request(
                suffix="audio/transcriptions",
                headers={"Accept": "application/json", "Content-Type": content_type},
                body=body,
            )
        except _KnownNoSendAudioFailure as exc:
            raise exc.cause
        except _ConfirmedAudioProviderFailure as exc:
            raise audio_provider_error(code="audio_transcription_rejected") from exc
        except _AmbiguousAudioProviderFailure as exc:
            raise audio_provider_error(code="audio_transcription_unavailable") from exc

        record_simple_usage(
            build_simple_usage_record_for_binding(
                binding=self.binding,
                attribution=UsageAttribution(
                    family_id=request.family_id,
                    attribution_kind=ModelUsageAttributionKind.USER,
                    actor_user_id=request.user_id,
                    operation_source=ModelUsageOperationSource.INTERACTIVE,
                    logical_operation_id=request.operation_id or f"stt-{uuid4().hex}",
                ),
                meters=(
                    simple_meter(
                        ModelUsageMeter.AUDIO_INPUT_SECONDS,
                        duration,
                        source=ModelUsageQuantitySource.SERVER_MEASURED,
                    ),
                ),
                reported_model=self.binding.requested_model,
                provider_request_id=_provider_request_id(response),
                dispatched_at=dispatched_at,
                completed_at=utcnow(),
            ),
            session_factory=self.session_factory,
        )
        try:
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("transcription response must be an object")
            text = normalize_transcript(str(payload.get("text") or ""))
            if not text:
                raise ValueError("transcription result empty")
            return TranscriptionResult(
                text=text,
                language=(
                    payload.get("language")
                    if isinstance(payload.get("language"), str)
                    else language
                ),
                duration_seconds=None,
                raw_metadata={},
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise audio_provider_error(code="audio_transcription_invalid") from exc

    def synthesize(self, request: SpeechRequest) -> SpeechResult:
        if self.binding.capability != "tts":
            raise ModelUsageContractError("audio_tts_capability_mismatch")
        text = sanitize_speech_text(request.text)
        voice = request.voice or self.config.voice or "alloy"
        output_format = self.config.output_format or "mp3"
        payload = {
            "model": self.binding.requested_model,
            "voice": voice,
            "input": text,
            "response_format": output_format,
        }
        dispatched_at = utcnow()
        try:
            response = self._request(
                suffix="audio/speech",
                headers={"Accept": "audio/*"},
                json=payload,
            )
        except _KnownNoSendAudioFailure as exc:
            raise exc.cause
        except _ConfirmedAudioProviderFailure as exc:
            raise audio_provider_error(code="audio_speech_rejected") from exc
        except _AmbiguousAudioProviderFailure as exc:
            raise audio_provider_error(code="audio_speech_unavailable") from exc

        record_simple_usage(
            build_simple_usage_record_for_binding(
                binding=self.binding,
                attribution=UsageAttribution(
                    family_id=request.family_id,
                    attribution_kind=ModelUsageAttributionKind.USER,
                    actor_user_id=request.user_id,
                    operation_source=ModelUsageOperationSource.INTERACTIVE,
                    logical_operation_id=request.operation_id or f"tts-{uuid4().hex}",
                ),
                meters=(
                    simple_meter(
                        ModelUsageMeter.TTS_CHARACTERS,
                        len(text),
                        source=ModelUsageQuantitySource.SERVER_MEASURED,
                    ),
                ),
                reported_model=self.binding.requested_model,
                provider_request_id=_provider_request_id(response),
                dispatched_at=dispatched_at,
                completed_at=utcnow(),
            ),
            session_factory=self.session_factory,
        )
        if not response.content:
            raise audio_provider_error(code="audio_speech_invalid")
        return SpeechResult(
            content_type=(
                response.header("content-type") or _content_type_for_format(output_format)
            ).split(";", 1)[0],
            audio_bytes=response.content,
            audio_stream=None,
            external_url=None,
            external_url_expires_at=None,
        )

    def _request(
        self,
        *,
        suffix: str,
        headers: dict[str, str],
        json: object | None = None,
        body: bytes | None = None,
    ) -> ProviderResponse:
        credential = None
        try:
            credential = self.dependencies.resolve_dispatch_credential(self.binding, None)
        except (FamilyModelSettingsError, ModelUsageContractError) as exc:
            raise _KnownNoSendAudioFailure(exc) from exc
        try:
            request_headers = dict(headers)
            if self.binding.auth_mode == "api_key":
                if not credential.api_key:
                    raise _KnownNoSendAudioFailure(
                        ModelUsageContractError("audio_dispatch_credential_required")
                    )
                request_headers["Authorization"] = f"Bearer {credential.api_key}"
            response = self.dependencies.transport.request(
                "POST",
                binding_endpoint_url(self.binding, suffix),
                headers=request_headers,
                json=json,
                body=body,
            )
        except _KnownNoSendAudioFailure:
            raise
        except (FamilyModelSettingsError, ModelUsageContractError) as exc:
            raise _AmbiguousAudioProviderFailure() from exc
        except Exception as exc:
            raise _AmbiguousAudioProviderFailure() from exc
        finally:
            credential = None
        if 200 <= response.status_code < 300:
            return response
        if response.status_code in _CONFIRMED_NOT_EXECUTED_STATUS_CODES:
            raise _ConfirmedAudioProviderFailure(status_code=response.status_code)
        raise _AmbiguousAudioProviderFailure()


def _multipart_form(
    fields: dict[str, str],
    *,
    filename: str,
    payload: bytes,
    media_type: str,
) -> tuple[bytes, str]:
    """Build the bounded STT multipart payload without a raw HTTP client."""

    boundary = f"----CulinaAudio{uuid4().hex}"
    safe_filename = filename.replace("\\", "_").replace('"', "_").replace("\r", "_").replace("\n", "_")
    chunks: list[bytes] = []
    for key, value in fields.items():
        chunks.extend(
            (
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode(),
                value.encode("utf-8"),
                b"\r\n",
            )
        )
    chunks.extend(
        (
            f"--{boundary}\r\n".encode(),
            (
                "Content-Disposition: form-data; name=\"file\"; "
                f'filename="{safe_filename}"\r\n'
            ).encode(),
            f"Content-Type: {media_type}\r\n\r\n".encode(),
            payload,
            b"\r\n",
            f"--{boundary}--\r\n".encode(),
        )
    )
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _content_type_for_format(audio_format: str) -> str:
    return {
        "mp3": "audio/mpeg",
        "mpeg": "audio/mpeg",
        "wav": "audio/wav",
        "ogg": "audio/ogg",
        "opus": "audio/ogg",
        "aac": "audio/aac",
        "flac": "audio/flac",
        "mp4": "audio/mp4",
        "pcm": "audio/wav",
    }.get(audio_format.lower(), "application/octet-stream")


def _required_measured_duration(request: TranscriptionRequest) -> Decimal:
    duration = request.measured_duration_seconds
    if not isinstance(duration, Decimal) or duration <= 0:
        raise ModelUsageContractError("audio_stt_server_duration_required")
    return duration


def _provider_request_id(response: ProviderResponse) -> str | None:
    value = response.header("x-request-id") or response.header("request-id")
    return value if isinstance(value, str) and value else None
