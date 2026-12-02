# PR-H1-04: `ContextAssembler`（原生多轮 + 稳定前缀 + 图片按步卸载）、批量/复合读工具与 Skill v2 清退实施计划

> **面向执行者**：逐任务按 TDD（红灯 -> 最小实现 -> 绿灯）推进，所有代码严格在隔离 worktree `/Users/zyf/IdeaProjects/Culina/.worktrees/ai-harness-v2` 落地。不引入生产双轨开关，严格落实 Spec §5.1、§5.2、§5.3、§6.3、§11 的强制删除清单与安全红线。

**目标**：彻底废弃单条巨型 JSON 打包（`payloads.py`）和逐轮变异的工具 Schema（`tool_schemas.py`），建立三层 Append-Only 原生多轮编排器 `ContextAssembler`，补齐 4 个高内聚批量/复合只读工具（`kitchen.read_planning_snapshot`、`recipe.batch_preview_cook`、`ingredient.batch_resolve`、`food.batch_resolve`），实现本 Run 多轮步骤图片块按步卸载，并彻底清除 Skill v2 旧加载分支与 `to_catalog_record()` 别名。

**技术栈**：Python 3.12、SQLAlchemy 2、FastAPI/Pydantic v2、pytest、`SingleTurnModelProvider` / `run_single_turn_tool_loop`、`WorkspaceOrchestratorAgent`。

---

## 0. 范围与强制删除清单（对应 Spec §5.1–§5.3、§6.3、§11）

### 核心交付
1. **`ContextAssembler`** (`backend/app/ai/workflows/orchestrator/context_assembler.py`)：
   - **Layer 0（小而稳定的前缀）**：
     - 精简无时间戳、无易变态的 `system` 提示词 + Canonical 排序 Skill Routing Catalog；
     - 稳定 `tools` 列表：`skill.inject` 使用固定 `enum`（按 profile 允许的 Skill 排序）与固定 `maxItems = base_budget_config.max_business_skills_per_run`，跨步永不缩减 `maxItems` 或动态移除 `skill.inject`（预算超限仍由 `execute_skill_injection` 明确返回 `skill_budget_exhausted`）；`recipe_cook_page` 的 `ui.propose_actions` 精简 Schema 收拢到 `ContextAssembler.visible_tools(...)`；所有返回工具严格按 `name` Canonical 排序、只增不减；
     - `main_workspace` 基座工具扩展为 `("skill.inject", "human.request_input", "kitchen.read_planning_snapshot")`，`SkillInjectionManager` 允许基座声明 `control` 或 `read` 工具（继续绝对禁止 `write`/`draft`），`plain_explainer`（`disabled`）和 `recipe_cook_page` 保持原有严格最小基座不扩散读权限。
   - **Layer 1（原生多轮历史与当前用户消息，Append-Only）**：
     - 保留可选稳定 `stableSubject` 前缀消息（如 `recipe_cook_page` 静态菜谱上下文）；
     - 将 `context.conversation` 编排为原生 `user` / `assistant` 多轮消息数组，历史轮次中的图片仅保留紧凑 `image_ref` 文本摘要（绝不重发历史原图二进制），历史消息中的 `artifacts` 按 `capability_policy.artifact_context` 过滤后以紧凑摘要附加在对应消息上；
     - 当前用户消息承载本轮文本与本轮 `ProviderImageInput` 原始图片块（仅在 Round 1 随多模态消息发出）。
   - **Layer 2（易变动态注记，仅附在最新尾部用户消息）**：
     - 在最后一条 `user` 消息尾部附带 `<runtime_context>` JSON 块：分钟级家庭本地时间（`localDate`、`localTimeMinute`、`suggestedMealType`，移除毫秒/秒级抖动以保护 KV Cache）、`quickTask`、剔除 `stableContext` 后的运行时 `subject`、过滤后的 `currentRunArtifacts` / `previousResults` 与 `injectedSkills` / `allowedDraftTypes`。
   - **步骤级图片块卸载（Spec §5.3）**：
     - 在 `ContextAssembler` / `messages.py` / `tool_loop.py` 实现 `offload_historical_image_blocks(messages)`：Round 1 完整发送本轮视觉图片块（保留内部 `_media_id` / `_filename` 元数据，线缆序列化时严格剥离 `_*` 键）；进入 Round 2+ 后，自动将前面 `user` 消息中的 `image_url` / `input_image` 大载荷替换为紧凑 `{"type": "image_ref", "mediaId": "...", "extractedSummary": "..."}` 文本引用，避免后续每步重复消耗 1k–2k Vision Tokens。
