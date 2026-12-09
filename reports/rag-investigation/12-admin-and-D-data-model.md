# 第 12 节 管理端 / 用户端 知识库与长期记忆 ＋ 第 D 节 数据模型与接口清单

> 调查范围：`backend/app/modules/{knowledge,memory,permission,files,workspace,execution}`、`backend/app/api`、`frontend/src`、`frontend-user/src`、`backend/migrations/versions`、`backend/tests/test_{knowledge,memories_api,memory_scope_api}.py`。
> 基线：分支 `hil`，HEAD `f387a33`。工作区存在用户未提交改动（backend model 模块、README、frontend model 视图等），本报告未触碰；**所有行号均基于当前工作区文件**，用户后续提交可能使行号偏移。
> 方式：只读静态阅读 + 只读运行验证（本机 `curl -s GET /openapi.json`、未授权 GET 状态码、`docker ps`、`rg`、`sqlite3` 只读）。**未运行 pytest，未执行 alembic，未启动/重启服务，未读取 `.env`、数据库真实数据或任何密钥值。**
> 证据等级：E1 文档/配置；E2 源码存在；E3 源码+调用链；E4 E3+运行验证。下文“运行验证”均指本次只读 GET，不包含写入或登录。
> **验证边界**：除标注“运行验证”的条目（openapi 路由清单、未授权 401、`rg` 零命中、sqlite 只读）外，所有结论均为**静态阅读确认（E3）**；未运行 pytest、未执行迁移、未登录调用业务接口。

## 结论速览

| 问题 | 结论状态 | 一句话 |
|---|---|---|
| 12.1 页面/路由/API/权限位置 | 已实现 | 管理端有知识库与记忆页；用户端只有记忆页，无任何知识库页面/API 调用 |
| 12.2 管理端用户列表/选择器 | 部分实现 | 有 `/users` 用户列表与用户 ID 下拉；记忆有按用户聚合表；知识库没有用户维度入口 |
| 12.3 管理员能否看他人记忆 | 部分实现 | 记忆：superuser 可按用户看正文（需 purpose + 审计）；知识库：superuser 可看全部，但无按用户入口、无统计接口、读正文无 purpose 且 GET 不入审计 |
| 12.4 普通用户自助管理 | 部分实现 | 记忆可查/增/改/删/清空并有关闭自动抽取开关；个人文件可管；知识库对 `user` 角色完全不可用；聊天附件不会自动入库 |
| 12.5 真实状态与重试 | 部分实现 | 有 pending/processing/ready/failed 与重处理按钮、2.5s 轮询；无“解析中/索引中/待整理”细分，无重启恢复，无服务端状态汇总接口 |
| 12.6 前后端能力差异 | 部分实现 | 后端确有校验；但知识库管理 UI 的写按钮只按 `knowledge:write` 显示，后端还要求 owner/superuser，存在“看得到点不动”；管理端知识库内容读取无审计 |

---

## 12.1 知识库 / 长期记忆相关页面、组件、路由、API、权限检查位置

### 12.1.1 三方对照总表

| 层 | 知识库 | 长期记忆 | 证据 |
|---|---|---|---|
| 管理端页面（`frontend`，:8080） | `views/knowledge/KnowledgeView.vue`：库列表、文档上传/删除/重处理、检索测试 | `views/settings/MemoryView.vue`：个人记忆列表/统计 + superuser 管理区（全局统计、用户表、正文抽屉） | `KnowledgeView.vue:1-397`；`MemoryView.vue:1-398` |
| 管理端路由 | `/knowledge`，`meta.permission='knowledge:read'` | `/settings/memory`，**无** `meta.permission` | `frontend/src/router/index.ts:66-71`；`:54-59` |
| 管理端导航 | `MainLayout.vue:52` `knowledge:read` | `MainLayout.vue:41-44` `permission: ''` | `frontend/src/layouts/MainLayout.vue:40-52` |
| 管理端 API 客户端 | `knowledgeApi` | `memoriesApi` + `adminMemoriesApi` | `frontend/src/api/platform.ts:399-435`、`:544-577` |
| 用户端页面（`frontend-user`，:8081） | **不存在** | `views/MemoryView.vue` | `frontend-user/src/router/index.ts:30-35`；`rg -n "knowledge" frontend-user/src` 零命中 |
| 用户端路由 | **无** | `/memory`，无权限 meta | `frontend-user/src/router/index.ts:30-35`；`:42-58` 仅登录态检查 |
| 用户端 API 客户端 | **无** | `memoryApi` | `frontend-user/src/api/user.ts:301-327` |
| 后端 router | `modules/knowledge/router.py`，全部路由 `require_permission('knowledge:read'|'knowledge:write')` | `modules/memory/router.py`：用户路由 `get_current_user`；管理路由 `require_superuser` | `knowledge/router.py:20-151`；`memory/router.py:27-226` |
| 后端注册 | `api/v1/router.py:36` | `:37` 用户、`:38` 管理 | `backend/app/api/v1/router.py:28-49` |
| 服务层资源校验 | `KnowledgeService._base_readable/_base_writable/_document_readable/_document_writable` | `MemoryManagementService._own_memory/_require_workspace` | `knowledge/service.py:120-223`；`memory/management_service.py:591-664` |
| 前端权限入口 | `canWrite = auth.has('knowledge:write')` | 管理区 `isAdmin = auth.user?.is_superuser === true` | `KnowledgeView.vue:61`；`MemoryView.vue:17-18`、`:609` |

### 12.1.2 其他相关组件

- 管理端聊天/执行详情的知识引用：`frontend/src/components/KnowledgeCitations.vue`、`components/knowledgeCitations.ts`，用于 `WorkspaceView.vue:1899`、`ExecutionDetailView.vue:879`、`AuditDemoView.vue:952`。**用户端没有任何引用渲染**（`frontend-user/src` 对 `knowledge` 零命中）。
- 管理端 Agent 绑定知识库：`AgentEditorView.vue:196` 调 `knowledgeApi.listBases()`，`:633` 绑定 `config.knowledge_base_ids`；保存时后端 `AgentService` 校验绑定与读权限（`agent/service.py:607-612`）。
- 能力页的知识/记忆能力描述：`capability/service.py:472-507`（知识）、`:595-615`（记忆），只读展示，不改数据。
- 用户端文件/附件（**都不是知识库文档**）：`filesApi` 走 `/user/files`（`frontend-user/src/api/user.ts:175-230`）；聊天附件走 `/artifacts`（`:147-173`）。

### 12.1.3 权限检查发生的位置（从外到内）

| 层 | 位置 | 作用 |
|---|---|---|
| 路由依赖 | `api/dependencies.py:22-32 get_current_user`；`:35-42 require_permission`；`:45-48 require_superuser` | 所有本主题路由的认证/授权入口 |
| 权限码 | `permission/service.py:55-56` `knowledge:read/write`；`:72-138` 角色映射 | `user` 角色**不含**知识库权限（`:74-78`） |
| 资源级 ACL | `knowledge/service.py:120-145`（库可读：superuser/tenant/owner/public/department/资源授权），`:142-145`（库可写：仅 owner/superuser），`:147-181`（文档可读/可写） | 路由通过后仍会二次校验 |
| 数据级隔离 | `memory/management_service.py:117-120`、`:591-601` 所有 SQL 带 `user_id` 条件；越权即 404 | 记忆的用户隔离 |
| 查询时再过滤 | `knowledge/service.py:710-725`（只检索 active 库与 ready 文档，并逐库/逐文档判权）；`:745-751`（模型/维度/index_version 过滤） | 检索不越权 |
| 前端 | 管理端路由 meta（`router/index.ts:186-189`）、按钮 `v-if`；用户端**没有**权限 meta | 仅体验层，不是安全边界 |

