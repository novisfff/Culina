# PR-H2-01 实施计划：一级大结果卸载、跨轮增量摘要、可核实任务进度与运行中改口队列

> **对应规格**：`docs/superpowers/specs/2026-12-02-culina-agent-harness-v2-design.md`（§3.1、§3.3、§4.1、§5.3、§6.3、§6.4、§8.2、§11）
> **前置基线**：`origin/main @ 413308cb`（Alembic Head `n7c8d9e0f1a2`，Wave 1 全量合入）
> **工作分支**：`feature/pr-h2-01-offloading-summary-plan-and-steer`
> **变更范围**：后端主体（Schema/Migration + Harness Tape/Engine + Context/Timeline/Summary + Tools + Steer API + 回归测试）+ 前端 `plan_progress` 跨端契约与最小渲染对齐

---

## 1. 目标与强制删除清单

### 核心交付
1. **数据模型与迁移（`p8d9e0f1a2b3`）**：
   - `ai_conversations` 新增可空列 `compacted_summary_json`（JSON NULL）。
   - 新增表 `ai_run_steer_messages`（含 `UNIQUE(family_id, client_message_id)` 与 `INDEX(run_id, status, created_at)`，`created_at DATETIME(6)`）。
   - 同步接入 `purge_ai_conversation_user_data`（清理 steer 记录并清空 `compacted_summary_json`）和 `prune_expired_ai_observability`（终端 Run 过期 steer 分批清理）。
   - `PATCH /api/ai/conversations/{conversation_id}/visibility` 变更会话可见性时自动清空 `compacted_summary_json`，杜绝私有摘要泄漏到家庭公开会话。
2. **Run 内一级大体积 `tool_result` 卸载 + `workspace.read_tape_entry`**：
   - `BoundedToolDispatcher._build_result` 将成功只读工具（排除 `workspace.read_tape_entry`）标记为 `is_offloadable=True`。
   - `tape.py` 提供零 LLM 成本确定性摘要 `summarize_tool_result()` 写入 `AIRunTapeEntry.summary_text`。
   - `AgentLoopEngine._tx_a_step_prepare` 维护单调批次水位 `execution_state["offloadedThroughStep"]`（保留最近 4 步原文；早于最近 4 步的只读结果按每 4 步批次推进水位以保护 KV Prefix Cache，或当可卸载旧结果累计超过 2,500 tokens 时立即推进水位）。
   - `project_tape_to_messages(..., offload_through_step=...)` 将 `step_index <= offload_through_step` 且 `is_offloadable=True`、`token_estimate > 500` 的 `tool_result` 折叠为紧凑卸载指针：
     `{"_offloaded": true, "tapeSeq": <seq>, "tool": "<name>", "summary": "...", "hint": "如需完整原数据可调用 workspace.read_tape_entry(seq=<seq>)"}`。
   - 新增只读工具 `workspace.read_tape_entry(seq, maxChars?)`（严格限制当前 `family_id` + `run_id`，仅允许读取 `entry_type == "tool_result"`，绝不暴露 `assistant_turn.reasoningItems` 或跨家庭/跨 Run 数据），并注册到 `MAIN_WORKSPACE_PROFILE.base_tools` 与 `ALLOWED_BASE_READ_TOOL_NAMES`。
3. **跨轮对话增量摘要与替代 `limit=12` 硬截断**：
   - 新增 `backend/app/ai/workflows/conversation_summary.py`：提供受众隔离校验、确定性结构化摘要兜底与可选 `llm:fast` 增量压缩；仅处理已完成且不含未决草稿/审批的早期消息，保留最近 12 条消息原文；严禁把私有会话摘要注入 `FAMILY` 会话或把 `ai_run_tape_entries` 内部数据写入摘要。
   - 改造 `backend/app/ai/workflows/timeline.py`：移除硬编码 `limit=12` 截断，改为按 `last_compacted_timeline_position` 加载未压缩的近期消息窗口（默认 16 条）+ 全部未完结草稿/审批消息；返回兼容列表及带已校验摘要锚点的规划上下文。
   - `ContextAssembler` 在 Layer 1 近期原生多轮之前注入经受众校验的 `<conversation_summary>` 锚点；清理 `compact_context.py` 中源于已删除 `payloads.py` 的冗余消息 metadata 压缩分支。
   - `WorkspaceHarnessRunner` 在 Run 正常 `completed` 且未开启 `discard_history_on_terminal` 时触发轻量增量摘要更新（失败静默降级，绝不影响主流程结果）。
