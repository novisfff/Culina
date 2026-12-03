# PR-H2-03 执行计划：Pydantic Draft Schema SSOT + Strict Mode + Generic `$ref` DAG Changesets + M2 Convergence + OTel GenAI

- **分支**：`feature/pr-h2-03-pydantic-ssot-dag-changeset-and-otel`（基于 `origin/main @ c5d70cc6`）
- **规格基线**：`docs/superpowers/specs/2026-12-02-culina-agent-harness-v2-design.md`（§6.5, §7.2, §8.1–§8.2, §9.1, §10.2, §11）
- **定位**：Wave 2 收官 PR，完成 Agent Harness V2 全部 4 个剩余高杠杆收口：
  1. **Pillar 1 — Pydantic v2 Draft Schema SSOT + 无损 Fail-Closed OpenAI Strict Mode 编译器**：以 `backend/app/services/ai_contracts/drafts/` 作为全部 9 种草稿的唯一结构契约源，删除 `backend/app/ai/tools/schemas.py` 与 `recipe.py` / `recipe_drafts.py` 的手写 JSON Schema 副本，并在 `runtime/tooling.py` 提供无损 Strict Mode 编译器（`try_compile_strict_json_schema` + `strip_strict_mode_nulls`）：对所有封闭结构工具（28 个读/控制工具及封闭 Pydantic 模型）输出 `strict=True` 并在响应侧还原补位 `null`；对含开放字典/多态字段（如 `before`/`payload`/`continuation.state`）的草稿工具严格 fail-closed 回退 `strict=False`（绝不把开放对象截断成 `{}`），并保持 `draftSchemaChars <= 25408`。
  2. **Pillar 2 — Generic `$ref` DAG Changesets（`bundle_kind = "generic_ref_dag"`）与前端联动**：基于已落地的 `AITaskDraft.temp_ref_key` / `depends_on_refs` 与 `AIRunChangeset.bundle_kind`（Alembic `q9e0f1a2b3c4`，**无需新增 migration**），支持跨 `ingredient_profile -> recipe -> meal_plan / shopping_list`、`food_profile -> meal_plan / shopping_list / inventory_intake` 等任意有向无环图组合变更集在单张审批单内一次原子提交，Kahn 拓扑排序 + 环/缺失/未勾选依赖拦截（409）+ 统一外层 Savepoint 失败整包回滚；前端 `AiChangesetBundleDraftView` 展示 `产出 #key` / `依赖 #key` 标签并实现依赖级联勾选/取消勾选。
  3. **Pillar 3 — M2 统一库存、归档隔离与成员忌口/偏好上下文收口**：将 `PR-M2-05A`（`o8d9e0f1a2b3`）落地的 `Membership.food_avoidances` / `food_preferences` 接入 `family.read_context` 与 `kitchen.read_planning_snapshot`（保留 100% 向后兼容字段，同时暴露每个活跃成员的偏好/忌口与去重后的家庭有效集合 `effectivePreferences` / `effectiveAvoidances`），并确保库存快照/待买/计划视图严格隔离已归档实体（`archived_at.is_(None)`）。
  4. **Pillar 4 — 可选 OpenTelemetry GenAI Semantic Conventions 导出器与 Owner 只读端点**：遵循 OTel GenAI 语义规范（`gen_ai.operation.name`、`gen_ai.usage.*`、`gen_ai.tool.*`、`error.type` 等），支持可选实时导出（默认关闭、严格 fail-open、默认不泄露私密正文）以及 Owner 专属只读查询端点 `GET /api/ai/runs/{run_id}/trace/otel`。

---

## 1. 不可突破的架构与安全边界

1. **单轨直接切换（Zero Feature Flags）**：不新增任何生产双引擎开关或兼容旧 Schema 旁路；唯一新增配置为可选遥测导出开关 `ai_otel_enabled`（默认 `False`）及服务名/端点/脱敏开关。
2. **AST 分层零反向依赖（`tests/ai_infra/test_layer_boundaries.py`）**：
   - `backend/app/services/ai_contracts/drafts/` 与 `backend/app/services/ai_operations/changeset_dag.py` 位于 `services/` 层，**绝不导入 `app.ai.*`**。
