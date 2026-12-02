# Culina Agent Harness v2 架构设计规格书

> - **状态**：Draft（待审阅定稿）
> - **日期**：2026-12-02
> - **工作分支 / Worktree**：`feature/ai-harness-v2`（基线 `main @ 503123b9`，已包含 `M0`、`M1` 唯一写内核与 `M4` 阶段四）
> - **范围**：Culina Agent Harness v2 执行引擎（Runtime / Orchestrator / Tool Dispatcher / Changeset / Memory / Worker / Eval & Observability）代际重构，以及与既有 [系统架构全面整改方案](../../plans/2026-11-30-system-architecture-overhaul-plan.md)（`M2`–`M5`）的并行协同与收口边界。

---

## 1. 背景、问题诊断与架构定位

### 1.1 为什么要对执行引擎做代际重构

Culina 现有 AI 子系统（后端生产代码约 6.88 万行、前端约 1.71 万行）在**安全写入护栏、分布式租约与防脑裂（`ExecutionLease`）、SSRF 网络传输固定、有序事件协议（`AIConversationEvent`）和 M1 统一领域写内核**上已经达到极高的生产可靠性。

但智能体执行引擎本身仍停留在 **2024 年代的“短程同步表单向导（Short-Horizon Turn-by-Turn Wizard）”** 形态，导致在真实家庭复杂任务中出现结构性瓶颈——无法像 2025–2026 主流智能体（Claude Code / OpenAI Codex / Manus 范式）那样流畅地进行**大面积并发工具调用**与**长时间自主执行**：

1. **工具循环关在内存里，暂停即失忆**：真正的工具循环活在 `OpenAICompatibleChatProvider.generate_with_tools()` / `OpenAIResponsesChatProvider._generate_with_tools_events()` 的局部变量里；每次审批中断、人机追问或超轮都会丢弃整轮工具轨迹与推理链，恢复时只能靠被大幅截断的 `compact_artifacts` 摘要从头重来。
2. **遇草稿即异常炸断循环（单步单草稿死锁）**：`draft_capture.py` 在生成第一份需确认草稿时直接 `raise ApprovalRequired` 硬中断循环，架构物理上禁止智能体连续筹备关联草稿（如“建 3 个新食材 → 建菜谱 → 排 5 天菜单 → 汇总缺料加购物清单”）后一次交付。
3. **KV-Cache 击穿 + 非原生多轮消息编码**：`payloads.py` 将历史对话、微秒级 `localDateTime` 和当前消息拍扁成单条巨型 JSON `user` 文本；`skill.inject` 在循环中途改写 `request["tools"]` 数组和 `system` 提示词，导致跨轮与轮内 KV-Cache 命中率接近 0%，同时削弱现代大模型在原生多轮消息上的 Agentic RL 推理能力。
4. **不支持推理模型与 Interleaved Thinking，且单一模型一刀切**：硬编码 `temperature=0`，流解析丢弃 `reasoning_content` / Responses `reasoning` 项；缺乏 Fast/Strong 模型分级路由，做菜页“暂停计时器”与“规划一周菜单”共用同一重模型。
5. **串行同步工具调度 + 僵化低预算**：单轮多个工具严格 `for` 循环串行调用且共用非线程安全同步 `Session`；`max_rounds=12`（最后一轮剥夺工具仅剩 11 轮）、全部 9 个 Skill 锁死 `max_same_read_calls=2`、`food_profile`/`meal_log` 上限仅 10 次；细粒度读工具碎片化，一次“今晚吃什么”需要 5–7 轮串行往返。
6. **无长程稳定器与跨会话记忆**：对话历史 `timeline.py` 硬截断 `limit=12`，Run 内部没有任何 Tool Result 卸载与 Compaction；无任务进度板、无只读 Subagent 隔离、无运行中 Steering 插话纠偏；无跨会话家庭记忆层，新开会话即遗忘厨具、习惯与阶段性忌口。
7. **LangGraph 壳“重依赖、轻收益”+ 裸守护线程 + 高防御税**：LangGraph 仅承载 5 节点图与两个 `interrupt()`，却强迫系统维护“业务表 + `AIGraphCheckpoint` 二进制 Blob”双重状态真相，催生 2,098 行 `runner.py`、34 处 `ai_operations → ai` 反向循环依赖，以及 1,267 行脆弱中文正则门禁 `intent_evidence.py`。
8. **评测停留在脚本回放**：CI 门禁仅测 `scripted` 协议回放，缺少真实 LLM 轨迹回归（`pass@1` / `pass^3` + LLM-as-a-Judge）与 OpenTelemetry GenAI 标准化可观测闭环。

### 1.2 核心定位与设计哲学

Culina Agent Harness v2 的目标不是“推倒重写 Culina AI”，而是**保住确定性安全内核，全面升级智能体执行平面**：

- **Kernel（保留不动）**：`services/<domain>_writes.py`（M1 唯一写内核）、`DraftCommitCoordinator`、`AIRevertCoordinator`、`AIRunExecutionLease`（`worker_id + fencing_token`）、`AITimelineService` + `AIConversationEvent`、`family_model_settings/transport.py`（SSRF DNS/IP Pinning）。
- **Execution Plane（代际重构）**：以**持久化 Event Tape（`ai_run_tape_entries`）+ 步级异步 `AgentLoopEngine` + 并发只读 Dispatcher + `Staging Changeset` 暂存变更篮 + 四层认知记忆**，取代 LangGraph 5 节点壳、Provider 内循环与千行正则门禁。

### 1.3 不可突破的 8 条安全与一致性不变量

1. **零写工具暴露**：模型永远只能接触 `read`、`control`、`script`、`stage`/`draft` 工具，绝不暴露正式 `write` 工具。
2. **家庭与会话所有权严格隔离**：所有 Tape 读取、并发工具查询、Subagent 扇出、Changeset 提交、Steer 注入与家庭记忆读写均强制按当前有效 `Membership` 的 `family_id` 与会话可见性校验；私有会话沉淀的记忆不得越权共享。
3. **单一执行所有权（Fencing）**：所有步级落盘、Timeline 写入、Changeset 提交与错误收口均受 `AIRunExecutionLease`（`worker_id + fencing_token`）保护；网络推理前必须先提交前置事务并释放 DB 锁。
4. **可见时间线唯一排序权**：所有用户可见变化（含新增的思考摘要、任务进度板、暂存方案单、Steer 确认）继续严格经 `AITimelineService` 分配 `AIConversationEvent.sequence`，遵守“提交先于推送”。
5. **Commit Gate 与一小时撤销**：所有正式写入仍经服务端 Commit Gate + M1 唯一写内核 + 整数 `row_version` OCC + 幂等键 + 1 小时撤销适配；高风险/跨实体 Changeset 必须等待真实用户批准。
6. **禁止弱恢复与静默吞错**：模型/工具/Dry-Run 失败向模型或用户返回结构化错误码与恢复提示，绝不用后置正则垫片或静默降级掩盖契约缺陷。
7. **无自动重发收费请求**：进程失联回收只投影已持久化 Tape/Draft/Operation 事实，不自动重调 LLM；重调必须由用户显式发起。
8. **做菜页无历史契约保留**：`recipe_cook_page` 继续遵守 `persist_history=false`，不污染主工作台会话历史与记忆公开边界。

### 1.4 明确非目标（Non-Goals）

- 不重写 M1 已收口的业务领域写入内核与认证权限体系。
- 不向模型开放任意 Shell / 文件系统写权限 / 通用代码执行环境（防止绕过家庭数据边界）。
- 不引入 CRDT 多人并发同时编辑同一消息；单会话仍保持至多一个活动 Run（但支持在活动 Run 上追加运行中 Steering 纠偏指令）。
- 不强制要求用户部署 Redis/Temporal/Qdrant 才能运行：单机家庭自托管（MySQL 单库）必须开箱即用，同时通过接口抽象保留未来外置队列与观测后端扩展能力。

---

## 2. 总体架构与单向分层边界

### 2.1 系统分层拓扑

