# 上下文、文件知识、长期记忆与调度自检报告（G、H、K、P18–P20）

> 负责编号：`G01–G09`、`H01–H12`、`K01–K06`、`P18–P20`，共 30 项。
> 审查范围：`backend/app/core/context/`、`backend/app/modules/runtime/`、`backend/app/modules/knowledge/`、`backend/app/modules/memory/`、`backend/app/modules/execution/`、`backend/app/modules/files/`、`backend/app/modules/permission/`、`backend/app/infrastructure/model_gateway/` 及相关测试。
> 审查方式：只读源码、迁移、配置与现有测试；未修改源码/配置/依赖；未读取 `.env`、密钥、`data/platform.db` 或真实用户数据；未执行破坏性操作。
> 环境事实：本阶段接入的是 OpenAI 兼容线上 API（`openai_compatible` Provider），本地模型权重、本地 tokenizer、GPU/显存与本地推理后端尚未接入。因此涉及“本地模型摘要质量、Embedding 质量、真实 token 计数、压缩前后正确率”的结论一律标记**无法确认**，不据线上 API 行为推断本地模型表现。
> 基线：`hil@a56edb2`（与 `README.md` 索引基线一致）。

## 交接状态（给主控）

- 已完成：G、H、K、P18–P20 全部 30 项的源码调用链追踪、状态分级、问题与优先级判定，并写入本文件。
- 已运行：仅运行与本报告直接相关的隔离测试（命令与结果见第 7 节）；未运行全量测试、未调用真实模型、未读取真实数据。
- 未完成/无法确认：本地 Embedding/重排模型实测、真实 tokenizer 对齐、压缩前后任务正确率对照、同会话并发冲突的端到端复现、模型后端并发上限。这些需要后续环境或主控授权。
- 当前状态：本 omp 在 pane 空闲待命；不轮询、不另开进程、不调用模型。主控通知后再继续。

## 证据等级

沿用 `README.md` 第 1.2 节：E0 无证据；E1 文档/配置；E2 源码存在但无调用链；E3 源码+调用链；E4 E3+运行测试。表中“验证”列给出等级与具体依据；只有 E4 才标“已实现”并声称测试通过。

---

## 0. 关键调用链

### 0.1 初始上下文装配与文件知识注入

```mermaid
flowchart TD
  A["POST /executions<br/>ExecutionService.create_execution<br/>execution/service.py:601"] --> B["RuntimeService.run<br/>runtime/service.py:207"]
  B --> C["MemoryService.retrieve_items<br/>memory/service.py:242"]
  B --> D["KnowledgeService.search<br/>knowledge/service.py:696<br/>按 base/document 授权过滤"]
  D --> E["LocalVectorStore.search<br/>vector_store.py:137<br/>cosine + keyword"]
  B --> F["ContextEngine.build<br/>core/context/engine.py:37<br/>候选预算分配"]
  F --> G["build_initial_messages<br/>runtime/context.py:278<br/>system+history+user"]
  G --> H["LangGraph state.messages<br/>runtime/service.py:460"]
  H --> I["agent_node 每次模型调用<br/>graph.py:329 compact_messages<br/>graph.py:398 enforce_token_budget<br/>graph.py:414 ContextEngine（仅 mandatory）"]
```

### 0.2 文件上传到跨会话检索

```mermaid
flowchart LR
  U["POST /knowledge-bases/{id}/documents<br/>knowledge/router.py:68"] --> S["KnowledgeService.upload_document<br/>service.py:379"]
  S --> P["parse_document<br/>parsers.py:490<br/>PDF/DOCX/XLSX/CSV/PPTX/OCR"]
  P --> C["chunk_sections<br/>chunking.py"]
  C --> E["EmbeddingProvider.embed<br/>embeddings.py:32/71"]
  E --> DB[("documents / document_chunks /<br/>embedding_records<br/>knowledge/models.py:38/83/107")]
  DB --> R["KnowledgeService.search<br/>service.py:696"]
  R --> A["Execution 的 system prompt<br/>runtime/context.py:162/233"]
```

### 0.3 调度与事件

```mermaid
flowchart TD
  A["create_execution<br/>service.py:601"] --> B["scheduler.admit<br/>service.py:747"]
  B --> C["scheduler.submit<br/>service.py:1218"]
  C --> D["ExecutionScheduler._dispatch<br/>scheduler.py:276<br/>global 8 / per-user 2 / per-agent N"]
  D --> E["runner → _execute_task"]
  E --> F["ExecutionEventSink.emit<br/>events.py:90<br/>每个事件一次 DB commit"]
  F --> G["ExecutionEventBroker.publish<br/>events.py:57<br/>队列满则丢弃"]
  G --> H["SSE stream_execution<br/>execution/router.py:157<br/>按 seq 回放持久化事件"]
```

---

## 1. 上下文工程与压缩摘要（G）

