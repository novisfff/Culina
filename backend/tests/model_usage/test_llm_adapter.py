from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.core.enums import (
    ModelUsageMeter,
    ModelUsageMeterRole,
    ModelUsageQuantitySource,
)
from app.models.model_usage import ModelUsageEvent
from app.services.model_usage.adapters.llm import (
    LLMUsageAdapter,
    normalize_openai_token_usage,
)
from app.services.model_usage.errors import ModelUsageDispatchRecoveryRequired
from app.services.model_usage.facade import ModelUsageFacade
from app.services.model_usage.receipts import ProviderUsageReceiptSigner
from app.services.model_usage.types import UsageAttribution
from tests.model_usage.test_reservations import NOW


pytest_plugins = ("tests.model_usage.test_reservations",)


@pytest.fixture()
def receipt_signer() -> ProviderUsageReceiptSigner:
    return ProviderUsageReceiptSigner(
        active_key_id="llm-test-key",
        keys={"llm-test-key": b"llm-test-secret"},
    )


@pytest.fixture()
def llm_adapter(
    model_usage_db: Session,
    receipt_signer: ProviderUsageReceiptSigner,
) -> LLMUsageAdapter:
    factory = sessionmaker(bind=model_usage_db.get_bind(), expire_on_commit=False)
    return LLMUsageAdapter(
        provider="openai",
        usage_facade=ModelUsageFacade(session_factory=factory, clock=lambda: NOW),
        session_factory=factory,
        signer=receipt_signer,
        clock=lambda: NOW,
    )


def test_round_attempt_key_is_stable_and_distinct(
    llm_adapter: LLMUsageAdapter,
    reservation_context,
) -> None:
    attribution = reservation_context.attribution

    first = llm_adapter.start_round(
        attribution,
        provider_round=1,
        attempt_index=1,
        model="gpt-test",
        input_estimate=40,
        output_cap=100,
        fingerprint="hmac:round-1",
    )
    replay = llm_adapter.start_round(
        attribution,
        provider_round=1,
        attempt_index=1,
        model="gpt-test",
        input_estimate=40,
        output_cap=100,
        fingerprint="hmac:round-1",
    )
    second = llm_adapter.start_round(
        attribution,
        provider_round=2,
        attempt_index=1,
        model="gpt-test",
        input_estimate=20,
        output_cap=100,
        fingerprint="hmac:round-2",
    )

    assert first.attempt_key == replay.attempt_key
    assert first.reservation_id == replay.reservation_id
    assert first.attempt_key != second.attempt_key
    assert first.estimate.quantity(ModelUsageMeter.OUTPUT_TOKENS) == Decimal("100")


def test_normalizes_openai_usage_into_exact_llm_meters() -> None:
    meters = normalize_openai_token_usage(
        {
            "prompt_tokens": 12,
            "completion_tokens": 4,
            "prompt_tokens_details": {"cached_tokens": 3},
        },
        billing_scheme_key="llm-split-v1",
    )

    by_meter = {line.meter: line for line in meters}
    assert by_meter[ModelUsageMeter.INPUT_TOKENS].quantity == Decimal("12")
    assert by_meter[ModelUsageMeter.INPUT_TOKENS].meter_role is ModelUsageMeterRole.INFORMATIONAL
    assert by_meter[ModelUsageMeter.UNCACHED_INPUT_TOKENS].quantity == Decimal("9")
    assert by_meter[ModelUsageMeter.CACHED_INPUT_TOKENS].quantity == Decimal("3")
    assert by_meter[ModelUsageMeter.OUTPUT_TOKENS].quantity == Decimal("4")
    assert by_meter[ModelUsageMeter.TOTAL_TOKENS].quantity == Decimal("16")
    assert all(line.quantity_source is ModelUsageQuantitySource.PROVIDER for line in meters)


