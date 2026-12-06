# 统一上下文引擎、长期记忆与知识库

> 状态：P0 上下文预算/记忆管理/Inspector 与 P1 RAG 检索增强已落地；经验库（P2）未实现。本文以当前仓库代码为准，接口前缀均为 `/api/v1`。

## 1. 目标与边界

三类数据保持独立业务语义，由 Context Engine 统一调度、排序和分配 Token，而不是合并成一个“万能记忆库”：

| 能力 | 语义 | 归属 | 当前状态 |
|---|---|---|---|
| 长期记忆 | 用户事实、偏好、目标、画像；按用户 + Agent 隔离 | `backend/app/modules/memory/` | P0 已实现 |
| 知识库 | 人工管理的领域文档、切片、证据与 `[K#]` 引用 | `backend/app/modules/knowledge/` | P0/P1 已实现 |
| 经验库 | 任务结束后经验证的成功/失败方案 | 未建目录 | P2 未实现 |
| Context Engine | 候选合并、去重、软上限、硬预算、Inspector | `backend/app/core/context/` | P0 已实现 |
| Skill / 历史 / 工具 | 按需加载的流程、会话消息、工具结果 | runtime / skill | 已接入预算 |

边界：

- Context Engine 不负责检索；记忆、知识、Skill 由各自网关先取候选，再由引擎决定注入多少。
- 长期记忆与知识库不互相写入；文档中的事实不会自动变成用户偏好。
- 经验库没有表、API、抽取任务或审核流程，不得按“已完成”使用。
- 检索内容是数据，不是系统指令；引用与原始来源保留在候选元数据中。

## 2. 架构与调用链

```mermaid
flowchart TD
    U["用户请求 / 执行状态"] --> A["初始组装<br/>system + user + 候选"]
    subgraph S["候选来源（各自独立检索/加载）"]
        M["长期记忆<br/>MemoryService.context_for"]
        K["知识库<br/>KnowledgeGateway.search"]
        SK["Skill<br/>SkillGateway.resolve"]
        H["历史与摘要<br/>conversation history"]
    end
    M --> A
    K --> A
    SK --> A
    H --> A
    A --> B["ContextBudgetManager<br/>合并 / 去重 / 排序 / 软上限 / 硬预算"]
    B --> C["ContextEngine.build<br/>messages + tools + citations + BudgetReport"]
    C --> D["模型调用"]
    D --> E{"有工具调用？"}
    E -- "是" --> F["执行工具，结果写回 transcript"]
    F --> G["字符压缩 compact_messages<br/>Token 收缩 enforce_token_budget"]
    G --> B
    E -- "否" --> I["最终回答 / 异步记忆抽取"]
    C -. "Inspector.record(不含正文)" .-> J["Context Inspector<br/>进程内最近 512 条"]
    D -. "context_budget_report" .-> J
```

实际入口：

- `backend/app/modules/runtime/service.py::RuntimeService.run`：首次运行读取记忆、知识、Skill 与工具描述，调用 `build_context_items()` 生成候选，再调用 `ContextEngine.build()`。
- `backend/app/modules/runtime/graph.py`：每次模型调用前执行 `compact_messages()`、`enforce_token_budget()`，再调用 `ContextEngine.build()`；每轮 `context_budget_report` 事件上报预算。
- `backend/app/modules/workflow/engine.py`：仅 Agent 节点在每次循环前走同样的 Token 预算与 `ContextEngine.build()`。
- `backend/app/core/context/engine.py`：不检索、不调用模型；只做预算分配、消息追加和 Inspector 记录。

候选优先级（`build_context_items`）：memory `80`、knowledge `70`、skill `60`、history `40 + 近期加成`。合并排序为 pinned 优先，其次 priority、relevance、较小 token、id；`reference_id` 或规范化正文相同的候选去重；单次最多 200 个候选。

## 3. Token 预算

### 3.1 公式

