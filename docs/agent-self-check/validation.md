# 本地模型、测试与验证自检报告（L01–L10、N01–N06、P21–P36）

> 审查范围：`backend/app/core/config.py`、`backend/app/infrastructure/model_gateway/`、`backend/app/modules/model/`、`backend/app/modules/runtime/`、`backend/app/modules/execution/`、`backend/app/modules/tool/`、`backend/app/modules/knowledge/embeddings.py`、`backend/scripts/`、`backend/tests/`、`docker-compose.yml`、`backend/Dockerfile`、`backend/entrypoint.sh`、`backend/pyproject.toml`、`backend/uv.lock`、`.github/workflows/`。
> 审查方式：只读源码、迁移、依赖与现有测试；未修改源码/配置/依赖。**本报告作者执行的步骤**未读取 `.env`、密钥明文、真实用户数据或业务文件，未做攻击复现、破坏性操作或生产写入。独立子任务的 `online-smoke.md` 不在本声明范围内；该文件已披露其准备阶段一次 `printenv` 误输出 `APP_SECRET_KEY`（值未记录，建议视为已暴露并轮换），本报告不引用该值。
> 基线：`hil@a56edb2`（工作区仅有未跟踪的 `agent自检.md`）。证据等级采用 `docs/agent-self-check/README.md` 的 E0–E4 / V0–V3。
> 当前部署事实：本机 Docker Compose `backend` healthy（`APP_ENV=prod`），模型配置中存在 `mock` 与 `openai_compatible` 两类 Provider；模型推理经内部适配器转发到线上 API，**未发现本地模型权重、本地推理后端、GPU 直通或显存配置**。因此本地模型相关结论只能标“未实现/无法确认”，不能由线上 ping 推断。

## 交接状态（给主控）

- 已完成：L01–L10、N01–N06、P21–P36 共 32 项的源码追踪、调用链核对、状态分级与优先级判定；本文件已落盘。
- 已运行：4 组隔离 pytest（共 205 个用例，全部通过）与 1 次线上模型网关合成 ping；另有独立子任务的 `online-smoke.md`（真实 `RuntimeService` + 线上模型，3 场景/4 次尝试，含 1 次 429 人工重试），本报告仅引用其结论、不据其推断本地模型能力。命令与输出见第 2 节。
- 未完成/待后续：真实本地模型（Ollama/vLLM 本地权重）下的 Agent Run、显存/首 token/tokens/s 基准、断网启动、OOM 与多客户端冲突实测；本环境不具备本地权重，未执行、未编造结果。
- 当前状态：本 omp 在本 pane 空闲待命，等待主控通知；不轮询、不另开进程。

## 1. 环境与隔离边界

| 项 | 观测值 | 证据 |
|---|---|---|
| Python | 3.13.18（`uv run --no-sync`，未安装/同步依赖） | `uv run --no-sync python -V` |
| 关键依赖 | FastAPI 0.162.7、pytest 9.2.0、SQLAlchemy 2.1.8、httpx 0.28.1 | `uv run --no-sync python -c ...` |
| 测试数据库 | 每个 pytest 进程使用 `tempfile.mkdtemp()` 下的独立 SQLite | `backend/tests/conftest.py:10-18` |
| 测试环境 | `APP_ENV=test`、`APP_RATE_LIMIT_ENABLED=false`、`APP_SKILL_AUTO_SEED/MIGRATE=false`、`APP_AUTO_CREATE_TABLES=true` | `backend/tests/conftest.py:12-18` |
| 外部鉴权 | 使用本地 bootstrap/admin 登录，不依赖外部 IdP；测试未访问网络鉴权 | `backend/tests/conftest.py:54-63`；`test_auth.py` 未纳入本次运行 |
| 调度隔离 | 每个用例重建 `ExecutionScheduler`，退出时 `cancel_all()` | `backend/tests/conftest.py:44-51` |
| 线上容器 | `backend` healthy（宿主机 8000）；模型 Provider 指向容器内 `opencode-go` 适配器 | `docker ps`；容器内只读查询 `ModelConfig`/`ModelProvider` |
| 宿主硬件（仅当前机器） | RTX 4060 Laptop 8188 MiB；Ryzen 7 7840H（16 线程）；14 GiB RAM；`/home` 剩余 112 GiB | `nvidia-smi`、`lscpu`、`free -h`、`df -h /home` |
| 目标硬件 | 清单中的 42–64 GB 显存仍为待确认估计；仓库无目标机配置、GPU 型号或驱动清单 | `agent自检.md:7`；`docker-compose.yml` 无 GPU/device 预留 |
| 本地模型 | 未发现权重、tokenizer、量化文件、vLLM/Ollama 服务或启动脚本 | `rg` 全仓仅 README/roadmap 提及 vLLM；`docker ps` 无本地推理服务 |

## 2. 验证命令与结果

### 2.1 隔离单元/集成测试