运行验证（E4 仅限路由存在性与认证门槛）：
- `curl -s http://localhost:8000/openapi.json` 返回 200，实际注册了 12 个 knowledge 路由、8 个 `/memories` 路由、4 个 `/admin/memories` 路由、`/users` 系列路由。
- 未带 token：`GET /api/v1/knowledge-bases`、`GET /api/v1/memories`、`GET /api/v1/admin/memories/stats` 均返回 **401**。
- 实际注册的 admin 路由仅 `admin/memories/*`，**没有任何 `admin/knowledge*`**。

---

## 12.2 管理端是否有用户列表/用户选择器；能否复用来做“按用户展示知识库与记忆”

### 12.2.1 现状

| 能力 | 状态 | 证据 |
|---|---|---|
| 用户管理页（列表、创建、启停、角色） | 已实现 | `frontend/src/views/users/AdminView.vue:148-182`；`usersApi.list` → `GET /users`（`platform.ts:159-160`） |
| 后端用户列表接口 | 已实现 | `permission/router.py:125-130 list_users`，依赖 `require_permission('users:manage')`；`GET /users/{user_id}` `:133-139` |
| 记忆的按用户聚合列表 | 已实现 | `GET /admin/memories/users`（`memory/router.py:167-173`）→ `admin_users` 聚合 `user_memories` 并按 `User` 左连接补 username/display_name（`management_service.py:499-557`） |
| 记忆正文按用户读取 | 已实现 | `GET /admin/memories/{user_id}?purpose=`（`memory/router.py:176-199`），强制 purpose 并写审计 |
| 可复用的“用户下拉” | 部分实现 | 仅 Agent 授权抽屉临时拉全量用户：`AgentListView.vue:256-258` 调 `usersApi.list()`；**没有独立可复用组件**（`frontend/src/components/` 无 UserSelect） |
| 知识库的按用户列表/选择器/过滤 | 未实现 | `KnowledgeView.vue` 不渲染 `owner_id`，无用户筛选；`GET /knowledge-bases` 无 owner/tenant 查询参数（`knowledge/router.py:23-28`） |
| 知识库的用户维度聚合统计 | 未实现 | `knowledge/service.py` 只有单库 `document_count`（`:240`），无按 owner 统计 |

### 12.2.2 可复用性结论

- 记忆侧已形成完整可复制范式：`require_superuser` + 聚合 SQL + `purpose` 必填 + `AuditService.record`（`memory/router.py:176-199`、`memory/management_service.py:448-585`）。
- 用户列表本身可直接复用 `GET /users` 与 `AdminView` 的表格/角色选择逻辑；`usersApi.list()` 已被 Agent 授权抽屉复用（`AgentListView.vue:250-262`）。
- 知识库若要“按用户展示”，**后端缺接口**，不是前端加个筛选框就能完成；见 12.3。

---

## 12.3 管理员当前是否只能看自己的记忆；按用户展示需要新增/调整哪些接口

### 12.3.1 记忆：不是“只能看自己”，但分成两层

| 能力 | 状态 | 证据 |
|---|---|---|
| 默认 `/memories` 仅本人 | 已实现 | `memory/router.py:31-52`；SQL `UserMemory.user_id == actor.user_id`（`management_service.py:117-120`） |
| 管理员全局统计 | 已实现 | `GET /admin/memories/stats`（`memory/router.py:159-164`）→ `admin_stats`（`management_service.py:448-497`）：用户数、总数、kind/scope 分布、禁用读/写用户数 |
| 管理员按用户聚合 | 已实现 | `GET /admin/memories/users`（`:167-173`），仅返回**有 active 记忆**的用户，limit 1..500 |
| 管理员读取指定用户正文 | 已实现 | `GET /admin/memories/{user_id}`（`:176-199`）：`purpose` 为空 → `ValidationError`（实际 422）；读取前后写 `memory.admin.read` 审计，审计 details 只存 purpose，不存正文 |
| 管理员删除指定用户记忆 | 已实现 | `DELETE /admin/memories/{user_id}/{memory_id}`（`:202-223`）+ `memory.admin.delete` 审计；软删（`management_service.py:571-585`） |
| 非 superuser（即使 role=admin） | 被拒绝 | `require_superuser` 只看 `is_superuser`（`dependencies.py:45-48`）；测试断言普通用户 403（`backend/tests/test_memories_api.py:334-338`） |

**结论**：超级管理员不是“只能看自己的记忆”；superuser 可通过 `/admin/memories/*` 看任意用户正文。默认页面的个人列表仍只显示自己，属于 UI 组织方式，不是权限限制。

### 12.3.2 知识库：superuser 能看全部内容，但没有“按用户”的产品面

| 能力 | 状态 | 证据 |
|---|---|---|
| superuser 看到所有知识库 | 已实现（副作用） | `_base_readable` 首行 `if user.is_superuser: return True`（`knowledge/service.py:120-122`）；`list_bases` 先取全表再逐条过滤（`:318-321`），`repo.list_bases()` 无过滤（`repository.py:29-32`） |
| superuser 看所有文档/切片正文 | 已实现（副作用） | `_document_readable` 同样 superuser 短路（`knowledge/service.py:155-156`）；`GET /documents/{id}/chunks` 只要求 `knowledge:read`（`knowledge/router.py:136-142`） |
| 按用户筛选/聚合/统计 | 未实现 | 路由无 owner 参数；服务层无 owner 聚合；`document_count` 只有单库总数（`service.py:240`） |
| 管理员读取他人知识库内容的审计 | 部分实现（仅写） | 知识库模块自身无 `AuditService`；全局 `AuditMiddleware` **跳过所有 GET/HEAD/OPTIONS**（`core/audit_middleware.py:17,54-59`），所以读库/文档/切片不留审计；POST/PATCH/DELETE 会被泛化记录 `"{METHOD} {path}"`，但无 purpose、无“读他人内容”语义（`:72-89`） |
| purpose / 二次确认 | 未实现 | 知识库路由无 `purpose` 参数 |
| 知识库“统计展示 vs 正文读取”分权 | 未实现 | 同一个 `knowledge:read` 即可读库元数据与切片正文；superuser 无额外门槛 |

### 12.3.3 建议新增/调整的接口（未实现，仅设计）

按用户展示知识库，最小闭环（全部 `require_superuser`，正文类再加 `purpose` + 审计）：

| 建议接口 | 用途 | 数据来源/可行性 |
|---|---|---|
| `GET /admin/knowledge/stats` | 全局统计：库数、文档数、按 status 计数、失败数、切片/向量数 | `knowledge_bases`、`documents`、`document_chunks` 聚合；无需改表 |
| `GET /admin/knowledge/users?limit=&offset=` | 按 owner 聚合：username/display_name、库数、文档数、failed 数、最近更新时间 | `knowledge_bases.owner_id`、`documents.owner_id` 均有索引（`models.py:25,48`）；建议补 `documents(owner_id,status)` 复合索引 |
| `GET /admin/knowledge/users/{user_id}/knowledge-bases` | 某用户名下（owner）库列表 + 每库文档/状态计数 | `WHERE owner_id=:id`；不要复用当前“全表 + 逐库判权”的 `list_bases` |
| `GET /admin/knowledge-bases/{base_id}/documents?purpose=` | 管理员读某库文档列表 | 现有 `list_documents` 前加 purpose 校验与审计 |
| `GET /admin/documents/{document_id}/chunks?purpose=` | 管理员读切片正文 | 现有 `list_chunks` 前加 purpose 校验与审计；**不要**新增原文件下载（当前知识库没有下载路由） |
| `DELETE /admin/documents/{document_id}`（可选） | 管理员处置失败/违规文档 | 复用 `delete_document` + 审计 |

