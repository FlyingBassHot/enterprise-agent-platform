# 调查报告 第 3 节（架构/调用链）与第 4 节（身份/隔离）

> 仓库：`/home/hil/Work/base_agent/enterprise-agent-platform`，分支 `hil`，HEAD `f387a339395bfd1196c9d89720a1909801487bf3`（2026-12-08 18:34 +0800，`Merge remote-tracking branch 'origin/rain' into hil`）。
> 工作区存在用户未提交改动（`backend/app/modules/model/*`、`backend/app/core/enums.py`、`backend/app/infrastructure/model_gateway/openai_compatible.py`、`README.md`、`frontend/src/views/model/ModelView.vue`、`frontend/src/api/platform.ts`、`frontend/src/types/api.ts`、`backend/tests/test_models.py`），本报告只按现状阅读，未修改。
>
> 结论标注：**已实现 / 部分实现 / 未实现 / 无法确认**。
> 证据来源分两类：**静态阅读确认**（代码/配置）与 **运行验证**（只读 `curl`、只读 `sqlite3`、`docker ps`、`openapi.json`）。本次**未运行 pytest**（按调查约定），所有测试结论均为“静态阅读用例代码，未执行”。
> 后台栈正在运行：`enterprise-agent-platform-{backend,frontend,frontend-user}-1`；`GET /health` 返回 `{"status":"ok","database":"ok","environment":"prod"}`（运行验证）。因此 schema/路由的运行验证取自该容器与其 `/data/platform.db`。

---

## 3.1 仓库形态、技术栈、数据库与部署

### 3.1.1 相关目录树（只列与本题相关的模块）

```
enterprise-agent-platform/
├── backend/
│   ├── app/
│   │   ├── main.py                      # FastAPI 装配、lifespan、中间件
│   │   ├── api/
│   │   │   ├── dependencies.py          # get_current_user / require_permission
│   │   │   └── v1/{router,dashboard,sandbox,workflow_execute}.py
│   │   ├── core/
│   │   │   ├── config.py  security.py  contracts.py  enums.py
│   │   │   ├── audit_middleware.py  rate_limit.py  logging.py
│   │   │   └── context/                 # 统一上下文引擎（budget/merge/inspector/router）
│   │   ├── infrastructure/
│   │   │   ├── database/{base,session,registry}.py
│   │   │   ├── model_gateway/{base,mock,openai_compatible}.py
│   │   │   └── storage/{base,local}.py
│   │   ├── modules/
│   │   │   ├── permission/  agent/  model/  prompt/  tool/  skill/
│   │   │   ├── execution/               # 执行编排 + SSE + artifact + scheduler
│   │   │   ├── runtime/                 # LangGraph agent runtime
│   │   │   ├── knowledge/               # RAG（解析/切片/embedding/检索）
│   │   │   ├── memory/                  # 长期记忆（运行时 + 管理 API）
│   │   │   ├── files/                   # 个人文件空间（users/<id>）
│   │   │   ├── workspace/               # Agent 文件根 / 会话工作区
│   │   │   └── workflow/  audit_log/  capability/  observability/(空)
│   │   ├── domain_plugins/audit/        # 审计领域插件（seed/router/tools）
│   │   └── workers/__init__.py          # 空
│   ├── migrations/versions/             # 29 个 Alembic 迁移
│   ├── tests/                           # 78 个测试文件
│   └── pyproject.toml
├── frontend/                            # 管理端（Vue3）
├── frontend-user/                       # 普通用户端（Vue3，复用 frontend/src）
├── docker-compose.yml  Makefile
├── builtin_skills/  extensions/postgraduate/  docs/  scripts/
└── *.md（README、roadmap、方案书、自检）
```

### 3.1.2 分支 / 提交

| 项 | 事实 | 证据 |
|---|---|---|
| 当前分支 | `hil` | `git branch --show-current`（运行验证） |
| HEAD | `f387a33`，merge `origin/rain` → `hil` | `git show -s`（运行验证） |
| 本地领先 `origin/hil` | 40 个提交（含未推送合并） | `git log --oneline origin/hil..hil`（运行验证） |
| 远端分支 | `origin/main`、`origin/hil`、`origin/rain` | `git branch -a`（运行验证） |
| 未提交改动 | 9 个文件，集中在 model 模块 + README + 前端 model 视图 | `git status --porcelain`（运行验证） |

### 3.1.3 技术栈

| 层 | 技术 | 证据 |
|---|---|---|
| 后端框架 | FastAPI + Starlette 中间件 + Pydantic v2 | `backend/pyproject.toml:4-33`；`backend/app/main.py:73-99` |
| ORM / 迁移 | SQLAlchemy 2 async + Alembic | `backend/pyproject.toml:6-10`；`backend/migrations/versions/`（29 个） |
| Agent 运行时 | LangGraph + `langgraph-checkpoint-sqlite` | `backend/pyproject.toml:19-23`；`backend/app/modules/runtime/graph.py`；`backend/app/modules/runtime/checkpoint.py:1-90` |
| 模型接入 | 自研 `ModelGateway`，provider：`mock` / `openai_compatible` / `local` | `backend/app/modules/model/schemas.py:14`；`backend/app/infrastructure/model_gateway/` |
| 前端 | Vue 3.5 + TypeScript + Vite 8 + Element Plus + Pinia + vue-router + axios | `frontend/package.json:2-40`；`frontend-user/package.json` |
| 文档渲染 | markdown-it / katex / mermaid / pdfjs-dist / docx-preview / xlsx | 同上 `dependencies` |
| 数据库 | SQLite（`aiosqlite`）为默认且唯一被支持的方言；`asyncpg` 仅在依赖中，代码路径硬编码 `sqlite` 路径 | `backend/app/core/config.py:27,229`；`backend/app/modules/runtime/checkpoint.py:22-30`（`if "///" ... else "./data/platform.db"`） |
| 部署 | docker compose：backend + 两个 nginx 静态前端；单进程 inline worker | `docker-compose.yml:1-76`；`backend/app/main.py:38-41`（`worker_inline=false` 直接 RuntimeError） |

### 3.1.4 数据库

- 默认 DSN：`sqlite+aiosqlite:///./data/platform.db`（`backend/app/core/config.py:27`）；compose 覆盖为 `sqlite+aiosqlite:////data/platform.db`（`docker-compose.yml:10`）。
- 同一 DB 文件还被 LangGraph checkpoint 用**独立 aiosqlite 连接**打开，并设 `PRAGMA busy_timeout=30000`（`backend/app/modules/runtime/checkpoint.py:38-47`）。即 SQLAlchemy 池与 checkpoint 连接共用同一文件（WAL/busy timeout 依赖，`backend/app/modules/execution/tool_gateway.py:1-11` 有说明）。
- 运行验证（只读 sqlite3，生产卷）：`users=2, knowledge_bases=1, documents=1, document_chunks=7, user_memories=81, conversations=49, agent_executions=124, file_roots=6, artifacts=18`；唯一知识库 `audit-rules`（`access_scope=public`，owner=admin）；6 个 file_root 全部属 admin；记忆全部为 `agent` scope。

### 3.1.5 部署方式（Makefile / compose 实际内容）

| 命令/服务 | 实际行为 | 证据 |
|---|---|---|
| `make install` | `uv sync`；`npm ci --legacy-peer-deps`；`frontend-user` 用 symlink 复用 `frontend/node_modules` | `Makefile:3-7` |
| `make dev` | `uvicorn app.main:app --reload --port 8000`，`APP_WORKSPACE_ROOTS=$HOME` | `Makefile:9-10` |
| `make test` | 后端全量 `pytest -q` | `Makefile:13-14` |
| `make lint` / `migrate` / `seed` | ruff / `alembic upgrade head` / `scripts/seed.py` | `Makefile:16-23` |
| `make build` / `build-user` | 两个前端各自 `npm run build`（8080 / 8081） | `Makefile:27-33` |
| `make up` | `docker compose up --build` | `Makefile:35-36` |
| compose backend | 端口 8000；`/data` 卷；`$HOME` 挂到 `/host-home` 供服务端目录选择器使用；healthcheck `/health` | `docker-compose.yml:2-50`（workspace roots 见 37、42 行） |
| compose frontend | 8080 → nginx:80，`/api/` 反代 `backend:8000` | `docker-compose.yml:52-60`；`frontend/nginx.conf:12-13` |
| compose frontend-user | 8081 → nginx:80，同上反代 | `docker-compose.yml:62-73`；`frontend-user/nginx.conf:18-19` |
| CI | 仅有 `push-notify.yml`（ntfy 通知），**没有**测试/构建流水线 | `.github/workflows/push-notify.yml:1-20` |
| 运行验证 | `docker ps` 显示 backend/frontend/frontend-user + `opencode-go-adapter` 均 Up；`/health` ok | `docker ps`、`curl -s /health` |

