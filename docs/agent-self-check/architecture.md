# 总体架构、Session、数据库与 Headless 输出审查（A / C / D / J）

审查范围：`agent自检.md` 第 1、3、4、10 章（A01–A06、C01–C10、D01–D08、J01–J06）。
审查方式：仅静态阅读源码、迁移、部署与测试文件；未改源码、配置、依赖，未使用真实用户数据。测试文件存在不等于通过，本轮实际执行结果见文末「本轮执行证据」。
环境边界：当前只有线上 API / OpenAI-compatible 与 `mock` provider 证据；本地模型部署、本地 GPU 实测不在本阶段，凡涉及本地模型能力处均按未验证处理。
证据强度标记：**强**＝多文件代码路径闭合；**中**＝单一代码路径或仅测试文件存在；**弱**＝仅配置字段/文档声明，未验证接入。

## 1. 实际组件与数据流（A01）

部署形态：本地单机、客户端/服务器、私有化。生产 compose 为 `backend`（单进程 FastAPI，内含进程内调度与执行 worker）+ `frontend`（管理端，8080）+ `frontend-user`（用户端，8081）。数据库为 SQLite 文件，文件存储为本地目录，均为单机共享卷；`worker_inline=false` 时启动直接报错，没有外置 worker。证据：`docker-compose.yml:1-70`、`backend/app/main.py:37-70`、`backend/app/core/config.py:169-170`、`backend/app/modules/execution/scheduler.py:59-72`。

```mermaid
flowchart LR
  U1[管理端 Vue 8080] -->|JWT + /api/v1| API[FastAPI 单进程]
  U2[用户端 Vue 8081] -->|JWT + SSE| API
  API --> MW[RequestContext / RateLimit / Audit 中间件]
  MW --> R[业务路由: agent/execution/files/knowledge/tool/skill]
  R --> S[Service 层 + RBAC/ACL]
  S --> DB[(SQLite platform.db<br/>业务表)]
  S --> CK[(SQLite LangGraph checkpoint<br/>同一 db 文件, 独立连接)]
  S --> FS[(data/files<br/>上传/产物/工作区)]
  S --> SCH[进程内 ExecutionScheduler<br/>全局8 / 用户2 / Agent可配]
  SCH --> W[Execution worker asyncio Task]
  W --> RT[LangGraph Agent Loop<br/>agent → tools → verify]
  RT --> MG[ModelGateway<br/>mock / openai_compatible]
  RT --> TG[ToolGateway → ToolService<br/>native / HTTP / MCP]
  RT --> SINK[ExecutionEventSink<br/>事件写 DB + 内存 broker]
  SINK --> SSE[SSE /executions/{id}/stream]
  SSE --> U2
  R --> KB[Knowledge: hash embedding + 本地向量扫描]
  R --> MEM[Long-term memory: SQL 表]
  RT -.可选.-> WEB[SearXNG / web_fetch / browser / OCR / sandbox]
```

真实调用链（创建一次运行）：

1. `POST /api/v1/executions` → `execution/router.py:84` → `ExecutionService.create_execution`（`execution/service.py:601`）做权限、Agent 发布快照、工作区、任务、附件、调度准入校验，写 `agent_executions` + 用户 `messages` 行后 commit（`:788-793`）。
2. `_schedule`（`service.py:1130`）把执行交给 `ExecutionScheduler`；`_execute`（`:1356`）打开网关、加载历史、`RuntimeService.run`（`runtime/service.py:207`）。
3. `build_agent_graph`（`runtime/graph.py:253`）执行 `agent_node`（`:276`）→ 模型流式 `message_delta` → `tools_node`（`:713`）→ 再回 `agent`，结束前可进 `verify_node`（`:1197`）；终止条件见 `route_after_agent`（`:1266`）。
4. 结果落库 `_apply_result_locked`（`service.py:1904`）：completed 时补写 assistant 消息（`:1963`），更新 `agent_executions`，发终态事件；完成/失败/取消/不完整分别对应 `execution_completed` / `execution_failed` / `execution_cancelled` / `execution_incomplete`。
5. 事件由 `ExecutionEventSink.emit`（`execution/events.py:90`）先写 `execution_events` 再发布到进程内 broker（`:57`）；SSE 路由 `execution/router.py:157` 从 DB 回放并按序补齐。前端 `useExecutionStream`（`frontend/src/composables/useExecutionStream.ts:29`）用 fetch 读 SSE，因为 `EventSource` 不能带 Authorization。

## 2. 数据关系（D01/D03 支撑）

