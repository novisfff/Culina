from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.ai.errors import ToolExecutionError
from app.ai.observability import error_codes
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.common import register_tool
from app.ai.tools.registry import ToolRegistry
from app.core.utils import utcnow


def skill_inject_request_schema(
    skill_keys: Sequence[str] | None = None,
    *,
    max_items: int = 4,
) -> dict[str, Any]:
    item_schema: dict[str, Any] = {
        "type": "string",
        "description": "只能填写 skill.yaml:key。",
    }
    if skill_keys is not None:
        item_schema["enum"] = list(skill_keys)
    max_items = max(1, int(max_items))
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "skills": {
                "type": "array",
                "description": "要注入的 Skill 稳定 key 列表。必须使用 skill.yaml:key，例如 inventory_analysis；不要使用 SKILL.md:name 或目录 slug，例如 inventory-analysis。",
                "items": item_schema,
                "minItems": 1,
                "maxItems": max_items,
            },
            "reason": {"type": ["string", "null"], "maxLength": 360},
        },
        "required": ["skills"],
    }


SKILL_INJECT_REQUEST_SCHEMA = skill_inject_request_schema()
SKILL_INJECT_RESULT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "injectedSkills": {"type": "array", "items": {"type": "object"}},
        "alreadyInjected": {"type": "array", "items": {"type": "string"}},
        "availableTools": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["injectedSkills", "alreadyInjected", "availableTools"],
}
HUMAN_INPUT_OPTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "id": {"type": "string", "minLength": 1, "maxLength": 120},
        "label": {"type": "string", "minLength": 1, "maxLength": 160},
        "description": {"type": ["string", "null"], "maxLength": 360},
    },
    "required": ["id", "label"],
}
HUMAN_INPUT_REQUEST_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "question": {"type": "string", "minLength": 1, "maxLength": 240},
        "inputMode": {"type": "string", "enum": ["choice", "text", "choice_or_text"]},
        "options": {
            "type": "array",
            "items": HUMAN_INPUT_OPTION_SCHEMA,
            "maxItems": 12,
        },
        "allowMultiple": {"type": "boolean"},
        "required": {"type": "boolean"},
        "reason": {"type": ["string", "null"], "maxLength": 360},
        "sourceSkills": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 80},
            "maxItems": 8,
        },
        "resumeHint": {"type": "object"},
    },
    "required": ["question", "inputMode"],
}
HUMAN_INPUT_RESULT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "question": {"type": "string"},
        "inputMode": {"type": "string"},
        "options": {"type": "array", "items": HUMAN_INPUT_OPTION_SCHEMA},
        "allowMultiple": {"type": "boolean"},
        "required": {"type": "boolean"},
        "reason": {"type": ["string", "null"]},
        "sourceSkills": {"type": "array", "items": {"type": "string"}},
        "resumeHint": {"type": "object"},
    },
    "required": ["question", "inputMode", "options", "allowMultiple", "required", "sourceSkills", "resumeHint"],
}


def human_request_input(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    del context
    input_mode = str(payload.get("inputMode") or "choice_or_text")
    options = payload.get("options") if isinstance(payload.get("options"), list) else []
    return {
        "question": str(payload.get("question") or "").strip(),
        "inputMode": input_mode,
        "options": options,
        "allowMultiple": bool(payload.get("allowMultiple", False)),
        "required": bool(payload.get("required", True)),
        "reason": str(payload.get("reason") or "").strip() or None,
        "sourceSkills": payload.get("sourceSkills") if isinstance(payload.get("sourceSkills"), list) else [],
        "resumeHint": payload.get("resumeHint") if isinstance(payload.get("resumeHint"), dict) else {},
    }


def skill_inject_placeholder(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    del context, payload
    return {"injectedSkills": [], "alreadyInjected": [], "availableTools": []}


PLAN_PROGRESS_STEP_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id", "status"],
    "properties": {
        "id": {"type": "string", "minLength": 1, "maxLength": 64},
        "label": {
            "type": ["string", "null"],
            "maxLength": 160,
            "description": "步骤标题。新建步骤时必填；更新已有 id 的步骤状态时可省略，自动沿用原标题。涉及写入任务时按核查、起草暂存、提交待确认等可核实阶段命名。",
        },
        "status": {
            "type": "string",
            "enum": ["pending", "in_progress", "completed", "skipped"],
            "description": "步骤状态：仅已核查或已起草暂存的阶段标为 completed；等待用户确认执行的写入步骤保持 in_progress，未获批准前不得标为 completed。",
        },
        "detail": {
            "type": ["string", "null"],
            "maxLength": 240,
            "description": "可选：简洁补充事实进展（如“已核查完毕”“已暂存待确认”“等待你确认执行”）。",
        },
    },
}
PLAN_PROGRESS_STEP_OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id", "label", "status"],
    "properties": {
        "id": {"type": "string", "minLength": 1, "maxLength": 64},
        "label": {"type": "string", "minLength": 1, "maxLength": 160},
        "status": {"type": "string", "enum": ["pending", "in_progress", "completed", "skipped"]},
        "detail": {"type": ["string", "null"], "maxLength": 240},
    },
}
PLAN_UPDATE_REQUEST_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["steps"],
    "properties": {
        "title": {
            "type": ["string", "null"],
            "maxLength": 120,
            "description": "可选：进度清单标题；更新进度时省略将自动保留原标题。",
        },
        "mode": {
            "type": ["string", "null"],
            "enum": ["replace", "patch", None],
            "description": "可选：更新模式。replace（默认）以本次 steps 作为完整步骤列表（已有 id 省略 label 自动沿用）；patch 仅按 id 原位更新传入步骤并保留其余步骤。",
        },
        "steps": {
            "type": "array",
            "minItems": 1,
            "maxItems": 12,
            "items": PLAN_PROGRESS_STEP_SCHEMA,
        },
    },
}
PLAN_UPDATE_RESULT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["partId", "plan"],
    "properties": {
        "partId": {"type": "string"},
        "plan": {
            "type": "object",
            "additionalProperties": False,
            "required": ["title", "steps", "completedCount", "totalCount", "updatedAt"],
            "properties": {
                "title": {"type": "string"},
                "steps": {"type": "array", "items": PLAN_PROGRESS_STEP_OUTPUT_SCHEMA},
                "completedCount": {"type": "integer"},
                "totalCount": {"type": "integer"},
                "updatedAt": {"type": "string"},
            },
        },
    },
}


