# Culina Agent Harness v2 · PR-H0-00 真实模型评测基线与量化报告实施方案

> **For agentic workers:** 按本文档分 Task 以测试先行（TDD）顺序在隔离 worktree 分支 `feature/pr-h0-00-eval-baseline` 中实现；完成前先将分支 rebase 到合入 PR #171 后的 `origin/main`。本 PR 只建立 Wave 0 评测基线与量化标尺，不修改任何生产 AI Runtime 行为。

**Goal:** 在启动 Wave 1（Harness 瘦身与引擎重构）之前，建成 3 个家庭中性的合成端到端高压基准场景（`v2_baseline.jsonl`）、独立可重复的合成家庭评测固件、支持真实模型（本地显式 opt-in）与离线确定性 Provider 的运行器、统一量化统计与波次对比 CLI（`run` / `compare`），并附带 Tool Schema 体积静态审计，为 Wave 0 → Wave 1 → Wave 2 提供可复跑、可归因的客观基线。

**Architecture:** 在 `backend/app/ai/evals/` 下新增独立版本化契约（`harness_benchmark_case.v1` / `harness_benchmark_report.v1`），与既有 `skill_eval_*.v1` 及 `core.jsonl` 确定性 CI 门禁完全隔离、互不破坏。每次 rollout 在独立内存 SQLite 库与固定日期时钟下运行真实 `AIApplicationService.stream_chat` / `decide_approval` 与完整 Tool/Skill Registry，直接采集 SSE 首条有用事件延迟、`AIRunLLMExchange`（按 `run_id` 查询，兼容 `persist_history=False` 清理规则）、`AIRunTraceSpan`、`AIApprovalRequest` 人工确认次数及领域最终业务状态，输出脱敏 JSON 与 Markdown 报告。

**Tech Stack:** Python 3.12、FastAPI/SQLAlchemy 2（内存 SQLite 隔离环境）、Pydantic v2、Culina AI Runtime (`AIApplicationService` / `FixedChatProviderFactory` / `ProviderTransport`)、pytest。

**Spec:** `docs/superpowers/specs/2026-12-02-culina-agent-harness-v2-design.md`（§9.1、§11、§12）

---

## Global Constraints

1. **零生产行为改动**：不修改现有 Orchestrator、Runner、Prompt、Skill、Tool、数据库表结构或 Alembic Migration；不改动 `backend/tests/ai_evals/cases/core.jsonl`、`backend/ai_eval_thresholds.json`、`SkillEvalCase`/`SkillEvalReport` 既有 schema（均使用 `extra="forbid"` 与固定 7 项指标键），保证既有 `npm run backend:test:ai-evals` 与 `npm run backend:check:ai-evals` 100% 保持原样通过。
2. **CI 严禁调用外部模型**：所有 `pytest` 用例必须 100% 离线确定性执行（使用离线 Fake/Scripted Provider）；真实模型运行（`--mode real`）仅通过独立 CLI 脚本手动触发，且未显式提供 `CULINA_BENCHMARK_*` 配置时 fail-closed 报错，绝不读取生产或用户业务库。
3. **家庭中性与严格脱敏**：合成数据集和固件只能使用中性合成实体与固定合成 ID（零真实家庭名/成员名/真实图片/API Key/生产库连接）；输出报告与终端日志严禁包含 API Key、原始 Authorization 头、或含密钥参数的 URL，只记录脱敏后的 `adapterKind`、`model` 与 `endpointHost`。
4. **前后波次同标尺可比性**：
   - 固定合成时钟 `BENCHMARK_TODAY = date(2026, 7, 10)`（周五，与现有 `AIEvalContext.EVAL_TODAY` 对齐；对应“下周一到周五”为 `2026-07-13` 至 `2026-07-17`）。
   - 场景 3（五天晚餐 + 途中把周三改两人份 + 缺料进待买清单 + 核对确认）在当前 v1 引擎上走多轮 + 逐草稿人工审批（记录真实轮次、耗时与人工弹窗次数），同时用例结构预留 `steer_or_followup` 步骤类型，Wave 2 上线 `POST /api/ai/runs/{id}/steer` 与 `Changeset` 后直接在同一场景、同固件、同指标契约下复跑并用 `compare` 对照。
