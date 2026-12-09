# Culina Agent Harness v2 架构设计规格书

> - **状态**：主干已落地（Wave 0–2 及 Wave 3 的 `PR-H3-01`、`PR-H3-02` 均已合入 `main`；实时语音 WebSocket 与旧 `script` 沙箱已在后续 PR 下线）。本文保留作为 Agent Harness v2 架构背景与 §9.2 远期可选能力参考，当前运行时规范与稳定契约以 [docs/ai-assistant-standards.md](../../ai-assistant-standards.md) 为准。
> - **日期**：2026-12-02
> - **范围**：Culina Agent Harness v2 执行引擎（Runtime / Orchestrator / Tool Dispatcher / Changeset / Memory / Worker / Eval & Observability）代际重构，以及与 `M2`–`M5` 系统架构整改的并行协同与收口边界。

---

## 1. 背景、问题诊断与架构定位

### 1.1 为什么要对执行引擎做代际重构

Culina 现有 AI 子系统（后端生产代码约 6.88 万行、前端约 1.71 万行）在**安全写入护栏、分布式租约与防脑裂（`ExecutionLease`）、SSRF 网络传输固定、有序事件协议（`AIConversationEvent`）和 M1 统一领域写内核**上已经达到极高的生产可靠性。

但智能体执行引擎本身仍停留在 **2024 年代的“短程同步表单向导（Short-Horizon Turn-by-Turn Wizard）”** 形态，导致在真实家庭复杂任务中出现结构性瓶颈——无法像 2025–2026 主流智能体（Claude Code / OpenAI Codex / Manus 范式）那样流畅地进行**大面积高效工具调用**与**长时间自主执行**：

1. **工具循环关在内存里，暂停即失忆**：真正的工具循环活在 `OpenAICompatibleChatProvider.generate_with_tools()` / `OpenAIResponsesChatProvider._generate_with_tools_events()` 的局部变量里；每次审批中断、人机追问或超轮都会丢弃整轮工具轨迹与推理链，恢复时只能靠被大幅截断的 `compact_artifacts` 摘要从头重来。
2. **遇草稿即异常炸断循环（单步单草稿死锁）**：`draft_capture.py` 在生成第一份需确认草稿时直接 `raise ApprovalRequired` 硬中断循环，架构物理上禁止智能体连续筹备关联草稿（如“排五天晚餐并同步汇总缺料待买清单”）后一次交付。
3. **非原生多轮消息编码 + 前缀缓存击穿**：`payloads.py` 将历史对话、微秒级 `localDateTime` 和当前消息拍扁成单条巨型 JSON `user` 文本，削弱现代大模型在原生多轮消息上的 Agentic RL 推理能力并摧毁跨轮前缀缓存；单次 `generate_with_tools` 内虽然 `system` 保持不变，但每次 `skill.inject` 都会中途改写 `request["tools"]` 数组与 `tool_schemas.py` 中的 `maxItems`，跨审批恢复轮还会变动 `system`，击穿同 Run 轮内缓存。
4. **不支持推理模型与 Interleaved Thinking，且单一模型一刀切**：硬编码 `temperature=0`，流解析丢弃 `reasoning_content` / Responses `reasoning` 项；`DashScopeChatProvider` 绕开了统一 `ProviderTransport`；缺乏 Fast/Strong 模型分级路由，做菜页“暂停计时器”与“规划一周菜单”共用同一重模型。
5. **串行同步工具调度 + 细粒度读往返多 + 轮次/总量上限紧**：单轮多个工具严格 `for` 循环串行调用且共用非线程安全同步 `Session`；`agent.py` 的 `max_rounds=12`（最后一轮剥夺工具仅剩 11 轮）与 `skill.yaml` 偏低的 `max_tool_calls`（如 `food_profile`/`meal_log` 仅 10 次、`recipe_cook` 仅 12 次）限制了长程探索；细粒度读工具碎片化，一次“今晚吃什么”需要 5–7 轮串行往返。（注：现有 `signatures.py` 的 `tool_signature()` 已包含规范化参数，`max_same_read_calls=2` 本来就只拦同工具同参数，真正制约广度探索的是总轮次与工具粒度。）
6. **无长程上下文治理与透明长期记忆**：对话历史 `timeline.py` 硬截断 `limit=12`，Run 内部没有大体积工具结果与历史多模态图片块的卸载机制；无结构化进度核实展示；无受控的长期软事实记忆（厨具、做饭习惯等）。
7. **LangGraph 壳“重依赖、轻收益”+ 裸守护线程 + 同步一次性 SSE + 高防御税**：LangGraph 仅承载 5 节点图与两个 `interrupt()`，却强迫系统维护“业务表 + `AIGraphCheckpoint` 二进制 Blob”双重状态真相，催生 2,098 行 `runner.py` 与 34 处 `ai_operations → ai` 反向循环依赖；`runner.py` 起无上限裸 `Thread(daemon=True)`，`GET /api/ai/conversations/{id}/events/stream` 现状是同步一次性 replay 而非真异步长连接；此外，`intent_evidence.py` 的 1,267 行中文复杂正则解析与 9 个平均 ~8–10KB 的臃肿 Draft Tool Schema（合计 72,223 字符）带来极高维护税与 Token 浪费。
8. **评测停留在脚本回放，缺少真实模型前后基线**：CI 门禁仅测 `scripted` 协议回放，缺少真实 LLM 轨迹基准（成功率、P95 延迟、单次成功成本、确认次数、`pass^k`）作为架构改造前后的客观标尺。

### 1.2 核心定位与设计哲学

Culina Agent Harness v2 的目标不是“推倒重写 Culina AI”，而是**保住确定性安全内核，全面升级智能体执行平面，并坚持面向中国家庭自托管 PWA 的克制工程取舍**：

- **Kernel（保留不动）**：`services/<domain>_writes.py`（M1 唯一写内核）、`DraftCommitCoordinator`、`AIRevertCoordinator`、`AIRunExecutionLease`（`worker_id + fencing_token`）、`AITimelineService` + `AIConversationEvent`、`family_model_settings/transport.py`（SSRF DNS/IP Pinning）。
- **Execution Plane（代际重构）**：以**持久化 Event Tape（`ai_run_tape_entries`）+ 两阶段步级持久化 `AgentLoopEngine` + 批量/复合只读与受控全局并发读 + `ConversationEventBroker` 异步 SSE + 渐进式 `Staging Changeset` 一次总审**，取代 Provider 内循环、臃肿 Draft Schema、脆弱正则与（经等价性验证后）LangGraph 双重状态壳。

### 1.3 不可突破的 8 条安全与一致性不变量

1. **零写工具暴露**：模型永远只能接触 `read`、`control`、`script`、`stage`/`draft` 工具，绝不暴露正式 `write` 工具。
2. **家庭、会话所有权与受众隔离**：所有 Tape 读取、并发工具查询、Changeset 提交、Steer 注入与家庭记忆读写均强制按当前有效 `Membership` 的 `family_id` 与会话可见性校验；**记忆注入严格按回答的可见受众过滤——公开家庭会话（`visibility == FAMILY`）绝不得读取或间接复述任何成员的私有记忆**。
3. **单一执行所有权（Fencing）**：所有步级落盘、Timeline 写入、Changeset 提交与错误收口均受 `AIRunExecutionLease`（`worker_id + fencing_token`）保护；网络推理前必须先提交前置事务并释放 DB 锁。
4. **可见时间线唯一排序权**：所有用户可见变化继续严格经 `AITimelineService` 分配 `AIConversationEvent.sequence`，遵守“提交先于推送”。
5. **Commit Gate、否定防线与一小时撤销**：所有正式写入仍经服务端 Commit Gate + M1 唯一写内核 + 整数 `row_version` OCC + 幂等键 + 1 小时撤销适配；免确认写入必须经服务端验证动作方向/对象/关键值且守住否定与混合范围防线；组合 Changeset 必须等待真实用户批准。
6. **禁止弱恢复与静默吞错**：模型/工具/Dry-Run 失败向模型或用户返回结构化错误码与恢复提示，绝不用后置位置垫片或静默降级掩盖契约缺陷。
7. **无自动重发收费请求**：进程失联回收只投影已持久化 Tape/Draft/Operation 事实，不自动重调 LLM；结果未知的收费请求留待用户显式重试。
8. **做菜页无历史契约保留**：`recipe_cook_page` 继续遵守 `persist_history=false`，不污染主工作台会话历史与记忆公开边界。

### 1.4 明确非目标与务实裁剪（防过度设计）

