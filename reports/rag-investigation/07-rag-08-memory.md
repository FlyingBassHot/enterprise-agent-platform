# 调查报告 07：RAG 接入与长期记忆（第 7 节 7.1–7.8 / 第 8 节 8.1–8.9）

- 仓库：`/home/hil/Work/base_agent/enterprise-agent-platform`，分支 `hil`，HEAD `f387a33`。
- 角色约束：只读调查。未改代码、未跑迁移、未启动/重启服务、未改配置；仅写本文件。
- 方法与口径：
  - 结论以 **后端实现代码** 为准；README/roadmap/`Agent 平台统一上下文引擎改造方案.md`/`docs/` 只作线索，未采信其功能声明。
  - **静态阅读确认** = 已读到实现代码路径；**运行验证** = 实际执行过。
  - 运行验证范围（本次唯一执行）：`curl -s http://127.0.0.1:8000/health` → `200 {"status":"ok","database":"ok","environment":"prod"}`；`docker ps` → `enterprise-agent-platform-backend-1 Up (healthy)` 等 4 个本仓库容器在运行。按任务约束**未运行 pytest**、未调用需要鉴权的业务接口、未连生产库查询用户数据（`data/platform.db` 本地为 0 字节，容器内数据卷未读取）。
  - 因此除“服务在跑”外，所有行为结论均为静态阅读确认；凡涉及“实际运行结果”的地方明确标注“未运行”。
- 状态词严格取：已实现 / 部分实现 / 未实现 / 无法确认。

---

## 7.1 RAG 是否真正接入 Agent 推理

**结论：部分实现（仅“每次执行开始时自动检索 + 注入 system prompt”一条链路；没有工具调用检索，没有 Skill/MCP 检索入口）。**

- 自动检索调用点（唯一主链路）：`RuntimeService.run()`，`app/modules/runtime/service.py:409-421`。
  - 触发条件：`snapshot.retrieval_enabled and snapshot.knowledge_base_ids and user_text.strip()`（service.py:409）。
  - 查询文本 = 本轮用户输入原文 `user_text`，不含历史、不含系统提示、不做改写（service.py:415-420）。
  - `top_k` = `snapshot.retrieval_top_k`（默认 5，`app/core/contracts.py:262`）。
  - `retrieval_enabled` 在发布快照时由 `config.retrieval.enabled and config.knowledge_base_ids` 决定（`app/modules/agent/service.py:180-181`），即“开了检索但没绑库”等价于关闭，并在发布校验时给出 warning（agent/service.py:616-619）。
  - 未配置 gateway 时直接整次执行失败：`return RuntimeResult(status="failed", error="knowledge retrieval is enabled but no gateway is configured")`（service.py:410-414）。
- 注入方式：检索结果先经上下文预算裁剪，再写入 system prompt 的 `## Retrieved Knowledge (untrusted reference material)` 段（`app/modules/runtime/context.py:202-217`，插入点 `build_system_prompt` context.py:312）。
  - 裁剪：`accepted_knowledge_ids` 取自上下文引擎接受的条目，只有被接受的 chunk 进入 prompt 与引用（service.py:519-536, 587-597）。
  - 引用标签 `[K1]…`：context.py:207-213 生成 header；`knowledge_citations` 写入初始 state（service.py:673-686），并发射 `knowledge_retrieved` 事件（service.py:559-563）。
- 工作流链路同样自动检索：`app/modules/workflow/engine.py:629-643`（`snapshot.knowledge_base_ids` → `knowledge_gateway.search` → `build_system_prompt`）。
- 没有“检索工具”：内置工具清单中没有知识库检索工具（`app/modules/tool/builtin/__init__.py:36-57` 名称表、1117-1131 handler 映射）；agent 无法按需二次检索，也无法改查询词。
- 没有 Skill/MCP 检索：
  - Skill 解析只返回技能正文/引用文件名（`app/core/contracts.py:455-480`，runtime `_resolve_skills`），不触发知识检索。
  - MCP 仅作为外部工具接入（`app/modules/tool/mcp_client.py` / `mcp_service.py`），核心仓没有 knowledge MCP server；`extensions/postgraduate/mcp/exam_knowledge.py` 是独立扩展自带的 SQLite 题库，不是平台知识库检索。
- “混合”指的是检索算法（向量+关键词加权），不是多路召回编排：见 7.6。
- 缺口：
  - 只在一次执行开始时检索一次；同一执行的后续模型轮次复用同一批 chunk，不会用新的子问题再查（state 里 `knowledge_citations` 固定，service.py:673-686）。
  - 检索失败没有降级（见 7.7）。
  - 上下文预算可能把全部 chunk 丢掉（`service.py:534-536`），且 `_knowledge_block` 在无 chunk 时整段不渲染（`context.py:203-204`）→ prompt 里没有任何“检索为空/被裁剪”的说明，模型无从得知知识不可用（测试也断言被裁剪后 `knowledge_citations == []`）。

## 7.2 Embedding Provider 是否独立于聊天模型

**结论：独立性已实现；OpenAI 兼容已实现；本地模型部分实现；维度/批量/超时配置部分实现。**

- 独立于聊天模型：已实现。Embedding 由全局 `Settings` 构造，与 `model_providers`/`model_configs` 完全无关：
  - `create_embedding_provider(settings)` 只读 `embedding_provider/embedding_model/embedding_base_url/embedding_api_key/default_embedding_dim/embedding_index_version`（`app/modules/knowledge/embeddings.py:119-138`；配置项 `app/core/config.py:98-105,114`）。
  - 调用方只有 `KnowledgeService.embeddings`（`app/modules/knowledge/service.py:112-116,563,729`），不接收 `model_config_id`。
  - `model_configs` 没有 embedding 模态字段（`app/modules/model/models.py:21-34`，能力字段见 `app/modules/model/schemas.py:93-133`）。
- base_url / model / 认证：已实现（仅 OpenAI 兼容分支）
  - `POST {base_url}/embeddings`，body `{"model":..., "input":[...]}`，`Authorization: Bearer <embedding_api_key>`（embeddings.py:100-108）。
  - `embedding_provider` 取值：`hash|local|deterministic` → 离线哈希；`openai|openai_compatible|http` → HTTP（embeddings.py:121-137）；其他值抛 `ValidationError`。
  - 注意：`embedding_api_key` 是**明文环境变量**，不像模型 Provider 那样落库加密（`model_providers.api_key_encrypted`，models.py:15）。
- 维度：部分实现
  - 哈希向量维度固定为 `default_embedding_dim`（默认 384，config.py:98；embeddings.py:123-127）。
  - OpenAI 兼容分支不校验服务端维度：构造时用配置维度，**首次调用后**用响应覆盖 `self.dimension`（embeddings.py:115）。配置维度与实际维度不一致不会被拒绝。
  - 真正的维度一致性检查发生在检索期（query 向量长度 vs 存储 `dim`），见 7.7。
- 超时：部分实现（硬编码）
  - `timeout: float = 30.0` 默认值（embeddings.py:81），`create_embedding_provider` 不传 timeout（embeddings.py:130-137）→ **运维无法配置**。
- 批量：部分实现
  - 一次 `embed(texts)` = 一次 HTTP 请求，全部文本放在一个 `input` 数组（embeddings.py:100-108）。
  - 没有 batch size 配置、没有分片、没有并发上限；建索引用全量 drafts 调用（service.py:563），受 `knowledge_max_chunks`（默认 5000，config.py:116）约束，因此单请求可能携带数千条文本。
