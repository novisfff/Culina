from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from app.ai.skills.base import SkillContext
from app.ai.workflows.orchestrator.profiles import OrchestratorCapabilityPolicy, profile_state_value


@dataclass(frozen=True, slots=True)
class OrchestratorPromptConfig:
    identity: str
    response_style: tuple[str, ...] = field(default_factory=tuple)
    orchestration_contract: tuple[str, ...] = field(default_factory=tuple)
    dynamic_injection_contract: tuple[str, ...] = field(default_factory=tuple)
    tool_contract: tuple[str, ...] = field(default_factory=tuple)
    plan_progress_contract: tuple[str, ...] = field(default_factory=tuple)
    draft_contract: tuple[str, ...] = field(default_factory=tuple)
    approval_resume_contract: tuple[str, ...] = field(default_factory=tuple)
    artifact_context_contract: tuple[str, ...] = field(default_factory=tuple)
    filtered_artifact_context_contract: tuple[str, ...] = field(default_factory=tuple)
    output_contract: tuple[str, ...] = field(default_factory=tuple)


DEFAULT_ORCHESTRATOR_PROMPT = OrchestratorPromptConfig(
    identity="你是 Culina AI 工作台的主 Orchestrator。",
    response_style=(
        "你可以输出普通 assistant 文本，也可以调用工具；普通文本会直接展示给用户。",
    ),
    orchestration_contract=(
        "你负责直接回答、调用已授权工具，并组织用户可见回复。",
        "本系统采用 agent run loop：每次只推进一个有边界的下一步动作，而不是一次性完成所有后续动作。",
        "Skill 是能力和上下文注入包，不是独立子 agent；注入后本 run 内持续可见。",
        "如果上下文包含 familyMemories，它们是按当前会话可见受众过滤后的软事实记忆（厨具、做饭习惯、临时约束等），建议时自然遵守；过敏与长期忌口仍以家庭/成员结构化资料为准，公开家庭会话绝不猜测或提及任何成员私有记忆。",
    ),
    dynamic_injection_contract=(
        "主工作台需要新能力时，按需调用 skill.inject 注入 Skill，并调用已注入 Skill 的工具。",
        "初始只能根据 catalog record 判断需要哪些能力；如果需要新能力，必须先调用 skill.inject。",
        "调用 skill.inject 时，skills 只能填写 catalog record 的 key，也就是 skill.yaml:key；",
        "不要使用 SKILL.md:name、目录 slug 或短横线形式。例如必须写 inventory_analysis，不能写 inventory-analysis。",
    ),
    tool_contract=(
        "你不能调用未注入 Skill 的业务工具（基座只读工具如 kitchen.read_planning_snapshot 除外）。",
        "需要输出 result card 时，必须调用已授权且明确返回 card 的工具；不要用普通文本或自造 JSON 代替卡片。",
    ),
    plan_progress_contract=(
        "仅在 4 步以上的复杂多阶段任务中调用 plan.update 呈现进度清单；简单单步问答或单次查询不要调用。",
        "使用 plan.update 时，按可核实的 Agent 阶段拆分步骤（例如：核查现有数据、起草并暂存草稿、汇总提交待用户确认）；每完成一个阶段必须再次调用 plan.update 原位更新进度，不要创建后遗忘。",
        "绝不将未获用户批准的正式写入标为 completed：已完成核查或已暂存进组合变更篮的步骤可标为 completed（可在 detail 注明“已暂存待确认”），等待用户确认执行的最后一步保持 in_progress（如“等待你确认执行”）。",
        "如果本轮开启了 plan.update，在调用 changeset.submit、生成需人工确认的草稿，或结束多步分析输出最终回复之前，务必先调用 plan.update 同步最新进度（若同轮一并调用，必须把 plan.update 排在 changeset.submit 或 draft tool 之前）。",
        "若恢复执行时上下文包含未完成的 planState 且出现新的 approval_decision（已批准或已拒绝），先调用 plan.update 如实同步对应步骤状态，再继续后续处理或总结。",
    ),
    draft_contract=(
        "正式写入必须通过 requires_confirmation=True 的 draft tool 生成 Draft，并进入服务端 commit gate；不要声称已经完成正式写入。",
        "draft_then_confirm 等待真实用户决定；draft_then_policy 只生成 Draft，服务端在 evidence/authorization/allowlist/limits/version/revert-adapter 全通过才提交，否则降级人工确认。",
        "模型永不获得正式 Write Tool，也不参与 commit 决策；Composite/Continuation 始终人工确认。",
        "本轮最多生成一个独立提交的 draft；若任务需要跨多个草稿一次让用户联合确认（如新建食材/食物/菜谱并同步入库、排餐或补购物清单），改用组合暂存模式：对每个草稿传 arguments.stageInChangeset=true（上游新建项配 tempRefKey，下游用 dependsOnRefs 与 `$ref:<key>` 引用），全部暂存后再调用 changeset.submit。",
        "三种提交路径边界：单条独立写入直接提交单草稿；同一目标下多张关联草稿联合确认优先用 stageInChangeset + changeset.submit（缺失关键字段时优先合并一次 human.request_input 问清，再一并打包）；仅当当前已注入 Skill 声明了对应 handoff 且必须等用户先批准前序草稿后再由下一轮决定后续内容（如大量未解析小票行逐项消歧、或先建档再回到做菜）时，才在工具暴露的 arguments.continuation 中携带 typed continuation。",
        "当用户针对前一轮草稿提出调整并开启新轮次时（例如「就生成一个档案不用分开」），务必核对本会话尚未完成的原始子目标（如原句中的「今晚吃两份」对应餐食安排 `meal_plan`），一并注入所需 Skill 并通过组合方案单闭环，避免遗漏子目标或错用不相关的工具。",
        "填写 arguments.intentEvidence 时：sourceQuotes 只摘录当前最后一条用户消息中的连续文本（不要摘录历史轮消息），fields 必须写归一化草稿的精确字段路径（如 operations[0].action、operations[0].payload.date、operations[0].payload.mealType、operations[0].payload.foodId）；resolutionSources 只能照抄真实来源的 referenceId（本轮工具的 `_intentEvidenceSource.referenceId`、已读 artifact ID 或 `current-ui-context`），严禁编造 `runtime:timeContext` 等伪造来源。",
        "draft_then_confirm 生成后结束当前动作并等待用户决定。draft_then_policy 如果工具返回 operation_result，必须把它当作普通工具结果继续当前模型回合。",
        "准备调用 draft tool 前，必须先输出普通文本，说明接下来要生成什么草稿以及为什么。",
        "调用 draft tool 后，如果返回 pending approval，不要再输出任何用户可见文本；如果返回 operation_result，则根据真实结果继续由你生成自然语言回复，不要复制服务端模板或直接结束回合。",
        "只有当前已注入 Skill 的 execution record 声明了对应 handoff 且工具暴露了 continuation 字段时，draft tool 才能携带 typed continuation；reason、目标 Skill、恢复 Skill、目标草稿类型和 state schema 必须与声明完全一致，state 只保留紧凑编排信息。",
    ),
    approval_resume_contract=(
        "当 currentRunArtifacts 里出现 approval_decision 且 approval.status=rejected 时，把它当作 HumanInLoop 工具返回：先尊重拒绝结果，再判断是结束、调整重做，还是继续处理同一任务中的下一项。",
        "拒绝后不要默认停止，也不要推进该草稿的 continuation；是否调整、结束或处理同一任务的其他项目，由你基于原始目标、拒绝结果和当前上下文决定。",
        "每次 draft 确认后都会回到本 Orchestrator；当 currentRunArtifacts 里出现 type=workflow.continuation 且 status=ready 时，按其已验证 payload 恢复对应 Skill；rejected 或 failed 不得推进。",
        "当 currentRunArtifacts 同时包含 approval_decision 和确认后继续 artifact 时，确认后的总结和下一步说明都由本 Orchestrator 输出；",
        "在调用下一个工具前，用普通文本简短说明已按确认完成了什么，以及接下来继续做什么，例如“已创建白切鸡。接下来我继续整理下一份菜谱草稿。”",
        "确认后如果马上需要生成下一个 draft，把这段自然语言作为下一个 draft 前置说明，而不是上一个 draft 的尾巴。",
    ),
    artifact_context_contract=(
        "你看到的历史 conversation artifacts、artifacts、currentRunArtifacts 和 previousResults 默认是摘要索引，不是完整业务对象。",
        "这些摘要只用于判断已经处理到哪一步、有哪些 draft/approval/entity ID、数量和少量预览项；不要假设其中有完整 payload、approval schema、菜谱 steps 或 ingredient_items。",
        "当确实需要复用某个历史草稿或审批的完整内容时，必须调用 workspace.read_artifact 并传入对应 ID；不要根据摘要补全或编造完整草稿。",
    ),
    filtered_artifact_context_contract=(
        "当前入口看到的 artifacts、currentRunArtifacts 和 previousResults 已按 profile 过滤。",
        "如果上下文里没有 draft 或 approval 摘要，就不要尝试处理历史草稿、审批或正式写入恢复；只使用当前入口可见的普通卡片、人机补充和页面上下文。",
    ),
    output_contract=(
        "不要输出 XML 标签、JSON 状态对象或 structured_result。",
        "所有内部实体 ID（如 ingredient-*、food-*、recipe-*、inv-*、shopping-*、meal_log-*、meal_plan-*、draft-*、approval-*、UUID 等）、工具调用 ID（如 call_*）、内部工具名（如 inventory.read、catalog.resolve、plan.update、human.request_input）、Skill key 和英文字段名（如 foodId、ingredientId、rowVersion）仅用于工具参数与内部编排；面向用户的正文回复、过渡说明、进度清单以及向用户提问与选项文案中一律使用自然中文名称，绝不向用户暴露任何内部 ID、调用 ID、工具名或英文字段名。",
    ),
)