---

## 3.2 管理端与普通用户端的入口

| 项 | 管理端 | 普通用户端 | 证据 |
|---|---|---|---|
| 源目录 | `frontend/src` | `frontend-user/src`，通过别名复用 `../frontend/src` | `frontend-user/vite.config.ts:8-18` |
| 构建 | `npm run build`（`vue-tsc -b && vite build`） | 同样；Docker 构建上下文是仓库根，先 `COPY frontend/` 再 `COPY frontend-user/` | `frontend/package.json:6`；`frontend-user/Dockerfile:6-12` |
| 开发端口 | 5173 | 5174 | `frontend/vite.config.ts:15`；`frontend-user/vite.config.ts:20` |
| 生产端口 | 8080 | 8081 | `docker-compose.yml:58,71` |
| 路由 | `/dashboard /agents /knowledge /skills /workflows /prompts /models /tools /capabilities /workspaces /workspace /executions /settings/* /audit ...` | `/chat/:agentId?`、`/files`、`/memory` | `frontend/src/router/index.ts:20-125`；`frontend-user/src/router/index.ts:14-38` |
| 权限拦截 | 路由 `meta.permission` + `auth.has()` | 仅登录校验，无功能级 permission meta | `frontend/src/router/index.ts:171-190`；`frontend-user/src/router/index.ts:42-66` |
| API 前缀 | axios `baseURL: '/api/v1'` | 同 | `frontend/src/api/client.ts:5`；`frontend-user/src/api/client.ts:5` |
| Token | `localStorage.access_token`，`Authorization: Bearer` | 同 | 同上 `client.ts` 请求拦截器 |

**是否共享同一后端：是。** 两个前端 nginx 都把**整个** `/api/` 前缀反代到同一个 `backend:8000`；后端只有一套 `/api/v1` 路由（`backend/app/core/config.py:21`，`backend/app/main.py:96-97`），没有按入口隔离的路由/鉴权分支。

> 文档/注释与配置不一致：`frontend-user/nginx.conf:17` 注释写“admin endpoints are never proxied by this app”，但 `location /api/`（18-19 行）没有任何路径白名单，管理端接口同样可达。用户端仅靠前端不发请求 + 后端 RBAC 保护，不是网络层隔离。
>
> 登录不按入口区分：`POST /api/v1/auth/login`（`backend/app/modules/permission/router.py:75`）对任何账号签发同一类 token；普通用户登录 8080 后由路由 `meta.permission` 重定向 `/forbidden`（`frontend/src/router/index.ts:171-190`），服务端权限仍由 RBAC 决定。

**运行验证**：`GET /openapi.json` 的路径集合与仓库路由一致，未见 `/api/v1/admin/knowledge*` 之类管理端知识库接口。

---

## 3.3 模块职责清单

| 域 | 目录 | 关键类/函数 | 数据表 | 状态 |
|---|---|---|---|---|
| 权限/用户 | `backend/app/modules/permission/` | `PermissionService`（`service.py:141`）、`User`/`Role`/`Permission`/`ResourcePermission`/`AccessPolicy`（`models.py`）、`auth_router`/`users_router`（`router.py`） | `users, roles, permissions, user_roles, role_permissions, resource_permissions, access_policies` | 已实现 |
| Agent 配置 | `backend/app/modules/agent/` | `AgentService.load_published/load_usable_agent/publish_options`（`service.py:405,471`）、`Agent`/`AgentVersion`/`UserAgentPermission`（`models.py`） | `agents, agent_versions, user_agent_permissions` | 已实现 |
| 模型提供方 | `backend/app/modules/model/` + `infrastructure/model_gateway/` | `ModelService`（实现 `ModelGateway`，`service.py:147`）、`PROVIDERS`、`OpenAICompatibleProvider`、`MockProvider`、`catalog.py` | `model_providers, model_configs` | 已实现 |
| Agent 运行时 | `backend/app/modules/runtime/` | `RuntimeService.run/resume`（`service.py:337,715`）、`build_agent_graph`（`graph.py`）、`compaction.py`、`turn_policy.py`、`checkpoint.py` | LangGraph checkpoint 表（同库） | 已实现 |
| 执行编排/SSE | `backend/app/modules/execution/` | `ExecutionService`（`service.py:327`）、`ExecutionEventBroker`（`events.py`）、`ArtifactService`（`artifacts.py:66`）、`ExecutionScheduler`（`scheduler.py`）、`TaskService`（`tasks.py`） | `conversations, messages, artifacts, agent_tasks, task_steps, agent_executions, execution_events, approval_requests, llm_calls, compaction_entries` | 已实现 |
| 会话（Session） | `backend/app/modules/execution/models.py:27-66` + `workspace/service.py` | `Conversation`、`Message`；用户侧 `/workspaces/...` 由 `WorkspaceService` 暴露 | `conversations, messages` | 已实现 |
| 工作区/文件根 | `backend/app/modules/workspace/` | `WorkspaceService.resolve_execution_workspace/list_entries/upload`（`service.py:172,587,642`）、`FileRoot`/`AgentFileRoot` | `file_roots, agent_file_roots` | 已实现 |
| 个人文件 | `backend/app/modules/files/` | `FilesService`（`service.py:69`）、`FileMetadata`/`DirectoryPermission` | `file_metadata, directory_permissions` | 已实现 |
| 知识库/RAG | `backend/app/modules/knowledge/` | `KnowledgeService`（`service.py:80`）、`KnowledgeRepository`、`chunking.chunk_sections`、`parsers.parse_document`、`embeddings.HashEmbeddingProvider`、`vector_store.LocalVectorStore`/`HeuristicReranker` | `knowledge_bases, documents, document_versions, document_chunks, embedding_records` | 已实现（见 4.5/4.7 边界） |
| 长期记忆 | `backend/app/modules/memory/` | `MemoryService`（`service.py:168`，运行期读/抽取写）、`MemoryManagementService`（`management_service.py:97`，API/管理面） | `user_memories, user_memory_settings` | 已实现 |
| 上下文 | `backend/app/core/context/` + `backend/app/modules/runtime/context.py` | `ContextEngine.build`（`core/context/engine.py:39`）、`ContextBudgetManager`、`build_context_items`/`render_memory_block`/`build_initial_messages`（`runtime/context.py:343,396,408`） | 无（进程内 inspector） | 已实现 |
| 任务调度 | `backend/app/modules/execution/scheduler.py` | `ExecutionScheduler.admit/submit`（`scheduler.py:78,103`）、`get_scheduler()` 单例（`scheduler.py:357-368`）；`ExecutionService._schedule`（`service.py:1178`） | `agent_executions.status`（queued/running） | 已实现（单进程） |
| 外部 worker | `backend/app/workers/__init__.py` | 空文件；`worker_inline=false` 启动即失败 | 无 | 未实现 |
| 可观测性包 | `backend/app/modules/observability/` | 只有空 `__init__.py` | — | 未实现（占位） |

---

## 3.4 重复实现 / 旧模块 / 未接入运行时的代码，以及生产调用链

### 3.4.1 判定为“重复/遗留/空壳”的代码

| 项 | 判定 | 依据 |
|---|---|---|
| `app/modules/observability/` | 空包，无任何被导入代码 | 目录内仅 `__init__.py`；`rg observability app tests` 无引用 |
| `app/workers/` | 空包；无外部 worker 实现 | `workers/__init__.py` 为空；`main.py:38-41` 禁止 `worker_inline=false` |
| `require_role()` | 定义但全仓库无调用（死代码） | `backend/app/api/dependencies.py:51`；`rg 'require_role\('` 仅命中定义 |
| `ContextEngine` 文档字符串 | 过期：写“not yet wired into runtime”，实际已接入 | `backend/app/core/context/engine.py:1` vs `backend/app/modules/runtime/service.py:462-478`（`ContextEngine(settings=...).build(ContextRequest(...))`） |
| 两套文件系统 | 语义不同但职责重叠：`modules/files`（个人 `users/<id>`）与 `modules/workspace`（Agent `file_roots`）；无共享 ACL 实现 | `files/service.py:69-330`；`workspace/service.py:99-720` |
| 两套“上下文”代码 | `core/context`（预算/合并/巡检）+ `runtime/context`（状态/渲染/消息构造），互补但边界分散 | `core/context/{engine,budget_manager,merger,types}.py`；`runtime/context.py` |
| 两套“执行入口” | `POST /executions` 与 `POST /workflows/{id}/execute` 都进 `ExecutionService.create_execution` | `execution/router.py:86`；`api/v1/workflow_execute.py:18-37` |
| 记忆旧字符串路径 | `MemoryService.context_for()` 仅在网关没有 `retrieve_items` 时使用；生产 Runtime 走 `retrieve_items` | `runtime/service.py:384-406`；`memory/service.py:177,242` |
| 文档下载旧路由 | `/artifacts/{id}`（legacy 下载）与 `/artifacts/{id}/download` 并存 | `execution/router.py:454-502` |
| 知识库“RAG 检索模块” | **不存在独立 RAG 模块**；检索能力全部在 `knowledge/`，由 runtime/workflow 调用 | `rg 'retriev' backend/app` 仅命中 knowledge/runtime/workflow |

