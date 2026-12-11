# 企业 Agent 平台 知识库 / 长期记忆 / RAG 架构调查报告

> 调查基线：仓库 `/home/hil/Work/base_agent/enterprise-agent-platform`，分支 `hil`，HEAD `f387a33`（`f387a339395bfd1196c9d89720a1909801487bf3`，2026-12-08，merge `origin/rain`）。
> 只读声明：本次为只读调查汇总。未修改业务代码、未运行迁移、未启停服务、未运行 pytest、未读取 `.env`/密钥、未导出真实用户内容。工作区存在用户未提交改动（`backend/app/modules/model/*`、`core/enums.py`、`openai_compatible.py`、`README.md`、前端 model 视图等），各分报告均按现状阅读、未触碰。
> 本文由 6 份分报告汇总，所有结论可回溯到分报告中的 `路径:行号` 证据；文中“详见 03 §4.4”指 `reports/rag-investigation/03-architecture-and-04-identity.md` 的第 4.4 小节。状态词仅用：已实现 / 部分实现 / 未实现 / 无法确认。
> 编号图例：03 → 03-architecture-and-04-identity.md；05 → 05-files-06-knowledge.md；07 → 07-rag-08-memory.md；09 → 09-memory-maintenance.md；10 → 10-context-11-jobs.md；12 → 12-admin-and-D-data-model.md。

---

## A. 项目现状摘要

### A.1 实际技术栈

| 层 | 事实 | 证据 |
|---|---|---|
| 后端 | FastAPI + Starlette 中间件 + Pydantic v2 | `backend/pyproject.toml:4-33`；`backend/app/main.py:73-99` |
| ORM / 迁移 | SQLAlchemy 2 async + Alembic（`render_as_batch`） | `backend/pyproject.toml:6-10`；`backend/migrations/env.py:31-57` |
| Agent 运行时 | LangGraph + `langgraph-checkpoint-sqlite`（checkpoint 与业务库同一 SQLite 文件、独立连接） | `runtime/graph.py`；`runtime/checkpoint.py:15-56` |
| 模型接入 | 自研 `ModelGateway`，provider 仅 `mock` / `openai_compatible` / `local` | `model/schemas.py:14`；`infrastructure/model_gateway/` |
| Embedding | 独立于聊天模型的全局 Provider：`hash` 离线哈希 / OpenAI 兼容 `/embeddings` | `knowledge/embeddings.py:119-138` |
| 数据库 | SQLite（`aiosqlite`）为默认且唯一被代码支持的方言；`asyncpg` 仅在依赖中，代码路径硬编码 SQLite | `core/config.py:27`；`runtime/checkpoint.py:22-30` |
| 前端 | Vue 3.5 + TS + Vite + Element Plus + Pinia；管理端 `frontend/`、用户端 `frontend-user/`（别名复用 `frontend/src`） | `frontend/package.json:2-40`；`frontend-user/vite.config.ts:8-18` |
| 部署 | docker compose：backend + 两个 nginx 静态前端；单进程 inline worker（`worker_inline=false` 启动即失败） | `docker-compose.yml:1-76`；`main.py:38-41` |
| CI | 仅 `push-notify.yml`（ntfy 通知），无测试/构建流水线 | `.github/workflows/push-notify.yml:1-20` |

### A.2 已运行能力（仅代码可证实）

1. **认证与授权**：scrypt 口令 + HS256 JWT（`sub=user.id`）+ RBAC + 资源级 ACL + ABAC；`get_current_user`/`require_permission`/`require_superuser`（`security.py:24-71`；`api/dependencies.py:19-48`）。
2. **Agent 运行时**：LangGraph 图、工具回环、审批中断、SSE 事件流、执行超时/取消/排队、模型级重试、工具幂等重放（`runtime/graph.py`；`execution/service.py:1404-1620`；`execution/scheduler.py:59-201`）。
3. **知识库入库**：上传 → `documents(status=pending)` → 进程内异步解析/切片/Embedding → `document_chunks` + `embedding_records`（向量存 JSON 列）（`knowledge/service.py:379-611`）。
4. **RAG 注入**：每次执行开始按 `user_text` 检索一次，按 base/文档权限先过滤，再余弦+关键词打分、阈值、可选相邻合并，注入 system prompt `## Retrieved Knowledge` 与 `[K#]`，发 `knowledge_retrieved` 事件并持久化 citations（`runtime/service.py:409-421,519-563,673-686`）。
5. **长期记忆**：执行成功后异步抽取（LLM + 规则校验）→ `user_memories` 指纹去重写入；执行开始时按 `user_id + scope` 检索并注入 L0（600 token 上限）；用户端/管理端完整 CRUD，管理端读取强制 `purpose` + 审计（`execution/service.py:1564-1832`；`memory/service.py:267-571`；`memory/router.py:31-223`）。
6. **统一上下文引擎**：`ContextEngine` + `ContextBudgetManager` + `ContextInspector`，字符级 token 估算、输出拟合、LLM 压缩、确定性裁剪、硬上限、工具结果 20k 截断/阶段预算/落盘；在首轮、每次模型调用、workflow 节点三处接入（`core/context/*`；`runtime/graph.py:783-792`）。
7. **文件与工作区**：个人文件空间（`users/<id>/data`，目录 ACL + 配额 + 路径穿越防护）、Agent 文件根（`file_roots` + `agent_file_roots`）、聊天附件（`artifacts`，配额）。
8. **运维底座**：审计中间件（变更请求、脱敏、限 4000 字符）、SQLite 在线备份/恢复（DB + storage + manifest）、启动时执行恢复（stale → failed）。

### A.3 主要缺口（按严重度）

| # | 缺口 | 影响 | 依据 |
|---|---|---|---|
| 1 | 无向量库/ANN，向量以 JSON 存业务表，检索时全量候选进内存暴力打分 | 语料增长后延迟/内存线性恶化，无分页/上限 | 7.4、11.4 |
| 2 | 更换 embedding 模型或提升 `index_version` 后，`knowledge_bases` 该字段无更新入口，即使逐文档 reprocess 也无法修复 → 检索持续 422 | 运维级阻断，绑定该库的 Agent 全部执行失败 | 7.3、7.7 |
| 3 | 知识检索异常没有被 try/except 保护，异常冒泡使整次执行 `failed`（记忆侧有保护） | 一次检索故障 = 一次对话失败，无降级 | 7.7 |
| 4 | 文档索引、记忆抽取、会话标题全部是进程内 `asyncio.create_task`，无持久 job/worker/重试；重启后 `processing` 文档无恢复 | 任务丢失、文档永久卡 `processing`，只能人工 reprocess | 7.7、10.8、11.1、11.4 |
| 5 | 长期记忆是“按内容指纹去重的追加日志”：无写前召回、无合并/冲突/过期/归档、无整理任务 | 矛盾事实长期共存，600 token 预算被碎片摊薄 | 9.1–9.5、9.9 |
| 6 | 普通用户端无知识库：`user` 角色无 `knowledge:read/write`，无“个人知识库”概念，聊天附件不自动入库 | 个人知识库改造需新增权限、路由、页面与数据归属 | 6.1、6.7、12.4 |
| 7 | 权限回收缺口：`GET /documents/{id}`、`/chunks` 用 `check_base=False`，且文档 `access_scope` 不随 base 收紧级联；管理员读知识库无 `purpose`/审计 | base 变私有后旧文档仍可按 ID 读正文；管理员读取不留痕 | 4.4、4.6、12.3 |
| 8 | 图片仅 OCR（Tesseract），知识库图片不走视觉；默认镜像未装 `tesseract`/`poppler`/`libreoffice`；HTML/JSON/代码无解析器 | 图片/扫描件/旧 Office 在默认容器不可用，无图表理解 | 5.2、5.3 |

### A.4 调查范围与方法

- **静态阅读**：后端全部相关模块（`modules/{knowledge,memory,files,workspace,execution,runtime,permission,agent,tool,skill}`、`core/context`、`infrastructure/{database,storage,model_gateway}`）、Alembic 迁移、测试用例代码、两个前端路由/视图/API 封装、compose/Makefile/Dockerfile。
- **只读运行验证**（仅 1 份分报告执行）：`/health`、`docker ps`、`/openapi.json`、未授权 GET 401、一次只读 `sqlite3` 行数统计（见 F.1 冲突说明）。
- **未做**：pytest、alembic/迁移、服务启停、端到端对话、浏览器 UI 操作、`.env` 读取、真实数据导出、压测。

---

## B. 功能确认矩阵

> 状态：已实现 / 部分实现 / 未实现 / 无法确认。每格保留 1–2 个最关键证据；论证见对应小节。