- 不重写 M1 已收口的业务领域写入内核与认证权限体系。
- 不向模型开放任意 Shell / 文件系统写权限 / 通用代码执行环境。
- 不引入 CRDT 多人并发同时编辑同一消息；单会话仍保持至多一个活动 Run。
- 不强制要求用户部署 Redis/Temporal/Qdrant：单机自托管（MySQL 单库，轻量连接池 `DB_POOL_SIZE=8, DB_MAX_OVERFLOW=12`）必须稳定低负载运行。
- **不在第一、二波过度引入重型 Coding Agent 机制**：**只读 Subagent（`agent.delegate_readonly`）**与**Run 内二级 LLM 摘要压缩（`compaction_anchor`）**明确延后至第三波，仅在真实家庭长程评测数据证明单模型+批量工具+一级大结果/图片卸载确实存在瓶颈时再引入。

---

## 2. 总体架构与单向分层边界

### 2.1 系统分层拓扑

```mermaid
flowchart TD
    subgraph Client["前端与语音客户端 (AiWorkspace / CookingAssistant)"]
        UI["AIConversationEvent 异步订阅 (last_seq) + 可核实进度 / 方案单 UI / 版本契约 Header"]
    end

    subgraph API["API 接入层 (backend/app/api/ai*.py)"]
        ROUTES["Chat / Stream / Live-Tail SSE / Approval / Changeset / Steer / Memory / Revert / Audio"]
        BROKER["ConversationEventBroker (进程内异步唤醒, 等待期间零 DB 连接)"]
    end

    subgraph Harness["AI 执行引擎层 (backend/app/ai/harness/ & runtime/)"]
        WORKER["AIRunWorkerPool (有界异步任务执行器 + Lease 心跳)"]
        ENGINE["AgentLoopEngine (两阶段步级持久化状态机)"]
        CTX["ContextAssembler (原生多轮 + 稳定小前缀 + 一级大结果/图片卸载)"]
        MODEL["SingleTurnModelProvider (无状态单步流 + Reasoning + DashScope 统一传输 + Fast/Strong 路由)"]
        DISP["BoundedToolDispatcher (批量/复合读 + 全局共享有界只读并发池 + 串行状态)"]
        MEMSVC["HouseholdMemoryService (Wave 3: 受众隔离软事实记忆)"]
    end

    subgraph Contracts["共享零依赖契约层 (backend/app/services/ai_contracts/)"]
        SCHEMA["Pydantic v2 单一真相 Schema (supports_strict_tools) + Errors + CacheScopes + Status"]
    end

    subgraph Ops["AI 领域操作与门禁层 (backend/app/services/ai_operations/ & ai_revert/)"]
        STAGE["StagingChangesetService (暂存 + 实时/提交前二次 Dry-Run)"]
        POLICY["StructuredAutoExecutionGate (5 动作白名单 + 动作/对象/关键值取证 + 否定防线)"]
        COMMIT["DraftCommitCoordinator & ChangesetCommitCoordinator"]
        REVERT["AIRevertCoordinator (1h 幂等撤销)"]
        TIMELINE["AITimelineService (唯一可见事件排序)"]
    end

    subgraph Domain["确定性业务内核 (M1 Domain Write Services + Repos + Models)"]
        WRITES["food / ingredient / recipe / shopping / food_plan / meal_log / inventory"]
    end

    UI <--> ROUTES
    ROUTES <--> BROKER
    ROUTES --> WORKER --> ENGINE
    ENGINE --> CTX
    ENGINE --> MEMSVC
    ENGINE --> MODEL
    ENGINE --> DISP
    DISP --> STAGE
    STAGE --> POLICY
    STAGE --> COMMIT
    POLICY --> COMMIT
    ENGINE --> TIMELINE
    TIMELINE -.->|"事务提交后唤醒"| BROKER
    COMMIT --> WRITES
    REVERT --> WRITES
    Harness --> Contracts
    Ops --> Contracts
```

### 2.2 严格单向依赖红线与 AST 守卫

为根除当前 `services/ai_operations` 反向导入 `app.ai` 的 34 处循环依赖，确立不可逆分层：

```text
api/ai*.py
  -> ai/harness/ , ai/runtime/ , ai/skills/ , ai/tools/ , ai/memory/
       -> services/ai_operations/ , services/ai_revert/ , services/ai_timeline.py
            -> services/ai_contracts/   (纯契约、错误码、Pydantic Schema、状态枚举，零反向依赖)
            -> services/<domain>_writes.py -> repos/ -> models/
```

- 在 `backend/tests/ai_infra/test_layer_boundaries.py` 建立 **3 条永久 CI 防回流守卫**：
  1. **分层 AST 守卫**：禁止 `app.services.ai_contracts` 导入 `app.ai` 或 `app.services.ai_operations`；禁止 `app.services.ai_operations`、`app.services.ai_auto_execution`、`app.services.ai_revert` 导入 `app.ai`；禁止 `app.ai.harness` 直接操作业务表 ORM（所有业务读取走 Tool，写入走 `ai_operations`）。
  2. **去壳禁回流守卫**（`PR-H1-06` 启用）：全仓 `backend/app/` 禁止再导入 `langgraph`、`langchain_core` 或引用 `AIGraphCheckpoint` / `AIGraphWrite`。
  3. **老债防回流守卫**：禁止代码与 `SKILL.md` 重新引入 `afterApproval`、`draft_after_approval`、`resume_after_approval`、Skill `version: 2` 兼容分支或 `to_catalog_record()` 旧别名。

### 2.3 新旧架构对照与零残留彻底清零清单

> **零残留铁律**：系统当前未正式上线，**不引入生产双引擎灰度开关、不保留 `harness_version` 历史兼容列、不在后端维护老 PWA 双套并行逻辑**；除不可变的历史 Alembic migration 文件与既有业务/聊天记录表外，所有被替代的旧引擎、兼容垫片与废表在对应波次一步删净。

| 废弃模块 / 历史老债 | 现有位置 | 替代者 / 清零方式 | 清除 PR |
| :--- | :--- | :--- | :---: |
| 脆弱的中文数词/量词/DB 邻接解析分支 | `services/ai_auto_execution/intent_evidence.py`（中后段 ~900 行） | 精简结构化动作/对象/关键值取证 + 否定防线（开发测试期跑完 `test_ai_intent_evidence.py` 150 项对比后当场单轨删净） | `PR-H1-01` |
| 70 行 `intentEvidence` 位置修补垫片 + 3KB×9 重复 Schema | `ai/workflows/orchestrator/draft_capture.py#L35-L103`、`ai/tools/schemas.py` | 精简扁平 Draft 契约（先将 9 个 Draft 工具总字符从 72KB 压减 ≥60%） | `PR-H1-01` |
| 34 处跨层反向与延迟 import | `services/ai_operations/*.py` | `services/ai_contracts/` + AST 守卫 | `PR-H1-02` |
| `DashScopeChatProvider` 旁路裸 `openai.OpenAI` + Provider 历史测试参数（`api_base`/`api_key`/`openai_client`） | `ai/runtime/dashscope_chat.py`、`openai_chat.py`、`openai_responses.py` | 统一走 `ProviderTransport` + 无状态单步 `SingleTurnModelProvider` | `PR-H1-03` |
| Provider 内部 `for _round` 工具循环 | `ai/runtime/openai_chat.py`、`openai_responses.py` | `AgentLoopEngine` | `PR-H1-03` |
| 拍扁对话的巨型单条 JSON、`tool_schemas.py` 动态 `maxItems`、Skill v2 旧包加载与 `to_catalog_record()` 旧别名 | `ai/workflows/orchestrator/payloads.py`、`tool_schemas.py`、`skills/loader.py`、`skills/base.py`、`skill_injection.py` | `ContextAssembler`（原生多轮 + 静态小前缀）+ 仅支持 Skill v3 | `PR-H1-04` |
| 同步一次性 SSE replay & 裸 `Thread(daemon=True)` | `api/ai.py#L615`、`ai/workflows/runner.py#L1689` | `ConversationEventBroker` 异步 SSE + `AIRunWorkerPool` | `PR-H1-05` |
| 2,098 行 LangGraph Runner、`checkpoint.py`、`state.py`、旧 `runner_support/`、`langgraph`/`langchain-core` 依赖及两张 Blob 表 | `ai/workflows/runner.py`、`checkpoint.py`、`runner_support/`、`ai_graph_checkpoints`/`ai_graph_writes` | `ai/harness/`（经 Parity Gate 验收后直接整片删除 + Migration `DROP TABLE`） | `PR-H1-06` |
| 历史 `afterApproval` / `draft_after_approval` / `resume_after_approval` 兼容残留（13 处） | `compact_context.py`、`prompts.py`、`runner.py`、`approval_resume*.py` | 随旧壳同步彻底删除 | `PR-H1-06` |
| `limit=12` 对话硬截断与旧 `compact_context.py` 冗余分支 | `ai/workflows/timeline.py#L44`、`compact_context.py` | 滑动窗口 + 跨轮增量对话摘要 + 一级大结果卸载 | `PR-H2-01` |
| 重复手工维护的 Tool JSON Schema 与校验 | `ai/tools/schemas.py`（1,293 行）、`draft_validation.py`（1,867 行） | `services/ai_contracts/drafts/` Pydantic v2 单一真相源 | `PR-H2-03` |

