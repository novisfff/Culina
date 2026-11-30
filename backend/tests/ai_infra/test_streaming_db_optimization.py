from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.runtime.provider import BaseChatProvider, ChatProviderResult
from app.ai.workflows.runner_support.delta_coalescer import TextDeltaCoalescer
from app.ai.workspace_service import AIApplicationService
from app.core.config import Settings
from app.db.session import engine_pool_kwargs
from app.models.domain import AIConversationEvent, MediaAsset
from app.services.ai_operations.run_cancellation import (
    clear_run_cancellation_signal,
    is_run_cancellation_signaled,
    signal_run_cancellation,
)
from app.services.media_access_projection import rehydrate_media_access_ephemeral
from tests.ai_infra._support import AIAgentInfraTestCase


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _RapidTokenStreamingProvider(BaseChatProvider):
    model_name = "rapid-token-model"

    def __init__(self, chunks: list[str]) -> None:
        self.chunks = chunks

    def generate(self, *, system: str, user: str) -> ChatProviderResult:
        return ChatProviderResult(text="".join(self.chunks), status="completed", model=self.model_name)

    def stream_generate(self, *, system: str, user: str):
        yield from self.chunks

    def generate_with_tools(
        self,
        *,
        system: str,
        user: str,
        tools,
        tool_handler,
        message_handler=None,
        max_rounds: int = 8,
    ) -> ChatProviderResult:
        del system, user, tools, tool_handler, max_rounds
        for chunk in self.chunks:
            if message_handler is not None:
                message_handler(chunk)
        return ChatProviderResult(
            text="".join(self.chunks),
            status="completed",
            model=self.model_name,
        )


def test_delta_coalescer_flushes_first_chunk_immediately_and_batches_rapid_chunks() -> None:
    clock = _FakeClock()
    emitted: list[dict[str, str]] = []
    coalescer = TextDeltaCoalescer(
        persist_and_emit=lambda payload: emitted.append(dict(payload)),
        flush_interval_seconds=0.15,
        max_buffered_chars=10,
        clock=clock,
    )

    # First token for part-1 flushes immediately (zero TTFT latency).
    coalescer.push({"message_id": "m1", "part_id": "p1", "delta": "你"})
    assert [item["delta"] for item in emitted] == ["你"]

    # Rapid tiny tokens stay buffered until char cap (10 chars) is hit.
    for ch in ["好", "，", "今", "晚", "吃", "什", "么", "好", "呢"]:
        clock.advance(0.01)
        coalescer.push({"message_id": "m1", "part_id": "p1", "delta": ch})
    assert len(emitted) == 1
    assert coalescer.has_pending is True

    # 10th buffered character triggers flush.
    clock.advance(0.01)
    coalescer.push({"message_id": "m1", "part_id": "p1", "delta": "？"})
    assert [item["delta"] for item in emitted] == ["你", "好，今晚吃什么好呢？"]
    assert coalescer.has_pending is False

    # Paragraph break flushes immediately.
    clock.advance(0.01)
    coalescer.push({"message_id": "m1", "part_id": "p1", "delta": "第一段"})
    assert len(emitted) == 2
    coalescer.push({"message_id": "m1", "part_id": "p1", "delta": "\n\n"})
    assert [item["delta"] for item in emitted] == ["你", "好，今晚吃什么好呢？", "第一段\n\n"]


def test_delta_coalescer_flushes_on_part_switch_and_idle_tick() -> None:
    clock = _FakeClock()
    emitted: list[dict[str, str]] = []
    coalescer = TextDeltaCoalescer(
        persist_and_emit=lambda payload: emitted.append(dict(payload)),
        flush_interval_seconds=0.15,
        max_buffered_chars=64,
        clock=clock,
    )

    coalescer.push({"message_id": "m1", "part_id": "p1", "delta": "A"})
    coalescer.push({"message_id": "m1", "part_id": "p1", "delta": "B"})
    coalescer.push({"message_id": "m1", "part_id": "p1", "delta": "C"})
    assert [item["delta"] for item in emitted] == ["A"]

    # Before 150ms idle tick does not flush.
    clock.advance(0.10)
    assert coalescer.flush_if_due() is False
    assert len(emitted) == 1

    # After 150ms idle tick flushes buffered "BC".
    clock.advance(0.06)
    assert coalescer.flush_if_due() is True
    assert [item["delta"] for item in emitted] == ["A", "BC"]

    # Switching part_id flushes prior part first, then flushes new part's first token immediately.
    coalescer.push({"message_id": "m1", "part_id": "p1", "delta": "D"})
    coalescer.push({"message_id": "m1", "part_id": "p2", "delta": "X"})
    assert [(item["part_id"], item["delta"]) for item in emitted] == [
        ("p1", "A"),
        ("p1", "BC"),
        ("p1", "D"),
        ("p2", "X"),
    ]