```mermaid
erDiagram
  users ||--o{ user_roles : "关联"
  roles ||--o{ role_permissions : "关联"
  agents ||--o{ agent_versions : "CASCADE"
  agents ||--o{ agent_file_roots : "CASCADE"
  file_roots ||--o{ agent_file_roots : "CASCADE"
  conversations ||--o{ messages : "CASCADE"
  conversations ||--o{ conversations : "parent SET NULL"
  conversations ||--o{ agent_tasks : "SET NULL"
  agent_tasks ||--o{ task_steps : "CASCADE"
  agent_tasks ||--o{ agent_executions : "SET NULL"
  conversations ||--o{ agent_executions : "SET NULL"
  agent_executions ||--o{ approval_requests : "CASCADE"
  agent_executions ||--o{ execution_events : "无FK(逻辑)"
  agent_executions ||--o{ llm_calls : "无FK(逻辑)"
  agent_executions ||--o{ tool_executions : "无FK, UNIQUE(execution_id, tool_call_id)"
  conversations ||--o{ artifacts : "无FK(逻辑)"
  knowledge_bases ||--o{ documents : "CASCADE"
  documents ||--o{ document_versions : "CASCADE"
  documents ||--o{ document_chunks : "CASCADE"
  document_chunks ||--o{ embedding_records : "CASCADE"
  users ||--o{ user_memories : "逻辑 user_id"
  file_metadata ||--o{ file_metadata : "parent CASCADE"
  file_metadata ||--o{ directory_permissions : "CASCADE"
```

证据：`execution/models.py:27-207`、`tool/models.py:97-120`、`knowledge/models.py:20-120`、`memory/models.py:76-140`、`files/models.py:12-52`、`workspace/models.py:9-36`、`permission/models.py:58-110`、`agent/models.py:12-66`。注意：`messages.execution_id`、`artifacts.conversation_id`、`execution_events.execution_id`、`llm_calls.execution_id`、`tool_executions.execution_id`、`document_chunks.knowledge_base_id`、`user_memories.conversation_id/source_session_id` 都是无外键的字符串引用。

## 3. 多客户端会话同步（C06/C08）

```mermaid
sequenceDiagram
  participant C1 as 客户端A
  participant C2 as 客户端B
  participant API as FastAPI
  participant DB as SQLite
  participant BR as 事件 broker
  C1->>API: POST /executions (conversation X)
  API->>DB: INSERT execution + user message
  API->>BR: 订阅通道(execution_id)
  API-->>C1: 201 execution
  C1->>API: GET /executions/{id}/stream?after=0
  API-->>C1: DB 回放已有事件, 再持续推送
  C2->>API: GET /conversations/X/messages
  API-->>C2: 已持久化历史(不含运行中 token)
  C2->>API: GET /executions?agent_id=... (仅本地有活跃执行或主动刷新时轮询)
  API-->>C2: 返回 running execution
  Note over C2: 空闲客户端不会自动收到他端新运行
  C2->>API: GET /executions/{id}/stream?after=0
  API-->>C2: 从 0 回放 message_delta, 重建草稿
  C1->>API: POST /executions/{id}/cancel
  API->>BR: execution_cancelled
  BR-->>C1: execution_cancelled
  BR-->>C2: execution_cancelled
```

结论：同一 execution 的流式文本、工具事件、终态、取消均可跨客户端收敛；未运行中的草稿、输入框内容、文件面板变更不广播；客户端只有在本地已有活跃执行或主动刷新时才每 5 秒轮询执行列表，空闲客户端不会自动发现他端新建的运行（`frontend-user/src/views/ChatView.vue:369-430`、`:495-527`、`:571-590`、`:1112-1250`），也没有会话级常驻订阅。断线只取消 SSE 订阅，不取消后台执行（`execution/router.py:157-293` 的 generator 仅 `unsubscribe`；取消在 `service.py:872` 独立接口）。

## 4. 逐项结论

### 4.1 总体架构（A）

