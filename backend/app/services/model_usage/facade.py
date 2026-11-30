from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Lock

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError, TimeoutError
from sqlalchemy.orm import Session
from sqlalchemy.orm.util import identity_key

from app.core.config import get_settings
from app.core.enums import (
    ModelUsageCapability,
    ModelUsagePricingStatus,
    ModelUsageReservationStatus,
)
from app.core.utils import utcnow
from app.db.session import SessionLocal
from app.models.model_usage import ModelUsagePolicyVersion, ModelUsageReservation
from app.services.model_usage.dispatch import prepare_usage_dispatch_in_session
from app.services.model_usage.errors import (
    ModelUsageDispatchRecoveryRequired,
    ModelUsageLedgerUnavailable,
    ModelUsageProofConsumed,
    ModelUsageStateError,
)
from app.services.model_usage.periods import BillingPeriod, shanghai_billing_period
from app.services.model_usage.outage_latch import ModelUsageOutageLatch
from app.services.model_usage.policies import lock_current_policy
from app.services.model_usage.pricing import UsagePriceSnapshot, select_price_snapshot
from app.services.model_usage.reservations import (
    PreparedReservationAdmission,
    prepare_reservation_admission,
    reserve_usage_in_session,
)
from app.services.model_usage.subjects import resolve_subject
from app.services.model_usage.types import (
    DispatchPermit,
    ProviderRecoveryPolicy,
    ReservationDecision,
    UsageContext,
    UsageEstimate,
    UsageMeterQuantity,
)


PROOF_TTL = timedelta(seconds=5)


@dataclass(frozen=True, slots=True)
class DispatchEligibilityProof:
    proof_id: str
    family_id: str
    subject_key: str
    capability: ModelUsageCapability
    provider: str
    requested_model: str
    billing_model: str
    variant_key: str
    billing_scheme_key: str
    attempt_key: str
    client_attempt_id: str
    fingerprint: str
    policy_version_id: str
    hard_limit_enabled: bool
    issued_at: datetime
    expires_at: datetime
    period: BillingPeriod
    pricing_status: ModelUsagePricingStatus
    price_version_id: str | None
    price_snapshot: UsagePriceSnapshot
    price_snapshot_checksum: str | None
    recovery_policy: ProviderRecoveryPolicy
    required_meters: tuple[UsageMeterQuantity, ...]
    config_revision_id: str | None = None
    provider_profile_id: str | None = None
    provider_profile_version_id: str | None = None
    search_profile_id: str | None = None


class FailOpenPermitRegistry:
    def __init__(self) -> None:
        self._lock = Lock()
        self._states: dict[str, str] = {}

    def register(self, proof_id: str) -> None:
        with self._lock:
            if proof_id in self._states:
                raise ModelUsageProofConsumed()
            self._states[proof_id] = "pending"

    def consume(self, proof_id: str) -> None:
        with self._lock:
            if self._states.get(proof_id) != "pending":
                raise ModelUsageProofConsumed()
            self._states[proof_id] = "consumed"

    def consume_once(self, permit: DispatchPermit, *, at: datetime) -> DispatchPermit:
        if (
            permit.send_kind != "fail_open_single_send"
            or permit.fail_open_proof_id is None
            or permit.expires_at is None
            or at > permit.expires_at
        ):
            raise ModelUsageProofConsumed()
        self.consume(permit.fail_open_proof_id)
        return permit


process_fail_open_permit_registry = FailOpenPermitRegistry()
process_model_usage_outage_latch = ModelUsageOutageLatch()


def _prepare_locked_policy_and_monitoring_proof(
    db: Session,
    *,
    context: UsageContext,
    estimate: UsageEstimate,
    fingerprint: str,
    at: datetime,
    proof_ttl: timedelta = PROOF_TTL,
) -> tuple[
    ModelUsagePolicyVersion,
    DispatchEligibilityProof | None,
    PreparedReservationAdmission | None,
]:
    try:
        _, policy = lock_current_policy(
            db,
            family_id=context.attribution.family_id,
        )
    except ValueError:
        raise ModelUsageLedgerUnavailable()
    if policy.hard_limit_enabled:
        return policy, None, None
    subject = resolve_subject(db, context.attribution)
    price = select_price_snapshot(db, context, estimate, at=at)
    period = shanghai_billing_period(at)
    proof = DispatchEligibilityProof(
        proof_id=f"mup_{secrets.token_urlsafe(24)}",
        family_id=context.attribution.family_id,
        subject_key=subject.subject_key,
        capability=context.capability,
        provider=context.provider,
        requested_model=context.requested_model,
        billing_model=price.billing_model,
        variant_key=context.variant_key,
        billing_scheme_key=price.billing_scheme_key or "unpriced",
        attempt_key=context.attempt_key,
        client_attempt_id=context.client_attempt_id,
        fingerprint=fingerprint,
        policy_version_id=policy.id,
        hard_limit_enabled=False,
        issued_at=at,
        expires_at=at + proof_ttl,
        period=period,
        pricing_status=price.pricing_status,
        price_version_id=price.price_version_id,
        price_snapshot=price,
        price_snapshot_checksum=price.checksum,
        recovery_policy=ProviderRecoveryPolicy.none(),
        required_meters=tuple(estimate.meters),
        config_revision_id=context.config_revision_id,
        provider_profile_id=context.provider_profile_id,
        provider_profile_version_id=context.provider_profile_version_id,
        search_profile_id=context.search_profile_id,
    )
    admission = prepare_reservation_admission(
        context=context,
        estimate=estimate,
        at=at,
        policy=policy,
        subject=subject,
        price=price,
    )
    return policy, proof, admission


