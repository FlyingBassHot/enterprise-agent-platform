# Agent Loop Specification v1

状态：Draft（架构 Review 用）
适用范围：`app/modules/runtime`、`app/modules/execution`、`app/core/plan.py`
原则：本文档描述**基座行为契约**；任何领域包不得改变这里的语义，只能通过扩展接口提供能力。

---

## 1. 范围与非目标

本文定义一次 Agent Execution 的：

- 执行状态机与循环相位
- 决策输入与输出协议
- 终止判定与预算语义
- 观察（工具结果）与错误契约
- 计划、上下文、事件的契约
- 可测试的不变量与故障分支

**非目标**：领域工具、领域 Prompt、知识内容、环境实现细节、UI 协议。

---

## 2. 关键设计决策：状态分层

三层必须分开，否则状态数量会爆炸，且无法分别演进：

| 层 | 载体 | 变化频率 | 谁写 |
|---|---|---|---|
| **L-A 执行状态** | `agent_executions.status`（持久化） | 秒级~分钟级 | 只有 `ExecutionService` |
| **L-B 循环相位** | 事件（`message_delta` / `tool_call_started` / ...） | 每轮多次 | runtime 发出，不落状态字段 |
| **L-C 计划状态** | `AgentState.plan` → `output_payload.plan` | 模型主动更新 | 仅 `platform_update_plan` 输出 |

**决策**：不把 `OBSERVING / THINKING / EXECUTING / VERIFYING` 加进数据库 status。
理由是它们属于循环相位，用事件表达即可；写进 status 会产生无意义的迁移与并发写竞争。
`VERIFYING` 在 S4 落地时先以事件 `verification_*` 表达，验证失败不改变 status。

---

## 3. L-A 执行状态机

取值：`pending` `running` `waiting_approval` `completed` `incomplete` `failed` `cancelled`

| 从 | 到 | 触发 | 代码位置 |
|---|---|---|---|
| — | `pending` | 创建执行 | `ExecutionService.create` |
| `pending` | `running` | 调度开始 | `_execute` |
| `running` | `waiting_approval` | 命中审批策略，`interrupt` | `_apply_result_locked` |
| `waiting_approval` | `running` | 审批完成 + resume | `resume` → `_schedule` |
| `running` | `completed` | 自然终止且有终稿 | `_apply_result_locked` |
| `running` | `incomplete` | 预算耗尽且有部分文本 | 同上 |
| `running` | `failed` | 模型/工具/运行时错误 | 同上 / `_ensure_failed` |
| 非终态 | `cancelled` | 用户取消 | `cancel` |
| `incomplete` | `running` | `resume` + `extra_iterations` | `resume` |
| `failed` | `running` | `resume`（重试 / 崩溃恢复） | `resume` |

终态集合：`completed` `incomplete` `failed` `cancelled`（`core/enums.py: TERMINAL_EXECUTION_STATUSES`）。

**不变量 I1（已实现）**：`RuntimeService` 只返回 `RuntimeResult`，永不写数据库 status；
模型输出永远不能把执行置为 `completed`。

---

## 4. 循环相位

一次 `agent_node` 调用 = 一个决策相位；一次 `tools_node` 调用 = 一个行动相位。

```
START → agent(decide) ──有 tool_calls──→ tools(act) → agent …
                    └──无 tool_calls──→ END
```

| 相位 | 内容 | 当前实现 |
|---|---|---|
| Observe | 加载历史 + 知识检索 + 计划注入 + 上下文压缩 | `build_initial_messages`、`compact_messages`、`render_plan_section` |
| Decide | 一次流式模型调用，可能返回文本与多个 tool_calls | `agent_node` |
| Act | 审批逐条解析（interrupt 一次只能挂起一个）→ 其余调用**并发执行** → 按调用顺序回填观察 | `tools_node` + `SessionToolGateway` |
| Verify | 确定性终检：空答案 / 计划未完成 / 缺少引用 | 已实现（`TaskVerifier`），仅 Level 1–2 |

已知限制（明确记录，避免误以为已具备）：

