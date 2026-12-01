from __future__ import annotations

from typing import ClassVar


class ModelUsageError(Exception):
    """Base error carrying a stable, client-safe model-usage code."""

    default_code: ClassVar[str | None] = None

    def __init__(self, code: str | None = None, *, message: str | None = None) -> None:
        resolved_code = code or self.default_code
        if not resolved_code:
            raise ValueError("model usage errors require a stable code")
        self.code = resolved_code
        super().__init__(message or resolved_code)


class ModelUsageContractError(ModelUsageError):
    default_code = "model_usage_contract_error"
