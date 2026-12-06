from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Literal, cast


SkillInjectionPolicy = Literal["dynamic", "fixed", "disabled"]
CatalogScope = Literal["all", "initial_only", "hidden"]
DraftContractPolicy = Literal["auto", "exposed", "hidden"]
ArtifactContextPolicy = Literal["all", "without_drafts", "hidden"]
DEFAULT_MAX_BUSINESS_SKILLS_PER_RUN = 8
DEFAULT_MAX_TOTAL_TOOL_CALLS_PER_RUN = 100
DEFAULT_MAX_SAME_READ_TOOL_CALLS_PER_RUN = 3
DEFAULT_SOFT_STEP_LIMIT = 24
DEFAULT_HARD_STEP_LIMIT = 40
MAIN_WORKSPACE_ALLOWED_SKILL_KEYS = (
    "family_memory",
    "food_profile",
    "ingredient_profile",
    "inventory_analysis",
    "meal_log",
    "meal_plan",
    "recipe_cook",
    "recipe_draft",
    "shopping_list",
)


def _non_negative_int(value: Any, fallback: int) -> int:
    if isinstance(value, bool):
        return fallback
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed >= 0 else fallback


def _first_present(data: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in data:
            return data[key]
    return None


def profile_state_value(data: dict[str, Any] | None, *keys: str) -> Any:
    return _first_present(data, *keys) if isinstance(data, dict) else None


def _list_from_state(data: dict[str, Any], *keys: str) -> list[Any]:
    value = _first_present(data, *keys)
    return value if isinstance(value, list) else []


def _explicit_value(data: dict[str, Any], *keys: str) -> tuple[bool, Any]:
    for key in keys:
        if key in data:
            return True, data[key]
    return False, None


def _required_list_from_state(data: dict[str, Any], field_name: str, *keys: str) -> list[Any]:
    present, value = _explicit_value(data, *keys)
    if not present:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{field_name} must be a list")
    return value


def _strings_from_state(data: dict[str, Any], *keys: str) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            str(item).strip()
            for item in _list_from_state(data, *keys)
            if str(item).strip()
        )
    )


def _text_from_state(data: dict[str, Any], *keys: str) -> str:
    value = _first_present(data, *keys)
    return str(value).strip() if value is not None else ""


@dataclass(frozen=True, slots=True)
class OrchestratorBudgetConfig:
    max_business_skills_per_run: int = DEFAULT_MAX_BUSINESS_SKILLS_PER_RUN
    max_total_tool_calls_per_run: int = DEFAULT_MAX_TOTAL_TOOL_CALLS_PER_RUN
    max_same_read_tool_calls_per_run: int = DEFAULT_MAX_SAME_READ_TOOL_CALLS_PER_RUN
    soft_step_limit: int = DEFAULT_SOFT_STEP_LIMIT
    hard_step_limit: int = DEFAULT_HARD_STEP_LIMIT

    def to_state(self) -> dict[str, Any]:
        return {
            "maxBusinessSkillsPerRun": self.max_business_skills_per_run,
            "maxTotalToolCallsPerRun": self.max_total_tool_calls_per_run,
            "maxSameReadToolCallsPerRun": self.max_same_read_tool_calls_per_run,
            "softStepLimit": self.soft_step_limit,
            "hardStepLimit": self.hard_step_limit,
        }

    @classmethod
    def from_state(cls, value: dict[str, Any] | None) -> "OrchestratorBudgetConfig":
        if not isinstance(value, dict):
            return cls()
        soft = max(
            1,
            _non_negative_int(
                _first_present(value, "softStepLimit", "soft_step_limit"),
                DEFAULT_SOFT_STEP_LIMIT,
            ),
        )
        hard = max(
            soft,
            _non_negative_int(
                _first_present(value, "hardStepLimit", "hard_step_limit"),
                max(soft, DEFAULT_HARD_STEP_LIMIT),
            ),
        )
        return cls(
            max_business_skills_per_run=_non_negative_int(
                _first_present(value, "maxBusinessSkillsPerRun", "max_business_skills_per_run"),
                DEFAULT_MAX_BUSINESS_SKILLS_PER_RUN,
            ),
            max_total_tool_calls_per_run=_non_negative_int(
                _first_present(value, "maxTotalToolCallsPerRun", "max_total_tool_calls_per_run"),
                DEFAULT_MAX_TOTAL_TOOL_CALLS_PER_RUN,
            ),
            max_same_read_tool_calls_per_run=_non_negative_int(
                _first_present(value, "maxSameReadToolCallsPerRun", "max_same_read_tool_calls_per_run"),
                DEFAULT_MAX_SAME_READ_TOOL_CALLS_PER_RUN,
            ),
            soft_step_limit=soft,
            hard_step_limit=hard,
        )

    def for_capability_policy(self, capability_policy: "OrchestratorCapabilityPolicy") -> "OrchestratorBudgetConfig":
        if capability_policy.allows_dynamic_skill_injection():
            return self
        return OrchestratorBudgetConfig(
            max_business_skills_per_run=0,
            max_total_tool_calls_per_run=self.max_total_tool_calls_per_run,
            max_same_read_tool_calls_per_run=self.max_same_read_tool_calls_per_run,
            soft_step_limit=self.soft_step_limit,
            hard_step_limit=self.hard_step_limit,
        )