| 编号 | 状态 | 源码证据（路径:行号/函数） | 实际实现、调用链与问题 | 建议 | 优先级 | 验证证据 |
|---|---|---|---|---|---|---|
| G01 | 部分实现 | `backend/app/modules/runtime/context.py:233 build_system_prompt`、`:278 build_initial_messages`、`:515 render_platform_context`；`backend/app/modules/runtime/service.py:291-304,435-443`；`backend/app/modules/runtime/graph.py:329-353,414-425` | 实际顺序：L0 系统提示（`PLATFORM_KERNEL_PROMPT`）→ Agent `system_prompt` → `task_prompt` → `tool_instructions` → 每个 Skill 的完整 `instructions` 与参考文件名 → `_knowledge_block` 检索片段（带 `[K#]`）→ 工作区资源清单 → `PLATFORM_OUTPUT_RULES`；随后 history → 当前 user；每次模型调用前再在末尾追加一条临时 system（时间/用户/Agent/工作区/长期记忆）。工具 schema 不在消息内，由 Provider 的 `tools` 字段单独发送。**问题**：① 初始化时 `ContextEngine.build` 返回的 `bundle.messages` 被丢弃（`service.py:332-443` 只用 `bundle.items` 过滤，再用 `build_initial_messages` 重建），两套装配逻辑并存；② 每次调用追加的 L0 system 与工具 schema 在调用前才进入，初始预算报告不包含它们；③ Skill 是整段注入，不是按需展开。 | 统一为单一路径：用 `ContextEngine` 的输出直接构造消息，或明确把 `build_initial_messages` 作为唯一装配器并删除 `bundle.messages` 的无效路径；把 L0/工具 schema 纳入同一预算。 | P2 | E3：源码调用链完整；无运行观测证明两套装配结果一致。 |
| G02 | 部分实现 | `backend/app/core/context/tokenizer.py:25 count_tokens`、`:56 count_message_tokens`；`backend/app/core/context/budget_manager.py:73-77` | 预算全部使用自研确定性估算：非 ASCII 每字符 1 token，ASCII 可见字符/空白各按 4 字符 1 token 向上取整，每条消息固定 4 token，`tool_calls/function_call` 序列化后计数。**问题**：未使用当前模型的 tokenizer（本地模型 BPE 或服务端统计）；中文按 1 字符=1 token、英文按 4 字符=1 token，均无实测误差；工具 schema 只按 `json.dumps` 字符估算，不含 Provider 模板开销。预算结果只能作保守近似，不能保证不超窗。 | 接入所选模型 tokenizer（本地可离线打包），或至少在每次响应后用服务端 `prompt_tokens` 校准并记录误差；把估算误差、模型名、tokenizer 版本写入 `BudgetReport`。 | P1 | E3：`tests/test_context_engine.py:70-99` 只验证估算公式，不验证与实际模型一致。 |
| G03 | 部分实现 | `backend/app/modules/runtime/context.py:450 model_profile_from_resolver`；`backend/app/modules/runtime/graph.py:398-412`；`backend/app/core/config.py:138-155` | `context_window` 只从 `resolved.extra["context_window"]` 读取，缺失时回退 `getattr(settings, "context_window_tokens", 0)`；`config.py` 中**没有** `context_window_tokens`、`context_safety_margin_tokens`、`context_input_target` 三个字段（全仓仅 `getattr` 读取处出现），因此实际固定回退 `32768 / 2048 / 16000`。`max_output` 取 Agent 快照或模型配置。**问题**：① 没有字段强制校验 Provider 声明的窗口与实际后端一致；② 每次调用的 `enforce_token_budget` 只按 `context_window - max_output - margin`，**没有扣除工具 schema**（`ContextRequest` 未传 `tools`，见 `graph.py:417-421`），工具多时会真实超窗；③ reasoning/thinking token 未单列，若后端把推理计入输出，预留空间可能不足。 | 在 Agent/模型配置中显式声明 `context_window`、`max_output`、`tokenizer`、`supports_reasoning`；每次调用把 `tools` 传入 `ContextRequest`；预留 reasoning 预算或在响应后校验 `prompt_tokens + completion_tokens`。 | P1 | E3：`runtime/context.py:450-478` 与 `graph.py:398-421` 可复核；`config.py` 无对应字段；无真实模型超窗实验。 |
| G04 | 部分实现 | `backend/app/modules/runtime/graph.py:329-338`、`:398-412`；`backend/app/core/context/budget_manager.py:59-67`；`backend/app/core/config.py:154-155` | 每次 `agent_node` 先按 `context_char_budget=60000` 做字符压缩，再按 `hard_input_limit = context_window - max_output - safety_margin` 做 token 压缩；`ContextEngine.compute_window` 同时保留 `input_target=16000`，但图中只用 `enforce_token_budget`，**没有使用 target**，也没有在预算接近上限时预留“最后一次总结调用”。 | 明确两级阈值：`target`（常规）与 `hard`（紧急）；接近 hard 时禁止新工具、预留一次纯总结调用；把触发原因、前后 token、压缩次数写入事件。 | P2 | E3：`tests/test_context_integration.py:220-260` 验证压缩保留 system/user/tool 配对；未验证阈值触发时机。 |
| G05 | 部分实现 | `backend/app/modules/runtime/context.py:711 compact_messages`、`:766 enforce_token_budget`；`backend/app/modules/runtime/graph.py:329-345`；`backend/app/modules/runtime/checkpoint.py:26-41` | 压缩只在本次模型调用的局部副本上发生；LangGraph checkpoint 保留原始完整 `messages`，因此原始历史可恢复。压缩策略是确定性的：旧 `tool` 消息替换为 `{compacted, original_chars, digest, status, output_keys}` 摘要，旧 `assistant` 正文截断到 400 字符；system/user 永不改写。**问题**：摘要不持久化，每次调用重新计算；没有“查看原始历史/恢复压缩前版本”的用户入口；跨 execution 的历史另走 `_history`，会丢弃全部 `tool` 消息（见 G06）。 | 在事件中记录压缩前后 token、被压缩消息 id；增加按需读取原始 checkpoint 的管理接口（受权限控制）；把跨 execution 的工具证据保留策略与 checkpoint 策略统一。 | P2 | E3：`tests/test_agent_loop.py:375-437` 验证摘要与不修改原 transcript；未验证恢复入口。 |
| G06 | 部分实现 | `backend/app/modules/runtime/context.py:711-763`；`backend/app/modules/execution/service.py:1675-1693 _history`；`:1967` 把 `output_payload["tool_calls"]` 写入 assistant 消息 | 单次 Run 内：system（含 task/约束）、user、plan reminder 不被改写；tool 消息保留 `tool_call_id` 配对，只替换正文，因此协议配对完整。**问题**：① 压缩后的 tool 结果只剩状态/摘要/输出键，关键证据（金额、条款、页码内容）丢失，模型只能重新调用；② 跨 execution 构建历史时 `if row.role == "tool": continue` 直接丢弃所有工具消息，同时 assistant 消息保存的是最终回复，导致上一轮的工具证据完全不可见；③ 未完成事项只依赖 plan reminder，没有显式“已完成/未完成/下一步”清单；④ 若某次 completed assistant 恰带 `tool_calls`（边界路径），下一轮会发送没有配对 tool 结果的 assistant 消息，OpenAI 兼容端可能 400。 | 压缩摘要保留任务关键字段与来源引用；跨 execution 历史按“user/assistant 最终答复”重建时明确声明不保留工具细节，或改为保留可引用的 artifact/事件 id；在 Run 结束时生成确定性“已完成/未完成”摘要并随状态返回。 | P1 | E3：`execution/service.py:1675-1693` 与 `context.py:711-763` 可复核；无跨轮工具证据保留测试。 |
| G07 | 部分实现 | `backend/app/modules/runtime/context.py:687-709 _tool_summary`、`:711-763` | 摘要由确定性代码生成（SHA-256 摘要 + 结构字段），不调用本地模型，因此不存在“弱模型摘要幻觉”。**问题**：没有验证摘要是否保留了回答所需的关键事实；没有多次压缩后的信息漂移测试；没有“摘要失败/超长时回退到原文裁剪”的对照；`_tool_summary` 只保留 `status/ok/error/error_code/retryable/output_keys`，业务字段全部丢失。 | 为不同工具定义可配置的“关键字段保留表”；对压缩前后做任务正确率对照；对无法安全摘要的工具结果保留原文分页引用，而非仅 digest。 | P2 | E3：`tests/test_agent_loop.py:375-404` 只断言 `output_keys`，不评估信息保真。 |
| G08 | 部分实现 | `backend/app/core/context/merger.py:32-53 merge_items`；`backend/app/core/context/budget_manager.py:81-154`；`backend/app/modules/skill/service.py:724-753` | 候选去重键：有 `reference_id` 按引用去重，否则按空白归一化后的全文；排序 pinned → priority → relevance → token 数 → id；按 source 软限额与全局 target 丢弃。Skill 有 `skill_max_loaded=4` 与字符预算，知识有 `knowledge_max_evidence_tokens=3000`。**问题**：工具结果、历史消息没有跨轮去重；同一文件的不同 chunk 可能在相邻合并后重复；无关 Skill 仍会被整段注入（只要预算允许）；没有“重复上下文占比”指标。 | 对历史/工具结果增加按 digest/工具签名去重；对知识块按 document+chunk 去重；记录每类来源的候选/注入/丢弃 token。 | P2 | E3：`tests/test_context_engine.py:261-300` 验证去重与排序；无重复上下文占比观测。 |
| G09 | 部分实现 | `backend/app/core/context/types.py:46-73 BudgetReport`；`backend/app/core/context/inspector.py:39-104`；`backend/app/modules/runtime/graph.py:340-345,426-433` | 已有 `allocated/injected/dropped/compressed_before_tokens/compressed_after_tokens/retrieval_latency_ms/cache_hit/warnings/items`；事件 `context_compacted` 带 `chars_saved/tokens_saved/token_budget/messages`；`context_budget_report` 带完整 report；inspector 提供 summary/recent。**问题**：每次调用的 report 只统计 `mandatory_messages` 与（初始阶段的）候选，不拆分 system/history/tools/skill/knowledge 的真实 token；没有压缩次数、压缩耗时、摘要版本；`retrieval_latency_ms` 固定 0；`cache_hit` 固定 false。 | 在每次模型调用后写入真实 `prompt_tokens` 与估算差值；按来源拆分统计；记录压缩次数/耗时/摘要版本；把 `retrieval_latency_ms` 从 `KnowledgeService.search` 回填。 | P2 | E3：`tests/test_context_engine.py:303-360` 验证 inspector 不泄露内容；无真实 token 对照。 |