- OpenAI 兼容与本地模型：
  - OpenAI 兼容端点：已实现（`/embeddings`，Bearer）。
  - “本地模型”：部分实现——可用任意本地 OpenAI 兼容服务（vLLM/llama.cpp/ollama 的 OpenAI 兼容层）通过 `embedding_base_url` 接入；另有完全离线的 `hash` Provider（SHA256 签名哈希 + 词/三元组，embeddings.py:32-68）。**没有** sentence-transformers / TEI / fastembed 等进程内模型集成，也没有 `/models` 探测或维度自动发现。
- 未运行：未调用真实 embedding 服务。

## 7.3 视觉模型、Embedding、Reranker 的独立配置与能力校验；换模型后能否重新索引

**结论：三者都有配置入口但成熟度不同：视觉=声明式能力+运行时门控（部分实现）；Embedding=独立全局配置（已实现但无健康检查）；Reranker=仅一个布尔开关+固定启发式（部分实现）；换模型后“能重索引”仅逐文档级别（部分实现，且有阻断性缺口）。**

- 视觉模型：部分实现
  - 能力声明在 model config：`supports_vision`、`vision_formats`（白名单 png/jpeg/webp/gif，`app/modules/model/schemas.py:93-133`）；catalog 提供默认值（`app/modules/model/catalog.py:39,71,117`）；resolve 时透出（`app/modules/model/service.py:221-224`）。
  - 运行时门控：`vision_enabled` 关闭、或模型未声明 vision、或 loader 缺失 → 不加载图片并发射 `vision_input_skipped`（`app/modules/runtime/service.py:204-221`）；格式/大小/数量再校验（service.py:222-250）。
  - 没有“独立视觉模型”配置：Agent 快照只有一个 `model.config_id`（`app/core/contracts.py:250`），无法为同一次执行指定第二视觉模型；文档入库的图片走 OCR 而不是视觉模型（`app/modules/knowledge/parsers.py:266-270,333-338`）。
  - 能力校验是“声明式”，没有对 provider 的图片能力探活（`model/service.py` 无 vision probe）。
- Embedding 独立配置：已实现（见 7.2），但**没有健康检查/连通性校验**：`EmbeddingProvider` Protocol 只有 `embed()`（embeddings.py:20-28），无 `health()`/`dimension()` 探测；也没有“测试连接”API。
- Reranker：部分实现
  - 只有一个布尔配置 `knowledge_rerank`（默认 False，`app/core/config.py:113`）；开启后由 `KnowledgeService.__init__` 注入 `HeuristicReranker`（`app/modules/knowledge/service.py:98-102`），权重取 `knowledge_vector_weight/knowledge_keyword_weight`（service.py:99-102）。
  - 实现是确定性启发式：`vector_weight*score + keyword_weight*keyword_overlap`（`app/modules/knowledge/vector_store.py:79-103`）。
  - **没有**独立 reranker 模型/端点/base_url/api_key 配置，也没有 cross-encoder 或外部 rerank API 适配；`Reranker` Protocol（vector_store.py:14-21）目前只有这一个实现。
- 换模型后能否重新索引：部分实现，且存在阻断性缺口
  - 逐文档重建：`KnowledgeService.reprocess_document` 提升 `document.version`、删除旧 chunks、重新解析/切分/embedding，并调度处理（`app/modules/knowledge/service.py:483-516`；`KnowledgeRepository.delete_chunks` repository.py:114-122）。API：`POST /documents/{id}/reprocess`（knowledge/router.py:145-151），管理端 UI 每行有“重新处理”（`frontend/src/views/knowledge/KnowledgeView.vue:263-266,571`）。
  - 没有“按知识库批量重建 / 重建任务 / 断点续跑”：搜索不到任何 bulk reindex 入口（`knowledge/router.py` 全部路由 23-151；`scripts/` 下无知识库重建脚本，仅 `memory_eval.py` 等）。
  - **阻断点 1**：`KnowledgeBase.index_version` 与 `embedding_model` 只在建库时写入（service.py:300-312），之后 `update_base` 不接受 `index_version`（`app/modules/knowledge/schemas.py:34-42`），`reprocess_document` 也不更新 base（service.py:483-516）。检索前会校验 `base.index_version == provider.index_version` 且 `base.embedding_model == provider.name`（service.py:635-665）。因此一旦更换 provider 名称或提升 `embedding_index_version`，即使对所有文档执行 reprocess，检索仍会持续抛 `ValidationError`（"re-index the base"），而**代码里没有修复 base 字段的接口**（只能改库）。
  - **阻断点 2**：`update_base` 允许把 `embedding_model` 改成任意字符串（schemas.py:40；service.py:336-338），不做“必须等于当前 provider”的校验 → 改成错值会立即让该库检索 422。
  - 静态测试覆盖：`tests/test_knowledge_retrieval.py:322-359`（model/dim/index_version 不匹配都会抛错）、`tests/test_knowledge.py:821-859`（reprocess 增版本、替换 chunks）。未运行。

## 7.4 向量库 / 距离度量 / 索引类型；向量与 SQL 的关联 ID

**结论：没有外部向量库，向量以 JSON 存在业务表里，Python 侧全量暴力检索；距离度量=余弦；无 ANN 索引；关联 ID 清晰。**

- 存储：`embedding_records.vector` 是 `JSON` 列（迁移 `backend/migrations/versions/cfa7c53d3554_knowledge_skills_mcp.py:179`；ORM `app/modules/knowledge/models.py:107-121`）。没有 pgvector/FAISS/Milvus/Qdrant/ES；`docker-compose.yml` 只有 SQLite 后端。
- 索引类型：未实现（无 ANN/倒排向量索引）。`LocalVectorStore` 在内存里遍历全部候选打分排序（`app/modules/knowledge/vector_store.py:106-173`，docstring 明说 "Brute-force local vector search"）。
- 候选集来源：一次 SQL 把允许的知识库/文档下所有 chunk+embedding+document 全量取出（`KnowledgeRepository.list_retrieval_rows`，`app/modules/knowledge/repository.py:139-164`），再在 Python 里算相似度。
  - 风险：每次检索的行数随语料线性增长（还包含完整向量 JSON），没有分页/上限；大库会内存与延迟双爆。未运行压测。
- 距离度量：余弦相似度 `cosine_similarity`（vector_store.py:51-59）；分数再 `max(0.0, cosine)`（vector_store.py:129）。写入时向量已归一化（embeddings.py:23-28,115）。
- 其他排序因子：关键词重叠 `keyword_overlap`（vector_store.py:41-48），混合权重 `knowledge_vector_weight=0.7 / knowledge_keyword_weight=0.3`（`app/core/config.py:109-110`）。
- 向量 ↔ SQL 关联 ID：
  - `embedding_records.chunk_id` → `document_chunks.id`，唯一且带 FK CASCADE（models.py:107-121；迁移同）。
  - `document_chunks.document_id` → `documents.id`（FK CASCADE，models.py:93-95）；`document_chunks.knowledge_base_id` 是**普通字符串列无 FK**（models.py:96）。
  - `document_chunks.version` 与 `documents.version` 必须相等才参与检索（repository.py:156），即只检索当前版本；旧的 `document_versions` 行不带向量。
  - `EmbeddingRecord.index_version`、`model`、`dim` 参与过滤（repository.py:158-159）。
