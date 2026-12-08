# P09–P13、P37–P42：架构对标与量化验收审查

- 审查对象：`enterprise-agent-platform`，基线 `a56edb2`（2026-12-06）。
- 审查范围：仅 P09–P13、P37–P42；不修改源码、配置、依赖，不读取真实用户数据或密钥。
- 运行环境：Linux x64，Python 3.13.18（`backend/.venv`），SQLite 本地库；线上模型为 OpenCode Go `deepseek-v4.1-flash`（仅本阶段探测），本地模型与 42–64 GB 显存配置均未验证。
- 证据分级：**强**＝源码/依赖锁/可复现测试；**中**＝固定 commit 的官方文档 + 本仓库代码对照；**弱**＝仅设计说明/命名/单次观察；**无**＝未找到材料。
- 本报告不把 README/设计文档中的目标写成已实现；未实测项统一写“待测”。

## 0. 结论摘要

| 题号 | 状态 | 一句话结论 |
|---|---|---|
| P09 | 部分实现 | 只有 LangGraph 有真实依赖与调用证据；DSH 仅前端命名参考；OpenCode 仅作为模型上游；未发现 OpenAI Agents SDK、Mastra 的实际引入或源码借鉴。 |
| P10 | 无法确认 | 仓库没有 Claude Code 的分析文档、引用或版本记录；无法证明“仅依据公开文档/可观察行为”。 |
| P11 | 部分实现 | `docs/specs/agent-loop-v1.md` 已定义 Loop、终止、预算、检查点、事件、错误契约；缺少跨项目逐项对照与实测取舍。 |
| P12 | 部分实现 | 支持 OpenAI-compatible 本地端点、Mock、离线 embedding；但仍假设 32k 上下文、8k 输出、provider 原生 tool_calls 与 usage 汇总，未在本地弱模型上验证。 |
| P13 | 部分实现 | 已引入 LangGraph 作为唯一执行引擎；没有第二套 Loop，方向正确；维护成本/迁移风险/收益没有量化记录。 |
| P37 | 未实现 | 没有“基线→轨迹→瓶颈→改动→对照→审核→发布/回滚”的可执行闭环产物。 |
| P38 | 未实现 | 没有相同硬件/模型/任务集下的优化前后对照，也没有模型升级收益与 Runtime 收益拆分。 |
| P39 | 部分实现 | 只有平均首 token 延迟、平均响应时间、成功率、Token 与队列指标；缺工具正确率、无效调用率、模型调用次数、P50/P95、峰值显存、恢复成功率。 |
| P40 | 部分实现 | 有确定性 Verifier、统一策略与故障测试，但无量化“质量/安全不可退化”门禁，CI 也不执行测试。 |
| P41 | 部分实现 | Agent/Skill 有版本快照，事件与备份可追溯；但执行事件无保留期、工具输出预览未脱敏、无 Runtime 级回滚演练。 |
| P42 | 部分实现 | 唯一可复现实测是记忆质量评测；Loop/Runtime 优化的收益没有前后对照数据，README 中的缓存与查询减少属于设计意图。 |

## 1. 可检查来源与固定版本

### 1.1 本项目

| 项 | 固定值 | 证据 |
|---|---|---|
| 仓库基线 | `a56edb2` | `git rev-parse --short HEAD` |
| Python | 3.13.18 | `backend/.venv` |
| LangGraph | 1.2.22 | `backend/uv.lock:636-637` |
| langgraph-checkpoint-sqlite | 3.1.3 | `backend/uv.lock:666-667` |
| LangGraph 声明范围 | `>=0.2.60` | `backend/pyproject.toml:18` |
| MCP | 2.3.0（精确锁定） | `backend/pyproject.toml:28` |
| 执行引擎 | LangGraph `StateGraph` + `AsyncSqliteSaver` | `backend/app/modules/runtime/graph.py:1293-1307`、`backend/app/modules/runtime/checkpoint.py:13-45` |
| 运行时状态权威 | `agent_executions` + `execution_events` | `backend/app/modules/execution/models.py:135-180`、`docs/specs/agent-loop-v1.md:341-350` |

### 1.2 外部对标对象（2026-12-06 通过 GitHub API 固定）