---

## 2. 向量库、Embedding、文件知识与长期记忆（H）

| 编号 | 状态 | 源码证据（路径:行号/函数） | 实际实现、调用链与问题 | 建议 | 优先级 | 验证证据 |
|---|---|---|---|---|---|---|
| H01 | 已实现 | `backend/app/modules/knowledge/models.py:83 DocumentChunk`、`:107 EmbeddingRecord`；`backend/app/modules/knowledge/vector_store.py:106 LocalVectorStore`、`:137 search`；`backend/app/modules/knowledge/repository.py:139 list_retrieval_rows` | 没有外部向量库。向量以 JSON 列表存在 `embedding_records.vector`，查询时按授权范围把候选 chunk+embedding 全量载入内存，Python 逐条 `cosine_similarity` + 关键词分数排序；默认 `knowledge_search_mode=hybrid`、`knowledge_top_k=5`、`knowledge_relevance_threshold=0.12`。**限制**：无 ANN 索引，候选集随文档量线性增长；维度默认 384；距离为余弦；metadata filter 只支持文档字段。 | 在文档量增长前引入本地 ANN（如 sqlite-vec/FAISS）或至少分页候选；保留当前实现作为小规模回退。 | P2 | E4：`vector_store.py:137-173` 调用链完整；`tests/test_knowledge_retrieval.py` 全绿（第 7.1 节，41 passed），覆盖权重/阈值/top_k/相邻合并/版本不匹配拒绝。 |
| H02 | 部分实现 | `backend/app/modules/knowledge/embeddings.py:32 HashEmbeddingProvider`、`:71 OpenAICompatibleEmbeddingProvider`、`:119 create_embedding_provider`；`backend/app/core/config.py:87-104` | 默认 `hash-384`：ASCII 按词+字符三元组签名哈希，中文按单字哈希，L2 归一化；完全离线、确定性。可选 `openai_compatible` 调用 `/embeddings`。入库与查询使用同一 `create_embedding_provider`，并在检索前校验 `embedding_model`、`dim`、`index_version` 一致（`knowledge/service.py:635-694`）。**问题**：`hash` 不是语义模型，同义改写/专业术语/跨语言检索能力很弱；没有本地神经 Embedding 权重、tokenizer、显存与批处理配置；`OpenAICompatibleEmbeddingProvider.embed` 每次请求新建 `httpx.AsyncClient`，无批大小/超时重试。 | 明确 `hash` 只作离线占位；接入本地 Embedding 服务时增加批大小、超时、重试、维度校验；入库/查询共用同一客户端与版本号。 | P1 | E3：`tests/test_knowledge.py:216-238` 验证确定性与默认 Provider；未评估语义检索质量。 |
| H03 | 部分实现 | `backend/app/modules/knowledge/embeddings.py:17 EmbeddingProvider Protocol`、`:119-138`；`backend/app/modules/knowledge/service.py:545-611 _process_locked`、`:635 _validate_retrieval_index` | 适配接口存在：只要实现 `name/dimension/index_version/embed` 即可替换；`openai_compatible` 可指向本地 OpenAI 兼容 Embedding 服务。**问题**：没有“本地模型权重路径/设备/批大小”配置；没有全库重建索引命令，只有单文档 `reprocess_document`（`service.py:483`）；换模型后旧文档需逐篇重处理，且没有迁移进度/回滚；`knowledge_bases.embedding_model/index_version` 在建库时固定，换 Provider 会直接拒绝检索而非自动重建。 | 增加 `knowledge reindex` 管理命令（按 base 分批、记录进度、失败重试、可回滚旧索引）；在 Provider 配置中声明设备/批大小/维度；迁移期间允许双版本索引。 | P2 | E3：`tests/test_knowledge_retrieval.py:322-391` 覆盖模型/维度/版本不匹配拒绝；无重建演练。 |
| H04 | 部分实现 | `backend/app/modules/knowledge/parsers.py:490 parse_document`、`:309 _parse_pdf`、`:354 _parse_docx`、`:397 _parse_xlsx`、`:461 _parse_csv`、`:215 _parse_converted`、`:249 _ocr_pdf`；`backend/app/modules/knowledge/chunking.py:80 chunk_text`；`service.py:545-611` | 上传后：存储 → `detect_kind` → 解析为 `ParsedSection`（PDF 按页、XLSX 按 sheet、PPTX 经 LibreOffice 转 PDF 按页）→ `chunk_sections`（按段落/表格行，保留 page/sheet/slide/section 元数据）→ Embedding → `document_chunks`/`embedding_records` → 检索 → 可选 `HeuristicReranker`（默认关闭，`config.py:102 knowledge_rerank=False`）→ `_knowledge_block` 注入并给 `[K#]`。**问题**：图片只支持“扫描 PDF 经 OCR”，不支持独立图片文件；表格被转为文本，跨行结构/公式/合并单元格会丢失；`knowledge_max_pages=500`、`knowledge_max_chunks=5000`、`_MAX_SHEET_ROWS=5000` 会静默截断并仅写 `truncated` 元数据；重排默认关闭。 | 对表格保留结构化单元格/公式；独立图片走 OCR 或多模态；截断时在检索结果和 UI 明示；评估后默认开启重排或提供按知识库开关。 | P2 | E3：`tests/test_knowledge.py:277-428,945-1000` 覆盖文本/Office/PDF/OCR 解析；未覆盖复杂表格与图片。 |
| H05 | 部分实现 | `backend/app/modules/knowledge/vector_store.py:11 _TOKEN`、`:41 keyword_overlap`、`:128 _score`；`backend/app/core/config.py:95-102`；`backend/app/modules/knowledge/service.py:102-110` | 混合检索已实现：`score = 0.7*cosine + 0.3*keyword_overlap`，可选 `HeuristicReranker`。**问题**：① 中文关键词正则 `[\u3400-\u9fff]+` 把连续中文整段作为一个 token，`"年度报告"` 与 `"2024年度报告摘要"` 无交集，中文关键词分数几乎失效；② `hash` Embedding 是字符级哈希，无同义/语义能力；③ 没有中文、专业术语、数字、表格的检索评测集；④ `knowledge_rerank` 默认 False，重排能力未生效。 | 中文改用字级/二元组或接入本地分词；对数字/表格单元格建立可检索字段；建立脱敏评测集，记录 Recall@k/MRR；再决定是否默认开启重排。 | P1 | E3：`tests/test_knowledge_retrieval.py:69-192` 只覆盖英文/简单权重；无中文检索评测。 |
| H06 | 已实现 | `backend/app/modules/knowledge/service.py:120 _base_readable`、`:147 _document_readable`、`:696-787 search`、`:469-481 delete_document`；`backend/app/modules/knowledge/repository.py:139-165` | 检索前强制授权：先按 `tenant_id/owner/access_scope/department/显式 grant` 过滤知识库，再逐文档过滤；只把 `status=ready` 且 `DocumentChunk.version == Document.version` 的 chunk 载入；删除文档时同步删除 `embedding_records` 与 `document_chunks`（`repository.py:114-122`），检索从 DB 实时读取，无独立缓存。运行时入口 `RuntimeService.run` 把 `snapshot.knowledge_base_ids` 交给 `search`（`runtime/service.py:257-269`）。**残余问题**：一次 Run 开始后已注入的 chunk 不会因中途撤权而移除；`_document_readable(check_base=False)` 允许文档 owner 在失去知识库读权限后仍读自己的文档（不泄露给他人，但语义上“撤库”未完全撤文档）。 | 记录每次检索的授权快照与撤销时间；需要“立即撤权”时在 Run 内按 revision 重新校验；明确“文档 owner 是否随知识库权限撤销”。 | P2 | E4：`tests/test_knowledge.py` 全绿（第 7.3 节，72 passed），`test_private_department_and_explicit_grants`、`test_delete_document_removes_search_results` 覆盖私有/部门/显式授权与删除后检索消失。 |
| H07 | 部分实现 | `backend/app/modules/memory/models.py:22-23`、`:76 UserMemory`；`backend/app/modules/memory/service.py:177 context_for`、`:242 retrieve_items`、`:370 extract_and_store`；`backend/app/modules/runtime/context.py:324 render_memory_block`、`:515 render_platform_context` | 已区分：① Session Memory = 会话 `messages` + LangGraph checkpoint；② User Memory = `user_memories`，按 `user/workspace/agent` 三种 scope 与开关隔离；③ Document Knowledge = `knowledge_bases/documents/document_chunks`；④ Working State = `AgentState.plan`/checkpoint；⑤ 长期记忆在每次模型调用作为 L0 system 追加（`memory_context`），不写入 checkpoint。**缺失**：没有 Experience Memory（验证过的任务经验库），`budget_manager` 虽预留 `experience` 软限额但没有任何生产者。 | 若要经验库，单独建表并绑定“验证通过 + 版本 + 可回滚”，禁止模型未验证输出自动入库；否则从预算配置中删除 `experience` 避免误导。 | P2 | E3：`tests/test_memory.py:18-155` 覆盖用户/Agent 隔离；无经验库。 |
| H08 | 部分实现 | `backend/app/modules/execution/environments.py:35 ArtifactWorkspace`、`:100 _resources`；`backend/app/modules/knowledge/service.py:379 upload_document`；`backend/app/modules/execution/service.py:1675 _history` | 聊天附件进入 `artifacts`，仅对本 execution 的 conversation/attached artifact 可见（`environments.py:100-114`），**不会自动进入知识库**；跨会话“记住文件”只能走显式知识库上传 + Agent 绑定 `knowledge_base_ids`。知识库有独立 `Document`/`DocumentVersion`/原文件 `storage_key`/chunk/embedding 生命周期，删除会级联。**结论**：客户所说“长期记住我提供的文件”当前只满足“上传到知识库并由 Agent 绑定”的路径；普通聊天附件不会跨会话检索。 | 在聊天附件上传时提供“加入知识库/长期记忆”显式选项；或让 Agent 配置声明“自动把本会话附件入库”，并展示入库状态、版本与撤销。 | P1 | E3：`environments.py:100-125` 与 `knowledge/service.py:379-450` 可复核；无“附件自动入库”实现。 |
| H09 | 部分实现 | `backend/app/modules/agent/service.py:170-171,587-593`；`backend/app/modules/knowledge/service.py:789 validate_bindings`；`backend/app/modules/execution/service.py:601` | 文件在授权范围内可跨 Session 使用：Agent 发布时校验 `knowledge_base_ids`，运行时可检索绑定知识库；知识库支持 `public/department/private` 与显式 grant；共享/撤销由 `PermissionService` 控制。**问题**：终端用户不能在单次 Run 选择知识库/文件范围，范围由 Agent 作者固定；不能按文件设置“适用 Agent/有效期/版本”；共享只到知识库/文档级，没有“本次任务临时授权某文件”的一次性授权。 | 在 ExecutionCreate 增加受 ACL 约束的 `knowledge_base_ids` 覆盖（默认继承 Agent）；支持文件级有效期与任务级授权；在 UI 展示实际检索范围。 | P1 | E3：`agent/service.py:587-593`、`knowledge/service.py:789-826` 可复核；无用户级 Run 覆盖。 |
| H10 | 部分实现 | `backend/app/modules/knowledge/service.py:379-450 upload_document`、`:483-516 reprocess_document`、`:469-481 delete_document`；`backend/app/modules/knowledge/models.py:64 DocumentVersion`；`backend/app/modules/knowledge/repository.py:114-122` | 更新：`reprocess_document` 递增 `Document.version`、新建 `DocumentVersion`、删除旧 chunk/embedding、重新处理；检索强制 `chunk.version == document.version`，旧版本不会命中；删除级联清理。**问题**：① 重复上传同名/同内容文件会创建新 `Document`，没有 checksum 去重（checksum 只存在版本表，未用于上传判重）；② 没有暴露版本列表/回滚接口（`DocumentVersionOut` 存在但路由未使用）；③ 引用只到 `document_id/chunk_id/document_title/score`，`page/sheet/slide` 在 `chunk.metadata` 中但运行时的 citation 字典没有带出（`runtime/service.py:403-414`），用户无法直接看到页码。 | 上传时按 `(kb_id, checksum)` 去重或提示“覆盖/新版本”；提供版本列表与回滚；citation 增加 `page/sheet/slide/section` 与原文下载链接。 | P2 | E3：`tests/test_knowledge.py:821-916` 覆盖 reprocess 版本递增与删除；无重复上传去重测试、无页码引用测试。 |
| H11 | 部分实现 | `backend/app/modules/memory/service.py:370-450 extract_and_store`、`:267-368 add_fact`、`:483-523 _retrieve_items`、`:525-547 _rank_hits`；`backend/app/modules/memory/management_service.py:239 update_memory`、`:338 delete_memory` | 提取：模型按 `_EXTRACTION_PROMPT` 返回 JSON，最多 3 条；`suggested_scope` 只在开关允许且 workspace 已授权时生效，否则落到 agent scope；`fingerprint_for` 按 scope 去重，重复只刷新 confidence/importance/revision；软删除保留 tombstone，同内容不会复活；用户可通过管理 API 修改/删除/清空。**问题**：① 模型提取的事实**没有用户确认或确定性校验**，模型推测可能被写成用户事实；② 没有来源片段校验/引用；③ 没有过期/TTL 或冲突消解（同主题新旧事实都保留，靠排序）；④ 失败仅静默返回 0，用户不可见。 | 提取结果先进入“待确认”队列或在 UI 展示来源与置信度；增加事实级来源引用、过期时间、冲突合并；把提取失败作为可观测事件而非静默。 | P1 | E3：`tests/test_memory.py:192-226` 覆盖去重；无“模型幻觉写入”防护测试。 |
| H12 | 未实现 | 全仓检索 `experience`：仅 `backend/app/core/context/budget_manager.py:28` 的软限额键，无模型/表/服务/路由 | 没有经验库；没有“验证通过的任务经验”存储、版本化、回滚或防污染机制；因此也不存在“未验证经验自动污染 Skill/知识库”的路径。 | 若产品需要，按“候选经验 → 确定性验证/人工审核 → 版本化发布 → 可回滚”设计；否则删除 `experience` 预算键并在文档明确不支持。 | P2 | E2：仅配置键存在，无调用链。 |