---

## 3. 数据模型、存储隔离与全局锁序

### 3.1 `ai_conversations` 与 `ai_agent_runs` 扩展字段

1. **`ai_conversations`** 新增：
   - `compacted_summary_json: JSON NULL`：保存跨轮增量对话压缩摘要、覆盖到的 `last_compacted_timeline_position`、估算 Token 数与生成模型；替代 `limit=12` 硬截断。
2. **`ai_agent_runs`** 新增（不增加过渡期 `harness_version` 列）：
   - `execution_state: JSON NOT NULL DEFAULT '{}'`：结构化保存当前 Run 的编排态单一真相（`profile_key`、`injected_skill_keys`、`injection_history`、`current_step_index`、`active_changeset_id`、`pending_approval_id`、`pending_human_input`、`plan_state`、`budget_usage`）；
   - `next_tape_seq: BIGINT NOT NULL DEFAULT 0`：与 `ai_run_tape_entries.seq` 配套的单调序号分配器。

### 3.2 新增表：`ai_run_tape_entries`（内部持久化执行磁带）

> **设计原则**：严格与 `ai_conversation_events` 分离。`ai_conversation_events` 只存前端可见的安全投影；`ai_run_tape_entries` 只存模型执行所需的完整内部推理项与工具轨迹，绝不直接暴露给普通聊天消息 API。

```text
ai_run_tape_entries
├── id                     VARCHAR(64)   PK
├── family_id              VARCHAR(64)   NOT NULL, FK -> families.id ON DELETE CASCADE
├── run_id                 VARCHAR(64)   NOT NULL, FK -> ai_agent_runs.id ON DELETE CASCADE
├── conversation_id        VARCHAR(64)   NULL,     FK -> ai_conversations.id ON DELETE CASCADE
├── seq                    BIGINT        NOT NULL  # 单个 run 内严格从 1 递增
├── step_index             INTEGER       NOT NULL  # 所属 AgentLoop 步编号（1..N）
├── entry_type             VARCHAR(40)   NOT NULL  # user_input | assistant_turn | tool_result
│                                                  # | skill_injection | steer_input
│                                                  # | approval_outcome | human_input_outcome
├── role                   VARCHAR(24)   NOT NULL  # user | assistant | tool | system_note
├── tool_call_id           VARCHAR(128)  NULL      # 稳定调用 ID，有副作用操作据此关联防重
├── tool_name              VARCHAR(120)  NULL
├── content_json           JSON          NOT NULL  # 原生消息块：text、reasoning_items、tool_calls、output、error
├── summary_text           VARCHAR(500)  NULL      # 一级卸载后的紧凑摘要
├── token_estimate         INTEGER       NOT NULL DEFAULT 0
├── is_offloadable         BOOLEAN       NOT NULL DEFAULT FALSE  # 大体积只读 tool_result 或历史图片块可卸载标记
├── created_at             DATETIME(6)   NOT NULL
└── 约束与索引:
    - UNIQUE(run_id, seq)
    - UNIQUE(run_id, tool_call_id)  # 非空时保证单次调用结果最多落盘一次（MySQL 允许多 NULL）
    - INDEX(family_id, run_id, step_index)
    - INDEX(conversation_id, created_at)
```

### 3.3 新增表：`ai_run_steer_messages`（Wave 2：运行中改口队列）

```text
ai_run_steer_messages
├── id                     VARCHAR(64)   PK
├── family_id              VARCHAR(64)   NOT NULL, FK -> families.id ON DELETE CASCADE
├── run_id                 VARCHAR(64)   NOT NULL, FK -> ai_agent_runs.id ON DELETE CASCADE
├── conversation_id        VARCHAR(64)   NOT NULL, FK -> ai_conversations.id ON DELETE CASCADE
├── user_id                VARCHAR(64)   NOT NULL, FK -> users.id ON DELETE CASCADE
├── client_message_id      VARCHAR(120)  NOT NULL
├── content                TEXT          NOT NULL
├── status                 VARCHAR(24)   NOT NULL DEFAULT 'queued'  # queued | consumed | dropped
├── consumed_at_step       INTEGER       NULL
├── consumed_tape_seq      BIGINT        NULL
├── timeline_message_id    VARCHAR(64)   NULL, FK -> ai_messages.id ON DELETE SET NULL
├── created_at             DATETIME(6)   NOT NULL
└── 约束与索引:
    - UNIQUE(family_id, client_message_id)
    - INDEX(run_id, status, created_at)
```

### 3.4 暂存变更集：`ai_run_changesets` + 扩展 `ai_task_drafts` 与 `ai_approval_requests`

完整复用 `AITaskDraft` + `AIApprovalRequest` + `AIOperation` + `AIRevertCoordinator`，并显式修正既有 `AIApprovalRequest.draft_id NOT NULL` 的结构约束：

```text
ai_run_changesets
├── id                     VARCHAR(64)   PK
├── family_id              VARCHAR(64)   NOT NULL, FK -> families.id ON DELETE CASCADE
├── conversation_id        VARCHAR(64)   NOT NULL, FK -> ai_conversations.id ON DELETE CASCADE
├── run_id                 VARCHAR(64)   NOT NULL, FK -> ai_agent_runs.id ON DELETE CASCADE
├── message_id             VARCHAR(64)   NULL,     FK -> ai_messages.id ON DELETE SET NULL
├── approval_request_id    VARCHAR(64)   NULL,     FK -> ai_approval_requests.id ON DELETE SET NULL
├── bundle_kind            VARCHAR(40)   NOT NULL DEFAULT 'plan_and_shopping'
│                          # Wave 2 首版支持 'plan_and_shopping'；后续扩展 'generic_ref_dag'
├── title                  VARCHAR(160)  NOT NULL DEFAULT ''
├── summary                TEXT          NOT NULL DEFAULT ''
├── status                 VARCHAR(32)   NOT NULL DEFAULT 'staging'
│                          # staging | pending_approval | committing | committed | rejected | cancelled | reverted
├── version                INTEGER       NOT NULL DEFAULT 1
├── idempotency_key        VARCHAR(120)  NOT NULL UNIQUE
├── created_at             DATETIME(6)   NOT NULL
├── updated_at             DATETIME(6)   NOT NULL
├── created_by             VARCHAR(64)   NULL
└── 索引: INDEX(family_id, run_id, status), INDEX(family_id, conversation_id, created_at)
```

1. **`ai_task_drafts` 增量扩展列（全部可空/带安全默认值，100% 兼容存量单草稿）**：
   - `changeset_id: VARCHAR(64) NULL, FK -> ai_run_changesets.id ON DELETE SET NULL`
   - `changeset_seq: INTEGER NULL`
   - `source_tool_call_id: VARCHAR(128) NULL`（与 Tape 的 `tool_call_id` 关联，崩溃恢复时反查已暂存草稿）
   - `temp_ref_key: VARCHAR(64) NULL`（预留通用 `$ref` 扩展）
   - `depends_on_refs: JSON NOT NULL DEFAULT '[]'`
   - `dry_run_status: VARCHAR(24) NULL`（`passed | warning | error`）
   - `dry_run_diagnostics: JSON NOT NULL DEFAULT '[]'`
   - `selected_for_commit: BOOLEAN NOT NULL DEFAULT TRUE`
2. **`ai_approval_requests` 增量扩展（支持组合审批绑定整包版本）**：
   - 将既有 `draft_id` 与 `draft_version`、`draft_schema_version` 改为可空（Expand 迁移，存量单草稿行保持原值不变）；
   - 新增 `changeset_id: VARCHAR(64) NULL, FK -> ai_run_changesets.id ON DELETE CASCADE`、`changeset_version: INTEGER NULL`；
   - 增加数据库约束：`CHECK((draft_id IS NOT NULL AND changeset_id IS NULL) OR (draft_id IS NULL AND changeset_id IS NOT NULL))`；
   - 组合审批的 `submitted_values` 结构化绑定整包 `changesetVersion`、各选中 `draft_id` + `draftVersion` 及用户局部编辑值，以 `approval_id + changeset_id + changeset_version` 保证重复点击只产生一组操作。

### 3.5 新增表：`family_memories`（Wave 3：受众隔离的软事实记忆层）

> **边界约束**：过敏与长期忌口等**硬约束的唯一真相源永远归 `Family` / `Membership` 结构化业务表（`M2-05`）**；`family_memories` 仅存放结构化表无法表达的**软事实**（厨具条件、做饭时间习惯、偏好补充、带过期时间的临时约束）。

