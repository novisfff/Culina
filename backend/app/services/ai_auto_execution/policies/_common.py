from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import MembershipStatus
from app.models.domain import Membership
from app.services.ai_auto_execution.policy_types import (
    ActionPolicyEvaluation,
    AutoExecutionPolicyContext,
    CriticalEvidenceRequirement,
)


def allowed(*, all_targets_satisfied: bool = False) -> ActionPolicyEvaluation:
    return ActionPolicyEvaluation(True, all_targets_satisfied, ())


def denied(reason: str = "domain_constraint_failed") -> ActionPolicyEvaluation:
    return ActionPolicyEvaluation(False, False, (reason,))


def active_actor(db: Session, *, family_id: str, actor_user_id: str) -> bool:
    return db.scalar(
        select(Membership.id).where(
            Membership.family_id == family_id,
            Membership.user_id == actor_user_id,
            Membership.status == MembershipStatus.ACTIVE,
        )
    ) is not None


def requirements_verified(
    context: AutoExecutionPolicyContext,
    requirements: tuple[CriticalEvidenceRequirement, ...],
) -> bool:
    return all(requirement.field in context.evidence.verified_fields for requirement in requirements)


def decimal_value(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def decimal_equal(left: Any, right: Any) -> bool:
    left_value = decimal_value(left)
    right_value = decimal_value(right)
    return left_value is not None and right_value is not None and left_value == right_value


def enum_value(value: Any) -> str:
    return str(value.value if hasattr(value, "value") else value)