```bash
cd backend
uv run --no-sync pytest -q tests/test_agent_loop.py tests/test_runtime.py \
  tests/test_fault_scenarios.py tests/test_model_adapter.py tests/test_metrics.py \
  tests/test_multiuser_integration.py tests/test_context_engine.py \
  tests/test_memory_eval.py tests/test_verification.py tests/test_backup_restore.py
# 结果：123 passed in 4.52s

uv run --no-sync pytest -q tests/test_access_policies.py tests/test_concurrency_data.py \
  tests/test_knowledge_retrieval.py tests/test_context_integration.py \
  tests/test_models.py tests/test_executions.py
# 结果：41 passed in 5.28s

uv run --no-sync pytest -q tests/test_artifacts_generation.py tests/test_files_acl.py
# 结果：30 passed in 4.81s

uv run --no-sync pytest -q tests/test_scheduler.py tests/test_rate_limit.py
# 结果：11 passed in 0.08s
```

- 合计：**205 passed / 0 failed**；运行时间合计约 14.7 s（不含 pytest 启动）。
- 所有用例均使用 `conftest.py` 的临时数据库与临时存储目录；未连接生产 `data/platform.db`，未写入真实用户数据。
- 失败轨迹：本报告 4 组 pytest **无测试失败**。唯一一次非测试异常为容器内只读元数据脚本首次无输出，原因是 `docker exec` 未加 `-i` 导致 stdin 未传入；加 `-i` 后成功，无业务影响、无数据写入。独立 `online-smoke.md` 另记录一次上游 429（C 轮首跑，`llm_status=failed`、`tool_invocations=0`），人工等待 60 s 后仅重跑 C 轮成功；该 429 不属于本报告测试批次，也不证明平台具备自动退避。

### 2.2 线上模型网关合成 ping（仅网关，不是完整 Agent Run）

在运行中的 `backend` 容器内执行，使用已有 `openai_compatible` Provider 与只读数据库会话；未调用 `commit`，未创建 Execution/Message，未输出 base_url 或密钥：

```python
# 容器内只读脚本要点（实际以 docker exec -i 执行）
cfg = select ModelConfig where name == "opencode-go-deepseek"
resolved = await ModelService(db).resolve(cfg.id)
result = await ModelService(db).chat(
    model_config_id=cfg.id,
    messages=[ChatMessage(role="user", content="Reply with exactly one word: pong")],
    temperature=0.0,
    max_tokens=16,
)
```

观测结果：

| 项 | 值 |
|---|---|
| Provider 类型 | `openai_compatible` |
| 模型名 | `deepseek-v4.1-flash` |
| 端到端耗时 | 2395 ms |
| finish_reason | `stop` |
| usage | prompt 12 / completion 3 / total 15 |
| 回复 | `pong` |

结论：**模型网关链路可用**（`ModelService.resolve → _provider_instance → OpenAICompatibleProvider.chat`）。该验证没有经过 `RuntimeService.run`、工具循环、checkpoint 或事件持久化，**不能作为完整 Agent Run 的线上验证**；完整 Agent Run 仅在隔离测试中以脚本化假模型验证，避免向生产数据库写入。

### 2.3 独立线上 RuntimeService 冒烟（`online-smoke.md`，非本报告作者执行）

独立子任务 `docs/agent-self-check/online-smoke.md` 使用真实 `RuntimeService` + LangGraph + 线上 `opencode-go-deepseek`，在临时 checkpoint、内存 sink、合成用户/会话下完成 3 个场景：固定短回复、第二轮历史记忆、只读 `platform_calculator` 工具闭环；共 4 次执行尝试，首次 C 轮遇到上游 429，等待后**人工重试**成功，未把失败计入成功样本。

| 维度 | 该独立实测 | 本报告未验证项 |
|---|---|---|
| 模型入口 | 线上 `openai_compatible`，真实 `RuntimeService.stream_chat` | 本地模型权重/本地推理后端 |
| 范围 | RuntimeService → 模型/工具循环；临时 checkpoint、内存事件 | FastAPI 路由、JWT/RBAC、ExecutionService 持久化、SSE |
| 轨迹 | C 轮断言 `tool_call_started → tool_call_completed → message_completed` | 本地模型轨迹、完整轨迹导出审查、多路径等价性 |
| 429 | 上游限流实测；平台无自动退避，人工重试 | 429/5xx 自动退避与预算计数 |
| 生产写入 | 0（只读 DB 路径 + 临时 checkpoint） | 生产端到端验收 |

因此 P30 仍为“未实现本地模型 E2E”，P33 可引用该独立冒烟作为**线上单链路轨迹证据**，但不能替代本地模型与完整 HTTP 端到端验证。

## 3. 测试覆盖矩阵（本次实际运行）

本次同时以隔离临时 DB 验证了 Agent 入口：`POST /executions → ExecutionService.create_execution → scheduler → RuntimeService`（`tests/test_executions.py`、`tests/test_multiuser_integration.py`），模型使用脚本化假模型，未连接线上模型、未写入生产库。

