# Culina Agent Harness v2 · PR-H1-01 Draft Schema 瘦身、免确认门禁单轨切换与冲突优雅降级实施方案

> **For agentic workers:** 按本文档 5 个 Task 以测试先行（TDD）顺序在隔离 worktree 分支 `feature/pr-h1-01-schema-and-policy-gate` 中实现；待 PR #174（`PR-H0-00`）合入 `main` 后，执行 `git rebase --onto origin/main feature/pr-h0-00-eval-baseline` 再提 PR。严格遵循零残留直切纪律：不引入生产双跑开关、不保留废弃垫片。

**Goal:** 在不削弱任何服务端安全与业务校验红线的前提下完成 Wave 1 首刀减重：
1. 将 9 个 Draft 工具的模型侧 Schema 总字符数从 Wave 0 基线 **`63,520` 字符（~`15,880` tokens）压降至 `≤ 25,408` 字符（降幅 ≥60%，目标 ~`18,000–20,500` 字符 / 降幅 ~68%–72%）**；
2. 将 `intentEvidence` 规范为与 `draft` 平级的顶层工具参数（`arguments = {"draft": {...}, "intentEvidence": {...}}`），**彻底删除 `draft_capture.py` 的 68 行位置修复垫片（`_normalize_model_intent_evidence`）**及 4 个 Draft Tool 中的手工剥离代码；
3. 对 `intent_evidence.py`（当前 1,267 行）完成精准减重与单轨切换：保留全部 5 动作白名单、否定/取消/疑问/打算/状态陈述/混合方向防线与多对象防串位防线，砍掉重复数词/量词正则与误拦自然口语（如 `"买 1 盒鲜牛奶"`）的零字符精确邻接解析，**100% 通过 `test_ai_intent_evidence.py` 现有 136 项测试**并完成开发期差异对照复核；
4. 免确认提交（`policy_auto`）在提交期遇到可恢复的 `row_version` 冲突或领域校验失败时，**自动回滚子事务并优雅降级为可编辑 `AIApprovalRequest`**（通过既有 `failureSummary` 契约携带安全 `currentValue` 与 `recoveryHint`），不再把草稿直接标死 `execution_failed`。

**Architecture:** 全部改动收敛在后端 `ai/tools/schemas.py`、`ai/workflows/orchestrator/draft_capture.py`、`services/ai_auto_execution/intent_evidence.py` 与 `services/ai_operations/{routing,commit_coordinator,recovery}.py` 四个内聚边界，复用前端 `AiApprovalPanel` 既有的 `failure_summary` 渲染契约，不改动数据库表结构、不新增 Alembic Migration、不破坏前端既有 TypeScript 类型契约。

**Tech Stack:** Python 3.12、SQLAlchemy 2、JSON Schema、Culina AI Runtime (`ToolRegistry` / `ToolExecutor` / `DraftCommitCoordinator` / `route_draft`)、pytest。

**Spec:** `docs/superpowers/specs/2026-12-02-culina-agent-harness-v2-design.md`（§6.5、§7.1、§11、§12）

---

## Global Constraints & 强制删除清单

1. **强制删除清单（合并前必须 100% 清零）**：
   - 删除 `backend/app/ai/workflows/orchestrator/draft_capture.py` 中 68 行 `_normalize_model_intent_evidence()` 与 `_INTENT_EVIDENCE_FIELDS` 位置修复垫片；
   - 删除 `backend/app/ai/tools/catalog/{food,meal_log,meal_plan,shopping}.py` 中从 `raw_draft` 手工剥离 `intentEvidence` 的 4 处冗余过滤；
   - 删除 `backend/app/ai/tools/schemas.py` 中 6 个 Draft Schema 重复拷贝整对象 payload 的巨型 `anyOf` 分支（`recipe` 6,495 字符、`ingredient_profile` 4,948 字符、`meal_log` 4,109 字符、`meal_plan.operations` ~3,500 字符、`shopping.operations` ~3,400 字符、`food_profile` 1,818 字符），以及 `INTENT_EVIDENCE_SCHEMA` 内部重复挂载的第二份 `INTENT_CLARITY_MODEL_DESCRIPTION`；
   - 删除 `backend/app/services/ai_auto_execution/intent_evidence.py` 中 4 处重复定义的数词/量词正则及强耦合“零字精确 DB 名称邻接”的脆弱 `_item_tuples_for_name` 分支（改用统一的轻量数值/单位解析 + 受控实体范围校验），不向生产代码留存双跑开关或旁路比对代码。