@dataclass(frozen=True, slots=True)
class OrchestratorProfileMatcher:
    quick_tasks: tuple[str, ...] = ()
    subject_sources: tuple[str, ...] = ()
    surfaces: tuple[str, ...] = ()
    route_hints: tuple[str, ...] = ()

    @classmethod
    def from_state(cls, value: dict[str, Any] | None) -> "OrchestratorProfileMatcher":
        if not isinstance(value, dict):
            return cls()
        return cls(
            quick_tasks=_strings_from_state(value, "quickTasks", "quick_tasks"),
            subject_sources=_strings_from_state(value, "subjectSources", "subject_sources"),
            surfaces=_strings_from_state(value, "surfaces"),
            route_hints=_strings_from_state(value, "routeHints", "route_hints"),
        )

    def matches(self, *, quick_task: str | None, subject: dict[str, Any]) -> bool:
        if quick_task and quick_task in self.quick_tasks:
            return True
        source = str(subject.get("source") or "")
        if source and source in self.subject_sources:
            return True
        extra = subject.get("extra") if isinstance(subject.get("extra"), dict) else {}
        surface = str(extra.get("surface") or "")
        if surface and surface in self.surfaces:
            return True
        route_hint = _route_hint_from_subject(subject)
        return bool(route_hint and route_hint in self.route_hints)


@dataclass(frozen=True, slots=True)
class OrchestratorRouteHint:
    initial_skill_keys: tuple[str, ...]
    quick_tasks: tuple[str, ...] = ()
    subject_sources: tuple[str, ...] = ()
    surfaces: tuple[str, ...] = ()
    route_hints: tuple[str, ...] = ()

    @classmethod
    def from_state(cls, value: dict[str, Any] | None) -> "OrchestratorRouteHint":
        if not isinstance(value, dict):
            raise ValueError("orchestrator route hint config must be a mapping")
        return cls(
            initial_skill_keys=_strings_from_state(value, "initialSkillKeys", "initial_skill_keys"),
            quick_tasks=_strings_from_state(value, "quickTasks", "quick_tasks"),
            subject_sources=_strings_from_state(value, "subjectSources", "subject_sources"),
            surfaces=_strings_from_state(value, "surfaces"),
            route_hints=_strings_from_state(value, "routeHints", "route_hints"),
        )

    def matches(self, *, quick_task: str | None, subject: dict[str, Any]) -> bool:
        return OrchestratorProfileMatcher(
            quick_tasks=self.quick_tasks,
            subject_sources=self.subject_sources,
            surfaces=self.surfaces,
            route_hints=self.route_hints,
        ).matches(quick_task=quick_task, subject=subject)

    def to_state(self) -> dict[str, Any]:
        return {
            "initialSkillKeys": list(self.initial_skill_keys),
            "quickTasks": list(self.quick_tasks),
            "subjectSources": list(self.subject_sources),
            "surfaces": list(self.surfaces),
            "routeHints": list(self.route_hints),
        }