def test_in_process_cancel_signal_lifecycle() -> None:
    run_id = "agent_run-signal-test"
    clear_run_cancellation_signal(run_id)
    assert is_run_cancellation_signaled(run_id) is False
    signal_run_cancellation(run_id, ttl_seconds=60.0)
    assert is_run_cancellation_signaled(run_id) is True
    clear_run_cancellation_signal(run_id)
    assert is_run_cancellation_signaled(run_id) is False


def test_engine_pool_kwargs_for_mysql_and_sqlite_and_validation() -> None:
    mysql_settings = Settings(_env_file=None, db_pool_size=24, db_max_overflow=36, db_pool_timeout_seconds=12, db_pool_recycle_seconds=900)
    kwargs = engine_pool_kwargs(mysql_settings)
    assert kwargs["pool_pre_ping"] is True
    assert kwargs["pool_size"] == 24
    assert kwargs["max_overflow"] == 36
    assert kwargs["pool_timeout"] == 12
    assert kwargs["pool_recycle"] == 900

    class _SqliteSettings(Settings):
        @property
        def database_url(self) -> str:
            return "sqlite:///:memory:"

    sqlite_kwargs = engine_pool_kwargs(_SqliteSettings(_env_file=None))
    assert "pool_size" not in sqlite_kwargs
    assert "max_overflow" not in sqlite_kwargs

    with pytest.raises(ValueError, match="DB_POOL_SIZE"):
        Settings(_env_file=None, db_pool_size=0)
    with pytest.raises(ValueError, match="DB_MAX_OVERFLOW"):
        Settings(_env_file=None, db_max_overflow=-1)


def test_rehydrate_media_access_ephemeral_skips_db_without_media_refs(tmp_path) -> None:
    from sqlalchemy import create_engine
    from app.db.base import Base

    class _FailOnConnectBind:
        dialect = type("D", (), {"name": "mysql"})()
        pool = object()

        def connect(self):
            raise AssertionError("DB must not be touched when payload has no media references")

    plain_payload = {"message_id": "m1", "delta": "纯文本增量"}
    assert (
        rehydrate_media_access_ephemeral(_FailOnConnectBind(), family_id="fam-1", payload=plain_payload)
        == plain_payload
    )

    from app.core.enums import MediaSource

    engine = create_engine(f"sqlite:///{tmp_path / 'media_rehydrate.db'}", future=True)
    Base.metadata.create_all(engine)
    try:
        with Session(bind=engine) as db:
            db.add(
                MediaAsset(
                    id="media-ephemeral-1",
                    family_id="fam-1",
                    name="test.jpg",
                    entity_type="ai_message",
                    entity_id="msg-1",
                    file_path="families/fam-1/ai/test.jpg",
                    url="/media/families/fam-1/ai/test.jpg",
                    source=MediaSource.UPLOAD,
                    variants={},
                )
            )
            db.commit()

        payload = {"asset": {"id": "media-ephemeral-1", "url": "/media/legacy"}}
        projected = rehydrate_media_access_ephemeral(engine, family_id="fam-1", payload=payload)
        assert projected["asset"]["id"] == "media-ephemeral-1"
        assert "/api/media/media-ephemeral-1/content" in projected["asset"]["url"]
    finally:
        engine.dispose()