2. **不可突破的安全红线**：
   - 模型仍永不获得正式 Write Tool；所有 Draft 工具继续保持 `side_effect="draft"` 与 `requires_confirmation=True`；
   - 否定、取消、疑问、未来打算、已完成状态陈述、混合正反方向（「别买牛奶」「不要给番茄炒蛋打 5 分」「买牛奶，但别买鸡蛋」等）与多对象串位/重名歧义 **100% 拦截降级人工确认**；
   - `draft.payload` 中出现 `intentEvidence` 或模型把 `intentEvidence` 塞进 `draft` / `draft.payload` 一律 fail-closed 拒绝，不再静默重排；
   - `policy_auto` 降级人工确认仍保持 `run.auto_execution_attempted = True`（单消息单次自动执行门禁不被绕过），且 `currentValue`/`recoveryHint` 不得泄露原始异常栈或内部敏感字段；系统级数据库异常（`OperationalError` → `pending_retry`、`DBAPIError`/`SQLAlchemyError`/意外 `RuntimeError` → `execution_failed`）维持既有安全收口行为。
3. **无前端破坏性变更**：复用 `AIApprovalRequest.request_payload["failureSummary"]`（由 `serialize_ai_approval_request` 映射为 `failure_summary`，前端 `AiApprovalPanel.tsx` 已原生渲染 `errorMessage`、`hasConflictHint` 与 `failedOperationSummaries[].{currentValue, recoveryHint}`）。

---

## Wave 0 实测体积分布与瘦身目标测算

基于 `PR-H0-00` 的 `collect_tool_catalog_audit()` 实测数据（压缩 JSON 序列化字符数）：

| Draft 工具 | Wave 0 现状（字符） | 主要膨胀源 | PR-H1-01 瘦身策略 | 预期体积（字符） |
| :--- | ---: | :--- | :--- | ---: |
| `meal_plan.create_draft` | 9,525 | `operations.items.anyOf` 4x payload 拷贝（~3,500）+ `intentEvidence`（3,187） | 去 `operations.items.anyOf` 整对象拷贝；顶层紧凑 `intentEvidence`（~500） | ~2,300 |
| `meal_log.create_draft` | 9,484 | 5 分支 `anyOf` 整对象拷贝（4,109）+ `intentEvidence`（3,187） | 单份紧凑 `payload` 属性定义，去 5 分支 `anyOf`；顶层紧凑 `intentEvidence` | ~2,100 |
| `shopping.create_draft` | 9,401 | `operations.items.anyOf` 4x payload 拷贝（~3,400）+ `intentEvidence`（3,187） | 去 `operations.items.anyOf` 整对象拷贝；顶层紧凑 `intentEvidence` | ~2,300 |
| `food_profile.create_draft` | 8,917 | 4 分支 `anyOf`（1,818）+ 顶层与 `payload` 22 字段双份重复+长说明 + `intentEvidence`（3,187） | 去 4 分支 `anyOf`；压缩重复字段中文说明；顶层紧凑 `intentEvidence` | ~2,900 |
| `recipe.create_draft` | 8,515 | 4 分支 `anyOf` 整菜谱对象 3.5x 拷贝（6,495） | 单份扁平+`payload` 属性定义，去 4 分支巨型 `anyOf`（`normalize_recipe_draft` 已强校验） | ~1,900 |
| `ingredient_profile.create_draft` | 7,136 | 4 分支 `anyOf` 整食材对象 4x 拷贝（4,948） | 单份 `payload` + `operations` 定义，去 4 分支巨型 `anyOf` | ~2,000 |
| `recipe.create_cook_draft` | 3,929 | `input_schema` 复用输出侧服务端计算字段 `previewItems`（1,088）+ `shortages`（569）+ `inventoryBoundaries`（882） | 输入/输出 Schema 分离：`input_schema` 移除模型不需手写的服务端计算字段 | ~1,300 |
| `inventory.create_intake_draft` | 3,445 | 服务端投影字段（`before`/`impact`/`summary`）与冗余长度/说明 | 精简输入侧非模型必填字段与描述（保留输出侧完整契约） | ~2,400 |
| `inventory.create_operation_draft` | 2,138 | 模型不需手写的服务端归一化字段（`batchOptions`、版本/状态快照等 ~1,100） | 输入/输出 Schema 分离：`input_schema` 仅暴露模型应填字段 | ~1,000 |
| **9 个 Draft 工具合计** | **63,520** | — | **目标 `≤ 25,408`（降 ≥60%）** | **~18,200（降 ~71%）** |

