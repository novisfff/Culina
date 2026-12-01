from __future__ import annotations

from contextlib import nullcontext

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.enums import MembershipStatus, UserRole
from app.core.security import get_password_hash
from app.core.utils import create_id
from app.db.advisory_lock import mysql_advisory_lock_for_session
from app.db.transactions import commit_session
from app.models.domain import Family, Membership, User, UserCredential
from app.models.family_model_settings import FamilyModelSettings
from app.services.model_usage.policies import ensure_family_model_usage_defaults
from app.services.model_usage.subjects import ensure_user_subject

BOOTSTRAP_MYSQL_LOCK_NAME = "culina:bootstrap_admin"
BOOTSTRAP_MYSQL_LOCK_TIMEOUT_SECONDS = 30


def _has_existing_user(
    db: Session,
    *,
    username: str | None = None,
    current_read: bool = False,
) -> bool:
    statement = select(User.id)
    if username is not None:
        statement = statement.where(User.username == username)
    statement = statement.limit(1)
    if current_read:
        statement = statement.with_for_update(read=True)
    return db.scalar(statement) is not None


def _supports_savepoint(db: Session) -> bool:
    bind = db.get_bind()
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
    # Python's default pysqlite driver turns RELEASE SAVEPOINT into an outer
    # commit when no DML preceded the savepoint, so only wrap in a savepoint
    # on transactional server dialects (e.g. MySQL).
    return dialect_name != "sqlite"


def initialize_configured_admin(db: Session, *, commit: bool = True) -> bool:
    with mysql_advisory_lock_for_session(
        db,
        lock_name=BOOTSTRAP_MYSQL_LOCK_NAME,
        timeout_seconds=BOOTSTRAP_MYSQL_LOCK_TIMEOUT_SECONDS,
        will_commit=commit,
    ) as db:
        if _has_existing_user(db):
            return False

        settings = get_settings()
        required = {
            "INITIAL_ADMIN_USERNAME": settings.initial_admin_username,
            "INITIAL_ADMIN_PASSWORD": settings.initial_admin_password,
            "INITIAL_ADMIN_DISPLAY_NAME": settings.initial_admin_display_name,
            "INITIAL_FAMILY_NAME": settings.initial_family_name,
        }
        missing = [name for name, value in required.items() if not value.strip()]
        if missing:
            raise RuntimeError(f"Missing initial admin settings: {', '.join(missing)}")

        admin_username = settings.initial_admin_username.strip()
        system_actor = "system"
        use_savepoint = _supports_savepoint(db)
        nested_scope = db.begin_nested() if use_savepoint else nullcontext()
        try:
            with nested_scope:
                family = Family(
                    id=create_id("family"),
                    name=settings.initial_family_name.strip(),
                    motto=settings.initial_family_motto.strip(),
                    location=settings.initial_family_location.strip(),
                    created_by=system_actor,
                    updated_by=system_actor,
                )
                db.add(family)
                db.flush()
                db.add(
                    FamilyModelSettings(
                        family_id=family.id,
                        created_by=system_actor,
                        updated_by=system_actor,
                    )
                )

                user = User(
                    id=create_id("user"),
                    username=admin_username,
                    display_name=settings.initial_admin_display_name.strip(),
                    email=settings.initial_admin_email.strip() or None,
                    phone=settings.initial_admin_phone.strip() or None,
                    avatar_seed=settings.initial_admin_display_name.strip(),
                    is_active=True,
                    created_by=system_actor,
                    updated_by=system_actor,
                )
                db.add(user)
                db.flush()

                credential = UserCredential(
                    id=create_id("credential"),
                    user_id=user.id,
                    password_hash=get_password_hash(settings.initial_admin_password),
                )
                membership = Membership(
                    id=create_id("membership"),
                    family_id=family.id,
                    user_id=user.id,
                    role=UserRole.OWNER,
                    status=MembershipStatus.ACTIVE,
                    created_by=system_actor,
                    updated_by=system_actor,
                )
                db.add_all([credential, membership])
                db.flush()
                creator_subject = ensure_user_subject(
                    db,
                    family_id=family.id,
                    user_id=user.id,
                )
                ensure_family_model_usage_defaults(
                    db,
                    family_id=family.id,
                    creator_subject_id=creator_subject.id,
                )
        except IntegrityError:
            if not use_savepoint:
                db.rollback()
            # Another worker may have committed the initial admin concurrently.
            # Use a locking current read so InnoDB REPEATABLE READ sees rows
            # committed after this transaction's initial snapshot.
            if _has_existing_user(db, username=admin_username, current_read=True):
                return False
            raise
        if commit:
            commit_session(db)
        return True
