# Agent Harness 阶段化改造计划书

> 版本：2026-12-07  
> 关联文档：[Runtime 商业化加固方案](./runtime-hardening-plan.md)  
> 目标：参考 Pi / OpenCode 的执行器语义，把 BaseAgent 从“单轮 completion + 若干补丁”推进为**分阶段、可预算、可恢复、可验证**的 Agent Harness。  
> 原则：保留现有平台能力（Agent 快照、工具注册、权限、审批、知识库、工作流、SSE、Artifact），只重构执行逻辑与配置边界，不推倒数据模型。

---

## 1. 当前基线

已具备：

- Agent / AgentVersion 快照固定 Prompt、Tool、Skill、Workflow 版本
- 统一 Context Engine、确定性压缩、LLM 摘要 compaction、checkpoint
- `finish_reason=length` 有界续接（OpenCode 语义，最多 2 次）
- reason 耗尽、provider 5xx/429/timeout、context overflow 的有限恢复
- `platform_update_plan` 计划工具；Verifier 节点与 `verification_*` 事件
- 基线工具、文件工作区、Artifact、审批、SSE 断线重连
- 612 个后端测试通过

关键缺口：

| 缺口 | 当前表现 |
|---|---|
| Plan / Build / Verify 隔离 | 只有一个执行循环；plan 工具只是建议，不限制写入 |
| Thinking budget | `reasoning_effort` 字符串；没有阶段化预算和统一档位 |
| Tool result budget | 单次结果有截断，但没有全局/阶段预算与落盘策略 |
| Read-before-write | Prompt 要求读文件，但 runtime 不强制 |
| Provider 方言 | OpenAI 兼容 adapter 固定读取 `reasoning_content`；thinking 字段不统一 |

---

## 2. 目标架构

```mermaid
flowchart TD
    U[User] --> API[API / Snapshot]
    API --> STRAT[Execution Strategy]
    STRAT --> PHASE[Phase Controller]
    PHASE --> PLAN[Plan: read-only tools]
    PHASE --> BUILD[Build: all authorized tools]
    PHASE --> VERIFY[Verify: verifier + read-only checks]
    PLAN --> LOOP[Agent Loop]
    BUILD --> LOOP
    VERIFY --> LOOP
    LOOP --> POL[Tool Policy + Approval]
    LOOP --> CTX[Context / Compaction]
    LOOP --> MODEL[Model Gateway]
    MODEL --> REC[Recovery Policy]
    REC --> CTX
    LOOP --> EVT[Execution Events]
```

核心原则：

1. **阶段是状态，不是提示词**：phase 进入 LangGraph state，可持久化、可恢复、可观测。
2. **阶段决定工具面**：Plan 阶段只暴露只读工具；写入工具必须在 Build 阶段才出现。
3. **提示词只负责意图，代码负责边界**：即使模型伪造写入工具调用，tools node 也必须拒绝。
4. **配置向后兼容**：旧 Agent 快照没有 strategy 时按 `direct` 执行，行为不变。
5. **每阶段都有上限和事件**：不出现无限规划、无限构建。

---

## 3. 分阶段计划

### Phase A：Plan / Build / Verify 状态机

**目标：** 把复杂任务拆成三个阶段；Plan 阶段只读，Build 阶段执行，Verify 阶段复用现有 verifier。

工作：

- Agent 配置增加：
  ```text
  execution.strategy = direct | plan_build
  execution.plan_max_steps = 3
  ```
- `AgentSnapshot` 固定 `strategy` 与 `plan_max_steps`。
- Runtime state 增加：
  ```text
  strategy, phase, phase_start_steps, plan_max_steps
  ```
- 初始阶段：
  - `direct` → `build`
  - `plan_build` → `plan`
- Plan 阶段：
  - 系统指令：只读调研，产出步骤、成功标准、目标文件；调用 `platform_update_plan`
  - 工具过滤：只暴露 `platform_update_plan`、`platform_read_artifact`、`platform_parse_artifact`、`platform_list_files`、`platform_read_file`、`platform_web_search`、`platform_web_fetch`、`platform_calculator`、`platform_search_tools`、`platform_capabilities`、`platform_current_time`
  - tools node 二次校验：伪造的写入/执行/浏览器/HTTP 调用返回 `phase_blocked`
  - 达到 `plan_max_steps` 或 Plan 阶段产生最终文本 → 进入 Build
