# Runtime / Agent Loop 自检报告（E、F、I、P01–P08、P14–P17）

> 审查范围：`backend/app/modules/runtime/`、`backend/app/infrastructure/model_gateway/`、`backend/app/modules/execution/`、`backend/app/modules/tool/`、`backend/app/modules/skill/`、`backend/app/core/context/`、`backend/app/core/policy.py`、`backend/app/core/config.py` 及相关测试。
> 审查方式：只读源码与现有测试；未修改源码、配置或依赖；未读取 `.env`、密钥或真实用户数据；未执行破坏性操作。
> 分工边界：本文件按主控分配覆盖 E、F、I、P01–P08、P14–P17；J/K 与其他题号不在本 omp 本次范围，未在此重复审查。
> 环境事实：本阶段使用 OpenAI 兼容线上 API（OpenCode Go `deepseek-v4.1-flash`，同目录 `benchmarks.md` 亦记录此环境）；仓库内未发现本地模型权重、本地 tokenizer、GPU/显存配置或本地推理后端，故“本地模型能力”类结论只能标记**无法确认**，不能据现有代码推断已支持。

## 交接状态（给主控）

- 已完成：E01–E10、F01–F12、I01–I08、P01–P08、P14–P17 的源码追踪、调用链核对、现状分级与优先级判定；本报告已写入。
- 已运行：`backend` 下与本范围直接相关的测试文件（见文末“验证命令与结果”）；实际结果以该节为准。
- 剩余/待后续：本地模型（Ollama/vLLM 本地权重）下的 Loop、Thinking、工具选择、显存与并发实测；本阶段无此环境，未执行，未编造结果。
- 当前状态：本 omp 在本 pane 空闲待命，等待主控通知。

## 关键调用链（E01/P01 总览）

```mermaid
flowchart TD
  A["POST /executions<br/>ExecutionService.create_execution<br/>service.py:601"] --> B["scheduler.admit / submit<br/>service.py:747,1218"]
  B --> C["_execute_task → _execute<br/>service.py:1356"]
  C --> D["RuntimeService.run<br/>runtime/service.py:207<br/>记忆/知识/Skill → ContextEngine.build"]
  D --> E[("LangGraph checkpoint<br/>AsyncSqliteSaver<br/>runtime/checkpoint.py:26")]
  D --> F["agent_node<br/>graph.py:276<br/>预算检查→压缩→装配→模型流式调用"]
  F -->|"无 tool_calls"| V["verify_node<br/>graph.py:1197"]
  F -->|"有 tool_calls"| T["tools_node<br/>graph.py:713<br/>策略/审批→ToolService.execute"]
  T --> F
  V -->|"失败且 attempts ≤ max_retries"| F
  V -->|"通过 / 重试用尽"| Z["END"]
  F -->|"error / max_iterations / token_budget / empty_response / no_progress"| Z
  Z --> R["_result_from_state<br/>runtime/service.py:691<br/>_apply_result → service.py:1898"]
```

说明：`finish_reason=length` 只发 `model_output_truncated` 事件，**不进入上述终止分支**（`graph.py:535-563`），仍可能走 `verify → completed`，见 E09/P07。

---

## 5. 模型调用、Sampling、Thinking 与 Agent Loop（E）