---

## 3. 并发、调度与资源管理（K）

| 编号 | 状态 | 源码证据（路径:行号/函数） | 实际实现、调用链与问题 | 建议 | 优先级 | 验证证据 |
|---|---|---|---|---|---|---|
| K01 | 部分实现 | `backend/app/modules/runtime/service.py:166-176 _graph`、`:471-483 AgentState`；`backend/app/modules/runtime/graph.py:253 build_agent_graph`；`backend/app/modules/execution/scheduler.py:59 ExecutionScheduler` | 每个 Run 独立构建 LangGraph 与 `AgentState`；`AgentSnapshot`、`user`、`skills`、`tool_descriptors` 都是 run 局部对象；共享的只有只读 Service/Registry 与调度器计数器。**问题**：`_TOOL_SEMAPHORES` 是进程/事件循环级全局信号量（`graph.py:61,158-170`），这是有意的资源上限，但意味着不同用户共享工具并发额度；`ToolService`/`KnowledgeService` 内的进程级缓存与 `_LOCKS` 需要确认无跨用户可变状态（本次未发现按用户写全局）。 | 保持 run 局部状态；把工具并发额度做成可配置的公平队列（按用户/Agent 配额），避免一个大用户占满全局工具槽。 | P2 | E3：`graph.py:253-276`、`service.py:166-176` 可复核；无并发隔离压力测试。 |
| K02 | 部分实现 | `backend/app/modules/execution/service.py:601 create_execution`、`:747 admit`、`:1218 submit`；`backend/app/modules/execution/repository.py:111-132 list_messages`；`backend/app/modules/execution/scheduler.py:269-288` | 调度区分“同 Agent 不同用户”和“不同 Agent”：`global_limit=8`、`per_user_limit=2`、per-agent `max_concurrency/max_queue_size`；FIFO 但允许跳过被用户限额阻塞的队头。**关键问题**：没有“同 Session/同 Conversation 串行化”。`create_execution` 不检查该 conversation 是否已有 running/queued execution；同一用户默认可同时开 2 个 Run，两个 Run 可指向同一个 `conversation_id`。`_history` 只排除当前 execution id，会把另一个并发 Run 的 user 消息读入本轮历史（`repository.py:116-127`），随后两个 Run 各自追加 assistant 消息，造成上下文污染和顺序错乱。 | 在 conversation 级加互斥/版本号：同一 conversation 同时只允许一个 running Run，后续请求排队或返回 409；`_history` 按 `created_at < execution.started_at` 或 execution 序号过滤，禁止读取并发 Run 的消息。 | P1 | E3：`service.py:601-800,1218`、`repository.py:111-132` 可复核；`tests/test_scheduler.py` 只测调度器，不测同会话并发。 |
| K03 | 部分实现 | `backend/app/modules/execution/scheduler.py:62-76,269-274`；`backend/app/core/config.py:142-151`；`backend/app/modules/execution/service.py:728-753`；`backend/app/modules/runtime/graph.py:994-1005` | 已分别限制：全局 8、每用户 2、每 Agent 可配置并发与队列；工具批次用进程级 `tool_max_parallel=8` 信号量；队列满时 `admit` 返回 False → `ConflictError("该 Agent 队列已满")` 409（`service.py:747-753`）。**问题**：没有模型后端级并发/显存/请求速率限制；`per_user_limit` 是进程内固定值，不随 Agent/模型变化；并行工具调用计入同一批次但没有独立预算。 | 增加模型 Provider 级并发与请求速率限制（本地 vLLM 的 `max_num_seqs` 对齐）；按 Agent/模型暴露配额；队列满返回明确 retry-after。 | P2 | E3：`tests/test_scheduler.py:34-180` 覆盖 Agent 并发/FIFO/用户限额；`tests/test_multiuser_integration.py:142-180` 覆盖 409 与取消释放（见第 7 节）。 |
| K04 | 部分实现 | `backend/app/modules/execution/metrics.py:33-111 AgentMetricsService`；`backend/app/modules/execution/scheduler.py:188-213 snapshot/stats`；`backend/app/modules/execution/router.py:134` | 指标来自真实 `AgentExecution`/`LLMCall` 与调度器快照：running/queued/max_concurrency/max_queue_size/utilization、平均首 token 延迟（用第一次成功 LLMCall 的 `latency_ms` 近似）、平均响应时间（execution started→finished）、成功率。**问题**：没有模型后端负载/显存/队列等待时间；首 token 延迟用整次调用延迟近似，不是真正 TTFT；没有 P50/P95；窗口固定 60 分钟；无数据时返回 None 而非 0。 | 记录真正的首 token 时间戳、队列等待时长、P50/P95；增加 Provider/模型维度指标；在 UI 标注口径。 | P2 | E3：`tests/test_metrics.py` 覆盖计算；无真实负载观测。 |
| K05 | 部分实现 | `backend/app/modules/execution/events.py:45-61`；`backend/app/modules/execution/router.py:157-288`；`backend/app/modules/runtime/graph.py:443-463`；`backend/app/modules/execution/service.py:900-908` | 慢客户端：SSE 订阅队列 `maxsize=1000`，满时 `publish` 直接 `continue` 丢弃；客户端通过 `seq`/`Last-Event-ID` 从 DB 回放缺口，终态也有回放，因此不会永久丢事件。取消：`scheduler.cancel` 移除队列项或取消 task，并释放槽位。**问题**：① **每个 `message_delta` 都执行一次 `ExecutionEventSink.emit` → 新 DB session + 一个 event 行 + commit**（`graph.py:456`、`events.py:90-113`），流式 token 级写入会放大 SQLite 写锁竞争和事件表体积；② 事件表没有保留/轮转策略；③ 长任务占用调度槽位，模型加载/卸载冲突未管理；④ 慢客户端的回放是 DB 查询，突发重连会给 DB 压力。 | 对 `message_delta` 做内存聚合/批量落库（例如每 N 字符或每 100ms），非增量事件照常持久化；为事件表增加 TTL/分区；回放分页并限流；模型后端加载/卸载加互斥。 | P1 | E3：`graph.py:443-463`、`events.py:90-113`、`router.py:211-288` 可复核；无高并发流式压测。 |
| K06 | 部分实现 | `backend/app/modules/execution/artifacts.py:97-105`；`backend/app/modules/files/service.py:456-476,614-650`；`backend/app/modules/permission/quota.py:16`；`backend/app/modules/knowledge/service.py:396-406` | 文件空间与 artifact 有每用户配额：`effective_quota_bytes`（用户字段优先，否则 `user_storage_quota_mb`）；artifact 上传累加 `sum_artifact_size` 后校验；文件空间上传在 `_loop_lock("quota", owner)` 下检查。**问题**：知识库文档上传只检查单文件 `max_upload_mb`，**没有计入用户存储配额**；临时文件、OCR 中间文件、embedding 向量、事件表不计入配额；并发上传的配额检查在 knowledge 路径没有锁。 | 统一 quota 服务覆盖 files/artifacts/knowledge；把向量与事件存储纳入容量预算；knowledge 上传加 per-user 锁或 DB 事务校验。 | P2 | E3：`tests/test_artifacts_quota.py`、`tests/test_files_acl.py` 覆盖 files/artifact 配额；knowledge 配额无测试。 |