```text
family_memories
├── id                     VARCHAR(64)   PK
├── family_id              VARCHAR(64)   NOT NULL, FK -> families.id ON DELETE CASCADE
├── scope                  VARCHAR(24)   NOT NULL  # family | member
├── subject_user_id        VARCHAR(64)   NULL,     FK -> users.id ON DELETE CASCADE
├── category               VARCHAR(32)   NOT NULL  # preference | appliance | routine | temporary_constraint | recipe_note
├── normalized_key         VARCHAR(120)  NOT NULL  # 如 "appliance:air_fryer"
├── content                VARCHAR(500)  NOT NULL
├── confidence             FLOAT         NOT NULL DEFAULT 1.0
├── source_type            VARCHAR(24)   NOT NULL  # explicit_user | manual_ui | reflection
├── source_conversation_id VARCHAR(64)   NULL,     FK -> ai_conversations.id ON DELETE SET NULL
├── source_visibility      VARCHAR(24)   NULL
├── status                 VARCHAR(24)   NOT NULL DEFAULT 'active'  # active | superseded | expired | deleted
├── expires_at             DATETIME(6)   NULL
├── row_version            INTEGER       NOT NULL DEFAULT 1
├── created_at             DATETIME(6)   NOT NULL
├── updated_at             DATETIME(6)   NOT NULL
├── created_by             VARCHAR(64)   NULL
├── updated_by             VARCHAR(64)   NULL
└── 约束与索引:
    - CHECK((scope = 'family' AND subject_user_id IS NULL) OR (scope = 'member' AND subject_user_id IS NOT NULL))
    - INDEX(family_id, scope, status, expires_at)
    - INDEX(family_id, subject_user_id, status)
    - INDEX(family_id, normalized_key, status)
```

### 3.6 全局锁序红线（与既有 `approval_decisions.py` 严格对齐，防死锁）

所有多表写事务严格按以下顺序申请行锁，禁止逆序加锁（特别对齐现有 `approval_decisions.py#L69-L95` 的 `Run → AIApprovalRequest → AITaskDraft` 顺序）：

```text
1. AIRunExecutionLease (run_id)
2. AIAgentRun          (id)
3. AIConversation      (id)          # AITimelineService 分配 sequence 时锁定
4. AIRunChangeset      (id)
5. AIApprovalRequest   (id)
6. AITaskDraft         (按 id 升序)
7. AIOperation         (按 id 升序)
8. Membership          (family_id, user_id)
9. 业务领域表          (严格遵循 M1 既有全局锁序)
```

---

## 4. 核心引擎设计：`AgentLoopEngine`、单步 Provider 与异步事件流

### 4.1 两阶段步级持久化状态机（彻底统一落盘顺序与崩溃恢复）

```mermaid
stateDiagram-v2
    [*] --> ClaimLease: Worker 领取 Run + 绑定 ExecutionFence
    ClaimLease --> StepPrepare: 事务 A (查 Cancel / 领 Steer / 标 provider_started=True 后立刻 Commit)
    StepPrepare --> Cancelled: 检测到 Cancel 请求
    StepPrepare --> ModelTurn: 释放 DB 锁; 执行单步流式推理 (文本流式推 Timeline)
    ModelTurn --> PersistAssistant: 事务 B (先原子落盘 assistant_turn + 完整 tool_calls 与稳定 tool_call_id; provider_started=False)
    PersistAssistant --> DispatchTools: 存在 tool_calls
    PersistAssistant --> AutoPackageCheck: 无 tool_calls
    DispatchTools --> PersistToolResults: 事务 C (只读结果 + 副作用回执逐条/批量落盘; 推进 step_index)
    PersistToolResults --> WaitingInput: 调用了 human.request_input
    PersistToolResults --> WaitingApproval: 调用了 changeset.submit 或单草稿降级人工
    PersistToolResults --> StepPrepare: 正常返回结果 (含 Dry-Run / 自动执行回执 / Skill 注入)
    AutoPackageCheck --> WaitingApproval: 存在未提交的非空 staging changeset
    AutoPackageCheck --> Completed: 输出终态总结与卡片
    WaitingApproval --> ClaimLease: 用户提交审批决策后唤醒
    WaitingInput --> ClaimLease: 用户补充信息后唤醒
    Completed --> [*]
    Cancelled --> [*]
```

**核心事务与故障恢复不变量（消除正文与状态图不一致）**：
1. **三段式极短事务，推理期间零锁持有**：
   - **事务 A（`StepPrepare`）**：检查取消请求、原子消费 `queued` Steer 写入 Tape、标记 `lease.provider_started = True`，立即提交释放数据库连接；
   - **网络推理期间**：不持有任何 DB 连接或行锁；文本增量通过 `TextDeltaCoalescer` 经短事务写入 `AITimelineService` 并唤醒 SSE 订阅者；
   - **事务 B（`PersistAssistant`，必须先于工具派发提交！）**：单步流结束，立即原子持久化 `assistant_turn`（文本、协议原生 `reasoning_items`、完整 `tool_calls` 清单与稳定 `tool_call_id`）并将 `lease.provider_started` 重置为 `False`，提交后再派发工具；
   - **事务 C（`PersistToolResults`）**：工具执行完毕后按 `tool_call_id` 落盘结果并更新 `AIAgentRun.execution_state`。
2. **有副作用工具的幂等反查与 3 处断点恢复**：
   - 凡涉及业务提交（`draft_then_policy` 自动执行）或草稿暂存的工具调用，均以 `(run_id, tool_call_id)` 关联写入 `AITaskDraft.source_tool_call_id` / `AIOperation` 幂等键；
   - **断点 1（`provider_started=True` 时崩溃）**：模型响应未知，失联回收器标 `failed` 并展示“请求已发送但结果未确认、不会自动重发”，必须由用户手动重试；
   - **断点 2（事务 B 已提交、同批工具执行一半崩溃）**：新 Worker 或回收器从 Tape 读到已有 `assistant_turn` 但缺失部分 `tool_result`；对已有业务 `AIOperation`/`AITaskDraft` 的 `tool_call_id` 直接反查回执，不重复提交；只读工具可安全跳过待用户重试或由恢复流程补齐；
   - **断点 3（业务已提交、回执尚未写入 Tape 时崩溃）**：恢复时凭 `(run_id, tool_call_id)` 反查 `AIOperation` 确认已落库并保留结果卡片，绝不重复写入业务表。

### 4.2 无状态单步 Provider (`SingleTurnModelProvider`) 与传输层收口

1. **统一单步抽象**：将循环从 `openai_chat.py`（994 行）与 `openai_responses.py`（718 行）彻底抽离，Provider 只执行恰好 1 次上游推理并产出标准化流事件（`reasoning_delta`、`text_delta`、`tool_call_preview`、`turn_completed`）。
2. **`DashScopeChatProvider` 传输层收口**：移除 `dashscope_chat.py#L69-L82` 中绕过传输安全层的裸 `openai.OpenAI(...)`，统一经 `family_model_settings/transport.py` 的 `ProviderTransport` 发送请求，补齐 DNS/IP Pinning、取消中断与响应大小上限保护。
3. **`ModelCapabilities` 声明**：
   ```python
   @dataclass(frozen=True, slots=True)
   class ModelCapabilities:
       protocol: Literal[
           "openai_chat",
           "openai_responses",
           "dashscope_chat",
           "anthropic_messages",   # 预留一等接入
           "gemini_native",        # 预留一等接入
       ]
       supports_vision: bool
       supports_prompt_cache: bool
       supports_temperature: bool           # 推理模型如 o3/GPT-5 默认 False
       supports_strict_tools: bool          # 支持语法级约束解码时开启 Strict Tool Calling
       reasoning_mode: Literal[
           "none",
           "openai_reasoning_effort",       # Responses reasoning.effort + reasoning output items
           "chat_reasoning_content",        # DeepSeek / Qwen3 thinking reasoning_content
           "anthropic_thinking",            # extended / interleaved thinking blocks
           "gemini_thought_signature",      # Gemini thought parts + signatures
       ]
       max_context_tokens: int
       max_output_tokens: int
   ```
4. **Interleaved Thinking 适配**：开启推理模式时不发 `temperature=0`；厂商要求回传的 `reasoning_items` 由适配器原样存入 `ai_run_tape_entries.content_json["reasoningItems"]`，同 Run 同协议后续步按规范回传；跨协议降级或跨会话读取时自动剥离私有加密推理块。

### 4.3 Fast / Strong 模型分级路由（控制首波变更半径）

- **Wave 1（后端最小改动）**：仅在 `family_model_settings/resolver.py` 与 `FamilyChatProviderFactory` 后端支持可选 `llm:fast` variant（未配置时自动回落 `llm:primary`，零 DB 迁移与零配置破坏），优先路由做菜页 `recipe_cook_page` 与后续跨轮对话摘要；
- **Wave 3（前端完善）**：待主引擎稳定后，再在前端模型设置页补齐 `llm:fast` 可视化配置与能力探活，避免把 1.3 万行 `family_model_settings` 拖慢 Wave 1。

### 4.4 `AIRunWorkerPool` 与真异步 `ConversationEventBroker`（零连接等待）

