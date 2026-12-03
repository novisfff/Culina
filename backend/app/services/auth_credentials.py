from __future__ import annotations

from dataclasses import dataclass
import hmac
import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import MembershipStatus
from app.core.security import get_password_hash, validate_password_strength, verify_password
from app.models.domain import Membership, User, UserCredential
from app.services.auth_sessions import revoke_all_user_sessions

_TEMP_PASSWORD_UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_TEMP_PASSWORD_LOWER = "abcdefghijkmnopqrstuvwxyz"
_TEMP_PASSWORD_DIGITS = "23456789"
_TEMP_PASSWORD_ALPHABET = _TEMP_PASSWORD_UPPER + _TEMP_PASSWORD_LOWER + _TEMP_PASSWORD_DIGITS


class SamePasswordError(ValueError):
    """Raised when a user attempts to change their password to the same current password."""


@dataclass(frozen=True, slots=True)
class VerifiedLoginTarget:
    user: User
    membership: Membership
    credential: UserCredential


def generate_temporary_password(length: int = 14) -> str:
    """Generate a high-entropy readable temporary password meeting strength rules."""
    target_length = max(length, 12)
    chars = [
        secrets.choice(_TEMP_PASSWORD_UPPER),
        secrets.choice(_TEMP_PASSWORD_LOWER),
        secrets.choice(_TEMP_PASSWORD_DIGITS),
        *(secrets.choice(_TEMP_PASSWORD_ALPHABET) for _ in range(target_length - 3)),
    ]
    secrets.SystemRandom().shuffle(chars)
    password = "".join(chars)
    validate_password_strength(password)
    return password


def _lock_user_memberships(db: Session, *, user_id: str) -> list[Membership]:
    """Lock a user's memberships in deterministic PK order (first tier of global lock order)."""
    return list(
        db.scalars(
            select(Membership)
            .where(Membership.user_id == user_id)
            .order_by(Membership.id.asc())
            .execution_options(populate_existing=True)
            .with_for_update()
        )
    )


def lock_verified_login_target(
    db: Session,
    *,
    credential: UserCredential,
    plain_password: str,
) -> VerifiedLoginTarget | None:
    """Verify bcrypt outside DB locks, then lock Membership -> User -> UserCredential and re-verify."""
    observed_hash = credential.password_hash
    if not verify_password(plain_password, observed_hash):
        return None

    # Canonical global lock order: Membership (id ASC) -> User -> UserCredential -> AuthSession
    memberships = _lock_user_memberships(db, user_id=credential.user_id)
    active_membership = next(
        (item for item in memberships if item.status == MembershipStatus.ACTIVE),
        None,
    )
    if active_membership is None:
        return None

    locked_user = db.scalar(
        select(User)
        .where(User.id == credential.user_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if locked_user is None or not locked_user.is_active:
        return None

    locked_credential = db.scalar(
        select(UserCredential)
        .where(UserCredential.id == credential.id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if locked_credential is None or not hmac.compare_digest(
        locked_credential.password_hash,
        observed_hash,
    ):
        return None

    return VerifiedLoginTarget(
        user=locked_user,
        membership=active_membership,
        credential=locked_credential,
    )


def lock_verified_login_credential(
    db: Session,
    *,
    credential: UserCredential,
    plain_password: str,
) -> UserCredential | None:
    """Backward-compatible wrapper returning only the locked verified credential."""
    verified = lock_verified_login_target(
        db,
        credential=credential,
        plain_password=plain_password,
    )
    return verified.credential if verified is not None else None


def update_password_and_revoke_sessions(
    db: Session,
    *,
    user_id: str,
    current_password: str,
    new_password: str,
) -> bool:
    if new_password == current_password:
        raise SamePasswordError("新密码不能与当前密码相同")

    # Pre-verify current password and compute new bcrypt hash outside DB row locks,
    # then lock Membership -> User -> UserCredential -> AuthSession and prove the hash
    # was not concurrently rotated (matching lock_verified_login_target).
    observed_hash = db.scalar(
        select(UserCredential.password_hash).where(UserCredential.user_id == user_id)
    )
    if observed_hash is None or not verify_password(current_password, observed_hash):
        return False

    new_password_hash = get_password_hash(new_password)

    memberships = _lock_user_memberships(db, user_id=user_id)
    if not any(item.status == MembershipStatus.ACTIVE for item in memberships):
        return False

    user = db.scalar(
        select(User)
        .where(User.id == user_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if user is None or not user.is_active:
        return False

    credential = db.scalar(
        select(UserCredential)
        .where(UserCredential.user_id == user_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if credential is None or not hmac.compare_digest(
        credential.password_hash,
        observed_hash,
    ):
        return False

    credential.password_hash = new_password_hash
    user.must_change_password = False
    user.updated_by = user_id
    revoke_all_user_sessions(
        db,
        user_id=user_id,
        reason="password_changed",
    )
    db.flush()
    return True


def admin_reset_user_password(
    db: Session,
    *,
    user_id: str,
    new_password: str | None = None,
    precomputed_password_hash: str | None = None,
    must_change_password: bool = True,
    actor_user_id: str | None = None,
    reason: str = "owner_password_reset",
) -> bool:
    """Lock User -> UserCredential -> AuthSession, set new password, flag force-change, and revoke sessions.

    Callers holding family-wide Membership locks should precompute ``precomputed_password_hash``
    before acquiring any DB locks so bcrypt never executes while holding table/row locks.
    """
    if precomputed_password_hash is not None:
        new_password_hash = precomputed_password_hash
    else:
        if not new_password:
            raise ValueError("new_password or precomputed_password_hash is required")
        new_password_hash = get_password_hash(new_password)

    user = db.scalar(
        select(User)
        .where(User.id == user_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if user is None:
        return False
    credential = db.scalar(
        select(UserCredential)
        .where(UserCredential.user_id == user_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if credential is None:
        return False

    credential.password_hash = new_password_hash
    user.must_change_password = bool(must_change_password)
    if actor_user_id is not None:
        user.updated_by = actor_user_id
    revoke_all_user_sessions(
        db,
        user_id=user_id,
        reason=reason,
    )
    db.flush()
    return True