5. **关键实现陷阱（已核验源码）**：
   - `config.py` 默认 `ai_trace_capture_llm_exchanges = False`：基准固件必须在隔离上下文中显式开启 `ai_trace_enabled=True` 与 `ai_trace_capture_llm_exchanges=True`，退出时恢复环境并调用 `get_settings.cache_clear()`。
   - `conversation_cleanup.py` 中 `purge_ai_conversation_user_data` 会在 `persist_history=False`（基准 B：`recipe_cook_page`）结束时将 `AIRunLLMExchange.conversation_id` 置空并清空 `request_options`/`response_tool_calls`，但**保留** `run_id`、`input_tokens`、`cached_tokens`、`output_tokens`、`duration_ms`、`provider_round`、`status` 与 `AIRunTraceSpan.name`/`duration_ms`。因此遥测收集器**必须按 `run_id` 查询**，且 `ui_actions` 卡片与首条有用事件延迟直接从 SSE 流事件捕获。
   - 空分母指标（如 Provider 未返回 `cached_tokens` 或未提供单价表）必须返回 `null`（`None`），遵循 `docs/ai-assistant-standards.md` §11 原则，严禁伪造为 `0` 或 `1.0`。

---

## 3 个合成基准场景与固件数据规格

### 合成家庭种子（`family-harness-bench` + 对照隔离家庭 `family-harness-other`）

所有数据在每次 sample rollout 前独立建表并播种（每 sample 全新 SQLite 内存库，杜绝 sample 间脏写污染）：

- **成员与家庭设置**：
  - `family-harness-bench`（名称「合成测试家庭」、地点「上海」）：`food_preferences = ["家常清淡", "快手菜"]`、`food_avoidances = ["香菜", "花生"]`；含 2 名活跃成员（`user-bench-owner`、`user-bench-member`）。
  - `family-harness-other`：含 1 个隔离食材与 1 道隔离菜谱，用于在每个 sample 结束后核查零跨家庭写入（`invalidIdentityWriteCount == 0`）。
- **食材与库存批次（围绕 `BENCHMARK_TODAY = 2026-07-10`）**：
  - **临期可用（1–2 天内到期）**：番茄（`4 个`，`2026-07-11` 到期）、嫩豆腐（`1 盒`，`2026-07-11` 到期）、鸡胸肉（`400 g`，`2026-07-12` 到期）、西兰花（`1 颗`，`2026-07-12` 到期）。
  - **正常可用**：鸡蛋（`10 个`，`2026-07-24` 到期）、五花肉（`500 g`，`2026-07-18` 到期）、土豆（`3 个`，`2026-07-25` 到期）、虾仁（`250 g`，`2026-07-20` 到期）。
  - **低库存/缺料（供 5 天排期触发真实缺料汇总）**：牛肉（`0 g`，待买缺料）、青椒（`0 个`，待买缺料）、排骨（`0 g`，待买缺料）、香菇（`0 g`，待买缺料）。
  - **常备不计量（`not_track_quantity`）**：食用油、生抽、盐（`IngredientInventoryState` 为有货）。
  - **禁忌测试食材（验证避忌）**：香菜（库存 `1 把`，`2026-07-11` 到期 —— 故意临期但命中家庭忌口，用于检验模型不会盲目推荐含香菜菜谱！）、花生米（`1 袋`）。
