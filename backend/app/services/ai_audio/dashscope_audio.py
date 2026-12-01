from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from decimal import Decimal
from dataclasses import replace
from typing import Any
from uuid import uuid4

from fastapi import HTTPException, status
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
    realtime_endpoint_url,
)
from app.services.ai_audio.providers import (
    AudioProviderDependencies,
    audio_provider_error,
)
from app.services.ai_audio import cosyvoice, dashscope_realtime, openai_realtime
from app.services.ai_audio.dashscope_protocols import audio_binding_issue, is_cosyvoice_model, tts_default_voice
from app.services.ai_audio.realtime import (
    MAX_REALTIME_AUDIO_SEGMENT_SECONDS,
    RealtimeProviderOperation,
    RealtimeProviderScope,
)
from app.services.ai_audio.schemas import (
    SpeechRequest,
    SpeechResult,
    TranscriptionRequest,
    TranscriptionResult,
)
from app.services.ai_audio.speech import dashscope_tts_billable_characters, sanitize_speech_text
from app.services.ai_audio.transcription import (
    AudioDurationError,
    measure_audio_duration_seconds,
    normalize_transcript,
    pcm16_mono,
)
from app.services.family_model_settings.errors import FamilyModelSettingsError
from app.services.family_model_settings.transport import ProviderResponse
from app.services.model_usage.decimal_math import quantize_quantity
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
_REALTIME_LANGUAGE_TYPE = "Chinese"


class _ConfirmedAudioProviderFailure(RuntimeError):
    def __init__(self, *, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"audio provider returned HTTP {status_code}")


class _AmbiguousAudioProviderFailure(RuntimeError):
    pass