def plan_update(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    raw_steps = payload.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ToolExecutionError(
            "plan.update 需要至少 1 个步骤",
            code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
        )
    normalized_steps: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(raw_steps[:12], start=1):
        if not isinstance(raw, dict):
            continue
        step_id = str(raw.get("id") or f"step-{index}").strip()[:64]
        if not step_id or step_id in seen_ids:
            suffix = index
            while f"step-{suffix}" in seen_ids:
                suffix += 1
            step_id = f"step-{suffix}"
        seen_ids.add(step_id)
        label = str(raw.get("label") or "").strip()[:160]
        if not label:
            raise ToolExecutionError(
                f"计划步骤 {step_id} 缺少 label（新建步骤必须提供 label，更新已有 id 步骤可省略）",
                code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
            )
        status = str(raw.get("status") or "pending").strip()
        if status not in {"pending", "in_progress", "completed", "skipped"}:
            status = "pending"
        detail_raw = raw.get("detail")
        detail = str(detail_raw).strip()[:240] if detail_raw is not None and str(detail_raw).strip() else None
        normalized_steps.append(
            {
                "id": step_id,
                "label": label,
                "status": status,
                "detail": detail,
            }
        )
    if not normalized_steps:
        raise ToolExecutionError(
            "plan.update 需要至少 1 个有效步骤",
            code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
        )
    completed_count = sum(1 for item in normalized_steps if item["status"] == "completed")
    title = str(payload.get("title") or "").strip()[:120]
    plan_payload = {
        "title": title,
        "steps": normalized_steps,
        "completedCount": completed_count,
        "totalCount": len(normalized_steps),
        "updatedAt": utcnow().isoformat(),
    }
    return {
        "partId": f"plan:{context.run_id}" if context.run_id else "plan:active",
        "plan": plan_payload,
    }


def register_intent_tools(registry: ToolRegistry) -> None:
    register_tool(
        registry,
        name="skill.inject",
        display_name="注入技能",
        description=(
            "当当前任务需要新的业务能力时调用。"
            "调用后同一个 agent loop 的下一轮会暴露对应 Skill 的 tools 和 instructions。"
            "skills 参数只能填写 skill.yaml:key，例如 inventory_analysis、meal_plan；"
            "不要填写 SKILL.md:name、目录 slug 或短横线形式，例如 inventory-analysis。"
        ),
        side_effect="control",
        handler=skill_inject_placeholder,
        input_schema=SKILL_INJECT_REQUEST_SCHEMA,
        output_schema=SKILL_INJECT_RESULT_SCHEMA,
    )
    register_tool(
        registry,
        name="human.request_input",
        display_name="询问用户",
        description=(
            "当信息不足、需要用户从候选项中选择，或需要自由文本补充时调用。"
            "该工具只收集信息，不代表用户批准写入；正式写入仍必须走 draft approval。"
        ),
        side_effect="control",
        handler=human_request_input,
        input_schema=HUMAN_INPUT_REQUEST_SCHEMA,
        output_schema=HUMAN_INPUT_RESULT_SCHEMA,
    )
    register_tool(
        registry,
        name="plan.update",
        display_name="更新任务进度清单",
        description=(
            "用于 4 步以上的复杂多阶段任务，向用户呈现并原位更新结构化进度清单（不用于简单单步查询）。"
            "一旦开启清单，每完成一个阶段（如完成库内核查、起草并暂存草稿）都必须再次调用本工具原位推进状态，不要停留在初始状态；"
            "在调用 changeset.submit、发起需确认的单条草稿或输出最终回复前，务必先调用本工具同步已完成的准备/暂存步骤。"
            "未获用户批准的正式写入步骤不得标为 completed，可将提交/确认步骤保持为 in_progress 并注明等待用户确认。"
        ),
        side_effect="control",
        concurrency_mode="serial_stateful",
        handler=plan_update,
        input_schema=PLAN_UPDATE_REQUEST_SCHEMA,
        output_schema=PLAN_UPDATE_RESULT_SCHEMA,
    )