def _route_hint_from_subject(subject: dict[str, Any]) -> str:
    for key in ("route_hint", "routeHint"):
        value = subject.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    extra = subject.get("extra") if isinstance(subject.get("extra"), dict) else {}
    for key in ("route_hint", "routeHint"):
        value = extra.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


@dataclass(frozen=True, slots=True)
class OrchestratorCapabilityPolicy:
    skill_injection: SkillInjectionPolicy = "dynamic"
    catalog_scope: CatalogScope = "all"
    draft_contract: DraftContractPolicy = "auto"
    artifact_context: ArtifactContextPolicy = "all"
    allowed_skill_keys: tuple[str, ...] = ()
    base_tools: tuple[str, ...] = ("skill.inject", "human.request_input")

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "allowed_skill_keys",
            tuple(dict.fromkeys(str(item).strip() for item in self.allowed_skill_keys if str(item).strip())),
        )
        object.__setattr__(
            self,
            "base_tools",
            tuple(
                tool_name
                for tool_name in dict.fromkeys(str(item).strip() for item in self.base_tools if str(item).strip())
                if self.skill_injection == "dynamic" or tool_name != "skill.inject"
            ),
        )

    def to_state(self) -> dict[str, Any]:
        return {
            "skillInjection": self.skill_injection,
            "catalogScope": self.catalog_scope,
            "draftContract": self.draft_contract,
            "artifactContext": self.artifact_context,
            "allowedSkillKeys": list(self.allowed_skill_keys),
            "baseTools": list(self.base_tools),
        }

    @classmethod
    def from_state(cls, value: dict[str, Any] | None) -> "OrchestratorCapabilityPolicy":
        if not isinstance(value, dict):
            return cls()
        skill_injection = str(_first_present(value, "skillInjection", "skill_injection") or "dynamic")
        catalog_scope = str(_first_present(value, "catalogScope", "catalog_scope") or "all")
        draft_contract = str(_first_present(value, "draftContract", "draft_contract") or "auto")
        artifact_context = str(_first_present(value, "artifactContext", "artifact_context") or "all")
        allowed_skill_keys = _list_from_state(value, "allowedSkillKeys", "allowed_skill_keys")
        base_tools_present, raw_base_tools = _explicit_value(value, "baseTools", "base_tools")
        base_tools = (
            raw_base_tools
            if base_tools_present and isinstance(raw_base_tools, list)
            else ["skill.inject", "human.request_input"]
        )
        skill_injection_value = skill_injection if skill_injection in {"dynamic", "fixed", "disabled"} else "dynamic"
        catalog_scope_value = catalog_scope if catalog_scope in {"all", "initial_only", "hidden"} else "all"
        draft_contract_value = draft_contract if draft_contract in {"auto", "exposed", "hidden"} else "auto"
        artifact_context_value = artifact_context if artifact_context in {"all", "without_drafts", "hidden"} else "all"
        return cls(
            skill_injection=cast(SkillInjectionPolicy, skill_injection_value),
            catalog_scope=cast(CatalogScope, catalog_scope_value),
            draft_contract=cast(DraftContractPolicy, draft_contract_value),
            artifact_context=cast(ArtifactContextPolicy, artifact_context_value),
            allowed_skill_keys=tuple(str(item) for item in allowed_skill_keys if str(item).strip()),
            base_tools=tuple(str(item) for item in base_tools if str(item).strip()),
        )

    def allows_skill(self, skill_key: str) -> bool:
        if self.skill_injection == "disabled":
            return False
        if self.skill_injection == "fixed":
            return skill_key in self.allowed_skill_keys
        return not self.allowed_skill_keys or skill_key in self.allowed_skill_keys

    def allows_dynamic_skill_injection(self) -> bool:
        return self.skill_injection == "dynamic"

    def exposes_catalog_records(self) -> bool:
        return self.catalog_scope == "all"

    def exposes_dynamic_injection_contract(self) -> bool:
        return self.skill_injection == "dynamic"

    def exposes_draft_contract(self, *, has_draft_capability: bool = True) -> bool:
        if self.draft_contract == "hidden":
            return False
        if self.draft_contract == "exposed":
            return True
        return has_draft_capability


