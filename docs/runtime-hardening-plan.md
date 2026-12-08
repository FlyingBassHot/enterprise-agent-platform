# Agent Runtime 商业化加固方案

> 版本：2026-12-06  
> 目标：参考 OpenCode / Pi 的成熟执行器设计，把当前“单点参数修补”升级为可分类、可压缩、可恢复、可观测、可多用户部署的 Runtime。  
> 关联产品计划：[网页端能力阶段性计划书](../网页端能力阶段性计划书.md)

---

## 1. 目标与边界

### 1.1 要达成的能力

不是一个“什么问题都能回答”的模型，而是一个**复杂任务不会因为一次模型调用失败就随机卡死**的 Agent Harness：

- 长文档、长任务能够跨上下文窗口持续推进
- 复杂任务能够被拆成 Plan / Build / Verify 多个阶段
- 模型输出被截断、空回答、reasoning 耗尽、provider 5xx、context overflow 都有明确恢复动作
- 所有恢复动作有事件、指标、上限，不无限重试
- 多用户、Agent、Conversation、Execution、Artifact、Memory、Workspace 有清晰隔离边界
- 浏览器端和未来客户端共用同一套后端执行语义

### 1.2 不承诺的内容

- 不承诺“任何问题都能解决”
- 不为每个用户创建独立进程/容器
- 不把控制面（Prompt、Tool、Skill、权限）暴露给 Agent
- 不在第一阶段直接替换所有基础设施

---

## 2. 当前基线

### 2.1 已经具备

- Agent / AgentVersion / Conversation / Execution / Message / Artifact / Task 数据模型
- `AgentVersion` 快照固定 Prompt、Tool、Skill、Workflow 版本
- `max_tokens` 已收敛到模型配置，修改模型无需重新发布 Agent
- model-level `reasoning_effort`，high/medium 耗尽后 low 重试一次
- 统一 Context Engine：候选预算、软上限、pinned/mandatory 规则
- 确定性压缩：旧 tool 结果摘要、旧 assistant 正文裁剪、最近消息保护
- LLM 摘要式 compaction：安全切点、结构化摘要、checkpoint 替换、失败回退与降级事件
- 实时 reasoning 流：`model_thinking_delta/completed`、计时、折叠与自动跟随
- Execution 状态机、SSE、断线重连、取消、审批、checkpoint
- 多用户调度：全局/用户/Agent 并发与队列
- 文件 ACL、个人文件空间、Artifact 生成、图片 OCR、CSV/JSON/PDF 图表
- 端到端工具链：Excel → 搜索 → Sandbox → PDF/图表

### 2.2 关键缺口

| 缺口 | 当前表现 |
|---|---|
| LLM 摘要式 compaction | 已有触发、摘要、checkpoint 替换与 `CompactionEntry`；历史 reasoning 重放未做 |
| Length / overflow 自动恢复 | length 不再伪装完成；overflow 预检失败清晰；尚无 compact-and-retry |
| Provider 故障策略 | 5xx/429/timeout 在无输出时最多重试 2 次；无 failover |
| 模型能力标准化 | 目录/resolver/profile 已统一；reasoning field/efforts 已接线，thinking_format 方言仍待补 |
| Plan / Build / Verify 隔离 | 有 plan 工具和 workflow，但没有完整阶段化执行 |
| 推理过程 UI | 已合并；已结束执行的历史面板尚不回放 |
| 多租户隔离 | `tenant_id` 未形成全局查询边界 |
| 生产部署 | SQLite、本地文件、单进程 scheduler/SSE/rate limit |

---

## 3. 目标架构

```mermaid
flowchart TD
    U[User / Browser / Client] --> API[API + Auth]
    API --> POL[Execution Policy]
    POL --> MP[Model Profile / Variants]
    POL --> CTX[Context Lifecycle]
    POL --> STRAT[Execution Strategy]
    POL --> REC[Recovery Policy]
    STRAT --> LOOP[Agent Loop]
    CTX --> LOOP
    LOOP --> MODEL[Model Gateway]
    MODEL --> REC
    REC --> CTX
    LOOP --> TOOL[Tool Runtime]
    TOOL --> ART[Artifact / Workspace]
    LOOP --> EVT[Execution Events / SSE]
    CTX --> SUM[Compaction Store]
    EVT --> OBS[Observability]
```