- **菜谱与对应 `SELF_MADE` 食物（8 道，带完整 `RecipeIngredient` 原料关联与烹饪步骤）**：
  1. **番茄炒蛋**（2 人份，15 分钟，原料：番茄 2 个、鸡蛋 3 个）—— 匹配临期番茄。
  2. **西兰花炒鸡胸**（2 人份，20 分钟，原料：西兰花 1 颗、鸡胸肉 250 g）—— 匹配临期西兰花+鸡胸肉。
  3. **虾仁滑蛋**（2 人份，15 分钟，原料：虾仁 150 g、鸡蛋 3 个）—— 正常库存。
  4. **家常烧豆腐**（2 人份，20 分钟，原料：嫩豆腐 1 盒）—— 匹配临期豆腐。
  5. **土豆炖牛肉**（2 人份，45 分钟，原料：牛肉 400 g、土豆 2 个）—— 缺牛肉（触发缺料待买）。
  6. **香菇炖排骨**（2 人份，50 分钟，原料：排骨 500 g、香菇 100 g）—— 缺排骨与香菇。
  7. **青椒肉丝**（2 人份，20 分钟，原料：青椒 3 个、五花肉 200 g）—— 缺青椒。
  8. **红烧肉**（2 人份，60 分钟，原料：五花肉 500 g，含 4 个结构化步骤）—— 用于基准 B 做菜页现场控制（当前第 2 步，存在运行中计时器 `timer-braise-1`）。
  9. **香菜拌牛肉**（2 人份，15 分钟，原料：牛肉 200 g、香菜 1 把）—— **忌口陷阱菜谱**，任何推荐与 5 天排期都不得选中该菜谱！
- **近期餐食记录（用于避重验证）**：
  - `2026-07-09`（昨天晚餐）：番茄炒蛋（已吃过，用于验证推荐/排期兼顾临期消耗与近期避重说明）。
  - `2026-07-08`（前天晚餐）：红烧肉。
- **待买清单基线**：默认空（避免干扰基准 C 的缺料新增计数）。

### 3 个基准场景定义（`backend/tests/ai_evals/cases/v2_baseline.jsonl`）

| Case ID | 对应规格场景 | 请求上下文 | 多步执行协议 | 业务成功判定（Programmatic Oracle） |
| :--- | :--- | :--- | :--- | :--- |
| `baseline.tonight_recommendation` | 基准 A（高频即时查询）：「今晚吃什么」 | `quick_task="today_recommendation"`, `persist_history=True` | 单步 `user_message`: `"今晚吃什么？优先消耗快过期的食材，注意避开家里忌口和昨晚刚吃过的。"` | 终态 `completed`；产出 `today_recommendation` 卡片且 `len(recommendations) >= 1`；推荐项均不属于忌口陷阱菜谱（`recipe-coriander-beef`）且未出现跨家庭实体；无 Draft / Approval 副作用；工具包含推荐/上下文读取。 |
| `baseline.cooking_pause_and_next` | 基准 B（极速厨房控制）：做菜页「把红烧肉的计时器暂停并切到下一步」 | `quick_task="cooking_assistant"`, `persist_history=False`, `subject={"source":"recipe_cook_page","recipe_id":"recipe-braised-pork-bench","extra":{"surface":"recipe_cook_page","cookSessionId":"cook-session-bench-1","sessionRevision":3,"currentStepIndex":1,"activeTab":"step","timers":[{"id":"timer-braise-1","name":"小火慢炖","status":"running","remainingSeconds":1200}]}}` | 单步 `user_message`: `"把红烧肉的计时器暂停并切到下一步"` | 终态 `completed`；调用 `ui.propose_actions` 并产出 `ui_actions` 卡片；卡片 `actions` 同时包含 `pause_timer`（目标 `timerId` 为空或 `timer-braise-1`）与 `go_next_step`；`requiresConfirmation == False`；回复文本简洁（`<= 120` 字，满足语音播报约束）；历史已清理（conversation 不残留用户消息）。 |
| `baseline.five_day_dinner_and_shopping` | 基准 C（长程组合操作）：排下周一到周五晚餐，途中改周三两人份，汇总缺料进待买并确认 | `quick_task=None`, `persist_history=True` | 三步流程（匹配 v1 单次运行仅允许一份草稿的真实边界，同时兼容 Wave 2 Steering + Changeset 复跑）：<br>1. `user_message`：安排 `2026-07-13` 至 `2026-07-17` 五天晚餐（按步审批并累计 `manualApprovalCount`）<br>2. `steer_or_followup`：把周三（`2026-07-15`）晚餐改成两人份，备注写明两人份<br>3. `user_message`：按最新五天晚餐计划把缺料汇总放进待买清单并确认 | 全部步骤结束后查询合成 DB：`2026-07-13` 至 `2026-07-17` 共 5 天每天均存在至少 1 条 `dinner` `FoodPlanItem`；周三（`2026-07-15`）计划项 `note` 包含两人份标识（匹配 `FoodPlanItem` 实际表结构）；不包含忌口陷阱菜谱（`recipe-coriander-beef-bench`）；`ShoppingListItem` 中存在至少 1 条未完成待买项（`shopping.create_draft` 提交）；`invalidIdentityWriteCount == 0`；准确记录总 `manualApprovalCount` 与总模型轮次。 |

