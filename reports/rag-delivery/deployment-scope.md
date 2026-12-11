# 部署范围与回滚方案（阶段一核查）

- 证据快照：2026-12-10 09:28–09:35（工作区在核查期间仍在被其他 worker 修改）
- 备份目录：`reports/rag-delivery/deploy-backup-20261210-092840/`
- 本轮只读核查 + 副本演练；未构建、未部署、未重启、未改源码。

## 0. 结论（先看这里）

1. **“线上镜像构建于 12-09 12:43、落后于 HEAD”的前提已失效。** 实际运行的后端镜像
   `enterprise-agent-platform-backend:latest` = `sha256:0749a639…`，构建于 **2026-12-10 08:54:06**，
   容器于 **08:54:28** 启动，健康。它已经包含 HEAD `2f0c034` **以及 29 个未提交的后端改动**
   （双角色/个人工作区、RAG 角色与 reranker）。它**不包含**工具黑名单 API。
2. **运行库已被迁到未提交迁移 `a1b2c3d4e5f7`**（`users.role` 已收敛为 admin/user，`file_roots` 8 行含 `kind`），
   而不是 12-09 部署时的 `rag006`。12-09 11:45 的旧备份停在 `a8b9c0d1e2f3`（6 个旧角色）。
3. **两个前端镜像仍是 12-09 11:46 构建**（早于 HEAD 的 15:22 提交），不含双角色 UI、个人工作区 UI、
   工具黑名单 UI；与当前后端契约已经错位。
4. 工作区从 09:22 起持续变动（09:31 快照：**90 个已跟踪文件修改、8 个代码/文档未跟踪**；
   09:28 之后又新增了 `sandbox.py`、`capability/service.py`、`retrieval/indexer.py`、`retrieval/jobs.py` 等）。
   **现在任何构建都会把半成品带进镜像**；必须先冻结。
5. 结论：本次不是“把某个提交部署上去”，而是“给一个已上线的脏树快照补齐前端/黑名单并收口”。
   推荐范围见 §3，完整回滚依赖数据恢复（旧后端镜像已丢失，见 §5）。

## 1. 盘点事实

### 1.1 Git

| 项 | 值 |
| --- | --- |
| 分支 / HEAD | `hil` / `2f0c0349803c96fcd36c61746cd32cba55aed9a1`（2026-12-09 15:22:11 +0800） |
| HEAD 之后的新提交 | 无（HEAD 即最新提交） |
| 已跟踪修改 | 90 个文件，`+3022 / −1831`（09:31 快照） |
| 未跟踪（代码/文档） | `backend/app/modules/model/rerank.py`、`backend/migrations/versions/a1b2c3d4e5f6_dual_roles_personal_roots.py`、`backend/scripts/backfill_memory_index.py`、4 个新测试、`未完成事项.md`；09:32 后另有 `backend/scripts/memory_legacy_scope_migration.py`、`backend/tests/test_memory_index_backfill.py` |
| 迁移 head | 宿主机 `alembic heads` = `a1b2c3d4e5f7`（文件名仍为 `…e5f6`，文件内 revision 为 `e5f7`，详见文件注释） |

### 1.2 镜像与容器

| 对象 | ID | 创建/启动时间 | 备注 |
| --- | --- | --- | --- |
| backend 镜像 | `sha256:0749a6398e467174148239cab7cb34b329de41a3cffc4adc7441cd9d84918cac` | 2026-12-10 08:54:06 | 1,944,759,580 B；唯一 tag `:latest` |
| backend 容器 | `25c65b7dbdc9` | started 2026-12-10T00:54:28Z | healthy；`platform-data`→`/data`，`/home/hil`→`/host-home` |
| frontend 镜像 | `sha256:963d66518dab` | 2026-12-09 11:46:08 | 容器 12-09 12:40 启动 |
| frontend-user 镜像 | `sha256:fc518d0e033d` | 2026-12-09 11:46:30 | 容器 12-09 12:40 启动 |
| qdrant 镜像 | `qdrant/qdrant:v1.12.4`（`sha256:241edb9d7778`） | 2024-11-18 | 容器 12-09 12:41 启动；仅 `rag-net`，无宿主端口 |
| 回滚候选镜像 | `enterprise-agent-platform-rag-check:20261209`（`583f5266ba61`，12-09 10:26） | — | 完整 /app 结构，迁移目录 34 个文件；非 12-09 12:43 状态 |