记忆侧需要的调整（接口已存在，主要是能力补齐）：

| 调整点 | 现状 | 建议 |
|---|---|---|
| `admin_list` 分页/筛选 | 固定 `limit=200`，无 offset/kind/scope（`management_service.py:559-569`；路由只传 user_id，`memory/router.py:176-183`） | 增加 `offset/limit/kind/scope`，默认上限 500 |
| 零记忆用户 | `admin_users` 只来自 `user_memories` group by（`:499-511`），无记忆用户不出现 | 需要“全量用户 + 左连接计数”，或前端直接复用 `/users` |
| 按用户统计 | 只有全局 `admin_stats` | 可加 `GET /admin/memories/users/{id}/stats` 或 `?user_id=` 过滤 |
| 专用权限码 | 仅 `is_superuser`，无 `memory:admin:read` 类权限 | 若要委派审计查看，增加独立权限码，避免把超级管理员当唯一角色 |

### 12.3.4 统计展示 vs 具体内容读取

- **记忆已区分**：`/admin/memories/stats`、`/admin/memories/users` 只返回计数与身份字段，不返回正文；正文必须 `/admin/memories/{user_id}?purpose=`，且写审计（`memory/router.py:159-199`）。
- **知识库未区分**：`list_bases` 返回 `description`、`owner_id`；`get_document`/`list_chunks` 返回正文。当前仅靠 `knowledge:read` 与 superuser 短路，无“统计可看、正文需理由”的分层。
- **性能注意**：`list_bases` 取全表后逐库调 `_base_readable`（可能触发 `policy_effect` 全策略扫描 + `resource_permissions_for` 查询，`permission/service.py:436-502`），且每个库再 `count_documents`（`knowledge/service.py:240`）。按用户展示应改为 SQL `WHERE owner_id=` + `GROUP BY`，否则用户/库一多就是 N+1。

---

## 12.4 普通用户能否查看/上传/修正/删除自己的文档与记忆；能否关闭自动记忆或自动入库

### 12.4.1 记忆：可以完整自助

| 操作 | 状态 | 证据 |
|---|---|---|
| 查看自己的记忆 | 已实现 | `GET /memories`（`memory/router.py:31-52`）；用户端页面 `frontend-user/src/views/MemoryView.vue:254-258` |
| 手动新增 | 已实现 | `POST /memories`（`:55-71`）；用户端 `MemoryView.vue:410`；`create_memory` 校验 3..300 字、kind/confidence/scope（`management_service.py:56-84,158-237`） |
| 修正（内容/类型/置信度/作用域） | 已实现 | `PATCH /memories/{id}`（`:105-122`）；用户端 `MemoryView.vue:407`；扩大作用域需 `confirm_scope`（`management_service.py:290-303`） |
| 删除单条 | 已实现 | `DELETE /memories/{id}`（`:125-131`），软删 `status='deleted'`（`:338-342`）；用户端 `MemoryView.vue:435` |
| 清空（可带 query/kind/scope/workspace/agent 条件） | 已实现 | `DELETE /memories`（`:134-151`）；软删批量（`:344-373`） |
| 统计/开关读取 | 已实现 | `GET /memories/stats`、`GET /memories/settings`（`:74-87`） |
| 关闭“自动记忆” | 已实现 | `PUT /memories/settings` 写 `write_enabled`（`:90-102`）；运行时抽取前检查（`memory/service.py:390-392`）；用户端开关 `frontend-user/src/views/MemoryView.vue:568-578` |
| 关闭“记忆读取/注入” | 已实现 | `read_enabled` 在 `context_for`（`service.py:197-199`）和 `_retrieve_items`（`:493-494`）生效；UI 开关 `MemoryView.vue:556-566` |
| 手动新增是否受 `write_enabled` 约束 | **否** | `create_memory` 不检查 `write_enabled`（`management_service.py:158-237`）。因此“关写入”只停自动抽取，手动新增仍可用；与 UI 文案“对话结束后自动提取新记忆”一致，但若用户理解为“全停写”会不符 |

补充：`share_user` / `share_workspace` 默认关闭，开启后才能创建/读取 user/workspace 作用域记忆（`memory/models.py:142-147`；`management_service.py:130-145,185-201`）。

### 12.4.2 文档：个人文件可以，知识库文档对 `user` 角色完全不可用

| 能力 | 普通用户（role=`user`） | 证据 |
|---|---|---|
| 个人文件上传/列表/下载/移动(重命名)/删除 | **可以** | `/user/files*` 依赖 `executions:read/write`（`files/router.py:29-93`），`user` 角色有这两个权限（`permission/service.py:74-78`）；用户端 UI 有上传/重命名/移动/删除/分享（`frontend-user/src/components/files/FileWorkspace.vue:281-288`、`FileExplorer.vue:199-230`） |
| 个人文件 ACL/配额 | 可以 | `files/service.py:87-101`（`users/<id>/data`）、`:263-303`（目录 ACL）、`:616-631`（配额） |
| 知识库列表/详情/文档/检索 | **403** | 所有知识库路由要求 `knowledge:read/write`（`knowledge/router.py:23-151`），`user` 角色没有（`permission/service.py:74-78`） |
| 上传知识库文档 | **403** | `POST /knowledge-bases/{id}/documents` 要求 `knowledge:write`（`knowledge/router.py:68-83`），且服务层要求库 owner/superuser（`knowledge/service.py:388,191-197`） |
| 修正知识库文档内容 | **未实现（任何角色）** | 只有 `POST /documents/{id}/reprocess`（重新解析已存文件，`router.py:145-151`；`service.py:483-516`），没有 PATCH 文档内容/替换文件；要改只能删除重传 |
| 删除自己的知识库文档 | 仅 developer/owner 可 | `DELETE /documents/{id}` 要求 `knowledge:write` + `_document_writable`（owner 或库 owner 或 superuser，`service.py:176-181,469-481`） |
| 用户端知识库页面 | **不存在** | `frontend-user/src` 对 `knowledge` 零命中（`rg` 运行验证） |

### 12.4.3 自动入库：不存在

- 聊天附件走 `/artifacts`，只做文件保存与预览，不调用 `KnowledgeService.upload_document`（`execution/artifacts.py:122-144`；全仓 `upload_document` 调用点只有 HTTP 路由 `knowledge/router.py:81` 与审计演示 seed `domain_plugins/audit/seed.py:202`，无聊天/个人文件自动入库）。
- 个人文件 `/user/files` 与知识库 `documents` 是两套表/两套存储键，无同步任务（`files/models.py`、`knowledge/models.py` 无交叉引用）。
- 因此“自动入库开关”**未实现**，也就谈不上关闭；只能在知识库页显式上传。

---

## 12.5 是否显示解析中/索引中/已完成/失败/待整理真实状态；有无重试入口

### 12.5.1 真实状态字段