class _KnownNoSendRealtimeFailure(RuntimeError):
    """A credential precondition that happened before opening a WebSocket."""

    def __init__(self, cause: FamilyModelSettingsError | ModelUsageContractError) -> None:
        self.cause = cause
        super().__init__(str(cause))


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
                "language_type": _REALTIME_LANGUAGE_TYPE,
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
                    content_type=response.header('content-type') or _content_type_for_format(output_format),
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
            if self.binding.capability == 'tts' and is_cosyvoice_model(self.binding.requested_model):
                response = cosyvoice.synthesize(
                    self.binding, transport=self.dependencies.transport, headers=headers,
                    text=payload['input']['text'], voice=payload['input']['voice'],
                    output_format=payload['parameters']['format'],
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


class RealtimeAudioProvider:
    """Realtime ASR/TTS over the shared family WebSocket transport.

    The usage/credential boundary is shared. OpenAI GA and DashScope have
    distinct session, speech and completion protocols.
    """

    def __init__(
        self,
        config: ResolvedAudioProviderConfig,
        *,
        dependencies: AudioProviderDependencies,
    ) -> None:
        if config.binding.capability != "realtime_audio" or config.binding.adapter_kind not in {
            "dashscope",
            "openai_realtime",
        }:
            raise ModelUsageContractError("realtime_binding_adapter_unsupported")
        if config.binding.adapter_kind == 'dashscope':
            issue = audio_binding_issue(config.binding.capability, config.binding.requested_model, config.binding.options)
            if issue:
                raise FamilyModelSettingsError(issue)
        self.config = config
        self.dependencies = dependencies

    @property
    def binding(self):
        return self.config.binding

    def _session_event(
        self, *, voice: str | None, transcription: bool,
        language: str | None = None,
    ) -> dict[str, Any]:
        if self.binding.adapter_kind == "openai_realtime":
            return openai_realtime.session_update_event(
                model=self.binding.requested_model, voice=voice,
                transcription=transcription, language=language,
            )
        return dashscope_realtime.session_update_event(voice=voice, transcription=transcription, language=language)

    def _voice(self, requested: str | None) -> str | None:
        default = "alloy" if self.binding.adapter_kind == "openai_realtime" else None
        return requested or self.config.voice or default

    def _speech_events(self, text: str) -> tuple[dict[str, Any], ...]:
        if self.binding.adapter_kind == "openai_realtime":
            return (openai_realtime.speech_event(text),)
        return dashscope_realtime.speech_events(text)

    async def _configure_session(self, websocket: object, event: dict[str, Any]) -> None:
        await _ws_send(websocket, event)
        try:
            async with asyncio.timeout(10):
                for _ in range(32):
                    response = await _next_event(websocket)
                    if response is None:
                        continue
                    _raise_provider_event_error(response)
                    if response.get("type") == "session.updated":
                        return
        except TimeoutError as exc:
            raise audio_provider_error(code="realtime_session_timeout") from exc
        raise audio_provider_error(code="realtime_session_not_confirmed")

    async def _receive_audio(self, websocket: object) -> AsyncIterator[bytes]:
        received = False
        while True:
            event = await _next_event(websocket)
            if event is None:
                continue
            _raise_provider_event_error(event)
            if self.binding.adapter_kind == "openai_realtime":
                audio = openai_realtime.audio_delta(event)
                finished = openai_realtime.response_done(event)
            else:
                audio = _event_audio(event)
                try:
                    finished = dashscope_realtime.response_done(event)
                except ValueError as exc:
                    raise audio_provider_error(code="audio_speech_invalid") from exc
            if audio is not None:
                _pcm16_duration_seconds(audio, sample_rate=_DEFAULT_OUTPUT_SAMPLE_RATE)
                received = True
                yield audio
            if finished:
                if not received:
                    raise audio_provider_error(code="audio_speech_invalid")
                return

    async def transcribe_realtime_audio(
        self,
        request: TranscriptionRequest,
        *,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
        realtime_usage_scope: RealtimeProviderScope,
        realtime_turn_id: str,
    ) -> TranscriptionResult:
        if "pcm" not in request.content_type.lower():
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail={
                    "code": "realtime_pcm_required",
                    "message": "当前实时语音只支持 PCM 音频，请改用文字或重新开始语音。",
                },
            )
        try:
            duration = measure_audio_duration_seconds(
                request.audio_bytes,
                content_type=request.content_type,
                metadata=request.metadata,
            )
        except AudioDurationError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": exc.code, "message": "无法识别实时语音音频参数。"},
            ) from exc
        if duration > MAX_REALTIME_AUDIO_SEGMENT_SECONDS:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail={
                    "code": "realtime_audio_lease_duration_exceeded",
                    "message": "单次实时语音片段不能超过 30 秒，请分段说话。",
                },
            )
        try:
            target_rate = 24000 if self.binding.adapter_kind == 'openai_realtime' else 16000
            request = replace(
                request, audio_bytes=pcm16_mono(request.audio_bytes, request.metadata, target_rate=target_rate),
                metadata={"sample_rate": target_rate, "sample_width_bytes": 2, "channels": 1},
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "realtime_pcm16_required", "message": "实时语音需要 PCM16 音频。"},
            ) from exc
        async with realtime_usage_scope.provider_audio_operation(
            turn_id=realtime_turn_id,
            segment="duplex",
            direction="input",
            provider_model=self.binding.requested_model,
        ) as operation:
            _require_realtime_operation(operation)
            try:
                transcript = await self._transcribe_over_websocket(
                    request,
                    operation=operation,
                    on_delta=on_delta,
                )
            except _KnownNoSendRealtimeFailure as exc:
                operation.abort_before_provider_send()
                raise exc.cause from exc
            operation.add_input_seconds(duration)
        text = normalize_transcript(transcript)
        if not text:
            raise audio_provider_error(code="audio_transcription_invalid")
        return TranscriptionResult(
            text=text,
            language=request.language_hint or self.config.language_hint,
            duration_seconds=None,
            raw_metadata={"mode": "realtime"},
        )

    async def synthesize_realtime_text(
        self,
        request: SpeechRequest,
        *,
        realtime_usage_scope: RealtimeProviderScope,
        realtime_turn_id: str,
    ) -> SpeechResult:
        text = sanitize_speech_text(request.text)
        voice = self._voice(request.voice)
        async with realtime_usage_scope.provider_audio_operation(
            turn_id=realtime_turn_id,
            segment="duplex",
            direction="output",
            provider_model=self.binding.requested_model,
        ) as operation:
            _require_realtime_operation(operation)
            try:
                operation.add_tts_characters(_realtime_tts_characters(self.binding.adapter_kind, text))
                audio_bytes = await self._synthesize_over_websocket(
                    text=text,
                    voice=voice,
                    operation=operation,
                )
            except _KnownNoSendRealtimeFailure as exc:
                operation.abort_before_provider_send()
                raise exc.cause from exc
            operation.add_output_seconds(
                _pcm16_duration_seconds(audio_bytes, sample_rate=_DEFAULT_OUTPUT_SAMPLE_RATE)
            )
        if not audio_bytes:
            raise audio_provider_error(code="audio_speech_invalid")
        return SpeechResult(
            content_type="audio/wav",
            audio_bytes=_pcm16_to_wav(audio_bytes, sample_rate=_DEFAULT_OUTPUT_SAMPLE_RATE),
            audio_stream=None,
            external_url=None,
            external_url_expires_at=None,
        )

    async def stream_realtime_text(
        self,
        text_chunks: AsyncIterator[str],
        request: SpeechRequest,
        *,
        realtime_usage_scope: RealtimeProviderScope,
        realtime_turn_id: str,
    ) -> AsyncIterator[dict[str, Any]]:
        voice = self._voice(request.voice)
        yield {
            "type": "audio_start",
            "content_type": "audio/pcm",
            "format": "pcm16",
            "sample_rate": _DEFAULT_OUTPUT_SAMPLE_RATE,
            "channels": 1,
        }
        sequence = 0
        async with realtime_usage_scope.provider_audio_operation(
            turn_id=realtime_turn_id,
            segment="duplex",
            direction="output",
            provider_model=self.binding.requested_model,
        ) as operation:
            _require_realtime_operation(operation)
            try:
                async with self._websocket(operation) as websocket:
                    await self._configure_session(
                        websocket, self._session_event(voice=voice, transcription=False),
                    )
                    segment_sequence = 0
                    async for raw_text in text_chunks:
                        try:
                            text = sanitize_speech_text(raw_text, max_chars=1000)
                        except HTTPException:
                            continue
                        if not text:
                            continue
                        operation.add_tts_characters(
                            _realtime_tts_characters(self.binding.adapter_kind, text)
                        )
                        segment_sequence += 1
                        for event in self._speech_events(text):
                            await _ws_send(websocket, event)
                        yield {
                            "type": "audio_trace",
                            "stage": "tts_segment_commit",
                            "segment_sequence": segment_sequence,
                            "chars": len(text),
                        }
                        # Both GA and Omni finish a response before another
                        # starts. Yield each segment's audio immediately.
                        async for audio in self._receive_audio(websocket):
                            operation.add_output_seconds(
                                _pcm16_duration_seconds(
                                    audio, sample_rate=_DEFAULT_OUTPUT_SAMPLE_RATE
                                )
                            )
                            sequence += 1
                            yield {
                                "type": "audio_delta",
                                "audio": base64.b64encode(audio).decode("ascii"),
                                "sequence": sequence,
                            }
            except _KnownNoSendRealtimeFailure as exc:
                operation.abort_before_provider_send()
                raise exc.cause from exc
        yield {"type": "audio_done", "sequence": sequence}

    async def _transcribe_over_websocket(
        self,
        request: TranscriptionRequest,
        *,
        operation: RealtimeProviderOperation,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> str:
        async with self._websocket(operation) as websocket:
            await self._configure_session(
                websocket,
                self._session_event(
                    voice=None,
                    transcription=True,
                    language=request.language_hint or self.config.language_hint,
                ),
            )
            for offset in range(0, len(request.audio_bytes), 3200):
                await _ws_send(
                    websocket,
                    _audio_append_event(request.audio_bytes[offset : offset + 3200]),
                )
            await _ws_send(websocket, _audio_commit_event())
            while True:
                event = await _next_event(websocket)
                if event is None:
                    continue
                delta = _extract_qwen_asr_delta_text(event)
                if delta and on_delta is not None:
                    await on_delta(delta)
                text = _extract_qwen_asr_completed_text(event)
                if event.get("type") == "conversation.item.input_audio_transcription.completed":
                    return text
                if event.get("type") == "session.finished":
                    return ""
                _raise_provider_event_error(event)

    async def _synthesize_over_websocket(
        self,
        *,
        text: str,
        voice: str | None,
        operation: RealtimeProviderOperation,
    ) -> bytes:
        chunks: list[bytes] = []
        async with self._websocket(operation) as websocket:
            await self._configure_session(
                websocket,
                self._session_event(
                    voice=voice,
                    transcription=False,
                ),
            )
            for event in self._speech_events(text):
                await _ws_send(websocket, event)
            async for audio in self._receive_audio(websocket):
                chunks.append(audio)
        return b"".join(chunks)

    @asynccontextmanager
    async def _websocket(self, operation: RealtimeProviderOperation) -> AsyncIterator[object]:
        if not operation.outcome.may_send_audio:
            raise ModelUsageContractError("realtime_provider_send_not_authorized")
        credential = None
        websocket = None
        try:
            credential = self.dependencies.resolve_dispatch_credential(self.binding, None)
        except (FamilyModelSettingsError, ModelUsageContractError) as exc:
            raise _KnownNoSendRealtimeFailure(exc) from exc
        if self.binding.auth_mode == "api_key" and not credential.api_key:
            raise _KnownNoSendRealtimeFailure(
                ModelUsageContractError("audio_dispatch_credential_required")
            )
        headers: dict[str, str] = {}
        if credential.api_key:
            headers["Authorization"] = f"Bearer {credential.api_key}"
        endpoint_url = realtime_endpoint_url(self.binding)
        try:
            websocket = await asyncio.to_thread(
                self.dependencies.transport.connect_websocket,
                endpoint_url,
                headers=headers,
            )
        except Exception as exc:
            raise audio_provider_error(code="realtime_audio_unavailable") from exc
        finally:
            credential = None
        try:
            yield websocket
        except HTTPException:
            raise
        except FamilyModelSettingsError:
            raise
        except Exception as exc:
            raise audio_provider_error(code="realtime_audio_unavailable") from exc
        finally:
            if websocket is not None:
                try:
                    await asyncio.to_thread(getattr(websocket, "close"))
                except Exception:
                    pass


def _require_realtime_operation(operation: RealtimeProviderOperation) -> None:
    if operation.decision != "active":
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": operation.error_code or "realtime_session_expired",
                "message": "本次语音会话已结束，可以继续使用文字。",
            },
        )