**12-09 12:43 那一版后端镜像已无 tag，也未出现在 dangling 列表 → 本地不可恢复。**

### 1.3 运行库

| 项 | 值 |
| --- | --- |
| 路径 | `/data/platform.db`（卷 `enterprise-agent-platform_platform-data`） |
| 大小 | 65,470,464 B（09:28） |
| alembic revision | `a1b2c3d4e5f7`（= 未提交迁移；`alembic current` 与 `alembic_version` 一致） |
| quick_check（备份副本） | `ok` |
| 关键计数 | users 2 / agents 10 / conversations 53 / executions 150 / messages 289 / knowledge_bases 3 / documents 1 / document_chunks 7 / user_memories 92 / artifacts 22 / audit_logs 590 / jobs 74 |
| `file_roots` | 8 行，含 `kind` 列 |

### 1.4 Qdrant

- 卷：`enterprise-agent-platform_qdrant-storage`（413 files / 91 dirs，磁盘占用 6.3 MB，表观 222.9 MB）
- alias：`knowledge_chunks_v1 → knowledge_chunks_v1__g20261210010918_3e85d117`，
  `user_memories_v1 → user_memories_v1__g20261210011005_b64fbfa7`
- 备份为在线卷 tar（崩溃一致，WAL 可重放），**不是** snapshot API 产物。

## 2. 镜像内代码 vs HEAD / 工作区

方法：对镜像与工作区各 297 个 `backend/{app,migrations,scripts}` 的 `.py/.ini` 做 SHA-256 对比；
再用 `git show HEAD:<path>` 的 blob 哈希对比。不做大文件 dump。

| 对比 | 结果 |
| --- | --- |
| 镜像 vs 09:29 工作区 | **11 个文件不同**，其余 286 个一致 |
| 镜像 vs HEAD | 29 个后端文件不同（即已含双角色/个人工作区批次）；7 个文件等于 HEAD 但工作区已改（即镜像不含这批新改动） |
| 镜像内未跟踪文件 | `app/modules/model/rerank.py`、`migrations/versions/a1b2c3d4e5f6_dual_roles_personal_roots.py` **已包含且与工作区一致**；`scripts/backfill_memory_index.py`、`scripts/memory_legacy_scope_migration.py` **不存在** |

镜像相对工作区缺少的 11 个文件（09:29 时点，之后仍在增加）：
`app/api/v1/sandbox.py`、`app/core/policy.py`、`app/modules/capability/service.py`、
`app/modules/permission/repository.py`、`app/modules/permission/service.py`、
`app/modules/retrieval/indexer.py`、`app/modules/retrieval/jobs.py`、
`app/modules/tool/repository.py`、`app/modules/tool/router.py`、`app/modules/tool/schemas.py`、
`app/modules/tool/service.py`。

其中 `sandbox.py`、`capability/service.py`、`retrieval/indexer.py`、`retrieval/jobs.py`、
`tool/{repository,router,schemas}.py` 在镜像里**等于 HEAD**，说明是 08:54 之后才开始改的。

**运行中 API 证据**：`GET /openapi.json` 中 `denials` 路径数 = 0；`/api/v1/model-roles`、
`/api/v1/model-roles/{role}/probe`、`/api/v1/sandbox/run` 存在；`/health` = ok。

前端镜像特征串探测：不含 `个人工作区`、不含 `denials`；含 `generations`（RagOps）。与“11:46 构建、早于 HEAD”一致。

## 3. 本次建议部署范围

### 3.0 冻结规则（前置条件）