| 测试文件 | 用例数 | 覆盖的题号/分支 | 结果 |
|---|---:|---|---|
| `tests/test_agent_loop.py` | 41 | P29 直接回答、多工具、截断、预算、重复调用、取消子调用、上下文压缩、计划、引用、空响应 | 通过 |
| `tests/test_runtime.py` | 16 | P29/P32 审批、恢复、max_iterations、截断事件、空响应重试、知识引用 | 通过 |
| `tests/test_fault_scenarios.py` | 8 | P32 无效参数、重启恢复、审批取消、工具结果重放、上下文预算、无进展 | 通过 |
| `tests/test_model_adapter.py` | 5 | P32 非 JSON/非 SSE/空流/usage 解析 | 通过 |
| `tests/test_metrics.py` | 6 | P24 指标聚合、窗口过滤、无数据返回 null | 通过 |
| `tests/test_multiuser_integration.py` | 5 | N04 队列满 409、排队超时、跨用户记忆隔离、配额 | 通过 |
| `tests/test_context_engine.py` | 21 | P18/P20 预算公式、来源限额、去重、报告结构、token 估算 | 通过 |
| `tests/test_memory_eval.py` | 3 | N03/P31/P35 临时库评估、跨用户泄漏、阈值可配置 | 通过 |
| `tests/test_verification.py` | 6 | P29/P33 验证失败回退、重试用尽、禁用验证 | 通过 |
| `tests/test_backup_restore.py` | 12 | N05 备份清单、校验和、恢复往返、篡改拒绝 | 通过 |
| `tests/test_access_policies.py` | 2 | N01/P34 ABAC 允许/拒绝/超管 | 通过 |
| `tests/test_concurrency_data.py` | 2 | N01/P34 并发创建/上传独立持久化 | 通过 |
| `tests/test_knowledge_retrieval.py` | 11 | N04 检索、引用、权限范围 | 通过 |
| `tests/test_context_integration.py` | 5 | P18 上下文装配与预算集成 | 通过 |
| `tests/test_models.py` | 3 | N01 模型 Provider/配置生命周期、URL 变更清空密钥 | 通过 |
| `tests/test_executions.py` | 18 | P29/P32 执行事件、取消、预算恢复、停机取消、审批竞态 | 通过 |
| `tests/test_artifacts_generation.py` | 24 | P34 真实文件生成、内容断言、失败重试、恢复、事件重放 | 通过 |
| `tests/test_files_acl.py` | 6 | P34 文件 ACL、配额、路径穿越/符号链接 | 通过 |
| `tests/test_scheduler.py` | 9 | P24 并发上限、FIFO、队列满、取消释放槽位 | 通过 |
| `tests/test_rate_limit.py` | 2 | N01 滑动窗口限流 | 通过 |

未运行/不覆盖：真实本地模型 E2E、断网启动、压力/吞吐、GPU OOM、多客户端同 Session 冲突、重复提交幂等、迁移 downgrade。不得用上述 205 个通过用例推断这些能力已通过。

## 4. 逐项回答

### 4.1 本地离线模型能力与硬件适配（L）