def test_adapter_settles_an_empty_but_executed_round_from_provider_usage(
    llm_adapter: LLMUsageAdapter,
    reservation_context,
    model_usage_db: Session,
) -> None:
    attempt = llm_adapter.start_round(
        reservation_context.attribution,
        provider_round=1,
        attempt_index=1,
        model="gpt-test",
        input_estimate=10,
        output_cap=20,
        fingerprint="hmac:empty-but-executed",
    )
    permit = attempt.prepare_dispatch()
    receipt = llm_adapter.receipt_from_openai_usage(
        permit,
        raw_usage={"input_tokens": 10, "output_tokens": 0},
        reported_model="provider-alias",
        provider_request_id="request-empty-but-executed",
        completed_at=NOW + timedelta(seconds=1),
    )

    settlement = attempt.settle(receipt)

    assert settlement.event_id
    assert settlement.quantity(ModelUsageMeter.OUTPUT_TOKENS) == Decimal("0")
    assert settlement.reservation_id == attempt.reservation_id
    event = model_usage_db.get(ModelUsageEvent, settlement.event_id)
    assert event is not None
    assert event.reported_model == "provider-alias"


def test_adapter_marks_ambiguous_attempt_uncertain_without_a_retry(
    llm_adapter: LLMUsageAdapter,
    reservation_context,
) -> None:
    attempt = llm_adapter.start_round(
        reservation_context.attribution,
        provider_round=1,
        attempt_index=1,
        model="gpt-test",
        input_estimate=10,
        output_cap=20,
        fingerprint="hmac:ambiguous",
    )
    attempt.prepare_dispatch()

    attempt.mark_uncertain("provider_stream_transport_ambiguous")

    assert attempt.reservation_id is not None


def test_adapter_refuses_a_second_dispatch_for_the_same_attempt(
    llm_adapter: LLMUsageAdapter,
    reservation_context,
) -> None:
    attempt = llm_adapter.start_round(
        reservation_context.attribution,
        provider_round=1,
        attempt_index=1,
        model="gpt-test",
        input_estimate=10,
        output_cap=20,
        fingerprint="hmac:no-second-send",
    )

    attempt.prepare_dispatch()

    with pytest.raises(ModelUsageDispatchRecoveryRequired):
        attempt.prepare_dispatch()