| 状态族 | 取值 | 存储/接口 | UI 展示 | 证据 |
|---|---|---|---|---|
| 知识库 | `active` / `disabled` | `knowledge_bases.status`；`KnowledgeBaseOut.status` | “已停用”标签 | `knowledge/models.py:31`；`schemas.py:9,53`；`KnowledgeView.vue:468-470` |
| 文档 | `pending` / `processing` / `ready` / `failed` / `deleted` | `documents.status`；`DocumentOut.status` | 等待处理 / 处理中 / 就绪 / 失败 / 已删除 | `knowledge/models.py:57`；`schemas.py:10,71`；`KnowledgeView.vue:92-100` |
| 记忆 | `active` / `deleted` | `user_memories.status`；`MemoryOut.status` | 列表只查 active，不展示状态列 | `memory/models.py:110-112`；`management_service.py:117-120`；`schemas.py:25` |

**结论**：
- “解析中/索引中”没有拆成两个状态。`process_document` 先把 `status` 置 `processing`，在同一个任务里完成解析→切片→向量化，成功置 `ready`（`service.py:530-611`）。因此 `processing` = 解析+索引合并阶段，`ready` = 两者都完成。
- “待整理”**未实现**：知识库无该状态；记忆自动抽取后直接 `active`，没有待确认/待整理队列（`memory/service.py:343-362`），手动扩大作用域才要求 `confirm_scope`。
- 失败原因落 `documents.error`（最多 2000 字符，`service.py:600-606`），管理端在文件名下红字显示（`KnowledgeView.vue:541`）。
- `deleted` 虽在枚举/查询条件中（`knowledge/schemas.py:10`、`service.py:203,216,536,620`），但代码**从不把文档置为 `deleted`**；删除走物理 `db.delete(document)`（`service.py:469-481`）。因此该状态实际不可达。

### 12.5.2 重试入口

| 能力 | 状态 | 证据 |
|---|---|---|
| 文档重处理 API | 已实现 | `POST /documents/{id}/reprocess`，要求 `knowledge:write`（`knowledge/router.py:145-151`） |
| 重处理行为 | 已实现 | 读旧文件 → 写入新版本文件 `knowledge/{id}/{v+1}.ext` → 删旧切片 → 新 `DocumentVersion` → `status=pending` → 重新调度（`service.py:483-516`） |
| 管理端按钮 | 已实现 | “重处理”在非 `pending/processing` 时显示（失败/就绪都可点），`KnowledgeView.vue:263-275,564-574` |
| 自动重试 | 未实现 | 无重试计数/退避；失败即终态，需人工点重处理 |
| 崩溃/重启恢复 | 未实现 | 处理是进程内 `asyncio.create_task`（`service.py:525-528`），启动只恢复执行任务（`main.py:66` `recover_stale_executions`），**没有**文档 `pending/processing` 恢复逻辑；重启后需人工重处理 |
| 旧版本文件清理 | 未实现 | 重处理写入新 key，但不删除旧版本文件（`service.py:490-515`），存储会累积 |

### 12.5.3 轮询接口

| 项 | 实现 |
|---|---|
| 初始列表 | `GET /knowledge-bases/{base_id}/documents`（`router.py:86-92`） |
| 单文档状态轮询 | `GET /documents/{document_id}`（`router.py:118-124`）；管理端每 **2500ms** 对 `pending/processing` 文档并发请求（`KnowledgeView.vue:165-215`） |
| 状态汇总接口 | **无**；顶部“就绪/处理中”数量由当前已加载列表在前端计算（`KnowledgeView.vue:63-69`），不是服务端全量统计 |
| SSE/WebSocket | **无**文档状态推送；执行事件有 SSE，但知识库处理没有 |
| 轮询停止条件 | 列表无 `pending/processing` 时停止（`KnowledgeView.vue:165-170`） |

---

## 12.6 前端与后端能力差异清单；“前端隐藏 ≠ 权限控制”

### 12.6.1 差异清单

| # | 前端行为 | 后端真实能力/校验 | 差异性质 | 证据 |
|---|---|---|---|---|
| 1 | 知识库“新建/编辑/删除/上传”按 `knowledge:write` 显示 | 路由要 `knowledge:write`，服务层还要求 `base.owner_id == user` 或 superuser | **看得到点不动**：developer 对他人库显示按钮 → 403 | `KnowledgeView.vue:61,474-477,508-519`；`service.py:142-145,191-197` |
| 2 | 知识库列表不显示 `owner_id`、无用户筛选 | superuser 的 `list_bases` 返回所有库（含他人、含 disabled） | **前端信息不足**，不是越权；管理员看不到“这是谁的库” | `KnowledgeView.vue:450-478`；`service.py:120-122,318-321` |
| 3 | 知识库没有切片查看入口 | `GET /documents/{id}/chunks` 存在 | 前端未暴露只读能力 | `knowledge/router.py:136-142`；`platform.ts:426-427` 定义但全前端无调用 |
| 4 | 上传只传 `file` | 后端支持 `metadata`、`access_scope` 表单字段 | 前端无法设置单文档元数据/范围，只能继承库范围 | `platform.ts:412-420`；`knowledge/router.py:73-83`；`service.py:408-411` |
| 5 | 记忆管理区仅 `is_superuser` 显示 | `require_superuser` 只看 `is_superuser` | 一致；但 role=`admin` 且非 superuser 的用户两边都没有入口 | `MemoryView.vue:18,609`；`dependencies.py:45-48`；`permission/service.py:299` |
| 6 | 记忆“写入”开关文案=“对话结束后自动提取新记忆” | 只拦运行时 `add_fact/extract_and_store`；`POST /memories` 手动新增不受限 | 语义差：关写入≠禁止一切写入 | `MemoryView.vue:568-578`；`memory/service.py:294-296,390-392`；`management_service.py:158-237` |
| 7 | 记忆“读取”开关关闭后列表仍可看 | 只影响运行时注入/检索，不影响 `/memories` 列表 | 设计如此，但 UI 未说明“仅影响对话注入” | `MemoryView.vue:556-566`；`memory/service.py:197-199,493-494`；`management_service.py:105-156` |
| 8 | 管理端记忆页不提供开关编辑，只显示状态标签 | 后端有 `PUT /memories/settings` | 管理端少一个自助设置入口（需去用户端） | `MemoryView.vue:455-480`；`platform.ts:558`（`settings()` 定义但未被页面调用） |
| 9 | 用户端完全没有知识库入口 | `user` 角色无 `knowledge:read/write`；即使库里是 `public` 也先被权限依赖拦截 | 双层关闭：不是“前端隐藏”，后端也拒绝 | `frontend-user/src` 零命中；`permission/service.py:74-78`；`knowledge/router.py:23-28`；`service.py:127-128` |
| 10 | 用户端聊天不展示知识引用 | 后端发出 `knowledge_retrieved` 事件（含 citations）并在输出写入 `output_payload.knowledge_citations` | **用户看不到来源**；管理端三处有引用组件 | `frontend-user/src` 无 `KnowledgeCitations`；`runtime/service.py:559-562,675-684,898`；`WorkspaceView.vue:1899` |
| 11 | 管理端文档状态靠前端轮询与自行计数 | 后端只给单文档/单库列表，无汇总接口 | 多标签页/大数据量下计数只代表已加载页 | `KnowledgeView.vue:63-69,165-215`；`knowledge/router.py:86-124` |
| 12 | 记忆删除后前端立即移除 | 后端是软删，保留 tombstone 防止自动抽取复活 | 行为一致，但“彻底删除/导出”未实现 | `MemoryView.vue:257-282`；`management_service.py:338-342`；`memory/models.py:24` |

### 12.6.2 后端是否真的校验

**是，主路径都有后端校验**，不是只靠前端隐藏：

