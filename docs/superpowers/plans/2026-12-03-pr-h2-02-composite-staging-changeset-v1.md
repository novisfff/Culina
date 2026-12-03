# PR-H2-02 实施计划：组合暂存变更集首版（`plan_and_shopping`，前后端锁步直切）

> **对应规格**：`docs/superpowers/specs/2026-12-02-culina-agent-harness-v2-design.md`（§3.4、§3.6、§4.1、§5.1、§6.4、§7.2、§10.2、§11）
> **前置基线**：`origin/main @ e9e19616`（Alembic Head `p8d9e0f1a2b3`，`PR-H2-01` 已合入）
> **工作分支**：`feature/pr-h2-02-composite-staging-changeset-v1`
> **变更范围**：后端（Migration + ORM + StagingChangesetService + ChangesetCommitCoordinator + Bundle Revert + Changeset Tools + AutoPackageCheck + 能力协商 `changeset_bundle.v1`）+ 前端锁步（类型/API Client + `AiChangesetBundleDraftView` 冲突保留编辑态 UI + 运行中 `steer` 补充指令 UI + 1 小时撤销入口）

---

## 1. 目标与强制删除清单

### 核心交付
1. **数据模型与迁移（`q9e0f1a2b3c4`）**：
   - 新增 `ai_run_changesets` 表（含 `family_id`/`conversation_id`/`run_id`/`message_id`/`approval_request_id`/`bundle_kind`/`title`/`summary`/`status`/`version`/`idempotency_key` 与双索引）；
   - 增量扩展 `ai_task_drafts`（`changeset_id`、`changeset_seq`、`source_tool_call_id`、`temp_ref_key`、`depends_on_refs`、`dry_run_status`、`dry_run_diagnostics`、`selected_for_commit`）；
   - 增量扩展 `ai_approval_requests`（将 `draft_id`/`draft_version`/`draft_schema_version` 放宽为可空，新增 `changeset_id`/`changeset_version` 与 `CHECK((draft_id IS NOT NULL AND changeset_id IS NULL) OR (draft_id IS NULL AND changeset_id IS NOT NULL))`）；
   - 同步更新 `conversation_cleanup.py` 与 `test_migration_smoke.py`。
2. **Staging Changeset 服务（`backend/app/services/ai_operations/staging_changeset.py`）**：
   - 首版聚焦 `bundle_kind = "plan_and_shopping"`（`meal_plan` + `shopping_list`）；
   - `stage_draft_item`：按 `(run_id, source_tool_call_id)` 幂等暂存并即时执行确定性 Dry-Run，返回 `{changesetId, changesetVersion, itemDraftId, seq, dryRunStatus, diagnostics}` 而不中断模型循环；
   - `update_staged_item` / `remove_staged_item`：支持运行中 `steer` 改口后原位更新某条计划并重算缺料待买；
   - `submit_changeset_for_approval`：将当前活跃 `staging` changeset 打包成唯一 `AIApprovalRequest(changeset_id, changeset_version, approval_type="changeset.plan_and_shopping")` 并持久化单个 `approval_request` part。
3. **Changeset 原子提交与 1 小时撤销（`backend/app/services/ai_operations/changeset_commit.py`）**：
   - 严格遵循 §3.6 全局锁序：`Lease -> Run -> Conversation -> Changeset -> Approval -> Drafts (id ASC) -> AIOperation (id ASC) -> Membership -> Domain Tables`；
   - `submitted_values` 结构化绑定整包 `changesetVersion`、选中子项 `draftId`/`draftVersion` 与用户编辑值，以 `approval_id + changeset_id + changeset_version` 防重复点击双写；
   - 锁下对所有选中子项执行**二次 Dry-Run** 与版本复核，在单一外层 Savepoint 中按序调用 `DraftCommitCoordinator.commit_locked` 落库；
   - 任意子项冲突或校验失败时**整包事务干净回滚**，保持 `approval.status == "pending"` 与 `changeset.status == "pending_approval"` 可编辑，返回结构化 HTTP 409 `changeset_commit_conflict`（含每条冲突项的 `currentValue` 与 `recoveryHint`）；
   - 新增 `POST /api/ai/changesets/{changeset_id}/revert`，在 `DOMAIN_REVERT_WINDOW`（1 小时，与 `M2-04` 对齐）内按逆序原子撤销全部子 `AIOperation`。