| 编号 | 状态 | 源码证据（路径:行号/函数） | 实际实现、调用链与问题 | 建议 | 优先级 | 验证证据 |
|---|---|---|---|---|---|---|
| L01 | 无法确认 | `docker-compose.yml:5-60`（backend 无 `gpus`/device 预留）；`backend/app/core/config.py:175-181`；`backend/app/infrastructure/model_gateway/openai_compatible.py:23` | 目标机 GPU 型号、单卡容量、卡数、RAM、CPU、磁盘、驱动、推理后端均未写入仓库或部署清单；当前 Compose 只描述容器与模型 endpoint，没有 GPU 直通。实际调用链为 `backend → Provider.base_url → 线上适配器`，本机不执行本地推理。仓库唯一“42–64 GB”出现在自检清单，不是部署配置。 | 在目标机执行并归档 `nvidia-smi`、`lscpu`、`free -h`、`df -h`、`docker info`，形成硬件基线；在 Compose/manifest 中显式声明 GPU 与推理后端；未确认前不得宣称可运行某一规模模型。 | P1 | 当前宿主实测（8188 MiB / 14 GiB / 112 GiB 可用），目标机 **V0**；E1+运行观测 |
| L02 | 未实现 | `backend/app/modules/model/models.py:8-30`（无权重/量化/上下文窗口/KV 字段）；`backend/app/core/contracts.py:103-118`（`ModelConfigResolver` 仅采样参数）；`backend/app/modules/runtime/context.py:450-477`（`context_window` 取 `extra`，否则默认 32768） | 没有权重格式、量化方式、KV Cache、批处理、推理并发、Embedding/重排模型显存预算字段，也没有峰值显存实测。`ModelConfig` 的 `extra` 可携带 `context_window`，但当前两个配置的 `extra` 均为空，预算实际使用默认 32768。 | 在模型配置中增加 `context_window/kv_cache/quantization/weight_path` 等受校验字段；在目标机记录峰值显存与并发组合；将默认 32768 改为从后端探测或显式配置。 | P1 | 容器内只读元数据（`extra` 空）+ 源码静态；目标机 **V0**；E2/E3 |
| L03 | 部分实现 | `backend/scripts/seed.py:76-110`（默认 `mock-local`）；`backend/app/modules/knowledge/embeddings.py:32-69`（HashEmbedding 离线）、`:119-138`（可选 OpenAI 兼容 Embedding）；`backend/app/modules/model/service.py:33-36`；`backend/app/core/config.py:91-92` | 默认种子提供离线 mock 与 384 维哈希 Embedding，摘要/记忆抽取可复用同一 `ModelGateway`；但当前生产配置的主模型是线上 `openai_compatible`，不是本地推理。未发现运行时遥测、在线模型权重下载或外部认证依赖；`telemetry_sink` 仅在配置中定义，未被运行时代码消费。Skill 安装按需访问 GitHub，不属于推理链路。 | 明确“离线部署”配置基线：禁止外部 Provider、固定 hash/本地 Embedding、离线 Skill 源；增加断网启动与断网 Run 测试；把“可选联网”与“离线必需”在配置层区分。 | P1 | 源码静态 + 当前部署元数据；断网链路 **V0**；E3（部分） |
| L04 | 未实现 | 无候选模型评测脚本/数据集；`backend/tests/test_model_adapter.py:93-150` 仅验证协议解析 | 仓库没有中文理解、结构化输出、工具选择、参数生成、多轮任务、摘要保真、文件问答的候选模型评测集或报告。本次仅做一次固定合成 ping（`pong`，12/3 token），只能证明连通性，不能证明能力。 | 建立脱敏/合成基准集，按模型记录任务完成、工具正确率、参数合法率、摘要保真、文件问答正确率与延迟；本地模型到位后先跑基线再选型。 | P1 | 线上网关 ping（V3，仅连通性）；能力评测 **V0**；E1/E3 |
| L05 | 部分实现 | `backend/app/modules/tool/service.py:780-804 _validate_arguments`；`backend/app/modules/runtime/graph.py:538-563`（截断检测）；`backend/app/infrastructure/model_gateway/openai_compatible.py:248-257 _parse_arguments`；`backend/app/core/policy.py:109-130` | 弱模型输出先经 JSON 解析；非法 JSON 变为 `{"_raw": ...}`，`_validate_arguments` 直接拒绝并返回可操作提示；Schema 使用 `Draft202012Validator`；`finish_reason=length`/`_raw` 会发 `model_output_truncated` 事件。没有自动参数修复器，也没有“截断禁止完成”的状态机保证；工具权限与审批由确定性 `decide_tool_call` 决定，不依赖模型自觉。 | 增加一次确定性的安全修复（仅类型/枚举/默认值），记录修复前后；把 `truncated` 写入状态并阻止 `completed`；对弱模型增加失败样本回归。 | P2 | 源码 + `tests/test_fault_scenarios.py:108`（无效参数不触达 handler）、`tests/test_agent_loop.py:210`/`test_runtime.py:767`；V2 |
| L06 | 部分实现 | `backend/app/core/contracts.py:173-178 AgentModelSettings`；`backend/app/modules/execution/service.py:156-168`（单次执行覆盖模型）；`backend/app/modules/workflow/engine.py:516-524`（工作流节点 `model_config_id`）；`backend/app/modules/execution/service.py:1523-1535`（标题/记忆抽取复用快照模型）；`backend/app/modules/runtime/context.py:450-477` | 支持按 Agent 绑定模型、按执行覆盖模型、按工作流节点指定模型，属于“配置路由”；没有按任务难度/能力自动分级路由，也没有主模型/摘要模型/Embedding 模型同卡驻留或切换成本实测。摘要与记忆抽取默认复用 Agent 模型。 | 先以显式配置路由满足离线需求；若引入自动路由，必须用同一任务集对比质量/延迟/显存，并保留人工覆盖。 | P2 | 源码静态 + `test_model_adapter.py`、`test_models.py`；多模型驻留 **V0**；E2/E3 |
| L07 | 部分实现 | `backend/app/modules/runtime/graph.py:302-321`（迭代上限）、`:538-563`（截断）、`:598`（空响应一次重试）、`:892`（重复调用门禁）、`backend/app/modules/runtime/context.py:711-763`（压缩）、`backend/app/core/config.py:149/154` | 已实现的减少无效往返手段：上下文压缩、工具结果 20k 截断、相同签名第 3 次拒绝、token 预算、迭代上限、空响应一次纠偏。没有量化这些手段减少了多少次模型调用或提升了多少任务成功率；重复门禁仅按签名，可能误杀合法轮询。 | 在基准任务上对比“开启/关闭压缩、重复门禁、截断”的调用次数与成功率；把只读轮询与写操作区分。 | P2 | 源码 + `test_agent_loop.py:1198/1223/1257/1289`；效果 **V0**；E3 |
| L08 | 部分实现 | `backend/app/core/config.py:142-155`；`backend/app/modules/execution/scheduler.py:96-153`（admit/submit）；`backend/app/modules/execution/service.py:261-301`（排队超时）；`backend/app/modules/runtime/context.py:395-410/766-800`（token 预算与压缩） | 资源不足时可排队（全局 8、单用户 2、单 Agent 默认 4、队列 20）、排队 1800 s 超时、上下文压缩、token 预算与整体超时；模型错误按失败结束。没有 GPU 显存探测/OOM 识别，也没有“降低并发/缩减上下文”之外的自动降级；不会未经许可切到云端。 | 增加显存/OOM 错误分类与排队/降级策略；把模型后端健康状态纳入调度；为 OOM 写故障注入测试。 | P2 | 源码 + `test_multiuser_integration.py:142/181`、`test_scheduler.py`；OOM **V0**；E3 |
| L09 | 未实现 | 无模型/量化/上下文/并发组合的基准脚本或结果；仅 `backend/scripts/memory_eval.py`（记忆质量评估） | 没有记录峰值显存、首 token 延迟、tokens/s、任务成功率、工具正确率、摘要保真率的矩阵；`profile_experiment.py` 是用户画像实验，不涉及模型性能。 | 建立 `benchmarks/` 任务集与运行器，固定硬件/模型/量化/上下文/并发，输出可比较报告；至少覆盖冷启动与热启动。 | P1 | 仓库检索无结果；**V0**；E0/E1 |
| L10 | 部分实现 | `backend/app/modules/runtime/checkpoint.py:32-60`；`backend/app/modules/execution/service.py:1097-1128 recover_stale_executions`；`backend/Dockerfile:15`；`backend/entrypoint.sh:4` | 有 SQLite checkpoint 与重启后“标记失败但可恢复”的路径，`tests/test_fault_scenarios.py:149`、`test_runtime.py:413` 覆盖；前端构建产物在镜像内。没有断网启动/断网运行测试；Docker 构建 `uv sync --frozen` 仍需要包源或完整缓存，未验证离线安装。 | 在无外网网络命名空间中执行启动、迁移、mock Run、备份恢复；提供离线 wheel/镜像包与校验清单。 | P1 | 重启恢复 V2；离线启动/安装 **V0**；E3 |