- 每个知识库路由都有 `Depends(require_permission(...))`（`knowledge/router.py` 全文），服务层再做 owner/scope/ACL 二次校验（`service.py:120-223`）。
- 每个记忆用户路由都有 `get_current_user`，SQL 强制 `user_id`，跨用户访问返回 404（`management_service.py:591-601`；测试 `test_memories_api.py:205-226`）。
- 管理员记忆接口 `require_superuser`，正文读取强制 `purpose` 并审计（`memory/router.py:176-199`；测试 `test_memories_api.py:328-374`）。
- 用户文件接口按 owner/目录 ACL 校验（`files/router.py:29-93`；`files/service.py:289-303`）。

**但仍有真实缺口**：

1. **知识库管理员读取（GET）无审计、无 purpose**：superuser 打开任意库/文档/切片都不留痕；写操作只有全局中间件的泛化 `"{METHOD} {path}"` 记录，无 purpose 语义，也无“统计/正文”分层。这是与记忆侧最大的治理差异。
2. **知识库没有按用户的产品接口**：虽然 superuser 能看全部，但无法按 owner 过滤、统计、导出；前端也没有 owner 展示。
3. **`knowledge:write` 与 owner 的双重条件在前端只表达了一半**：按钮显示逻辑不含 owner，导致 403 体验；不是安全漏洞，但会误导。
4. **普通用户被整体挡在知识库之外**：`public`/`department` 范围对 `user` 角色没有意义，因为权限依赖先拒绝。若产品要求普通用户使用公共知识库，需要给 `user` 角色补 `knowledge:read` 或新增用户侧只读路由（并保留服务层 access_scope 校验）。
5. **role=admin 但 `is_superuser=false`**：拥有全部权限码，却不能进 `/admin/memories/*`；前端也不显示管理区。若组织用“admin 角色”而非布尔超级管理员，会造成能力断层。

---

# D. 数据模型与接口清单（仅结构，不含真实数据）

## D.1 相关数据库表、关键字段、关联、唯一约束/索引

> 下列以 ORM（`backend/app/modules/*/models.py`）与迁移脚本逐项核对；“一致性”指**结构形状**，运行库实际 schema 见文末“无法确认清单”。

| 表 | 关键字段 | 关联 | 唯一约束 / 索引 | ORM ↔ 迁移一致性 |
|---|---|---|---|---|
| `knowledge_bases` | `id` PK(36)；`name`(120)；`description` Text；`owner_id`(36)；`tenant_id`(64, 默认 default)；`department_id`(64, 可空)；`access_scope`(16, 默认 private)；`status`(16, 默认 active)；`embedding_model`(120, 默认 hash-384)；`index_version`(64, 默认 1)；`chunk_size`(int, 900)；`chunk_overlap`(int, 120)；`created_at/updated_at` | `owner_id`→users.id **无 FK**；`documents.knowledge_base_id`→本表 FK CASCADE | UNIQUE(`name`)；INDEX(`owner_id`)、(`tenant_id`)、(`department_id`) | 一致；`index_version` 迁移有 `server_default='1'`，ORM 仅 Python `default`（`cfa7…:24-44`、`f7c1…:21-32`；`models.py:20-35`） |
| `documents` | `id` PK；`knowledge_base_id`(36)；`owner_id`(36)；`department_id`(64)；`tenant_id`(64)；`filename`(255)；`content_type`(120)；`size`(int)；`storage_key`(500)；`status`(16, 默认 pending)；`version`(int, 1)；`error` Text；`metadata` JSON（ORM 属性 `doc_metadata`）；`access_scope`(16, private)；时间戳 | FK `knowledge_base_id`→`knowledge_bases.id` ON DELETE CASCADE | INDEX(`knowledge_base_id`)、(`owner_id`)、(`department_id`)、(`tenant_id`)、(`knowledge_base_id`,`status`)、(`owner_id`,`access_scope`) | 一致；`status/access_scope/version` 迁移无 server_default，ORM 为 Python 默认（`cfa7…:85-111`；`models.py:38-61`） |
| `document_versions` | `id` PK；`document_id`(36)；`version`(int)；`storage_key`(500)；`size`(int)；`checksum`(64)；`created_by`(36, 可空)；`created_at` | FK `document_id`→`documents.id` CASCADE | UNIQUE(`document_id`,`version`)；INDEX(`document_id`) | 一致（`cfa7…:159-173`；`models.py:64-80`） |
| `document_chunks` | `id` PK；`document_id`(36)；`knowledge_base_id`(36)；`version`(int)；`chunk_index`(int)；`content` Text；`char_count`(int)；`metadata` JSON（ORM `chunk_metadata`）；`created_at` | FK `document_id`→`documents.id` CASCADE；`knowledge_base_id` **无 FK**（冗余便于检索过滤） | UNIQUE(`document_id`,`version`,`chunk_index`)；INDEX(`document_id`)、(`knowledge_base_id`)、(`document_id`,`version`)、(`knowledge_base_id`,`document_id`) | 一致；唯一约束由 `5c27…:28-29` 后补（`cfa7…:140-157`；`models.py:83-104`） |
| `embedding_records` | `id` PK；`chunk_id`(36)；`model`(120)；`dim`(int)；`index_version`(64, 默认 1)；`vector` JSON 数组；`created_at` | FK `chunk_id`→`document_chunks.id` CASCADE | UNIQUE + INDEX(`chunk_id`)（一条切片一个向量） | 一致；`index_version` 同样迁移有 server_default、ORM 仅 Python 默认（`cfa7…:175-186`、`f7c1…:21-32`；`models.py:107-122`） |
| `user_memories` | `id` PK；`user_id`(36)；`agent_id`(36, 可空)；`scope`(16, 默认 agent)；`workspace_id`(36, 可空)；`source_agent_id`(36)；`source_session_id`(36)；`status`(16, active)；`importance`(float, 0.5)；`summary` Text；`revision`(int, 1)；`scope_key`(64)；`kind`(24, fact)；`content` Text；`fingerprint`(64, sha256)；`conversation_id`(36)；`confidence`(float, 0.6)；时间戳 | `workspace_id` 逻辑指向 `file_roots.id`，**无 FK**；`user_id/agent_id` **无 FK**；`scope_key` 由 `scope`+workspace/agent 派生 | UNIQUE(`user_id`,`scope_key`,`fingerprint`)；INDEX(`user_id`)、(`agent_id`)、(`conversation_id`)、(`user_id`,`scope`,`agent_id`)、(`user_id`,`scope`,`workspace_id`)；CHECK `ck_user_memory_scope`（user 无 agent/workspace；workspace 必须有 workspace_id 且无 agent；agent 无 workspace） | 一致（最终态）；约束经 `c3d4`→`e9f0`→`e4f5` 三次改写（`c3d4…:27-46`、`e9f0…:25-36`、`e4f5…:60-104`；`models.py:50-127`） |
| `user_memory_settings` | `user_id` PK(36)；`read_enabled` bool(默认 true)；`write_enabled` bool(默认 true)；`share_user` bool(默认 false)；`share_workspace` bool(默认 false)；时间戳 | `user_id` **无 FK** | PK(`user_id`) | 一致；表由 `d5e6…:23-41` 建，`share_*` 由 `e4f5…:106-112` 加（`models.py:130-147`） |
| `users`（管理端用户列表/记忆用户名） | `id` PK；`username` UNIQUE；`display_name`；`is_active`；`is_superuser`；`role`(16)；`department_id`(64)；`tenant_id`(64)；`email`；`password_hash`；`storage_quota_bytes`；`last_login_at` | `user_roles`/`role_permissions` 多对多 | UNIQUE+INDEX(`username`)；INDEX(`role`) | 与本主题仅弱关联（无 FK），`memory/admin_users` 用 `User.id` 左连接补名字（`models.py:20-38`；`management_service.py:512-519`） |
| `file_roots`（workspace 作用域） | `id` PK；`name` UNIQUE；`description`；`owner_id`；`storage_path` UNIQUE | `agent_file_roots` 关联 agent；`user_memories.workspace_id` 逻辑引用本表 | UNIQUE(`name`)、UNIQUE(`storage_path`)；INDEX(`owner_id`) | 一致（`workspace/models.py:9-21`；`e2f3…:24-50`） |