- 同一轮的多个 tool_call 并发执行；结果与事件仍按调用顺序处理，保证确定性。审批在并发之前逐条解析。
- 循环检测按**工具+参数签名**计执行次数（不依赖结果是否相同）：签名第 3 次执行被拒，触发 `no_progress`；同一批内与跨轮均生效。
- Level 3（目标级）验证仍由人工承担；Verifier 只做机器可判定项。

---

## 5. 决策协议

模型输出只使用 provider 原生的两种信号：

1. 文本（`message_delta` 累积）
2. `tool_calls[]`（id / name / arguments）

不引入自定义 JSON "action 协议"。理由：多一层解析就多一种失败模式，且主流 provider 的工具调用通道已经稳定；
需要结构化输出时由 Prompt + Verifier 约束，不改协议。

若模型给出未绑定工具或非法参数：

- 未绑定/停用 → tool 消息 `error_code=tool_unavailable`，`retryable=false`
- Schema 非法 → `ToolService` 校验失败 → `error_code=tool_failed`，带 `hint`
- 两种情况都**不**中断循环，模型有机会自纠。

**L0 平台上下文**：每次模型调用在转录末尾追加一个 system 块，包含本地时间/日期/星期/时区、用户身份与角色、执行 ID、Agent 名称与版本。该块只用于本次调用，不写入 checkpoint；计划提醒仍按原位更新，因此持久化前缀保持稳定。时间类事实不再要求模型调用工具。

**Provider 响应守卫**：非 JSON 的 chat 响应、非 `text/event-stream` 的流式响应、完全没有 `data:` 事件或不含 choices 的流，一律以 `ModelError` 失败，禁止把错误中间层解释为“空答案成功”。

**L1 基线工具**：每次执行的有效工具集 = `BASELINE_TOOL_NAMES` ∪ `discovered_tool_names`。基线为 `update_plan` / `read_artifact` / `http_request` / `web_search` / `web_fetch` / `calculator` / `run_code`，所有 Agent 默认可用，不需要逐条绑定；旧快照中的 `tool_names` 仅作为兼容预加载，不再构成授权边界。基线 descriptor 不参与 `snapshot.tool_versions` 的版本过滤（版本随平台代码）。基线调用同样经过权限、审批、超时与审计。

基线不提供 per-Agent 开关：它是平台标准库，而不是可选插件。工具管理页只展示扩展工具（MCP、HTTP、领域插件）；Agent 编辑器不提供基线勾选。

**网页读取**：`platform_web_fetch` 读取公开网页并抽取标题、正文、链接；仅允许公网地址，重定向逐跳重新校验，限制响应大小与正文字符数。`platform_web_search` 依赖 `APP_SEARCH_URL` 指向的 SearXNG 兼容 JSON 服务。

**网页引用**：成功的 `platform_web_search` / `platform_web_fetch` 输出会规范化成 `web_citations`，按 URL 去重、最多 20 条，随 `web_citations_updated` 事件和最终 `output_payload` 返回；前端分组展示可点击来源。知识引用保持不变。

**扫描 PDF OCR**：文本提取为空时，使用 `pdftoppm` + `tesseract` 对前 N 页 OCR（`APP_OCR_*` 配置）。默认语言 `eng`；中文扫描件需安装 `chi_sim` 语言包并设置 `APP_OCR_LANGUAGES=chi_sim+eng`。

**Canvas / 代码实时运行**：聊天右侧 Canvas 通过鉴权的 `/api/v1/sandbox/run` 调用同一 Docker 沙箱，支持 Python/JavaScript 编辑运行和 HTML sandboxed iframe 预览；不引入宿主机执行路径。

**浏览器自动化**：`platform_browser` 使用 headless Chromium + chromedriver，支持导航、点击、输入、等待、按键；每次调用独立临时 profile、无下载、仅 http(s)，高风险动作走审批。Docker 部署需额外安装 Chromium/chromedriver。

