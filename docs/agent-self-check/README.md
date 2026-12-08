# Agent 平台自检最终决策报告

> 角色：报告汇总与交叉核对。只读审查，未读取 `.env`、数据库真实数据或任何密钥值；只写本文件。
> 基准：[`agent自检.md`](../../agent自检.md) 第 17 章；代码基线 `hil@a56edb2`。
> 输入：同目录全部分项/专项报告（见第 2 节）。本文件为最终汇总。

## 0. 凭据事件披露（置顶）

`online-smoke.md` 披露：w5a 准备阶段一条 `printenv` 检查命令将 `APP_SECRET_KEY` 输出到了该 omp 的工具记录。该值未写入任何报告；本轮未读取该 pane 历史、环境或密钥，未轮换、未删除记录。**不得声称“零泄露”或“已清理”**；应按已暴露处理。

仅依据 [`backend/app/core/security.py`](../../backend/app/core/security.py) 与 [`backend/app/core/config.py`](../../backend/app/core/config.py) 代码，轮换影响如下：

| 影响面 | 代码事实 | 轮换后果 |
|---|---|---|
| JWT 签名 | `_jwt_key()` 对 `secret_key` 做 SHA-256（`security.py:44-46`），`create/decode_access_token` 均使用该 key（`:48-72`） | 轮换后所有已签发 access token 立即验签失败；全部用户需重新登录 |
| 模型 Provider 密钥 | `fernet_key` 由 `secret_key` 派生（`config.py:220-226`）；`encrypt_secret/decrypt_secret` 用它加解密 `api_key_encrypted`（`security.py:74-87`） | 轮换后既有密文无法解密，`decrypt_secret` 抛 `AuthenticationError`（`InvalidToken` 分支 `:80-87`）；相关 Provider 模型调用失败，直到重新录入 API Key |
| 迁移能力 | 无 key 版本号、无双密钥解密、无重加密迁移工具 | 轮换对既有密文是单向的；需在维护窗口前准备安全重加密迁移，或确认管理员能从可信来源重新提供 Provider 凭据；不在旧 key 下重录 |

建议响应（按顺序）：

1. 视为已暴露，安排维护窗口。
2. 维护窗口前确认：管理员能从可信来源重新提供 Provider 凭据，或已准备安全的重加密迁移方案；不在旧 key 下先重录。
3. 更换 `APP_SECRET_KEY` 并重启；确认所有旧 JWT 失效、用户重新登录，既有 Provider 密文按预期不可解密。
4. 更换完成后再重录 Provider 凭据，逐个执行模型健康检查，确认模型调用恢复。
5. 按组织策略审查相关终端/工具日志的保留与访问；不声称已清理。
6. 后续补 key 版本号/轮换 runbook、密钥模式扫描与 CI 检查，避免再次把密钥输出到工具记录。

## 1. 最终结论

- **184/184 项已交叉核对**：六份模块报告全部落盘，编号无缺号、无重号；P 段按主控分派核对（见第 3 节）。
- **可用性**：演示链路、Mock 离线链路、线上 DeepSeek 单链路均可运行；证据见第 4 节。
- **生产就绪度：否**。主要阻断项为：宿主目录过度挂载（条件性 P0）、普通用户工具链权限断点、认证无吊销/刷新、同会话并发无互斥、无幂等键、截断终态未闭环、崩溃窗口可重复副作用、并行写无资源串行、SQLite 单进程容量、无 TLS/CI/SLO 证据。
- **本地弱模型：无法确认**。仓库无本地权重、tokenizer、推理后端或 GPU 直通；当前宿主显卡 8 GB，目标 42–64 GB 未核实。
- **文件长期记忆：不能判定为可靠**。知识库路径存在，但聊天附件不会自动入库，中文语义检索质量未验证，记忆提取无确认/校验，真实文件链路未验证。

## 2. 文件导航

