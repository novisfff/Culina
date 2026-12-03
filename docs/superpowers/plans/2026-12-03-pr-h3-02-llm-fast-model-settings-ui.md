# PR-H3-02: `llm:fast` 前端模型配置与能力探活 UI 实施方案

> 关联设计规格：[2026-12-02-culina-agent-harness-v2-design.md](../specs/2026-12-02-culina-agent-harness-v2-design.md)（§4.3、§11 Wave 3 第 2 项）
> 分支：`feat/pr-h3-02-llm-fast-ui`（基于已合并 `PR-H3-01` 的 `origin/main`）
> 目标：在不引入任何数据库迁移的前提下，打通可选轻量档位 `llm:fast` 从后端 Schema / 草稿保存 / 生效发布 / 能力探活 / 成员状态投影到前端桌面与移动端模型设置页的完整闭环。

---

## 1. 背景与当前差距

Wave 1（`PR-H1-03`）已在运行时层面实现 `llm:fast` 能力：
- `FamilyModelConfigurationResolver.optional_llm_fast()` 与 `resolve_llm_tier(tier="fast")` 会在 `llm:fast` 未启用或所绑服务不可用时安全回落到 `llm:primary`。
- `FamilyChatProviderFactory` 会为 `llm:fast` 独立构建 `SingleTurnModelProvider`，并已在做菜页 `recipe_cook_page` 与跨轮对话后台压缩摘要（`conversation_summary.py`）中优先调度。

但配置管理链路和前端界面尚未开放 `llm:fast`：
1. **后端 Schema 与草稿白名单未放行 `fast`**：
   - `backend/app/schemas/family_model_settings.py`：`LlmBindingDraft.variant_key` 仍限定为 `Literal["primary", "fallback"]`。
   - `backend/app/services/family_model_settings/drafts.py`：`_ACTIVE_BINDING_VARIANTS[ModelUsageCapability.LLM]` 仍为 `{"primary", "fallback"}`，`_identity_sort_key` 仅排了 `primary` 与 `fallback`。
   - `backend/app/services/family_model_settings/capability_tests.py`：`_ALLOWED_VARIANTS["llm"]` 仍为 `{"primary", "fallback"}`，无法对 `llm:fast` 发起能力探活。
   - `backend/app/services/family_model_settings/deletion.py`：`_VARIANT_LABELS` 缺少 `"fast"` 的中文标签。
2. **成员状态投影存在多 variant 覆盖缺陷**：
   - `backend/app/services/family_model_settings/status.py:135` 在遍历 `FamilyModelCapabilityBinding` 时，会对同 capability 的每条记录执行 `states[capability] = "available" if binding.enabled else "unavailable"`。若 `llm:primary` 已启用而 `llm:fast`（或 `llm:fallback`）未启用且排序在后，会把 `states["llm"]` 错误覆盖为 `"unavailable"`；反之若仅启用 `llm:fast` 而未启用 `llm:primary`，也会错误上报 `llm` 可用。
3. **前端模型设置页未展示与兼容 `llm:fast`**：
   - `FamilyModelLlmBindingDraft` 类型、`emptyBindings()`、`FAMILY_MODEL_VARIANT_LABELS`、`CapabilityBindingEditor`、`ConfigurationCheck` 均仅覆盖 `primary` 与 `fallback`。
   - 已有家庭升级前保存在服务端的旧草稿（仅含 9 条 binding、缺 `llm:fast`）在 `createFamilyModelSettingsDraft()` 中不会补全缺失的标准槽位，导致老家庭看不到「快速模型（可选）」卡片。

---

## 2. 核心设计决策与不变式

