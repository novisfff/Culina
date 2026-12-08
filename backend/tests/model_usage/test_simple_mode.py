from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import (
    FamilyModelPricePurpose,
    ModelUsageAttributionKind,
    ModelUsageCapability,
    ModelUsageExecutionCertainty,
    ModelUsageMeasurementStatus,
    ModelUsageMeter,
    ModelUsageMeterRole,
    ModelUsageOperationSource,
    ModelUsagePricingStatus,
    ModelUsageProviderOutcome,
    ModelUsageQuantitySource,
)
from app.models.domain import Family, User
from app.models.family_model_settings import FamilyModelSettings
from app.models.model_usage import (
    ModelUsageEvent,
    ModelUsageEventMeter,
    ModelUsagePriceRate,
    ModelUsagePriceVersion,
)
from app.services.model_usage.simple_recorder import (
    SimpleUsageRecord,
    build_llm_usage_meters,
    get_model_usage_mode,
    is_model_usage_enabled,
    normalize_llm_token_usage,
    record_simple_usage,
)
from app.services.model_usage.types import UsageAttribution, UsageMeterQuantity


NOW = datetime(2026, 11, 15, 10, 0, tzinfo=timezone.utc)


def _seed_family_and_price(db: Session) -> tuple[Family, User, ModelUsagePriceVersion]:
    family = Family(id="family-simple", name="简单家庭", motto="", location="")
    user = User(
        id="user-simple",
        username="user-simple",
        display_name="简单成员",
        avatar_seed="简",
        is_active=True,
    )
    db.add_all([family, user])
    db.flush()

    price_version = ModelUsagePriceVersion(
        id="pv-simple-1",
        family_id=family.id,
        config_revision_id="rev-simple-1",
        purpose=FamilyModelPricePurpose.ACTIVE,
        version_number=1,
        status="published",
        effective_from=NOW,
        reviewed_at=NOW,
        source_ref="family-managed-model-settings",
        change_note="测试单价",
        operator="user-simple",
        manifest_checksum="a" * 64,
        model_aliases_json={},
        fx_rates_json={"CNY": "1"},
    )
    db.add(price_version)
    db.flush()

    db.add_all(
        [
            ModelUsagePriceRate(
                id="rate-uncached",
                price_version_id=price_version.id,
                provider="profile-openai",
                billing_model="gpt-4o",
                capability=ModelUsageCapability.LLM,
                variant_key="primary",
                billing_scheme_key="openai_chat",
                meter=ModelUsageMeter.UNCACHED_INPUT_TOKENS,
                meter_role=ModelUsageMeterRole.BILLABLE,
                unit_quantity=Decimal("1000"),
                unit_price=Decimal("0.010000000000"),
                source_currency="CNY",
                fx_to_cny=Decimal("1"),
                unit_price_cny=Decimal("0.010000000000"),
                reported_model_aliases=[],
            ),
            ModelUsagePriceRate(
                id="rate-cached",
                price_version_id=price_version.id,
                provider="profile-openai",
                billing_model="gpt-4o",
                capability=ModelUsageCapability.LLM,
                variant_key="primary",
                billing_scheme_key="openai_chat",
                meter=ModelUsageMeter.CACHED_INPUT_TOKENS,
                meter_role=ModelUsageMeterRole.BILLABLE,
                unit_quantity=Decimal("1000"),
                unit_price=Decimal("0.005000000000"),
                source_currency="CNY",
                fx_to_cny=Decimal("1"),
                unit_price_cny=Decimal("0.005000000000"),
                reported_model_aliases=[],
            ),
            ModelUsagePriceRate(
                id="rate-output",
                price_version_id=price_version.id,
                provider="profile-openai",
                billing_model="gpt-4o",
                capability=ModelUsageCapability.LLM,
                variant_key="primary",
                billing_scheme_key="openai_chat",
                meter=ModelUsageMeter.OUTPUT_TOKENS,
                meter_role=ModelUsageMeterRole.BILLABLE,
                unit_quantity=Decimal("1000"),
                unit_price=Decimal("0.020000000000"),
                source_currency="CNY",
                fx_to_cny=Decimal("1"),
                unit_price_cny=Decimal("0.020000000000"),
                reported_model_aliases=[],
            ),
        ]
    )
    db.add(
        FamilyModelSettings(
            family_id=family.id,
            active_config_revision_id="rev-simple-1",
            active_price_version_id=price_version.id,
            version_number=1,
        )
    )
    db.flush()
    return family, user, price_version


