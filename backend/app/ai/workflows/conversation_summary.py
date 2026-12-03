"""Cross-turn incremental conversation summary with strict audience isolation (Spec §5.3 & §8.2).

Compacts older completed messages (outside the recent verbatim window and with
no pending drafts/approvals) into `AIConversation.compacted_summary_json` using
the optional `llm:fast` model tier or a zero-cost deterministic extractive
summarizer fallback.

Audience isolation invariant:
- Every summary records `audienceVisibility` matching `conversation.visibility`.
- Consumers (`validated_conversation_summary`) strictly reject any summary whose
  `audienceVisibility` differs from the conversation's current visibility.
- Visibility transitions (`PRIVATE <-> FAMILY`) clear `compacted_summary_json`.
- Only visible `AIMessage` rows from the target conversation are ever summarized;
  `ai_run_tape_entries` and private memories are never read here.
"""

from __future__ import annotations

from collections.abc import Sequence
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.runtime.single_turn import SingleTurnModelProvider, SingleTurnRequest
from app.core.enums import ModelUsageAttributionKind, ModelUsageOperationSource
from app.core.utils import utcnow
from app.models.domain import AIApprovalRequest, AIConversation, AIMessage, AITaskDraft
from app.services.ai_operations.status import (
    DRAFT_PENDING_CONFIRMATION,
    DRAFT_PENDING_RETRY,
    draft_status_values,
)
from app.services.model_usage.types import UsageAttribution

logger = logging.getLogger(__name__)

SUMMARY_SCHEMA_VERSION = 1
SUMMARY_RETAIN_RECENT_MESSAGES = 12
SUMMARY_MIN_COMPACT_BATCH = 4
SUMMARY_MAX_CHARS = 1800

_SUMMARY_SYSTEM_PROMPT = (
    "你是 Culina 家庭饮食助手的对话摘要器。"
    "请把此前已压缩摘要与新增对话合并为一段简洁、客观、可核实的简体中文要点摘要（不超过 400 字）。"
    "要求：\n"
    "1. 只记录用户明确提出的饮食目标、已确认的操作结果、日期/人数/忌口等对话事实；\n"
    "2. 严禁编造未出现的库存、菜谱或健康诊断结论；\n"
    "3. 去掉寒暄和重复措辞，保留最新覆盖旧决定的事实。"
)


def _visibility_value(conversation: AIConversation) -> str:
    vis = getattr(conversation, "visibility", None)
    return str(vis.value if hasattr(vis, "value") else vis or "").strip().lower()


