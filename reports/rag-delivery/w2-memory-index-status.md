# W2 — 长期记忆 index_status ↔ Qdrant generation 回填（阶段一）

日期：2026-12-10 · 状态：阶段一完成，未触碰运行库/Qdrant

## 问题结论

- 运行库中 `user_memories` 的 `index_status` 只有 `memory_index` durable job 的 handler
  （`backend/app/modules/memory/jobs.py:handle_memory_index_job`）会在 upsert 后置
  `indexed`。`MemoryIndexer.rebuild/index_memories` 只写 Qdrant，因此 generation
  rebuild 之后 52 条 active 记忆的 SQL 侧仍为 `pending`。
- 竞态：handler 的 upsert 走 `RetrievalMemoryIndex` 的独立 session，状态更新在另一
  session/事务里；rebuild 路径完全绕过该更新。并发编辑时只靠 handler 的
  `content_version` 条件兜底，rebuild 无任何栅栏。
- 另有风险：对已 `active` 的 generation 跑 rebuild 失败时，原实现会调用
  `generations.fail()`，把线上正在使用的 generation 标成 `failed`。

## 修复

1. `MemoryIndexer.index_memories`（`backend/app/modules/retrieval/indexer.py`）
   - Qdrant 全部 upsert/delete 成功后，用一条 `UPDATE ... WHERE status='active' AND
     (id, content_version, revision) IN (...)` 置 `index_status='indexed'`。
   - 栅栏：`status='active'`、`content_version`、`revision`。并发编辑/删除后不匹配，
     行保持 `pending`/`deleted`；`conflicted` 既不被选中也不会被匹配；失败时不更新，
   保持 `pending` 可重试。
   - 因此 rebuild、`memory_index` job（经 `RetrievalMemoryIndex.upsert`）共用同一个
     状态迁移点；handler 原更新保留为自定义 index 实现的兜底，语义一致且幂等。
   - `MemoryIndexer.rebuild` 记录入口时的 `was_active`；失败时不再把 active
     generation 置 `failed`，只记录 warning 并抛出，行保持 pending 可重跑。
2. 可重入回填入口（`backend/app/modules/retrieval/jobs.py`）
   - 新增 `enqueue_memory_index_rebuild(db, generation_id=None, user_id=None)`：
     默认解析 active memory generation；幂等键含该 generation 的**已终态** rebuild
     次数（`n{completed+1}`），因此进行中的回填会复用同一 job，成功/失败后可再次
     入队。复用既有 `index_rebuild` durable job，不在请求内联长任务。
3. `backend/scripts/backfill_memory_index.py`
   - `--dry-run` 打印目标 generation 与 `(status,index_status,count)` 分布；
   - 默认入队并提交、`wake_jobs()`；`--wait` 轮询到终态并打印 job result +
     回填后的分布；`--user-id` 可限定单用户。
4. 测试 `backend/tests/test_memory_index_backfill.py`（5 条，临时 SQLite + FakeQdrant）
   - rebuild 置 indexed、conflicted 保持 pending 且无 Qdrant 点、重复 rebuild 幂等；
   - 单点 upsert 失败后全部保持 pending，重试后 indexed；
   - embed 期间并发版本变更时栅栏拒绝标记，重试索引 v2 并清掉 v1 点；
   - active generation 回填失败不改 generation 状态，重试成功；
   - 回填入队：无 active generation 报错、进行中复用、成功后再次入队新 job、
     knowledge generation 被拒绝。

## 验证命令与结果

```text
cd backend
uv run pytest tests/test_memory_index_backfill.py -q
  -> 5 passed

uv run pytest tests/test_memory_lifecycle.py tests/test_memories_api.py tests/test_retrieval.py -q
  -> 60 passed

uv run pytest tests/test_retrieval_qdrant_live.py tests/test_knowledge_retrieval.py tests/test_durable_jobs.py -q
  -> 32 passed, 5 skipped (live Qdrant 用例按环境 skip)

uv run ruff check app/modules/retrieval/indexer.py app/modules/retrieval/jobs.py \
  scripts/backfill_memory_index.py tests/test_memory_index_backfill.py
  -> All checks passed!

uv run python scripts/backfill_memory_index.py --help
  -> 正常输出
```

阶段一未执行任何 SQL 写入、未调用生产 Qdrant、未重启容器。

## 风险 / 边界

- 回填只覆盖 `status='active'`；1 条 `conflicted` 会保持 `pending`（设计上不允许被
  激活/索引），所以回填后预期 `pending=1`（若还有 archived 行则另计），不是 0。
- `deleted` 行由生命周期置 `index_status='deleted'` 并入队删除；回填不会重新索引。
- 回填与线上增量写入并发时，`index_memories` 会 `mark_incremental_started/finished`，
  双方都幂等；若复用同一 active generation，Qdrant 点 ID 含 content_version，不会互相
  覆盖。
- 本修复只保证“索引成功 → indexed”。若 Qdrant 成功但进程在 SQLite commit 前崩溃，
  行仍为 pending，重跑回填即可收敛（点 ID 幂等）。
- 未改 `permission`、`parsers`、`test_retrieval.py` 与 W1 脚本。

## 阶段二建议命令（等 W1 数据迁移完成后执行）

在部署目录（compose 项目根）：

```bash
# 1) 只读预检：确认 active memory generation 与 pending 分布
docker compose exec backend python scripts/backfill_memory_index.py --dry-run

# 2) 入队 durable 回填并等待（worker 在 backend 容器内运行）
docker compose exec backend python scripts/backfill_memory_index.py --wait --timeout 600

# 3) SQL 复核（预期 active/indexed=52，conflicted/pending=1）
docker compose exec backend python -c \
"import sqlite3;c=sqlite3.connect('/data/platform.db');print(c.execute('select status,index_status,count(*) from user_memories group by 1,2 order by 1,2').fetchall())"

# 4) Qdrant / generation 状态
curl -s -H "Authorization: Bearer <admin-token>" \
  http://127.0.0.1:8000/api/v1/admin/retrieval/status?probe=true

# 5) 召回验证：用真实用户跑一次 memory 语义召回（RetrievalService.search_memories），
#    确认命中 payload content_version 与 SQL 行一致、无 deleted/conflicted 泄漏。
#    可用现有 live 测试：APP_QDRANT_URL=http://127.0.0.1:6333 时
uv run pytest tests/test_retrieval_qdrant_live.py -k memory -q
```

若 3) 仍有 active 行 pending，重复 2)；job 已终态时会生成新的幂等键，可安全重跑。