核心原则：

1. **Policy 是唯一决策点**：不在 graph、provider、frontend 各处散落重试规则。
2. **Context lifecycle 是独立模块**：检索、预算、压缩、摘要、回收。
3. **Execution strategy 可组合**：direct / plan-build / workflow，不把所有问题塞进一个 loop。
4. **所有恢复有上限和事件**：不静默失败，不无限重试。
5. **模型能力是数据**：provider 方言、reasoning field、context/output limits 进入模型目录，而不是写死。

---

## 4. 分阶段计划

### Phase 0：基线与可观测性

**目标：** 在改动执行语义前，建立统一事件和回归基线。

工作：

- 固化 execution event 合约：`model_call_*`、`context_*`、`compaction_*`、`policy_decision`、`model_thinking_*`
- 增加 `failure_kind`、`recovery_attempt`、`model_profile` 事件字段
- 建立复杂任务回归集：
  - 长文档总结
  - 双 HTML Artifact
  - Excel → 搜索 → 分析 → PDF
  - provider 500 / timeout
  - SSE 断线重连
- 记录当前基线指标：成功率、平均 latency、token 成本、失败分类

**验收：**

- 每个失败都有可区分的 `failure_kind`
- 前端可以按事件重建执行状态
- 回归任务有固定入口和预期结果

---

### Phase 1：Model Capability & Budget

**目标：** 把模型参数从散装 `extra` 升级为显式能力描述。

工作：

- 模型目录增加：
  - `context_window`
  - `max_output_tokens`
  - `supports_reasoning`
  - `reasoning_efforts`
  - `reasoning_field`
  - `thinking_format`
  - `reserve_tokens`
- 支持 OpenCode 式 variants：
  - `default`
  - `low`
  - `high`
  - `max`
- 预算公式统一：

```text
input_budget = context_window
             - requested_output
             - reserve_tokens
```

- 接近窗口时限制输出，保留输入空间（参考 Pi 的 15% / 32k 上限）
- 模型配置版本化，避免“模型参数可变但 Agent 声称不可变”的矛盾

**已实现：**

- `ModelCapabilities` 增加 `context_window`、`max_output_tokens`、`supports_reasoning`、`reasoning_efforts`、`reasoning_field`、`thinking_format`、`reserve_tokens`
- `ModelConfigResolver` 与 `ModelProfile` 携带同一组字段，Context Engine / Runtime / SSE 共用
- 统一预算：`context_window - max_output_tokens - max(reserve_tokens, safety_margin)`
- 输出超过窗口时在 profile 层钳制，provider 调用与预算报告使用同一值
- 模型配置创建/更新拒绝 `max_tokens >= context_window`
- 模型管理 UI 可配置上下文窗口、预留、推理能力与档位

**仍待补：**

- 运行时校验请求的 `reasoning_effort` 是否在 `reasoning_efforts` 内
- 模型配置版本化与变更审计（当前仍是单行配置）
- provider 方言按 `reasoning_field` / `thinking_format` 自动适配（目前 OpenAI 兼容 adapter 固定读取 `reasoning_content`）

**验收：**

- 同一模型修改 max_tokens / effort 不需要重新发布 Agent
- 不会出现 `max_tokens >= context_window` 的无效组合
- Context Engine、Runtime、SSE 看到一致的 profile
- 新旧模型配置可追踪版本

---

### Phase 2：Compaction v2（优先）

**目标：** 用 LLM 摘要替代纯截断，让长任务跨窗口继续。

工作：

- 参数：
  ```text
  reserve_tokens = 16384
  keep_recent_tokens = 20000
  ```
- 触发：
  ```text
  contextTokens > contextWindow - reserve_tokens
  ```
- 安全切点：
  - user / assistant / custom message
  - 不允许 tool result 单独切出
- 摘要格式：
  ```text
  Goal
  Constraints & Preferences
  Progress: Done / In Progress / Blocked
  Key Decisions
  Next Steps
  Critical Context
  read-files / modified-files
  ```
