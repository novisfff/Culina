# PR-H3-01 实施计划：受众严格隔离的家庭软事实记忆层（`family_memories`）

- **目标分支**：`feat/pr-h3-01-family-memories`（基于 `origin/main @ e4eb2bbd`）
- **依据规格**：`docs/superpowers/specs/2026-12-02-culina-agent-harness-v2-design.md`（§3.5、§8、§9.2、§11、§12）
- **核心范围**：Wave 3 首版受众严格隔离的软事实记忆层（显式保存 + 手动管理，**不做**后台静默反思自动抽取）。

---

## 1. 不可突破的安全、隐私与边界红线

1. **硬约束 vs 软事实唯一真相源划界（Spec §8.1）**
   - 家庭/成员过敏、长期忌口与核心偏好唯一真相源永远归 `Family` / `Membership`（`M2-05` 的 `dietary_avoidances`）。
   - `family_memories` 仅存放结构化业务表无法表达的**软事实**：`appliance`（厨具条件）、`routine`（做饭时长/作息习惯）、`preference`（口味细微备注）、`temporary_constraint`（带过期时间的临时约束）、`recipe_note`（做菜/菜谱习惯备注）。
   - AI 工具 `family_memory.create_draft` 与 `family_memory` Skill 对明显过敏/长期忌口内容执行服务端硬拦截，引导用户前往「家庭设置 → 成员/家庭资料」维护，不写入自由文本 `family_memories`。
2. **按“回答最终对谁可见”严格受众隔离（Spec §8.2，一票否决）**
   - 统一封装 `resolve_conversation_audience(db, family_id=..., conversation_id=..., user_id=...)`，**默认 fail-closed 为 `family`**：
     - 仅当 `conversation.visibility == PRIVATE` 且 `conversation.owner_user_id == user_id` 时返回 `("private", owner_user_id)`；
     - 其他所有情况（公开家庭会话 `FAMILY`、无会话、非 owner 访问）严格返回 `("family", None)`。
   - **公开家庭会话（`FAMILY`）**：`runtime_context["familyMemories"]`、`kitchen.read_planning_snapshot`、`family_memory.read` **只读 `scope == 'family' AND subject_user_id IS NULL`**，严禁注入提问者或任何其他成员的 `scope == 'member'` 私有记忆。
   - **私有个人会话（`PRIVATE`）**：可读取 `scope == 'family'` 以及会话所有者本人的 `scope == 'member' AND subject_user_id == owner_user_id`。
   - **管理接口权限与活动日志零泄漏**：
     - `GET /api/family/memories` 仅返回 `scope == 'family'` + 当前登录用户自己的 `scope == 'member'` 记忆；**家庭主理人（Owner）也不能查看、编辑或删除其他成员的私有记忆**。
     - `ActivityLog`（对全家可见的家庭活动）**只记录 `scope == 'family'` 的共享记忆变更**，绝不把 `scope == 'member'` 私有记忆的内容或操作写入 `ActivityLog`。
     - 私有记忆转共享（`member -> family`）仅允许 `subject_user_id == actor_user_id`；共享记忆转私有（`family -> member`）仅允许 `is_owner or created_by == actor_user_id`（防止协作成员夺走他人创建的共享记忆）。
3. **正式写入门禁与 KV 缓存红线（`AGENTS.md`）**
   - 对话中显式保存记忆必须走 `family_memory.create_draft -> draft_then_confirm 审批单 -> HouseholdMemoryService` 提交；`approval_policy` 固定为 `draft_then_confirm`（永不免确认直写），审批卡上允许用户显式核对/修改内容、分类、过期时间并**明确选择「仅我可见」或「共享给全家」**。
   - `familyMemories` 注入到每轮动态 `runtime_context`（user context JSON），绝不拼入静态 system prompt，保持 KV-Cache prefix 稳定。
   - 保持 `services/ai_contracts`、`services/family_memories.py`、`services/ai_operations` 零反向导入 `app.ai`（符合 `test_layer_boundaries.py` AST 守卫）。

---

## 2. 数据库与 Alembic 迁移