| 题号 | 状态 | 源码证据（路径:行号/函数） | 实际实现与调用链 | 问题与建议 | 优先级 | 验证与证据强弱 |
|---|---|---|---|---|---|---|
| A01 | 已实现 | `docker-compose.yml:1-70`；`backend/app/main.py:37-70`；`backend/app/modules/execution/scheduler.py:59-72` | 本地单机客户端/服务器：FastAPI 单进程同时承担 API、调度、执行 worker；SQLite + 本地文件系统；两个 Vue 前端；无外置 worker（`worker_inline=false` 启动即 `RuntimeError`，`main.py:39-41`） | 单进程即容量上限；横向扩展需拆 worker、改用 Postgres/Redis；当前 compose 默认把演示数据 seed 进 prod（见 D05） | P2 | 静态强（部署+启动代码闭合） |
| A02 | 部分实现 | `backend/app/modules/runtime/service.py:207`；`backend/app/modules/runtime/graph.py:253`；`backend/app/core/contracts.py:119-137`；反例 `backend/app/modules/execution/artifacts.py:15` | Runtime 只依赖 `ModelGateway`/`ToolGateway`/`ExecutionSink` 协议与 `UserContext`，不 import FastAPI、不写 stdout；Web 适配在 `api/v1` 与 `ExecutionService`。但 Agent 运行没有独立 CLI/headless 入口（`app/cli.py` 仅 Skill 管理），产物服务直接依赖 `UploadFile` | 建议把「执行入口」做成可复用的 application service，并补一个 stdout/JSONL headless 适配器；Runtime 本身已可复用 | P2 | 静态强（import 边界）+ 无 CLI 入口强 |
| A03 | 已实现 | `backend/app/core/contracts.py:180-215`；`backend/app/modules/runtime/service.py:179-206,441-505`；`backend/app/modules/execution/service.py:1130-1244` | Agent 实例 = 发布后的不可变 `AgentSnapshot`（配置/版本），不是进程；每次请求创建 `AgentExecution` 运行时对象，LangGraph `thread_id = execution_id` 隔离检查点。共享：进程、模型 provider 配置、native 工具注册表（只读）、DB、调度器、事件 broker。隔离：快照、消息/状态、`UserContext`、工作区路径、审批记录、tool descriptor | 进程内 `_EXECUTION_LOCKS`（`service.py:77,151-153`）按 execution_id 建立且无删除路径，长期运行会积累（`_TASKS` 在 `:1237` 回收）；建议执行结束回收锁 | P2 | 静态强 |
| A04 | 部分实现 | `backend/pyproject.toml:18-27`；`README.md:70-71`；`roadmap.md:113,218-233` | 唯一可核实的外部参考是 LangGraph（实际使用 `StateGraph`、Checkpointer、`interrupt`/`Command`）。仓库内没有 DSH、Claude Code、OpenCode、OpenAI Agents SDK、Mastra 的源码/版本/commit 或对照记录 | 不应声称模仿这些项目；建议补一张对标表（来源、版本、借鉴点、差异），否则 A04/P09 只能给「无证据」 | P3 | 文档/依赖强，外部对标证据弱（缺失） |
| A05 | 部分实现 | `backend/app/core/contracts.py:119-360`；`backend/app/core/context/engine.py:1-71`；`backend/app/modules/runtime/context.py:278-305,572-690`；`backend/app/modules/workflow/engine.py:315-435` | 有模型/工具/存储/调度/输出协议边界；上下文由 `core.context.ContextEngine` 统一预算，`runtime.context` 负责模板与压缩。重复实现：Workflow 执行器自带 `_chat`/工具调用/研究循环，与 Agent Loop 并行；容量预算同时存在字符预算（`context_char_budget`）和 token 预算两套 | 建议把 workflow 的单节点模型调用收敛到同一 ModelGateway 适配层（已用 gateway，但重试/错误映射重复）；两套预算阈值需说明优先级，否则调参会互相掩盖 | P2 | 静态中强 |
| A06 | 部分实现 | `backend/app/core/config.py:51-92,124-175`；`backend/app/infrastructure/model_gateway/*`；`backend/app/modules/knowledge/embeddings.py` | 离线必需：后端依赖、SQLite、本地文件、hash embedding、mock provider；本地推理经 OpenAI-compatible 端点（vLLM/LiteLLM）接入，但模型权重/推理进程不在仓库内。可选联网：SearXNG（`search_url` 空则禁用）、HTTP 工具（allowlist 空则禁用）、web_fetch、Selenium/Chromium、MCP、GitHub Skill 下载、Docker 沙箱镜像拉取、OCR 语言包 | 没有「断网启动/断网运行」测试证据；Docker 构建与沙箱镜像需要网络；建议补离线交付清单与断网冒烟测试（与 L10 衔接） | P2 | 配置强；离线实测弱（缺失） |

### 4.2 Session、多轮会话与多客户端（C）