- 持久化 `CompactionEntry`：
  - summary
  - first_kept_entry_id
  - tokens_before
  - usage
- 重复压缩从上次 kept boundary 继续
- 摘要请求不计入可见 assistant 正文；usage 单独记录
- 摘要失败回退到现有确定性压缩

**已实现：**

- LLM 摘要 + 安全切点 + checkpoint transcript 替换
- 重复压缩只保留真实 system prompt，旧摘要会被新摘要替换而不是累积
- 摘要 usage 计入本次执行 usage，并写入 `context_compacted` 事件
- 摘要调用失败或未缩小时 emit `context_compaction_degraded`，继续走确定性压缩
- 独立 `compaction_entries` 表：summary、first_kept_entry_id、boundary、tokens、usage
- `GET /executions/{id}/compactions` 受执行读权限保护
- 执行详情页新增“上下文压缩”历史页签
- 前端执行时间线识别降级事件

**仍待补：**

- 从任意历史 boundary 继续压缩，而不是只依赖当前 checkpoint
- 已结束执行重新打开时从历史事件重建 reasoning 面板
- compaction 摘要的脱敏/保留策略与清理任务

**验收：**

- 长文档任务超过 context window 后仍可继续
- 压缩后保留目标、决策、文件、下一步
- 不会切断 tool call/result
- 原始消息仍可查询
- 摘要成本可观测

---

### Phase 3：Recovery Policy

**目标：** 统一 length / overflow / provider error / empty 的恢复。

失败分类：

| failure_kind | 动作 |
|---|---|
| `length_empty` | low reasoning 或 compact + retry once |
| `length_partial` | 保留已有内容；必要时空格续写 |
| `context_overflow` | compact + retry once |
| `provider_5xx` | 指数退避 + 有限重试 |
| `provider_429` | 退避，不切换用户配额 |
| `provider_timeout` | 重试，必要时 failover |
| `empty_stop` | 修正提示重试一次 |
| `tool_truncated` | 拆分任务 / 缩小 artifact |
| `verification_failed` | 修复一次或返回 incomplete |

工作：

- 引入 `PolicyDecision` 事件
- 恢复上限：
  - length/overflow：每轮最多 1 次
  - provider transient：最多 2 次
  - 不递归触发 compact
- Provider failover 可选：主模型失败后切换备用模型
- 恢复后必须走新的 execution attempt，不复用旧失败上下文
- 失败时返回明确 `stop_reason`，不伪造完成

**已实现：**

- `finish_reason=length` 不执行可能被截断的工具调用；按 OpenCode 语义续接 2 次（`model_output_limit_continuation`），第三次才返回 `output_limit` + incomplete
- 截断的工具参数不会进入 tool 执行；一次恢复提示要求分块写入 + `source_path`
- 输入预算计入 tool schema 与 transient platform context；`hard<=0` / mandatory 超限在调用前 fail clear
- 无输出前的 provider 5xx/429/timeout 最多退避重试 2 次，发 `model_call_failed` / `model_retry`
- provider context overflow 在无输出时做一次确定性丢旧 turn + retry（`context_compaction_retry`）
- usage 分离为单次调用与累计；流式无 usage 时按内容估算 prompt/completion
- `reserve=0` 字面生效；profile 为输入保留最低 headroom；创建/更新校验 `max_tokens + reserve < context_window`
- compaction 摘要改为带标记的 user message，不再获得 system 权限
- **仍待补：** LLM-summary overflow retry（当前为确定性裁剪）、provider failover、`thinking_format=think_tags` 方言、thinking token budget 字段

**验收：**

- 模拟 500/429/timeout/length/overflow 全部有确定结果
- 不会无限重试
- 恢复动作可在 UI/日志/审计中看到
- 用户看到的是“可继续”或明确错误，而不是随机空回答

---

### Phase 4：Execution Strategy（Plan / Build / Verify）

**目标：** 复杂任务拆阶段，而不是一个 completion 承担全部。

工作：

- 统一执行策略：
  ```text
  direct     简单问答
  plan_build 复杂构建/文件任务
  workflow   确定性业务流程
  ```
- Plan 阶段：
  - 只读规划
  - 输出步骤、成功标准、目标 Artifact