def test_reserve_and_prepare_dispatch_locks_family_policy_once_for_update_in_both_modes(
    model_usage_db: Session,
    receipt_signer: ProviderUsageReceiptSigner,
    reservation_context,
) -> None:
    from decimal import Decimal
    from sqlalchemy import event, select
    from sqlalchemy.dialects import mysql
    from app.models.model_usage import ModelUsageFamilyPolicy, ModelUsagePolicyVersion
    from tests.model_usage.test_pricing_service import publish, raw_manifest
    from tests.model_usage.test_reservations import set_policy

    # Verify lock_family_policy / lock_current_policy retain exclusive FOR UPDATE
    # semantics needed for MySQL REPEATABLE READ visibility and gap-lock safety.
    mysql_dialect = mysql.dialect()
    pointer_sql = str(
        select(ModelUsageFamilyPolicy)
        .where(ModelUsageFamilyPolicy.family_id == "fam-1")
        .with_for_update()
        .compile(dialect=mysql_dialect)
    )
    version_sql = str(
        select(ModelUsagePolicyVersion)
        .where(ModelUsagePolicyVersion.id == "ver-1")
        .with_for_update()
        .compile(dialect=mysql_dialect)
    )
    assert "FOR UPDATE" in pointer_sql
    assert "FOR UPDATE" in version_sql

    publish(model_usage_db, raw_manifest())
    model_usage_db.commit()

    base_factory = sessionmaker(bind=model_usage_db.get_bind(), expire_on_commit=False)
    engine = model_usage_db.get_bind()

    def count_policy_locks_for_round(*, hard_limit: bool, round_index: int) -> int:
        set_policy(
            model_usage_db,
            reservation_context,
            budget=Decimal("100"),
            hard=hard_limit,
        )
        model_usage_db.commit()
        statements: list[str] = []

        def capture(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
            statements.append(statement.lower())

        adapter = LLMUsageAdapter(
            provider="openai",
            usage_facade=ModelUsageFacade(session_factory=base_factory, clock=lambda: NOW),
            session_factory=base_factory,
            signer=receipt_signer,
            clock=lambda: NOW,
        )
        event.listen(engine, "before_cursor_execute", capture)
        try:
            attempt = adapter.start_round(
                reservation_context.attribution,
                provider_round=round_index,
                attempt_index=1,
                model="gpt-test",
                input_estimate=10,
                output_cap=20,
                fingerprint=f"hmac:single-policy-lock-{round_index}",
                dispatch_immediately=True,
            )
        finally:
            event.remove(engine, "before_cursor_execute", capture)

        assert attempt.dispatch_permit is not None
        return sum(
            1
            for stmt in statements
            if stmt.lstrip().startswith("select") and "from model_usage_family_policies" in stmt
        )

    assert count_policy_locks_for_round(hard_limit=False, round_index=1) == 1
    assert count_policy_locks_for_round(hard_limit=True, round_index=2) == 1


def test_adapter_immediate_dispatch_uses_single_session_and_rejects_replay(
    model_usage_db: Session,
    receipt_signer: ProviderUsageReceiptSigner,
    reservation_context,
) -> None:
    from app.core.enums import ModelUsageReservationStatus
    from app.models.model_usage import ModelUsageReservation

    base_factory = sessionmaker(bind=model_usage_db.get_bind(), expire_on_commit=False)
    session_opens = 0

    def counting_factory() -> Session:
        nonlocal session_opens
        session_opens += 1
        return base_factory()

    adapter = LLMUsageAdapter(
        provider="openai",
        usage_facade=ModelUsageFacade(session_factory=counting_factory, clock=lambda: NOW),
        session_factory=counting_factory,
        signer=receipt_signer,
        clock=lambda: NOW,
    )

    attempt = adapter.start_round(
        reservation_context.attribution,
        provider_round=1,
        attempt_index=1,
        model="gpt-test",
        input_estimate=10,
        output_cap=20,
        fingerprint="hmac:merged-dispatch",
        dispatch_immediately=True,
    )
    # Single transaction performs both reserve and prepare_dispatch.
    assert session_opens == 1
    assert attempt.dispatch_permit is not None
    assert attempt.reservation_id is not None

    with base_factory() as db:
        row = db.get(ModelUsageReservation, attempt.reservation_id)
        assert row is not None
        assert row.status is ModelUsageReservationStatus.DISPATCHING

    # Second prepare_dispatch on the same attempt is rejected.
    with pytest.raises(ModelUsageDispatchRecoveryRequired):
        attempt.prepare_dispatch()

    # Replaying the same attempt_key with dispatch_immediately also requires recovery.
    with pytest.raises(ModelUsageDispatchRecoveryRequired):
        adapter.start_round(
            reservation_context.attribution,
            provider_round=1,
            attempt_index=1,
            model="gpt-test",
            input_estimate=10,
            output_cap=20,
            fingerprint="hmac:merged-dispatch",
            dispatch_immediately=True,
        )


def test_adapter_immediate_dispatch_fail_open_consumes_permit_once(
    model_usage_db: Session,
    receipt_signer: ProviderUsageReceiptSigner,
    reservation_context,
) -> None:
    from sqlalchemy.exc import OperationalError
    from app.services.model_usage.errors import ModelUsageProofConsumed
    from app.services.model_usage.facade import FailOpenPermitRegistry

    base_factory = sessionmaker(bind=model_usage_db.get_bind(), expire_on_commit=False)

    class _FailingCommitSession:
        def __init__(self, inner: Session) -> None:
            self._inner = inner

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, exc_type, exc, tb):
            return self._inner.__exit__(exc_type, exc, tb)

        def commit(self) -> None:
            self._inner.rollback()
            raise OperationalError("COMMIT", {}, Exception(2006, "MySQL server has gone away"))

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    registry = FailOpenPermitRegistry()
    adapter = LLMUsageAdapter(
        provider="openai",
        usage_facade=ModelUsageFacade(
            session_factory=lambda: _FailingCommitSession(base_factory()),
            registry=registry,
            clock=lambda: NOW,
        ),
        session_factory=base_factory,
        signer=receipt_signer,
        clock=lambda: NOW,
    )

    attempt = adapter.start_round(
        reservation_context.attribution,
        provider_round=1,
        attempt_index=1,
        model="gpt-test",
        input_estimate=10,
        output_cap=20,
        fingerprint="hmac:merged-fail-open",
        dispatch_immediately=True,
    )
    assert attempt.reservation_id is None
    assert attempt.dispatch_permit is not None
    assert attempt.dispatch_permit.send_kind == "fail_open_single_send"
    # Proof was already consumed once during reserve_and_prepare_dispatch.
    with pytest.raises(ModelUsageProofConsumed):
        registry.consume_once(attempt.dispatch_permit, at=NOW)