---

## Task 1: 顶层 `intentEvidence` 契约统一与删除 `draft_capture.py` 68 行位置垫片

**Files:**
- Modify: `backend/app/ai/tools/schemas.py`（精简 `INTENT_CLARITY_MODEL_DESCRIPTION` 与 `INTENT_EVIDENCE_SCHEMA`；扩展 `draft_input_schema(draft_schema, *, include_intent_evidence: bool = False)` 将 `intentEvidence` 挂在 `arguments.intentEvidence` 与 `draft` 平级，不再注入 4 个 `*_DRAFT_SCHEMA["properties"]`）
- Modify: `backend/app/ai/tools/catalog/{food,meal_log,meal_plan,shopping}.py`（调用 `draft_input_schema(..., include_intent_evidence=True)`；删除 4 处从 `raw_draft` 手工过滤 `intentEvidence` 的冗余代码）
- Modify: `backend/app/ai/workflows/orchestrator/draft_capture.py`（**删除** `_normalize_model_intent_evidence` 与 `_INTENT_EVIDENCE_FIELDS`；`PreparedToolPayload` 新增 `intent_evidence: dict[str, Any] | None = None`；`prepare_tool_payload` 直接读取并校验顶层 `payload.get("intentEvidence")` 且不混入 `draft`；`capture_draft_output` 接收 `intent_evidence` 参数）
- Modify: `backend/app/ai/workflows/orchestrator/tools.py`（传递 `prepared.intent_evidence` 给 `capture_draft_output`）
- Modify: `backend/app/ai/runtime/tooling.py`（更新提示语从 `arguments.draft.intentEvidence` 对齐到 `arguments.intentEvidence`）
- Modify: `backend/app/ai/skills/catalog/{food-profile,meal-planning,meal-record,shopping-list}/SKILL.md`（同步说明 `intentEvidence` 位于与 `draft` 平级的 `arguments.intentEvidence`）
- Modify: `backend/app/ai/evals/benchmark_runner.py`（更新 `DryRunBenchmarkProvider` 的 3 处示例参数到顶层 `intentEvidence`）
- Modify: `backend/tests/ai_infra/{_support,test_skill_contract_v3,test_tool_registry,test_ai_draft_then_policy_contract,test_ai_draft_contracts}.py`（更新原测试中期望旧垫片自动搬运错位 `intentEvidence` 的 7 条用例为严格 fail-closed 断言，并对齐新顶层位置）

**Checklist:**
- [x] 先在 `test_skill_contract_v3.py` 与 `test_tool_registry.py` 编写/更新测试：断言 `intentEvidence` 位于 4 个 policy Draft 工具的顶层 `input_schema["properties"]["intentEvidence"]`、不在 `draft.properties` 中；断言把 `intentEvidence` 错放到 `draft` 或 `draft.payload` 会被严格拒绝（无自动搬运垫片）；断言 `INTENT_EVIDENCE_SCHEMA` 单份序列化满足紧凑上限；运行 pytest 确认红灯失败。
- [x] 实施上述代码与 Skill 文档修改，彻底删除 `_normalize_model_intent_evidence`。
- [x] 运行定向 pytest（`test_skill_contract_v3.py`、`test_tool_registry.py`、`test_ai_draft_then_policy_contract.py`、`test_ai_draft_contracts.py`、`tests/ai_evals`）确认全绿。

---

## Task 2: 9 个 Draft 工具输入/输出 Schema 瘦身（总字符降 ≥60%，`≤ 25,408`）