1. **有界后台 Worker Pool（匹配轻量部署 20 DB 连接池）**：
   - `deploy/docker-compose.lite.yml` 默认 `DB_POOL_SIZE=8, DB_MAX_OVERFLOW=12`（每进程总计 20 连接，还要给普通 API、审批与租约心跳留余量）；
   - `AIRunWorkerPool` 取代 `runner.py#L1689` 无上限裸线程：默认 `AI_WORKER_MAX_CONCURRENCY=6`（lite）/ `12`（standard），接入 FastAPI `lifespan` 优雅排空；网络推理阶段不占 DB 连接。
2. **进程内 `ConversationEventBroker` + 真异步 Live-Tail SSE**：
   - 修正现有 `GET /api/ai/conversations/{conversation_id}/events/stream`（`api/ai.py#L615` 同步 `def` 一次性 replay 即关闭流）的缺口：
   - 新增进程内 **`ConversationEventBroker`**（按 `conversation_id` 维护轻量 `asyncio.Event` / 订阅集合）；`AITimelineService` 每次事务 `commit()` 成功后立即通知 Broker 唤醒监听者；
   - `GET /api/ai/conversations/{conversation_id}/events/stream` 升级为 **`async def` 长连接订阅端点**（保留 `after_sequence` 与 `Last-Event-ID` 语义，先执行 `require_ai_conversation_access` 再读事件）：
     1. 短 Session 补拉一次 `after_sequence` 既有事件并立刻释放连接；
     2. 若目标会话存在活动 Run 且客户端开启 `follow=true`（默认长连接订阅），进入异步等待 Broker 唤醒（**等待期间 0 DB 连接占用**，配 15s SSE 心跳与 1.5s 低频兜底状态检查）；
     3. 收到唤醒后开短 Session 拉取增量事件推送，直到收到 `run.terminal` 或客户端断开；
   - **部署边界说明**：单进程自托管（`culina-lite` 默认 1 worker）下 Broker 零延迟直推；多进程部署时 1.5s 兜底短查询自动保证跨进程可见，后续需要时可将 Broker 接口平滑替换为 Redis Pub/Sub。

---

## 5. 上下文工程、实测工具前缀与媒体卸载协议

### 5.1 三层 Append-Only 原生消息编排

彻底废弃 `payloads.py` 单条巨型 JSON 打包，由 `ContextAssembler` 构造原生多轮消息数组：

```text
┌────────────────────────────────────────────────────────────────────┐
│ Layer 0: 小而稳定的前缀 (跨步尽量保持字节不变)                      │
│  [system]  精简核心规则（消灭 prompts/SKILL/Schema 三处重复）        │
│            + Canonical 排序 Skill Routing Catalog（不含时间与动态态）│
│  [tools]   小而稳定的静态基座工具 + 按 Skill 瘦身后加载（见 5.2）     │
├────────────────────────────────────────────────────────────────────┤
│ Layer 1: 历史与本 Run 原生多轮主体 (Append-Only)                    │
│  [user/assistant] (可选) 跨轮增量对话摘要锚点                        │
│  [user/assistant] 近期原生多轮历史（已完成的旧图片降级为文本摘要）    │
│  [user]           本 Run 用户消息（含本轮图片块）                    │
│  [assistant/tool] 本 Run Tape 活跃步序列：                          │
│                   - assistant(reasoning_items + text + tool_calls)  │
│                   - tool(skill.inject 追加 SKILL.md 指南)           │
│                   - tool(批量读 / Dry-Run 诊断 / 卸载指针)          │
│                   - user(Wave 2: 审批结果 / 补充输入 / Steer 改口)  │
├────────────────────────────────────────────────────────────────────┤
│ Layer 2: 仅附在最新尾部消息的易变动态注记                            │
│  <runtime_context> 家庭本地日期+分钟+餐别、当前 UI subject、         │
│                    活跃 Changeset 摘要与剩余步数提醒                 │
└────────────────────────────────────────────────────────────────────┘
```

### 5.2 工具前缀策略（基于源码实测修正，拒绝拍脑袋全量静态化）

> **源码实测基线**（基于 `main @ 503123b9` 对 `build_workspace_tool_registry()` 紧凑 JSON 测量）：
> - 全部 36 个注册工具总计 **86,271 字符**（含 4 个脚本共 39 个工具约 **24,010 Token**，`o200k_base`）；
> - 其中 24 个 `read` + 3 个 `control` 仅占 **14,048 字符（~3.5k–4.5k Token）**；
> - 9 个 `draft` 工具单独高达 **72,223 字符（~20k Token）**，仅 `meal_plan`/`meal_log`/`shopping`/`food_profile`/`recipe` 五个草稿工具各约 9.5k–10.7k 字符（其中重复的 `intentEvidence` 嵌套结构就占去 ~3.3k 字符 × 9）。

由于家庭对话多为跨小时低频冷启动（常超出厂商 5 分钟–1 小时热缓存窗口），直接全量塞入 24k Token 工具定义不仅冷启动成本高，而且极易在 Qwen/DeepSeek 等模型上引发参数幻觉与工具选错。因此制定**实证驱动的两步策略**：

1. **第一步（`H0` 必做：瘦身 Draft Schema）**：随删除冗余正则与位置垫片，同步将 `intentEvidence` 与公共字段大幅精简，先把 9 个 Draft 工具总字符压减 ≥60%（目标降至 ≤25k 字符 / ~7k Token）。
2. **第二步（默认策略 + A/B 基准实测决定终态）**：
   - 默认采用 **“小而稳定的静态基座前缀（`control` + 高频只读快照/检索工具，约 3–4k Token）+ 按 Skill 增量加载瘦身后的 Draft 工具（保持 `skill.inject` schema 不再随 `maxItems` 变异，已加载工具列表严格按名称 Canonical 排序只增不减）”**；
   - 在 Wave 0 真实模型基准集上，按**冷启动、单 Run 多步热缓存、跨 Skill 切换**三组指标实测对比“按 Skill 延迟加载” vs “瘦身后全量静态化”的单次成功成本与首条有用结果 P95 延迟，以实测数据决定最终默认值。

### 5.3 一级大结果/图片卸载与跨轮对话摘要（务实简化，砍掉二级 Run 内 LLM 摘要）

1. **Run 内一级零 LLM 成本卸载（Tool Result & Image Offloading）**：
   - **大体积只读 `tool_result` 卸载**：早于最近 4 步且 `is_offloadable=True`、`token_estimate > 500` 的旧只读结果，在投影给模型时折叠为紧凑指针：
     ```json
     {"_offloaded": true, "tapeSeq": 12, "tool": "inventory.read_available_items", "summary": "共返回 38 条可用批次（含 4 项临期）", "hint": "如需完整原数据可调用 workspace.read_tape_entry(seq=12)"}
     ```
     原数据永不删除，保留在 `ai_run_tape_entries` 中可随时按 `seq` 读回；采用批次水位触发（避免每步微改前缀破坏热缓存）。
   - **历史多模态 `image` 块按步卸载**：Culina 是强照片驱动应用（小票、冰箱、餐食照），单图占 1k–2k Vision Tokens 且部分推理模型不支持长多轮带图。本轮视觉提取/识别完成后的后续 Step 以及跨轮历史消息中，原始二进制图片块自动降级为 `{"type": "image_ref", "mediaId": "...", "extractedSummary": "..."}`，不再每步重复发送原图字节。
   - **不做 Run 内二级 LLM 摘要**：家庭任务单 Run 若超过 25 步应优先用批量工具收敛，不额外在 Run 内调模型写二级 `compaction_anchor`（延后至 Wave 3 按实测需求评估）。
2. **跨轮长对话增量摘要（替代 `limit=12` 硬截断）**：
   - 加载会话时保留最近 8–10 轮原生消息 + 全部未完结草稿/审批/Changeset 消息；更早消息在 Run 结束后由后台轻量任务（走 `llm:fast`）增量合并到 `AIConversation.compacted_summary_json`（严格按会话可见受众隔离，严禁混入私有记忆）。

---

## 6. 大面积工具调用引擎与受控并发预算

### 6.1 进程共享有界只读并发池（严守 20 DB 连接池红线）

- **问题根治**：轻量部署默认 `DB_POOL_SIZE=8, DB_MAX_OVERFLOW=12`（总共 20 连接）；且 Culina 本地 MySQL 只读查询通常仅 5–30ms，大头耗时在于 LLM 往返 RTT。
- **调度设计**：
  - 所有工具显式声明 `concurrency_mode: "parallel_safe" | "serial_stateful"`；
  - 放弃“每 Run 独立 6 并发池”，改为**进程级全局共享只读工具信号量**（默认 `AI_READ_TOOL_GLOBAL_MAX_CONCURRENCY=4`，单 Run 最多占 `3`，始终占用 `< 50% DB_POOL_SIZE`；为普通 API、审批与租约心跳留足连接余量）；
  - 每个并行只读工具领取独立短生命周期只读 DB Session，查完立刻归还连接池，结果严格按模型原始 `tool_call_id` 顺序落盘 Tape；
  - 检测为内存 SQLite `StaticPool`（单测环境）时自动退化为串行执行；
  - 性能提速优先依靠 **6.3 节高内聚批量/复合只读工具**（单 Session 一次 SQL 查齐，省去多次 LLM 往返与连接开销）。