- **新增迁移**：`backend/alembic/versions/s1a2b3c4d5e6_add_family_memories.py`（`down_revision = "r0f1a2b3c4d5"`）
- **新增模型**：`backend/app/models/domain.py` 中新增 `FamilyMemory`（表名 `family_memories`）
  - 字段完全对齐 Spec §3.5：
    `id`, `family_id (FK CASCADE)`, `scope`, `subject_user_id (NULL, FK CASCADE)`, `category`, `normalized_key`, `content`, `confidence`, `source_type`, `source_conversation_id (NULL, FK SET NULL)`, `source_visibility`, `status`, `expires_at`, `row_version`, `created_at`, `updated_at`, `created_by`, `updated_by`
  - 约束与索引：
    - `ck_family_memories_scope_subject`: `(scope = 'family' AND subject_user_id IS NULL) OR (scope = 'member' AND subject_user_id IS NOT NULL)`
    - `ck_family_memories_scope_valid`: `scope IN ('family', 'member')`
    - `ck_family_memories_category_valid`: `category IN ('preference', 'appliance', 'routine', 'temporary_constraint', 'recipe_note')`
    - `ck_family_memories_status_valid`: `status IN ('active', 'superseded', 'expired', 'deleted')`
    - `ix_family_memories_family_scope_status_expires (family_id, scope, status, expires_at)`
    - `ix_family_memories_family_subject_status (family_id, subject_user_id, status)`
    - `ix_family_memories_family_key_status (family_id, normalized_key, status)`
- **会话清理同步**：`backend/app/services/ai_operations/conversation_cleanup.py` 删除会话时显式将关联 `FamilyMemory.source_conversation_id` 置 `NULL`（保证 SQLite 与 MySQL 行为一致，不级联误删用户已保存的记忆）。

---

## 3. 后端服务与 REST API

1. **领域服务 `backend/app/services/family_memories.py`**
   - 常量：`FAMILY_MEMORY_SCOPES`、`FAMILY_MEMORY_CATEGORIES`、`FAMILY_MEMORY_STATUSES`、`FAMILY_MEMORY_SOURCE_TYPES`。
   - `resolve_conversation_audience(...)`：统一 fail-closed 受众解析（供 `orchestrator_context`、`kitchen.read_planning_snapshot`、`family_memory.read` 共用）。
   - `detect_hard_dietary_constraint_reason(content)`：识别过敏/长期忌口类硬约束内容，在 AI 草稿生成时拒绝并提示改走家庭/成员忌口档案。
   - `derive_memory_normalized_key(category, content, explicit_key=None)`：生成稳定、去噪的 `normalized_key`（最长 120 字符）。
   - `list_effective_memories_for_audience(db, *, family_id, audience_scope, subject_user_id=None, now=None, limit=30)`：严格按受众过滤活跃且未过期记忆。
   - `list_manageable_memories(db, *, family_id, user_id, include_expired=False, scope=None, category=None)`：返回共享 + 本人私有记忆，附带 `is_expired` 与 `can_edit` / `can_delete` 权限标记。
   - `create_family_memory(...)` / `update_family_memory(...)` / `delete_family_memory(...)`：
     - 单事务内完成行锁检查、同 `(family_id, scope, subject_user_id, normalized_key)` 活跃记录自动 `superseded`（创建时）、`expected_row_version` 乐观锁校验（冲突抛 `ConflictError` / `409`）、`row_version += 1`、`created_by`/`updated_by` 维护与仅限共享记忆的 `ActivityLog` 写入。
2. **Pydantic API Schema `backend/app/schemas/family_memories.py`**
   - `FamilyMemoryOut`, `FamilyMemoryListResponse`, `FamilyMemoryCreateRequest`, `FamilyMemoryUpdateRequest`, `FamilyMemoryDeleteResponse`。
3. **REST 路由 `backend/app/api/family_memories.py`（挂载到 `backend/app/api/router.py`）**
   - `GET /api/family/memories`
   - `POST /api/family/memories`
   - `PATCH /api/family/memories/{memory_id}`
   - `DELETE /api/family/memories/{memory_id}`

---

## 4. AI Runtime、Skill 与草稿审批接入