| 编号 | 状态 | 源码证据（路径:行号/函数） | 实际实现、调用链与问题 | 建议 | 优先级 | 验证证据 |
|---|---|---|---|---|---|---|
| E01 | 已实现 | `backend/app/modules/execution/service.py:601 create_execution`；`:1356 _execute`；`backend/app/modules/runtime/service.py:207 run`；`backend/app/modules/runtime/graph.py:276 agent_node`、`:713 tools_node`；`backend/app/infrastructure/model_gateway/openai_compatible.py:118 stream_chat` | 入口为 `POST /executions` → `create_execution` 落 `AgentExecution`/用户消息 → `scheduler.submit` → `_execute_task` → `_execute` → `RuntimeService.run` 构建 system/history/user 与记忆/知识/Skill → `ContextEngine.build` → `build_agent_graph(...).ainvoke` → `agent_node` 调 `ModelService.stream_chat` → Provider 以 `/chat/completions` SSE 解析 `delta.content` 与 `delta.tool_calls`（按 index 累积 id/name/arguments）→ 有工具调用进入 `tools_node` 执行并回填 `role=tool` 消息 → 再次回 `agent_node` → 最终 `verify_node` → `_apply_result` 落库并广播事件。 | 无传输层重试/断路器；Provider 非 2xx 直接抛 `ModelError`（`openai_compatible.py:80-86`），429/5xx 与网络抖动无退避。建议在 Provider 层加入可配置有限重试（仅幂等请求）并保留 `trace_id`。 | P2 | 源码链路完整；`tests/test_runtime.py`、`tests/test_agent_loop.py` 覆盖完成/工具/审批路径（本次运行结果见文末） |
| E02 | 部分实现 | `backend/app/infrastructure/model_gateway/base.py:12 BaseModelProvider`；`backend/app/modules/model/service.py:33 PROVIDERS`；`backend/app/core/contracts.py:119 ModelGateway`、`:103 ModelConfigResolver`；`openai_compatible.py:37 _payload` | 存在统一 `ModelGateway`/`BaseModelProvider` 抽象，但仅有 `mock` 与 `openai_compatible` 两种实现；消息统一转成 OpenAI `role/content/tool_calls/tool_call_id`，工具统一为 `type=function`；聊天模板、特殊 token、不同厂商的工具调用格式未做适配；上下文窗口只从 `extra.context_window` 读取（默认 32768），未与后端实际窗口校验；`supports_streaming` 解析后未被运行时代码使用。 | 增加 Provider 能力矩阵（chat template、工具格式、流式、上下文窗口、thinking 参数）；把 `supports_streaming`、上下文窗口纳入运行时校验，避免把不兼容模型当作 OpenAI 兼容。 | P2 | 静态源码强证据；`tests/test_model_adapter.py` 覆盖 HTML/非 SSE/空流拒绝，未覆盖多厂商模板（本次运行见文末） |
| E03 | 部分实现 | `openai_compatible.py:37-56 _payload`；`backend/app/modules/model/service.py:95-100 resolve`；`backend/app/core/contracts.py:173 AgentModelSettings`；`backend/app/modules/agent/schemas.py:48 ModelParams` | 实际请求只发送 `temperature`、`max_tokens`、`stream`，有工具时 `tool_choice="auto"`；`top_p` 在 `ModelConfigResolver`/Agent 配置中存在但**从未传给 Provider**；无 `top_k`、`seed`、`frequency_penalty` 等；`temperature/max_tokens` 由 Agent 快照与模型配置决定，运行时无逐任务覆盖。 | 明确 Sampling 契约：将 `top_p` 真正下发，或删除无效字段；若本地推理需可复现实验，增加 `seed`（注明不同后端不保证一致）；在 Agent/模型配置页标注生效参数。 | P2 | 静态源码强证据（字段存在与未使用可直接核对）；无采样参数生效的集成测试 |
| E04 | 部分实现 | `openai_compatible.py:174-193`（只累积 `delta.content`/`delta.tool_calls`）；`backend/app/modules/runtime/graph.py:87-94`（空响应纠偏提示）；`backend/app/core/contracts.py:76 Usage` | 未实现 thinking/reasoning 配置与解析：不发送 `reasoning_effort`/`enable_thinking` 等参数，不读取 `delta.reasoning_content`，不单独统计推理 token；`Usage` 只有 prompt/completion/total。代码没有把“采样、推理、Loop”设为互斥，三者按流式输出与工具循环并存；对“只返回推理内容、正文为空”的情况仅做一次通用空响应重试。 | 若目标后端支持，增加可选 `thinking` 参数与 `reasoning_tokens` 统计（不保存私有思维链）；在 Agent 配置中显式区分“采样参数/thinking/工具循环”。 | P2 | 静态源码；无真实 thinking 模型测试（本阶段为线上 API，未验证具体后端行为） |
| E05 | 已实现 | `backend/app/modules/runtime/graph.py:276 agent_node`、`:713 tools_node`、`:1266-1305 route_after_*`；`graph.py:1073-1135` 将工具结果按调用顺序以 `role=tool` 回填 | 多轮 Agent Loop 成立：模型返回 `tool_calls` → `agent_node` 归一化 call id → `tools_node` 校验/审批/执行 → 工具结果写回 `messages` → 路由回 `agent_node` 再次请求模型；工具结果与 `tool_call_id` 严格配对，预算耗尽/模型失败时用 `_abandon_tool_calls` 补齐未执行调用（`graph.py:567-596`）。 | 保持现有实现；新增测试只需覆盖并行批次的异常与取消路径（已有部分）。 | P3 | 源码完整；`tests/test_agent_loop.py:186-...`、`tests/test_runtime.py:284-...` 覆盖（本次运行见文末） |
| E06 | 部分实现 | `graph.py:289 token_budget`、`:302 max_iterations`、`:443 asyncio.timeout`、`:598 empty_response`、`:892 no_progress`、`:1197 verify_node`；`runtime/service.py:508/612` 整体超时；`execution/service.py:872 cancel` | 结束条件：正常最终回复、`max_iterations`、`token_budget`、单次/整体 `timeout`、`no_progress`（相同签名工具调用超限）、`empty_response`、验证重试用尽、异常 `error`、用户取消、审批暂停。**缺少**每 Run 的最大工具调用次数上限与总执行时间之外的独立预算；超时对“单次模型调用”和“整个 Run”共用同一 `timeout_seconds`（`agent_node` 内 `asyncio.timeout` 与 `RuntimeService.run` 外层同值），无法分别配置。 | 将“单次模型调用超时”“单 Run 总时长”“最大工具调用数”拆成独立预算并计数；并行工具调用按实际执行数计入。 | P2 | 源码 + 现有预算测试（`test_agent_loop.py:210-...`、`:611-...`、`:1257-...`）；无总时长/工具总数专项测试 |
| E07 | 部分实现 | `backend/app/core/config.py:138-151`；`backend/app/core/contracts.py:180 AgentSnapshot`；`backend/app/modules/agent/service.py:182 effective_token_budget`；`backend/app/core/policy.py:98` | 已有 Agent 级 `max_iterations`（默认 12）、`timeout_seconds`（默认 600）、`token_budget`（平台 200000 与 Agent 取小，`policy.py:98-107`）、模型级 `max_tokens`；工具单次超时由 Tool 描述符决定（`tool/service.py:838`）。无独立“最大工具调用次数/最大重试次数/总执行时间”字段；并行批次只按 token 与迭代预算间接约束。 | 在 Agent/执行配置中增加 `max_tool_calls`、`max_retries`、`max_wall_clock` 并写入检查点；在 `agent_node/tools_node` 统一计数，预算报告展示各维度剩余量。 | P2 | 静态源码；`tests/test_policy.py:206` 覆盖平台上限取小；无工具调用总数测试 |
| E08 | 部分实现 | `graph.py:289-301`、`:654-669`、`runtime/service.py:760-783`；`runtime/context.py:648-678 tool_error_content` | 预算耗尽时保留本回合已有文本，`stop_reason=token_budget`，执行状态 `incomplete`，未执行工具调用以 `retryable=false` 的取消结果补齐，不伪造成功；但**没有**“预留最后一次模型调用、禁用工具、要求输出完成/未完成清单”的机制，若本回合无文本则以 `failed` 结束（`runtime/service.py:759-761`），已完成产物/计划未汇总给用户。 | 预算接近阈值时预留一次“只输出总结、禁用工具”的调用预算；无文本时由确定性代码生成“已完成工具/未完成工具/建议下一步”的摘要，避免把已产生的工作判为完全失败。 | P2 | 源码 + `test_agent_loop.py:1257 test_budget_stop_keeps_earlier_partial_answer`、`:702` 配对测试（本次运行见文末） |
| E09 | 部分实现 | `graph.py:535-563`（截断检测）、`:565-596 _abandon_tool_calls`；`backend/app/modules/tool/service.py:780-800 _validate_arguments`；`openai_compatible.py:248 _parse_arguments` | 工具参数不是完整 JSON 时解析为 `{"_raw": ...}`，`ToolService._validate_arguments` 拒绝执行并返回可操作提示；`finish_reason in {length,max_tokens}` 或 `_raw` 会发 `model_output_truncated` 事件。**但截断标志没有进入状态机**：若 `finish_reason=length` 且正文非空、无工具调用，仍会进入 `verify_node`，验证只看非空/计划/引用，可能把截断答案标为 `completed`；同一响应中参数完整的工具调用在 `length` 下仍会执行。 | 将 `truncated` 写入状态并设置 `stop_reason=model_truncated`（或至少禁止 `completed`，标为 `incomplete`）；对 `length` 批次的工具调用统一拒绝并提示提高 `max_tokens`；补充“仅正文截断”的端到端测试。 | P1 | 代码静态推断（中）：`test_runtime.py:767` 的场景是 `_raw` 参数截断，工具未执行、第二次回复 `retried` 后断言 `completed`；**没有**“正文被截断但无工具调用”的测试，故该终态风险未实测 |
| E10 | 部分实现 | `graph.py:127-133 _tool_signature`、`:781-797`、`:886-905`；`runtime/context.py:687-710 _tool_summary` | 以 `(tool_name, sha1(sorted(arguments)))` 计数，同一签名第 3 次拒绝并置 `no_progress` 终止；不做“结果摘要相同/错误相同/资源版本变化”判断。因此：合法重复读取（文件已更新、轮询任务状态）会被误杀；相反，参数不同但实质重复的调用不会识别；相同错误也没有单独计数。 | 重复检测加入“工具结果摘要 + 资源版本/修改时间 + 任务进度”维度；区分只读幂等调用（允许更高次数）与写操作；把“相同错误连续 N 次”作为独立终止原因并回传模型。 | P2 | 源码 + `test_agent_loop.py:1198 test_repeat_gate_is_signature_based_not_digest_based`、`:1223`（本次运行见文末） |