```mermaid
flowchart TD
    subgraph Client["前端与语音客户端 (AiWorkspace / CookingAssistant)"]
        UI["AIConversationEvent 订阅器 (last_seq) + 任务板 / 方案单 UI / Steering 输入"]
    end

    subgraph API["API 接入层 (backend/app/api/ai*.py)"]
        ROUTES["Chat / Stream / Steer / Approval / Changeset / Memory / Revert / Audio"]
    end

    subgraph Harness["AI 执行引擎层 (backend/app/ai/harness/ & runtime/)"]
        WORKER["AIRunWorkerPool (有界异步任务执行器 + Lease 心跳)"]
        ENGINE["AgentLoopEngine (步级持久化状态机, 取代 LangGraph)"]
        CTX["ContextAssembler (静态前缀 + 原生多轮 + Epoch Compaction)"]
        MEMSVC["HouseholdMemoryService (抽取 / 去重 / 召回 / 管理)"]
        MODEL["SingleTurnModelProvider (无状态单步流 + Reasoning + Fast/Strong 路由)"]
        DISP["ConcurrentToolDispatcher (只读并发 + 串行状态 + 智能循环检测)"]
        SUB["ReadonlySubagentRunner (隔离上下文只读扇出, depth=1)"]
    end

    subgraph Contracts["共享零依赖契约层 (backend/app/services/ai_contracts/)"]
        SCHEMA["Pydantic v2 单一真相 Schema + Errors + CacheScopes + Status"]
    end

    subgraph Ops["AI 领域操作与门禁层 (backend/app/services/ai_operations/ & ai_revert/)"]
        STAGE["StagingChangesetService (暂存 + $ref 解析 + 实时 Dry-Run)"]
        POLICY["SlimAutoExecutionGate (5 动作白名单 + 结构化明确性校验)"]
        COMMIT["DraftCommitCoordinator & ChangesetCommitCoordinator"]
        REVERT["AIRevertCoordinator (1h 幂等撤销)"]
        TIMELINE["AITimelineService (唯一可见事件排序)"]
    end

    subgraph Domain["确定性业务内核 (M1 Domain Write Services + Repos + Models)"]
        WRITES["food / ingredient / recipe / shopping / food_plan / meal_log / inventory"]
    end

    UI <--> ROUTES
    ROUTES --> WORKER --> ENGINE
    ENGINE --> CTX
    ENGINE --> MEMSVC
    ENGINE --> MODEL
    ENGINE --> DISP
    DISP --> SUB
    DISP --> STAGE
    STAGE --> POLICY
    STAGE --> COMMIT
    POLICY --> COMMIT
    ENGINE --> TIMELINE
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

- 在 `backend/tests/ai_infra/test_layer_boundaries.py` 新增静态 AST 依赖守卫：
  - 禁止 `app.services.ai_contracts` 导入 `app.ai` 或 `app.services.ai_operations`；
  - 禁止 `app.services.ai_operations`、`app.services.ai_auto_execution`、`app.services.ai_revert` 导入 `app.ai`；
  - 禁止 `app.ai.harness` 直接操作业务表 ORM（所有业务读取走 Tool，写入走 `ai_operations`）。

### 2.3 新旧架构对照与强制删除清单

遵循“每个阶段必须带删除清单，防止系统越改越重”的铁律，以下旧资产将在对应阶段彻底移除：

| 废弃模块 / 资产 | 现有位置 | 替代者 | 清除阶段 |
| :--- | :--- | :--- | :---: |
| 1,267 行中文正则意图取证器 | `services/ai_auto_execution/intent_evidence.py` | 结构化明确性校验 + 来源溯源（~200 行） | H0 |
| 70 行 `intentEvidence` 位置修补垫片 | `ai/workflows/orchestrator/draft_capture.py#L35-L103` | Pydantic 顶层分离契约 | H0 |
| 34 处跨层反向与延迟 import | `services/ai_operations/*.py` | `services/ai_contracts/` + AST 守卫 | H0 |
| Provider 内部 `for _round` 工具循环 | `ai/runtime/openai_chat.py`、`openai_responses.py` | `AgentLoopEngine` + 无状态单步 Provider | H1 |
| 拍扁对话的巨型单条 JSON 拼装 | `ai/workflows/orchestrator/payloads.py` | `ContextAssembler`（原生多轮 + 静态前缀） | H1 |
| 2,098 行 LangGraph Runner 与 28 个胶水文件 | `ai/workflows/runner.py`、`runner_support/` | `ai/harness/`（`AgentLoopEngine` + `AIRunWorkerPool`） | H1-Contract |
| LangGraph Checkpointer 与两张 Blob 表 | `ai/workflows/checkpoint.py`、`ai_graph_checkpoints`、`ai_graph_writes` | `ai_run_tape_entries` + `AIAgentRun.execution_state` | H1-Contract |
| 第三方重量级依赖 | `langgraph`、`langchain-core` | 零外部编排框架依赖 | H1-Contract |
| 重复手工维护的 Tool JSON Schema 与校验 | `ai/tools/schemas.py`（1,293 行）、`draft_validation.py`（1,867 行） | `services/ai_contracts/drafts/` Pydantic v2 单一真相源 | H2 |
| `limit=12` 对话硬截断 | `ai/workflows/timeline.py#L44` | 滑动窗口 + 增量对话 Compaction | H2 |

---

## 3. 数据模型、存储隔离与全局锁序

### 3.1 `ai_conversations` 与 `ai_agent_runs` 扩展字段

1. **`ai_conversations`** 新增：
   - `compacted_summary_json: JSON NULL`：保存跨轮增量对话压缩摘要、覆盖到的 `last_compacted_timeline_position`、估算 Token 数与生成模型；替代 `limit=12` 硬截断。
2. **`ai_agent_runs`** 新增：
   - `harness_version: VARCHAR(24) NOT NULL DEFAULT 'v1_graph'`（灰度期间区分 `'v1_graph'` 与 `'v2_tape'`；Contract 后默认 `'v2_tape'`）；
   - `execution_state: JSON NOT NULL DEFAULT '{}'`：结构化保存当前 Run 的编排态单一真相：
     - `profile_key`、`injected_skill_keys`、`injection_history`
     - `current_step_index`、`next_tape_seq`、`compaction_epoch`、`compaction_watermark_seq`
     - `active_changeset_id`、`pending_approval_id`、`pending_human_input`
     - `plan_state`（结构化任务步骤清单）
     - `budget_usage`（`steps_used`、`tool_calls_used`、`subagent_calls_used`、`prompt_tokens`、`cached_tokens`）
   - `next_tape_seq: BIGINT NOT NULL DEFAULT 0`：与 `ai_run_tape_entries.seq` 配套的单调序号分配器。

### 3.2 新增表：`ai_run_tape_entries`（内部持久化执行磁带）

> **设计原则**：严格与 `ai_conversation_events` 分离。`ai_conversation_events` 只存前端可见的安全投影；`ai_run_tape_entries` 只存模型执行所需的完整内部推理与工具轨迹，绝不直接暴露给普通聊天消息 API。

```text
ai_run_tape_entries
├── id                     VARCHAR(64)   PK
├── family_id              VARCHAR(64)   NOT NULL, FK -> families.id ON DELETE CASCADE
├── run_id                 VARCHAR(64)   NOT NULL, FK -> ai_agent_runs.id ON DELETE CASCADE
├── conversation_id        VARCHAR(64)   NULL,     FK -> ai_conversations.id ON DELETE CASCADE
├── seq                    BIGINT        NOT NULL  # 单个 run 内严格从 1 递增
├── step_index             INTEGER       NOT NULL  # 所属 AgentLoop 步编号（1..N）
├── entry_type             VARCHAR(40)   NOT NULL  # user_input | assistant_turn | tool_call | tool_result
│                                                  # | skill_injection | steer_input | compaction_anchor
│                                                  # | subagent_summary | approval_outcome | human_input_outcome
├── role                   VARCHAR(24)   NOT NULL  # user | assistant | tool | system_note
├── tool_call_id           VARCHAR(128)  NULL      # 关联 provider tool_call_id
├── tool_name              VARCHAR(120)  NULL
├── content_json           JSON          NOT NULL  # 原生消息块：text、reasoning_items、tool_calls、output、error
├── summary_text           VARCHAR(500)  NULL      # 卸载/折叠后的紧凑摘要
├── token_estimate         INTEGER       NOT NULL DEFAULT 0
├── is_offloadable         BOOLEAN       NOT NULL DEFAULT FALSE  # 标记大体积只读 tool_result 是否允许被折叠引用
├── compacted_in_epoch     INTEGER       NULL      # 非空表示已被某次 Epoch Compaction 折叠覆盖
├── created_at             DATETIME(6)   NOT NULL
└── 约束与索引:
    - UNIQUE(run_id, seq)
    - INDEX(family_id, run_id, step_index)
    - INDEX(run_id, compacted_in_epoch, seq)
    - INDEX(conversation_id, created_at)
```