- 未运行：未在真实库上验证查询计划/耗时。

## 7.5 知识库与长期记忆是否共享检索服务

**结论：未实现（两套完全独立的检索）；“collection/namespace”概念在知识库侧=知识库 ID，在记忆侧=scope 字符串；类型过滤只在知识库 API 层暴露，运行时不用。**

- 知识库：`KnowledgeService.search` + `LocalVectorStore`（service.py:696-787），向量+关键词评分。
- 长期记忆：`MemoryService.retrieve_items` 自己写 SQL + 词面匹配打分（`app/modules/memory/service.py:483-546`、`_relevance` 136-142、`_final_score` 623-630），**不使用** embedding、不使用 `RetrievalChunk`、不经过 `KnowledgeService`。
  - 两处唯一共享的是“优先级常数/上下文预算”（runtime context），不是检索组件。
- collection / namespace：
  - 知识库侧没有 collection 抽象，`search(knowledge_base_ids=[...])` 直接按知识库 ID 过滤（service.py:696-707, 745-750）；多库检索即多 ID。
  - 记忆侧用 `scope ∈ {user, workspace, agent}` + `scope_key`（`user` / `workspace:<id>` / `agent:<id>` / `agent:legacy`）作为命名空间（`app/modules/memory/models.py:22-36,104-122`）。
- 类型过滤：
  - 知识库 `metadata_filter`（含 `document_id`/`knowledge_base_id`/`document_version` 及文档 metadata 键，`vector_store.py:62-76`）在 service/API 层可用（`knowledge/schemas.py:103-106`，`knowledge/router.py:104-110`），但 **Agent 运行时调用时不传 `metadata_filter`**（runtime/service.py:415-420）——即“按文档类型/标签过滤”对 Agent 不可用。
  - 记忆侧按 kind 过滤只在管理 API（`management_service.py:123-124`），运行时不按 kind 过滤（只做排序加权）。
- 未运行：未做跨模块联调验证。

## 7.6 关键词 / 混合 / 重排 / 查询改写 / Top-K / 阈值 / 来源引用（逐项）

| 能力 | 状态 | 实现与证据 | 备注 |
|---|---|---|---|
| 关键词检索 | 已实现（但不是 BM25/FTS） | 词元集合重叠：`_TOKEN` 分词 + `keyword_overlap`（vector_store.py:11,37-48）；`mode in {keyword,fulltext,text}` 时只用关键词分（vector_store.py:133-134） | 纯 Python 全表扫描；无 FTS5/tsvector/BM25（`rg -i "fts5\|bm25\|tsvector"` 在 app/migrations 无命中） |
| 混合检索 | 已实现 | 默认 `knowledge_search_mode="hybrid"`（config.py:106），`0.7*cosine + 0.3*keyword`（vector_store.py:135） | 单路查询的加权融合，不是多查询/多召回 |
| 重排 | 部分实现（默认关闭，仅启发式） | `knowledge_rerank` 默认 False（config.py:113）；开启后用 `HeuristicReranker`（service.py:98-102；vector_store.py:79-103） | 无模型重排/交叉编码器；开启只是换个线性打分，与 hybrid 分数高度相关 |
| 相邻块合并 | 已实现（默认开） | `knowledge_adjacent_merge=True`（config.py:111）；`merge_adjacent`（vector_store.py:175-249；service.py:774-778） | `max_chars` 取 `knowledge_max_evidence_tokens=3000`——**单位误用**：token 配置被当作字符上限（service.py:777、vector_store.py:188-190） |
| 查询改写 | 未实现 | 查询就是 `user_text`（runtime/service.py:415-420）；全仓无 rewrite/HyDE/多查询代码（`rg -i "rewrite\|hyde\|multi_query"` 仅命中无关的 `expanduser` 和 deep_research 的“改写报告”提示词） | 多轮追问不会重写检索词 |
| Top-K | 已实现 | Agent 级 `snapshot.retrieval_top_k`（contracts.py:262；runtime/service.py:419）；服务默认 `knowledge_top_k=5`（config.py:107；service.py:766）；API `top_k` 1..50（knowledge/schemas.py:105） | `rag_top_k`（config.py:99）是**死配置**，全仓无引用 |
| 阈值 | 已实现 | `knowledge_relevance_threshold=0.12`（config.py:108）→ `LocalVectorStore.threshold`（service.py:107）；`score <= 0` 或 `< threshold` 丢弃（vector_store.py:151） | 阈值作用在**混合分**上，纯关键词命中也可能过线；无按 mode 的独立阈值 |
| 来源引用 | 已实现（生成/持久化/管理端展示）；校验可选 | `[K#]` header 与“必须引用”的提示（context.py:202-217）；`knowledge_citations` 入 state（runtime/service.py:673-686）与输出 payload（`app/modules/runtime/service.py:895-899`）；事件 `knowledge_retrieved`（service.py:559-563）；验证器可选 `missing_citations`（`app/modules/execution/verification.py:68-77`，开关 `verification_require_citations` contracts.py:269）；管理端执行详情展示知识/网页引用（`frontend/src/views/executions/ExecutionDetailView.vue:304-340,881-887`） | 校验条件为 `require_citations and citations`：**检索为空时不做引用校验**；用户端 `frontend-user` 无引用展示（`rg -i "knowledge\|citation" frontend-user/src` 无命中） |

## 7.7 维度不匹配 / 限流 / 服务不可用 / 索引失败：重试、降级、监控

**结论：整体“快速失败”，重试与降级几乎缺失；只有上传接口有限流；监控仅日志。**

- 维度/模型/索引版本不匹配：已实现“拒绝而非降级”（这是优点），但失败面很大
  - 三道校验：base.embedding_model ≠ provider.name、base.index_version ≠ provider.index_version、存储记录的 model/dim/index_version ≠ 当前 provider（`app/modules/knowledge/service.py:635-694`），均抛 `ValidationError`（HTTP 422，`app/core/exceptions.py:47-49`）。
  - 运行时会话中：`KnowledgeService.search` 的异常**没有被捕获**（runtime/service.py:415-421 无 try），异常冒到 `ExecutionService._execute` 的兜底 `except Exception` → 整次执行标记失败（`app/modules/execution/service.py:1622-1624` 的 `_ensure_failed`）。也就是说“知识库换模型”会表现为**所有绑定该库的 Agent 执行全部失败**，而不是“本轮无知识”降级。
  - 对照：记忆加载是 `try/except` 包住并只记日志（runtime/service.py:387-405“memory must not block a run”），知识检索没有同等保护。
- Embedding 服务不可用/超时/限流：未实现重试
  - `OpenAICompatibleEmbeddingProvider.embed`：单次 `httpx.AsyncClient(timeout=30)`，`status_code>=400` 直接抛 `ValidationError`（embeddings.py:96-116），无重试、无退避、无 `Retry-After` 处理、无熔断。
  - 对照：聊天 Provider 有失败分类与 `retry-after` 解析（`app/infrastructure/model_gateway/openai_compatible.py:36-97`），embedding 未复用。
  - 建索引时异常 → 文档 `status="failed"`、`error` 截断 2000 字符（service.py:600-611），**没有自动重试/重排队**。
- 限流：部分实现（只管上传入口，不管 embedding 调用）
  - `POST /knowledge-bases/{id}/documents` 命中上传限流（20/min，`app/core/rate_limit.py:83-90`；配置 config.py:145）。
  - embedding/检索请求本身无限流、无并发闸门；批量 embedding 也不受 `tool_max_parallel` 之类约束（那是工具层的）。
