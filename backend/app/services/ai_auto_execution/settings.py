from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import MembershipStatus
from app.core.utils import utcnow
from app.models.domain import Membership
from app.services.ai_auto_execution.catalog import (
    AUTO_EXECUTION_CATALOG,
    CATALOG_VERSION,
)
from app.services.ai_auto_execution.policy_types import EffectiveAuthorization


def _load_active_membership(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    for_update: bool = False,
) -> Membership | None:
    stmt = select(Membership).where(
        Membership.family_id == family_id,
        Membership.user_id == user_id,
        Membership.status == MembershipStatus.ACTIVE,
    )
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return db.scalar(stmt)


def get_member_auto_execution_preference(
    db: Session,
    *,
    family_id: str,
    user_id: str,
) -> tuple[bool, datetime | None]:
    membership = _load_active_membership(
        db,
        family_id=family_id,
        user_id=user_id,
        for_update=False,
    )
    if membership is None:
        return False, None
    return bool(membership.ai_auto_execution_enabled), membership.updated_at


def update_member_auto_execution_preference(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    enabled: bool,
) -> tuple[bool, datetime]:
    membership = _load_active_membership(
        db,
        family_id=family_id,
        user_id=user_id,
        for_update=True,
    )
    if membership is None:
        raise PermissionError("当前用户不是有效家庭成员")
    now = utcnow()
    membership.ai_auto_execution_enabled = bool(enabled)
    membership.updated_by = user_id
    membership.updated_at = now
    db.flush()
    return bool(membership.ai_auto_execution_enabled), membership.updated_at


def resolve_effective_authorization(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    action_key: str,
    policy_version: str,
    for_update: bool = False,
) -> EffectiveAuthorization:
    """Authorize catalog actions subject to the active member's auto-execution toggle."""
    if action_key not in AUTO_EXECUTION_CATALOG:
        return EffectiveAuthorization(
            enabled=False,
            source=None,
            snapshot={
                "source": None,
                "action_key": action_key,
                "catalog_version": CATALOG_VERSION,
                "policy_version": policy_version,
            },
            reason_codes=("action_not_allowed",),
        )

    membership = _load_active_membership(
        db,
        family_id=family_id,
        user_id=actor_user_id,
        for_update=for_update,
    )
    if membership is None:
        return EffectiveAuthorization(
            enabled=False,
            source=None,
            snapshot={
                "source": None,
                "action_key": action_key,
                "catalog_version": CATALOG_VERSION,
                "policy_version": policy_version,
            },
            reason_codes=("member_inactive",),
        )
    if not bool(membership.ai_auto_execution_enabled):
        return EffectiveAuthorization(
            enabled=False,
            source=None,
            snapshot={
                "source": None,
                "action_key": action_key,
                "catalog_version": CATALOG_VERSION,
                "policy_version": policy_version,
                "member_auto_execution_enabled": False,
            },
            reason_codes=("member_auto_execution_disabled",),
        )

    return EffectiveAuthorization(
        enabled=True,
        source="catalog_default",
        snapshot={
            "source": "catalog_default",
            "action_key": action_key,
            "catalog_version": CATALOG_VERSION,
            "policy_version": policy_version,
        },
        reason_codes=(),
    )