### 3.3 新增表：`ai_run_steer_messages`（运行中纠偏插话队列）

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

### 3.4 暂存变更集：`ai_run_changesets` + 扩展 `ai_task_drafts`

为避免再造一套平行草稿/审批/撤销表，**复用 `AITaskDraft` + `AIApprovalRequest` + `AIOperation` + `AIRevertCoordinator`**，仅新增头表并扩展草稿关联列：

```text
ai_run_changesets
├── id                     VARCHAR(64)   PK
├── family_id              VARCHAR(64)   NOT NULL, FK -> families.id ON DELETE CASCADE
├── conversation_id        VARCHAR(64)   NOT NULL, FK -> ai_conversations.id ON DELETE CASCADE
├── run_id                 VARCHAR(64)   NOT NULL, FK -> ai_agent_runs.id ON DELETE CASCADE
├── message_id             VARCHAR(64)   NULL,     FK -> ai_messages.id ON DELETE SET NULL
├── approval_request_id    VARCHAR(64)   NULL,     FK -> ai_approval_requests.id ON DELETE SET NULL
├── title                  VARCHAR(160)  NOT NULL DEFAULT ''
├── summary                TEXT          NOT NULL DEFAULT ''
├── status                 VARCHAR(32)   NOT NULL DEFAULT 'staging'
│                          # staging | pending_approval | committing | committed | partial_failed | rejected | cancelled | reverted
├── version                INTEGER       NOT NULL DEFAULT 1
├── idempotency_key        VARCHAR(120)  NOT NULL UNIQUE
├── created_at             DATETIME(6)   NOT NULL
├── updated_at             DATETIME(6)   NOT NULL
├── created_by             VARCHAR(64)   NULL
└── 索引: INDEX(family_id, run_id, status), INDEX(family_id, conversation_id, created_at)
```

**`ai_task_drafts` 增量扩展列（全部可空/带安全默认值，100% 兼容存量单草稿）**：
- `changeset_id: VARCHAR(64) NULL, FK -> ai_run_changesets.id ON DELETE SET NULL`
- `changeset_seq: INTEGER NULL`（包内展示与基础顺序）
- `temp_ref_key: VARCHAR(64) NULL`（如 `ing_1`、`recipe_1`，供后续暂存项通过 `$ref:ing_1` 引用）
- `depends_on_refs: JSON NOT NULL DEFAULT '[]'`（声明依赖的 `temp_ref_key` 列表，服务端做 DAG 环检测与拓扑排序）
- `dry_run_status: VARCHAR(24) NULL`（`passed | warning | error`）
- `dry_run_diagnostics: JSON NOT NULL DEFAULT '[]'`（结构化冲突、单位换算、缺料、忌口预警列表）
- `selected_for_commit: BOOLEAN NOT NULL DEFAULT TRUE`（用户总审时可取消勾选非必需项）

> 当用户触发单动作 `draft_then_policy` 免确认或单一独立草稿时，`changeset_id` 为 `NULL`，完全兼容既有单草稿路径与结果卡原位替换协议。

### 3.5 新增表：`family_memories`（长期家庭记忆层）

```text
family_memories
├── id                     VARCHAR(64)   PK
├── family_id              VARCHAR(64)   NOT NULL, FK -> families.id ON DELETE CASCADE
├── scope                  VARCHAR(24)   NOT NULL  # family | member
├── subject_user_id        VARCHAR(64)   NULL,     FK -> users.id ON DELETE CASCADE
├── category               VARCHAR(32)   NOT NULL  # preference | avoidance | appliance | routine | temporary_constraint | recipe_note
├── normalized_key         VARCHAR(120)  NOT NULL  # 语义归一化去重键，如 "appliance:oven"
├── content                VARCHAR(500)  NOT NULL  # 简洁客观的自然语言事实，如 "家里有空气炸锅和电饭煲，没有烤箱"
├── confidence             FLOAT         NOT NULL DEFAULT 0.85
├── source_type            VARCHAR(24)   NOT NULL  # reflection | explicit_user | manual_ui
├── source_conversation_id VARCHAR(64)   NULL,     FK -> ai_conversations.id ON DELETE SET NULL
├── source_visibility      VARCHAR(24)   NULL      # 记录来源会话可见性，防私有泄漏审计
├── status                 VARCHAR(24)   NOT NULL DEFAULT 'active'  # active | superseded | expired | deleted
├── expires_at             DATETIME(6)   NULL      # 阶段性约束（如“本周感冒忌生冷”）自动过期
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

### 3.6 全局锁序红线（防死锁）

所有写事务严格按以下顺序申请行锁，禁止逆序加锁：

```text
1. AIRunExecutionLease (run_id)
2. AIAgentRun          (id)
3. AIConversation      (id)          # AITimelineService 分配 sequence 时锁定
4. AIRunChangeset      (id)
5. AITaskDraft         (按 id 升序)
6. AIApprovalRequest   (id)
7. AIOperation         (id)
8. Membership          (family_id, user_id)
9. 业务领域表          (严格遵循 M1 既有全局锁序)
```

---

## 4. 核心引擎设计：`AgentLoopEngine` 与单步无状态 Provider

### 4.1 步级持久化状态机

```mermaid
stateDiagram-v2
    [*] --> ClaimLease: Worker 领取 Run
    ClaimLease --> StepStart: 绑定 ExecutionFence
    StepStart --> Cancelled: 检测到 Cancel 请求
    StepStart --> ConsumeSteer: 检查 Steer 队列
    ConsumeSteer --> CompactionCheck: 消费纠偏消息写入 Tape
    CompactionCheck --> PreDispatchCommit: 超水位则执行 Epoch Compaction
    PreDispatchCommit --> ModelTurn: 提交事务 + 标 provider_started=True + 释放 DB 锁
    ModelTurn --> PersistAssistant: 流式推可见 Delta; 收集 text / reasoning / tool_calls
    PersistAssistant --> DispatchTools: 有 tool_calls
    PersistAssistant --> AutoPackageCheck: 无 tool_calls
    DispatchTools --> PersistToolResults: 只读并发扇出 + 状态工具串行执行
    PersistToolResults --> WaitingInput: 调用了 human.request_input
    PersistToolResults --> WaitingApproval: 调用了 changeset.submit 或单草稿降级人工
    PersistToolResults --> StepStart: 正常返回工具结果 (含 Dry-Run / 自动执行结果 / Skill 注入)
    AutoPackageCheck --> WaitingApproval: 存在未提交的非空 staging changeset
    AutoPackageCheck --> Completed: 输出终态总结与卡片
    WaitingApproval --> ClaimLease: 用户提交审批决策后唤醒
    WaitingInput --> ClaimLease: 用户补充信息后唤醒
    Completed --> AsyncReflection: 释放租约; 触发异步记忆反思/会话摘要
    Cancelled --> [*]
    AsyncReflection --> [*]