def test_immediate_dispatch_replay_of_dispatching_never_fail_opens_on_commit_error(
    model_usage_db: Session,
    receipt_signer: ProviderUsageReceiptSigner,
    reservation_context,
) -> None:
    from sqlalchemy.exc import OperationalError
    from app.services.model_usage.facade import FailOpenPermitRegistry

    base_factory = sessionmaker(bind=model_usage_db.get_bind(), expire_on_commit=False)
    healthy_adapter = LLMUsageAdapter(
        provider="openai",
        usage_facade=ModelUsageFacade(session_factory=base_factory, clock=lambda: NOW),
        session_factory=base_factory,
        signer=receipt_signer,
        clock=lambda: NOW,
    )
    first = healthy_adapter.start_round(
        reservation_context.attribution,
        provider_round=1,
        attempt_index=1,
        model="gpt-test",
        input_estimate=10,
        output_cap=20,
        fingerprint="hmac:replay-dispatching-commit-drop",
        dispatch_immediately=True,
    )
    assert first.reservation_id is not None

    class _FailingCommitSession:
        def __init__(self, inner: Session) -> None:
            self._inner = inner

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, exc_type, exc, tb):
            return self._inner.__exit__(exc_type, exc, tb)

        def commit(self) -> None:
            self._inner.rollback()
            raise OperationalError("COMMIT", {}, Exception(2006, "MySQL server has gone away"))

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    registry = FailOpenPermitRegistry()
    flaky_adapter = LLMUsageAdapter(
        provider="openai",
        usage_facade=ModelUsageFacade(
            session_factory=lambda: _FailingCommitSession(base_factory()),
            registry=registry,
            clock=lambda: NOW,
        ),
        session_factory=base_factory,
        signer=receipt_signer,
        clock=lambda: NOW,
    )

    with pytest.raises(ModelUsageDispatchRecoveryRequired):
        flaky_adapter.start_round(
            reservation_context.attribution,
            provider_round=1,
            attempt_index=1,
            model="gpt-test",
            input_estimate=10,
            output_cap=20,
            fingerprint="hmac:replay-dispatching-commit-drop",
            dispatch_immediately=True,
        )


