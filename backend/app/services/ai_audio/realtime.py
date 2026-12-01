from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from threading import RLock
from typing import Literal

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.enums import (
    ModelUsageAttributionKind,
    ModelUsageMeter,
    ModelUsageMeterRole,
    ModelUsageOperationSource,
    ModelUsageQuantitySource,
)
from app.core.utils import utcnow
from app.db.session import SessionLocal
from app.services.family_model_settings.types import ResolvedCapabilityBinding
from app.services.model_usage.decimal_math import quantize_quantity
from app.services.model_usage.errors import ModelUsageContractError
from app.services.model_usage.simple_recorder import (
    build_simple_usage_record_for_binding,
    record_simple_usage,
    simple_meter,
)
from app.services.model_usage.types import UsageAttribution


MAX_REALTIME_AUDIO_SEGMENT_SECONDS = Decimal("30")


@dataclass(slots=True)
class CumulativeAudioClock:
    """Server-observed, content-free duration clock for a voice session."""

    total: Decimal = Decimal("0")

    def add(self, duration_seconds: Decimal) -> None:
        if not isinstance(duration_seconds, Decimal):
            raise ModelUsageContractError("realtime_audio_clock_invalid")
        try:
            normalized = quantize_quantity(duration_seconds)
        except (TypeError, ValueError, ArithmeticError) as exc:
            raise ModelUsageContractError("realtime_audio_clock_invalid") from exc
        if normalized != duration_seconds:
            raise ModelUsageContractError("realtime_audio_clock_invalid")
        self.total += normalized


@dataclass(slots=True)
class CumulativeCharacterClock:
    total: Decimal = Decimal("0")

    def add(self, character_count: int) -> None:
        if (
            isinstance(character_count, bool)
            or not isinstance(character_count, int)
            or character_count <= 0
        ):
            raise ModelUsageContractError("realtime_tts_character_count_invalid")
        self.total += Decimal(character_count)


@dataclass(frozen=True, slots=True)
class RealtimeLeaseOutcome:
    """Gate decision for a realtime provider audio send."""

    decision: Literal["active", "ended"]
    error_code: str | None = None

    @property
    def may_send_audio(self) -> bool:
        return self.decision == "active"


@dataclass(slots=True)
class RealtimeProviderOperation:
    """An in-gate remote provider operation for one live realtime session."""

    scope: RealtimeProviderScope
    outcome: RealtimeLeaseOutcome
    aborted: bool = False

    @property
    def decision(self) -> str:
        return self.outcome.decision

    @property
    def error_code(self) -> str | None:
        return self.outcome.error_code

    def add_input_seconds(self, duration_seconds: Decimal) -> None:
        self._require_active().input_clock.add(duration_seconds)

    def add_output_seconds(self, duration_seconds: Decimal) -> None:
        self._require_active().output_clock.add(duration_seconds)

    def add_tts_characters(self, character_count: int) -> None:
        self._require_active().tts_character_clock.add(character_count)

    def abort_before_provider_send(self) -> RealtimeLeaseOutcome:
        self.aborted = True
        self.outcome = RealtimeLeaseOutcome(decision="ended")
        return self.outcome

    def _require_active(self) -> RealtimeProviderScope:
        if not self.outcome.may_send_audio:
            raise ModelUsageContractError("realtime_provider_send_not_authorized")
        return self.scope


@dataclass(slots=True)
class RealtimeVoiceSessionState:
    session_id: str
    family_id: str
    user_id: str
    # A realtime session is pinned to one immutable family configuration
    # revision.  It does not remember a provider label selected by a client.
    config_revision_id: str
    provider_profile_id: str
    provider_profile_version_id: str
    requested_model: str
    binding_identity_checksum: str
    adapter_kind: str
    recipe_id: str
    cook_session_id: str
    session_revision: int
    subject: dict
    created_at: datetime
    expires_at: datetime
    status: str = "listening"
    last_user_transcript: str = ""
    last_ai_run_id: str = ""
    realtime_usage_scope: RealtimeProviderScope | None = None
    remote_voice_ended: bool = False
    connection_ticket_id: str = ""
    connection_ticket_consumed: bool = False
    usage_lease_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