| 对象 | 固定引用 | 许可证（GitHub API） | 本仓库实际证据 | 是否构成源码/设计借鉴 |
|---|---|---|---|---|
| DSH（DeepSeek Harness） | `deepseek-ai/deepseek-harness@da0d9842537f4ce472691d53ad9467eaa5a0b0a8` | MIT | 仅 `agent网页端开发.md:168` 一句“参考 DSH”谈普通用户工作台；无依赖、无代码引用 | **否，仅产品形态命名参考**；证据弱 |
| OpenCode | `anomalyco/opencode@70d9ee5f7a5d24dce63e8126c127a82f396f268a`（`sst/opencode` 已重定向） | MIT | `extensions/postgraduate/docs/model-setup.md:1-9,27` 记录 OpenCode Go 模型 API 与 sidecar 适配；无源码引用 | **否，仅作为模型上游**；不是 Agent Loop 借鉴 |
| OpenAI Agents SDK | `openai/openai-agents-python@a63c6112882b1c6d9bee9a74b057208d6dd10d92` | MIT | `rg` 未发现依赖、import、注释或文档引用；仅 `agent自检.md` 列名 | **未发现** |
| LangGraph | 本仓库实际 1.2.22；外部 `langchain-ai/langgraph@c3c96aea56269a2f1c4cc546b5b25547dd27bfaa`（main，2026-12-06） | MIT | `pyproject.toml`、`uv.lock`、`runtime/graph.py`、`runtime/service.py` | **是，直接依赖并作为唯一执行引擎** |
| Mastra | `mastra-ai/mastra@e0f33aac49b764d56d21ea759ae5a58ba928792d` | `NOASSERTION`（自定义/其他） | `rg` 未发现依赖、import 或引用 | **未发现** |
| Claude Code | 闭源，无可用源码 commit | 不适用 | `rg` 未发现分析文档、版本记录、引用 | **无材料，无法确认** |

> 说明：GitHub commit 只固定“本次对照的公开资料版本”，不等于本项目曾阅读该 commit；本项目是否实际读过，只能由仓库内的引用、依赖、适配代码和提交记录证明。

## 2. P09–P13 逐题审查

| 题号 | 状态 | 源码/资料证据 | 实际调用链与结论 | 问题与建议 | 优先级 | 验证证据（强度） |
|---|---|---|---|---|---|---|
| P09 | 部分实现 | `backend/pyproject.toml:18,27`；`backend/uv.lock:636-637,666-667`；`backend/app/modules/runtime/graph.py:1293-1307`；`agent网页端开发.md:168`；`extensions/postgraduate/docs/model-setup.md:1-9` | `RuntimeService.run` → `build_agent_graph` → `StateGraph(AgentState)` → `agent/tools/verify` 节点；LangGraph 是真实依赖。DSH 只影响普通用户工作台的信息架构；OpenCode 只是模型 API 上游；OpenAI Agents SDK、Mastra 无接入。 | 在 `docs/` 增补“来源-版本-模块-差异”表；不要再用“参考 DSH”泛指内部实现。若未读 OpenCode/Mastra 源码，明确写“未核实”，不要列成已对标。 | P2 | 依赖锁 + import（强）；DSH/OpenCode 只有单句文档（弱） |
| P10 | 无法确认 | 全仓 `rg 'Claude Code'` 仅命中 `agent自检.md`；无 `docs/` 分析、无 commit、无版本记录 | 无法还原任何“公开文档 vs 可观察行为 vs 推测”的区分过程。 | 若确需对标 Claude Code，新增独立文档，逐条标注“官方文档事实/可观察行为/推测”，并附 URL 与日期；否则在报告中明确“未分析”。 | P3 | 反向搜索为空（中） |
| P11 | 部分实现 | `docs/specs/agent-loop-v1.md:36-145`（相位/终止）、`154-180`（预算）、`276-337`（事件）、`341-370`（LangGraph 边界/故障矩阵）；`runtime/graph.py:280-710,715-1195` | 已定义 ReAct 循环、L0–L5 上下文投影、并行工具、审批、预算、checkpoint、事件、结构化错误；但文档是“本项目契约”，不是跨项目逐项对比，且故障矩阵多数为 FakeModel 测试。 | 用本报告 §3 的矩阵补“外部设计→本项目差异→取舍”；每条取舍附一个可复现实测或明确待测。 | P1 | 源码 + 契约（强）；跨项目实测（无） |
| P12 | 部分实现 | `core/config.py:138-155`；`runtime/context.py:450-477`；`core/context/tokenizer.py:1-45`；`infrastructure/model_gateway/openai_compatible.py:15-115`；`backend/scripts/memory_eval.py:1-30` | 默认 `context_window=32768`、`max_output=8192`、字符/Token 启发式；模型网关走 OpenAI-compatible `/chat/completions`，依赖 provider 返回 `tool_calls` 与 `usage`；Mock/离线 embedding/临时 SQLite 可离线测试。 | 本地弱模型专项：验证无原生 tool_calls、usage 缺失、32k 以下窗口、CJK tokenizer 偏差；把 `supports_tools` 回退路径（`graph.py:512-517`）纳入基准集。许可证方面 LangGraph/DSH/OpenCode/OpenAI Agents 为 MIT；Mastra 为 `NOASSERTION`，未引入，不构成当前风险。 | P1 | 源码 + 运行配置（强）；本地模型实测（无） |
| P13 | 部分实现 | `runtime/graph.py:1293-1307`；`runtime/service.py:166-194`；`docs/specs/agent-loop-v1.md:341-350` | 现状是“复用 LangGraph 的图/检查点/interrupt”，没有自研第二套 Loop；`recursion_limit=max(25, iterations*4+10)`。新增框架没有收益证据，反而增加状态双写风险。 | 保持“单引擎”；为 LangGraph 升级设兼容测试（graph/checkpoint/interrupt），记录升级成本；不引入 Mastra/Agents SDK 作为第二运行时。 | P2 | 源码/依赖（强）；成本量化（无） |