def _prepare_monitoring_dispatch_eligibility(
    db: Session,
    *,
    context: UsageContext,
    estimate: UsageEstimate,
    fingerprint: str,
    at: datetime,
    proof_ttl: timedelta = PROOF_TTL,
) -> tuple[DispatchEligibilityProof | None, PreparedReservationAdmission | None]:
    _policy, proof, admission = _prepare_locked_policy_and_monitoring_proof(
        db,
        context=context,
        estimate=estimate,
        fingerprint=fingerprint,
        at=at,
        proof_ttl=proof_ttl,
    )
    return proof, admission


def _monitoring_dispatch_eligibility(
    db: Session,
    *,
    context: UsageContext,
    estimate: UsageEstimate,
    fingerprint: str,
    at: datetime,
    proof_ttl: timedelta = PROOF_TTL,
) -> DispatchEligibilityProof | None:
    proof, _admission = _prepare_monitoring_dispatch_eligibility(
        db,
        context=context,
        estimate=estimate,
        fingerprint=fingerprint,
        at=at,
        proof_ttl=proof_ttl,
    )
    return proof


def prove_monitoring_dispatch_eligibility(
    db: Session,
    *,
    context: UsageContext,
    estimate: UsageEstimate,
    fingerprint: str,
    at: datetime,
    proof_ttl: timedelta = PROOF_TTL,
) -> DispatchEligibilityProof:
    proof = _monitoring_dispatch_eligibility(
        db,
        context=context,
        estimate=estimate,
        fingerprint=fingerprint,
        at=at,
        proof_ttl=proof_ttl,
    )
    if proof is None:
        raise ModelUsageLedgerUnavailable()
    return proof


def exchange_proof_for_permit(
    proof: DispatchEligibilityProof,
    *,
    registry: FailOpenPermitRegistry,
    at: datetime,
) -> DispatchPermit:
    if proof.hard_limit_enabled or at > proof.expires_at:
        raise ModelUsageProofConsumed()
    registry.register(proof.proof_id)
    return DispatchPermit(
        reservation_id=None,
        send_kind="fail_open_single_send",
        family_id=proof.family_id,
        subject_key=proof.subject_key,
        capability=proof.capability,
        provider=proof.provider,
        requested_model=proof.requested_model,
        billing_model=proof.billing_model,
        variant_key=proof.variant_key,
        billing_scheme_key=proof.billing_scheme_key,
        attempt_key=proof.attempt_key,
        fingerprint=proof.fingerprint,
        client_attempt_id=proof.client_attempt_id,
        policy_version_id=proof.policy_version_id,
        dispatch_policy_version_id=proof.policy_version_id,
        pricing_status=proof.pricing_status,
        period=proof.period,
        dispatched_at=at,
        price_version_id=proof.price_version_id,
        price_snapshot=proof.price_snapshot,
        price_snapshot_checksum=proof.price_snapshot_checksum,
        provider_idempotency_key=None,
        recovery_policy=proof.recovery_policy,
        fail_open_proof_id=proof.proof_id,
        expires_at=proof.expires_at,
        required_meters=proof.required_meters,
        config_revision_id=proof.config_revision_id,
        provider_profile_id=proof.provider_profile_id,
        provider_profile_version_id=proof.provider_profile_version_id,
        credential_secret_version_id=None,
        search_profile_id=proof.search_profile_id,
    )


def consume_fail_open_dispatch_permit(
    permit: DispatchPermit,
    *,
    at: datetime,
    registry: FailOpenPermitRegistry = process_fail_open_permit_registry,
) -> DispatchPermit:
    return registry.consume_once(permit, at=at)


class LedgerCommitOutcomeUnknown(SQLAlchemyError):
    pass