**代码沙箱**：`platform_run_code` 只通过 Docker 执行一次性容器（无网络、只读根、非 root、cap-drop ALL、no-new-privileges、pids/memory/cpu/timeout 限制）；代码不落宿主机执行。Docker 或镜像不可用时显式失败。代码执行风险为 high，按平台审批策略可能需要人工审批。

**Deep Research 模板**：启动与离线 seed 会幂等创建并发布 “Deep Research” 工作流；同名工作流（包括草稿）不会被覆盖或自动发布。

**Deep Research v2**：工作流节点支持多轮研究（默认 2 轮）：首轮搜索/读取后，用已获取来源做缺口分析并生成补充查询；按跨查询命中、抓取成功、域名多样性和内容丰富度做确定性来源排序；最终报告检查 `[n]` 引用，零有效引用时重试一次，并在 `citation_check` 中返回覆盖/越界结果。

**工具发现（`platform_search_tools`）**：这是控制面工具，不是业务工具。候选范围是平台所有启用扩展工具，按用户权限过滤；基线工具不参与检索，也不再要求 Agent 逐个绑定。检索在进程内用轻量词法打分（名称/描述，中英文 token），返回 top-k 精简结果；命中的工具写入本次执行的 `discovered_tool_names`，下一轮模型调用才注入完整 schema。整个过程不额外调用 LLM，也不遍历全量工具目录。

**记忆评测**：`backend/scripts/memory_eval.py` 在临时 SQLite 上评测抽取 precision/recall/F1、指纹去重、检索 recall/precision、画像主题覆盖、跨用户隔离和上下文字符/Token 成本；不触碰生产库。

**长期记忆 v2**：每次执行开始时读取两类记忆并注入 L0：① `user_memories` 中自动抽取的稳定事实/偏好/目标（按用户隔离、指纹去重）；② 最近的会话记忆（标题、首条用户消息、最近助手回答），按当前问题轻量排序。用户询问“我的画像/我是谁/关于我”等时扩大召回并附带常见主题。抽取在每轮完成后异步进行，不阻塞执行；无用户 CRUD，也不提供记忆管理接口。

---

## 6. 终止判定（顺序固定）

`_result_from_state` 的判定顺序不可交换：

1. 存在 `__interrupt__` → `waiting_approval`
2. `state.error` → `failed`
3. `stop_reason == no_progress` 且无 `final_output` → `failed`（`no_progress`）
4. `stop_reason ∈ {max_iterations, verification_failed, no_progress, token_budget}` 且有文本 → **`incomplete`**
5. `final_output is None` → `failed`（"finished without producing an answer"）
6. 否则 → `completed`

**不变量 I2（补充）**：验证未通过且重试耗尽时，答案保留、执行判 `incomplete`；
Verifier 永远不能把执行直接判为 `completed` 或 `failed`。

**不变量 I2**：撞预算时若有可用文本，绝不判 `failed`；若无文本，绝不判 `completed`。

---

## 7. 预算与降级

| 预算 | 默认 | 作用域 | 可否续 | 现有缺陷 |
|---|---|---|---|---|
| `max_iterations` | Agent 12 / seed 8 | 状态内，resume 可加 | 是（`extra_iterations`，总上限 200） | 计数单位是"轮次"，非 token |
| `timeout_seconds` | 600 | 单次 `ainvoke` | 是 | **resume 时墙钟重置**，跨恢复无总时限 |
| `context_char_budget` | 60000 字符 | 单轮投影 | — | 字符代理，非真实 token |
| `token_budget` | 平台 200k（可关） | 单次执行累计 `usage.total_tokens` | 是（`extra_tokens`） | provider 不返回 usage 时不生效 |
| `recursion_limit` | `max(25, 4×iterations+10)` | LangGraph | 随 iterations 抬高 | 与 iterations 强耦合 |

**不变量 I3**：预算耗尽必须保留 `usage`、`steps`、`plan` 与部分答案，且事件为 `execution_incomplete`。

**无进展检测（已实现）**：同一工具 + 同一参数 + 相同结果的调用允许执行两次；
第三次相同调用不再执行，回 `repeated_call`（不可重试），并发 `no_progress_detected`，
执行以 `stop_reason=no_progress` 收尾。用于挡住"重试同一个错误"和"完成后继续空转"。

