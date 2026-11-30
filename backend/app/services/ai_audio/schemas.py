from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Literal


AudioSurface = Literal["main_ai", "recipe_cook_page"]


@dataclass(frozen=True)
class TranscriptionRequest:
    audio_bytes: bytes
    filename: str
    content_type: str
    surface: AudioSurface
    family_id: str
    user_id: str
    operation_id: str
    language_hint: str | None = None
    measured_duration_seconds: Decimal | None = None
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    language: str | None
    duration_seconds: float | None
    raw_metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class SpeechRequest:
    text: str
    surface: AudioSurface
    family_id: str
    user_id: str
    operation_id: str
    voice: str | None = None
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class SpeechResult:
    content_type: str
    audio_bytes: bytes | None
    audio_stream: object | None
    external_url: str | None
    external_url_expires_at: datetime | None


@dataclass(frozen=True)
class CookingRealtimeSessionRequest:
    family_id: str
    user_id: str
    recipe_id: str
    cook_session_id: str
    session_revision: int
    subject: dict
    auth_session_id: str | None = None


@dataclass(frozen=True)
class CookingRealtimeSession:
    mode: Literal["agent_backed_websocket"]
    session_id: str
    websocket_url: str
    websocket_ticket: str
    websocket_ticket_expires_at: datetime
    expires_at: datetime