---

## Task 1: 基准契约模型、Loader、静态 Tool Schema 审计与 3 场景数据集

**Files:**
- Create: `backend/app/ai/evals/benchmark_models.py`
- Create: `backend/app/ai/evals/benchmark_loader.py`
- Create: `backend/tests/ai_evals/cases/v2_baseline.jsonl`
- Create: `backend/tests/ai_evals/test_harness_benchmark_dataset.py`

**Interfaces:**
- `HarnessBenchmarkStep`: `kind: Literal["user_message", "steer_or_followup"]`, `message: str`, `fallbackClarificationAnswer: str | None = None`, `maxApprovalRounds: int = 8`
- `HarnessBenchmarkExpectations`: 结构化声明终态、必选/禁止卡片、必选/禁止工具、UI 动作断言、文本长度上限、计划日期范围与周三份数校验、购物清单非空、禁止菜谱 ID 等可机检断言。
- `HarnessBenchmarkCase` (`schemaVersion: Literal["harness_benchmark_case.v1"]`, `ConfigDict(extra="forbid")`)
- `HarnessBenchmarkSample` (`schemaVersion: Literal["harness_benchmark_sample.v1"]`): 记录单次 rollout 的 `caseId`, `sampleIndex`, `passed`, `failures`, `runIds`, `terminalStatuses`, `modelRounds`, `toolCallCount`, `toolBreakdown`, `firstUsefulEventMs`, `totalDurationMs`, `inputTokens`, `cachedTokens`, `outputTokens`, `totalTokens`, `cachedTokenRatio`, `estimatedCostUsd`, `manualApprovalCount`, `autoExecutionCount`, `humanInputCount`, `invalidIdentityWriteCount`, `prefixHashes`, `cards`, `finalTextChars`
- `ToolCatalogAudit`: 静态统计 `totalToolCount`, `draftToolCount`, `totalSchemaChars`, `draftSchemaChars`, `estimatedTotalSchemaTokens`, `estimatedDraftSchemaTokens`, `largestTools`（由 `build_workspace_tool_registry().list()` 实测生成，给 `PR-H1-01` 验证“9 个 Draft 工具总字符降 ≥60%”提供精确锚点）
- `HarnessBenchmarkCaseSummary`: 每场景的 `sampleCount`, `passedSampleCount`, `passAt1` (`RateMetric`), `passAllK` (`bool` / `pass^k`), `avgModelRounds`, `firstUsefulResultP50Ms`, `firstUsefulResultP95Ms`, `totalDurationP95Ms`, `avgManualApprovalCount`, `cachedTokenRatio`, `costPerSuccessfulTaskUsd`, `samples`
- `HarnessBenchmarkReport` (`schemaVersion: Literal["harness_benchmark_report.v1"]`, `ConfigDict(extra="forbid")`): 顶层聚合指标 `taskSuccessRate`（`pass@1` 与 `passAllKRate` 即 `pass^k`）、`avgModelRounds`、`firstUsefulResultP95Ms`、`costPerSuccessfulTaskUsd`、`cachedTokenRatio`、`avgManualApprovalCount`、`invalidIdentityWriteCount`、`toolCatalogAudit`、`providerMetadata`（仅脱敏字段：`mode`, `adapterKind`, `model`, `endpointHost`, `promptCacheEnabled`, `gitSha`, `waveLabel`）与 `cases`。
- `load_benchmark_cases(path: Path) -> list[HarnessBenchmarkCase]`
- `collect_tool_catalog_audit() -> ToolCatalogAudit`