3. **Draft Schema 预算门禁（`tests/ai_evals/test_harness_benchmark_dataset.py`）**：
   - `collect_tool_catalog_audit().draftToolCount == 9` 且 `draftSchemaChars <= 25408`。
   - 模型侧编排扩展字段（`stageInChangeset`、`tempRefKey`、`dependsOnRefs`、`continuation`）仅在 `runtime/tooling.py:chat_tool_definition_to_model_tool` 注入，不污染 `ToolDefinition.input_schema`。
4. **Spec §3.6 全局锁序与原子性**：
   - `AIAgentRun -> AIConversation -> AIRunChangeset -> AIApprovalRequest -> AITaskDraft (id ASC) -> AIOperation (id ASC) -> Membership -> Domain Tables (Ingredient -> Food -> ShoppingListItem -> FoodPlanItem, id ASC)`。
   - `$ref:` 占位符绝不传入非法的 DB `IN (...)` 预锁列表；外层单个 Savepoint 内按拓扑序执行：每完成一个上游 producer，立即抽取真实新建 ID（含 `recipe` 同步创建的 `Food.id`），替换下游 `$ref:` 后执行锁内完整 `run_draft_dry_run(..., locked=True)` 与 `DraftCommitCoordinator.commit_locked(..., persist_message_result=False)`。任一步骤报错即整包回滚，审批保持 `pending` 并返回 HTTP 409 `ChangesetCommitConflictError`。
5. **独立草稿零回归**：非 Changeset 的普通独立草稿调用永远不接受 `$ref:` 占位符，保持现有严格校验不变。
6. **无需新增 Alembic Migration**：现有唯一 head 维持 `q9e0f1a2b3c4`。
7. **前端 UI 规范**：遵循 `frontend-ui-style` + `frontend-ui-engineering` + `ai-draft-patterns.md`，复用 `StatusBadge` 与 canonical token（`--space-*`、`--line-*`、`--text-*`、`--surface-*`），`check:style-tokens` 零新增漂移。

---

## 2. 分支柱详细设计与文件清单

### Pillar 1：Pydantic v2 Draft Schema SSOT + Strict Mode 编译器

| 文件 | 变更 | 职责 |
| --- | --- | --- |
| `backend/app/services/ai_contracts/drafts/__init__.py` | 新增 | 统一导出 9 种草稿 Pydantic 模型、`DRAFT_CONTRACT_REGISTRY`、`export_draft_json_schema`、`to_strict_json_schema`、`validate_draft_envelope`、`AUTO_EXECUTE_ALLOWLIST_FIELDS` |
| `backend/app/services/ai_contracts/drafts/base.py` | 新增 | `DraftContractModel(BaseModel)`（`extra="forbid"`, `populate_by_name=True`）；`$defs` 内联与 nullable `anyOf -> type: [T, "null"]` 紧凑化导出器；OpenAI Strict Mode 递归编译器 `to_strict_json_schema(schema)`；`validate_draft_envelope(draft_type, payload)` |
| `backend/app/services/ai_contracts/drafts/planning.py` | 新增 | `ShoppingListDraftModel`、`MealPlanDraftModel`、`MealLogDraftModel` 及操作子模型 |
| `backend/app/services/ai_contracts/drafts/profiles.py` | 新增 | `UnitConversionDraftModel`、`IngredientProfileDraftModel`、`FoodProfileDraftModel` 及操作子模型 |
| `backend/app/services/ai_contracts/drafts/inventory.py` | 新增 | `InventoryIntakeDraftModel`、`InventoryOperationDraftModel`（含 input/output 视图） |
| `backend/app/services/ai_contracts/drafts/recipes.py` | 新增 | `RecipeBaseDraftModel`（`RECIPE_DRAFT_JSON_SCHEMA` 源）、`RecipeToolDraftModel`、`RecipeCookDraftModel`（含 input/output 视图） |
| `backend/app/ai/tools/schemas.py` | 重构瘦身 | 删除全部手写 9 份 draft schema dict 副本（约 ~750 行），改为从 `app.services.ai_contracts.drafts` 调用 `export_draft_json_schema(...)` 导出，保持所有历史符号名称和结构契约 100% 兼容 |
| `backend/app/ai/kitchen/recipe_drafts.py` | 瘦身收敛 | `RECIPE_DRAFT_JSON_SCHEMA` 直接由 `export_draft_json_schema(RecipeBaseDraftModel)` 派生，消除副本 |
| `backend/app/ai/tools/catalog/recipe.py` | 瘦身收敛 | `RECIPE_CREATE_DRAFT_SCHEMA` / `RECIPE_TOOL_DRAFT_SCHEMA` 直接由 Pydantic SSOT 导出 |
| `backend/app/ai/runtime/tooling.py` | 更新 | 当 `strict=True` 时先经无损 `try_compile_strict_json_schema(parameters)` 编译再检查 `is_strict_tool_schema_compatible(compiled)`：封闭结构的读/控制工具与封闭草稿模型自动启用 `strict=True`，含开放对象的多态草稿工具 fail-closed 回退 `strict=False`；同时向 `ALLOWED_DAG_BUNDLE_DRAFT_TYPES` 暴露模型侧 `stageInChangeset`、`tempRefKey`、`dependsOnRefs` |