### 6.2 预算放开与无进展防死循环（精确勘误后）

- **事实勘误**：现有 `signatures.py` 的 `tool_signature(name, canonical_args)` 已包含规范化参数，换菜谱 ID 查不同对象本来就不受 `max_same_read_calls=2` 限制。
- **真正要解开的束缚**：
  1. 将 `main_workspace` 的步数上限从 `max_rounds=12`（实际 11 轮）放开至 **`soft_step_limit=24` / `hard_step_limit=40`**（`recipe_cook_page` 保持 `soft=6 / hard=8`）；
  2. 将工具调用总量上限从 `skill.yaml` 过紧的 10–28 次提升至 **`max_total_tool_calls_per_run=100`**，`max_business_skills_per_run` 从 4 提升至 **8**（允许跨全家庭业务域长程协作）；
  3. 保留既有“精确签名重复读拦截（同工具 + 同规范化参数 ≥2 次连调或总计 ≥3 次）”，补充**无进展滑动窗口检测**（连续 6 步全部工具报错或未产生新信息/未推进计划与 Changeset 时，注入纠偏提示要求换策略或向用户追问）。

### 6.3 高内聚批量与复合读工具

在保留既有细粒度读工具兼容的前提下，新增 5 个高吞吐只读工具：

1. **`kitchen.read_planning_snapshot`**（基座直通读工具；`M2-02`/`M2-05` 合入后无缝接入统一库存与软归档过滤，且严格遵守受众隔离）：1 次调用返回家庭偏好与忌口（及受众允许的软事实记忆）、可用/临期/低库存摘要、近 7 天餐食、未来 3 天已排计划与待买清单摘要；把“今晚吃什么”从 5–7 轮压缩至 **≤2 轮**。
2. **`recipe.batch_preview_cook(recipe_ids: list[str], servings_map?: dict)`**：单 Session 批量计算最多 20 道候选菜谱的库存匹配、精确缺料与临期消耗优先分。
3. **`ingredient.batch_resolve(names: list[str])`** & **`food.batch_resolve(names: list[str])`**：1 次批量解析最多 30 个小票/菜谱名称的候选匹配与缺失项。
4. **`workspace.read_tape_entry(seq: int)`**：配合 5.3 节一级大结果卸载，按需回读原始工具输出。

### 6.4 可核实进度展示、任务板与运行中改口（Wave 2）

1. **可核实进度优先（`plan.update` + 工具事实进度）**：
   - 工作台主交互区优先展示**可由工具结果核实的确定性进度**（例如「已读取家庭库存与临期 12 项」「已核对 5 道菜谱，发现 3 项缺料」「已暂存 5 天晚餐计划与 3 项待买」）；
   - `plan.update` 用于 4 步以上复杂长任务呈现结构化阶段清单，原位更新 `part_id = f"plan:{run_id}"`；
   - `reasoning_summary` 作为可选折叠/调试能力展示，不以未核实的模型独白替代事实进度。
2. **运行中改口（Steering，Wave 2 与组合方案单联动）**：
   - 新增 `POST /api/ai/runs/{run_id}/steer`（校验会话权限、Run 为 `running`、幂等键 `client_message_id`），支持在长程排期中途追加指令（如“把周三改成两人份”）；
   - Engine 在下一步 `StepPrepare` 原子消费并写入 Tape，模型调用 `changeset.update_item` 原位调整暂存项并重新计算缺料，无需取消重来。

### 6.5 Schema 单一真相源（Pydantic v2 + Strict Mode）

在 `backend/app/services/ai_contracts/drafts/` 为每个草稿与工具建立唯一 Pydantic v2 Model：
- 自动导出严格 `additionalProperties: false` 的 JSON Schema，并在支持约束解码的模型上配合 `ModelCapabilities.supports_strict_tools` 开启 Strict Mode；
- 服务端归一化、Dry-Run 校验、审批默认值与免确认白名单字段全部从同一模型派生，在 Wave 2 分域逐步淘汰 `ai/tools/schemas.py`（1,293 行）与 `draft_validation.py`（1,867 行）的重复定义。

---

## 7. 免确认安全防线与渐进式 Staging Changeset

### 7.1 免确认写入门禁重构：瘦身但绝不放松“动作/对象/关键值”取证与否定防线

> **安全红线**：用户说「别买牛奶」「不要给番茄炒蛋打 5 分」「买牛奶，但别买鸡蛋」时，模型完全可能选对实体 ID、返回正确 `row_version` 且自称 `intentClarity="explicit_complete"` 却把动作理解反。因此**绝不能仅靠模型声明 `intentClarity` + 实体溯源就放行直写**！

重构方案（兼顾“砍掉千行脆弱中文解析税”与“零否定误直写”）：
1. **逐动作服务端可验证证据**：保留 5 动作白名单（`food.set_favorite`、`meal_log.rate_food`、`shopping_list.safe_write`、`meal_log.simple_create`、`meal_plan.simple_create`），对每个动作仍由服务端独立验证三要素：**正向明确动作方向（且无否定/取消/疑问/混合范围歧义）+ 受信目标实体 ID 与版本 + 关键值（数量/评分/日期/餐别）**；证据不足一律降级为待审草稿。
2. **精准减重**：砍掉 `intent_evidence.py` 中高维护税且误拦口语的复杂中文数词/量词/精确 DB 名称邻接解析与 `draft_capture.py` 的 70 行位置垫片；精简 Tool Schema 中的 `intentEvidence` 载荷体积（不再在 9 个 Draft 工具里各复制 3.3KB 冗余定义）。
3. **开发测试期对比门槛（不进生产双跑开关）**：
   - 在 `PR-H1-01` 开发分支测试中完成新旧取证逻辑对照；
   - 必须 100% 通过现有 `test_ai_intent_evidence.py` 的否定、询问、取消、混合方向与多对象组合测试集，逐一复核并固化每一条「旧规则要求确认、新规则允许直写」的差异用例；
   - **合并进 `main` 时直接单轨删除旧代码**，绝不往生产代码保留旁路对比开关。
4. **冲突优雅降级**：免确认提交遇 `row_version` 冲突或校验失败时，自动降级为可编辑人工审批单（携带 `currentValue` 与 `recoveryHint`），不再直接把草稿标死失败。

### 7.2 渐进式 Staging Changeset（暂存变更篮 + 前后端锁步直切）

#### 两阶段渐进开放范围

1. **Wave 2 第一版（聚焦最高价值无跨建档依赖组合）**：
   - 限定组合类型 `bundle_kind = "plan_and_shopping"`——先彻底跑通**「多日餐食计划（`meal_plan`）+ 对应缺料待买清单（`shopping_list`）」**一次总审闭环（覆盖“排五天晚餐 → 途中把周三改两人份 → 重算缺料 → 手机上核对一次后提交”）；
   - 在此组合上验证完所有边界：手机断线重连、重复点击幂等、冲突回滚保留编辑态。
2. **Wave 2 扩展版（推广至通用 `$ref` DAG）**：
   - 第一版稳定后，再开放跨实体临时引用 `$ref`（如批量新食材 `$ref:ing_1` → 菜谱 `$ref:recipe_1` → 计划/库存/购物）与拓扑排序提交。

#### 端到端防坑机制（TOCTOU、冲突保留与前后端锁步）

```mermaid
flowchart LR
    STAGE["模型连续调用 Draft 工具暂存 -> 实时 Dry-Run 返回诊断 (不中断循环)"]
    NEW["封装唯一组合 AIApprovalRequest(changeset_id, changeset_version)"]
    USER["用户勾选/微调后点击「确认执行」"]
    LOCK["按 §3.6 全局锁序加锁: Lease -> Run -> Conv -> Changeset -> Approval -> Drafts -> Membership"]
    RECHECK["锁下对用户编辑项重跑 Dry-Run + 复核各目标 row_version 与依赖"]
    TX["单一外层事务按序调用 M1 Domain Write Service 落库 + 记录 AIOperation"]
    OK["原子提交 -> 原位替换为组合 operation_result 卡 + 精确 cache_scopes"]
    FAIL["任一项冲突/校验失败 -> 整包事务回滚 -> 返回精确冲突项 currentValue/recoveryHint 并保留前端勾选与编辑值"]

    STAGE --> NEW --> USER --> LOCK --> RECHECK --> TX
    TX -->|"全部成功"| OK
    TX -->|"任一失败"| FAIL
```