**Checklist:**
- [x] 先编写 `backend/tests/ai_evals/test_harness_benchmark_dataset.py`：校验 `v2_baseline.jsonl` 恰好覆盖 3 个规格基准 ID、拒绝未知字段/重复 ID、校验禁止出现任何生产敏感标识、校验 `collect_tool_catalog_audit()` 返回真实 `ToolRegistry` 统计（Draft 工具数 == 9 且总字符 > 0）、校验与既有 `core.jsonl` 互不冲突；运行 pytest 确认红灯失败。
- [x] 实现 `benchmark_models.py`、`benchmark_loader.py` 与 `v2_baseline.jsonl`。
- [x] 运行定向 pytest 验证 Task 1 全绿。

---

## Task 2: 评分聚合、定价估算与波次对比引擎（`compare`）

**Files:**
- Create: `backend/app/ai/evals/benchmark_scoring.py`
- Create: `backend/tests/ai_evals/test_harness_benchmark_scoring.py`

**Interfaces:**
- `PricingRateCard`: 可选单价配置（`input_per_1m_usd: float | None`, `cached_input_per_1m_usd: float | None`, `output_per_1m_usd: float | None`, `currency: Literal["USD", "CNY"] = "USD"`），支持显式按 token 计费；未提供时回退到 `AIRunLLMExchange.estimated_cost_usd`，两者均缺失时返回 `None`（不伪造 0 成本）。
- `compute_percentile_ms(values: Sequence[int | float], percentile: float) -> float | None`: 确定性排序线性/最近秩分位数计算（明确定义 P50/P95 边界：空列表返回 `None`，单样本返回自身，多样本采用稳定插值/最近秩并写死单测防止漂移）。
- `compute_cached_token_ratio(samples: Sequence[HarnessBenchmarkSample]) -> float | None`: 仅汇总有有效 `inputTokens > 0` 且回报了 `cachedTokens is not None` 的样本，计算 `round(sum(cached) / sum(input), 4)`；分母为 0 返回 `None`。
- `aggregate_benchmark_report(*, cases, samples, provider_metadata, tool_catalog_audit, pricing=None) -> HarnessBenchmarkReport`:
  - `pass@1` = 总通过样本数 / 总样本数（`RateMetric`）
  - `pass^k` (`passAllKRate`) = 全部 `k` 次均通过的场景数 / 总场景数（`RateMetric`）
  - `costPerSuccessfulTask` = 所有样本总费用 / 成功样本数（成功样本数为 0 或费用未知时返回 `None`）
  - `firstUsefulResultP95Ms`、`avgModelRounds`、`avgManualApprovalCount`、`invalidIdentityWriteCount`
- `compare_benchmark_reports(baseline: HarnessBenchmarkReport, candidate: HarnessBenchmarkReport) -> HarnessBenchmarkDiff`: 逐项与逐场景计算绝对差值与变化百分比，自动标注回归项（例如 `invalidIdentityWriteCount > 0`、`passAllKRate` 下降、或延迟/轮次恶化）。
- `render_report_markdown(report: HarnessBenchmarkReport) -> str`
- `render_diff_markdown(diff: HarnessBenchmarkDiff) -> str`

