# Culina 工程基线与计划文档

`docs/` 根目录只保留当前开发规范：

- `frontend-code-standards.md`
- `backend-code-standards.md`
- `ai-assistant-standards.md`

`docs/plans/` 保存持续维护的工程基线说明以及进行中的阶段性方案；已合入完成或已被新架构替代的历史计划随清理移出工作树，完整历史保留在 Git 提交记录中。

## 当前常驻基线文档

- [`frontend-bundle-budgets.md`](frontend-bundle-budgets.md)：前端体积预算 v2 计量口径、档位阈值与 CI 增量检查说明。
- [`test-quality-gates.md`](test-quality-gates.md)：本地与 CI 测试分组、PR 门禁分类规则、覆盖率基线与测试环境默认值。

## 新增临时计划约定

- 文件名使用小写短横线，必要时带日期，例如 `2026-12-10-feature-migration-plan.md`。
- 文档开头写清背景、目标、范围和非目标。
- 方案类文档要标注涉及文件、风险、验证方式和后续拆分任务。
- 方案全部合入并验证收口后，将稳定结论沉淀进对应规范文档，清理已完工的临时计划文档（历史记录由 Git 保留）。
