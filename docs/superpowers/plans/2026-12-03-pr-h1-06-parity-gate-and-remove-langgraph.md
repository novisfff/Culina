# PR-H1-06 执行计划：Parity Gate 验收、单轨直切至 `AgentLoopEngine` 与彻底清零 LangGraph 旧壳

> 对应设计规格：`docs/superpowers/specs/2026-12-02-culina-agent-harness-v2-design.md` §2.2、§2.3、§4.1、§10.1、§11、§12
> 分支：`feature/pr-h1-06-parity-gate-and-remove-langgraph`（基线 `origin/main` = `92e0eb72`）

---

## 1. 目标与边界

本 PR 是 **Wave 1 收官 PR**：一次性完成从 LangGraph + `SQLAlchemyCheckpointSaver` 到自研 `ai/harness/`（`WorkspaceHarnessRunner` + `AgentLoopEngine` + `ai_run_tape_entries` + `AIAgentRun.execution_state`）的**单轨直接切换与零残留清零**，不留生产双引擎开关或历史兼容垫片。

### 核心交付
1. **直切 `WorkspaceHarnessRunner`（替代 `WorkspaceGraphRunner` + LangGraph `StateGraph`）**：
   - 新增 `backend/app/ai/harness/workspace_state.py`（`WorkspaceRunState` TypedDict + `SuspendedRunSnapshot` 值对象，持久化于 `AIAgentRun.execution_state["workflowState"]` / `["nextNode"]`，严格遵循 `AI_HARNESS_ALLOWED_ORM_MODELS` 允许名单，零业务表 ORM 导入）。
   - 新增 `backend/app/ai/harness/workspace_runner.py`（`WorkspaceHarnessRunner`）：原生 Python 显式状态机（`initialize -> orchestrator -> (approval_interrupt | human_input_interrupt | orchestrator | finalize)`），以 `ContextVar` 替代 `langgraph.config.get_stream_writer()`，以 `AIAgentRun.execution_state` 替代 `ai_graph_checkpoints`/`ai_graph_writes` Blob 持久化，并在审批与人机补充恢复时同步写入 `approval_outcome` / `human_input_outcome` Tape 条目。
   - 更新 `backend/app/ai/workspace_service.py` 全部 7 个入口单轨指向 `WorkspaceHarnessRunner`。
   - 更新 `backend/app/ai/workflows/runner_support/` 中的 `approval_resume_preparer.py`、`human_input_resume_preparer.py`、`orchestrator_context.py`、`stream_bridge.py`、`approval_resume.py`、`approval_resume_handler.py`、`human_input_resume_handler.py`、`assistant_result_persister.py`、`orchestrator_node.py`、`orchestrator_next_state.py`、`progressive_draft_publisher.py`、`run_finalizer.py`、`runner_runtime_context.py` 彻底移除 `langgraph` / `SQLAlchemyCheckpointSaver` / `WorkspaceGraphState` / `afterApproval` 依赖。
2. **Orchestrator 内核直切 `AgentLoopEngine`**：
   - 在 `backend/app/ai/workflows/orchestrator/agent.py` 中，当解析到的真实 Provider 暴露 `SingleTurnModelProvider`（即所有生产 OpenAI Chat / OpenAI Responses / DashScope Provider，解包 `GuardedChatProvider` 后）且当前 Session 持有活跃 `ExecutionLease` 时，直接通过 `AgentLoopEngine` 执行多步工具循环（3 段短事务提交 + `ai_run_tape_entries` 落盘 + `BoundedToolDispatcher` 有界并行读 + 历史图片卸载 + No-progress 滑动窗口纠偏）；单测中未实现 `stream_turn` 的纯测试替身（`FakeChatProvider` / `ScriptedEvalProvider` / `DryRunBenchmarkProvider`）保持通过 `BaseChatProvider.generate_with_tools` 运行，生产零双轨开关。
   - 重建 `LLMExchangeRecorder.serialize_message()`（`backend/app/ai/observability/llm_exchange.py`）为纯鸭子类型与 dict 处理，彻底移除 `langchain_core.messages` 依赖。