### 2.1 P09 历史借鉴核验方法

1. 依赖层：`pyproject.toml` 只出现 `langgraph`、`langchain-core`、`langgraph-checkpoint-sqlite`、`mcp`；没有 `openai-agents`、`mastra`、`opencode` 包。
2. 代码层：`rg -i 'opencode|openai.?agents|langgraph|mastra|claude.?code|DSH' backend/app frontend frontend-user` 只命中 LangGraph。
3. 历史层：`git log -S'DSH'` 只命中 `7878bad`（新增 `agent网页端开发.md` 的 UI 参考句）；`git log -S'OpenCode'` 只命中 `9509337`（OpenCode Go 模型接入）；`git log -S'Claude Code'`、`-S'OpenAI Agents'`、`-S'Mastra'` 无结果。
4. 结论：**“历史借鉴”目前只有 LangGraph（运行时）与 DSH（产品形态命名）两处可核实；没有证据表明复制了 OpenCode、OpenAI Agents SDK、Mastra 或 Claude Code 的内部实现。**
5. 本次审查实际读取：DSH `docs/architecture.md`（固定 commit `da0d984`）、OpenAI Agents `docs/running_agents.md`（固定 commit `a63c611`）、本仓库安装的 LangGraph 1.2.22 源码；OpenCode/Mastra 只固定了仓库元数据，未读其源码；Claude Code 无源码可读。**项目仓库自身没有留下阅读这些资料的笔记、引用或版本记录**，因此不能把审查者的阅读算作项目的历史借鉴。

### 2.2 P09–P13 实际调用链

- **P09/P11/P13**：`POST /api/v1/executions` → `ExecutionService.create_execution`（`execution/service.py:601`）→ 调度器 → `RuntimeService.run`（`runtime/service.py:207`）→ `build_agent_graph`（`runtime/graph.py:253`）→ `graph.ainvoke`（`runtime/service.py:509`）→ `agent_node`（`runtime/graph.py:276`）→ `model_gateway.stream_chat`（`runtime/graph.py:444`）→ `tools_node`（`runtime/graph.py:713`）→ `verify_node`（`runtime/graph.py:1197`）。检查点由 `AsyncSqliteSaver`（`runtime/checkpoint.py:32-45`）持有。
- **P10**：无调用链；仓库不存在 Claude Code 适配、解析或分析代码。
- **P12**：同一链路的模型出口是 `OpenAICompatibleProvider._payload`（`model_gateway/openai_compatible.py:37-61`）与 `stream_chat`；本地模型通过同一 `/chat/completions` 契约接入，不依赖云端专有 API。

## 3. 架构对标矩阵

> 外部列只写已核实的公开资料；未读源码的对象标“未核实”，不用推测填充。