def test_simple_mode_persists_priced_event_and_meters(
    model_usage_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.model_usage.simple_recorder.get_settings",
        lambda: SimpleNamespace(model_usage_mode="simple"),
    )
    family, user, price_version = _seed_family_and_price(model_usage_db)

    meters, measurement_status, _ = build_llm_usage_meters(
        {
            "prompt_tokens": 1000,
            "completion_tokens": 500,
            "prompt_tokens_details": {"cached_tokens": 200},
        },
        estimated_input_tokens=1,
        estimated_output_tokens=1,
    )
    assert measurement_status is ModelUsageMeasurementStatus.EXACT
    event_id = record_simple_usage(
        SimpleUsageRecord(
            attribution=UsageAttribution(
                family_id=family.id,
                attribution_kind=ModelUsageAttributionKind.USER,
                actor_user_id=user.id,
                operation_source=ModelUsageOperationSource.INTERACTIVE,
                logical_operation_id="op-simple-1",
            ),
            capability=ModelUsageCapability.LLM,
            provider="profile-openai",
            requested_model="gpt-4o",
            reported_model="gpt-4o-2026-08",
            billing_model="gpt-4o",
            variant_key="primary",
            billing_scheme_key="openai_chat",
            config_revision_id="rev-simple-1",
            price_version_id=price_version.id,
            meters=meters,
            attempt_key="attempt-simple-priced",
            dispatched_at=NOW,
            completed_at=NOW,
        ),
        db=model_usage_db,
    )
    assert event_id is not None

    event = model_usage_db.get(ModelUsageEvent, event_id)
    assert event is not None
    assert event.recovery_source == "simple"
    assert event.pricing_status is ModelUsagePricingStatus.PRICED
    assert event.provider_outcome is ModelUsageProviderOutcome.SUCCEEDED
    assert event.execution_certainty is ModelUsageExecutionCertainty.CONFIRMED_EXECUTED
    assert event.measurement_status is ModelUsageMeasurementStatus.EXACT
    # 800 * 0.01/1000 + 200 * 0.005/1000 + 500 * 0.02/1000 = 0.008 + 0.001 + 0.010 = 0.019
    assert event.cost_cny == Decimal("0.019000000000")

    event_meters = list(
        model_usage_db.scalars(
            select(ModelUsageEventMeter).where(ModelUsageEventMeter.event_id == event_id)
        )
    )
    assert len(event_meters) == 5
    by_meter = {row.meter: row for row in event_meters}
    assert by_meter[ModelUsageMeter.UNCACHED_INPUT_TOKENS].quantity == Decimal("800.000000")
    assert by_meter[ModelUsageMeter.CACHED_INPUT_TOKENS].quantity == Decimal("200.000000")
    assert by_meter[ModelUsageMeter.OUTPUT_TOKENS].quantity == Decimal("500.000000")
    assert by_meter[ModelUsageMeter.TOTAL_TOKENS].quantity == Decimal("1500.000000")


def test_simple_mode_falls_back_to_unpriced_when_rates_missing(
    model_usage_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.model_usage.simple_recorder.get_settings",
        lambda: SimpleNamespace(model_usage_mode="simple"),
    )
    family, user, _ = _seed_family_and_price(model_usage_db)

    event_id = record_simple_usage(
        SimpleUsageRecord(
            attribution=UsageAttribution(
                family_id=family.id,
                attribution_kind=ModelUsageAttributionKind.USER,
                actor_user_id=user.id,
                operation_source=ModelUsageOperationSource.INTERACTIVE,
                logical_operation_id="op-unpriced",
            ),
            capability=ModelUsageCapability.IMAGE_GENERATION,
            provider="profile-unknown",
            requested_model="unknown-image-model",
            meters=(
                UsageMeterQuantity(
                    meter=ModelUsageMeter.GENERATED_IMAGES,
                    quantity=Decimal("1"),
                    meter_role=ModelUsageMeterRole.BILLABLE,
                    quantity_source=ModelUsageQuantitySource.SERVER_MEASURED,
                ),
            ),
            attempt_key="attempt-unpriced",
            completed_at=NOW,
        ),
        db=model_usage_db,
    )
    assert event_id is not None
    event = model_usage_db.get(ModelUsageEvent, event_id)
    assert event is not None
    assert event.pricing_status is ModelUsagePricingStatus.UNPRICED
    assert event.cost_cny is None