```

**关键事务与边界规则**：
1. **短事务原则**：每个 Step 至多包含 3 个极短数据库事务——(a) 步前准备（消费 Steer / 记录 `provider_started=True`）并立即 `commit`；(b) 模型网络流期间**绝对不持有任何 DB 连接或行锁**（文本增量通过 `TextDeltaCoalescer` 节流短事务写入 `AITimelineService`）；(c) 本步所有 Tool 执行完成后，一次性原子写入本步 `assistant_turn` + `tool_result` Tape 条目、更新 `AIAgentRun.execution_state` 并提交。
2. **故障与崩溃零失忆恢复**：
   - 若进程在 `ModelTurn` 期间失联：`ExecutionLease` 到期后由回收器标 `failed` 并提示“模型请求已发出但结果未确认，请手动重试”，**绝不自动重发计费**；
   - 若用户审批、回复补充输入或显式点击继续：新 Worker 领取租约后，直接从 `ai_run_tape_entries` 加载完整活跃上下文，沿上次 `step_index + 1` 无缝续跑，之前查过的库存/菜谱/推理链全部保留！

### 4.2 Provider 降级为无状态单步流协议 (`SingleTurnModelProvider`)

旧架构中 `openai_chat.py`（994 行）和 `openai_responses.py`（718 行）各自复制了一整套工具循环、重试、预算收尾逻辑。v2 中 Provider 只负责**执行恰好 1 次上游模型推理并产出标准化流事件**：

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

**单步标准化流事件（`ModelStreamEvent`）**：
- `reasoning_delta(text)`：供前端轻量折叠区流式展示（可配置家庭/用户开关），并在完整结束时保留协议原生 `reasoning_items` 写入 Tape；
- `text_delta(text)`：经 `TextDeltaCoalescer` 写入 `AITimelineService` 推送给用户；
- `tool_call_preview(index, id, name)`：提前推送前端工具执行中状态活动条；
- `turn_completed(text, reasoning_items, tool_calls, usage, finish_reason, reported_model, provider_request_id)`。

**Interleaved Thinking 闭环规则**：
- 当模型配置开启推理模式时，禁止发送不兼容的 `temperature=0`；
- `ModelTurn` 产出的 `reasoning_items`（例如 OpenAI Responses 的 encrypted reasoning item、DeepSeek/Qwen3 的 `reasoning_content`、Anthropic 的 thinking block + signature、Gemini 的 thought signature）原样保存在 `ai_run_tape_entries.content_json["reasoningItems"]` 中；
- 同一 Run 后续 Step 回放消息给同一协议模型时，按对应厂商规范原样回传推理块，确保多步工具调用之间保持连续交错思考（Interleaved Thinking）；跨协议降级或跨会话读取时自动剥离厂商私有加密推理块，仅保留可见文本与工具结果。

### 4.3 Fast / Strong 模型分级路由

在 `family_model_settings` 的 `llm` 能力中，在现有 `primary`、`fallback` 之外增加可选变体 **`fast`**（同一 `config_revision_id` 锁定，未配置时自动回落至 `primary`，对现有家庭零配置破坏）：

| 执行场景 / 内部子任务 | 默认模型槽位 | 理由 |
| :--- | :---: | :--- |
| 主工作台复杂规划 / 多步草稿 / 菜谱创作 | `llm:primary` | 需要最强指令遵循与推理能力 |
| 做菜页实时控制（`recipe_cook_page`） | `llm:fast` | 高频短指令（切步骤/计时器/替换食材），延迟敏感 |
| Run 内 / 跨轮 Context Compaction 摘要 | `llm:fast` | 纯信息压缩，成本与速度优先 |
| 会话后异步家庭记忆反思抽取 | `llm:fast` | 后台静默任务，低成本 |
| 只读 Subagent 大批量筛选/图片初提 | 可选 `llm:fast` 或 `llm:primary` | 视觉识别要求 `supports_vision=True`，按能力自动筛选 |

### 4.4 异步有界后台 Worker Pool + 持久化事件流解耦

1. **`AIRunWorkerPool`**：
   - 取代 `runner.py#L1689` 裸 `Thread(daemon=True)`，使用配置化有界并发上限（默认 `AI_WORKER_MAX_CONCURRENCY=16`，自托管 2C4G 可设为 `6–8`）；
   - 通过独立接口 `RunDispatcherBackend` 抽象任务投递，默认实现为进程内有界 `ThreadPoolExecutor`/异步调度器，接入 FastAPI `lifespan` 关闭钩子：停机时通知运行中任务在安全边界暂停/取消并等待有限时间排空；未来可零业务改动替换为 Redis/ARQ 独立 Worker 进程。
2. **连接与执行彻底解耦**：
   - `POST /api/ai/chat/stream`、`POST /api/ai/conversations/{id}/approvals/{aid}/decision/stream` 等接口仅负责：校验权限 → 创建/唤醒 Run 并投递给 `AIRunWorkerPool` → 订阅 `AIConversationEvent(after_sequence=...)` 推送 SSE；
   - 客户端断线、手机息屏、网络抖动完全不影响后台长任务继续执行；重连时通过 `GET /api/ai/conversations/{id}/events/stream?after_sequence=<seq>`（兼容 HTTP `Last-Event-ID` 头）无损补齐期间全部事件。

---

## 5. 上下文工程与 KV-Cache 前缀稳定性协议

### 5.1 三层 Append-Only 消息编排（目标缓存命中率 80%–90%）

彻底废弃 `payloads.py` 中把所有字段打成一条 JSON 字符串的做法，改由 `ContextAssembler` 构造严格前缀稳定的原生消息数组：

```text
┌────────────────────────────────────────────────────────────────────┐
│ Layer 0: 绝对静态前缀 (同 Profile 跨所有会话与所有 Step 字节级一致)   │
│  [system]  精简核心身份与不可变规则 + Canonical 排序 Skill Routing   │
│            Catalog（严禁含时间、已注入技能、动态草稿类型、会话 ID）    │
│  [tools]   Canonical 字典序静态工具定义数组（严禁在 Loop 中途增删）   │
├────────────────────────────────────────────────────────────────────┤
│ Layer 1: 历史与本 Run 稳定主体 (仅 Append-Only，仅在 Epoch 边界重塑)  │
│  [user/assistant] (可选) 跨轮增量对话压缩摘要锚点 + 稳定家庭画像记忆  │
│  [user/assistant] 近期原生多轮历史消息（附紧凑已完成 Artifact 摘要）  │
│  [user]           本 Run 初始用户消息（含多模态图片块）               │
│  [assistant/tool] 本 Run Tape 活跃步序列：                           │
│                   - assistant(reasoning + text + tool_calls)         │
│                   - tool(skill.inject 返回的 SKILL.md 正文与契约)    │
│                   - tool(并发读结果 / Dry-Run 诊断 / Subagent 摘要)  │
│                   - user(运行中 Steer 纠偏指令 / 审批或输入恢复结果)  │
├────────────────────────────────────────────────────────────────────┤
│ Layer 2: 仅附在最新尾部消息的易变动态注记                             │
│  <runtime_context> 家庭本地日期+分钟+餐别、当前 UI 页面 subject、     │
│                    当前活跃 Changeset 摘要与剩余步数提示              │
└────────────────────────────────────────────────────────────────────┘
```

### 5.2 静态 `tools` 前缀与 Skill 权限隔离的完美兼容

- **现状规模**：`main_workspace` 全部合法 `control + read + draft + script` 工具仅 ~36–42 个（约 3.5k–4.5k Token，在 128k–1M 上下文模型下极小）。
- **静态化策略**：
  1. `main_workspace` 在整个 Run 内始终传递**同一份按 `name` 字典序固定排序的精简 Tool Schema 数组**（每个工具的描述控制在 1–2 句，详细业务流程留在 `SKILL.md`）；
  2. `skill.inject` 的 Schema 也不再随剩余槽位动态改写 `maxItems`（移除 `tool_schemas.py` 动态变异）；
  3. 权限隔离由 **`ToolGateway` 在执行层强制执行**：若模型在未调用 `skill.inject` 时直接调用某业务工具，返回明确的确定性错误引导其先注入对应 Skill（或对纯通用只读如 `family.read_context`、`kitchen.read_planning_snapshot`、`workspace.*`、`plan.update` 设为基座直通读工具，减少无意义的第一轮 `skill.inject` 延迟！）；
  4. `skill.inject` 成功后，仅通过 `tool` 返回消息将 `SKILL.md` 指令与精简执行契约**追加到 Tape 尾部**，完全不动 `system` 与 `tools` 前缀！
- **Prompt 瘦身**：删除 `prompts.py`、`SKILL.md` 与 Tool Schema 之间三处重复粘贴的审批与证据规则——Schema 管字段约束、`prompts.py` 管全局统一协议、`SKILL.md` 只管领域特有的决策规则与边界，预计单次注入指令体积削减 35%–45%。
- **未来扩展预留**：当外部 MCP 或工具总数超过 80 个时，在 `ContextAssembler` 中按能力开关自动切换为 Anthropic 原生 `tool_search` / Deferred Loading 或统一元工具网关，仍保持前缀不变。

### 5.3 Run 内 Epoch Compaction（Tool Result Clearing）与跨轮对话压缩