| 维度 | DSH | OpenCode | OpenAI Agents SDK | LangGraph | Mastra | 本项目（源码） |
|---|---|---|---|---|---|---|
| Loop 形态 | turn/step 循环，插件化 `AgentLoop`，事件驱动 | 未核实 | `Runner` 循环：模型→final/handoff/tool→再调用，`max_turns` 上限 | `StateGraph` 节点/条件边，图执行 | 未核实 | ReAct：`agent`→`tools`→`agent`，纯文本进 `verify`（`graph.py:1293-1307`） |
| 上下文构造 | `system-prompt` 分区 + 会话日志投影 | 未核实 | instructions + input items + session/history hooks | 图状态中的 messages；由开发者组装 | 未核实 | L0 平台上下文 + L1–L5 投影；`ContextEngine` 预算（`graph.py:324-430`、`runtime/service.py:310-446`） |
| 工具调度 | `ctx.tools` 带 guard 的执行管线，插件注册 | 未核实 | 本地 function tools；可配 `max_function_tool_concurrency`；handoff | 通常由 `ToolNode`/自定义节点执行 | 未核实 | 同批并发、进程级信号量、审批前置、按调用顺序回填（`graph.py:748-1195`） |
| 终止条件 | turn 结束/取消/错误恢复；由 loop 与事件驱动 | 未核实 | 无 tool_calls 的最终文本；`MaxTurnsExceeded` | 图到 `END`；`recursion_limit` 兜底 | 未核实 | 无 tool_calls→verify；`max_iterations`/`token_budget`/`no_progress`/`verification_failed`/timeout/cancel（`graph.py:289-322,652-690,1266-1291`） |
| 检查点/恢复 | 事件溯源 Session log；fork/resume 从日志派生 | 未核实 | `RunState` 可恢复暂停/取消的 run；session 存储 | Checkpointer + `interrupt`/`Command` | 未核实 | `AsyncSqliteSaver`，`thread_id=execution_id`；审批 `interrupt`；stale→failed(recoverable)（`checkpoint.py:32-45`、`runtime/service.py:595-613`、`execution/service.py:1097-1126`） |
| 事件流 | 持久 Session events + 实时 `agent/*` | 未核实 | `stream_events()` 实时事件；tracing 可配敏感数据 | 流式输出由调用方消费；checkpoint 事件 | 未核实 | `execution_events` 追加式 `seq`；SSE broker；`message_delta`/`tool_call_*`/`approval_*`/终态事件（`events.py:28-113`、`docs/specs/agent-loop-v1.md:276-337`） |
| 错误处理 | 失败 step 补齐 tool result；取消/错误恢复有专门管线 | 未核实 | 结构化 tool error formatter；未匹配工具默认抛 `ModelBehaviorError`，可切换为返回模型可见错误 | 异常冒泡/节点自行处理 | 未核实 | 结构化 `error_code/retryable/hint`；拒绝/超时/截断/空响应分支；失败也配对 tool 消息（`runtime/context.py:640-677`、`graph.py:534-690`） |
| 测试设计 | 未核实其测试 | 未核实 | 官方文档强调 tracing/guardrails；测试未核实 | 官方库自身有测试；本项目未跟踪其覆盖率 | 未核实 | FakeModel/FakeTools 单测 + 故障场景；无真实本地模型端到端（`tests/test_fault_scenarios.py`、`tests/test_agent_loop.py`） |

### 3.1 本项目差异与取舍

| 维度 | 本项目实现 | 与成熟设计的差距 | 当前取舍 |
|---|---|---|---|
| Loop | LangGraph 图 + 显式预算/验证节点 | 没有 DSH 式“模型可见即日志”的事件溯源；恢复依赖 checkpoint，不依赖事件重建 | 单引擎、状态分层，避免双写；代价是事件与 checkpoint 两套状态需对齐 |
| 上下文 | 确定性字符/Token 估算 + 分层压缩 | 无真实 tokenizer；无 prompt cache 命中计量；压缩质量未评测 | 保守估算、可复现，优先离线；代价是可能高估/低估 |
| 工具调度 | 并行执行 + 全局信号量 + 审批前置 + 签名去重 | 审批逐条 `interrupt`，多审批场景会多次恢复；没有 OpenAI SDK 的 `max_function_tool_concurrency` 这类公开可配项（本项目用 `APP_TOOL_MAX_PARALLEL`） | 先保证顺序确定性与权限，再谈吞吐 |
| 终止 | 轮次/Token/无进展/验证/超时/取消 | `recursion_limit` 与轮次强耦合；resume 墙钟重置（文档已承认） | 轮次为主、Token 兜底；后续再切 token 主预算 |
| 检查点 | SQLite checkpointer + 审批 interrupt | 无 Postgres 生产验证；崩溃窗口演练不足 | 单机 SQLite 优先；生产替换点已隔离 |
| 事件/追踪 | DB 追加事件 + SSE + `trace_id` | 无保留期；工具输出预览可能含敏感内容；无跨进程聚合 | 先保证可追溯；隐私与保留策略待补 |
| 错误/测试 | 结构化错误 + 故障矩阵测试 | 真实模型、弱模型、显存/并发压力均未测 | 先做确定性契约测试；真实模型基准待补 |

## 4. 瓶颈清单（静态证据，未做性能剖析）