---

## 4. Token 计量、大结果与压缩（P18–P20）

| 编号 | 状态 | 源码证据（路径:行号/函数） | 实际实现、调用链与问题 | 建议 | 优先级 | 验证证据 |
|---|---|---|---|---|---|---|
| P18 | 部分实现 | `backend/app/core/context/budget_manager.py:73-77,169-194`；`backend/app/modules/runtime/service.py:315-331,435-456`；`backend/app/modules/runtime/graph.py:398-433`；`backend/app/infrastructure/model_gateway/openai_compatible.py:164-174` | 初始阶段 `ContextRequest` 传入 `tools`，`BudgetReport` 给出 `protocol_overhead`（工具 JSON 估算）与按 source 的 `allocated/injected/dropped`；每次模型调用后 `LLMCall` 记录服务端 `prompt_tokens/completion_tokens/total_tokens`。**问题**：① 每次调用的 `ContextRequest` 只传 `mandatory_messages`，**不传 tools**（`graph.py:417-421`；workflow 同样 `workflow/engine.py:691-700`），因此 per-call report 的 `protocol_overhead=0`，工具 schema token 未计入预算；② 初始 report 的 source 拆分是估算，且 skill/knowledge 实际被拼进 system prompt 后只以 `mandatory_tokens` 整体计数；③ 没有把服务端 `prompt_tokens` 与估算值对照记录；④ 服务端 usage 只在流结束读取，无法按 system/history/tool/knowledge 拆分。 | 每次调用把 tools/skills/knowledge 的来源统计传入 `ContextRequest`；记录 `estimated_prompt_tokens` 与 `actual_prompt_tokens` 的差值；在 `LLMCall` 增加 `tool_schema_tokens`、`context_tokens` 等字段；用真实 tokenizer 校准。 | P1 | E3：`graph.py:398-433`、`service.py:435-456`、`budget_manager.py:73-77` 可复核；无 `estimated vs actual` 数据。 |
| P19 | 部分实现 | `backend/app/modules/runtime/context.py:38 MAX_TOOL_RESULT_CHARS`、`:869-879 truncate_tool_output`；`backend/app/modules/tool/builtin/artifacts.py:73-118 read_artifact_tool`、`:138-238 parse_artifact_tool`；`backend/app/modules/knowledge/parsers.py`、`chunking.py` | 大文件：`parse_artifact_tool` 支持 `section_start`/`char_offset`/`max_chars` 分页，返回 `next_section`/`next_char_offset`/`sections`（带 page/sheet/slide 定位），原始字节保留在 artifact 存储，可重复读取；知识库原文保留 `storage_key` 与 chunk。通用工具结果：`truncate_tool_output` 超过 20,000 字符直接截断并加 `…[truncated]`，**不落盘、不生成引用 id**；事件预览另限 4,000 字符（`graph.py:67-92`）。 | 对超限工具结果自动写入 artifact（带 `artifact_id`、来源工具、原始长度、checksum），模型只拿摘要 + artifact 引用，后续用 `read_artifact` 分页读取；事件预览保留引用而非仅截断。 | P2 | E3：`artifacts.py:138-238` 分页逻辑完整；`tests/test_builtin_tools.py` 覆盖读取/分页；通用工具大结果落盘未实现。 |
| P20 | 部分实现 | `backend/app/modules/runtime/context.py:711-763 compact_messages`、`:766-825 enforce_token_budget`、`:827-854 sync_plan_message`；`backend/app/modules/runtime/graph.py:329-345`；`tests/test_context_integration.py:220-260`、`tests/test_agent_loop.py:375-437` | 压缩保留：system（任务目标/约束）、user、最近 `keep_recent` 条消息、plan reminder、tool_call/tool_result 的 `tool_call_id` 配对；只替换旧 tool 正文和旧 assistant 正文。**问题**：① 旧 tool 结果只剩 `status/ok/error/output_keys/digest`，关键证据与未完成细节丢失；② 没有“已完成/未完成/关键证据”摘要，plan 只覆盖任务步骤；③ 没有压缩前后任务正确率对照；④ 没有摘要版本号，无法回滚或比较。 | 压缩摘要增加任务目标、约束、已完成工具、未完成工具、关键证据引用（artifact/chunk id）；为摘要生成版本并在事件中记录；建立压缩前后同一任务集的正确率对照。 | P1 | E3+：`tests/test_context_integration.py:220-260` 验证 system/user/配对保留，`tests/test_agent_loop.py:375-437` 验证摘要与原文不修改（见第 7 节）；无压缩前后正确率对照。 |

