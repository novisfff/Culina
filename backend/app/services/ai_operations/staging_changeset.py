"""Staging Changeset service (Spec §7.2, PR-H2-02).

Supports staging multiple drafts inside one run without halting the model loop,
running live Dry-Run diagnostics via `changeset_dry_run.py`, and packaging them
into a single unified `AIApprovalRequest(changeset_id=...)`.

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.utils import create_id
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIConversation,
    AIMessage,
    AIRunChangeset,
    AITaskDraft,
)
from app.services.ai_contracts.draft_contracts import CHANGESET_BUNDLE_V1, default_draft_schema_version
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_contracts.occ import is_database_lock_conflict
from app.services.ai_contracts.status import (
    DRAFT_CANCELLED,
    DRAFT_PENDING_CONFIRMATION,
    normalize_draft_status,
)
from app.services.ai_operations.changeset_dag import (
    ALLOWED_DAG_BUNDLE_DRAFT_TYPES,
    ALLOWED_V1_BUNDLE_DRAFT_TYPES,
    BUNDLE_KIND_GENERIC_REF_DAG,
    BUNDLE_KIND_PLAN_AND_SHOPPING,
    CHANGESET_APPROVAL_TYPE_DAG,
    CHANGESET_APPROVAL_TYPE_V1,
    approval_type_for_bundle_kind,
    extract_payload_refs,
    has_payload_refs,
    is_create_producer_draft,
    normalize_depends_on_refs,
    validate_and_sort_changeset_dag,
    validate_temp_ref_key,
)
from app.services.ai_operations.changeset_dry_run import (
    DryRunResult,
    _canonicalize_deferred_payload_aliases,
    _diagnostic,
    _dry_run_ingredient_profile,
    _dry_run_meal_plan,
    _dry_run_shopping_list,
    collect_upstream_food_intakes,
    run_draft_dry_run,
)
from app.services.ai_operations.commit_coordinator import derive_draft_payload_hash
from app.services.ai_operations.drafts import draft_preview_summary
from app.services.ai_operations.registry import draft_operation_registry
from app.services.ai_operations.run_cancellation import lock_run_for_transition
from app.services.ai_timeline import AITimelineService
from app.services.serializers import serialize_ai_approval_request

_UNSET: Any = object()


def _changeset_summary(
    drafts: list[AITaskDraft],
    *,
    bundle_kind: str = BUNDLE_KIND_PLAN_AND_SHOPPING,
) -> tuple[str, str]:
    active = [d for d in drafts if normalize_draft_status(d.status) != DRAFT_CANCELLED]
    draft_types = {d.draft_type for d in active}
    if bundle_kind == BUNDLE_KIND_GENERIC_REF_DAG or not (draft_types <= ALLOWED_V1_BUNDLE_DRAFT_TYPES):
        title = "跨模块联动组合方案单"
    else:
        meal_count = sum(1 for d in active if d.draft_type == "meal_plan")
        shop_count = sum(1 for d in active if d.draft_type == "shopping_list")
        if meal_count and shop_count:
            title = "餐食计划与待买清单组合方案"
        elif meal_count:
            title = "餐食计划方案单"
        elif shop_count:
            title = "待买清单方案单"
        else:
            title = "组合方案单"
    parts = [d.preview_summary for d in active if (d.preview_summary or "").strip()]
    summary = "；".join(parts)[:500] if parts else f"共 {len(active)} 项待确认变更"
    return title, summary


def build_changeset_bundle_values(
    changeset: AIRunChangeset,
    drafts: list[AITaskDraft],
) -> dict[str, Any]:
    ordered = sorted(
        [d for d in drafts if normalize_draft_status(d.status) != DRAFT_CANCELLED],
        key=lambda d: (d.changeset_seq if d.changeset_seq is not None else 999999, d.id),
    )
    items: list[dict[str, Any]] = []
    for index, draft in enumerate(ordered, start=1):
        explicit_depends = (
            list(draft.ai_metadata.get("explicit_depends_on_refs") or [])
            if isinstance(draft.ai_metadata, dict) and "explicit_depends_on_refs" in draft.ai_metadata
            else list(draft.depends_on_refs or [])
        )
        items.append(
            {
                "draftId": draft.id,
                "draftVersion": int(draft.version or 1),
                "seq": int(draft.changeset_seq or index),
                "draftType": draft.draft_type,
                "schemaVersion": draft.schema_version,
                "previewSummary": draft.preview_summary,
                "selected": bool(draft.selected_for_commit),
                "dryRunStatus": draft.dry_run_status or "valid",
                "dryRunDiagnostics": list(draft.dry_run_diagnostics or []),
                "tempRefKey": draft.temp_ref_key,
                "dependsOnRefs": list(draft.depends_on_refs or []),
                "explicitDependsOnRefs": explicit_depends,
                "payload": copy.deepcopy(draft.payload),
            }
        )
    return {
        "changeset": {
            "schemaVersion": CHANGESET_BUNDLE_V1,
            "changesetId": changeset.id,
            "changesetVersion": int(changeset.version or 1),
            "bundleKind": changeset.bundle_kind,
            "title": changeset.title,
            "summary": changeset.summary,
            "items": items,
        }
    }


class StagingChangesetService:
    """Manages active per-run Staging Changesets and unified approval packaging."""

    @staticmethod
    def has_any_changeset_for_run(
        db: Session,
        *,
        family_id: str,
        run_id: str,
    ) -> bool:
        return (
            db.scalar(
                select(AIRunChangeset.id)
                .where(
                    AIRunChangeset.family_id == family_id,
                    AIRunChangeset.run_id == run_id,
                )
                .limit(1)
            )
            is not None
        )

    @staticmethod
    def find_active_staging_changeset(
        db: Session,
        *,
        family_id: str,
        run_id: str,
    ) -> AIRunChangeset | None:
        return db.scalar(
            select(AIRunChangeset)
            .where(
                AIRunChangeset.family_id == family_id,
                AIRunChangeset.run_id == run_id,
                AIRunChangeset.status == "staging",
            )
            .order_by(AIRunChangeset.created_at.desc(), AIRunChangeset.id.desc())
        )

    @staticmethod
    def load_changeset_drafts(
        db: Session,
        *,
        family_id: str,
        changeset_id: str,
        include_cancelled: bool = False,
        for_update: bool = False,
    ) -> list[AITaskDraft]:
        stmt = select(AITaskDraft).where(
            AITaskDraft.family_id == family_id,
            AITaskDraft.changeset_id == changeset_id,
        )
        # Always lock in deterministic id ASC order per Spec §3.6 global lock order.
        stmt = stmt.order_by(AITaskDraft.id.asc())
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        rows = list(db.scalars(stmt))
        if not include_cancelled:
            rows = [row for row in rows if normalize_draft_status(row.status) != DRAFT_CANCELLED]
        rows.sort(key=lambda d: (d.changeset_seq if d.changeset_seq is not None else 999999, d.id))
        return rows

    @classmethod
    def get_or_create_active_changeset(
        cls,
        db: Session,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        run_id: str,
        message_id: str | None = None,
        bundle_kind: str = BUNDLE_KIND_PLAN_AND_SHOPPING,
        title: str = "",
        summary: str = "",
    ) -> AIRunChangeset:
        existing = cls.find_active_staging_changeset(db, family_id=family_id, run_id=run_id)
        if existing is not None:
            if message_id and not existing.message_id:
                existing.message_id = message_id
            return existing
        changeset_id = create_id("ai_changeset")
        changeset = AIRunChangeset(
            id=changeset_id,
            family_id=family_id,
            conversation_id=conversation_id,
            run_id=run_id,
            message_id=message_id,
            bundle_kind=bundle_kind,
            title=title or "餐食计划与待买清单组合方案",
            summary=summary,
            status="staging",
            version=1,
            idempotency_key=f"cs-stage:{changeset_id}",
            created_by=user_id,
            updated_by=user_id,
        )
        db.add(changeset)
        db.flush()
        return changeset

    @classmethod
    def stage_draft_item(
        cls,
        db: Session,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        run_id: str,
        message_id: str | None,
        draft_type: str,
        payload: dict[str, Any],
        schema_version: str | None = None,
        source_tool_call_id: str | None = None,
        tool_name: str = "",
        bundle_kind: str = BUNDLE_KIND_PLAN_AND_SHOPPING,
        temp_ref_key: str | None = None,
        depends_on_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        if draft_type not in ALLOWED_DAG_BUNDLE_DRAFT_TYPES:
            raise ValueError(f"当前组合变更集暂不支持草稿类型：{draft_type}")
        if draft_type == "meal_log" and str((payload or {}).get("action") or "").strip() != "create":
            raise ValueError("组合变更集仅支持新建餐食记录（action=create），更新或评分请发起独立草稿")
        if not draft_operation_registry.supports(draft_type):
            raise ValueError(f"暂不支持的草稿类型：{draft_type}")

        validated_ref_key = validate_temp_ref_key(temp_ref_key)
        explicit_depends = normalize_depends_on_refs(depends_on_refs)
        normalized_depends = list(explicit_depends)
        payload_has_refs = isinstance(payload, dict) and has_payload_refs(payload)
        if payload_has_refs:
            for occ in extract_payload_refs(draft_type, payload):
                if occ.ref_key and occ.ref_key not in normalized_depends:
                    normalized_depends.append(occ.ref_key)
        if validated_ref_key and validated_ref_key in normalized_depends:
            raise ValueError(f"草稿项不能引用自身 tempRefKey「{validated_ref_key}」")
        if validated_ref_key and not is_create_producer_draft(draft_type, payload):
            raise ValueError(f"tempRefKey「{validated_ref_key}」只能绑定在新建食材、食物、菜谱或餐食计划草稿上")

        is_dag_item = (
            bundle_kind == BUNDLE_KIND_GENERIC_REF_DAG
            or draft_type not in ALLOWED_V1_BUNDLE_DRAFT_TYPES
            or validated_ref_key is not None
            or bool(normalized_depends)
            or payload_has_refs
        )
        effective_bundle_kind = (
            BUNDLE_KIND_GENERIC_REF_DAG if is_dag_item else BUNDLE_KIND_PLAN_AND_SHOPPING
        )

        # Idempotent replay on `(family_id, source_run_id, source_tool_call_id)`
        # without gap-locking a miss.
        if source_tool_call_id:
            existing_draft = db.scalar(
                select(AITaskDraft).where(
                    AITaskDraft.family_id == family_id,
                    AITaskDraft.source_run_id == run_id,
                    AITaskDraft.source_tool_call_id == source_tool_call_id,
                )
            )
            if existing_draft is not None and existing_draft.changeset_id:
                existing_cs = db.get(AIRunChangeset, existing_draft.changeset_id)
                active_drafts = cls.load_changeset_drafts(
                    db,
                    family_id=family_id,
                    changeset_id=existing_draft.changeset_id,
                )
                return {
                    "staged": True,
                    "replayed": True,
                    "changesetId": existing_draft.changeset_id,
                    "changesetVersion": int(existing_cs.version if existing_cs is not None else 1),
                    "bundleKind": existing_cs.bundle_kind if existing_cs is not None else effective_bundle_kind,
                    "itemDraftId": existing_draft.id,
                    "seq": int(existing_draft.changeset_seq or 1),
                    "draftType": existing_draft.draft_type,
                    "tempRefKey": existing_draft.temp_ref_key,
                    "dependsOnRefs": list(existing_draft.depends_on_refs or []),
                    "previewSummary": existing_draft.preview_summary,
                    "dryRunStatus": existing_draft.dry_run_status or "valid",
                    "diagnostics": list(existing_draft.dry_run_diagnostics or []),
                    "itemCount": len(active_drafts),
                }

        changeset = cls.get_or_create_active_changeset(
            db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            run_id=run_id,
            message_id=message_id,
            bundle_kind=effective_bundle_kind,
        )
        if is_dag_item and changeset.bundle_kind != BUNDLE_KIND_GENERIC_REF_DAG:
            changeset.bundle_kind = BUNDLE_KIND_GENERIC_REF_DAG

        prior_drafts = cls.load_changeset_drafts(db, family_id=family_id, changeset_id=changeset.id)
        if validated_ref_key:
            for existing_item in prior_drafts:
                if existing_item.temp_ref_key == validated_ref_key:
                    raise ValueError(f"当前暂存变更篮已存在相同的 tempRefKey「{validated_ref_key}」")

        deferred_producers = {
            d.temp_ref_key: d.draft_type
            for d in prior_drafts
            if d.temp_ref_key and is_create_producer_draft(d.draft_type, d.payload)
        }
        deferred_producer_payloads = {
            d.temp_ref_key: d.payload
            for d in prior_drafts
            if d.temp_ref_key and isinstance(d.payload, dict) and is_create_producer_draft(d.draft_type, d.payload)
        }
        upstream_food_intakes = collect_upstream_food_intakes(
            [
                (d.draft_type, d.payload)
                for d in prior_drafts
                if isinstance(d.payload, dict)
            ]
        )
        dry_run = run_draft_dry_run(
            db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            draft_type=draft_type,
            payload=payload,
            phase="proposal",
            locked=False,
            allow_deferred_refs=True,
            deferred_producers=deferred_producers,
            deferred_producer_payloads=deferred_producer_payloads,
            upstream_food_intakes=upstream_food_intakes,
        )
        resolved_payload = dry_run.normalized_payload
        preview_summary = (
            draft_preview_summary(draft_type, resolved_payload)
            if dry_run.status != "error"
            else f"{draft_type} 草稿（需修正）"
        )
        resolved_schema_version = (
            str(
                schema_version
                or resolved_payload.get("schemaVersion")
                or default_draft_schema_version(draft_type, resolved_payload)
            ).strip()
        )
        max_seq = db.scalar(
            select(func.max(AITaskDraft.changeset_seq)).where(
                AITaskDraft.family_id == family_id,
                AITaskDraft.changeset_id == changeset.id,
            )
        )
        next_seq = int(max_seq or 0) + 1
        draft_id = create_id("ai_draft")
        draft = AITaskDraft(
            id=draft_id,
            family_id=family_id,
            conversation_id=conversation_id,
            message_id=message_id,
            source_run_id=run_id,
            draft_type=draft_type,
            schema_version=resolved_schema_version,
            payload=jsonable_encoder(resolved_payload),
            payload_hash=derive_draft_payload_hash(resolved_payload),
            preview_summary=preview_summary,
            status=DRAFT_PENDING_CONFIRMATION,
            version=1,
            execution_route="manual_confirmation",
            idempotency_key=f"cs-draft:{draft_id}",
            ai_metadata={
                "toolName": tool_name,
                **({"sourceToolCallId": source_tool_call_id} if source_tool_call_id else {}),
                "stagedInChangeset": True,
                "changesetId": changeset.id,
                "explicit_depends_on_refs": explicit_depends,
            },
            validation_errors=[d for d in dry_run.diagnostics if d.get("severity") == "error"],
            changeset_id=changeset.id,
            changeset_seq=next_seq,
            source_tool_call_id=source_tool_call_id,
            temp_ref_key=validated_ref_key,
            depends_on_refs=normalized_depends,
            dry_run_status=dry_run.status,
            dry_run_diagnostics=jsonable_encoder(dry_run.diagnostics),
            selected_for_commit=True,
            created_by=user_id,
            updated_by=user_id,
        )
        db.add(draft)
        db.flush()

        all_drafts = cls.load_changeset_drafts(db, family_id=family_id, changeset_id=changeset.id)
        changeset.version = int(changeset.version or 1) + 1
        changeset.title, changeset.summary = _changeset_summary(all_drafts, bundle_kind=changeset.bundle_kind)
        changeset.updated_by = user_id
        db.flush()

        return {
            "staged": True,
            "replayed": False,
            "changesetId": changeset.id,
            "changesetVersion": int(changeset.version),
            "bundleKind": changeset.bundle_kind,
            "itemDraftId": draft.id,
            "seq": next_seq,
            "draftType": draft.draft_type,
            "tempRefKey": draft.temp_ref_key,
            "dependsOnRefs": list(draft.depends_on_refs or []),
            "previewSummary": draft.preview_summary,
            "dryRunStatus": dry_run.status,
            "diagnostics": list(dry_run.diagnostics),
            "itemCount": len(all_drafts),
        }

    @classmethod
    def update_staged_item(
        cls,
        db: Session,
        *,
        family_id: str,
        user_id: str,
        run_id: str,
        item_draft_id: str | None = None,
        seq: int | None = None,
        draft_type: str | None = None,
        payload: dict[str, Any] | None = None,
        selected_for_commit: bool | None = None,
        temp_ref_key: Any = _UNSET,
        depends_on_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        changeset = cls.find_active_staging_changeset(db, family_id=family_id, run_id=run_id)
        if changeset is None:
            raise LookupError("当前运行没有活跃的暂存变更篮。")
        drafts = cls.load_changeset_drafts(db, family_id=family_id, changeset_id=changeset.id)
        target = cls._resolve_staged_target(
            drafts,
            item_draft_id=item_draft_id,
            seq=seq,
            draft_type=draft_type,
        )
        next_payload = payload if isinstance(payload, dict) else dict(target.payload or {})
        if target.draft_type == "meal_log" and str(next_payload.get("action") or "").strip() != "create":
            raise ValueError("组合变更集仅支持新建餐食记录（action=create），更新或评分请发起独立草稿")
        next_temp_ref_key = (
            validate_temp_ref_key(temp_ref_key)
            if temp_ref_key is not _UNSET
            else target.temp_ref_key
        )
        if next_temp_ref_key:
            if not is_create_producer_draft(target.draft_type, next_payload):
                raise ValueError(f"tempRefKey「{next_temp_ref_key}」只能绑定在新建食材、食物、菜谱或餐食计划草稿上")
            for other in drafts:
                if other.id != target.id and other.temp_ref_key == next_temp_ref_key:
                    raise ValueError(f"当前暂存变更篮已存在相同的 tempRefKey「{next_temp_ref_key}」")

        existing_explicit_depends = (
            normalize_depends_on_refs(target.ai_metadata.get("explicit_depends_on_refs"))
            if isinstance(target.ai_metadata, dict) and "explicit_depends_on_refs" in target.ai_metadata
            else []
        )
        next_explicit_depends = (
            normalize_depends_on_refs(depends_on_refs)
            if depends_on_refs is not None
            else existing_explicit_depends
        )
        next_depends = list(next_explicit_depends)
        if isinstance(next_payload, dict) and has_payload_refs(next_payload):
            for occ in extract_payload_refs(target.draft_type, next_payload):
                if occ.ref_key and occ.ref_key not in next_depends:
                    next_depends.append(occ.ref_key)
        if next_temp_ref_key and next_temp_ref_key in next_depends:
            raise ValueError(f"草稿项不能引用自身 tempRefKey「{next_temp_ref_key}」")

        deferred_producers = {
            d.temp_ref_key: d.draft_type
            for d in drafts
            if d.id != target.id and d.temp_ref_key and is_create_producer_draft(d.draft_type, d.payload)
        }
        deferred_producer_payloads = {
            d.temp_ref_key: d.payload
            for d in drafts
            if d.id != target.id
            and d.temp_ref_key
            and isinstance(d.payload, dict)
            and is_create_producer_draft(d.draft_type, d.payload)
        }
        upstream_food_intakes = collect_upstream_food_intakes(
            [
                (d.draft_type, d.payload)
                for d in drafts
                if d.id != target.id and isinstance(d.payload, dict)
            ]
        )
        dry_run = run_draft_dry_run(
            db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=target.conversation_id,
            draft_type=target.draft_type,
            payload=next_payload,
            phase="proposal",
            locked=False,
            allow_deferred_refs=True,
            deferred_producers=deferred_producers,
            deferred_producer_payloads=deferred_producer_payloads,
            upstream_food_intakes=upstream_food_intakes,
        )
        target.payload = jsonable_encoder(dry_run.normalized_payload)
        target.payload_hash = derive_draft_payload_hash(dry_run.normalized_payload)
        target.temp_ref_key = next_temp_ref_key
        target.depends_on_refs = next_depends
        target_meta = dict(target.ai_metadata or {})
        target_meta["explicit_depends_on_refs"] = next_explicit_depends
        target.ai_metadata = target_meta
        target.preview_summary = (
            draft_preview_summary(target.draft_type, dry_run.normalized_payload)
            if dry_run.status != "error"
            else f"{target.draft_type} 草稿（需修正）"
        )
        target.dry_run_status = dry_run.status
        target.dry_run_diagnostics = jsonable_encoder(dry_run.diagnostics)
        target.validation_errors = [d for d in dry_run.diagnostics if d.get("severity") == "error"]
        if selected_for_commit is not None:
            target.selected_for_commit = bool(selected_for_commit)
        target.version = int(target.version or 1) + 1
        target.updated_by = user_id

        if (
            next_temp_ref_key
            or next_depends
            or (isinstance(next_payload, dict) and has_payload_refs(next_payload))
            or target.draft_type not in ALLOWED_V1_BUNDLE_DRAFT_TYPES
        ):
            changeset.bundle_kind = BUNDLE_KIND_GENERIC_REF_DAG
        changeset.version = int(changeset.version or 1) + 1
        changeset.title, changeset.summary = _changeset_summary(drafts, bundle_kind=changeset.bundle_kind)
        changeset.updated_by = user_id
        db.flush()

        return {
            "updated": True,
            "changesetId": changeset.id,
            "changesetVersion": int(changeset.version),
            "bundleKind": changeset.bundle_kind,
            "itemDraftId": target.id,
            "itemDraftVersion": int(target.version),
            "seq": int(target.changeset_seq or 1),
            "draftType": target.draft_type,
            "tempRefKey": target.temp_ref_key,
            "dependsOnRefs": list(target.depends_on_refs or []),
            "previewSummary": target.preview_summary,
            "selected": bool(target.selected_for_commit),
            "dryRunStatus": dry_run.status,
            "diagnostics": list(dry_run.diagnostics),
            "itemCount": len(drafts),
        }

    @classmethod
    def remove_staged_item(
        cls,
        db: Session,
        *,
        family_id: str,
        user_id: str,
        run_id: str,
        item_draft_id: str | None = None,
        seq: int | None = None,
    ) -> dict[str, Any]:
        changeset = cls.find_active_staging_changeset(db, family_id=family_id, run_id=run_id)
        if changeset is None:
            raise LookupError("当前运行没有活跃的暂存变更篮。")
        drafts = cls.load_changeset_drafts(db, family_id=family_id, changeset_id=changeset.id)
        target = cls._resolve_staged_target(
            drafts,
            item_draft_id=item_draft_id,
            seq=seq,
            draft_type=None,
        )
        removed_ref_key = target.temp_ref_key
        target.status = DRAFT_CANCELLED
        target.selected_for_commit = False
        target.updated_by = user_id
        remaining = [d for d in drafts if d.id != target.id]
        if remaining and removed_ref_key:
            remaining_producers = {
                d.temp_ref_key: d.draft_type
                for d in remaining
                if d.temp_ref_key and is_create_producer_draft(d.draft_type, d.payload)
            }
            remaining_producer_payloads = {
                d.temp_ref_key: d.payload
                for d in remaining
                if d.temp_ref_key
                and isinstance(d.payload, dict)
                and is_create_producer_draft(d.draft_type, d.payload)
            }
            for item in remaining:
                item_depends = list(item.depends_on_refs or [])
                payload_refs = (
                    {
                        occ.ref_key
                        for occ in extract_payload_refs(item.draft_type, item.payload)
                        if occ.ref_key
                    }
                    if isinstance(item.payload, dict)
                    else set()
                )
                referenced_keys = set(item_depends) | payload_refs
                if removed_ref_key not in referenced_keys:
                    continue
                other_producers = {
                    k: v for k, v in remaining_producers.items() if k != item.temp_ref_key
                }
                other_producer_payloads = {
                    k: v for k, v in remaining_producer_payloads.items() if k != item.temp_ref_key
                }
                previously_removed_keys = {
                    str(d.get("targetId") or "").strip()
                    for d in (item.dry_run_diagnostics or [])
                    if isinstance(d, dict) and d.get("code") == "missing_ref" and str(d.get("targetId") or "").strip()
                }
                removed_keys_for_item = sorted(
                    ((previously_removed_keys | {removed_ref_key}) & referenced_keys) - set(other_producers.keys())
                )
                removed_key_set = set(removed_keys_for_item)
                dry_run = run_draft_dry_run(
                    db,
                    family_id=family_id,
                    user_id=user_id,
                    conversation_id=item.conversation_id,
                    draft_type=item.draft_type,
                    payload=dict(item.payload) if isinstance(item.payload, dict) else {},
                    phase="proposal",
                    locked=False,
                    allow_deferred_refs=True,
                    deferred_producers=other_producers,
                    deferred_producer_payloads=other_producer_payloads,
                )
                filtered_dry_run_diagnostics = [
                    d
                    for d in dry_run.diagnostics
                    if not (
                        isinstance(d, dict)
                        and d.get("code") == "unresolved_ref_pending"
                        and str(d.get("targetId") or "").strip() in removed_key_set
                    )
                ]
                extra_diagnostics = [
                    _diagnostic(
                        severity="error",
                        code="missing_ref",
                        message=f"前置依赖 tempRefKey「{dep_key}」已被移除，请更新或移除当前草稿项。",
                        recovery_hint=f"重新暂存 tempRefKey=\"{dep_key}\" 或调用 changeset.update_item 更新当前项。",
                        target_id=dep_key,
                    )
                    for dep_key in removed_keys_for_item
                ]
                all_diagnostics = [*filtered_dry_run_diagnostics, *extra_diagnostics]
                next_status = (
                    "error"
                    if any(d.get("severity") == "error" for d in all_diagnostics)
                    else ("warning" if any(d.get("severity") == "warning" for d in all_diagnostics) else "valid")
                )
                item.dry_run_status = next_status
                item.dry_run_diagnostics = jsonable_encoder(all_diagnostics)
                item.validation_errors = [d for d in all_diagnostics if d.get("severity") == "error"]
                item.updated_by = user_id
        changeset.version = int(changeset.version or 1) + 1
        changeset.title, changeset.summary = _changeset_summary(remaining, bundle_kind=changeset.bundle_kind)
        changeset.updated_by = user_id
        db.flush()

        return {
            "removed": True,
            "changesetId": changeset.id,
            "changesetVersion": int(changeset.version),
            "itemDraftId": target.id,
            "remainingItemCount": len(remaining),
        }

    @classmethod
    def submit_changeset_for_approval(
        cls,
        db: Session,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        run_id: str,
        message_id: str | None = None,
        title: str | None = None,
        summary: str | None = None,
    ) -> tuple[AIRunChangeset, AIApprovalRequest, list[AITaskDraft]]:
        """Package the run's active staging changeset into ONE unified AIApprovalRequest.

        Strictly follows Spec §3.6 lock order:
          AIAgentRun -> AIConversation -> AIRunChangeset -> AITaskDraft (id ASC)
        """
        if run_id:
            lock_run_for_transition(db, family_id=family_id, run_id=run_id)

        try:
            conversation = db.scalar(
                select(AIConversation)
                .where(
                    AIConversation.id == conversation_id,
                    AIConversation.family_id == family_id,
                )
                .with_for_update()
            )
            if conversation is None:
                raise LookupError("会话不存在")

            changeset = db.scalar(
                select(AIRunChangeset)
                .where(
                    AIRunChangeset.family_id == family_id,
                    AIRunChangeset.run_id == run_id,
                    AIRunChangeset.status.in_({"staging", "pending_approval"}),
                )
                .order_by(AIRunChangeset.created_at.desc(), AIRunChangeset.id.desc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        except OperationalError as exc:
            if is_database_lock_conflict(exc):
                raise AIConflictError("组合方案单正在打包，请稍后刷新。") from exc
            raise

        if changeset is None:
            raise ValueError("当前没有待提交的暂存变更篮，请先生成组合方案草稿。")

        # Idempotent return if already packaged into pending_approval.
        if changeset.status == "pending_approval" and changeset.approval_request_id:
            existing_approval = db.get(AIApprovalRequest, changeset.approval_request_id)
            if existing_approval is not None:
                existing_drafts = cls.load_changeset_drafts(
                    db,
                    family_id=family_id,
                    changeset_id=changeset.id,
                    for_update=True,
                )
                return changeset, existing_approval, existing_drafts

        drafts = cls.load_changeset_drafts(
            db,
            family_id=family_id,
            changeset_id=changeset.id,
            for_update=True,
        )
        if not drafts:
            raise ValueError("当前暂存变更篮为空，请先暂存至少一项草稿。")

        has_dag_features = (
            changeset.bundle_kind == BUNDLE_KIND_GENERIC_REF_DAG
            or any(
                d.draft_type not in ALLOWED_V1_BUNDLE_DRAFT_TYPES
                or bool(d.temp_ref_key)
                or bool(d.depends_on_refs)
                or (isinstance(d.payload, dict) and has_payload_refs(d.payload))
                for d in drafts
            )
        )
        if has_dag_features:
            changeset.bundle_kind = BUNDLE_KIND_GENERIC_REF_DAG

        # Validate DAG edges (cycles, missing refs, type mismatches) BEFORE packaging approval.
        dag_check = validate_and_sort_changeset_dag(
            drafts,
            selected_draft_ids={d.id for d in drafts if bool(d.selected_for_commit)} or {d.id for d in drafts},
            strict_missing_refs=True,
        )
        if not dag_check.ok:
            first_conflict = dag_check.conflicts[0]
            raise ValueError(
                f"组合方案单依赖校验未通过（{first_conflict.get('code')}）：{first_conflict.get('message')}"
            )

        deferred_producers = {
            d.temp_ref_key: d.draft_type
            for d in drafts
            if d.temp_ref_key and is_create_producer_draft(d.draft_type, d.payload)
        }
        deferred_producer_payloads = {
            d.temp_ref_key: d.payload
            for d in drafts
            if d.temp_ref_key and isinstance(d.payload, dict) and is_create_producer_draft(d.draft_type, d.payload)
        }

        resolved_message_id = message_id or changeset.message_id
        if not resolved_message_id:
            assistant_msg = db.scalar(
                select(AIMessage)
                .where(
                    AIMessage.family_id == family_id,
                    AIMessage.conversation_id == conversation_id,
                    AIMessage.run_id == run_id,
                    AIMessage.role == "assistant",
                )
                .order_by(AIMessage.timeline_position.desc(), AIMessage.id.desc())
            )
            if assistant_msg is not None:
                resolved_message_id = assistant_msg.id

        # Pre-lock concrete domain rows in strict M1 global order before per-draft locked dry-runs.
        from app.services.ai_operations.changeset_commit import _prelock_changeset_domain_rows_m1_order

        try:
            _prelock_changeset_domain_rows_m1_order(
                db,
                family_id=family_id,
                selected_entries=[(d, dict(d.payload or {})) for d in drafts],
            )
        except OperationalError as exc:
            if is_database_lock_conflict(exc):
                raise AIConflictError("组合方案单涉及的业务数据正在被其他操作更新，请稍后重试。") from exc
            raise

        submit_upstream_food_intakes = collect_upstream_food_intakes(
            [
                (d.draft_type, d.payload)
                for d in drafts
                if isinstance(d.payload, dict)
            ]
        )
        for draft in drafts:
            effective_deps = dag_check.effective_depends_by_draft_id.get(draft.id)
            if effective_deps is not None:
                draft.depends_on_refs = list(effective_deps)
            dry_run = run_draft_dry_run(
                db,
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                draft_type=draft.draft_type,
                payload=dict(draft.payload or {}),
                phase="approval",
                locked=True,
                allow_deferred_refs=has_dag_features,
                deferred_producers=deferred_producers,
                deferred_producer_payloads=deferred_producer_payloads,
                upstream_food_intakes=submit_upstream_food_intakes,
            )
            draft.payload = jsonable_encoder(dry_run.normalized_payload)
            draft.payload_hash = derive_draft_payload_hash(dry_run.normalized_payload)
            draft.dry_run_status = dry_run.status
            draft.dry_run_diagnostics = jsonable_encoder(dry_run.diagnostics)
            draft.validation_errors = [d for d in dry_run.diagnostics if d.get("severity") == "error"]
            if dry_run.status != "error":
                draft.preview_summary = draft_preview_summary(draft.draft_type, dry_run.normalized_payload)
            if resolved_message_id:
                draft.message_id = resolved_message_id
            draft.source_run_id = run_id

        auto_title, auto_summary = _changeset_summary(drafts, bundle_kind=changeset.bundle_kind)
        changeset.title = (title or "").strip() or auto_title
        changeset.summary = (summary or "").strip() or auto_summary
        if resolved_message_id:
            changeset.message_id = resolved_message_id

        initial_values = build_changeset_bundle_values(changeset, drafts)
        approval_instruction = (
            "请核对以下跨模块联动变更，可取消勾选或微调后一次原子执行；取消勾选前置项将联动跳过依赖它的后续项。"
            if changeset.bundle_kind == BUNDLE_KIND_GENERIC_REF_DAG
            else "请核对以下餐食计划与待买清单，可取消勾选或微调后一次确认执行。"
        )
        approval = AIApprovalRequest(
            id=create_id("ai_approval"),
            family_id=family_id,
            conversation_id=conversation_id,
            message_id=resolved_message_id,
            run_id=run_id,
            draft_id=None,
            draft_version=None,
            draft_schema_version=None,
            changeset_id=changeset.id,
            changeset_version=int(changeset.version or 1),
            approval_type=approval_type_for_bundle_kind(changeset.bundle_kind),
            status="pending",
            request_payload={
                "title": changeset.title,
                "instruction": approval_instruction,
                "approveLabel": "确认执行组合方案",
                "rejectLabel": "暂不执行",
                "requireRejectComment": False,
                "bundleKind": changeset.bundle_kind,
            },
            field_schema=[
                {
                    "name": "changeset",
                    "label": "组合方案单",
                    "type": "object",
                    "widget": "changeset_bundle_editor",
                    "required": True,
                }
            ],
            initial_values=jsonable_encoder(initial_values),
            submitted_values={},
            created_by=user_id,
            updated_by=user_id,
        )
        db.add(approval)
        db.flush()

        changeset.status = "pending_approval"
        changeset.approval_request_id = approval.id
        changeset.updated_by = user_id
        db.flush()

        if resolved_message_id:
            AITimelineService(db).upsert_part(
                family_id=family_id,
                conversation_id=conversation_id,
                message_id=resolved_message_id,
                run_id=run_id,
                part={
                    "id": f"approval-part-{approval.id}",
                    "type": "approval_request",
                    "approval": jsonable_encoder(serialize_ai_approval_request(approval)),
                },
                created_by=user_id,
            )

        return changeset, approval, drafts

    @classmethod
    def summarize_active_changeset(
        cls,
        db: Session,
        *,
        family_id: str,
        run_id: str,
    ) -> dict[str, Any] | None:
        changeset = cls.find_active_staging_changeset(db, family_id=family_id, run_id=run_id)
        if changeset is None:
            return None
        drafts = cls.load_changeset_drafts(db, family_id=family_id, changeset_id=changeset.id)
        return {
            "changesetId": changeset.id,
            "version": int(changeset.version or 1),
            "status": changeset.status,
            "bundleKind": changeset.bundle_kind,
            "title": changeset.title,
            "itemCount": len(drafts),
            "items": [
                {
                    "draftId": d.id,
                    "seq": int(d.changeset_seq or idx),
                    "draftType": d.draft_type,
                    "tempRefKey": d.temp_ref_key,
                    "dependsOnRefs": list(d.depends_on_refs or []),
                    "previewSummary": d.preview_summary,
                    "dryRunStatus": d.dry_run_status or "valid",
                    "selected": bool(d.selected_for_commit),
                }
                for idx, d in enumerate(drafts, start=1)
            ],
        }

    @staticmethod
    def _resolve_staged_target(
        drafts: list[AITaskDraft],
        *,
        item_draft_id: str | None,
        seq: int | None,
        draft_type: str | None,
    ) -> AITaskDraft:
        if item_draft_id:
            for d in drafts:
                if d.id == item_draft_id:
                    return d
            raise LookupError(f"暂存变更篮中不存在草稿项：{item_draft_id}")
        if seq is not None:
            for d in drafts:
                if d.changeset_seq == seq:
                    return d
            raise LookupError(f"暂存变更篮中不存在序号为 {seq} 的草稿项。")
        if draft_type:
            matching = [d for d in drafts if d.draft_type == draft_type]
            if len(matching) == 1:
                return matching[0]
            if len(matching) > 1:
                raise ValueError(f"变更篮中存在多条 {draft_type} 草稿，请明确指定 itemDraftId 或 seq。")
        raise ValueError("请指定要操作的暂存草稿 itemDraftId 或 seq。")