| 编号 | 瓶颈 | 源码证据 | 影响 | 证据强度 | 优先级 |
|---|---|---|---|---|---|
| B1 | 单进程调度 + SQLite 写放大 | `execution/scheduler.py:25-70`（全局 8、每用户 2）；`events.py:95-131`（每事件独立 session/commit）；`checkpoint.py:39-41`（`busy_timeout=30000`） | 并发执行时事件、LLM 调用记录、checkpoint 争用同一 SQLite 写锁；队列等待上升 | 中（静态） | P1 |
| B2 | Token 预算是启发式，不是模型 tokenizer | `core/context/tokenizer.py:1-45`；`docs/context-engine.md:3.1` 明确“字符近似” | CJK/工具 schema 可能高估或低估；硬窗口保护可能失效或过度压缩 | 强（源码） | P1 |
| B3 | 每轮全量组装 + 压缩，无真实缓存计量 | `graph.py:324-430`；`metrics.py` 无 cache 字段；`docs/context-engine.md:6` 记录 `cache_hit` 固定 false | 无法判断 prompt cache 是否命中；长会话每轮 O(n) 扫描 | 强（源码） | P2 |
| B4 | 审批逐条 `interrupt`，多工具审批多次恢复 | `graph.py:752-852`（for 循环内 `interrupt`） | 多审批任务恢复次数随调用数增长；每次恢复重新进入节点 | 中（静态） | P2 |
| B5 | 指标口径有误导风险 | `metrics.py:71-108`：`avg_first_token_latency_ms` 实际用 `LLMCall.latency_ms`；`insights.py:79`：成功率分母是全部执行而非终态 | 首 token 延迟被高估（实为整次调用延迟）；运行中执行拉低成功率 | 强（源码） | P1 |
| B6 | 无 P50/P95、无峰值显存、无工具正确率 | `schemas.py:200-217`；`models.py:207-222` | 无法支撑 P39 的验收表 | 强（源码） | P1 |
| B7 | 真实本地模型/弱模型未进入测试链路 | `tests/test_agent_loop.py` 等均用 `FakeModel`；`docs/context-engine.md:9.1` 的 558 passed 也不含真实模型 | 无法证明本地弱模型可用性、显存与延迟 | 强（测试代码） | P1 |
| B8 | 事件无保留期，输出预览未脱敏 | `execution/models.py:169-180`；`graph.py:1114-1124`（`output` 预览最多 4000 字符）；全仓无 retention 配置 | 长期运行事件表增长；工具输出可能含敏感数据 | 中（静态 + grep） | P1 |

## 5. 优化前后指标表

### 5.1 对照表（当前无可用的优化前/后版本，全部待测）

| 指标 | 基线 | 候选 | 差值 | 样本量 | 环境 | 证据路径 |
|---|---:|---:|---:|---:|---|---|
| 任务成功率（completed / terminal） | 待测 | 待测 | 待测 | ≥40 任务×3 次 | 同机、同模型、temperature=0 | 计划：`benchmarks/runs/<date>/summary.json`；现有指标字段见 `execution/metrics.py:82-108` |
| 工具调用正确率（人工/规则判定） | 待测 | 待测 | 待测 | 每个多工具任务逐调用 | 同上 | 计划：轨迹 + 人工标注表 |
| 无效调用率（invalid/repeated/denied/unavailable ÷ 总调用） | 待测 | 待测 | 待测 | 全量工具调用 | 同上 | 计划：`tool_call_completed.payload.error_code`（`graph.py:1114-1124`） |
| 平均模型调用次数/任务 | 待测 | 待测 | 待测 | ≥40 任务×3 次 | 同上 | 计划：`LLMCall` 计数（`execution/models.py:207-222`） |
| 预算超限率（`token_budget`/`max_iterations` ÷ 总执行） | 待测 | 待测 | 待测 | 全量执行 | 同上 | 计划：`output_payload.stop_reason`（`graph.py:289-322`） |
| 输入 Token/任务 | 待测 | 待测 | 待测 | 全量执行 | 同上 | 计划：`LLMCall.prompt_tokens` |
| 输出 Token/任务 | 待测 | 待测 | 待测 | 全量执行 | 同上 | 计划：`LLMCall.completion_tokens` |
| 首 Token 延迟 P50/P95 | 待测 | 待测 | 待测 | ≥100 次模型调用 | 同上；需在流事件首 delta 打点 | 计划：新增采集；现有 `latency_ms` 不是 TTFT（`metrics.py:71-75`） |
| 端到端延迟 P50/P95 | 待测 | 待测 | 待测 | 全量执行 | 同上 | 计划：`started_at/finished_at`（`models.py:165-166`） |
| 峰值显存 | 待测 | 待测 | 待测 | 每次运行 1s 采样 | 本地模型 + GPU（待核实） | 计划：`nvidia-smi --query-gpu=memory.used` 采样 |
| 恢复成功率（resume 成功 ÷ interrupted） | 待测 | 待测 | 待测 | ≥20 次中断注入 | 同上 | 计划：`recover_stale_executions` + `resume`（`execution/service.py:1097-1126`、`runtime/service.py:527-613`） |
| 上下文压缩节省 Token | 待测 | 待测 | 待测 | ≥30 长会话 | 同上 | 计划：`enforce_token_budget` 返回值（`runtime/context.py:766-835`） |
| Prompt cache 命中率 | 待测 | 待测 | 待测 | ≥100 次模型调用 | 同 provider | 计划：需 provider 返回缓存字段；当前无采集 |

### 5.2 已实测但不构成“优化前后对照”

2026-12-06 实际执行 `backend/scripts/memory_eval.py`（临时 SQLite、合成数据、不触碰生产库）：