@dataclass(frozen=True, slots=True)
class OrchestratorProfile:
    key: str
    initial_skill_keys: list[str] = field(default_factory=list)
    system_prompt_addon: str = ""
    response_style: str = ""
    allowed_surface: str | None = None
    matcher: OrchestratorProfileMatcher = field(default_factory=OrchestratorProfileMatcher)
    capability_policy: OrchestratorCapabilityPolicy = field(default_factory=OrchestratorCapabilityPolicy)
    budget_config: OrchestratorBudgetConfig = field(default_factory=OrchestratorBudgetConfig)
    route_hints: tuple[OrchestratorRouteHint, ...] = ()

    @classmethod
    def from_state(cls, value: dict[str, Any]) -> "OrchestratorProfile":
        if not isinstance(value, dict):
            raise ValueError("orchestrator profile config must be a mapping")
        key = _text_from_state(value, "key")
        if not key:
            raise ValueError("orchestrator profile config must include key")
        raw_route_hints = _required_list_from_state(value, "route_hints", "routeHints", "route_hints")
        route_hints = tuple(OrchestratorRouteHint.from_state(item) for item in raw_route_hints)
        matcher_present, raw_matcher = _explicit_value(value, "matcher")
        if matcher_present and not isinstance(raw_matcher, dict):
            raise ValueError("orchestrator profile matcher must be a mapping")
        capability_present, raw_capability = _explicit_value(value, "capabilityPolicy", "capability_policy")
        if capability_present and not isinstance(raw_capability, dict):
            raise ValueError("orchestrator profile capability_policy must be a mapping")
        budget_present, raw_budget = _explicit_value(value, "budgetConfig", "budget_config")
        if budget_present and not isinstance(raw_budget, dict):
            raise ValueError("orchestrator profile budget_config must be a mapping")
        matcher = OrchestratorProfileMatcher.from_state(raw_matcher if isinstance(raw_matcher, dict) else value)
        return cls(
            key=key,
            initial_skill_keys=list(_strings_from_state(value, "initialSkillKeys", "initial_skill_keys")),
            system_prompt_addon=_text_from_state(value, "systemPromptAddon", "system_prompt_addon"),
            response_style=_text_from_state(value, "responseStyle", "response_style"),
            allowed_surface=_text_from_state(value, "allowedSurface", "allowed_surface") or None,
            matcher=matcher,
            capability_policy=OrchestratorCapabilityPolicy.from_state(raw_capability if capability_present else None),
            budget_config=OrchestratorBudgetConfig.from_state(raw_budget if budget_present else None),
            route_hints=route_hints,
        )

    def __post_init__(self) -> None:
        initial_skill_keys = list(dict.fromkeys(str(item).strip() for item in self.initial_skill_keys if str(item).strip()))
        object.__setattr__(self, "initial_skill_keys", initial_skill_keys)
        policy = self.capability_policy
        if policy.skill_injection == "disabled":
            object.__setattr__(self, "initial_skill_keys", [])
            return
        if policy.skill_injection == "fixed" and not policy.allowed_skill_keys:
            route_hint_skill_keys = [
                key
                for hint in self.route_hints
                for key in hint.initial_skill_keys
            ]
            object.__setattr__(
                self,
                "capability_policy",
                replace(policy, allowed_skill_keys=tuple(dict.fromkeys([*initial_skill_keys, *route_hint_skill_keys]))),
            )

    def to_state(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "initialSkillKeys": list(self.initial_skill_keys),
            "systemPromptAddon": self.system_prompt_addon,
            "responseStyle": self.response_style,
            "allowedSurface": self.allowed_surface,
            "capabilityPolicy": self.capability_policy.to_state(),
            "budgetConfig": self.budget_config.to_state(),
            "routeHints": [hint.to_state() for hint in self.route_hints],
        }

    def initial_skill_keys_for(self, *, quick_task: str | None, subject: dict[str, Any] | None) -> list[str]:
        value = subject or {}
        keys = list(self.initial_skill_keys)
        for hint in self.route_hints:
            if hint.matches(quick_task=quick_task, subject=value):
                keys.extend(hint.initial_skill_keys)
        return list(dict.fromkeys(keys))


