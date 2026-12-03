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

from app.core.enums import MembershipStatus, UserRole
from app.core.security import validate_password_strength
from app.db.session import SessionLocal
from app.db.transactions import commit_session
from app.models.domain import Membership, User
from app.services.auth_credentials import admin_reset_user_password, generate_temporary_password


def reset_owner_password_cli(
    *,
    username: str,
    password: str | None = None,
    generate: bool = False,
    must_change_password: bool = True,
    session_factory: Callable[[], Session] | None = None,
) -> tuple[str, str | None]:
    """Reset the password for an Owner user, revoke all sessions, and commit atomically.

    Returns ``(user_id, generated_password_or_None)``.
    """
    normalized_username = username.strip()
    if not normalized_username:
        raise ValueError("Username is required")
    if generate and password:
        raise ValueError("Cannot specify both --password and --generate")

    generated_password: str | None = None
    effective_password = password
    if generate or not effective_password:
        generated_password = generate_temporary_password()
        effective_password = generated_password
    else:
        validate_password_strength(effective_password)

    factory = session_factory or SessionLocal
    with factory() as db:
        user = db.scalar(
            select(User)
            .where(User.username == normalized_username, User.is_active.is_(True))
        )
        if user is None:
            raise LookupError(f"Active user '{normalized_username}' not found")

        owner_membership = db.scalar(
            select(Membership).where(
                Membership.user_id == user.id,
                Membership.role == UserRole.OWNER,
                Membership.status.in_((MembershipStatus.ACTIVE, MembershipStatus.DISABLED)),
            )
        )
        if owner_membership is None:
            raise PermissionError(
                f"User '{normalized_username}' does not hold an Owner membership"
            )

        updated = admin_reset_user_password(
            db,
            user_id=user.id,
            new_password=effective_password,
            must_change_password=must_change_password,
            actor_user_id=user.id,
            reason="cli_owner_password_reset",
        )
        if not updated:
            raise LookupError(f"Credential record for '{normalized_username}' not found")
        commit_session(db)
        return user.id, generated_password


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