| 指标 | 实测值 | 样本量 | 环境 | 证据 |
|---|---:|---:|---|---|
| 记忆抽取 precision / recall / F1 | 1.000 / 1.000 / 1.000 | 4 个案例×2 次，期望 4 条，落库 4 条 | 临时 SQLite；脚本内 ScriptedMemoryGateway | `memory_eval.py` 运行输出；本次命令退出码 0 |
| 去重率 | 1.000 | 6 次重复尝试，重复落库 0 | 同上 | 同上 |
| 检索 Recall@5 / Precision@5 | 1.000 / 0.500 | 3 个查询 | 同上 | 同上 |
| 画像主题覆盖 | 1.000（4/4） | 1 个画像查询 | 同上 | 同上 |
| 跨用户泄露 | 0 | 2 个用户 + 空用户探针 | 同上 | 同上 |
| 上下文成本 | 平均 249 字符（≈63 Token）；最大 612 字符（≈153 Token） | 9 个上下文样本 | 同上 | 同上 |

> 该表只证明“合成记忆集上的质量/成本门槛通过”，**不是** Loop/Runtime 优化收益，也不能外推到真实用户数据或本地模型。样本量小（3 个检索查询、4 个抽取案例），置信度有限。

## 6. P37–P42 逐题审查

| 题号 | 状态 | 源码/资料证据 | 实际实现与问题 | 建议 | 优先级 | 验证证据（强度） |
|---|---|---|---|---|---|---|
| P37 | 未实现 | 无 `benchmarks/`、无基线报告；仅有 `agent-loop-v1.md:361-370` 故障矩阵与 `docs/context-engine.md:9.1` 测试记录；`git show a56edb2 --stat` 显示“性能优化”提交但无指标附件 | 有单测/故障测试，但没有“基线测量→轨迹分析→瓶颈→改动→对照→人工审核→发布/回滚”的固定流程；性能提交无法复现前后差异。 | 建立 `benchmarks/`：冻结 commit/config/任务集/模型；每次改动产出 summary + trace + 人工结论；发布门禁引用该产物。 | P1 | 目录/提交检查（强，证明缺失）；流程（无） |
| P38 | 未实现 | `metrics.py:45-55` 仅按 60 分钟窗口聚合；无 A/B 配置；无模型版本/硬件字段 | 没有相同硬件、模型、任务集、配置下的前后对照；无法拆分模型升级与 Runtime 优化。 | 固定 `model_config_id`、commit、GPU 型号、量化方式、上下文长度；同任务集重复 3 次；记录模型版本变化。 | P1 | 源码（强）；对照数据（无） |
| P39 | 部分实现 | `metrics.py:71-108`；`insights.py:74-81`；`schemas.py:200-217`；`models.py:207-222` | 已有：平均首 token 延迟（口径实际为单次 LLM 调用延迟）、平均响应时间、成功率、Token 总量、队列/利用率。缺：工具调用正确率、无效调用率、平均模型调用次数、预算超限率、P50/P95、峰值显存、恢复成功率；成功率分母在 dashboard 是全部执行，在 metrics 是终态执行，口径不一致。 | 统一定义并写入报告模板；从 `execution_events`/`llm_calls`/`tool_executions` 派生；所有指标带分母与样本量；区分冷/热启动。 | P1 | 源码（强）；实测数据（仅 §5.2） |
| P40 | 部分实现 | `core/policy.py:58-126`；`execution/verification.py:33-97`；`tests/test_fault_scenarios.py`、`tests/test_verification.py`、`tests/test_approvals.py` | 有平台风险下限、Agent 只能加严、确定性 Verifier、空答案/计划未完成/缺引用检查；但无“成功率下降≤X、无效调用不升、授权检查 100%”的量化门禁；CI 只有通知，不跑测试。 | 把 `pytest` + `ruff` + 关键基准阈值接入 CI；为 P40 设硬门槛：安全/权限测试 100% 通过，成功率下降 ≤2pp，无效调用率不升。 | P1 | 源码 + 91 项定向测试通过（69 + 22）（强） |
| P41 | 部分实现 | `execution/models.py:135-180`（agent_version、trace_id、events）；`skill/models.py:21-30`（不可变版本）；`scripts/backup.py:183`、`scripts/restore.py:283`；`graph.py:805-807,1114-1124` | 有 Agent/Skill 版本、事件、备份/恢复；但 `execution_events` 无保留期，工具输出预览未脱敏，Runtime 无回滚演练；`SKILL_SOURCES` 含 `learned` 但全仓无写 `learned` 的代码，未发现自动修改生产 Skill。 | 增加事件 TTL/归档与按执行删除；工具输出按 `sensitive_fields` 脱敏；发布前做“旧镜像/旧配置 + 备份恢复”演练。 | P1 | 源码（强）；保留/回滚演练（无） |
| P42 | 部分实现 | `git show a56edb2`；`docs/context-engine.md:9.1`；`README.md:217-224`；`memory_eval` 实测 | 可证明的收益：记忆质量门槛通过（合成集）；代码层面有“描述符只解析一次”“计划原地更新”“并行工具”等优化意图，但没有前后 Token/延迟/成功率数据。README 的“利于 prompt cache”“避免每轮数据库查询”属于设计推断，未测。 | 按 §5.1 执行基线/候选对照；把“优化意图”与“已测收益”分开写；无数据时保留“待测”。 | P1 | 实测仅记忆质量（中）；Loop 收益（无） |

