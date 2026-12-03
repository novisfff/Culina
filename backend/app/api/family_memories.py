from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.deps import get_current_auth
from app.core.enums import UserRole
from app.db.session import get_db
from app.db.transactions import commit_session
from app.schemas.family_memories import (
    FamilyMemoryCategory,
    FamilyMemoryCreateRequest,
    FamilyMemoryDeleteResponse,
    FamilyMemoryListResponse,
    FamilyMemoryOut,
    FamilyMemoryScope,
    FamilyMemoryUpdateRequest,
)
from app.services.family_memories import (
    FamilyMemoryError,
    HouseholdMemoryService,
    serialize_family_memory,
)

router = APIRouter(tags=["family_memories"])


def _raise_memory_http_error(exc: FamilyMemoryError) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    ) from exc


@router.get("/api/family/memories", response_model=FamilyMemoryListResponse)
def list_family_memories(
    include_expired: bool = Query(default=False),
    scope: FamilyMemoryScope | None = Query(default=None),
    category: FamilyMemoryCategory | None = Query(default=None),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    is_owner = membership.role == UserRole.OWNER
    try:
        rows = HouseholdMemoryService.list_manageable_memories(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            include_expired=include_expired,
            scope=scope,
            category=category,
        )
    except FamilyMemoryError as exc:
        _raise_memory_http_error(exc)
    serialized = [
        serialize_family_memory(row, actor_user_id=user.id, is_owner=is_owner)
        for row in rows
    ]
    return {"items": serialized, "total": len(serialized)}


@router.post("/api/family/memories", response_model=FamilyMemoryOut, status_code=status.HTTP_201_CREATED)
def create_family_memory(
    payload: FamilyMemoryCreateRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    is_owner = membership.role == UserRole.OWNER
    try:
        memory = HouseholdMemoryService.create_memory(
            db,
            family_id=membership.family_id,
            actor_user_id=user.id,
            scope=payload.scope,
            category=payload.category,
            content=payload.content,
            normalized_key=payload.normalized_key,
            expires_at=payload.expires_at,
            source_type="manual_ui",
            enforce_hard_constraint_guard=True,
        )
    except FamilyMemoryError as exc:
        _raise_memory_http_error(exc)
    commit_session(db)
    db.refresh(memory)
    return serialize_family_memory(memory, actor_user_id=user.id, is_owner=is_owner)


@router.patch("/api/family/memories/{memory_id}", response_model=FamilyMemoryOut)
def update_family_memory(
    memory_id: str,
    payload: FamilyMemoryUpdateRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    is_owner = membership.role == UserRole.OWNER
    try:
        memory = HouseholdMemoryService.update_memory(
            db,
            family_id=membership.family_id,
            memory_id=memory_id,
            actor_user_id=user.id,
            actor_role=membership.role,
            scope=payload.scope,
            category=payload.category,
            content=payload.content,
            normalized_key=payload.normalized_key,
            expires_at=payload.expires_at,
            clear_expires_at=payload.clear_expires_at,
            expected_row_version=payload.expected_row_version,
            enforce_hard_constraint_guard=True,
        )
    except FamilyMemoryError as exc:
        _raise_memory_http_error(exc)
    commit_session(db)
    db.refresh(memory)
    return serialize_family_memory(memory, actor_user_id=user.id, is_owner=is_owner)


@router.delete("/api/family/memories/{memory_id}", response_model=FamilyMemoryDeleteResponse)
def delete_family_memory(
    memory_id: str,
    expected_row_version: int | None = Query(default=None, ge=1),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    try:
        memory = HouseholdMemoryService.delete_memory(
            db,
            family_id=membership.family_id,
            memory_id=memory_id,
            actor_user_id=user.id,
            expected_row_version=expected_row_version,
        )
    except FamilyMemoryError as exc:
        _raise_memory_http_error(exc)
    commit_session(db)
    return {"deleted": True, "id": memory.id}