2. **4 个高内聚批量/复合只读工具（Spec §6.3）**：
   - `kitchen.read_planning_snapshot`（`backend/app/ai/tools/catalog/kitchen.py`）：单 Session 返回严格受众隔离（按 `AIConversation.visibility` + `created_by` 判定 `audienceScope: "family" | "private"`，默认 fail-closed `"family"`）的家庭偏好/忌口/成员摘要、可用/临期/低库存统计与高优条目、近 7 天餐食记录、未来 3 天已排计划与待买清单摘要；不产生终端卡，仅做只读聚合。
   - `recipe.batch_preview_cook`（`backend/app/ai/tools/catalog/recipe.py`）：单 Session 批量查询最多 20 道候选菜谱（严格 `family_id` 隔离，跨家庭 ID 立即拒绝 `family_scope_violation`），复用 `build_cook_inventory_plan` 返回每道菜的库存匹配度、缺料列表及临期优先消耗分（`expiringPriorityScore`），并输出排序后的 `rankedRecipeIds`。
   - `ingredient.batch_resolve` 与 `food.batch_resolve`（`backend/app/ai/tools/catalog/resolution.py`）：支持简洁 `names: list[str]`（1–30 项）+ 可选 `limitPerItem`（1–5），复用 `_resolve_items` 批量精确匹配 + 语义候选回落（`food.batch_resolve` 覆盖全类型家庭 `Food`，并支持可选 `foodTypes` 过滤），返回 `results`、`exactCount`、`missingNames`、`ambiguousNames`。
   - 同步更新相关 Skill 的 `skill.yaml`（`allowed_tools` + `completion_policy.followup_required_tools`）与 `SKILL.md` 指引（如 `meal_plan`、`recipe_cook`、`recipe_draft`、`inventory_analysis`、`shopping_list`、`ingredient_profile`、`food_profile`、`meal_log`）。
3. **评测工具前缀策略对比指标（Spec §5.2）**：
   - 在 `backend/app/ai/evals/benchmark_loader.py` 新增只读对比度量函数 `compare_tool_prefix_strategies()`，量化输出“小基座 + 按 Skill 增量加载”与“全量静态化”在冷启动/单 Skill/多 Skill 场景下的工具 Schema 字符数与估算 Token 对照（不引入任何生产运行时开关）。

### 强制删除清单（Spec §11）
- 删除 `backend/app/ai/workflows/orchestrator/payloads.py`
- 删除 `backend/app/ai/workflows/orchestrator/tool_schemas.py`
- 删除 `backend/app/ai/skills/loader.py` 中全部 Skill v2 旧加载分支（只接受 `version: 3`），`SkillManifest.contract_version` 默认值改为 `3`，`registry.py` 去掉 `if manifest.contract_version == 3:` 分支
- 删除 `SkillManifest.to_catalog_record()` 别名（`SkillCompletionPolicy.to_catalog_record()` 同步收敛为 `to_record()`，全仓清零 `to_catalog_record` 调用）

---

## 1. 逐任务 TDD 实施步骤

### Task 1: Skill v2 清理与 `to_catalog_record()` 彻底删除
- **修改文件**：
  - `backend/app/ai/skills/base.py`
  - `backend/app/ai/skills/loader.py`
  - `backend/app/ai/skills/registry.py`
  - `backend/app/ai/workflows/orchestrator/skill_injection.py`
  - `backend/app/api/ai.py`
  - `backend/tests/ai_infra/test_skill_loader.py`
  - `backend/tests/ai_infra/test_ai_draft_then_policy_contract.py`
- **TDD 步骤**：
  1. 先更新 `test_skill_loader.py`：把“接受 v2 `skill.yaml`”测试改为“拒绝 `version: 2` 并明确报 `must declare version: 3`”；临时测试清单升级为 `version: 3`（含 `routing`、`attachment_policy`）；移除对 `to_catalog_record()` 的调用改为 `to_execution_record()` / `to_routing_record()`，并断言 `not hasattr(SkillManifest, "to_catalog_record")`。
  2. 运行定向 pytest 验证红灯。
  3. 清理 `loader.py`、`base.py`、`registry.py`、`skill_injection.py`、`api/ai.py` 后重跑 `pytest tests/ai_infra/test_skill_loader.py tests/ai_infra/test_skill_contract_v3.py tests/ai_infra/test_ai_draft_then_policy_contract.py -q` 验证全绿。