class AIStreamingDbOptimizationTestCase(AIAgentInfraTestCase):
    def test_stream_chat_coalesces_deltas_and_scopes_response_timeline_events(self) -> None:
        turn1_provider = _RapidTokenStreamingProvider(["第一轮", "回复。"])
        with self.SessionLocal() as db:
            turn1_events = list(
                AIApplicationService(db, provider=turn1_provider).stream_chat(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    message="第一轮问题",
                    client_run_id="agent_run-opt-turn-1",
                )
            )
        turn1_response = next(data for name, data in turn1_events if name == "response")
        conversation_id = turn1_response["conversation_id"]
        turn1_max_seq = max(item["sequence"] for item in turn1_response["timeline_events"])

        # Turn 2 streams 50 tiny 2-character chunks (100 chars total).
        turn2_chunks = [f"词{i:02d}" for i in range(50)]
        turn2_expected = "".join(turn2_chunks)
        turn2_provider = _RapidTokenStreamingProvider(turn2_chunks)
        with self.SessionLocal() as db:
            turn2_events = list(
                AIApplicationService(db, provider=turn2_provider).stream_chat(
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conversation_id,
                    message="第二轮问题",
                    client_run_id="agent_run-opt-turn-2",
                )
            )

        turn2_response = next(data for name, data in turn2_events if name == "response")
        streamed_deltas = [data["delta"] for name, data in turn2_events if name == "message_delta"]
        assert "".join(streamed_deltas) == turn2_expected
        assert turn2_response["message"]["content"] == turn2_expected
        # 50 chunks (150 chars) should coalesce into far fewer DB commits than 50.
        assert len(streamed_deltas) <= 10

        # Response timeline_events for Turn 2 must only include Turn 2's slice (not Turn 1's history).
        turn2_sequences = [item["sequence"] for item in turn2_response["timeline_events"]]
        assert turn2_sequences
        assert min(turn2_sequences) > turn1_max_seq

        with self.SessionLocal() as db:
            persisted_turn2_delta_events = list(
                db.scalars(
                    select(AIConversationEvent).where(
                        AIConversationEvent.family_id == self.family.id,
                        AIConversationEvent.conversation_id == conversation_id,
                        AIConversationEvent.run_id == "agent_run-opt-turn-2",
                        AIConversationEvent.event_type.in_(["part.appended", "part.delta"]),
                    )
                )
            )
            assert len(persisted_turn2_delta_events) == len(streamed_deltas)


def test_sse_stream_chat_on_non_static_pool_does_not_detach_auth_or_fail(tmp_path, monkeypatch) -> None:
    import asyncio
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import QueuePool

    from app.ai.runtime.factory import FixedChatProviderFactory
    from app.schemas.ai import AIChatRequest
    from app.api import ai as ai_api
    from app.core.enums import MembershipStatus, UserRole
    from app.db.base import Base
    from app.models.domain import Family, Membership, User

    engine = create_engine(
        f"sqlite:///{tmp_path / 'sse_queue_pool.db'}",
        poolclass=QueuePool,
        pool_size=4,
        max_overflow=0,
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(engine)
    # Match production SessionLocal defaults: expire_on_commit=True.
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True, class_=Session)
    try:
        with SessionFactory() as seed_db:
            seed_db.add(Family(id="fam-sse", name="SSE 家庭", motto="", location=""))
            seed_db.add(User(id="usr-sse", username="usr-sse", display_name="SSE", avatar_seed="S", is_active=True))
            seed_db.add(
                Membership(
                    id="mem-sse",
                    family_id="fam-sse",
                    user_id="usr-sse",
                    role=UserRole.OWNER,
                    status=MembershipStatus.ACTIVE,
                )
            )
            seed_db.commit()

        provider = _RapidTokenStreamingProvider(["你好", "，", "测试通过！"])
        orig_init = ai_api.AIApplicationService.__init__

        def patched_init(self, db, provider_factory=None, **kwargs):
            orig_init(self, db, provider_factory=provider_factory or FixedChatProviderFactory(provider), **kwargs)

        monkeypatch.setattr(ai_api.AIApplicationService, "__init__", patched_init)

        async def _collect_stream(body_iterator) -> list[str]:
            collected: list[str] = []
            async for chunk in body_iterator:
                collected.append(chunk.decode("utf-8") if isinstance(chunk, bytes) else str(chunk))
            return collected

        with SessionFactory() as request_db:
            user = request_db.get(User, "usr-sse")
            membership = request_db.get(Membership, "mem-sse")
            assert user is not None and membership is not None
            response = ai_api.stream_chat_ai(
                payload=AIChatRequest(message="今晚吃什么", client_run_id="agent_run-sse-detached-check"),
                auth=(user, membership),
                db=request_db,
                capabilities=ai_api.DraftContractCapabilities(values=frozenset()),
            )
            frames = asyncio.run(_collect_stream(response.body_iterator))

        joined = "".join(frames)
        assert "event: response" in joined
        assert "你好，测试通过！" in joined
        assert "DetachedInstanceError" not in joined
        assert engine.pool.checkedout() == 0
    finally:
        engine.dispose()