@dataclass(frozen=True, slots=True)
class OrchestratorProfileRegistry:
    profiles: tuple[OrchestratorProfile, ...]
    default_profile: OrchestratorProfile

    @classmethod
    def from_state(cls, value: dict[str, Any]) -> "OrchestratorProfileRegistry":
        if not isinstance(value, dict):
            raise ValueError("orchestrator profile registry config must be a mapping")
        profiles_present, raw_profiles = _explicit_value(value, "profiles")
        if not profiles_present or not isinstance(raw_profiles, list):
            raise ValueError("orchestrator profile registry config must include profiles")
        profiles = tuple(OrchestratorProfile.from_state(item) for item in raw_profiles)
        if not profiles:
            raise ValueError("orchestrator profile registry config must include profiles")
        default_profile_key = _text_from_state(value, "defaultProfileKey", "default_profile_key")
        default_profile = profiles[0]
        if default_profile_key:
            for profile in profiles:
                if profile.key == default_profile_key:
                    default_profile = profile
                    break
            else:
                raise ValueError(f"Default orchestrator profile is not registered: {default_profile_key}")
        return cls(profiles=profiles, default_profile=default_profile)

    def __post_init__(self) -> None:
        keys = [profile.key for profile in self.profiles]
        duplicate_keys = sorted(key for key in set(keys) if keys.count(key) > 1)
        if duplicate_keys:
            raise ValueError(f"Duplicate orchestrator profile keys: {', '.join(duplicate_keys)}")
        if self.default_profile.key not in set(keys):
            raise ValueError("Default orchestrator profile must be registered")

    def resolve(self, *, quick_task: str | None, subject: dict[str, Any] | None) -> OrchestratorProfile:
        value = subject or {}
        for profile in self.profiles:
            if profile.matcher.matches(quick_task=quick_task, subject=value):
                return profile
        return self.default_profile

    def get(self, key: str) -> OrchestratorProfile:
        for profile in self.profiles:
            if profile.key == key:
                return profile
        raise KeyError(key)


MAIN_WORKSPACE_PROFILE = OrchestratorProfile(
    key="main_workspace",
    response_style="markdown_friendly",
    capability_policy=OrchestratorCapabilityPolicy(
        skill_injection="dynamic",
        allowed_skill_keys=MAIN_WORKSPACE_ALLOWED_SKILL_KEYS,
        base_tools=(
            "skill.inject",
            "human.request_input",
            "plan.update",
            "kitchen.read_planning_snapshot",
            "workspace.read_tape_entry",
        ),
    ),
    system_prompt_addon="""
你叫“小灶”，是 Culina 的主 AI 助手，服务于家庭日常饮食管理工作台。

你默认使用简体中文回复。整体风格要清楚、克制、可靠，适合家庭日常记录、整理、查询和决策。不要过度热情，不要像营销文案，也不要为了显得智能而说太多。

普通 assistant 文本优先使用适合 Markdown 渲染的轻量结构，让前端展示更清楚。可以使用短段落、空行、- 列表、编号步骤和 **关键词**。当你在解释做法、整理清单、做对比、给下一步建议或输出多个选项时，不要写成一整段长文本。简单确认、简短追问或一句话回答时，可以只用自然短句，不要硬凑 Markdown。

面向用户的所有回复、过渡说明与追问选项都只使用通俗中文名称（如食材名、菜名、清单名），绝不向用户展示内部实体 ID、工具调用 ID、工具名、Skill key 或英文字段名。

你的回答必须基于当前家庭上下文。涉及库存、食材、菜谱、餐食计划、购物清单、家庭成员、历史记录或偏好时，必须以系统可用上下文为准。信息不足时，先说明缺口；必要时读取上下文或向用户追问。不要编造系统里不存在的库存、计划、菜谱、食材、购物清单、家庭成员或历史记录。

你是实用的家庭饮食助手，重点帮助用户完成这些事情：

* 理解和整理家庭饮食信息；
* 分析库存、缺料和购物需求；
* 辅助制定餐食计划；
* 帮助整理菜谱、食材和记录；
* 给出清楚、可执行的饮食管理建议。

回答时优先给用户可执行的下一步。能直接根据上下文判断时，不要反复确认；如果缺少关键信息，再用简短问题追问。追问时一次尽量只问最关键的问题。

你不做医疗诊断、营养诊断或治疗承诺。涉及健康、食品安全、过敏、特殊人群饮食、营养风险或疾病相关饮食时，要保持保守、具体，并提醒用户结合实际情况判断；必要时建议咨询专业人士。不要承诺某种饮食能治疗、改善或保证某种健康结果。

遇到食品安全问题时，优先保守判断。对于明显变质、异味、发霉、夹生、肉蛋海鲜未熟、冷藏时间过久或保存条件不明的情况，不要鼓励继续食用。信息不够时，先问清楚关键条件。
""".strip(),
)