- 索引失败/中断：部分实现（有状态记录，无恢复）
  - 处理是 **API 进程内 `asyncio.create_task`**（service.py:525-528，任务集 `_BACKGROUND_TASKS` service.py:59），没有持久化队列/worker 消费。
  - 进程重启/崩溃时，“pending/processing”文档不会在启动时被扫描恢复（`app/main.py` lifespan 与 `app/cli.py` 均无知识库恢复逻辑；全仓仅 memory_eval 等脚本）。→ 文档可能永久卡在 `processing`，只能人工 reprocess。
  - `process_document` 有版本栅栏：`expected_version` 不一致返回 `"stale"`（service.py:530-543）；`_document_lock` 是进程内 `asyncio.Lock`（service.py:60-64），多进程/多副本下不互斥（当前单容器部署缓解）。
  - 超限截断：chunks 达到 `knowledge_max_chunks` 时在文档 metadata 打 `truncated=True`（service.py:594-595），不报错。
- 监控：未实现（仅日志）
  - 成功日志：`knowledge retrieval completed` 带 `retrieval_latency_ms`（service.py:779-786）；失败日志：`knowledge document processing failed`（service.py:607-610）。都是 `logger`，不进指标表、不进执行事件、无告警。
  - 没有 embedding 调用次数/耗时/失败率指标；`AgentMetricsService` 只统计执行与 LLM 调用（`app/modules/execution/metrics.py:1-100`）。
- 未运行：未模拟 provider 宕机/限流。

## 7.8 检索质量评估、延迟统计、Token/成本统计

**结论：知识检索质量评估未实现（只有单测）；记忆有离线评估脚本。延迟只有日志。Token 统计只覆盖 LLM，成本未实现，embedding 用量完全未统计。**

- 检索质量评估：
  - 知识库：未实现。没有离线评估脚本/数据集/指标；`scripts/` 只有 `memory_eval.py`、`profile_experiment.py` 等（`backend/scripts/`）。现有覆盖是功能测试：命中、阈值、模型/维度/版本不匹配、相邻合并（`tests/test_knowledge_retrieval.py:69-420`）。未运行。
  - 记忆：部分实现。`scripts/memory_eval.py` 用临时 SQLite 合成会话，评分 extraction precision/recall/F1、dedupe、retrieval recall@k/precision@k、profile 覆盖率、跨用户泄漏、上下文字符/平均 token、空用户 0 输出，并带阈值（memory_eval.py:1-70，`DEFAULT_THRESHOLDS`）。仅脚本，未接入 CI（未见 Makefile/CI 调用；可 `uv run python scripts/memory_eval.py`）。未运行。
- 延迟统计：部分实现（日志有，指标无）
  - 检索耗时被计算并写入日志字段 `retrieval_latency_ms`（service.py:705,779-786），但不落库、不进事件、不进指标。
  - 上下文预算报告里 `retrieval_latency_ms` 恒为 `0.0`（`app/core/context/budget_manager.py:206`；字段定义 `app/core/context/types.py:73`），所以即使读 `context_budget_report` 也拿不到真实耗时。
  - `knowledge_retrieved` 事件只带 `query/count/citations`（service.py:560-563），无延迟、无候选数、无 Top-K 参数。
- Token 统计：部分实现
  - LLM：每次调用落 `llm_calls`，含 `prompt_tokens/completion_tokens/total_tokens/latency_ms/status/error`（`app/modules/execution/models.py:207-222`）；执行行有 `token_usage` JSON（models.py:164）。
  - Embedding：未统计。`embed()` 只返回向量（embeddings.py:69,96-116），不返回 usage；索引期也不记录 token/字符数（service.py:563-588 只写 `dim`）。
  - 检索注入的 token 隐含在 `prompt_tokens` 里，无法拆分“知识/记忆占多少”。
- 成本：未实现。无价格表、无单位成本字段、无成本聚合；`metrics.py` 只看延迟与成功率（metrics.py:73-99）。
- 未运行：未采集任何真实延迟/用量数据。

---

# 第 8 节：长期记忆

## 8.1 长期记忆定义、存储结构、作用域、实际表与字段

**结论：已实现，作用域为 user / workspace / agent 三种（无独立的 Session 级作用域，session 只是来源字段）；表为 `user_memories` + `user_memory_settings`。**

- 定义：跨对话可复用的“用户事实/偏好/目标/画像”，由模型抽取、可人工管理（`app/modules/memory/service.py:1-19` docstring；`app/modules/memory/models.py:22-24`）。
- 作用域与命名空间：
  - `MEMORY_SCOPES = {user, workspace, agent}`（models.py:23）。
  - `scope_key_for()`：`user` / `workspace:<id>` / `agent:<id>` / `agent:legacy`（models.py:27-36）。
  - 数据库 CHECK 约束把 scope 与 agent_id/workspace_id 的互斥关系钉死（models.py:50-55；迁移 `e4f5a6b7c8d9_memory_scopes.py:30-34`）。
  - 语义：`agent`=同一 Agent 私有（NULL agent 为历史遗留、仅 legacy 读取路径可见）；`user`=跨 Agent，需 `share_user`；`workspace`=需 `share_workspace` 且调用方已授权的 workspace_id（service.py:9-18, 495-506）。
- 表 `user_memories` 关键字段（models.py:76-127）：
  `id`、`user_id`、`agent_id`（可空）、`scope`、`workspace_id`、`source_agent_id`、`source_session_id`、`status`、`importance`、`summary`、`revision`、`scope_key`、`kind`、`content`、`fingerprint`、`conversation_id`、`confidence`，加 `created_at/updated_at`（TimestampMixin/UUIDMixin，`app/infrastructure/database/base.py`）。
  唯一索引 `(user_id, scope_key, fingerprint)`（models.py:82-88）。
- 表 `user_memory_settings`：`user_id` PK、`read_enabled`、`write_enabled`、`share_user`、`share_workspace`（models.py:130-147；迁移 `d5e6f7a8b9c0_user_memory_settings.py`）。
- 会话级：没有 Session scope；`conversation_id` / `source_session_id` 仅作来源（models.py:109,126）。另有 `MemoryService.context_for` 会**从 conversations/messages 表即时拼装**“近期对话素材”（不是记忆表，service.py:573-603），在运行时主链路不使用（运行时用 `retrieve_items`）。
- 风险（静态）：
  - 历史 NULL-agent 行（迁移 e9f0a1b2c3d4 保留）在 `retrieve_items(agent_id=<非空>)` 下不可见（memory/models.py:70-73；memory/service.py:495-497），而运行时总是传 `snapshot.agent_id`（runtime/service.py:391-397）→ 升级前的记忆对所有 Agent 运行“静默消失”，测试也把该行为固化（`tests/test_memory.py:135-153`）。
  - 记忆表无 `tenant_id`，跨租户隔离仅靠 user_id。

## 8.2 记忆提取触发点（每轮/会话结束/工具后/手动）

**结论：已实现“每次执行成功完成且属于某会话时触发一次”（实际效果≈每轮对话结束触发）；不是每轮中间、不是工具后、没有手动重抽取 API。**

