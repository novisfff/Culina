"""Commit handler & normalization for explicit `family_memory` AI drafts (Wave 3, Spec §8).

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import AIConversationVisibility, MembershipStatus, UserRole
from app.models.domain import AIConversation, FamilyMemory, Membership
from app.services.ai_auto_execution.policy_types import DraftExecutionReceipt
from app.services.ai_contracts.drafts import validate_draft_envelope
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.family_memories import (
    FamilyMemoryConflictError,
    FamilyMemoryError,
    HouseholdMemoryService,
    derive_memory_normalized_key,
    detect_hard_dietary_constraint_reason,
    parse_memory_expires_at,
    resolve_conversation_audience,
    serialize_family_memory,
)


def normalize_family_memory_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    conversation_id: str,
    payload: dict[str, Any],
    phase: str = "proposal",
) -> dict[str, Any]:
    validated = validate_draft_envelope("family_memory", payload)
    action = str(validated.get("action") or "create").strip().lower()
    audience = resolve_conversation_audience(
        db,
        family_id=family_id,
        conversation_id=conversation_id,
        user_id=user_id,
    )
    scope = str(validated.get("scope") or ("member" if audience.scope == "private" else "family")).strip().lower()
    category = str(validated.get("category") or "preference").strip().lower()
    content_raw = validated.get("content")
    content = str(content_raw).strip() if isinstance(content_raw, str) else ""
    expires_raw = validated.get("expiresAt")
    clear_expires = bool(validated.get("clearExpiresAt"))

    if action == "create":
        if not content:
            raise ValueError("创建家庭记忆草稿需要填写具体内容。")
        hard_reason = detect_hard_dietary_constraint_reason(content)
        if hard_reason is not None:
            raise ValueError(hard_reason)
        parsed_expires = parse_memory_expires_at(expires_raw) if expires_raw else None
        result: dict[str, Any] = {
            "draftType": "family_memory",
            "schemaVersion": "family_memory.v1",
            "action": "create",
            "scope": scope,
            "category": category,
            "content": content,
        }
        if validated.get("normalizedKey"):
            result["normalizedKey"] = derive_memory_normalized_key(
                category,
                content,
                explicit_key=validated.get("normalizedKey"),
            )
        if parsed_expires is not None:
            result["expiresAt"] = parsed_expires.isoformat()
        return result

    target_id = str(validated.get("targetId") or "").strip()
    if not target_id:
        raise ValueError(f"{action} 家庭记忆草稿缺少 targetId。")
    target = db.scalar(
        select(FamilyMemory).where(
            FamilyMemory.family_id == family_id,
            FamilyMemory.id == target_id,
            FamilyMemory.status.in_(("active", "expired")),
        )
    )
    if target is None or (target.scope == "member" and target.subject_user_id != user_id):
        raise ValueError("未找到可操作的记忆条目。")
    # Fail-closed in BOTH proposal and approval phases: a public family
    # conversation MUST NEVER read, modify, or echo a member's private memory
    # (even if the conversation visibility was later changed from private to family).
    if audience.scope == "family" and target.scope == "member":
        raise ValueError("公开家庭会话中不能操作成员私有记忆。")

    expected_rv = validated.get("expectedRowVersion")
    resolved_rv = int(expected_rv) if expected_rv is not None else int(target.row_version or 1)

    if action == "delete":
        return {
            "draftType": "family_memory",
            "schemaVersion": "family_memory.v1",
            "action": "delete",
            "scope": target.scope,
            "category": target.category,
            "content": target.content,
            "targetId": target.id,
            "expectedRowVersion": resolved_rv,
        }

    effective_content = content or target.content
    hard_reason = detect_hard_dietary_constraint_reason(effective_content)
    if hard_reason is not None:
        raise ValueError(hard_reason)
    parsed_expires = None
    if not clear_expires and expires_raw:
        parsed_expires = parse_memory_expires_at(expires_raw)
    result: dict[str, Any] = {
        "draftType": "family_memory",
        "schemaVersion": "family_memory.v1",
        "action": "update",
        "scope": scope,
        "category": category,
        "content": effective_content,
        "targetId": target.id,
        "expectedRowVersion": resolved_rv,
    }
    if validated.get("normalizedKey"):
        result["normalizedKey"] = derive_memory_normalized_key(
            category,
            effective_content,
            explicit_key=validated.get("normalizedKey"),
        )
    if clear_expires:
        result["clearExpiresAt"] = True
    elif parsed_expires is not None:
        result["expiresAt"] = parsed_expires.isoformat()
    return result


def execute_family_memory_draft_receipt(context: DraftExecuteContext) -> DraftExecutionReceipt:
    payload = dict(context.payload or {})
    action = str(payload.get("action") or "create").strip().lower()

    membership = context.db.scalar(
        select(Membership).where(
            Membership.family_id == context.family_id,
            Membership.user_id == context.user_id,
            Membership.status == MembershipStatus.ACTIVE,
        )
    )
    actor_role = membership.role if membership is not None else UserRole.MEMBER
    is_owner = actor_role == UserRole.OWNER

    conv: AIConversation | None = None
    source_visibility: str | None = None
    if context.conversation_id:
        conv = context.db.scalar(
            select(AIConversation).where(
                AIConversation.family_id == context.family_id,
                AIConversation.id == context.conversation_id,
            )
        )
        if conv is not None and conv.visibility is not None:
            source_visibility = (
                conv.visibility.value if hasattr(conv.visibility, "value") else str(conv.visibility)
            )

    if action in ("update", "delete") and conv is not None and conv.visibility == AIConversationVisibility.FAMILY:
        target_id = str(payload.get("targetId") or "").strip()
        if target_id:
            target_row = context.db.scalar(
                select(FamilyMemory).where(
                    FamilyMemory.family_id == context.family_id,
                    FamilyMemory.id == target_id,
                )
            )
            if target_row is not None and target_row.scope == "member":
                raise ValueError("公开家庭会话中不能操作成员私有记忆。")

    try:
        if action == "create":
            superseded_rows: list[FamilyMemory] = []
            memory = HouseholdMemoryService.create_memory(
                context.db,
                family_id=context.family_id,
                actor_user_id=context.user_id,
                scope=str(payload.get("scope") or "member"),
                category=str(payload.get("category") or "preference"),
                content=str(payload.get("content") or ""),
                normalized_key=payload.get("normalizedKey"),
                expires_at=payload.get("expiresAt"),
                source_type="explicit_user",
                source_conversation_id=conv.id if conv is not None else None,
                source_visibility=source_visibility,
                enforce_hard_constraint_guard=True,
                superseded_out=superseded_rows,
            )
            serialized = serialize_family_memory(memory, actor_user_id=context.user_id, is_owner=is_owner)
            return DraftExecutionReceipt(
                business_entity=serialized,
                entity_ids=(memory.id,),
                cache_scopes=("family_memories", "ai_conversation"),
                revert_adapter_key="family_memory.v1",
                revert_context={
                    "schema_version": 1,
                    "action": "create",
                    "memory_id": memory.id,
                    "scope": memory.scope,
                    "subject_user_id": memory.subject_user_id,
                    "after_row_version": int(memory.row_version or 1),
                    "superseded": [
                        {
                            "id": row.id,
                            "after_row_version": int(row.row_version or 1),
                        }
                        for row in sorted(superseded_rows, key=lambda item: item.id)
                    ],
                },
            )
        if action == "update":
            target_id = str(payload.get("targetId") or "")
            existing = context.db.scalar(
                select(FamilyMemory)
                .where(
                    FamilyMemory.family_id == context.family_id,
                    FamilyMemory.id == target_id,
                    FamilyMemory.status.in_(("active", "expired")),
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            before_snapshot = (
                {
                    "scope": existing.scope,
                    "subject_user_id": existing.subject_user_id,
                    "category": existing.category,
                    "normalized_key": existing.normalized_key,
                    "content": existing.content,
                    "expires_at": (
                        existing.expires_at.isoformat() if existing.expires_at is not None else None
                    ),
                    "status": existing.status,
                }
                if existing is not None
                and (existing.scope != "member" or existing.subject_user_id == context.user_id)
                else None
            )
            memory = HouseholdMemoryService.update_memory(
                context.db,
                family_id=context.family_id,
                memory_id=target_id,
                actor_user_id=context.user_id,
                actor_role=actor_role,
                scope=payload.get("scope"),
                category=payload.get("category"),
                content=payload.get("content"),
                normalized_key=payload.get("normalizedKey"),
                expires_at=payload.get("expiresAt"),
                clear_expires_at=bool(payload.get("clearExpiresAt")),
                expected_row_version=payload.get("expectedRowVersion"),
                enforce_hard_constraint_guard=True,
            )
            serialized = serialize_family_memory(memory, actor_user_id=context.user_id, is_owner=is_owner)
            revert_context = (
                {
                    "schema_version": 1,
                    "action": "update",
                    "memory_id": memory.id,
                    "before": before_snapshot,
                    "after_scope": memory.scope,
                    "after_subject_user_id": memory.subject_user_id,
                    "after_row_version": int(memory.row_version or 1),
                }
                if before_snapshot is not None
                else None
            )
            return DraftExecutionReceipt(
                business_entity=serialized,
                entity_ids=(memory.id,),
                cache_scopes=("family_memories", "ai_conversation"),
                revert_adapter_key="family_memory.v1" if revert_context is not None else None,
                revert_context=revert_context,
            )
        if action == "delete":
            target_id = str(payload.get("targetId") or "")
            existing = context.db.scalar(
                select(FamilyMemory)
                .where(
                    FamilyMemory.family_id == context.family_id,
                    FamilyMemory.id == target_id,
                    FamilyMemory.status.in_(("active", "expired")),
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            before_status = (
                existing.status
                if existing is not None
                and (existing.scope != "member" or existing.subject_user_id == context.user_id)
                else None
            )
            memory = HouseholdMemoryService.delete_memory(
                context.db,
                family_id=context.family_id,
                memory_id=target_id,
                actor_user_id=context.user_id,
                expected_row_version=payload.get("expectedRowVersion"),
            )
            revert_context = (
                {
                    "schema_version": 1,
                    "action": "delete",
                    "memory_id": memory.id,
                    "scope": memory.scope,
                    "subject_user_id": memory.subject_user_id,
                    "before_status": before_status,
                    "after_row_version": int(memory.row_version or 1),
                }
                if before_status in {"active", "expired"}
                else None
            )
            return DraftExecutionReceipt(
                business_entity={
                    "id": memory.id,
                    "deleted": True,
                    "scope": memory.scope,
                    "category": memory.category,
                },
                entity_ids=(memory.id,),
                cache_scopes=("family_memories", "ai_conversation"),
                revert_adapter_key="family_memory.v1" if revert_context is not None else None,
                revert_context=revert_context,
            )
        raise ValueError(f"不支持的家庭记忆操作：{action}")
    except FamilyMemoryConflictError as exc:
        raise AIConflictError(exc.message) from exc
    except FamilyMemoryError as exc:
        raise ValueError(exc.message) from exc