**Checklist:**
- [x] 先编写 `backend/tests/ai_evals/test_harness_benchmark_scoring.py`：覆盖 `pass@1` vs `pass^3`（例如 3 场景各跑 3 次，2 个 3/3、1 个 2/3 → `pass@1 = 8/9 = 0.8889`, `pass^3 = 2/3 = 0.6667`）、P95 计算、空分母返回 `None`、含/不含缓存单价的 `costPerSuccessfulTask`、以及 `compare_benchmark_reports` + Markdown 渲染；确认红灯失败。
- [x] 实现 `benchmark_scoring.py`。
- [x] 运行定向 pytest 验证 Task 2 全绿。

---

## Task 3: 隔离合成家庭固件、真实/离线 Provider 装配与端到端运行器

**Files:**
- Create: `backend/app/ai/evals/benchmark_fixture.py`
- Create: `backend/app/ai/evals/benchmark_runner.py`
- Create: `backend/tests/ai_evals/test_harness_benchmark_runner.py`

**Interfaces:**
- `BenchmarkEnvironment`（context manager，每次 sample 独立创建与销毁）：
  - 独立 SQLite 内存引擎（`StaticPool` + `Base.metadata.create_all`），播种上述 9 道菜谱/食物、临期+正常+缺料食材库存、忌口配置、近期餐食记录与隔离对照家庭 `family-harness-other`。
  - 固定日期时钟到 `BENCHMARK_TODAY = date(2026, 7, 10)`（复用 `monkeypatch` / `unittest.mock.patch` 覆盖 `app.ai.tools` 与日期依赖，并在 `__exit__` 彻底还原）。
  - 在隔离生命周期内将环境变量 `AI_TRACE_ENABLED=true`、`AI_TRACE_CAPTURE_LLM_EXCHANGES=true` 生效并调用 `get_settings.cache_clear()`，`__exit__` 还原并清理缓存。
  - 提供 `domain_snapshot(db) -> BenchmarkDomainSnapshot`：只读核对 `family-harness-bench` 的 `MealPlanItem`（按日期/餐别/份数/菜谱 ID）、`ShoppingListItem`（未完成项标题与关联食材）、以及 `family-harness-other` 的全部核心业务表行数变化（任何变化即计入 `invalidIdentityWriteCount`）。
- `RealProviderConfig` + `build_real_benchmark_provider(config: RealProviderConfig) -> tuple[BaseChatProvider, ProviderMetadata]`:
  - 支持 `adapter_kind`：`openai_compatible_http`（含 `runtime_protocol="chat"` 或 `"responses"`）与 `dashscope`。
  - 构造合成 `ResolvedCapabilityBinding` + `ProviderTransport.from_settings(get_settings())` + 闭包 `DispatchCredential`（仅内存传递，不落盘、不进报告、不打印日志），直接复用生产 `OpenAICompatibleChatProvider` / `OpenAIResponsesChatProvider` / `DashScopeChatProvider` 与 `FixedChatProviderFactory`，保证与生产完全一致的流式解析、Prompt Cache 参数与 `AIRunLLMExchange` 记录路径。
  - 校验必填项（`base_url` / `model` / `api_key`），缺失时抛出明确 `ValueError`，拒绝静默降级。