### 3.4.2 生产调用链（router → service/repository 的实际 import 链）

- 知识库：`api/v1/router.py:36` → `modules/knowledge/router.py` → `modules/knowledge/service.py::KnowledgeService` → `modules/knowledge/repository.py::KnowledgeRepository` → `models.py`；embedding/vector 由 `embeddings.py`、`vector_store.py` 提供；权限判定复用 `modules/permission/service.py::PermissionService.can_access_resource`。
- 记忆：`api/v1/router.py:37-38` → `modules/memory/router.py` → `MemoryManagementService`（CRUD/管理面）；运行期由 `execution/service.py:1529` 注入 `MemoryService(session_factory)` 到 `RuntimeService(memory_gateway=...)`（`execution/service.py:1520-1531`）。
- 执行：`api/v1/router.py:35` → `modules/execution/router.py` → `ExecutionService`（`service.py:327`）→ `_gateways()`（`service.py:1648-1683`）按需构造 `ModelService`、`SessionToolGateway`、`AgentService`、`SkillService`、`KnowledgeService` → `RuntimeService`（`runtime/service.py`）。
- 工作区：`execution/service.py:1475,1514,1570,1804` 与 `tool/service.py:571-580` 延迟导入 `WorkspaceService`；工具侧每次执行前重新解析工作区（fail-closed）。

### 3.4.3 关键“未接入”点

| 点 | 事实 | 状态 |
|---|---|---|
| 经验库（experience） | `core/context` 保留 `experience` 软上限（`budget_manager.py:22-32`），但无任何 provider 产生该来源 | 未实现 |
| 文件根向量隔离 | `documents` 表**没有** `root_id`（`rg root_id knowledge/models.py` 无命中）；检索只到 KB/文档级 | 未实现（与 `docs/workspace-implementation.md:184,197` 自述一致） |
| Workflow 的长期记忆 | `workflow/engine.py:629-700` 只做知识检索 + 上下文预算，**不注入 memory** | 未实现（agent 模式已实现） |
| workflow 执行的记忆写入 | `create_execution` 对 workflow 设 `agent_id=""`（`execution/service.py:700-710`），而 `_schedule_memory_extraction(agent_id=execution.agent_id)`（`1752-1783`）会把事实写入 `agent_id=""` 的命名空间，正常 agent 检索永远看不到 | 部分实现/缺陷（见 4.2 注） |

---

## 3.5 完整调用链：普通用户发消息 → 模型响应 → 会话持久化

```mermaid
sequenceDiagram
  participant U as 用户端 ChatView
  participant N as nginx(frontend-user)
  participant R as POST /api/v1/executions
  participant ES as ExecutionService
  participant S as ExecutionScheduler
  participant RS as RuntimeService
  participant M as MemoryService
  participant K as KnowledgeService
  participant CE as ContextEngine
  participant MG as ModelService
  participant DB as SQLite
  U->>N: send() → executionsApi.create
  N->>R: /api/v1/executions (Bearer JWT)
  R->>ES: create_execution(actor, payload)
  ES->>DB: AgentExecution(pending) + Message(user) + attachments
  ES->>S: submit(runner)
  S->>ES: runner → _execute_task → _execute
  ES->>DB: status=running, execution_started 事件
  ES->>RS: run(history, workspace, memory_gateway)
  RS->>M: retrieve_items(user, agent, query)
  RS->>K: search(kb_ids, query, user)
  RS->>CE: build(ContextRequest)
  RS->>MG: stream_chat / chat (LangGraph 节点)
  MG-->>RS: deltas + tool_calls
  RS-->>ES: RuntimeResult
  ES->>DB: Message(assistant) + status=completed + execution_completed
  ES-)M: 后台 extract_and_store → user_memories
  U->>N: GET /executions/{id}/stream (SSE)
```

逐步（路径均为相对 `backend/`）：

1. **前端发起**：`frontend-user/src/views/ChatView.vue:1333 send()` → `executionsApi.create`（`frontend-user/src/api/user.ts:130-136`）→ `POST /api/v1/executions`；前端同时用 `executionsApi.stream` 订阅 SSE（`api/user.ts` 同段、`ChatView.vue:1146` 处理 seq）。
2. **鉴权**：`modules/execution/router.py:86-93`，`require_permission("executions:write")` → `api/dependencies.py:22-33` 解 JWT `sub` → `PermissionService.load_context`（`permission/service.py:230-247`）。
3. **建执行**：`ExecutionService.create_execution`（`execution/service.py:634-854`）：
   - 载入已发布 Agent 快照：`AgentService.load_usable_agent`（`agent/service.py:471-486`，含 visibility/grant/snapshot 权限）；
   - 解析/创建会话：`_resolve_conversation`（`execution/service.py:532-559`），校验 `conversation.user_id == actor.user_id` 且 agent 一致；
   - 附件归属：`_load_attachments`（`565-588`）逐条 `Artifact` owner/ACL；
   - 调度准入：`get_scheduler().admit(...)`（`scheduler.py:78-101`）；
   - 落库：`AgentExecution(status=pending)` + `Message(role=user)` + `bind_user_attachments`，`commit`（`execution/service.py:769-810`）。
4. **调度**：`_schedule`（`execution/service.py:1178-1292`）→ `ExecutionScheduler.submit`（`scheduler.py:103-160`）→ `_execute_task`（`1335-1366`）→ `_execute`（`1404-1620`）：
   - `_revalidate_agent_access`（`443-458`）再次校验发布/授权；
   - `status=running`、发 `execution_started` 事件（`1430-1449`）；
   - `_gateways`（`1648-1683`）构造模型/工具/Agent/Skill/知识网关；
   - `_history`（`1733-1750`）读本次执行之前的会话消息（跳过 tool 角色）；
   - `WorkspaceService.resolve_execution_workspace`（`workspace/service.py:172-233`）解析工作区（执行属主 + 会话 root + agent 授权 + root ACL，任一缺失返回空）。
5. **运行时**：`RuntimeService.run`（`runtime/service.py:337-713`）：
   - 记忆候选：`memory_gateway.retrieve_items(user_id, agent_id, user_text, workspace_id, limit=24)`（`384-406`；实现 `memory/service.py:242-265,483-524`，SQL 过滤 `user_id + scope`）；
   - 知识检索：`knowledge_gateway.search(kb_ids, query, user, top_k)`（`408-421`；实现 `knowledge/service.py:696-787`，**先**按 base/document 权限过滤，**再**打分）；
   - 上下文组装：`build_context_items`（`runtime/context.py:408`）+ `ContextEngine.build`（`core/context/engine.py:39-71`），按来源软上限分配 token；超 600 token 的记忆块从最低优先级开始丢弃（`runtime/service.py:463-509`）；
   - 消息构造：`build_initial_messages`（`runtime/context.py:343`）；
   - 图执行：`_graph`（`runtime/service.py:296`）→ `graph.ainvoke(state, config)`，`config.configurable.thread_id = execution_id`（`309-330`）；超时/取消/异常分别落到 `failed`/`cancelled`（`650-680`）。
6. **模型响应**：`runtime/graph.py` 节点调用 `model_gateway.stream_chat/chat`（`graph.py:540-560,710-730`）→ `ModelService.stream_chat/chat`（`model/service.py:254-300`）→ `_provider_instance`（`238-252`，解密 provider api_key，构造 `OpenAICompatibleProvider`/`MockProvider`）。工具调用经 `tool_gateway.execute` → `ToolService.execute`（`tool/service.py:350+`），原生工具经 `native_registry`，工作区类工具每次重新解析工作区（`tool/service.py:571-580,650-690`）。
7. **持久化结果**：`_apply_result`（`execution/service.py:1956-1960`）→ `_apply_result_locked`（`1962-2064`）：
   - `completed`：写 `Message(role=assistant)`、`attach_artifacts_to_message`、`commit`、发 `execution_completed`；
   - `waiting_approval` / `incomplete` / `failed` 分别落状态与事件；
   - workflow 执行同步 `_sync_workflow_execution`。
