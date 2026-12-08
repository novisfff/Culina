from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from fastapi import HTTPException, status

from app.services.ai_audio.schemas import TranscriptionRequest
from app.services.family_model_settings.errors import FamilyModelSettingsError
from app.services.family_model_settings.transport import ProviderResponse, ProviderTransport
from app.services.family_model_settings.types import (
    DispatchCredential,
    ResolvedCapabilityBinding,
)
from app.services.model_usage.errors import ModelUsageContractError


CONFIRMED_NOT_EXECUTED_STATUS_CODES = frozenset(
    {400, 401, 403, 404, 405, 406, 413, 415, 422, 429}
)


class ConfirmedAudioProviderFailure(RuntimeError):
    def __init__(self, *, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"audio provider returned HTTP {status_code}")


class AmbiguousAudioProviderFailure(RuntimeError):
    pass


AUDIO_CAPABILITY_MESSAGES: dict[str, str] = {
    "family_model_settings_not_configured": "该语音能力尚未由家庭主理人配置。",
    "family_model_capability_disabled": "该语音能力当前未启用，可以继续使用文字。",
    "family_model_secret_unavailable": "家庭语音服务凭据暂不可用，请联系家庭主理人检查设置。",
}


@dataclass(frozen=True, slots=True)
class AudioProviderDependencies:
    """The only infrastructure an audio adapter may use for provider sends.

    The resolver callback receives the secret version persisted on a dispatch
    permit.  It is deliberately invoked by provider methods only after the
    usage adapter has crossed that durable dispatch boundary.
    """

    transport: ProviderTransport
    resolve_dispatch_credential: Callable[
        [ResolvedCapabilityBinding, str | None], DispatchCredential
    ]


def audio_capability_error(exc: FamilyModelSettingsError) -> HTTPException:
    """Map family configuration failures to Member-safe voice errors."""

    code = exc.code
    message = AUDIO_CAPABILITY_MESSAGES.get(
        code,
        "当前语音服务暂不可用，请稍后重试或继续使用文字。",
    )
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={"code": code, "message": message},
    )


def audio_provider_error(*, code: str = "audio_provider_unavailable") -> HTTPException:
    """Return a content-free provider error after a remote failure.

    Provider/model/endpoint details are Owner-only configuration data and must
    never leak through Member-facing audio routes or websocket events.
    """

    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail={"code": code, "message": "当前语音服务暂不可用，请稍后重试或继续使用文字。"},
    )


def content_type_for_audio_format(audio_format: str, *, default: str = "audio/mpeg") -> str:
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
    }.get(audio_format.lower(), default)


def required_measured_duration(request: TranscriptionRequest) -> Decimal:
    duration = request.measured_duration_seconds
    if not isinstance(duration, Decimal) or duration <= 0:
        raise ModelUsageContractError("audio_stt_server_duration_required")
    return duration


def provider_request_id(response: ProviderResponse) -> str | None:
    value = response.header("x-request-id") or response.header("request-id")
    return value if isinstance(value, str) and value else None