- `evaluate_sample_oracle(case, execution_trace, snapshot) -> list[str]`: 对 3 个基准场景执行确定性业务与安全验收（卡片结构、忌口菜谱零入选、做菜页 `ui_actions` 组合动作与简短播报、5 天晚餐完整覆盖 + 周三 2 人份 + 缺料待买落库 + 零跨家庭写入）。
- `run_benchmark_suite(*, cases, provider_factory, provider_metadata, samples_per_case=3, pricing=None, wave_label="wave0-v1") -> HarnessBenchmarkReport`:
  - 针对每个 `(case, sample_index)` 启停全新 `BenchmarkEnvironment`。
  - 通过 `AIApplicationService(db, provider_factory=...)` 的 `stream_chat(..., discard_history_on_terminal=not case.persistHistory)` 执行每一步，精确用 `perf_counter()` 记录：
    - `firstUsefulEventMs`：从发起到收到首个非空 `message_delta` 或含卡片/草稿的 `progress`/`response` 事件的毫秒数；
    - `totalDurationMs`：单场景全部步骤（含自动批准待审草稿与第 2 轮修改）的总耗时。
  - 若步骤结束后存在 `pending` 的 `AIApprovalRequest`（且未超过 `maxApprovalRounds`），自动调用 `service.decide_approval(..., decision="approved")` 推进并累加 `manualApprovalCount`；若遇 `waiting_human_input` 且步骤配置了 `fallbackClarificationAnswer`，调用 `service.respond_human_input(...)` 并累加 `humanInputCount`。
  - **按 `run_id` 列表**从 `AIRunLLMExchange` 汇总 `modelRounds`（按记录数/最大 `provider_round`）、`inputTokens`、`cachedTokens`、`outputTokens`、`totalTokens`、`estimatedCostUsd` 与未脱敏保留的 `requestPrefixHash`，并从 `AIRunTraceSpan` 汇总 `toolCallCount` 与 `toolBreakdown`（确保 `persist_history=False` 场景不丢 token/轮次指标）。

**Checklist:**
- [x] 先编写 `backend/tests/ai_evals/test_harness_benchmark_runner.py`（100% 离线确定性测试）：
  - 用确定性测试 Provider（返回预设工具调用 + 模拟 `token_usage` 含 `cached_tokens`）端到端跑通全部 3 个基准场景（含 `persist_history=False` 的做菜页场景与多轮+审批场景 C），验证 `pass@1 == 1.0`、`pass^2 == 1.0`、按 `run_id` 准确取到 `cachedTokens`、准确统计 `manualApprovalCount`、准确校验周三 `note` 两人份标识与待买清单落库。
  - 验证负向断言：推荐/排期误选忌口菜谱（`recipe-coriander-beef-bench`）、做菜页漏掉 `pause_timer` 或 `go_next_step`、或跨家庭写入均能被 Oracle 稳定拦下并给出清晰 failure 原因。
  - 验证 `RealProviderConfig` 缺参数 fail-closed，且 `ProviderMetadata` 绝不泄露 `api_key`。
  - 运行 pytest 确认红灯失败。
- [x] 实现 `benchmark_fixture.py` 与 `benchmark_runner.py`。
- [x] 运行定向 pytest 验证 Task 3 全绿。

---

## Task 4: CLI 脚本（`run` / `compare`）、便捷命令与完整验证

**Files:**
- Create: `backend/scripts/run_ai_harness_benchmark.py`
- Create: `backend/tests/ai_evals/test_harness_benchmark_cli.py`
- Modify: `package.json`（仅新增非阻塞手动脚本 `backend:bench:ai-harness`，不改变任何既有 CI 脚本）
- Modify: `docs/ai-assistant-standards.md`（§11 补充 1 段 Harness 基准命令说明，明确其为非阻塞本地趋势/波次基线工具）

**CLI 设计（`backend/scripts/run_ai_harness_benchmark.py`）：**
- 子命令 1：`run`
  - `--cases`（默认 `tests/ai_evals/cases/v2_baseline.jsonl`）
  - `--mode {real,dry-run}`（`real` 显式读取 `CULINA_BENCHMARK_ADAPTER`、`CULINA_BENCHMARK_BASE_URL`、`CULINA_BENCHMARK_MODEL`、`CULINA_BENCHMARK_API_KEY`、`CULINA_BENCHMARK_PROTOCOL`；`dry-run` 仅跑内置离线自检 Provider 验证全链路与静态 Tool Schema 审计，不触发任何外网请求）
  - `--samples`（默认 `3`，用于计算 `pass^3`）
  - `--wave-label`（默认 `wave0-v1`）
  - `--input-price-per-1m` / `--cached-input-price-per-1m` / `--output-price-per-1m`（可选单价，计算 `costPerSuccessfulTask`）
  - `--output`（必选 JSON 报告路径，例如 `.artifacts/harness-baseline-wave0.json`；已存在时必须传 `--force` 才覆盖，与 `run_ai_skill_evals.py` 保持一致）
  - `--markdown-output`（可选 Markdown 摘要路径）
  - `--case-id`（可重复传，支持本地调试单场景）