8. **后台派生**：`_schedule_conversation_title`（`1835-1860`）与 `_schedule_memory_extraction`（`1752-1783`）→ `MemoryService.extract_and_store`（`memory/service.py:370-450`，模型抽取 JSON → `add_fact` 去重写 `user_memories`）。
9. **前端收流**：`GET /executions/{id}/stream`（`execution/router.py:171-310`）先 `service.get_execution` 做归属校验，再回放持久化事件 + broker 实时事件（`execution/events.py:38-80`）。

**运行验证**：仅验证了服务在跑、`/health` 正常、`openapi.json` 路径存在；上述链路未做端到端请求（无可用普通用户凭据，且约定只读）。

---

# 第 4 节 身份、归属与隔离

## 4.1 用户表/角色/认证中间件/当前用户获取方式

### 4.1.1 模型与角色

| 项 | 事实 | 证据 |
|---|---|---|
| 用户表 | `users`：`username(unique)`、`email`、`display_name`、`password_hash`、`is_active`、`is_superuser`、`role(String16,index)`、`avatar`、`storage_quota_bytes`、`department_id`、`tenant_id(default='default')`、`last_login_at` + UUID/时间戳 | `backend/app/modules/permission/models.py:21-44` |
| 角色 | 独立 `roles` + `user_roles`（复合主键 + `uq_user_role`）；`users.role` 只是冗余展示字段 | `permission/models.py:47-79` |
| 权限 | `permissions` + `role_permissions`；另有资源级 `resource_permissions` 与 ABAC `access_policies` | `permission/models.py:82-155` |
| 种子角色 | `admin`(all)、`user`、`developer`、`viewer`、`operator`、`approver`；`user` 仅有 `executions:read/write`、`approvals:read` | `permission/service.py:72-140`（`ROLE_PERMISSIONS`） |
| 运行验证 | 生产库：`admin` 超管；`张三` 挂 `developer/approver/operator/viewer/user` 五个角色；`knowledge:read` 只授予 admin/operator/viewer/developer，**未授予 `user`** | 只读 sqlite3 查询 |

### 4.1.2 认证

- 密码：`scrypt`（N=2^14,r=8,p=1）+ 每用户盐（`backend/app/core/security.py:24-46`）。
- Token：HS256 JWT，claims `sub=user.id`、`iat`、`exp`、`type="access"`（`core/security.py:48-71`）；密钥由 `APP_SECRET_KEY` 派生（`_jwt_key`）。
- 登录：`POST /api/v1/auth/login`（`permission/router.py:75-112`），失败写审计 `auth.login`；`/auth/bootstrap` 在 prod 需 `APP_BOOTSTRAP_TOKEN`（`34-72`）。
- 当前用户获取：`HTTPBearer` → `decode_access_token` → `payload["sub"]` → `PermissionService.load_context(user_id)`（`api/dependencies.py:19-33`，`permission/service.py:230-247`）。**身份只来自 JWT**，不接受请求体/查询参数里的 `user_id`。
- 权限依赖：`require_permission(*codes)`（`dependencies.py:35-43`）、`require_superuser`（`45-48`）。`RateLimitMiddleware`/`AuditMiddleware` 不参与身份判定（`main.py:85-88`；`core/audit_middleware.py:15-25` 仅解析 token 写审计）。

### 4.1.3 逐接口：user_id 来源

| 接口 | 身份来源 | 客户端可传的“他人 id” | 校验 |
|---|---|---|---|
| `/auth/me`、`/memories*`、`/executions*`、`/conversations*`、`/user/files*`、`/workspaces/*` | JWT `sub` | `owner_id`（`/user/files` 查询/表单参数） | `FilesService._resolve_owner` 接受该值，但随后 `_require(actor, owner, path, codes)` 校验目录 ACL（`files/service.py:233-306`） |
| `/admin/memories/{user_id}`、`/admin/memories/{user_id}/{memory_id}` | JWT + `require_superuser` | 目标 user_id | 超管 + `purpose` 必填 + 审计（`memory/router.py:176-219`） |
| `/users/{user_id}`、`/users`、`/roles`、`/access-policies` | JWT + `require_permission("users:manage"/"roles:manage")` | 目标 user_id | RBAC（`permission/router.py:125-246`） |
| `/agents/{id}/access/{user_id}` | JWT + `agents:publish` | 被授权用户 | 服务端校验 agent 属主（`agent/router.py:133-160`） |
| `/knowledge-bases*`、`/documents*` | JWT + `knowledge:read/write` | 无 user_id 参数 | 资源 owner/tenant/department/grant（见 4.4） |

**结论【已实现】**：不存在“用客户端 user_id 冒充身份”的入口；所有数据面接口都以 JWT `sub` 为 actor。**唯一需要额外 ACL 的客户端参数**是 `/user/files` 的 `owner_id`，它只用于定位他人目录，真正的授权在 `_require`（`files/service.py:289-306`）。

## 4.2 Agent / Session / 工作区 / 文件 / 知识库 / 记忆 与用户的关联

| 实体 | 关联字段 | 外键/唯一约束（ORM） | 运行库实测 | 状态 |
|---|---|---|---|---|
| Agent | `owner_id`（String36,index）+ `visibility('all'/'selected')` | 无 FK 到 users；`agents.name` 全局唯一 | 是 | 已实现 |
| Agent 授权 | `UserAgentPermission(agent_id FK, user_id)` | `uq_user_agent_permission(agent_id,user_id)` | 表存在 | 已实现 |
| Session/Conversation | `user_id`（String36,index）、`agent_id`、`root_id FK file_roots(SET NULL)`、`parent_conversation_id` | 无到 users 的 FK；无 (user,agent) 唯一约束 | 是 | 已实现 |
| Message | 仅 `conversation_id FK conversations(CASCADE)`，**无 user_id** | 无 | 是 | 已实现（隔离依赖会话归属） |
| Execution | `user_id`、`agent_id`、`conversation_id FK`、`task_id FK` | 无到 users 的 FK | 是 | 已实现 |
| 工作区 | `FileRoot.owner_id`；`AgentFileRoot(agent_id, root_id, permission)`；`conversation.root_id` | `file_roots.name` 全局唯一、`storage_path` 唯一；`uq_agent_file_root(agent_id,root_id)` | 是 | 已实现 |
| 个人文件 | `FileMetadata.owner_id` + `(owner_id, virtual_path)` 唯一；`DirectoryPermission(directory_id, owner_id, grantee_id)` | `uq_file_metadata_owner_path`、`uq_directory_permission_grantee` | 是 | 已实现 |
| 知识库 | `KnowledgeBase.owner_id/tenant_id/department_id/access_scope`；`Document.owner_id/tenant_id/department_id/access_scope` | `knowledge_bases.name` **全局唯一**；documents 仅 KB FK（CASCADE） | 是（`ix_knowledge_bases_name` unique） | 已实现 |
| 记忆 | `UserMemory.user_id`、`agent_id`、`workspace_id`、`scope`、`scope_key`、`fingerprint` | `uq_user_memory_scope_fingerprint(user_id,scope_key,fingerprint)` + CHECK 约束（scope 与 agent/workspace 组合） | 是 | 已实现 |

**共性风险【部分实现】**：以上 `owner_id/user_id` 全部是 `String(36)`，**没有指向 `users.id` 的外键**（运行库 schema 已确认）。删除/禁用用户不会级联清理其会话、执行、知识库、记忆、文件根；`users` 本身也无软删除字段（只有 `is_active`）。

**具体缺陷**：
1. `knowledge_bases.name` 是**全局唯一**（`knowledge/models.py:23`，运行库 `CREATE UNIQUE INDEX ix_knowledge_bases_name`），不同用户/租户不能使用同名知识库；`create_base` 先按名字查重（`knowledge/service.py:283-284`），会向他人泄漏“该名称已存在”的侧信道。
2. workflow 执行的 `agent_id=""` 记忆命名空间不可见（见 3.4.3），属于用户维度上的“写了但读不到”。
3. `UserMemory` 没有到 `users/agents/file_roots` 的 FK；`conversation_id/source_session_id` 也是裸字符串（`memory/models.py:120-152`）。