### Task 2: 新增 4 个高内聚批量/复合只读工具 + Skill 清单接入
- **新建/修改文件**：
  - 新建 `backend/app/ai/tools/catalog/kitchen.py`（`kitchen.read_planning_snapshot`）
  - 修改 `backend/app/ai/tools/catalog/recipe.py`（`recipe.batch_preview_cook`）
  - 修改 `backend/app/ai/tools/catalog/resolution.py`（`ingredient.batch_resolve`、`food.batch_resolve`）
  - 修改 `backend/app/ai/tools/catalog/__init__.py`、`backend/app/ai/tools/registry.py`
  - 修改 `backend/app/ai/skills/catalog/*/skill.yaml`（为对应业务 Skill 注册新批量读工具与 `completion_policy.followup_required_tools`）
  - 新建 `backend/tests/ai_infra/test_batch_and_snapshot_tools.py`
- **关键安全与边界测试**：
  - `kitchen.read_planning_snapshot`：
    - 验证单次返回家庭偏好/忌口/成员摘要、可用/临期/低库存汇总、近 7 天餐食、未来 3 天计划、待买清单；
    - 验证严格 `family_id` 隔离（不泄漏其他家庭数据）；
    - 验证受众隔离：`FAMILY` 公开会话返回 `audienceScope == "family"`，`PRIVATE` 本人会话返回 `audienceScope == "private"`，他人无权访问或不存在会话 fail-closed 为 `"family"`；
    - 验证不返回 `card`（非终态工具，`requires_followup=True`）。
  - `recipe.batch_preview_cook`：
    - 验证单次批量预览多道菜谱，正确计算 `canCookNow`、`shortages`、`expiringMatchCount`、`expiringPriorityScore`、`rankedRecipeIds` 与 `servingsMap` 覆写；
    - 验证跨家庭 `recipeId` 立即抛出 `ToolExecutionError(code="family_scope_violation")`；
    - 验证超出 20 项输入被 JSON Schema 拒绝。
  - `ingredient.batch_resolve` & `food.batch_resolve`：
    - 验证批量精确匹配、语义候选、ambiguous、missing 分类及严格 `family_id` 隔离；
    - 验证 `food.batch_resolve` 覆盖自制/外卖/成品等所有类型并支持可选 `foodTypes` 过滤；
    - 验证超出 30 项输入被 Schema 拒绝。

### Task 3: 原生多轮 `ProviderUserInput.messages` + 步骤级图片块卸载 + `prompt_cache` 稳定键
- **修改文件**：
  - `backend/app/ai/runtime/types.py`（`ProviderUserInput.messages: list[dict[str, Any]]`）
  - `backend/app/ai/runtime/messages.py`（支持 `ProviderUserInput.messages` 转换为原生 Chat / Responses 消息数组，保留内部 `_media_id`/`_filename` 元数据，并实现 `offload_historical_image_blocks`）
  - `backend/app/ai/runtime/single_turn.py`（线缆序列化严格过滤 `_*` 内部键）
  - `backend/app/ai/runtime/prompt_cache.py`（支持原生多轮 `ProviderUserInput`，哈希仅绑定 `model + system + prefix_messages + model_tools`，确保跨步/跨轮 `promptCacheKey` 稳定）
  - `backend/app/ai/runtime/tool_loop.py`（Round 2+ 自动对历史 `messages` 执行 `offload_historical_image_blocks`，避免后续每步重传原始图片字节）
- **TDD 测试**：
  - 原生多轮消息同时通过 `OpenAIChatSingleTurnProvider` 与 `OpenAIResponsesSingleTurnProvider` 正确映射 `system + [user, assistant, user]`；
  - 含当前图片的 2 轮工具调用：Round 1 线缆载荷包含 `data:image/...` 且不含 `_media_id` 脏键；Round 2 线缆载荷中该图片自动降级为 `{"type": "image_ref", "mediaId": ..., "offloaded": true}` 文本块，且 `promptCacheKey` 在工具不变时保持稳定；
  - `supports_vision=False` 模型在存在真实图片块时仍 fail-closed 报错。