| 编号 | 调查项 | 实现状态 | 代码依据（路径:行号/符号） | 实际行为 | 缺口与风险 |
|---|---|---|---|---|---|
| 3.1 | 仓库形态、技术栈、DB、部署 | 已实现 | `core/config.py:27`；`docker-compose.yml:1-76` | FastAPI+SQLAlchemy2 async+Alembic+SQLite+LangGraph；Vue 双前端；compose 三服务，单进程 inline worker | 仅 SQLite 方言；无测试/构建 CI；`worker_inline=false` 启动即失败（详见 03 §3.1） |
| 3.2 | 管理端与用户端入口 | 已实现 | `frontend/src/router/index.ts:20-125`；`frontend-user/src/router/index.ts:14-38` | 两端共享同一后端 `/api/v1`；管理端全功能，用户端仅 chat/files/memory | 用户端 nginx 无路径白名单，管理接口网络可达，仅靠 RBAC（03 §3.2） |
| 3.3 | 模块职责清单 | 已实现 | `api/v1/router.py:28-49`；各 `modules/*/service.py` | 权限/Agent/模型/运行时/执行/工作区/文件/知识/记忆/上下文/调度均有实现 | `observability/`、`workers/` 为空包；`require_role` 死代码（03 §3.3） |
| 3.4 | 重复实现/旧模块/未接入 | 部分实现 | `core/context/engine.py:1`（过期注释）；`workflow/engine.py:629-700` | 两套文件系统、两套上下文代码、两套执行入口并存；workflow 不注入记忆 | workflow `agent_id=""` 记忆写入后正常 Agent 读不到；文件根无向量隔离（03 §3.4） |
| 3.5 | 消息→模型→持久化调用链 | 已实现 | `execution/service.py:634,1404,1962`；`runtime/service.py:337` | 建执行→调度→runtime→图→落 assistant 消息→SSE 回放；后台标题/记忆派生 | 静态链路完整未端到端运行；锁表只增不删（03 §3.5） |
| 4.1 | 用户表/角色/认证/当前用户 | 已实现 | `permission/models.py:21-155`；`api/dependencies.py:19-48` | scrypt 口令 + HS256 JWT；身份只取 JWT `sub`；RBAC+资源 ACL+ABAC | `user` 角色只有 executions/approvals，无 knowledge（03 §4.1） |
| 4.2 | Agent/Session/工作区/文件/知识库/记忆与用户关联 | 部分实现 | `knowledge/models.py:23`；`execution/service.py:700-710` | 各实体带 `owner_id/user_id`；记忆有 `scope_key` 命名空间 | 全部 `String(36)` 无 users FK；KB name 全局唯一；workflow 记忆命名空间不可见（03 §4.2） |
| 4.3 | 同用户多 Session/不同用户同 Agent 并发隔离 | 部分实现 | `execution/service.py:79-87`；`runtime/checkpoint.py:15-56` | 无跨用户 history/缓存；checkpoint 按 `execution_id` 隔离 | 锁 dict 不回收；所有执行共用一个 aiosqlite 连接；`_SHUTTING_DOWN` 全局（03 §4.3） |
| 4.4 | 知识库/记忆各接口归属校验 | 部分实现 | `knowledge/service.py:199-210`；`memory/management_service.py:591-603` | 记忆用户面/管理面校验最完整（跨用户 404）；KB 列表逐条过滤 | 文档直读/切片 `check_base=False`；base 收紧不级联文档；KB 名冲突侧信道（03 §4.4） |
| 4.5 | 检索/缓存/后台任务/文件读取隔离与过滤时机 | 部分实现 | `knowledge/service.py:696-760`；`repository.py:124-160` | 召回前按 base/文档过滤再取向量；记忆 SQL 固定 `user_id` | 无检索/embedding 缓存；后台解析不占配额、不带 actor；tenant 仅内存判断（03 §4.5） |
| 4.6 | 管理员可见范围/能否看正文/接口/审计 | 部分实现 | `memory/router.py:159-219`；`knowledge/service.py:120-122,518-521` | 记忆管理面 purpose+审计；KB 超管全可见含切片正文 | 无 `/admin/knowledge*`；KB 读取不审计无 purpose；超管可注册宿主目录为文件根（03 §4.6） |
| 4.7 | public/department/private 共享逻辑与改个人库影响 | 已实现 | `knowledge/models.py:19-30`；`service.py:120-180` | 共享模型真实生效于知识库+文档；记忆是 user/workspace/agent 另一套语义 | 改“仅个人库”会破坏 audit seed demo、Agent 绑定、grant/ABAC、多租户分支（03 §4.7） |
| 4.8 | 越权/跨用户召回/并发隔离测试盘点 | 部分实现 | `tests/test_knowledge.py:497,699`；`tests/test_memories_api.py:205` | 用例覆盖 CRUD 越权、记忆跨用户 404、调度并发、文件穿越、ABAC | 无“运行时跨用户召回/文档权限回收/超管 KB 门禁”用例；全部未运行（03 §4.8） |
| 5.1 | 附件/上传是否同入口、路径、所有者、配额、大小、类型 | 部分实现 | `execution/artifacts.py:41-65,76-144`；`knowledge/service.py:379-449` | 四条独立链路；统一 50MB；仅附件/个人文件计配额 | 工作区/知识库不计配额；无 magic 校验（仅旧 Office 签名）；附件无删除接口（05 §5.1） |
| 5.2 | 各文件类型真实解析能力 | 部分实现 | `parsers.py:401-432,446-526`；`backend/Dockerfile:1-35` | PDF 文本层/DOCX/XLSX/TXT/MD/CSV 可用；图片仅 Tesseract OCR；旧 Office 走 soffice | HTML/JSON/代码不支持；扫描 PDF 仅“全页无文本”才 OCR；默认镜像无 tesseract/poppler/libreoffice（05 §5.2） |
| 5.3 | 图片能否直传多模态、视觉/OCR/图表、消息携带 | 部分实现 | `runtime/service.py:190-294`；`model/schemas.py:93-101` | `vision_enabled`+`supports_vision`+格式/大小/数量满足时以 data URI 挂用户消息 | 仅聊天附件；无独立视觉 Provider、无图表理解/图片转 Markdown；KB 图片只 OCR（05 §5.3） |
| 5.4 | 图片传输形式、协议、能力检测字段 | 已实现 | `execution/service.py:581-583`；`core/contracts.py:59-67` | base64 data URI + OpenAI `image_url` block；checkpoint 中 Fernet 加密 | 仅 openai_compatible/mock/local；bmp/tiff 在白名单但不在 `vision_formats`（05 §5.4） |
| 5.5 | 统一解析器接口/结果字段/原件保留 | 部分实现 | `parsers.py:107-116,582-606` | `parse_document → ParsedDocument(text,sections,metadata)`；页码/章节在 section.metadata；原件 `storage_key` 全保留 | 无 parser version/错误状态字段；citation 未提升 page/section；无文件 ID（05 §5.5） |
| 5.6 | 本轮参与、解析/索引用步、未完成时如何答 | 部分实现 | `runtime/context.py:247-274`；`knowledge/service.py:413-448,720-727` | 附件只进资源清单+`[附件]` 标记，需模型调 `platform_read_artifact`；KB 入库异步 | 索引未完成静默排除，聊天不提示；附件不自动全文注入（05 §5.6） |
| 5.7 | 自动入库/手动入库/仅本轮使用 | 部分实现 | `knowledge/router.py:68-83`；`frontend-user/src/router/index.ts:4-40` | 仅手动上传入 KB；附件作用域=本 execution + 显式 `artifact_ids` | 无自动入库（也就无开关）、“加入知识库”入口；普通用户无 KB 选择（05 §5.7） |
| 5.8 | 哈希去重/解析重试/恶意文件/穿越/修正/删除联动 | 部分实现 | `knowledge/service.py:469-516`；`files/paths.py:12-59` | 路径穿越防护完整；删除级联+尽力删存储；手动 reprocess | checksum 只记录不去重；无自动重试/死信/杀毒；无切片修正 API；附件无删除（05 §5.8） |
| 6.1 | 知识库模型、每用户数量、注册自动创建 | 部分实现 | `knowledge/models.py:20-35`；`service.py:280-316` | KB/Document/Version/Chunk/Embedding 五表；创建无数量限制 | 无注册自动建库、无“个人知识库”；KB name 全局唯一；`user` 角色无权限（05 §6.1） |
| 6.2 | 知识库/文档/切片/文件/权限表字段、索引、外键、ORM | 已实现 | `knowledge/models.py:20-122`；`cfa7c53d3554:24-189` | 5 表齐全，CASCADE + 唯一约束 + 复合索引 | `chunks.knowledge_base_id` 无 FK；`index_version` 迁移有 server_default、ORM 仅 Python 默认（05 §6.2） |
| 6.3 | Agent 绑定方式、不绑定能否检索、是否自动选个人库 | 部分实现 | `agent/schemas.py:58-66`；`runtime/service.py:409-420` | 绑定存快照 JSON `knowledge_base_ids`；未绑定 → 检索跳过（发布 warning） | 无绑定关联表；无自动个人库；用户不能在单次执行选库（05 §6.3） |
| 6.4 | 文档入库完整链（解析→切片→Embedding→向量写入） | 已实现 | `knowledge/service.py:545-598`；`vector_store.py:106-173` | 上传→pending→后台 parse/chunk/embed→chunks+embedding 同事务提交 | 无独立向量库；向量即 JSON 行（05 §6.4） |
| 6.5 | 切片策略/长度/重叠/表格/代码/层级/来源引用 | 部分实现 | `chunking.py:30-151`；`core/config.py:100-101` | 900/120 字符切分、表格行保护、section 元数据、相邻合并 | 无 token/语义/代码感知切分；无父子层级；citation 无页码（05 §6.5） |
| 6.6 | 更新/重建/删除/失败恢复/重复上传/一致性 | 部分实现 | `knowledge/service.py:327-351,483-516` | reprocess 增版本重建；删库/文档级联；chunk 与向量同事务 | 改 chunk_size 不重建；先删 chunk 再解析无回退；重复上传新建 Document；无批量重建/重启恢复（05 §6.6） |
| 6.7 | 普通用户管理界面与管理员端展示 | 部分实现 | `KnowledgeView.vue:448-697`；`frontend-user/src/router/index.ts:4-40` | 管理端库/文档/检索测试/2.5s 轮询完整 | 用户端无 KB 页面/API；前端上传类型比后端窄；chunks 接口前端未调用（05 §6.7） |
| 6.8 | public/department/private 是否真实；能否无损私有化 | 已实现 | `knowledge/schemas.py:8`；`service.py:120-181` | public(同 tenant)/department/private 真实生效；PATCH 可改 scope | 无 DB ENUM/CHECK；文档 scope 不随 base 级联；superuser 永远可读；文档直读缺口（05 §6.8） |
| 7.1 | RAG 是否真正接入 Agent 推理 | 部分实现 | `runtime/service.py:409-421`；`runtime/context.py:202-224` | 每次执行开始按 `user_text` 检索一次，注入 `## Retrieved Knowledge` + `[K#]` | 无检索工具/二次检索/查询改写；异常不降级；预算裁空后 prompt 无提示（07 §7.1） |
| 7.2 | Embedding Provider 是否独立于聊天模型 | 已实现 | `knowledge/embeddings.py:119-138`；`core/config.py:98-105` | 由全局 Settings 构造，与 model_configs 无关；OpenAI 兼容 + 离线 hash | 维度不校验（首次调用覆盖）、30s 超时硬编码、无分批；api_key 为明文环境变量（07 §7.2） |
| 7.3 | 视觉/Embedding/Reranker 独立配置与换模型重建 | 部分实现 | `model/service.py:221-224`；`knowledge/service.py:98-102,635-694` | 视觉声明式门控；reranker 仅布尔+启发式；可逐文档 reprocess | 无独立视觉模型；base `index_version/embedding_model` 无更新入口 → 换模型后永久 422；无批量重建（07 §7.3） |
| 7.4 | 向量库/距离度量/索引类型/关联 ID | 部分实现 | `knowledge/models.py:107-121`；`vector_store.py:51-59,106-173` | 向量存 JSON 列；余弦 + 关键词；`chunk_id` 唯一关联 | 无 ANN/外部向量库；全量候选进内存，随语料线性劣化（07 §7.4） |
| 7.5 | 知识库与长期记忆是否共享检索服务 | 未实现 | `memory/service.py:483-546`；`knowledge/service.py:696-787` | 两套完全独立检索；记忆无 embedding、不产生 RetrievalChunk | 无 collection 抽象；`metadata_filter` 仅 API 可用、Agent 不传；kind 过滤仅管理面（07 §7.5） |
| 7.6 | 关键词/混合/重排/改写/TopK/阈值/引用 | 部分实现 | `vector_store.py:11-48,128-173`；`runtime/service.py:673-686` | hybrid 0.7/0.3、阈值 0.12、TopK 5、相邻合并、引用事件+持久化 | 无 BM25/FTS；重排默认关且启发式；查询改写未实现；`rag_top_k` 死配置；token 当字符；用户端不展示引用（07 §7.6） |
| 7.7 | 维度不匹配/限流/不可用/索引失败的重试与降级 | 部分实现 | `knowledge/service.py:635-694`；`embeddings.py:96-116` | 模型/维度/版本不匹配 fail-closed（422）；上传 20/min 限流 | 无重试/退避/熔断/降级；检索异常使整次执行失败；索引任务无持久队列；仅日志无指标（07 §7.7） |
| 7.8 | 检索质量评估、延迟、Token/成本统计 | 部分实现 | `scripts/memory_eval.py:1-70`；`knowledge/service.py:779-786` | 记忆有离线评估脚本；单执行 `llm_calls` 有 token/latency | KB 无评估；延迟仅日志（预算报告恒 0）；embedding 用量/成本未统计（07 §7.8） |
| 8.1 | 长期记忆定义/存储/作用域/表字段 | 已实现 | `memory/models.py:22-36,76-147` | user/workspace/agent 三 scope + scope_key + CHECK；两表 | 无 session scope；无 tenant_id；历史 NULL-agent 行对 Agent 不可见（07 §8.1） |
| 8.2 | 记忆提取触发点 | 已实现 | `execution/service.py:1564-1611,1752-1783` | 执行 completed 且有会话 → create_task 抽取一次 | 工具后/失败/每轮迭代不触发；无手动重抽取；关停窗口丢失（07 §8.2） |
| 8.3 | 抽取模型/输入/防猜测 | 部分实现 | `memory/service.py:64-71,393-449` | 同 Agent 模型、temp=0、仅本轮 user/assistant 截断文本、JSON ≤3 条 | 输入无历史/工具/已有记忆；无“必须出自原文”校验；无敏感信息过滤；解析失败静默 0（07 §8.3） |
| 8.4 | 偏好/事实/项目状态/临时信息区分与敏感信息 | 部分实现 | `memory/models.py:22`；`service.py:65-68,311-312` | fact/preference/goal（+人工 profile）；confidence/importance 钳制 | 无 project_state/ephemeral；无 PII/secret 代码级检查；低置信度也入库（07 §8.4） |
| 8.5 | 自动记忆开关、查看/编辑/删除、跨 Session、双端展示 | 已实现 | `memory/router.py:31-223`；`frontend-user/src/views/MemoryView.vue` | read/write/share_user/share_workspace 开关；用户 CRUD；管理端 purpose+审计 | 手动新增不受 write_enabled 约束；能力面板计数含 deleted 且恒 AVAILABLE（07 §8.5） |
| 8.6 | 写入是 INSERT 还是支持更新、完整链路 | 部分实现 | `memory/service.py:267-368,548-571`；`management_service.py:239-336` | 自动 INSERT，重复仅刷元数据；人工 PATCH 原地改 + revision | 无 DB upsert；IntegrityError 静默吞；措辞变化即新行（07 §8.6） |
| 8.7 | 来源/时间/版本/状态/有效期/重要度/主体标识 | 部分实现 | `memory/models.py:98-127` | 有 conversation/source、时间、revision、active/deleted、importance/confidence、user/agent/workspace | 无 message id/原文片段；无历史版本表；无 `expires_at`/TTL；无 project/tenant（07 §8.7） |
| 8.8 | 记忆如何参与推理、召回上限、排序、权限过滤 | 已实现 | `runtime/service.py:386-398,485-517`；`memory/service.py:483-546` | 执行开始检索 limit=24，user+scope 过滤，词面相关性+置信/重要/新近排序，600 token 注入 L0 | 先按 updated_at 取 144 行再排序 → 老而高相关不可达；一次执行内不重检；0 相关也注入（07 §8.8） |
| 8.9 | 删除是否清理派生/如何防后台复活 | 部分实现 | `management_service.py:338-342`；`memory/service.py:327-329` | 软删；无向量/缓存需清理；墓碑阻同 scope 同文本复活 | 已排队抽取可写新语义记忆；换 scope/措辞可复活；既有 checkpoint 仍注入已删记忆；无 undelete（07 §8.9） |
| 9.1 | 新增记忆前是否主动检索已有记忆 | 未实现 | `memory/service.py:319-326`；`memory/service.py:64-71` | 查重条件恒为 `(user_id, scope_key, fingerprint)` | 无向量/关键词/主体键召回；prompt 不带已有记忆，模型无从判断重复/矛盾（09 §9.1） |
| 9.2 | 是否区分重复/补充/冲突/无关/过期 | 未实现 | `memory/service.py:327-342`；`models.py:58-67` | 只有 SHA-256 文本相等二值判断 | 无相似度阈值/冲突标记/过期；近似重复全部保留；阈值仅存在于 knowledge（09 §9.2） |
| 9.3 | ADD/MERGE/UPDATE/SKIP/ARCHIVE/DELETE 支持度 | 部分实现 | `memory/service.py:343-362`；`models.py:24` | 模型只能提议 ADD；SKIP=指纹命中；UPDATE/DELETE 仅人工 | 无 MERGE/ARCHIVE；summary 从不写入；无 DTO 校验；逐条独立 commit（09 §9.3） |
| 9.4 | 替换时是否保留来源/版本/时间；冲突如何处理 | 部分实现 | `management_service.py:305-336`；`service.py:548-571` | 人工 PATCH 原地覆盖 + revision+1 + updated_at | 无历史表/supersedes/valid_from-to；覆盖不刷来源；revision 是“观察次数”且无乐观锁（09 §9.4） |
| 9.5 | 定时或阈值触发的整理任务 | 未实现 | `backend/app/workers/__init__.py`；`main.py:37-62` | 无 worker/定时器/阈值触发/聚类/归档 | `stats()` 只读不触发；memory_eval 是离线脚本；无 job 批次表（09 §9.5） |
| 9.6 | 多 Session 并发提取的防重与丢失更新 | 部分实现 | `memory/models.py:82-88`；`service.py:363-367` | 唯一索引 + IntegrityError 兜底，无重复行 | 无锁/无重试/无版本校验；OperationalError 不捕获 → 事实丢失；元数据读改写丢更新（09 §9.6） |
| 9.7 | SQL 成功而向量失败补偿；归档是否立即退出检索 | 已实现 | `memory/service.py:511-516`；`runtime/service.py:384-404` | 记忆无向量面；`status='active'` 硬过滤，下一轮立即失效，无缓存 | 无失败状态机（对照 knowledge 有 failed+error）；进行中执行仍用旧 state（09 §9.7） |
| 9.8 | 整理是否误删低频信息；日志与回滚 | 部分实现 | `management_service.py:344-373`；`router.py:134-151` | 无自动整理故无自动误删；用户侧删除/清空无审计 | `DELETE /memories` 无参数=全清且无二次确认；无恢复 API，仅整库备份（09 §9.8） |
| 9.9 | 六个场景的实际处理推演 | 部分实现 | `memory/service.py:319-362` | a 精确重复→1 行；b 补充→新行；c 替换→新旧并存；d 多项目→无主体键；e 删除→墓碑；f 并发→唯一索引兜底 | c/d 为未实现级缺口；e 换 scope/措辞复活；f 败者元数据丢失（09 §9.9） |
| 10.1 | 是否已有 ContextManager/Checker 或等效模块 | 已实现 | `core/context/engine.py:17-64`；`runtime/graph.py:783-792` | ContextEngine+BudgetManager+Inspector，平台内置非 Skill；首轮/每轮/workflow 三处接入 | engine.py:1 注释过期；Inspector 进程内 512 条、重启即失（10 §10.1） |
| 10.2 | 上下文实际组成与组装顺序 | 已实现 | `runtime/context.py:277-319,343-377` | S0→Agent→Skill→知识[K#]→环境→输出规范；历史；每次调用末尾追加 L0+记忆 | 预算投影与最终消息是两套对象；计划提醒原地更新（10 §10.2） |
| 10.3 | Token/窗口/输出预留/动态预算/压缩/超长工具结果 | 已实现 | `core/context/tokenizer.py:21-68`；`compaction.py:82-290` | 字符估算；窗口+安全边际+输出拟合；LLM 压缩+确定性裁剪+硬上限；工具结果 20k/60k/落盘 | 非真实 tokenizer；Settings 未声明 `context_window_tokens` 等，走默认值；误差未校准（10 §10.3） |
| 10.4 | 是否判断“需不需要检索” | 部分实现 | `runtime/service.py:384-421` | 知识=配置门（enabled+绑定+非空输入）；记忆无条件检索 | 无规则/模型判定，无检索工具；寒暄也查；workflow 空输入也查（10 §10.4） |
| 10.5 | 去重/相关性/过期/冲突/来源标记 | 部分实现 | `merger.py:32-53`；`vector_store.py:128-173` | `reference_id`/正文去重；知识阈值过滤；`[K#]` 与 `[scope/kind]` 来源标记 | 无过期；无冲突消解；记忆无硬阈值可注入 0 相关；无跨文档近重复（10 §10.5） |
| 10.6 | 每次模型调用（含工具循环后）是否重检 | 部分实现 | `graph.py:2307-2343`；`service.py:645,729-731` | 预算/压缩/硬限/输出拟合每轮重跑 | 记忆/知识只在 run 首轮，工具循环“只缩不增”；resume 复用 checkpoint（10 §10.6） |
| 10.7 | 知识文档与工具结果是否按不可信数据处理 | 部分实现 | `platform_prompt.py:13-54`；`core/policy.py:109-126` | S0 契约+文字标注+服务端策略/审批/绑定集合+幂等重放 | 无分隔符/转义/内容消毒；tool 结果无不可信前缀；无输出侧注入检测（10 §10.7） |
| 10.8 | 记忆提取/后台整理是否阻塞 Loop；完成/取消/异常 | 已实现 | `execution/service.py:1752-1833` | create_task 异步，异常吞掉记日志，shutdown 取消 | 无持久 job/重试/补偿；无整理任务；取消执行不取消已排队抽取（10 §10.8） |
| 10.9 | 实际调用图与最合适接入点 | 已实现 | `graph.py:783`；`runtime/service.py:296-306` | 调用图可按代码指认；唯一每轮必经点为 `agent_node` 的 `ContextEngine.build` | 该处 `candidates` 恒空；接入需新增 Retriever 协议并注入图（10 §10.9） |
| 11.1 | 任务队列/Worker/调度器/重启恢复/重试/幂等/取消/超时 | 部分实现 | `scheduler.py:59-201`；`service.py:1145-1174` | 单进程 asyncio 调度，FIFO+并发上限+排队超时；重启置 failed；模型级重试 | 无持久队列/独立 worker；不自动续跑；队列拒绝不区分可重试；进程内锁（10 §11.1） |
| 11.2 | 各能力能否复用任务框架；是否阻塞 | 部分实现 | `knowledge/service.py:525-528`；`skill/import_service.py:69-197` | 各自 create_task/to_thread，不阻塞事件循环 | 无通用 job 框架；唯一 job 表是 `skill_import_jobs`；无并发上限/重试（10 §11.2） |
| 11.3 | ORM/迁移/事务/并发/索引/外键 | 部分实现 | `session.py:25-77`；`migrations/env.py:31-57` | SQLAlchemy2 async、Alembic batch、WAL+FK+30s、显式 commit | 仅单进程锁；无行锁/版本列；`auto_create_tables` 与 Alembic 并存可掩盖漂移（10 §11.3） |
| 11.4 | 文件/SQL/向量/缓存一致性；孤儿清理与重建 | 部分实现 | `knowledge/service.py:412-516`；`runtime/checkpoint.py:20-41` | 文件先写后提交、失败删文件；chunk 与向量同事务 | 无孤儿扫描；崩溃后文档卡 processing；仅逐文档重建；无缓存层（10 §11.4） |
| 11.5 | 按用户容量/任务数/模型调用量/失败率/索引/整理统计 | 部分实现 | `execution/metrics.py:33-110`；`dashboard.py:49-72` | 容量/排队/成功率、执行统计、记忆统计、单执行 LLM 调用、预算诊断 | 无按用户模型调用量/失败率/索引健康/整理次数聚合；Inspector 重启即失（10 §11.5） |
| 11.6 | 测试/日志/审计/备份恢复/数据删除 | 部分实现 | `core/audit_middleware.py:43-92`；`scripts/backup.py:1-138` | 70 个 `test_*.py`；JSON 日志不打印正文；审计脱敏；SQLite 备份/恢复 | 测试未运行；事件表存正文无保留期；无会话/消息删除、无用户删除、无导出；PG 无备份方案（10 §11.6） |
| 12.1 | 知识库/记忆页面、路由、API、权限检查位置 | 已实现 | `knowledge/router.py:23-151`；`memory/router.py:27-226` | 管理端 `/knowledge`、`/settings/memory`；用户端仅 `/memory`；后端 12+12 路由 | 用户端零 knowledge 命中；管理端记忆路由无 permission meta（12 §12.1） |
| 12.2 | 管理端用户列表/选择器；能否复用按用户展示 | 部分实现 | `permission/router.py:125-130`；`management_service.py:499-557` | `/users` + 记忆按用户聚合表；Agent 授权抽屉复用 `usersApi` | 无独立用户选择组件；KB 无 owner 筛选/聚合接口（12 §12.2） |
| 12.3 | 管理员能否看他人记忆；按用户展示需哪些接口 | 部分实现 | `memory/router.py:159-219`；`knowledge/service.py:318-321` | 记忆：stats/users/正文(purpose+审计)/删除；KB：超管全可见 | KB 无按用户接口/purpose/审计/统计；`admin_list` 固定 200 无分页；无独立管理权限码（12 §12.3） |
| 12.4 | 普通用户能否自助管理文档与记忆；能否关闭自动记忆/入库 | 部分实现 | `memory/router.py:31-151`；`files/router.py:29-93` | 记忆全 CRUD+清空+开关；个人文件全 CRUD | KB 对 `user` 全 403；KB 文档无内容修正；无自动入库开关（12 §12.4） |
| 12.5 | 是否显示真实状态（解析/索引/完成/失败/待整理）与重试 | 部分实现 | `knowledge/schemas.py:9-10`；`KnowledgeView.vue:165-215` | pending/processing/ready/failed + 重处理按钮 + 2.5s 轮询 | processing 合并解析+索引；无“待整理”；`deleted` 不可达；无自动重试/重启恢复；无服务端汇总（12 §12.5） |
| 12.6 | 前后端能力差异清单；“前端隐藏 ≠ 权限控制” | 部分实现 | `KnowledgeView.vue:61`；`service.py:142-145` | 后端路由+服务层双重校验，非仅前端隐藏 | 写按钮只看权限码不看 owner（403 体验）；管理端读 KB 无审计；用户端不展示引用；`role=admin ≠ superuser` 断层（12 §12.6） |

---

## C. 实际架构与调用链

### C.1 消息推理链

```mermaid
flowchart TD
  U["ChatView.send()<br/>frontend-user/src/views/ChatView.vue"] --> API["POST /api/v1/executions<br/>execution/router.py:86"]
  API --> DEP["require_permission('executions:write')<br/>api/dependencies.py:35"]
  DEP --> CE["ExecutionService.create_execution<br/>execution/service.py:634"]
  CE --> ADM["get_scheduler().admit<br/>execution/scheduler.py:78"]
  CE --> DB1[("AgentExecution(pending)<br/>Message(role=user)")]
  CE --> SCH["_schedule → submit<br/>execution/service.py:1178"]
  SCH --> EX["_execute → _gateways<br/>execution/service.py:1404,1648"]
  EX --> RS["RuntimeService.run<br/>runtime/service.py:337"]
  RS --> MEM["MemoryService.retrieve_items<br/>limit=24"]
  RS --> KGS["KnowledgeService.search<br/>top_k=5"]
  RS --> CE1["ContextEngine.build<br/>core/context/engine.py:39"]
  CE1 --> BIM["build_initial_messages<br/>runtime/context.py:343"]
  BIM --> G["LangGraph agent 节点<br/>runtime/graph.py:373"]
  G --> MG["ModelService.stream_chat<br/>model/service.py:254"]
  MG --> TC{"有 tool_calls?"}
  TC -- 是 --> TN["tools_node：策略/审批/执行<br/>runtime/graph.py:1552"]
  TN --> G
  TC -- 否 --> VER["verify_node<br/>runtime/graph.py:2208"]
  VER --> RES["_apply_result_locked<br/>execution/service.py:1962"]
  RES --> DB2[("Message(role=assistant)<br/>execution_completed 事件")]
  RES -.-> BG["create_task 记忆抽取<br/>execution/service.py:1752"]
  U --> SSE["GET /executions/{id}/stream<br/>execution/router.py:171"]
```

- 入口只有一个：`POST /executions`，`POST /workflows/{id}/execute` 也汇合到 `ExecutionService.create_execution`（03 §3.4）。
- 鉴权、会话归属、附件归属、调度准入在 `create_execution` 内一次完成；`_execute` 前会再校验一次 Agent 发布/授权（`_revalidate_agent_access`）。
- 检索（记忆/知识/Skill）全部发生在 `RuntimeService.run` 的首轮装配，图内不再持有网关（`build_agent_graph` 签名无 memory/knowledge）。
- 图内每轮只做预算、压缩、L0 追加；工具回环 `tools → agent` 不触发新的检索。
- 最终结果由 `_apply_result_locked` 落库并发 `execution_completed`，随后 `create_task` 派生会话标题与记忆抽取。
- SSE 先回放 `execution_events` 持久化事件，再订阅 broker 实时事件，入口前用 `get_execution` 做归属校验。
- 全景链路为静态阅读结论：无普通用户凭据，未做端到端请求（03 §3.5）。

### C.2 附件入库链

```mermaid
flowchart TD
  A["POST /api/v1/artifacts<br/>execution/router.py:409"] --> B["ArtifactService.save<br/>execution/artifacts.py:76"]
  B --> C["ALLOWED_EXTENSIONS 扩展名白名单<br/>无 magic 校验"]
  C --> D[("artifacts.storage_key<br/>artifacts/{id}{ext}")]
  D --> E["ExecutionCreate.artifact_ids<br/>+ 会话既有附件"]
  E --> F["build_system_prompt 资源清单<br/>runtime/context.py:247"]
  E --> G["用户消息 [附件] 标记<br/>runtime/context.py:587"]
  F --> H["模型调用 platform_read_artifact<br/>tool/builtin/artifacts.py:78"]
  H --> I["parse_document（同步，线程池）<br/>knowledge/parsers.py:582"]
  G --> J["_load_vision_images<br/>runtime/service.py:190"]
  J --> K["base64 data URI → image_url block<br/>core/contracts.py:59"]
  D -.-> X["未实现：附件不写入 documents/document_chunks"]
  %% 未实现：自动入库、附件入知识库、附件删除接口均不存在
```

- 聊天附件与知识库文档是**两套存储、两套表**：附件只写 `artifacts`，不会产生 `documents`/`document_chunks`。
- 附件内容不会自动全文进入上下文：用户消息只有 `[附件] filename artifact_id=…` 标记，正文要靠模型主动调用 `platform_read_artifact`。
- 图片走两条互斥路径：模型声明视觉能力时以 data URI 直接挂在用户消息；否则只能 OCR 取文本。
- 附件解析是同步按需（`asyncio.to_thread`），失败只影响该次工具调用，不影响执行。
- 知识库图片**不会**走视觉模型，入库时只 OCR（`parsers.py:322-398`）。
- 附件没有 DELETE 路由，也没有“加入知识库”入口；自动入库开关因此无从谈起（05 §5.6/5.7、12 §12.4）。

### C.3 RAG 检索链

```mermaid
flowchart TD
  A["POST /knowledge-bases/{id}/documents<br/>knowledge/router.py:68"] --> B["KnowledgeService.upload_document<br/>knowledge/service.py:379"]
  B --> C["detect_kind：扩展名优先，其次 MIME<br/>parsers.py:119-131"]
  C --> D["storage.put → knowledge/{doc_id}/{ver}.ext"]
  D --> E[("documents + document_versions<br/>status=pending")]
  E --> F["_schedule_processing<br/>asyncio.create_task"]
  F --> G["process_document：按 document_id 加锁 + 版本栅栏"]
  G --> H["parse_document<br/>parsers.py:582"]
  H --> I["chunk_sections（900/120 字符）<br/>chunking.py:128-151"]
  I --> J["create_embedding_provider.embed<br/>embeddings.py:119"]
  J --> K[("document_chunks + embedding_records<br/>vector 存 JSON 列")]
  K --> L["documents.status=ready / failed+error"]
  L --> M["KnowledgeService.search<br/>knowledge/service.py:696"]
  M --> N["先按 base/doc 权限过滤<br/>再 list_retrieval_rows"]
  N --> O["LocalVectorStore：余弦+关键词<br/>阈值 0.12 / 可选相邻合并"]
  O --> P["Runtime 注入 ## Retrieved Knowledge<br/>[K#] + knowledge_citations"]
```

- 入库全程异步：接口只返回 `status=pending`，解析/切片/嵌入在同一后台任务里顺序完成，`processing` 是“解析+索引”合并态。
- Embedding 与聊天模型完全解耦（全局 Settings）；向量落在 `embedding_records.vector` 的 JSON 列，**没有向量库、没有 ANN 索引**。
- 检索先在应用层按知识库（tenant/owner/scope/grant）与文档（ready + 文档级 ACL）过滤，再用 `WHERE document_id IN (...)` 取向量——过滤发生在召回前，这一点与 README 声明一致。
- 检索是暴力全量打分：`list_retrieval_rows` 把候选行的完整向量读进内存，`LocalVectorStore.search` 逐条算余弦 + 关键词重叠。
- 一致性靠三道校验：base 的 `embedding_model`/`index_version`、记录的 `model/dim/index_version`、`chunk.version == document.version`；不匹配直接 422（不是降级）。
- 结果经上下文预算裁剪后注入 system prompt，被裁掉的 chunk 不进入 citations，也不会有“知识不可用”的提示。
- 索引失败只写 `documents.status=failed` + error，无自动重试、无重启恢复、无批量重建（05 §6.6、07 §7.7）。

### C.4 长期记忆写入链

```mermaid
flowchart TD
  A["执行 completed 且 conversation_id 非空<br/>execution/service.py:1564"] --> B["_schedule_memory_extraction<br/>create_task :1752"]
  B --> C["_extract_conversation_memory<br/>重新解析 workspace 授权 :1785"]
  C --> D["MemoryService.extract_and_store<br/>memory/service.py:370"]
  D --> E["ModelGateway.chat：仅本轮 user+assistant<br/>temp=0 / max_tokens=512 / 20s"]
  E --> F["_parse_facts 宽松解析<br/>最多 3 条 :649"]
  F --> G["逐条 add_fact（各自新 session/commit）<br/>:423-449"]
  G --> H{"(user_id, scope_key, fingerprint) 命中?"}
  H -- "否" --> I["INSERT user_memories"]
  H -- "是且 active" --> J["_refresh_duplicate：只抬 confidence/importance、revision+1"]
  H -- "是且 deleted" --> K["return False（墓碑）"]
  I --> L[("user_memories")]
  J --> L
```

- 触发点是唯一的：执行成功且属于某个会话，在结果落库之后 fire-and-forget；工具调用后、执行失败/取消、无会话执行都不触发。
- 抽取输入只有本轮 `user_text[:2000]` 与 `assistant_text[:3000]`，**不包含历史、工具输出、文件内容，也不包含已有记忆**——模型没有 MERGE/UPDATE 的决策依据。
- 模型输出经过 `_parse_facts` 宽松校验：剥围栏、取 JSON 数组、只留 dict、≤3 条；字段级白名单/钳制，但无 pydantic DTO、无语义校验。
- 写入只有两条分支：指纹命中（只改元数据）/ 未命中（INSERT）；`content` 在自动链路上永不被 UPDATE。
- 每条事实独立 session/commit，没有批量事务；第 2 条失败时第 1 条已落库，第 3 条不再尝试。
- 唯一索引是并发防线，`IntegrityError` 被静默吞掉；`OperationalError`（SQLite 锁等待）不捕获，该条事实丢失且无重试（09 §9.6）。
- 结论：这是“按精确文本去重的追加日志”，不是会合并、过期、消解冲突的知识库（09 §9.10）。

### C.5 后台整理链

```mermaid
flowchart TD
  A["执行完成 / 文档上传 / 会话首轮"] --> B["asyncio.create_task<br/>进程内集合 _MEMORY_TASKS / _TITLE_TASKS / _BACKGROUND_TASKS"]
  B --> C["会话标题生成 15s 超时<br/>execution/service.py:1835"]
  B --> D["记忆抽取 20s 超时<br/>execution/service.py:1752"]
  B --> E["文档解析/切片/嵌入<br/>knowledge/service.py:525"]
  C --> F["失败：保留占位标题 + 日志"]
  D --> G["失败：logger.exception 吞掉，无重试"]
  E --> H["失败：documents.status=failed + error"]
  I["合并 / 过期 / 归档 / 去重整理 / 阈值触发"] -.-> X["未实现：无 worker、无调度、无 job 表"]
  %% 未实现：记忆整理（consolidation）、TTL 过期、归档、定时重试、崩溃恢复
```

- 后台只有三类任务，全部是 `asyncio.create_task`，句柄存在模块级集合里，**没有 job 行、没有持久队列、没有独立 worker**（`workers/__init__.py` 为空，`worker_inline=false` 直接启动失败）。
- 三种任务的失败策略一致：记日志、吞异常、不重试、不补偿；进程重启即丢失。
- 文档处理有版本栅栏和 `document_id` 进程内锁，但重启后 `pending/processing` 文档不会被扫描恢复，只能人工 reprocess。
- 会话标题与记忆抽取在 shutdown 时被取消（最多等 1 s），取消窗口内的工作直接丢失。
- **记忆整理链不存在**：无 consolidation、无聚类、无 TTL、无归档、无“总量超阈值触发”、无整理日志/批次表。
- 唯一可借鉴的现成范式是 Skill 导入（`skill_import_jobs`：状态机 + request_key 幂等 + TTL + 取消 + `cleanup_stale`），但它与 Skill staging 强耦合，不是通用框架（10 §11.2）。

---

## D. 数据模型与接口清单

### D.1 相关表

| 表名 | 关键字段 | 关联/约束 | ORM 位置 |
|---|---|---|---|
| `knowledge_bases` | `id` PK36；`name`(120)；`description`；`owner_id`；`tenant_id`(默认 default)；`department_id`；`access_scope`(默认 private)；`status`(active)；`embedding_model`(默认 hash-384)；`index_version`(默认 1)；`chunk_size`(900)；`chunk_overlap`(120)；时间戳 | UNIQUE(`name`)；INDEX(`owner_id`)、(`tenant_id`)、(`department_id`)；`owner_id` **无 users FK**；`documents.knowledge_base_id` → 本表 CASCADE | `knowledge/models.py:20-35`；迁移 `cfa7c53d3554:24-44`、`f7c1a2b3d4e5:21-32` |
| `documents` | `id` PK36；`knowledge_base_id`；`owner_id`；`department_id`；`tenant_id`；`filename`(255)；`content_type`；`size`；`storage_key`(500)；`status`(pending)；`version`(1)；`error`；`metadata` JSON（属性 `doc_metadata`）；`access_scope`(private)；时间戳 | FK `knowledge_base_id` CASCADE；UNIQUE 无；INDEX(`knowledge_base_id`)、(`owner_id`)、(`department_id`)、(`tenant_id`)、(`knowledge_base_id`,`status`)、(`owner_id`,`access_scope`) | `knowledge/models.py:38-61`；`cfa7c53d3554:85-111` |
| `document_versions` | `id`；`document_id`；`version`；`storage_key`；`size`；`checksum`(sha256)；`created_by`；`created_at` | FK `document_id` CASCADE；UNIQUE(`document_id`,`version`)；INDEX(`document_id`) | `knowledge/models.py:64-80`；`cfa7c53d3554:159-173` |
| `document_chunks` | `id`；`document_id`；`knowledge_base_id`（冗余，**无 FK**）；`version`；`chunk_index`；`content`；`char_count`；`metadata` JSON（`chunk_metadata`）；`created_at` | FK `document_id` CASCADE；UNIQUE(`document_id`,`version`,`chunk_index`)；INDEX(`document_id`)、(`knowledge_base_id`)、(`document_id`,`version`)、(`knowledge_base_id`,`document_id`) | `knowledge/models.py:83-104`；`5c27a2d57d53:28-29` |
| `embedding_records` | `id`；`chunk_id`；`model`(120)；`dim`；`index_version`(1)；`vector` JSON 数组；`created_at` | FK `chunk_id` → `document_chunks.id` CASCADE；UNIQUE + INDEX(`chunk_id`) | `knowledge/models.py:107-122`；`cfa7c53d3554:175-189`；`f7c1a2b3d4e5` |
| `user_memories` | `id`；`user_id`；`agent_id`(可空)；`scope`(agent)；`workspace_id`(可空)；`source_agent_id`；`source_session_id`；`status`(active)；`importance`(0.5)；`summary`；`revision`(1)；`scope_key`(64)；`kind`(fact)；`content`；`fingerprint`(64)；`conversation_id`；`confidence`(0.6)；时间戳 | UNIQUE(`user_id`,`scope_key`,`fingerprint`)（**不区分 status**）；INDEX(`user_id`)、(`agent_id`)、(`conversation_id`)、(`user_id`,`scope`,`agent_id`)、(`user_id`,`scope`,`workspace_id`)；CHECK `ck_user_memory_scope`；`workspace_id/user_id/agent_id` **无 FK** | `memory/models.py:76-127`；迁移 `c3d4e5f6a7b8`→`e9f0a1b2c3d4`→`e4f5a6b7c8d9:60-112` |
| `user_memory_settings` | `user_id` PK36；`read_enabled`(true)；`write_enabled`(true)；`share_user`(false)；`share_workspace`(false)；时间戳 | PK(`user_id`)；`user_id` 无 FK | `memory/models.py:130-147`；`d5e6f7a8b9c0:21-41`、`e4f5a6b7c8d9:106-112` |
| `artifacts` | `id`；`owner_id`；`filename`；`content_type`；`size`；`storage_key`；`conversation_id`；`format`；`status`；`version`；`execution_id`；`message_id`；`checksum` | 无知识库 FK；随会话/消息级联 | `execution/models.py:68-91` |
| `file_metadata` | `owner_id`；`parent_id`；`name`；`virtual_path`；`kind`；`size` | UNIQUE(`owner_id`,`virtual_path`)；`parent_id` 自 FK CASCADE | `files/models.py:14-37` |
| `file_roots` / `agent_file_roots` | `name` UNIQUE、`owner_id`、`storage_path` UNIQUE / `agent_id`+`root_id`+`permission` | UNIQUE(`name`)、UNIQUE(`storage_path`)；`uq_agent_file_root(agent_id,root_id)`；`conversations.root_id` → 本表 SET NULL | `workspace/models.py:9-39` |
| `users` | `id`；`username` UNIQUE；`display_name`；`password_hash`；`is_active`；`is_superuser`；`role`(16)；`department_id`；`tenant_id`(default)；`storage_quota_bytes`；`last_login_at` | UNIQUE(`username`)；`role` 索引；`roles`/`user_roles` 多对多 | `permission/models.py:21-79` |
| `resource_permissions` / `access_policies` | `resource_type`、`resource_id`、`subject_type`（user 或 role）、`subject_id`、`actions` / `effect`、`resource_type`、`action`、`subject_roles`、`subject_departments`、`tenant_ids`、`resource_ids`、`priority`、`enabled` | UNIQUE(`resource_type`,`resource_id`,`subject_type`,`subject_id`) | `permission/models.py:82-121` |

### D.2 向量集合 / 索引

| 项 | 事实 |
|---|---|
| 集合/索引名 | **不存在**。没有独立向量库、collection、索引文件；向量即 `embedding_records` 行 |
| 位置 | `embedding_records.vector`（JSON 数组），SQLite 同库同文件 |
| 关联 ID 链 | `embedding_records.chunk_id` → `document_chunks.id` → `document_id` → `documents.id` → `knowledge_base_id` → `knowledge_bases.id` |
| 距离度量 | 余弦相似度（`cosine_similarity` + `max(0,cosine)`），写入前向量已归一化；混合分 = `0.7*cosine + 0.3*keyword_overlap`（默认） |
| 索引类型 | 无 ANN/FTS/BM25；`LocalVectorStore` 进程内全量暴力打分 |
| 版本约束 | `knowledge_bases.embedding_model` + `index_version`；`embedding_records.model/dim/index_version`；`document_chunks.version == documents.version` |

### D.3 文件目录结构

存储根 `APP_STORAGE_DIR`（默认 `./data/files`，compose 内 `/data/files`）：

```
<storage_dir>/
├── knowledge/<document_id>/<version><ext>      # 知识库原件（v1 上传，reprocess 写 v+1；旧版本不清理）
├── artifacts/<artifact_id><ext>                # 聊天附件/生成物
├── users/<owner_id>/data/<virtual_path>        # 个人文件空间（DB 只存相对路径）
├── users/<owner_id>/profile/                   # 个人头像等
└── file_roots/<root_id>/                       # 托管文件根（也可为 APP_WORKSPACE_ROOTS 下绝对路径）
```

安全约束：`LocalFileStorage._path` 强制 `relative_to(root)`；个人文件/工作区用 `normalize_relative + safe_target/safe_entry`，拒绝绝对路径、`..`、NUL、符号链接目标。

### D.4 API 路由表（知识库 / 记忆 / 文件 / 管理端）

前缀 `/api/v1`。认证列为依赖函数；“登录”= `get_current_user`（Bearer JWT）。

| 方法 | 路径 | 认证/权限依赖 | router 位置 |
|---|---|---|---|
| GET | `/knowledge-bases` | `knowledge:read` + 逐库 `_base_readable` | `knowledge/router.py:23-28` |
| POST | `/knowledge-bases` | `knowledge:write`；名称唯一、owner=actor | `:31-37` |
| GET/PATCH/DELETE | `/knowledge-bases/{base_id}` | `knowledge:read` / `knowledge:write`（写限 owner/superuser） | `:40-65` |
| POST | `/knowledge-bases/{base_id}/documents` | `knowledge:write` + `_require_base_write` | `:68-83` |
| GET | `/knowledge-bases/{base_id}/documents` | `knowledge:read` + `_require_base_read` | `:86-92` |
| POST | `/knowledge-bases/{base_id}/search` | `knowledge:read` + 库/文档/模型/版本校验 | `:95-115` |
| GET/DELETE | `/documents/{document_id}` | `knowledge:read` / `knowledge:write` | `:118-133` |
| GET | `/documents/{document_id}/chunks` | `knowledge:read`（`check_base=False`） | `:136-142` |
| POST | `/documents/{document_id}/reprocess` | `knowledge:write` | `:145-151` |
| GET/POST | `/memories` | 登录；SQL 固定 `user_id=当前` | `memory/router.py:31-71` |
| GET | `/memories/stats`、`/memories/settings` | 登录；仅本人 | `:74-87` |
| PUT | `/memories/settings` | 登录；upsert 四开关 | `:90-102` |
| PATCH/DELETE | `/memories/{memory_id}` | 登录 + `_own_memory`（跨用户 404） | `:105-131` |
| DELETE | `/memories` | 登录；按条件批量软删（仍限本人） | `:134-151` |
| GET | `/admin/memories/stats`、`/admin/memories/users` | `require_superuser`；仅计数 | `:159-173` |
| GET | `/admin/memories/{user_id}` | `require_superuser` + `purpose` 必填 + `memory.admin.read` 审计 | `:176-199` |
| DELETE | `/admin/memories/{user_id}/{memory_id}` | `require_superuser` + `memory.admin.delete` 审计 | `:202-223` |
| POST | `/artifacts` | `executions:write`；扩展名白名单 + 配额 | `execution/router.py:409-416` |
| GET | `/artifacts/{id}`、`/artifacts/{id}/download` | 登录 + owner/超管/资源 grant | `execution/router.py:454-502` |
| POST | `/user/files/upload` | `executions:write` + 目录 ACL + 配额 | `files/router.py:39-47` |
| GET | `/user/files`、`/user/files/{path}` | 登录 + `_require`（可带 `owner_id`，仍走 ACL） | `files/router.py:29-93` |
| GET/POST | `/file-roots`、`/file-roots/{id}/...` | 管理端 `_require_root_manager`（超管放行） | `workspace/router.py`（`service.py:483-510,751-756`） |
| GET | `/users`、`/users/{id}` | `users:manage` | `permission/router.py:125-139` |
| POST/PATCH | `/users`、`/users/{id}` | `users:manage`；改角色/超管/配额限 superuser | `permission/router.py:142-158` |
| GET | `/context-inspector/summary`、`/recent`、`/{execution_id}` | `require_superuser`；仅聚合统计 | `core/context/router.py:18-44` |

### D.5 认证方式

- `HTTPBearer` → `decode_access_token`（HS256，claims `sub=user.id`、`iat`、`exp`、`type=access`）→ `PermissionService.load_context(user_id)`。
- 依赖名：`get_current_user`（`api/dependencies.py:22-33`）、`require_permission(*codes)`（`:35-43`）、`require_superuser`（`:45-48`）。
- 口令：`scrypt`（N=2^14, r=8, p=1）+ 每用户盐；密钥由 `APP_SECRET_KEY` 派生，不落库。
- 身份**只来自 JWT**，不接受请求体/查询参数中的 `user_id`；唯一需要额外 ACL 的客户端参数是 `/user/files?owner_id=`。

---

## E. 复用与改造建议

| 模块 | 可直接复用 | 需要扩展 | 需要新增 | 兼容性/迁移风险 |
|---|---|---|---|---|
| 个人知识库改造 | `KnowledgeBase/Document/Chunk/Embedding` 五表与 CRUD；`upload_document` 全链路；`KnowledgeView` 管理端界面 | `user` 角色补 `knowledge:read/write`；`documents`/`knowledge_bases` 归属语义；`AccessScope` 收紧为 private 默认；前端新增用户端知识库页 | 用户侧 KB 路由（或复用现有路由 + 角色授权）；注册时可选建库；KB 数量配额 | `knowledge_bases.name` 全局唯一必须改为 `(owner_id,name)`；存量 public 库（`audit-rules`）需转“平台内置”；文档 scope 需重同步 |
| 用户隔离 | JWT 身份链、`require_permission`、`PermissionService._base_readable/_document_readable`、记忆 `_own_memory`、`resolve_execution_workspace`（fail-closed） | `_require_document_read(check_base=False)` 改为 `check_base=True`；`update_base` 级联文档 scope；`list_bases` 改 SQL 过滤（去 N+1） | 统一资源归属视图（owner/tenant/department 三列已是现成字段） | 改 `check_base=True` 会让存量“public 文档 + private 库”立即不可读，需先跑存量核对；`owner_id` 无 FK，删用户不级联 |
| 图片解析与原件保留 | `parse_document` 统一接口；`_parse_image` OCR；`_load_vision_images` + `ChatImage` data URI；`storage_key` 原件保留；Fernet 加密 checkpoint | 知识库图片支持“OCR 文本 + 原图引用”双产物；`vision_formats` 与附件白名单对齐（bmp/tiff）；parser 版本字段 | 文档入库可选视觉描述（image→caption/Markdown）；图片切片与 citation 关联 | 需在镜像装 `tesseract`/`poppler`/`libreoffice`（当前默认镜像没有）；视觉结果入 prompt 会挤占预算 |
| 长期记忆主动检索/合并/整理 | `user_memories` 表 + scope/scope_key + CHECK + 唯一索引；`_rank_hits`/`_prefer` 打分；开关与审计；memory_eval 离线评估 | 抽取 prompt 携带“同 scope Top-N 已有记忆”；写入改为 ADD/MERGE/UPDATE/SKIP 决策 + 结构校验；`summary` 真正启用；召回去掉“先取 144 行”的时间窗 | 相似度召回（可复用 `embedding_records` 设施或独立 embedding）；`supersedes_id`/`valid_from`/`valid_to`/`archived`；整理 job（阈值/定时）+ 整理日志；记忆向量的失败补偿 | 表结构变更需迁移；`(user_id,scope_key,fingerprint)` 唯一键不区分 status，改为“可合并”需调整键；换 scope 复活行为已被测试固化 |
| 上下文管理接入点（平台级） | `ContextEngine`/`BudgetManager`/`Merger`/`TokenEstimator`/`Inspector`；`graph.py:783` 唯一每轮必经点；`BudgetReport.retrieval_latency_ms` 与 `cache_hit` 已留占位 | `agent_node` 的 `ContextEngine.build` 从 `candidates=[]` 改为“先产出候选再 build”；把 `tools_node` 后的 `retrieval_dirty` 打标；检索延迟/命中写入预算报告 | `ContextRetriever` 协议（memory/knowledge 两个实现）由 `RuntimeService._graph` 注入；`ContextPlanner`（规则优先 + 可选轻量模型）决定“是否检索、检索什么” | 不改变消息协议与缓存前缀（L0 仍末尾追加）；图内不直接依赖 ORM；不要接在 `ModelGateway` 内（无身份上下文） |
| 后台任务 | `SkillImportJob` 是唯一现成 job 范式（状态机 + request_key 幂等 + TTL + 取消 + `cleanup_stale`）；文档处理的版本栅栏与 `document_id` 锁；记忆抽取的会话归属解析 | 抽出通用 `jobs` 表 + worker 循环，替换 4 处 `create_task`；文档 `pending/processing` 启动恢复；失败重试/退避/死信 | 索引与记忆整理 job 类型；任务状态查询接口；按用户的索引健康度统计 | 单进程假设被打破（`_EXECUTION_LOCKS`/`_MEMORY_TASKS` 失效）；SQLite 单写者仍是瓶颈，需先定 DB 选型 |

### E.1 建议依据

1. **个人知识库改造**：依据 B-6.1/6.7/12.4——五表与入库链路完整（6.4 已实现），但“每用户库”不存在、`user` 角色无权限、用户端零 knowledge 命中；再依据 B-4.2 的 `knowledge_bases.name` 全局唯一约束，改个人库必须先改唯一键，否则第二个用户无法建同名库。
2. **用户隔离**：依据 B-4.4/4.6/12.3——记忆侧已是范本（跨用户 404 + purpose + 审计），知识库侧存在两个具体缺口：`check_base=False` 的文档直读与 scope 不级联；管理员读取无 purpose/审计。改造应复制记忆侧范式，而不是新造一套。
3. **图片解析与原件保留**：依据 B-5.2/5.3/5.4/5.5——统一解析器与视觉载荷都已实现，缺的是“知识库图片走视觉”“默认镜像缺二进制”“无 parser 版本”；原件保留已由 `storage_key` 满足，不需要新建存储层。
4. **长期记忆主动检索/合并/整理**：依据 B-9.1/9.2/9.3/9.4/9.5 与 B-8.3/8.7——写前无召回、只有指纹二值判断、无 MERGE/ARCHIVE、无 history 表、无整理任务；表结构缺 `supersedes/valid_*`，因此这是“表结构 + 抽取协议”双变更，不能只改 prompt。
5. **上下文接入点**：依据 B-10.9/10.6/10.1——`agent_node` 的 `ContextEngine.build` 是唯一每轮必经点且当前 `candidates` 恒空；工具回环“只缩不增”的根因就在这里；预算报告的延迟/缓存字段已存在但恒 0/False，改造成本低、收益直接。
6. **后台任务**：依据 B-11.1/11.2/11.4 与 A.3 第 4 条——4 处 `create_task` 都无持久化，重启后文档卡 `processing`、记忆抽取直接丢失；`SkillImportJob` 证明团队已有可复用的 job 范式，但需先定 DB（SQLite 单写者）再谈 worker 化。

---

## F. 验证结果与待确认决策

### F.1 实际运行过的命令 / 只读检查（脱敏）

| 检查 | 命令（脱敏） | 结果 | 来源 |
|---|---|---|---|
| 服务存活 | `curl -s /health` | `{"status":"ok","database":"ok","environment":"prod"}` | 03、07 |
| 容器 | `docker ps` | backend/frontend/frontend-user + 外部 adapter 均 Up（backend healthy） | 03、07 |
| 路由集合 | `curl -s /openapi.json` | 12 个 knowledge 路由、8 个 `/memories`、4 个 `/admin/memories`；**无** `admin/knowledge*` | 03、12 |
| 未授权访问 | 无 token `GET /knowledge-bases`、`/memories`、`/admin/memories/stats` | 均 401 | 12 |
| 分支/提交 | `git branch --show-current`、`git show -s`、`git status --porcelain` | `hil` / `f387a33` / 9 个未提交文件 | 03 |
| 静态检索 | `rg`（检索/记忆/锁/embedding/consolidat 等关键词） | 见各分报告“证据索引” | 03、05、07、09、12 |
| 容器内 sqlite | `docker exec … sqlite3 …` | 失败：`sqlite3: not found` | 09 |
| 未运行 | pytest、alembic、迁移、服务启停、端到端对话、浏览器 UI、`.env` 读取 | 全部未执行 | 全部 |

> 冲突说明：报告 03 声称用只读 `sqlite3` 查到了生产卷行数（`users=2, knowledge_bases=1, documents=1, document_chunks=7, user_memories=81, conversations=49, agent_executions=124, file_roots=6, artifacts=18`；唯一 KB `audit-rules` 为 `public`，6 个 file_root 均属 admin，记忆全为 agent scope），而报告 07/12 明确记录“本地 `data/platform.db` 为 0 字节、未读取运行库”，报告 09 另记录容器内 `docker exec … sqlite3` 失败（`sqlite3: not found`）。两者方法不同、对象可能不是同一实例。本文保留 03 的具体观测（它是唯一带行数的运行证据），但**所有 schema/行为结论仍以代码与迁移为准**，行数只作部署现状参考，不作为设计依据。

> 冲突说明：迁移数量 03 记为“29 个”，10 记为“28 个迁移版本”。本文不引用具体总数，D.1 只列与本主题直接相关的迁移 ID。
> 冲突说明：测试文件数量 03 记为“78 个测试文件”，10 记为“70 个 `test_*.py`（74 个文件含 conftest/__init__）”。后者统计口径更具体，本文采用“70 个 `test_*.py`”。

### F.2 必须由项目负责人决定的事项

| # | 决策项 | 现状 | 关键约束 |
|---|---|---|---|
| 1 | **DB 选型**：继续 SQLite 还是迁 PostgreSQL | 代码硬编码 SQLite（aiosqlite、checkpoint 同库、`busy_timeout`、WAL）；`asyncpg` 仅在依赖中 | 迁 PG 才能支持多进程 worker/并发写入；迁移会同时影响 LangGraph checkpoint、备份脚本（只支持 sqlite DSN）、`render_as_batch` 迁移 |
| 2 | **目录重构**：是否统一 `users/<id>/` 下的 knowledge/artifacts | 现为 `knowledge/`、`artifacts/`、`users/<id>/data`、`file_roots/<id>` 四套并存 | 重构需迁移存量文件并改 `storage_key`；不改则“个人知识库”无法按用户备份/删除 |
| 3 | **每用户知识库数量** | 无限制、无配额；KB name 全局唯一 | 若定“每人 1 个默认库”，需在注册/首次登录创建，并把 name 唯一键改为 `(owner_id,name)` |
| 4 | **自动入库开关** | 不存在；附件与 KB 完全隔离 | 需要定义“哪些附件自动入哪个库”，以及 quota/权限/失败重试；默认必须关 |
| 5 | **整理阈值**（记忆合并/归档/过期） | 无整理任务、无阈值、无 TTL | 需同时定：触发方式（定时/条数/事件）、判定依据（相似度/时间/置信度）、是否留 history、误删如何回滚 |
| 6 | **管理员内容读取授权** | 记忆：purpose + 审计；知识库：无 purpose、无审计、无专用接口 | 是否复制记忆范式到 `/admin/knowledge*`；是否引入独立权限码（当前只有 `is_superuser`） |
| 7 | **共享数据处置**（现有 public/department 库与文档） | 生产/演示存在 `public` 的 `audit-rules`；文档 scope 不随 base 级联 | 转“平台内置库”标记 vs 逐条转 private vs 保留显式 grant；迁移窗口需 403 降级，先跑存量核对 |

### F.3 仍需进一步调查的问题（6 份报告去重合并）

1. **运行库 schema 与迁移版本**：是否已 `upgrade head`；`auto_create_tables` 与 Alembic 是否漂移（未跑 `alembic check`/`current`，本地 DB 为 0 字节）。
2. **生产镜像是否等于 HEAD**：容器为已构建镜像，未核对 digest/源码；运行验证只覆盖 `/health` 与路由集合。
3. **端到端用户链路**：无普通用户凭据，未实际发消息验证“检索→注入→引用→SSE”；`knowledge_retrieved` 在前端是否间接展示未知。
4. **测试是否全绿**：全部未运行；README 的“387 个后端测试通过”未经本次验证。
5. **`.env` 实际取值**：`APP_EMBEDDING_PROVIDER`、`APP_STORAGE_DIR`、`max_upload_mb`、`ocr_enabled`、`worker_inline` 等运行时值未读取（代码默认 `hash`/`./data/files`/50MB）。
6. **运行时依赖可用性**：生产镜像/宿主机是否装了 `tesseract`（含 `chi_sim` 语言包）、`pdftoppm`、`libreoffice`；OCR/旧 Office 转换的真实成功率未知。
7. **视觉能力是否真实生效**：模型配置里 `supports_vision` 的实际分布、Provider 是否接受 `image_url`、多模态效果未知。
8. **SQLite 争用程度**：单连接 checkpointer + WAL + 30s busy 的实际阻塞概率；未压测。
9. **仓库外是否有 worker/定时任务**：仓内 `workers/` 为空且禁止 `worker_inline=false`；部署侧 systemd/cron/其他分支未检查。
10. **`access_policies` 实际行数与生效分布**：未查询；`role=admin` 但 `is_superuser=false` 的用户是否存在/占比未查。
11. **前端真实渲染**：未登录、未操作浏览器；状态标签、轮询、抽屉、二次确认均来自 SFC 静态阅读。
12. **是否存在未合并分支已实现 `/admin/knowledge*`**：只检查当前 HEAD 与工作区。
13. **`revision` 是否被 UI/外部消费者当版本号使用**：后端无读取判断，前端未核对。
14. **Artifact 生命周期**：无 `DELETE /artifacts`，会话/用户删除时附件是否由其他机制回收未知；孤儿文件无扫描。