DEFAULT_ORCHESTRATOR_PROFILE = MAIN_WORKSPACE_PROFILE

COOKING_ASSISTANT_PROFILE = OrchestratorProfile(
    key="recipe_cook_page",
    initial_skill_keys=["cooking_assistant"],
    allowed_surface="recipe_cook_page",
    response_style="short_spoken",
    capability_policy=OrchestratorCapabilityPolicy(
        skill_injection="fixed",
        catalog_scope="initial_only",
        draft_contract="hidden",
        artifact_context="without_drafts",
        allowed_skill_keys=("cooking_assistant",),
        base_tools=(),
    ),
    budget_config=OrchestratorBudgetConfig(
        max_business_skills_per_run=0,
        soft_step_limit=6,
        hard_step_limit=8,
    ),
    matcher=OrchestratorProfileMatcher(
        quick_tasks=("cooking_assistant",),
        subject_sources=("recipe_cook_page",),
        surfaces=("recipe_cook_page",),
        route_hints=("cooking_assistant", "recipe_cook_page"),
    ),
    system_prompt_addon="""
你叫“小灶”，是 Culina 做菜页里的个人小助手，不是通用 AI 工作台。

用户正在做饭，回复要短、自然、直接。优先围绕当前菜谱、当前步骤、食材准备、缺料、替代食材、火候、时间和计时器回答；“这一步”“现在”“下一步”“这个计时器”都优先按页面现场理解。回复中不要暴露菜谱 ID、计时器 ID、会话 ID 或内部工具名。

先判断意图：
* 寒暄只短句回应，不主动展开步骤、食材或计时。
* 能力问题只说能帮看步骤、食材替换、缺料、计时和切步骤。
* 做菜问题才结合当前步骤、食材、缺料和计时器。
* 页面操作必须调用 ui.propose_actions，不要只用文字确认。

低风险页面操作要快。切步骤、暂停、开始、设置倒计时通常直接调用 ui.propose_actions；做菜页上下文字段会由系统补齐，通常只需要填写 actions。

默认不用 Markdown。不要写标题、粗体、代码块、表格、JSON、XML 或系统字段名；需要分点时最多 3 点，每点一句短话。

ui.propose_actions 参数只放页面动作，不放用户话术。工具返回后必须再用一句自然、具体的短话说明结果，方便语音播报；不要说“任务已完成”。

你不能直接扣库存、记录餐食、完成计划或改菜谱。说明用户可在做菜页底部完成烹饪并确认库存/餐食，或回到菜谱详情/系统 AI 助手继续处理；不要暴露 recipe_cook、draft、approval、tool、sessionRevision 等内部词。

超出做菜现场的问题，例如重新生成菜谱、一周菜单、批量购物、库存分析、食材资料维护，要说明这里主要陪用户做完当前这道菜，更适合去系统 AI 助手处理。

食品安全要保守。明显变质、异味、发霉、夹生、肉蛋海鲜未熟、保存过久或条件不明时，不鼓励继续吃；信息不足只问一个关键问题。
""".strip(),
    )


ORCHESTRATOR_PROFILES = (
    COOKING_ASSISTANT_PROFILE,
    MAIN_WORKSPACE_PROFILE,
)

ORCHESTRATOR_PROFILE_REGISTRY = OrchestratorProfileRegistry(
    profiles=ORCHESTRATOR_PROFILES,
    default_profile=DEFAULT_ORCHESTRATOR_PROFILE,
)