1. **为什么不用“每步微改旧消息”？**如果每跑 1 步就截断一次早期消息，会每步都破坏 KV-Cache！因此采用 **Epoch Compaction（周期性锚点重塑）**：
   - 当本 Run 活跃 Tape 的估算 Token 达到触发水位线 `T_trigger = min(36_000, int(0.55 * max_context_tokens))` 时触发一次 Epoch 递增（`compaction_epoch += 1`）；
   - **第一级（零 LLM 成本，Tool Result Clearing）**：将早于最近 4 步且 `is_offloadable=True`、`token_estimate > 500` 的大体积只读 `tool_result` 折叠为紧凑指针：
     ```json
     {"_offloaded": true, "tapeSeq": 12, "tool": "inventory.read_available_items", "summary": "共返回 38 条可用批次（含 4 项临期）", "hint": "如需完整原数据可调用 workspace.read_tape_entry(seq=12)"}
     ```
     原数据永不删除，保留在 `ai_run_tape_entries` 中可随时按 `seq` 精确读回；
   - **第二级（超水位仍高于 `0.70 * T_trigger` 时，摘要压缩）**：调用 `llm:fast` 将更早的已完成探索步压成一条 `compaction_anchor` 条目（强制保留：原始用户目标、最新 `plan_state`、全部已注入 Skill 键、活跃 `Changeset` 项与 `$ref` 映射、已获批/已拒绝事实、所有未解决约束），并把旧条目打上 `compacted_in_epoch` 标记；此后直到下一个水位线之前，前缀再次保持 100% 静态命中缓存！
2. **跨轮长对话 Compaction（取代 `limit=12` 硬截断）**：
   - 加载会话时，始终保留最新活跃窗口（如最近 8–10 轮消息 + 全部 `pending` 草稿/审批/Changeset 消息）作为原生历史消息；
   - 超出活跃窗口的早期消息在 Run 结束后的后台轻量任务中（走 `llm:fast`）增量合并入 `AIConversation.compacted_summary_json`，确保 50 轮以上的长会话既不爆窗也不丢关键上下文。

---

## 6. 大面积工具调用引擎与长程控制原语

### 6.1 并发只读 Tool Dispatcher

将所有注册工具显式声明 `concurrency_mode`：

| 工具类别 | `concurrency_mode` | 调度方式与 DB 隔离策略 |
| :--- | :--- | :--- |
| 所有 `read` 工具、`dry_run` 预演工具、`script.*` 纯计算脚本 | `parallel_safe` | 同一模型回合内出现 ≥2 个时，在有界并发池（单 Run 最多 `max_parallel_tools=6`）中并行执行；每个工具领取独立的**短生命周期只读 SQLAlchemy Session**，互不共享连接，执行完毕立刻释放连接；结果严格按模型原始 `tool_call_id` 顺序落盘 Tape |
| `skill.inject`、`plan.update`、`stage`/`draft` 工具、`changeset.submit_for_approval`、`human.request_input` | `serial_stateful` | 严格按模型输出顺序在主 Worker 事务上下文串行执行（若同轮混合了多个 `read` + 1 个 `stage`，先并行完成前面的 `read`，再串行执行 `stage`） |
| `agent.delegate_readonly` | `parallel_safe`（受独立子代理配额限制） | 内部按独立任务扇出，最多并发 3 个只读 Subagent |

### 6.2 智能预算与防死循环（取代 `max_rounds=12` & `max_same_read_calls=2`）

废除扼杀正常探索的僵化配额，升级为分层智能护栏：

- **步数预算（Steps = 模型往返次数）**：
  - `main_workspace` 默认：`soft_step_limit = 24`（到达后注入温和提醒，引导收敛或分阶段提交），`hard_step_limit = 40`（硬收尾）；复杂规划任务（如整周排期/大批量小票）可放宽至 `hard_step_limit = 60`；
  - `recipe_cook_page`：`soft_step_limit = 6`、`hard_step_limit = 8`（保持极速响应）。
- **工具调用预算**：
  - 默认 `max_total_tool_calls_per_run = 120`（单步并行调用 6 个只读工具只消耗 1 个 Step）；
  - `max_business_skills_per_run = 8`（允许单次复杂长任务贯通全家庭 8 个业务域，不再在跨 4 个 Skill 时报错）。
- **精准防死循环替代 `max_same_read_calls=2`**：
  - 放开对同一只读工具使用**不同参数**的连续调用（如查 15 道不同菜谱或 10 种不同食材）；
  - 仅拦截**精确重复签名**（完全相同的 `tool_name + canonical_args` 在本 Run 内连续出现 2 次或总计 ≥3 次，直接返回缓存提示或拒绝）；
  - 增加**无进展滑动窗口检测**：若连续 6 步全部工具调用报错或未产生任何新读取信息/未推进 `plan.update`/未更新 `Changeset`，注入纠偏提示要求模型改换策略或向用户追问。

### 6.3 高内聚批量与复合读工具

在保留既有单条细粒度读工具兼容的基础上，新增 5 个高吞吐只读工具以大幅压低 LLM 往返轮次：

1. **`kitchen.read_planning_snapshot`**（基座直通读工具；`M2-02`/`M2-05` 合入后接入统一库存与软归档过滤）：1 次调用返回家庭基础画像、高频 `family_memories`、成员忌口、可用/临期/低库存摘要、近 7 天餐食摘要、未来 3 天已排计划与待买清单摘要；把“今晚吃什么”从 5–7 轮压到 **2 轮**。
2. **`recipe.batch_preview_cook(recipe_ids: list[str], servings_map?: dict)`**：1 次批量计算最多 20 道候选菜谱的库存匹配度、缺料明细与优先消耗临期评分（复用后端确定性算法，避免串行调 20 次 `recipe.preview_cook`）。
3. **`ingredient.batch_resolve(names: list[str])`** & **`food.batch_resolve(names: list[str])`**：面向超市小票、冰箱拍照、多菜谱建档场景，1 次批量返回多达 30 个名称的精确/模糊候选匹配与缺失清单。
4. **`workspace.read_tape_entry(seq: int)`**：配合 Run 内 Tool Result Clearing，允许模型按需回读被卸载的大体积历史工具原始输出。

### 6.4 显式任务进度板（`plan.update`）与运行中纠偏（Steering）

1. **内置控制工具 `plan.update`**：
   - 输入：`goal: str`, `steps: list[{id, title, status: pending|in_progress|completed|blocked|skipped, note?}]`；
   - 写入 `AIAgentRun.execution_state["plan_state"]`，并通过 `AITimelineService.replace()` 原位更新单一 `part_id = f"plan:{run_id}"` 的 `plan_progress` 消息部件；
   - 复杂任务（预计超过 3 步或跨多业务域）由系统指令引导先声明计划并随进度打勾，长任务运行中即使经历 Compaction，`plan_state` 始终置顶保留，防止丢主线。
2. **运行中插话纠偏（Steering）**：
   - 新增接口：`POST /api/ai/runs/{run_id}/steer`（校验家庭、会话访问权限、Run 状态为 `running`；幂等键 `client_message_id`）；
   - 写入 `ai_run_steer_messages(status='queued')`，同时经 `AITimelineService` 记录一条轻量的 `steer_message` 可见事件，前端实时显示“已收到补充，将在当前步骤完成后生效”；
   - `AgentLoopEngine` 在每个 Step 开始前（以及并发工具结束后进入下一步推理前）原子领取所有 `queued` 纠偏消息，标为 `consumed`，按顺序写入 `ai_run_tape_entries(entry_type='steer_input', role='user')`；模型下一步立即吸收纠偏调整方案，无需取消重跑。

### 6.5 只读 Subagent 隔离扇出（`agent.delegate_readonly`）

用于需要**大面积探索但不能污染主上下文**的场景（例如：同时识别 3 张冰箱/超市小票照片、并行评估 20 道候选菜谱营养与忌口、排查全月餐食消费规律）：

- **严格安全边界**：
  - Subagent 仅允许使用父 Run 授权范围内的 `read` 与 `script.*` 工具，**物理屏蔽所有 `stage`/`draft`/`write`/`control` 工具**；
  - **最大嵌套深度 `depth = 1`**（Subagent 不能再启动 Subagent）；
  - 单次扇出最多 3 个并发子任务，每个 Subagent 独立空白内存/轻 Tape、独立步数硬限 `max_steps = 6`、总超时 45 秒，并继承父 Run 的 `family_id`、`config_revision_id`、取消信号与总 Token 预算监控；
  - Subagent 结束时只将精炼的结构化 JSON 结论（≤2KB）写回主 Tape 的 `subagent_summary` 条目，其中间探索过程仅记入 `AIRunTraceSpan` 供调试查看，绝不膨胀主上下文。

### 6.6 Schema 单一真相源（Pydantic v2 Driven）