1. **零 DB 迁移**：`family_model_capability_bindings.variant_key` 已是 `VARCHAR(120)`，直接复用现有表结构、价格表（`llm-split-v1` 三项 Token 计费米表）与审计日志链路。
2. **`llm:fast` 与 `llm:fallback` 的边界区分**：
   - `llm:fallback` 与 `llm:primary` 共用同一条单步降级调用链，因此继续强制要求「主用必须启用」且「服务类型与请求协议与主用一致」。
   - `llm:fast` 在运行时是独立实例化的轻量模型通道，**允许**绑定与 `llm:primary` 不同的服务商（例如主用 OpenAI Responses、快速用 DashScope `qwen-turbo`）和不同的请求协议（`chat_completions` / `responses`）。
   - 未启用或服务不可用时，运行时自动回落到 `llm:primary`，不阻塞家庭 AI 对话或草稿保存。
   - 允许主理人先配置并独立探活 `llm:fast`；当 `llm:primary` 尚未启用时，前端在卡片内给出非阻断提示说明「仍需启用主用模型后家庭 AI 才会就绪」。
3. **成员安全边界（Owner-only vs Member-safe）**：
   - `/api/ai/status`（`project_member_safe_ai_status`）仅按 `llm:primary` 判断 `states["llm"]`、`enabled` 与 `supports_vision`；绝不向普通成员泄露 `llm:fast` 的服务商、模型名称、端点或价格。
   - `/api/family/model-settings/*` 全部维持现有 Owner 鉴权、密钥不回传、写操作幂等与版本冲突保护。
4. **老家庭零破坏升级**：
   - 前端 `createFamilyModelSettingsDraft` 在保留服务端已有绑定配置值的前提下，自动按标准顺序补齐缺失的默认禁用槽位（如 `llm:fast`），老家庭打开设置页即可直接看到并按需启用「快速模型（可选）」，未启用时保持惰性不影响现有生效配置。

---

## 3. 分层修改清单

### 3.1 后端修改

| 文件 | 修改内容 |
| --- | --- |
| `backend/app/schemas/family_model_settings.py` | `LlmBindingDraft.variant_key` 扩展为 `Literal["primary", "fast", "fallback"]`。 |
| `backend/app/services/family_model_settings/drafts.py` | `_ACTIVE_BINDING_VARIANTS[ModelUsageCapability.LLM]` 增加 `"fast"`；`_identity_sort_key` 按 `primary(0) -> fast(1) -> fallback(2)` 稳定排序；确认 `_validate_fallback_graph` 与主备依赖校验仅作用于 `fallback`，不误伤独立的 `fast`。 |
| `backend/app/services/family_model_settings/capability_tests.py` | `_ALLOWED_VARIANTS["llm"]` 增加 `"fast"`，支持对草稿态和生效态 `llm:fast` 发起真实协议探活（工具调用 + 可选图片输入校验），并按 `llm:fast` 记入估算用量与幂等回执。 |
| `backend/app/services/family_model_settings/status.py` | 修复多 variant 覆盖缺陷：`capability == "llm"` 仅由 `variant_key == "primary"` 决定 `states["llm"]` 与 `primary_llm`；其余非 embedding 能力仅在 `binding.enabled` 时升级为 `"available"`，不被同能力未启用的兄弟 variant 覆盖回 `"unavailable"`。 |
| `backend/app/services/family_model_settings/deletion.py` | `_VARIANT_LABELS` 增加 `"fast": "快速模型"`，确保删除服务前引用检查提示清晰可读。 |

### 3.2 前端修改

