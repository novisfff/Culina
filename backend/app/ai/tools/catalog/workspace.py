from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select

from app.services.ai_contracts.errors import ToolExecutionError
from app.ai.observability import error_codes
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.common import register_tool
from app.ai.tools.registry import ToolRegistry
from app.models.domain import AIApprovalRequest, AIRunTapeEntry, AITaskDraft
from app.services.ai_contracts.status import normalize_draft_status


WORKSPACE_READ_ARTIFACT_INPUT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id"],
    "properties": {
        "id": {
            "type": "string",
            "minLength": 1,
            "description": "当前会话已持久化的历史草稿 ID（sourceDraftId）或审批 ID（sourceApprovalId）；禁止传 in_run:* 或普通业务实体 ID。",
        },
        "kind": {
            "type": ["string", "null"],
            "enum": ["draft", "approval", None],
            "description": "可选：限定查询类型（draft=草稿，approval=审批）；省略时自动先查 draft 再查 approval。",
        },
    },
}
WORKSPACE_READ_ARTIFACT_OUTPUT = {
    "type": "object",
    "additionalProperties": True,
    "required": ["artifact"],
    "properties": {
        "artifact": {"type": "object", "additionalProperties": True},
    },
}


def workspace_read_artifact(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    artifact_id = str(payload.get("id") or "").strip()
    kind = str(payload.get("kind") or "").strip()
    if not artifact_id:
        raise ToolExecutionError("artifact id 不能为空", code=error_codes.TOOL_INPUT_VALIDATION_FAILED)
    if kind not in {"", "draft", "approval"}:
        raise ToolExecutionError(
            "artifact kind 只能是 draft 或 approval",
            code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
        )

    if kind in {"", "draft"}:
        draft = context.db.scalar(
            select(AITaskDraft).where(
                AITaskDraft.family_id == context.family_id,
                AITaskDraft.conversation_id == context.conversation_id,
                AITaskDraft.id == artifact_id,
            )
        )
        if draft is not None:
            return {"artifact": _serialize_draft_artifact(draft)}
        if kind == "draft":
            raise ToolExecutionError(
                "草稿不存在或不属于当前会话（请传持久化的 sourceDraftId，不要传 in_run:* 或业务实体 ID）",
                code="unknown_entity_id",
            )

    approval = context.db.scalar(
        select(AIApprovalRequest).where(
            AIApprovalRequest.family_id == context.family_id,
            AIApprovalRequest.conversation_id == context.conversation_id,
            AIApprovalRequest.id == artifact_id,
        )
    )
    if approval is not None:
        return {"artifact": _serialize_approval_artifact(approval)}
    raise ToolExecutionError(
        "artifact 不存在或不属于当前会话（请传持久化的 sourceDraftId 或 sourceApprovalId，不要传 in_run:* 或业务实体 ID）",
        code="unknown_entity_id",
    )


def _serialize_draft_artifact(draft: AITaskDraft) -> dict[str, Any]:
    return {
        "kind": "draft",
        "id": draft.id,
        "conversationId": draft.conversation_id,
        "messageId": draft.message_id,
        "runId": draft.source_run_id,
        "draftType": draft.draft_type,
        "payload": draft.payload,
        "previewSummary": draft.preview_summary,
        "status": normalize_draft_status(draft.status),
        "version": draft.version,
        "schemaVersion": draft.schema_version,
        "validationErrors": draft.validation_errors,
        "metadata": draft.ai_metadata,
        "createdAt": draft.created_at.isoformat() if draft.created_at is not None else None,
        "updatedAt": draft.updated_at.isoformat() if draft.updated_at is not None else None,
    }


def _serialize_approval_artifact(approval: AIApprovalRequest) -> dict[str, Any]:
    request_payload = approval.request_payload or {}
    return {
        "kind": "approval",
        "id": approval.id,
        "conversationId": approval.conversation_id,
        "messageId": approval.message_id,
        "runId": approval.run_id,
        "draftId": approval.draft_id,
        "draftVersion": approval.draft_version,
        "draftSchemaVersion": approval.draft_schema_version,
        "approvalType": approval.approval_type,
        "status": approval.status,
        "title": request_payload.get("title", ""),
        "instruction": request_payload.get("instruction", ""),
        "fieldSchema": approval.field_schema,
        "initialValues": approval.initial_values,
        "submittedValues": approval.submitted_values,
        "decision": approval.decision,
        "comment": approval.comment,
        "resolvedAt": approval.resolved_at.isoformat() if approval.resolved_at is not None else None,
        "createdAt": approval.created_at.isoformat() if approval.created_at is not None else None,
        "updatedAt": approval.updated_at.isoformat() if approval.updated_at is not None else None,
    }


WORKSPACE_READ_TAPE_ENTRY_INPUT = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "seq": {
            "type": ["integer", "null"],
            "minimum": 1,
            "description": "要回读的已卸载工具记录序号（对应指针中的 tapeSeq，必填 seq 或 tapeSeq 之一）。",
        },
        "tapeSeq": {
            "type": ["integer", "null"],
            "minimum": 1,
            "description": "seq 的兼容别名（对应 `_offloaded: true` 指针中的 tapeSeq）。",
        },
        "offset": {
            "type": ["integer", "null"],
            "minimum": 0,
            "description": "可选：字符分页起始偏移量，默认 0。",
        },
        "maxChars": {
            "type": ["integer", "null"],
            "minimum": 200,
            "maximum": 32000,
            "description": "可选：单次最大返回字符数，默认 16000。",
        },
    },
}
WORKSPACE_READ_TAPE_ENTRY_OUTPUT = {
    "type": "object",
    "additionalProperties": True,
    "required": ["tapeSeq", "stepIndex", "tool", "truncated", "totalChars"],
    "properties": {
        "tapeSeq": {"type": "integer"},
        "stepIndex": {"type": "integer"},
        "tool": {"type": ["string", "null"]},
        "summary": {"type": ["string", "null"]},
        "output": {},
        "outputExcerpt": {"type": ["string", "null"]},
        "offset": {"type": "integer"},
        "nextOffset": {"type": ["integer", "null"]},
        "truncated": {"type": "boolean"},
        "totalChars": {"type": "integer"},
    },
}