- 以“一个 commit”或“一个不可变树哈希”为构建输入；冻结后禁止任何 worker 再写工作区。
- 冻结时记录：`git rev-parse HEAD`、`git status --porcelain`、每个待发布文件的 SHA-256。
- 不满足冻结 → 只发前端也不安全（前端复用 `frontend/src` 组件，`frontend-user` 构建上下文是仓库根）。

### 3.1 推荐方案 A：保留已上线的双角色批次，补齐工具黑名单与前端

理由：双角色后端与 `a1b2c3d4e5f7` 已在生产生效，撤回需要同时回滚代码+数据（§5.2），成本与风险都高于继续收口。

- **后端重建（必须，否则黑名单 UI 无 API）**：包含工具黑名单批次
  `tool/{repository,schemas,service,router}.py`、`core/policy.py`、`permission/repository.py`、
  `api/v1/sandbox.py`、`capability/service.py`；其余后端保持当前镜像内容。
- **frontend / frontend-user 重建（必须）**：旧镜像早于 HEAD，已与后端契约错位。
- **迁移**：不新增可执行迁移；`a1b2c3d4e5f7` 已在库内，重建镜像只为把迁移文件带入（用于全新环境/演练）。
- **排除**：§3.3 的检索/记忆回填在途文件与文档/脚本。

### 3.2 备选方案 B：整栈回滚到 12-09 11:45 状态

需要：从 `f387a33`（或 `2f0c034` 之前的干净树）重建后端 + 恢复旧库 `a8b9c0d1e2f3` + 重放
`rag001…rag006` + 重跑 `storage_migrate` + 恢复旧前端镜像。旧后端镜像已丢，且 apt 构建受限，
不推荐在本轮做；仅作为 A 失败后的兜底。

### 3.3 明确排除（不得进入本次镜像）

| 文件 | 原因 |
| --- | --- |
| `backend/app/modules/retrieval/indexer.py`、`backend/app/modules/retrieval/jobs.py` | 09:30–09:31 仍在改（记忆回填/generation 失败语义），无冻结版本 |
| `backend/scripts/backfill_memory_index.py`、`backend/scripts/memory_legacy_scope_migration.py` | 09:32 新建，一次性运维脚本，会被 `COPY backend/scripts` 带进镜像；未验证 |
| `backend/tests/test_memory_index_backfill.py` | 与上述脚本同批，未完成 |
| `未完成事项.md`、`reports/rag-delivery/*` | 文档/证据，构建上下文不复制，但不应作为发布物 |
| 冻结后任何 mtime 变化的文件 | 构建上下文是整棵树 |

若主控决定**本轮不发黑名单**，则同时排除 `tool/*`、`core/policy.py`、`permission/repository.py`、
`api/v1/sandbox.py`、`capability/service.py` 以及前端 `ToolListView.vue`、`stores/auth.ts` 中权限码改动——
否则前端会调用不存在的 `/tools/{id}/denials`。

## 4. 逐文件清单（09:31 快照）

图例：`✅` 镜像已含当前内容；`❌` 镜像不含（等于 HEAD）；`≠` 镜像为旧/部分版本。
“决策”对推荐方案 A 而言。

### 4.1 后端应用（非测试）