### D.1.1 迁移链与一致性说明

- 知识库：`cfa7c53d3554` 建 5 张表 → `5c27a2d57d53` 加切片唯一约束 → `f7c1a2b3d4e5` 给 `knowledge_bases`、`embedding_records` 加 `index_version`。与当前 ORM 最终态一致。
- 记忆：`c3d4e5f6a7b8` 建 `user_memories`（`uq_user_memory_fingerprint`）→ `e9f0a1b2c3d4` 加 `agent_id`、改唯一键为 `(user_id,agent_id,fingerprint)` → `e4f5a6b7c8d9` 加 scope/workspace/status/importance/summary/revision/scope_key、回填为 `agent:<id|legacy>`、删旧唯一键、建 `(user_id,scope_key,fingerprint)` + CHECK + 两个复合索引；同日 `d5e6f7a8b9c0` 建 `user_memory_settings`，`e4f5` 再加 `share_*`。与 ORM 最终态一致。
- 两个**迁移风险**（静态阅读，未执行）：
  1. `c3d4` 开头若发现 `user_memories` 已存在则直接 `return`（`c3d4…:21-25`）。若该库是旧 memory-only 分支且缺少 `uq_user_memory_fingerprint`，后续 `e9f0` 的 `drop_constraint` 可能失败；脚本注释已承认该分支差异。
  2. `e4f5` 的 downgrade 会把 scoped 唯一键收回 `(user_id,agent_id,fingerprint)`，可能因数据冲突失败；注释已声明“fail loudly”（`e4f5…:12-15`）。
- **ORM 与迁移的细微差异**：`knowledge_bases.index_version`、`embedding_records.index_version` 迁移带 `server_default='1'`，ORM 只有 Python `default='1'`；`documents.status/access_scope/version`、`user_memories.scope_key` 同样是 Python 默认。只要写入都走 ORM，行为一致；直接 SQL 插入会因 NOT NULL 无默认而失败（`scope_key`、`status` 等）。

## D.2 向量集合/索引文件位置与命名、关联 ID

| 项 | 事实 |
|---|---|
| 向量存储 | **没有独立向量库/索引文件**。向量以 JSON 数组存于 `embedding_records.vector`，一条 `document_chunks` 对应一条 `embedding_records`（`chunk_id` 唯一）（`models.py:107-122`；`service.py:579-588`） |
| 关联 ID | `embedding_records.chunk_id` → `document_chunks.id` → `document_id` → `documents.id` → `knowledge_base_id` → `knowledge_bases.id` |
| 检索方式 | 每次查询从 DB 取候选行（`KnowledgeRepository.list_retrieval_rows`，`repository.py:139-164`），在进程内用 `LocalVectorStore.search` 做 cosine + keyword 暴力打分（`vector_store.py:106-173`），**无持久化索引、无 collection 名、无 ANN** |
| 索引身份 | 由 `knowledge_bases.embedding_model` + `index_version` 与 `embedding_records.model/dim/index_version` 共同约束；库/记录与当前 Provider 不一致会报错或过滤（`service.py:635-694,728-751`；`embeddings.py:119-137`） |
| 默认 Provider | `hash`：`HashEmbeddingProvider`，名称 `hash-<dim>`（默认 384），`index_version` 取配置（默认 1）（`embeddings.py:32-68`；`config.py:106-117`） |
| 复杂度 | 对“授权库 + ready 文档 + 模型/维度匹配”的全部切片线性扫描；无分页/近似检索（`vector_store.py:146-154`） |

## D.3 文件存储目录结构与命名规则

存储根：`APP_STORAGE_DIR`，默认 `./data/files`（`config.py:31-33`），Compose 内挂载为 `/data/files`（`docker-compose.yml:11`）。

| 对象 | 键/路径规则 | 证据 |
|---|---|---|
| 知识库原文件 | `knowledge/{document_id}/{version}{扩展名}`；上传 v1，重处理写 v+1 | `knowledge/service.py:413-415,490-493` |
| 聊天附件/生成物 | `artifacts/{artifact_id}{扩展名}`；新版本用新 artifact_id | `execution/artifacts.py:122-127,168-171` |
| 个人文件空间 | `users/{owner_id}/data/`（虚拟根）、`users/{owner_id}/profile/`；DB 只存相对 `virtual_path` | `files/service.py:87-101`；`files/models.py:20-32` |
| 托管文件根 | `file_roots/{root_id}/`（相对存储根）；也允许 `APP_WORKSPACE_ROOTS` 下的绝对路径 | `workspace/service.py:519-542,725-745` |
| 安全约束 | `LocalFileStorage._path` 强制 `relative_to(root)`，拒绝路径穿越；个人文件 `safe_target/safe_entry` | `storage/local.py:18-24`；`files/service.py:102-109` |
| 清理语义 | 删除库/文档会删 DB 行与对应存储键（尽力而为）；**重处理不删旧版本文件** | `knowledge/service.py:353-375,469-481,490-515` |

## D.4 相关 API 路由表

前缀：`/api/v1`（`main.py:96`，`settings.api_prefix`；两个前端 `client.ts:5` 均为 `/api/v1`）。认证依赖列中的“登录”=`get_current_user`（Bearer JWT），权限函数见 `api/dependencies.py:35-48`。

### D.4.1 知识库（`backend/app/modules/knowledge/router.py`，无 router 前缀）

| 方法 | 路径 | 认证/权限依赖 | 服务层校验 | 行号 |
|---|---|---|---|---|
| GET | `/knowledge-bases` | `require_permission('knowledge:read')` | `list_bases` 逐库 `_base_readable` | 23-28 |
| POST | `/knowledge-bases` | `require_permission('knowledge:write')` | 名称唯一、department 规则 | 31-37 |
| GET | `/knowledge-bases/{base_id}` | `knowledge:read` | `_require_base_read` | 40-46 |
| PATCH | `/knowledge-bases/{base_id}` | `knowledge:write` | `_require_base_write`（owner/superuser） | 49-56 |
| DELETE | `/knowledge-bases/{base_id}` | `knowledge:write` | `_require_base_write` + 级联删文档/版本/切片 | 59-65 |
| POST | `/knowledge-bases/{base_id}/documents` | `knowledge:write` | `_require_base_write` + 库 active + 大小/类型 | 68-83 |
| GET | `/knowledge-bases/{base_id}/documents` | `knowledge:read` | `_require_base_read` + 逐文档可读 | 86-92 |
| POST | `/knowledge-bases/{base_id}/search` | `knowledge:read` | `get_base` + `search` 内库/文档/模型/版本校验 | 95-115 |
| GET | `/documents/{document_id}` | `knowledge:read` | `_require_document_read`（deleted→404） | 118-124 |
| DELETE | `/documents/{document_id}` | `knowledge:write` | `_require_document_write` + 硬删 | 127-133 |
| GET | `/documents/{document_id}/chunks` | `knowledge:read` | `_require_document_read` | 136-142 |
| POST | `/documents/{document_id}/reprocess` | `knowledge:write` | `_require_document_write` + 版本+1 重建 | 145-151 |