1. **受众隔离上下文注入**
   - `backend/app/ai/workflows/runner_support/orchestrator_context.py` & `orchestrator_node.py` & `backend/app/ai/skills/base.py`：在 `OrchestratorExecutionContext` 与 `SkillContext` 增加 `audience_scope: str = "family"` 和 `family_memories: list[dict[str, Any]]`。
   - `backend/app/ai/workflows/orchestrator/context_assembler.py`：在 `runtime_context` 注入 `audienceScope` 与 `familyMemories`（仅当非空，紧凑字段 `{id, scope, category, content, expiresAt}`）。
   - `backend/app/ai/tools/catalog/kitchen.py`：`kitchen.read_planning_snapshot` 复用统一受众解析并在返回体追加 `familyMemories` 数组（同步更新 `KITCHEN_PLANNING_SNAPSHOT_OUTPUT`）。
   - `backend/app/ai/workflows/orchestrator/prompts.py`：在 `DEFAULT_ORCHESTRATOR_PROMPT` 增加简短静态说明（遵守 `runtimeContext.familyMemories` 软事实，不把过敏/长期忌口写入记忆，不跨受众暴露私有信息）。
2. **Pydantic v2 Draft SSOT 契约 & 审批执行**
   - `backend/app/services/ai_contracts/drafts/family_memories.py` + `drafts/__init__.py` + `draft_validation.py`：定义紧凑的 `FamilyMemoryDraftModel`（`draftType="family_memory"`, `schemaVersion="family_memory.v1"`, `action`, `scope`, `category`, `content`, `normalizedKey?`, `expiresAt?`, `targetId?`, `expectedRowVersion?`），确保导出 JSON Schema 严格兼容 OpenAI Strict Mode 且总体积 `<= 1,200` 字符。
   - `backend/app/services/ai_operations/family_memories.py` + `draft_specs/family_memories.py` + `registry_specs.py` + `draft_specs/common.py`：注册 `family_memory` DraftOperationSpec（`approval_type="family_memory.save"`, `business_entity_type="FamilyMemory"`, `cache_scopes=("family_memories",)`，校验编辑后的 `scope`/`category`/`content`/`expiresAt` 并走 `HouseholdMemoryService` 落库）。
3. **AI 工具与 Skill v3**
   - `backend/app/ai/tools/catalog/family_memory.py` + `catalog/__init__.py` + `registry.py`：注册 `family_memory.read`（只读、并发安全、按会话受众隔离）与 `family_memory.create_draft`（`side_effect="draft"`, `requires_confirmation=True`, `draft_types=["family_memory"]`，服务端检测硬忌口并按当前会话受众默认填充 `scope`）。
   - `backend/app/ai/skills/catalog/family-memory/skill.yaml` + `SKILL.md`：正式 v3 Skill（`key: family_memory`, `approval_policy: draft_then_confirm`, 完整 routing modes/include/exclude/conflict_rules）。
   - `backend/app/ai/workflows/orchestrator/profiles.py`：将 `"family_memory"` 加入 `MAIN_WORKSPACE_ALLOWED_SKILL_KEYS`（`COOKING_ASSISTANT_PROFILE` 不暴露该写草稿 Skill）。
   - 更新固定数量基线测试（`test_registry_and_metrics.py`、`test_skill_contract_v3.py`、`test_tool_registry.py`、`test_h2_03_ssot_dag_otel.py`、`test_harness_benchmark_*.py`）：保留原有 9 个草稿工具 `<= 25,408` 预算守卫，同时覆盖 10 个草稿工具与 `family_memory.create_draft <= 1,200` 预算。

---

## 5. 前端「小灶记住的事」管理 UI 与对话审批卡

严格遵循 `frontend-ui-style` 与 `frontend-ui-engineering`：
1. **API、类型与缓存**
   - `frontend/src/api/types/familyMemories.ts` + `frontend/src/api/types.ts` + `frontend/src/api/familyMemoriesApi.ts` + `frontend/src/api/client.ts`
   - `frontend/src/api/queryKeys.ts`：`familyMemories(familyId, includeExpired)` 与 `familyMemoriesRoot(familyId)`
   - `frontend/src/api/aiCacheScopes.ts` + `frontend/src/api/cacheInvalidation.ts`：新增 `'family_memories'` scope 与 `invalidateAfterFamilyMemoriesChanged`。