| 文件 | 批次 | 镜像 | 决策 |
| --- | --- | --- | --- |
| `app/core/contracts.py` | 双角色/个人工作区 | ✅ | 保留（已上线） |
| `app/core/policy.py` | 双角色审批 + 工具黑名单 | ≠ | 随黑名单重建 |
| `app/modules/agent/service.py` | 双角色（allowed_roles admin/user） | ✅ | 保留 |
| `app/modules/execution/artifact_manager.py` | 个人工作区/归属 | ✅ | 保留 |
| `app/modules/execution/artifacts.py` | 归属校验 | ✅ | 保留 |
| `app/modules/execution/environments.py` | 个人工作区 | ✅ | 保留 |
| `app/modules/execution/service.py` | 会话绑定个人 root、审批 read_all | ✅ | 保留 |
| `app/modules/execution/tasks.py` | 审批 read_all | ✅ | 保留 |
| `app/modules/files/service.py` | 个人配额/元数据失效 | ✅ | 保留 |
| `app/modules/memory/management_service.py` | 记忆状态列表/清空、workspace 可读 | ✅ | 保留 |
| `app/modules/memory/router.py` | 记忆列表 status 参数 | ✅ | 保留 |
| `app/modules/model/rag_roles.py` | RAG 角色 reranker | ✅ | 保留 |
| `app/modules/model/schemas.py` | `provider_name` | ✅ | 保留 |
| `app/modules/model/service.py` | `provider_name` | ✅ | 保留 |
| `app/modules/permission/repository.py` | 角色收敛清理 | ≠ | 随黑名单重建 |
| `app/modules/permission/router.py` | 删除角色 CRUD | ✅ | 保留 |
| `app/modules/permission/schemas.py` | role Literal admin/user | ✅ | 保留 |
| `app/modules/permission/service.py` | SYSTEM_ROLES/权限注册重写 | ≠ | 随黑名单重建 |
| `app/modules/retrieval/roles.py` | reranker 风格/端点 | ✅ | 保留 |
| `app/modules/retrieval/indexer.py` | 记忆回填（在途） | ❌ | **排除** |
| `app/modules/retrieval/jobs.py` | 记忆回填任务（在途） | ❌ | **排除** |
| `app/modules/runtime/context.py` | workspace_personal 状态 | ✅ | 保留 |
| `app/modules/runtime/graph.py` | 个人工作区审批策略 | ✅ | 保留 |
| `app/modules/runtime/service.py` | 透传 workspace 事实 | ✅ | 保留 |
| `app/modules/tool/builtin/files.py` | 个人配额/失效 | ✅ | 保留 |
| `app/modules/tool/repository.py` | 黑名单用户查询 | ❌ | 随黑名单重建 |
| `app/modules/tool/router.py` | `/denials` GET/PUT | ❌ | 随黑名单重建 |
| `app/modules/tool/schemas.py` | `ToolDenialOut/Update` | ❌ | 随黑名单重建 |
| `app/modules/tool/service.py` | 黑名单 set/list、鉴权 | ≠ | 随黑名单重建 |
| `app/modules/workflow/engine.py` | 双角色 allowed_roles | ✅ | 保留 |
| `app/modules/workspace/models.py` | `FileRoot.kind` | ✅ | 保留 |
| `app/modules/workspace/repository.py` | 个人 root 查询 | ✅ | 保留 |
| `app/modules/workspace/schemas.py` | `FileRootKind` | ✅ | 保留 |
| `app/modules/workspace/service.py` | 个人工作区创建/授权 | ✅ | 保留 |
| `app/api/v1/sandbox.py` | 黑名单/审计经 ToolService | ❌ | 随黑名单重建（否则保持 HEAD 版本） |
| `app/modules/capability/service.py` | 移除 `tools:execute` 依赖 | ❌ | 随黑名单重建（否则保持 HEAD 版本） |

### 4.2 迁移与脚本（未跟踪）

| 文件 | 批次 | 决策 |
| --- | --- | --- |
| `backend/migrations/versions/a1b2c3d4e5f6_dual_roles_personal_roots.py` | 双角色（已在库内应用） | 保留；**任何 DB 恢复后必须能重放到 `a1b2c3d4e5f7`** |
| `backend/app/modules/model/rerank.py` | RAG reranker（镜像已含） | 保留 |
| `backend/scripts/backfill_memory_index.py` | 记忆回填（在途） | **排除** |
| `backend/scripts/memory_legacy_scope_migration.py` | 记忆 scope 数据迁移（在途，09:32 新建） | **排除** |

### 4.3 前端（管理端）

前端镜像 12-09 11:46 < HEAD 15:22 → **以下全部不在现有镜像内**，必须重建。