| 文件 | 覆盖 | 核对结果 |
|---|---|---|
| [`architecture.md`](./architecture.md) | A01–A06、C01–C10、D01–D08、J01–J06（30） | 已核，30/30 |
| [`runtime.md`](./runtime.md) | E01–E10、F01–F12、I01–I08、P01–P08、P14–P17（42） | 已核，42/42；两组测试已复跑 |
| [`permissions.md`](./permissions.md) | 权限矩阵汇总；底层 [`B-认证与权限.md`](./B-认证与权限.md)、[`M-数据契约与安全边界.md`](./M-数据契约与安全边界.md)、[`O-工作区与文件权限.md`](./O-工作区与文件权限.md) | B/M/O 39/39；含 21 个隔离测试与 1 次合成 Run |
| [`knowledge.md`](./knowledge.md) | G01–G09、H01–H12、K01–K06、P18–P20（30） | 已核，30/30 |
| [`validation.md`](./validation.md) | L01–L10、N01–N06、P21–P36（32） | 已核，32/32 |
| [`benchmarks.md`](./benchmarks.md) | P09–P13、P37–P42（11） | 已核，11/11 |
| [`online-smoke.md`](./online-smoke.md) | 真实 RuntimeService → 线上模型单链路 | 3 场景通过；非 HTTP/JWT/RBAC/SSE 全链路 |
| 本文件 | 184 项汇总、17.4 结论、分级修复 | 最终版 |

## 3. 184 项核对结果

| 模块 | 编号范围 | 数量 | 结果 |
|---|---|---|---|
| 架构 / Session / 数据库 / Headless | A、C、D、J | 30 | 全覆盖，无重复；C03/C07/C09 等 P1 已定位 |
| 运行时 / 工具 / 恢复 / Loop | E、F、I、P01–08、P14–17 | 42 | 全覆盖，无重复；E09/P07、I01、I07、P16 为 P1 |
| 认证 / 权限 / 工作区 | B、M、O | 39 | 全覆盖，无重复；B05/O09/O12 工具权限断点为 P1 |
| 上下文 / 知识 / 记忆 / 调度 | G、H、K、P18–20 | 30 | 全覆盖，无重复；G02/G03、H02/H05/H08/H11、K02/K05 为 P1 |
| 本地模型 / 验证 / 部署 | L、N、P21–36 | 32 | 全覆盖，无重复；L01–L04、N03、P30/P31/P36 为 P1 |
| 对标 / 量化 | P09–13、P37–42 | 11 | 全覆盖，无重复；P37/P38 未实现，P39–P42 部分 |
| **合计** | **A01–P42** | **184** | **全覆盖** |

P 段拆分核对：runtime 12 + knowledge 3 + validation 16 + benchmarks 11 = **42**，与清单一致。所有模块报告均为逐号表格；`F07` 存在且已覆盖。

## 4. 验证结果（按批次列示，不相加为唯一数）

> 以下批次存在文件重叠（如 `test_agent_loop.py`、`test_runtime.py`、`test_policy.py` 出现在多个批次），**不得把通过数相加当作唯一用例数**。未标“本轮复跑”的结果来自对应报告，未由本报告独立重跑。

| 批次 | 命令/来源 | 结果 | 说明 |
|---|---|---|---|
| runtime 批次 1 | `uv run pytest -q` 13 个运行时/工具/恢复文件 | **156 passed**（本轮复跑 15.69s） | 与报告 14.41s 一致 |
| runtime 批次 2 | `uv run pytest -q` 6 个工具/审批/上下文/备份/并发文件 | **85 passed, 2 skipped**（本轮复跑 6.84s） | 与报告 6.65s 一致 |
| benchmarks 批次 1 | `test_fault_scenarios/test_verification/test_metrics/test_policy/test_agent_loop` | **69 passed**（本轮复跑 2.89s） | 与报告一致 |
| benchmarks 批次 2 | `test_approvals/test_runtime` | **22 passed**（本轮复跑 2.30s） | 与报告一致 |
| architecture 批次 1 | 3 个执行/会话/分支用例 | **3 passed**（本轮复跑 0.68s） | 与报告一致 |
| architecture 批次 2 | 取消/重放/备份 3 个用例 | **3 passed**（本轮复跑 0.56s） | 与报告一致 |
| architecture 批次 3 | 工作区作用域 + 记忆 scope | **10 passed**（本轮复跑 0.82s） | 与报告一致；`alembic heads` 为 `e4f5a6b7c8d9` |
| architecture 合并观察 | 将批次 1+2 的 6 个用例合并运行 | **5 passed, 1 error（TimeoutError）** | 合并执行时 `test_tool_result_replay_does_not_repeat_side_effects` 超时；拆分批次可过。说明存在顺序/超时敏感性，不能据此宣称稳定 |
| permissions 批次 | `test_auth/test_files_acl/test_multiuser_integration`；`test_workspace` 目标用例 | **15 passed；6 passed**（报告值） | 另有 1 次隔离合成 Run |
| validation 批次 | 4 组隔离 pytest | **123 + 41 + 30 + 11 = 205 passed**（报告值） | 本报告未独立重跑；批次间可能重叠 |
| knowledge 批次 | 3 组上下文/调度/检索/知识/记忆测试 | **41 + 23 + 72 passed**（报告值） | 本报告未独立重跑 |
| online-smoke | 真实 `RuntimeService` + 线上 DeepSeek | **3/3 场景通过**；4 次成功模型调用；1 次 429 失败尝试后人工重试；1 次计算工具调用；成功轮 token 5705 | 仅 RuntimeService→模型网关；非 HTTP/JWT/RBAC/SSE；默认模型仍为 mock |