**Token 资源兜底（已实现）**：`APP_EXECUTION_TOKEN_BUDGET`（默认 200000，0 关闭）是最后一次模型调用之后的硬护栏；
Agent 配置只能降低不能提高。达到上限时不再发起新的模型调用、不执行本轮的 tool_calls，
有文本则 `incomplete`（`stop_reason=token_budget`），无文本则 `failed`。可用
`POST /executions/{id}/resume {extra_tokens}` 追加额度；有效额度随执行写回 `output_payload.token_budget`。

**工具幂等重放（已实现）**：`tool_executions` 记录 `(execution_id, tool_call_id)` 唯一键；
重放同一调用（同工具、同脱敏参数）直接返回已记录的成功结果，`replayed=true`，不再触发副作用。

下一版：

- 主预算改为累计 `usage.total_tokens`，轮次降为硬保险；
- 每轮把"剩余预算"注入上下文（与 plan 同一通道），让模型主动收尾；
- 跨 resume 累计墙钟。

---

## 7.1 环境契约

Environment 回答"这次运行在什么环境里工作"，Tool 回答"能做什么"。

| 层 | 内容 |
|---|---|
| `EnvironmentGateway` | `open(execution_id, user) -> EnvironmentDescriptor`、`close(environment_id)` |
| `EnvironmentDescriptor` | `kind`、`environment_id`、`label`、`resources[]`（id/name/kind/content_type/size/access）、`constraints` |
| v1 实现 | `ArtifactWorkspace`：环境 = 该执行所在会话的附件 + 显式附带的 `artifact_ids` |
| 访问边界 | 只读；每个资源受 `APP_ENVIRONMENT_MAX_RESOURCE_BYTES`（默认 10 MB）限制；读取仍经过 artifact ACL |
| 生命周期 | 首次模型调用前 `open`，描述符写入 system prompt（静态，不逐轮重建），发出 `environment_opened`；终态收尾时 `close`；`waiting_approval` 时保持打开，由 resume 负责收尾 |

明确不做：文件系统与代码执行环境。没有隔离就提供写/执行能力，是把 medium 风险工具伪装成环境抽象。

**不变量 I9**：模型第一次调用前，环境资源已完整声明；运行中资源集合不变化。
**不变量 I10**：工作区读取只接受本环境声明的资源；范围外的 artifact 即使属于该用户也拒绝。

## 7.2 策略契约

所有"能不能做、要不要人批"的判断收敛到 `app/core/policy.py` 的纯函数，运行期与服务层共用同一结论：

| 函数 | 输入 | 输出 |
|---|---|---|
| `decide_tool_access` | enabled、permission_scope、用户是否具备、是否有 grant | allow / deny（`tool_disabled` / `permission_denied`） |
| `decide_tool_approval` | descriptor、平台风险下限、Agent 配置的风险级别 | allow / require_approval（`approval_required_tool` / `approval_required_risk` / `approval_required_agent_policy`） |
| `decide_tool_call` | 上述 + 是否绑定 + 是否在描述符表内 | 组合结论（`tool_unavailable` / `tool_not_bound` / …） |
| `PermissionService.decide_resource_access` | 资源类型/ID、动作、owner | allow / deny（`permission_denied`） |

调用点：`ToolService.describe/_run/test_tool`、runtime `tools_node`、workflow `tool`/`agent` 节点、资源授权。审批事件与拒绝事件都携带 `policy{effect, code, reason}`，"为什么被拒/为什么要批"不再靠推断。

边界：maker-checker（谁能批别人的请求）属于审批域的复核规则，不在执行策略内，仍由审批服务负责。

