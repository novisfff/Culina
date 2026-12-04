from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True, slots=True)
class TimelineEvent:
    """Immutable transport envelope shared by history, replay and SSE."""

    event_id: str
    conversation_id: str
    run_id: str | None
    message_id: str | None
    sequence: int
    event_type: str
    operation: str
    part_id: str | None
    payload: Mapping[str, Any]
    is_terminal: bool = False

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "TimelineEvent":
        def _string(name: str, *, required: bool = False) -> str | None:
            raw = value.get(name)
            if raw is None:
                if required:
                    raise ValueError(f"timeline event missing {name}")
                return None
            text = str(raw).strip()
            if required and not text:
                raise ValueError(f"timeline event missing {name}")
            return text or None

        sequence = value.get("sequence")
        try:
            sequence_int = int(sequence)
        except (TypeError, ValueError) as exc:
            raise ValueError("timeline event sequence must be an integer") from exc
        payload = value.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        return cls(
            event_id=_string("event_id", required=True) or "",
            conversation_id=_string("conversation_id", required=True) or "",
            run_id=_string("run_id"),
            message_id=_string("message_id"),
            sequence=sequence_int,
            event_type=_string("event_type", required=True) or "",
            operation=_string("operation", required=True) or "",
            part_id=_string("part_id"),
            payload=dict(payload),
            is_terminal=bool(value.get("is_terminal", False)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "conversation_id": self.conversation_id,
            "run_id": self.run_id,
            "message_id": self.message_id,
            "sequence": self.sequence,
            "event_type": self.event_type,
            "operation": self.operation,
            "part_id": self.part_id,
            "payload": dict(self.payload),
            "is_terminal": self.is_terminal,
        }


@dataclass(frozen=True, slots=True)
class ConversationSnapshot:
    conversation_id: str
    snapshot_sequence: int
    messages: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "snapshot_sequence": self.snapshot_sequence,
            "messages": [dict(message) for message in self.messages],
        }


class TimelineIntegrityError(ValueError):
    """Raised when an event would make a canonical snapshot ambiguous."""


def _event(value: TimelineEvent | Mapping[str, Any]) -> TimelineEvent:
    return value if isinstance(value, TimelineEvent) else TimelineEvent.from_mapping(value)


def _part_index(parts: list[dict[str, Any]], part_id: str | None) -> int:
    if not part_id:
        raise TimelineIntegrityError("timeline event missing part id")
    for index, part in enumerate(parts):
        if str(part.get("id") or "") == part_id:
            return index
    return -1


def reduce_message_snapshot(
    parts: list[dict[str, Any]] | None,
    event: TimelineEvent | Mapping[str, Any],
    *,
    terminal: bool = False,
) -> list[dict[str, Any]]:
    """Apply one visible event without ever changing unrelated positions."""

    timeline_event = _event(event)
    current = [deepcopy(part) for part in (parts or []) if isinstance(part, dict)]
    event_type = timeline_event.event_type
    if terminal and event_type != "run.terminal":
        raise TimelineIntegrityError("cannot apply visible event after terminal")

    if event_type == "message.created":
        message = timeline_event.payload.get("message")
        if isinstance(message, Mapping) and not current:
            snapshot_parts = message.get("parts")
            if isinstance(snapshot_parts, list):
                return [deepcopy(part) for part in snapshot_parts if isinstance(part, dict)]
        return current

    if event_type == "part.appended":
        part = timeline_event.payload.get("part")
        if not isinstance(part, Mapping):
            raise TimelineIntegrityError("part.appended missing part payload")
        candidate = deepcopy(dict(part))
        candidate_id = str(candidate.get("id") or timeline_event.part_id or "")
        if not candidate_id:
            raise TimelineIntegrityError("part.appended missing part id")
        if timeline_event.part_id and candidate_id != timeline_event.part_id:
            raise TimelineIntegrityError("part id does not match event envelope")
        candidate["id"] = candidate_id
        if _part_index(current, candidate_id) >= 0:
            raise TimelineIntegrityError(f"duplicate part id: {candidate_id}")
        current.append(candidate)
        return current

    if event_type == "part.delta":
        index = _part_index(current, timeline_event.part_id)
        if index < 0:
            raise TimelineIntegrityError(f"unknown part id: {timeline_event.part_id}")
        part = current[index]
        if part.get("type") not in {"text", "reasoning"}:
            raise TimelineIntegrityError("part.delta target is not a text or reasoning part")
        delta = timeline_event.payload.get("delta")
        if not isinstance(delta, str):
            raise TimelineIntegrityError("part.delta missing text delta")
        part["text"] = f"{part.get('text') or ''}{delta}"
        return current

    if event_type == "part.replaced":
        index = _part_index(current, timeline_event.part_id)
        if index < 0:
            raise TimelineIntegrityError(f"unknown part id: {timeline_event.part_id}")
        replacement = timeline_event.payload.get("part")
        patch = timeline_event.payload.get("patch")
        if isinstance(replacement, Mapping):
            next_part = deepcopy(dict(replacement))
        elif isinstance(patch, Mapping):
            next_part = {**current[index], **deepcopy(dict(patch))}
        else:
            raise TimelineIntegrityError("part.replaced missing part payload")
        replacement_id = str(next_part.get("id") or timeline_event.part_id or "")
        if replacement_id != timeline_event.part_id:
            raise TimelineIntegrityError("replacement cannot change part id")
        next_part["id"] = replacement_id
        current[index] = next_part
        return current

    if event_type == "message.status":
        return current

    if event_type == "run.terminal":
        for part in current:
            if part.get("type") == "reasoning" and part.get("status") == "thinking":
                part["status"] = "done"
        return current

    raise TimelineIntegrityError(f"unknown timeline event type: {event_type}")