- **前后端锁步直切（不养两套并行降级路径）**：因系统未正式上线，`PR-H2-02` 前后端同 PR/同波次同步交付 `changeset_bundle.v1`。既有 `X-Culina-AI-Draft-Contracts` 仅做 fail-closed 契约版本校验（若开发/本地 PWA 缓存陈旧，像 `RECIPE_COOK_V2` 一样直接提示刷新更新，后端不维护两套并行组合编排逻辑）。
- **防御 TOCTOU 与冲突保留编辑态**：Dry-Run 与用户点击确认之间可能间隔数分钟（其他家人可能改了目标，或用户改了某项数值/取消勾选某前置项）。提交前在锁下对修改项重跑快速 Dry-Run 并复核全部 `row_version` 与依赖完整性；若发生冲突，整包事务干净回滚，返回结构化冲突详情，**前端保留用户的勾选状态与全部编辑值**，高亮冲突项并提供「取消勾选冲突项」或「应用最新状态后重试」。
- **幂等与撤销**：组合审批以 `approval_id + changeset_id + changeset_version` 做幂等键，重复点击只产生一组操作；每个成功子草稿保留独立 `AIOperation`，纯可逆项组成的 `plan_and_shopping` 方案单支持整包逆序或按项 1 小时撤销（与 `M2-04` 统一撤销窗对齐）。

---

## 8. 家庭记忆体系（Wave 3：受众严格隔离 + 与 `M2-05` 清晰划界）

### 8.1 硬约束 vs 软事实的唯一真相源划界

为彻底避免与 `M2-05` 成员/家庭结构化忌口产生双真相源分裂（例如首页推荐读业务表、AI 读自由文本导致推荐结果互相打架）：

| 知识类型 | 唯一真相源 | AI 读写规则 |
| :--- | :--- | :--- |
| 家庭/成员过敏、长期忌口与核心偏好 | `Family` / `Membership` 结构化业务表（`M2-05`），经 `family.read_context` 读取 | 强制优先遵守；对话中出现新过敏/长期忌口时引导用户更新业务档案，**不写入自由文本 `family_memories`** |
| 软事实（厨具条件、做饭时长习惯、口味细微备注、带过期时间的临时约束） | `family_memories` 表（Wave 3，等 `M2-05` 合入后实施） | 严格按会话受众读取；支持 `expires_at` 自动过期 |

### 8.2 按回答可见受众选择记忆（防私有信息跨成员泄漏）

> **核心安全规则**：决定能否注入某条个人记忆的，不是“当前发起提问的人是谁”，而是**“这条回答最终对谁可见”**！

- **公开家庭会话（`AIConversation.visibility == FAMILY`）**：**只允许注入 `scope == 'family'` 的已共享记忆**！严禁读取提问者或其他成员的 `scope == 'member'` 私有记忆；同次 Run 内的规划快照（`kitchen.read_planning_snapshot`）、跨轮会话摘要（`compacted_summary_json`）与任何后台子任务严格沿用同一受众范围。
- **私有个人会话（`AIConversation.visibility == PRIVATE`）**：可读取 `scope == 'family'` 以及会话创建者本人的 `scope == 'member' AND subject_user_id == owner_user_id`。
- **渐进写入策略（先显式、后自动）**：
  - Wave 3 首版仅开放**显式保存与手动管理**（用户说“记住我家没有烤箱只有空气炸锅”时弹出轻量确认或由前端「小灶记住的事」面板手动维护，并由用户明确选择「仅我可见」还是「共享给全家」）；
  - 待显式记忆交互验证稳定、无隐私争议后，再以可关闭开关的形式评估引入后台低频反思提取。

---

## 9. 评测前移、可观测与第三波扩展能力

### 9.1 真实模型评测前移（Wave 0 必做，先建标尺再动刀）

改变原计划“把真实模型评测放到最后 H3”的倒置顺序，**在动手改引擎前先建立客观基线**：
1. **固定 3 个合成家庭端到端高压基准场景（`backend/tests/ai_evals/cases/v2_baseline.jsonl`）**：
   - 基准 A（高频即时查询）：「今晚吃什么」（含临期食材、近期餐食避重、家庭忌口）；
   - 基准 B（极速厨房控制）：做菜页「把红烧肉的计时器暂停并切到下一步」；
   - 基准 C（长程组合操作）：「帮我排下周一到周五的晚餐，途中把周三改成两人份，汇总缺料放进待买清单，核对一次后确认」。
2. **统一量化仪表盘**：记录 `taskSuccessRate`（`pass@1` 与 `pass^3`）、`avgModelRounds`、`firstUsefulResultP95Ms`、`costPerSuccessfulTask`、`cachedTokenRatio`、`manualApprovalCount`；每个波次改造完成后用同一批合成家庭数据复跑对照，杜绝“凭感觉优化”。
3. **CI 确定性门禁持续加固**：保留 48+ 项 `scripted` 确定性门禁，并同步复用现有 `test_ai_intent_evidence.py`（否定/多对象）与 `test_run_recovery.py`（150 项恢复基线）作为迁移门槛。
4. **Trace 减重与 OpenTelemetry GenAI**：`AIRunTracer` 非关键 Span 批量缓冲写入 + 继承 `ExecutionFence` + 后台定时清理过期 Trace/Tape；Wave 2/3 提供可选 OpenTelemetry GenAI Semantic Conventions（`gen_ai.operation.name`、`invoke_agent`、`execute_tool`、`gen_ai.usage.cache_read_input_tokens`）导出适配器与调试抽屉脱敏一键转 Eval Case。

### 9.2 第三波按实测收益触发的增值能力

以下能力保持架构接口预留，待第一、二波验收数据落定后按收益顺序推进：
1. **只读 Subagent 扇出（`agent.delegate_readonly`）**：用同一批多张独立超市小票样本对比“单模型多图/专用无状态提取工具”与“并行只读 Subagent”的识别准确率、耗时与成本，仅当实测显著胜出时启用（启用时严格执行 `depth=1`、只读屏蔽写工具、共享全局只读池上限）。
2. **`llm:fast` 前端配置页与能力测试 UI**：配合 `family_model_settings` 开放可视化配置。
3. **做菜页 Realtime 语音直连**：针对配置了 OpenAI Realtime / DashScope Omni Realtime 的家庭，直接触发 `ui.propose_actions` 压低厨房语音延迟至 `< 800ms`。
4. **轻主动家庭管家**：临期消耗提案卡、傍晚计划缺料待审草稿、周末预排菜单草稿（均零自动正式写入）。
5. **受控只读/草稿级 MCP Server**：采用 2026 主流 **Streamable HTTP** 传输协议，默认关闭，仅暴露 Read + Stage/Draft 工具，绝不绕过家庭鉴权与 Commit Gate。

---

## 10. 未上线直切策略、零残留收口与 M2–M5 协同规则

### 10.1 单轨直切与零残留收口（不做生产灰度，不留双引擎开关）

由于系统尚未正式上线，不引入线上灰度开关、不保留双引擎共存分支、不兼容历史未完结的旧 LangGraph 进行中 Run：

1. **新表与引擎实现（`PR-H1-05`）**：新增 Alembic Migration 创建 `ai_run_tape_entries` 与 `ai_agent_runs` 扩展列（不改旧 migration），完成 `AgentLoopEngine`、`AIRunWorkerPool` 与 `ConversationEventBroker`。
2. **Parity Gate 验收并一步清零（`PR-H1-06`）**：
   - 用**同一组崩溃（含 §4.1 三个步内断点）、审批恢复、人机补充、并发租约与 MySQL 锁竞争用例**验证 `AgentLoopEngine` 全部通过；
   - 通过后在 `PR-H1-06` **一次性直接切换并删净旧壳**：移除 `runner.py`、`checkpoint.py`、`state.py`、旧 `runner_support/`、`afterApproval` 历史残留、`langgraph`/`langchain-core` 依赖，新增 Migration `DROP TABLE ai_graph_writes, ai_graph_checkpoints`，并开启 §2.2 的 3 条永久 CI 防回流守卫；
   - 既有业务数据与历史聊天记录（`ai_conversations`、`ai_messages`、`ai_conversation_events`、`ai_operations`）原表无缝保留；本地开发库如存在旧 `waiting_approval` 测试 Run，直接由升级收口标记为“引擎已升级，请重新发起”。

### 10.2 与 `M2`–`M5` 并行协同的 3 个精确汇合点