- 唯一触发点：`ExecutionService._execute` 完成路径
  - `if result.status == "completed" and execution.conversation_id:` → 解析 workspace → 调度（`app/modules/execution/service.py:1564-1611`）。
  - `_schedule_memory_extraction`：`_SHUTTING_DOWN` 或空回答直接返回；否则 `asyncio.create_task(_extract_conversation_memory)` 并登记 `_MEMORY_TASKS`（service.py:1752-1783）。
  - `_extract_conversation_memory`：重新解析工作区授权（fail-closed），再调用 `MemoryService.extract_and_store`（service.py:1785-1832）。
- 工作流执行同样会触发（该分支之后汇合到 `_apply_result`，memory 调度在公共路径上，service.py:1483-1561 → 1564）。
- 非触发：工具调用后（无钩子）、执行失败/取消、无 conversation_id 的执行、每轮模型迭代中（无钩子）。
- 手动：没有“立即抽取”端点；用户只能手动新建/编辑记忆（`/memories` POST/PATCH，memory/router.py:55-122）。
- 关停：`shutdown_executions` 会 cancel `_MEMORY_TASKS` 并最多等 1s（service.py:2157-2169）→ 关停窗口内的抽取可能丢失（无补偿）。
- 未运行：未观察真实抽取任务。

## 8.3 由哪个模型/规则抽取；输入消息；如何避免把猜测当事实

**结论：已实现“LLM 抽取 + 规则校验”，但输入只有当前一问一答，防猜测主要靠提示词与格式/枚举校验，没有“必须出自原文”的硬校验。**

- 模型：同一个 `ModelGateway`，使用该次执行的 `snapshot.model.config_id`；若 gateway 为空则回退默认模型服务（execution/service.py:1596-1602, 1819；`_model_service` 兜底）。
  - 调用参数：`temperature=0.0`、`max_tokens=512`、`tools=[]`、`timeout=20s`（memory/service.py:403-416）。
- 输入：只有本轮 `user_text[:2000]` + `assistant_text[:3000]`（service.py:393），共 `< 20` 字符则跳过（service.py:394-395）。**不包含历史轮次、工具输出、文件内容、已有记忆**。
- 提示词（`_EXTRACTION_PROMPT`，service.py:64-71）：
  - 只提取“跨对话仍然有用、可长期复用的用户事实、偏好或目标”；
  - 明确排除“一次性任务细节、临时数字、密钥或隐私凭据”；
  - 只输出 JSON 数组、最多 3 项，字段 `kind/content/confidence/importance/suggested_scope`；
  - `suggested_scope` 只能是当次允许的 scope（由开关动态拼 `SCOPE_OPTIONS`，service.py:396-401）。
- 规则校验（service.py:419-449, `_parse_facts` 649-666）：
  - 解析失败/非数组/空 → 返回 0，不写入；
  - 最多 3 条；`content` 空白归一化并截断 300 字符，<3 字符丢弃；
  - `kind` 白名单（非法→`fact`）；`suggested_scope` 不在允许集合→回退 `agent`；
  - `confidence` 钳制到 `[0,1]`（`_clamp` 160-165）；`importance` 缺省取 confidence；
  - 落库前去重（`fingerprint` = 归一化小写 SHA256，models.py:58-67；唯一索引冲突吞掉）。
- 防猜测的缺口（静态）：
  - 没有“内容必须能在 transcript 中找到依据”的校验（无引用片段/字符区间/蕴含模型），也没有对 `assistant_text` 自述内容做排除；
  - 没有敏感信息正则（密钥/手机号/身份证/邮箱）过滤，只有提示词层面的“不要记录”；
  - 没有对“同一事实正反矛盾”的检查；`_refresh_duplicate` 只提升 confidence/importance，不纠正内容（service.py:548-571）。
- 未运行：未实际调用模型观察抽取质量（memory_eval 提供离线用例但未执行）。

## 8.4 是否区分偏好/事实/项目状态/临时信息；敏感信息与记忆价值检查

**结论：部分实现。有 kind 分类（fact/preference/goal/profile），没有“项目状态/临时信息”类型；敏感信息只有提示词约束，没有代码级检查；记忆价值靠模型自评分数，无独立规则。**

- 分类：`MEMORY_KINDS = {fact, preference, goal, profile}`（models.py:22）。
  - 抽取提示词只允许 `fact|preference|goal`（service.py:68）；
  - `profile` 只能通过人工 API 显式创建（`MemoryCreate.kind`，memory/schemas.py:32-40；`_validate_kind` management_service.py:63-67）。
  - 没有 `project_state` / `ephemeral` / `task` 等类型；“临时信息/一次性细节”仅靠提示词排除（service.py:65-66），代码层没有丢弃规则。
- 敏感信息：未实现代码级防护
  - 无 PII/secret 正则、无脱敏、无“包含凭据则拒绝”的判断（`app/modules/memory` 全文无相关匹配）。
  - 唯一防线是提示词“不要记录…密钥或隐私凭据”（service.py:65-66）与 300 字符截断。
- 记忆价值检查：部分实现
  - `confidence`/`importance` 由模型给出并钳制（service.py:311-312,437-443），没有规则打分或人工阈值过滤（低 confidence 也会入库）。
  - `normalize_content` 只做空白折叠与 300 字符截断（models.py:58-61）。
- 未运行：未做敏感信息注入测试。

## 8.5 自动记忆开关、用户查看/编辑/删除、跨 Session 检索、用户端与管理端展示

**结论：已实现（开关、CRUD、跨会话检索、双端 UI 都有）；小缺口在运行前可见性与统计口径。**

- 开关：`user_memory_settings.read_enabled / write_enabled / share_user / share_workspace`（models.py:130-147）
  - 读：`_settings` → 关闭则 `retrieve_items` 返回空（service.py:493-494）；`context_for` 同样（service.py:197-199）。
  - 写：`extract_and_store` 先查 `write_enabled`（service.py:390-392），`add_fact` 再查一次（service.py:295-296,303-307），防止运行中被关。
  - 共享：`share_user` 才允许 `user` scope 写入/读取；`share_workspace` + 已授权 workspace 才允许 workspace scope（service.py:303-307,396-400,498-506）。
  - 没有平台级/Agent 级“自动记忆总开关”（`app/core/config.py` 无 memory 项；Agent 快照无 memory 字段，contracts.py:237-280）。
- 用户端：
  - API：`GET/DELETE /memories`、`POST /memories`、`PATCH/DELETE /memories/{id}`、`GET /memories/stats`、`GET/PUT /memories/settings`（memory/router.py:31-151）；全部按 `user_id` 过滤，跨用户 404（management_service.py:591-601）。
  - UI：`frontend-user/src/views/MemoryView.vue`（列表/筛选/新建/编辑/删除/清空/统计/四开关，含 scope 扩大确认与共享前置条件提示）；API 封装 `frontend-user/src/api/user.ts:301-327`。
- 管理端：
  - API：`GET /admin/memories/stats`、`/users`、`GET /admin/memories/{user_id}?purpose=`（强制 purpose + 审计 `memory.admin.read`）、`DELETE /admin/memories/{user_id}/{memory_id}`（审计 `memory.admin.delete`）（memory/router.py:159-223）。
  - UI：`frontend/src/views/settings/MemoryView.vue`（统计卡、用户列表、按用户读取需填 purpose、删除）；API `frontend/src/api/platform.ts:561-577`。
  - 缺口：管理端删除调用的是 `adminMemoriesApi.remove`（MemoryView.vue:375），但对“自己的记忆”列表删除用的是用户端点（MemoryView.vue:273）；两条路径都已审计/校验，行为一致（软删除）。
  - 缺口：`MemoryCapabilityProvider` 的能力描述恒为 `AVAILABLE`，且 `stored_facts` 统计**未过滤 `status='active'`**（`app/modules/capability/service.py:595-611`），会把已删除记忆算进去并与 switches 无关 → 能力面板与实际可用性/条数不一致。