- Build 阶段：
  - 注入 handoff 指令：按计划执行，大文件分块写入，完成后再创建 Artifact
  - 恢复正常工具面
- Verify 阶段：
  - 复用现有 `verify_node` 与 `verification_*` 事件
- 新事件：
  ```text
  execution_phase_changed {from, to, reason, step}
  ```
- Runtime result 增加 `strategy` / `phase`。

**验收：**

- `strategy=direct` 的现有测试全绿，无行为变化。
- `strategy=plan_build` 第一次模型调用看不到写入工具。
- 模型在 Plan 阶段伪造 `platform_write_file` 不会执行。
- Plan → Build 有且只有一次 handoff 事件。
- Build 完成后仍走现有 verifier。
- 旧快照反序列化得到 `direct`。

---

### Phase B：Thinking Budget 类型化

**目标：** 把 reasoning 从散装 `extra` 升级为显式预算，并允许按阶段设置。

工作：

- `AgentModelBinding` 增加：
  ```text
  thinking_level = auto | off | low | medium | high
  thinking_budget_tokens = int | null
  ```
- 模型能力增加 `thinking_levels` / `default_thinking_level`。
- Runtime 解析优先级：
  ```text
  phase override > agent thinking_level > model extra.reasoning_effort > provider default
  ```
- 阶段默认：
  ```text
  plan → low
  build → medium
  verify → low
  ```
- 请求档位不在模型能力内时，降级到最近的可用档位并发 `model_capability_downgraded`。
- Provider 支持 budget 时传 budget；不支持时只传 effort，不伪造参数。

**已实现（Phase B）：**

- Agent 绑定与快照增加 `thinking_level` / `thinking_budget_tokens`
- Plan 阶段强制 low；Build/Verify 支持 auto/off/low/medium/high/max
- 不在能力列表内时选择最近档位并发出 `model_capability_downgraded`
- 模型能力增加 `thinking_budget_field`；只有配置了该字段才发送 budget，避免向不支持的服务商伪造参数

**验收：**

- 模型能力为 `reasoning_efforts=[]` 时不发送 reasoning 参数。
- 请求 `high` 但模型只支持 `low` 时降级且事件可观测。
- Plan 阶段不会使用 Build 的高推理预算。

---

### Phase C：Tool Result Budget

**目标：** 工具结果不再无界进入模型上下文。

工作：

- 全局/阶段预算：
  ```text
  max_tool_result_chars_per_call
  max_tool_result_chars_per_phase
  ```
- 超限策略：
  - 小结果：直接截断，保留头尾
  - 大结果：写入临时工作区/Artifact，模型只拿摘要、路径和读取提示
- 工具事件记录原始大小、注入大小、截断原因。
- 重复工具结果使用内容 hash 去重，避免同一错误反复占用预算。

**已实现（Phase C）：**

- 工具结果在单次 20k 截断之外，增加当前阶段的聚合字符预算
- 预算按模型输入窗口动态计算，默认上限 60k 字符
- 超出预算保留头尾并发出 `tool_result_budget_exceeded`
- 单次结果超过 20k、工作区可写且 Agent 绑定了 `platform_read_file` 时，完整结果落盘到 `.platform/tool-results/`，模型只拿预览和路径
- 落盘事件：`tool_result_spilled`；无读取工具时不落盘，避免模型拿到无法读取的路径
- 阶段切换时重置预算

**验收：**

- 单次 1MB 工具输出不会进入模型上下文。
- 模型能通过路径继续读取被落盘的结果。
- 截断不破坏 JSON 配对，不把半截数据伪装成完整结果。

---

### Phase D：Read-before-write 保护

**目标：** 防止模型盲写覆盖工作区文件。

工作：

- Runtime 记录本次执行已读取文件及其内容 hash：
  ```text
  read_files[path] = sha256
  ```
- `platform_write_file` / `platform_replace_in_file` / `platform_delete_file` 前检查：
  - 目标存在但未读取：拒绝，提示先读
  - 目标读取后又被外部修改：拒绝，提示重读
  - 新文件：允许创建
- Agent 可通过配置显式关闭保护，但平台默认开启。
- 事件：`file_write_blocked {path, reason}`。

**已实现（Phase D）：**

- Runtime 记录已观察到的相对路径与 SHA256
- `platform_write_file` / `platform_replace_in_file` / `platform_delete_file` 执行前校验
- 未读、外部改动、路径越界返回 `file_write_blocked`
- 新建文件允许；目录删除继续走审批，不要求文件级 read
- 截断读取不登记完整 hash；同一批次重复写同一路径会被拒绝