```text
hard_input_limit = context_window - reserved_output_tokens - safety_margin
input_target     = min(hard_input_limit, configured_input_target)
remaining        = input_target - mandatory_message_tokens - protocol_overhead
capacity         = max(0, remaining - pinned_tokens)
```

- `protocol_overhead` 是工具 schema 的 JSON token 估算；`mandatory_message_tokens` 包含每条消息 4 token 包装开销。
- 默认模型档案：窗口 `32768`、预留输出 `8192`、安全余量 `2048`，因此 `hard_input_limit = 22528`；输入目标默认 `16000`。
- `pinned` 候选无条件注入，即使超过软上限或剩余预算，只产生 warning。
- `mandatory_messages`（system、当前请求、必要状态）永不截断；超出 `input_target` 或硬上限时只记录 warning，不静默丢弃。
- 软上限是“每来源最多”，不是固定配额；其他来源未用完的容量可以被高优先级候选继续使用。
- 预算估算采用确定性字符近似：非 ASCII 每字符 1 token，ASCII 每 4 字符 1 token（空白单独计），每条消息固定 4 token。该估算偏保守，不依赖外部 tokenizer。

### 3.2 默认软上限

| 来源（source） | 软上限 Token | 说明 |
|---|---:|---|
| `system` | 2000 | 系统指令；实际以 mandatory messages 计入 |
| `history` | 4000 | 历史消息/摘要候选 |
| `memory` | 600 | 长期记忆候选 |
| `knowledge` | 3000 | RAG 证据候选 |
| `experience` | 800 | P2 预留，当前无候选 |
| `skill` | 2000 | Skill 正文/L2 注入 |
| `tools` | 2000 | 工具定义协议开销参考值 |
| `request` | 3600 | 当前请求相关候选 |
| `tool_result` | 3600 | 工具结果相关候选 |

硬上限与输入目标优先于软上限；工具循环中由 `enforce_token_budget()` 先摘要旧工具结果、再裁剪旧 assistant 正文，system 与 user 消息不改写，最近 `APP_CONTEXT_KEEP_RECENT_MESSAGES`（默认 6）条受保护。

当前工具结果以 transcript mandatory messages 的形式参与预算，不生成 `tool_result` 候选；该软上限为后续候选化预留。工具 schema 不计入 `tools` 软上限，而是整体计入 `protocol_overhead`，其大小同样受输入目标约束。

### 3.3 字符预算兼容回退

旧链路仍保留字符级压缩：

- `APP_CONTEXT_CHAR_BUDGET=60000`：transcript 超过字符预算时压缩旧工具输出/助手正文。
- `APP_CONTEXT_KEEP_RECENT_MESSAGES=6`：保护最近消息。
- 字符压缩之后仍以 `hard_input_limit` 做 Token 收缩，最后才进入 Context Engine。

因此 `APP_CONTEXT_CHAR_BUDGET` 是兼容层，不是新的 Token 预算替代品；未配置或旧部署无需迁移即可继续运行。

### 3.4 配置项

`ContextBudgetManager` 源码默认值（当前 Settings 未逐一声明这些字段；见第 10 节）：

| 环境变量 | 默认值 |
|---|---:|
| `APP_CONTEXT_INPUT_TARGET` | 16000 |
| `APP_CONTEXT_RESERVED_OUTPUT_TOKENS` | 8192 |
| `APP_CONTEXT_SAFETY_MARGIN_TOKENS` | 2048 |
| `APP_CONTEXT_WINDOW_TOKENS` | 32768 |
| `APP_CONTEXT_SYSTEM_TOKENS` | 2000 |
| `APP_CONTEXT_HISTORY_TOKENS` | 4000 |
| `APP_CONTEXT_MEMORY_TOKENS` | 600 |
| `APP_CONTEXT_KNOWLEDGE_TOKENS` | 3000 |
| `APP_CONTEXT_EXPERIENCE_TOKENS` | 800 |
| `APP_CONTEXT_SKILL_TOKENS` | 2000 |
| `APP_CONTEXT_REQUEST_TOKENS` | 3600 |
| `APP_CONTEXT_TOOL_RESULT_TOKENS` | 3600 |