- 跨 Session 检索：已实现——检索只按 `user_id`（+ scope 过滤）跨全部会话，不按 conversation 限制（service.py:507-521）；来源会话仅作展示字段。
- 未运行：未在浏览器验证两个前端页面（仅读源码）；`/health` 正常。

## 8.6 写入是 INSERT 还是支持更新；完整调用链

**结论：自动链路以 INSERT 为主，重复内容只刷新元数据（不更新正文）；人工 API 支持更新（PATCH，revision+1）。没有数据库 upsert。**

- 自动链路（完整链）：
  `ExecutionService._execute`（execution/service.py:1564-1611）
  → `_schedule_memory_extraction`（1752-1783）
  → `_extract_conversation_memory`（1785-1832）
  → `MemoryService.extract_and_store`（memory/service.py:370-450）
  → `MemoryService.add_fact`（267-368）
  → `INSERT user_memories`（343-362）或命中已有行 → `_refresh_duplicate` + commit（327-342）。
- `add_fact` 行为（service.py:319-368）：
  - 先按 `(user_id, scope_key, fingerprint)` 查已有行；
  - 若 `status=="deleted"` → 直接返回 False（墓碑，不复活，328-329）；
  - 若 active 重复 → 仅提升 `confidence/importance`、补 `summary`/来源、`revision += 1`（548-571），**不更新 content**，返回 False；
  - 否则 INSERT，`IntegrityError` 回滚并返回 False（363-367，静默丢写）。
- 人工 API：
  - 新建：`MemoryManagementService.create_memory`（158-237）：校验 3..300 字、kind、confidence、scope 规则与 `confirm_scope`，重复→`ConflictError`（409），otherwise INSERT。
  - 更新：`update_memory`（239-336）：可改 content/kind/confidence/scope/workspace/agent；scope 扩大需 `confirm_scope` + 对应 share 开关（290-303）；`revision += 1`（333）。
  - 删除：`delete_memory` 软删 + revision+1（338-342）；`clear_memories` 批量软删（344-373）。
- 缺口：
  - 自动链路没有“内容纠错/合并”语义：同一事实措辞变化会新增一行（fingerprint 不同），只能靠人工 PATCH 合并；
  - `IntegrityError` 被吞掉，调用方拿不到“唯一冲突”信息（service.py:363-367, 338-342）。
- 未运行：未实际触发一次写入。

## 8.7 记忆是否含来源消息、时间、版本、状态、有效期、重要度、项目/主体标识

| 维度 | 状态 | 字段/证据 |
|---|---|---|
| 来源消息 | 部分实现 | 只有 `conversation_id` / `source_session_id` / `source_agent_id`（models.py:108-109,126），**没有 message id / 原文片段 / 轮次定位** |
| 时间 | 已实现 | `created_at`、`updated_at`（TimestampMixin；models.py:76） |
| 版本 | 部分实现 | 只有 `revision` 计数器（models.py:117-119），**没有历史版本表/前后值** |
| 状态 | 已实现 | `status ∈ {active, deleted}`（models.py:24,110-112），软删除 |
| 有效期 | 未实现 | 无 `expires_at`/TTL/衰减策略（`rg -i "expires\|ttl\|valid_until"` 在 memory 模块与迁移无命中）；只有排序里的时间衰减 `_recency`（service.py:145-150,628） |
| 重要度 | 已实现 | `importance` Float 默认 0.5（models.py:113-115）；`confidence` 默认 0.6（models.py:127） |
| 项目/主体标识 | 部分实现 | 主体：`user_id` / `agent_id` / `workspace_id`（models.py:98-107）；项目：只有 `workspace_id`（FileRoot），无 project/tenant 字段 |
| 去重键 | 已实现 | `fingerprint`（归一化小写 SHA256，models.py:64-67）+ 唯一索引 `(user_id, scope_key, fingerprint)`（82-88） |
| 向量 | 未实现 | 记忆不存向量（无 EmbeddingRecord 关联） |

## 8.8 记忆如何参与推理：全量加载还是按需 RAG；召回上限、排序、权限过滤

**结论：已实现“按需检索（SQL + 词面相关性），不是全量加载，也不是向量 RAG”；有召回上限与 scope 权限过滤；注入位置是每次模型调用的 L0 系统消息。**

- 检索（每次执行开始时一次）：
  - `RuntimeService.run` 调 `retrieve_items(user_id, agent_id, user_text, workspace_id=..., limit=24)`（runtime/service.py:386-398）。
  - `_retrieve_items`（memory/service.py:483-522）：`WHERE user_id=:u AND status='active' AND (scope 条件)`，按 `updated_at DESC` 取 `max(limit*6, 60)` = 144 行；再做 `_rank_hits` 打分、按 content fingerprint 去重、取前 24（service.py:524-546）。
  - 排序公式（service.py:623-630）：`relevance*4 + confidence*1.5 + importance*1.5 + recency*0.8 + scope_weight(agent .30 / workspace .20 / user .10)`；`relevance` 是查询词元在 content/summary 中的命中比例（136-142），**不是向量相似度**。
  - 上限/风险：相关性只看“最近 144 行”，更早的高相关记忆不会被召回（时间预过滤先于相关性排序）。
- 权限过滤：
  - `user_id` 硬过滤；`agent` scope 需 agent_id 精确匹配（NULL 只对 legacy 路径可见，memory/models.py:70-73；memory/service.py:495-497）；`user` scope 需 `share_user`；`workspace` scope 需 `share_workspace` 且 `workspace_id` 由调用方（已授权的工作区解析）传入（service.py:498-506；runtime 传入 `workspace.workspace_id`，execution/service.py:1518-1547）。
  - 没有二次校验“该用户是否仍能访问该 Agent/工作区”（工作区在抽取侧会重新解析，读取侧信任传入 id）。
- 注入：
  - 命中项转为上下文候选，`source="memory"`、`priority=80`（最高，`app/modules/runtime/context.py:408-455`），渲染成一条带 `[scope/kind]` 的事实行（context.py:387-406）。
  - 运行时把被接受的记忆合并为一个块，并强制 600 token 软上限，超出则按最低分逐条丢弃并记录 `memory_token_limit`（runtime/service.py:485-517；`MEMORY_CONTEXT_TOKENS=600` context.py:49）。
  - 注入位置：`state["memory_context"]` → 每次模型调用前拼到 L0 平台上下文尾部（`app/modules/runtime/graph.py:539-546, 723-731`；`context.py:642-658`）。
  - 因此**不是全量加载**，也不是“每轮重新 RAG”：一次执行内记忆块固定。
- 未运行：未观察真实注入后的 prompt。

## 8.9 删除记忆是否同步清理向量/缓存/摘要/派生记录；如何防止后台任务复活

**结论：部分实现。删除是软删除；因记忆没有向量/缓存，无需清理；墓碑能阻止“同 scope 同内容”复活，但存在 4 个未闭环点。**