**验收：**

- 覆盖未读文件被拒绝。
- 读后文件内容变化再写被拒绝。
- 新建文件不受影响。
- 现有文件工作区测试不回归。

---

### Phase E：Provider 方言矩阵

**目标：** 把 provider 差异收敛到 adapter，不在 runtime 里堆 if。

工作：

- `thinking_format` 支持：
  ```text
  none
  reasoning_content
  think_tags
  anthropic_thinking
  ```
- `reasoning_field` 驱动解析，不再固定 `reasoning_content`。
- 统一 capability matrix：
  - tools / streaming / reasoning / json
  - context window / max output
  - thinking levels / budget 支持
- 未知字段降级为纯文本，不把 reasoning 混入正文。
- 每个 adapter 增加协议级 fixture 测试。

**已实现（Phase E 第一批）：**

- `thinking_format=think_tags` 支持非流式与流式解析，split tag 也能识别
- `thinking_format=anthropic_thinking` 支持 content block 与流式 `thinking` delta
- think 内容进入 reasoning，不污染最终回答
- `reasoning_field` 继续由模型能力驱动
- `thinking_budget_field` 只在配置时发送；字段名校验并拒绝覆盖 `model/messages/tools` 等核心字段
- 已有 think-tag / 未闭合 tag / Anthropic block / budget field 协议级 fixture

**仍待补：** 更多真实 provider 方言回归样本。

**验收：**

- 同一 runtime 可接 OpenAI 兼容、Anthropic 风格、think-tag 风格。
- reasoning 不污染最终回答。
- 不支持的参数不会被发送。

---

## 4. 实施顺序

```text
Phase A  Plan/Build/Verify        ← 已完成
   ↓
Phase B  Thinking Budget          ← 已完成
   ↓
Phase C  Tool Result Budget       ← 已完成
   ↓
Phase D  Read-before-write        ← Agent 循环完成；workflow 待接
   ↓
Phase E  Provider 方言矩阵         ← Qwen/DeepSeek 为主，Anthropic 次要
```

当前进度（2026-12-08）：

| 阶段 | 状态 |
|---|---|
| Phase A Plan/Build/Verify | 完成 |
| Phase B Thinking / 阶段预算 | 完成；模型目录已接管默认 context |
| Phase C Tool Result Budget / 落盘 | 完成 |
| Phase D Read-before-write | Agent 完成；Workflow 待复用 |
| Phase E Provider 方言 | Qwen/DeepSeek 完成；Anthropic 次要方言完成；更多 fixture 待补 |
| 额外能力 | 原生视觉、checkpoint 图片加密、Qwen/DeepSeek 模型目录 |
| 下一阶段 | Workflow 文件守卫 → 部署加固（PostgreSQL/Redis/S3/多租户） |

每个 Phase 的合并门槛：

- 新增行为有 runtime 回归测试
- 旧快照 / 旧配置默认值可反序列化
- 新事件进入 timeline，不要求前端先升级
- 失败路径有明确 `stop_reason` 或 deny 事件
- 不改变平台权限、审批、租户边界

---

## 5. Phase A 实施清单

| 项 | 状态 |
|---|---|
| `ExecutionSettings.strategy` / `plan_max_steps` | 已完成 |
| `AgentSnapshot.strategy` / `plan_max_steps` | 已完成 |
| Phase 状态进入 `AgentState` | 已完成 |
| Plan 阶段只读工具面 + tools node 二次校验 | 已完成 |
| Plan → Build handoff 指令与事件 | 已完成 |
| `execution_phase_changed` timeline | 已完成 |
| Agent 编辑器策略选择 | 已完成 |
| 快照兼容测试 | 已完成 |
| Verify 阶段复用现有 verifier | 已完成 |
| 分阶段 token / tool 调用配额 | 已完成 |

---

## 6. 原生多模态图片输入

2026-12-07 完成：

