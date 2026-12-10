from __future__ import annotations

import re

DOMAIN_VALIDATION_ERROR_CODE = "draft_commit_validation_failed"
DOMAIN_VALIDATION_FALLBACK_MESSAGE = "操作未能完成，请稍后重新生成草稿"

_SAFE_CJK_PATTERN = re.compile(r"[\u4e00-\u9fff]")
_UNSAFE_ERROR_MARKERS = (
    "traceback",
    "select ",
    "insert ",
    "update ",
    "delete ",
    "sqlalchemy",
    "pymysql",
    "sqlite",
    "integrityerror",
    "operationalerror",
    'file "',
    "error:",
    "exception",
    "0x",
    "http://",
    "https://",
    "password",
    "token",
    "secret",
    "key=",
)
_MAX_SAFE_VALIDATION_MESSAGE_LEN = 160


def is_safe_validation_display_message(value: str | None) -> bool:
    text = str(value or "").strip()
    if not text or len(text) > _MAX_SAFE_VALIDATION_MESSAGE_LEN:
        return False
    if "\n" in text or "\r" in text:
        return False
    if not _SAFE_CJK_PATTERN.search(text):
        return False
    lowered = text.lower()
    if any(marker in lowered for marker in _UNSAFE_ERROR_MARKERS):
        return False
    return True


def sanitize_safe_validation_message(
    value: str | None,
    *,
    fallback: str = DOMAIN_VALIDATION_FALLBACK_MESSAGE,
) -> str:
    text = str(value or "").strip()
    if is_safe_validation_display_message(text):
        return text
    return fallback


def extract_safe_validation_error(exc: ValueError) -> tuple[str, list[dict[str, str]]]:
    raw_message = getattr(exc, "message", None)
    if not isinstance(raw_message, str) or not raw_message.strip():
        raw_message = str(exc)
    safe_message = sanitize_safe_validation_message(raw_message)

    safe_field_errors: list[dict[str, str]] = []
    raw_field_errors = getattr(exc, "field_errors", None)
    if isinstance(raw_field_errors, list):
        for entry in raw_field_errors[:10]:
            if not isinstance(entry, dict):
                continue
            item_msg = sanitize_safe_validation_message(
                str(entry.get("message") or ""),
                fallback="",
            )
            if not item_msg:
                continue
            sanitized: dict[str, str] = {"message": item_msg}
            for key in ("field", "code", "line_id"):
                raw_val = str(entry.get(key) or "").strip()
                if raw_val and len(raw_val) <= 64:
                    sanitized[key] = raw_val
            safe_field_errors.append(sanitized)
    return safe_message, safe_field_errors


class AIConflictError(ValueError):
    """The requested AI state transition conflicts with persisted state."""

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        recovery_hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.recovery_hint = recovery_hint


class ChangesetCommitConflictError(AIConflictError):
    """Structured conflict raised when a composite changeset commit rolls back atomically."""

    code = "changeset_commit_conflict"

    def __init__(
        self,
        message: str,
        *,
        changeset_id: str,
        changeset_version: int,
        conflicts: list[dict],
        recovery_hint: str | None = None,
    ) -> None:
        super().__init__(
            message,
            code=self.code,
            recovery_hint=recovery_hint or "请取消勾选冲突项，或应用最新状态后再确认提交。",
        )
        self.message = message
        self.changeset_id = changeset_id
        self.changeset_version = int(changeset_version)
        self.conflicts = list(conflicts)

    def to_detail(self) -> dict:
        return {
            "code": self.code,
            "message": self.message,
            "changesetId": self.changeset_id,
            "changesetVersion": self.changeset_version,
            "conflicts": list(self.conflicts),
            "recoveryHint": self.recovery_hint,
        }


class AIExecutionCancelled(RuntimeError):
    """The current AI run was cancelled and should stop cooperatively."""


class AutoExecutionBlockRequired(RuntimeError):
    """An uncertain policy-auto write must be fenced before the run can close."""

    def __init__(
        self,
        *,
        error_code: str,
        message: str,
        recovery_hint: str,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.recovery_hint = recovery_hint


class AIRuntimeFailurePersistenceError(RuntimeError):
    """The runtime could not durably close a failed Run."""

    code = "ai_runtime_failure_persistence_failed"


class HumanInputRequired(Exception):
    """The current AI run needs a user response before it can continue."""

    def __init__(self, request: dict) -> None:
        super().__init__("human input required")
        self.request = request


class ApprovalRequired(Exception):
    """The current AI run produced a draft and must wait for approval."""

    def __init__(self, message: str = "approval required", *, draft: dict | None = None) -> None:
        super().__init__(message)
        self.draft = draft


class ToolBudgetHardStop(Exception):
    """The model continued calling tools after the run tool budget was exhausted."""

    def __init__(self, output: dict) -> None:
        super().__init__("tool budget hard stop")
        self.output = output


class ToolExecutionError(ValueError):
    """A Tool handler failure with an optional stable machine-readable code.

    `details` carries optional model-facing, value-free correction metadata
    (for example structured validation `issues` and an `expectedShape`).
    """

    def __init__(self, message: str, *, code: str | None = None, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details) if isinstance(details, dict) else None
