from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.websockets import WebSocketDisconnect

from app.core.enums import MembershipStatus, UserRole
from app.core.security import create_access_token
from app.core.utils import utcnow
from app.db.session import get_db
from app.main import app
from app.models.domain import Base, Family, Membership, User
from app.services.access_tickets import create_realtime_websocket_ticket
from app.services.ai_audio.realtime import (
    RealtimeVoiceSessionState,
    RealtimeVoiceSessionStore,
    realtime_voice_session_store,
)
from app.services.ai_audio.service import AIAudioService

class _Scope:
    async def finish_current_lease_once(self, **_kwargs):
        return SimpleNamespace(decision="ended", error_code=None)


def _state(*, ticket_id: str = "") -> RealtimeVoiceSessionState:
    state = RealtimeVoiceSessionState(
        session_id="voice-a",
        family_id="family-a",
        user_id="user-a",
        config_revision_id="revision-a",
        provider_profile_id="profile-a",
        provider_profile_version_id="profile-version-a",
        requested_model="realtime-model",
        binding_identity_checksum="checksum-a",
        adapter_kind="dashscope",
        recipe_id="recipe-a",
        cook_session_id="cook-a",
        session_revision=1,
        subject={"source": "recipe_cook_page", "extra": {"surface": "recipe_cook_page"}},
        created_at=utcnow(),
        expires_at=utcnow() + timedelta(minutes=5),
        realtime_usage_scope=_Scope(),  # type: ignore[arg-type]
    )
    if hasattr(state, "connection_ticket_id"):
        state.connection_ticket_id = ticket_id
    return state


@pytest.fixture
def realtime_client(monkeypatch):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    local_session = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )
    with local_session() as db:
        db.add_all(
            [
                Family(id="family-a", name="家庭 A", motto="", location=""),
                User(
                    id="user-a",
                    username="voice-a",
                    display_name="Voice A",
                    avatar_seed="",
                    is_active=True,
                ),
                Membership(
                    id="membership-a",
                    family_id="family-a",
                    user_id="user-a",
                    role=UserRole.OWNER,
                    status=MembershipStatus.ACTIVE,
                ),
            ]
        )
        db.commit()

    def override_db():
        with local_session() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr(
        AIAudioService,
        "realtime_runtime_for_session",
        lambda _self, _session: object(),
    )
    realtime_voice_session_store.clear()
    yield TestClient(app)
    realtime_voice_session_store.clear()
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_access_token_query_is_rejected_by_realtime_websocket(realtime_client: TestClient) -> None:
    realtime_voice_session_store.put(_state())
    access_token = create_access_token("user-a", session_id="session-a")

    with pytest.raises(WebSocketDisconnect) as exc_info:
        with realtime_client.websocket_connect(
            f"/api/ai/realtime/cooking/sessions/voice-a/ws?token={access_token}"
        ) as websocket:
            websocket.receive_json()

    assert exc_info.value.code == 4401


def test_short_lived_subprotocol_ticket_connects_and_replay_is_rejected(
    realtime_client: TestClient,
) -> None:
    encoded = create_realtime_websocket_ticket(
        session_id="voice-a",
        family_id="family-a",
        user_id="user-a",
    )
    realtime_voice_session_store.put(_state(ticket_id=encoded.ticket_id))
    protocols = ["culina-realtime", f"culina-ticket.{encoded.token}"]
    path = "/api/ai/realtime/cooking/sessions/voice-a/ws"

    with realtime_client.websocket_connect(path, subprotocols=protocols) as first:
        assert first.accepted_subprotocol == "culina-realtime"
        assert first.receive_json()["status"] == "listening"
        with pytest.raises(WebSocketDisconnect) as replay:
            with realtime_client.websocket_connect(path, subprotocols=protocols) as second:
                second.receive_json()
        assert replay.value.code == 4401
        first.send_json({"type": "hangup"})
        assert first.receive_json()["status"] == "closed"


def test_connection_ticket_store_is_family_bound_and_single_use() -> None:
    store = RealtimeVoiceSessionStore()
    store.put(_state(ticket_id="ticket-a"))

    with pytest.raises(HTTPException) as other_family:
        store.consume_connection_ticket(
            "voice-a",
            family_id="family-b",
            user_id="user-a",
            ticket_id="ticket-a",
        )
    assert other_family.value.status_code == 403

    assert store.consume_connection_ticket(
        "voice-a",
        family_id="family-a",
        user_id="user-a",
        ticket_id="ticket-a",
    ).session_id == "voice-a"

    with pytest.raises(HTTPException) as replay:
        store.consume_connection_ticket(
            "voice-a",
            family_id="family-a",
            user_id="user-a",
            ticket_id="ticket-a",
        )
    assert replay.value.status_code == 401