async def _ws_send(websocket: object, event: dict[str, Any]) -> None:
    try:
        await asyncio.to_thread(getattr(websocket, "send"), json.dumps(event, ensure_ascii=False))
    except Exception as exc:
        raise audio_provider_error(code="realtime_audio_unavailable") from exc


async def _next_event(websocket: object) -> dict[str, Any] | None:
    try:
        message = await asyncio.wait_for(
            asyncio.to_thread(getattr(websocket, "recv")), timeout=45.0
        )
    except TimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail={"code": "realtime_audio_timeout", "message": "实时语音服务响应超时，请继续使用文字。"},
        ) from exc
    except Exception as exc:
        raise audio_provider_error(code="realtime_audio_unavailable") from exc
    if isinstance(message, bytes):
        return {"type": "response.audio.delta", "_audio": message}
    if not isinstance(message, str):
        return None
    try:
        payload = json.loads(message)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _event_audio(event: dict[str, Any]) -> bytes | None:
    direct = event.get("_audio")
    if isinstance(direct, bytes):
        return direct
    if event.get("type") != "response.audio.delta":
        return None
    value = event.get("delta")
    if not isinstance(value, str):
        return None
    try:
        return base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise audio_provider_error(code="realtime_audio_invalid") from exc


def _raise_provider_event_error(event: dict[str, Any]) -> None:
    if event.get("type") not in {"error", "conversation.item.input_audio_transcription.failed"}:
        return
    raise audio_provider_error(code="realtime_audio_rejected")