**Strict Mode 编译器关键细节（`try_compile_strict_json_schema` + `strip_strict_mode_nulls`）**：
- 递归剥离 OpenAI Strict 不支持的关键字（`minLength`, `maxLength`, `pattern`, `format`, `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum`, `multipleOf`, `minItems`, `maxItems`, `uniqueItems`, `minProperties`, `maxProperties`, `patternProperties`, `propertyNames`, `dependentRequired`, `unevaluatedProperties`, `default`, `title`）。
- 严格 fail-closed：任何开放对象（缺少 `properties` 或 `additionalProperties is not False`）、无 `items` 的数组或 `oneOf`/`not` 返回 `None`，避免静默截断 `before`/`payload`/`continuation.state`。
- 对通过编译的封闭对象，将非必填属性补全为可空类型并将全部属性列入 `required`，返回调用结果后再通过 `strip_strict_mode_nulls` 还原非显式可空的可选字段（支持嵌套对象、数组、`$ref`/`$defs`、`allOf`、`anyOf`）。
- 运行时校验仍由原始 `definition.input_schema` + `validate_draft_envelope` + 领域 normalizer 执行。

---

### Pillar 2：Generic `$ref` DAG Changesets + 前端联动

| 文件 | 变更 | 职责 |
| --- | --- | --- |
| `backend/app/services/ai_operations/changeset_dag.py` | 新增 | 纯服务端 DAG 核心（零 `app.ai.*` 导入）：常量 `BUNDLE_KIND_PLAN_AND_SHOPPING`、`BUNDLE_KIND_GENERIC_REF_DAG`、`ALLOWED_DAG_BUNDLE_DRAFT_TYPES`；`$ref:<key>` / `$ref:<key>.<attr>` 递归扫描与字段级白名单校验；producer-consumer 类型兼容矩阵；Kahn 确定性拓扑排序 + 环/重复 key/缺失 ref/未勾选上游依赖冲突诊断；`$ref:` 递归替换（含 `recipe` 同步 `Food.id` 自动解析与未解析 fail-closed）；`extract_resolved_ref_entry` |
| `backend/app/services/ai_operations/staging_changeset.py` | 更新 | 支持 `generic_ref_dag` 升级与 staging：校验 `temp_ref_key` / `depends_on_refs`、识别 `$ref:` 并运行结构化 Dry-Run（暂存期允许乱序，缺失 producer 标 `warning`；`submit_changeset_for_approval` 强制完整 DAG 校验并将缺失/环/类型不兼容阻断报错）；`build_changeset_bundle_values` 与 `summarize_active_changeset` 输出 `tempRefKey` / `dependsOnRefs`；`approval_type` 按 `bundle_kind` 设为 `changeset.plan_and_shopping` 或 `changeset.generic_ref_dag` |
| `backend/app/services/ai_operations/changeset_commit.py` | 更新 | Step 5.2 执行 `validate_and_sort_changeset_dag`（环/缺失/未勾选上游依赖立即返回 HTTP 409 `ChangesetCommitConflictError`）；Step 5.5 预锁忽略 `$ref:` 占位符且扩展收集 `recipe`/`food_profile`/`inventory_intake` 实体 ID；Step 6 对含 `$ref:` 的下游草稿执行结构与静态字段 Dry-Run（将 DB 存在性校验延迟到 Step 7 替换后）；Step 7 外层 Savepoint 内按 Kahn 拓扑序依次：`substitute_payload_refs` -> `run_draft_dry_run(..., phase="proposal", locked=True)` -> `DraftCommitCoordinator.commit_locked(..., persist_message_result=False)` -> 记录 `resolved_refs[temp_ref_key]`；任何失败触发 `_AtomicChangesetRollback` 整包回滚；`_build_combined_result_projection_and_card` 适配 `generic_ref_dag` 文案（如“组合变更结果”），且当包含非可撤销子项（如 `recipe`/`ingredient_profile`）时自动投影 `revert_availability == "unsupported"` |
| `backend/app/ai/workflows/orchestrator/draft_capture.py` | 更新 | `PreparedToolPayload` 增加 `temp_ref_key` / `depends_on_refs`；`should_stage_in_changeset` 支持 `ALLOWED_DAG_BUNDLE_DRAFT_TYPES`（显式 `stageInChangeset=True` / 已有 `tempRefKey` / `dependsOnRefs` / 已有活跃 changeset / `meal_plan+shopping_list` 双技能组合）；传入 `StagingChangesetService.stage_draft_item` |
| `backend/app/ai/workflows/orchestrator/tools.py` | 更新 | 透传 `temp_ref_key` / `depends_on_refs`；当草稿将暂存入 changeset 且包含 `$ref:` token 时，经 `validate_draft_envelope` + 附件归属校验后直接进入 `capture_draft_output` 暂存（避免工具内普通 DB 存在性检查提前误杀未创建的 `$ref:` 上游）；`changeset.submit` `ApprovalRequired` receipt 动态透传 `changeset.{bundleKind}` |
| `backend/app/ai/tools/catalog/changeset.py` | 更新 | `changeset.update_item` 支持全部 6 种 `ALLOWED_DAG_BUNDLE_DRAFT_TYPES` 及可选 `tempRefKey` / `dependsOnRefs` |
| `backend/app/ai/skills/catalog/{ingredient-profile,food-profile,recipe-draft,inventory-analysis}/skill.yaml` | 更新 | 加入 `changeset.update_item`、`changeset.remove_item`、`changeset.submit` 控制工具，使跨技能 DAG 编排可用 |
| `frontend/src/api/types/ai.ts` | 更新 | `AiChangesetBundleItem` 新增可选 `tempRefKey?: string | null`、`dependsOnRefs?: string[]` |
| `frontend/src/components/ai/draft-ui/views/changesetApprovalModel.ts` | 更新 | 归一化 `tempRefKey` / `dependsOnRefs`；新增 `toggleBundleItemSelectionWithDependencies(bundle, draftId, selected)`（取消勾选上游自动级联取消下游；勾选下游自动级联勾选必需上游），并同步升级 `deselectConflictingItems` 级联取消依赖冲突项的下游 |
| `frontend/src/components/ai/draft-ui/views/AiChangesetBundleDraftView.tsx` | 更新 | 展示紧凑 DAG 依赖标签（`产出 #key` / `依赖 #key`），勾选框接入 `toggleBundleItemSelectionWithDependencies`，支持 `generic_ref_dag` 概览提示 |
| `frontend/src/styles/09-ai-draft-ui.css` | 更新 | 仅使用现有 canonical token 新增 `.ai-changeset-item-refs` 布局样式，零新增颜色/字号/圆角漂移 |