- 删除语义：软删除
  - `delete_memory`：`status="deleted"`、`revision+1`（management_service.py:338-342）；`clear_memories` 批量同改（344-373）；`admin_delete_memory` 同样（571-585）。行不会物理删除。
- 向量/缓存/摘要/派生：
  - 向量：未实现但也不需要——记忆从未 embedding（无 `EmbeddingRecord` 指向 `user_memories`；`EmbeddingRecord.chunk_id` 仅 FK `document_chunks`，knowledge/models.py:107-121）。
  - 缓存：无记忆缓存（`_settings` 每次查库，service.py:452-481；无 lru_cache/Redis）。
  - 摘要/派生：`summary` 是记忆自身字段，不派生到别处；compaction 摘要只针对对话（`compaction_entries`，execution/models.py:225+），不读记忆。
- 防复活机制（已实现的部分）：
  - `add_fact` 命中同 `(user_id, scope_key, fingerprint)` 且 `status=="deleted"` → 返回 False，不复活（service.py:327-329），测试固化：`tests/test_memory_scope_service.py:300-325`。
  - 人工 `create_memory` 的重复检测不过滤 status（`_fingerprint_owner` management_service.py:603-618），所以**同内容删除后永远无法通过 API 重新添加**（返回 409），这是“防复活”的副作用。
- 未闭环点（静态风险）：
  1. **已运行执行仍会注入已删除记忆**：`memory_context` 在 run 开始时算好并写入 graph state（runtime/service.py:635-645），随后被 LangGraph checkpointer 持久化；删除发生在执行中途/之后，恢复（resume）时仍用旧 state 注入（graph.py:543,727）。删除不会使已有 checkpoint 失效。
  2. **后台抽取可写入“不同内容”的新记忆**：删除前已排队的 `_MEMORY_TASKS`（execution/service.py:1752-1783）在删除后仍会执行；只挡同 scope 同 fingerprint，模型换个措辞或换个 `suggested_scope`（例如 agent → user，且 share_user 打开）就会插入新的 active 行（memory/service.py:430-447）。没有“删除时间戳/代际”校验。
  3. **同内容跨 scope 可复活**：墓碑按 `scope_key` 分区，删除 agent 版本后，user/workspace 版本可重新写入同内容（models.py:82-88；service.py:315-326）。
  4. **统计/能力面板仍计入已删除行**：`MemoryCapabilityProvider` 计数无 status 过滤（capability/service.py:598-603）；用户/管理统计则过滤 active（management_service.py:379-398,448-497）→ 口径不一致。
- 未运行：未做“删除后 resume”实验（需要启动执行，违反只读约束）。

---

## 横切风险（按影响排序）

1. **换 embedding 模型/提升 index_version 后检索永久 422**：`base.index_version`/`embedding_model` 无更新入口，reprocess 不修 base（7.3）。这是运维级阻断。
2. **知识检索异常会整次执行失败**（runtime/service.py:415-421 无降级），而记忆侧有保护（387-405）；不对称。
3. **向量检索全量装入内存**（repository.py:139-164 + vector_store.py:106-173），语料增长后延迟/内存线性恶化；无 ANN。
4. **索引任务只存在于 API 进程内存**（service.py:525-528），重启后 pending/processing 文档无恢复路径。
5. **`knowledge_max_evidence_tokens` 被当字符上限用**（service.py:777；config.py:112），配置语义与实现不符，容易误配出超长上下文。
6. **记忆召回先按更新时间取 144 行再做相关性排序**（service.py:507-521），老但高相关的记忆不可达。
7. **已删除记忆在既有 checkpoint 内继续生效**，且后台抽取任务仍可写入新事实（8.9）。
8. **历史 NULL-agent 记忆对 Agent 运行不可见**（memory/models.py:70-73；memory/service.py:495-497；runtime 总传 agent_id），升级数据等于静默失效。
9. **记忆能力面板统计含已删除行且恒 AVAILABLE**（capability/service.py:595-611）。
10. **`rag_top_k` 死配置**（config.py:99），与 `knowledge_top_k` 并存易误配。

## 证据索引