新增 `backend/app/services/ai_contracts/drafts/`，为每个业务草稿与工具定义单一 Pydantic v2 Model：
- 通过统一导出器生成严格 `additionalProperties: false` 的 Tool JSON Schema 提供给 LLM；
- 服务端归一化、Dry-Run 校验、审批表单默认值与自动执行白名单字段集全部从同一 Pydantic Model 派生；
- 随 H2 分域迁移，逐步删除 `ai/tools/schemas.py`（1,293 行）与 `ai/tools/draft_validation.py`（1,867 行）中的手工同步逻辑。

---

## 7. 核心安全创新：Staging Changeset 与瘦身后的免确认门禁

### 7.1 彻底瘦身免确认门禁（吸收原 `M3-01`）

1. **删除 1,267 行中文正则解析器**：移除 `services/ai_auto_execution/intent_evidence.py` 中的字面正则、中文数词解析与精确数据库名称邻接匹配，及 `draft_capture.py` 的 70 行位置垫片。
2. **保留五重硬服务端护栏**：
   - 严格限定 5 个可逆低风险动作白名单：`food.set_favorite`、`meal_log.rate_food`、`shopping_list.safe_write`、`meal_log.simple_create`、`meal_plan.simple_create`；
   - 结构化明确性校验：通过对应 Pydantic v2 严格校验、模型声明 `intentClarity in {"explicit_complete", "explicit_context_resolved"}` 且 `ambiguityCodes == []`、`defaultedFields == []`；
   - 实体归属溯源：所有引用的实体 ID 必须来自当前家庭本轮真实读工具、当前 UI 上下文或有效 Artifact，并在锁下复核整数 `row_version`；
   - 范围与频次硬限（≤5 项、无删除/扣库存/外部副作用、单 Run 单次免确认门禁 `auto_execution_attempted`）；
   - 必须绑定有效 1 小时 Revert Adapter，提交后在卡片醒目展示「一键撤销」。
3. **冲突优雅降级**：策略免确认提交若遇到 `row_version` 并发冲突或领域校验异常，不再直接标死草稿失败，而是优雅降级为**可编辑人工确认审批单**（附带 `currentValue` 与 `recoveryHint`）。

### 7.2 Staging Changeset（暂存变更篮）：兼顾大面积操作与零误写

#### 运行机制

1. **连续暂存不中断**：
   - 当任务涉及多份草稿、跨实体创建或需人工确认的写操作时，模型调用 Draft/Stage 工具（可选携带 `tempRef` 如 `"ing_1"` 与 `dependsOnRefs`）；
   - 后端自动创建或复用当前 Run 处于 `staging` 状态的 `AIRunChangeset`，将归一化后的 `AITaskDraft` 挂载到该 Changeset（状态为 `staged`），**不再抛出 `ApprovalRequired` 炸断循环**！
2. **实时服务端 Dry-Run 模拟**：
   - 每次暂存立即执行只读 Dry-Run 校验，返回结构化诊断作为普通 `tool_result`：
     - **引用与依赖校验**：检查 `$ref:<alias>` 是否已在本 Changeset 中先定义、DAG 是否存在环；
     - **业务冲突预览**：检查同名食材/食物是否已存在（提示改用现有实体避免重复建档）、同日同餐食计划是否重复、菜谱原料单位是否支持换算、做菜库存是否足够、是否触发家庭/成员忌口；
     - 模型拿到 `warning` / `error` 后可在下一步立刻调工具自修正或用 `changeset.update_item` / `changeset.remove_item` 调整暂存篮！
3. **一次性总审交付**：
   - 模型确认全部暂存项 Dry-Run 通过后，调用 `changeset.submit_for_approval(title, summary)`（或本轮结束时引擎检测到非空 `staging` Changeset 自动封装）；
   - 服务端将 Changeset 状态切为 `pending_approval`，生成唯一复合 `AIApprovalRequest(approval_type="changeset_bundle")`，经 `AITimelineService` 推送一张**「综合执行方案单」**卡片；
   - 用户可展开核对每一项、微调具体数值、取消勾选不需要执行的叶子项（若取消勾选某前置依赖项，前端与服务端联动提示并自动禁用/取消依赖它的下游项），**一次点击「确认执行」**。

#### `ChangesetCommitCoordinator` 提交与撤销语义

```mermaid
flowchart LR
    REQ["用户确认 Changeset (选中项 ID + 局部编辑值)"]
    LOCK["按全局锁序加锁: Lease -> Run -> Changeset -> Drafts -> Membership"]
    TOPO["依赖 DAG 拓扑排序 (食材 -> 食物/菜谱 -> 计划/库存/购物)"]
    TX["单一外层事务 + 逐项解析 $ref -> 真实 entity_id"]
    WRITE["依次委托 M1 Domain Write Service 落库 + 记录各 AIOperation"]
    OK["原子提交 -> 原位替换为组合 operation_result 卡 + 精确 cache_scopes"]
    FAIL["任一选中项冲突/校验失败 -> 整包事务回滚 -> 返回精确失败项 currentValue & recoveryHint 供微调重试"]

    REQ --> LOCK --> TOPO --> TX --> WRITE
    WRITE -->|"全部成功"| OK
    WRITE -->|"任一失败"| FAIL
```

- **全原子提交优先**：选中的 Changeset 项在**单一数据库事务**内按拓扑序依次执行并动态把 `$ref:<alias>` 替换为前序步骤真实生成的数据库 ID。任一项遇版本冲突或领域约束失败时，整包干净回滚，绝不留下“食材建了一半、菜谱没建成”的半截脏数据，并将精确冲突项的 `currentValue` 与 `recoveryHint` 返回前端允许用户微调后再次提交。
- **幂等与撤销合同**：
  - 每个 `AITaskDraft` 仍生成独立的 `AIOperation`（共享 `changeset_id` 关联），保留 `draft_id + version` 幂等键；
  - 若 Changeset 全部子操作均具备已注册 1 小时 Revert Adapter 且无跨项外部副作用，支持一键整包逆拓扑序撤销（或对独立无下游依赖项单项撤销）；含做菜/删除/媒体生成的 Changeset 在方案单上明确标注不可一键整包撤销项并遵循领域修正流程（待 `M2-04` 补齐 `RecipeCookLog` 撤销后联动放开）。
- **单草稿零回归**：如果整个 Run 只产生 1 份普通草稿且未开启多步暂存，系统自动兼容既有单草稿 `AIApprovalRequest` 与卡片呈现，老测试和日常单步场景零负担。

---

## 8. 四层认知记忆体系——家庭长期记忆（Household Memory）

### 8.1 记忆分层映射

| 认知层级 | Culina 实现载体 | 作用域 | 更新方式 |
| :--- | :--- | :--- | :--- |
| **Working Memory（工作记忆）** | `ai_run_tape_entries` 活跃步 + `plan_state` + 活跃 `Changeset` | 单 Run | 步级实时写入 + Epoch Compaction 折叠 |
| **Episodic Memory（情景记忆）** | `AIConversation.compacted_summary_json` + 结构化业务记录（`MealLog` / `RecipeCookLog`） | 跨轮 / 跨会话 | Run 结束后台增量压缩 + 业务事实实时落库 |
| **Semantic Memory（语义记忆）** | **`family_memories` 表** + `Family` 档案/成员忌口 | 家庭级 / 成员级长期 | 会话结束异步反思抽取 + 显式用户指令 + 前端手动维护 |
| **Procedural Memory（程序记忆）** | `backend/app/ai/skills/catalog/*/SKILL.md` & `skill.yaml` | 全局系统级 | 版本化代码仓库 + 评测门禁 |

### 8.2 记忆沉淀、冲突消解与隐私边界

1. **异步反思抽取（Session Reflection）**：
   - 当主工作台会话的 Run 正常完成且距离上次反思已新增足够对话内容（或会话静默超过 5 分钟）时，后台低优先级任务调用 `llm:fast` 读取本段新增对话与当前已有 `active` 记忆列表，输出严格结构化变更指令：`ADD`、`UPDATE(target_id)`、`EXPIRE(target_id)` 或 `NOOP`；
   - 只抽取稳定有用的饮食/厨房事实（口味偏好、过敏忌口、厨具条件、作息/做饭时长约束、阶段性身体忌口如“本周感冒忌生冷，7 天后过期”、特定菜谱家人口味备注）；**严禁抽取一次性闲聊、隐私敏感信息或医疗诊断结论**。