| 题号 | 状态 | 源码证据（路径:行号/函数） | 实际实现与调用链 | 问题与建议 | 优先级 | 验证与证据强弱 |
|---|---|---|---|---|---|---|
| C01 | 部分实现 | `backend/app/modules/execution/models.py:27-66,135-181`；`backend/app/core/security.py:49-77`；`backend/app/modules/runtime/service.py:179-206`；`backend/app/modules/tool/models.py:97-120` | 认证会话=无状态 JWT（`sub/iat/exp/type`，无 session id/jti，无 refresh/logout 接口）；Agent 会话=`conversations.id`；消息=`messages.id`（无会话内序号）；Run=`agent_executions.id`；模型调用=`llm_calls.id`；工具调用=`tool_executions.tool_call_id`；事件=`execution_events.seq`；LangGraph 检查点键=`execution_id` | 认证会话不可撤销、无法列出/踢出设备；消息缺 `seq`，排序靠 `created_at + UUID`；建议补 token jti/会话表与消息序号 | P1 | 静态强 |
| C02 | 部分实现 | `backend/app/modules/execution/models.py:50-66`；`backend/app/modules/execution/service.py:1097-1126`；`backend/scripts/backup.py:1-120`；`backend/scripts/restore.py:1-100`；`backend/app/modules/workspace/service.py:259-284` | 历史持久化在 SQLite `messages`，重启后由 `GET /conversations/{id}/messages` 恢复；运行中崩溃/重启由 `recover_stale_executions` 标 failed（可恢复标记），不自动续跑；备份用 SQLite online backup + 文件打包，恢复校验 checksum/路径；删除会话走 `delete_conversation`，消息级联删除 | 无保留期/自动清理/容量回收策略；删除会话后 execution/event/artifact 仍保留（审计目的但无清理入口）；备份仅支持 SQLite；建议补保留策略与备份恢复演练记录 | P2 | 静态强；`tests/test_backup_restore.py::test_restore_roundtrip` 本轮通过（见第 5 节） |
| C03 | 部分实现 | `backend/app/modules/execution/service.py:788-793,1675-1692,1955-1972`；`backend/app/modules/runtime/graph.py:1098-1122`；`backend/app/modules/runtime/service.py:691-725`；`backend/app/modules/execution/repository.py:78-130` | 用户消息在创建 Run 时写入；仅在 completed 时追加一条 assistant 最终消息，`tool_calls` 取「状态中最后一条 assistant」的调用（正常完成时为空）；tool 消息只进 LangGraph 检查点，`tool_executions` 另存调用记录；`_history` 跳过 `role=tool`，消息无序号 | 会话表不是完整轨迹：工具调用/结果、中间 assistant 文本不落 `messages`，检查点损坏或跨库迁移后无法从会话还原；同一秒内消息靠随机 UUID 排序，顺序不稳定。已在代码中确认完成的 assistant 消息通常不带 tool_calls，因此严格 provider 因悬空 tool_calls 拒绝的风险未被证据支持。建议落库 tool 消息（call_id+结果）与 `seq`，或明确「检查点即轨迹」并做备份 | P2 | 静态强（调用链闭合）；严格 provider 拒绝未复现（证据弱） |
| C04 | 部分实现 | `backend/app/infrastructure/model_gateway/openai_compatible.py:118-215,248-257`；`backend/app/modules/runtime/graph.py:436-470,534-600`；`frontend/src/composables/useExecutionStream.ts:74-115` | 文本 delta 按到达顺序 append；工具参数按 `index` 分槽累加字符串后统一 JSON 解析，失败标 `_raw`；前端按 `seq` 去重后把 `message_delta` 拼进草稿；`finish_reason=length` 会发 `model_output_truncated` | 截断且 `finish_reason=length`、参数恰好仍是合法 JSON 的调用仍会进入执行；是否执行取决于 schema 校验，而非专门熔断。建议对 length 一律不执行工具；流式 usage 缺失时按字符估算 completion，计量不准 | P2 | 静态中强；无动态测试 |
| C05 | 已实现 | `backend/app/modules/execution/service.py:1675-1692`；`backend/app/modules/runtime/service.py:230-260`；`backend/app/modules/memory/service.py:1-30,242-268` | 历史只取 `conversation_id` 且 `before_execution_id` 之前的消息，跨 Session 不混用；长期记忆是显式检索 `retrieve_items(user_id, agent_id, query, workspace_id)`，按 agent/user/workspace scope 过滤，并有开关 | 记忆抽取来自会话摘要，需持续观察是否把模型推测写成事实（H11 关注）；本项隔离本身成立 | P3 | 静态强；`tests/test_workspace.py` 作用域用例与 `tests/test_memory_scope_service.py` 本轮 10 passed（见第 5 节） |
| C06 | 部分实现 | `backend/app/modules/execution/router.py:157-293,371-389`；`backend/app/modules/execution/events.py:39-74`；`frontend-user/src/views/ChatView.vue:369-430,495-527,571-590,1112-1250` | 同 execution：SSE 回放+Last-Event-ID，事件序号去重，断线重连；历史用 GET messages；仅本地已有活跃执行或主动刷新时 5s 轮询执行列表并 adopt 运行；取消是全局接口，所有客户端收到 cancelled | 不广播「新会话/新消息/草稿/文件变更」，空客户端不自动发现他端新运行；A 客户端取消会终止 B 客户端正在看的运行且无确认；`message_delta` 回放从 0 开始，长回答会重复传输整段。建议会话级通知通道与取消确认 | P2 | 静态强；SSE 重连测试存在（`tests/test_executions.py:219-287`，本轮通过，见第 5 节）；跨客户端发现无测试 |
| C07 | 未实现 | `backend/app/modules/execution/service.py:601-815,1130-1244`；`backend/app/modules/execution/scheduler.py:59-130,269-306` | 同一会话并发发送 = 两次独立 `create_execution`；调度器只限制 Agent/用户并发，不按 conversation 串行；两次运行各自读 `_history`（只含已完成消息），未提交的对方轮次不可见；完成后各自 append assistant，无版本号/锁/冲突提示 | 会出现并行回答、上下文互相缺失、顺序不确定。建议按 conversation 加运行锁/队列或显式 409，并返回当前 running execution | P1 | 静态强（缺失即证据）；无并发会话测试 |
| C08 | 已实现 | `backend/app/modules/execution/events.py:27-74,193-215`；`backend/app/modules/execution/router.py:157-293`；`frontend/src/composables/useExecutionStream.ts:29-145` | 事件先 commit 再 publish；SSE 先回放 DB 再订阅实时；`Last-Event-ID`/`after` 支持断点；broker 队列满丢事件时按 DB 回放补；终态事件缺失时有 grace window；断线不取消执行 | `ExecutionEvent.seq` 是全局自增主键，不是每 execution 连续序号，`seq > last+1` 的空洞检测几乎每条事件都触发一次 DB 回放（功能正确但多一次查询）；无快照事件，长运行重连成本高 | P2 | 静态强；`test_executions.py:219` 覆盖回放/Last-Event-ID（本轮通过，见第 5 节） |
| C09 | 未实现 | `backend/app/modules/execution/router.py:84-90`；`backend/app/modules/execution/service.py:601-815`；`backend/app/modules/tool/models.py:97-105` | 创建执行无 `Idempotency-Key`/客户端请求 ID；重复提交/刷新会创建第二个 Run 和第二份用户消息；工具副作用幂等只在同一 `(execution_id, tool_call_id)` 内去重，跨 Run 不去重 | 双击/超时重试会导致重复计费、重复工具副作用。建议接收幂等键，在用户+会话+输入哈希上做唯一约束或短窗去重 | P1 | 静态强（无幂等实现） |
| C10 | 部分实现 | `backend/app/core/security.py:49-65`；`backend/app/core/audit_middleware.py:40-90`；`backend/app/modules/agent/service.py:243-270`；`backend/app/modules/permission/models.py:82-110` | 同一账户多设备共用同一 JWT 身份，无 device/session 标识；审计只区分 user_id/IP/User-Agent；独立账户与资源授权存在（用户角色、Agent 授权 `user_agent_permissions`、资源 ACL、文件目录 ACL），支持撤回 | 无法区分/撤销单设备；共享账号风险无提示。建议 JWT 加 jti + 会话表，或前端设备 ID 进审计；共享授权继续走独立账户+ACL | P2 | 静态中强 |

