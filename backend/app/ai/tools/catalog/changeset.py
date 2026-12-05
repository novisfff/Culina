"""Changeset staging control tools (`changeset.update_item`, `changeset.remove_item`, `changeset.submit`)."""

from __future__ import annotations

from typing import Any

from app.ai.tools.base import ToolContext, ToolDefinition
from app.ai.tools.registry import ToolRegistry
from app.services.ai_operations.changeset_dag import ALLOWED_DAG_BUNDLE_DRAFT_TYPES
from app.services.ai_operations.staging_changeset import StagingChangesetService, _UNSET


def changeset_update_item(ctx: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    if ctx.db is None or not ctx.run_id:
        raise ValueError("changeset.update_item 需要活跃运行上下文。")
    item_draft_id = str(payload.get("itemDraftId") or payload.get("item_draft_id") or "").strip() or None
    raw_seq = payload.get("seq")
    seq = int(raw_seq) if isinstance(raw_seq, int) and not isinstance(raw_seq, bool) else None
    draft_type = str(payload.get("draftType") or payload.get("draft_type") or "").strip() or None
    item_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else None
    selected = payload.get("selected") if isinstance(payload.get("selected"), bool) else None
    has_temp_ref = "tempRefKey" in payload or "temp_ref_key" in payload
    temp_ref_key = (
        payload.get("tempRefKey") if "tempRefKey" in payload else payload.get("temp_ref_key")
    ) if has_temp_ref else _UNSET
    depends_on_refs = (
        payload.get("dependsOnRefs")
        if "dependsOnRefs" in payload
        else (payload.get("depends_on_refs") if "depends_on_refs" in payload else None)
    )
    if item_payload is None and selected is None and not has_temp_ref and depends_on_refs is None:
        raise ValueError("changeset.update_item 至少需要提供 payload、selected、tempRefKey 或 dependsOnRefs。")
    if item_payload is not None:
        import copy
        from app.ai.workflows.runner_support.attachments import validate_draft_media_attachments

        active_cs = StagingChangesetService.find_active_staging_changeset(
            ctx.db,
            family_id=ctx.family_id,
            run_id=ctx.run_id,
        )
        if active_cs is None:
            raise LookupError("当前运行没有活跃的暂存变更篮。")
        staged_drafts = StagingChangesetService.load_changeset_drafts(
            ctx.db,
            family_id=ctx.family_id,
            changeset_id=active_cs.id,
        )
        target_draft = StagingChangesetService._resolve_staged_target(
            staged_drafts,
            item_draft_id=item_draft_id,
            seq=seq,
            draft_type=draft_type,
        )
        item_payload = validate_draft_media_attachments(
            ctx.db,
            family_id=ctx.family_id,
            draft_type=target_draft.draft_type,
            payload=copy.deepcopy(item_payload),
            current_attachments=ctx.current_message_attachments,
        )
    return StagingChangesetService.update_staged_item(
        ctx.db,
        family_id=ctx.family_id,
        user_id=ctx.user_id,
        run_id=ctx.run_id,
        item_draft_id=item_draft_id,
        seq=seq,
        draft_type=draft_type,
        payload=item_payload,
        selected_for_commit=selected,
        temp_ref_key=temp_ref_key,
        depends_on_refs=depends_on_refs,
    )


def changeset_remove_item(ctx: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    if ctx.db is None or not ctx.run_id:
        raise ValueError("changeset.remove_item 需要活跃运行上下文。")
    item_draft_id = str(payload.get("itemDraftId") or payload.get("item_draft_id") or "").strip() or None
    raw_seq = payload.get("seq")
    seq = int(raw_seq) if isinstance(raw_seq, int) and not isinstance(raw_seq, bool) else None
    return StagingChangesetService.remove_staged_item(
        ctx.db,
        family_id=ctx.family_id,
        user_id=ctx.user_id,
        run_id=ctx.run_id,
        item_draft_id=item_draft_id,
        seq=seq,
    )


def changeset_submit(ctx: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    if ctx.db is None or not ctx.run_id or not ctx.conversation_id:
        raise ValueError("changeset.submit 需要活跃会话与运行上下文。")
    from sqlalchemy import select
    from app.models.domain import AIRunSteerMessage

    pending_steer_id = ctx.db.scalar(
        select(AIRunSteerMessage.id)
        .where(
            AIRunSteerMessage.family_id == ctx.family_id,
            AIRunSteerMessage.run_id == ctx.run_id,
            AIRunSteerMessage.status == "queued",
        )
        .limit(1)
    )
    if pending_steer_id is not None:
        return {
            "submitted": False,
            "reason": "pending_steer",
            "message": "检测到用户刚发送了新的补充指令，请先读取下一轮注入的补充指令并更新变更篮后再提交。",
        }
    title = str(payload.get("title") or "").strip() or None
    summary = str(payload.get("summary") or "").strip() or None
    changeset, approval, drafts = StagingChangesetService.submit_changeset_for_approval(
        ctx.db,
        family_id=ctx.family_id,
        user_id=ctx.user_id,
        conversation_id=ctx.conversation_id,
        run_id=ctx.run_id,
        title=title,
        summary=summary,
    )
    return {
        "submitted": True,
        "changesetId": changeset.id,
        "changesetVersion": int(changeset.version or 1),
        "approvalId": approval.id,
        "bundleKind": changeset.bundle_kind,
        "title": changeset.title,
        "summary": changeset.summary,
        "itemCount": len(drafts),
        "draftIds": [d.id for d in drafts],
    }


def register_changeset_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolDefinition(
            name="changeset.update_item",
            display_name="更新暂存方案项",
            description=(
                "原位更新当前组合变更篮（Staging Changeset）中的某一条暂存草稿（例如收到用户运行中补充指令后调整某天菜谱或份数），"
                "并立即重跑 Dry-Run 诊断而不中断当前对话轮次。"
            ),
            permission="ai:control",
            side_effect="control",
            concurrency_mode="serial_stateful",
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "itemDraftId": {"type": "string", "description": "暂存草稿项 ID（优先使用）"},
                    "seq": {"type": "integer", "minimum": 1, "description": "暂存草稿序号（从 1 开始）"},
                    "draftType": {
                        "type": "string",
                        "enum": sorted(ALLOWED_DAG_BUNDLE_DRAFT_TYPES),
                        "description": "当变更篮中同类型草稿唯一时，可按草稿类型定位",
                    },
                    "payload": {
                        "type": "object",
                        "description": "更新后的内部草稿对象（即对应 create_draft 的 arguments.draft 内容，不要再包一层 draft 键）",
                    },
                    "selected": {"type": "boolean", "description": "是否默认勾选提交"},
                    "tempRefKey": {"type": ["string", "null"], "description": "可选：更新该项的临时产出引用键"},
                    "dependsOnRefs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：更新该项依赖的前置引用键列表",
                    },
                },
            },
            output_schema={
                "type": "object",
                "properties": {
                    "updated": {"type": "boolean"},
                    "changesetId": {"type": "string"},
                    "changesetVersion": {"type": "integer"},
                    "itemDraftId": {"type": "string"},
                    "dryRunStatus": {"type": "string", "enum": ["valid", "warning", "error"]},
                    "diagnostics": {"type": "array", "items": {"type": "object"}},
                },
            },
            handler=changeset_update_item,
            allow_strict_mode=False,
        )
    )
    registry.register(
        ToolDefinition(
            name="changeset.remove_item",
            display_name="移除暂存方案项",
            description="从当前组合变更篮中移除某一条不再需要的暂存草稿。",
            permission="ai:control",
            side_effect="control",
            concurrency_mode="serial_stateful",
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "itemDraftId": {"type": "string", "description": "暂存草稿项 ID"},
                    "seq": {"type": "integer", "minimum": 1, "description": "暂存草稿序号"},
                },
            },
            output_schema={
                "type": "object",
                "properties": {
                    "removed": {"type": "boolean"},
                    "changesetId": {"type": "string"},
                    "changesetVersion": {"type": "integer"},
                    "remainingItemCount": {"type": "integer"},
                },
            },
            handler=changeset_remove_item,
        )
    )
    registry.register(
        ToolDefinition(
            name="changeset.submit",
            display_name="提交组合方案单",
            description=(
                "将当前组合变更篮中暂存的全部草稿（如食材档案、菜谱、餐食计划、待买清单等，含 $ref 依赖链）"
                "打包为一张统一组合方案单（AIApprovalRequest）提交给用户一次确认。"
                "若本轮开启了 plan.update 任务进度清单，调用本工具前（或同轮先于本工具）务必先调用 plan.update "
                "将已完成的核查与起草/暂存步骤更新为 completed，并将等待用户确认步骤保持为 in_progress。"
                "提交后当前任务将进入等待确认状态。"
            ),
            permission="ai:control",
            side_effect="control",
            concurrency_mode="serial_stateful",
            requires_confirmation=False,
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string", "maxLength": 120, "description": "可选：组合方案单标题"},
                    "summary": {"type": "string", "maxLength": 500, "description": "可选：组合方案单摘要"},
                },
            },
            output_schema={
                "type": "object",
                "properties": {
                    "submitted": {"type": "boolean"},
                    "changesetId": {"type": "string"},
                    "changesetVersion": {"type": "integer"},
                    "approvalId": {"type": "string"},
                    "itemCount": {"type": "integer"},
                },
            },
            handler=changeset_submit,
        )
    )
