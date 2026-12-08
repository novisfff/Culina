from __future__ import annotations

import base64
from collections.abc import Callable
from decimal import Decimal
from typing import Any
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
from app.services.ai_audio import cosyvoice
from app.services.ai_audio.config import (
    ResolvedAudioProviderConfig,
    binding_endpoint_url,
)
from app.services.ai_audio.dashscope_protocols import (
    audio_binding_issue,
    is_cosyvoice_model,
    tts_default_voice,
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
from app.services.ai_audio.speech import dashscope_tts_billable_characters, sanitize_speech_text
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
_DEFAULT_INPUT_SAMPLE_RATE = 16000
_DEFAULT_OUTPUT_SAMPLE_RATE = 24000
_DEFAULT_TTS_LANGUAGE_TYPE = "Chinese"


class _ConfirmedAudioProviderFailure(RuntimeError):
    def __init__(self, *, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"audio provider returned HTTP {status_code}")


class _AmbiguousAudioProviderFailure(RuntimeError):
    pass


class DashScopeAudioProvider:
    """Native DashScope audio backed exclusively by a resolved family binding."""

    def __init__(
        self,
        config: ResolvedAudioProviderConfig,
        *,
        dependencies: AudioProviderDependencies,
        session_factory: Callable[[], Session] = SessionLocal,
    ) -> None:
        binding = config.binding
        if (
            binding.adapter_kind != "dashscope"
            or binding.capability not in {"stt", "tts"}
        ):
            raise ModelUsageContractError("audio_binding_adapter_unsupported")
        issue = audio_binding_issue(binding.capability, binding.requested_model, binding.options)
        if issue:
            raise FamilyModelSettingsError(issue)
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
        payload = _dashscope_stt_payload(
            model=self.binding.requested_model,
            audio_data_url=(
                f"data:{request.content_type};base64,"
                f"{base64.b64encode(request.audio_bytes).decode('ascii')}"
            ),
            content_type=request.content_type,
            sample_rate=_metadata_sample_rate(request.metadata, _DEFAULT_INPUT_SAMPLE_RATE),
        )
        if language and language != "auto":
            parameters = payload.setdefault("parameters", {})
            if isinstance(parameters, dict):
                parameters["language"] = language
        if self.config.hotwords:
            parameters = payload.setdefault("parameters", {})
            if isinstance(parameters, dict):
                parameters["hotwords"] = list(self.config.hotwords)
        dispatched_at = utcnow()
        try:
            response = self._request_json(payload=payload)
        except (FamilyModelSettingsError, ModelUsageContractError):
            raise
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
            body = response.json()
            if not isinstance(body, dict):
                raise ValueError("speech response must be an object")
            text = _extract_dashscope_text(body)
            if not text:
                raise ValueError("transcription result empty")
            return TranscriptionResult(
                text=text,
                language=language,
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
        voice = request.voice or self.config.voice or tts_default_voice(self.binding.requested_model)
        output_format = self.config.output_format or "mp3"
        payload = {
            "model": self.binding.requested_model,
            "input": {
                "text": text,
                "voice": voice,
                "language_type": _DEFAULT_TTS_LANGUAGE_TYPE,
            },
            "parameters": {
                "format": output_format,
                "sample_rate": _DEFAULT_OUTPUT_SAMPLE_RATE,
            },
        }
        dispatched_at = utcnow()
        try:
            response = self._request_json(payload=payload)
        except (FamilyModelSettingsError, ModelUsageContractError):
            raise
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
                        dashscope_tts_billable_characters(text),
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
            if is_cosyvoice_model(self.binding.requested_model):
                return SpeechResult(
                    content_type=response.header("content-type") or _content_type_for_format(output_format),
                    audio_bytes=response.content,
                    audio_stream=None,
                    external_url=None,
                    external_url_expires_at=None,
                )
            body = response.json()
            if not isinstance(body, dict):
                raise ValueError("speech response must be an object")
            audio_bytes = _extract_dashscope_audio_bytes(body)
            if audio_bytes is None:
                audio_url = _extract_dashscope_audio_url(body)
                if not audio_url:
                    raise ValueError("speech audio missing")
                media = self.dependencies.transport.download_media(
                    audio_url,
                    source=self.binding.endpoint,
                    adapter_kind=self.binding.adapter_kind,
                )
                audio_bytes = media.content
                content_type = media.content_type
            else:
                content_type = _content_type_for_format(output_format)
            if not audio_bytes:
                raise ValueError("speech audio empty")
            return SpeechResult(
                content_type=content_type,
                audio_bytes=audio_bytes,
                audio_stream=None,
                external_url=None,
                external_url_expires_at=None,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise audio_provider_error(code="audio_speech_invalid") from exc

    def _request_json(
        self,
        *,
        payload: dict[str, Any],
    ) -> ProviderResponse:
        credential = None
        try:
            credential = self.dependencies.resolve_dispatch_credential(self.binding, None)
        except (FamilyModelSettingsError, ModelUsageContractError):
            raise
        except Exception as exc:
            raise _AmbiguousAudioProviderFailure() from exc
        if self.binding.auth_mode == "api_key" and not credential.api_key:
            raise ModelUsageContractError("audio_dispatch_credential_required")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-DashScope-SSE": "disable",
        }
        if credential.api_key:
            headers["Authorization"] = f"Bearer {credential.api_key}"
        endpoint_url = binding_endpoint_url(
            self.binding,
            "services/aigc/multimodal-generation/generation",
        )
        try:
            if self.binding.capability == "tts" and is_cosyvoice_model(self.binding.requested_model):
                response = cosyvoice.synthesize(
                    self.binding,
                    transport=self.dependencies.transport,
                    headers=headers,
                    text=payload["input"]["text"],
                    voice=payload["input"]["voice"],
                    output_format=payload["parameters"]["format"],
                )
            else:
                response = self.dependencies.transport.request(
                    "POST",
                    endpoint_url,
                    headers=headers,
                    json=payload,
                )
        except Exception as exc:
            raise _AmbiguousAudioProviderFailure() from exc
        finally:
            credential = None
        if 200 <= response.status_code < 300:
            return response
        if response.status_code in _CONFIRMED_NOT_EXECUTED_STATUS_CODES:
            raise _ConfirmedAudioProviderFailure(status_code=response.status_code)
        raise _AmbiguousAudioProviderFailure()


def _dashscope_stt_payload(
    *,
    model: str,
    audio_data_url: str,
    content_type: str,
    sample_rate: int,
) -> dict[str, Any]:
    if model.startswith("qwen3-asr-flash"):
        return {
            "model": model,
            "input": {
                "messages": [
                    {"role": "system", "content": [{"text": ""}]},
                    {"role": "user", "content": [{"audio": audio_data_url}]},
                ]
            },
            "parameters": {
                "asr_options": {"enable_itn": False},
                "format": _dashscope_format(content_type),
                "sample_rate": str(sample_rate),
            },
        }
    return {
        "model": model,
        "input": {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_audio",
                            "input_audio": {"data": audio_data_url},
                        }
                    ],
                }
            ]
        },
        "parameters": {
            "format": _dashscope_format(content_type),
            "sample_rate": str(sample_rate),
        },
    }