3. **强制删除清单（零残留）**：
   - 删除 `backend/app/ai/workflows/runner.py`
   - 删除 `backend/app/ai/workflows/checkpoint.py`
   - 删除 `backend/app/ai/workflows/state.py`
   - 删除 `backend/app/services/ai_operations/checkpoint_cleanup.py`（同步移除 `conversation_cleanup.py` 与 `run_cancellation.py` 中的调用）
   - 删除 `backend/app/models/domain.py` 中的 `AIGraphCheckpoint` 与 `AIGraphWrite` 模型
   - 删除 `backend/requirements.txt` 中的 `langgraph==1.2.4`、`langgraph-sdk==0.4.6`、`langchain-openai==1.2.1`
   - 删除全部 `afterApproval` / `draft_after_approval` / `resume_after_approval` 历史兼容残留（`compact_context.py`、`orchestrator/prompts.py`、`approval_resume.py`、`approval_resume_handler.py` 等）
   - 将 `user_message_preparer.py` 中的 `{"graph": {"runtime": "langgraph", ...}}` 更新为 `{"harness": {"runtime": "agent_loop", "threadId": conversation_id}}`
4. **Alembic Migration `m6b7c8d9e0f1`**：
   - 新增 `backend/alembic/versions/m6b7c8d9e0f1_drop_ai_graph_checkpoints_and_writes.py`（`revises = l5a6b7c8d9e0`）：
     - `upgrade()`：将任何遗留的旧 LangGraph `waiting_approval`/`waiting_input` 且缺少 `execution_state.workflowState` 的本地测试 Run 收口标记为 `failed`（`error = "引擎已升级，请重新发起"`），随后安全 `DROP TABLE IF EXISTS ai_graph_writes, ai_graph_checkpoints`。
     - `downgrade()`：幂等重建 `ai_graph_checkpoints` 与 `ai_graph_writes` 表及原索引，确保 Alembic 升级/降级/再升级烟雾测试全绿。
   - 更新 `backend/tests/core/test_migration_smoke.py` 单 head 断言为 `m6b7c8d9e0f1`。
5. **启用 §2.2 全部 3 条永久 CI 防回流守卫（`backend/tests/ai_infra/test_layer_boundaries.py`）**：
   - 守卫 1（已有并清理旧 checkpoint 断言）：单向分层 AST 守卫 + `app.ai.harness` ORM 允许名单。
   - 守卫 2（新增）：全仓 `backend/app/**/*.py` 与 `backend/requirements.txt` 禁止导入/引用 `langgraph`、`langchain`、`langchain_core`、`AIGraphCheckpoint`、`AIGraphWrite`、`ai_graph_checkpoints`、`ai_graph_writes`、`SQLAlchemyCheckpointSaver`。
   - 守卫 3（新增）：全仓 `backend/app/**/*.py` 与 `backend/app/ai/skills/**/{SKILL.md,skill.yaml}` 禁止重新引入 `afterApproval`、`draft_after_approval`、`resume_after_approval`、`to_catalog_record`、`AI_HARNESS_ENGINE` 及 Skill `version: 2`。
6. **Parity Gate 端到端回归测试集（`backend/tests/ai_infra/test_harness_parity_gate.py`）**：
   - 覆盖 `AIApplicationService` -> `WorkspaceHarnessRunner` -> `WorkspaceOrchestratorAgent` -> `AgentLoopEngine` 全链路：
     - (a) 原生 `SingleTurnModelProvider` 多步工具循环 + 流式文本增量 + Tape 落盘验证；
     - (b) 3 个精确崩溃断点（Breakpoint 1 `provider_started=True` 保守 fail-closed、Breakpoint 2 部分批工具恢复、Breakpoint 3 `AIOperation` 回执防重放）；
     - (c) 人机补充暂停（`run.execution_state` 持久化、无 checkpoint 表）→ 同步与流式恢复 + `human_input_outcome` 落盘 Tape；
     - (d) 审批暂停 → 快速审批决策、拒绝、批准续跑（typed `workflow.continuation`）+ `approval_outcome` 落盘 Tape；
     - (e) 运行中取消与 `ExecutionFence` 并发租约丢失零幽灵写；
     - (f) Migration `m6b7c8d9e0f1` 升级/旧待审 Run 收口/降级/再升级往返测试。