def is_model_usage_ledger_unavailable(exc: BaseException) -> bool:
    if isinstance(exc, (IntegrityError,)):
        return False
    if isinstance(exc, (TimeoutError, LedgerCommitOutcomeUnknown)):
        return True
    if isinstance(exc, DBAPIError):
        if exc.connection_invalidated:
            return True
        code = getattr(exc.orig, "args", (None,))[0]
        return code in {2006, 2013, 2055}
    return False


class ModelUsageFacade:
    def __init__(
        self,
        *,
        session_factory: Callable[[], Session] = SessionLocal,
        registry: FailOpenPermitRegistry | None = None,
        outage_latch: ModelUsageOutageLatch | None = None,
        source_instance: str | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._session_factory = session_factory
        self._registry = registry or FailOpenPermitRegistry()
        self._outage_latch = outage_latch or process_model_usage_outage_latch
        configured = get_settings()
        self._source_instance = source_instance or configured.model_usage_source_instance
        self._proof_ttl = timedelta(
            seconds=configured.model_usage_fail_open_proof_ttl_seconds
        )
        self._clock = clock

    def consume_fail_open_dispatch_permit(
        self,
        permit: DispatchPermit,
        *,
        at: datetime | None = None,
    ) -> DispatchPermit:
        return consume_fail_open_dispatch_permit(
            permit,
            at=at or self._clock(),
            registry=self._registry,
        )

    def reserve(
        self,
        context: UsageContext,
        estimate: UsageEstimate,
        *,
        fingerprint: str,
        at: datetime | None = None,
    ) -> ReservationDecision:
        proof: DispatchEligibilityProof | None = None
        prepared_admission: PreparedReservationAdmission | None = None
        reservation_at = at or self._clock()
        try:
            with self._session_factory() as db:
                locked_policy, proof, prepared_admission = (
                    _prepare_locked_policy_and_monitoring_proof(
                        db,
                        context=context,
                        estimate=estimate,
                        fingerprint=fingerprint,
                        at=reservation_at,
                        proof_ttl=self._proof_ttl,
                    )
                )
                decision = reserve_usage_in_session(
                    db,
                    context,
                    estimate,
                    fingerprint=fingerprint,
                    at=reservation_at,
                    expected_policy_version_id=(
                        proof.policy_version_id if proof is not None else None
                    ),
                    prepared_admission=prepared_admission,
                    preloaded_policy=locked_policy,
                )
                if decision.decision != "allowed" or (
                    decision.reservation_status is not None
                    and decision.reservation_status is not ModelUsageReservationStatus.RESERVED
                ):
                    # A definitive non-send decision (already_accounted or blocked)
                    # or an existing reservation past RESERVED (e.g. DISPATCHING)
                    # was already observed from the ledger; never fall back to
                    # fail-open if the trailing commit disconnects.
                    proof = None
                db.commit()
                return decision
        except ModelUsageLedgerUnavailable:
            return ReservationDecision.blocked("model_usage_ledger_unavailable")
        except SQLAlchemyError as exc:
            if proof is None or not is_model_usage_ledger_unavailable(exc):
                return ReservationDecision.blocked("model_usage_ledger_unavailable")
            dispatch_at = self._clock()
            if shanghai_billing_period(dispatch_at) != proof.period:
                return ReservationDecision.blocked("model_usage_ledger_unavailable")
            try:
                permit = exchange_proof_for_permit(
                    proof,
                    registry=self._registry,
                    at=dispatch_at,
                )
            except ModelUsageProofConsumed:
                return ReservationDecision.blocked("model_usage_ledger_unavailable")
            self._outage_latch.record_exact_attempt(
                family_id=proof.family_id,
                subject_key=proof.subject_key,
                capability=proof.capability,
                client_attempt_id=proof.client_attempt_id,
                occurred_at=dispatch_at,
                source_instance=self._source_instance,
            )
            return ReservationDecision(
                decision="fail_open",
                subject_key=proof.subject_key,
                policy_version_id=proof.policy_version_id,
                price_version_id=proof.price_version_id,
                pricing_status=proof.pricing_status,
                fail_open_permit=permit,
            )

    def reserve_and_prepare_dispatch(
        self,
        context: UsageContext,
        estimate: UsageEstimate,
        *,
        fingerprint: str,
        recovery_policy: ProviderRecoveryPolicy | None = None,
        at: datetime | None = None,
    ) -> tuple[ReservationDecision, DispatchPermit | None]:
        """Combine reserve + prepare_dispatch into one DB transaction for immediate sends.

        Preserves identical admission, credential authorization, replay, and
        monitoring fail-open invariants while saving one DB transaction and
        redundant policy/reservation queries on every LLM provider round.
        """
        effective_recovery_policy = recovery_policy or ProviderRecoveryPolicy.none()
        proof: DispatchEligibilityProof | None = None
        prepared_admission: PreparedReservationAdmission | None = None
        reservation_at = at or self._clock()
        try:
            with self._session_factory() as db:
                locked_policy, proof, prepared_admission = (
                    _prepare_locked_policy_and_monitoring_proof(
                        db,
                        context=context,
                        estimate=estimate,
                        fingerprint=fingerprint,
                        at=reservation_at,
                        proof_ttl=self._proof_ttl,
                    )
                )
                decision = reserve_usage_in_session(
                    db,
                    context,
                    estimate,
                    fingerprint=fingerprint,
                    at=reservation_at,
                    expected_policy_version_id=(
                        proof.policy_version_id if proof is not None else None
                    ),
                    prepared_admission=prepared_admission,
                    preloaded_policy=locked_policy,
                )
                if decision.decision != "allowed" or decision.reservation_id is None:
                    # Never exchange the monitoring proof for a fail-open permit
                    # once the ledger has already returned a definitive replay
                    # (already_accounted) or policy denial.
                    proof = None
                    db.commit()
                    return decision, None
                if decision.reservation_status is ModelUsageReservationStatus.DISPATCHING:
                    # reserve_usage_in_session already locked this attempt's
                    # reservation FOR UPDATE and observed DISPATCHING. Clear the
                    # monitoring proof and fail closed immediately without a
                    # second DB lookup or commit so a disconnect can never issue
                    # a duplicate fail-open send permit.
                    proof = None
                    raise ModelUsageDispatchRecoveryRequired(
                        "model_usage_dispatch_recovery_required"
                    )
                if (
                    decision.reservation_status is not None
                    and decision.reservation_status is not ModelUsageReservationStatus.RESERVED
                ):
                    proof = None
                    raise ModelUsageStateError("reservation_not_dispatchable")
                cached_reservation = db.identity_map.get(
                    identity_key(ModelUsageReservation, (decision.reservation_id,))
                )
                preloaded_reservation = (
                    cached_reservation
                    if isinstance(cached_reservation, ModelUsageReservation)
                    and not sa_inspect(cached_reservation).expired
                    else None
                )
                dispatch_outcome = prepare_usage_dispatch_in_session(
                    db,
                    reservation_id=decision.reservation_id,
                    fingerprint=fingerprint,
                    recovery_policy=effective_recovery_policy,
                    at=reservation_at,
                    preloaded_policy=locked_policy,
                    preloaded_reservation=preloaded_reservation,
                )
                if dispatch_outcome.decision == "blocked":
                    proof = None
                    db.commit()
                    return (
                        ReservationDecision.blocked(
                            dispatch_outcome.error_code or "model_usage_blocked",
                            period_start=dispatch_outcome.period_start,
                            policy_version_id=dispatch_outcome.policy_version_id,
                        ),
                        None,
                    )
                if dispatch_outcome.decision == "recovery_required":
                    # The attempt is already DISPATCHING in the ledger and this
                    # branch wrote nothing; clear proof and fail closed without
                    # an unnecessary commit so a connection drop can never issue
                    # a second send permit.
                    proof = None
                    raise ModelUsageDispatchRecoveryRequired(
                        dispatch_outcome.error_code
                        or "model_usage_dispatch_recovery_required"
                    )
                permit = dispatch_outcome.require_first_send_permit()
                db.commit()
                return decision, permit
        except ModelUsageLedgerUnavailable:
            return ReservationDecision.blocked("model_usage_ledger_unavailable"), None
        except SQLAlchemyError as exc:
            if proof is None or not is_model_usage_ledger_unavailable(exc):
                return ReservationDecision.blocked("model_usage_ledger_unavailable"), None
            dispatch_at = self._clock()
            if shanghai_billing_period(dispatch_at) != proof.period:
                return ReservationDecision.blocked("model_usage_ledger_unavailable"), None
            try:
                permit = exchange_proof_for_permit(
                    proof,
                    registry=self._registry,
                    at=dispatch_at,
                )
                consumed_permit = self.consume_fail_open_dispatch_permit(
                    permit,
                    at=dispatch_at,
                )
            except ModelUsageProofConsumed:
                return ReservationDecision.blocked("model_usage_ledger_unavailable"), None
            self._outage_latch.record_exact_attempt(
                family_id=proof.family_id,
                subject_key=proof.subject_key,
                capability=proof.capability,
                client_attempt_id=proof.client_attempt_id,
                occurred_at=dispatch_at,
                source_instance=self._source_instance,
            )
            return (
                ReservationDecision(
                    decision="fail_open",
                    subject_key=proof.subject_key,
                    policy_version_id=proof.policy_version_id,
                    price_version_id=proof.price_version_id,
                    pricing_status=proof.pricing_status,
                    fail_open_permit=consumed_permit,
                ),
                consumed_permit,
            )