### Task 4: `ContextAssembler` 落地 + 删除 `payloads.py` 与 `tool_schemas.py`
- **新建/修改/删除文件**：
  - 新建 `backend/app/ai/workflows/orchestrator/context_assembler.py`
  - 删除 `backend/app/ai/workflows/orchestrator/payloads.py`
  - 删除 `backend/app/ai/workflows/orchestrator/tool_schemas.py`
  - 修改 `backend/app/ai/workflows/orchestrator/prompts.py`（精简重复规则、Canonical 排序 catalog/metadata）
  - 修改 `backend/app/ai/workflows/orchestrator/profiles.py`（`MAIN_WORKSPACE_PROFILE.capability_policy.base_tools = ("skill.inject", "human.request_input", "kitchen.read_planning_snapshot")`）
  - 修改 `backend/app/ai/workflows/orchestrator/skill_injection.py`（基座工具允许 `control` 与 `read`，仍禁止 `write`/`draft`；返回工具严格按 `name` 排序）
  - 修改 `backend/app/ai/workflows/orchestrator/skill_runtime.py`、`tools.py`、`agent.py`（统一改调 `ContextAssembler`，消除 `payloads.py` 与 `tool_schemas.py` 依赖）
  - 修改 `backend/app/ai/evals/benchmark_loader.py` & `benchmark_runner.py`（适配原生多轮 `ProviderUserInput` 解析 + 新增 `compare_tool_prefix_strategies()` 度量函数）
  - 更新测试夹具与契约测试：`tests/ai_infra/_support.py`、`test_orchestrator_profiles.py`、`test_ai_draft_then_policy_contract.py`、`test_skill_contract_v3.py`、`test_foundation.py`、`test_inventory_operations.py`、`test_product_closed_loops.py`、`test_workspace_phase_flows.py`、`test_workspace_streaming.py`
  - 新建 `backend/tests/ai_infra/test_context_assembler.py`
- **关键测试断言**：
  - 验证 `payloads.py` 与 `tool_schemas.py` 文件已物理删除；
  - 验证多轮对话编排为真实 `role: user` / `role: assistant` 原生消息数组，而非单条大 JSON；
  - 验证历史消息中的旧图片自动降级为 `image_ref` 文本，不重发历史二进制；
  - 验证 `<runtime_context>` 仅附着在最后一条用户消息尾部，时间精度为分钟级，且 `stableContext` 独立进入 Layer 0/prefix 不含易变字段；
  - 验证 `skill.inject` 的 `input_schema`（`enum` 与 `maxItems`）在注入 0、1、2、4 个 Skill 后字节级完全不变，且 `visible_tools` 始终 Canonical 排序；
  - 验证 `artifact_context` 为 `"all"` / `"without_drafts"` / `"hidden"` 时的严格过滤与越权防护。

---

## 2. 本地验证门禁

1. 定向测试：`pytest tests/ai_infra/test_context_assembler.py tests/ai_infra/test_batch_and_snapshot_tools.py tests/ai_infra/test_skill_loader.py tests/ai_infra/test_skill_contract_v3.py tests/ai_infra/test_orchestrator_profiles.py tests/ai_runtime/test_single_turn_provider.py -q`
2. 完整 AI 套件：`PYTHONPATH=. /Users/zyf/IdeaProjects/Culina/backend/.venv/bin/python scripts/run_ci_test_group.py ai`
3. AI Eval 门禁与基线对照：
   - `CULINA_AI_EVAL_REPORT_PATH=/tmp/eval-pr-h1-04.json ... pytest tests/ai_evals/ -q`
   - `scripts/check_ai_skill_eval_report.py --report /tmp/eval-pr-h1-04.json --thresholds ai_eval_thresholds.json --cases tests/ai_evals/cases/core.jsonl`
   - `scripts/run_ai_harness_benchmark.py run --mode dry-run --output /tmp/bench-pr-h1-04.json`
   - 打印 `compare_tool_prefix_strategies()` 实测对照数据
4. 静态编译与格式：`python -m compileall -q app tests` & `git diff --check`
5. 确认 PR #180 CI 全绿并 squash-merge 进 `main` 后，将本分支 cleanly rebase 到最新 `origin/main`、重跑验证、推 PR、执行双独立审计（最多两轮）并待 CI 全绿合并。