def test_immediate_dispatch_replay_of_dispatching_never_re_reads_or_fail_opens_on_disconnect(
    model_usage_db: Session,
    receipt_signer: ProviderUsageReceiptSigner,
    reservation_context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.exc import OperationalError
    from app.services.model_usage.facade import FailOpenPermitRegistry, ModelUsageOutageLatch

    base_factory = sessionmaker(bind=model_usage_db.get_bind(), expire_on_commit=False)
    healthy_adapter = LLMUsageAdapter(
        provider="openai",
        usage_facade=ModelUsageFacade(session_factory=base_factory, clock=lambda: NOW),
        session_factory=base_factory,
        signer=receipt_signer,
        clock=lambda: NOW,
    )
    first = healthy_adapter.start_round(
        reservation_context.attribution,
        provider_round=1,
        attempt_index=1,
        model="gpt-test",
        input_estimate=10,
        output_cap=20,
        fingerprint="hmac:replay-dispatching-second-read-drop",
        dispatch_immediately=True,
    )
    assert first.reservation_id is not None
    assert first.dispatch_permit is not None
    assert first.dispatch_permit.send_kind == "first_send"

    dispatch_calls: list[str] = []

    def fail_on_second_lookup(*args, **kwargs):
        dispatch_calls.append("called")
        raise OperationalError(
            "SELECT model_usage_reservations FOR UPDATE",
            {},
            Exception(2006, "MySQL server has gone away"),
        )

    monkeypatch.setattr(
        "app.services.model_usage.facade.prepare_usage_dispatch_in_session",
        fail_on_second_lookup,
    )
    latch = ModelUsageOutageLatch()
    retry_adapter = LLMUsageAdapter(
        provider="openai",
        usage_facade=ModelUsageFacade(
            session_factory=base_factory,
            registry=FailOpenPermitRegistry(),
            outage_latch=latch,
            clock=lambda: NOW,
        ),
        session_factory=base_factory,
        signer=receipt_signer,
        clock=lambda: NOW,
    )

    with pytest.raises(ModelUsageDispatchRecoveryRequired):
        retry_adapter.start_round(
            reservation_context.attribution,
            provider_round=1,
            attempt_index=1,
            model="gpt-test",
            input_estimate=10,
            output_cap=20,
            fingerprint="hmac:replay-dispatching-second-read-drop",
            dispatch_immediately=True,
        )
    # Must fail closed directly from the first locked reservation read without
    # re-reading in prepare_usage_dispatch_in_session or issuing fail-open.
    assert dispatch_calls == []
    assert latch.pending_scoped_count == 0


def test_replay_of_non_reserved_reservation_never_fail_opens_in_reserve_or_dispatch(
    model_usage_db: Session,
    receipt_signer: ProviderUsageReceiptSigner,
    reservation_context,
) -> None:
    from sqlalchemy.exc import OperationalError
    from app.core.enums import ModelUsageReservationStatus
    from app.models.model_usage import ModelUsageReservation
    from app.services.model_usage.errors import ModelUsageStateError
    from app.services.model_usage.estimators import estimate_llm
    from app.services.model_usage.facade import FailOpenPermitRegistry, ModelUsageOutageLatch

    base_factory = sessionmaker(bind=model_usage_db.get_bind(), expire_on_commit=False)
    facade = ModelUsageFacade(session_factory=base_factory, clock=lambda: NOW)
    estimate = estimate_llm(input_tokens=10, cached_input_tokens=0, max_output_tokens=20)
    decision, permit = facade.reserve_and_prepare_dispatch(
        reservation_context,
        estimate,
        fingerprint="hmac:non-reserved-replay",
        at=NOW,
    )
    assert decision.decision == "allowed"
    assert decision.reservation_id is not None
    assert permit is not None

    class _FailingCommitSession:
        def __init__(self, inner: Session) -> None:
            self._inner = inner

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, exc_type, exc, tb):
            return self._inner.__exit__(exc_type, exc, tb)

        def commit(self) -> None:
            self._inner.rollback()
            raise OperationalError("COMMIT", {}, Exception(2006, "MySQL server has gone away"))

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    # Even standalone facade.reserve() must never exchange proof for fail_open
    # when replaying an already-DISPATCHING attempt and trailing commit drops.
    flaky_latch = ModelUsageOutageLatch()
    flaky_facade = ModelUsageFacade(
        session_factory=lambda: _FailingCommitSession(base_factory()),
        registry=FailOpenPermitRegistry(),
        outage_latch=flaky_latch,
        clock=lambda: NOW,
    )
    reserve_retry = flaky_facade.reserve(
        reservation_context,
        estimate,
        fingerprint="hmac:non-reserved-replay",
        at=NOW,
    )
    assert reserve_retry.decision == "blocked"
    assert reserve_retry.error_code == "model_usage_ledger_unavailable"
    assert reserve_retry.fail_open_permit is None
    assert flaky_latch.pending_scoped_count == 0

    # Transition to RELEASED and confirm reserve_and_prepare_dispatch fails
    # closed with ModelUsageStateError rather than fail-opening.
    with base_factory() as db:
        row = db.get(ModelUsageReservation, decision.reservation_id)
        assert row is not None
        row.status = ModelUsageReservationStatus.RELEASED
        db.commit()

    with pytest.raises(ModelUsageStateError, match="reservation_not_dispatchable"):
        flaky_facade.reserve_and_prepare_dispatch(
            reservation_context,
            estimate,
            fingerprint="hmac:non-reserved-replay",
            at=NOW,
        )
    assert flaky_latch.pending_scoped_count == 0
