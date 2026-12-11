# W1 — 长期记忆 `agent:legacy` 归属迁移

日期：2026-12-10 · 范围：`user_memories` 的 `agent_id`/`scope_key` 回填 · 未改应用代码、权限、Qdrant、generation，未重启容器

## 结论

- 47 条 `scope=agent, agent_id=NULL, scope_key='agent:legacy'` 全部有可验证来源，**无一遗留**。
- 归属：`37b2909b…`（4 条）、`b8c0bf9f…`（10 条）、`71612739…`（33 条），均属于同一用户 `78c6c8f8…`。
- 迁移只写 `agent_id` 与 `scope_key`；`user_id`、`scope`、`status`、`workspace_id`、content、fingerprint、revision、`content_version`、`index_status`、`updated_at` 全部逐行核对未变。
- 应用后 52 条 active 全部为精确 agent 作用域；conflicted 1 条、deleted 39 条未动。
- SQLite 关键词召回已按新归属生效（25 项真实代码路径检查通过）；Qdrant 仍有 47 个旧 payload（`agent_id=null`, `scope_key=agent:legacy`），需 W2 重索引后语义召回才一致。

## 恢复依据（为什么是“确定”而不是猜测）

每条记录同时满足：

1. `conversation_id` 指向的会话存在，且 `conversations.user_id == user_memories.user_id`（无跨用户搬运）。
2. 会话有 `agent_id`，`agents` 表存在该 Agent（均为 `published`，owner 为同一用户）。
3. 该会话**全部** `agent_executions` 的 `agent_id` 唯一且等于 `conversations.agent_id`，`user_id` 全部等于记忆 owner。
4. 该会话 `messages.execution_id` 关联的执行 Agent 与该会话 Agent 一致。
5. 记忆写入时间距该会话某次执行完成 ≤ 3.4 秒（47 条实测最大 3.36 秒），且不早于会话创建时间。
6. `source_session_id == conversation_id`。
7. 目标 `(user_id, scope_key, fingerprint)` 无既有行冲突（47 条均无）。

代码侧交叉验证：抽取任务 `handle_conversation_memory_extract` 以 `execution.agent_id` 调用 `MemoryService.extract_and_store`（`backend/app/modules/runtime/memory_jobs.py`），运行时以 `snapshot.agent_id` 读取记忆（`backend/app/modules/runtime/service.py:475`），因此“会话执行 Agent”就是写入 Agent。

### 逐会话证据

| 会话 | 标题 | 会话 Agent（名称） | 记忆数 | 执行次数 | 执行 Agent 数 | 最大最近完成偏差 |
|---|---|---|---|---:|---:|---:|---:|
| `f872f2ca…` | 企业财务审计分析助手介绍 | `37b2909b…`（3asdfasdf） | 4 | 3 | 1 | 1.98 s |
| `27957042…` | 企业财务审计分析助手功能介绍 | `b8c0bf9f…`（test1） | 10 | 5 | 1 | 3.30 s |
| `1b8d07ff…` | 无法生成可下载文件 | `71612739…`（test5） | 2 | 1 | 1 | 1.85 s |
| `a0f6d664…` | 支持文件格式与生成条件 | `71612739…`（test5） | 12 | 7 | 1 | 3.30 s |
| `2e0fd515…` | 无法访问本机目录 | `71612739…`（test5） | 2 | 1 | 1 | 2.71 s |
| `babee7be…` | 文件生成能力说明 | `71612739…`（test5） | 9 | 5 | 1 | 3.36 s |
| `c7307d24…` | 新会话测试 | `71612739…`（test5） | 2 | 2 | 1 | 1.98 s |
| `196340c9…` | 企业财务审计分析助手介绍 | `71612739…`（test5） | 3 | 2 | 1 | 1.84 s |
| `2893f20e…` | 未上传文件无法打开 | `71612739…`（test5） | 3 | 2 | 1 | 2.21 s |

逐条 id、内容摘要、SHA-256、来源与 7 项检查结果见 `memory-legacy-migration-20261210T013226Z.json` 的 `decisions[]`。47 条均为 `classification=certain`；`suspect/unknown/blocked` 均为 0。**未迁移行：无**（因此没有需要保留的问题行）。

## 迁移前后计数

| 指标 | 迁移前 | 迁移后 |
|---|---:|---:|
| `scope_key='agent:legacy'` / `agent_id IS NULL` | 47 | 0 |
| active 总数 | 52 | 52 |
| active `37b2909b…` | 0（4 条 legacy） | 4 |
| active `71612739…` | 0（33 条 legacy） | 33 |
| active `b8c0bf9f…` | 5 | 15 |
| conflicted | 1 | 1（`f2bca608…`，用户 `e562adf0…`，未动） |
| deleted | 39 | 39 |
| `index_status='pending'`（active） | 52 | 52 |

## 执行与校验