2. **严格多租户与隐私隔离红线**：
   - 来源为私有会话（`AIConversation.visibility == PRIVATE`）的自动沉淀记忆，**强制写入 `scope='member', subject_user_id=conversation.owner_user_id`**，绝不自动向其他家庭成员暴露；
   - 来源为公开家庭会话（`PUBLIC`）或用户明确在记忆管理页选择「共享给全家」的条目，写入 `scope='family'`；
   - AI 读取家庭记忆时，始终只加载 `scope='family'` 加上 `scope='member' AND subject_user_id == current_user_id` 且 `status='active'`、未过期的条目。
3. **用户完全透明与可控**：
   - 新增 CRUD 接口：`GET/POST/PATCH/DELETE /api/ai/memories`（支持筛选家庭/个人记忆、一键开关「自动记住饮食习惯」）；
   - 当反思任务新增了记忆时，可在下一次进入工作台或设置页以克制提示展示，用户随时可改、可删、可升格为家庭共享。
4. **读取注入策略**：
   - 精选最多 15 条高置信度活跃记忆按固定顺序注入稳定上下文（或随 `kitchen.read_planning_snapshot` 返回），长尾记忆复用 Culina 既有混合检索（MySQL 关键词 + 可选 Qdrant）按需召回。

---

## 9. 交互协议、语音优化、轻主动管家、MCP 与评测飞轮

### 9.1 前端协议兼容与受控 UI 演进

- **零破坏扩展 `AIConversationEvent`**：所有新视觉能力继续通过 `part.appended` / `part.delta` / `part.replaced` 走 `AITimelineService`，在 `AiMessagePartType` 中增量新增 4 种标准类型：
  1. `reasoning_summary`：可折叠的轻量思考过程（默认收起，流式更新，完成后原位折叠）；
  2. `plan_progress`：长任务分步进度清单（原位替换，不产生多条刷屏消息）；
  3. `changeset_approval`：综合执行方案单（展示拓扑分组、每项 Dry-Run 预警标签、勾选开关、局部展开编辑、统一确认/拒绝按钮）；
  4. `steer_message`：运行中用户追加的纠偏指令气泡（标注“已并入当前任务第 N 步”）。
- **与 `M5-01` 联动**：在开发上述新 UI 前，先在 `M5-01` 收口 `AiWorkspace.tsx` 与 `AiMobilePage.tsx` 的双树同时挂载问题；对规则简单的审批项引入受控 **Schema-Driven Catalog Renderer**（借鉴 A2UI 安全组件目录思想），复杂交互（多批次入库、周计划排期）保留定制精品编辑器。

### 9.2 厨房实时语音低延迟优化（Phase 3）

- **近期（H1 即可生效）**：`recipe_cook_page` 默认路由到 `llm:fast` 槽位 + 静态前缀 KV-Cache，立即可将首字延迟压低 40%–50%。
- **中期（H3 选做）**：针对配置了 OpenAI Realtime / DashScope Omni Realtime 的家庭，在 `cooking_voice_stream.py` 增加直连模式，由 Realtime 模型直接通过精简 Function Calling 触发 `ui.propose_actions`（切步骤、启停倒计时），跳过中间 `ASR → Runner → TTS` 级联，目标端到端响应 `< 800ms`。

### 9.3 轻主动家庭管家（Proactive Kitchen Triggers，Phase 3）

在后台低频定时调度器中增加 3 个可关闭、零打扰的主动建议任务（复用 `llm:fast` + 只读快照，**绝不自动正式写入，只生成建议卡或待审草稿推送到首页 Action Center**）：
1. **临期食材消耗提案**：每日固定时段检测次日/近 2 日临期食材或成品，组合现有库存生成 1–2 个可执行菜谱建议卡；
2. **傍晚计划缺料提醒**：傍晚检查当天晚餐计划是否缺料，若缺料自动预置一份待审购物清单草稿；
3. **周末周菜单预排**：每周固定窗口结合家庭记忆、忌口与冰箱库存，生成下周计划草稿等待一键微调确认。

### 9.4 可选受控 MCP Server 暴露（Phase 3）

复用 Culina 既有的 `ToolRegistry`、`family_id` 令牌鉴权与 `StagingChangesetService`，提供可选独立路由/端点 `/api/mcp`（默认关闭，Owner 可开启并签发作用域受限的家庭访问令牌）：
- **只暴露 `read` 工具与 `stage`/`draft` 工具**（如查询冰箱库存、查询今日菜单、往购物清单提交待审草稿）；
- 绝不暴露正式 `write` 能力，外部个人 Agent（如桌面 Claude/ChatGPT、手机快捷指令）提交的变更均落入 Culina 家庭待审队列或低风险可撤销策略门禁。

### 9.5 评测与可观测闭环（EDD + OpenTelemetry GenAI）

1. **三层评测矩阵**：
   - **PR 必过确定性门禁（`scripted`）**：升级 `ScriptedProvider` 适配单步 `SingleTurnModelProvider` 与 `AgentLoopEngine`，保留 48+ 核心用例，新增并发读、Epoch Compaction、Staging Changeset `$ref` 拓扑提交、Steering 注入、崩溃续跑等确定性合约场景。
   - **夜间 / 发版前真实模型轨迹评测（`real_provider`）**：新增 **长程高压基准场景集（`long_horizon.jsonl`）**，重点覆盖：
     - 场景 1：长超市小票（10+ 项混合新旧食材/成品）识别 → 批量匹配 → 暂存补档 + 入库一次总审；
     - 场景 2：结合库存、临期、家庭忌口与厨具记忆，规划 5–7 天菜单 + 批量校验缺料 + 暂存计划与购物清单一次总审；
     - 场景 3：长任务执行中途插入 Steering 纠偏指令，验证模型不丢前置工作并正确调整最终方案单。
   - **统计指标升级**：在 `ai/evals/scoring.py` 新增 `pass@1`、`pass^3`（连续 3 次独立采样全过率，度量长程多步稳定性）、`avgPromptCacheHitRate`、`avgStepsPerTask` 与 **LLM-as-a-Judge** 质量评分（忌口遵守、临期利用、文案克制度）。
2. **Trace-to-Eval 飞轮与 OTel GenAI 标准化**：
   - 修复 `AIRunTracer` 写放大（原 `M3-04`：非关键 Span 批量缓冲写入 + 继承 `ExecutionFence` + 后台定时清理超过保留期的 Trace 与过期 Tape）；
   - 调试抽屉增加「脱敏导出为评测用例」功能，将线上跑偏 Trace 一键沉淀为回归 Case；
   - 提供可选 OpenTelemetry GenAI Semantic Conventions（`gen_ai.operation.name`、`invoke_agent`、`execute_tool`、`gen_ai.usage.input_tokens`、`gen_ai.usage.cache_read_input_tokens`）导出适配器，方便自托管家庭或研发环境对接 Langfuse / Phoenix / Jaeger。

---

## 10. 灰度切换、数据迁移与 M2–M5 协同策略

### 10.1 零破坏灰度切换策略（Expand → Switch → Contract）

1. **Expand（共存与新表上线）**：
   - 新增 Alembic Migration 创建 `ai_run_tape_entries`、`ai_run_steer_messages`、`ai_run_changesets`、`family_memories` 及 `ai_agent_runs`/`ai_conversations`/`ai_task_drafts` 增量列；不修改任何旧 migration，不删旧表。
   - 新增配置 `AI_HARNESS_ENGINE=v1_graph | v2_tape`（开发/灰度阶段默认可切，生产上线前先在测试/金丝雀家庭跑通全部回归）。
2. **Switch（按 Run 锁定引擎版本平滑切流）**：
   - 新建 Run 时在 `AIAgentRun.harness_version` 记录启动时的引擎版本；
   - **存量未结束的 `v1_graph` Run（含 `waiting_approval` / `waiting_input`）继续路由至旧 Runner 收口**，绝不强行跨引擎反序列化旧二进制 checkpoint；
   - 全部新会话与新 Run 切至 `v2_tape`。
3. **Contract（彻底清理旧壳）**：
   - 确认 `v2_tape` 稳定运行且库中无活动 `v1_graph` Run 后，单开纯删除 PR：
     - 删除 `runner.py`、`checkpoint.py`、`runner_support/` 旧 LangGraph 胶水；
     - 从 `pyproject.toml` 移除 `langgraph` 与 `langchain-core`；
     - 新增 Alembic Migration 删除 `ai_graph_checkpoints` 与 `ai_graph_writes` 两张表。

### 10.2 与系统整改计划（`M2`–`M5`）的并行协同规则