**`$ref:` 字段级白名单与 Producer 类型兼容矩阵**：
- `recipe`：`ingredient_items[].ingredient_id`（或 `payload.ingredient_items[].ingredient_id`）<- `ingredient_profile`（single create 或 `.0`/`.1` 索引）
- `food_profile`：`linked_ingredient_id` <- `ingredient_profile`；`recipe_id` <- `recipe`
- `meal_plan`：`items[].foodId` / `operations[].payload.foodId` <- `food_profile` 或 `recipe`（自动解析同步 `Food.id`）；`items[].recipeId` / `operations[].payload.recipeId` <- `recipe`；`missingIngredientItems[].ingredientId` <- `ingredient_profile`
- `shopping_list`：`items[].ingredient_id`/`ingredientId`（及 `operations[].payload.*`）<- `ingredient_profile`；`items[].food_id`/`foodId` <- `food_profile`（仅成品/速食/包装食品，`recipe` 同步家常菜在提交期 dry-run 亦会二次拦截）
- `inventory_intake`：`items[].targetId`（仅 `action="stock_only"`）<- `ingredient_profile`（当 `targetKind` 为 `exact_ingredient`/`presence_ingredient`）或 `food_profile`（当 `targetKind == "food"`）

---

### Pillar 3：M2 统一库存、归档隔离与成员忌口/偏好上下文收口