def _dashscope_format(content_type: str) -> str:
    lowered = content_type.lower()
    if "wav" in lowered:
        return "wav"
    if "mpeg" in lowered or "mp3" in lowered:
        return "mp3"
    if "mp4" in lowered or "m4a" in lowered:
        return "mp4"
    return "wav"


def _extract_dashscope_text(body: dict[str, Any]) -> str:
    output = body.get("output") if isinstance(body.get("output"), dict) else {}
    choices = output.get("choices") if isinstance(output.get("choices"), list) else []
    first_choice = choices[0] if choices and isinstance(choices[0], dict) else {}
    message = first_choice.get("message") if isinstance(first_choice.get("message"), dict) else {}
    candidates = [output.get("text"), output.get("transcription"), message.get("content")]
    for value in candidates:
        if isinstance(value, str) and normalize_transcript(value):
            return normalize_transcript(value)
        if isinstance(value, list):
            joined = " ".join(
                str(item.get("text") or item)
                for item in value
                if isinstance(item, dict)
            )
            if normalize_transcript(joined):
                return normalize_transcript(joined)
    return ""


def _extract_dashscope_audio_bytes(body: dict[str, Any]) -> bytes | None:
    output = body.get("output") if isinstance(body.get("output"), dict) else {}
    audio = output.get("audio") if isinstance(output.get("audio"), dict) else {}
    for value in (audio.get("data"), output.get("data")):
        if isinstance(value, str) and value:
            try:
                return base64.b64decode(value, validate=True)
            except ValueError as exc:
                raise ValueError("audio payload invalid") from exc
    return None


def _extract_dashscope_audio_url(body: dict[str, Any]) -> str:
    output = body.get("output") if isinstance(body.get("output"), dict) else {}
    audio = output.get("audio") if isinstance(output.get("audio"), dict) else {}
    for value in (audio.get("url"), output.get("url")):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _content_type_for_format(audio_format: str) -> str:
    return {
        "mp3": "audio/mpeg",
        "wav": "audio/wav",
        "ogg": "audio/ogg",
        "flac": "audio/flac",
        "mp4": "audio/mp4",
        "pcm": "audio/wav",
    }.get(audio_format.lower(), "audio/mpeg")


def _required_measured_duration(request: TranscriptionRequest) -> Decimal:
    duration = request.measured_duration_seconds
    if not isinstance(duration, Decimal) or duration <= 0:
        raise ModelUsageContractError("audio_stt_server_duration_required")
    return duration


def _provider_request_id(response: ProviderResponse) -> str | None:
    value = response.header("x-request-id") or response.header("request-id")
    return value if isinstance(value, str) and value else None


def _metadata_sample_rate(metadata: dict[str, object], fallback: int) -> int:
    value = metadata.get("sample_rate") if isinstance(metadata, dict) else None
    if isinstance(value, bool):
        return fallback
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed in {8000, 16000, 24000, 48000} else fallback