def test_generate_recipe_draft_releases_connection_before_provider_call_on_expire_on_commit(tmp_path) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import QueuePool

    from app.core.enums import MembershipStatus, UserRole
    from app.db.base import Base
    from app.models.domain import Family, Membership, User

    engine = create_engine(
        f"sqlite:///{tmp_path / 'recipe_draft_pool.db'}",
        poolclass=QueuePool,
        pool_size=2,
        max_overflow=0,
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True, class_=Session)
    try:
        with SessionFactory() as seed_db:
            seed_db.add(Family(id="fam-rd", name="菜谱家庭", motto="", location=""))
            seed_db.add(User(id="usr-rd", username="usr-rd", display_name="RD", avatar_seed="R", is_active=True))
            seed_db.add(
                Membership(
                    id="mem-rd",
                    family_id="fam-rd",
                    user_id="usr-rd",
                    role=UserRole.OWNER,
                    status=MembershipStatus.ACTIVE,
                )
            )
            seed_db.commit()

        observed: dict[str, object] = {}

        class _CheckingProvider(BaseChatProvider):
            model_name = "checking-recipe-model"

            def generate(self, *, system: str, user: str) -> ChatProviderResult:
                del system, user
                return ChatProviderResult(text="", status="completed", model=self.model_name)

            def generate_with_tools(
                self,
                *,
                system: str,
                user: str,
                tools,
                tool_handler,
                trace_recorder=None,
                usage_attribution=None,
                max_rounds: int = 4,
            ) -> ChatProviderResult:
                del system, user, tools, tool_handler, trace_recorder, usage_attribution, max_rounds
                observed["in_transaction"] = req_db.in_transaction()
                observed["checkedout"] = engine.pool.checkedout()
                return ChatProviderResult(text="done", status="completed", model=self.model_name)

        with SessionFactory() as req_db:
            AIApplicationService(req_db, provider=_CheckingProvider()).generate_recipe_draft(
                family_id="fam-rd",
                user_id="usr-rd",
                prompt="番茄炒蛋",
                subject={},
                generate_image=False,
            )
            req_db.commit()

        assert observed == {"in_transaction": False, "checkedout": 0}
        assert engine.pool.checkedout() == 0
    finally:
        engine.dispose()