```text
# dry run
docker exec enterprise-agent-platform-backend-1 python \
  /host-home/Work/base_agent/enterprise-agent-platform/backend/scripts/memory_legacy_scope_migration.py \
  --db /data/platform.db --report-dir /host-home/.../reports/rag-delivery
  -> {"certain": 47, "suspect": 0, "unknown": 0, "blocked": 0, "migrate": 47, "leave": 0,
      "targets": {"37b2909b…": 4, "71612739…": 33, "b8c0bf9f…": 10}}

# apply（单事务、逐行 guard、行级快照 + 回滚 SQL）
... --apply --timestamp 20261210T013226Z
  -> applied: 47; remaining legacy: 0
     invariants: rows_updated=47, only_target_columns_changed=true,
                 user_id/status/scope/workspace_id/content/fingerprint/revision/
                 content_version/index_status/updated_at unchanged = true

# 幂等复核（再次 dry run）
... --timestamp 20261210T014500Z
  -> {"certain": 0, ...}; result.applied = 0

# 只读功能验证（生产库仅 mode=ro；修改只发生在临时副本）
docker exec -i -e PYTHONPATH=/app enterprise-agent-platform-backend-1 python \
  .../memory_legacy_scope_migration_verify.py --db /data/platform.db \
  --snapshot .../memory-legacy-migration-snapshot-20261210T013226Z.json
  -> checks: 25, failed: 0
```

功能验证覆盖（`MemoryService._retrieve_items` 与 `RetrievalService._keyword_memories` 真实路径，临时库副本）：

- 三个 Agent 各自只看到自己的行：`37b…` 4 条、`b8c…` 15 条、`7161…` 24 条（limit 24 截断）。
- 另一用户 `e562adf0…` 对三个 Agent 的查询均返回 0 条。
- `agent_id=None` 的旧 legacy 读取路径返回 0 条。
- 合成 user/workspace/agent 行矩阵：`share_user` 开启才可见 user 作用域且不跨用户；`share_workspace + 精确 workspace_id` 才可见 workspace，缺 id 或不相关 id 均不可见；跨 Agent 精确隔离。
- `RetrievalService` 的 scope 子句只匹配精确 `agent_id`，从不读取 NULL legacy 桶。

## Qdrant / 重索引（W2）

只读 scroll 结果（collection `user_memories_v1__g20261210011005_b64fbfa7`，active generation）：

- 47 个已迁移 memory id 全部存在点，payload 仍为 `agent_id=null`、`scope_key='agent:legacy'`、`index_version=1`。
- 集合总点数 52，SQLite active 也是 52；即点已存在但 payload 未随本次归属更新。
- 47 行的 `index_status` 仍为 `pending`。

影响：SQLite 关键词召回与 `MemoryService` 的 SQL 作用域过滤已按新归属工作；**语义候选**在 W2 重索引前不会命中这些行（payload agent_id 为 null）。W2 用同一 active generation 重索引即可：点 ID 由 `generation + memory_id + content_version` 决定，content_version 仍为 1，upsert 会原位覆盖 payload，不会产生重复点。

## 回滚

- 快照：`memory-legacy-migration-snapshot-20261210T013226Z.json`（迁移前 47 行全字段）、`memory-legacy-migration-after-20261210T013226Z.json`（迁移后）。
- 回滚清单：`memory-legacy-migration-rollback-20261210T013226Z.sql`，逐行带 `content_version`/`revision`/`status` 栅栏，仅在归属被证伪时使用；回滚会把行恢复为不可见的 legacy 状态。

## 风险与边界

1. Qdrant payload 仍是旧值；W2 重索引前语义召回对 47 条缺失（关键词/SQL 召回已恢复）。
2. `index_status` 仍为 `pending`（52 条 active），这是 W2 的状态机职责，本次未入队 job。
3. `source_agent_id` 保持 NULL（不在本任务允许写入的列内，且不参与过滤）；如需展示级回填需另行授权。
4. 本次未改 `user_id`、未开启 `share_user`/`share_workspace`、未删除、未改 conflicted。
5. 迁移依赖会话/执行历史不可变；若未来有人重写 `conversations.agent_id`，本报告的归属结论需重新审阅。
6. 其他 fleet 的未提交改动未触碰；本次仅新增两个脚本与本目录报告/快照。

## 文件

- `backend/scripts/memory_legacy_scope_migration.py`（幂等，默认 dry-run）
- `backend/scripts/memory_legacy_scope_migration_verify.py`（只读验证）
- `reports/rag-delivery/memory-legacy-migration-20261210T013226Z.json`（apply 报告 + 证据表）
- `reports/rag-delivery/memory-legacy-migration-snapshot-20261210T013226Z.json`
- `reports/rag-delivery/memory-legacy-migration-after-20261210T013226Z.json`
- `reports/rag-delivery/memory-legacy-migration-rollback-20261210T013226Z.sql`
- `reports/rag-delivery/memory-legacy-migration-20261210T014500Z.json`（幂等空跑）
- `reports/rag-delivery/memory-legacy-migration-verify-20261210T014342Z.json`