### D.4.2 长期记忆（`backend/app/modules/memory/router.py`，前缀 `/memories`）

| 方法 | 路径 | 认证/权限依赖 | 服务层约束 | 行号 |
|---|---|---|---|---|
| GET | `/memories` | `get_current_user` | SQL `user_id=当前`；scope 开关/workspace ACL | 31-52 |
| POST | `/memories` | `get_current_user` | 内容 3..300、kind/confidence/scope、去重、share/confirm | 55-71 |
| GET | `/memories/stats` | `get_current_user` | 仅本人聚合 | 74-79 |
| GET | `/memories/settings` | `get_current_user` | 无行时返回默认开、share 关 | 82-87 |
| PUT | `/memories/settings` | `get_current_user` | upsert 四开关 | 90-102 |
| PATCH | `/memories/{memory_id}` | `get_current_user` | `_own_memory`；扩大 scope 需 confirm+share | 105-122 |
| DELETE | `/memories/{memory_id}` | `get_current_user` | `_own_memory`；软删 | 125-131 |
| DELETE | `/memories` | `get_current_user` | 按条件批量软删（仍限本人） | 134-151 |

### D.4.3 管理端记忆（同文件，前缀 `/admin/memories`）

| 方法 | 路径 | 认证/权限依赖 | 额外约束 | 行号 |
|---|---|---|---|---|
| GET | `/admin/memories/stats` | `require_superuser` | 全局计数，无正文 | 159-164 |
| GET | `/admin/memories/users` | `require_superuser` | 仅“有 active 记忆”的用户，limit 1..500 | 167-173 |
| GET | `/admin/memories/{user_id}` | `require_superuser` | `purpose` 必填（空→422）；写 `memory.admin.read` 审计；无分页 | 176-199 |
| DELETE | `/admin/memories/{user_id}/{memory_id}` | `require_superuser` | 校验记忆属于该 user；软删；写 `memory.admin.delete` 审计 | 202-223 |

### D.4.4 用户目录（`backend/app/modules/permission/router.py`，`users_router`）

| 方法 | 路径 | 认证/权限依赖 | 用途 | 行号 |
|---|---|---|---|---|
| GET | `/users` | `require_permission('users:manage')` | 用户列表（可复用为用户选择器数据源） | 125-130 |
| GET | `/users/{user_id}` | `users:manage` | 单用户 | 133-139 |
| POST | `/users` | `users:manage`（创建 admin 还要求 actor 是 superuser） | 建用户 | 142-148 |
| PATCH | `/users/{user_id}` | `users:manage`（改角色/超管/配额/状态限 superuser） | 改用户 | 151-158 |
| GET | `/roles` | `roles:manage` | 角色列表 | 161-166 |
| GET | `/permissions` | `roles:manage` | 权限码列表 | 188-193 |

运行验证：以上路径均出现在本机 `/openapi.json`；未带 token 的知识库/记忆接口返回 401。管理端未注册任何 `admin/knowledge*` 路由。

## D.5 管理端与用户端各自的调用入口

| 端 | 入口 | 调用链 |
|---|---|---|
| 管理端 :8080 | `/knowledge` | `KnowledgeView.vue` → `knowledgeApi`（`platform.ts:399-435`）→ 上表 D.4.1 |
| 管理端 :8080 | `/settings/memory` | `MemoryView.vue` → `memoriesApi`（`platform.ts:544-559`，个人）＋ `adminMemoriesApi`（`:561-577`，superuser）→ D.4.2/D.4.3 |
| 管理端 :8080 | `/users` | `AdminView.vue` → `usersApi`（`platform.ts:159-170`）→ D.4.4 |
| 管理端 :8080 | Agent 编辑 | `AgentEditorView.vue:196` → `knowledgeApi.listBases()`；保存后 `AgentService.validate_bindings`（`agent/service.py:607-612`） |
| 用户端 :8081 | `/memory` | `MemoryView.vue` → `memoryApi`（`user.ts:301-327`）→ D.4.2（仅本人） |
| 用户端 :8081 | 聊天附件 | `ChatView.vue` → `artifactsApi.upload`（`user.ts:147-153`）→ `POST /artifacts`（`execution/router.py:409-416`，`executions:write`）；**不入知识库** |
| 用户端 :8081 | `/files` | `FilesView`/`FileExplorer` → `filesApi`（`user.ts:175-230`）→ `/user/files*`（`files/router.py:29-93`） |
| 用户端 :8081 | 知识库 | **无入口、无 API 调用**（全目录零 `knowledge` 命中） |

---

## 证据索引