def test_realtime_ticket_with_revoked_auth_session_is_rejected_and_malformed_json_does_not_leak(
    realtime_client: TestClient,
) -> None:
    revoked_ticket = create_realtime_websocket_ticket(
        session_id="voice-a",
        family_id="family-a",
        user_id="user-a",
        auth_session_id="non-existent-auth-session",
    )
    realtime_voice_session_store.put(_state(ticket_id=revoked_ticket.ticket_id))
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with realtime_client.websocket_connect(
            "/api/ai/realtime/cooking/sessions/voice-a/ws",
            subprotocols=["culina-realtime", f"culina-ticket.{revoked_ticket.token}"],
        ) as ws:
            ws.receive_json()
    assert exc_info.value.code == 4401

    valid_ticket = create_realtime_websocket_ticket(
        session_id="voice-a",
        family_id="family-a",
        user_id="user-a",
    )
    realtime_voice_session_store.put(_state(ticket_id=valid_ticket.ticket_id))
    with realtime_client.websocket_connect(
        "/api/ai/realtime/cooking/sessions/voice-a/ws",
        subprotocols=["culina-realtime", f"culina-ticket.{valid_ticket.token}"],
    ) as ws:
        assert ws.receive_json()["status"] == "listening"
        ws.send_text("not-valid-json")
        assert ws.receive_json()["type"] == "error"
        ws.send_json(["not-an-object"])
        assert ws.receive_json()["type"] == "error"
    # Disconnecting after malformed frames must still close and evict the session.
    with pytest.raises(HTTPException) as missing:
        realtime_voice_session_store.get("voice-a")
    assert missing.value.status_code == 404


def test_realtime_ws_session_expired_finalizes_lease_and_hangup_teardown_runs_once(
    realtime_client: TestClient,
) -> None:
    finish_calls: list[str] = []

    class _RecordingPendingScope:
        async def finish_current_lease_once(self, *, completion_reason: str, **_kwargs):
            finish_calls.append(completion_reason)
            return SimpleNamespace(decision="settlement_pending", error_code="settlement_pending")

    # 1. Hangup with settlement_pending must finalize lease once and not send on closed socket.
    hangup_ticket = create_realtime_websocket_ticket(
        session_id="voice-a",
        family_id="family-a",
        user_id="user-a",
    )
    hangup_state = _state(ticket_id=hangup_ticket.ticket_id)
    hangup_state.realtime_usage_scope = _RecordingPendingScope()  # type: ignore[assignment]
    realtime_voice_session_store.put(hangup_state)
    with realtime_client.websocket_connect(
        "/api/ai/realtime/cooking/sessions/voice-a/ws",
        subprotocols=["culina-realtime", f"culina-ticket.{hangup_ticket.token}"],
    ) as ws:
        assert ws.receive_json()["status"] == "listening"
        ws.send_json({"type": "hangup"})
        assert ws.receive_json()["type"] == "usage_limit"
        assert ws.receive_json()["status"] == "closed"
    assert finish_calls == ["hangup"]

    # 2. Expired session on next turn must finalize active lease once before closing.
    finish_calls.clear()
    expired_ticket = create_realtime_websocket_ticket(
        session_id="voice-a",
        family_id="family-a",
        user_id="user-a",
    )
    expired_state = _state(ticket_id=expired_ticket.ticket_id)
    expired_state.realtime_usage_scope = _RecordingPendingScope()  # type: ignore[assignment]
    realtime_voice_session_store.put(expired_state)
    with realtime_client.websocket_connect(
        "/api/ai/realtime/cooking/sessions/voice-a/ws",
        subprotocols=["culina-realtime", f"culina-ticket.{expired_ticket.token}"],
    ) as ws:
        assert ws.receive_json()["status"] == "listening"
        expired_state.expires_at = utcnow() - timedelta(seconds=1)
        ws.send_json({"type": "user_transcript_done", "text": "继续"})
        assert ws.receive_json()["type"] == "usage_limit"
        expired_err = ws.receive_json()
        assert expired_err["type"] == "error"
        assert "到期" in expired_err["message"]
    assert finish_calls == ["session_expired"]