---

## 6. Tool、Skill 与 MCP（F）

| 编号 | 状态 | 源码证据（路径:行号/函数） | 实际实现、调用链与问题 | 建议 | 优先级 | 验证证据 |
|---|---|---|---|---|---|---|
| F01 | 已实现 | `backend/app/modules/tool/registry.py:25 NativeToolRegistry`、`:57 native_registry`；`backend/app/modules/tool/builtin/__init__.py:57-74`；`backend/app/main.py:45-48`；`backend/app/modules/tool/service.py:181 sync_native`；`backend/app/modules/tool/mcp_service.py:155 sync`；`tool/service.py:239 create_tool` | 三条注册路径：①进程内原生工具经 `register_builtin_tools()` + `ToolService.sync_native()` 落库并写 `ToolVersion`；②管理员通过 `MCPService.sync` 发现远端工具，生成 `source_type=mcp` 的 `Tool` 行；③管理员经 `ToolService.create_tool` 创建 HTTP 工具（`tool/service.py:239 create_tool`）。手工创建 MCP 工具被拒绝（`test_mcp.py:327`）。Skill 不进入 Tool 注册表。 | 保持单一注册入口；为 HTTP/MCP 导入增加来源与许可证字段，便于 F12 审查。 | P3 | 源码强证据；`tests/test_mcp.py`、`tests/test_tools.py` 覆盖（本次运行见文末） |
| F02 | 部分实现 | `backend/app/modules/skill/loader.py:35 SkillDefinition`、`:177 load_skill`；`backend/app/modules/skill/service.py:658 resolve_for_agent`、`:758 validate_bindings`；`backend/app/modules/agent/service.py:518-519`；`backend/app/modules/tool/mcp_service.py:280 _prepare`；`mcp_client.py:180 list_mcp_tools` | Skill 只解析 `SKILL.md` 的说明、输入/输出声明、`required_tools`、`required_permissions` 与参考文件名；指令作为不可信文本拼进 system prompt（`runtime/context.py:253-266`），**不会**把 Skill 转成 Tool，也不会执行包内脚本。MCP 只同步 `tools`，未实现 MCP `resources`/`prompts` 的读取与暴露。`required_tools` 不是可执行能力：发布校验时被直接合并进 Agent 的 `tool_names`（`agent/service.py:518-519`），而 `SkillService.validate_bindings`（`skill/service.py:758-780`）在 `app/` 内无调用点，缺少“Skill 所需工具未绑定时拒绝发布”的校验。 | 明确能力契约：Skill 仅指导，MCP resources/prompts 单独建模并按需读取，不自动变成 Tool；在 UI 中区分 Skill、Tool、MCP resource。 | P2 | 源码强证据；`tests/test_skill_manager.py`、`tests/test_mcp.py` 覆盖（本次运行见文末） |
| F03 | 已实现 | `tool/registry.py:38-81 register`；`backend/app/core/contracts.py:227 ToolDescriptor`、`:241 to_spec`；`tool/service.py:938 _descriptor` | Tool 归类的硬条件：非空名称、JSON Schema 2020-12 对象 schema、异步 handler、合法 `risk_level`、正超时、`permission_scope`、`enabled`；执行记录包含状态/错误/耗时/脱敏参数。`output_schema` 可选，未做结果契约校验。 | 对关键工具补充输出 schema 校验或结果断言；把 `output_schema` 从展示字段升级为可验证契约。 | P2 | 源码 + `tests/test_builtin_tools.py`、`tests/test_tools.py`（本次运行见文末） |
| F04 | 部分实现 | `openai_compatible.py:56 tool_choice="auto"`；`graph.py:389-390`（描述符转 specs）；`graph.py:512-516`（无工具能力时结构化 artifact 适配）；`runtime/context.py:189-201` 平台输出规范 | 工具调用由模型基于工具描述生成结构化调用，平台不做规则强制路由；当模型声明 `supports_tools=false` 时，仅额外解析 ```artifact 代码块中的 `create_artifact`（严格字段校验），不解析任意散文为工具调用。没有“需要实时数据/文件访问就直接路由到工具”的确定性规则。 | 对确定性场景（时间、文件列表、计算）增加规则前置或提示强化；保留模型自主选择用于开放式任务，避免把所有任务都规则化。 | P2 | 源码 + `test_runtime.py`、`test_agent_loop.py:1092`（工具发现） |
| F05 | 已实现 | `graph.py:748-853`（审批/策略）、`:854-993`（执行决策）、`:995-1048`（并行执行）；`execution/tool_gateway.py:26 SessionToolGateway`；`tool/service.py:350 execute`、`:400-590 _run` | 责任划分：模型生成名称/参数 → `tools_node` 做绑定、策略、重复、审批 → `ToolGateway.execute` → `ToolService.execute` 校验 `tools:execute`、工具启用、Agent/资源授权（`_decide_access`）、审批策略、JSON Schema、超时 → 原生/HTTP/MCP 执行 → 记录 `ToolExecution`（完整结果），运行层再把模型消息截断到 20k → 事件按调用顺序发出。 | 保持；补充“执行前资源版本校验”（尤其写文件）以配合 P16。 | P3 | 源码强证据；`tests/test_tool_gateway.py`、`tests/test_policy.py:106`（本次运行见文末） |
| F06 | 部分实现 | `backend/app/modules/tool/builtin/__init__.py:60-74`；`graph.py:724-741`（版本钉住）、`:1142-1165`（发现并加入工具）；`tool/service.py:583-635 _search_tools`；`skill/service.py:722-746` | 工具暴露：11 个基线工具始终暴露，Agent 绑定的扩展工具全部转 specs；`platform_search_tools` 允许模型按需发现更多工具，下一轮自动加入。**没有**按任务阶段裁剪已绑定工具，也没有测量工具描述 token 对选择准确率的影响。Skill：Agent 有绑定时全部加载；有 query 时按名称/描述/tag 打分并受 `skill_max_loaded=4` 与字符预算约束，无 query 时全部注入（`skill/service.py:722-746`）。 | 对绑定工具数量设上限并做按任务检索/分层暴露；记录每次请求的工具 schema token；Skill 无 query 时也应有预算上限。 | P2 | 源码 + `test_agent_loop.py:991/1018/1092`（本次运行见文末）；无选择准确率实测 |
| F07 | 部分实现 | `graph.py:854-993`；`backend/app/core/config.py:151 tool_max_parallel=8`；`graph.py:158 _tool_semaphore`；`execution/service.py:747`、`scheduler.py:102-153` | 单次模型响应可返回任意数量工具调用，进入同一 `pending_tool_calls` 批次；执行受进程级 `tool_max_parallel` 信号量限制（按事件循环共享）；每次 Run 的总工具调用只受 `max_iterations` 与超时间接约束；用户单位时间仅受执行级 `rate_limit_execution_per_minute=30`（`config.py:133`）限制。并行调用都计入 token 用量，但没有独立的工具调用计数器/配额。 | 增加 `max_tool_calls_per_response` 与 `max_tool_calls_per_run`；对每用户/Agent 的工具调用速率单独限流；预算报告输出工具调用数。 | P2 | 源码强证据；`test_agent_loop.py:1493` 验证并行顺序，不验证上限 |
| F08 | 已实现 | `openai_compatible.py:248 _parse_arguments`；`tool/service.py:780-800 _validate_arguments`、`:420-446`（tool_call_id 重放/复用拒绝）；`graph.py:754-800`（未知/未绑定/审批/重复） | 参数先 JSON 解析；失败/截断产生 `_raw` 并被 Schema 校验前直接拒绝；`Draft202012Validator` 校验对象与字段；未知/未绑定/停用工具在 `tools_node` 拒绝；重复 call id 直接失败关闭（`graph.py:755-773`）；同一签名第 3 次拒绝。错误以结构化 `error_code/retryable/hint` 返回模型。无自动参数修复器，依赖模型下一轮自行修正。 | 可选增加一次确定性参数修复（仅限类型/枚举等安全修复），并记录修复前后参数；不要为未知字段静默补默认值。 | P3 | 源码 + `test_fault_scenarios.py:108 test_invalid_arguments_never_reach_the_handler`、`test_policy.py`（本次运行见文末） |
| F09 | 部分实现 | `mcp_client.py:119 _open_session`、`:180 list_mcp_tools`、`:276 call_mcp_tool`；`mcp_service.py:155 sync`；`config.py:130 mcp_call_timeout_seconds=60` | 每次发现/调用都新建 `ClientSession` 并 `initialize()`，结束即关闭；HTTP 与 stdio 传输均支持；超时统一为 60s（可配置）；SDK 异常归一为 `ToolTimeoutError/ToolExecutionError`。**没有**连接池、健康检查、重连/退避、服务版本兼容矩阵；启动时不会主动探活；`MAX_PAGES=50` 防止无限分页。 | 增加 MCP 健康检查与可选长连接；记录 server 版本/能力；同步失败时保留上次工具集（已有）并告警；为调用失败增加有限重连（只读工具）。 | P2 | 源码 + `tests/test_mcp.py:65/97/128/197`（本次运行见文末）；无真实第三方 MCP Server 压测 |
| F10 | 部分实现 | `mcp_client.py:38 MAX_RESULT_CHARS=20_000`、`:234-246 _truncate_result`、`:249 normalize_call_result`；`runtime/context.py:38 MAX_TOOL_RESULT_CHARS=20_000`、`:869 truncate_tool_output`；`graph.py:68-85` 事件预览 4000 字符 | MCP 结果在客户端截断到 20k 字符；模型消息在 `truncate_tool_output` 截断到 20k；事件流仅保留 4000 字符预览。**注意**：`ToolService._finish` 写入 `ToolExecution.result` 的是完整 JSON-safe 输出（`tool/service.py:713-752`），大结果会造成数据库膨胀；**没有**把大结果落盘为 artifact/文件再按需读取，也没有统一“来源标识/结果版本”字段；截断后模型无法继续读取剩余部分。 | 大结果写入临时 artifact 并返回引用/分页接口；在 tool 结果中增加 `source/version/truncated` 元数据；提供 `read_tool_result` 按需读取。 | P2 | 源码 + `test_fault_scenarios.py:282`（重放不重复副作用）；无大结果读取测试 |
| F11 | 部分实现 | `backend/app/core/policy.py:109-130 decide_tool_call`；`graph.py:748-853`（审批）、`:871-905`（拒绝）；`tool/service.py:420-446`（重放/复用拒绝）；`tool/service.py:464-479`（未审批拒绝） | 高风险/关键风险工具默认要求人工审批（平台底线，Agent 不能削弱）；审批前参数按 `sensitive_fields` 脱敏；同一 `(execution_id, tool_call_id)` 重放返回已记录结果，不重复副作用；不同参数复用 call id 被拒绝。**缺少**写操作的资源版本检查、执行后结果核验、审批过期后的自动失效（仅由执行取消/恢复处理）。 | 对文件/外部写操作加入前置版本校验与执行后校验；审批加 TTL；对已执行但结果未知的调用标记“需人工确认”，不要自动重试。 | P2 | 源码 + `test_fault_scenarios.py:282`、`test_approvals.py`（本次运行见文末） |
| F12 | 部分实现 | `tool/service.py:181-232 sync_native`、`:254 update_tool`；`backend/app/modules/tool/models.py`（`ToolVersion`）；`graph.py:724-741`（Agent 工具版本钉住）；`skill/service.py:322 rollback` | Tool 每次描述变更写 `ToolVersion` 快照；Agent 发布时记录 `tool_versions`，运行时非基线工具版本不匹配则跳过（`graph.py:729-741`）；Skill 有版本、导入事件与 rollback。**没有** Tool 版本回滚 API、第三方能力许可证/审查字段、MCP server 版本兼容记录。 | 增加 Tool 版本列表/回滚接口与管理员审查记录；导入 MCP/Skill 时记录来源、许可证、commit/ref；升级前做 schema 兼容检查。 | P2 | 源码 + `tests/test_mcp.py:150`（schema 变更版本化）、`tests/test_skills.py`（本次运行见文末） |

---

## 9. 异常检测、恢复与任务生命周期（I）

| 编号 | 状态 | 源码证据（路径:行号/函数） | 实际实现、问题与调用链 | 建议 | 优先级 | 验证证据 |
|---|---|---|---|---|---|---|
| I01 | 部分实现 | `graph.py:440-481`（模型超时/异常/取消）；`openai_compatible.py:69-90`、`:127-170`；`tool/service.py:496-530`；`execution/service.py:1550-1566`（崩溃兜底）；`main.py:66` | 模型连接失败/非 2xx/非 SSE/空流 → `ModelError` → `agent_node` 记录 `llm_call_completed(status=failed)` 并返回 `error`；模型超时 → `failed`；工具失败/超时/取消 → 结构化 tool 消息；数据库异常由 `_execute` 的兜底捕获并 `_ensure_failed`；文件异常在工具内转为失败。**缺少**：429/5xx/流中断的有限重试与退避；显存不足（OOM）识别与排队/降级；无应用层数据库重试（SQLite 仅有 30s busy timeout，`infrastructure/database/session.py:32`）。 | 在 Provider 层区分 retryable（429/5xx/连接中断）与永久错误；对本地推理 OOM 映射为明确错误码并允许排队/降上下文；数据库写失败保留可恢复标记。 | P1 | 源码 + `tests/test_fault_scenarios.py`、`tests/test_model_adapter.py`（本次运行见文末）；无 OOM/429 实测 |
| I02 | 部分实现 | `graph.py:1001-1030`（`gather(return_exceptions=True)`）；`execution/service.py:1549-1566`（CancelledError/Exception）；`:2007-2030 _ensure_failed`；`:1727-1800`（后台记忆异常） | 工具批次用 `return_exceptions=True` 并把 `BaseException` 转为失败结果；执行 worker 捕获 `CancelledError` 单独处理，其它异常标记失败；后台标题/记忆任务 `except Exception` 记录日志不泄漏。**问题**：`_ensure_failed` 在数据库写入失败时 `rollback` 后直接 `return`（`execution/service.py:2027-2030`），可能留下非终态且无事件；`ToolService._run` 的取消分支先写 `ToolExecution` 再抛出，若提交失败会掩盖取消原因（概率低）。 | 终态写入失败时写结构化日志并保留“待恢复”标记，提供后台补偿；不要静默返回。 | P2 | 源码 + `test_fault_scenarios.py:179` 取消审批、`:149` 重启恢复（本次运行见文末） |
| I03 | 部分实现 | `backend/app/core/exceptions.py:7-55 AppError`；`runtime/context.py:640-678`（工具错误码/retryable/hint）；`execution/models.py`（`trace_id`）；`core/logging.py` | HTTP 层错误统一 `{code,message,details}`；工具错误含 `error_code/retryable/hint`；`AgentExecution.trace_id` 与请求上下文日志关联。**问题**：`AppError` 无 `retryable` 字段，错误响应不含 `trace_id`；模型/工具内部诊断与用户提示未完全分层；执行失败直接存 `str(exc)`（`execution/service.py:1566`），可能包含内部路径。 | 统一错误契约增加 `retryable` 与 `trace_id`；用户消息、模型可见错误、内部日志三通道分离；执行错误做路径/凭据脱敏。 | P2 | 源码 + `test_policy.py:214`（错误指引覆盖）（本次运行见文末） |
| I04 | 部分实现 | `tool/service.py:87-101 mask_arguments`、`:804-835 _scrub`；`events.py:94-124`（审批参数）；`graph.py:815-824`（事件参数脱敏）；`runtime/service.py:522` | 工具参数按 `sensitive_fields` 递归脱敏后再写事件/执行记录/审批；工具错误文本会替换参数中的敏感值；模型只看到结构化工具错误，不接触堆栈。**缺口**：Provider 非 2xx 时把响应体前 500 字符拼入 `ModelError`（`openai_compatible.py:81-85`），最终可能进入执行错误并展示；无统一凭据扫描。 | 对 Provider 错误体做脱敏/截断并只入内部日志；前端仅显示稳定错误码与可读消息；增加密钥模式扫描测试。 | P2 | 源码 + `test_runtime.py:525 test_approval_arguments_are_masked`（本次运行见文末） |
| I05 | 未实现 | `graph.py:443-481`（失败即结束，无重试）；`tool/service.py:496-558`（无重试）；`graph.py:598`（仅空响应一次纠偏） | 未实现暂时/永久错误分类与退避重试：模型 429/5xx/流中断直接失败；工具有超时但不重试；只有“空响应”有 1 次纠偏，验证失败有 1 次重试。副作用安全依赖 `(execution_id, tool_call_id)` 重放记录（`tool/service.py:420`），而不是重试策略。 | 增加错误分类表与有限退避（模型请求、只读工具）；写工具不自动重试，返回“结果未知需确认”；所有重试计入总预算并带 `trace_id`。 | P2 | 源码强证据；无重试行为测试 |
| I06 | 部分实现 | `backend/app/core/enums.py:20-31 ExecutionStatus`、`:110-116 TERMINAL`；`execution/service.py:872-904 cancel`、`:906-970 resume`、`:1898-2005 _apply_result`；`models.py` 默认状态 | 状态包含 `pending/queued/running/waiting_approval/completed/incomplete/failed/cancelled/timed_out`；`cancel`/`resume` 对终态与运行态有守卫；`_apply_result` 幂等避免 shutdown 重复落库。**问题**：没有集中式状态转换表，多处直接赋值；`timed_out` 只用于队列超时（`service.py:261-297`），模型/执行超时落为 `failed`；`incomplete` 仍属终态但可 resume（语义上不是终态）。 | 定义并测试合法转换矩阵；区分“可恢复暂停”和“终态”；执行超时使用 `timed_out` 或明确 `failed + retryable`。 | P2 | 源码 + `test_executions.py`、`test_scheduler.py`（本次运行见文末） |
| I07 | 部分实现 | `runtime/checkpoint.py:26 create_checkpointer`、`:47 get_checkpointer`；`runtime/service.py:527 resume`；`execution/service.py:1097 recover_stale_executions`；`main.py:66`；`service.py:872` | LangGraph `AsyncSqliteSaver` 按 `thread_id=execution_id` 持久化完整状态（含待审批中断），支持 resume；启动时把 `running/queued` 等中断执行标为 `failed` 且 `recoverable=True`，把未完成 artifact 标失败；用户取消会取消 asyncio 任务并释放调度槽。**问题**：重启后不自动恢复（仅标记可恢复，需人工 resume）；崩溃发生在“工具已产生副作用、`ToolExecution` 尚未提交”之间时，重放保护失效，可能重复副作用；队列任务重启后不重新入队（`service.py:1110-1120`）。 | 对写工具增加外部幂等键/操作日志；启动时对 `queued` 做可选重新入队；明确“结果未知”状态并提供人工确认；恢复演练加入故障注入。 | P1 | 源码 + `test_fault_scenarios.py:149/179`、`test_runtime.py:413`（本次运行见文末） |
| I08 | 部分实现 | `runtime/service.py:691-806 _result_from_state`；`execution/service.py:1904-2005 _apply_result`；`graph.py:1197-1258 verify_node`；`verification.py:36-95` | 失败/部分成功时返回 `incomplete` + `output_payload.stop_reason + partial`，保留已有文本；失败路径也会带最后一轮 assistant 文本；验证失败会返回 issues 并最多重试一次。**缺口**：没有生成“已完成事项/失败原因/未完成事项/后续操作”的结构化清单；`incomplete` 不写入会话消息（注释 `service.py:1946-1948`），用户只能在执行详情看到；无文本时直接失败，不汇总已执行工具/产物。 | 由确定性代码根据计划、工具执行记录、artifact 生成交接摘要；把 `incomplete` 的最终文本以可区分角色写入会话；统一 `stop_reason` 枚举与用户可读说明。 | P2 | 源码 + `test_agent_loop.py:1257`、`test_runtime.py:867`（本次运行见文末） |

---

## 16.1 Agent Loop 与执行策略（P01–P08）

| 编号 | 状态 | 源码证据（路径:行号/函数） | 实际实现、问题与调用链 | 建议 | 优先级 | 验证证据 |
|---|---|---|---|---|---|---|
| P01 | 已实现 | 见上方总览图；`execution/service.py:601/1356/1898`；`runtime/service.py:207/691`；`runtime/graph.py:276/713/1197/1266-1305`；`runtime/checkpoint.py:26` | 真实流程：创建执行 → 调度 → 初始上下文（记忆/知识/Skill/历史）→ 每轮预算检查 → 字符与 token 压缩 → 注入平台上下文/计划 → 流式模型调用 → 工具批次（审批→执行→回填）→ 验证 → 结果落库/事件。状态持久化由 LangGraph checkpointer 负责；预算检查位于 `agent_node` 入口与模型调用后；终止位于 `route_after_*`。 | 保持图结构；在状态中显式记录 `tool_calls_count`、`wall_clock_ms`、`truncated`，使终止原因可审计。 | P3 | 源码强证据；`test_runtime.py`、`test_agent_loop.py` 覆盖主路径（本次运行见文末） |
| P02 | 已实现 | `graph.py:1266-1305`；`graph.py:276-710`；`backend/app/core/plan.py`；`graph.py:1286-1296` | 采用 LangGraph 状态图的“ReAct 风格工具循环 + 可选计划 + 确定性验证”，不是强制 Plan-and-Execute，也没有额外的反思/规划模型调用；简单问题在 `agent_node` 直接结束，复杂任务由模型自行调用 `platform_update_plan`。 | 保持“无必要不规划”；若引入任务分级，应基于确定性规则/配置，而不是再增加一个分类模型。 | P3 | 源码 + `test_agent_loop.py:336/549/578`（计划注入与持久化） |
| P03 | 部分实现 | `graph.py:1270-1277`（无工具且无停止原因 → verify）；`graph.py:512-516`（结构化 artifact 兜底）；`core/plan.py`；`verification.py:52-78` | 简单问答可直接结束；复杂文件任务可拆解为计划步骤并由 `TaskVerifier` 检查计划完成状态。但**没有**确定性的任务路由/分类，是否拆解完全取决于模型是否调用计划工具；没有子目标级证据校验（如产物存在、文件内容断言）。 | 对“必须使用工具”的任务（文件生成、检索）增加规则前置；验证阶段增加产物存在/内容摘要校验；保留模型自主拆解用于开放任务。 | P2 | 源码 + `test_verification.py`、`test_tasks.py`（本次运行见文末） |
| P04 | 部分实现 | `graph.py:127-133`、`:781-797`、`:886-905`；`runtime/context.py:687-710` | 已检测重复工具请求（签名计数 >2）并终止 `no_progress`；不检测“相同错误连续出现”“结果无变化”“计划重复”，也不考虑资源版本。签名相同但文件已变化的合法重复读取会被误杀；参数微调但实质重复的调用不会识别。 | 见 E10；增加结果摘要/资源版本/错误指纹维度，并对只读工具放宽。 | P2 | 源码 + `test_agent_loop.py:1198/1223`、`test_fault_scenarios.py:75`（本次运行见文末） |
| P05 | 部分实现 | `graph.py:289`、`:302`；`execution/service.py:508/612`；`config.py:138-151`；`policy.py:98` | 模型调用次数（`steps/max_iterations`）、token、超时分别计数；工具调用只按签名重复计数，没有总数/重试次数预算；并行工具调用都执行，token 用量汇总计入，但工具调用数不单独计入预算。不同预算来源（平台/Agent）只对 token 取小，迭代/超时无平台上限。 | 增加独立计数器与平台上限；把并行批次大小纳入预算；预算报告展示“模型调用/工具调用/重试/总时长”。 | P2 | 源码 + `test_agent_loop.py:210/611/1257`（本次运行见文末） |
| P06 | 部分实现 | `execution/service.py:872-904`（取消任务）；`graph.py:289-301`（token 停止）；`:654-669`（放弃工具调用）；`runtime/service.py:760-783` | 用户取消会 `task.cancel()` 并取消调度槽；预算耗尽保留已有文本并配对未执行工具调用；模型请求/工具执行可被 asyncio 取消（工具取消会记录 `CANCELLED` 后抛出）。**缺口**：无“预算耗尽前预留最终总结调用”；无文本时直接失败；取消发生在工具写操作中时无法保证外部副作用回滚。 | 预留最终总结预算；为写工具增加幂等键/取消补偿；取消后输出确定性状态摘要。 | P2 | 源码 + `test_fault_scenarios.py:179`（审批时取消）、`test_agent_loop.py:1257` |
| P07 | 部分实现 | `runtime/service.py:691-806`；`execution/service.py:1904-2005`；`verification.py:36-95`；`graph.py:1197-1258` | 能区分：正常完成、`max_iterations`、`token_budget`、`no_progress`、`empty_response`、`verification_failed`、`failed`、`waiting_approval`、`cancelled`（执行层）。验证为确定性检查：非空答案、计划完成、引用存在；**不验证**产物文件是否存在/内容是否正确，也不验证工具结果与用户目标一致。截断正文可能被判 `completed`（E09）。 | 验证器增加 artifact 存在/大小/格式检查与关键计算结果断言；截断状态禁止 `completed`；最终状态与 `stop_reason` 枚举化。 | P1 | 源码 + `test_runtime.py:767`（只覆盖 `_raw` 参数截断；未覆盖正文截断终态）、`test_verification.py`（本次运行见文末） |
| P08 | 部分实现 | `runtime/context.py:711-826`（确定性压缩）；`verification.py:36-95`（确定性验证）；`graph.py:512-516`（结构化适配）；`execution/service.py:1804-1875`（标题生成）、`:1727-1800`（记忆抽取） | 已把上下文压缩、预算裁剪、完成校验、结构化 artifact 解析做成确定性代码，避免为这些步骤额外请求模型；验证不调用模型。**仍存在的模型往返**：每个工具批次都重新请求模型（ReAct 固有）；无查询时 Skill 全量注入可能增加输入 token；标题/记忆抽取是完成后的额外模型调用（不在 Loop 内）。 | 对可确定的多步操作（如读文件→分析→写文件）评估受控工具链/工作流模板，减少往返；标题生成可延迟或复用；实测后再改，不要先增加框架。 | P2 | 源码 + `test_agent_loop.py:375-478`（压缩）、`test_agent_loop.py` 预算路径；无往返次数/质量对照实测 |

---

## 16.3 Tool Calling 与上下文优化（P14–P17）

| 编号 | 状态 | 源码证据（路径:行号/函数） | 实际实现、问题与建议 | 优先级 | 验证证据 |
|---|---|---|---|---|---|
| P14 | 部分实现 | `tool/builtin/__init__.py:60-74`；`graph.py:724-741`（版本钉住）、`:1142-1165`（发现工具）；`tool/service.py:583-635`；`runtime/service.py:305-310` 初始 `tool_specs`；`context/budget_manager.py:74-77` | 工具按 Agent 绑定 + 11 个基线工具暴露；`platform_search_tools` 支持运行时发现并加入下一轮；**没有**按任务/授权进一步裁剪已绑定工具，也没有测量“工具数量 vs 选择准确率”。Token 开销只在初始 `ContextBudgetManager.allocate` 以 `count_tokens(json.dumps(request.tools))` 汇总（`budget_manager.py:74`），后续每轮 `agent_node` 的 `ContextEngine.build` 未传 `tools`（`graph.py:414-420`），因此每轮上下文预算**不包含工具 schema token**。 | 给每轮预算传入实际工具 specs；记录工具描述 token/数量；对绑定工具做上限与按任务检索；用合成任务集测量选择准确率。 | P2 | 源码强证据；`test_agent_loop.py:991/1092`（暴露/发现），无 token 测量测试 |
| P15 | 已实现 | `openai_compatible.py:248`；`tool/service.py:780-800`；`graph.py:535-563`；`runtime/context.py:653-678` | JSON 解析失败/截断 → `_raw` → Schema 校验前拒绝；`Draft202012Validator` 校验类型/必填/枚举；未知工具/未绑定/重复 call id 拒绝；错误以 `error_code/retryable/hint` 返回模型，模型可下一轮修正。没有自动修复器，属于“有限反馈+安全拒绝”。 | 可选增加安全修复（仅类型转换/枚举纠错）并记录；保持截断参数永不执行。 | P2 | 源码 + `test_fault_scenarios.py:108`、`test_policy.py`（本次运行见文末） |
| P16 | 部分实现 | `graph.py:854-1048`（决策后 `asyncio.gather` 并行所有可执行调用）；`config.py:151 tool_max_parallel=8`；`tool/service.py:420-446`（call_id 重放）；`graph.py:1073-1135`（按调用顺序发结果） | 同一批次内**所有**已批准调用（包括写文件、HTTP POST）都并行执行，仅受全局信号量限制；结果消息按原调用顺序组装，避免乱序。没有按资源（同一路径/同一 MCP server/同一订单）串行化，也没有写冲突检测；并行写同一文件可能后写覆盖。重复副作用仅靠 `(execution_id, tool_call_id)` 重放保护。 | 按工具声明的并发类别（只读可并行、写操作按资源键串行）调度；写工具增加版本/锁/冲突错误；在 ToolDescriptor 中增加 `concurrency_key`/`read_only`。 | P1 | 源码 + `test_agent_loop.py:1493`（并行保持顺序）、`:1584`（取消子调用）；无并行写冲突测试 |
| P17 | 未实现 | `tool/service.py:420-446`（仅执行记录重放）；`graph.py:713-1050`（无结果缓存）；`runtime/context.py`（无缓存） | 没有通用只读结果缓存：跨 Run/跨会话不缓存；同一 Run 内只有“同一 `tool_call_id` 重放已记录结果”，且只在该次执行中生效。缓存键、权限一致性、版本失效策略均未实现。 | 若引入缓存：键必须含 `user/agent/workspace + tool + version + normalized args + resource version`，写操作/敏感结果默认不缓存；提供 TTL 与撤销失效；先实测命中率与权限风险。 | P2 | 源码强证据；无缓存测试 |

---

## 验证命令与结果

> 证据强度约定：**强**＝源码路径已核对且对应测试本次真实运行通过；**中**＝源码已核对但只有相近测试或静态推断；**弱**＝仅凭配置/文档/界面，未验证运行时行为。

在 `backend/` 下实际执行（2026-12-06，本机）：

```bash
uv run pytest -q tests/test_agent_loop.py tests/test_runtime.py tests/test_model_adapter.py \
  tests/test_tool_gateway.py tests/test_mcp.py tests/test_policy.py tests/test_fault_scenarios.py \
  tests/test_verification.py tests/test_executions.py tests/test_scheduler.py tests/test_skills.py \
  tests/test_skill_manager.py tests/test_tasks.py
