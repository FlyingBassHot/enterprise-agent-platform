# 第 9 节：长期记忆的写入、维护与并发

调查对象：`backend/app/modules/memory/`（`models.py` / `service.py` / `management_service.py` / `router.py` / `schemas.py`），
写入触发点 `backend/app/modules/execution/service.py`，读取注入点 `backend/app/modules/runtime/service.py` + `runtime/context.py`。
基线：分支 `hil`，HEAD `f387a33`。

**证据分级**：以下全部为**静态阅读确认**（代码 + 迁移文件 + 既有测试断言）。
**未做运行验证**：本机 `backend/data/platform.db` 为 0 字节，真实库在 Compose 卷 `platform-data:/data/platform.db`（`docker-compose.yml:10,38-39`）；
容器镜像内无 `sqlite3` CLI（`docker exec … sqlite3` → `sh: sqlite3: not found`），按只读约束未在容器内执行 Python 读取 schema。

## 9.0 结论总览

| 问题 | 结论 | 一句话 |
|---|---|---|
| 9.1 写入前检索已有记忆 | **未实现** | 抽取只喂本轮 transcript；写入只做 `(user_id, scope_key, sha256(content))` 精确查重。无向量/关键词/主体键 |
| 9.2 重复/补充/冲突/过期分类 | **未实现** | 只有“指纹完全相等”二值判断，无相似度阈值、无冲突标记、无过期 |
| 9.3 ADD/MERGE/UPDATE/SKIP/ARCHIVE/DELETE | **部分实现** | 模型只能提议 ADD；SKIP=指纹命中；UPDATE/DELETE 仅人工 API；MERGE/ARCHIVE 不存在；结构校验弱 |
| 9.4 替换时保留来源/版本/时间 | **部分实现** | 有 `revision`/`updated_at`，无历史表、无 `supersedes`、覆盖时不刷新来源 |
| 9.5 定时/阈值整理任务 | **未实现** | 无调度、无聚类、无去重任务、无归档；`workers/` 为空目录 |
| 9.6 并发防重与丢失更新 | **部分实现** | 唯一索引 + `IntegrityError` 兜底可防重复行；无锁、无重试、无版本检查，元数据是读改写 |
| 9.7 向量索引失败补偿 / 归档退出检索 | **不适用 + 已实现** | 记忆无向量索引（无补偿面）；`status='active'` 过滤使删除/归档下一轮立即失效 |
| 9.8 误删低频信息 / 日志与回滚 | **部分实现** | 无自动整理故无自动误删；人工 `DELETE /memories`（无参数=全清）为批量软删，无审计、无恢复 API |
| 9.9 六个场景推演 | 见 9.9 | a/b/c/d 只追加，旧事实永不失效；e 同文本复活被阻断；f 唯一索引兜底但败者元数据丢失 |

**决定性结论：记忆是“按内容指纹去重的追加日志”，不是会合并、会过期、会冲突消解的知识库。** 见 9.10 的决定性证据链。

写入与读取实际路径（按代码）：

```mermaid
flowchart LR
    A["assistant 完成<br/>execution/service.py:1564"] --> B["create_task 抽取<br/>:1752-1783"]
    B --> C["extract_and_store<br/>memory/service.py:370"]
    C --> D["模型 chat：仅 transcript<br/>:402-416"]
    D --> E["_parse_facts 宽松解析<br/>:649-666"]
    E --> F["逐条 add_fact（各自新 session/commit）<br/>:423-449"]
    F --> G{"指纹完全相同?"}
    G -- 是, active --> H["_refresh_duplicate 只抬 confidence/revision<br/>:327-342"]
    G -- 是, deleted --> I["return False（墓碑）<br/>:327-329"]
    G -- 否 --> J["INSERT 新行<br/>:343-362"]
    K["runtime 检索<br/>service.py:483-522"] --> L["WHERE status='active'<br/>:511-516"]
    L --> M["_rank_hits：同指纹取一<br/>:524-546"]
```

## 9.1 新增候选记忆前是否主动检索同一用户已有记忆

**结论：未实现。** 没有任何“写前召回”。

| 维度 | 实际行为 | 证据 |
|---|---|---|
| 向量检索 | 无。记忆模块不引用任何 embedding/vector 设施；`EmbeddingRecord` 只属于 knowledge | `rg embedding backend/app/modules/memory` 无命中；`knowledge/models.py:107-122` |
| 关键词检索 | 无写前检索。`_relevance`/`_terms` 只在**读**路径使用 | `service.py:136-142`、`service.py:524-546` |
| 结构化主体键 | 无 subject/entity/project 列。唯一“结构化键”是作用域命名空间 + 内容哈希 | `models.py:98-127`、`scope_key_for` `models.py:29-37` |
| 组合条件 | 无。写入查重条件恒为 `user_id = ? AND scope_key = ? AND fingerprint = ?` | `service.py:319-326` |
| 抽取 prompt 是否携带已有记忆 | 否。system prompt 仅规则，user message 仅本轮 `用户/助手` 文本 | `service.py:64-71`、`service.py:393-409` |