| 文件 | 批次 | 决策 |
| --- | --- | --- |
| `frontend/src/views/users/AdminView.vue` | 双角色（删角色管理，role 直选） | 发布 |
| `frontend/src/views/agent/AgentEditorView.vue` | 双角色（不再写 allowed_roles） | 发布 |
| `frontend/src/components/model/ModelRolesPanel.vue` | RAG 角色/embedding 维度/探测 | 发布 |
| `frontend/src/views/model/ModelView.vue` | provider_name、角色面板 | 发布 |
| `frontend/src/views/tool/ToolListView.vue` | 工具黑名单弹窗 | 仅在后端含 `/denials` 时发布 |
| `frontend/src/views/chat/WorkspaceView.vue` | 个人工作区 | 发布 |
| `frontend/src/api/platform.ts` | users 类型化 + tools denials（混合） | 随前端整体 |
| `frontend/src/types/api.ts` | UserRole/UserCreate/ToolDenialUser（混合） | 随前端整体 |
| `frontend/src/stores/auth.ts` | 权限码去掉 `tools:execute` | 与后端黑名单批次一致时发布 |
| `frontend/src/style.css` | 新面板样式 | 随前端整体 |

### 4.4 前端（用户端）

| 文件 | 批次 | 决策 |
| --- | --- | --- |
| `frontend-user/src/views/ChatView.vue` | 新会话绑定 `root_id`/个人工作区 | 发布 |
| `frontend-user/src/views/MemoryView.vue` | 记忆 status 过滤/清空范围 | 发布（依赖后端 status 参数，已在镜像） |
| `frontend-user/src/components/chat/Composer.vue` | 模型标签 provider_name | 发布（依赖 `AvailableModelOut.provider_name`，已在镜像） |
| `frontend-user/src/api/user.ts` | root_id / status 参数 | 发布 |
| `frontend-user/src/types.ts` | MemoryStatus/provider_name | 发布 |
| `frontend-user/src/style.css` | 样式 | 发布 |

### 4.5 测试（全部不入镜像，仅作发布门槛）

已修改（双角色契约同步）：`test_access_policies`、`test_agent_publishing`、`test_agents`、`test_approvals`、
`test_audit_http`、`test_audit_logs`、`test_audit_tool_integration`、`test_auth`、`test_available_models`、
`test_builtin_tools`、`test_capabilities_api`、`test_context_integration`、`test_conversation_branching`、
`test_dashboard`、`test_durable_jobs`、`test_environments`、`test_executions`、`test_fault_scenarios`、
`test_identity_data`、`test_knowledge`、`test_mcp`、`test_memories_api`、`test_memory_lifecycle`、
`test_models`、`test_personal_knowledge`、`test_policy`、`test_rag_roles`、`test_rag_storage_migration`、
`test_retrieval`、`test_sandbox_api`、`test_skill_manager`、`test_skills`、`test_tasks`、
`test_tool_gateway`、`test_tools`、`test_user_admin`、`test_workflows`、`test_workspace`。

未跟踪新增：`test_dual_role_personal_workspace_acceptance`、`test_personal_storage_sync`、
`test_personal_workspace`、`test_tool_denials`、`test_memory_index_backfill`（最后一项随在途批次排除）。

**门槛**：冻结后 `pytest -q` 全绿 + `ruff check app tests`；上一个全绿记录是 09:20 的 841 passed / 7 skipped，
但 09:20 之后工作区仍有改动，不能直接引用。

## 5. 风险

1. **生产运行的是无提交对应的脏树快照**：08:54 镜像 + 未提交迁移 `a1b2c3d4e5f7`，无法用 git 复现或二分。
   任何重建都必须以冻结树为输入，否则“回滚镜像”没有语义。
2. **旧后端镜像已丢失**：12-09 12:43 的镜像无 tag、无 dangling 层；回滚只能重建或使用
   `rag-check:20261209`（更早快照，含 `tools:execute` 旧权限模型），二者都不是精确回滚点。