2. **专属 Feature 模块 `frontend/src/features/family-memories/`**
   - `familyMemoriesOptions.ts`：分类中文标签/图标语义、可见范围选项（`共享给全家` / `仅我可见`）、过期与来源文案。
   - `familyMemoriesModel.ts`：表单默认值、校验、到期日转换（复用 `lib/date.ts`）、按范围筛选与排序纯函数。
   - `useFamilyMemories.ts`：查询与增改删 mutation hooks（处理 `busy`、错误保留表单、409 冲突刷新提示）。
   - `FamilyMemoriesModal.tsx`：复用 `WorkspaceOverlayFrame`、`OptionChipGroup`、`StatusBadge`、`StateBlock`、`ConfirmDialog`、`DatePickerField`、`ActionButton`：
     - 明确展示硬约束划界提示（过敏/长期忌口请到家庭/成员资料维护）；
     - 顶部筛选（全部 / 共享给全家 / 仅我可见 + 勾选显示已过期）；
     - 新增/编辑表单：醒目的「共享给全家 / 仅我可见」切换、分类选择、内容输入（上限 500 字）、可选过期日期；
     - 删除二次确认（默认焦点不在破坏性按钮）；
     - 桌面端宽弹窗 + 移动端安全区/触控尺寸自适应，样式收敛到 `family-memories.css`（`.family-memories-*` 前缀，仅使用 `00-foundation.css` canonical token）。
3. **入口集成与对话内审批卡**
   - **AI 工作台入口**：`AiWorkspace.tsx` 桌面顶栏 `.ai-workspace-header-actions` 与 `AiMobileChrome.tsx` 移动端历史抽屉顶部增加「小灶记住的事」入口按钮。
   - **家庭设置入口**：`FamilySettings.tsx` 桌面端与 `FamilyMobileView.tsx` 移动端在「家庭 AI 服务」区向**所有成员**展示「小灶记住的事」入口卡片（不仅限主理人），点击打开同一 `FamilyMemoriesModal`。
   - **对话内确认卡**：新增 `frontend/src/components/ai/draft-ui/views/AiFamilyMemoryDraftView.tsx`，接入 `AiDraftRenderer.tsx` 与 `AiApprovalPanel.tsx` 校验，让用户在对话里显式核对/修改内容、分类、过期时间并明确选择「仅我可见 / 共享给全家」后点击「确认记住」。

---

## 6. 验证计划

1. **后端**：
   - `git diff --check`
   - `python -m compileall -q app`
   - 新增 `backend/tests/ai_infra/test_h3_01_family_memories.py`：覆盖 Alembic upgrade/downgrade 往返与 CHECK 约束、管理 API 权限（Owner 不可读/改其他成员私有记忆、共享转私有权限、409 乐观锁）、`ActivityLog` 不泄漏私有记忆、**跨成员受众零泄漏端到端测试（成员 A 在私有会话保存私有记忆后，公开家庭会话的 `runtimeContext`、`kitchen.read_planning_snapshot`、`family_memory.read` 与成员 B 查看会话均零泄漏）**、过期过滤、硬忌口拦截、`family_memory.create_draft -> approval -> commit` 全闭环、`conversation_cleanup` 保留记忆且置空 `source_conversation_id`。
   - 运行受影响与门禁测试：`test_h3_01_family_memories.py`、`test_layer_boundaries.py`、`test_skill_contract_v3.py`、`test_tool_registry.py`、`test_registry_and_metrics.py`、`test_orchestrator_profiles.py`、`test_foundation.py`、`test_h2_01_plan_and_steer.py`、`test_h2_03_ssot_dag_otel.py`、`tests/ai_evals/`。
2. **前端**：
   - 新增 `familyMemoriesModel.test.ts`、`FamilyMemoriesModal.test.tsx`、`AiFamilyMemoryDraftView` 覆盖测试。
   - 运行 `npm run frontend:quality`（typecheck + Vitest + style-tokens 漂移人工审阅）与 `npm run frontend:build`。