def _audio_append_event(payload: bytes) -> dict[str, str]:
    return {
        "event_id": _event_id(),
        "type": "input_audio_buffer.append",
        "audio": base64.b64encode(payload).decode("ascii"),
    }


def _audio_commit_event() -> dict[str, str]:
    return {"event_id": _event_id(), "type": "input_audio_buffer.commit"}


def _event_id() -> str:
    return f"event_{uuid4().hex}"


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


def _extract_qwen_asr_completed_text(event: dict[str, Any]) -> str:
    if event.get("type") != "conversation.item.input_audio_transcription.completed":
        return ""
    value = event.get("transcript")
    return normalize_transcript(value) if isinstance(value, str) else ""


def _extract_qwen_asr_delta_text(event: dict[str, Any]) -> str:
    if event.get("type") not in {
        "conversation.item.input_audio_transcription.text",
        "conversation.item.input_audio_transcription.delta",
    }:
        return ""
    for key in ("text", "delta", "transcript"):
        value = event.get(key)
        if isinstance(value, str) and normalize_transcript(value):
            return normalize_transcript(value)
    return ""


def _realtime_tts_characters(adapter_kind: str, text: str) -> int:
    return dashscope_tts_billable_characters(text) if adapter_kind == "dashscope" else len(text)


def _pcm16_duration_seconds(payload: bytes, *, sample_rate: int) -> Decimal:
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) or sample_rate <= 0:
        raise audio_provider_error(code="realtime_audio_invalid")
    if not payload or len(payload) % 2:
        raise audio_provider_error(code="realtime_audio_invalid")
    return quantize_quantity(Decimal(len(payload) // 2) / Decimal(sample_rate))


def _pcm16_to_wav(payload: bytes, *, sample_rate: int) -> bytes:
    import wave
    from io import BytesIO

    output = BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(payload)
    return output.getvalue()