4. **可核实进度展示与 `plan.update` 控制工具**：
   - `progress.py` 新增 `verifiable_tool_progress_message()`，在工具完成时基于真实返回数据生成确定性事实进度（如可用/临期/待买条目数、菜谱缺料数、批量解析匹配数、任务进度完成数）。
   - 新增控制工具 `plan.update`（`side_effect="control"`, `concurrency_mode="serial_stateful"`），注册到 `MAIN_WORKSPACE_PROFILE.base_tools` 与 `DEFAULT_ORCHESTRATOR_BASE_TOOL_NAMES`。
   - 调用 `plan.update` 时更新 `OrchestratorRunState.plan_state` / `AIAgentRun.execution_state["planState"]`，并通过 `stream_writer` 经 `AITimelineService.upsert_part` 原位更新 `part_id = f"plan:{run_id}"` 的 `plan_progress` 消息分片，同时把最新 `planState` 写入 Layer-2 `<runtime_context>`。
   - `schemas/ai.py` 扩展 `AIMessagePartType` 支持 `"plan_progress"` 与 `AIPlanProgressDTO`。
5. **运行中改口队列（`ai_run_steer_messages` + API + Engine 事务 A 原子消费）**：
   - 新增 `backend/app/services/ai_operations/run_steer.py`（严格遵守 `ai_operations` 单向边界，不反向导入 `app.ai.*`）：
     - `enqueue_run_steer`：按 §3.6 锁序先锁 `AIAgentRun`（校验家庭归属与 `status == "running"` 且未取消），校验会话 `contribute` 权限，按 `(family_id, client_message_id)` 幂等去重，经 `AITimelineService.create_message` 写入用户可见改口消息（`Run -> Conversation` 锁序）并插入 `ai_run_steer_messages(status='queued')`。
     - `claim_queued_steers_for_step` / `has_queued_steers` / `drop_unconsumed_steers_for_run`。
   - 新增接口 `POST /api/ai/runs/{run_id}/steer`（`202 Accepted` 排队 / `200 OK` 幂等重放 / `404` 无权或不存在 / `409` Run 非运行态或幂等键冲突）。
   - `AgentLoopEngine._tx_a_step_prepare` 原子消费全部 `queued` steer 写入 Tape（`entry_type="steer_input", role="user"`）并更新 `status="consumed"` / `consumed_at_step` / `consumed_tape_seq`；在模型返回无 `tool_calls` 准备结束前，事务 B 内检查是否存在新到达的 `queued` steer，若有且未达 `hard_step_limit` 则继续下一轮消费该改口指令，消除最后一步竞态。
   - `RunFinalizer` / `finalize_run_cancellation` / `RuntimeFailurePersister` 在 Run 进入终态时将未消费的 `queued` steer 标记为 `dropped`。

### 强制删除清单
- 删除 `backend/app/ai/workflows/timeline.py` 中的 `limit=12` 硬截断逻辑。
- 删除 `backend/app/ai/workflows/compact_context.py` 中不再被原生多轮消息消费的冗余 `_compact_metadata` 及其死代码分支。

---

## 2. 文件清单与分步执行顺序（TDD）

### Step 1：数据模型、Migration 与清理/留存
- `backend/app/models/domain.py`：`AIConversation.compacted_summary_json` + `AIRunSteerMessage` ORM 模型。
- `backend/alembic/versions/p8d9e0f1a2b3_add_conversation_summary_and_steer_messages.py`：正向建表/加列 + 完整幂等 `downgrade()`。
- `backend/tests/core/test_migration_smoke.py`：更新唯一 Head 断言为 `p8d9e0f1a2b3`。
- `backend/app/services/ai_operations/conversation_cleanup.py`：清理 `AIRunSteerMessage` 与 `compacted_summary_json`。
- `backend/app/services/ai_operations/observability_retention.py`：终端 Run 过期 `AIRunSteerMessage` 分批清理。
- `backend/tests/ai_infra/test_h2_01_migration_and_steer.py`：迁移正反 roundtrip、唯一键与索引校验。

### Step 2：一级大结果卸载 & `workspace.read_tape_entry`
- `backend/app/ai/harness/dispatcher.py`：`workspace.read_tape_entry` 永不标 `is_offloadable`。
- `backend/app/ai/harness/tape.py`：新增 `summarize_tool_result()`、`compute_offload_watermark()`，更新 `project_tape_to_messages(..., offload_through_step=...)`。
- `backend/app/ai/harness/engine.py`：Tx A 计算并持久化 `offloadedThroughStep`；Tx C 生成并持久化 `summary_text`。
- `backend/app/ai/tools/catalog/workspace.py`：注册 `workspace.read_tape_entry`。
- `backend/app/ai/workflows/orchestrator/profiles.py` & `skill_injection.py`：将 `workspace.read_tape_entry` 加入 `main_workspace` `base_tools` 与 `ALLOWED_BASE_READ_TOOL_NAMES`。
- `backend/tests/ai_infra/test_h2_01_offloading_and_summary.py`：批次水位稳定性、>2,500 tokens 立即卸载、跨家庭/跨 Run/非 `tool_result` 越权拦截、完整回读闭环。