### 4.1 权限合成 Run（关键行为）

隔离合成 Run（临时库、`FakeModel`、无网络、无真实用户）结果：

- 普通用户权限集为 `approvals:read, executions:read, executions:write`，`tools:execute=False`；
- 创建执行返回 201，最终状态 **`completed`**；
- 工具调用事件返回 **`Missing permission: tools:execute`**；
- `tool-calls` 记录 0 条（在 `ToolService.execute` 入口即拒绝）；
- 模型在工具失败后仍输出 `done`。

**判读**：工具错误被正确回填，但“执行 completed”不等于“任务成功”。权限失败目前不会把 Run 标记为 degraded/incomplete，也不会阻止模型给出看似成功的最终文本。这是 P1 语义缺陷，不是提权。

### 4.2 线上模型口径

- 当前 Compose `prod` 实例中**默认模型仍是 `mock-agent`**；本次显式选择 `opencode-go-deepseek`（`openai_compatible` / `deepseek-v4.1-flash`）。
- 3 个场景：固定短回复、第二轮历史记忆、只读计算器工具闭环；4 次成功模型调用，另有 1 次 429 失败尝试后人工等待重试成功。
- 该结果证明：选定 DeepSeek 配置可用、历史注入可用、工具往返可用；**不证明**默认 Agent 使用真实模型、HTTP 全链路、权限/审批、文件/RAG/记忆或本地模型可用。
- 429 无平台内建退避，需人工重试；与 runtime I01 结论一致。

## 5. 17.4 最终专项结论

