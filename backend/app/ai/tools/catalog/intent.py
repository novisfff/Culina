from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.services.ai_contracts.errors import ToolExecutionError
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
            "reason": {
                "type": ["string", "null"],
                "maxLength": 360,
                "description": "可选：说明为何需要注入这些 Skill（便于追踪审计）。",
            },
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
        "id": {
            "type": "string",
            "minLength": 1,
            "maxLength": 120,
            "description": "候选项稳定标识（如实体 ID 或短 slug，供用户选择后恢复定位）。",
        },
        "label": {
            "type": "string",
            "minLength": 1,
            "maxLength": 160,
            "description": "展示给用户的简洁中文选项标题（只写通俗中文名称，禁止暴露内部实体 ID、工具调用 ID 或工具名）。",
        },
        "description": {
            "type": ["string", "null"],
            "maxLength": 360,
            "description": "可选：选项补充说明（如剩余量、到期日或换算提示；面向用户展示，不要包含内部 ID 或英文字段名）。",
        },
    },
    "required": ["id", "label"],
}
HUMAN_INPUT_REQUEST_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "question": {
            "type": "string",
            "minLength": 1,
            "maxLength": 500,
            "description": "向用户提出的清晰中文问题（一次尽量聚焦同一决策点，最多 500 字；只写通俗中文名称，不要暴露内部实体 ID、工具调用 ID 或工具名）。",
        },
        "inputMode": {
            "type": "string",
            "enum": ["choice", "text", "choice_or_text"],
            "description": "输入方式：choice=仅从 options 选择，text=纯自由文本输入，choice_or_text=可选 options 或自由输入。选择 choice/choice_or_text 时 options 不能为空。",
        },
        "options": {
            "type": "array",
            "items": HUMAN_INPUT_OPTION_SCHEMA,
            "maxItems": 12,
            "description": "候选项列表（1~12 项）；inputMode 为 choice 或 choice_or_text 时必填非空，text 模式可省略。",
        },
        "allowMultiple": {
            "type": "boolean",
            "description": "可选：是否允许多选，默认 false。",
        },
        "required": {
            "type": "boolean",
            "description": "可选：是否必须回答后才可继续，默认 true。",
        },
        "reason": {
            "type": ["string", "null"],
            "maxLength": 360,
            "description": "可选：为何需要用户补充的简短原因说明。",
        },
        "sourceSkills": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 80},
            "maxItems": 8,
            "description": "可选：发起本次提问的 Skill key 列表（如 ['inventory_analysis']）。",
        },
        "resumeHint": {
            "type": ["object", "null"],
            "description": "可选：用户回答后恢复编排所需的结构化提示对象（如 expectedField、state 或 unitMismatch 摘要）。",
        },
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
    if input_mode in {"choice", "choice_or_text"} and not options:
        raise ToolExecutionError(
            "当 inputMode 为 choice 或 choice_or_text 时，必须提供至少 1 个 options 候选项；纯自由文本补充请改用 inputMode='text'。",
            code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
        )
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
        "id": {
            "type": "string",
            "minLength": 1,
            "maxLength": 64,
            "description": "步骤稳定标识（如 step-1、check-stock），同一计划内唯一，后续更新沿用同一 id。",
        },
        "label": {
            "type": ["string", "null"],
            "maxLength": 160,
            "description": "步骤标题。新建步骤时必填；更新已有 id 的步骤状态时可省略，自动沿用原标题。涉及写入任务时按核查、起草暂存、提交待确认等可核实阶段命名；面向用户展示，用通俗中文描述，不要暴露内部 ID 或工具名。",
        },
        "status": {
            "type": "string",
            "enum": ["pending", "in_progress", "completed", "skipped"],
            "description": "步骤状态：仅已核查或已起草暂存的阶段标为 completed；等待用户确认执行的写入步骤保持 in_progress，未获批准前不得标为 completed。",
        },
        "detail": {
            "type": ["string", "null"],
            "maxLength": 240,
            "description": "可选：简洁补充事实进展（如“已核查完毕”“已暂存待确认”“等待你确认执行”）；面向用户展示，不要包含内部 ID 或工具名。",
        },
    },
}
PLAN_PROGRESS_STEP_OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id", "label", "status"],
    "properties": {
        "id": {
            "type": "string",
            "minLength": 1,
            "maxLength": 64,
            "description": "步骤稳定标识（如 step-1、check-stock），同一计划内唯一，后续更新沿用同一 id。",
        },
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
            "description": "进度步骤列表（1~12 步）；新建步骤必填 id/label/status，更新已有 id 步骤可省略 label。",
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
            "当必填信息缺失、目标实体存在歧义需要用户从候选项中选择，或需要补充说明时调用。"
            "必填 question 与 inputMode（choice/choice_or_text 必须提供非空 options；纯自由输入用 text）。"
            "本工具仅收集输入并暂停等待回答，不代表批准正式写入（正式写入仍须走对应 create_draft 与审批）。"
        ),
        side_effect="control",
        handler=human_request_input,
        input_schema=HUMAN_INPUT_REQUEST_SCHEMA,
        output_schema=HUMAN_INPUT_RESULT_SCHEMA,
        allow_strict_mode=False,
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
