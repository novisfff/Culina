"""Persistent internal execution tape (`ai_run_tape_entries`) for AgentLoopEngine.

This module strictly imports only allowlisted AI harness ORM models so the
execution plane never couples directly to business domain tables.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import json
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.utils import create_id, utcnow
from app.models.domain import AIAgentRun, AIOperation, AIRunTapeEntry, AITaskDraft

TAPE_ENTRY_TYPES = frozenset(
    {
        "user_input",
        "assistant_turn",
        "tool_result",
        "skill_injection",
        "steer_input",
        "approval_outcome",
        "human_input_outcome",
        "system_note",
    }
)

TAPE_ROLES = frozenset({"user", "assistant", "tool", "system_note"})


@dataclass(frozen=True, slots=True)
class TapeEntrySnapshot:
    """Detached, immutable value projection of an `AIRunTapeEntry` row.

    Safe to hold across short transaction boundaries even under `SessionLocal`
    with `expire_on_commit=True`.
    """

    id: str
    seq: int
    step_index: int
    entry_type: str
    role: str
    tool_call_id: str | None
    tool_name: str | None
    content_json: dict[str, Any]
    summary_text: str | None
    token_estimate: int
    is_offloadable: bool


def snapshot_tape_entry(entry: AIRunTapeEntry) -> TapeEntrySnapshot:
    content = dict(entry.content_json) if isinstance(entry.content_json, dict) else {}
    return TapeEntrySnapshot(
        id=str(entry.id),
        seq=int(entry.seq),
        step_index=int(entry.step_index),
        entry_type=str(entry.entry_type),
        role=str(entry.role),
        tool_call_id=str(entry.tool_call_id) if entry.tool_call_id else None,
        tool_name=str(entry.tool_name) if entry.tool_name else None,
        content_json=content,
        summary_text=str(entry.summary_text) if entry.summary_text else None,
        token_estimate=int(entry.token_estimate or 0),
        is_offloadable=bool(entry.is_offloadable),
    )


def estimate_json_tokens(value: Any) -> int:
    if value is None:
        return 0
    raw = json.dumps(jsonable_encoder(value), ensure_ascii=False, separators=(",", ":"), default=str)
    if not raw or raw in {"{}", "[]", '""'}:
        return 0
    return max(1, (len(raw) + 3) // 4)


def load_run_tape(
    db: Session,
    *,
    family_id: str,
    run_id: str,
) -> list[AIRunTapeEntry]:
    return list(
        db.scalars(
            select(AIRunTapeEntry)
            .where(
                AIRunTapeEntry.family_id == family_id,
                AIRunTapeEntry.run_id == run_id,
            )
            .order_by(AIRunTapeEntry.seq.asc())
        )
    )


def load_run_tape_snapshots(
    db: Session,
    *,
    family_id: str,
    run_id: str,
) -> list[TapeEntrySnapshot]:
    return [
        snapshot_tape_entry(entry)
        for entry in load_run_tape(db, family_id=family_id, run_id=run_id)
    ]


def load_tape_entry_by_seq(
    db: Session,
    *,
    family_id: str,
    run_id: str,
    seq: int,
) -> AIRunTapeEntry | None:
    return db.scalar(
        select(AIRunTapeEntry).where(
            AIRunTapeEntry.family_id == family_id,
            AIRunTapeEntry.run_id == run_id,
            AIRunTapeEntry.seq == int(seq),
        )
    )


def find_existing_tool_result(
    db: Session,
    *,
    family_id: str,
    run_id: str,
    tool_call_id: str,
) -> AIRunTapeEntry | None:
    if not tool_call_id:
        return None
    return db.scalar(
        select(AIRunTapeEntry).where(
            AIRunTapeEntry.family_id == family_id,
            AIRunTapeEntry.run_id == run_id,
            AIRunTapeEntry.tool_call_id == tool_call_id,
        )
    )


_INTERNAL_OPERATION_RESULT_KEYS = frozenset(
    {
        "revert_context",
        "revert_adapter_key",
        "revertContext",
        "revertAdapterKey",
    }
)


def _sanitize_operation_result(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return {
        str(k): v
        for k, v in raw.items()
        if str(k) not in _INTERNAL_OPERATION_RESULT_KEYS and not str(k).startswith("_")
    }


def find_existing_side_effect_receipt(
    db: Session,
    *,
    family_id: str,
    run_id: str,
    tool_call_id: str,
) -> dict[str, Any] | None:
    """Look up durable draft/operation receipts for `(run_id, tool_call_id)` on crash recovery.

    Prevents duplicate business writes or duplicate drafts if a worker crashed
    after committing a side effect (Breakpoint 2 / Breakpoint 3) before writing
    the `tool_result` entry to Tape. Strips internal revert snapshots so private
    operational metadata is never serialized back to the model.
    """
    if not tool_call_id:
        return None
    operation = db.scalar(
        select(AIOperation).where(
            AIOperation.family_id == family_id,
            AIOperation.run_id == run_id,
            AIOperation.idempotency_key == f"tool_call:{run_id}:{tool_call_id}",
        )
    )
    if operation is not None:
        return {
            "recoveredFrom": "ai_operation",
            "operationId": operation.id,
            "status": operation.status,
            "operationType": operation.operation_type,
            "businessEntityType": operation.business_entity_type,
            "businessEntityIds": list(operation.business_entity_ids or []),
            "result": _sanitize_operation_result(operation.result_json),
        }

    drafts = list(
        db.scalars(
            select(AITaskDraft)
            .where(
                AITaskDraft.family_id == family_id,
                AITaskDraft.source_run_id == run_id,
            )
            .order_by(AITaskDraft.created_at.desc(), AITaskDraft.id.desc())
        )
    )
    for draft in drafts:
        metadata = draft.ai_metadata if isinstance(draft.ai_metadata, dict) else {}
        if str(metadata.get("sourceToolCallId") or "") == tool_call_id:
            linked_operation = db.scalar(
                select(AIOperation)
                .where(
                    AIOperation.family_id == family_id,
                    AIOperation.draft_id == draft.id,
                )
                .order_by(AIOperation.created_at.desc(), AIOperation.id.desc())
            )
            if linked_operation is not None:
                return {
                    "recoveredFrom": "ai_operation",
                    "operationId": linked_operation.id,
                    "draftId": draft.id,
                    "draftType": draft.draft_type,
                    "status": linked_operation.status,
                    "operationType": linked_operation.operation_type,
                    "businessEntityType": linked_operation.business_entity_type,
                    "businessEntityIds": list(linked_operation.business_entity_ids or []),
                    "result": _sanitize_operation_result(linked_operation.result_json),
                }
            return {
                "recoveredFrom": "ai_task_draft",
                "draftId": draft.id,
                "draftType": draft.draft_type,
                "status": draft.status,
                "version": int(draft.version or 1),
                "payload": dict(draft.payload or {}),
            }
    return None


def append_tape_entry(
    db: Session,
    *,
    family_id: str,
    run_id: str,
    conversation_id: str | None,
    step_index: int,
    entry_type: str,
    role: str,
    content_json: dict[str, Any],
    tool_call_id: str | None = None,
    tool_name: str | None = None,
    summary_text: str | None = None,
    is_offloadable: bool = False,
) -> AIRunTapeEntry:
    """Append one durable tape entry in strict run-scoped `seq` order.

    Respects global lock order (§3.6): caller holds `ExecutionFence` (Lease lock
    first), and this function locks `AIAgentRun` FOR UPDATE before allocating
    `next_tape_seq`. When `tool_call_id` is set and already exists for this run,
    returns the existing row idempotently.
    """
    if entry_type not in TAPE_ENTRY_TYPES:
        raise ValueError(f"Unsupported tape entry_type: {entry_type}")
    if role not in TAPE_ROLES:
        raise ValueError(f"Unsupported tape role: {role}")

    if any(isinstance(obj, AIAgentRun) and obj.id == run_id for obj in db.dirty):
        db.flush()
    run = db.scalar(
        select(AIAgentRun)
        .where(
            AIAgentRun.id == run_id,
            AIAgentRun.family_id == family_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None:
        raise LookupError(f"AI agent run not found for tape append: {run_id}")

    if tool_call_id:
        existing = find_existing_tool_result(
            db,
            family_id=family_id,
            run_id=run_id,
            tool_call_id=tool_call_id,
        )
        if existing is not None:
            return existing

    if entry_type == "approval_outcome":
        approval_id = str((content_json or {}).get("approvalId") or "").strip()
        if approval_id:
            existing_outcomes = list(
                db.scalars(
                    select(AIRunTapeEntry).where(
                        AIRunTapeEntry.family_id == family_id,
                        AIRunTapeEntry.run_id == run_id,
                        AIRunTapeEntry.entry_type == "approval_outcome",
                    )
                )
            )
            for row in existing_outcomes:
                if isinstance(row.content_json, dict) and str(row.content_json.get("approvalId") or "") == approval_id:
                    return row

    next_seq = int(run.next_tape_seq or 0) + 1
    run.next_tape_seq = next_seq
    encoded_content = jsonable_encoder(content_json or {})
    entry = AIRunTapeEntry(
        id=create_id("tape"),
        family_id=family_id,
        run_id=run_id,
        conversation_id=conversation_id,
        seq=next_seq,
        step_index=max(0, int(step_index)),
        entry_type=entry_type,
        role=role,
        tool_call_id=tool_call_id,
        tool_name=tool_name[:120] if tool_name else None,
        content_json=encoded_content,
        summary_text=summary_text[:500] if summary_text else None,
        token_estimate=estimate_json_tokens(encoded_content),
        is_offloadable=bool(is_offloadable),
        created_at=utcnow(),
    )
    db.add(entry)
    db.flush()
    return entry


def find_unmatched_assistant_tool_calls(
    entries: Sequence[AIRunTapeEntry | TapeEntrySnapshot],
) -> tuple[int | None, list[dict[str, Any]]]:
    """Return `(step_index, pending_calls)` if the latest `assistant_turn` has unresolved `tool_calls`."""
    resolved_ids = {
        str(entry.tool_call_id)
        for entry in entries
        if entry.tool_call_id and entry.entry_type in {"tool_result", "skill_injection"}
    }
    latest_assistant: AIRunTapeEntry | TapeEntrySnapshot | None = None
    for entry in reversed(entries):
        if entry.entry_type == "assistant_turn":
            latest_assistant = entry
            break
    if latest_assistant is None:
        return None, []
    content = latest_assistant.content_json if isinstance(latest_assistant.content_json, dict) else {}
    raw_calls = content.get("toolCalls")
    if not isinstance(raw_calls, list) or not raw_calls:
        return None, []
    pending = [
        dict(call)
        for call in raw_calls
        if isinstance(call, dict) and str(call.get("id") or "") not in resolved_ids
    ]
    if not pending:
        return None, []
    return int(latest_assistant.step_index), pending


def project_tape_to_messages(entries: Sequence[AIRunTapeEntry | TapeEntrySnapshot]) -> list[dict[str, Any]]:
    """Project persisted Tape entries into canonical multi-turn messages for `SingleTurnModelProvider`.

    Defers any user-side entries (`steer_input`, `approval_outcome`, `human_input_outcome`,
    `system_note`) that arrive while an `assistant_turn` still has unmatched `tool_call_id`s
    so the projected transcript never inserts a `role=user` message between an assistant
    tool_calls message and its corresponding `role=tool` results.
    """
    messages: list[dict[str, Any]] = []
    pending_tool_call_ids: set[str] = set()
    deferred_user_messages: list[dict[str, Any]] = []

    def _flush_deferred() -> None:
        if deferred_user_messages:
            messages.extend(deferred_user_messages)
            deferred_user_messages.clear()

    for entry in entries:
        content = entry.content_json if isinstance(entry.content_json, dict) else {}
        if entry.entry_type == "assistant_turn":
            if not pending_tool_call_ids:
                _flush_deferred()
            msg: dict[str, Any] = {
                "role": "assistant",
                "content": str(content.get("text") or ""),
            }
            reasoning_items = content.get("reasoningItems")
            if isinstance(reasoning_items, list) and reasoning_items:
                msg["reasoning_items"] = list(reasoning_items)
            raw_calls = content.get("toolCalls")
            if isinstance(raw_calls, list) and raw_calls:
                assistant_calls: list[dict[str, Any]] = []
                for call in raw_calls:
                    if not isinstance(call, dict):
                        continue
                    call_id = str(call.get("id") or "")
                    model_name = str(call.get("modelName") or call.get("name") or "")
                    args = call.get("args") if isinstance(call.get("args"), dict) else {}
                    call_entry: dict[str, Any] = {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": model_name,
                            "arguments": json.dumps(args, ensure_ascii=False, default=str),
                        },
                    }
                    if isinstance(call.get("raw"), dict):
                        call_entry["_raw"] = call["raw"]
                    assistant_calls.append(call_entry)
                    if call_id:
                        pending_tool_call_ids.add(call_id)
                if assistant_calls:
                    msg["tool_calls"] = assistant_calls
            messages.append(msg)
        elif entry.entry_type in {"tool_result", "skill_injection"}:
            output = content.get("output")
            model_name = str(content.get("modelName") or entry.tool_name or "")
            tool_call_id = str(entry.tool_call_id or "")
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "name": model_name,
                    "content": json.dumps(output, ensure_ascii=False, default=str),
                }
            )
            if tool_call_id:
                pending_tool_call_ids.discard(tool_call_id)
            if not pending_tool_call_ids:
                _flush_deferred()
        elif entry.entry_type in {"steer_input", "approval_outcome", "human_input_outcome", "system_note"}:
            text = str(content.get("text") or "").strip()
            if not text:
                text = json.dumps(content, ensure_ascii=False, default=str)
            user_msg = {"role": "user", "content": text}
            if pending_tool_call_ids:
                deferred_user_messages.append(user_msg)
            else:
                messages.append(user_msg)
    _flush_deferred()
    return messages