| 专项 | 最终结论 | 依据与边界 |
|---|---|---|
| 能否安全支持多用户与多客户端 | **部分，有条件；不适合不可信多租户生产** | RBAC/所有权/ACL 在后端强制执行，SSE 支持 `seq`/`Last-Event-ID` 回放；但普通用户工具链被 `tools:execute` 拒绝且 Run 仍 `completed`；同一 conversation 并发无互斥（C07）；创建执行无幂等键（C09）；无 token 吊销/刷新（C01/B03）。仅适合受信小规模内部使用。 |
| 能否完全离线运行 | **部分；离线演示可，生产离线未证实** | Mock、hash Embedding、SQLite、本地文件均在仓库内；但当前线上使用远程 DeepSeek，未做断网启动/运行测试，Docker 构建仍依赖包源（L03/L10/N05）。不能宣称“完全离线生产可用”。 |
| 能否可靠使用本地弱模型 | **否 / 无法确认** | 仓库无本地权重、tokenizer、量化、推理后端或 GPU 直通；当前宿主 8 GB 显存，目标 42–64 GB 未核实；无本地模型能力/性能基准（L01–L04、N03、P30）。线上 DeepSeek 单链路不能外推到本地弱模型。 |
| 能否长期记住并准确引用上传文件 | **不能确认；当前不满足“可靠长期引用”** | 聊天附件仅当前会话可见，不会自动进入知识库（H08）；跨会话需显式上传知识库并由 Agent 绑定；中文语义检索质量未验证（H02/H05）；引用不带页码；记忆提取无用户确认/校验（H11）。仅有小型合成记忆评测，不能外推。 |
| 是否具备可控循环、错误反馈与恢复 | **部分；测试覆盖较好，但仍有 P1** | 轮次/token/超时/空响应/验证/取消/恢复主路径有测试；但 `finish_reason=length` 正文可能被判 `completed`（E09/P07）；无 429/5xx 退避；崩溃窗口可重复副作用（I07）；并行写无资源级串行（P16）；同会话并发污染（K02）。 |
| 是否具备生产部署证据 | **否，仅演示级** | SQLite + 单进程 inline worker、无 TLS/反代证据、代码沙箱在容器内不可用、生产默认 seed 演示数据、无 CI 测试门禁、无 SLO/备份恢复演练（A01/D01/D05/N05/N06/P36）。 |
| 用户与 Agent 的文件权限、可视化与撤销 | **执行部分具备；可视化未实现；撤销部分** | FileRoot + AgentFileRoot + 用户 ACL + 路径 containment 在服务端执行；但无 Agent 有效权限页/来源/拒绝原因（O06/O07）；撤销在下一次工具调用生效，不终止运行中 Run；宿主 home 挂载面过宽（O14）。 |
| Agent Loop 是否经过成熟对标、真实模型测试与量化优化 | **否 / 无法确认** | 唯一可核实的外部借鉴是 LangGraph；DSH 仅 UI 命名，OpenCode 仅模型上游，Claude Code 无材料，OpenAI Agents SDK/Mastra 未引入（P09/P10）。无优化前后对照、无 40 任务基准、无本地模型数据（P37/P38/P42）。 |

## 6. 关键交叉发现

1. **权限失败被 `completed` 掩盖**：合成 Run 已复现；工具拒绝只体现在 `tool_call_completed` 事件，最终状态与文本仍可能表现为成功。验收与监控必须同时看工具事件，不能只看 Run 状态。
2. **线上真实模型是“选定配置”而非默认**：默认 `mock-agent`；`opencode-go-deepseek` 需显式选择。`APP_LLM_*` 仍无消费者，不能在部署层切换模型。
3. **会话一致性缺口**：同一 conversation 可并发创建多个 Run，历史读取会包含并发 Run 的 user 消息；无 conversation 锁/版本号/409（C07/K02）。
4. **重复提交无幂等**：创建执行没有 `Idempotency-Key`；工具副作用仅在同一 `(execution_id, tool_call_id)` 内去重（C09）。
5. **截断终态未闭环**：`finish_reason=length` 且正文非空可进入验证并被标 `completed`；同批完整工具调用仍可能执行（E09/P07/C04）。
6. **文件“长期记忆”路径是显式知识库，不是聊天附件自动记忆**：普通附件不跨会话；中文语义检索质量未验证（H02/H05/H08）。
7. **恢复与并发**：重启仅标记可恢复不自动续跑；副作用已发生但执行记录未提交时可能重复；写工具同批并行无资源键（I07/P16）。
8. **测试批次不可相加**：多个批次重叠；architecture 6 用例合并运行出现 1 次超时，拆分可过，说明存在顺序/超时敏感性。

## 7. 分级修复计划与验收