---

## 5. 文件跨会话、引用与授权过滤专项（汇总）

### 5.1 跨会话文件知识

| 路径 | 是否跨会话 | 证据 | 限制 |
|---|---|---|---|
| 聊天附件（artifact） | 否，仅当前 conversation + 显式 attached artifact | `environments.py:100-114`；`execution/service.py:1675-1693` 历史不含 tool/artifact 内容 | 新会话不可见；不会自动入库 |
| 知识库文档 | 是，按 Agent 绑定与 ACL | `knowledge/service.py:696-787`；`agent/service.py:170-171,587-593` | 终端用户不能按 Run 选择；需作者绑定 |
| 长期记忆 | 是，按 user/workspace/agent scope | `memory/service.py:242-265,483-523` | 只存事实/偏好，不存文件原文 |
| 会话历史 | 是，同一 conversation | `execution/repository.py:111-132` | 只保留 user + 最终 assistant；tool 消息丢弃 |

### 5.2 引用链

1. `KnowledgeService.search` 返回 `RetrievalChunk`（`chunk_id/document_id/document_title/knowledge_base_id/score/metadata`）。
2. `RuntimeService.run` 用 `ContextEngine` 过滤后构造 `filtered_chunks`，`citations` 按过滤后顺序生成 `K1..Kn`（`runtime/service.py:367-414`）。
3. `build_system_prompt` 的 `_knowledge_block` 用同一顺序生成 `[K1] document_title (chunk=..., document=..., score=...)`（`runtime/context.py:162-201`）。
4. 事件 `knowledge_retrieved` 携带 `citations`（含 `content[:1200]`），`execution.output_payload["knowledge_citations"]` 持久化。
5. **缺口**：`page/sheet/slide/section` 只在 `chunk.metadata`，没有进入 citation；`content[:1200]` 是截断预览，不是模型实际看到的完整块；`ContextEngine` 的 `bundle.citations` 字段未使用。