| 文件 | 变更 | 职责 |
| --- | --- | --- |
| `backend/app/ai/tools/catalog/family_context.py` | 更新 | 为每个活跃成员输出 `foodPreferences` 与 `foodAvoidances`（来自 `Membership.food_preferences` / `food_avoidances`）；汇总去重输出 `effectivePreferences` 与 `effectiveAvoidances`（合并家庭级 + 全部活跃成员级）；保留原有 `familyId`, `name`, `location`, `preferences`, `avoidances`, `members` 字段 100% 兼容 |
| `backend/app/ai/tools/catalog/kitchen.py` | 更新 | `kitchen.read_planning_snapshot` 自动继承收敛后的 `family` 上下文；`upcomingPlans` 对已归档食物明确标记 `foodArchived: True` 并将 `foodId`/`recipeId` 置 `None`（防模型把已归档食物当作新建/更新计划的有效目标），确保已归档 `Ingredient`/`Food` 不污染规划快照 |
| `backend/app/ai/tools/catalog/inventory.py` | 核验/补强 | 核验 `_load_ingredient_low_stock_batches`、`_presence_low_stock_records`、`_load_food_low_stock_records`、`inventory_read_available_items` / `expiring` / `expired` / `low_stock` 对 `Ingredient.archived_at.is_(None)` 与 `Food.archived_at.is_(None)` 的全覆盖，特别是 `remaining_by_ingredient` 聚合与 `batch_threshold_food_ids` 子查询同步过滤未归档记录 |

---

### Pillar 4：可选 OpenTelemetry GenAI Semantic Conventions 导出器

| 文件 | 变更 | 职责 |
| --- | --- | --- |
| `backend/app/core/config.py` | 更新 | 新增可选配置：`ai_otel_enabled: bool = False`、`ai_otel_service_name: str = "culina-ai"`、`ai_otel_exporter_endpoint: str = ""`、`ai_otel_capture_content: bool = False` |
| `backend/app/ai/observability/otel.py` | 新增 | `build_otel_genai_span_attributes(span, *, capture_content=False)`（映射 `gen_ai.operation.name`: `invoke_agent`/`chat`/`execute_tool`, `gen_ai.agent.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read_input_tokens`, `gen_ai.usage.cache_creation_input_tokens`, `gen_ai.tool.name`, `gen_ai.tool.call.id`, `error.type`；严格脱敏，默认 `capture_content=False` 零私密正文泄露）；`serialize_otel_genai_span` / `serialize_otel_genai_spans`；`OtelGenAIExporter`（懒加载可选 `opentelemetry` SDK + 可注入自定义 sink + 严格 fail-open 异常隔离） |
| `backend/app/ai/observability/tracer.py` | 更新 | span 结束且 `ai_otel_enabled=True`（或注入自定义 `otel_exporter`）时 fail-open 发射 OTel GenAI span；关闭时零开销 |
| `backend/app/schemas/ai.py` | 更新 | 新增 `AIRunOtelSpanDTO` 与 `AIRunTraceOtelResponse` |
| `backend/app/api/ai.py` | 更新 | 新增 Owner 专属只读端点 `GET /api/ai/runs/{run_id}/trace/otel`（`Depends(require_owner)` + `require_ai_run_access(..., capability="view")`），按 OTel GenAI 规范返回脱敏后的结构化 spans |

---

## 3. TDD 测试矩阵与验收命令

### 后端新增测试：`backend/tests/ai_infra/test_h2_03_ssot_dag_otel.py`
1. **Pillar 1 (SSOT & Strict Mode)**：
   - 全部 9 种草稿类型注册完整，导出 schema 含 `additionalProperties: False`，无 `$defs` 残留；
   - `collect_tool_catalog_audit().draftToolCount == 9` 且 `draftSchemaChars <= 25408`；
   - 全部 9 个 draft tool 调用 `chat_tool_definition_to_model_tool(defn, strict=True)` 均返回 `function["strict"] is True` 且通过 `is_strict_tool_schema_compatible`；
   - `validate_draft_envelope` 拒绝未知额外字段与非法枚举。