### 4.2 测试、评估、部署与维护（N）

| 编号 | 状态 | 源码证据（路径:行号/函数） | 实际实现、调用链与问题 | 建议 | 优先级 | 验证证据 |
|---|---|---|---|---|---|---|
| N01 | 部分实现 | `backend/tests/`（63 个测试文件）；`backend/pyproject.toml:43-50`；`Makefile:12-14` | 存在单元/集成测试，本次实跑 205 个用例全部通过，覆盖 Loop、预算、审批、恢复、权限、并发队列、备份恢复。缺少真实模型 E2E、断网、压力/吞吐、OOM、多客户端冲突、重复提交幂等测试；没有全量套件在 CI 中执行。 | 把本次子集固化为 CI 必跑；增加断网、压力、OOM、重复提交专项；对真实本地模型建立独立 E2E 工作流。 | P2 | 205 passed（V2）；E4 |
| N02 | 已实现 | `backend/app/infrastructure/model_gateway/mock.py:1-120`；`backend/tests/test_runtime.py:86-220 FakeModel`；`backend/tests/test_agent_loop.py` | 使用脚本化 `FakeModel`/`MockModelProvider` 固定响应，覆盖直接回答、多工具、截断、模型异常、预算耗尽、审批、取消、恢复与事件顺序；测试不依赖网络模型。 | 保持；补充更多“弱模型非法 JSON/重复参数”脚本样本。 | P3 | 123 个相关用例通过；V2；E4 |
| N03 | 未实现 | 无真实本地模型基准任务集；`backend/tests/test_model_adapter.py` 仅协议测试 | 没有使用真实本地模型做回归，也没有同时评价任务完成、事实准确、工具正确、成本与耗时；本次线上 ping 不构成模型能力基准。 | 建立脱敏基准集与评分脚本；本地模型到位后用固定配置跑基线并纳入回归门禁。 | P1 | 仅网关 ping（V3，连通性）；本地模型 **V0**；E1 |
| N04 | 部分实现 | `backend/tests/test_context_engine.py:261-300`（去重/限额）；`tests/test_knowledge_retrieval.py`；`tests/test_multiuser_integration.py:215`；`tests/test_fault_scenarios.py:282`；`tests/test_executions.py:690` | 已有摘要/压缩结构测试、知识引用与权限测试、跨用户记忆隔离、工具结果重放不重复副作用、停机取消保留结果。缺少“摘要遗漏率/引用准确率”的专项断言，缺少同账户多客户端同时写同一 Session/文件的冲突测试，缺少重复提交（同一请求重试）幂等测试。 | 增加摘要保真对照（抽取要点命中/遗漏）、多客户端并发冲突、请求幂等键与重复提交测试。 | P2 | 上述用例通过；缺口 **V0**；E3/E4 |
| N05 | 部分实现 | `backend/pyproject.toml` + `backend/uv.lock`；`frontend/package-lock.json`；`backend/Dockerfile:15`；`backend/entrypoint.sh:4`；`docker-compose.yml:45-50`；`backend/scripts/backup.py:183`、`restore.py:283` | 依赖有锁文件，镜像构建使用 `uv sync --frozen`，启动执行 `alembic upgrade head`，Compose 有 `/health` 健康检查；SQLite+文件备份/恢复有 SHA256 manifest、路径穿越校验与失败标记，12 个测试通过。未验证离线安装、迁移 downgrade/回滚、升级后兼容性；启动只升级不回滚。 | 增加离线构建与安装验证；对每个迁移写 upgrade/downgrade 测试；发布前执行备份→升级→冒烟→回滚演练。 | P2 | 备份恢复 12 passed（V2）；离线安装/回滚 **V0**；E3/E4 |
| N06 | 未实现 | `backend/app/modules/execution/metrics.py`；`backend/app/modules/execution/schemas.py:200-217`；`README.md:380-389` | 只有运行时指标字段与配置默认值，没有可验收的 SLO/SLA：未定义成功率、P95 延迟、并发吞吐、恢复成功率、容量上限及分母/样本量；README 明确当前为单进程 Runner、限流为内存实现。 | 定义分层 SLO（API、Run、工具、检索）与容量边界；用真实样本统计并标注分母；压测后固化验收阈值。 | P2 | 源码 + README；SLO 证据 **V0**；E1/E2 |

