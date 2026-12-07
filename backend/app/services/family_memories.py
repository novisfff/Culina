"""Audience-isolated soft-fact household memory service (Wave 3, Spec §3.5 & §8).

Boundaries:
- NEVER import `app.ai.*` (AST layer-boundary invariant).
- Hard constraints (allergies, chronic dietary avoidances) belong exclusively to
  `Family` / `Membership` structured dietary profiles; this service stores only
  soft facts (appliances, cooking routines, preferences, temporary constraints,
  recipe notes).
- Audience isolation is fail-closed:
  * Public family conversations (`visibility == FAMILY`) or unknown callers ONLY
    receive `scope == 'family'` rows (`subject_user_id IS NULL`).
  * Private conversations (`visibility == PRIVATE` owned by `user_id`) receive
    `scope == 'family'` plus that owner's own `scope == 'member'` rows.
- ActivityLog is written ONLY for shared (`scope == 'family'`) memories so
  private member memories NEVER leak into family-wide activity feeds.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
import hashlib
import re
from typing import Any, Literal

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.enums import ActivityAction, AIConversationVisibility, UserRole
from app.core.utils import create_id, utcnow
from app.models.domain import AIConversation, FamilyMemory, Membership
from app.services.activity import log_activity
from app.services.clock import family_timezone

FAMILY_MEMORY_SCOPES: tuple[str, ...] = ("family", "member")
FAMILY_MEMORY_CATEGORIES: tuple[str, ...] = (
    "preference",
    "appliance",
    "routine",
    "temporary_constraint",
    "recipe_note",
)
FAMILY_MEMORY_STATUSES: tuple[str, ...] = ("active", "superseded", "expired", "deleted")
FAMILY_MEMORY_SOURCE_TYPES: tuple[str, ...] = ("explicit_user", "manual_ui", "reflection")

AudienceScope = Literal["family", "private"]

_HARD_DIETARY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(过敏|过\s*敏|allergy|allergic)", re.IGNORECASE),
        "过敏属于硬性饮食禁忌，请前往「家庭设置 → 家庭/成员资料」的忌口列表维护，不要写入自由文本记忆。",
    ),
    (
        re.compile(r"(蚕豆病|乳糖不耐|麸质不耐|苯丙酮尿|痛风禁忌|严禁食用|绝对不能吃)", re.IGNORECASE),
        "长期医学或硬性饮食禁忌请前往「家庭设置 → 家庭/成员资料」的忌口列表维护，确保首页推荐与 AI 共享同一真相源。",
    ),
    (
        re.compile(r"(长期忌口|永久忌口|一直忌口|忌口清单)", re.IGNORECASE),
        "长期忌口请维护在「家庭设置 → 家庭/成员资料」的忌口字段；家庭记忆仅用于厨具条件、做饭习惯、偏好补充和带期限的临时约束。",
    ),
)

_SLUG_CLEAN_RE = re.compile(r"[^\w\u4e00-\u9fff]+")


class FamilyMemoryError(Exception):
    code: str = "family_memory_error"
    status_code: int = 400

    def __init__(self, message: str, *, code: str | None = None, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code


class FamilyMemoryValidationError(FamilyMemoryError):
    code = "family_memory_invalid"
    status_code = 400


class FamilyMemoryHardConstraintError(FamilyMemoryValidationError):
    code = "family_memory_hard_constraint_disallowed"
    status_code = 400


class FamilyMemoryNotFoundError(FamilyMemoryError):
    code = "family_memory_not_found"
    status_code = 404


class FamilyMemoryPermissionError(FamilyMemoryError):
    code = "family_memory_forbidden"
    status_code = 403


class FamilyMemoryConflictError(FamilyMemoryError):
    code = "family_memory_version_conflict"
    status_code = 409


@dataclass(frozen=True, slots=True)
class ConversationAudience:
    scope: AudienceScope
    subject_user_id: str | None


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def parse_memory_expires_at(
    raw: datetime | date | str | None,
    *,
    now: datetime | None = None,
    allow_past: bool = False,
) -> datetime | None:
    if raw is None:
        return None
    parsed: datetime
    if isinstance(raw, datetime):
        parsed = _as_utc(raw)
    elif isinstance(raw, date):
        local_end = datetime.combine(raw, time(23, 59, 59, 999000), tzinfo=family_timezone())
        parsed = local_end.astimezone(UTC)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if len(text) == 10 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            try:
                day = date.fromisoformat(text)
            except ValueError as exc:
                raise FamilyMemoryValidationError("过期日期格式无效，请使用 YYYY-MM-DD。") from exc
            local_end = datetime.combine(day, time(23, 59, 59, 999000), tzinfo=family_timezone())
            parsed = local_end.astimezone(UTC)
        else:
            normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
            try:
                dt = datetime.fromisoformat(normalized)
            except ValueError as exc:
                raise FamilyMemoryValidationError("过期时间格式无效，请使用 ISO-8601 日期或时间。") from exc
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=family_timezone())
            parsed = dt.astimezone(UTC)
    else:
        raise FamilyMemoryValidationError("过期时间格式不受支持。")

    reference = _as_utc(now or utcnow())
    if not allow_past and parsed <= reference:
        raise FamilyMemoryValidationError("过期时间必须晚于当前时间。")
    return parsed


def is_memory_expired(memory: FamilyMemory, *, now: datetime | None = None) -> bool:
    if memory.status == "expired":
        return True
    if memory.expires_at is None:
        return False
    reference = _as_utc(now or utcnow())
    return _as_utc(memory.expires_at) <= reference


def detect_hard_dietary_constraint_reason(content: str) -> str | None:
    text = str(content or "").strip()
    if not text:
        return None
    for pattern, reason in _HARD_DIETARY_PATTERNS:
        if pattern.search(text):
            return reason
    return None


def derive_memory_normalized_key(category: str, content: str, explicit_key: str | None = None) -> str:
    clean_category = str(category or "").strip().lower()
    if clean_category not in FAMILY_MEMORY_CATEGORIES:
        raise FamilyMemoryValidationError(f"不支持的记忆分类：{category}")
    if explicit_key is not None and str(explicit_key).strip():
        candidate = str(explicit_key).strip().lower()
        candidate = re.sub(r"\s+", "_", candidate)
        for known_category in FAMILY_MEMORY_CATEGORIES:
            known_prefix = f"{known_category}:"
            if candidate.startswith(known_prefix):
                candidate = candidate[len(known_prefix):].lstrip(":")
                break
        if not candidate:
            return derive_memory_normalized_key(clean_category, content, explicit_key=None)
        return f"{clean_category}:{candidate}"[:120]
    cleaned = _SLUG_CLEAN_RE.sub("_", str(content or "").strip().lower()).strip("_")
    digest = hashlib.sha256(f"{clean_category}\0{content.strip().lower()}".encode("utf-8")).hexdigest()[:10]
    prefix = f"{clean_category}:"
    if not cleaned:
        return f"{prefix}note_{digest}"
    max_body = 120 - len(prefix) - len(digest) - 1
    body = cleaned[:max_body].rstrip("_")
    return f"{prefix}{body}_{digest}" if body else f"{prefix}note_{digest}"


def resolve_conversation_audience(
    db: Session,
    *,
    family_id: str,
    conversation_id: str | None,
    user_id: str | None,
) -> ConversationAudience:
    """Resolve safe read audience for an AI conversation (fail-closed to 'family').

    Spec §8.2 invariant:
    - Public family conversations (`FAMILY`) MUST NEVER receive any member's
      private (`scope='member'`) memories — not even the current asker's!
    - Only a `PRIVATE` conversation owned by `user_id` receives `scope='private'`
      with `subject_user_id=owner_user_id`.
    """
    if not conversation_id or not user_id:
        return ConversationAudience(scope="family", subject_user_id=None)
    conversation = db.scalar(
        select(AIConversation).where(
            AIConversation.family_id == family_id,
            AIConversation.id == conversation_id,
        )
    )
    if (
        conversation is not None
        and conversation.visibility == AIConversationVisibility.PRIVATE
        and conversation.owner_user_id is not None
        and conversation.owner_user_id == user_id
    ):
        return ConversationAudience(scope="private", subject_user_id=str(conversation.owner_user_id))
    return ConversationAudience(scope="family", subject_user_id=None)


def serialize_family_memory(
    memory: FamilyMemory,
    *,
    actor_user_id: str | None = None,
    is_owner: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    expired = is_memory_expired(memory, now=now)
    can_manage = False
    if actor_user_id:
        if memory.scope == "member":
            can_manage = memory.subject_user_id == actor_user_id
        else:
            can_manage = True
    can_convert_to_member = bool(
        actor_user_id
        and memory.scope == "family"
        and (is_owner or memory.created_by == actor_user_id)
    )
    return {
        "id": memory.id,
        "family_id": memory.family_id,
        "scope": memory.scope,
        "subject_user_id": memory.subject_user_id,
        "category": memory.category,
        "normalized_key": memory.normalized_key,
        "content": memory.content,
        "confidence": float(memory.confidence),
        "source_type": memory.source_type,
        "source_conversation_id": memory.source_conversation_id,
        "source_visibility": memory.source_visibility,
        "status": "expired" if (memory.status == "active" and expired) else memory.status,
        "is_expired": expired,
        "expires_at": _as_utc(memory.expires_at).isoformat() if memory.expires_at is not None else None,
        "row_version": int(memory.row_version or 1),
        "created_at": _as_utc(memory.created_at).isoformat(),
        "updated_at": _as_utc(memory.updated_at).isoformat(),
        "created_by": memory.created_by,
        "updated_by": memory.updated_by,
        "can_edit": can_manage,
        "can_delete": can_manage,
        "can_convert_to_member": can_convert_to_member,
    }


def compact_memory_for_ai(memory: FamilyMemory) -> dict[str, Any]:
    return {
        "id": memory.id,
        "scope": memory.scope,
        "category": memory.category,
        "normalizedKey": memory.normalized_key,
        "content": memory.content,
        "expiresAt": _as_utc(memory.expires_at).isoformat() if memory.expires_at is not None else None,
        "rowVersion": int(memory.row_version or 1),
    }


def _validate_scope(scope: str) -> str:
    value = str(scope or "").strip().lower()
    if value not in FAMILY_MEMORY_SCOPES:
        raise FamilyMemoryValidationError(f"无效的可见范围：{scope}，仅支持 family 或 member。")
    return value


def _validate_category(category: str) -> str:
    value = str(category or "").strip().lower()
    if value not in FAMILY_MEMORY_CATEGORIES:
        raise FamilyMemoryValidationError(f"无效的记忆分类：{category}。")
    return value


def _validate_content(content: str, *, enforce_hard_constraint_guard: bool) -> str:
    value = str(content or "").strip()
    if not value:
        raise FamilyMemoryValidationError("记忆内容不能为空。")
    if len(value) > 500:
        raise FamilyMemoryValidationError("记忆内容不能超过 500 个字符。")
    if enforce_hard_constraint_guard:
        reason = detect_hard_dietary_constraint_reason(value)
        if reason is not None:
            raise FamilyMemoryHardConstraintError(reason)
    return value


def _summary_preview(content: str, limit: int = 40) -> str:
    compact = " ".join(content.split())
    return compact if len(compact) <= limit else f"{compact[: limit - 1]}…"


class HouseholdMemoryService:
    """Audience-isolated soft-fact household memory operations."""

    @classmethod
    def list_effective_memories_for_audience(
        cls,
        db: Session,
        *,
        family_id: str,
        audience_scope: AudienceScope,
        subject_user_id: str | None = None,
        category: str | None = None,
        now: datetime | None = None,
        limit: int = 30,
    ) -> list[FamilyMemory]:
        reference = _as_utc(now or utcnow())
        if audience_scope == "private" and subject_user_id:
            scope_clause = or_(
                and_(FamilyMemory.scope == "family", FamilyMemory.subject_user_id.is_(None)),
                and_(FamilyMemory.scope == "member", FamilyMemory.subject_user_id == subject_user_id),
            )
        else:
            # Fail-closed: public family audience ONLY reads family-shared rows.
            scope_clause = and_(FamilyMemory.scope == "family", FamilyMemory.subject_user_id.is_(None))

        stmt = select(FamilyMemory).where(
            FamilyMemory.family_id == family_id,
            FamilyMemory.status == "active",
            scope_clause,
        )
        if category is not None and str(category).strip():
            stmt = stmt.where(FamilyMemory.category == _validate_category(category))
        stmt = stmt.order_by(
            FamilyMemory.scope.asc(),
            FamilyMemory.category.asc(),
            FamilyMemory.updated_at.desc(),
            FamilyMemory.id.asc(),
        )
        rows = list(db.scalars(stmt))
        active_rows = [row for row in rows if not is_memory_expired(row, now=reference)]
        return active_rows[: max(1, min(int(limit), 100))]

    @classmethod
    def list_manageable_memories(
        cls,
        db: Session,
        *,
        family_id: str,
        user_id: str,
        include_expired: bool = False,
        scope: str | None = None,
        category: str | None = None,
        now: datetime | None = None,
    ) -> list[FamilyMemory]:
        """Return family-shared memories + ONLY the caller's own private memories."""
        reference = _as_utc(now or utcnow())
        if scope is not None and str(scope).strip():
            clean_scope = _validate_scope(scope)
            if clean_scope == "family":
                scope_clause = and_(FamilyMemory.scope == "family", FamilyMemory.subject_user_id.is_(None))
            else:
                scope_clause = and_(FamilyMemory.scope == "member", FamilyMemory.subject_user_id == user_id)
        else:
            scope_clause = or_(
                and_(FamilyMemory.scope == "family", FamilyMemory.subject_user_id.is_(None)),
                and_(FamilyMemory.scope == "member", FamilyMemory.subject_user_id == user_id),
            )

        statuses = ("active", "expired") if include_expired else ("active",)
        stmt = select(FamilyMemory).where(
            FamilyMemory.family_id == family_id,
            FamilyMemory.status.in_(statuses),
            scope_clause,
        )
        if category is not None and str(category).strip():
            stmt = stmt.where(FamilyMemory.category == _validate_category(category))
        stmt = stmt.order_by(
            FamilyMemory.scope.asc(),
            FamilyMemory.updated_at.desc(),
            FamilyMemory.id.asc(),
        )
        rows = list(db.scalars(stmt))
        if include_expired:
            return rows
        return [row for row in rows if not is_memory_expired(row, now=reference)]

    @classmethod
    def create_memory(
        cls,
        db: Session,
        *,
        family_id: str,
        actor_user_id: str,
        scope: str,
        category: str,
        content: str,
        normalized_key: str | None = None,
        expires_at: datetime | date | str | None = None,
        source_type: str = "manual_ui",
        source_conversation_id: str | None = None,
        source_visibility: str | None = None,
        confidence: float = 1.0,
        enforce_hard_constraint_guard: bool = False,
        superseded_out: list[FamilyMemory] | None = None,
    ) -> FamilyMemory:
        clean_scope = _validate_scope(scope)
        clean_category = _validate_category(category)
        clean_content = _validate_content(
            content,
            enforce_hard_constraint_guard=enforce_hard_constraint_guard,
        )
        clean_source = str(source_type or "manual_ui").strip().lower()
        if clean_source not in FAMILY_MEMORY_SOURCE_TYPES:
            raise FamilyMemoryValidationError(f"无效的记忆来源：{source_type}")
        parsed_expires = parse_memory_expires_at(expires_at)
        resolved_key = derive_memory_normalized_key(clean_category, clean_content, explicit_key=normalized_key)
        subject_user_id = actor_user_id if clean_scope == "member" else None
        now = utcnow()

        # Supersede any prior active memory with the exact same (family, scope, subject, normalized_key).
        existing_stmt = (
            select(FamilyMemory)
            .where(
                FamilyMemory.family_id == family_id,
                FamilyMemory.scope == clean_scope,
                FamilyMemory.normalized_key == resolved_key,
                FamilyMemory.status == "active",
                (
                    FamilyMemory.subject_user_id.is_(None)
                    if subject_user_id is None
                    else FamilyMemory.subject_user_id == subject_user_id
                ),
            )
            .order_by(FamilyMemory.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        for prior in db.scalars(existing_stmt):
            prior.status = "superseded"
            prior.row_version = int(prior.row_version or 1) + 1
            prior.updated_at = now
            prior.updated_by = actor_user_id
            if superseded_out is not None:
                superseded_out.append(prior)

        clean_visibility = (
            str(source_visibility).strip().lower()
            if source_visibility is not None and str(source_visibility).strip()
            else None
        )
        memory = FamilyMemory(
            id=create_id("family_memory"),
            family_id=family_id,
            scope=clean_scope,
            subject_user_id=subject_user_id,
            category=clean_category,
            normalized_key=resolved_key,
            content=clean_content,
            confidence=max(0.0, min(1.0, float(confidence))),
            source_type=clean_source,
            source_conversation_id=source_conversation_id or None,
            source_visibility=clean_visibility,
            status="active",
            expires_at=parsed_expires,
            row_version=1,
            created_at=now,
            updated_at=now,
            created_by=actor_user_id,
            updated_by=actor_user_id,
        )
        db.add(memory)
        db.flush()

        # Privacy invariant: NEVER write private (`scope='member'`) memory content to family-wide ActivityLog!
        if clean_scope == "family":
            log_activity(
                db,
                family_id=family_id,
                actor_id=actor_user_id,
                action=ActivityAction.CREATE,
                entity_type="family_memory",
                entity_id=memory.id,
                summary=f"添加了家庭共享记忆「{_summary_preview(clean_content)}」",
            )
        return memory

    @classmethod
    def update_memory(
        cls,
        db: Session,
        *,
        family_id: str,
        memory_id: str,
        actor_user_id: str,
        actor_role: UserRole | str = UserRole.MEMBER,
        scope: str | None = None,
        category: str | None = None,
        content: str | None = None,
        normalized_key: str | None = None,
        expires_at: datetime | date | str | None = None,
        clear_expires_at: bool = False,
        expected_row_version: int | None = None,
        enforce_hard_constraint_guard: bool = False,
    ) -> FamilyMemory:
        memory = db.scalar(
            select(FamilyMemory)
            .where(
                FamilyMemory.family_id == family_id,
                FamilyMemory.id == memory_id,
                FamilyMemory.status.in_(("active", "expired")),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if memory is None:
            raise FamilyMemoryNotFoundError("未找到对应的记忆条目。")

        is_owner = actor_role == UserRole.OWNER or str(actor_role) == UserRole.OWNER.value
        if memory.scope == "member" and memory.subject_user_id != actor_user_id:
            # Never disclose existence of another member's private memory.
            raise FamilyMemoryNotFoundError("未找到对应的记忆条目。")

        if expected_row_version is not None and int(memory.row_version or 1) != int(expected_row_version):
            raise FamilyMemoryConflictError("这条记忆已被其他操作更新，请刷新后重试。")

        previous_scope = memory.scope
        next_scope = _validate_scope(scope) if scope is not None else memory.scope
        if previous_scope == "family" and next_scope == "member":
            if not (is_owner or memory.created_by == actor_user_id):
                raise FamilyMemoryPermissionError("仅创建者或家庭主理人可以将家庭共享记忆转为个人私有。")
            memory.subject_user_id = actor_user_id
        elif previous_scope == "member" and next_scope == "family":
            memory.subject_user_id = None
        memory.scope = next_scope

        next_category = _validate_category(category) if category is not None else memory.category
        next_content = (
            _validate_content(content, enforce_hard_constraint_guard=enforce_hard_constraint_guard)
            if content is not None
            else memory.content
        )
        memory.category = next_category
        memory.content = next_content
        if normalized_key is not None:
            memory.normalized_key = derive_memory_normalized_key(next_category, next_content, explicit_key=normalized_key)
        elif category is not None and not memory.normalized_key.startswith(f"{next_category}:"):
            memory.normalized_key = derive_memory_normalized_key(next_category, next_content)

        if clear_expires_at:
            memory.expires_at = None
            if memory.status == "expired":
                memory.status = "active"
        elif expires_at is not None:
            memory.expires_at = parse_memory_expires_at(expires_at)
            if memory.status == "expired":
                memory.status = "active"

        memory.row_version = int(memory.row_version or 1) + 1
        memory.updated_at = utcnow()
        memory.updated_by = actor_user_id
        db.flush()

        # Privacy invariant: only log activity when the resulting memory is family-shared,
        # or when a previously family-shared memory was removed from shared visibility (without leaking new private text).
        if next_scope == "family":
            log_activity(
                db,
                family_id=family_id,
                actor_id=actor_user_id,
                action=ActivityAction.UPDATE,
                entity_type="family_memory",
                entity_id=memory.id,
                summary=f"更新了家庭共享记忆「{_summary_preview(next_content)}」",
            )
        elif previous_scope == "family" and next_scope == "member":
            log_activity(
                db,
                family_id=family_id,
                actor_id=actor_user_id,
                action=ActivityAction.UPDATE,
                entity_type="family_memory",
                entity_id=memory.id,
                summary="将一条家庭共享记忆转为仅自己可见",
            )
        return memory

    @classmethod
    def delete_memory(
        cls,
        db: Session,
        *,
        family_id: str,
        memory_id: str,
        actor_user_id: str,
        expected_row_version: int | None = None,
    ) -> FamilyMemory:
        memory = db.scalar(
            select(FamilyMemory)
            .where(
                FamilyMemory.family_id == family_id,
                FamilyMemory.id == memory_id,
                FamilyMemory.status.in_(("active", "expired")),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if memory is None:
            raise FamilyMemoryNotFoundError("未找到对应的记忆条目。")
        if memory.scope == "member" and memory.subject_user_id != actor_user_id:
            raise FamilyMemoryNotFoundError("未找到对应的记忆条目。")
        if expected_row_version is not None and int(memory.row_version or 1) != int(expected_row_version):
            raise FamilyMemoryConflictError("这条记忆已被其他操作更新，请刷新后重试。")

        was_family = memory.scope == "family"
        deleted_preview = _summary_preview(memory.content)
        memory.status = "deleted"
        memory.row_version = int(memory.row_version or 1) + 1
        memory.updated_at = utcnow()
        memory.updated_by = actor_user_id
        db.flush()

        if was_family:
            log_activity(
                db,
                family_id=family_id,
                actor_id=actor_user_id,
                action=ActivityAction.DELETE,
                entity_type="family_memory",
                entity_id=memory.id,
                summary=f"删除了家庭共享记忆「{deleted_preview}」",
            )
        return memory