**Files:**
- Modify: `backend/app/ai/tools/schemas.py`
- Modify: `backend/app/ai/tools/catalog/{recipe,inventory,inventory_intake}.py`（仅在需要区分 `*_INPUT_SCHEMA` 与输出校验 `*_SCHEMA` 时显式传入对应输入 Schema）
- Modify: `backend/app/ai/tools/draft_validation.py`（逐一核实移除巨型 `anyOf` 后，所有 9 类草稿的缺字段/非法动作/非法空草稿均由 `normalize_*_draft` 返回明确中文 `ValueError`；补齐任何原先仅靠 JSON Schema `anyOf` 拦截的缺口）
- Modify: `backend/tests/ai_infra/test_tool_registry.py`（将第 1183–1228 行依赖旧 `anyOf` 内部结构的白盒断言升级为行为契约测试 + **新增永久体积回归断言**：`collect_tool_catalog_audit().draftSchemaChars <= 25408`）
- Create or Extend: `backend/tests/ai_evals/test_harness_benchmark_dataset.py`（同步核对 `draftToolCount == 9` 与瘦身后体积红线）

**Key Invariants to Preserve:**
- `output_schema` 仍保持完整的服务端归一化输出契约（前端读取、审批弹窗、测试快照零变化）；
- `additionalProperties: false` 保持开启，未声明的幻觉字段仍被 `ToolExecutor` 第一时间拦截；
- `expectedRowVersion` 对 `shopping(update/set_done)`、`meal_log(rate_food)`、`food_profile(set_favorite)` 仍为可省略字段（服务端按目标当前版本归一化）；
- 空草稿（仅有 `draftType` + `schemaVersion`）与缺关键必填字段（如 `food_profile` 缺 `name`/`type`/`category`、`recipe` create 缺 `title`/`ingredient_items`/`steps`）仍被 `ToolExecutor` + `draft_validation` 100% 拦截。

**Checklist:**
- [x] 先在 `test_tool_registry.py` 新增瘦身红线测试（断言 9 个 Draft 工具总字符 `<= 25408` 且保留空草稿/缺必填/未知字段拦截行为），运行 pytest 确认红灯失败（当前 `63,520 > 25,408`）。
- [x] 逐工具瘦身 `schemas.py` 中 9 个 Draft 输入 Schema，逐一核验 `draft_validation.py` 边界拦截无缺口。
- [x] 运行 `collect_tool_catalog_audit()` 实测新总字符与降幅百分比（实测 `24,801` 字符，较 Wave 0 的 `63,520` 降低 **60.96%**），运行 `test_tool_registry.py`、`test_inventory_operations.py`、`test_workspace_approvals.py` 及 `tests/ai_evals` 确认全绿。

---

## Task 3: `intent_evidence.py` 精准减重与单轨切换（100% 过 136 项既有测试 + 口语放行复核）

**Files:**
- Modify: `backend/app/services/ai_auto_execution/intent_evidence.py`
- Modify: `backend/tests/ai_infra/test_ai_intent_evidence.py`（保留全部 136 项既有安全/否定/询问/混合方向/多对象/provenance 测试，新增口语修饰词直写用例与回归对照用例）

**Design Details:**
1. **统一数词/量词解析器（消除 4 处重复正则）**：
   - 将分散在 `_UNIT_PATTERN`、`_canonical_from_quote(servings)`、`_item_tuples_for_name`、`_strip_quantity_unit_prefix`、`_quantity_value` 中的重复数词/量词正则收口为单一模块常量与轻量解析函数 `_extract_quantity_unit_pairs(text)`。
2. **用“范围唯一绑定”替代“零字符精确 DB 名称邻接”**：
   - 保留 `_concrete_item_scope`、单/多实体重名歧义检查（`matching_entity_ids != {entity_id}` → `_UNVERIFIABLE`）和防跨实体串位检查；
   - **单实体草稿**（当前要求中仅 1 个实体且无重名歧义）：允许引用中含有自然修饰词（如 `"买 1 盒有机牛奶"`、`"买两斤大番茄"`，只要该 quote 包含唯一匹配的 `(quantity, unit)` 且不提及任何其他可信实体的名称）；
   - **多实体草稿**（如 `"买 1 盒牛奶和 2 盒鸡蛋"`）：要求每项的 `sourceQuote` 必须包含本项可信实体名、**不得包含草稿中其他项的实体名**，且包含唯一 `(quantity, unit)` —— 既允许 `"1 盒鲜牛奶"` 等口语修饰，又 100% 拦截实体数量互换（`cannot_rebind`）与短引用绕过（`"1 盒"` 绕过绑定）。