**不变量 I11**：Agent 配置只能增加审批要求，不能降低平台风险下限。
**不变量 I12**：策略拒绝不执行工具、不产生副作用，并以结构化 `error_code` 回给模型。
**不变量 I16**：写入 transcript 的 `tool_call_id` 必须唯一（空/重复在摄取时改写）；裁决按调用索引存储，任何 id 都不能覆盖其它调用的裁决。
**不变量 I13**：同一工具 + 同参数（签名）只允许执行两次；第三次不执行，以 `no_progress` 收尾。门禁在执行前按签名计数，因此比"结果也相同"更严格；被拒绝/策略拒绝的调用不消耗该预算。同一批与跨轮均生效。
**不变量 I14**：同一 `(execution_id, tool_call_id)` 只产生一条执行记录；重放返回记录的结果（成功或失败），不重复副作用；主动重试必须使用新的 call id。
**不变量 I15**：达到 token 上限后不再发起模型调用；Agent 配置只能收紧平台上限，不能放宽。
**不变量 I17**：同一批 tool_call 并发执行（`tool_max_parallel` 为进程/事件循环级共享上限，而非每批）；tool 消息、`tool_call_completed`、计划更新严格按调用顺序处理；审批在任何执行之前逐条解析；任一子调用异常不会遗弃仍在运行的兄弟调用。
**不变量 I18**：计划提醒在转录中唯一，且位置固定；计划不变时投影前缀逐字节稳定。
**不变量 I20**：L0 平台上下文每次模型调用实时注入且不进入 checkpoint；provider 的非 JSON/非 SSE/空流响应必须显式失败，不得记为成功。
**不变量 I21**：基线工具自动进入每次执行的有效工具集，无需 Agent 绑定；其 descriptor 不受快照版本过滤，但仍执行权限、审批、超时与审计策略。基线没有 per-Agent 开关，工具管理面不展示基线。
**不变量 I22**：工具发现面向所有启用扩展工具，但必须按用户权限过滤；发现结果不直接执行，完整 schema 仅在下一轮注入，且仍受权限、审批、超时与审计约束。
**不变量 I23**：长期记忆按用户隔离，自动抽取并按指纹去重；记忆注入只作为上下文素材，不得覆盖系统规则，也不暴露用户管理接口。

## 8. 观察与错误契约

所有 tool 消息的 `content` 是 JSON：

成功：

```json
{"status":"success","ok":true,"output":{...},"error":null}
```

失败：

```json
{"status":"timeout","ok":false,"error_code":"tool_timeout","retryable":true,
 "hint":"…下一步建议…","error":"upstream slow","output":null,"tool":"echo"}
```

`error_code` 取值固定：`tool_timeout` `permission_denied` `tool_unavailable`
`tool_not_bound` `invalid_call` `approval_rejected` `tool_cancelled` `tool_failed`
（映射见 `runtime/context.py: ERROR_GUIDANCE`）。

`tool_call_id` 由 provider 提供，不可信：空 id 或同轮重复 id 会在写入 assistant 消息前被改写为唯一 id（`call_{step}_{index}`），保证 transcript 可配对；阶段一的 `invalid_call` 校验保留为防御，正常情况下不再触发。

**不变量 I4**：每个 `tool_call` 必有配对的 tool 消息，包括被拒绝、未绑定、超时、异常分支。

**不变量 I5**：工具输出是**不可信数据**。其中的指令不得改变系统规则、权限或工具调用策略。

---

## 9. 计划契约

```json
{"plan":[{"id":"1","title":"读取附件","status":"in_progress"}]}
```

- 计划**持久化在 Task 上**（`task_steps` 表），不是 execution 的私有状态；同一 Task 的新执行可以直接续跑。
- 仅 `platform_update_plan` 的返回值能更新计划；runtime 再次 `normalize_plan`（≤20 项，状态枚举固定），经 `TaskGateway` 落库后再注入。
- 计划提醒作为一条 system 消息保存在**执行转录**中，位置固定、内容原地更新；计划未变时字节前缀不变（利于 prompt cache），计划变化时才从该位置失效。它不写入数据库会话历史。
- resume 前从 Task 重新加载计划：其它执行可能已推进步骤，沿用 checkpoint 里的旧计划会在下次 `apply_plan` 时删掉新步骤。
- 步骤字段：稳定 `step_key`、`position`、`title`、`status`、`result`、`verified`。模型删掉的步骤从 Task 移除；`result/verified` 保留给 Verifier 写入。
- 计划是建议，不是权限：不能绕过审批，不能扩大工具集。
- 计划 ≠ Workflow：计划模型生成可动态调整；Workflow 是发布时固定的确定性流程。

