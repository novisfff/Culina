from __future__ import annotations

from app.services.clock import today_for_family
from app.services.ai_auto_execution.intent_evidence.clauses import (
    participant_mentioned_in_message,
)
from app.services.ai_auto_execution.intent_evidence.constants import (
    TRUSTED_EVIDENCE_TOOL_NAMES,
    _IDENTITY_ONLY_TOOL_NAMES,
    _READ_TOOL_NAMES,
    _RESOLUTION_TOOL_NAMES,
    _number_value,
    _quantity_value,
    normalize_intent_text,
)
from app.services.ai_auto_execution.intent_evidence.grounding import (
    intent_evidence_validation_record,
    validate_intent_evidence,
)
from app.services.ai_auto_execution.intent_evidence.sources import (
    trusted_sources_from_current_ui_subject,
    trusted_sources_from_human_input_result,
    trusted_sources_from_tool_output,
)

__all__ = [
    "TRUSTED_EVIDENCE_TOOL_NAMES",
    "_IDENTITY_ONLY_TOOL_NAMES",
    "_READ_TOOL_NAMES",
    "_RESOLUTION_TOOL_NAMES",
    "_number_value",
    "_quantity_value",
    "intent_evidence_validation_record",
    "normalize_intent_text",
    "participant_mentioned_in_message",
    "trusted_sources_from_current_ui_subject",
    "trusted_sources_from_human_input_result",
    "trusted_sources_from_tool_output",
    "today_for_family",
    "validate_intent_evidence",
]
