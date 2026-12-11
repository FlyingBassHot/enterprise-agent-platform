# RAG 知识索引删除缺陷修复报告

日期：2026-12-10
范围：代码/测试/一次性清理脚本；未部署、未重启、未修改 Qdrant 数据。

## 根因

`index_delete` 任务只调用 `DocumentIngestor.delete_version_index()` 删除 SQL 侧的
`document_chunks` / `embedding_records` / `knowledge_parsed_documents`，从未访问
Qdrant。删除文档时 `KnowledgeService._delete_document_row()` 先提交 SQL 删除，再让
异步任务清理索引；任务不碰向量库，于是 `knowledge_chunks_v1` 中该文档的点永久残留。
版本替换同样只清理 SQL 旧版本。

生产证据：文档 `5e72e815-…` SQL 有 7 个 chunk，Qdrant 有 9 点；多出的 2 点
`document_id=5fa8aa57-5f48-44aa-8005-5d55bfa03e97`，SQL `documents` 已无该行。

## 改动

### `backend/app/modules/retrieval/indexer.py`

新增 `KnowledgeIndexer.delete_document_points(document_id, *, version=None,
generation_id=None)`：

- 过滤器始终包含 `document_id`；
- 传 `version` 时追加 `content_version` 精确匹配，只删该版本；
- 未配置 Qdrant 返回 `{"status": "skipped", "reason": "qdrant_not_configured"}`；
- 无 active knowledge generation 返回 `{"status": "skipped", "reason":
  "no_active_generation"}`；
- 删除成功返回 collection/generation/document_id/version。
- 原 `delete_document()` 保留为兼容包装，内部复用新方法。

### `backend/app/modules/knowledge/document_jobs.py`

`handle_index_delete` 现在：

1. 解析 payload：有 `version` 则版本模式，无 `version` 则整文档模式；
2. 先按 `document_id(+content_version)` 删除 Qdrant 点；Qdrant 失败直接抛出，SQL
   尚未删除，任务重试即可，避免产生新孤儿点；
3. 再删除 SQL：版本模式调用既有 `delete_version_index`；整文档模式枚举该文档所有
   chunk 版本逐一删除（兼容历史多版本残留）；
4. 返回 `status`（`deleted`/`skipped`）、`reason`、`document_id`、`version`、
   `deleted_chunks`、`qdrant` 明细。Qdrant 跳过不影响 SQL 清理，任务仍成功。

重复执行幂等：Qdrant filter delete 对空结果无副作用；SQL 删除后版本枚举为空，计数为 0。

### `backend/tests/test_index_delete.py`

使用真实临时 SQLite 库 + `FakeQdrant`：

- 删除文档：SQL chunks/embeddings → 0，Qdrant 该文档点 → 0，其他文档点保留；同一
  job 重复执行不报错且 `deleted_chunks=0`；
- 替换版本：payload `version=2` 只删 v2 点与 SQL v2 chunk，v3 点/SQL 保留；
- 无 active generation：Qdrant 点保留，SQL 清理完成，返回 `skipped` +
  `no_active_generation`；
- Qdrant 未配置：返回 `skipped` + `qdrant_not_configured`，SQL 清理完成。

### `backend/scripts/cleanup_orphan_knowledge_points.py`

一次性清理工具，默认 dry-run：

- 默认目标 `5fa8aa57-5f48-44aa-8005-5d55bfa03e97`；`--document-id` 指定单文档；
- `--scan` 滚动 active knowledge generation 的物理集合，按 `document_id` 分组并与
  SQL `documents` 比对，只报告 SQL 不存在的分组；
- 只访问 active knowledge generation，不触碰 memory 集合；
- `--apply` 才按 document_id filter 删除，并输出扫描点数、目标文档/点数、版本、
  样例 point id；
- 目标文档仍存在于 SQL 时，`--apply` 需显式 `--force`，避免误删在线文档；
- 本地无 `APP_QDRANT_URL` 时直接返回错误 JSON，不连接任何库。

## 验证

在 `backend/` 下执行（未连接生产 Qdrant/SQL）：

```bash
uv run pytest tests/test_index_delete.py -q
# 4 passed

uv run pytest tests/test_index_delete.py \
  tests/test_knowledge.py::test_delete_document_removes_search_results \
  tests/test_rag_ingestion.py::test_document_job_handlers_are_registered_and_ingest \
  tests/test_rag_ingestion.py::test_service_delete_releases_document_ref_once -q
# 7 passed

uv run pytest tests/test_personal_knowledge.py::test_upload_and_delete_use_the_durable_outbox \
  tests/test_personal_knowledge.py::test_reprocess_keeps_old_version_until_promotion -q
# 2 passed

uv run pytest tests/test_retrieval.py tests/test_memory_index_backfill.py -q
# 26 passed

uv run ruff check app/modules/knowledge/document_jobs.py \
  app/modules/retrieval/indexer.py tests/test_index_delete.py \
  scripts/cleanup_orphan_knowledge_points.py
# All checks passed!

uv run python -m py_compile scripts/cleanup_orphan_knowledge_points.py
# OK

uv run python scripts/cleanup_orphan_knowledge_points.py
# {"status": "error", "error": "APP_QDRANT_URL is empty"} exit=1
# （本地无 Qdrant 配置，脚本未执行任何删除）
```

## 阶段二建议（部署后执行，未在本次执行）

1. 部署本次代码并重启 backend/worker，使新 `index_delete` 生效。
2. 先 dry-run 定位孤儿：

   ```bash
   docker compose exec backend python scripts/cleanup_orphan_knowledge_points.py
   docker compose exec backend python scripts/cleanup_orphan_knowledge_points.py --scan
   ```

   预期默认目标显示 `points=2`，版本为旧文档版本；`--scan` 同一目标。
3. 备份/确认后执行：

   ```bash
   docker compose exec backend python scripts/cleanup_orphan_knowledge_points.py \
       --document-id 5fa8aa57-5f48-44aa-8005-5d55bfa03e97 --apply
   ```

4. 对 active knowledge generation 触发 `index_rebuild`（`POST
   /api/v1/retrieval/generations/{generation_id}/rebuild?wait=true`，superuser）。
   rebuild 以 SQL 当前 7 个 chunk 为 expected，先确认步骤 3 已删除 2 个孤儿点，
   否则 Qdrant count 9 ≠ expected 7，generation 会保持 incomplete。完成后 stats 与
   Qdrant 点数为 7。
5. 复查 `knowledge_chunks_v1` 总点数、`document_id=5fa8aa57…` 过滤结果为 0，并抽查
   文档 `5e72e815-…` 检索正常。

## 风险与边界

- 删除顺序为 Qdrant 先、SQL 后：Qdrant 成功而 SQL 失败时任务重试，重复删除幂等；
  Qdrant 失败时 SQL 保留，避免新增孤儿。
- 无 active generation 时 Qdrant 跳过是设计行为；若此后一直无 active generation，
  残留点需由清理脚本或重建流程处理。
- 清理脚本按 active generation 物理集合工作；不会清理 retired generation 的历史点。
- 本次未连接生产 Qdrant，未执行 `--apply`，未验证真实集合删除结果。