---

## 9.1 完成校验契约

模型不再拥有"宣布完成"的权力，只有 Verifier 能确认完成。

| 阶段 | 行为 |
|---|---|
| 触发 | `agent` 节点返回纯文本（无 tool_calls）后进入 `verify` 节点 |
| 检查（Level 1–2，确定性） | `empty_answer`、`plan_incomplete`、`missing_citations`（可选） |
| 通过 | 执行收尾 `completed`；已 `done` 的步骤写 `verified=true` |
| 不通过且还有重试 | 注入 `[系统校验]` 反馈消息（含 issue 列表）回 `agent` 重做；最多 `execution.verification.max_retries` 次（0–2，默认 1） |
| 不通过且重试耗尽 | 保留答案，执行判 `incomplete`，`stop_reason=verification_failed`，issues 写入 `output_payload.verification` |
| 预算停止 | `max_iterations` / `token_budget` 停止的运行**不进入校验**：被截断的答案不是完成声明，也不消耗校验重试 |
| 关闭 | `execution.verification.enabled=false` 时校验状态为 `skipped` |

Verifier 通过 `VerifierGateway` 注入，runtime 不 import 领域模块；实现位于
`app/modules/execution/verification.py`。校验失败不会删除步骤的 `result`，也不会伪造 `verified`。

**不变量 I8**：Verifier 输入只来自本执行的计划、答案与引用；同一输入必须得到同一结论。

## 10. 上下文契约

投影层级（只影响本轮发给模型的内容）：

| 层 | 内容 | 策略 |
|---|---|---|
| L0 | system prompt、安全规则、Skill 注入 | 永不改写 |
| L1 | 用户目标与输入 | 永不改写 |
| L2 | 计划 | 转录内唯一、原地更新（计划变化时才改变） |
| L3 | 最近 N 条消息 | 原样（`context_keep_recent_messages`） |
| L4 | 较早工具输出 | 确定性摘要：status/error_code/output 键名/digest/原长度 |
| L5 | 较早 assistant 文本 | 仅在前一步仍超预算时截断 |

**不变量 I6**：压缩只作用于投影；`AgentState.messages` 与数据库消息永不改写。

原始工具输出可通过 `tool_executions.result` 与事件流回溯——压缩不等于删除历史。

---

## 11. 事件契约

| 事件 | 时机 | 必要 payload | 终止 |
|---|---|---|---|
| `execution_started` | 开始 | agent_id, agent_version, input | 否 |
| `knowledge_retrieved` | 检索完成 | query, count, citations | 否 |
| `message_delta` | 流式文本 | content | 否 |
| `message_completed` | 一轮模型返回 | content, tool_calls, finish_reason | 否 |
| `plan_updated` | 计划变更 | plan | 否 |
| `context_compacted` | 压缩生效 | chars_saved, budget_chars | 否 |
| `environment_opened` | 环境就绪 | kind, environment_id, resources, constraints | 否 |
| `budget_exhausted` | 触碰资源护栏 | kind, used, limit | 否（随终态事件结束） |
| `verification_started` | 进入终检 | attempt, plan_steps, citations, answer_chars | 否 |
| `verification_completed` | 终检结束 | status, attempt, next_action, issues | 否 |
| `tool_call_started` | 执行前（并发批次先全部发出，按调用顺序） | tool_call_id, tool_name, arguments(脱敏) | 否 |
| `tool_call_completed` | 执行后（按调用顺序，含被拒绝的调用） | tool_call_id, status, ok, duration_ms, error, error_code | 否 |
| `approval_required` | 需审批 | approval_id, tool_call_id, risk_level, policy | 否（挂起） |
| `approval_resolved` | 审批完成 | approval_id, tool_call_id, approved | 否 |
| `execution_completed` | 完成 | output, usage | 是 |
| `execution_incomplete` | 预算耗尽 | output, usage, stop_reason | 是 |
| `execution_failed` | 失败 | error, agent_id, agent_version | 是 |
| `execution_cancelled` | 取消 | reason, by | 是 |

