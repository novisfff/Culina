from __future__ import annotations

from typing import Any

from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.common import register_tool
from app.ai.tools.registry import ToolRegistry
from app.core.utils import create_id


COOK_PAGE_ACTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["type"],
    "properties": {
        "type": {
            "type": "string",
            "enum": [
                "go_next_step",
                "go_previous_step",
                "jump_to_step",
                "switch_tab",
                "start_timer",
                "pause_timer",
                "reset_timer",
                "add_timer_seconds",
                "set_timer",
                "reset_cook_session",
                "delete_timer",
                "finish_cooking",
                "open_shopping_dialog",
            ],
            "description": (
                "做菜页动作类型：go_next_step(下一步)、go_previous_step(上一步)、jump_to_step(跳转步骤，必填 stepIndex)、"
                "switch_tab(切标签，必填 tab)、start_timer/pause_timer/reset_timer(启动/暂停/重置计时器，可选 timerId)、"
                "add_timer_seconds/set_timer(增减或新建计时器，必填 seconds，可选 timerId/name)、"
                "delete_timer(删除计时器，必填 timerId，需确认)、reset_cook_session/finish_cooking/open_shopping_dialog(重置/完工/打开购物弹窗，需确认)。"
            ),
        },
        "stepIndex": {
            "type": "integer",
            "minimum": 0,
            "maximum": 200,
            "description": "可选：目标步骤索引（0-based，即第 1 步传 0，第 2 步传 1）；仅 jump_to_step 必填。",
        },
        "tab": {
            "type": "string",
            "enum": ["step", "ingredients"],
            "description": "可选：目标标签页（step=步骤视图，ingredients=食材清单）；仅 switch_tab 必填。",
        },
        "timerId": {
            "type": "string",
            "minLength": 1,
            "maxLength": 120,
            "description": "可选：页面上下文中的计时器 ID；delete_timer 必填，其他计时器动作不传则作用于当前活动计时器。",
        },
        "seconds": {
            "type": "integer",
            "minimum": 1,
            "maximum": 21600,
            "description": "可选：秒数（1~21600）；add_timer_seconds 与 set_timer 必填。",
        },
        "name": {
            "type": "string",
            "minLength": 1,
            "maxLength": 40,
            "description": "可选：计时器显示名称（如“焯水”“焖煮”），用于 set_timer。",
        },
    },
}

UI_ACTIONS_INPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["surface", "recipeId", "cookSessionId", "sessionRevision", "actions"],
    "properties": {
        "surface": {
            "type": "string",
            "enum": ["recipe_cook_page"],
            "description": "目标前端页面，仅支持 recipe_cook_page（做菜助手页面）。",
        },
        "recipeId": {
            "type": "string",
            "minLength": 1,
            "maxLength": 64,
            "description": "当前做菜页对应的菜谱 ID（来自页面上下文）。",
        },
        "cookSessionId": {
            "type": "string",
            "minLength": 1,
            "maxLength": 160,
            "description": "当前做菜会话 ID（照抄页面上下文 cookSessionId）。",
        },
        "sessionRevision": {
            "type": "integer",
            "minimum": 0,
            "description": "当前做菜会话修订号（照抄页面上下文 sessionRevision，防止过期操作）。",
        },
        "actions": {
            "type": "array",
            "minItems": 1,
            "maxItems": 4,
            "description": "按顺序执行的页面动作列表（1~4 项）。",
            "items": COOK_PAGE_ACTION_SCHEMA,
        },
        "requiresConfirmation": {
            "type": "boolean",
            "description": "可选：是否要求用户点选确认后再执行（高风险动作由服务端自动强制置为 true）。",
        },
    },
}

UI_ACTIONS_OUTPUT_SCHEMA = {
    "type": "object",
    "required": ["card"],
    "properties": {
        "card": {
            "type": "object",
            "required": ["id", "type", "title", "data"],
            "properties": {
                "id": {"type": "string"},
                "type": {"type": "string", "enum": ["ui_actions"]},
                "title": {"type": "string"},
                "data": {"type": "object"},
            },
        },
    },
}

HIGH_RISK_COOK_ACTIONS = {"reset_cook_session", "delete_timer", "finish_cooking", "open_shopping_dialog"}


def _normalize_action(action: dict[str, Any]) -> dict[str, Any]:
    action_type = str(action.get("type") or "").strip()
    if action_type in {"jump_to_step"} and "stepIndex" not in action:
        raise ValueError("跳转步骤需要提供 stepIndex")
    if action_type == "switch_tab" and action.get("tab") not in {"step", "ingredients"}:
        raise ValueError("切换视图需要提供 tab")
    if action_type in {"add_timer_seconds", "set_timer"} and "seconds" not in action:
        raise ValueError("计时器动作需要提供 seconds")
    if action_type == "delete_timer" and not str(action.get("timerId") or "").strip():
        raise ValueError("删除计时器需要提供 timerId")
    normalized = {key: value for key, value in action.items() if value is not None}
    normalized["type"] = action_type
    return normalized


def ui_propose_actions(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    del context
    surface = str(payload.get("surface") or "").strip()
    if surface != "recipe_cook_page":
        raise ValueError("暂不支持该页面动作")
    actions = [_normalize_action(action) for action in payload.get("actions") or []]
    if not actions:
        raise ValueError("页面动作不能为空")
    requires_confirmation = bool(payload.get("requiresConfirmation")) or any(
        action["type"] in HIGH_RISK_COOK_ACTIONS for action in actions
    )
    return {
        "card": {
            "id": create_id("ai_card"),
            "type": "ui_actions",
            "title": "页面操作建议",
            "data": {
                "surface": surface,
                "recipeId": str(payload["recipeId"]),
                "cookSessionId": str(payload["cookSessionId"]),
                "sessionRevision": int(payload["sessionRevision"]),
                "actions": actions,
                "requiresConfirmation": requires_confirmation,
            },
        }
    }


def register_ui_tools(registry: ToolRegistry) -> None:
    register_tool(
        registry,
        name="ui.propose_actions",
        display_name="页面操作建议",
        description=(
            "返回可由做菜助手页（surface='recipe_cook_page'）校验并执行的页面动作建议，不写入任何业务表。"
            "必须照抄页面上下文中的 recipeId、cookSessionId、sessionRevision；"
            "各动作必填参数：jump_to_step 填 0-based stepIndex（第 1 步=0）；switch_tab 填 tab(step/ingredients)；"
            "add_timer_seconds/set_timer 填 seconds；delete_timer 填 timerId。"
            "reset_cook_session/delete_timer/finish_cooking/open_shopping_dialog 会自动要求前端确认。"
        ),
        side_effect="control",
        handler=ui_propose_actions,
        input_schema=UI_ACTIONS_INPUT_SCHEMA,
        output_schema=UI_ACTIONS_OUTPUT_SCHEMA,
        output_types=["ui_actions"],
    )