### Step 3：跨轮增量对话摘要 & 清理 `timeline.py` / `compact_context.py`
- `backend/app/ai/workflows/conversation_summary.py`：受众隔离校验、确定性增量摘要 + 可选 `llm:fast` 摘要。
- `backend/app/ai/workflows/timeline.py`：移除 `limit=12` 硬截断，支持 `last_compacted_timeline_position` 与未决草稿保留。
- `backend/app/ai/workflows/compact_context.py`：删除冗余 `_compact_metadata` 分支。
- `backend/app/ai/skills/base.py`、`backend/app/ai/workflows/runner_support/orchestrator_context.py`、`orchestrator_node.py`、`context_assembler.py`：透传并在 Layer 1 注入受众隔离的 `conversation_summary`。
- `backend/app/api/ai.py`：`update_ai_conversation_visibility` 变更可见性时清空 `compacted_summary_json`。
- `backend/app/ai/harness/workspace_runner.py`：Run `completed` 后触发轻量增量摘要更新。
- 回归测试覆盖：超 12 条消息长对话不丢早期要点、`PRIVATE -> FAMILY` 切换立即清空摘要、`FAMILY` 会话拒绝注入 `audienceVisibility == "private"` 的摘要。

### Step 4：可核实进度展示 & `plan.update` 控制工具
- `backend/app/schemas/ai.py`：新增 `AIPlanProgressStepDTO` / `AIPlanProgressDTO`，`AIMessagePartType` 增加 `"plan_progress"`。
- `backend/app/ai/workflows/runner_support/message_parts.py`：新增 `plan_progress_message_part()`。
- `backend/app/ai/tools/catalog/intent.py`：新增 `plan.update` 控制工具与 schema。
- `backend/app/ai/workflows/orchestrator/profiles.py` & `skill_injection.py` & `state.py`：加入 `plan.update` 到 `base_tools` / `DEFAULT_ORCHESTRATOR_BASE_TOOL_NAMES`，扩展 `OrchestratorRunState.plan_state`。
- `backend/app/ai/workflows/orchestrator/progress.py`、`tools.py`、`agent.py`、`context_assembler.py`：工具完成事件产出可核实事实进度；`plan.update` 原位更新 `part_id = f"plan:{run_id}"` 并同步 `execution_state["planState"]` 与 `<runtime_context>`。
- 回归测试覆盖：多次 `plan.update` 原位替换同一 `part_id`、Timeline replay 重放一致、工具完成进度含真实计数。

### Step 5：运行中改口队列 (`run_steer.py` + API + Engine 事务 A/B)
- `backend/app/services/ai_operations/run_steer.py`：`enqueue_run_steer`、`claim_queued_steers_for_step`、`has_queued_steers`、`drop_unconsumed_steers_for_run`。
- `backend/app/schemas/ai.py` & `backend/app/api/ai.py` & `backend/app/ai/workspace_service.py`：暴露 `POST /api/ai/runs/{run_id}/steer`。
- `backend/app/ai/harness/engine.py`：Tx A 原子领取 `queued` steer 写入 `steer_input` Tape 条目；Tx B 完成前检查新到达 steer 防止最后一步漏接。
- `backend/app/ai/workflows/runner_support/run_finalizer.py`、`runtime_failure_persister.py`、`backend/app/services/ai_operations/run_cancellation.py`：终态丢弃未消费 steer。
- 回归测试覆盖：并发/中途 steer 注入、幂等重放、跨家庭 404、非运行态 409、最后一步新到达 steer 续跑、终态自动标 `dropped`、层边界 AST 守卫全绿。

---

## 3. 验证门禁清单
1. `git diff --check`
2. `PYTHONPATH=. python -m compileall -q app tests alembic`
3. `PYTHONPATH=. alembic heads`（唯一 Head `p8d9e0f1a2b3`）
4. 定向测试：`test_migration_smoke.py`、`test_layer_boundaries.py`、`test_h2_01_*.py`、`test_agent_loop_engine.py`、`test_context_assembler.py`、`test_harness_parity_gate.py`、`test_tool_registry.py`、`test_orchestrator_profiles.py`、`test_trace_buffering_and_pruning.py`
5. 完整分组套件：`PYTHONPATH=. python scripts/run_ci_test_group.py ai` + `tests/ai_evals/`
6. PR 双轮独立审计（`pr_auditor` + Codex `gpt-6.2-sol max`）+ GitHub Actions 全部 CI 门禁通过。