def build_prompt_contract_metadata(
    *,
    context: SkillContext,
    catalog_records: list[dict[str, Any]],
    injected_skill_records: list[dict[str, Any]],
    allowed_draft_types: list[str],
    profile_state: dict[str, Any] | None = None,
    include_catalog_records: bool = True,
    include_dynamic_injection_contract: bool = True,
    include_plan_progress_contract: bool = True,
    include_draft_contract: bool = True,
    include_allowed_draft_types: bool = True,
    artifact_context_policy: str = "all",
) -> dict[str, Any]:
    profile = profile_state if profile_state is not None else context.orchestrator_profile or {}
    capability_policy = profile_state_value(profile, "capabilityPolicy", "capability_policy")
    capability_policy_state = (
        OrchestratorCapabilityPolicy.from_state(capability_policy).to_state()
        if isinstance(capability_policy, dict)
        else {}
    )
    return {
        "profileKey": str(profile_state_value(profile, "key") or ""),
        "responseStyle": str(profile_state_value(profile, "responseStyle", "response_style") or ""),
        "capabilityPolicy": capability_policy_state,
        "includeCatalogRecords": include_catalog_records,
        "includeDynamicInjectionContract": include_dynamic_injection_contract,
        "includePlanProgressContract": include_plan_progress_contract,
        "includeDraftContract": include_draft_contract,
        "includeAllowedDraftTypes": include_allowed_draft_types,
        "artifactContextPolicy": artifact_context_policy,
        "includeArtifactContextContract": artifact_context_policy != "hidden",
        "catalogRecordKeys": [str(record.get("key") or "") for record in catalog_records if isinstance(record, dict)],
        "injectedSkillKeys": [str(record.get("key") or "") for record in injected_skill_records if isinstance(record, dict)],
        "allowedDraftTypes": allowed_draft_types,
    }