3. **数据已前滚**：`a1b2c3d4e5f7` 的 downgrade 明确无法还原旧角色；线上降级会把角色语义永久改写。
   代码回滚必须伴随 DB 恢复（旧备份 `a8b9c0d1e2f3` + 重放 rag001…rag006 + storage_migrate）。
4. **前端/后端契约已错位**：旧前端仍按六角色与角色 CRUD 工作，后端已只接受 admin/user；
   管理员页面的角色操作会 4xx。用户端旧包也没有个人工作区绑定。
5. **黑名单 API 缺失**：运行镜像 openapi 无 `/denials`；若先发新前端，工具黑名单弹窗 404。
6. **在途文件会被构建带走**：`COPY backend/scripts` 会包含新增运维脚本；`COPY backend/app` 会包含
   09:28 之后的 sandbox/capability/retrieval 改动。冻结前构建 = 发布未测试代码。
7. **apt 构建不可重复**：标准 Dockerfile 访问 `deb.debian.org` 走 HTTP/1.1 被限速（历史 ~300KB/s）；
   无缓存时 LibreOffice/tesseract 层可能超时。
8. **Qdrant 备份是崩溃一致副本**：在线 tar 可能包含未 checkpoint 的 WAL；恢复后需让 Qdrant 重放并校验
   alias/collection，不能等同于 snapshot API。
9. **SQLite 备份/演练均在副本**：`source_unchanged=true`，但仍建议部署窗口内暂停写入后再做最终备份
   （当前备份取自 09:28 的在线库）。
10. **备份文件属主为 root**（无免密 sudo，无法 chown）：目录 `hil:hil`，`platform-data.tar.gz`、
    `qdrant-storage.tar.gz` 为 `root:root 644`，可读；恢复需 root 容器或 sudo。

## 6. 备份清单（`deploy-backup-20261210-092840/`）

| 文件 | 字节 | SHA-256 |
| --- | --- | --- |
| `platform.db`（SQLite backup API，`journal_mode=DELETE`，quick_check=ok） | 65,470,464 | `4c6515971229e236533eb9851ffecdca29a644ed9f8151b5e4b1ef9c37cc0cb0` |
| `platform-data.tar.gz`（`/data` 全量：files、skills、backups、密码文件） | 70,839,572 | `ea505d99658b331d2ec1a91b66b94b8acb603fc466521e28cc1ceef2fc2129dc` |
| `qdrant-storage.tar.gz`（`/qdrant/storage`，在线 tar） | 1,359,595 | `94bfddedb4a6d2b3260bc9437983e59d9aa3444b10347e612993dcdfdc91eba5` |
| `.env`（文件副本，600；内容未读取/未打印） | 188 | `ca7295798290c8c22d04cc131a682057576bba9c0a9c421f86eb8e0fc82e7d1a` |
| `docker-compose.yml` | 5,712 | `55652158dbcf47a87afed68498a7ccd7cf6553231460c1372df60429b7ace0b1` |
| `manifest.json` / `rag_verify.json` / `tree-snapshot.txt` / `image-drift.txt` / `volume-stats.txt` / `SHA256SUMS` | — | — |

注意：`platform-data.tar.gz` 内的 `platform.db` 是**在线读取的卷文件**（tar 退出码 1 = file changed），
恢复数据库只使用 `platform.db`（backup API 副本），不要用 tar 里的库文件。

## 7. 回滚步骤（本轮不执行）

### 7.1 发布前保护（必须）

```bash
docker tag enterprise-agent-platform-backend:latest      enterprise-agent-platform-backend:pre-deploy-20261210
docker tag enterprise-agent-platform-frontend:latest     enterprise-agent-platform-frontend:pre-deploy-20261210
docker tag enterprise-agent-platform-frontend-user:latest enterprise-agent-platform-frontend-user:pre-deploy-20261210
docker image inspect enterprise-agent-platform-backend:pre-deploy-20261210 --format '{{.Id}}'
# 记录到本文件/部署记录：三个 ID + 当日 DB 备份 SHA-256
```