### 4.3 数据库、ORM 与 Seed（D）

| 题号 | 状态 | 源码证据（路径:行号/函数） | 实际实现与调用链 | 问题与建议 | 优先级 | 验证与证据强弱 |
|---|---|---|---|---|---|---|
| D01 | 部分实现 | `backend/app/core/config.py:27-28,216-217`；`backend/app/infrastructure/database/session.py:19-87`；`backend/migrations/versions/*`；`backend/app/modules/execution/models.py:27-207` | 默认/生产 SQLite（WAL、`foreign_keys=ON`、busy timeout=30s、pool_pre_ping）；SQLAlchemy 2 async；主键为 UUID 字符串；核心表有 FK/索引/唯一约束（messages.conversation_id 级联、tool_executions `UNIQUE(execution_id,tool_call_id)`、conversations agent/root 索引、executions status/user/conversation 索引）；事务边界是 service 层显式 `commit` | PostgreSQL 只在依赖与 URL 层存在；checkpoint、backup 脚本写死 SQLite；部分逻辑引用无 FK；无显式隔离级别/重试策略。建议明确「SQLite 单写者」为当前边界，或补 Postgres 迁移与并发测试 | P1 | 静态强 |
| D02 | 已实现 | `backend/pyproject.toml:7-31`；`backend/app/infrastructure/database/base.py:1-36`；`backend/app/modules/*/repository.py`；`backend/app/modules/execution/repository.py:1-240` | SQLAlchemy 2 `Mapped/mapped_column` + Pydantic schema；查询参数化；Repository 封装；Alembic 迁移；未用 ORM `relationship()`，靠 id 显式查询 | 无关系的显式查询可维护性一般，但不构成缺陷；需补外键覆盖（见 D03） | P3 | 静态强 |
| D03 | 部分实现 | `backend/app/modules/execution/models.py:27-207`；`knowledge/models.py:20-120`；`memory/models.py:76-140`；`tool/models.py:97-120`；`workspace/service.py:259-284` | 已定义：User/Agent/Session/Message/Run/ToolExecution/文件/知识库/记忆的列与部分级联（messages、versions、chunks、embedding、agent_versions、file 目录、approval 为 CASCADE；execution/task/conversation 为 SET NULL）。删除会话只级联 messages，executions/tasks SET NULL，events/llm_calls/tool_executions/artifacts 保留 | 删除与级联语义不完整：artifacts、execution_events、llm_calls、tool_executions、user_memories 无 FK；删除知识库/文档时向量与磁盘文件清理是否原子需单独验证（H06/H10）。建议补 FK 或定期一致性校验任务 | P2 | 静态强 |
| D04 | 部分实现 | `backend/entrypoint.sh:1-12`；`backend/migrations/env.py:1-80`；`backend/alembic.ini`；`backend/app/main.py:43`；`backend/app/core/config.py:28` | 迁移：Alembic 单一 head（本轮 `alembic heads` 输出 `e4f5a6b7c8d9`），启动先 `alembic upgrade head`；生产 compose 关闭 `auto_create_tables`，开发/测试开启 `create_all`；每个版本有 downgrade；备份恢复有测试 | 开发环境 `create_all` 会掩盖缺失迁移；无「空库 upgrade→downgrade→upgrade」全链路测试与生产升级/回滚演练记录。建议 CI 加空库迁移往返 + schema diff 检查 | P2 | 静态强；head 实际查询强；回滚仅 memory 专项测试存在 |
| D05 | 部分实现 | `backend/scripts/seed.py:1-160`；`backend/app/main.py:46-64`；`backend/app/modules/agent/seed.py:120-190`；`backend/app/domain_plugins/audit/seed.py:312-390`；`docker-compose.yml:18`；`backend/entrypoint.sh:5-7` | Seed 内容：权限、角色、管理员（首次随机密码写 0600 文件或 env）、mock-local provider/mock-agent 模型、平台基础工具、general-assistant、审计演示 Agent/知识库/Skill/工作流；生产 compose 默认 `APP_SEED_DEMO=true` 会把这些写进 prod | 生产与演示未分离，mock 模型与演示 Agent 默认进入生产；建议 `APP_SEED_DEMO` 默认 false，演示包单独 profile | P2 | 静态强；`tests/test_workflow_seed.py` 等存在（未运行） |
| D06 | 部分实现 | `backend/scripts/seed.py:53-90,120-160`；`backend/app/modules/agent/seed.py:126-190`；`backend/app/domain_plugins/audit/seed.py:345-377`；`backend/app/modules/permission/service.py:146-183` | 按 name 查找已有 Agent/Prompt/Provider，配置一致则跳过；重复执行不重复创建、不覆盖会话/用户数据；管理员密码随机生成不硬编码；但配置变化时会 update draft 并 publish 新版本（覆盖 Agent 草稿），角色权限只对 admin/新角色重设，已有角色的权限集合不会随代码更新 | 幂等基本成立但不保证「升级后角色权限同步」；建议 seed 版本化 + 角色权限对账；演示数据默认关闭 | P2 | 静态中强；无重复执行测试证据 |
| D07 | 未实现 | `backend/app/modules/model/schemas.py:48-52`；`backend/app/core/contracts.py:173-178`；`backend/app/infrastructure/model_gateway/openai_compatible.py:40-55`；`backend/app/modules/runtime/graph.py:444-450` | 模型参数已建模 temperature/max_tokens/top_p，但请求 payload 只发 temperature、max_tokens；没有 `seed` 字段，也没有把 seed 传到 provider；mock 由脚本步数决定，非随机种子 | 推理不可复现，评测/回归无法固定采样。建议 ModelParams/AgentModelSettings 增加 seed 与 top_p 透传（按 provider 能力协商），并记录到 LLMCall；注意跨模型/硬件仍不保证一致 | P2 | 静态强（字段存在但未透传） |
| D08 | 部分实现 | `backend/app/infrastructure/database/session.py:27-44`；`backend/app/modules/runtime/checkpoint.py:14-60`；`backend/app/modules/execution/events.py:90-113`；`backend/app/modules/execution/scheduler.py:59-72` | SQLite WAL + `timeout=30` + `PRAGMA foreign_keys=ON`；checkpoint 独立 aiosqlite 连接 `busy_timeout=30000`；事件每次 emit 用独立短会话并 commit；调度器限制全局 8/用户 2 降低写并发 | 单写者下高并发仍可能 `database is locked`，无统一重试/退避；文件与 DB 元数据不一致无修复/对账任务；checkpoint 与业务库同文件但独立连接，长事务可能互相等待。建议写路径统一重试策略 + 一致性巡检脚本 | P2 | 静态强；并发/配额测试存在（`tests/test_concurrency_data.py`，未运行） |

