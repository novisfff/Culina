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

OFFLOAD_TOKEN_THRESHOLD = 500
OFFLOAD_RECENT_STEP_WINDOW = 4
OFFLOAD_WATERMARK_BATCH = 4
OFFLOAD_FORCE_TOKEN_WATERMARK = 2500

_SUMMARY_LIST_LABELS: tuple[tuple[str, str], ...] = (
    ("availableHighlights", "可用库存"),
    ("availableItems", "可用库存"),
    ("expiringItems", "临期项"),
    ("expiringSoon", "临期项"),
    ("lowStockItems", "低库存"),
    ("lowStock", "低库存"),
    ("openShoppingItems", "待买项"),
    ("recentMeals", "近期餐食"),
    ("upcomingPlans", "近期计划"),
    ("items", "条目"),
    ("recipes", "菜谱"),
    ("foods", "食物"),
    ("ingredients", "食材"),
    ("plans", "餐食计划"),
    ("mealPlans", "餐食计划"),
    ("shortages", "缺料"),
    ("matches", "匹配项"),
    ("candidates", "候选项"),
    ("results", "结果"),
    ("entries", "记录"),
)

_SUMMARY_NESTED_COUNT_LABELS: tuple[tuple[str, str], ...] = (
    ("availableCount", "可用库存"),
    ("expiringCount", "临期项"),
    ("lowStockCount", "低库存"),
    ("pendingCount", "待买项"),
)


def summarize_tool_result(tool_name: str | None, output: Any) -> str:
    """Build a deterministic zero-LLM summary (<=500 chars) for Tier-1 tape offloading."""
    label = str(tool_name or "tool").strip() or "tool"
    if not isinstance(output, dict):
        text = str(output or "").strip()
        return (f"{label}: {text}" if text else f"{label} 执行完成")[:500]
    direct_summary = str(output.get("summary") or "").strip()
    if direct_summary:
        return direct_summary[:500]
    parts: list[str] = []
    card = output.get("card")
    if isinstance(card, dict):
        card_title = str(card.get("title") or "").strip()
        if card_title:
            parts.append(card_title)
    seen_labels: set[str] = set()
    for key, cn_label in _SUMMARY_LIST_LABELS:
        val = output.get(key)
        if isinstance(val, list) and cn_label not in seen_labels:
            parts.append(f"{cn_label} {len(val)} 条")
            seen_labels.add(cn_label)
    for nested_key in ("inventory", "pendingShopping", "shopping", "mealPlans", "meals", "snapshot"):
        nested = output.get(nested_key)
        if not isinstance(nested, dict):
            continue
        for count_key, cn_label in _SUMMARY_NESTED_COUNT_LABELS:
            cval = nested.get(count_key)
            if isinstance(cval, int) and not isinstance(cval, bool) and cn_label not in seen_labels:
                parts.append(f"{cn_label} {cval} 条")
                seen_labels.add(cn_label)
        for key, cn_label in _SUMMARY_LIST_LABELS:
            val = nested.get(key)
            if isinstance(val, list) and cn_label not in seen_labels:
                parts.append(f"{cn_label} {len(val)} 条")
                seen_labels.add(cn_label)
    if not parts:
        for count_key in ("totalCount", "total", "count", "itemCount"):
            if isinstance(output.get(count_key), int):
                parts.append(f"共 {output[count_key]} 条")
                break
    if not parts:
        visible_keys = [str(k) for k in output.keys() if not str(k).startswith("_")][:6]
        if visible_keys:
            parts.append(f"包含字段: {', '.join(visible_keys)}")
        else:
            parts.append("执行完成")
    return f"{label}（{'，'.join(parts[:6])}）"[:500]