def validated_conversation_summary(conversation: AIConversation | None) -> dict[str, Any] | None:
    """Return `compacted_summary_json` ONLY if well-formed and matching current visibility."""
    if conversation is None:
        return None
    raw = getattr(conversation, "compacted_summary_json", None)
    if not isinstance(raw, dict):
        return None
    expected_visibility = _visibility_value(conversation)
    stored_visibility = str(raw.get("audienceVisibility") or "").strip().lower()
    if not expected_visibility or stored_visibility != expected_visibility:
        return None
    summary_text = str(raw.get("summaryText") or "").strip()
    if not summary_text:
        return None
    try:
        last_pos = int(raw.get("lastCompactedTimelinePosition") or 0)
    except (TypeError, ValueError):
        return None
    if last_pos < 0:
        return None
    return {
        "version": int(raw.get("version") or SUMMARY_SCHEMA_VERSION),
        "audienceVisibility": stored_visibility,
        "summaryText": summary_text,
        "lastCompactedTimelinePosition": last_pos,
        "compactedMessageCount": int(raw.get("compactedMessageCount") or 0),
        "estimatedTokens": int(raw.get("estimatedTokens") or max(1, (len(summary_text) + 3) // 4)),
        "model": str(raw.get("model") or ""),
        "updatedAt": str(raw.get("updatedAt") or ""),
    }


def _truncate_line(text: str, max_len: int) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= max_len:
        return cleaned
    return f"{cleaned[: max_len - 1]}…"


def build_deterministic_conversation_summary(
    *,
    previous_summary: str,
    messages: Sequence[dict[str, Any]],
    max_chars: int = SUMMARY_MAX_CHARS,
) -> str:
    """Merge prior summary and newly compacted visible messages deterministically (0 LLM calls)."""
    lines: list[str] = []
    if previous_summary.strip():
        lines.extend(line.strip() for line in previous_summary.strip().splitlines() if line.strip())

    for msg in messages:
        role = str(msg.get("role") or "user")
        content = str(msg.get("content") or "").strip()
        if not content:
            continue
        if role == "user":
            lines.append(f"- 用户：{_truncate_line(content, 120)}")
        else:
            lines.append(f"- 助手：{_truncate_line(content, 160)}")

    if not lines:
        return ""

    # Preserve newest lines within max_chars budget while dropping oldest overflow cleanly.
    kept: list[str] = []
    total_len = 0
    for line in reversed(lines):
        projected = total_len + len(line) + (1 if kept else 0)
        if projected > max_chars and kept:
            break
        kept.append(line)
        total_len = projected
    kept.reverse()
    return "\n".join(kept)[:max_chars]


def _generate_fast_llm_summary(
    provider: Any,
    *,
    previous_summary: str,
    messages: Sequence[dict[str, Any]],
    usage_attribution: UsageAttribution | None = None,
) -> tuple[str, str] | None:
    transcript_lines = []
    for msg in messages:
        role_label = "用户" if msg.get("role") == "user" else "助手"
        content = _truncate_line(str(msg.get("content") or ""), 240)
        if content:
            transcript_lines.append(f"{role_label}: {content}")
    if not transcript_lines:
        return None

    user_prompt_parts: list[str] = []
    if previous_summary.strip():
        user_prompt_parts.append(f"【此前摘要】\n{previous_summary.strip()}")
    user_prompt_parts.append("【新增待压缩对话】\n" + "\n".join(transcript_lines))
    user_prompt = "\n\n".join(user_prompt_parts)

    raw_provider = getattr(provider, "_provider", provider)
    single_turn = (
        raw_provider
        if isinstance(raw_provider, SingleTurnModelProvider)
        else getattr(raw_provider, "single_turn", None)
    )
    try:
        if isinstance(single_turn, SingleTurnModelProvider):
            result_text = ""
            reported_model = single_turn.model_name
            for event in single_turn.stream_turn(
                SingleTurnRequest(
                    messages=[
                        {"role": "system", "content": _SUMMARY_SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ],
                    tools=[],
                    temperature=0.0,
                    stream=False,
                    usage_attribution=usage_attribution,
                )
            ):
                if event.kind == "turn_completed" and event.result is not None:
                    result_text = str(event.result.text or "").strip()
                    reported_model = str(event.result.reported_model or single_turn.model_name)
            if result_text:
                return result_text[:SUMMARY_MAX_CHARS], reported_model
        elif hasattr(provider, "generate"):
            generated = provider.generate(system=_SUMMARY_SYSTEM_PROMPT, user=user_prompt)
            text = str(getattr(generated, "text", "") or "").strip()
            model = str(getattr(generated, "model", "") or getattr(provider, "model_name", "fast"))
            if text:
                return text[:SUMMARY_MAX_CHARS], model
    except Exception:
        logger.warning("Cross-turn fast LLM summary failed; falling back to deterministic summary", exc_info=True)
    return None


def maybe_compact_conversation_history(
    db: Session,
    *,
    family_id: str,
    conversation_id: str,
    provider_factory: Any | None = None,
    allow_primary_fallback: bool = False,
    retain_recent_messages: int = SUMMARY_RETAIN_RECENT_MESSAGES,
    min_compact_batch: int = SUMMARY_MIN_COMPACT_BATCH,
    release_db_before_llm: bool = False,
) -> dict[str, Any] | None:
    """Incrementally compact older closed messages into `AIConversation.compacted_summary_json`.

    Never compacts messages belonging to the recent verbatim window or messages
    holding pending drafts/approvals. Preserves strict audience isolation and
    concurrency safety by recording `audienceVisibility`, releasing read
    transactions before any optional `llm:fast` call when requested, and
    verifying both visibility and baseline summary state under row lock before
    persisting.
    """
    conversation = db.scalar(
        select(AIConversation).where(
            AIConversation.id == conversation_id,
            AIConversation.family_id == family_id,
        )
    )
    if conversation is None:
        return None
    initial_visibility = _visibility_value(conversation)
    if not initial_visibility:
        return None

    existing = validated_conversation_summary(conversation)
    prev_last_pos = int(existing["lastCompactedTimelinePosition"]) if existing else 0
    prev_updated_at = str(existing["updatedAt"]) if existing else ""
    prev_summary_text = str(existing["summaryText"]) if existing else ""
    prev_count = int(existing["compactedMessageCount"]) if existing else 0

    all_messages = list(
        db.scalars(
            select(AIMessage)
            .where(
                AIMessage.family_id == family_id,
                AIMessage.conversation_id == conversation_id,
            )
            .order_by(AIMessage.timeline_position.asc(), AIMessage.id.asc())
        )
    )
    retain_n = max(2, int(retain_recent_messages))
    if len(all_messages) <= retain_n:
        return None

    pending_draft_statuses = (
        *draft_status_values(DRAFT_PENDING_CONFIRMATION),
        *draft_status_values(DRAFT_PENDING_RETRY),
    )
    pending_draft_msg_ids = {
        str(mid)
        for mid in db.scalars(
            select(AITaskDraft.message_id).where(
                AITaskDraft.family_id == family_id,
                AITaskDraft.conversation_id == conversation_id,
                AITaskDraft.message_id.is_not(None),
                AITaskDraft.status.in_(pending_draft_statuses),
            )
        )
        if mid
    }
    pending_approval_msg_ids = {
        str(mid)
        for mid in db.scalars(
            select(AIApprovalRequest.message_id).where(
                AIApprovalRequest.family_id == family_id,
                AIApprovalRequest.conversation_id == conversation_id,
                AIApprovalRequest.message_id.is_not(None),
                AIApprovalRequest.status == "pending",
            )
        )
        if mid
    }
    blocked_message_ids = pending_draft_msg_ids | pending_approval_msg_ids

    older_window = all_messages[:-retain_n]
    eligible_prefix: list[AIMessage] = []
    for msg in older_window:
        pos = int(msg.timeline_position or 0)
        if pos <= prev_last_pos:
            continue
        if msg.id in blocked_message_ids or str(msg.status or "") not in {"completed", "failed", "cancelled"}:
            # Stop at the first non-closed/pending message so `lastCompactedTimelinePosition`
            # always represents a strictly contiguous closed prefix.
            break
        eligible_prefix.append(msg)

    if len(eligible_prefix) < max(1, int(min_compact_batch)):
        return None

    message_records = [
        {
            "id": msg.id,
            "role": msg.role,
            "content": str(msg.content or ""),
            "timeline_position": int(msg.timeline_position or 0),
        }
        for msg in eligible_prefix
    ]
    new_last_pos = int(message_records[-1]["timeline_position"] or 0)
    compacted_batch_len = len(message_records)

    summary_provider: Any | None = None
    if provider_factory is not None:
        try:
            selection = provider_factory.for_active_family(db, family_id=family_id)
            if getattr(selection, "fast", None) is not None:
                summary_provider = selection.fast
            elif allow_primary_fallback and getattr(selection, "primary", None) is not None:
                summary_provider = selection.primary
        except Exception:
            logger.debug("Skipping fast LLM summary resolution; using deterministic fallback", exc_info=True)

    # Phase 2: Release DB read transaction before any optional outbound LLM call
    # so no connection or read snapshot is held across network I/O.
    if release_db_before_llm and db.in_transaction():
        db.rollback()

    summary_text = ""
    summary_model = "deterministic_fallback"
    if summary_provider is not None:
        usage_attr = UsageAttribution(
            family_id=family_id,
            attribution_kind=ModelUsageAttributionKind.SYSTEM,
            actor_user_id=None,
            operation_source=ModelUsageOperationSource.BACKGROUND_INDEX,
            logical_operation_id=f"conv_summary:{conversation_id}:{new_last_pos}",
        )
        llm_out = _generate_fast_llm_summary(
            summary_provider,
            previous_summary=prev_summary_text,
            messages=message_records,
            usage_attribution=usage_attr,
        )
        if llm_out is not None:
            summary_text, summary_model = llm_out

    if not summary_text:
        summary_text = build_deterministic_conversation_summary(
            previous_summary=prev_summary_text,
            messages=message_records,
        )
        summary_model = "deterministic_fallback"

    if not summary_text:
        return None

    # Phase 3: Short write transaction with CAS baseline & visibility guard under row lock.
    locked_conv = db.scalar(
        select(AIConversation)
        .where(
            AIConversation.id == conversation_id,
            AIConversation.family_id == family_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked_conv is None or _visibility_value(locked_conv) != initial_visibility:
        # Visibility changed concurrently (e.g. PRIVATE -> FAMILY): abort write.
        return None

    current_summary = validated_conversation_summary(locked_conv)
    current_last_pos = int(current_summary["lastCompactedTimelinePosition"]) if current_summary else 0
    current_updated_at = str(current_summary["updatedAt"]) if current_summary else ""
    if current_last_pos != prev_last_pos or current_updated_at != prev_updated_at:
        # Another compactor or visibility toggle updated/cleared the baseline while summarizing.
        return None
    if new_last_pos <= current_last_pos:
        return None

    payload = {
        "version": SUMMARY_SCHEMA_VERSION,
        "audienceVisibility": initial_visibility,
        "summaryText": summary_text,
        "lastCompactedTimelinePosition": new_last_pos,
        "compactedMessageCount": prev_count + compacted_batch_len,
        "estimatedTokens": max(1, (len(summary_text) + 3) // 4),
        "model": summary_model,
        "updatedAt": utcnow().isoformat(),
    }
    locked_conv.compacted_summary_json = payload
    db.flush()
    return payload