3. **开发分支对照门槛（符合 Spec §7.1 第 3 点，不进生产双跑开关）**：
   - 在开发测试中运行全量 136 项 `test_ai_intent_evidence.py` + `test_ai_auto_execution_action_policies.py` + 新增口语/否定/混合方向边界对照集；
   - 明确记录每一条「旧规则要求确认 → 新规则允许直写」的用例（仅限带自然修饰词的单实体/隔离分句口语表达），并固化为永久单元测试；
   - 合并前确认生产代码仅保留单轨新实现，无任何旧逻辑或特性开关残留。

**Checklist:**
- [x] 先在 `test_ai_intent_evidence.py` 新增口语修饰词直写用例（如 `"买 1 盒有机牛奶"` / `"买 1 盒鲜牛奶和 2 盒土鸡蛋"`）与对应否定/混向防线用例（如 `"别买 1 盒有机牛奶"` / `"买 1 盒鲜牛奶，但别买 2 盒土鸡蛋"`），运行 pytest 确认口语用例当前红灯失败（证明旧规则确实误拦）。
- [x] 重构 `intent_evidence.py`：收口重复数词/量词解析、移除脆弱零字邻接正则 `_item_tuples_for_name`、落地受控范围实体绑定。
- [x] 运行全量 `test_ai_intent_evidence.py`、`test_ai_auto_execution_action_policies.py`、`test_ai_auto_execution_policy_registry.py`、`test_ai_draft_then_policy_contract.py` 确认 100% 全绿。

---

## Task 4: 免确认提交冲突/校验失败优雅降级为可编辑人工审批单

**Files:**
- Modify: `backend/app/services/ai_operations/recovery.py`（扩展 `build_failure_summary` 支持单目标草稿如 `food_profile` / `meal_log` 的 `targetId` 提取 `currentValue` 与 `recoveryHint`，不仅限于 `operations[]` 数组）
- Modify: `backend/app/services/ai_operations/commit_coordinator.py`（在 `commit_locked` / `_execute_and_persist` 中区分可降级冲突/校验异常与不可恢复系统异常；或提供 `PolicyCommitDegradableError` 信号供 `route_draft` 捕获，确保子事务干净回滚且不残留失败 `AIOperation` 阻塞后续人工提交同一 `draft_id + draft_version`！）
- Modify: `backend/app/services/ai_operations/routing.py`（在 `route_draft()` 执行 `policy_auto` 提交时捕获可恢复的 `row_version` 冲突或领域校验失败：保持 `run.auto_execution_attempted = True`，生成带安全 `currentValue` + `recoveryHint` 的 `failureSummary`，将草稿降级为 `execution_route="manual_confirmation"`、`status="pending_confirmation"` 并创建唯一可编辑 `AIApprovalRequest`，返回 `DraftRouteOutcome(status="waiting_approval", ...)`）
- Modify: `backend/tests/ai_infra/test_ai_draft_routing.py`（更新原 `test_domain_conflict_is_persisted_as_execution_failed_without_approval` 为新契约测试，并新增：`row_version` 冲突降级带 `currentValue` + `recoveryHint` 后用户编辑/重新确认成功提交；保留 `RuntimeError` / DB 异常仍落 `execution_failed` / `pending_retry` 且零原始异常泄漏的测试）

**关键事务与幂等细节（防踩坑）**：
- `DraftCommitCoordinator` 在 `commit_locked` 中会以 `draft_id + draft_version` 创建 `AIOperation`。如果把该 `AIOperation` 留成 `status="failed"`，后续用户点击审批单「确认执行」时会因 `operation.status == "failed"` 且非 `.retry` 审批而无法提交！
- **正确做法**：在 `route_draft` 调用 `policy_auto` 提交的 `with db.begin_nested():` savepoint 内，若 `execute_ai_operation_draft` 抛出可恢复的领域冲突（`AIConflictError`、`MealLogConflictError`、`InventoryConflictError`、`RecipeConflictError`、`FoodPlanConflict`）或领域校验错误（`ValueError`），直接抛出内部受控异常 `PolicyCommitDegradedError(error_code, safe_error_message, failed_operation_id=...)` 让 savepoint **整体回滚**（零业务写入、零残留 `AIOperation` 行！），然后外层 `route_draft` 保持 `run.auto_execution_attempted = True`，基于新鲜 DB 状态调用 `build_failure_summary(...)` 加载 `currentValue` 与 `recoveryHint`，再调用 `_route_manual(..., failure_summary=...)` 创建唯一可编辑 `AIApprovalRequest`！
- 这样用户修改或刷新确认该审批单时，走 100% 干净的标准 `manual_approval` 提交路径，零脏 Operation、零重放冲突！