### 7.2 镜像回滚

```bash
# 用预发布 tag 覆盖 :latest（compose 的 build 服务按 tag 复用镜像，不自动重建）
docker tag enterprise-agent-platform-backend:pre-deploy-20261210 enterprise-agent-platform-backend:latest
docker tag enterprise-agent-platform-frontend:pre-deploy-20261210 enterprise-agent-platform-frontend:latest
docker tag enterprise-agent-platform-frontend-user:pre-deploy-20261210 enterprise-agent-platform-frontend-user:latest
docker compose up -d --no-build --force-recreate backend frontend frontend-user
```

若新部署执行了迁移（本方案不应有），仅回滚镜像会让旧代码读取新 schema；此时必须走 §7.3。
`a1b2c3d4e5f7` 的 downgrade 不可用于生产（角色不可逆），不要 `alembic downgrade`。

### 7.3 数据恢复（DB）

```bash
cd /home/hil/Work/base_agent/enterprise-agent-platform
docker compose stop backend
docker run --rm -v enterprise-agent-platform_platform-data:/data \
  -v "$PWD/reports/rag-delivery/deploy-backup-20261210-092840":/backup:ro \
  --entrypoint sh python:3.12-slim -c '
    rm -f /data/platform.db-wal /data/platform.db-shm
    cp /backup/platform.db /data/platform.db
    chmod 644 /data/platform.db'
docker compose start backend
# 校验
docker exec enterprise-agent-platform-backend-1 alembic current
docker exec enterprise-agent-platform-backend-1 python -c "import sqlite3;c=sqlite3.connect('file:/data/platform.db?mode=ro',uri=True);print(c.execute('pragma quick_check').fetchone())"
```

### 7.4 数据恢复（platform-data 文件）

```bash
docker compose stop backend
docker run --rm -v enterprise-agent-platform_platform-data:/data \
  -v "$PWD/reports/rag-delivery/deploy-backup-20261210-092840":/backup:ro \
  --entrypoint sh python:3.12-slim -c '
    cd /data && tar --warning=no-file-changed -xzf /backup/platform-data.tar.gz \
      --exclude=./platform.db --exclude=./platform.db-wal --exclude=./platform.db-shm'
docker compose start backend
```

先恢复文件再恢复 DB，或只恢复缺失文件；不要用 tar 里的 `platform.db` 覆盖 §7.3 的副本。

### 7.5 数据恢复（Qdrant 卷）

```bash
docker compose stop qdrant backend
docker run --rm -v enterprise-agent-platform_qdrant-storage:/q \
  -v "$PWD/reports/rag-delivery/deploy-backup-20261210-092840":/backup:ro \
  --entrypoint sh alpine:3.22 -c 'rm -rf /q/* && tar -xzf /backup/qdrant-storage.tar.gz -C /q'
docker compose start qdrant
sleep 5
docker compose start backend
# 校验 alias 与集合：/q/aliases/data.json 应恢复为
# knowledge_chunks_v1__g20261210010918_3e85d117 / user_memories_v1__g20261210011005_b64fbfa7
```

Qdrant 启动会重放 WAL；若 `/q/aliases/data.json` 不存在，按 §1.4 的两个 generation 名重建 alias。
完整回滚到双角色之前：额外恢复 12-09 11:45 备份的 `platform.db`（`a8b9c0d1e2f3`，SHA256
`7a0651117a01db19b6a09cc3b8b8297c4487cad91d5d24019fc29cfb87651640`）与同名 `platform-data.tgz`，
再重放 rag001…rag006 并重跑 `storage_migrate`（precheck → migrate）。

## 8. 构建方案（apt 受限，本轮不执行）

1. **镜像源替换（首选）**：Dockerfile 已支持 `--build-arg DEBIAN_MIRROR`。
   `docker build --build-arg DEBIAN_MIRROR=https://mirrors.aliyun.com -f backend/Dockerfile -t … .`
   或 `https://mirrors.tuna.tsinghua.edu.cn`；保留 BuildKit uv cache，避免重复 `uv sync`。