- 模型能力新增 `supports_vision` / `vision_formats`，默认关闭，旧配置兼容
- `ChatMessage` 增加 `images`，OpenAI 兼容 adapter 生成 `image_url` content block
- 运行时通过 `read_artifact_for_tool` 的 ACL 读取图片，生成有界 data URI；不落日志/事件
- 只有模型声明视觉能力时才走原生图片路径；否则保持 OCR/工具降级
- 事件：`vision_input` / `vision_input_skipped`，只记录 artifact id、MIME、大小
- 真实回归：执行 `1f67a0f2` 对 PNG 截图直接识图，未调用 OCR，模型正确描述菜单位置
- 敏感图片：data URI 在进入 graph checkpoint 前用 Fernet 加密，模型调用时内存解密；`ChatImage.encrypted` 防止密文误发给 provider
- 验证：新 vision 执行 `5d92e038` 的 checkpoint/writes 中无 `data:image` 明文；历史测试线程的明文已清理
- 回归测试：`633 passed, 2 skipped`（一个任务测试偶发超时，单独重跑通过）

---

## 7. “最后卡死”诊断与修复

2026-12-07 真实执行 `461c4f98` 的诊断：

- 执行器实际已结束，状态为 `incomplete`，最后事件是 `execution_incomplete`
- 18,438 个事件中 18,399 个是 `model_thinking_delta`，终止事件被思考流淹没
- `execution_incomplete` 事件缺少 `error`，前端只处理了三种 stop_reason，`output_truncated` 静默
- 截断工具调用在首次重试后直接终止，没有进入有界续接
- 模型 `max_tokens=16384`、`reasoning_effort=high`，单次 reasoning 可耗尽整个输出预算

修复：

- `execution_incomplete` 携带 `error`；前端展示错误和 partial output，不再静默停在思考面板
- thinking delta 按 800 字符合并为事件，避免 18k 事件刷屏
- 截断工具调用进入最多 2 次有界续接，而不是首次失败即终止
- 服务商没有 `thinking_budget_field` 时，`thinking_budget_tokens` 收敛总 completion 预算，至少保留 2k 给回答
- 新增对应后端回归测试；全套 630 passed

---

## 8. 真实任务回归

2026-12-07 用真实 DeepSeek Agent 跑 `plan_build` 任务：

- Plan → Build 事件正确；Plan 阶段只读工具面生效
- 写入审批、读后写、文件校验正常
- 首次回归发现默认 Plan token 预算 8000 过低，真实任务会以 `plan_token_budget` handoff；已调整默认值为 20000
- 调整后复测：`plan_complete` handoff，`verification=passed`，输出文件 `plan-check.txt` 正确
- bug-watch 日志 0 条错误

---

## 9. Qwen / DeepSeek 本地模型适配

后期部署以本地开源模型为主，优先适配 Qwen 与 DeepSeek：

- 模型管理增加 `DeepSeek 本地`、`Qwen3 本地`、`Qwen-VL 本地` 预设
- 预设填充 reasoning field / thinking format / reasoning efforts / vision formats
- Qwen3 预设写入 `request_body.chat_template_kwargs.enable_thinking=true`
- OpenAI 兼容 adapter 支持 `request_body` 合并，但拒绝覆盖 `model/messages/tools/max_tokens` 等协议字段
- Anthropic content block 的 `tool_use` 已兼容解析，作为非主路径保留
- 后续 provider 验收优先使用 vLLM + Qwen/DeepSeek 的 OpenAI 兼容端点

---

## 10. OpenCode Review 修复记录

2026-12-07 使用现有 OpenCode 会话审查后修复：

- 未闭合 think tag 不再把推理内容泄漏到正文
- Anthropic content block 在非 Anthropic 格式下也不再被字符串化成可见文本
- 工具结果落盘只在 Agent 有读取工具时启用，文件名增加 hash 防碰撞
- 截断读取不授权整文件覆盖；同批重复写同一路径拒绝
- Plan token 预算耗尽改为 handoff 到 Build，不再终止整个执行
- Build 预算与全局预算取小；`budget=0` 不再被 `or` 绕过
- `thinking_budget_field` 增加安全校验与模型管理 UI
- 工具结果零预算/超预算标记不再越界

仍待补：workflow 文件守卫复用、更多真实 provider fixture；think-tag 流式增量与 Anthropic tool_use 已完成。

---

## 11. 回滚策略

- `strategy` 默认 `direct`，旧 Agent 不变。
- 新事件仅新增，不修改已有事件 schema。
- 如 Plan 阶段出现异常，可把 Agent 策略改回 `direct` 并重新发布，不需要回滚数据库。
- 阶段状态只存在于 execution checkpoint，清理/恢复按现有 execution 生命周期处理。