### 4.4 Headless 输出、日志与可观测性（J）

| 题号 | 状态 | 源码证据（路径:行号/函数） | 实际实现与调用链 | 问题与建议 | 优先级 | 验证与证据强弱 |
|---|---|---|---|---|---|---|
| J01 | 部分实现 | `backend/app/modules/runtime/context.py:121-141`；`backend/app/modules/runtime/service.py:55-62,207-525`；`backend/app/modules/execution/events.py:77-113`；`backend/app/cli.py:1-20` | 核心循环只通过 `ExecutionSink`（emit / record_llm_call / request_approval）与 `RuntimeResult` 交付，不直接写 stdout/HTTP；HTTP/SSE 适配在 execution 层。没有独立 headless（stdout/JSONL）执行入口；`app/cli.py` 只管理 Skill | 建议加 `python -m app.headless run --agent ... --input ...`，复用 ExecutionService/Runtime，事件输出 JSONL；同时保持 sink 接口不变 | P2 | 静态强；headless 缺失强 |
| J02 | 部分实现 | `backend/app/modules/execution/events.py:19-35,210-215`；`backend/app/modules/runtime/graph.py`（`message_delta`/`tool_call_started`/`tool_call_completed`/`llm_call_completed`/`artifact_*`/`execution_*`）；`backend/app/modules/execution/artifact_manager.py:131-314` | 实际事件：execution_queued/started、message_delta、message_completed、tool_call_started/completed、approval_required/resolved、llm_call_completed、model_output_truncated、model_empty_response、context_compacted、context_budget_report、knowledge_retrieved、skills_loaded、environment_opened、plan_updated、no_progress_detected、artifact_created/completed/failed、execution_completed/incomplete/failed/cancelled、execution_timed_out 等；每条含 `seq`、`execution_id`、`type`、`payload`、`created_at`，SSE 带 `id/event/data` | 无事件 schema 版本、无统一 payload 契约/校验；事件名为字符串散落多处；`seq` 是全局主键导致每 execution 不连续（见 C08）。建议定义版本化事件 schema + 每 execution 连续序号 | P2 | 静态强（事件枚举来自代码） |
| J03 | 已实现 | `frontend/src/components/MessageBubble.vue:3,44-48`；`frontend/src/components/renderers/MarkdownRenderer.vue:3-4,176-200`；`frontend-user/src/components/files/FilePreview.vue:261-289`；`backend/app/modules/execution/router.py:414-458`；`frontend/src/components/renderers/sanitizeHtmlArtifact.ts:1-50` | 聊天 Markdown 流式渲染（`streaming` 状态 + `message_delta` 草稿）；HTML 产物：后端鉴权 `file_path` + `Content-Security-Policy sandbox`，前端 DOMPurify 清洗 + `sandbox=""` iframe；PDF/DOCX/XLSX 有独立预览组件 | HTML 预览依赖前端清洗，若未来加其他渲染端需复用同一清洗；PDF 用 blob iframe，需确认浏览器 PDF 插件离线可用（未验证） | P2 | 静态强 |
| J04 | 部分实现 | `backend/app/core/logging.py:16-38`；`backend/app/core/audit_middleware.py:40-90`；`backend/app/modules/execution/models.py:207-227`；`backend/app/core/config.py:172` | 结构化 JSON 日志（ts/level/logger/msg/request_id + execution_id 等 extra）；HTTP 请求 x-request-id 贯穿；Run 有 `trace_id`；LLM 调用表记录 provider/model/tokens/latency/status；无 OpenTelemetry、无 span 树；`telemetry_sink` 配置存在但无消费者 | 无法从一个 trace 还原「模型→工具→检索→压缩」时间线（只有分散事件/表）；建议以 execution_id/trace_id 建立 span 关联，或至少给 LLMCall/ToolExecution 加 trace/span id 并导出 OTel | P2 | 静态强（`telemetry_sink` 未使用强） |
| J05 | 部分实现 | `backend/app/modules/execution/metrics.py:31-120`；`backend/app/modules/execution/models.py:207-227`；`backend/app/modules/tool/models.py:97-120`；`backend/app/api/v1/dashboard.py:28-80` | 有：运行/排队数、最大并发、利用率、平均响应时间、成功率、token 汇总；`LLMCall.latency_ms`、`ToolExecution.duration_ms` 有原始数据 | `avg_first_token_latency_ms` 实际是「首个 LLM 调用的总耗时」，不是首 token 延迟；无生成速度（tokens/s）、无队列等待时间、无显存/CPU/RAM、无工具耗时聚合、无 P50/P95。建议改名并补真实 TTFT（stream 首 delta 时间）与分位数 | P2 | 静态强（指标口径错误可定位） |
| J06 | 部分实现 | `backend/app/core/logging.py:39-45`；`backend/app/core/audit_middleware.py:65-86`；`backend/app/modules/audit_log/models.py:11-48`；`backend/app/core/config.py:172` | 日志只输出 stdout（JSON），无文件导出器/轮转/保留；审计日志写 DB，含 method/path/status/duration/UA/IP，不含请求体；无外部遥测默认开启；`telemetry_sink="database"` 无实现 | 容器日志需外部收集且无保留策略；审计表无限增长；敏感字段靠调用方不入 details，无统一脱敏。建议本地文件 sink + 轮转/保留 + 审计导出/归档 | P2 | 静态强；无运行验证 |

