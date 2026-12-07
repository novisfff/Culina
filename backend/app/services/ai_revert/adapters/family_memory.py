from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.core.enums import ActivityAction
from app.models.domain import FamilyMemory
from app.services.activity import log_activity
from app.services.ai_revert.errors import (
    AIRevertAdapterVersionUnsupported,
    AIRevertTargetChanged,
    ai_revert_error,
)
from app.services.ai_revert.types import AIRevertContext, AIRevertResult
from app.services.family_memories import (
    FAMILY_MEMORY_CATEGORIES,
    FAMILY_MEMORY_SCOPES,
    _summary_preview,
)
from app.services.inventory_operation_locking import probe_committed_mysql_ids

_PRIVATE_MEMORY_LABEL = "个人记忆"
_BEFORE_FIELDS = {
    "scope",
    "subject_user_id",
    "category",
    "normalized_key",
    "content",
    "expires_at",
    "status",
}


def _parse_iso_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise AIRevertAdapterVersionUnsupported()
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise AIRevertAdapterVersionUnsupported() from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def private_memory_subject_ids(context: object) -> tuple[bool, set[str]]:
    if not isinstance(context, dict):
        return False, set()
    involves_private = False
    subjects: set[str] = set()
    if context.get("scope") == "member":
        involves_private = True
        subject = context.get("subject_user_id")
        if isinstance(subject, str) and subject.strip():
            subjects.add(subject.strip())
    if context.get("after_scope") == "member":
        involves_private = True
        subject = context.get("after_subject_user_id")
        if isinstance(subject, str) and subject.strip():
            subjects.add(subject.strip())
    before = context.get("before")
    if isinstance(before, dict) and before.get("scope") == "member":
        involves_private = True
        subject = before.get("subject_user_id")
        if isinstance(subject, str) and subject.strip():
            subjects.add(subject.strip())
    return involves_private, subjects


def _require_private_subject_match(
    *,
    scope: str | None,
    subject_user_id: str | None,
    actor_user_id: str,
) -> None:
    if scope == "member" and subject_user_id != actor_user_id:
        raise ai_revert_error("revert_forbidden")