---

## 2. 实施步骤（严格 TDD 节奏）

1. **Step 1 — 状态契约与 LLMExchange 去 LangChain**：
   - 新增 `backend/app/ai/harness/workspace_state.py`，定义 `WorkspaceRunState`、`SuspendedRunSnapshot` 及 `load_suspended_run_state` / `persist_suspended_run_state` / `clear_suspended_run_state`。
   - 移除 `backend/app/ai/observability/llm_exchange.py` 对 `langchain_core.messages` 的导入。
2. **Step 2 — 改造 `runner_support/` 与移除 `afterApproval` 残留**：
   - 改造 `approval_resume_preparer.py`、`human_input_resume_preparer.py`、`orchestrator_context.py`、`stream_bridge.py`、`approval_resume.py`、`approval_resume_handler.py`、`human_input_resume_handler.py`、`assistant_result_persister.py`、`orchestrator_node.py`、`orchestrator_next_state.py`、`progressive_draft_publisher.py`、`run_finalizer.py`、`runner_runtime_context.py`、`user_message_preparer.py`、`compact_context.py`、`orchestrator/prompts.py`。
   - 确保 `approval_resume_handler.py` 与 `human_input_resume_handler.py` 同步调用 `append_tape_entry` 记录 `approval_outcome` / `human_input_outcome`。
3. **Step 3 — 构建 `WorkspaceHarnessRunner` 并接入 `AgentLoopEngine`**：
   - 新增 `backend/app/ai/harness/workspace_runner.py` 并在 `backend/app/ai/harness/__init__.py` 导出。
   - 在 `backend/app/ai/workflows/orchestrator/agent.py` 中接入 `AgentLoopEngine`（生产 `SingleTurnModelProvider` 直走 `AgentLoopEngine` + 短事务释放 + `BoundedToolDispatcher` 并行读）。
   - 切换 `backend/app/ai/workspace_service.py` 与 `backend/app/ai/workflows/__init__.py`。
4. **Step 4 — 删除旧壳、依赖与数据库废表**：
   - 删除 `runner.py`、`checkpoint.py`、`state.py`、`checkpoint_cleanup.py`。
   - 清理 `conversation_cleanup.py`、`run_cancellation.py`、`models/domain.py`、`requirements.txt`。
   - 新增 Alembic Migration `m6b7c8d9e0f1_drop_ai_graph_checkpoints_and_writes.py`。
5. **Step 5 — 更新受影响存量测试 + 启用 3 条 CI 守卫 + 编写 Parity Gate**：
   - 迁移原直接引用 `WorkspaceGraphRunner` / `SQLAlchemyCheckpointSaver` / `afterApproval` / `langchain_core` 的测试到 `WorkspaceHarnessRunner` / `execution_state` / `workflow.continuation` / 纯 dict 消息。
   - 在 `test_layer_boundaries.py` 启用全部 3 条永久防回流守卫。
   - 新增 `test_harness_parity_gate.py`，更新 `test_migration_smoke.py` 和 `test_tape_migration.py`（检查迁移链 `l5a6b7c8d9e0 -> m6b7c8d9e0f1`）。
6. **Step 6 — 全量验证、PR 与两轮独立双审**：
   - 运行 `alembic heads`、`run_ci_test_group.py ai`、`run_ci_test_group.py service`、`tests/ai_evals/`、dry-run benchmark、`compileall`、`git diff --check`。
   - 提交推送并创建 PR，执行 Round 1 + Round 2 双独立审计（`pr_auditor` + Codex `gpt-6.2-astra max`），核实修复并待全量 CI 绿灯后 squash-merge。