def test_off_mode_skips_all_database_writes(
    model_usage_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.model_usage.simple_recorder.get_settings",
        lambda: SimpleNamespace(model_usage_mode="off"),
    )
    assert get_model_usage_mode() == "off"
    assert is_model_usage_enabled() is False

    family, user, _ = _seed_family_and_price(model_usage_db)
    event_id = record_simple_usage(
        SimpleUsageRecord(
            attribution=UsageAttribution(
                family_id=family.id,
                attribution_kind=ModelUsageAttributionKind.USER,
                actor_user_id=user.id,
                operation_source=ModelUsageOperationSource.INTERACTIVE,
                logical_operation_id="op-off",
            ),
            capability=ModelUsageCapability.LLM,
            provider="profile-openai",
            requested_model="gpt-4o",
            attempt_key="attempt-off",
            completed_at=NOW,
        ),
        db=model_usage_db,
    )
    assert event_id is None
    assert model_usage_db.query(ModelUsageEvent).count() == 0


def test_duplicate_attempt_key_skips_without_poisoning_caller_session(
    model_usage_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.model_usage.simple_recorder.get_settings",
        lambda: SimpleNamespace(model_usage_mode="simple"),
    )
    family, user, price_version = _seed_family_and_price(model_usage_db)
    record = SimpleUsageRecord(
        attribution=UsageAttribution(
            family_id=family.id,
            attribution_kind=ModelUsageAttributionKind.USER,
            actor_user_id=user.id,
            operation_source=ModelUsageOperationSource.INTERACTIVE,
            logical_operation_id="op-dup",
        ),
        capability=ModelUsageCapability.LLM,
        provider="profile-openai",
        requested_model="gpt-4o",
        variant_key="primary",
        config_revision_id="rev-simple-1",
        price_version_id=price_version.id,
        meters=build_llm_usage_meters(
            {"prompt_tokens": 100, "completion_tokens": 50},
            estimated_input_tokens=1,
            estimated_output_tokens=1,
        )[0],
        attempt_key="attempt-dup-1",
        completed_at=NOW,
    )

    first = record_simple_usage(record, db=model_usage_db)
    second = record_simple_usage(record, db=model_usage_db)

    assert first is not None
    assert second is None
    assert model_usage_db.query(ModelUsageEvent).count() == 1


def test_best_effort_swallows_db_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.model_usage.simple_recorder.get_settings",
        lambda: SimpleNamespace(model_usage_mode="simple"),
    )

    def broken_factory():
        raise RuntimeError("db temporarily unreachable")

    result = record_simple_usage(
        SimpleUsageRecord(
            attribution=UsageAttribution(
                family_id="family-a",
                attribution_kind=ModelUsageAttributionKind.SYSTEM,
                actor_user_id=None,
                operation_source=ModelUsageOperationSource.BACKGROUND_INDEX,
                logical_operation_id="op-fail",
            ),
            capability=ModelUsageCapability.EMBEDDING,
            provider="profile-a",
            requested_model="embed-1",
            completed_at=NOW,
        ),
        session_factory=broken_factory,
    )
    assert result is None


def test_normalize_llm_token_usage_handles_chat_and_responses_shapes() -> None:
    chat = normalize_llm_token_usage(
        {
            "prompt_tokens": 1200,
            "completion_tokens": 300,
            "prompt_tokens_details": {"cached_tokens": 400},
        }
    )
    assert chat is not None
    chat_map = {m.meter: m.quantity for m in chat}
    assert chat_map[ModelUsageMeter.INPUT_TOKENS] == Decimal("1200.000000")
    assert chat_map[ModelUsageMeter.UNCACHED_INPUT_TOKENS] == Decimal("800.000000")
    assert chat_map[ModelUsageMeter.CACHED_INPUT_TOKENS] == Decimal("400.000000")
    assert chat_map[ModelUsageMeter.OUTPUT_TOKENS] == Decimal("300.000000")
    assert chat_map[ModelUsageMeter.TOTAL_TOKENS] == Decimal("1500.000000")

    responses = normalize_llm_token_usage(
        {
            "input_tokens": 900,
            "output_tokens": 150,
            "input_tokens_details": {"cached_tokens": 200},
        }
    )
    assert responses is not None
    resp_map = {m.meter: m.quantity for m in responses}
    assert resp_map[ModelUsageMeter.UNCACHED_INPUT_TOKENS] == Decimal("700.000000")
    assert resp_map[ModelUsageMeter.CACHED_INPUT_TOKENS] == Decimal("200.000000")
    assert resp_map[ModelUsageMeter.OUTPUT_TOKENS] == Decimal("150.000000")

    est_meters, status, reason = build_llm_usage_meters(
        None,
        estimated_input_tokens=50,
        estimated_output_tokens=20,
    )
    assert status is ModelUsageMeasurementStatus.ESTIMATED
    assert reason == "provider_usage_missing"
    est_map = {m.meter: m.quantity for m in est_meters}
    assert est_map[ModelUsageMeter.UNCACHED_INPUT_TOKENS] == Decimal("50.000000")
    assert est_map[ModelUsageMeter.OUTPUT_TOKENS] == Decimal("20.000000")