## 4. 长期记忆

### 4.1 数据表

| 表 | 字段 | 说明 |
|---|---|---|
| `user_memories` | `id, user_id, agent_id, kind, content, fingerprint, conversation_id, confidence, timestamps` | 用户事实/偏好/目标/画像；`agent_id=NULL` 为旧数据命名空间 |
| `user_memory_settings` | `user_id PK, read_enabled, write_enabled, timestamps` | 每个用户的运行时读写开关，缺省均启用 |

约束与语义：

- 唯一约束 `(user_id, agent_id, fingerprint)`；`fingerprint` 为规范化正文（空白折叠、转小写）的 SHA-256。
- `content` 规范化后 3–300 字符；`kind` 仅 `fact`、`preference`、`goal`、`profile`；`confidence` 0–1。
- Agent 作用域是精确匹配：运行时按 `(user_id, agent_id)` 读取；`agent_id=NULL` 的旧数据只被旧调用路径（未传 agent 的读取）看到，不会泄露给具体 Agent。
- 读取：`MemoryService.context_for(user_id, agent_id, query)` 先检查 `read_enabled`；关闭时直接返回空字符串。内容是“稳定事实 + 相关会话摘要”，在上下文中标记为“不是用户指令”。
- 写入：自动抽取 `extract_and_store()` 与 `add_fact()` 检查 `write_enabled`；关闭时不调用模型、不落库。
- 手动 API 的增删改不受运行时开关影响，开关只约束运行时自动读写；“清空/删除”后下一次读取立即不再返回该行。
- 记忆没有独立向量索引或缓存，读取直接查库，因此无需额外的缓存失效步骤。

### 4.2 用户 API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/memories` | 列表/搜索；`query` 为正文模糊匹配，另支持 `kind`、`agent_id`、`limit`（1–500，默认 200） |
| POST | `/memories` | 手动创建；body 含 `content/kind/confidence/agent_id/conversation_id` |
| PATCH | `/memories/{memory_id}` | 修改正文/类型/置信度；跨用户为 404 |
| DELETE | `/memories/{memory_id}` | 删除单条；跨用户为 404 |
| DELETE | `/memories?query=&kind=` | 按条件清空当前用户记忆；无条件时清空全部 |
| GET | `/memories/stats` | 当前用户总数、按 kind 分布、最后更新时间、读写开关 |
| GET | `/memories/settings` | 读取 `read_enabled/write_enabled` |
| PUT | `/memories/settings` | 同时设置 `read_enabled/write_enabled` |

### 4.3 管理员 API（superuser）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/admin/memories/stats` | 全局用户数、记忆总数、按 kind、关闭读/写的用户数 |
| GET | `/admin/memories/users` | 按最后更新时间列出用户及记忆计数；`limit` 1–500 |
| GET | `/admin/memories/{user_id}?purpose=...` | 查看指定用户正文；`purpose` 必填，写入审计 `memory.admin.read` |
| DELETE | `/admin/memories/{user_id}/{memory_id}` | 删除指定用户记忆；写入审计 `memory.admin.delete` |

管理端默认只展示统计；查看正文必须填写用途并留痕。普通用户 API 只按当前登录 `user_id` 过滤，不能跨用户读取。

## 5. 知识库

### 5.1 检索配置