副作用：模型无法知道“这条已经存在/这条与已有事实矛盾”，只能凭本轮对话生成最多 3 条自包含陈述（`service.py:419-421`、`_parse_facts` 截断 `[:3]` `service.py:666`）。

## 9.2 是否区分重复/补充/冲突/无关/过期；高相似度是否直接当可合并

**结论：未实现。** 只有“规范化文本的 SHA-256 相等”这一种判定，不存在“相似度”概念。

- 去重键：`fingerprint_for(content)` = `sha256(normalize_content(content).lower())`；`normalize_content` 只折叠空白并截 300 字符（`models.py:58-67`）。
- 判定点：`service.py:320-329`——查到的行只有两种情况：`status == "deleted"` → `False`；否则 `_refresh_duplicate`。没有“相似但不同 → 判断补充/冲突”的分支。
- 相似度阈值：记忆模块中不存在任何阈值常量。全仓阈值只服务知识库检索（`knowledge_relevance_threshold=0.12`、`knowledge_vector_weight=0.7`，`core/config.py:107-113`）与 knowledge 的相邻切片合并（`knowledge/service.py:774-775`），与本模块无关。
- 读路径去重（非写入）：`_rank_hits` 用 `fingerprint_for(row.content)` 作为 dict key（`service.py:541-544`），`_prefer` 先比 confidence 再比作用域窄度（`service.py:633-638`）。这只合并**完全相同**文本的跨作用域副本。
- “无关”也未识别：检索结果不设 relevance 下限，`relevance=0.0` 的命中仍是候选（`runtime/context.py:431-456`，priority=80）。

因此不存在“高向量相似度直接当可合并”的风险，因为根本没有向量相似度；真正的风险是相反方向——**近似重复全部保留**。

## 9.3 ADD/MERGE/UPDATE/SKIP/ARCHIVE/DELETE 支持度

| 动作 | 是否支持 | 执行者 | 证据 |
|---|---|---|---|
| ADD | 是 | 抽取后台任务 / 用户 API | `service.py:343-362`；`router.py:55-71` |
| MERGE | **否** | — | 无任何合并函数；`summary` 字段存在但抽取从不写（`extract_and_store` 不传 `summary`，`service.py:432-447`） |
| UPDATE | 仅人工 PATCH | 用户 API | `management_service.py:239-336`；`router.py:105-122` |
| SKIP | 是（隐式） | 指纹命中 → 返回 False | `service.py:327-342` |
| ARCHIVE | **否** | — | `status` 取值仅 `active`/`deleted`（`models.py:24`），无 archived，也无“降权隐藏” |
| DELETE | 是（软删） | 用户 API / 管理员 API | `management_service.py:338-342`、`571-585`；`router.py:125-131,202-223` |

**模型输出结构校验（弱）**：