### 4.3 本地模型与性能专项（P21–P27）

| 编号 | 状态 | 源码证据（路径:行号/函数） | 实际实现、调用链与问题 | 建议 | 优先级 | 验证证据 |
|---|---|---|---|---|---|---|
| P21 | 部分实现 | `backend/app/modules/model/models.py:8-30`；`backend/app/core/contracts.py:103-118`；`backend/app/modules/runtime/context.py:450-477` | 记录了 Provider 类型、模型名、采样参数、`supports_tools/streaming/json` 与 `extra`；没有 GPU、显存、量化、上下文长度、推理后端、并发配置字段。实际预算链：`ModelService.resolve → ModelConfigResolver → model_profile_from_resolver`，`context_window` 缺省 32768。当前模型配置 `extra` 为空。 | 将硬件/后端/模型版本/量化/上下文/并发纳入模型配置或部署清单，启动时校验；预算使用真实上下文窗口。 | P1 | 容器内元数据（V3）+ 源码；E3 |
| P22 | 未实现 | 无按能力拆分的评测；`backend/tests/test_model_adapter.py:125` 仅覆盖流式解析 | 没有分别测试主任务推理、工具选择、参数生成、摘要、文件检索与最终回答，也没有弱模型失败样本集；现有测试使用脚本化假模型，无法反映真实模型分布。 | 建立分能力任务集与失败样本库；记录每类任务的通过率、工具调用正确率、参数合法率。 | P1 | **V0**；E0/E1 |
| P23 | 未实现 | 无单模型 vs 多模型路由对比脚本/结果；`backend/app/modules/workflow/engine.py:516-524` 仅有节点级配置 | 未比较单模型与本地多模型路由的质量、延迟、显存与切换成本；没有多模型常驻的实测数据。 | 先做单模型基线；仅在有对比数据时引入路由；记录模型加载/卸载与显存峰值。 | P2 | **V0**；E1 |
| P24 | 部分实现 | `backend/app/modules/runtime/graph.py:475-509`（LLMCall 记录）；`backend/app/modules/execution/events.py:112-130`；`backend/app/modules/execution/metrics.py:71-107`；`backend/app/modules/execution/router.py:70` | 指标接口返回运行/排队/最大并发/利用率、首个 LLM 调用耗时均值、执行耗时均值、成功率。实际“首 token 延迟”取的是首个完整 LLM 调用的 `latency_ms` 均值，**不是首 token 时间**；没有 P50/P95、tokens/s、峰值显存、CPU/RAM、并发吞吐、冷/热启动区分。 | 在 Provider 流式回调中记录真正首 token 时间；增加 P50/P95、tokens/s、显存/CPU/RAM 采样与冷热启动标签；修正指标命名。 | P2 | `tests/test_metrics.py:128-215` 通过（V2），但只验证聚合值；E3/E4 |
| P25 | 部分实现 | `backend/app/modules/runtime/graph.py:475-509`（模型耗时）；`:1080-1125`（工具耗时）；`backend/app/modules/execution/insights.py`；`backend/app/modules/execution/events.py` | 记录了单次 LLM 调用耗时、工具执行耗时、执行总耗时与 token；没有把队列等待、检索、压缩、持久化分别聚合，也没有瓶颈分析报告；指标窗口内只做均值。 | 在事件/指标中拆分 `queue_wait/retrieval/llm/tool/persist`；输出 P50/P95 与瓶颈排名；基于数据优化。 | P2 | 源码 + `test_metrics.py`；分解报告 **V0**；E3 |
| P26 | 部分实现 | `backend/app/modules/execution/scheduler.py:96-153`；`backend/app/core/config.py:142-155`；`backend/app/modules/runtime/context.py:766-800` | 有并发/队列上限、排队超时、上下文压缩与 token 预算，资源不足时能排队或明确失败；没有评估上下文增长、KV cache、批处理与并发对显存的影响，也没有 OOM 降级策略。 | 在目标机做上下文/并发矩阵，记录 KV/峰值显存；增加 OOM 识别、排队与降载；把结果写入容量基线。 | P2 | 队列/超时 V2（`test_multiuser_integration.py:181`）；显存评估 **V0**；E3 |
| P27 | 无法确认 | `backend/app/modules/knowledge/embeddings.py:32-69`；`backend/scripts/seed.py:76-110`；当前部署 Provider 元数据 | 代码层默认 mock + hash Embedding 可离线；但当前生产配置使用线上 `openai_compatible`，没有断网启动/运行/评估/日志链路验证。日志写数据库，未发现运行时外发遥测；Skill 安装与网页工具是显式可选网络能力。 | 在断网环境执行完整链路（启动、迁移、mock/本地模型、Embedding、记忆评估、日志）；把离线必需组件与可选网络组件列成清单并校验。 | P1 | 当前线上配置（V3 观测）+ 源码；断网 **V0**；E2/E3 |