def _has_conflicting_active_key(
    context: AIRevertContext,
    *,
    scope: str,
    subject_user_id: str | None,
    normalized_key: str,
    exclude_ids: set[str],
) -> bool:
    id_stmt = select(FamilyMemory.id).where(
        FamilyMemory.family_id == context.family_id,
        FamilyMemory.scope == scope,
        FamilyMemory.normalized_key == normalized_key,
        FamilyMemory.status == "active",
        (
            FamilyMemory.subject_user_id.is_(None)
            if subject_user_id is None
            else FamilyMemory.subject_user_id == subject_user_id
        ),
    )
    if exclude_ids:
        id_stmt = id_stmt.where(FamilyMemory.id.notin_(sorted(exclude_ids)))

    probed_ok, probed_ids = probe_committed_mysql_ids(context.db, id_stmt)
    if probed_ok:
        candidate_ids = sorted(
            {
                *(str(row_id) for row_id in context.db.scalars(id_stmt)),
                *probed_ids,
            }
        )
        if not candidate_ids:
            return False
        current_rows = list(
            context.db.scalars(
                select(FamilyMemory)
                .where(
                    FamilyMemory.family_id == context.family_id,
                    FamilyMemory.id.in_(candidate_ids),
                )
                .order_by(FamilyMemory.id.asc())
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
        )
        return any(
            row.status == "active"
            and row.scope == scope
            and row.subject_user_id == subject_user_id
            and row.normalized_key == normalized_key
            and row.id not in exclude_ids
            for row in current_rows
        )

    return (
        context.db.scalar(
            id_stmt.with_for_update(read=True).execution_options(populate_existing=True)
        )
        is not None
    )


class FamilyMemoryRevertAdapter:
    """1-hour revert adapter for manually-confirmed `family_memory` operations.

    Privacy invariants:
    - `family_memory` is NEVER auto-executed (remains manual confirmation only).
    - Any operation touching a `scope == 'member'` memory may ONLY be reverted by
      its own `subject_user_id` (even family Owners receive 403 `revert_forbidden`).
    - Private memory content is NEVER returned in public revert labels or written
      into family-wide `ActivityLog`.
    """

    key = "family_memory.v1"
    schema_version = 1

    def revert(self, context: AIRevertContext) -> AIRevertResult:
        payload = context.operation.revert_context_json
        if (
            not isinstance(payload, dict)
            or type(payload.get("schema_version")) is not int
            or payload["schema_version"] != self.schema_version
        ):
            raise AIRevertAdapterVersionUnsupported()

        action = payload.get("action")
        if action == "create":
            return self._revert_create(context, payload)
        if action == "update":
            return self._revert_update(context, payload)
        if action == "delete":
            return self._revert_delete(context, payload)
        raise AIRevertAdapterVersionUnsupported()

    def _revert_create(
        self,
        context: AIRevertContext,
        payload: dict[str, Any],
    ) -> AIRevertResult:
        expected_keys = {
            "schema_version",
            "action",
            "memory_id",
            "scope",
            "subject_user_id",
            "after_row_version",
            "superseded",
        }
        memory_id = payload.get("memory_id")
        scope = payload.get("scope")
        subject_user_id = payload.get("subject_user_id")
        after_row_version = payload.get("after_row_version")
        superseded = payload.get("superseded")
        if (
            set(payload) != expected_keys
            or not isinstance(memory_id, str)
            or not memory_id
            or scope not in FAMILY_MEMORY_SCOPES
            or (scope == "member" and (not isinstance(subject_user_id, str) or not subject_user_id))
            or (scope == "family" and subject_user_id is not None)
            or type(after_row_version) is not int
            or not isinstance(superseded, list)
        ):
            raise AIRevertAdapterVersionUnsupported()

        _require_private_subject_match(
            scope=scope,
            subject_user_id=subject_user_id,
            actor_user_id=context.actor_user_id,
        )

        superseded_versions: dict[str, int] = {}
        for item in superseded:
            if (
                not isinstance(item, dict)
                or set(item) != {"id", "after_row_version"}
                or not isinstance(item.get("id"), str)
                or not item["id"]
                or type(item.get("after_row_version")) is not int
                or item["id"] == memory_id
                or item["id"] in superseded_versions
            ):
                raise AIRevertAdapterVersionUnsupported()
            superseded_versions[item["id"]] = item["after_row_version"]

        lock_ids = sorted({memory_id, *superseded_versions.keys()})
        rows = list(
            context.db.scalars(
                select(FamilyMemory)
                .where(
                    FamilyMemory.family_id == context.family_id,
                    FamilyMemory.id.in_(lock_ids),
                )
                .order_by(FamilyMemory.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        rows_by_id = {row.id: row for row in rows}
        memory = rows_by_id.get(memory_id)
        if memory is None:
            raise AIRevertTargetChanged()
        _require_private_subject_match(
            scope=memory.scope,
            subject_user_id=memory.subject_user_id,
            actor_user_id=context.actor_user_id,
        )
        if (
            memory.status != "active"
            or memory.scope != scope
            or memory.subject_user_id != subject_user_id
            or int(memory.row_version or 1) != after_row_version
        ):
            raise AIRevertTargetChanged()

        superseded_rows: list[FamilyMemory] = []
        for prior_id, expected_rv in superseded_versions.items():
            prior = rows_by_id.get(prior_id)
            if prior is None:
                raise AIRevertTargetChanged()
            _require_private_subject_match(
                scope=prior.scope,
                subject_user_id=prior.subject_user_id,
                actor_user_id=context.actor_user_id,
            )
            if (
                prior.status != "superseded"
                or prior.scope != scope
                or prior.subject_user_id != subject_user_id
                or int(prior.row_version or 1) != expected_rv
            ):
                raise AIRevertTargetChanged()
            superseded_rows.append(prior)

        for prior in superseded_rows:
            if _has_conflicting_active_key(
                context,
                scope=prior.scope,
                subject_user_id=prior.subject_user_id,
                normalized_key=prior.normalized_key,
                exclude_ids={memory.id},
            ):
                raise AIRevertTargetChanged()

        memory.status = "deleted"
        memory.row_version = int(memory.row_version or 1) + 1
        memory.updated_at = context.now
        memory.updated_by = context.actor_user_id

        for prior in superseded_rows:
            prior.status = "active"
            prior.row_version = int(prior.row_version or 1) + 1
            prior.updated_at = context.now
            prior.updated_by = context.actor_user_id

        involves_private = scope == "member"
        if not involves_private:
            log_activity(
                context.db,
                family_id=context.family_id,
                actor_id=context.actor_user_id,
                action=ActivityAction.DELETE,
                entity_type="family_memory",
                entity_id=memory.id,
                summary=f"撤销新增家庭共享记忆「{_summary_preview(memory.content)}」",
            )
        context.db.flush()
        label = _PRIVATE_MEMORY_LABEL if involves_private else (_summary_preview(memory.content) or "家庭记忆")
        return AIRevertResult(
            result_json={
                "restored": True,
                "action": "create",
                "scope": scope,
                "restored_superseded_count": len(superseded_rows),
            },
            entities=({"id": memory.id, "label": label, "operation": "delete"},),
            cache_scopes=("family_memories", "ai_conversation"),
        )

    def _revert_update(
        self,
        context: AIRevertContext,
        payload: dict[str, Any],
    ) -> AIRevertResult:
        expected_keys = {
            "schema_version",
            "action",
            "memory_id",
            "before",
            "after_scope",
            "after_subject_user_id",
            "after_row_version",
        }
        memory_id = payload.get("memory_id")
        before = payload.get("before")
        after_scope = payload.get("after_scope")
        after_subject_user_id = payload.get("after_subject_user_id")
        after_row_version = payload.get("after_row_version")
        if (
            set(payload) != expected_keys
            or not isinstance(memory_id, str)
            or not memory_id
            or not isinstance(before, dict)
            or set(before) != _BEFORE_FIELDS
            or after_scope not in FAMILY_MEMORY_SCOPES
            or (after_scope == "member" and (not isinstance(after_subject_user_id, str) or not after_subject_user_id))
            or (after_scope == "family" and after_subject_user_id is not None)
            or type(after_row_version) is not int
        ):
            raise AIRevertAdapterVersionUnsupported()

        before_scope = before.get("scope")
        before_subject_user_id = before.get("subject_user_id")
        before_category = before.get("category")
        before_normalized_key = before.get("normalized_key")
        before_content = before.get("content")
        before_status = before.get("status")
        if (
            before_scope not in FAMILY_MEMORY_SCOPES
            or (before_scope == "member" and (not isinstance(before_subject_user_id, str) or not before_subject_user_id))
            or (before_scope == "family" and before_subject_user_id is not None)
            or before_category not in FAMILY_MEMORY_CATEGORIES
            or not isinstance(before_normalized_key, str)
            or not before_normalized_key
            or not isinstance(before_content, str)
            or not before_content
            or before_status not in {"active", "expired"}
        ):
            raise AIRevertAdapterVersionUnsupported()
        before_expires_at = _parse_iso_datetime(before.get("expires_at"))

        _require_private_subject_match(
            scope=before_scope,
            subject_user_id=before_subject_user_id,
            actor_user_id=context.actor_user_id,
        )
        _require_private_subject_match(
            scope=after_scope,
            subject_user_id=after_subject_user_id,
            actor_user_id=context.actor_user_id,
        )

        memory = context.db.scalar(
            select(FamilyMemory)
            .where(
                FamilyMemory.family_id == context.family_id,
                FamilyMemory.id == memory_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if memory is None:
            raise AIRevertTargetChanged()
        _require_private_subject_match(
            scope=memory.scope,
            subject_user_id=memory.subject_user_id,
            actor_user_id=context.actor_user_id,
        )
        if (
            memory.status not in {"active", "expired"}
            or memory.scope != after_scope
            or memory.subject_user_id != after_subject_user_id
            or int(memory.row_version or 1) != after_row_version
        ):
            raise AIRevertTargetChanged()

        if before_status == "active" and _has_conflicting_active_key(
            context,
            scope=before_scope,
            subject_user_id=before_subject_user_id,
            normalized_key=before_normalized_key,
            exclude_ids={memory.id},
        ):
            raise AIRevertTargetChanged()

        memory.scope = before_scope
        memory.subject_user_id = before_subject_user_id
        memory.category = before_category
        memory.normalized_key = before_normalized_key
        memory.content = before_content
        memory.expires_at = before_expires_at
        memory.status = before_status
        memory.row_version = int(memory.row_version or 1) + 1
        memory.updated_at = context.now
        memory.updated_by = context.actor_user_id

        involves_private = before_scope == "member" or after_scope == "member"
        if not involves_private:
            log_activity(
                context.db,
                family_id=context.family_id,
                actor_id=context.actor_user_id,
                action=ActivityAction.UPDATE,
                entity_type="family_memory",
                entity_id=memory.id,
                summary=f"撤销修改家庭共享记忆「{_summary_preview(before_content)}」",
            )
        context.db.flush()
        label = _PRIVATE_MEMORY_LABEL if involves_private else (_summary_preview(before_content) or "家庭记忆")
        return AIRevertResult(
            result_json={
                "restored": True,
                "action": "update",
                "scope": "member" if involves_private else "family",
            },
            entities=({"id": memory.id, "label": label, "operation": "update"},),
            cache_scopes=("family_memories", "ai_conversation"),
        )

    def _revert_delete(
        self,
        context: AIRevertContext,
        payload: dict[str, Any],
    ) -> AIRevertResult:
        expected_keys = {
            "schema_version",
            "action",
            "memory_id",
            "scope",
            "subject_user_id",
            "before_status",
            "after_row_version",
        }
        memory_id = payload.get("memory_id")
        scope = payload.get("scope")
        subject_user_id = payload.get("subject_user_id")
        before_status = payload.get("before_status")
        after_row_version = payload.get("after_row_version")
        if (
            set(payload) != expected_keys
            or not isinstance(memory_id, str)
            or not memory_id
            or scope not in FAMILY_MEMORY_SCOPES
            or (scope == "member" and (not isinstance(subject_user_id, str) or not subject_user_id))
            or (scope == "family" and subject_user_id is not None)
            or before_status not in {"active", "expired"}
            or type(after_row_version) is not int
        ):
            raise AIRevertAdapterVersionUnsupported()

        _require_private_subject_match(
            scope=scope,
            subject_user_id=subject_user_id,
            actor_user_id=context.actor_user_id,
        )

        memory = context.db.scalar(
            select(FamilyMemory)
            .where(
                FamilyMemory.family_id == context.family_id,
                FamilyMemory.id == memory_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if memory is None:
            raise AIRevertTargetChanged()
        _require_private_subject_match(
            scope=memory.scope,
            subject_user_id=memory.subject_user_id,
            actor_user_id=context.actor_user_id,
        )
        if (
            memory.status != "deleted"
            or memory.scope != scope
            or memory.subject_user_id != subject_user_id
            or int(memory.row_version or 1) != after_row_version
        ):
            raise AIRevertTargetChanged()

        if before_status == "active" and _has_conflicting_active_key(
            context,
            scope=memory.scope,
            subject_user_id=memory.subject_user_id,
            normalized_key=memory.normalized_key,
            exclude_ids={memory.id},
        ):
            raise AIRevertTargetChanged()

        memory.status = before_status
        memory.row_version = int(memory.row_version or 1) + 1
        memory.updated_at = context.now
        memory.updated_by = context.actor_user_id

        involves_private = scope == "member"
        if not involves_private:
            log_activity(
                context.db,
                family_id=context.family_id,
                actor_id=context.actor_user_id,
                action=ActivityAction.CREATE,
                entity_type="family_memory",
                entity_id=memory.id,
                summary=f"恢复家庭共享记忆「{_summary_preview(memory.content)}」",
            )
        context.db.flush()
        label = _PRIVATE_MEMORY_LABEL if involves_private else (_summary_preview(memory.content) or "家庭记忆")
        return AIRevertResult(
            result_json={"restored": True, "action": "delete", "scope": scope},
            entities=({"id": memory.id, "label": label, "operation": "create"},),
            cache_scopes=("family_memories", "ai_conversation"),
        )
