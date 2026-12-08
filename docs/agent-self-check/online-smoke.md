# 线上 Agent Run 合成冒烟（w5a）

> 角色：w5a，独立子任务，仅验证“真实 RuntimeService → 线上模型”单条链路；不视为正常用户端到端。
> 代码基线：`a56edb2`。运行时间：2026-12-06。
> 只写本文件；临时脚本仅在 `/tmp`。未修改线上配置、`.env`、Compose 或生产数据库内容。

## 1. 结论

**链路通过（3 个场景；4 次执行尝试，其中 1 次人工重试）**：当前 Compose `prod` 后端中已启用的线上模型配置
`opencode-go-deepseek`（`openai_compatible` / `deepseek-v4.1-flash`）可被实际
`RuntimeService` 调用，完成固定短回复、第二轮历史记忆与只读计算工具闭环。
该结果只覆盖 RuntimeService → 线上模型网关，不包含登录、FastAPI 路由、RBAC、
ExecutionService 持久化或 SSE，**不能算作正常用户端到端**。

| 指标 | 结果 |
|---|---|
| 场景数 | 3 |
| 执行尝试 | 4（A、B、C 首跑、C 人工重试） |
| 成功模型调用 | 4（A 1、B 1、C 重试 2） |
| 失败模型调用 | 1（C 首跑，上游 429 限流；未计成功） |
| 人工重试 | 1（仅 C） |
| 工具调用 | 1（`platform_calculator`） |
| 成功轮次 token | 1379 + 1403 + 2923 = **5705** |
| 断言 | 全部通过 |
| 生产写操作 | 0 |

## 2. 入口与隔离边界

- **模型入口**：容器内 `ModelService.resolve()` / `stream_chat()`，配置由
  `ModelRepository.get_config_by_name("opencode-go-deepseek")` 从运行中后端的
  `/data/platform.db` 读取；API Key 由项目现有 `decrypt_secret()` 在内存解密，
  仅交给 `OpenAICompatibleProvider`，**未打印、未复制、未落盘**。
- **执行入口**：真实 `app.modules.runtime.service.RuntimeService` + LangGraph Agent，
  使用真实 `ContextEngine`、系统提示、工具 schema 与多轮循环。
- **隔离存储**：checkpoint 写入 `tempfile.mkdtemp(prefix="online-smoke-")` 下的
  临时 SQLite；`ExecutionSink` 与事件仅保存在 Python 内存；会话、Agent、用户 ID
  均为固定合成值。
- **工具边界**：自建 `CalcTools` 只暴露并执行只读 `platform_calculator`，
  直接复用项目 `calculator_tool`；其他工具一律拒绝。
- **未写生产库**：live DB 只走 `ModelService.resolve`、provider 查询与模型
  `stream_chat` 的 SELECT/网络路径；未调用任何 insert/update/delete。checkpoint
  使用临时路径，未使用 `get_checkpointer()` 的默认生产路径。

## 3. 执行命令

```bash
docker cp /tmp/online_smoke.py enterprise-agent-platform-backend-1:/tmp/online_smoke.py
docker exec -i enterprise-agent-platform-backend-1 python - < /tmp/online_smoke.py
# 首次 C 轮遭遇上游 429；等待 60s 后仅重跑 C 轮：
sleep 60
docker exec -i enterprise-agent-platform-backend-1 python - < /tmp/online_smoke_c.py
```

脚本仅存在于 `/tmp` 与容器 `/tmp`；未进入仓库。

## 4. 结果与断言

| 轮次 | 输入（合成） | 结果 | 状态 | 模型调用 | 工具调用 | token |
|---|---|---|---|---|---|---:|
| A | `请记住代号 ORBIT-7。只回复 OK。` | `OK` | completed | 1 | 0 | 1379 |
| B | A 轮历史 + `第一轮的代号是什么？只回复代号，不要解释。` | `ORBIT-7` | completed | 1 | 0 | 1403 |
| C | `必须调用 platform_calculator 工具计算 37*43；得到工具结果后只回复数字结果。` | 工具 `{"expression":"37*43","result":1591}`，最终 `1591` | completed | 2 | 1 | 2923 |

关键断言：

- A：`status == "completed"`，输出非空且为 `OK`。
- B：`status == "completed"`，输出包含 `ORBIT-7`，证明历史消息真实进入第二轮上下文。
- C：`status == "completed"`，工具调用次数 `1`，工具结果 `result == 1591`，
  最终输出包含 `1591`。
- C 事件序列包含 `tool_call_started` → `tool_call_completed` → 第二次
  `message_completed`，证明“模型 → 工具 → 模型”完整循环。

模型/工具计数来自 `ExecutionSink.record_llm_call` 与合成 `CalcTools` 调用记录；
token 取自 runtime 汇总 usage。

## 5. 429 事件与人工重试

首次 C 轮在模型入口即失败：

```text
model call failed: Model provider returned 429:
{"error":{"type":"rate_limit_error","message":"Rate limit exceeded. Please try again later."}}
```

当时 `llm_calls=1`、`llm_statuses=["failed"]`、`tool_invocations=0`；**未把失败
计入成功样本**。人工等待后仅重跑 C 轮，2 次模型调用均 `success`，工具与断言通过。
该 429 来自上游限流；是否与主控/子代理或其他进程共享额度，本次没有证据，不作判断。
重试由人工触发，不是平台自动重试。

## 6. 限制

1. **不是正常用户端到端**：未经过 FastAPI 路由、JWT/RBAC、ExecutionService 持久化
   与 SSE；只验证 RuntimeService + 线上 ModelService 的真实模型回合，不能算作
   用户端到端通过。
2. **live DB 未用只读 URI**：使用普通 `sqlite+aiosqlite` 连接，但仅调用只读代码路径；
   没有事务提交或写语句。生产库 WAL/SHM 仍由运行中后端正常持有。
3. **工具面窄**：只验证只读计算器，未覆盖权限、审批、文件、MCP、知识检索、Skill。
4. **样本少**：每轮 1 次，`temperature=0` 也不保证跨请求完全确定；不能据此评价
   模型质量、延迟分布或弱模型工具选择准确率。
5. **默认模型仍是 mock**：live DB 默认配置为 `mock-agent`；本次显式选择
   `opencode-go-deepseek`。若 Agent 未指定模型，运行时仍走 mock。
6. **未验证 RAG/记忆库**：B 轮只验证显式 `history` 注入，不是长期记忆服务。

## 7. 风险与后续

- **凭据暴露（保留披露）**：准备阶段一条 `printenv` 检查命令误将 `APP_SECRET_KEY`
  输出到工具日志；本文件不记录其值。已停止该 pane 的环境与日志读取；建议视为
  已暴露并轮换 `APP_SECRET_KEY`，同时清理相关终端/会话日志。
- 429 是上游限流，不是平台逻辑错误；本次没有证据表明额度与其他进程共享。
  生产 Run 仍需显式暴露 retryable 限流错误并支持退避/人工重试，避免用户看到裸 429。
- 若要把本冒烟升级为“完整 HTTP 端到端”，需另起隔离后端实例 + 临时 DB +
  合成管理员，通过 `/api/v1` 登录、创建 Agent、发消息、SSE 收流；本次未做，
  以免触碰生产存储。