## 5. 本轮执行证据

全部命令在 `backend/` 下用仓库内 `.venv` 执行，测试库为 `tests/conftest.py:9-17` 创建的临时目录，未接触 `data/platform.db` 或真实用户数据。

| 命令 | 覆盖题项 | 结果 |
|---|---|---|
| `.venv/bin/python -m pytest -q tests/test_executions.py::test_execution_completes_and_streams_events tests/test_executions.py::test_conversation_endpoints tests/test_conversation_branching.py::test_metadata_has_branch_columns_and_single_alembic_head` | C01/C02/C06/C08（历史与 SSE 回放、Last-Event-ID）、D04（单一 Alembic head、分支列） | 3 passed in 0.73s |
| `.venv/bin/python -m pytest -q tests/test_executions.py::test_cancel_running_execution tests/test_fault_scenarios.py::test_tool_result_replay_does_not_repeat_side_effects tests/test_backup_restore.py::test_restore_roundtrip` | C06 取消、C09 工具重放不重复副作用（同一 execution 内）、C02/D04 备份恢复 | 3 passed in 0.72s |
| `.venv/bin/python -m pytest -q tests/test_workspace.py::test_conversations_are_scoped_to_path_agent tests/test_workspace.py::test_executions_and_tasks_are_agent_scoped tests/test_memory_scope_service.py` | C05 会话/Agent 作用域隔离、记忆 scope 服务 | 10 passed in 0.86s |
| `.venv/bin/alembic heads` | D04 | 单一 head：`e4f5a6b7c8d9 (head)` |

未运行（因此不声称通过）：C07 双客户端同会话并发、C03 严格 provider 的工具消息配对拒绝、A06 断网启动/运行、D04 空库 upgrade→downgrade→upgrade 全链路、D08 高并发写锁实测、J04/J05 真实链路指标采集。

## 6. 交接状态与未完成项

已完成：A01–A06、C01–C10、D01–D08、J01–J06 的源码路径核对与结论分级；组件数据流图、数据关系图、会话同步时序图；关键缺陷（C03 工具轨迹未落消息表、C07 同会话并发无控制、C09 无幂等键、D07 无推理 seed、J05 TTFT 口径错误、D05 生产默认 seed 演示数据）均已定位到行号。
未完成/待补：① 严格 OpenAI-compatible 服务对 C03 历史配对的真实拒绝复现（需隔离合成数据 + 本地 provider）；② 断网启动/运行证据（A06，依赖 L10）；③ 生产升级/降级全链路演练（D04）；④ 双客户端同会话并发的端到端复现（C07）；⑤ 高并发写锁与文件/DB 不一致修复实测（D08）。本轮已运行的窄测试见第 5 节，其余结论均为静态审查，未虚构通过结果。