| 问题 | 文件:行 | 符号/事实 |
|---|---|---|
| 12.1 | `frontend/src/router/index.ts:66-71` | `/knowledge` + `knowledge:read` |
| 12.1 | `frontend/src/router/index.ts:54-59` | `/settings/memory` 无 permission |
| 12.1 | `frontend/src/layouts/MainLayout.vue:40-52` | 记忆/知识库导航权限 |
| 12.1 | `frontend/src/views/knowledge/KnowledgeView.vue:61` | `canWrite = auth.has('knowledge:write')` |
| 12.1 | `frontend/src/views/settings/MemoryView.vue:17-18,609` | `isAdmin` + 管理区 |
| 12.1 | `frontend-user/src/router/index.ts:18-35` | 用户端仅 chat/files/memory |
| 12.1 | `frontend-user/src/views/MemoryView.vue:474-489,551-604` | 记忆开关保存 |
| 12.1 | `frontend-user/src/api/user.ts:301-327` | `memoryApi` |
| 12.1 | `backend/app/modules/knowledge/router.py:23-151` | 12 个知识库路由 + 权限依赖 |
| 12.1 | `backend/app/modules/memory/router.py:27-223` | `/memories`、`/admin/memories` |
| 12.1 | `backend/app/api/v1/router.py:36-38` | 三个 router 注册 |
| 12.1 | `backend/app/api/dependencies.py:22-48` | 登录/权限/superuser |
| 12.1 | `backend/app/modules/permission/service.py:55-56,72-138` | 权限码与角色 |
| 12.1 | `backend/app/modules/knowledge/service.py:120-223` | 库/文档读写下限 |
| 12.2 | `backend/app/modules/permission/router.py:125-130` | `GET /users` |
| 12.2 | `frontend/src/views/users/AdminView.vue:148-182` | 用户管理加载 |
| 12.2 | `frontend/src/views/agent/AgentListView.vue:250-262` | 复用 `usersApi.list()` 做用户下拉 |
| 12.2 | `backend/app/modules/memory/management_service.py:499-557` | `admin_users` 聚合 |
| 12.2 | `frontend/src/views/knowledge/KnowledgeView.vue:450-478` | 不展示 owner/无筛选 |
| 12.3 | `backend/app/modules/memory/router.py:159-223` | 管理端统计/用户/正文/删除 |
| 12.3 | `backend/app/modules/memory/management_service.py:448-585` | `admin_stats/admin_users/admin_list/admin_delete` |
| 12.3 | `backend/tests/test_memories_api.py:328-374` | superuser 读取 + purpose + 审计断言 |
| 12.3 | `backend/app/modules/knowledge/service.py:120-122,318-321` | superuser 看全部库 |
| 12.3 | `backend/app/modules/knowledge/service.py:155-156` | superuser 看全部文档 |
| 12.3 | `backend/app/modules/knowledge/repository.py:29-32,61-73` | 全表/单库查询，无 owner 过滤 |
| 12.3 | `rg AuditService backend/app/modules/knowledge`（0 命中）；`backend/app/core/audit_middleware.py:17,54-59` | 知识库模块无业务审计；全局中间件跳过 GET，写操作仅泛化记录 |
| 12.4 | `backend/app/modules/memory/router.py:31-151` | 本人 CRUD/清空/设置 |
| 12.4 | `backend/app/modules/memory/management_service.py:158-237,338-373` | 手动增/软删（不检查 write_enabled） |
| 12.4 | `backend/app/modules/memory/service.py:197-199,294-296,390-392,493-494` | read/write 开关生效点 |
| 12.4 | `backend/app/modules/permission/service.py:74-78` | `user` 角色无 knowledge 权限 |
| 12.4 | `backend/app/modules/files/router.py:29-93` | 个人文件 CRUD |
| 12.4 | `backend/app/modules/files/service.py:87-101` | `users/<id>/data|profile` |
| 12.4 | `backend/app/modules/execution/artifacts.py:122-144` | 附件只存 artifacts，不入库 |
| 12.4 | `backend/app/modules/knowledge/service.py:388-449,483-516` | 上传/重处理，无内容 PATCH |
| 12.5 | `backend/app/modules/knowledge/schemas.py:9-10` | 库/文档状态枚举 |
| 12.5 | `backend/app/modules/knowledge/models.py:31,57` | status 列 |
| 12.5 | `backend/app/modules/knowledge/service.py:530-611` | processing→ready/failed 单阶段 |
| 12.5 | `backend/app/modules/knowledge/service.py:525-528` | 进程内 asyncio 任务 |
| 12.5 | `backend/app/main.py:66` | 启动仅恢复 stale executions |
| 12.5 | `frontend/src/views/knowledge/KnowledgeView.vue:92-100,165-215,263-275` | 状态映射、2.5s 轮询、重处理 |
| 12.5 | `backend/app/modules/knowledge/router.py:118-124,145-151` | 单文档查询/重处理 |
| 12.5 | `backend/app/modules/memory/models.py:110-112` | 记忆仅 active/deleted |
| 12.6 | `backend/app/modules/knowledge/service.py:142-145,191-197` | 写操作 owner 限制 |
| 12.6 | `frontend/src/views/knowledge/KnowledgeView.vue:474-477,508-519` | 写按钮仅按权限码显示 |
| 12.6 | `frontend/src/api/platform.ts:426-427` | chunks API 定义但无调用 |
| 12.6 | `backend/app/modules/knowledge/router.py:73-83` | 后端支持 metadata/access_scope |
| 12.6 | `frontend/src/api/platform.ts:412-420` | 上传只发送 file |
| 12.6 | `frontend/src/views/settings/MemoryView.vue:455-480` | 管理端只显示开关状态 |
| 12.6 | `backend/app/modules/memory/router.py:176-199` | purpose + 审计 |
| 12.6 | `backend/app/modules/files/service.py:289-303` | 文件 owner/ACL 校验 |
| 12.6 | `frontend-user/src` 无 `KnowledgeCitations`；`backend/app/modules/runtime/service.py:559-562,898` | 引用事件/输出存在，用户端不渲染 |
| D.1 | `backend/app/modules/knowledge/models.py:20-122` | 5 张知识库表 |
| D.1 | `backend/app/modules/memory/models.py:76-147` | 2 张记忆表 |
| D.1 | `backend/migrations/versions/cfa7c53d3554_knowledge_skills_mcp.py:24-186` | 知识库建表 |
| D.1 | `backend/migrations/versions/5c27a2d57d53_approval_keys_and_chunk_uniqueness.py:28-29` | 切片唯一约束 |
| D.1 | `backend/migrations/versions/f7c1a2b3d4e5_knowledge_index_version.py:21-32` | index_version |
| D.1 | `backend/migrations/versions/c3d4e5f6a7b8_user_memories.py:21-46` | 记忆初表 |
| D.1 | `backend/migrations/versions/e9f0a1b2c3d4_memory_agent_scope.py:25-36` | agent 作用域 |
| D.1 | `backend/migrations/versions/e4f5a6b7c8d9_memory_scopes.py:60-112` | scope/check/索引/share |
| D.1 | `backend/migrations/versions/d5e6f7a8b9c0_user_memory_settings.py:21-41` | 记忆开关表 |
| D.2 | `backend/app/modules/knowledge/vector_store.py:106-173` | 无索引、进程内暴力检索 |
| D.2 | `backend/app/modules/knowledge/repository.py:139-164` | 检索候选 SQL |
| D.2 | `backend/app/modules/knowledge/embeddings.py:32-68,119-137` | hash provider/index_version |
| D.3 | `backend/app/core/config.py:32` | `storage_dir=./data/files` |
| D.3 | `backend/app/modules/knowledge/service.py:413-415,490-493` | `knowledge/<doc>/<ver><ext>` |
| D.3 | `backend/app/modules/execution/artifacts.py:123,170` | `artifacts/<id><ext>` |
| D.3 | `backend/app/modules/files/service.py:87-101` | `users/<id>/data|profile` |
| D.3 | `backend/app/modules/workspace/service.py:725` | `file_roots/<root_id>` |
| D.4 | `backend/app/modules/knowledge/router.py`（各行号见 D.4.1） | 12 路由 |
| D.4 | `backend/app/modules/memory/router.py`（各行号见 D.4.2/D.4.3） | 12 路由 |
| D.4 | `backend/app/modules/permission/router.py:125-193` | 用户/角色/权限 |
| D.4 | `/openapi.json` 实际抓取（运行验证） | 路由存在、未授权 401、无 admin/knowledge |

## 无法确认清单

1. **运行库真实 schema 与 alembic 版本**：本地 `data/platform.db` 与 `backend/data/platform.db` 均为 **0 字节**；容器内 `/data/platform.db`（volume `platform-data`）未读取（只允许 `docker ps`，未 `docker exec`）。因此 D.1 的 ORM↔迁移一致性是**静态核对**，未对真实库执行 `PRAGMA table_info`/`alembic current`。
2. **实际 `.env` 配置**：未读取 `.env`；只参考 `config.py` 默认值与 `.env.example`。存储根、Embedding Provider、`max_upload_mb` 等运行时实际值无法确认。
3. **真实用户数据**：未查询任何用户、记忆、知识库、文档、切片行；无法确认是否存在跨用户共享、孤儿行、重复 scope_key、失败文档积压。
4. **未运行测试**：按只读约束未跑 pytest；`test_memories_api.py`、`test_knowledge.py` 的结论为静态阅读其断言，不代表本次执行通过。
5. **前端页面实际渲染**：未登录、未在浏览器操作；状态标签、轮询、抽屉行为来自 SFC 静态阅读，未做 UI 实测。
6. **异步处理在多进程/重启后的真实表现**：代码显示无知识库任务恢复、无重试退避；未通过重启容器复现，也未验证生产是否另有外部 worker（`main.py:38-41` 明确本构建必须 `worker_inline=true`）。
7. **管理端知识库权限在生产角色的实际分布**：未读取角色/用户表；`role=admin` 但 `is_superuser=false` 的组合是否存在、占比多少，无法确认。
8. **是否有未合并分支已实现 admin knowledge**：仅检查当前 HEAD 与工作区；用户未提交改动未触碰，其他分支未调查。