- Build 阶段：
  - 按步骤调用工具
  - 每个文件/Artifact 独立生成
  - 单步输出预算独立
- Verify 阶段：
  - 检查文件存在、状态 ready、可预览/下载
  - 检查引用、计划和输出一致
- 预算：
  - 每阶段 max iterations
  - 每阶段 token budget
  - 工具调用上限
- 对“两个 HTML 游戏”这类任务，强制拆成两个 `create_artifact`，而不是一份超长正文

**验收：**

- 复杂文件任务由多个小步骤完成
- 单次 completion 长度不再决定任务成败
- 中途失败可恢复到步骤边界
- 每个阶段有独立事件和指标

---

### Phase 5：Reasoning Stream UI

**目标：** 像 DeepSeek 网页端一样展示实时思考过程。

工作（已由 OMP worker 进行中）：

- provider `reasoning_content` → `model_thinking_delta`
- 前端共享 `AgentThinkingPanel`
- 流式追加、计时、自动滚动
- 完成后折叠为“已深度思考（用时 N 秒）”
- 用户手动展开/折叠优先
- 推理与最终回答分离，永不混入正文
- SSE 重连按 seq 去重，持久化事件可回放
- 管理端 5173 + 用户端 5174 一致

**验收：**

- 实时可见 reasoning
- 可折叠/展开
- 不污染最终回答
- 断线重连不重复
- 无 reasoning 时现有 UI 不变

---

### Phase 6：多用户与部署加固

**目标：** 从单机演示走向可运维部署。

工作：

- 数据库：SQLite → PostgreSQL
- 任务：进程内 scheduler → Redis/独立 worker
- 文件：本地目录 → S3/MinIO（保留本地适配器）
- 事件：进程内 broker → Redis Streams / MQ
- 认证：JWT + refresh；可选 SSO/OIDC
- 多租户：将 `tenant_id` 变成查询强制边界
- 反向代理：HTTPS、SSE 长连接、请求大小/超时
- 观测：结构化日志、指标、trace、执行/成本看板
- 备份/恢复：数据库 + 对象存储 + manifest 校验
- 前端：admin/user 双入口；用户端只暴露用户 API

**验收：**

- 多实例部署不会重复执行同一任务
- 用户/租户无法跨边界读取
- 重启不丢执行与审批
- 有容量、错误率、成本、队列指标
- 小团队可浏览器访问；客户端可选，不是必需

---

### Phase 7：商业化验收与回归

复杂任务基准：

1. 长 PDF/Word 总结，跨上下文窗口
2. Excel → 搜索 → 分析 → 图表 → PDF
3. 两个独立 HTML Artifact
4. 工具失败后恢复
5. provider 500/429/timeout
6. SSE 断线重连
7. 多用户隔离与配额
8. 重启后恢复执行

指标：

- 任务成功率
- 恢复成功率
- P50/P95 latency
- 每任务 token/成本
- 空回答率
- 截断率
- 人工审批等待时间

**发布门槛：**

- 关键任务基准全绿
- 无无限重试/无限队列
- 失败可解释
- 数据隔离有自动化测试
- 备份恢复演练通过

---

## 5. 建议的实施顺序

```text
Phase 0 基线与事件
      ↓
Phase 1 模型能力/预算
      ↓
Phase 2 Compaction v2
      ↓
Phase 3 Recovery Policy
      ↓
Phase 4 Plan/Build/Verify
      ↓
Phase 5 Reasoning UI（并行）
      ↓
Phase 6 部署加固
      ↓
Phase 7 商业化验收
```

不建议同时改所有层。每一阶段都必须有：

- 独立接口
- 回归测试
- 可观测事件
- 失败回退

---

## 6. 当前立即可做的下一步

1. 补已结束执行的 reasoning 历史重放与压缩摘要脱敏/清理
2. 把 context overflow 接到 compact-and-retry，补 provider failover
3. 补 Phase 1 剩余项：thinking_format 方言与模型配置版本化
4. 再进入 Plan / Build / Verify

当前不建议继续单独调 `max_tokens`，也不建议把 UI 上的单次失败当作模型能力问题。需要先把执行器的预算、压缩、恢复、阶段化四层补齐。