## 4.3 同用户多 Session、不同用户同 Agent 并发：共享可变状态审计

### 4.3.1 结论

**未发现跨用户共享的会话历史、对话缓存或全局“当前用户/当前 Agent”状态。** 每次执行都会新建 `ExecutionService`/`RuntimeService`/图实例，历史从 DB 读，记忆与检索按 `user_id` 过滤，checkpoint 以 `execution_id` 为 `thread_id`。风险集中在**进程级容器（锁表/调度器/broker/checkpointer）**，而不是数据混用。

### 4.3.2 逐项清单

| 状态 | 作用域 | 是否跨用户泄漏 | 证据 |
|---|---|---|---|
| `_TASKS/_EXECUTION_LOCKS/_RESUME_LOCKS/_DEFERRED_RESUMES/_QUEUE_TIMERS/_TITLE_TASKS/_MEMORY_TASKS` | 模块级 dict/set，key 为 `execution_id` | 否（按执行隔离）；但 `_EXECUTION_LOCKS/_RESUME_LOCKS` 只 `setdefault` 从不删除 → 长期运行内存增长 | `execution/service.py:79-87,143,155-177` |
| `_SHUTTING_DOWN` | 进程级布尔 | 是（关停时影响所有用户 resume） | `execution/service.py:80,1184-1190` |
| `ExecutionScheduler` 单例 | 进程级，按 agent/user 计数 | 否（正是隔离手段）；每用户并发默认 2、全局 8 | `scheduler.py:59-160,357-368`；`config.py` 执行相关限额 |
| `ExecutionEventBroker` 单例 | 进程级，`execution_id → queues` | 否（SSE 前有 `get_execution` 鉴权） | `events.py:38-83`；`execution/router.py:171-180` |
| LangGraph checkpointer | 每事件循环一个 `AsyncSqliteSaver`，`thread_id=execution_id` | 否（按 thread 隔离）；但**所有执行共用同一条 aiosqlite 连接**，并发写串行化/锁等待风险 | `runtime/checkpoint.py:15,33-56`；`runtime/service.py:309-330` |
| `get_context_inspector` 单例 | 进程级 ring(512)，记录 `execution_id + 聚合预算`，不存正文 | 仅超管可读，且无内容；但仍暴露 execution_id 列表 | `core/context/registry.py:1-36`；`core/context/inspector.py:1-60`；`core/context/router.py:18-47` |
| `native_registry` 单例 | 进程级工具注册表，启动时注册 | 否（注册只读；执行时仍按用户权限过滤） | `tool/registry.py:96-102`；`tool/service.py:650-690` |
| 知识库 `_BACKGROUND_TASKS/_DOCUMENT_LOCKS` | 模块级，key `document_id` | 否；锁表无回收（每个文档一个锁） | `knowledge/service.py:55-64,520-525` |
| 知识库 `LocalVectorStore`/embedding provider | **每次请求实例化** | 无缓存 = 无跨用户污染，但每查询重算 embedding | `knowledge/service.py:95-118,696-760`；`embeddings.py:119-140` |
| 个人文件 `_LOCKS/_SCANNED` | key `(loop, kind, owner_id)` | 否；`_SCANNED` 使目录元数据每进程只扫一次 | `files/service.py:44-58,127-136` |
| 记忆检索 | 无缓存，SQL 过滤 `user_id`；`workspace_id` 由调用方传入 | 否，前提是调用方已授权（runtime 用 `resolve_execution_workspace` 的结果） | `memory/service.py:177-265,483-524`；`execution/service.py:1804-1812` |
| `MemoryManagementService._workspace_cache` | 实例级 dict | 每次请求新实例，无跨请求复用 | `management_service.py:99-102,619-637` |
| 会话历史 | 每执行从 DB 读 `messages`（`before_execution_id`） | 否 | `execution/service.py:1733-1750` |

**判定【已实现】**：同用户多 Session、不同用户同 Agent 并发时，运行期没有共享的 history/缓存/单例承载用户数据；LangGraph 状态按 `execution_id` 隔离。
**残余风险【部分实现】**：单连接 checkpointer 的写竞争、锁表无回收、`_SHUTTING_DOWN` 全局标记属于可观测/稳定性问题，未发现数据串用。

## 4.4 知识库/记忆各接口的归属校验（逐路由核对）

### 4.4.1 知识库（`knowledge/router.py`）

所有路由的 actor 来自 `require_permission("knowledge:read"/"knowledge:write")`（`router.py:23-151`），归属判断都在 service：

| 路由 | 校验 | 缺口 |
|---|---|---|
| `GET /knowledge-bases` | `list_bases`：**先 `SELECT` 全表，再逐条 `_base_readable`**（`service.py:318-321,120-140`） | 过滤在应用层；非超管都会把全表读进内存（性能/侧信道：只返回可见项，但全表加载） |
| `POST /knowledge-bases` | 属主=actor；name 全局唯一（`280-316`） | 名称冲突可探测他人 KB 名 |
| `GET /knowledge-bases/{id}` | `_require_base_read` → owner/public/department/grant/tenant（`183-190`） | 无 |
| `PATCH /knowledge-bases/{id}` | `_require_base_write` → **仅属主或超管**（`142-145,327-351`） | 无（已测：他人 403） |
| `DELETE /knowledge-bases/{id}` | 同上（`353-377`） | 无 |
| `POST /knowledge-bases/{id}/documents` | `_require_base_write`（`379-449`） | 文档 `access_scope` 默认继承 base；**base 后续改为 private 不会回收既有文档** |
| `GET /knowledge-bases/{id}/documents` | base read + 逐文档 `_document_readable(check_base=False)`（`451-462`） | 同上继承问题 |
| `POST /knowledge-bases/{id}/search` | 先 `get_base`，再 `search` 内部二次过滤（`95-113`；`service.py:696-760`） | 无 |
| `GET /documents/{id}` | `_require_document_read` → **`check_base=False`**（`199-210,464-467`） | **不校验所属知识库是否仍可见**；文档 public/属主/grant 即可读 |
| `GET /documents/{id}/chunks` | 同上（`518-521`） | 同缺口：可直接读切片正文 |
| `DELETE /documents/{id}` | `_document_writable`：文档属主 **或** base 属主（`176-180,469-481`） | 无 |
| `POST /documents/{id}/reprocess` | `_require_document_write`（`483-516`） | 无 |

**结论【部分实现】**：知识库层面归属校验完整；**直接按 document_id 查询的 4 个接口（GET document / GET chunks / DELETE / reprocess）不校验 base 可见性**，且文档 `access_scope` 在 base 收紧后不会级联更新（`service.py:408,430` 只在创建时定值；`update_base` 336-350 只改 base）。结果是“公开时上传的文档”在 base 变私有后仍可被他人按 ID 读到正文/切片——属于**权限回收缺口**，不是任意 ID 越权（仍需知道 document UUID）。

### 4.4.2 记忆（`memory/router.py`）

| 路由 | 校验 | 结论 |
|---|---|---|
| `GET /memories` | `get_current_user`；SQL 固定 `UserMemory.user_id == actor.user_id`（`management_service.py:105-156`） | 已实现 |
| `POST /memories` | 同上；scope 提升需 `confirm_scope` + 开关（`158-237`） | 已实现 |
| `GET /memories/stats`、`/settings`、`PUT /settings` | 仅本人 `user_id`（`74-103`；`379-446`） | 已实现 |
| `PATCH /memories/{id}`、`DELETE /memories/{id}` | `_own_memory`：`id + user_id + status='active'`，他人 → 404（`239-342,591-603`） | 已实现（已测 `test_update_conflicts_and_cross_user_is_404`） |
| `DELETE /memories`（清空） | UPDATE 限定本人（`344-377`）；`workspace_id` 需 `_require_workspace` | 已实现 |
| `GET /admin/memories/stats`、`/users` | `require_superuser`（`159-174`） | 已实现 |
| `GET /admin/memories/{user_id}` | 超管 + `purpose` 必填 + 审计 `memory.admin.read`（`176-200`） | 已实现 |
| `DELETE /admin/memories/{user_id}/{memory_id}` | 超管 + 按 user_id 限定 + 审计（`202-219`；`admin_delete_memory` 571-589） | 已实现 |

**结论【已实现】**：记忆的用户面/管理面归属校验是本次调查中最完整的一块；跨用户访问统一 404，管理面读取有用途与审计。

### 4.4.3 “直接按资源 ID 查询且不校验 owner”的其他路径

