from __future__ import annotations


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
            "changeset_id": self.changeset_id,
            "changesetId": self.changeset_id,
            "changeset_version": self.changeset_version,
            "changesetVersion": self.changeset_version,
            "conflicts": list(self.conflicts),
            "recovery_hint": self.recovery_hint,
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