def test_estimate_llm_output_tokens_counts_pure_tool_call_arguments(
    model_usage_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.ai.runtime.openai_chat import OpenAICompatibleChatProvider
    from app.ai.runtime.openai_responses import OpenAIResponsesChatProvider
    from app.ai.tools.base import ToolDefinition
    from app.services.family_model_settings.types import (
        ResolvedCapabilityBinding,
        ResolvedProviderEndpoint,
    )
    from app.services.model_usage.simple_recorder import estimate_llm_output_tokens

    assert estimate_llm_output_tokens("", ()) == 0

    chat_tokens = estimate_llm_output_tokens(
        "",
        [{"id": "call_1", "name": "create_recipe_draft", "args": {"notes": "a" * 800}}],
    )
    assert chat_tokens >= 200

    responses_tokens = estimate_llm_output_tokens(
        "",
        [
            {
                "id": "fc_1",
                "name": "create_recipe_draft",
                "args": {},
                "_raw": {"arguments": '{"notes":"' + ("b" * 800) + '"}'},
            }
        ],
    )
    assert responses_tokens >= 200

    # End-to-end Chat & Responses pure tool-call round with missing provider usage.
    monkeypatch.setattr(
        "app.services.model_usage.simple_recorder.get_settings",
        lambda: SimpleNamespace(model_usage_mode="simple"),
    )
    family, user, price_version = _seed_family_and_price(model_usage_db)
    engine = model_usage_db.get_bind()
    from sqlalchemy.orm import sessionmaker

    session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    binding = ResolvedCapabilityBinding(
        family_id=family.id,
        capability="llm",
        variant_key="primary",
        config_revision_id="rev-simple-1",
        provider_profile_id="profile-openai",
        provider_profile_version_id="profile-ver-1",
        adapter_kind="openai_compatible_http",
        auth_mode="no_auth",
        endpoint=ResolvedProviderEndpoint(
            normalized_url="https://provider.example/v1",
            scheme="https",
            host="provider.example",
            port=443,
            base_path="/v1",
            resolved_addresses=("93.184.216.34",),
            private_target=False,
        ),
        websocket_endpoint=None,
        requested_model="gpt-4o",
        billing_model="gpt-4o",
        billing_scheme_key="llm-split-v1",
        options={},
    )
    tool_def = ToolDefinition(
        name="save_note",
        display_name="Save note",
        description="Save a note",
        input_schema={"type": "object", "properties": {"notes": {"type": "string"}}},
        output_schema={"type": "object"},
        permission="member",
        side_effect="read",
        handler=lambda _ctx, _args: {"ok": True},
    )
    big_args = json.dumps({"notes": "x" * 800})
    attribution = UsageAttribution(
        family_id=family.id,
        attribution_kind=ModelUsageAttributionKind.USER,
        actor_user_id=user.id,
        operation_source=ModelUsageOperationSource.INTERACTIVE,
        logical_operation_id="op-tool-only",
    )

    from contextlib import contextmanager
    from app.services.family_model_settings.streaming import ProviderStreamResponse
    from app.services.family_model_settings.types import DispatchCredential

    def _sse_transport(rounds_events: list[list[dict[str, object]]], *, append_done: bool = True):
        remaining = list(rounds_events)

        class _Transport:
            @contextmanager
            def stream_request(self, method, url, *, headers, json=None):
                del method, url, headers, json
                events = remaining.pop(0)
                body = b"".join(
                    f"data: {__import__('json').dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8")
                    for ev in events
                )
                if append_done:
                    body += b"data: [DONE]\n\n"
                yield ProviderStreamResponse(
                    status_code=200,
                    headers={"content-type": "text/event-stream"},
                    chunks=iter([body]),
                    max_bytes=1024 * 1024,
                    abort=lambda: None,
                )

        return _Transport()

    def _no_auth_cred(resolved, secret_version_id):
        return DispatchCredential(
            family_id=resolved.family_id,
            provider_profile_id=resolved.provider_profile_id,
            secret_version_id=secret_version_id,
            api_key=None,
        )

    chat_transport = _sse_transport(
        [
            [
                {
                    "id": "chatcmpl-1",
                    "model": "gpt-4o",
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_chat_1",
                                        "function": {"name": "save_note", "arguments": big_args},
                                    }
                                ]
                            }
                        }
                    ],
                }
            ],
            [
                {
                    "id": "chatcmpl-2",
                    "model": "gpt-4o",
                    "choices": [{"delta": {"content": "已保存"}}],
                }
            ],
        ]
    )
    chat_provider = OpenAICompatibleChatProvider(
        model_name="gpt-4o",
        binding=binding,
        transport=chat_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_no_auth_cred,
        usage_session_factory=session_factory,
    )
    from app.ai.runtime.single_turn import SingleTurnRequest, canonical_messages_from_prompt

    chat_result = chat_provider.complete_turn(
        SingleTurnRequest(
            messages=canonical_messages_from_prompt("sys", "hi", supports_vision=False),
            tools=[tool_def],
            stream=True,
            usage_attribution=attribution,
        )
    )
    assert len(chat_result.tool_calls) == 1

    chat_event = model_usage_db.scalar(
        select(ModelUsageEvent).where(ModelUsageEvent.provider_request_id == "chatcmpl-1")
    )
    assert chat_event is not None
    chat_output_meter = model_usage_db.scalar(
        select(ModelUsageEventMeter).where(
            ModelUsageEventMeter.event_id == chat_event.id,
            ModelUsageEventMeter.meter == ModelUsageMeter.OUTPUT_TOKENS,
        )
    )
    assert chat_output_meter is not None
    assert chat_output_meter.quantity >= Decimal("200")

    resp_transport = _sse_transport(
        [
            [
                {
                    "type": "response.completed",
                    "response": {
                        "id": "resp-1",
                        "model": "gpt-4o",
                        "output": [
                            {
                                "type": "function_call",
                                "call_id": "call_resp_1",
                                "name": "save_note",
                                "arguments": big_args,
                            }
                        ],
                    },
                }
            ],
            [
                {"type": "response.output_text.delta", "delta": "已完成"},
                {
                    "type": "response.completed",
                    "response": {"id": "resp-2", "model": "gpt-4o", "output": []},
                },
            ],
        ],
        append_done=False,
    )
    responses_provider = OpenAIResponsesChatProvider(
        model_name="gpt-4o",
        binding=binding,
        transport=resp_transport,  # type: ignore[arg-type]
        resolve_dispatch_credential=_no_auth_cred,
        usage_session_factory=session_factory,
    )
    resp_result = responses_provider.complete_turn(
        SingleTurnRequest(
            messages=canonical_messages_from_prompt("sys", "hi", supports_vision=False),
            tools=[tool_def],
            stream=True,
            usage_attribution=attribution,
        )
    )
    assert len(resp_result.tool_calls) == 1

    resp_event = model_usage_db.scalar(
        select(ModelUsageEvent).where(ModelUsageEvent.provider_request_id == "resp-1")
    )
    assert resp_event is not None
    resp_output_meter = model_usage_db.scalar(
        select(ModelUsageEventMeter).where(
            ModelUsageEventMeter.event_id == resp_event.id,
            ModelUsageEventMeter.meter == ModelUsageMeter.OUTPUT_TOKENS,
        )
    )
    assert resp_output_meter is not None
    assert resp_output_meter.quantity >= Decimal("200")