def workspace_read_tape_entry(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    raw_seq = payload.get("seq") if payload.get("seq") is not None else payload.get("tapeSeq")
    if isinstance(raw_seq, bool) or not isinstance(raw_seq, int) or raw_seq < 1:
        raise ToolExecutionError(
            "tape seq 必须是大于 0 的整数（请传 `_offloaded: true` 指针中的 tapeSeq）",
            code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
        )
    raw_offset = payload.get("offset")
    offset = 0
    if raw_offset is not None:
        if isinstance(raw_offset, bool) or not isinstance(raw_offset, int) or raw_offset < 0:
            raise ToolExecutionError(
                "offset 必须是大于等于 0 的整数",
                code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
            )
        offset = raw_offset
    raw_max_chars = payload.get("maxChars")
    max_chars = 16000
    if raw_max_chars is not None:
        if isinstance(raw_max_chars, bool) or not isinstance(raw_max_chars, int):
            raise ToolExecutionError(
                "maxChars 必须是整数",
                code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
            )
        max_chars = max(200, min(32000, raw_max_chars))
    if not context.run_id:
        raise ValueError("当前上下文缺少运行任务 ID，无法回读执行记录")

    entry = context.db.scalar(
        select(AIRunTapeEntry).where(
            AIRunTapeEntry.family_id == context.family_id,
            AIRunTapeEntry.run_id == context.run_id,
            AIRunTapeEntry.seq == raw_seq,
        )
    )
    if entry is None:
        raise ToolExecutionError(
            f"当前运行任务中不存在序号为 {raw_seq} 的执行记录；仅当上下文出现 `_offloaded: true` 指针时才调用本工具。",
            code="unknown_entity_id",
        )
    if context.conversation_id and entry.conversation_id and entry.conversation_id != context.conversation_id:
        raise ToolExecutionError("执行记录不属于当前会话", code="family_scope_violation")
    if entry.entry_type != "tool_result" or not bool(entry.is_offloadable):
        raise ValueError("仅允许回读可卸载的只读工具结果记录；无 `_offloaded: true` 指针时不要调用本工具。")

    content = entry.content_json if isinstance(entry.content_json, dict) else {}
    output = content.get("output")
    serialized = json.dumps(output, ensure_ascii=False, default=str)
    total_chars = len(serialized)
    if offset > 0 or total_chars > max_chars:
        excerpt = serialized[offset : offset + max_chars]
        end_pos = offset + len(excerpt)
        truncated = end_pos < total_chars
        return {
            "tapeSeq": int(entry.seq),
            "stepIndex": int(entry.step_index),
            "tool": entry.tool_name,
            "summary": entry.summary_text,
            "output": None,
            "outputExcerpt": excerpt,
            "offset": offset,
            "nextOffset": end_pos if truncated else None,
            "truncated": truncated,
            "totalChars": total_chars,
        }
    return {
        "tapeSeq": int(entry.seq),
        "stepIndex": int(entry.step_index),
        "tool": entry.tool_name,
        "summary": entry.summary_text,
        "output": output,
        "offset": 0,
        "nextOffset": None,
        "truncated": False,
        "totalChars": total_chars,
    }


def register_workspace_tools(registry: ToolRegistry) -> None:
    register_tool(
        registry,
        name="workspace.read_artifact",
        display_name="工作台上下文详情",
        description=(
            "按 ID 读取当前家庭、当前会话中已持久化的完整 AI 草稿（sourceDraftId）或审批（sourceApprovalId）详情。"
            "默认上下文只提供摘要索引；需要复用历史草稿明细时调用，禁止传 in_run:* 临时 ID 或普通业务实体 ID。"
            "复用历史草稿重建新草稿时只保留目标 create_draft 的输入字段，不要回传 before/impact/summary/source 等只读字段。"
        ),
        side_effect="read",
        handler=workspace_read_artifact,
        input_schema=WORKSPACE_READ_ARTIFACT_INPUT,
        output_schema=WORKSPACE_READ_ARTIFACT_OUTPUT,
        requires_followup=True,
        followup_hint="读取历史 artifact 后必须说明可复用内容、请求补充信息，或继续生成/调整草稿。",
    )
    register_tool(
        registry,
        name="workspace.read_tape_entry",
        display_name="回读已卸载的工具结果",
        description=(
            "按 tapeSeq 回读当前运行任务中因大体积已被卸载折叠的原始只读工具输出。"
            "仅当上下文中出现 `_offloaded: true` 指针且需要查阅完整原始明细时调用。"
        ),
        side_effect="read",
        concurrency_mode="parallel_safe",
        handler=workspace_read_tape_entry,
        input_schema=WORKSPACE_READ_TAPE_ENTRY_INPUT,
        output_schema=WORKSPACE_READ_TAPE_ENTRY_OUTPUT,
    )