### 5.3 授权过滤结论

- 知识库/文档：检索前逐层过滤，默认拒绝；删除实时生效；无跨请求向量缓存。证据：`knowledge/service.py:120-226,696-787`；`repository.py:114-122,139-165`。
- 长期记忆：按 `user_id` + scope 开关 + workspace_id 过滤；管理 API 只查本人；管理员接口单独鉴权。证据：`memory/service.py:242-265,483-523`；`management_service.py:105-157`。
- 会话/执行：`get_execution`/`list_messages` 走 `_load_conversation` 归属检查（`execution/service.py:517-545`）。
- 残余风险：同 conversation 并发无互斥（K02）；Run 中途撤权不回溯已注入内容（H06）。

---

## 6. 缺陷与优先级汇总

| 优先级 | 编号 | 问题 | 影响 | 建议 |
|---|---|---|---|---|
| P1 | G02 | Token 估算未对齐真实 tokenizer | 实际请求可能超窗或过早压缩 | 接入模型 tokenizer + 服务端 usage 校准 |
| P1 | G03/P18 | 每次调用的预算不计工具 schema；context_window 缺省 32768 且无校验 | 工具多/窗口小模型时真实超窗 | 把 tools 传入 ContextRequest；强制声明窗口；记录 estimated vs actual |
| P1 | G06/P20 | 跨 execution 历史丢弃 tool 消息；压缩只留摘要键 | 多轮任务丢失证据、回答不准确、可能重复调用 | 保留可引用 artifact/chunk；生成已完成/未完成摘要 |
| P1 | H02/H05 | hash Embedding + 中文关键词失效 | 中文/术语/表格检索质量差 | 本地神经 Embedding + 中文分词 + 评测集 |
| P1 | H08/H09 | 聊天附件不自动入库；用户不能按 Run 选知识库 | “长期记住文件”预期不满足 | 显式入库选项 + Run 级授权覆盖 |
| P1 | H11 | 模型提取记忆无确认/校验/过期 | 幻觉被写成用户事实 | 待确认队列 + 来源引用 + TTL/冲突消解 |
| P1 | K02 | 同 conversation 并发无互斥；历史读取包含并发 Run 消息 | 上下文污染、消息乱序 | conversation 级锁/版本号；按时间过滤历史 |
| P1 | K05 | 每个 token delta 都落一条事件并 commit；事件无保留策略 | SQLite 写放大、事件表膨胀 | 批量/聚合落库；TTL；回放限流 |
| P2 | G01/G04/G05/G07/G08/G09 | 双装配路径、target 未用、摘要无版本/指标 | 维护性与可观测性不足 | 统一装配、两级阈值、摘要版本与指标 |
| P2 | H01/H03/H04/H06/H10/H12 | 无 ANN、无重建命令、表格/图片有限、citation 无页码、无版本回滚、无经验库 | 规模与引用体验受限 | ANN/重建/结构化解析/页码/回滚/经验库按需 |
| P2 | K01/K03/K04/K06 | 工具并发全局共享、无模型后端限额、指标口径粗、知识库不占配额 | 资源公平性与容量边界不清 | 公平队列、Provider 限额、TTFT/P95、统一 quota |
| P2 | P19 | 通用工具结果超 20k 字符直接截断不落盘 | 大结果不可追溯、模型需重复调用 | 自动 artifact 化 + 分页引用 |

