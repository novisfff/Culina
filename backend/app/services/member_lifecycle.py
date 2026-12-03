from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.enums import ActivityAction, ActivityHighlightKind, MembershipStatus, UserRole
from app.core.security import get_password_hash
from app.models.domain import Membership, User
from app.services.activity import ActivityHighlight, log_activity
from app.services.auth_credentials import admin_reset_user_password, generate_temporary_password
from app.services.auth_sessions import revoke_all_user_sessions


class MemberLifecycleNotFoundError(LookupError):
    """Raised when the target member does not belong to the family."""


class MemberLifecyclePermissionError(PermissionError):
    """Raised when the actor lost Owner permission before acquiring locks."""


class MemberLifecycleConflictError(ValueError):
    """Raised when a lifecycle transition violates business invariants."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class ResetMemberPasswordResult:
    membership: Membership
    user: User
    temporary_password: str | None
    must_change_password: bool = True


def _lock_family_memberships(db: Session, *, family_id: str) -> list[Membership]:
    """Lock all Membership rows of a family in deterministic PK order to protect Owner invariants."""
    return list(
        db.scalars(
            select(Membership)
            .where(Membership.family_id == family_id)
            .options(selectinload(Membership.user))
            .order_by(Membership.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )


def lock_family_memberships_for_owner(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
) -> list[Membership]:
    """Lock all family memberships in PK order and re-verify actor is still an active Owner."""
    memberships = _lock_family_memberships(db, family_id=family_id)
    actor_membership = next((item for item in memberships if item.user_id == actor_user_id), None)
    if (
        actor_membership is None
        or actor_membership.status != MembershipStatus.ACTIVE
        or actor_membership.role != UserRole.OWNER
    ):
        raise MemberLifecyclePermissionError("Owner permission required")
    return memberships


def _resolve_actor_and_target(
    memberships: list[Membership],
    *,
    actor_user_id: str,
    target_user_id: str,
) -> tuple[Membership, Membership]:
    actor_membership = next((item for item in memberships if item.user_id == actor_user_id), None)
    if (
        actor_membership is None
        or actor_membership.status != MembershipStatus.ACTIVE
        or actor_membership.role != UserRole.OWNER
    ):
        raise MemberLifecyclePermissionError("Owner permission required")

    target_membership = next((item for item in memberships if item.user_id == target_user_id), None)
    if target_membership is None:
        raise MemberLifecycleNotFoundError("Member not found")
    return actor_membership, target_membership


def _active_owner_count(memberships: list[Membership]) -> int:
    return sum(
        1
        for item in memberships
        if item.role == UserRole.OWNER and item.status == MembershipStatus.ACTIVE
    )


def disable_member(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    target_user_id: str,
) -> Membership:
    """Disable an active/invited member and revoke all active sessions in the same transaction."""
    memberships = _lock_family_memberships(db, family_id=family_id)
    _, target = _resolve_actor_and_target(
        memberships,
        actor_user_id=actor_user_id,
        target_user_id=target_user_id,
    )
    if target.status == MembershipStatus.REMOVED:
        raise MemberLifecycleConflictError("member_removed", "该成员已被移除，无法停用")
    if target.status == MembershipStatus.DISABLED:
        raise MemberLifecycleConflictError("member_already_disabled", "该成员当前已停用")
    if (
        target.role == UserRole.OWNER
        and target.status == MembershipStatus.ACTIVE
        and _active_owner_count(memberships) <= 1
    ):
        raise MemberLifecycleConflictError(
            "last_active_owner",
            "家庭至少需要保留一位活跃主理人，请先转交主理人后再停用",
        )

    target.status = MembershipStatus.DISABLED
    target.updated_by = actor_user_id
    revoke_all_user_sessions(db, user_id=target.user_id, reason="member_disabled")
    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.UPDATE,
        entity_type="Membership",
        entity_id=target.id,
        summary=f"停用成员 {target.user.display_name}",
    )
    db.flush()
    return target


def enable_member(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    target_user_id: str,
) -> Membership:
    """Re-enable a disabled family member."""
    memberships = _lock_family_memberships(db, family_id=family_id)
    _, target = _resolve_actor_and_target(
        memberships,
        actor_user_id=actor_user_id,
        target_user_id=target_user_id,
    )
    if target.status == MembershipStatus.REMOVED:
        raise MemberLifecycleConflictError("member_removed", "该成员已被移除，无法恢复启用")
    if target.status == MembershipStatus.ACTIVE:
        raise MemberLifecycleConflictError("member_already_active", "该成员当前已处于启用状态")

    target.status = MembershipStatus.ACTIVE
    target.updated_by = actor_user_id
    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.UPDATE,
        entity_type="Membership",
        entity_id=target.id,
        summary=f"恢复启用成员 {target.user.display_name}",
    )
    db.flush()
    return target


def remove_member(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    target_user_id: str,
) -> Membership:
    """Soft-remove a family member while preserving User/Membership rows for historical logs."""
    memberships = _lock_family_memberships(db, family_id=family_id)
    _, target = _resolve_actor_and_target(
        memberships,
        actor_user_id=actor_user_id,
        target_user_id=target_user_id,
    )
    if target.status == MembershipStatus.REMOVED:
        raise MemberLifecycleConflictError("member_already_removed", "该成员已被移除")
    if (
        target.role == UserRole.OWNER
        and target.status == MembershipStatus.ACTIVE
        and _active_owner_count(memberships) <= 1
    ):
        raise MemberLifecycleConflictError(
            "last_active_owner",
            "家庭至少需要保留一位活跃主理人，请先转交主理人后再移除",
        )

    target.status = MembershipStatus.REMOVED
    target.updated_by = actor_user_id
    revoke_all_user_sessions(db, user_id=target.user_id, reason="member_removed")
    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.DELETE,
        entity_type="Membership",
        entity_id=target.id,
        summary=f"移除成员 {target.user.display_name}",
        highlight=ActivityHighlight(
            kind=ActivityHighlightKind.FAMILY,
            summary=f"将 {target.user.display_name} 移出家庭",
        ),
    )
    db.flush()
    return target


def transfer_ownership(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    target_user_id: str,
) -> Membership:
    """Atomically swap Owner role from current active Owner to an active non-Owner member."""
    memberships = _lock_family_memberships(db, family_id=family_id)
    actor_membership, target = _resolve_actor_and_target(
        memberships,
        actor_user_id=actor_user_id,
        target_user_id=target_user_id,
    )
    if target.user_id == actor_user_id:
        raise MemberLifecycleConflictError("cannot_transfer_to_self", "不能将主理人权限转交给自己")
    if target.status != MembershipStatus.ACTIVE:
        raise MemberLifecycleConflictError("target_not_active", "只能将主理人权限转交给活跃成员")
    if target.role == UserRole.OWNER:
        raise MemberLifecycleConflictError("target_already_owner", "该成员已是家庭主理人")

    actor_membership.role = UserRole.MEMBER
    actor_membership.updated_by = actor_user_id
    target.role = UserRole.OWNER
    target.updated_by = actor_user_id
    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.UPDATE,
        entity_type="Membership",
        entity_id=target.id,
        summary=f"将家庭主理人转交给 {target.user.display_name}",
        highlight=ActivityHighlight(
            kind=ActivityHighlightKind.FAMILY,
            summary=f"将家庭主理人转交给 {target.user.display_name}",
        ),
    )
    db.flush()
    return target


def reset_member_password(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    target_user_id: str,
    new_password: str | None = None,
) -> ResetMemberPasswordResult:
    """Reset a family member's password, flag must_change_password=True, and revoke all sessions."""
    # Precompute bcrypt hash BEFORE acquiring family-wide Membership locks.
    generated_password: str | None = None
    effective_password = new_password if isinstance(new_password, str) and new_password.strip() else None
    if effective_password is None:
        generated_password = generate_temporary_password()
        effective_password = generated_password
    precomputed_hash = get_password_hash(effective_password)

    memberships = _lock_family_memberships(db, family_id=family_id)
    _, target = _resolve_actor_and_target(
        memberships,
        actor_user_id=actor_user_id,
        target_user_id=target_user_id,
    )
    if target.user_id == actor_user_id:
        raise MemberLifecycleConflictError(
            "cannot_reset_own_password",
            "修改本人密码请使用账号设置中的修改密码功能",
        )
    if target.status == MembershipStatus.REMOVED:
        raise MemberLifecycleConflictError("member_removed", "该成员已被移除，无法重置密码")

    updated = admin_reset_user_password(
        db,
        user_id=target.user_id,
        precomputed_password_hash=precomputed_hash,
        must_change_password=True,
        actor_user_id=actor_user_id,
        reason="owner_password_reset",
    )
    if not updated:
        raise MemberLifecycleNotFoundError("Member credential not found")

    # Refresh the User reference loaded on Membership so serialized must_change_password is up to date.
    target_user = db.get(User, target.user_id)
    assert target_user is not None
    log_activity(
        db,
        family_id=family_id,
        actor_id=actor_user_id,
        action=ActivityAction.UPDATE,
        entity_type="User",
        entity_id=target.user_id,
        summary=f"重置成员 {target_user.display_name} 的登录密码",
    )
    db.flush()
    return ResetMemberPasswordResult(
        membership=target,
        user=target_user,
        temporary_password=generated_password,
        must_change_password=True,
    )