def test_off_mode_skips_subject_writes_on_bootstrap_and_member_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.api.family import create_member
    from app.core.enums import UserRole
    from app.db.base import Base
    from app.models.domain import Membership, User
    from app.models.model_usage import ModelUsageSubject
    from app.schemas.family import CreateMemberRequest
    from app.services.bootstrap import initialize_configured_admin

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    fake_settings = SimpleNamespace(
        model_usage_mode="off",
        initial_admin_username="admin_off",
        initial_admin_password="OffPassword123!",
        initial_admin_display_name="管理员",
        initial_admin_email="",
        initial_admin_phone="",
        initial_family_name="测试家庭",
        initial_family_motto="",
        initial_family_location="",
    )
    monkeypatch.setattr("app.services.bootstrap.get_settings", lambda: fake_settings)
    monkeypatch.setattr("app.services.model_usage.simple_recorder.get_settings", lambda: fake_settings)

    try:
        with SessionFactory() as db:
            created = initialize_configured_admin(db)
            assert created is True
            assert db.query(ModelUsageSubject).count() == 0

            owner = db.scalar(select(User).where(User.username == "admin_off"))
            owner_membership = db.scalar(select(Membership).where(Membership.user_id == owner.id))
            assert owner is not None and owner_membership is not None

            create_member(
                payload=CreateMemberRequest(
                    username="member_off",
                    display_name="成员",
                    password="MemberPassword123!",
                    role=UserRole.MEMBER,
                ),
                auth=(owner, owner_membership),
                db=db,
            )
            assert db.query(ModelUsageSubject).count() == 0
    finally:
        engine.dispose()