2. **Pillar 2 (Generic `$ref` DAG Changeset)**：
   - 端到端 4 实体原子提交：`ingredient_profile ($ref:ing_1)` -> `recipe ($ref:recipe_1 引用 $ref:ing_1)` -> `meal_plan (引用 $ref:recipe_1)` + `shopping_list (引用 $ref:ing_1)`，单张审批单确认后验证 4 张业务表真实外键全部落库一致；
   - 乱序暂存（先暂存 `recipe`，后暂存 `ingredient_profile`）经 Kahn 拓扑排序后原子提交成功；
   - 环检测（`$ref:a <-> $ref:b`）-> `submit` 或 `decision` 返回 409 `cycle_detected`，零业务行写入；
   - 缺失引用（`$ref:missing`）-> 409 `missing_ref`，零业务行写入；
   - 未勾选上游依赖（用户取消勾选 `ing_1` 但保留 `recipe_1`）-> 409 `deselected_dependency`，审批保持 `pending`，零写入；
   - 中途下游失败（如 `meal_plan` 存在冲突/校验失败）-> 整包外层 Savepoint 回滚，上游已创建的 `Ingredient`、`Recipe` 及同步 `Food` 全部撤销为零，审批保持 `pending`；
   - `generic_ref_dag` 包含不可撤销子项（`recipe`/`ingredient_profile`）时结果卡投影 `revert_availability == "unsupported"`；
   - 独立草稿（非 changeset）传入 `$ref:` 仍被拒绝。
3. **Pillar 3 (M2 Convergence)**：
   - `family.read_context` 返回每个活跃成员的 `foodPreferences`/`foodAvoidances` 及去重 `effectivePreferences`/`effectiveAvoidances`，并排除非活跃成员和其他家庭成员；
   - `kitchen.read_planning_snapshot` 排除已归档 `Ingredient`/`Food` 的库存与低库存，且对指向已归档食物的 `upcomingPlans` 安全脱敏；
   - `inventory.read_low_stock_items` / `inventory.read_available_items` 排除已归档实体。
4. **Pillar 4 (OTel GenAI Exporter & Owner Endpoint)**：
   - 验证 `invoke_agent`、`chat`、`execute_tool` 映射、`gen_ai.usage.cache_read_input_tokens`、`error.type`；
   - 验证默认 `capture_content=False` 不泄露私密文本/用户输入；
   - 验证 sink 抛异常时严格 fail-open 不中断 run；
   - 验证 `GET /api/ai/runs/{run_id}/trace/otel` 对 Owner 返回 200 及规范 OTel GenAI spans，对普通 Member 返回 403，跨家庭返回 404。

### 前端新增测试：`frontend/src/components/ai/draft-ui/views/AiChangesetBundleDraftView.test.tsx`
- 渲染 `generic_ref_dag` 组合方案单：展示 `产出 #ing_1`、`依赖 #ing_1`、`产出 #recipe_1` 等标签；
- 取消勾选上游 `ing_1` 自动级联取消下游 `recipe_1`、`meal_plan`、`shopping_list`；
- 勾选下游 `meal_plan` 自动级联勾选上游 `recipe_1` 和 `ing_1`；
- 冲突项一键取消勾选同时级联取消依赖冲突项的下游条目。

### 本地验收命令
```bash
git diff --check
/Users/zyf/IdeaProjects/Culina/backend/.venv/bin/python -m compileall -q backend/app
(cd backend && /Users/zyf/IdeaProjects/Culina/backend/.venv/bin/alembic heads)
(cd backend && /Users/zyf/IdeaProjects/Culina/backend/.venv/bin/pytest tests/ai_infra/test_h2_03_ssot_dag_otel.py tests/ai_infra/test_h2_02_staging_changeset.py tests/ai_infra/test_layer_boundaries.py tests/ai_infra/test_skill_loader.py tests/ai_infra/test_family_context_tool.py tests/core/test_migration_smoke.py tests/ai_evals/ -q)
(cd backend && /Users/zyf/IdeaProjects/Culina/backend/.venv/bin/python scripts/run_ci_test_group.py ai -q)
npm --prefix frontend run test -- src/components/ai/draft-ui/views/AiChangesetBundleDraftView.test.tsx
npm run frontend:quality
npm run frontend:build
npm --prefix frontend run check:style-tokens
npm --prefix frontend run health:baseline:check
```