### 6.1 P37 闭环缺口

当前存在的部件：

- 测试：`tests/test_fault_scenarios.py`、`tests/test_agent_loop.py`、`tests/test_verification.py` 等。
- 轨迹：`execution_events` 持久化，`trace_id` 字段存在（`execution/models.py:163`）。
- 发布/回滚文档：`docs/context-engine.md:335-340`、`docs/skills.md:135-141`。

缺失的部件：

- 没有固定基准集与基线快照；没有“轨迹分析→瓶颈”产物；没有改动前后对照；没有人工审核记录；没有以基准结果为条件的发布/回滚门禁。
- `a56edb2` 提交名为“性能优化”，但没有附带指标、样本量或环境，无法审计收益。
- 测试数量口径不一致：`README.md:352` 写“387 个后端测试通过”，`docs/context-engine.md:9.1` 写“558 passed, 2 skipped”；两者日期/范围未说明，不能直接当作同一基线。

### 6.2 P40 安全不可退化证据

- 工具访问/审批：`decide_tool_call` 先判可用/绑定/权限，再判审批；平台高风险下限不可被 Agent 降低（`core/policy.py:75-126`）。
- 审批前重复门禁：相同签名第 3 次不再请求人工（`graph.py:787-799`），避免“让用户批准一个注定被拒的调用”。
- 完成校验：空答案、计划未完成、缺引用会失败并回退；重试耗尽保留答案判 `incomplete`（`execution/verification.py:45-84`、`graph.py:1245-1264`）。
- 定向测试：`test_fault_scenarios.py`、`test_verification.py`、`test_metrics.py`、`test_policy.py`、`test_agent_loop.py` 实跑 **69 passed in 2.82s**；`test_approvals.py`、`test_runtime.py` 实跑 **22 passed in 2.48s**。
- 缺口：以上是功能性断言，不是统计性验收；CI 不执行这些测试（`.github/workflows/push-notify.yml` 只发通知）。

### 6.3 P37–P42 实际调用链

- **P37/P38/P42（执行与结果）**：`ExecutionService.create_execution`（`execution/service.py:601`）→ `_schedule`/`scheduler.submit`（`execution/service.py:1218`）→ `_execute`（`execution/service.py:1356`）→ `RuntimeService.run`（`runtime/service.py:207`）→ `graph.ainvoke`（`runtime/service.py:509`）→ `_result_from_state`（`runtime/service.py:691`）→ `_apply_result_locked`（`execution/service.py:1904`）→ 写 status、`token_usage`、终态事件。
- **P39**：`GET /agents/{agent_id}/metrics`（`execution/router.py:70`）→ `AgentMetricsService.for_agent`（`execution/metrics.py:33`）→ 查询窗口内 `AgentExecution` 与 `LLMCall` → 计算平均值/成功率。
- **P40**：`agent_node` 路由（`runtime/graph.py:1266-1291`）→ 工具前 `decide_tool_call`（`core/policy.py:109-126`）→ 审批 `interrupt`（`runtime/graph.py:828`）→ 纯文本进 `verify_node`（`runtime/graph.py:1197`）→ `TaskVerifier.verify`（`execution/verification.py:33`）。
- **P41**：运行期 `sink.emit` → `ExecutionEventSink.emit`（`execution/events.py:90`）→ `ExecutionRepository.append_event`（`execution/repository.py:182`）；版本字段在 `AgentExecution.agent_version_id/agent_version`（`execution/models.py:145-146`）；备份/恢复入口 `scripts/backup.py:183`、`scripts/restore.py:283`。

## 7. 后续实测计划（可执行，不在本阶段改代码）

### 7.1 固定条件

1. 冻结 `a56edb2` 或候选 commit，记录 `git rev-parse HEAD`。
2. 记录硬件：CPU、RAM、GPU 型号、显存、驱动、CUDA、推理后端、量化方式、上下文长度、并发配置；42–64 GB 仅作为待核实估计。
3. 模型分三组：`mock`（确定性契约）、线上 OpenCode Go（本阶段可用）、本地 vLLM/llama.cpp（后续）。
4. 合成任务集 ≥40 条：简单问答 10、单工具 10、多工具 10、长上下文 5、文件生成 5；每条 3 次重复；`temperature=0`，固定 `max_tokens`。
5. 每次运行保存：commit、配置、模型、任务 ID、随机种子（若支持）、完整事件、`LLMCall`、`tool_executions`、人工评分表。