- **立即并行（零冲突）**：`H0`（原 M3 减法与断循环）+ `H1`（无状态单步 Provider、KV-Cache 静态前缀、Tape + `AgentLoopEngine`、并发只读、去 LangGraph）+ `H2` 核心骨架（Compaction、Plan、Steering、`Changeset` 通用框架与非库存域、Household Memory）**无需等待 M2/M4/M5**，在 `feature/ai-harness-v2` 轨道直接推进。
- **取消原 M3 重复返工项**：原 `M3-03b`（拆旧 LangGraph `runner.py`）与 `M3-04` 里的 `checkpoint.py` 批量 upsert 优化**正式作废**，由 `H1` 直接替代。
- **三个明确汇合点**：
  1. **汇合点 1（待 `M2-02` + `M2-03` + `M2-05` 合入后）**：落地 `kitchen.read_planning_snapshot` 的统一库存与软归档查询，以及 `food_profile` → `inventory_analysis` 的成品库存 Skill 迁移；
  2. **汇合点 2（待 `M2-04` 合入后）**：将 `ChangesetCommitCoordinator` 对接统一 1 小时撤销窗、`RecipeCookLog` 撤销与修复后的 `AIRevertCoordinator` 锁序；
  3. **汇合点 3（待 `M5-01` AI 工作台单树收口后）**：上线前端 `plan_progress`、`reasoning_summary`、`changeset_approval` 综合方案单与 `steer_message` UI。

---

## 11. 分阶段小 PR 实施地图（14 个可控小 PR）

严格遵守“单 PR 单域 8–20 文件、必须带删除清单、端到端真实家庭闭环验收”的纪律：

| 阶段 | PR 编号 | 核心交付 | 删除清单 | 外部依赖 |
| :--- | :--- | :--- | :--- | :--- |
| **H0 · 减法解耦** | `PR-H0-01` | 瘦身免确认门禁：结构化明确性校验 + 来源溯源 + 冲突降级可编辑审批单 | 删 `intent_evidence.py` 千行正则 + `draft_capture.py` 70 行垫片 | 无（可立即做） |
| | `PR-H0-02` | 建立 `services/ai_contracts/`，切断 34 处 `ai_operations → ai` 反向循环 + AST 守卫 + 修补 `meal-record`/`food-profile` Skill 裂痕 | 删 34 处反向与延迟 import | 无 |
| **H1 · 执行引擎代际升级** | `PR-H1-01` | 无状态单步 `SingleTurnModelProvider` + `ModelCapabilities` + 推理链透传（去 `temperature=0`）+ `family_model_settings` 增加可选 `llm:fast` 槽位 | 删 Provider 内重复流解析胶水 | `PR-H0-02` |
| | `PR-H1-02` | `ContextAssembler`：原生多轮消息 + `System`/`Tools` 静态可缓存前缀 + `skill.inject` 尾部追加 + 精简重复 Prompt + 缓存命中率统计 | 删 `payloads.py` 巨型单条 JSON 打包 + `tool_schemas.py` 动态变异 | `PR-H1-01` |
| | `PR-H1-03` | Alembic Migration（`ai_run_tape_entries`、`ai_run_steer_messages`、`AIAgentRun` 扩展列）+ 步级持久化 `AgentLoopEngine` + `AI_HARNESS_ENGINE` 灰度开关 | — | `PR-H1-02` |
| | `PR-H1-04` | `ConcurrentToolDispatcher`（独立只读短 Session 并发扇出）+ 批量读工具（`batch_preview_cook` / `batch_resolve`）+ 智能循环检测与放开预算上限 | 删僵化 `max_same_read_calls=2` 与 11 轮硬顶 | `PR-H1-03` |
| | `PR-H1-05` | `AIRunWorkerPool`（有界异步 Worker + `lifespan` 优雅排空）+ Trace 批量缓冲写与 14 天清理 + 默认切流 `v2_tape` | 删裸 `Thread(daemon=True)` 启动路径 | `PR-H1-04` |
| | `PR-H1-06` | **Contract 清理**：彻底移除旧 `runner.py`、`checkpoint.py`、`langgraph`/`langchain-core` 依赖与 `ai_graph_checkpoints`/`ai_graph_writes` 表 | 净删 ~3,500+ 行旧编排与 Checkpointer 代码 | `PR-H1-05` 稳定验证后 |
| **H2 · 长程闭环与记忆** | `PR-H2-01` | Epoch Compaction（Tool Result Clearing + `workspace.read_tape_entry`）+ 跨轮对话增量摘要压缩 | 删 `timeline.py` `limit=12` 硬截断 | `PR-H1-05` |
| | `PR-H2-02` | 内置 `plan.update` 任务板 + `POST /api/ai/runs/{id}/steer` 运行中纠偏队列 + `agent.delegate_readonly` 只读 Subagent 扇出 | — | `PR-H2-01` |
| | `PR-H2-03` | `Staging Changeset`（`ai_run_changesets` + `AITaskDraft` 扩展 + 实时 Dry-Run + `$ref` 拓扑排序 + `ChangesetCommitCoordinator` 原子落库）+ Pydantic v2 Schema 单一真相源收敛 | 删单草稿 `raise ApprovalRequired` 硬熔断；逐步裁减 `schemas.py`/`draft_validation.py` | `PR-H1-05`（库存/撤销域在 `M2-04` 后汇合） |
| | `PR-H2-04` | 四层认知记忆：`family_memories` 表 + 异步反思抽取 + 隐私隔离 + CRUD 管理接口与上下文注入 | — | `PR-H1-01` |
| **H3 · 汇合、前端与飞轮** | `PR-H3-01` | M2 汇合（`kitchen.read_planning_snapshot` 统一库存/忌口/归档 + 成品库存 Skill 迁移）+ 前端新部件（`plan_progress`、`reasoning_summary`、`changeset_approval`、`steer_message`） | 同步清旧单步续跑兼容分支 | `M2-05` + `M5-01(AI 页)` + `PR-H2-03` |
| | `PR-H3-02` | Real-LLM 长程基准集（`pass@1`/`pass^3` + LLM-as-a-Judge + Trace 脱敏导出）+ 可选 OTel GenAI 导出 + 按需选做（语音 Realtime 直连 / 轻主动管家 / 只读 MCP Server） | — | `PR-H3-01` |

---

## 12. 验收标准与关键指标红线

每个里程碑收口前，除常规单测（`npm run backend:test:ai`、`npm run backend:test:ai-evals`、`npm run backend:check:ai-evals`、`aiWorkspaceContracts.test.ts`）与真实 MySQL 迁移验证外，必须通过以下端到端架构基准验收：

1. **吞吐与成本红线（H1 验收）**：
   - 连续 5 轮多工具对话中，相同前缀下的 `cached_tokens / input_tokens` 命中率 **≥ 75%**；
   - 单轮模型输出 4 个独立只读工具时，后端真实并发耗时接近 `max(t_i)` 而非 `sum(t_i)`；
   - 典型“今晚吃什么”从 5–7 次 LLM 往返降至 **≤ 3 次**（接入 `kitchen.read_planning_snapshot` 后 **≤ 2 次**）；
   - 开启推理模型（如 Qwen3 Thinking / DeepSeek-R1 / OpenAI Responses 推理模型）时，多步工具循环不因 `temperature=0` 报错且完整回传思考项。
2. **长程与大面积操作红线（H2 验收）**：
   - 单个任务连续执行 **30+ 次工具调用**（含批量匹配、Dry-Run 校验、Epoch Compaction）不触发死锁、不爆上下文、不丢失前置信息；
   - “长超市小票识别入库 + 缺档食材批量新建 + 下周 5 天排期 + 缺料汇总待买”场景下，全程**只弹窗总审 1 次**，勾选确认后在单一原子事务内按 `$ref` 拓扑顺序落库，冲突时整包干净回滚并展示精确恢复提示；
   - 长任务运行中途发送 Steering 纠偏指令，下一步正确吸收变更且不中断既有工作；
   - 后台进程模拟中途断连/重启，未丢失已提交 Step，且绝不自动重发模型请求或重复写入业务数据。
3. **安全与隐私红线（全程一票否决）**：
   - Subagent 尝试调用任意 `stage`/`draft`/`write` 工具或嵌套派发 Subagent，100% 在运行时被拦截；
   - 私有会话反思生成的 `family_memories` 对同家庭其他成员 100% 不可见；
   - `ai_run_tape_entries` 中的内部工具载荷与推理原文绝不泄露到公开 `AIConversationEvent` 或 `operation_result` 卡片中。
