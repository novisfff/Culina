from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.api.ai_audio import _verify_live_ws_auth_sync
from app.cli.reset_owner_password import main as reset_owner_cli_main, reset_owner_password_cli
from app.core.enums import ActivityAction, ActivityHighlightKind, FoodType, MealType, MembershipStatus, UserRole
from app.core.security import get_password_hash
from app.db.session import get_db
from app.main import app
from app.models.auth import AuthSession
from app.models.domain import (
    ActivityLog,
    Base,
    Family,
    Food,
    MealLog,
    MealLogFood,
    Membership,
    User,
    UserCredential,
)

LOCAL_ORIGIN = "http://localhost:5173"
REFRESH_COOKIE_NAME = "culina-refresh"
BACKEND_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_PATH = (
    BACKEND_ROOT
    / "alembic"
    / "versions"
    / "q9e0f1a2b3c4_widen_memberships_status_for_lifecycle.py"
)


@dataclass(frozen=True)
class LifecycleTestContext:
    SessionLocal: sessionmaker[Session]
    family_id: str
    other_family_id: str
    owner_id: str
    member_id: str
    second_member_id: str
    other_owner_id: str

    def client(self) -> TestClient:
        return TestClient(app)


@pytest.fixture()
def lifecycle_ctx() -> Iterator[LifecycleTestContext]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )
    with SessionLocal() as db:
        family = Family(
            id="fam-m205b",
            name="测试家庭",
            motto="好好吃饭",
            location="上海",
            created_by="user-owner",
            updated_by="user-owner",
        )
        other_family = Family(
            id="fam-other",
            name="其他家庭",
            motto="",
            location="北京",
            created_by="user-other",
            updated_by="user-other",
        )
        owner = User(
            id="user-owner",
            username="owner_a",
            display_name="林主理",
            avatar_seed="林主理",
            is_active=True,
        )
        member = User(
            id="user-member",
            username="member_b",
            display_name="张成员",
            avatar_seed="张成员",
            is_active=True,
        )
        second_member = User(
            id="user-member-2",
            username="member_c",
            display_name="王成员",
            avatar_seed="王成员",
            is_active=True,
        )
        other_owner = User(
            id="user-other",
            username="owner_other",
            display_name="他家主理",
            avatar_seed="他家主理",
            is_active=True,
        )
        db.add_all(
            [
                family,
                other_family,
                owner,
                member,
                second_member,
                other_owner,
                Membership(
                    id="mem-owner",
                    family_id=family.id,
                    user_id=owner.id,
                    role=UserRole.OWNER,
                    status=MembershipStatus.ACTIVE,
                ),
                Membership(
                    id="mem-member",
                    family_id=family.id,
                    user_id=member.id,
                    role=UserRole.MEMBER,
                    status=MembershipStatus.ACTIVE,
                ),
                Membership(
                    id="mem-member-2",
                    family_id=family.id,
                    user_id=second_member.id,
                    role=UserRole.MEMBER,
                    status=MembershipStatus.ACTIVE,
                ),
                Membership(
                    id="mem-other",
                    family_id=other_family.id,
                    user_id=other_owner.id,
                    role=UserRole.OWNER,
                    status=MembershipStatus.ACTIVE,
                ),
                UserCredential(id="cred-owner", user_id=owner.id, password_hash=get_password_hash("OwnerPass123")),
                UserCredential(id="cred-member", user_id=member.id, password_hash=get_password_hash("MemberPass123")),
                UserCredential(id="cred-member-2", user_id=second_member.id, password_hash=get_password_hash("Member2Pass123")),
                UserCredential(id="cred-other", user_id=other_owner.id, password_hash=get_password_hash("OtherPass123")),
            ]
        )
        db.commit()

    def override_db() -> Iterator[Session]:
        with SessionLocal() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    try:
        yield LifecycleTestContext(
            SessionLocal=SessionLocal,
            family_id="fam-m205b",
            other_family_id="fam-other",
            owner_id="user-owner",
            member_id="user-member",
            second_member_id="user-member-2",
            other_owner_id="user-other",
        )
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _login(client: TestClient, username: str, password: str) -> tuple[str, dict]:
    resp = client.post(
        "/api/auth/login",
        headers={"Origin": LOCAL_ORIGIN},
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return body["access_token"], body


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_member_disable_and_enable_revokes_sessions_and_restores_login(
    lifecycle_ctx: LifecycleTestContext,
) -> None:
    owner_client = lifecycle_ctx.client()
    member_client = lifecycle_ctx.client()
    owner_token, _ = _login(owner_client, "owner_a", "OwnerPass123")
    member_token, _ = _login(member_client, "member_b", "MemberPass123")

    # Non-owner cannot disable anyone
    forbidden = member_client.post(
        f"/api/members/{lifecycle_ctx.second_member_id}/disable",
        headers=_bearer(member_token),
    )
    assert forbidden.status_code == 403

    # Cross-family member returns 404
    not_found = owner_client.post(
        f"/api/members/{lifecycle_ctx.other_owner_id}/disable",
        headers=_bearer(owner_token),
    )
    assert not_found.status_code == 404

    # Owner disables member -> status becomes disabled and all sessions revoked
    disabled = owner_client.post(
        f"/api/members/{lifecycle_ctx.member_id}/disable",
        headers=_bearer(owner_token),
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["status"] == "disabled"

    # Disabling again returns 409
    duplicate_disable = owner_client.post(
        f"/api/members/{lifecycle_ctx.member_id}/disable",
        headers=_bearer(owner_token),
    )
    assert duplicate_disable.status_code == 409

    # Existing access token and refresh cookie are immediately rejected
    assert member_client.get("/api/auth/me", headers=_bearer(member_token)).status_code == 401
    assert member_client.post("/api/auth/refresh", headers={"Origin": LOCAL_ORIGIN}).status_code == 401

    # Fresh login is blocked while disabled
    blocked_login = lifecycle_ctx.client().post(
        "/api/auth/login",
        headers={"Origin": LOCAL_ORIGIN},
        json={"username": "member_b", "password": "MemberPass123"},
    )
    assert blocked_login.status_code == 401

    with lifecycle_ctx.SessionLocal() as db:
        sessions = db.scalars(
            select(AuthSession).where(AuthSession.user_id == lifecycle_ctx.member_id)
        ).all()
        assert sessions and all(s.revoked_at is not None and s.revoke_reason == "member_disabled" for s in sessions)

    # Disabled member still shows up in GET /api/members so Owner can re-enable
    members_list = owner_client.get("/api/members", headers=_bearer(owner_token)).json()
    member_entry = next(item for item in members_list if item["id"] == lifecycle_ctx.member_id)
    assert member_entry["status"] == "disabled"

    # Re-enable member -> login works again
    enabled = owner_client.post(
        f"/api/members/{lifecycle_ctx.member_id}/enable",
        headers=_bearer(owner_token),
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["status"] == "active"

    restored_token, _ = _login(lifecycle_ctx.client(), "member_b", "MemberPass123")
    assert lifecycle_ctx.client().get("/api/family", headers=_bearer(restored_token)).status_code == 200


def test_last_active_owner_protection_and_ownership_transfer(
    lifecycle_ctx: LifecycleTestContext,
) -> None:
    owner_client = lifecycle_ctx.client()
    member_client = lifecycle_ctx.client()
    owner_token, _ = _login(owner_client, "owner_a", "OwnerPass123")
    member_token, _ = _login(member_client, "member_b", "MemberPass123")

    # Last active Owner cannot disable or remove themselves
    assert owner_client.post(
        f"/api/members/{lifecycle_ctx.owner_id}/disable",
        headers=_bearer(owner_token),
    ).status_code == 409
    assert owner_client.post(
        f"/api/members/{lifecycle_ctx.owner_id}/remove",
        headers=_bearer(owner_token),
    ).status_code == 409

    # Cannot transfer ownership to a disabled member
    assert owner_client.post(
        f"/api/members/{lifecycle_ctx.second_member_id}/disable",
        headers=_bearer(owner_token),
    ).status_code == 200
    assert owner_client.post(
        f"/api/members/{lifecycle_ctx.second_member_id}/transfer-ownership",
        headers=_bearer(owner_token),
    ).status_code == 409

    # Transfer ownership to active member
    transferred = owner_client.post(
        f"/api/members/{lifecycle_ctx.member_id}/transfer-ownership",
        headers=_bearer(owner_token),
    )
    assert transferred.status_code == 200, transferred.text
    assert transferred.json()["role"] == "Owner"

    # Former Owner is now Member and cannot perform Owner actions
    former_owner_me = owner_client.get("/api/auth/me", headers=_bearer(owner_token)).json()
    assert former_owner_me["membership"]["role"] == "Member"
    assert owner_client.post(
        f"/api/members/{lifecycle_ctx.member_id}/disable",
        headers=_bearer(owner_token),
    ).status_code == 403

    # New Owner can now disable former Owner
    disable_former = member_client.post(
        f"/api/members/{lifecycle_ctx.owner_id}/disable",
        headers=_bearer(member_token),
    )
    assert disable_former.status_code == 200
    assert disable_former.json()["status"] == "disabled"


def test_remove_member_hides_from_default_list_blocks_edit_and_keeps_activity_actor_names(
    lifecycle_ctx: LifecycleTestContext,
) -> None:
    owner_client = lifecycle_ctx.client()
    member_client = lifecycle_ctx.client()
    owner_token, _ = _login(owner_client, "owner_a", "OwnerPass123")
    member_token, _ = _login(member_client, "member_b", "MemberPass123")

    # Seed historical activity log (with highlight) authored by member_b
    with lifecycle_ctx.SessionLocal() as db:
        db.add(
            ActivityLog(
                id="act-member-history",
                family_id=lifecycle_ctx.family_id,
                actor_id=lifecycle_ctx.member_id,
                action=ActivityAction.CREATE,
                entity_type="MealLog",
                entity_id="meal-1",
                summary="记录了晚餐番茄炒蛋",
                highlight_kind=ActivityHighlightKind.MEAL,
                highlight_summary="记录了晚餐番茄炒蛋",
            )
        )
        db.commit()

    removed = owner_client.post(
        f"/api/members/{lifecycle_ctx.member_id}/remove",
        headers=_bearer(owner_token),
    )
    assert removed.status_code == 200, removed.text
    assert removed.json()["status"] == "removed"

    # Removed member cannot authenticate, cannot be edited, and cannot be re-enabled
    assert member_client.get("/api/auth/me", headers=_bearer(member_token)).status_code == 401
    assert owner_client.patch(
        f"/api/members/{lifecycle_ctx.member_id}",
        headers=_bearer(owner_token),
        json={"display_name": "不可改"},
    ).status_code == 409
    assert owner_client.post(
        f"/api/members/{lifecycle_ctx.member_id}/enable",
        headers=_bearer(owner_token),
    ).status_code == 409

    # Default GET /api/members hides removed; include_removed=true returns them
    default_ids = {item["id"] for item in owner_client.get("/api/members", headers=_bearer(owner_token)).json()}
    assert lifecycle_ctx.member_id not in default_ids

    all_members = owner_client.get("/api/members?include_removed=true", headers=_bearer(owner_token)).json()
    removed_entry = next(item for item in all_members if item["id"] == lifecycle_ctx.member_id)
    assert removed_entry["status"] == "removed"

    # Activity logs and activity highlights retain removed actor's display_name
    logs = owner_client.get("/api/activity-logs", headers=_bearer(owner_token)).json()
    hist_log = next(item for item in logs if item["id"] == "act-member-history")
    assert hist_log["actor_name"] == "张成员"

    highlights = owner_client.get("/api/activity-highlights", headers=_bearer(owner_token)).json()["items"]
    hist_hl = next(item for item in highlights if item["id"] == "act-member-history")
    assert hist_hl["actor_name"] == "张成员"


def test_owner_reset_member_password_enforces_must_change_password_gate_and_clears_on_update(
    lifecycle_ctx: LifecycleTestContext,
) -> None:
    owner_client = lifecycle_ctx.client()
    member_old_client = lifecycle_ctx.client()
    owner_token, _ = _login(owner_client, "owner_a", "OwnerPass123")
    old_member_token, _ = _login(member_old_client, "member_b", "MemberPass123")

    # Owner cannot reset own password via this endpoint
    assert owner_client.post(
        f"/api/members/{lifecycle_ctx.owner_id}/reset-password",
        headers=_bearer(owner_token),
        json={},
    ).status_code == 409

    # Auto-generated temporary password reset
    reset_resp = owner_client.post(
        f"/api/members/{lifecycle_ctx.member_id}/reset-password",
        headers=_bearer(owner_token),
        json={},
    )
    assert reset_resp.status_code == 200, reset_resp.text
    reset_body = reset_resp.json()
    temp_pw = reset_body["temporary_password"]
    assert isinstance(temp_pw, str) and len(temp_pw) >= 12
    assert reset_body["must_change_password"] is True
    assert reset_body["member"]["must_change_password"] is True

    # Old session immediately revoked
    assert member_old_client.get("/api/auth/me", headers=_bearer(old_member_token)).status_code == 401

    # Member logs in with temporary password
    member_client = lifecycle_ctx.client()
    temp_token, login_body = _login(member_client, "member_b", temp_pw)
    assert login_body["user"]["must_change_password"] is True

    # Domain endpoints are fail-closed with 403 password_change_required
    blocked = member_client.get("/api/family", headers=_bearer(temp_token))
    assert blocked.status_code == 403
    assert blocked.json()["detail"]["code"] == "password_change_required"
    assert member_client.get("/api/members", headers=_bearer(temp_token)).status_code == 403

    # Allowlisted auth endpoints continue to work
    me_resp = member_client.get("/api/auth/me", headers=_bearer(temp_token))
    assert me_resp.status_code == 200
    assert me_resp.json()["user"]["must_change_password"] is True

    refresh_resp = member_client.post("/api/auth/refresh", headers={"Origin": LOCAL_ORIGIN})
    assert refresh_resp.status_code == 200
    refreshed_token = refresh_resp.json()["access_token"]

    # Attempting to keep the same temporary password is rejected (400), never echoes passwords, and preserves must_change_password=True
    same_pw_resp = member_client.patch(
        "/api/auth/password",
        headers={**_bearer(refreshed_token), "Origin": LOCAL_ORIGIN},
        json={"current_password": temp_pw, "new_password": temp_pw},
    )
    assert same_pw_resp.status_code == 400, same_pw_resp.text
    assert temp_pw not in same_pw_resp.text
    assert member_client.get("/api/auth/me", headers=_bearer(refreshed_token)).json()["user"]["must_change_password"] is True

    # Member changes password via PATCH /api/auth/password -> clears flag and revokes temp session
    pw_resp = member_client.patch(
        "/api/auth/password",
        headers={**_bearer(refreshed_token), "Origin": LOCAL_ORIGIN},
        json={"current_password": temp_pw, "new_password": "BrandNewPass456"},
    )
    assert pw_resp.status_code == 204, pw_resp.text

    # Re-login with new password clears the gate and restores full access
    clean_client = lifecycle_ctx.client()
    clean_token, clean_login = _login(clean_client, "member_b", "BrandNewPass456")
    assert clean_login["user"]["must_change_password"] is False
    assert clean_client.get("/api/family", headers=_bearer(clean_token)).status_code == 200

    # Custom password reset omits temporary_password from response body
    custom_reset = owner_client.post(
        f"/api/members/{lifecycle_ctx.member_id}/reset-password",
        headers=_bearer(owner_token),
        json={"new_password": "CustomTemp789"},
    )
    assert custom_reset.status_code == 200, custom_reset.text
    assert custom_reset.json()["temporary_password"] is None
    assert custom_reset.json()["must_change_password"] is True
    _, custom_login = _login(lifecycle_ctx.client(), "member_b", "CustomTemp789")
    assert custom_login["user"]["must_change_password"] is True


def test_cli_reset_owner_password_resets_owner_revokes_sessions_and_rejects_non_owner(
    lifecycle_ctx: LifecycleTestContext,
) -> None:
    owner_client = lifecycle_ctx.client()
    old_owner_token, _ = _login(owner_client, "owner_a", "OwnerPass123")

    # Non-owner rejected
    with pytest.raises(PermissionError, match="Owner membership"):
        reset_owner_password_cli(
            username="member_b",
            generate=True,
            session_factory=lifecycle_ctx.SessionLocal,
        )

    # Empty password explicitly rejected (does not silently generate)
    with pytest.raises(ValueError, match="Password is required"):
        reset_owner_password_cli(
            username="owner_a",
            password="",
            generate=False,
            session_factory=lifecycle_ctx.SessionLocal,
        )

    # Generated password reset via CLI function
    user_id, generated = reset_owner_password_cli(
        username="owner_a",
        generate=True,
        must_change_password=True,
        session_factory=lifecycle_ctx.SessionLocal,
    )
    assert user_id == lifecycle_ctx.owner_id
    assert generated is not None and len(generated) >= 12
    with lifecycle_ctx.SessionLocal() as db:
        cli_log = db.scalar(
            select(ActivityLog).where(
                ActivityLog.family_id == lifecycle_ctx.family_id,
                ActivityLog.entity_type == "User",
                ActivityLog.entity_id == lifecycle_ctx.owner_id,
            )
        )
        assert cli_log is not None and "CLI" in cli_log.summary

    # Previous owner session is revoked
    assert owner_client.get("/api/auth/me", headers=_bearer(old_owner_token)).status_code == 401

    # Owner logs in with generated password and hits forced-password-change gate
    new_owner_client = lifecycle_ctx.client()
    temp_token, login_body = _login(new_owner_client, "owner_a", generated)
    assert login_body["user"]["must_change_password"] is True
    assert new_owner_client.get("/api/family", headers=_bearer(temp_token)).status_code == 403

    # CLI entrypoint with --password and --no-force-change
    with patch("app.cli.reset_owner_password.SessionLocal", lifecycle_ctx.SessionLocal):
        exit_code = reset_owner_cli_main(
            ["--username", "owner_a", "--password", "CliRecovered999", "--no-force-change"]
        )
    assert exit_code == 0

    recovered_client = lifecycle_ctx.client()
    recovered_token, recovered_body = _login(recovered_client, "owner_a", "CliRecovered999")
    assert recovered_body["user"]["must_change_password"] is False
    assert recovered_client.get("/api/family", headers=_bearer(recovered_token)).status_code == 200


def test_refresh_token_reuse_post_grace_revokes_and_persists_session(
    lifecycle_ctx: LifecycleTestContext,
) -> None:
    client_a = lifecycle_ctx.client()
    _login(client_a, "owner_a", "OwnerPass123")
    token_g1 = client_a.cookies.get(REFRESH_COOKIE_NAME)
    assert token_g1 is not None

    # First rotation: G1 -> G2
    r1 = client_a.post("/api/auth/refresh", headers={"Origin": LOCAL_ORIGIN})
    assert r1.status_code == 200, r1.text
    token_g2 = client_a.cookies.get(REFRESH_COOKIE_NAME)
    assert token_g2 is not None and token_g2 != token_g1

    # Replay G1 inside grace period succeeds (benign multi-tab concurrent refresh)
    grace_client = lifecycle_ctx.client()
    grace_client.cookies.set(REFRESH_COOKIE_NAME, token_g1)
    r_grace = grace_client.post("/api/auth/refresh", headers={"Origin": LOCAL_ORIGIN})
    assert r_grace.status_code == 200, r_grace.text

    # Expire grace window by moving last_rotated_at 2 minutes into the past
    with lifecycle_ctx.SessionLocal() as db:
        session = db.scalars(select(AuthSession).where(AuthSession.user_id == lifecycle_ctx.owner_id)).one()
        session.last_rotated_at = datetime.now(UTC) - timedelta(minutes=2)
        db.commit()

    # Replaying stale G1 post-grace must return 401 AND persist session revocation in DB
    attacker_client = lifecycle_ctx.client()
    attacker_client.cookies.set(REFRESH_COOKIE_NAME, token_g1)
    reuse_resp = attacker_client.post("/api/auth/refresh", headers={"Origin": LOCAL_ORIGIN})
    assert reuse_resp.status_code == 401

    with lifecycle_ctx.SessionLocal() as db:
        persisted = db.scalars(select(AuthSession).where(AuthSession.user_id == lifecycle_ctx.owner_id)).one()
        assert persisted.revoked_at is not None
        assert persisted.revoke_reason == "refresh_token_reuse"

    # Legitimate client holding G2 is now ALSO rejected because the session family was revoked
    legit_after_reuse = client_a.post("/api/auth/refresh", headers={"Origin": LOCAL_ORIGIN})
    assert legit_after_reuse.status_code == 401


def test_refresh_token_out_of_range_generation_revokes_immediately(
    lifecycle_ctx: LifecycleTestContext,
) -> None:
    client = lifecycle_ctx.client()
    _login(client, "member_b", "MemberPass123")
    token_g1 = client.cookies.get(REFRESH_COOKIE_NAME)
    assert token_g1 is not None

    # Rotate G1 -> G2 -> G3 (all within grace window)
    assert client.post("/api/auth/refresh", headers={"Origin": LOCAL_ORIGIN}).status_code == 200
    assert client.post("/api/auth/refresh", headers={"Origin": LOCAL_ORIGIN}).status_code == 200

    # Replaying G1 when current_generation is 3 is out-of-range -> immediate persisted revocation
    replay = lifecycle_ctx.client()
    replay.cookies.set(REFRESH_COOKIE_NAME, token_g1)
    assert replay.post("/api/auth/refresh", headers={"Origin": LOCAL_ORIGIN}).status_code == 401

    with lifecycle_ctx.SessionLocal() as db:
        persisted = db.scalars(select(AuthSession).where(AuthSession.user_id == lifecycle_ctx.member_id)).one()
        assert persisted.revoked_at is not None
        assert persisted.revoke_reason == "refresh_token_reuse"

    # Current G3 holder is also rejected
    assert client.post("/api/auth/refresh", headers={"Origin": LOCAL_ORIGIN}).status_code == 401


def test_historical_meal_log_edits_succeed_after_participant_disabled_or_removed(
    lifecycle_ctx: LifecycleTestContext,
) -> None:
    from datetime import date
    from decimal import Decimal

    owner_client = lifecycle_ctx.client()
    owner_token, _ = _login(owner_client, "owner_a", "OwnerPass123")

    with lifecycle_ctx.SessionLocal() as db:
        food = Food(
            id="food-hist-meal",
            family_id=lifecycle_ctx.family_id,
            name="番茄炒蛋",
            category="家常菜",
            type=FoodType.SELF_MADE.value,
            created_by=lifecycle_ctx.owner_id,
            updated_by=lifecycle_ctx.owner_id,
        )
        meal = MealLog(
            id="meal-hist-1",
            family_id=lifecycle_ctx.family_id,
            date=date.today(),
            meal_type=MealType.DINNER,
            participant_user_ids=[lifecycle_ctx.owner_id, lifecycle_ctx.member_id],
            notes="初始备注",
            mood="",
            created_by=lifecycle_ctx.owner_id,
            updated_by=lifecycle_ctx.owner_id,
        )
        entry = MealLogFood(
            id="mlf-hist-1",
            meal_log_id=meal.id,
            food_id=food.id,
            servings=Decimal("1.00"),
            note="",
        )
        db.add_all([food, meal, entry])
        db.commit()

    # Disable member_b and verify historical meal rating/note edit succeeds even with participant_user_ids sent
    assert owner_client.post(
        f"/api/members/{lifecycle_ctx.member_id}/disable",
        headers=_bearer(owner_token),
    ).status_code == 200

    patch_after_disable = owner_client.patch(
        "/api/meal-logs/meal-hist-1",
        headers=_bearer(owner_token),
        json={
            "expected_row_version": 1,
            "participant_user_ids": [lifecycle_ctx.owner_id, lifecycle_ctx.member_id],
            "notes": "停用后补备注",
            "food_entry_ratings": [{"id": "mlf-hist-1", "rating": 4.5}],
        },
    )
    assert patch_after_disable.status_code == 200, patch_after_disable.text
    assert set(patch_after_disable.json()["participant_user_ids"]) == {
        lifecycle_ctx.owner_id,
        lifecycle_ctx.member_id,
    }

    # Remove member_b and verify historical meal edit still succeeds
    assert owner_client.post(
        f"/api/members/{lifecycle_ctx.member_id}/remove",
        headers=_bearer(owner_token),
    ).status_code == 200

    patch_after_remove = owner_client.patch(
        "/api/meal-logs/meal-hist-1",
        headers=_bearer(owner_token),
        json={
            "expected_row_version": patch_after_disable.json()["row_version"],
            "participant_user_ids": [lifecycle_ctx.owner_id, lifecycle_ctx.member_id],
            "notes": "移除后补备注",
        },
    )
    assert patch_after_remove.status_code == 200, patch_after_remove.text

    # Adding a newly disabled member who was NOT previously on the meal must still be rejected (404)
    assert owner_client.post(
        f"/api/members/{lifecycle_ctx.second_member_id}/disable",
        headers=_bearer(owner_token),
    ).status_code == 200

    bad_add = owner_client.patch(
        "/api/meal-logs/meal-hist-1",
        headers=_bearer(owner_token),
        json={
            "expected_row_version": patch_after_remove.json()["row_version"],
            "participant_user_ids": [
                lifecycle_ctx.owner_id,
                lifecycle_ctx.member_id,
                lifecycle_ctx.second_member_id,
            ],
        },
    )
    assert bad_add.status_code == 404

    # AI update_details commit path also preserves historical removed participants
    from app.services.ai_operations.meal_logs import execute_meal_log_draft
    with lifecycle_ctx.SessionLocal() as db:
        ai_updated, _ = execute_meal_log_draft(
            db,
            family_id=lifecycle_ctx.family_id,
            user_id=lifecycle_ctx.owner_id,
            payload={
                "action": "update_details",
                "targetId": "meal-hist-1",
                "expectedRowVersion": patch_after_remove.json()["row_version"],
                "payload": {
                    "participantUserIds": [lifecycle_ctx.owner_id, lifecycle_ctx.member_id],
                    "notes": "AI 更新历史餐食备注",
                },
            },
        )
        db.commit()
    assert ai_updated["id"] == "meal-hist-1"
    assert set(ai_updated["participant_user_ids"]) == {
        lifecycle_ctx.owner_id,
        lifecycle_ctx.member_id,
    }


def test_realtime_ws_live_auth_recheck_blocks_revoked_disabled_and_must_change_password(
    lifecycle_ctx: LifecycleTestContext,
) -> None:
    owner_client = lifecycle_ctx.client()
    member_client = lifecycle_ctx.client()
    owner_token, _ = _login(owner_client, "owner_a", "OwnerPass123")
    _login(member_client, "member_b", "MemberPass123")

    with lifecycle_ctx.SessionLocal() as db:
        session = db.scalars(
            select(AuthSession).where(AuthSession.user_id == lifecycle_ctx.member_id)
        ).one()
        auth_session_id = session.id

    # Active session passes live WS auth re-check
    assert (
        _verify_live_ws_auth_sync(
            lifecycle_ctx.SessionLocal,
            auth_session_id=auth_session_id,
            user_id=lifecycle_ctx.member_id,
            family_id=lifecycle_ctx.family_id,
        )
        is None
    )

    # Marking must_change_password fails with 4403
    with lifecycle_ctx.SessionLocal() as db:
        u = db.get(User, lifecycle_ctx.member_id)
        assert u is not None
        u.must_change_password = True
        db.commit()
    failure_4403 = _verify_live_ws_auth_sync(
        lifecycle_ctx.SessionLocal,
        auth_session_id=auth_session_id,
        user_id=lifecycle_ctx.member_id,
        family_id=lifecycle_ctx.family_id,
    )
    assert failure_4403 is not None and failure_4403[0] == 4403

    # Disabling member revokes session and fails live WS auth re-check with 4401
    assert owner_client.post(
        f"/api/members/{lifecycle_ctx.member_id}/disable",
        headers=_bearer(owner_token),
    ).status_code == 200
    failure_4401 = _verify_live_ws_auth_sync(
        lifecycle_ctx.SessionLocal,
        auth_session_id=auth_session_id,
        user_id=lifecycle_ctx.member_id,
        family_id=lifecycle_ctx.family_id,
    )
    assert failure_4401 is not None and failure_4401[0] == 4401


def _load_q9_migration_module():
    spec = spec_from_file_location("m2_05b_widen_membership_status", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_q9e0f1a2b3c4_migration_sqlite_upgrade_and_fail_closed_downgrade() -> None:
    migration = _load_q9_migration_module()
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                CREATE TABLE memberships (
                    id VARCHAR(64) PRIMARY KEY,
                    status VARCHAR(7) NOT NULL DEFAULT 'ACTIVE'
                )
                """
            )
        )
        conn.execute(sa.text("INSERT INTO memberships (id, status) VALUES ('m1', 'ACTIVE')"))
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.upgrade()

        conn.execute(sa.text("UPDATE memberships SET status = 'DISABLED' WHERE id = 'm1'"))
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            with pytest.raises(RuntimeError, match="disabled/removed"):
                migration.downgrade()

        conn.execute(sa.text("UPDATE memberships SET status = 'ACTIVE' WHERE id = 'm1'"))
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.downgrade()
    engine.dispose()


@pytest.mark.mysql
def test_mysql_alembic_q9e0f1a2b3c4_widens_membership_status_and_guards_downgrade() -> None:
    url = (os.environ.get("CULINA_TEST_MYSQL_URL") or "").strip()
    if not url:
        pytest.skip("CULINA_TEST_MYSQL_URL is not set")
    database = (urlparse(url).path or "").lstrip("/")
    if not database.endswith("_test"):
        pytest.fail("CULINA_TEST_MYSQL_URL database name must end with _test")

    alembic_cfg = Config()
    alembic_cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    engine = create_engine(url, poolclass=NullPool, future=True)

    def _drop_all_tables() -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("SET FOREIGN_KEY_CHECKS = 0"))
            try:
                for table_name in sa.inspect(conn).get_table_names():
                    conn.execute(sa.text(f"DROP TABLE IF EXISTS `{table_name}`"))
            finally:
                conn.execute(sa.text("SET FOREIGN_KEY_CHECKS = 1"))

    try:
        _drop_all_tables()
        fake_settings = SimpleNamespace(database_url=url)
        with patch("app.core.config.get_settings", return_value=fake_settings):
            command.upgrade(alembic_cfg, "o8d9e0f1a2b3")
            command.upgrade(alembic_cfg, "q9e0f1a2b3c4")

            with engine.begin() as conn:
                col_len = conn.execute(
                    sa.text(
                        """
                        SELECT CHARACTER_MAXIMUM_LENGTH
                        FROM INFORMATION_SCHEMA.COLUMNS
                        WHERE TABLE_SCHEMA = DATABASE()
                          AND TABLE_NAME = 'memberships'
                          AND COLUMN_NAME = 'status'
                        """
                    )
                ).scalar_one()
                assert int(col_len) == 32

                conn.execute(
                    sa.text(
                        "INSERT INTO families (id, name, motto, location, food_preferences, food_avoidances, created_at, updated_at) "
                        "VALUES ('fam-q9', '测试', '', '', JSON_ARRAY(), JSON_ARRAY(), NOW(), NOW())"
                    )
                )
                conn.execute(
                    sa.text(
                        "INSERT INTO users (id, username, display_name, avatar_seed, is_active, must_change_password, created_at, updated_at) "
                        "VALUES ('user-q9', 'q9user', '测试员', 'q9', 1, 0, NOW(), NOW())"
                    )
                )
                conn.execute(
                    sa.text(
                        "INSERT INTO memberships (id, family_id, user_id, role, status, food_preferences, food_avoidances, created_at, updated_at) "
                        "VALUES ('mem-q9', 'fam-q9', 'user-q9', 'MEMBER', 'DISABLED', JSON_ARRAY(), JSON_ARRAY(), NOW(), NOW())"
                    )
                )

            with pytest.raises(RuntimeError, match="disabled/removed"):
                command.downgrade(alembic_cfg, "o8d9e0f1a2b3")

            with engine.begin() as conn:
                conn.execute(sa.text("UPDATE memberships SET status = 'REMOVED' WHERE id = 'mem-q9'"))

            with pytest.raises(RuntimeError, match="disabled/removed"):
                command.downgrade(alembic_cfg, "o8d9e0f1a2b3")

            with engine.begin() as conn:
                conn.execute(sa.text("UPDATE memberships SET status = 'ACTIVE' WHERE id = 'mem-q9'"))

            command.downgrade(alembic_cfg, "o8d9e0f1a2b3")
            with engine.begin() as conn:
                kept_check = conn.execute(
                    sa.text(
                        """
                        SELECT COUNT(*)
                        FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS
                        WHERE TABLE_SCHEMA = DATABASE()
                          AND TABLE_NAME = 'memberships'
                          AND CONSTRAINT_NAME = 'ck_q9e0f1a2b3c4_legacy_status'
                        """
                    )
                ).scalar_one()
                assert int(kept_check) == 1
                # Persistent check blocks 7-char 'REMOVED' writes while downgraded
                with pytest.raises(sa.exc.DBAPIError):
                    with conn.begin_nested():
                        conn.execute(sa.text("UPDATE memberships SET status = 'REMOVED' WHERE id = 'mem-q9'"))
            command.upgrade(alembic_cfg, "head")
            with engine.begin() as conn:
                after_reupgrade = conn.execute(
                    sa.text(
                        """
                        SELECT COUNT(*)
                        FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS
                        WHERE TABLE_SCHEMA = DATABASE()
                          AND TABLE_NAME = 'memberships'
                          AND CONSTRAINT_NAME = 'ck_q9e0f1a2b3c4_legacy_status'
                        """
                    )
                ).scalar_one()
                assert int(after_reupgrade) == 0
    finally:
        _drop_all_tables()
        engine.dispose()


@pytest.mark.mysql
def test_mysql_login_races_with_disable_member_never_leaves_active_session() -> None:
    """When disable_member commits during login's bcrypt verification, login must fail 401 and create zero sessions."""
    import threading
    from app.services import auth_credentials as auth_credentials_mod
    from app.services.member_lifecycle import disable_member as disable_member_svc

    url = (os.environ.get("CULINA_TEST_MYSQL_URL") or "").strip()
    if not url:
        pytest.skip("CULINA_TEST_MYSQL_URL is not set")
    database = (urlparse(url).path or "").lstrip("/")
    if not database.endswith("_test"):
        pytest.fail("CULINA_TEST_MYSQL_URL database name must end with _test")

    alembic_cfg = Config()
    alembic_cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    engine = create_engine(url, poolclass=NullPool, future=True)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False, future=True)

    def _drop_all_tables() -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("SET FOREIGN_KEY_CHECKS = 0"))
            try:
                for table_name in sa.inspect(conn).get_table_names():
                    conn.execute(sa.text(f"DROP TABLE IF EXISTS `{table_name}`"))
            finally:
                conn.execute(sa.text("SET FOREIGN_KEY_CHECKS = 1"))

    try:
        _drop_all_tables()
        fake_settings = SimpleNamespace(database_url=url)
        with patch("app.core.config.get_settings", return_value=fake_settings):
            command.upgrade(alembic_cfg, "head")

        with SessionLocal() as db:
            fam = Family(id="fam-race", name="并发家庭", motto="", location="")
            owner = User(id="u-race-owner", username="race_owner", display_name="主理", avatar_seed="主", is_active=True)
            member = User(id="u-race-member", username="race_member", display_name="成员", avatar_seed="成", is_active=True)
            db.add_all(
                [
                    fam,
                    owner,
                    member,
                    Membership(id="m-race-owner", family_id=fam.id, user_id=owner.id, role=UserRole.OWNER, status=MembershipStatus.ACTIVE),
                    Membership(id="m-race-member", family_id=fam.id, user_id=member.id, role=UserRole.MEMBER, status=MembershipStatus.ACTIVE),
                    UserCredential(id="c-race-member", user_id=member.id, password_hash=get_password_hash("RacePass123")),
                ]
            )
            db.commit()

        entered_verify = threading.Event()
        disable_committed = threading.Event()
        real_verify = auth_credentials_mod.verify_password

        def paused_verify(plain: str, hashed: str) -> bool:
            ok = real_verify(plain, hashed)
            entered_verify.set()
            assert disable_committed.wait(timeout=10.0), "disable thread did not commit in time"
            return ok

        def override_db() -> Iterator[Session]:
            with SessionLocal() as db:
                yield db

        app.dependency_overrides[get_db] = override_db
        disable_errors: list[BaseException] = []

        def disable_worker() -> None:
            try:
                assert entered_verify.wait(timeout=10.0), "login thread did not reach verify_password"
                with SessionLocal() as db:
                    disable_member_svc(
                        db,
                        family_id="fam-race",
                        actor_user_id="u-race-owner",
                        target_user_id="u-race-member",
                    )
                    db.commit()
                disable_committed.set()
            except BaseException as exc:  # pragma: no cover
                disable_errors.append(exc)
                disable_committed.set()

        t = threading.Thread(target=disable_worker)
        t.start()
        try:
            with patch.object(auth_credentials_mod, "verify_password", side_effect=paused_verify):
                resp = TestClient(app).post(
                    "/api/auth/login",
                    headers={"Origin": LOCAL_ORIGIN},
                    json={"username": "race_member", "password": "RacePass123"},
                )
        finally:
            t.join(timeout=10.0)
            app.dependency_overrides.clear()

        assert not disable_errors, f"disable worker failed: {disable_errors!r}"
        assert resp.status_code == 401, resp.text
        with SessionLocal() as db:
            active_sessions = db.scalars(
                select(AuthSession).where(
                    AuthSession.user_id == "u-race-member",
                    AuthSession.revoked_at.is_(None),
                )
            ).all()
            assert active_sessions == []
    finally:
        _drop_all_tables()
        engine.dispose()