# 结果：156 passed in 14.41s

uv run pytest -q tests/test_tools.py tests/test_builtin_tools.py tests/test_approvals.py \
  tests/test_context_integration.py tests/test_backup_restore.py tests/test_concurrency_data.py
# 结果：85 passed, 2 skipped in 6.65s
```

覆盖解读：

- **E/F/P 主路径**：`test_agent_loop.py` 覆盖工具描述符一次解析、迭代预算、token 预算、恢复增额、计划注入/持久化、压缩、工具超时、未绑定工具、重复调用/批内无进展、并行顺序、取消子调用、Web 引用、基线工具与工具发现；`test_runtime.py` 覆盖完成、工具执行、审批/恢复、拒绝、迭代失败、未绑定、脱敏、截断事件、空响应重试、引用注入；`test_model_adapter.py` 覆盖非 JSON/非 SSE/空流拒绝与 usage 解析。
- **F 工具/MCP/Skill**：`test_tool_gateway.py`、`test_tools.py`、`test_mcp.py`（stdio 同步幂等、执行、禁用、schema 变更版本化、同步失败保留旧工具、非管理员拒绝、secret ref、结果归一化、删除清理）、`test_skill_manager.py`、`test_skills.py`、`test_policy.py` 均已运行。
- **I 异常/恢复**：`test_fault_scenarios.py` 覆盖重复调用停止、无效参数不触达 handler、stale 执行标可恢复、审批时取消无副作用、上下文预算、工具结果重放不重复副作用、未授权 artifact 读取拒绝、失败调用重放不破坏唯一约束；`test_approvals.py`、`test_scheduler.py`、`test_backup_restore.py` 已运行。
- **未验证**：真实本地模型（权重/量化/KV cache/显存）、真实 429/5xx/流中断重试、OOM、同一路径并行写冲突、大工具结果落盘读取、截断正文终态。上述项在报告中按“未实现/部分实现/静态推断”标注，未声称通过。
- 测试使用 Mock/Fake Provider 与本地 SQLite；`test_model_adapter.py` 通过 monkeypatch 模拟 HTTP 响应，不代表真实线上 API 延迟/错误行为。

## 缺陷优先级汇总

- **P1**
  - E09/P07：`finish_reason=length` 的截断正文未进入终止状态，可能被标记 `completed`；交付物验证不检查文件存在/内容。
  - I01：模型 429/5xx/流中断无有限重试与退避；本地显存不足无识别/降级路径（本地阶段待验证）。
  - I07：重启只标记可恢复、不自动恢复；工具副作用已发生但执行记录未提交时可能重复副作用。
  - P16：同一批次写工具并行执行，无资源级串行/版本校验，存在覆盖与冲突副作用风险。
- **P2**
  - E02/E03/E04/E06/E07/E08/E10；F02/F04/F06/F07/F09/F10/F11/F12；I02/I03/I04/I05/I06/I08；P03/P04/P05/P06/P08；P14/P17。
- **P3**
  - E05 的既有实现维护、F01/F05、P01/P02 的保持性建议。

## 总体结论（本报告范围）

- **可控循环**：有真实 LangGraph 循环、轮次/token/超时/无进展/空响应/验证重试等终止条件，工具结果配对与预算停止测试较完整；但缺少独立工具调用总数/重试预算、截断状态闭环和资源级并发控制。
- **工具/Skill/MCP**：统一 Tool 执行闸门（授权、审批、Schema、超时、脱敏、执行记录、call id 重放）实现质量较高；Skill 仅作指导、MCP 仅导入 tools，符合“不把所有资源变 Tool”的方向；缺口在动态裁剪、连接健康、工具结果落盘、版本回滚与写冲突。
- **异常与恢复**：结构化工具错误、检查点、审批中断、取消与 stale 恢复已具备；缺口在暂时错误重试/退避、状态转换集中化、终态写入失败补偿、崩溃窗口的副作用幂等。
- **本地弱模型**：当前环境为线上 OpenAI 兼容 API；仓库无本地模型/tokenizer/GPU 配置，**无法确认**本地弱模型的工具选择、Thinking、显存与并发表现在本阶段的结果；需后续用真实本地后端按 P22–P27 实测，不能以本次静态审查替代。