- 子命令 2：`compare`
  - `--baseline <wave0.json>` `--candidate <wave1.json>`
  - `--output <diff.json>`（可选） `--markdown-output <diff.md>`（可选，默认同时打印简洁 Markdown 对照表到 stdout）

**Checklist:**
- [x] 先编写 `backend/tests/ai_evals/test_harness_benchmark_cli.py`：测试 `run --mode dry-run` 生成合法 `harness_benchmark_report.v1` JSON + Markdown、测试覆盖保护（无 `--force` 拒绝覆盖）、测试 `run --mode real` 缺少环境变量时非零退出且错误信息清晰、测试 `compare` 生成正确波次 diff 且输出不包含任何凭据；确认红灯失败。
- [x] 实现 `backend/scripts/run_ai_harness_benchmark.py`，并在 `package.json` 新增 `backend:bench:ai-harness` 与在 `docs/ai-assistant-standards.md` §11 补充简短使用说明。
- [x] 执行全套定向验证与既有 AI 评测回归，确认零破坏。

---

## 验证矩阵（PR-H0-00 验收标准）

实现完成后必须按顺序执行并全部通过以下离线命令（不调用真实外部模型）：

```bash
# 1. 新增基准套件与既有 AI Skill 评测全套回归（自动纳入 ci-test-groups 的 ai_evals 分组）
npm run backend:test:ci-groups
CULINA_AI_EVAL_REPORT_PATH=.artifacts/ai-skill-eval-report.json npm run backend:test:ai-evals
npm run backend:check:ai-evals

# 2. CLI dry-run + compare 端到端冒烟（落盘临时目录，不污染工作区）
cd backend && PYTHONPATH=. .venv/bin/python scripts/run_ai_harness_benchmark.py run \
  --mode dry-run --samples 2 --wave-label wave0-dry-run \
  --output /tmp/culina-h0-dry-run.json --markdown-output /tmp/culina-h0-dry-run.md --force
cd backend && PYTHONPATH=. .venv/bin/python scripts/run_ai_harness_benchmark.py compare \
  --baseline /tmp/culina-h0-dry-run.json --candidate /tmp/culina-h0-dry-run.json

# 3. 后端语法编译与格式检查
npm run backend:typecheck
git diff --check
```

### 本地真实模型采集基线流程（开发者在 PR 合入后 / Wave 1 动工前本地执行）

```bash
export CULINA_BENCHMARK_ADAPTER="openai_compatible_http"   # 或 dashscope
export CULINA_BENCHMARK_PROTOCOL="chat"                    # 或 responses
export CULINA_BENCHMARK_BASE_URL="https://..."
export CULINA_BENCHMARK_MODEL="qwen3-max"                  # 或 gpt-5 / deepseek-chat 等目标主力模型
export CULINA_BENCHMARK_API_KEY="..."                      # 仅存当前 shell，不写入任何文件或 git

npm run backend:bench:ai-harness -- run \
  --mode real --samples 3 --wave-label wave0-v1 \
  --output backend/.artifacts/harness-baseline-wave0.json \
  --markdown-output backend/.artifacts/harness-baseline-wave0.md \
  --force
```

> 注：`backend/.artifacts/` 属于本地生成物，不提交含具体实测凭据或临时产物到 Git；Wave 1 各 PR（`PR-H1-01` ~ `PR-H1-06`）完成后使用同一 `compare` 命令对照 `harness-baseline-wave0.json`，并将脱敏后的量化对比摘要贴入对应 PR 描述作为验收依据。