| 优先级 | 问题 | 影响 | 依赖 | 修复 | 合成验收 | 复杂度 |
|---|---|---|---|---|---|---|
| P0 | 宿主 home 整体可写挂载，且工作区根覆盖该挂载；具备 `agents:write` 的账号可注册其中目录 | 文件读取面超出项目范围；容器被攻陷时影响宿主用户数据 | 部署方式确认 | 仅挂载专用项目目录；默认只读；本地根注册改为管理员权限；限制敏感路径 | 合成 developer + 临时目录：越界注册被拒；文件工具越界失败；正常项目目录可读写 | M |
| P1 | 普通用户工具链被 `tools:execute` 拒绝，Run 仍 `completed` | Agent 能力对普通用户不可用，且失败被最终状态掩盖 | 权限模型决策 | 由 Agent 快照/工具 grant 决定执行权，或给 user 受控执行权；权限拒绝时 Run 标 `incomplete/degraded` 并显式提示 | 合成 user + Mock 模型：工具成功则任务成功；工具拒绝则状态非 completed 且错误可见；越权工具仍拒绝 | M |
| P1 | 认证无 refresh/logout/reset/吊销 | 旧 token 在 TTL 内有效；无法主动登出或即时禁用 | 认证模型 | token 版本/jti 吊销、refresh 轮换、登出、密码重置 | 合成用户登出/禁用后旧 token 立即 401；refresh 单次有效；正常会话不受影响 | M |
| P1 | 同 conversation 并发无互斥；创建执行无幂等键 | 上下文污染、消息乱序、重复 Run 与副作用 | 会话/调度 | conversation 级锁或 409；`Idempotency-Key` + 用户/会话/输入哈希去重 | 合成双客户端同会话：仅一个 running，另一个排队/409；重复提交只创建一个 Run | M |
| P1 | `finish_reason=length` 正文可能被判 `completed`；截断批次工具仍执行 | 截断答案被当完整交付，工具副作用不可控 | 运行时状态机 | `truncated` 写入状态并置 `incomplete`；截断批次工具统一拒绝；补正文截断 E2E | 合成 `length` 响应：状态非 completed；无工具副作用；用户看到截断提示 | S/M |
| P1 | 429/5xx/流中断无退避；重启不自动恢复；崩溃窗口可重复副作用 | 暂时错误直接失败；恢复需人工；可能重复写 | Provider/执行恢复 | 错误分类+有限退避；写工具外部幂等键；启动可选重入队；结果未知需确认 | 合成 429/5xx：有限重试或明确失败；副作用后、记录前注入重启不重复写；queued 可恢复 | L |
| P1 | 同批写工具并行，仅受全局信号量限制 | 同路径/同资源写可后写覆盖 | 工具调度 | `read_only`/`concurrency_key`；按资源键串行；写前版本校验 | 合成两写同一路径：串行或冲突错误，无丢失更新；只读仍并行 | M |
| P1 | 跨 execution 历史丢弃 tool 消息；严格 provider 可能拒绝 | 多轮任务丢证据，或请求 400 | 运行时/消息存储 | 落库 tool 消息与 call_id，或请求前配对修复；压缩保留关键引用 | 合成两轮工具任务：第二轮请求含配对 tool 消息；严格 provider 不报 400 | M |
| P1 | 当前镜像无 Docker CLI/socket，代码沙箱不可用 | `platform_run_code` 缺失 | sandbox 方案 | 独立 sandbox 服务/受控 socket 代理，或显式关闭并展示不可用 | 合成 Python/JS 各执行一次成功；能力 AVAILABLE；无宿主回退 | L |
| P1 | SQLite + 单进程 inline worker；事件逐 delta 落库 | 并发写争用、无法水平扩展、事件表膨胀 | 部署/存储 | 生产切 PostgreSQL + 外置 worker；message_delta 聚合落库；事件 TTL | 目标并发无 `database is locked`；worker 可扩缩；事件量下降且可回放 | L |
| P1 | 无 TLS，服务绑定 `0.0.0.0` | 同网段可直连 API/管理端；凭据明文传输 | 网络部署 | TLS 反代、绑定回环/内网、管理端隔离 | 合成网络配置检查：仅 TLS 入口可达；未认证管理端不可达 | M |
| P1 | 聊天附件不自动入库；中文语义检索质量未验证；记忆提取无确认 | “长期记住文件”预期不满足；事实可能被幻觉污染 | 知识/记忆 | 附件显式“加入知识库”；本地神经 Embedding + 中文分词；记忆待确认/来源/TTL | 合成文件上传→绑定→新会话检索→引用含页码；中文代表性查询命中；幻觉记忆不落库 | L |
| P1 | 无 CI 测试门禁、无 SLO、无本地模型基准 | 变更可静默退化；无法量化收益 | CI/环境 | lint + 核心 pytest + 备份恢复 + 合成基准；定义成功率/P95/恢复率 | 合并前自动跑通；发布附样本量/环境/指标；不达标阻断 | M/L |
| P2 | 目录 ACL `READ/DOWNLOAD` 语义弱化 | 授权契约与测试可能钉住宽松行为 | 权限契约 | 明确 READ 是否蕴含 DOWNLOAD；改全量匹配或文档化 | 只读授权分别验证读取/下载，断言符合契约 | S |
| P2 | 无 Agent 有效权限可视化；无来源/拒绝原因 | 用户无法判断当前 Agent 能做什么 | 权限 API | 聚合角色+快照+grant+审批为只读视图 | 合成用户切换 Agent/工作区：视图与后端判定一致 | M |
| P2 | FileRoot 不计配额；Agent 写非原子；无版本/回收站 | 磁盘不可控；崩溃半写；误删不可恢复 | 存储 | 统一 quota；临时文件+替换；版本/回收站 | 合成配额超限被拒；中断写文件完整；误删可恢复 | M |
| P2 | 指标把“整次调用耗时”当首 token；无 P50/P95/显存 | 性能结论失真 | 指标采集 | 记录真实首 delta 时间、分位数、显存/CPU/RAM | 合成流式响应：TTFT 与总耗时分离；报表含 P50/P95 | S/M |
| P2 | README 387 测试与静态 572、实例端口 8082 漂移 | 验收口径失真 | CI/文档 | 数字由 CI 生成；端口以 `docker compose port` 为准 | 文档命令可复现；数字与 CI 一致 | S |