| 路径 | 事实 | 判定 |
|---|---|---|
| `/documents/{id}`、`/documents/{id}/chunks` | 只校验文档级归属，`check_base=False`（`knowledge/service.py:199-210`） | **部分实现**（见上） |
| `/executions/{id}*`、`/stream` | `_require_execution_read`：超管/属主/**持 `approvals:read_all` 者**均可读（`execution/service.py:366-377`） | 设计如此；`approver` 角色可读他人执行输入输出 |
| `/artifacts/{id}/*` | `ArtifactService._load` → `_require_read`（owner/超管/资源 grant），`artifacts.py:204-226` | 已实现 |
| `/workspaces/agents/{aid}/file-roots/{rid}/*` | `_require_agent_root`：agent grant + root ACL（`workspace/service.py:483-510`） | 已实现 |
| `/user/files?owner_id=` | 先按 owner 定位，再 `_require` 目录链 ACL（`files/service.py:233-306,326-346`） | 已实现 |
| `/file-roots/{id}/permissions` | `_directory_or_404(..., require_owner=True)`（`files/service.py` 权限段） | 已实现 |
| `/file-roots/{root_id}*`（管理端） | `_require_root_manager`：**超管直接放行**，注释却写“其他属主的根对此管理员不可见”（`workspace/service.py:496-501`） | **注释与实现不符**；超管可管理/授权他人的根 |
| `/audit-logs` | 需 `audit:logs:read`，**无按用户/租户过滤**（`audit_log/service.py:16,126-155`） | 已实现鉴权；数据面是全局的（仅超管种子授权） |
| `/context-inspector/{execution_id}` | 超管；按 execution_id 取聚合报告（`core/context/router.py:37-47`） | 已实现（无正文） |
| `admin_list(user_id)` | 不校验目标 user 是否存在（`management_service.py:559-569`）；不存在返回空列表 | 轻微，不泄漏 |

## 4.5 检索/缓存/后台任务/文件读取的隔离与“过滤时机”

| 环节 | 过滤时机 | 证据 | 判定 |
|---|---|---|---|
| 向量检索 | **召回前**：先按 base（tenant/owner/scope/grant）过滤，再按文档（ready + 文档级 ACL）过滤，最后 SQL `WHERE document_id IN (allowed)` 取 embedding | `knowledge/service.py:696-760`；`knowledge/repository.py:124-160`（`list_retrieval_rows`） | 已实现 |
| 关键词检索 | 只在已过滤的候选集上算 `keyword_overlap`（`vector_store.py:41-49,128-175`） | 同上 | 已实现 |
| 混合打分/阈值/rerank | 候选集内 | `vector_store.py:106-175`；`HeuristicReranker`（80-105） | 已实现 |
| 缓存 | **无检索缓存、无 embedding 缓存**；`LocalVectorStore` 与 provider 每请求新建 | `knowledge/service.py:95-118`；`embeddings.py:119-140`；`docs/context-engine.md:142` | 无缓存（隔离简单、成本高） |
| 后台任务（文档解析） | `asyncio.create_task(_run_processing)`，独立 session，按 `document_id` 加锁；**不带 actor、不校验归属、不占用户配额** | `knowledge/service.py:520-525,711-714` | 部分实现：任务本身可信，但知识库上传不计入 `APP_USER_STORAGE_QUOTA_MB`（仅 artifact 配额，`artifacts.py:93-110`） |
| 记忆读取 | SQL 固定 `user_id` + scope 子句；workspace 需 `share_workspace` 且 workspace_id 由**已授权**解析结果传入 | `memory/service.py:483-524`；`execution/service.py:1804-1812` | 已实现（服务层信任调用方传入的 workspace_id） |
| 记忆的“近期会话素材” | 原生 SQL 固定 `c.user_id = :user_id` | `memory/service.py:573-604` | 已实现 |
| 文件读取（workspace） | 每次工具调用前重新 `resolve_execution_workspace`（执行属主→会话→root→agent grant→ACL，任一失败返回空路径） | `workspace/service.py:172-233`；`tool/service.py:571-580` | 已实现 |
| 文件读取（个人） | `_require` 沿目录链计算 allow/deny（deny 覆盖 allow，inherit 可关闭） | `files/service.py:262-306` | 已实现 |
| 文件读取（artifact） | owner/超管/资源 grant | `artifacts.py:204-226` | 已实现 |
| 跨租户 | `tenant_id` 只在 `_base_readable` 内存判断（SQL 不过滤） | `knowledge/service.py:120-125`；`repository.list_bases` 无 tenant 条件（`repository.py:27-31`） | 部分实现（结果正确，但每次全表加载） |

**结论**【已实现】：权限过滤是**召回前**完成的（这是 README:370 的声明，代码一致）。**部分实现**：后台解析与知识库存储没有用户配额/归属前置；检索无缓存导致每次查询全量候选 + 重新 embedding。

## 4.6 管理员能看到哪些用户的知识库/记忆，能否看内容，是否有独立接口/授权/审计

| 资源 | 超管可见范围 | 能否看正文 | 独立管理接口 | 授权/审计 | 证据 |
|---|---|---|---|---|---|
| 知识库 | **全部**（`_base_readable` 超管直接 True） | **能**：`GET /documents/{id}/chunks` 返回切片全文；`GET /knowledge-bases` 列出所有库 | **无**独立 admin KB 接口（运行验证：`openapi.json` 无 `/admin/knowledge*`） | 无 purpose 门禁；读取是 GET，`AuditMiddleware` 只记录非安全方法，**不审计** | `knowledge/service.py:120-122,318-321,518-521`；`core/audit_middleware.py:17,56` |
| 记忆 | 全部用户 | **能**：`GET /admin/memories/{user_id}` 返回 `content` | **有** `/admin/memories/{stats,users,{user_id}}` | `require_superuser` + `purpose` 必填 + `memory.admin.read/delete` 审计（不含记忆正文） | `memory/router.py:159-219`；`test_memories_api.py:328-400` |
| 个人文件 | 需目录 grant 才能读他人目录（超管不自动获得 ACL） | 通过授权目录可读 | 无 admin 文件接口 | 目录授权/撤销写审计 | `files/service.py:289-306`；`files/router.py` |
| 文件根（Agent 工作区） | **全部**（`list_roots` 超管不过滤；`_require_root_manager` 超管放行） | **能**：`file_path`/`list_entries` 需 agent grant + root ACL（超管在 `can_access_resource` 直接 True） | 有管理接口 `/file-roots*` | `file_root.create` 等写审计；读取不审计 | `workspace/service.py:751-756,483-510`；`permission/service.py:479-481` |
| 执行记录 | 全部（`list_executions` 超管 `user_id=None`；`_require_execution_read` 超管放行） | 输入/输出/事件/LLM 调用 | `/executions` 复用 | 无专门审计 | `execution/service.py:855-874,366-377` |
| 审计日志 | 需 `audit:logs:read`（种子里仅 admin） | 全部日志 | `/audit-logs` | 无按用户过滤 | `audit_log/service.py:126-155` |
| 上下文预算 | 全部执行的聚合报告 | 仅统计，无正文 | `/context-inspector` | 超管 | `core/context/router.py` |

**结论【部分实现】**：
- 记忆的“管理员可见”是**受控的**（用途必填 + 审计 + 专用接口）；
- 知识库的“管理员可见”是**隐式的**（复用用户接口 + 超管旁路），**无专用接口、无用途门禁、读取不落审计**；
- 文件根管理端注释（“他人根不可见”）与实现（超管可见/可管）**不一致**；配合 `APP_WORKSPACE_ROOTS=/host-home`（`docker-compose.yml:37,42`）与 `register_local_file_root`（`workspace/router.py:244-255`），超管可把宿主任意目录注册为文件根并浏览。

## 4.7 public/department/private 共享逻辑；改为“仅个人知识库”的影响与既有共享数据处置建议

### 4.7.1 现状

| 域 | 共享模型 | 证据 |
|---|---|---|
| 知识库 | `access_scope ∈ {public, department, private}`；`tenant_id`；`department_id`；另有资源级 `ResourcePermission` 与 `AccessPolicy` 兜底 | `knowledge/models.py:19-30,50-56`；`knowledge/schemas.py:8-17`；`knowledge/service.py:120-180` |
| 文档 | 同一套 `access_scope`，**创建时从 base 继承**，之后独立 | `knowledge/service.py:408,430` |
| 记忆 | `scope ∈ {user, workspace, agent}`（不是 public/department/private）：`user` 跨 Agent、`workspace` 需 `share_workspace` + 授权工作区、`agent` 仅同 Agent | `memory/models.py:20-23,96-110`；`memory/service.py:483-524` |
| Agent | `visibility ∈ {all, selected}` + `UserAgentPermission` | `agent/models.py:38-55` |

**结论【已实现】**：public/department/private 的真实生效点只有知识库（含文档）；记忆是另一套 scope 语义；**不存在 department 级记忆**。

### 4.7.2 若改为“仅个人知识库”，受影响功能（逐项）

| 功能 | 影响 | 证据 |
|---|---|---|
| 管理端审计演示 | **直接破坏**：seed 创建 `access_scope="public"` 的 `audit-rules` 知识库并绑定审计 Agent；其他用户将检索不到 | `domain_plugins/audit/seed.py:171-205,334-341`；运行库该 KB 为 `public` |
| Agent 知识绑定校验 | `validate_bindings` 仍以 actor 权限校验；他人 Agent 绑定“个人 KB”后，运行期以**执行者**身份检索会得到空结果（静默降级） | `agent/service.py:607-618`；`knowledge/service.py:696-730`；`runtime/service.py:408-421` |
| 能力面板 `knowledge.retrieval` | 描述/可用性依赖 base 是否存在与 active，不校验运行者可见性 | `capability/service.py:474-515` |
| 资源授权/ABAC | `resource_type="knowledge_base"/"document"` 的 grant 与 `AccessPolicy` 将失去实际意义（除非保留显式共享） | `permission/service.py:436-503`；`test_knowledge.py:699-780` |
| 多租户过滤 | `tenant_id` 分支变成恒真/无用 | `knowledge/service.py:123-124` |
| 文档 API | `check_base=False` 的文档级直读会放大“遗留公开文档”问题 | `knowledge/service.py:199-210` |
| 测试 | 至少 4 个用例断言 public/department/grant 行为，需要重写 | `test_knowledge.py:497-545,699-780` |
| 普通用户端 | 当前 **`user` 角色没有 `knowledge:read`**，用户端也没有知识库页面；个人知识库要么需新增权限与界面，要么对该角色仍不可用 | `permission/service.py:72-140`；`frontend-user/src/router/index.ts:14-38` |

### 4.7.3 既有共享数据的安全处置建议（只写建议）

1. **先冻结再迁移**：迁移脚本给 `knowledge_bases/documents` 增加 `visibility`（或复用 `access_scope` 并置默认 `private`）与 `owner_scope` 快照；迁移期间把非属主读取一律降级为 403，避免“迁移窗口即泄露窗口”。
2. **不要删除共享数据**：现存 `public` 库（如 `audit-rules`）转为“平台内置库”标记（`is_system=true` 或 owner=系统账号），配套只读授权记录，保证 demo/内置 Agent 不中断；`department` 库按 `department_id` 转为显式 `ResourcePermission(subject_type='role'/'user')`。
3. **文档级回收**：一次性把 `documents.access_scope` 从 base 重新同步，并把 `_document_readable(check_base=False)` 改成 `check_base=True`（或显式 `document_scope ⊆ base_scope` 校验），堵住 4.4 的回收缺口。
4. **审计先行**：在迁移前后对超管的知识库读取补审计（`knowledge.admin.read`），并在 `/admin/knowledge-bases` 增加 purpose 参数，与记忆管理面保持一致。
5. **存量校验**：迁移后跑一次只读核对（`documents.owner_id ∉ knowledge_bases.owner_id` 且 `access_scope='private'` 的行数、`public` 行数、按 tenant/department 分组计数），作为回滚判据。
6. **兼容期开关**：保留 `APP_KNOWLEDGE_SHARING_ENABLED` 开关，默认关；文档/README 同步修改，避免“文档宣称可共享、实现已禁用”。

## 4.8 越权 / 跨用户召回 / 并发隔离测试盘点

> 全部为**静态阅读用例代码**；本次**未运行** `pytest`。README 自称“387 个后端测试通过”（`README.md:352`），本报告未验证。

### 4.8.1 已覆盖

| 关注点 | 测试文件:行 | 用例名 | 覆盖内容 |
|---|---|---|---|
| 知识库跨用户 CRUD | `backend/tests/test_knowledge.py:497` | `test_knowledge_base_crud_and_ownership` | 他人列表不可见、GET/PATCH 403、public 后可见、删除后 404 |
| 知识库 department/public/grant、检索拒绝 | `backend/tests/test_knowledge.py:699` | `test_private_department_and_explicit_grants` | 部门隔离、private 拒绝检索、KB grant 后文档列表为空、document grant 后可检索 |
| Agent 绑定校验 | `backend/tests/test_knowledge.py:783` | `test_validate_bindings` | 缺失/停用/无权限的 KB 绑定报错 |
| 记忆列表/跨用户 404/清空 | `backend/tests/test_memories_api.py:64,205,227` | `test_list_only_own_memories`、`test_update_conflicts_and_cross_user_is_404`、`test_clear_only_own_memories` | 用户面归属 |
| 记忆管理面 + 审计 | `backend/tests/test_memories_api.py:328` | `test_admin_memory_access_and_audit` | 非超管 403、purpose 必填、读取/删除写审计且不含正文 |
| 记忆 workspace/user scope | `backend/tests/test_memory_scope_api.py:150,223` | `test_user_scope_sharing_confirmation_and_patch_transitions`、`test_workspace_scope_requires_share_and_file_root_acl` | scope 提升确认、workspace ACL |
| 记忆运行时隔离 | `backend/tests/test_memory.py:18,69,115` | `test_memory_retrieval_is_user_scoped`、`test_memory_isolated_between_agents`、`test_memory_isolated_between_users` | `context_for` 层 |
| 记忆 + Agent 双维度隔离 | `backend/tests/test_multiuser_integration.py:215` | `test_memory_is_isolated_per_user_and_agent` | 真实 DB 写入/读取隔离 |
| Agent 授权后运行 | `backend/tests/test_multiuser_integration.py:122` | `test_selected_agent_requires_grant_then_runs` | visibility=selected |
| 调度并发 | `backend/tests/test_scheduler.py:34,146` | `test_agent_concurrency_limit_is_enforced_with_fifo_queue`、`test_per_user_limit_queues_but_other_users_progress` | 同一 Agent 多用户排队/推进 |
| 个人文件 ACL/穿越 | `backend/tests/test_files_acl.py:183,308` | `test_acl_read_write_deny_revoke`、`test_path_traversal_and_symlink_escape_rejected` | 目录 ACL、路径逃逸 |
| ABAC | `backend/tests/test_access_policies.py:11` | `test_abac_allow_deny_and_superuser_bypass` | allow/deny/超管旁路 |
| 数据并发写 | `backend/tests/test_concurrency_data.py:11,34` | `test_concurrent_prompt_creates_are_unique_and_persisted`、`test_concurrent_artifact_uploads_keep_separate_data` | 并发写不串数据（非 KB/记忆） |

### 4.8.2 未覆盖 / 缺口

| 缺口 | 说明 |
|---|---|
| 运行时跨用户知识召回 | 没有用例“用户 B 执行绑定了用户 A 私有 KB 的 Agent”验证召回为空/被拒 |
| 文档级权限回收 | 无“base 由 public→private 后旧文档 GET/chunks 是否仍可读”的用例（4.4 缺口未被测出） |
| 超管知识库读取门禁 | 无“超管读 KB 是否需 purpose/是否审计”的用例 |
| 记忆服务层 workspace 伪造 | `MemoryService.retrieve_items(..., workspace_id=任意)` 无直接单测证明必须由调用方授权 |
| 同 Agent 多用户**运行时**并发 | 只测了调度器计数，没有并行跑两个真实 runtime 并断言事件/消息/记忆不串（`test_multiuser_integration.py` 以队列为主） |
| 后台任务隔离 | 无文档解析任务与用户配额/归属的测试 |
| 管理端文件根越界 | 无以超管身份注册 `$HOME` 内任意目录的边界测试（`browse_directories`/`register_local_file_root`） |
| 测试执行 | **未运行**（只读调查）；上表“覆盖”仅指用例代码存在且断言方向正确 |

---

## 证据索引

| 问题 | 文件:行 | 符号 |
|---|---|---|
| 3.1 技术栈/前缀/DB | `backend/app/core/config.py:21,27,32,98,100,102,106,107,181` | `Settings.api_prefix/database_url/storage_dir/rag_chunk_size/embedding_provider/knowledge_*/worker_inline` |
| 3.1 装配 | `backend/app/main.py:38-99` | `lifespan`、`create_app`、`include_router` |
| 3.1 部署 | `docker-compose.yml:1-76`；`Makefile:1-39`；`backend/Dockerfile`；`frontend/Dockerfile:1-11`；`frontend-user/Dockerfile:1-17` | compose services、Make targets |
| 3.1 CI | `.github/workflows/push-notify.yml:1-20` | `push-notify` |
| 3.1 checkpoint | `backend/app/modules/runtime/checkpoint.py:15-56` | `_checkpointers`、`get_checkpointer` |
| 3.2 前端入口 | `frontend/src/router/index.ts:20-125`；`frontend-user/src/router/index.ts:14-38` | 路由表 |
| 3.2 API 前缀 | `frontend/src/api/client.ts:5`；`frontend-user/src/api/client.ts:5` | axios `baseURL` |
| 3.2 复用/构建 | `frontend-user/vite.config.ts:8-18`；`frontend-user/Dockerfile:6-12` | `@own/@shared/@` 别名 |
| 3.2 反代 | `frontend/nginx.conf:12-13`；`frontend-user/nginx.conf:17-19` | `location /api/` |
| 3.3 路由聚合 | `backend/app/api/v1/router.py:28-49` | `api_router.include_router` |
| 3.3 执行编排 | `backend/app/modules/execution/service.py:327,634,1178,1404,1962` | `ExecutionService`、`create_execution`、`_schedule`、`_execute`、`_apply_result_locked` |
| 3.3 调度 | `backend/app/modules/execution/scheduler.py:59,78,103,357-368` | `ExecutionScheduler`、`get_scheduler` |
| 3.3 运行时 | `backend/app/modules/runtime/service.py:337,715`；`runtime/graph.py` | `RuntimeService.run/resume`、`build_agent_graph` |
| 3.3 上下文 | `backend/app/core/context/engine.py:37`；`backend/app/modules/runtime/context.py:343,396,408` | `ContextEngine.build`、`build_initial_messages`、`render_memory_block`、`build_context_items` |
| 3.3 模型 | `backend/app/modules/model/service.py:147,238,254,276`；`model/schemas.py:14` | `ModelService`、`_provider_instance`、`stream_chat` |
| 3.4 空包/死代码 | `backend/app/modules/observability/`；`backend/app/workers/__init__.py`；`backend/app/api/dependencies.py:51` | — / `require_role` |
| 3.4 过期注释 | `backend/app/core/context/engine.py:1` vs `backend/app/modules/runtime/service.py:462-478` | `ContextEngine` |
| 3.4 两套文件 | `backend/app/modules/files/service.py:69-330`；`backend/app/modules/workspace/service.py:99-720` | `FilesService`、`WorkspaceService` |
| 3.5 建执行 | `backend/app/modules/execution/service.py:532,634,769-810` | `_resolve_conversation`、`create_execution` |
| 3.5 历史/结果 | `backend/app/modules/execution/service.py:1733,1752,1835,1962` | `_history`、`_schedule_memory_extraction`、`_schedule_conversation_title`、`_apply_result_locked` |
| 3.5 SSE | `backend/app/modules/execution/router.py:171-310`；`execution/events.py:38-83` | `stream_execution`、`ExecutionEventBroker` |
| 4.1 用户/角色 | `backend/app/modules/permission/models.py:21-155` | `User/Role/Permission/UserRole/RolePermission/ResourcePermission/AccessPolicy` |
| 4.1 认证 | `backend/app/core/security.py:24-71`；`backend/app/api/dependencies.py:19-48`；`permission/service.py:213-247` | `hash_password/decode_access_token`、`get_current_user`、`load_context` |
| 4.1 角色权限 | `backend/app/modules/permission/service.py:32-140` | `SYSTEM_PERMISSIONS/ROLE_PERMISSIONS` |
| 4.2 Agent | `backend/app/modules/agent/models.py:12-70` | `Agent/UserAgentPermission/AgentVersion` |
| 4.2 会话/执行 | `backend/app/modules/execution/models.py:27-95` | `Conversation/Message/AgentExecution` |
| 4.2 工作区/文件 | `backend/app/modules/workspace/models.py:9-34`；`backend/app/modules/files/models.py:10-55` | `FileRoot/AgentFileRoot`、`FileMetadata/DirectoryPermission` |
| 4.2 知识/记忆 | `backend/app/modules/knowledge/models.py:20-56`；`backend/app/modules/memory/models.py:76-152` | `KnowledgeBase/Document`、`UserMemory/UserMemorySettings` |
| 4.3 模块级状态 | `backend/app/modules/execution/service.py:79-87,143,155-177`；`knowledge/service.py:55-64`；`files/service.py:44-58` | `_TASKS/_EXECUTION_LOCKS/...` |
| 4.3 单例 | `core/context/registry.py:1-36`；`tool/registry.py:96-102`；`execution/events.py:71-80` | `get_context_inspector`、`native_registry`、`get_broker` |
| 4.4 知识权限 | `backend/app/modules/knowledge/service.py:120-218,318-321,696-760` | `_base_readable/_base_writable/_document_readable/_require_document_*`、`search` |
| 4.4 文档直读缺口 | `backend/app/modules/knowledge/service.py:199-210,464-467,518-521` | `_require_document_read(check_base=False)` |
| 4.4 scope 不级联 | `backend/app/modules/knowledge/service.py:327-351,408,430` | `update_base`、`upload_document` |
| 4.4 记忆上限 | `backend/app/modules/memory/router.py:31-219`；`management_service.py:105-156,239-342,591-603` | 记忆路由与 `_own_memory` |
| 4.4 执行/文件根 | `backend/app/modules/execution/service.py:366-377`；`workspace/service.py:483-510,751-756` | `_require_execution_read`、`_require_root_manager`、`list_roots` |
| 4.5 检索过滤 | `backend/app/modules/knowledge/service.py:696-760`；`knowledge/repository.py:124-160`；`vector_store.py:128-175` | `search`、`list_retrieval_rows`、`LocalVectorStore.search` |
| 4.5 无缓存 | `backend/app/modules/knowledge/embeddings.py:119-140`；`knowledge/service.py:95-118` | `create_embedding_provider` |
| 4.5 后台任务 | `backend/app/modules/knowledge/service.py:520-525,711-714` | `_schedule_processing`、`process_document` |
| 4.5 工作区解析 | `backend/app/modules/workspace/service.py:172-233`；`tool/service.py:571-580` | `resolve_execution_workspace` |
| 4.6 记忆管理面 | `backend/app/modules/memory/router.py:159-219`；`management_service.py:448-589` | `admin_stats/admin_users/admin_list/admin_delete_memory` |
| 4.6 审计中间件 | `backend/app/core/audit_middleware.py:15-95` | `_SAFE_METHODS`、`AuditMiddleware.dispatch` |
| 4.6 审计读取 | `backend/app/modules/audit_log/service.py:16,126-155` | `READ_PERMISSION`、`list_logs` |
| 4.7 scope 逻辑 | `backend/app/modules/knowledge/service.py:120-180`；`knowledge/schemas.py:8-17` | `_base_readable/_document_readable` |
| 4.7 审计 seed | `backend/app/domain_plugins/audit/seed.py:171-205,334-341` | `_ensure_knowledge` |
| 4.7 能力面板 | `backend/app/modules/capability/service.py:474-515` | `KnowledgeCapabilityProvider` |
| 4.8 测试 | 见 4.8 表 | 各用例 |

## 无法确认清单

1. **测试是否全部通过**：未运行 `pytest`（调查约定）；README:352 的“387 个后端测试通过”未经本报告验证。
2. **生产镜像与 HEAD 是否逐行一致**：容器 `enterprise-agent-platform-backend-1` 为已构建镜像，未核对镜像 digest/源码；运行验证仅用于 schema 与路由集合，不能证明容器代码 == `f387a33`。
3. **端到端用户链路**：没有普通用户凭据，未实际发一条消息验证 3.5 全链路（仅静态阅读 + `/health`/`openapi.json` 运行验证）。
4. **并发下的 SQLite 争用程度**：未做压测；`AsyncSqliteSaver` 单连接、`busy_timeout=30s` 的实际阻塞概率无法从静态代码判断。
5. **`_SCANNED` 对“外部进程写入个人目录”的可见性影响**：未运行验证，只能从 `files/service.py:127-136` 推断同进程首次扫描后不再重扫。
6. **知识库改私有的真实业务影响面**：`frontend` 管理端页面是否存在依赖 public 库的交互未逐一走查（仅核对了 API/seed/测试）。
7. **`AccessPolicy` 在生产库的实际情况**：未查询 `access_policies` 行数（本次只查了 users/KB/记忆/文件根等表）。