- `_parse_facts`：剥 ``` 围栏 → 取第一个 `[` 到最后一个 `]` → `json.loads` → 必须是 list → 只保留 dict → 最多 3 条（`service.py:649-666`）。
- 逐字段兜底：`content` 折叠空白截 300 且长度 <3 丢弃；`kind` 不在 `MEMORY_KINDS` 归一为 `fact`；`confidence`/`importance` 用 `_clamp` 夹到 [0,1]；`suggested_scope` 必须在本次 `allowed` 列表内，否则降级 `agent`（`service.py:423-447`）。
- 没有 pydantic/DTO 校验，没有“content 必须描述用户”的语义校验，没有与已有记忆的一致性校验。
- 解析失败即静默 `return 0`（`service.py:419-421`），模型超时 20s 亦静默（`service.py:402-418`）。

**权限验证（有，且是写路径唯一防线）**：

- `extract_and_store` 先读开关，`write_enabled=False` 直接放弃（`service.py:390-392`）。
- `allowed` 列表由 `share_user` / `share_workspace` + workspace 授权实参决定（`service.py:396-401`）。
- `add_fact` 内**再次**校验：user scope 需 `share_user`，workspace scope 需 `share_workspace` 且必须有 `workspace_id`（`service.py:300-307`）；`enforce_settings=True` 由抽取显式传入（`service.py:446`）。
- workspace 授权在执行前与写前各解析一次，授权被撤销则降级为无作用域写入（`execution/service.py:1568-1580`、`1799-1816`）。

**事务控制（弱）**：`extract_and_store` 的 3 条事实各自在 `add_fact` 内开新 session 并独立 `commit`（`service.py:319`、`339`、`364`），没有批量事务。第 1 条成功、第 2 条抛非 `IntegrityError` 异常时，第 1 条已落库，第 3 条不再尝试，异常被外层兜底吞掉（`execution/service.py:1828-1833`）。

## 9.4 新事实替换旧事实：来源/版本/时间与无法判断的冲突

**结论：部分实现（只有计数器，没有可审计的历史）。**

- 唯一“替换”入口是人工 PATCH：`update_memory` 原地覆盖 `content`、`fingerprint`、`kind`、`confidence`、scope 三元组，`revision += 1`，然后一次 `commit`（`management_service.py:305-336`）。`updated_at` 由 `TimestampMixin.onupdate` 自动刷新（`infrastructure/database/base.py:27-36`）。
- 被覆盖的旧内容**不保留**：没有 `user_memory_history`/`memory_revisions` 表（`ls backend/migrations/versions` 全量核对，无此迁移），也没有 `supersedes_id`/`valid_from`/`valid_to`/`previous_content` 列（`models.py:98-127`）。
- 来源不刷新：`update_memory` 不修改 `source_agent_id` / `source_session_id` / `conversation_id`（函数体内无相关赋值，`management_service.py:322-333`）。即“谁在哪个会话改的”不可追溯。
- `revision` 语义失真：抽取重复命中也会 `revision += 1`（`service.py:571` 在 `_refresh_duplicate` 内被 `service.py:330` 调用），即使内容与元数据都没变。所以 `revision` 是“被观察次数”，不是内容版本；也**没有任何地方用 revision 做乐观并发校验**（无 `WHERE revision = :expected`，全仓 `rg` 无命中）。
- 自动抽取路径从不替换：`add_fact` 只在指纹完全相同时走元数据 bump，否则插入新行（`service.py:319-362`）。
- 无法判断的冲突：**无处理，也无标记**。没有 conflict 字段/事件/日志；抽取完成只 `logger.info("long-term memory selected: %s")` 记录检索结果（`runtime/service.py:518`），写入侧仅异常日志。两条矛盾事实同时 `active`，一起进入候选。

## 9.5 定时或阈值触发的整理任务

**结论：未实现。**

| 检查项 | 结果 | 证据 |
|---|---|---|
| 后台 worker | 无。`backend/app/workers/` 只有空的 `__init__.py` | `ls backend/app/workers` |
| 启动期任务 | lifespan 仅做执行启动、权限/工具/工作流种子、Skill bootstrap 与 `SkillImportService.cleanup_stale()`，无任何记忆任务 | `main.py:37-62` |
| 周期任务/定时器 | 无 APScheduler/cron/celery；`execution/scheduler.py` 是工具并发调度器，不涉及记忆 | `rg "periodic|interval|cleanup|retention|prune"` 仅命中 skill 清理与 knowledge 存储清理 |
| 阈值触发 | 无。记忆模块中不存在“总量超过 N 则整理”的分支 | `management_service.py` 的 `stats()` 只做统计（`:379-398`），不触发动作 |
| 聚类/局部去重/归档 | 均无 | 同 9.2/9.3 |
| 是否只处理当前用户 | 不适用（无整理）；人工 CRUD 全部按 `user_id` 过滤（`management_service.py:118-120`、`591-601`），管理员单条删除可跨用户但需 superuser + 审计（`router.py:202-223`） | — |

`scripts/memory_eval.py` 是离线评测脚本（临时 SQLite，不写生产库），不是维护任务（`backend/scripts/memory_eval.py:1-40`）。

## 9.6 多 Session 并发提取：防重复写入与丢失更新

逐项核查：

| 机制 | 是否存在 | 证据 / 说明 |
|---|---|---|
| 幂等键 | **部分**：内容指纹即幂等键，但只覆盖“文本完全一致” | `models.py:64-67`、`service.py:316` |
| 唯一约束 | **有**：`uq_user_memory_scope_fingerprint (user_id, scope_key, fingerprint)`，且**不区分 status** | `models.py:82-88`；迁移 `e4f5a6b7c8d9_memory_scopes.py:86-91` |
| 写前 SELECT + 写后 INSERT | 有，存在经典 TOCTOU 窗口 | `service.py:320-326` → `service.py:343-362` |
| 事务 | 每条事实一个 session/一次 commit；无跨条事务 | `service.py:319`、`363-368` |
| 冲突兜底 | `IntegrityError` → `rollback` → 返回 False（不重试、不合并到已存在行） | `service.py:363-367`；用户 API 同路径抛 409 `management_service.py:231-235` |
| 版本检查 | **无** | 无 `WHERE revision=` 条件；`_refresh_duplicate` 直接赋值 |
| 分用户锁 | **无**。全仓 `asyncio.Lock` 只用于 execution/document/bootstrap/registry，记忆无锁 | `execution/service.py:156,177`；`knowledge/service.py:64`；`rg "Lock\(" backend/app` |
| 任务级去重 | 无。每次 assistant 完成都 `create_task`，任务句柄只入全局集合用于关闭等待 | `execution/service.py:1752-1783`、`213-219` |

具体风险：

1. **重复行**：两进程同时 SELECT 不到 → 同时 INSERT，唯一索引让一个失败 → 失败方丢弃本次事实（返回 False），**不重试、不补偿**。数据不脏，但可能静默丢一次抽取结果。
2. **丢失更新（元数据）**：两条重复事实并发走 `_refresh_duplicate`（`service.py:548-571`），是读-改-写；两个 `revision += 1` 中至少丢一次，`confidence=max` 语义下数值不坏，但计数与 `summary` 首写可能丢（`service.py:564-566`）。
3. **SQLite 写竞争**：引擎 `timeout: 30` + WAL（`infrastructure/database/session.py:32-41`）。锁等待超时抛 `OperationalError`，`add_fact` 只捕获 `IntegrityError`（`service.py:365`），异常冒泡到后台任务兜底日志（`execution/service.py:1828-1833`），该条事实永久丢失。
4. **作用域使并发更宽**：`scope_key` 含 `agent:<id>`（`models.py:29-37`），同一用户在两个 Agent 下并发写同一句话 → 两行都成功，唯一索引不拦（测试明确断言这一点：`tests/test_memory.py:156-190`）。
5. **无“进行中”标记**：同一会话被重复触发抽取（例如重试/断线重放）会再次 bump `revision`，不产生新行也不报错（`service.py:327-342`）。

## 9.7 SQL 成功而向量索引失败 / 归档后是否立即退出检索

**(a) 向量索引补偿：不适用。** 记忆表没有向量列，也没有与 `embedding_records` 的关联：

- `user_memories` 全部列见 `models.py:98-127`，无 `vector`/`embedding_id`。
- `EmbeddingRecord` 外键指向 `document_chunks.chunk_id`（`knowledge/models.py:107-122`），仅知识库。
- 记忆模块不调用 `create_embedding_provider`（`rg embedding backend/app/modules/memory` 无命中）。

因此不存在“SQL 提交成功、向量索引失败”的双写不一致面；反过来的代价是**没有语义召回**：相关性是词面重合率 `matched / len(terms)`（`service.py:136-142`），且 `_terms` 是英文词 + 单汉字 + 汉字 bigram（`service.py:107-115`）。

作为对照，知识库对“处理失败”有明确补偿：异常 → `rollback` → 重新取文档 → `status="failed"` + `error` 截断 2000 → 再 commit（`knowledge/service.py:600-611`）。记忆模块没有对应的失败状态机。

**(b) 归档/删除是否立即退出默认检索：已实现（下一轮生效）。**

- 读路径硬过滤 `UserMemory.status == "active"`（`service.py:511-516`）。
- 软删除只改 `status` 与 `revision`（`management_service.py:338-342`），无缓存层：每次执行在 `runtime/service.py:384-404` 重新调用 `retrieve_items`，无 memory 缓存（context inspector 只存统计，`core/context/inspector.py:1-40`）。
- 已在进行中的执行不受影响（记忆在构造上下文时一次性读取，`runtime/service.py:388-404`）。
- 注意：墓碑行**永久占用**唯一键，同一文本在该作用域内再也写不进来（`service.py:327-329`，测试 `tests/test_memory_scope_service.py:300-324`）。

## 9.8 整理是否可能误删低频有效信息；整理日志与回滚

- **自动侧**：无整理任务（9.5），因此不存在“按频率/时间自动清掉低频有效记忆”的路径。检索也不按频率淘汰，只按 relevance/confidence/importance/recency 排序（`service.py:623-630`），低分只影响是否进入 24 条候选与 600 token 预算（`runtime/context.py:49`、`runtime/service.py:491-509`）。
- **人工侧风险**：
  - `DELETE /memories`（无 body、无确认参数）等价于“清空当前用户全部 active 记忆”：`clear_memories` 只加 `user_id` 与 `status='active'` 条件（`management_service.py:354-373`），路由无二次确认（`router.py:134-151`）。
  - 带 `query` 时用 `ILIKE %...%`，已转义 `%`/`_`/`\`（`management_service.py:87-89`），不会因通配符误伤。
- **日志/审计**：
  - 用户侧删除/清空/更新**均无审计记录**（`router.py:105-151` 无 `AuditService`）；管理员读/删有审计（`router.py:188-198`、`213-223`）。
  - 无“整理日志”概念（无 job/批次表）。
- **回滚**：
  - 无恢复 API：`update_memory`/`_own_memory` 都要求 `status == 'active'`（`management_service.py:591-601`），软删后无法通过 API 复活。
  - 唯一恢复途径是数据库/备份：`scripts/backup.py` 用 SQLite online backup 拷贝 `platform.db`（`backup.py:37-39,95-96`），`restore.py` 反向恢复。属于整库恢复，粒度不是单条记忆。
  - 软删保留了正文，所以“误删”在数据层面可人工捞回；但没有任何产品化入口。

## 9.9 用虚构数据推演实际处理结果

统一前提：用户 `u1`，Agent `a1`，`share_user=False`、`share_workspace=False`（默认，`models.py:142-147`），因此所有自动事实落在 `scope='agent'`、`scope_key='agent:a1'`（`service.py:313-315`、`294-307`、`396-401`）。

### a) 连续两次“项目使用 Python”

- 输入：两轮对话分别说出同一句“项目使用 Python”，模型两次都抽取 content=`项目使用 Python`。
- 路径：第 1 次 `add_fact` → 无既有行 → INSERT，`revision=1`（`service.py:343-362`）。第 2 次 → 指纹命中（`normalize_content` 折叠空白 + lower，`models.py:58-67`）→ `_refresh_duplicate`：`confidence` 取大、`summary` 仅在空时写入、来源仅在空时写入、`revision=2`，**返回 False**（`service.py:327-342`、`548-571`）；`extract_and_store` 的 `stored` 不增加（`service.py:448-449`）。
- 预期落库：1 行，`content` 不变，`revision` 从 1 变 2（重复观察也计数）。向量操作：无。
- 结论：**已实现（精确文本层面）**。但只对完全相同文本生效；`项目使用 Python 3.11`、`这个项目用 Python` 都会新建行。

### b) 补充“后端使用 FastAPI”

- 输入：后续会话说出“后端使用 FastAPI”，模型抽取该句。
- 路径：指纹不同 → 走 INSERT（`service.py:343-362`）。没有“与已有事实 `项目使用 Python` 合并成一条项目描述”的分支；`summary` 不会被用来做聚合（抽取不传 summary，`service.py:432-447`）。
- 预期落库：新增第 2 行，`active`。检索时两行独立进入候选（`service.py:508-522`），各自按 query 词面重合打分（`service.py:136-142`），共同占用 600 token 预算（`runtime/context.py:49`）。
- 结论：**部分实现**——允许补充，但没有归属/合并，行数随事实条数线性增长；同一项目的碎片事实无法聚合，只能靠模型在上下文里自行拼合。

### c) SQLite 改为 PostgreSQL（事实替换）

- 输入：先前已有“项目使用 SQLite”，本轮用户说“SQLite 改为 PostgreSQL”，模型抽取“项目使用 PostgreSQL”。
- 路径：新指纹 ≠ 旧指纹 → INSERT 新行（`service.py:343-362`）。**没有任何代码把旧行标记为过期/被取代**：表无 `valid_to`/`superseded_by`/`status='archived'`（`models.py:98-112`，状态仅 active/deleted）；抽取 prompt 不含旧记忆（`service.py:64-71`），模型也无从输出“替换哪一条”。
- 预期落库：`项目使用 SQLite`（active，旧）与 `项目使用 PostgreSQL`（active，新）并存；两者都可能被检索注入（`runtime/service.py:388-404` → `context.py:431-456`）。
- 结论：**未实现**。这是“事实漂移”最危险的场景：矛盾的旧事实不会失效，且没有冲突标记，模型只能靠 recency 权重（`service.py:145-150`、`623-630`，仅 0.8 系数）自行猜测。

### d) 两个项目分别使用 SQLite / PostgreSQL

- 输入：用户说“项目 A 用 SQLite，项目 B 用 PostgreSQL”，模型抽成两句话（或一句话）。
- 路径：无项目/实体主键（`models.py:98-127` 无 subject/entity/project 列；`scope_key_for` 只区分 user/workspace/agent，`models.py:29-37`）。两句话各自 INSERT，`scope_key` 相同。
- 预期落库：2 行同 scope、仅 content 不同；检索对 “SQLite”/“PostgreSQL” 的 query 会双命中，无法区分属于哪个项目。若第二次对话提到“项目 A”，检索仍按词面重合，不含项目归属过滤。
- 结论：**未实现**（无结构化主体键）。文本里写清项目名是唯一隔离手段；一旦模型把主语省略（抽取 prompt 要求“自包含”，但无强校验），两条事实就不可区分。

### e) 明确删除某条记忆并防止复活

- 输入：用户在记忆页删除 `项目使用 SQLite`（拿到 memory_id），随后某次抽取再次产出同一句。
- 路径：
  1. `DELETE /memories/{id}` → `delete_memory`：`_own_memory` 校验 `user_id` + `status='active'`（不存在/跨用户 → 404）→ `status='deleted'`、`revision += 1`、commit（`management_service.py:338-342`、`591-601`）。
  2. 检索：`WHERE status='active'` 直接排除（`service.py:511-516`），下一轮不再注入；无缓存（9.7b）。
  3. 复活阻断：`add_fact` 查到同指纹行且 `status=='deleted'` → `return False`（`service.py:327-329`）；用户 API 重建同文本 → `_fingerprint_owner` 不筛 status → `ConflictError` 409（`management_service.py:204-212`、`603-618`）。唯一索引本身也不区分 status（`models.py:82-88`）。
- 预期落库：墓碑行永久保留，同作用域同文本无法再写入；被删文本不再出现在任何检索中。
- 结论：**部分实现**。三个缺口：
  - **换作用域可复活**：在另一个 Agent（`agent:a2`）下写同一句话会成功（`scope_key` 不同；测试 `tests/test_memory.py:156-190` 断言此行为）。
  - **换措辞可复活**：`项目使用 SQLite 数据库` 与新指纹即可写入，墓碑只挡字节级同文本。
  - **删除不可撤销**：无 undelete API（`_own_memory` 只认 active，`management_service.py:591-601`）；唯一索引不区分 status，墓碑永久占用唯一键，未来想重新记录同一事实只能改库。

### f) 两个 Session 并发写同一事实

- 输入：用户在同一 Agent 下同时开两个会话，两侧 assistant 完成几乎同时触发抽取，模型都产出“用户偏好简洁回答”。
- 路径：两个独立的 `asyncio.Task`（`execution/service.py:1752-1783`），无用户级锁（9.6）。各自 `session_factory()` 新 session，SELECT 均未命中（`service.py:320-326`）→ 各自 INSERT（`service.py:343-362`）。
- 预期落库：
  - 唯一索引 `(user_id, scope_key, fingerprint)` 保证只成功一行；失败方 `IntegrityError` → `rollback` → `return False`（`service.py:363-367`），`stored` 计 0。
  - 若其中一方先提交、另一方 SELECT 在提交后执行，则后者走 `_refresh_duplicate`，`revision` 被 bump、`confidence` 取大（`service.py:327-342`）。
  - SQLite 下写事务串行化（WAL + `timeout=30`，`session.py:32-41`）；若等待超时抛 `OperationalError`，`add_fact` 不捕获（只捕获 `IntegrityError`），异常被后台任务吞掉并记日志（`execution/service.py:1828-1833`）→ 该侧事实丢失且无重试。
- 结论：**部分实现**。无重复行（唯一约束有效）；但无幂等回执、无退避重试、无锁、无版本校验，元数据更新是读改写，`revision`/`summary` 可能丢更新。

## 9.10 决定性证据：“记忆只追加、无合并”

1. 写入只有两条分支，且第二条只改元数据：`service.py:319-362`（命中 → `_refresh_duplicate`；未命中 → `db.add(UserMemory(...))`）。函数内不存在对 `content` 的 UPDATE。
2. 表结构无任何“取代/有效期/实体”字段：`models.py:98-127`（无 `supersedes_id`、`valid_from`、`valid_to`、`entity`、`vector`）。
3. 唯一约束不区分状态，只按文本：`models.py:82-88`；迁移 `e4f5a6b7c8d9_memory_scopes.py:81-93`（先 drop 旧唯一键，再建 `uq_user_memory_scope_fingerprint`）。
4. 抽取 prompt 不看已有记忆：`service.py:64-71`；模型调用只传 system+transcript：`service.py:402-416`。因此模型没有 MERGE/UPDATE/SKIP 的决策输入。
5. 不存在合并/聚类/过期代码：`rg -i "consolidat|dedup|merge|archive" backend/app/modules/memory` 仅命中 `scope_key` 的“dedupe namespace”注释与 `ConflictError`（`models.py:30,40,65`、`management_service.py:205-212`）。
6. 测试把“追加”固化为契约：换 Agent 同文本得到新行（`tests/test_memory.py:156-190`）；重复抽取 `revision` 递增但 `stored=0`（`tests/test_memory.py:192-226`）；墓碑阻止重写（`tests/test_memory_scope_service.py:300-324`、`tests/test_memory_scope_api.py:78-150`）。

**影响**：

- 事实演进只增不减 → 矛盾事实长期共存，靠 recency 的 0.8 权重（`service.py:623-630`）无法可靠压过旧事实。
- 记忆条数随对话轮次单调增长；检索只取最近 `max(limit*6, 60)` 行（`service.py:517-519`）再打分，旧事实会被时间窗挤出，但不会被标记过期——行为不可预期。
- 无合并意味着 600 token 预算（`runtime/context.py:49`）会被碎片事实摊薄，真正关键的事实可能被裁掉（`runtime/service.py:491-509`）。
- 用户侧“去重”承诺仅指精确文本（前端文案：`frontend/src/views/settings/MemoryView.vue:757`“按内容去重”），与实现一致，但容易被理解为语义去重。

## 证据索引

| 问题 | 文件:行 | 符号 |
|---|---|---|
| 9.1 | `backend/app/modules/memory/service.py:64-71` | `_EXTRACTION_PROMPT`（无已有记忆） |
| 9.1 | `backend/app/modules/memory/service.py:319-326` | `MemoryService.add_fact` 唯一查重条件 |
| 9.1 | `backend/app/modules/memory/models.py:64-67` | `fingerprint_for` |
| 9.1 | `backend/app/modules/memory/models.py:29-37` | `scope_key_for` |
| 9.1 | `backend/app/modules/memory/models.py:98-127` | `UserMemory` 列定义（无 subject/vector） |
| 9.2 | `backend/app/modules/memory/service.py:327-342` | `add_fact` 命中分支（仅 deleted vs duplicate） |
| 9.2 | `backend/app/modules/memory/service.py:136-142` | `_relevance`（词面重合） |
| 9.2 | `backend/app/modules/memory/service.py:524-546` | `_rank_hits` 同指纹取一 |
| 9.2 | `backend/app/modules/memory/service.py:633-638` | `_prefer` |
| 9.2 | `backend/app/core/config.py:107-113` | 阈值只存在于 knowledge |
| 9.3 | `backend/app/modules/memory/service.py:649-666` | `_parse_facts` 宽松结构校验 |
| 9.3 | `backend/app/modules/memory/service.py:390-450` | `extract_and_store`（scope 白名单 + 逐条 commit） |
| 9.3 | `backend/app/modules/memory/management_service.py:239-336` | `update_memory`（仅人工） |
| 9.3 | `backend/app/modules/memory/management_service.py:338-342` | `delete_memory`（软删） |
| 9.3 | `backend/app/modules/memory/models.py:24` | `MEMORY_STATUSES = {active, deleted}`（无 archived） |
| 9.4 | `backend/app/modules/memory/management_service.py:305-336` | `update_memory` 原地覆盖 + revision++ |
| 9.4 | `backend/app/modules/memory/service.py:548-571` | `_refresh_duplicate`（重复也 revision++，不刷新 content） |
| 9.4 | `backend/app/infrastructure/database/base.py:27-36` | `TimestampMixin.updated_at` |
| 9.4 | `backend/migrations/versions/`（全量） | 无 memory history 表 |
| 9.5 | `backend/app/workers/__init__.py` | 空 worker 包 |
| 9.5 | `backend/app/main.py:37-62` | lifespan 无记忆任务 |
| 9.5 | `backend/app/modules/memory/management_service.py:379-398` | `stats()` 只统计不触发 |
| 9.6 | `backend/app/modules/memory/models.py:82-88` | `uq_user_memory_scope_fingerprint`（唯一索引） |
| 9.6 | `backend/app/modules/memory/service.py:363-367` | `IntegrityError → rollback → False` |
| 9.6 | `backend/app/modules/memory/service.py:548-571` | 读改写元数据（丢更新面） |
| 9.6 | `backend/app/infrastructure/database/session.py:32-41` | SQLite WAL + `timeout=30` |
| 9.6 | `backend/app/modules/execution/service.py:1752-1783` | `_schedule_memory_extraction`（无锁） |
| 9.6 | `backend/app/modules/execution/service.py:1828-1833` | 后台任务异常吞掉 |
| 9.6 | `backend/tests/test_memory.py:156-190` | 跨 Agent 同文本 → 新行 |
| 9.7 | `backend/app/modules/memory/models.py:98-127` | 无向量列 |
| 9.7 | `backend/app/modules/knowledge/models.py:107-122` | `EmbeddingRecord` 仅 knowledge |
| 9.7 | `backend/app/modules/knowledge/service.py:600-611` | 知识库失败补偿（对照） |
| 9.7 | `backend/app/modules/memory/service.py:511-516` | 读路径 `status='active'` |
| 9.7 | `backend/app/modules/runtime/service.py:384-404` | 每次执行重新检索（无缓存） |
| 9.8 | `backend/app/modules/memory/management_service.py:344-373` | `clear_memories`（无参数=全清） |
| 9.8 | `backend/app/modules/memory/router.py:134-151` | `DELETE /memories` 无确认、无审计 |
| 9.8 | `backend/app/modules/memory/router.py:188-223` | 仅 admin 读/删有审计 |
| 9.8 | `backend/app/modules/memory/management_service.py:591-601` | `_own_memory` 只认 active（无 undelete） |
| 9.8 | `backend/scripts/backup.py:37-39,95-96` | 整库备份/恢复 |
| 9.9e | `backend/app/modules/memory/service.py:327-329` | 墓碑阻断重写 |
| 9.9e | `backend/app/modules/memory/management_service.py:204-212` | `_fingerprint_owner` 不筛 status → 409 |
| 9.9f | `backend/app/modules/memory/service.py:319-367` | SELECT→INSERT→IntegrityError 全链路 |
| 9.10 | `backend/app/modules/memory/service.py:327-362` | 写入仅两条分支 |

## 无法确认清单

1. **运行库 schema 是否已应用 `e4f5a6b7c8d9`**：真实库在 Docker 卷 `platform-data`，镜像无 `sqlite3`，只读约束下未读取。静态确认迁移文件存在且位于链上（`e9f0a1b2c3d4` → `c14a0c0de004` → `f19a0c0de005` → `c26a0c0de006` → `d5e6f7a8b9c0` → `f7c1a2b3d4e5` → `e4f5a6b7c8d9` → `a8b9c0d1e2f3`），但线上是否 `upgrade head` 未知。
2. **生产库中 `user_memories` 实际行数/重复率**：未查询（需库访问）。
3. **多进程部署下的真实并发行为**：静态判断为“唯一索引兜底 + 无锁”；未做并发压测，也未运行 `pytest`（按要求未跑全量；`tests/test_memory*` 仅作契约证据引用）。
4. **SQLite 锁超时（`OperationalError`）在生产是否实际发生**：代码路径存在（9.6 风险 3），未观测日志。
5. **前端删除/清空是否有二次确认**：只读了 `MemoryView.vue:757` 的文案，未逐行核对交互（且允许只读，未运行前端）。
6. **`revision` 是否被 UI 或外部消费者当作版本号使用**：后端无读取 `revision` 做判断的代码；前端是否展示未核对（本次范围为后端实现）。

## STATUS

done

## FILES CHANGED

- `reports/rag-investigation/09-memory-maintenance.md`（新建，本次唯一写入）

## COMMANDS + RESULTS

- `rg -n "extract_and_store|add_fact\(|retrieve_items|context_for\(" backend/app`：定位写/读调用点。
- `nl -ba backend/app/modules/memory/{service,management_service,models,router,schemas}.py`：逐段核对行号。
- `rg -n -i "embedding|vector|pgvector|qdrant|chroma" backend/app`：确认记忆模块无向量设施。
- `rg -n "Lock\(|with_for_update|advisory|isolation_level" backend/app`：确认记忆无锁、无行锁。
- `rg -n -i "consolidat|dedup|merge|archive|过期|冲突" backend/app/modules/memory`：无整理/合并代码。
- `docker exec enterprise-agent-platform-backend-1 sh -c 'sqlite3 …'`：失败（`sqlite3: not found`），运行库 schema 未验证。
- 未运行 pytest、未跑迁移、未启动/重启服务、未改业务代码。

## RISKS

- 结论基于静态阅读与既有测试断言；线上 schema 与真实数据分布未验证（见无法确认清单 1–2）。
- 9.6 的并发损失判断依赖“唯一索引已部署”这一前提；若线上仍是旧唯一键 `(user_id, agent_id, fingerprint)`，跨作用域行为与结论 9.9e 会变。
- 报告指出“只追加无合并”属架构级缺口，修复涉及表结构与抽取协议变更，不可按文档措辞直接宣称“已支持记忆合并”。