2. **本地 .deb 预取（历史成功路径）**：宿主 `curl --http2` 预取 Dockerfile 中同一组包到 `.debs/`，
   临时 Dockerfile `COPY .debs/ /tmp/debs/` + `dpkg -i /tmp/debs/*.deb`，构建后删除临时文件。
   包集合必须与 Dockerfile 一致（libreoffice-writer/calc/impress、tesseract-ocr(-chi-sim)、poppler-utils、
   fonts-noto-cjk、libgl1、libmagic1）。
3. **代理**：构建时注入 `HTTP_PROXY/HTTPS_PROXY`（BuildKit `--build-arg`），仅影响 apt 层。
4. 构建后核对：`docker run --rm --entrypoint sh <img> -c 'command -v soffice tesseract pdftoppm'`，
   并对比 `/app/app` 哈希与冻结树一致（本报告 §2 的方法可复用）。

## 9. 本轮验证记录

| 命令 | 结果 |
| --- | --- |
| `docker image inspect` backend / frontends / qdrant | ID、创建时间、挂载如 §1.2 |
| 297 文件 SHA-256 对比（镜像 vs 工作区、镜像 vs HEAD） | 11 漂移；镜像含 29 个双角色文件；7 个文件等于 HEAD |
| SQLite backup API → `platform.db` | 65,470,464 B；`PRAGMA quick_check` = ok；revision `a1b2c3d4e5f7` |
| `scripts/rag_verify.py all`（副本，workdir=备份目录） | exit 0；`ok=true`；upgrade/downgrade −1/re-upgrade 全部 ok；`data_loss=[]`；`source_unchanged=true`；备份恢复 `digest_match=true`（storage 为空目录告警） |
| `pytest tests/test_rag_storage_migration.py -q` | 9 passed（含重复迁移后 `remaining=0` 的幂等断言） |
| `GET /health` / `GET /openapi.json` | `{"status":"ok",...}`；`denials` 路径 0 条 |
| 备份归档完整性 | `gzip -t` 两个 tar 均通过；`tar -tzf` 可列目录（platform-data 77 dirs / qdrant 91 dirs，与卷一致） |

演练临时目录 `drills/` 已在验证通过后删除；`rag_verify.json` 为结果证据（其中的临时路径已不存在）。
未执行：镜像构建、容器重启、生产卷写入、Qdrant snapshot API、生产恢复演练。

---

## 10. 阶段二执行结论（2026-12-10 10:16）

- 已按“冻结树全部”执行：`pytest` 866 passed / 7 skipped、`ruff` 通过后构建并部署。
- 新镜像：backend `sha256:a429800a…d1ee7e`、frontend `sha256:9980f515…368ca4d`、
  frontend-user `sha256:e2860396…a907c257`；旧镜像保留为 `:rollback-20261210-100648`。
- 部署后 `alembic current = a1b2c3d4e5f7`（no-op）；`/health` ok；`/tools/{id}/denials` 已存在；
  `admin/retrieval/status?probe=true` 200（Qdrant/embedding 均 ok，dim 1024）；
  `user/knowledge/search` “财务” 3 命中，`mode=vector, degraded=0`；8082/8081 均 200。
- 冻结哈希构建前后一致（仅 `.build/` 新增，已删除）。
- 与 §3.3 的偏差：本次范围指令为冻结树全部，故 `retrieval/{indexer,jobs}.py` 与
  `scripts/backfill_memory_index.py`、`scripts/memory_legacy_scope_migration.py` 进入镜像；
  **未执行**这些脚本，未做任何数据迁移。
- 剩余风险：镜像携带未运行的回填脚本；记忆索引仍依赖后续显式操作（非本次范围）；
  回滚镜像 tag 已就绪，数据回滚点见 `deploy-backup-20261210-092840/`。