@dataclass(slots=True)
class RealtimeProviderScope:
    """Serialize remote-audio sends and record one summary usage event on session close."""

    session: RealtimeVoiceSessionState
    binding: ResolvedCapabilityBinding
    session_factory: Callable[[], Session] = SessionLocal
    input_clock: CumulativeAudioClock = field(default_factory=CumulativeAudioClock)
    output_clock: CumulativeAudioClock = field(default_factory=CumulativeAudioClock)
    tts_character_clock: CumulativeCharacterClock = field(
        default_factory=CumulativeCharacterClock
    )
    _usage_recorded: bool = field(default=False, init=False, repr=False)

    @asynccontextmanager
    async def provider_audio_operation(
        self,
        *,
        turn_id: str,
        segment: str,
        direction: Literal["input", "output"],
        provider_model: str,
        at: datetime | None = None,
    ) -> AsyncIterator[RealtimeProviderOperation]:
        """Hold the session gate throughout one actual remote audio send."""

        del turn_id, segment, direction
        if provider_model != self.binding.requested_model:
            raise ModelUsageContractError("realtime_provider_model_mismatch")
        async with self.session.usage_lease_lock:
            operation_at = at or utcnow()
            if self.session.remote_voice_ended or operation_at >= self.session.expires_at:
                self.session.remote_voice_ended = True
                self._record_summary_locked(completed_at=operation_at)
                yield RealtimeProviderOperation(
                    scope=self,
                    outcome=RealtimeLeaseOutcome(
                        decision="ended",
                        error_code="realtime_session_expired",
                    ),
                )
                return

            remaining_seconds = (self.session.expires_at - operation_at).total_seconds()
            if remaining_seconds <= 0:
                self.session.remote_voice_ended = True
                self._record_summary_locked(completed_at=operation_at)
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail={
                        "code": "realtime_session_expired",
                        "message": "本次语音会话已结束，可以继续使用文字。",
                    },
                )

            operation = RealtimeProviderOperation(
                scope=self,
                outcome=RealtimeLeaseOutcome(decision="active"),
            )
            try:
                async with asyncio.timeout(remaining_seconds):
                    yield operation
            except TimeoutError as exc:
                self.session.remote_voice_ended = True
                self._record_summary_locked(completed_at=utcnow())
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail={
                        "code": "realtime_session_expired",
                        "message": "本次语音会话已结束，可以继续使用文字。",
                    },
                ) from exc

    async def record_session_usage_once(
        self,
        *,
        at: datetime | None = None,
        completion_reason: str = "session_end",
    ) -> RealtimeLeaseOutcome:
        """Persist one summary simple-mode usage record when the voice session closes."""

        del completion_reason
        async with self.session.usage_lease_lock:
            self.session.remote_voice_ended = True
            self._record_summary_locked(completed_at=at or utcnow())
            return RealtimeLeaseOutcome(decision="ended")

    def _record_summary_locked(self, *, completed_at: datetime) -> None:
        if self._usage_recorded:
            return
        self._usage_recorded = True
        if (
            self.input_clock.total <= 0
            and self.tts_character_clock.total <= 0
            and self.output_clock.total <= 0
        ):
            return
        meters = [
            simple_meter(
                ModelUsageMeter.AUDIO_INPUT_SECONDS,
                self.input_clock.total,
                role=ModelUsageMeterRole.BILLABLE,
                source=ModelUsageQuantitySource.SERVER_MEASURED,
            ),
            simple_meter(
                ModelUsageMeter.TTS_CHARACTERS,
                self.tts_character_clock.total,
                role=ModelUsageMeterRole.BILLABLE,
                source=ModelUsageQuantitySource.SERVER_MEASURED,
            ),
        ]
        if self.output_clock.total > 0:
            meters.append(
                simple_meter(
                    ModelUsageMeter.AUDIO_OUTPUT_SECONDS,
                    self.output_clock.total,
                    role=ModelUsageMeterRole.INFORMATIONAL,
                    source=ModelUsageQuantitySource.SERVER_MEASURED,
                )
            )
        attribution = UsageAttribution(
            family_id=self.session.family_id,
            attribution_kind=ModelUsageAttributionKind.USER,
            actor_user_id=self.session.user_id,
            operation_source=ModelUsageOperationSource.INTERACTIVE,
            logical_operation_id=self.session.session_id,
        )
        record_simple_usage(
            build_simple_usage_record_for_binding(
                binding=self.binding,
                attribution=attribution,
                meters=meters,
                reported_model=self.binding.requested_model,
                attempt_key=f"realtime:{self.session.session_id}",
                dispatched_at=self.session.created_at,
                completed_at=completed_at,
            ),
            session_factory=self.session_factory,
        )


class RealtimeVoiceSessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, RealtimeVoiceSessionState] = {}
        self._lock = RLock()

    def put(self, state: RealtimeVoiceSessionState) -> None:
        with self._lock:
            self._cleanup_locked()
            stale_session_ids = [
                session_id
                for session_id, existing in self._sessions.items()
                if existing.family_id == state.family_id and existing.user_id == state.user_id
            ]
            for session_id in stale_session_ids:
                self._sessions.pop(session_id, None)
            self._sessions[state.session_id] = state

    def get(self, session_id: str) -> RealtimeVoiceSessionState:
        with self._lock:
            return self._get_locked(session_id)

    def require_owner(self, session_id: str, *, family_id: str, user_id: str) -> RealtimeVoiceSessionState:
        state = self.get(session_id)
        if state.family_id != family_id or state.user_id != user_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Voice session is not available")
        return state

    def consume_connection_ticket(
        self,
        session_id: str,
        *,
        family_id: str,
        user_id: str,
        ticket_id: str,
    ) -> RealtimeVoiceSessionState:
        with self._lock:
            state = self._get_locked(session_id)
            if state.family_id != family_id or state.user_id != user_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Voice session is not available",
                )
            if (
                not ticket_id
                or ticket_id != state.connection_ticket_id
                or state.connection_ticket_consumed
            ):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Voice connection ticket is invalid",
                )
            state.connection_ticket_consumed = True
            return state

    def close(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()

    def _cleanup_locked(self) -> None:
        now = utcnow()
        expired = [session_id for session_id, state in self._sessions.items() if state.expires_at <= now]
        for session_id in expired:
            self._sessions.pop(session_id, None)

    def _get_locked(self, session_id: str) -> RealtimeVoiceSessionState:
        self._cleanup_locked()
        state = self._sessions.get(session_id)
        if state is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Voice session not found",
            )
        return state


realtime_voice_session_store = RealtimeVoiceSessionStore()
