from __future__ import annotations

import hmac
import secrets
import string

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import get_password_hash, validate_password_strength, verify_password
from app.models.domain import User, UserCredential
from app.services.auth_sessions import revoke_all_user_sessions

_TEMP_PASSWORD_UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_TEMP_PASSWORD_LOWER = "abcdefghijkmnopqrstuvwxyz"
_TEMP_PASSWORD_DIGITS = "23456789"
_TEMP_PASSWORD_ALPHABET = _TEMP_PASSWORD_UPPER + _TEMP_PASSWORD_LOWER + _TEMP_PASSWORD_DIGITS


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


def lock_verified_login_credential(
    db: Session,
    *,
    credential: UserCredential,
    plain_password: str,
) -> UserCredential | None:
    """Verify outside the lock, then prove the same hash still owns the row."""

    observed_hash = credential.password_hash
    if not verify_password(plain_password, observed_hash):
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
    return locked_credential


def update_password_and_revoke_sessions(
    db: Session,
    *,
    user_id: str,
    current_password: str,
    new_password: str,
) -> bool:
    new_password_hash = get_password_hash(new_password)
    # Canonical lock order: User -> UserCredential -> AuthSession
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
    if credential is None or not verify_password(
        current_password,
        credential.password_hash,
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
    new_password: str,
    must_change_password: bool = True,
    actor_user_id: str | None = None,
    reason: str = "owner_password_reset",
) -> bool:
    """Lock User -> UserCredential -> AuthSession, set new password, flag force-change, and revoke sessions."""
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