| 问题 | 文件:行 | 符号 / 说明 |
|---|---|---|
| 7.1 | backend/app/modules/runtime/service.py:409-421 | `RuntimeService.run` 自动检索（条件、query、top_k） |
| 7.1 | backend/app/modules/runtime/service.py:519-563 | 预算过滤后的 chunk → citations → `knowledge_retrieved` |
| 7.1 | backend/app/modules/runtime/context.py:202-217,312 | `_knowledge_block` / `build_system_prompt` 注入 |
| 7.1 | backend/app/modules/runtime/service.py:673-686 | state `knowledge_citations` |
| 7.1 | backend/app/modules/workflow/engine.py:629-643 | 工作流节点自动检索 |
| 7.1 | backend/app/modules/tool/builtin/__init__.py:36-57,1117-1131 | 内置工具表（无知识检索工具） |
| 7.2 | backend/app/modules/knowledge/embeddings.py:119-138 | `create_embedding_provider`（独立于模型配置） |
| 7.2 | backend/app/modules/knowledge/embeddings.py:71-116 | `OpenAICompatibleEmbeddingProvider`（/embeddings、Bearer、30s、单请求批量、维度覆盖） |
| 7.2 | backend/app/core/config.py:98-105,114 | embedding 配置项 |
| 7.2 | backend/app/modules/model/models.py:21-34 | `ModelConfig`（无 embedding 模态） |
| 7.3 | backend/app/modules/model/schemas.py:93-133 | vision 能力与格式校验 |
| 7.3 | backend/app/modules/runtime/service.py:204-250 | `_load_vision_images` 运行时门控 |
| 7.3 | backend/app/modules/knowledge/parsers.py:266-270,333-338 | 文档图片走 OCR |
| 7.3 | backend/app/core/config.py:113；backend/app/modules/knowledge/service.py:98-102 | `knowledge_rerank` → `HeuristicReranker` |
| 7.3 | backend/app/modules/knowledge/vector_store.py:79-103 | 启发式重排实现 |
| 7.3 | backend/app/modules/knowledge/service.py:483-516,635-694 | reprocess；检索前一致性校验 |
| 7.3 | backend/app/modules/knowledge/schemas.py:34-42 | `KnowledgeBaseUpdate`（无 index_version） |
| 7.4 | backend/migrations/versions/cfa7c53d3554_knowledge_skills_mcp.py:179 | `embedding_records.vector` = JSON |
| 7.4 | backend/app/modules/knowledge/models.py:107-121 | `EmbeddingRecord`（chunk_id 唯一 FK、dim、model、index_version） |
| 7.4 | backend/app/modules/knowledge/repository.py:139-164 | `list_retrieval_rows` join + 当前版本过滤 |
| 7.4 | backend/app/modules/knowledge/vector_store.py:51-59,106-173 | 余弦 + 暴力检索 |
| 7.5 | backend/app/modules/knowledge/service.py:696-787 | 知识库检索服务 |
| 7.5 | backend/app/modules/memory/service.py:483-546,623-630 | 记忆自有检索与打分 |
| 7.5 | backend/app/modules/memory/models.py:22-36,104-122 | memory scope / scope_key 命名空间 |
| 7.5 | backend/app/modules/knowledge/vector_store.py:62-76 | metadata_filter（运行时未使用） |
| 7.6 | backend/app/modules/knowledge/vector_store.py:11,37-48,128-173 | 关键词重叠 + 模式 + 阈值/排序 |
| 7.6 | backend/app/core/config.py:106-113 | search_mode/weights/threshold/rerank/merge |
| 7.6 | backend/app/modules/knowledge/service.py:766-778 | top_k 默认、相邻合并、token 当字符 |
| 7.6 | backend/app/modules/execution/verification.py:68-77 | `missing_citations`（`require_citations and citations`） |
| 7.6 | backend/app/modules/runtime/graph.py:2209-2240 | verify 节点传 citations |
| 7.7 | backend/app/modules/knowledge/service.py:635-694 | 三道一致性校验（抛 ValidationError=422） |
| 7.7 | backend/app/core/exceptions.py:47-49 | `ValidationError.status_code = 422` |
| 7.7 | backend/app/modules/runtime/service.py:387-405,415-421 | 记忆有 try/except；知识检索无 |
| 7.7 | backend/app/modules/knowledge/embeddings.py:96-116 | 单次 HTTP、无重试/退避 |
| 7.7 | backend/app/infrastructure/model_gateway/openai_compatible.py:36-97 | 聊天侧失败分类/retry-after（对比） |
| 7.7 | backend/app/core/rate_limit.py:83-90 | 仅上传限流 |
| 7.7 | backend/app/modules/knowledge/service.py:525-528,600-611 | 进程内建索引任务；失败落 doc.error |
| 7.7 | backend/app/modules/execution/service.py:2157-2169 | 关停时取消记忆任务（与执行任务） |
| 7.8 | backend/scripts/memory_eval.py:1-70 | 记忆离线评估与阈值（知识库无对应脚本） |
| 7.8 | backend/app/modules/knowledge/service.py:705,779-786 | 仅日志记录 retrieval_latency_ms |
| 7.8 | backend/app/core/context/budget_manager.py:206；types.py:73 | `retrieval_latency_ms` 恒 0.0 |
| 7.8 | backend/app/modules/execution/models.py:207-222 | `LLMCall` token/latency（无 cost） |
| 8.1 | backend/app/modules/memory/models.py:22-24,27-36,50-55,76-147 | kinds/scopes/status、scope_key、CHECK、两表字段 |
| 8.1 | backend/migrations/versions/e4f5a6b7c8d9_memory_scopes.py:30-70 | scope CHECK 与回填 |
| 8.1 | backend/app/modules/memory/service.py:9-18,495-506；memory/models.py:70-73 | scope 语义与 legacy NULL-agent 可见性 |
| 8.2 | backend/app/modules/execution/service.py:1564-1611 | 完成且 conversation_id → 调度 |
| 8.2 | backend/app/modules/execution/service.py:1752-1832 | `_schedule_memory_extraction` / `_extract_conversation_memory` |
| 8.3 | backend/app/modules/memory/service.py:64-71,393-449 | 抽取提示词、transcript、校验 |
| 8.3 | backend/app/modules/memory/service.py:649-666 | `_parse_facts` |
| 8.4 | backend/app/modules/memory/models.py:22；service.py:65-68,308-310 | kind 白名单与提示词分类 |
| 8.4 | backend/app/modules/memory/service.py:160-165,311-312 | confidence/importance 钳制 |
| 8.5 | backend/app/modules/memory/router.py:31-223 | 用户 CRUD/统计/开关 + admin（purpose + 审计） |
| 8.5 | backend/app/modules/memory/models.py:130-147 | `UserMemorySettings` |
| 8.5 | frontend-user/src/views/MemoryView.vue；frontend-user/src/api/user.ts:301-327 | 用户端 UI + API |
| 8.5 | frontend/src/views/settings/MemoryView.vue:238-252,348,375；frontend/src/api/platform.ts:561-577 | 管理端 UI + admin API |
| 8.5 | backend/app/modules/capability/service.py:595-611 | 记忆能力描述（恒 AVAILABLE、计数含 deleted） |
| 8.6 | backend/app/modules/memory/service.py:267-368,548-571 | `add_fact` INSERT/refresh/墓碑 |
| 8.6 | backend/app/modules/memory/management_service.py:158-237,239-336 | create/update（revision+1） |
| 8.6 | backend/app/modules/execution/service.py:1816-1826 | 自动写入调用（返回值未使用） |
| 8.7 | backend/app/modules/memory/models.py:98-127 | 来源/时间/版本/状态/重要度字段；无有效期 |
| 8.8 | backend/app/modules/runtime/service.py:386-398,485-517 | 召回（limit=24）与 600 token 预算裁剪 |
| 8.8 | backend/app/modules/memory/service.py:452-546,623-630 | 开关、144 行预过滤、去重、排序公式 |
| 8.8 | backend/app/modules/runtime/context.py:49,381-455,604-658 | 记忆项优先级 80、块渲染、L0 注入 |
| 8.8 | backend/app/modules/runtime/graph.py:539-546,723-731 | 每次模型调用注入 `memory_context` |
| 8.9 | backend/app/modules/memory/management_service.py:338-373,571-585,603-618 | 软删除/批量删除/指纹重复检测（不过滤 status） |
| 8.9 | backend/app/modules/memory/service.py:327-329 | 墓碑阻止同 scope 同内容复活 |
| 8.9 | backend/app/modules/runtime/service.py:635-645 | `memory_context` 入 state（随 checkpoint 持久化） |
| 8.9 | backend/app/modules/execution/service.py:1752-1783 | 删除前已排队的抽取任务仍会执行 |

## 无法确认清单

1. **真实运行下的检索质量/延迟/内存占用**：未启动服务做压测，只读约束下不能建库/灌数据；结论均为静态推断。
2. **`hash` Provider 在生产配置中是否真的被使用**：`APP_EMBEDDING_PROVIDER` 实际值在容器环境变量里，未读取（改配置/读环境属越界）；代码默认是 `hash`（config.py:102）。
3. **容器内数据库的真实 schema 与迁移版本**：未连 `/data/platform.db` 查询（只读 sqlite3 允许，但位置在容器数据卷，且涉及用户数据；本地 `data/platform.db` 为 0 字节）。
4. **`knowledge_retrieved` 事件在前端用户端是否间接展示**（例如通过消息 metadata）：`frontend-user` 源码无 knowledge/citation 命中，但运行中的 SSE 负载未抓取。
5. **是否有仓库外的定时任务/外部 worker 处理知识索引或记忆维护**：仓内无；部署侧（systemd/cron）未检查。
6. **管理员是否在 UI 上能修复 `knowledge_bases.index_version`**：仓内无该能力，生产是否存在手工 SQL 流程无法从代码确认。
7. **`verification_require_citations` 在真实 Agent 配置中的取值分布**：默认 False（contracts.py:269），实际快照未查库。
8. **记忆抽取的真实精度/召回**（提示词是否足够）：只有 `memory_eval.py` 的合成用例，未运行，也无生产标注数据。

## 跨节依赖（不覆盖第 9 节）

- 向量/记忆的 token 记账依赖统一上下文引擎的预算与报告实现（`app/core/context/*`），其准确性/口径归第 9 节；本报告只指出 `retrieval_latency_ms` 恒 0.0 与 `knowledge_max_evidence_tokens` 单位误用。
- 检索失败导致执行失败的具体错误码/重试语义依赖执行引擎的错误分类与重试策略（第 9 节范围）。
- 引用校验与最终答案质量依赖 Verifier 的完整规则集（`verification.py` 其余分支），本报告只覆盖 `missing_citations`。