### 4.4 测试体系与执行轨迹验证（P28–P36）

| 编号 | 状态 | 源码证据（路径:行号/函数） | 实际实现、调用链与问题 | 建议 | 优先级 | 验证证据 |
|---|---|---|---|---|---|---|
| P28 | 部分实现 | `backend/tests/`；`backend/pyproject.toml:43-50`；`Makefile:12-14` | 有可运行单元/集成测试，本次实跑 205 个通过；缺少压力、故障注入（OOM/断网）、真实模型 E2E 与完整回归套件；没有 CI 执行测试。 | 固化测试命令到 CI；增加压力/故障/E2E 分层；记录每层依赖与超时。 | P2 | 205 passed（V2）；E4 |
| P29 | 已实现 | `backend/tests/test_runtime.py:246/284/317/369/767/836`；`backend/tests/test_agent_loop.py:210/611/644/702/752/1198/1223/1493`；`backend/tests/test_executions.py:321/480/542/690` | 脚本化模型覆盖直接回答、多工具、多轮、截断、模型异常、预算耗尽、取消、审批、恢复；断言事件与工具调用顺序，不依赖网络。 | 保持；补充“同一响应多个截断工具参数”和“审批恢复后重复副作用”边界。 | P3 | 123 passed（V2）；E4 |
| P30 | 未实现 | 无本地模型 E2E；本报告仅 `ModelService.chat` 网关 ping；独立 `online-smoke.md` 覆盖 `RuntimeService` + 线上模型 3 场景 | 没有用真实**本地**模型跑完整 Agent Run。独立 `online-smoke.md` 已证明线上模型可驱动 RuntimeService 的单轮、多轮历史与只读工具闭环，并记录一次上游 429；但它不经过 FastAPI/RBAC/ExecutionService/SSE，也不是本地权重，不能算本地模型 E2E 或正常用户端到端。 | 本地权重就绪后，用固定任务集跑 `POST /executions` 全链路，校验事件、工具、产物与状态；线上冒烟保留为对照而非替代。 | P1 | 网关 ping V3；独立线上 RuntimeService 冒烟 V3；本地 Agent E2E **V0**；E1/E3 |
| P31 | 未实现 | `backend/scripts/memory_eval.py:622-680`（仅记忆合成评估）；无多文件/长上下文/文件生成/多用户并发基准集 | 只有记忆抽取/检索的合成用例（`EXTRACTION_CASES`/`RETRIEVAL_QUERIES`），没有覆盖简单问答、多文件分析、跨会话文件知识、长上下文、文件生成、多用户并发的基准集。 | 建立分层合成基准集与评分器；所有样本脱敏/合成，禁止真实业务数据。 | P1 | `test_memory_eval.py` 3 passed；其他场景 **V0**；E3/E4（仅记忆） |
| P32 | 部分实现 | `backend/tests/test_agent_loop.py:479`（工具超时）；`tests/test_fault_scenarios.py:108`（无效参数）、`:149`（重启恢复）、`:282`（重放副作用）；`tests/test_model_adapter.py:93-150`（模型非 JSON/空流）；`tests/test_executions.py:542/690`（停机取消/结果保留）；`docs/agent-self-check/online-smoke.md`（线上 429） | 已覆盖工具超时、无效参数、模型服务异常、进程重启后的可恢复标记、工具结果重放不重复副作用；独立冒烟实测一次上游 429，平台未自动退避，由人工等待后重试成功。仍缺少显存不足/OOM、重复提交幂等、429/5xx 自动退避与预算计数测试；重启恢复只标记失败，不自动续跑。 | 增加 OOM/429/5xx 故障注入与自动退避（计入预算）；增加幂等键与重复提交测试；明确重启后自动恢复策略与去重。 | P1 | 上述用例通过（V2）；429 线上实测（V3，人工重试）；OOM/重复提交 **V0**；E4（部分） |
| P33 | 部分实现 | `backend/tests/test_runtime.py:284-368`（工具调用/审批事件）；`tests/test_agent_loop.py:1493`（并行顺序）；`tests/test_executions.py:219/288`（SSE 事件）；`backend/app/modules/execution/events.py:193 replay_events`；`docs/agent-self-check/online-smoke.md`（线上真实轨迹） | 测试断言了工具名、参数、结果、事件类型与顺序，部分检查停止原因；独立 `online-smoke.md` 在线上模型 C 轮断言 `tool_call_started → tool_call_completed → message_completed`，是唯一真实模型轨迹样本（3 场景/4 次尝试，含 1 次 429）。仍没有完整轨迹导出后的人工/自动审查，未验证“多种正确路径”等价性，也没有本地模型轨迹。 | 增加轨迹导出（脱敏 JSON）与审查脚本；对同一任务允许的多种路径做集合断言；补充本地模型失败轨迹。 | P2 | 源码 + 上述测试（V2）；线上单链路轨迹（V3，样本 3）；本地/完整轨迹审查 **V0**；E3/E4 |
| P34 | 部分实现 | `backend/tests/test_artifacts_generation.py:118/379/408/434`（真实文件内容/格式）；`tests/test_files_acl.py:183/308`（ACL/路径穿越）；`tests/test_verification.py`（状态） | 对文件生成、表格公式、PDF/DOCX 渲染、ACL、路径穿越、状态转换使用确定性断言；语义质量仅 `memory_eval` 的阈值评估，未对最终回答做经校准的本地评估模型或人工标准。 | 文件/权限/状态继续用确定性断言；语义质量建立人工 rubric 或本地校准评估器，记录一致性。 | P2 | 30 个用例通过（V2）；语义质量 **V0**；E4/E3 |
| P35 | 部分实现 | `backend/scripts/memory_eval.py:622-680`（`fixtures` 计数、临时库、阈值）；`tests/test_memory_eval.py:17-77`；`docs/agent-self-check/online-smoke.md`（场景/尝试/token 计数） | `memory_eval` 报告记录样本数、阈值、临时库标记与通过状态；独立线上冒烟记录 3 场景、4 次尝试、成功/失败调用与 token，但仍是单次样本。两者都没有记录随机种子（当前为脚本化确定性网关）、重复次数与失败案例归档；线上冒烟记录了模型配置，但没有重复运行统计。 | 报告增加 `model/config/seed/repeats` 字段与失败样例；对同一配置重复 N 次统计稳定性。 | P2 | 3 passed（V2，仅记忆评估）；线上冒烟 3 场景（V3，未重复）；E4（部分） |
| P36 | 未实现 | `.github/workflows/push-notify.yml`（仅 ntfy 通知）；`Makefile:12-14`；无 CI 测试工作流 | 没有自动化回归门禁：Loop/Prompt/Skill/工具/模型版本变更后不会自动重跑关键任务；现有 GitHub Actions 只推送通知，不执行测试。 | 增加 CI：lint + 核心 pytest + 备份恢复 + 合成基准；模型/提示/Skill 变更触发对应回归；失败阻断合并。 | P1 | 工作流源码（V1）；门禁 **V0**；E1/E2 |

