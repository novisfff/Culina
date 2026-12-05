from __future__ import annotations

from typing import Any

from app.ai.tools.base import ToolConcurrencyMode, ToolDefinition
from app.ai.tools.registry import ToolRegistry
from app.services.ai_contracts.inventory_projections import (
    decimal_text,
    entity_media_map,
    first_entity_media,
    row_version_int,
)


def register_tool(
    registry: ToolRegistry,
    *,
    name: str,
    display_name: str,
    description: str,
    side_effect: str,
    handler,
    input_schema: dict[str, Any],
    output_schema: dict[str, Any],
    permission: str | None = None,
    requires_followup: bool = False,
    terminal_output: bool = False,
    followup_hint: str = "",
    output_types: list[str] | None = None,
    draft_types: list[str] | None = None,
    concurrency_mode: ToolConcurrencyMode | None = None,
    allow_strict_mode: bool = True,
) -> None:
    resolved_permission = permission or ("family:draft" if side_effect == "draft" else "family:read")
    resolved_concurrency: ToolConcurrencyMode = (
        concurrency_mode
        if concurrency_mode is not None
        else ("parallel_safe" if side_effect == "read" else "serial_stateful")
    )
    registry.register(
        ToolDefinition(
            name=name,
            display_name=display_name,
            description=description,
            input_schema=input_schema,
            output_schema=output_schema,
            permission=resolved_permission,
            side_effect=side_effect,  # type: ignore[arg-type]
            requires_confirmation=side_effect == "draft",
            requires_followup=requires_followup,
            terminal_output=terminal_output,
            followup_hint=followup_hint,
            output_types=output_types or [],
            draft_types=draft_types or [],
            concurrency_mode=resolved_concurrency,
            allow_strict_mode=allow_strict_mode,
            handler=handler,
        )
    )


__all__ = [
    "decimal_text",
    "entity_media_map",
    "first_entity_media",
    "register_tool",
    "row_version_int",
]