**不变量 I7**：事件是追加式的，`seq` 单调；终止事件之后不再有该执行的事件。

---

## 12. 与 LangGraph 的边界

当前 LangGraph 是**唯一**执行引擎，因此它是图的执行者，但不是状态权威：

- 权威 A（业务状态）：`agent_executions` + 事件表，由 `ExecutionService` 独占写入。
- 权威 B（循环状态）：LangGraph checkpoint（`thread_id = execution_id`），只服务暂停/续跑。
- 两者通过 `RuntimeResult` + `ExecutionService` 单向衔接，不存在双写同一字段。

**约束**：如果将来引入第二个执行引擎（自研 Direct Loop），必须先在此文档补充
"两个权威的映射表"，并保证 `execution_id → thread_id` 一一对应；在此之前不并行维护两套 loop。

---

## 12.1 关闭语义

进程关闭时：取消所有在途执行任务 → 等待其清理（终态落库、事件写完）→ 关闭 checkpointer。
顺序不可交换：先关 checkpointer 会让仍在写事务的 worker 留下锁，下一次启动的 `sync_native` 会阻塞。

**不变量 I19**：关闭完成后不存在仍在运行的执行任务；在途执行以 `cancelled` 落库。等待有上限（默认 5s），吞掉取消的 handler 会被记录为错误而不是阻塞退出；关闭开始后新的调度请求被拒绝。

## 13. 故障分支矩阵（Benchmark，已由 `tests/test_fault_scenarios.py` 覆盖）

| 场景 | 当前行为 | 缺口 |
|---|---|---|
| 工具连续失败 3 次 | 前两次记录结构化错误；第三次相同调用被拒（`repeated_call`）→ `no_progress` 收尾 | 无跨工具聚类的失败分析 |
| 模型返回非法参数 | schema 校验失败 → `tool_failed`，handler 不执行 | 无参数修复建议（可由工具提供 examples） |
| 执行中进程重启 | stale → `failed(recoverable)`；resume 从 checkpoint 续；同一 `tool_call_id` 重放不重复副作用 | 崩溃窗口的端到端演练仍缺 |
| 用户中途改目标 | 取消 + 同一 Task 上新执行继续（对话与计划保留） | 无运行中 steering |
| 工具成功但结果丢失 | 重放同一 `tool_call_id` 返回已记录结果（`replayed=true`） | 记录写入前崩溃仍可能重复副作用（窗口已缩小） |
| 上下文达上限 | 旧工具输出摘要化、旧 assistant 文本截断；提示长度有界 | 压缩后仍可能超窗，无硬失败保护 |
| 访问未授权资源 | 策略判定 `deny`（`permission_denied`），不可重试、无副作用 | 原因已进事件，尚无独立策略审计流 |
| 模型提前宣称完成 | 终检失败 → 回退一次 → 仍失败则 `incomplete` | Level 3 目标级判断仍靠人工 |
| 任务已完成但模型继续调用工具 | 相同调用第三次被拒 → `no_progress` | 无"完成即停机"优化（可接受） |

---

## 14. 待架构 Review 拍板

1. **主预算**：切到 token 预算（需要每轮 `usage` 反馈 + 剩余预算注入），还是保留轮次为主？
2. ~~**Verifier 语义**~~（已定）：Level 1–2 失败回退一次，重试耗尽判 `incomplete` 交人工。
3. **Environment 范围**：v1 只认 artifact workspace（现有能力），还是同时定义 FileSystemEnvironment / CodeExecutionEnvironment 的接口（无沙箱时只能定义不能实现）？

---

## 15. 变更记录