## 5. 关键缺口与未验证项

| 级别 | 缺口 | 影响 | 证据 |
|---|---|---|---|
| P1 | 目标硬件与本地推理后端未确认；当前宿主仅 8 GiB 显存 | 无法证明 42–64 GB 目标机可运行目标模型；容量规划失真 | L01、L02、P21、P26 |
| P1 | 无真实本地模型能力/性能基准；仅有网关 ping 与独立线上 RuntimeService 冒烟 | 无法判断弱模型工具选择、参数生成、摘要与文件问答 | L04、L09、N03、P22、P30 |
| P1 | 离线链路未验证，当前主模型为线上 Provider | “本地离线运行”目标缺少运行证据 | L03、L10、P27、N05 |
| P1 | 无 CI 回归门禁；无 OOM/重复提交/多客户端冲突测试 | 变更可能静默破坏 Loop/预算/恢复 | N01、N04、P32、P36 |
| P2 | 指标缺少真正首 token、P50/P95、tokens/s、显存/CPU/RAM、冷热启动 | 性能优化缺基线，无法量化收益 | P24、P25、P26 |
| P2 | 指标命名“首 token 延迟”实际为完整调用耗时 | 监控口径误导 | P24 |
| P2 | 截断只发事件、不改变完成状态；重复门禁仅按签名 | 截断答案可能被标完成；合法轮询可能被误杀 | L05、L07 |

## 6. 复核说明

- 所有状态均以“源码存在 + 调用链 + 本次可复现验证”三者分别标注；仅配置/文档存在的能力未标“已实现”。
- 本次未连接生产数据库执行写操作；容器内模型元数据与 ping 使用只读会话，未调用 `commit`。
- 线上 API 仅用于模型网关连通性验证；完整 Agent Run 的线上验证会写入 Execution/Message，按安全约束未执行。
- 未安装依赖（`uv run --no-sync`），未修改源码/配置/迁移/测试。
- 复核时优先核对：`backend/tests/conftest.py` 隔离是否仍成立、`metrics.py` 首 token 口径、`model_profile_from_resolver` 默认 32768、`Dockerfile` 离线构建依赖、`.github/workflows` 是否新增测试门禁。