**Checklist:**
- [x] 先在 `test_ai_draft_routing.py` 编写/更新失败测试：
  1. `policy_auto` 遇到 `AIConflictError`（stale `row_version`）或 `ValueError`（领域校验失败）时，自动降级为 `outcome.status == "waiting_approval"`、`draft.status == "pending_confirmation"`、`draft.execution_route == "manual_confirmation"`、`run.auto_execution_attempted is True`、生成 1 条 `pending` `AIApprovalRequest` 且其 `request_payload["failureSummary"]` 含安全 `currentValue` 与 `recoveryHint`（零原始异常文本泄露）、且不残留失败 `AIOperation`；
  2. 用户对该降级审批单执行 `decide_approval(approved)` 可干净提交落库并生成 `AIOperation(completed)`（`row_version` 过期场景同时保持严格 OCC 防伪造基线并可安全拒绝）；
  3. 非业务冲突的 `RuntimeError`、`idempotency_key_reused` 与 `OperationalError` 仍维持既有 `execution_failed` / `pending_retry` 行为。
  运行 pytest 确认红灯失败。
- [x] 扩展 `recovery.py` 单目标 `currentValue` 支持，实现 `commit_coordinator.py` savepoint 回滚降级信号与 `routing.py` 自动降级创建可编辑审批单。
- [x] 运行 `test_ai_draft_routing.py`、`test_ai_draft_commit_coordinator.py`、`test_workspace_approvals.py` 确认全绿。

---

## Task 5: 规范更新、全套回归验证与 `PR-H0-00` 量化对比

**Files:**
- Modify: `docs/ai-assistant-standards.md`（更新 §8.2 中 `intentEvidence` 位置说明与冲突降级可编辑审批单说明）

**验证矩阵（全部必须通过）**：

```bash
# 1. AI 意图取证、自动执行策略、路由、提交协调器、工具注册与 Skill v3 契约定向测试
cd backend && PYTHONPATH=. .venv/bin/python -m pytest -q \
  tests/ai_infra/test_ai_intent_evidence.py \
  tests/ai_infra/test_ai_auto_execution_action_policies.py \
  tests/ai_infra/test_ai_auto_execution_policy_registry.py \
  tests/ai_infra/test_ai_draft_then_policy_contract.py \
  tests/ai_infra/test_ai_draft_routing.py \
  tests/ai_infra/test_ai_draft_commit_coordinator.py \
  tests/ai_infra/test_ai_draft_contracts.py \
  tests/ai_infra/test_skill_contract_v3.py \
  tests/ai_infra/test_tool_registry.py \
  --tb=short

# 2. 全量 AI 后端分组测试 + AI Skill Eval 确定性门禁（48 项 core.jsonl + 18 项 harness benchmark）
npm run backend:test:ai
CULINA_AI_EVAL_REPORT_PATH=.artifacts/ai-skill-eval-report.json npm run backend:test:ai-evals
npm run backend:check:ai-evals

# 3. 用 PR-H0-00 工具实测 9 个 Draft 工具 Schema 字符降幅（必须 >= 60%，draftSchemaChars <= 25408）
cd backend && PYTHONPATH=. .venv/bin/python scripts/run_ai_harness_benchmark.py run \
  --mode dry-run --samples 2 --wave-label pr-h1-01-dry-run \
  --output /tmp/culina-h1-01-dry-run.json --force

# 4. 前端 AI 审批与契约测试（验证 failure_summary 契约零回归）
npm --prefix frontend test -- src/components/ai/AiApprovalPanel.test.tsx src/lib/aiWorkspaceContracts.test.ts

# 5. 编译与格式检查
npm run backend:typecheck
git diff --check
```