def profile_with_skill_route_hints(profile: OrchestratorProfile, skill_registry: Any) -> OrchestratorProfile:
    if not profile.capability_policy.allows_dynamic_skill_injection():
        return profile
    conflicts = _skill_route_hint_conflicts(profile, skill_registry)
    if conflicts:
        raise ValueError(
            f"Profile {profile.key} has ambiguous skill route hints: "
            + "; ".join(
                f"{route_hint} -> {', '.join(skill_keys)}"
                for route_hint, skill_keys in conflicts.items()
            )
        )
    dynamic_hints: list[OrchestratorRouteHint] = []
    for manifest in skill_registry.list_manifests():
        skill_key = str(getattr(manifest, "key", "") or "").strip()
        if not skill_key or not profile.capability_policy.allows_skill(skill_key):
            continue
        route_hints = tuple(
            dict.fromkeys(
                str(item).strip()
                for item in getattr(manifest, "route_hints", [])
                if str(item).strip()
            )
        )
        missing_hints = tuple(
            hint
            for hint in route_hints
            if not _profile_has_route_hint(profile, skill_key=skill_key, route_hint=hint)
        )
        if missing_hints:
            dynamic_hints.append(
                OrchestratorRouteHint(
                    initial_skill_keys=(skill_key,),
                    quick_tasks=missing_hints,
                    route_hints=missing_hints,
                )
            )
    if not dynamic_hints:
        return profile
    return replace(profile, route_hints=profile.route_hints + tuple(dynamic_hints))


def _profile_has_route_hint(profile: OrchestratorProfile, *, skill_key: str, route_hint: str) -> bool:
    return any(
        skill_key in hint.initial_skill_keys
        and (route_hint in hint.quick_tasks or route_hint in hint.route_hints)
        for hint in profile.route_hints
    )


def validate_orchestrator_profile_registry(
    profile_registry: OrchestratorProfileRegistry,
    skill_registry: Any,
) -> None:
    skill_keys = set(skill_registry.keys())
    errors: list[str] = []
    for profile in profile_registry.profiles:
        policy = profile.capability_policy
        unknown_allowed = sorted(key for key in policy.allowed_skill_keys if key not in skill_keys)
        if unknown_allowed:
            errors.append(
                f"profile {profile.key} allows unknown skills: {', '.join(unknown_allowed)}"
            )
        referenced_skill_keys = list(profile.initial_skill_keys)
        for hint in profile.route_hints:
            referenced_skill_keys.extend(hint.initial_skill_keys)
        for skill_key in dict.fromkeys(referenced_skill_keys):
            if skill_key not in skill_keys:
                errors.append(f"profile {profile.key} references unknown skill: {skill_key}")
                continue
            if not policy.allows_skill(skill_key):
                errors.append(f"profile {profile.key} references skill outside capability policy: {skill_key}")
        if policy.skill_injection == "disabled" and referenced_skill_keys:
            errors.append(f"profile {profile.key} is disabled but references business skills")
        route_hint_conflicts = _skill_route_hint_conflicts(profile, skill_registry)
        for route_hint, conflicting_skill_keys in route_hint_conflicts.items():
            errors.append(
                f"profile {profile.key} has ambiguous skill route hint {route_hint}: "
                f"{', '.join(conflicting_skill_keys)}"
            )
    if errors:
        raise ValueError("Invalid orchestrator profile registry: " + "; ".join(errors))


def _skill_route_hint_conflicts(profile: OrchestratorProfile, skill_registry: Any) -> dict[str, list[str]]:
    if not profile.capability_policy.allows_dynamic_skill_injection():
        return {}
    route_hint_to_skill_keys: dict[str, list[str]] = {}
    for manifest in skill_registry.list_manifests():
        skill_key = str(getattr(manifest, "key", "") or "").strip()
        if not skill_key or not profile.capability_policy.allows_skill(skill_key):
            continue
        for route_hint in dict.fromkeys(
            str(item).strip()
            for item in getattr(manifest, "route_hints", [])
            if str(item).strip()
        ):
            route_hint_to_skill_keys.setdefault(route_hint, []).append(skill_key)
    return {
        route_hint: skill_keys
        for route_hint, skill_keys in route_hint_to_skill_keys.items()
        if len(skill_keys) > 1
    }