def test_build_dispatch_credential_resolver_uses_ephemeral_session_without_pool_leak(tmp_path) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import QueuePool

    from app.db.base import Base
    from app.db.session import SessionLocal
    from app.services.family_model_settings.resolver import (
        FamilyModelConfigurationResolver,
        build_dispatch_credential_resolver,
    )
    from app.services.family_model_settings.types import DispatchCredential, ResolvedCapabilityBinding

    engine = create_engine(
        f"sqlite:///{tmp_path / 'ephemeral_cred.db'}",
        poolclass=QueuePool,
        pool_size=2,
        max_overflow=0,
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True, class_=Session)
    seen_session_ids: list[int] = []

    class _FakeResolver(FamilyModelConfigurationResolver):
        def resolve_dispatch_credential(self, binding, credential_secret_version_id):
            seen_session_ids.append(id(self.db))
            # Perform an actual DB round-trip to force connection checkout on self.db.
            self.db.execute(select(1)).scalar_one()
            return DispatchCredential(
                family_id=binding.family_id,
                provider_profile_id=binding.provider_profile_id,
                secret_version_id=credential_secret_version_id,
                api_key="ephemeral-key",
            )

    try:
        with SessionFactory() as handshake_db:
            handshake_id = id(handshake_db)
            resolver = _FakeResolver(handshake_db)
            callback = build_dispatch_credential_resolver(
                resolver,
                session_factory=SessionLocal,
                resolver_factory=lambda db: _FakeResolver(db),
                default_session_factory=SessionLocal,
            )
            closed_handshake = handshake_db

        # Handshake session is now closed and checked back in.
        assert engine.pool.checkedout() == 0
        binding = ResolvedCapabilityBinding(
            family_id="fam-1",
            config_revision_id="rev-1",
            capability="realtime_audio",
            variant_key="default",
            provider_profile_id="prof-1",
            provider_profile_version_id="profv-1",
            adapter_kind="dashscope",
            auth_mode="api_key",
            endpoint="https://dashscope.aliyuncs.com/compatible-mode/v1",
            websocket_endpoint="wss://dashscope.aliyuncs.com/api-ws/v1/realtime",
            requested_model="qwen-omni-turbo-realtime",
            billing_model="qwen-omni-turbo-realtime",
            billing_scheme_key="realtime-v1",
            options={},
        )
        credential = callback(binding, "sec-v1")
        assert credential.api_key == "ephemeral-key"
        # Must NOT touch the closed handshake session and must immediately return its pool connection.
        assert seen_session_ids and seen_session_ids[0] != handshake_id
        assert closed_handshake.in_transaction() is False
        assert engine.pool.checkedout() == 0
    finally:
        engine.dispose()


def test_check_stream_cancelled_aborts_before_flushing_overdue_deltas(tmp_path) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.ai.errors import AIExecutionCancelled
    from app.ai.runtime.factory import FixedChatProviderFactory
    from app.ai.workflows.runner import WorkspaceGraphRunner
    from app.core.enums import MembershipStatus, UserRole
    from app.db.base import Base
    from app.models.domain import AIAgentRun, Family, Membership, User

    engine = create_engine(f"sqlite:///{tmp_path / 'cancel_order.db'}", future=True)
    Base.metadata.create_all(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True, class_=Session)
    try:
        with SessionFactory() as seed_db:
            seed_db.add(Family(id="fam-co", name="Cancel Order", motto="", location=""))
            seed_db.add(User(id="usr-co", username="usr-co", display_name="CO", avatar_seed="C", is_active=True))
            seed_db.add(
                Membership(
                    id="mem-co",
                    family_id="fam-co",
                    user_id="usr-co",
                    role=UserRole.OWNER,
                    status=MembershipStatus.ACTIVE,
                )
            )
            seed_db.add(
                AIAgentRun(
                    id="run-cancel-order",
                    family_id="fam-co",
                    agent_key="workspace_orchestrator",
                    feature_key="ai_chat",
                    intent="general_chat",
                    status="running",
                    created_by="usr-co",
                )
            )
            seed_db.commit()

        flushed: list[str] = []
        clock = _FakeClock()
        coalescer = TextDeltaCoalescer(
            persist_and_emit=lambda payload: flushed.append(str(payload["delta"])),
            flush_interval_seconds=0.15,
            max_buffered_chars=64,
            clock=clock,
        )
        coalescer.push({"message_id": "m1", "part_id": "p1", "delta": "A"})
        coalescer.push({"message_id": "m1", "part_id": "p1", "delta": "B"})
        clock.advance(1.0)
        assert flushed == ["A"]
        assert coalescer.has_pending is True

        with SessionFactory() as db:
            service = AIApplicationService(
                db,
                provider_factory=FixedChatProviderFactory(_RapidTokenStreamingProvider(["x"])),
            )
            runner = WorkspaceGraphRunner(service)
            runner._active_delta_coalescers = [coalescer]
            runner._cancel_requested_throttled = lambda _run_id: True  # type: ignore[method-assign]
            with runner._execution_scope(family_id="fam-co", run_id="run-cancel-order"):
                runner._bind_provider_for_run(family_id="fam-co", run_id="run-cancel-order")
                cancel_check = getattr(runner.provider, "_cancel_check", None)
                assert callable(cancel_check)
                with pytest.raises(AIExecutionCancelled):
                    cancel_check()

        assert flushed == ["A"]
        assert coalescer.has_pending is True
    finally:
        engine.dispose()