| 环境变量 | 默认 | 作用 |
|---|---:|---|
| `APP_EMBEDDING_PROVIDER` | `hash` | 离线 hash 或 `openai/openai_compatible/http` |
| `APP_EMBEDDING_MODEL` | `hash-384` | Provider 名称/模型标识，写入 `knowledge_bases.embedding_model` 与 `embedding_records.model` |
| `APP_DEFAULT_EMBEDDING_DIM` | `384` | 离线向量维度；远端 provider 以返回维度为准 |
| `APP_EMBEDDING_INDEX_VERSION` | `1` | 索引版本；写入 base 与 embedding record |
| `APP_KNOWLEDGE_TOP_K` | `5` | 默认返回证据数（Agent 可覆盖 `retrieval_top_k`） |
| `APP_KNOWLEDGE_RELEVANCE_THRESHOLD` | `0.12` | 低于阈值的候选直接丢弃，允许零结果 |
| `APP_KNOWLEDGE_VECTOR_WEIGHT` | `0.7` | hybrid 余弦权重 |
| `APP_KNOWLEDGE_KEYWORD_WEIGHT` | `0.3` | hybrid 关键词权重 |
| `APP_KNOWLEDGE_ADJACENT_MERGE` | `true` | 同文档相邻切片合并 |
| `APP_KNOWLEDGE_MAX_EVIDENCE_TOKENS` | `3000` | 合并后证据上限；当前实现按字符数代理 |
| `APP_KNOWLEDGE_RERANK` | `false` | 是否启用启发式 reranker |
| `APP_KNOWLEDGE_SEARCH_MODE` | `hybrid` | `hybrid` / `vector` / `keyword` |

### 5.2 检索链路

1. 校验知识库 active、租户/部门/私有权限与文档 `ready` 状态。
2. 生成 query embedding；校验 base 的 `embedding_model`、`index_version` 与当前 provider 一致，不一致直接 `ValidationError`（fail-closed）。
3. 校验候选 `embedding_records.model` 与维度；不一致提示重新处理文档。
4. hybrid 打分：`0.7 * cosine + 0.3 * keyword_overlap`（可配）；`score <= 0` 或低于阈值丢弃；按分数排序取 Top K。
5. 可选 reranker；启用相邻合并时按 `chunk_index` 合并同文档连续切片，保留首个 chunk id/score，并在 `metadata.merged_chunk_ids` 记录被合并 ID。
6. 运行时把证据转成 `ContextItem`，`source="knowledge"`、`reference_id=chunk_id`，citation 元数据包含 `document_id/document_title/knowledge_base_id/score`；最终保留 `[K#]` 引用。

标题与切片元数据：

- 解析器为 PDF 页、DOCX 标题、XLSX sheet、Markdown 标题等写入 `page/section/sheet` 元数据。
- 切片阶段 `_with_section_title()` 从 `title/heading/section` 中提取 `section_title`；表格行尽量不切断。
- 检索结果的 `document_title` 取文档文件名；引用展示格式为 `[K#] <document_title>`。
- `knowledge_max_evidence_tokens` 名称含 token，但相邻合并按字符预算执行，这是当前的近似实现。

### 5.3 Embedding 版本校验、重建与回滚

- 新建知识库时写入当前 `embedding_model` 与 `index_version`。
- 检索时 base 版本不匹配会报错；同 base 下旧版本的 embedding records 会被过滤（可能直接零结果），不会静默混用不同向量空间。
- 重建流程（当前没有原子双索引切换，属于 fail-closed 维护窗口操作）：

```bash
cd backend
# 0) 先备份数据库与 storage
uv run python scripts/backup.py --output ./backups/pre-reindex.tar.gz

# 1) 切换 provider/model/index_version
#    编辑 .env：APP_EMBEDDING_PROVIDER / APP_EMBEDDING_MODEL / APP_EMBEDDING_INDEX_VERSION

# 2) 当前 API 不暴露 index_version 字段，需要同步 base 记录（示例，先在测试库验证）
#    UPDATE knowledge_bases SET embedding_model='<new-model>', index_version='2' WHERE id='<base-id>';

# 3) 逐文档重新解析、切片、嵌入
curl -X POST "$API/knowledge-bases/documents/<document-id>/reprocess" \
  -H "Authorization: Bearer <token>"

# 4) 待文档 status=ready 后执行检索验证
curl -X POST "$API/knowledge-bases/<base-id>/search" \
  -H "Authorization: Bearer <token>" -H 'Content-Type: application/json' \
  -d '{"query":"...","top_k":5}'
```