def test_g0b1c2d3e4f5_upgrade_resets_legacy_budget_blocked_search_state_idempotently() -> None:
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session as OrmSession
    from sqlalchemy.pool import StaticPool

    from app.core.enums import FamilyModelSearchProfileStatus
    from app.db.base import Base
    from app.models.domain import Family, SearchDocument, SearchIndexJob
    from app.models.family_model_settings import (
        FamilySearchProfile,
        FamilySearchProfileDocument,
    )

    migration_path = (
        Path(__file__).resolve().parents[2]
        / "alembic"
        / "versions"
        / "g0b1c2d3e4f5_slim_model_usage_tables.py"
    )
    spec = importlib.util.spec_from_file_location("g0b1c2d3e4f5_mod", migration_path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    try:
        with OrmSession(engine) as seed_db:
            seed_db.add(Family(id="fam-mig", name="测试家庭", motto="", location=""))
            seed_db.flush()
            seed_db.add(
                SearchDocument(
                    id="sdoc-1",
                    family_id="fam-mig",
                    entity_type="ingredient",
                    entity_id="ing-1",
                    title_text="番茄",
                    keyword_text="番茄",
                    detail_text="",
                    semantic_text="番茄",
                    metadata_json={},
                    content_hash="hash-1",
                    document_builder_version="v1",
                )
            )
            seed_db.add(
                FamilySearchProfile(
                    id="sprof-1",
                    family_id="fam-mig",
                    provider_profile_id="prof-1",
                    provider_profile_version_id="pver-1",
                    adapter_kind="openai_compatible_http",
                    embedding_model="emb",
                    dimensions=2,
                    distance="Cosine",
                    document_builder_version="v1",
                    index_identity_checksum="idx-chk",
                    qdrant_collection="col-1",
                    status=FamilyModelSearchProfileStatus.ACTIVE,
                )
            )
            seed_db.flush()
            seed_db.add(
                FamilySearchProfileDocument(
                    id="spdoc-1",
                    family_id="fam-mig",
                    search_profile_id="sprof-1",
                    search_document_id="sdoc-1",
                    content_hash="hash-1",
                    generation=1,
                    status="budget_blocked",
                    error_code="model_usage_budget_exceeded",
                )
            )
            seed_db.add(
                SearchIndexJob(
                    id="sjob-1",
                    family_id="fam-mig",
                    search_profile_id="sprof-1",
                    user_id="user-1",
                    status="budget_blocked",
                    entity_type="ingredient",
                    entity_id="ing-1",
                    target_name="番茄",
                    vector_status="pending",
                    error="预算受限",
                    error_code="model_usage_budget_exceeded",
                    budget_blocked_period_start=NOW,
                    budget_blocked_policy_version_id="pol-ver-1",
                )
            )
            seed_db.commit()

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                migration.upgrade()
                migration.upgrade()

        with engine.connect() as conn:
            job_row = conn.execute(
                text(
                    "SELECT status, vector_status, error, error_code, "
                    "budget_blocked_period_start, budget_blocked_policy_version_id "
                    "FROM search_index_jobs WHERE id = 'sjob-1'"
                )
            ).one()
            assert tuple(job_row) == ("queued", "pending", None, None, None, None)

            doc_row = conn.execute(
                text(
                    "SELECT status, error_code FROM family_search_profile_documents "
                    "WHERE id = 'spdoc-1'"
                )
            ).one()
            assert tuple(doc_row) == ("pending", None)
    finally:
        engine.dispose()