- **立即并行（零冲突）**：**Wave 0（真实模型基线）+ Wave 1（减法、Draft Schema 瘦身、单步 Provider、DashScope 收口、原生多轮、批量读、Tape 引擎与彻底删净旧 LangGraph 壳）**与 `M2`/`M4`/`M5` 零表冲突，可同步推进；原 `M3-03b`（拆旧 LangGraph `runner.py`）与 `M3-04` 里的 `checkpoint.py` 优化正式作废。
- **汇合点 1（待 `M2-02` + `M2-03` + `M2-05` 合入后）**：`kitchen.read_planning_snapshot` 接入统一库存批次与 `archived_at IS NULL` 过滤；完成 `food_profile → inventory_analysis` 成品库存 Skill 迁移；启动 Wave 3 的 `family_memories`（与 `M2-05` 结构化忌口严守划界）。
- **汇合点 2（待 `M2-04` 合入后）**：`ChangesetCommitCoordinator` 对接统一 1 小时撤销窗、`RecipeCookLog` 撤销与修复后的 `AIRevertCoordinator` 锁序。
- **汇合点 3（待 `M5-01` AI 工作台单树收口后）**：前后端同波次锁步上线组合方案单（`changeset_approval`）、可核实进度与 `plan_progress`、运行中改口（`steer_message`）。

---

## 11. 收敛后的 3 波次直切小 PR 实施地图（11 个可控小 PR）

严格遵守“单 PR 单域、带强制删除清单、先建基线再直切、不留长期兼容开关”的纪律：

| 波次 | PR 编号 | 核心交付 | 强制删除清单 | 外部依赖 |
| :--- | :--- | :--- | :--- | :--- |
| **Wave 0 · 评测基线前移** | `PR-H0-00` | 搭建 Real-LLM 3 场景合成基准集（今晚吃什么 / 暂停计时器 / 五天晚餐+待买）与量化报告脚本，固化迁移前基线数据 | — | 无（最先做） |
| **Wave 1 · 瘦身、换心脏与彻底清壳（与 M2 零冲突）** | `PR-H1-01` | 瘦身 Draft Schema（9 个 Draft 工具总字符降 ≥60%）+ 免确认门禁单轨切换（保留动作/对象/关键值取证与否定防线，测试期全过 `test_ai_intent_evidence.py` 150 项）+ 冲突降级可编辑审批单 | 删 `intent_evidence.py` 脆弱中文数词/邻接解析分支 + `draft_capture.py` 70 行垫片 | `PR-H0-00` |
| | `PR-H1-02` | 建立 `services/ai_contracts/`，切断 34 处 `ai_operations → ai` 反向循环 + AST 守卫 + 修补 `meal-record`/`food-profile` Skill 裂痕 | 删 34 处反向与延迟 import | 无 |
| | `PR-H1-03` | 无状态单步 `SingleTurnModelProvider` + `ModelCapabilities`（去 `temperature=0`、推理项保存回传、`supports_strict_tools`）+ `DashScopeChatProvider` 统一收口到 `ProviderTransport` + 后端可选 `llm:fast` resolver | 删 `dashscope_chat.py` 旁路裸客户端 + Provider 重复流解析与旧 `api_base`/`openai_client` 兼容参数 | `PR-H1-02` |
| | `PR-H1-04` | `ContextAssembler`（原生多轮消息 + 小而稳定前缀 + 按 Skill 加载并实测对比全量静态化 + 历史图片块按步卸载）+ 批量/复合读工具（`batch_preview_cook`、`batch_resolve`、`kitchen.read_planning_snapshot` 初版） | 删 `payloads.py`、`tool_schemas.py`、Skill v2 旧加载分支与 `to_catalog_record()` 别名 | `PR-H1-03` |
| | `PR-H1-05` | Alembic Migration（`ai_run_tape_entries`、`AIAgentRun.execution_state`/`next_tape_seq`）+ 两阶段步级持久化 `AgentLoopEngine` + 进程共享有界只读并发池（全局上限 4、单 Run 上限 3）+ `AIRunWorkerPool` + `ConversationEventBroker` 异步 Live-Tail SSE + Trace 批量缓冲与定期清理 | 删裸 `Thread(daemon=True)` 与同步一次性 SSE replay 限制 | `PR-H1-04` |
| | `PR-H1-06` | **Parity Gate 验收 & 直接清零旧壳**：用同一组崩溃（3 断点）/审批/重放/MySQL 并发测试验证通过后，单轨切换至 `AgentLoopEngine` 并开启 3 条 CI 防回流守卫 | 净删 `runner.py`、`checkpoint.py`、`state.py`、旧 `runner_support/`、`afterApproval` 13 处残留、`langgraph`/`langchain-core` 依赖 + Migration `DROP TABLE ai_graph_writes, ai_graph_checkpoints` | `PR-H1-05` |
| **Wave 2 · 一次总审与长程闭环** | `PR-H2-01` | Run 内一级大体积 `tool_result` 卸载（`workspace.read_tape_entry`）+ 跨轮对话增量摘要 + 可核实进度与 `plan.update` + `ai_run_steer_messages` 运行中改口队列 | 删 `timeline.py` `limit=12` 硬截断与 `compact_context.py` 冗余分支 | `PR-H1-06` |
| | `PR-H2-02` | **组合总审首版（`plan_and_shopping`，前后端锁步直切）**：`ai_run_changesets` + `ai_approval_requests`/`ai_task_drafts` 扩展 + 锁下二次 Dry-Run + 冲突整包回滚保留编辑态 + 前端方案单/进度/改口 UI | 删单草稿 `raise ApprovalRequired` 硬熔断（组合模式下） | `M2-04` + `M5-01(AI 页)` + `PR-H2-01` |
| | `PR-H2-03` | Pydantic v2 Schema 单一真相源收敛（配合 Strict Mode）+ Changeset 推广至通用 `$ref` DAG + M2 统一库存/归档快照汇合与成品库存 Skill 迁移 + 可选 OTel GenAI 导出 | 裁减 `schemas.py`（1,293 行）与 `draft_validation.py`（1,867 行）手工双写定义 | `M2-05` + `PR-H2-02` |
| **Wave 3 · 按实测收益增值** | `PR-H3-01` | 受众严格隔离的 `family_memories`（仅软事实、先显式保存与共享管理）+ `llm:fast` 前端模型配置页 + 按需启用（做菜 Realtime 直连语音 / 轻主动管家 / Streamable HTTP 只读+草稿 MCP Server / 经实测胜出的只读 Subagent） | — | `M2-05` + `PR-H2-03` |

---

## 12. 验收标准与关键指标红线

除既有回归套件（`npm run backend:test:ai`、`npm run backend:test:ai-evals`、`npm run backend:check:ai-evals`、`test_ai_intent_evidence.py`、`test_run_recovery.py`、`aiWorkspaceContracts.test.ts`）与真实 MySQL 迁移验证外，必须通过以下量化与安全红线：

1. **吞吐、成本、连接池与零残留红线（Wave 1 验收）**：
   - 相对 Wave 0 基线，典型「今晚吃什么」LLM 往返降至 **≤2–3 次**，「排五天晚餐并汇总缺料」总往返与首条有用结果 P95 延迟显著下降；
   - **单 Run 多步循环与热缓存窗口内连续对话**中，支持前缀缓存的厂商（OpenAI / DashScope / DeepSeek / Anthropic）`cached_tokens / input_tokens` 命中率 **≥75%**；
   - 在 `deploy/docker-compose.lite.yml` 轻量 MySQL 配置（`DB_POOL_SIZE=8, DB_MAX_OVERFLOW=12`）下，同时压测并发规划 + 审批提交 + 租约心跳，**零 `QueuePool` 超时**，且空闲 SSE 长连接期间 **0 DB 连接占用**；
   - 开启推理模型（Qwen3 Thinking / DeepSeek-R1 / OpenAI Responses 推理模型）时，多步工具循环不因 `temperature=0` 报错且完整回传厂商要求的推理项；
   - `PR-H1-06` 后 3 条 CI 防回流守卫全绿，库中无 `ai_graph_checkpoints`/`ai_graph_writes` 废表，代码中无 `langgraph`、`AI_HARNESS_ENGINE`、`afterApproval` 与 Skill v2 残留。
2. **崩溃一致性、长程与组合总审红线（Wave 2 验收）**：
   - 在 3 个精确断点强制终止 Worker——(a) 模型刚返回且事务 B 已提交未派发工具、(b) 同批工具完成一半、(c) 业务操作已提交但回执尚未写入 Tape——验证新 Worker / 回收器能识别已完成动作不重做，且 `provider_started=True` 的未知收费请求留待用户决定；
   - 「排五天晚餐 → 途中改口周三两人份 → 重算缺料待买 → 手机断线重连 → 一次核对提交」全链路跑通；重复点击确认只产生一组操作；人为制造版本冲突时整包事务干净回滚且前端保留勾选与编辑值。
3. **安全与隐私红线（全程一票否决）**：
   - 免确认门禁 100% 拦截否定、取消、询问与混合方向指令（「别买牛奶」「买牛奶，但别买鸡蛋」等），无未复核的旧确认→新直写回归；
   - 成员 A 在私有会话保存个人软事实记忆后，在公开家庭会话排菜单，成员 B 打开该公开回答的**文本、卡片与后续摘要**，**零私有记忆泄漏**；
   - `ai_run_tape_entries` 中的内部工具大载荷与推理密文绝不泄露到公开 `AIConversationEvent` 或 `operation_result` 卡片中。