def compute_offload_watermark(
    entries: Sequence[AIRunTapeEntry | TapeEntrySnapshot],
    *,
    current_step_index: int,
    previous_offload_through_step: int = 0,
    recent_step_window: int = OFFLOAD_RECENT_STEP_WINDOW,
    batch_size: int = OFFLOAD_WATERMARK_BATCH,
    token_threshold: int = OFFLOAD_TOKEN_THRESHOLD,
    force_token_watermark: int = OFFLOAD_FORCE_TOKEN_WATERMARK,
) -> int:
    """Compute a monotonic batch-quantized offload watermark (Spec §5.3).

    Keeps the most recent `recent_step_window` steps verbatim, and advances the
    offload boundary only in batches of `batch_size` steps (or immediately when
    eligible older read outputs exceed `force_token_watermark`) so KV prefix
    caches remain byte-stable across consecutive steps.
    """
    prev = max(0, int(previous_offload_through_step or 0))
    candidate_cutoff = max(0, int(current_step_index) - max(1, int(recent_step_window)))
    if candidate_cutoff <= prev:
        return prev
    eligible_tokens = sum(
        int(entry.token_estimate or 0)
        for entry in entries
        if entry.entry_type == "tool_result"
        and bool(entry.is_offloadable)
        and prev < int(entry.step_index) <= candidate_cutoff
        and int(entry.token_estimate or 0) > int(token_threshold)
    )
    if eligible_tokens <= 0:
        return prev
    if (
        candidate_cutoff >= prev + max(1, int(batch_size))
        or eligible_tokens >= max(1, int(force_token_watermark))
    ):
        return candidate_cutoff
    return prev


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

    staged_draft = db.scalar(
        select(AITaskDraft).where(
            AITaskDraft.family_id == family_id,
            AITaskDraft.source_run_id == run_id,
            AITaskDraft.source_tool_call_id == tool_call_id,
        )
    )
    if staged_draft is not None and staged_draft.changeset_id:
        return {
            "recoveredFrom": "ai_task_draft",
            "staged": True,
            "changesetId": staged_draft.changeset_id,
            "itemDraftId": staged_draft.id,
            "draftId": staged_draft.id,
            "draftType": staged_draft.draft_type,
            "seq": int(staged_draft.changeset_seq or 1),
            "status": staged_draft.status,
            "dryRunStatus": staged_draft.dry_run_status or "valid",
            "diagnostics": list(staged_draft.dry_run_diagnostics or []),
            "version": int(staged_draft.version or 1),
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


def append_tape_entries(
    db: Session,
    *,
    family_id: str,
    run_id: str,
    conversation_id: str | None,
    step_index: int,
    entries: Sequence[dict[str, Any]],
) -> list[AIRunTapeEntry]:
    """Append a batch of tape entries in one `AIAgentRun FOR UPDATE` lock + single flush.

    Deduplicates `tool_call_id` both against existing DB rows (via a single batched
    `IN (...)` query) and within the incoming batch itself so duplicate call IDs
    return the first persisted row idempotently without wasting sequence numbers.
    """
    if not entries:
        return []
    for item in entries:
        entry_type = str(item.get("entry_type") or "")
        role = str(item.get("role") or "")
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

    tool_call_ids = sorted(
        {
            str(item["tool_call_id"])
            for item in entries
            if item.get("tool_call_id")
        }
    )
    existing_by_tool_call_id: dict[str, AIRunTapeEntry] = {}
    if tool_call_ids:
        for row in db.scalars(
            select(AIRunTapeEntry).where(
                AIRunTapeEntry.family_id == family_id,
                AIRunTapeEntry.run_id == run_id,
                AIRunTapeEntry.tool_call_id.in_(tool_call_ids),
            )
        ):
            if row.tool_call_id and row.tool_call_id not in existing_by_tool_call_id:
                existing_by_tool_call_id[row.tool_call_id] = row

    has_approval_outcome = any(
        str(item.get("entry_type") or "") == "approval_outcome"
        for item in entries
    )
    existing_by_approval_id: dict[str, AIRunTapeEntry] = {}
    if has_approval_outcome:
        for row in db.scalars(
            select(AIRunTapeEntry).where(
                AIRunTapeEntry.family_id == family_id,
                AIRunTapeEntry.run_id == run_id,
                AIRunTapeEntry.entry_type == "approval_outcome",
            )
        ):
            if isinstance(row.content_json, dict):
                aid = str(row.content_json.get("approvalId") or "").strip()
                if aid and aid not in existing_by_approval_id:
                    existing_by_approval_id[aid] = row

    persisted: list[AIRunTapeEntry] = []
    added_any = False
    next_seq = int(run.next_tape_seq or 0)
    now = utcnow()
    for item in entries:
        entry_type = str(item["entry_type"])
        role = str(item["role"])
        raw_tool_call_id = item.get("tool_call_id")
        tool_call_id_str = str(raw_tool_call_id) if raw_tool_call_id else None
        if tool_call_id_str and tool_call_id_str in existing_by_tool_call_id:
            persisted.append(existing_by_tool_call_id[tool_call_id_str])
            continue
        content_json = item.get("content_json") or {}
        approval_id = (
            str(content_json.get("approvalId") or "").strip()
            if entry_type == "approval_outcome" and isinstance(content_json, dict)
            else ""
        )
        if approval_id and approval_id in existing_by_approval_id:
            persisted.append(existing_by_approval_id[approval_id])
            continue

        next_seq += 1
        encoded_content = jsonable_encoder(content_json)
        tool_name = item.get("tool_name")
        summary_text = item.get("summary_text")
        entry = AIRunTapeEntry(
            id=create_id("tape"),
            family_id=family_id,
            run_id=run_id,
            conversation_id=conversation_id,
            seq=next_seq,
            step_index=max(0, int(step_index)),
            entry_type=entry_type,
            role=role,
            tool_call_id=tool_call_id_str,
            tool_name=str(tool_name)[:120] if tool_name else None,
            content_json=encoded_content,
            summary_text=str(summary_text)[:500] if summary_text else None,
            token_estimate=estimate_json_tokens(encoded_content),
            is_offloadable=bool(item.get("is_offloadable", False)),
            created_at=now,
        )
        db.add(entry)
        added_any = True
        persisted.append(entry)
        if tool_call_id_str:
            existing_by_tool_call_id[tool_call_id_str] = entry
        if approval_id:
            existing_by_approval_id[approval_id] = entry

    if added_any:
        run.next_tape_seq = next_seq
        db.flush()
    return persisted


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


def project_tape_to_messages(
    entries: Sequence[AIRunTapeEntry | TapeEntrySnapshot],
    *,
    offload_through_step: int = 0,
    offload_token_threshold: int = OFFLOAD_TOKEN_THRESHOLD,
) -> list[dict[str, Any]]:
    """Project persisted Tape entries into canonical multi-turn messages for `SingleTurnModelProvider`.

    Defers any user-side entries (`steer_input`, `approval_outcome`, `human_input_outcome`,
    `system_note`) that arrive while an `assistant_turn` still has unmatched `tool_call_id`s
    so the projected transcript never inserts a `role=user` message between an assistant
    tool_calls message and its corresponding `role=tool` results.

    When `offload_through_step > 0`, older large offloadable `tool_result` entries
    (`step_index <= offload_through_step` and `token_estimate > offload_token_threshold`)
    are folded into compact pointer digests referencing `workspace.read_tape_entry(seq=...)`.
    """
    messages: list[dict[str, Any]] = []
    pending_tool_call_ids: set[str] = set()
    deferred_user_messages: list[dict[str, Any]] = []
    resolved_offload_step = max(0, int(offload_through_step or 0))
    resolved_token_threshold = max(0, int(offload_token_threshold or 0))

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
            should_offload = (
                entry.entry_type == "tool_result"
                and resolved_offload_step > 0
                and int(entry.step_index) <= resolved_offload_step
                and bool(entry.is_offloadable)
                and int(entry.token_estimate or 0) > resolved_token_threshold
            )
            if should_offload:
                summary = (str(entry.summary_text or "").strip()) or summarize_tool_result(
                    entry.tool_name or model_name,
                    output,
                )
                projected_output: Any = {
                    "_offloaded": True,
                    "tapeSeq": int(entry.seq),
                    "tool": str(entry.tool_name or model_name),
                    "summary": summary,
                    "hint": f"如需完整原数据可调用 workspace.read_tape_entry(seq={int(entry.seq)})",
                }
            else:
                projected_output = output
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "name": model_name,
                    "content": json.dumps(projected_output, ensure_ascii=False, default=str),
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