4. **Harness 编排与工具（`backend/app/ai/tools/catalog/changeset.py`、`draft_capture.py`、`agent.py`、`context_assembler.py`）**：
   - 新增控制工具 `changeset.update_item`、`changeset.remove_item`、`changeset.submit`；
   - **强制删除单草稿硬熔断（组合模式下）**：当本 Run 已同时注入 `meal_plan` + `shopping_list`、已有活跃 `staging` changeset、或显式指定 `stageInChangeset` 时，`draft_capture.py` 直接暂存至活跃 changeset 而不再 `raise ApprovalRequired` 硬熔断；
   - 实现 §4.1 **`AutoPackageCheck`**：当模型无 `tool_calls` 收尾且 Run 仍存在非空 `staging` changeset 时，自动打包为待审组合方案单并转 `waiting_approval`；
   - Layer-2 `<runtime_context>` 透出活跃 `activeChangeset` 摘要；
   - 新增 `changeset_bundle.v1` 能力协商契约（`X-Culina-AI-Draft-Contracts`），旧客户端 fail-closed 提示刷新更新。
5. **前端锁步实现（`frontend/`）**：
   - `api/types/ai.ts` + `api/aiApi.ts`：注册 `changeset_bundle.v1`、补齐 `steerAiRun` / `revertAiChangeset` / `aiChangesetCommitConflictFromError` 与组合审批类型；
   - `components/ai/draft-ui/views/changesetApprovalModel.ts` + `AiChangesetBundleDraftView.tsx`：基于 `AiDraftSummaryCard` / `AiDraftSection` / `AiDraftItemCard` / `AiDraftImpactNote` / `AiDraftResolvedSummary` + `AiMealPlanDraftView` / `AiShoppingListDraftView` 实现可勾选、可编辑、带 Dry-Run 诊断标签与 `409` 冲突保留编辑态的组合审批卡（全部使用 `09-ai-draft-ui.css` 固定 token）；
   - `AiApprovalPanel.tsx` / `AiDraftRenderer.tsx` / `AiResultCards.tsx`：接入组合审批提交流程、冲突保留恢复按钮（「取消勾选冲突项」/「应用最新状态」）与组合 1 小时撤销按钮；
   - `AiWorkspace.tsx` + `AiMobilePage.tsx`：运行中保留输入框可输入，支持发送运行中 `steer` 补充指令（与「中止生成」并存，桌面端与移动端共享状态与提交逻辑）。

### 强制不变量与边界
- AST 层边界零回流：`services/ai_operations/` 严禁 import `app.ai.*`；
- 全局锁序零违规：`Lease -> Run -> Conversation -> Changeset -> Approval -> Drafts ASC -> Operation ASC -> Membership -> Domain`；
- 独立单草稿与 `draft_then_policy` 免确认直写零回归；
- 不引入生产双轨灰度开关；
- 前端样式严格使用 `00-foundation.css` 与 `09-ai-draft-ui.css` 既有 token，确保 `check:style-tokens` 零新增漂移。

---

## 2. 分步执行与 TDD 顺序

1. **Migration + Domain Models + Cleanup**：编写 `q9e0f1a2b3c4`，更新 `domain.py`、`conversation_cleanup.py`、`test_migration_smoke.py`，先跑迁移 round-trip 与 `alembic heads`。
2. **Contracts + Capabilities + Schemas + Serializers**：更新 `draft_contracts.py`、`ai_client_projection.py`、`schemas/ai.py`、`serializers.py`。
3. **Backend Services**：实现 `staging_changeset.py` 与 `changeset_commit.py`，接入 `approval_decisions.py`、`workspace_runner.py`、`workspace_service.py`、`api/ai.py`。
4. **Harness & Tools**：实现 `tools/catalog/changeset.py`，更新 `draft_capture.py`、`profiles.py`、`skill_injection.py`、`tools.py`、`agent.py`、`context_assembler.py`、`orchestrator_context.py`、`orchestrator_node.py`、`skills/base.py`。
5. **Backend TDD Tests**：新增 `backend/tests/ai_infra/test_h2_02_staging_changeset.py`（迁移 round-trip、单次多草稿暂存 + steer 更新 + AutoPackageCheck、锁下二次 Dry-Run + 冲突原子回滚、重复提交幂等、1h 组合撤销、旧客户端 fail-closed）。
6. **Frontend Lockstep + Vitest**：更新 `types/ai.ts`、`aiApi.ts`、`changesetApprovalModel.ts`、`AiChangesetBundleDraftView.tsx`、`AiDraftRenderer.tsx`、`AiApprovalPanel.tsx`、`AiResultCards.tsx`、`AiWorkspace.tsx`、`AiMobilePage.tsx`、`09-ai-draft-ui.css`、`09-ai-workspace.css`，新增 `AiChangesetBundleDraftView.test.tsx` 与运行中 `steer` 交互测试。
7. **全量验证**：
   - Backend：`git diff --check`、`compileall`、`alembic heads`、`scripts/run_ci_test_group.py ai`、`tests/ai_evals/`、`tests/core/test_migration_smoke.py`。
   - Frontend：`npm run frontend:quality`、`npm run frontend:build`、`npm --prefix frontend run check:style-tokens`。
