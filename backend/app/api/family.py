from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.deps import get_current_auth, require_owner
from app.core.enums import ActivityAction, ActivityHighlightKind, MembershipStatus
from app.core.security import get_password_hash
from app.core.utils import create_id
from app.ai.images.jobs import attach_image_generation_job_to_entity
from app.db.session import get_db
from app.db.transactions import commit_session
from app.models.domain import AIRecommendation, Membership, User, UserCredential
from app.repos.media import build_media_map, get_media_assets_for_entities
from app.repos.auth import get_user_by_username
from app.schemas.family import (
    CreateMemberRequest,
    FamilyDetailOut,
    MemberOut,
    ResetMemberPasswordRequest,
    ResetMemberPasswordResponse,
    UpdateFamilyRequest,
    UpdateMemberRequest,
)
from app.services.activity import ActivityHighlight, log_activity
from app.services.media import replace_media_assets
from app.services.member_lifecycle import (
    MemberLifecycleConflictError,
    MemberLifecycleNotFoundError,
    MemberLifecyclePermissionError,
    disable_member as disable_member_record,
    enable_member as enable_member_record,
    lock_family_memberships_for_owner,
    remove_member as remove_member_record,
    reset_member_password as reset_member_password_record,
    transfer_ownership as transfer_ownership_record,
)
from app.services.model_usage.simple_recorder import is_model_usage_enabled
from app.services.model_usage.subjects import ensure_user_subject
from app.services.serializers import serialize_family, serialize_member

router = APIRouter(tags=["family"])


@router.get("/api/family", response_model=FamilyDetailOut)
def get_family(auth: tuple = Depends(get_current_auth), db: Session = Depends(get_db)) -> dict:
    _, membership = auth
    recommendations = list(
        db.scalars(
            select(AIRecommendation)
            .where(AIRecommendation.family_id == membership.family_id)
            .order_by(AIRecommendation.created_at.desc())
            .limit(3)
        )
    )
    media_map = build_media_map(get_media_assets_for_entities(db, family_id=membership.family_id, entity_type="family", entity_ids=[membership.family_id]))
    return serialize_family(membership.family, recommendations, media_map)