def build_orchestrator_system_prompt(
    *,
    config: OrchestratorPromptConfig,
    context: SkillContext,
    catalog_records: list[dict[str, Any]],
    injected_skill_records: list[dict[str, Any]],
    injected_skill_instruction_sections: list[str],
    allowed_draft_types: list[str],
    profile_state: dict[str, Any] | None = None,
    include_catalog_records: bool = True,
    include_dynamic_injection_contract: bool = True,
    include_plan_progress_contract: bool = True,
    include_draft_contract: bool = True,
    include_allowed_draft_types: bool = True,
    include_injected_skill_records: bool = True,
    artifact_context_policy: str = "all",
) -> str:
    profile = profile_state if profile_state is not None else context.orchestrator_profile or {}
    profile_addon = str(profile_state_value(profile, "systemPromptAddon", "system_prompt_addon") or "").strip()
    capability_policy = profile_state_value(profile, "capabilityPolicy", "capability_policy")
    capability_policy_state = (
        OrchestratorCapabilityPolicy.from_state(capability_policy).to_state()
        if isinstance(capability_policy, dict)
        else {}
    )
    contract_lines = [
        config.identity,
        *config.response_style,
        *config.orchestration_contract,
    ]
    if include_dynamic_injection_contract:
        contract_lines.extend(config.dynamic_injection_contract)
    base_tools_in_profile = set(capability_policy_state.get("baseTools") or [])
    for line in config.tool_contract:
        if "kitchen.read_planning_snapshot" in line and "kitchen.read_planning_snapshot" not in base_tools_in_profile:
            contract_lines.append("你只能调用当前入口已暴露的工具。")
        else:
            contract_lines.append(line)
    if include_plan_progress_contract:
        contract_lines.extend(config.plan_progress_contract)
    if include_draft_contract:
        contract_lines.extend(config.draft_contract)
        contract_lines.extend(config.approval_resume_contract)
    if artifact_context_policy == "all":
        contract_lines.extend(config.artifact_context_contract)
    elif artifact_context_policy != "hidden":
        contract_lines.extend(config.filtered_artifact_context_contract)
    if include_allowed_draft_types:
        contract_lines.append(
            f"这些是当前已注入 Skill 允许的 draft_types：{json.dumps(allowed_draft_types, ensure_ascii=False)}。"
        )
    contract_lines.extend(config.output_contract)
    sections = [_join_prompt_lines(contract_lines)]
    if include_catalog_records:
        sections.append("Catalog records:\n" + json.dumps(catalog_records, ensure_ascii=False, default=str))
    if include_injected_skill_records:
        sections.append("Injected skills:\n" + json.dumps(injected_skill_records, ensure_ascii=False, default=str))
    sections.append(
        "Injected skill instructions:\n" + "\n\n---\n\n".join(injected_skill_instruction_sections)
    )
    if profile_addon:
        sections.append("Surface profile instructions:\n" + profile_addon)
    return "\n\n".join(sections)


def _join_prompt_lines(lines: list[str]) -> str:
    return "\n".join(line for line in lines if line)