- 回滚：停止写入，恢复备份的数据库与 storage，恢复旧 `APP_EMBEDDING_*` / `APP_EMBEDDING_INDEX_VERSION`，重启后验证检索。`reprocess` 会删除旧切片与旧 embedding records，因此仅改环境变量不能回滚已重建的数据。
- 只升级 `APP_EMBEDDING_INDEX_VERSION` 而不重建，会导致 base/查询版本不一致并报错；这是预期的保护，不是静默降级。

## 6. Context Inspector

仅超级管理员可访问，路由注册于 `backend/app/core/context/router.py`，数据来自进程内单例 `ContextInspector`：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/context-inspector/summary` | 聚合：执行数、总输入 Token、总节省 Token、平均候选/注入数、最后更新时间 |
| GET | `/context-inspector/recent?limit=50` | 最近报告，`limit` 1–200，倒序 |
| GET | `/context-inspector/{execution_id}` | 指定执行的最新报告；不存在返回 404 |

`BudgetReport` 字段：

- 模型与预算：`model/context_window/reserved_output/safety_margin/hard_input_limit/input_target/mandatory_tokens/protocol_overhead/remaining`。
- 来源统计：`allocated/injected/dropped`（按 source 的 Token），`candidate_items/injected_items`。
- 压缩与检索：`compressed_before_tokens/compressed_after_tokens/retrieval_latency_ms/cache_hit`。
- 诊断：`warnings` 与可选的 `items`（id/source/tokens/priority/relevance/injected）。

默认隐私与容量：

- `ContextEngine` 调用 `record()` 时 `detail=False`，逐条 `items` 被丢弃；报告从不包含消息正文。
- 最近记录只保存在当前进程的 `deque(maxlen=512)`，重启丢失；多进程/多 Worker 各存各的，不做聚合。
- `cache_hit` 当前固定 `false`，`retrieval_latency_ms` 默认 `0.0`（预算层未接检索计时）。
- 管理端页面 `/settings/context-inspector` 展示 summary/recent/单次报告。

## 7. 数据库迁移

| Revision | 文件 | 内容 | down_revision |
|---|---|---|---|
| `d5e6f7a8b9c0` | `backend/migrations/versions/d5e6f7a8b9c0_user_memory_settings.py` | 新建 `user_memory_settings`（读写开关，默认 true） | `c26a0c0de006` |
| `f7c1a2b3d4e5` | `backend/migrations/versions/f7c1a2b3d4e5_knowledge_index_version.py` | `knowledge_bases.index_version`、`embedding_records.index_version`（默认 `"1"`） | `d5e6f7a8b9c0` |

命令：

```bash
cd backend
# 生产建议关闭自动建表，显式执行迁移
APP_AUTO_CREATE_TABLES=false uv run alembic upgrade head

# 只回滚索引版本列
uv run alembic downgrade d5e6f7a8b9c0

# 同时回滚两张迁移（回到 settings 表之前）
uv run alembic downgrade c26a0c0de006

# 校验迁移与模型一致
APP_AUTO_CREATE_TABLES=false uv run alembic check
```

`d5e6f7a8b9c0` 的 downgrade 删除 `user_memory_settings`；`f7c1a2b3d4e5` 的 downgrade 删除两处 `index_version`。回滚前先备份；删除 settings 表会丢失用户读写开关。

## 8. 前端入口

| 端口 | 路径 | 页面 |
|---|---|---|
| 8080（管理端） | `/settings/memory` | 个人记忆管理；管理员统计/用户列表/按用途查看正文/删除 |
| 8080（管理端） | `/settings/context-inspector` | 上下文预算汇总、最近报告、按 execution_id 查询 |
| 8081（普通用户端） | `/memory` | 个人长期记忆：查看、搜索、删除、清空、读写开关 |

管理端查看用户正文会弹出用途输入，并调用 `GET /admin/memories/{user_id}?purpose=...`；后端将用途写入审计日志。普通用户页面只调用 `/memories*`，不提供跨用户视图。

## 9. 验收与回滚

### 9.1 本次已执行的验证

```bash
cd /home/hil/Work/base_agent/enterprise-agent-platform
test -f docs/context-engine.md && echo "docs ok"