@router.patch("/api/family", response_model=FamilyDetailOut)
def update_family(
    payload: UpdateFamilyRequest,
    auth: tuple = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Family name is required")
    try:
        lock_family_memberships_for_owner(
            db,
            family_id=membership.family_id,
            actor_user_id=user.id,
        )
    except MemberLifecyclePermissionError as exc:
        _raise_member_lifecycle_http_error(exc)
    family = membership.family
    family.name = name
    family.motto = payload.motto.strip()
    family.location = payload.location.strip()
    if "food_preferences" in payload.model_fields_set and payload.food_preferences is not None:
        family.food_preferences = payload.food_preferences
    if "food_avoidances" in payload.model_fields_set and payload.food_avoidances is not None:
        family.food_avoidances = payload.food_avoidances
    family.updated_by = user.id
    if "image_media_id" in payload.model_fields_set:
        replace_media_assets(
            db,
            family_id=membership.family_id,
            media_ids=[payload.image_media_id] if payload.image_media_id else [],
            entity_type="family",
            entity_id=family.id,
        )
    if payload.pending_image_job_id:
        try:
            attach_image_generation_job_to_entity(
                db,
                family_id=membership.family_id,
                job_id=payload.pending_image_job_id,
                entity_type="family",
                entity_id=family.id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    log_activity(
        db,
        family_id=membership.family_id,
        actor_id=user.id,
        action=ActivityAction.UPDATE,
        entity_type="Family",
        entity_id=family.id,
        summary=f"更新家庭信息 {family.name}",
    )
    commit_session(db)
    db.refresh(family)
    media_map = build_media_map(get_media_assets_for_entities(db, family_id=membership.family_id, entity_type="family", entity_ids=[family.id]))
    return serialize_family(family, [], media_map)


@router.get("/api/members", response_model=list[MemberOut])
def list_members(
    include_removed: bool = Query(default=False),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[dict]:
    _, membership = auth
    stmt = (
        select(Membership)
        .options(selectinload(Membership.user))
        .where(Membership.family_id == membership.family_id)
    )
    if not include_removed:
        stmt = stmt.where(Membership.status != MembershipStatus.REMOVED)
    memberships = list(db.scalars(stmt.order_by(Membership.created_at.asc())))
    user_ids = [item.user_id for item in memberships]
    media_map = build_media_map(get_media_assets_for_entities(db, family_id=membership.family_id, entity_type="user", entity_ids=user_ids))
    return [serialize_member(item.user, item, media_map) for item in memberships]


@router.post("/api/members", response_model=MemberOut, status_code=status.HTTP_201_CREATED)
def create_member(
    payload: CreateMemberRequest,
    auth: tuple = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    if payload.role.name == "OWNER" and payload.role != membership.role:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Members cannot promote to owner")
    # Precompute bcrypt hash outside family Membership row locks.
    password_hash = get_password_hash(payload.password)
    try:
        lock_family_memberships_for_owner(
            db,
            family_id=membership.family_id,
            actor_user_id=user.id,
        )
    except MemberLifecyclePermissionError as exc:
        _raise_member_lifecycle_http_error(exc)
    if get_user_by_username(db, payload.username):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Username already exists")

    member_user = User(
        id=create_id("user"),
        username=payload.username,
        display_name=payload.display_name,
        email=payload.email,
        avatar_seed=payload.display_name,
        is_active=True,
        created_by=user.id,
        updated_by=user.id,
    )
    db.add(member_user)
    db.flush()
    credential = UserCredential(
        id=create_id("credential"),
        user_id=member_user.id,
        password_hash=password_hash,
    )
    member_membership = Membership(
        id=create_id("membership"),
        family_id=membership.family_id,
        user_id=member_user.id,
        role=payload.role,
        status=MembershipStatus.ACTIVE,
        created_by=user.id,
        updated_by=user.id,
    )
    db.add_all([credential, member_membership])
    if is_model_usage_enabled():
        ensure_user_subject(
            db,
            family_id=membership.family_id,
            user_id=member_user.id,
        )
    log_activity(
        db,
        family_id=membership.family_id,
        actor_id=user.id,
        action=ActivityAction.INVITE,
        entity_type="Membership",
        entity_id=member_membership.id,
        summary=f"邀请 {member_user.display_name} 成为{'管理员' if payload.role.value == 'Owner' else '成员'}",
        highlight=ActivityHighlight(
            kind=ActivityHighlightKind.FAMILY,
            summary=f"邀请 {member_user.display_name} 加入家庭",
        ),
    )
    commit_session(db)
    db.refresh(member_user)
    db.refresh(member_membership)
    return serialize_member(member_user, member_membership, {})


@router.patch("/api/members/{member_id}", response_model=MemberOut)
def update_member(
    member_id: str,
    payload: UpdateMemberRequest,
    auth: tuple = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        family_memberships = lock_family_memberships_for_owner(
            db,
            family_id=membership.family_id,
            actor_user_id=user.id,
        )
    except MemberLifecyclePermissionError as exc:
        _raise_member_lifecycle_http_error(exc)
    member_membership = next((item for item in family_memberships if item.user_id == member_id), None)
    if member_membership is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found")
    if member_membership.status == MembershipStatus.REMOVED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "member_removed", "message": "该成员已被移除，无法编辑"},
        )
    member_user = db.scalar(
        select(User)
        .where(User.id == member_membership.user_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if member_user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found")
    display_name = payload.display_name.strip()
    if not display_name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Display name is required")

    member_user.display_name = display_name
    member_user.email = payload.email.strip() if payload.email and payload.email.strip() else None
    member_user.phone = payload.phone.strip() if payload.phone and payload.phone.strip() else None
    member_user.avatar_seed = display_name
    member_user.updated_by = user.id
    if "food_preferences" in payload.model_fields_set and payload.food_preferences is not None:
        member_membership.food_preferences = payload.food_preferences
        member_membership.updated_by = user.id
    if "food_avoidances" in payload.model_fields_set and payload.food_avoidances is not None:
        member_membership.food_avoidances = payload.food_avoidances
        member_membership.updated_by = user.id
    if "avatar_media_id" in payload.model_fields_set:
        replace_media_assets(
            db,
            family_id=membership.family_id,
            media_ids=[payload.avatar_media_id] if payload.avatar_media_id else [],
            entity_type="user",
            entity_id=member_user.id,
        )
    if payload.pending_image_job_id:
        try:
            attach_image_generation_job_to_entity(
                db,
                family_id=membership.family_id,
                job_id=payload.pending_image_job_id,
                entity_type="user",
                entity_id=member_user.id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    log_activity(
        db,
        family_id=membership.family_id,
        actor_id=user.id,
        action=ActivityAction.UPDATE,
        entity_type="User",
        entity_id=member_user.id,
        summary=f"更新成员信息 {member_user.display_name}",
    )
    commit_session(db)
    db.refresh(member_user)
    db.refresh(member_membership)
    media_map = build_media_map(get_media_assets_for_entities(db, family_id=membership.family_id, entity_type="user", entity_ids=[member_user.id]))
    return serialize_member(member_user, member_membership, media_map)


def _raise_member_lifecycle_http_error(exc: Exception) -> None:
    if isinstance(exc, MemberLifecycleNotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if isinstance(exc, MemberLifecyclePermissionError):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if isinstance(exc, MemberLifecycleConflictError):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    raise exc


def _serialize_single_member(db: Session, *, family_id: str, membership: Membership, user: User | None = None) -> dict:
    member_user = user or membership.user
    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type="user",
            entity_ids=[member_user.id],
        )
    )
    return serialize_member(member_user, membership, media_map)


@router.post("/api/members/{member_id}/disable", response_model=MemberOut)
def disable_member(
    member_id: str,
    auth: tuple = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        updated = disable_member_record(
            db,
            family_id=membership.family_id,
            actor_user_id=user.id,
            target_user_id=member_id,
        )
    except (MemberLifecycleNotFoundError, MemberLifecyclePermissionError, MemberLifecycleConflictError) as exc:
        _raise_member_lifecycle_http_error(exc)
    commit_session(db)
    db.refresh(updated)
    return _serialize_single_member(db, family_id=membership.family_id, membership=updated)


@router.post("/api/members/{member_id}/enable", response_model=MemberOut)
def enable_member(
    member_id: str,
    auth: tuple = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        updated = enable_member_record(
            db,
            family_id=membership.family_id,
            actor_user_id=user.id,
            target_user_id=member_id,
        )
    except (MemberLifecycleNotFoundError, MemberLifecyclePermissionError, MemberLifecycleConflictError) as exc:
        _raise_member_lifecycle_http_error(exc)
    commit_session(db)
    db.refresh(updated)
    return _serialize_single_member(db, family_id=membership.family_id, membership=updated)


@router.post("/api/members/{member_id}/remove", response_model=MemberOut)
def remove_member(
    member_id: str,
    auth: tuple = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        updated = remove_member_record(
            db,
            family_id=membership.family_id,
            actor_user_id=user.id,
            target_user_id=member_id,
        )
    except (MemberLifecycleNotFoundError, MemberLifecyclePermissionError, MemberLifecycleConflictError) as exc:
        _raise_member_lifecycle_http_error(exc)
    commit_session(db)
    db.refresh(updated)
    return _serialize_single_member(db, family_id=membership.family_id, membership=updated)


@router.post("/api/members/{member_id}/transfer-ownership", response_model=MemberOut)
def transfer_ownership(
    member_id: str,
    auth: tuple = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        updated = transfer_ownership_record(
            db,
            family_id=membership.family_id,
            actor_user_id=user.id,
            target_user_id=member_id,
        )
    except (MemberLifecycleNotFoundError, MemberLifecyclePermissionError, MemberLifecycleConflictError) as exc:
        _raise_member_lifecycle_http_error(exc)
    commit_session(db)
    db.refresh(updated)
    return _serialize_single_member(db, family_id=membership.family_id, membership=updated)


@router.post("/api/members/{member_id}/reset-password", response_model=ResetMemberPasswordResponse)
def reset_member_password(
    member_id: str,
    payload: ResetMemberPasswordRequest | None = None,
    auth: tuple = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        result = reset_member_password_record(
            db,
            family_id=membership.family_id,
            actor_user_id=user.id,
            target_user_id=member_id,
            new_password=payload.new_password if payload is not None else None,
        )
    except (MemberLifecycleNotFoundError, MemberLifecyclePermissionError, MemberLifecycleConflictError) as exc:
        _raise_member_lifecycle_http_error(exc)
    commit_session(db)
    db.refresh(result.membership)
    db.refresh(result.user)
    return {
        "member": _serialize_single_member(
            db,
            family_id=membership.family_id,
            membership=result.membership,
            user=result.user,
        ),
        "temporary_password": result.temporary_password,
        "must_change_password": result.must_change_password,
    }
