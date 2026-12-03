"""CLI utility to reset a family Owner's password in self-hosted Culina deployments.

Usage:
    python -m app.cli.reset_owner_password --username admin --generate
    python -m app.cli.reset_owner_password --username admin --password 'NewPassword123'
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import getpass
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import ActivityAction, MembershipStatus, UserRole
from app.core.security import get_password_hash, validate_password_strength
from app.db.session import SessionLocal
from app.db.transactions import commit_session
from app.models.domain import Membership, User
from app.services.activity import log_activity
from app.services.auth_credentials import admin_reset_user_password, generate_temporary_password


def reset_owner_password_cli(
    *,
    username: str,
    password: str | None = None,
    generate: bool = False,
    must_change_password: bool = True,
    reactivate: bool = False,
    session_factory: Callable[[], Session] | None = None,
) -> tuple[str, str | None]:
    """Reset the password for an Owner user, revoke all sessions, and commit atomically.

    Returns ``(user_id, generated_password_or_None)``.
    """
    normalized_username = username.strip()
    if not normalized_username:
        raise ValueError("Username is required")
    if generate and password is not None:
        raise ValueError("Cannot specify both --password and --generate")

    generated_password: str | None = None
    if generate:
        generated_password = generate_temporary_password()
        effective_password = generated_password
    else:
        if password is None or not password.strip():
            raise ValueError("Password is required unless --generate is specified")
        validate_password_strength(password)
        effective_password = password

    # Precompute bcrypt hash outside DB locks.
    precomputed_hash = get_password_hash(effective_password)

    factory = session_factory or SessionLocal
    with factory() as db:
        user_id = db.scalar(
            select(User.id).where(User.username == normalized_username, User.is_active.is_(True))
        )
        if user_id is None:
            raise LookupError(f"Active user '{normalized_username}' not found")

        # Canonical global lock order: Membership (id ASC) -> User -> UserCredential -> AuthSession
        memberships = list(
            db.scalars(
                select(Membership)
                .where(Membership.user_id == user_id)
                .order_by(Membership.id.asc())
                .execution_options(populate_existing=True)
                .with_for_update()
            )
        )
        owner_membership = next(
            (
                item
                for item in memberships
                if item.role == UserRole.OWNER
                and item.status in (MembershipStatus.ACTIVE, MembershipStatus.DISABLED)
            ),
            None,
        )
        if owner_membership is None:
            raise PermissionError(
                f"User '{normalized_username}' does not hold an Owner membership"
            )
        if owner_membership.status == MembershipStatus.DISABLED:
            if not reactivate:
                raise PermissionError(
                    f"Owner '{normalized_username}' is disabled; pass --reactivate to re-enable while resetting password"
                )
            owner_membership.status = MembershipStatus.ACTIVE
            owner_membership.updated_by = user_id

        updated = admin_reset_user_password(
            db,
            user_id=user_id,
            precomputed_password_hash=precomputed_hash,
            must_change_password=must_change_password,
            actor_user_id=user_id,
            reason="cli_owner_password_reset",
        )
        if not updated:
            raise LookupError(f"Credential record for '{normalized_username}' not found")

        log_activity(
            db,
            family_id=owner_membership.family_id,
            actor_id=user_id,
            action=ActivityAction.UPDATE,
            entity_type="User",
            entity_id=user_id,
            summary=f"通过 CLI 重置主理人 {normalized_username} 的登录密码",
        )
        commit_session(db)
        return user_id, generated_password


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.reset_owner_password",
        description="Reset a Culina family Owner password and revoke all active sessions.",
    )
    parser.add_argument("--username", required=True, help="Owner account username")
    parser.add_argument("--password", default=None, help="New password (if omitted without --generate, prompts interactively)")
    parser.add_argument("--generate", action="store_true", help="Generate a strong random temporary password")
    parser.add_argument(
        "--no-force-change",
        action="store_true",
        help="Do not set must_change_password=True on the account",
    )
    parser.add_argument(
        "--reactivate",
        action="store_true",
        help="Also re-enable the Owner membership if it is currently disabled",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    password = args.password
    if not args.generate and password is None:
        if not sys.stdin.isatty():
            print("Error: --password or --generate is required in non-interactive mode.", file=sys.stderr)
            return 2
        first = getpass.getpass("New password: ")
        if not first.strip():
            print("Error: Password cannot be empty.", file=sys.stderr)
            return 2
        second = getpass.getpass("Confirm new password: ")
        if first != second:
            print("Error: Passwords do not match.", file=sys.stderr)
            return 2
        password = first

    try:
        user_id, generated = reset_owner_password_cli(
            username=args.username,
            password=password,
            generate=bool(args.generate),
            must_change_password=not bool(args.no_force_change),
            reactivate=bool(args.reactivate),
        )
    except (ValueError, LookupError, PermissionError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(
        f"Password reset succeeded for owner '{args.username}' (user_id={user_id}); "
        f"all existing sessions revoked; must_change_password={not bool(args.no_force_change)}."
    )
    if generated is not None:
        print(f"Temporary password (shown once): {generated}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