| 文件 | 修改内容 |
| --- | --- |
| `frontend/src/api/types/modelUsage.ts` | `FamilyModelLlmBindingDraft` 扩展为 `'primary' | 'fast' | 'fallback'`。 |
| `frontend/src/features/family-model-settings/familyModelSettingsOptions.ts` | `FAMILY_MODEL_VARIANT_LABELS` 增加 `fast: '快速'`。 |
| `frontend/src/features/family-model-settings/familyModelSettingsModel.ts` | `emptyBindings()` 在 `llm:primary` 后加入默认禁用的 `llm:fast`；`createFamilyModelSettingsDraft()` 补齐服务端旧草稿缺失的标准槽位（保留已有绑定配置值及 `active_embedding_binding` 语义）。 |
| `frontend/src/features/family-model-settings/CapabilityBindingEditor.tsx` | 更新「对话与图片理解」分组说明；卡片顺序为 `primary -> fast -> fallback`；`llm:fast` 标题为「快速模型（可选）」，说明适用场景（做菜页快捷问答与长对话后台摘要）与自动回落主用模型机制；不限制服务商类型与协议必须与主用一致；在展开面板内按启用状态与主用状态展示清晰的非阻断说明；直接复用「测试功能」按钮对 `('llm', 'fast', true)` 发起能力探活与结果状态展示。 |
| `frontend/src/features/family-model-settings/ConfigurationCheck.tsx` | 在「功能与价格」汇总列表中，未启用的 `llm:fast` 展示「未启用（将自动回落主用模型）」，避免主理人误以为缺配置。 |
| `ModelPriceEditor.tsx` / `FamilyModelSettingsDesktopView.tsx` / `FamilyModelSettingsMobilePage.tsx` | 复用现有结构自动呈现桌面与移动端完整能力（含 `llm:fast` 独立三项 Token 单价编辑与移动端任务流），不引入新 CSS token 漂移。 |

---

## 4. 测试与验证计划

### 4.1 后端测试
- `backend/tests/family_model_settings/test_schemas.py`：验证 `LlmBindingDraft` 接受 `variant_key="fast"` 并继续拒绝未知 `variant_key`。
- `backend/tests/family_model_settings/test_validation.py`：验证启用 `llm:fast`（包括与 `llm:primary` 使用不同服务类型/协议，如 DashScope `fast` + OpenAI Responses `primary`）的保存、自动生效、独立计费单价，以及删除被 `llm:fast` 引用的服务时返回 `快速模型` 阻断提示。
- `backend/tests/family_model_settings/test_capability_tests.py`：验证草稿态与生效态 `POST /api/family/model-settings/capabilities/llm/test`（`variant_key="fast"`）完成工具调用探活、记录 `llm:fast` 用量并支持幂等重放。
- `backend/tests/family_model_settings/test_member_status.py`：验证 `llm:primary` 启用 + `llm:fast` 未启用仍为 `available/ready`；`llm:primary` 未启用 + `llm:fast` 启用仍为 `unavailable`；启用 `llm:fast` 不向普通成员泄露模型与服务信息。
- 运行全量 `tests/family_model_settings/` 与 `tests/ai_infra/test_h1_03_single_turn_provider_and_tiers.py` + `python -m compileall -q app`。

### 4.2 前端测试与构建
- `frontend/src/features/family-model-settings/familyModelSettingsModel.test.ts`：验证默认空草稿包含 `llm:fast`，且旧的 9 项服务端草稿加载时会自动补全默认禁用的 `llm:fast` 并保留原有配置值与顺序。
- `frontend/src/features/family-model-settings/FamilyModelSettingsEditors.test.tsx`：验证「快速模型（可选）」卡片渲染与自动回落提示、支持选择与主用不同的服务商与请求协议且无协议冲突告警、点击「测试功能」调用 `('llm', 'fast', true)` 并展示结果、`ModelPriceEditor` 显示「快速」标签、`ConfigurationCheck` 显示「未启用（将自动回落主用模型）」。
- `frontend/src/features/family-model-settings/FamilyModelSettingsWorkspace.test.tsx`：验证老草稿（不含 `llm:fast`）在桌面端与移动端均可展开、启用、自动保存并探活 `llm:fast`。
- 运行 `npm run typecheck`、`npm run check:style-tokens`、`npm run check:css-layers`、Vitest 套件、`npm run build`（含 bundle budgets）和 `git diff --check`。

---

## 5. 范围控制（严格不做）

- 不改动 `llm:primary` / `llm:fallback` 的既有协议一致性和降级契约。
- 不新增数据库表或 Alembic 迁移。
- 不向普通成员暴露任何模型名、服务商或价格信息。
- 不扩展到 Wave 3 其余按需验证项（Realtime 语音 / 主动管家 / MCP / Subagent）。