## 8. 部署口径：线上 API、本地 API、Mock 与真实集成

| 维度 | 线上 API（当前 Compose `prod`） | 本地 API | Mock | 真实集成 |
|---|---|---|---|---|
| 入口 | `127.0.0.1:8000`，`/api/v1` | 默认同为 `:8000`，与线上容器冲突 | 经平台 API | 经 provider 配置 |
| 数据 | `/data/platform.db` 卷 | `./data/platform.db` | 同库，配置不同 | 同库，配置不同 |
| 默认模型 | `mock-agent` | seed 后 `mock-agent` | 确定性回复/脚本 | `opencode-go-deepseek` 需显式选择 |
| 模型开关 | `APP_LLM_*` 无消费者 | 同左 | 不读取 | 以数据库 provider/config 为准 |
| 代码沙箱 | 不可用（无 Docker CLI/socket） | 宿主有 Docker 时可能可用 | 不影响 | 不影响 |
| 已验证范围 | 健康检查、OpenAPI、线上 DeepSeek 单链路 | 未启动 | 单测/合成 Run | 3 场景、4 次成功调用、1 次 429 重试；非 HTTP 全链路 |
| 未验证 | 登录/RBAC/SSE/文件全链路、多客户端 | 端口冲突与独立库 | 模型质量 | 本地模型、RAG/记忆/审批/文件 |

**口径**：线上“健康”只证明进程、数据库、OpenAPI 可用；线上 DeepSeek 冒烟只证明 RuntimeService→模型网关，不等于正常用户端到端。默认 Agent 仍走 Mock。

## 9. 仍无法确认的事项

- 真实本地模型的工具选择、参数生成、摘要保真、显存/首 token/tokens/s；目标 42–64 GB 硬件未核实。
- 断网启动、断网完整 Run、离线安装与镜像交付。
- 真实用户文件跨会话的检索质量、引用准确率、撤权即时性；本轮禁止使用真实数据。
- 同 conversation 双客户端并发的端到端行为；仅有静态缺口与单测。
- 多 worker/多实例下配额锁、事件写放大与 SQLite 锁竞争。
- 生产 TLS/反代、备份恢复演练、SLO/容量上限。
- 凭据事件的实际暴露范围与日志留存；本报告未读取、未清理、未轮换。

## 10. 变更记录

| 时间 | 变更 |
|---|---|
| 2026-12-06 | 初版索引与评判标准 |
| 2026-12-06 | 纳入 B/M/O、permissions、runtime；覆盖 81/184；复跑两组测试 |
| 2026-12-06 | 最终版：全部分项/专项报告到齐，184/184 核对；纳入 architecture/benchmarks/knowledge/validation/online-smoke；加入凭据事件披露、权限合成 Run、DeepSeek 冒烟口径、分级修复验收；测试批次改为分列不相加 |