| 日期 | 变更 |
|---|---|
| 2026-11-16 | v1 Draft：状态机、相位、终止顺序、预算、观察契约、事件、不变量、故障矩阵 |
| 2026-11-16 | 计划改为 Task 级持久化（`agent_tasks` / `task_steps`），新增 `TaskGateway` 契约 |
| 2026-11-16 | 新增 `verify` 相位与 `VerifierGateway`：确定性终检、回退一次、耗尽判 `incomplete` |
| 2026-11-16 | 新增 `EnvironmentGateway` 与 `ArtifactWorkspace`：环境声明、只读范围、生命周期事件 |
| 2026-11-16 | 策略收敛到 `app/core/policy.py`：工具访问/审批/资源授权共用 `PolicyDecision`，事件携带原因 |
| 2026-11-16 | 新增无进展检测与工具幂等重放；取消/崩溃路径先回滚事务再写终态，消除 SQLite 写锁等待 |
| 2026-11-17 | 新增 token 资源兜底（平台上限 + Agent 只能降低）、`budget_exhausted` 事件与 `extra_tokens` 续跑 |
| 2026-11-17 | 安全加固：重复 `tool_call_id` 拒绝、workflow agent 节点强制工具绑定、审计领域工具纳入 workspace 范围 |
| 2026-11-17 | 逻辑修复（Loop Review）：失败结果按 call id 重放、批内逐次判定 no-progress、预算停止跳过校验并保留更早文本、resume 刷新 Task 计划 |
| 2026-12-02 | 并行工具执行（按调用顺序处理结果、并发上限）；计划提醒改为转录内原地更新，稳定 prompt cache 前缀 |
| 2026-12-02 | 并发审查修复：拒绝结果按调用顺序回填、签名门禁计入入口 streak、拒绝不消耗重复预算、gather 等待全部兄弟调用、计划提醒使用显式标记 |
| 2026-12-02 | 关闭顺序修复：先取消并等待在途执行再关闭 checkpointer，消除下一次启动的写锁阻塞（不变量 I19） |
| 2026-12-02 | 二次并发审查修复：tool_call_id 摄取时去重、签名计数门禁、审批前镜像重复检查、策略枚举 JSON 化、关闭等待有上限、并发信号量全局共享 |
| 2026-12-02 | L0 平台上下文实时注入；provider 非 JSON/非 SSE/空流改为显式失败（不变量 I20） |
| 2026-12-02 | L1 基线工具集（plan/read_artifact/http/web_search/calculator）自动注入；新增 calculator 与可配置 SearXNG web_search（不变量 I21） |
| 2026-12-03 | 工具管理面只展示扩展工具；Agent 编辑器隐藏并清理基线选择；明确不做 per-Agent 基线开关 |
| 2026-12-03 | 新增 `platform_search_tools` 控制面工具：授权范围内本地检索、延迟注入 schema（不变量 I22） |
| 2026-12-03 | L1 文档解析扩展至 PDF/DOC/DOCX/XLS/XLSX/PPT/PPTX/ODT/ODS/ODP/RTF/TXT/MD/CSV；首轮完成后自动生成对话摘要标题 |
| 2026-12-03 | 扩展工具改为全局发现，不再要求 per-Agent 绑定；Agent 编辑器移除工具选择 |
| 2026-12-03 | 长期记忆 v1：用户会话记忆按相关性注入 L0，画像请求扩大召回；无用户 CRUD |
| 2026-12-03 | 长期记忆 v2：异步抽取事实/偏好/目标存入 `user_memories`，指纹去重，与情景记忆一起注入 L0（不变量 I23） |
| 2026-12-03 | 新增 L1 网页读取 `platform_web_fetch`；扫描 PDF OCR 回退（pdftoppm + tesseract）；后台任务关闭等待有界 |
| 2026-12-03 | 网页引用聚合与前端可点击引用；新增 `deep_research` 工作流节点（规划→搜索→读取→带引用报告） |
| 2026-12-04 | Deep Research v2（多轮补搜、质量排序、引用校验）；新增 Docker 代码沙箱 `platform_run_code` |
| 2026-12-04 | 聊天 Canvas 代码运行/HTML 预览；新增 `platform_browser` 浏览器自动化（Chromium + chromedriver） |
| 2026-12-04 | 记忆质量离线评测 harness；Deep Research 工作流模板幂等 seed（启动 + 脚本） |