### 7.2 指标定义

| 指标 | 定义 | 分母 | 采集点 |
|---|---|---|---|
| 任务成功率 | `completed` 且 Verifier 通过且人工判定交付物正确 | 终态执行 | `output_payload.verification` + 人工 |
| 工具调用正确率 | 工具名/参数/结果引用均正确 | 全部工具调用 | 轨迹 + 人工规则 |
| 无效调用率 | `invalid_call`/`repeated_call`/`permission_denied`/`tool_unavailable` | 全部工具调用 | `tool_call_completed.payload.error_code` |
| 平均模型调用次数 | `LLMCall` 行数 / 执行 | 执行 | `llm_calls` |
| 预算超限率 | `stop_reason ∈ {token_budget,max_iterations}` | 执行 | `output_payload.stop_reason` |
| 首 Token 延迟 | 请求开始→首个 `message_delta` | 模型调用 | 需新增流事件时间戳 |
| 端到端延迟 | `finished_at-started_at` | 执行 | `agent_executions` |
| 峰值显存 | 运行期间 `memory.used` 最大值 | 运行 | `nvidia-smi` 1s 采样 |
| 恢复成功率 | resume 后达到终态且无重复副作用 | 注入中断的执行 | `recover_stale_executions` + 事件 |
| 压缩节省 | `enforce_token_budget` 返回的 `saved_tokens` | 触发压缩的轮次 | `runtime/context.py:766-835` |

### 7.3 分阶段执行

- **阶段 A（基线）**：当前 `a56edb2` + 线上模型，跑 40×3；只采集，不改代码。产出 `benchmarks/runs/<date>/baseline.json`。
- **阶段 B（瓶颈）**：分析轨迹：每轮 Token 构成、压缩触发率、工具等待、SQLite 写等待、审批恢复次数；输出瓶颈排序。
- **阶段 C（候选）**：一次只改一个变量（例如 context 预算、工具并发、审批批量）；同一任务集跑 40×3；与阶段 A 做配对比较。
- **阶段 D（本地模型）**：同任务集在本地模型跑；记录显存、首 token、P95、弱模型失败样本；与线上组分开报告，不混算“模型升级收益”。
- **阶段 E（审核/发布）**：人工抽检 ≥20% 轨迹；满足门槛才发布；保留旧 commit/config/备份用于回滚。

### 7.4 验收门槛（建议，待用户确认）

- 安全/权限：审批绕过 0 次；跨用户访问 0 次；未授权工具执行 0 次。
- 质量：成功率相对基线下降 ≤2 个百分点；任务交付物人工抽检合格率不低于基线。
- 效率：无效调用率不升；P95 端到端延迟不高于基线 110%；Token/任务不高于基线 110%。
- 恢复：中断注入后恢复成功率 ≥95%，重复副作用 0 次。
- 证据：每次发布附 `summary.json`、脱敏轨迹、样本量、环境、失败案例；无数据不得声称收益。

## 8. 证据强弱与未验证项

| 结论 | 证据强度 | 说明 |
|---|---|---|
| LangGraph 是唯一执行引擎 | 强 | 依赖锁 + import + 图构建 + checkpointer |
| DSH 仅 UI 命名参考 | 弱 | 只有一句文档；无代码/依赖 |
| OpenCode 仅模型上游 | 中 | 有 sidecar 文档与 compose 记录；非源码借鉴 |
| OpenAI Agents SDK/Mastra 未引入 | 中 | 依赖/import/历史搜索均为空；不排除线下阅读但仓库无证据 |
| Claude Code 无分析材料 | 无法确认 | 无任何材料；不能推断“分析过”或“没分析过” |
| 记忆质量门槛通过 | 中 | 合成数据、样本小；可复现脚本，但不代表真实数据 |
| Loop/Runtime 优化有收益 | 无 | 没有前后对照；README 的缓存/查询减少是设计意图 |
| 本地弱模型可用 | 无 | 未运行本地模型；无显存/延迟数据 |

## 9. 交接状态

- 已完成：P09–P13、P37–P42 逐题审查；架构对标矩阵；瓶颈清单；指标表模板；记忆质量实测；定向测试 69 项。
- 未完成/待主控决定：真实本地模型基准、GPU/显存采集、40 条合成任务集、A/B 对照、CI 门禁接入。这些需要环境、模型与时间，不在本报告伪造数据。
- 本文件是唯一交付物；未修改源码/配置/依赖，未写入真实用户数据或密钥。