---

## 7. 验证命令与结果

> 只运行与本报告直接相关的隔离测试；使用仓库测试 fixture（Mock Provider / 临时 SQLite），未连接线上实例、未读取真实数据。未运行全量套件、未调用真实模型。

### 7.1 上下文预算、调度器、检索单元测试

```bash
cd backend
.venv/bin/python -m pytest -q \
  tests/test_context_engine.py \
  tests/test_scheduler.py \
  tests/test_knowledge_retrieval.py \
  --timeout=120
```

结果：`41 passed in 0.47s`（退出码 0）。覆盖：token 估算公式、预算公式/软限额/pinned、候选去重排序、inspector 不泄露内容、调度器 Agent 并发/FIFO/每用户限额/取消/异常释放/重复 execution id、向量混合权重/阈值/top-k/相邻合并/模型与维度/版本不匹配拒绝。

### 7.2 上下文集成、压缩、知识授权、记忆、队列满测试

```bash
cd backend
.venv/bin/python -m pytest -q \
  tests/test_context_integration.py \
  tests/test_agent_loop.py::test_compact_messages_summarizes_old_tool_results \
  tests/test_agent_loop.py::test_compact_messages_is_a_noop_under_budget \
  tests/test_agent_loop.py::test_long_transcript_is_compacted_for_the_model \
  tests/test_knowledge.py::test_private_department_and_explicit_grants \
  tests/test_knowledge.py::test_reprocess_increments_version_and_replaces_chunks \
  tests/test_knowledge.py::test_delete_document_removes_search_results \
  tests/test_memory.py \
  tests/test_multiuser_integration.py::test_queue_full_returns_409_and_cancel_frees_slot \
  --timeout=120
```

结果：`23 passed in 2.60s`（退出码 0）。覆盖：初始预算过滤知识但保留记忆、压缩保留 system/user/tool 配对、压缩摘要与不修改原 transcript、长会话触发 `context_compacted`、知识库私有/部门/显式授权、reprocess 版本递增与 chunk 替换、删除后检索消失、记忆用户/Agent 隔离与开关、Agent 队列满 409 与取消释放槽位。

### 7.3 知识全量、指标、Agent Loop 回归

```bash
cd backend
.venv/bin/python -m pytest -q \
  tests/test_knowledge.py \
  tests/test_metrics.py \
  tests/test_agent_loop.py \
  --timeout=180
```

结果：`72 passed in 8.83s`（退出码 0）。覆盖：知识库 CRUD/上传/解析（文本、DOCX、XLSX、PDF、OCR）/分块/Embedding/检索/重排/删除级联、指标计算、Agent Loop 预算/截断/工具错误/恢复/压缩/计划重注入等。

### 7.4 结论边界

- 以上为 **E4（源码+调用链+隔离测试）**，可支撑“相关代码路径按现有测试通过”。
- 不能支撑：真实本地模型 tokenizer 对齐、真实中文/术语检索质量、压缩前后任务正确率、同 conversation 并发冲突、模型后端并发/显存上限。对应项仍为“部分实现/无法确认”。

---

## 8. 未验证与无法确认

| 项 | 原因 | 需要的证据 |
|---|---|---|
| 本地模型 tokenizer 误差 | 未接入本地 tokenizer | 本地模型名/版本 + tokenizer + 同一 prompt 的估算/实际对比 |
| 本地 Embedding/重排质量 | 当前默认 hash，未接本地神经模型 | 脱敏中文/术语/表格评测集，Recall@k/MRR |
| 压缩前后任务正确率 | 无对照实验 | 同一任务集压缩前/后成功率、工具调用次数、token |
| 同 conversation 并发冲突 | 无端到端并发测试 | 两个客户端同时向同一 conversation 发消息的复现与断言 |
| 模型后端并发/显存上限 | 本阶段线上 API，无本地后端 | Provider 并发配置、峰值显存、P95 延迟 |
| 真实用户文件跨会话 | 禁止读取真实数据 | 隔离合成数据下的上传→绑定→新会话检索→引用全链路 |

---

## 9. 交接与剩余事项

- 本文件已覆盖 G01–G09、H01–H12、K01–K06、P18–P20，共 30 项，无缺号。
- 剩余工作：第 7 节测试已回填；本地模型/Embedding/并发实验需主控提供环境或授权。
- 与 `README.md` 的编号归属差异：`README.md` 原计划把 G 放 `architecture.md`、K 放 `runtime.md`；本报告按主控实际分派把 G/K 与 H/P18–P20 合并到 `knowledge.md`。若主控需要拆分，可按本文件章节直接迁移，编号与证据不变。
- 本 omp 保持 pane 空闲待命，不轮询、不另开进程、不调用模型。