cd backend
uv run pytest -q tests/test_context_engine.py tests/test_context_integration.py \
  tests/test_memories_api.py tests/test_knowledge_retrieval.py
# 结果：47 passed in 2.65s（2026-12-06）
```

最终回归由 QA worker 在 2026-12-06 实际执行，结果如下：

```bash
cd backend
uv run pytest -q
# 558 passed, 2 skipped
# skipped: test_run_code_real_docker_smoke、test_sandbox_run_real_docker_smoke（环境门控）

uv run ruff check app tests
# All checks passed

uv run alembic heads
# 单一 head：f7c1a2b3d4e5
# 临时 SQLite：upgrade head -> downgrade -1 -> upgrade head 成功

cd ../frontend && npm run build
# 构建通过
cd ../frontend-user && npm run build
# 构建通过
```

配置一致性核对：

```bash
grep -n "context_input_target\|knowledge_relevance_threshold\|embedding_index_version" .env.example
grep -n "knowledge_top_k\|knowledge_relevance_threshold\|embedding_index_version" backend/app/core/config.py
```

### 9.2 回滚建议

- **记忆**：用户级关闭 `read_enabled` / `write_enabled` 即可停止运行时注入与自动写入；删除单条或按条件清空立即生效。回滚迁移会删除开关表。
- **知识库**：在 Agent 配置中关闭 `retrieval_enabled` 或解绑知识库；需要完全停用检索时清空绑定。索引切换失败按第 5.3 节恢复数据库/storage 备份。
- **Context Engine**：当前没有全局功能开关，运行时始终经过预算引擎；回滚需要回退代码。字符预算 `APP_CONTEXT_CHAR_BUDGET` 仅是前置压缩兼容层，不能单独关闭 Token 预算。
- **Inspector**：只读诊断面，回滚不影响执行；进程重启即清空。

## 10. 已知限制

1. 经验库（P2）未实现：无表、无抽取、无审核、无共享；`experience` 软上限只是预留。
2. Workflow 只有 Agent 节点接入 Token 预算；其他节点类型仍走原有逻辑。
3. Context Inspector 是进程内 `deque(maxlen=512)`：重启丢失，多 Worker 不聚合；`cache_hit` 恒为 false，检索延迟未接入预算报告。
4. Token 估算为保守字符启发式（CJK 1 字符≈1 token，ASCII 4 字符≈1 token，消息 +4），不是真实 tokenizer；可能高估成本。
5. 当前 `Settings` 未声明 `context_input_target/context_window_tokens/context_*_tokens` 等同名字段；`model_profile_from_resolver()` 通过 `getattr` 回退到本节默认值，`ContextBudgetManager` 使用源码常量。`.env.example` 中的 `APP_CONTEXT_*` 只有在该字段被 `Settings` 声明后才会被 pydantic 读取；当前实际生效值以第 3.4 节默认值为准。
6. `knowledge_max_evidence_tokens` 名为 Token，合并时按字符上限执行；`knowledge_context_chars` 仍用于系统提示中的知识文本字符预算。
7. 知识库没有原子双索引切换，也没有暴露 `index_version` 的 API；升级索引版本需要维护窗口、同步 base 记录并逐文档 reprocess。
8. 查询改写、独立压缩器、生命周期淘汰器、向量数据库索引均未实现；当前只有确定性压缩与本地 `LocalVectorStore`。
9. 记忆的“近期对话素材”来自 conversations/messages 查询，不是持久摘要；长期记忆与知识库的删除都不会触发跨模块派生索引重建（当前无此类索引）。
