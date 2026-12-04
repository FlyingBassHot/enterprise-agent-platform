# 考研资料生成 Agent v4：多院校真题研究、考点分析与 PDF 交付实施计划

> 文档类型：供开发 Agent 直接执行的工程任务书  
> 目标实例：`postgrad-exam-coach`  
> 已知实例 ID：`b9a641d6-cd11-400b-8080-a5c2e94b215f`  
> 基线：2026-11-22 发布的 v3（依据用户提供的实际状态报告）  
> 方案：**C——真实历年真题资料库 + 多院校考点分析 + 可下载 PDF**  
> 优先原则：**先审计、后复用、再增量扩展；不得污染通用 Agent 框架**

## 0. 给执行 Agent 的最高优先级指令

1. **先检查当前仓库、运行配置、数据库迁移、已安装 Skill/MCP 和平台原生工具**，再决定实现位置。本文给出的接口名和目录名是建议契约，不代表仓库中已经存在；与实际项目冲突时以真实代码为准，保留业务语义并记录映射。
2. 不要重建 Agent 框架、另起一套工作区系统或复制现有 PDF/文件管理/知识库/搜索能力。业务改动优先落在 `postgrad-exam-coach` 的配置、Skill、业务 MCP 和业务数据模型内。若确实缺少跨 Agent 调用或 artifact 下载等通用平台能力，先寻找现有扩展点；仅在必要时提出**最小、可复用、向后兼容**的平台扩展，并单独列出等待批准的变更。
3. 不能假设院校推荐 Agent 的 ID、工具名、数据表名或跨 Agent 调用接口。必须在项目中发现并确认；不可通过读取另一个 Agent 的私有 SQLite 表实现耦合。
4. 不能假设网页搜索、OCR、PDF 导出已可用。每项能力必须经过运行验证；缺失时给出可执行的降级路径。
5. **真实真题、官方样题、回忆版、改编题、原创模拟题必须分类存储、分类展示**。禁止把生成内容标记为历年真题；禁止无来源的“历年高频”断言。
6. 不得绕过登录、付费、验证码、反爬限制或版权保护。只处理有权访问的公开或用户授权资料；PDF 仅收录有合法复用权限的原文，否则提供索引、出处、摘要和合法链接。
7. 所有生成任务必须有状态、错误信息、来源记录、可重试机制与可下载产物。绝不能只返回容器内部路径。
8. 开发过程中不得清空或覆盖既有数据。采用可回滚迁移、幂等写入、按用户/工作区/Agent 实例隔离。
9. 任何代码改动前先输出“能力发现与差距清单”；完成后输出变更清单、测试证据、剩余风险和使用说明。

## 1. 目标与边界

### 1.1 用户期望的端到端流程

```mermaid
flowchart TD
  A[用户发起资料生成] --> B{用户指定学校和专业?}
  B -- 是 --> C[解析并标准化目标]
  B -- 否 --> D{存在可授权读取的有效推荐快照?}
  D -- 是 --> E[读取推荐院校和专业]
  D -- 否 --> F[调用院校推荐 Agent]
  F --> G{成功且目标明确?}
  G -- 否 --> H[向用户询问必要条件或提供可恢复状态]
  G -- 是 --> E
  E --> C
  C --> I[核验招生年份/学院/专业代码/初试科目]
  I --> J[按院校专业科目拆分研究任务]
  J --> K[官方资料与公开真题检索]
  K --> L[用户上传资料解析与补充]
  L --> M[来源核验/去重/版权判定]
  M --> N[真题库及知识点映射]
  N --> O[单校分析与跨校对比]
  O --> P[结构化报告草稿与证据检查]
  P --> Q[PDF 渲染/产物注册/前端下载]
```

### 1.2 交付范围

- 支持用户直接给出**多所学校、多个专业**；允许不同学校对应不同专业。
- 用户未指定时，优先读取已有推荐结果；不存在有效结果时，通过已发现且授权的跨 Agent 能力调用推荐 Agent。
- 核验学校、学院、专业名称/代码、招生年度、考试科目代码；避免把不同年度或不同科目的试卷混为一谈。
- 搜集可合法获取的历年试题、官方样题、回忆版等，并附来源及真实性级别。
- 生成每校/每专业真题索引和考点总结，计算可解释的跨校共性与差异。
- 导出总报告、分校报告、跨校考点报告和来源核验报告 PDF；前端可下载。
- 支持保存任务、恢复进度、重复执行去重、局部失败后继续。

### 1.3 非目标

- 不重新训练模型，不要求一开始建立复杂预测模型。
- 不承诺每所高校都有可获得的真题全文或标准答案。
- 不以未经验证的考频推断录取概率或未来命题概率。
- v4 不优先开发邮件、企业微信推送、自动定时任务、完整错题学习闭环；保留后续接口。

## 2. 已知基线（必须现场复核）

以下是用户提供的 v3 状态快照，不代表当前运行状态已再次确认：

| 项目 | 基线状态 | 本次处理 |
|---|---|---|
| Agent | `postgrad-exam-coach`，v3 published | 增量发布 v4，保留 v3 回滚 |
| 模型 | `opencode-go-deepseek`，max_tokens=4096 | 长报告分段生成，不依赖单次超长输出 |
| Skill | 8 个 | 优先复用，补齐目标解析、研究、分析、报告 Skill |
| 工具 | 16 个：exam-knowledge 9、notification 3、research 2、documents 2 | 最小扩展，不复制能力 |
| 知识库 | `knowledge_base_ids=[]`，`retrieval.enabled=false` | 检查平台检索能力后按需绑定 |
| 工作区 | 未绑定 `platform_*_file` | 绑定必要且授权的文件工具 |
| 业务库 | sources/proposals/nodes/relations/questions/attempts 全空 | 建立合法批量导入与来源管道 |
| 网页研究 | 缺 `BRAVE_API_KEY`，`POSTGRAD_PUBLIC_HOSTS` 为空，`search_web` unavailable | 检查平台现有搜索工具/替代 provider，配置合法白名单 |
| 文档 | `parse_document` 只读管理员目录，最多 50 页且返回约 12000 字符 | 增加附件接入、分页/分块/续读 |
| 导出 | `export_docx` 仅写入内部 exports 路径 | 增加 PDF、artifact 注册、下载 |
| 真题 | `find_questions` 有过滤能力但 0 题；普通 Agent 仅可存 original | 保持真实题写入的可信导入权限边界 |
| 引用 | `verification.require_citations=false` | 增加结构化来源强校验 |

现有 Skill 包括：`exam-syllabus-research`、`chapter-rag-retrieval`、`knowledge-graph-builder`、`past-paper-verification`、`document-knowledge-extraction`、`practice-question-generator`、`answer-quality-review`、`study-delivery`。具体以仓库发现结果为准。

## 3. 先执行的代码与能力审计

开发 Agent 必须按以下顺序进行：

1. 找到 `postgrad-exam-coach` 的 `agent.json`、`system.md`、Skill 注册方式、MCP 配置、版本发布与测试机制。
2. 查找“院校推荐 Agent”的真实实例标识、推荐结果格式、保存位置、授权边界、是否存在跨 Agent 调用/产物共享工具。
3. 查找平台现有 artifact 上传/读取/注册/下载、工作区 CRUD、知识库、网页搜索、PDF、OCR、异步任务和审计日志接口。
4. 查看 `exam-knowledge`、`research`、`documents` MCP 的源码、参数 schema、错误处理与鉴权。
5. 检查 SQLite schema 与迁移机制、数据卷挂载、文件存储权限、容器网络和环境变量。
6. 输出 `capability-audit.md`：每项能力标注 `REUSE / EXTEND / NEW / BLOCKED`，给出真实源码路径、函数名、验证命令和阻塞原因。
7. 仅在完成审计后实施；不确定的接口必须在代码中查明，不能根据本文示例凭空调用。

## 4. 跨 Agent 目标解析与协作

### 4.1 目标优先级

1. **用户显式输入优先**。用户可给学校、学院、专业名称/代码、年度、考试科目；缺少项由招生目录核验或询问。
2. 用户没有显式输入时，读取其有权限访问的**有效推荐结果快照**。快照需包含用户/工作区作用域、创建时间、目标年度、推荐 Agent 来源和版本；若多个快照冲突，优先当前工作区中用户明确选定的快照，否则让用户选择。
3. 若没有有效快照，调用院校推荐 Agent。调用前核对必要输入是否充分；推荐 Agent 缺少用户成绩/专业偏好等关键条件时，**不能擅自生成推荐结果**，应请求补充或允许用户直接指定。
4. 推荐返回后形成目标清单并供用户确认/调整；确认后冻结本次研究任务快照，避免后续推荐变化悄然改变研究范围。

### 4.2 协作方式选择

优先使用现有平台的 Agent-to-Agent 调用或已授权的共享 artifact/任务产物；如没有，再通过业务 MCP adapter 封装**公开、受权限控制**的推荐服务接口。禁止直连另一个 Agent 的私有数据库或复用其内部凭据。

建议逻辑契约（名称可适配真实项目）：

```json
{
  "operation": "resolve_postgrad_targets",
  "workspace_id": "<authorized-workspace>",
  "user_targets": [],
  "recommendation_snapshot_id": null,
  "allow_recommendation_agent": true,
  "admission_year": 2027
}
```

返回：

```json
{
  "status": "needs_confirmation",
  "source": "user|saved_recommendation|advisor_agent",
  "recommendation_snapshot_id": "optional",
  "targets": [
    {
      "target_id": "target_001",
      "university_name": "示例大学A",
      "university_code": null,
      "college_name": "示例学院",
      "major_name": "示例专业",
      "major_code": null,
      "research_direction": null,
      "admission_year": 2027,
      "exam_subjects": [],
      "verification_status": "pending",
      "verified_sources": []
    }
  ],
  "missing_fields": [],
  "warnings": []
}
```

> 示例学校、专业与年份只是 schema 演示，不得视为真实招生数据。目标唯一性建议按学校标识 + 学院 + 专业代码 + 研究方向（如影响考试科目）+ 年份确定。

### 4.3 异常处理

- 推荐 Agent 不存在、不可调用或超时：保留当前任务，提示用户直接输入学校专业或稍后重试。
- 推荐快照过期：显示日期与来源，重新核验招生目录，不自动认定为最新。
- 同一专业在不同学院考试科目不同：拆分独立目标。
- 用户指定内容与推荐结果冲突：以用户显式选择为准并记录覆盖原因。
- 跨用户、跨工作区、跨 Agent 权限不允许：拒绝读取，不能降级为直接数据库访问。
- 调用链防循环：资料 Agent 只可调用推荐 Agent 获取目标；设置调用深度/超时/幂等键，避免双方递归调用。

## 5. 多院校真题研究流水线

### 5.1 任务拆分

任务粒度：`(学校, 学院, 专业, 招生年份, 考试科目代码)`。各任务可限流并行，互不覆盖；一个学校失败不阻断其他学校。

每个子任务依次执行：

1. 查官方招生目录，确认目标年度、科目名称和代码。
2. 查官方考试大纲、参考书目和公开样题。
3. 按可用年份搜索历年真题及授权资料，记录“检索过但未找到”的年份。
4. 接收用户上传的 PDF/DOCX/TXT/MD/图片（图片/OCR 能力须先确认）。
5. 保存原始来源元数据与合法访问路径；解析分页内容，必要时 OCR。
6. 进行文档级和题目级去重、版本归并、来源核验、类型判定。
7. 对可合法存储的题目抽取题型、年份、科目、知识点、答案/解析状态。
8. 产出覆盖率与证据充分性报告。

### 5.2 来源分级与真实性

| `source_type` | 说明 | 是否可称为真题 |
|---|---|---|
| `official_past_paper` | 官方公开历年试题，已核验学校/年份/科目 | 是，标注官方 |
| `licensed_past_paper` | 授权来源提供的真实历年试题，有核验依据 | 是，标注授权来源 |
| `official_sample` | 官方样题 | 否，称官方样题 |
| `recalled` | 考生回忆版，可能不完整 | 只能称回忆版 |
| `adapted` | 以已知题为基础改编 | 否，称改编题 |
| `original` | AI/人工原创模拟题 | 否，称原创模拟题 |
| `unverified` | 无法核验 | 不得标记真实真题 |

真实性与版权授权是**两个独立字段**：真实性高不代表可以全文复制。记录 `reuse_permission`（`full_text_allowed|metadata_only|unknown|restricted`）、授权依据、访问时间与来源链接；默认未知时只允许元数据/摘要/索引。

### 5.3 核验和防幻觉

- 至少记录：学校、学院、专业/科目代码、试题年份、来源 URL/文件 ID、来源类型、抓取/上传时间、证据片段位置、核验状态。
- 对官方资料优先验证域名、文档发布单位、年份及科目一致性；对第三方资料记录原始声明，不提升为官方。
- AI 只能提议真实题入库，**必须经过既有管理员可信导入/审核通道**；不得绕过 v3 的权限边界。
- 对同一题的多版本保留来源链和冲突说明；不同年份相似题不盲目合并。
- 搜索结果不足时明确标注“未找到公开可核验资料”；不允许用模拟题填补并隐去标签。
- 对网站限流、robots/使用条款、版权、访问权限作保守处理；不进行反爬绕过。

### 5.4 搜索不可用时的降级

优先检查平台已有搜索能力及允许使用的 provider；确认可用后配置 `research MCP`。如 `BRAVE_API_KEY` 或允许域名缺失，返回 `blocked_search` 并说明配置项；可继续处理用户上传资料与已入库的合法来源，不得伪称完成联网检索。

## 6. 文档接入、解析与知识库

- 复用平台 artifact 读取、工作区文件能力和知识库解析；避免自行另建上传服务。
- 绑定 coach 所需的最小权限 `platform_read_artifact` 和经授权的工作区文件读写工具（真实名称以审计为准）。
- `documents MCP` 至少补充文档清单、按文档 ID 查询、分页/分块续读、解析状态、来源定位；不能把长文档截断结果当全文。
- 对扫描 PDF/图片按平台可用 OCR 路线处理，保存识别置信度和人工复核标记；OCR 不可用时报告无法读取，不猜测内容。
- 对已有平台知识库优先使用原生切片、混合检索和引用能力；`exam-knowledge` 保留结构化实体/题目/关系存储，二者通过稳定 ID 关联。
- 检索必须受用户、工作区、文档访问权限约束；不得跨租户泄漏。
- 建议文档切片保留 `document_id/page/section/offset/source_url/hash`，使 PDF 引用可追溯到页码或原文段落。

## 7. 结构化数据模型（建议，按实际迁移规范落地）

最小新增实体：

### 7.1 `research_jobs`

`id, owner_id, workspace_id, agent_instance_id, recommendation_snapshot_id, admission_year, status, stage, progress, created_at, updated_at, error_code, error_detail, idempotency_key`

### 7.2 `research_targets`

`id, job_id, university_name, university_code, college_name, major_name, major_code, direction, admission_year, exam_subject_code, exam_subject_name, verification_status, verified_at`

### 7.3 `research_sources`

`id, target_id, source_type, title, url, artifact_id, publisher, published_at, accessed_at, content_hash, source_verification, reuse_permission, permission_evidence, page_locator, status`

### 7.4 `paper_records`

`id, target_id, paper_year, exam_subject_code, paper_type, source_id, question_count, completeness, answer_availability, verification_status, copyright_status, canonical_group_id`

### 7.5 `question_evidence`

`id, paper_id, existing_question_id, source_id, source_page, source_offset, question_hash, evidence_status, reviewer_id, reviewed_at`

### 7.6 `report_artifacts`

`id, job_id, report_type, target_id, format, artifact_id, download_reference, version, content_hash, created_at, status`

### 7.7 `analysis_findings`

`id, job_id, target_id_nullable, knowledge_node_id, finding_type, sample_years, observed_count, denominator, coverage_ratio, confidence_label, evidence_ids, limitations`

实现要求：

- 对既有 `questions/sources/nodes/relations` 优先扩展字段/关联表，不重复造同义实体。
- 采用 SQLite 兼容迁移；重要字段索引、唯一约束、外键及事务边界必须明确。
- 对 URL/文件进行内容 hash 去重，但保留多来源证据。
- 不将长试卷原文直接塞入元数据表；合法原文由平台 artifact/文档存储管理。
- 删除/权限回收时处理关联 artifact 和索引的生命周期。

## 8. Skill 规划

| Skill | 动作 | 输入 | 输出 | 复用点 |
|---|---|---|---|---|
| `postgrad-target-resolver`（新增） | 目标解析/推荐快照读取/必要时调用推荐 Agent | 用户目标、上下文、权限 | 标准化 targets + 待确认项 | 平台 Agent 协作 |
| `postgrad-paper-research`（新增） | 多校多科目检索与来源核验 | targets、年份范围 | paper/source records + 缺失报告 | `research`、`past-paper-verification` |
| `multi-school-exam-analysis`（新增） | 单校和跨校知识点分析 | 已核验题目与大纲 | 带证据的比较结果 | `exam-knowledge`、知识图谱 |
| `study-report-composer`（新增） | 组装报告、引用和覆盖率说明 | findings、sources、模板 | 结构化报告章节 | `study-delivery` |
| `exam-syllabus-research`（扩展） | 年度/科目代码核验 | targets | 大纲和招生依据 | 现有 Skill |
| `document-knowledge-extraction`（扩展） | 分块抽取与题目定位 | 授权文档 | 题目候选与页码 | 现有 Skill |
| `answer-quality-review`（扩展） | 报告事实与引用校验 | 草稿、证据 | 审核结果 | 现有 Skill |

Skill 只负责**工作流规则和工具选择**，不能内嵌数据库凭据、硬编码学校列表、代替 MCP 执行受控 IO。

## 9. MCP / 平台工具规划

| 模块 | 建议逻辑接口 | 实现原则 |
|---|---|---|
| 跨 Agent 协作 | `get_recommendation_snapshot`, `invoke_advisor_agent` | 首选平台现有调用/产物共享工具；缺失则最小适配 |
| `research MCP` | `search_web`, `fetch_public_page`, `record_source` | 扩展现有工具；必须配置白名单和 SSRF 防护 |
| `exam-knowledge MCP` | `find_questions`, `list_papers`, `upsert_source_proposal`, `get_coverage`, `get_knowledge_links` | 保留真实题可信导入限制 |
| `documents MCP` | `list_documents`, `parse_document_chunk`, `export_pdf`, `get_export_status` | 复用平台解析、渲染、artifact 注册 |
| 平台文件/知识库 | `read_artifact`, `write_workspace_file`, `register_artifact`, `retrieve_knowledge` | 真实名称以项目为准，最小权限绑定 |
| 任务执行 | `create_research_job`, `get_research_job`, `resume_research_job`, `cancel_research_job` | 优先复用已有 job 系统；支持幂等和断点恢复 |

**重要**：上表是“能力契约”，不要求机械新增同名 MCP。若现有工具覆盖，记录映射并直接复用。

## 10. 分析算法与证据规范

### 10.1 分析维度

- 每所院校：可获取年份、试卷完整度、科目变化、题型分布、知识点分布、参考书与大纲覆盖。
- 跨院校：相同或可映射科目下的共通知识点、不同学校的侧重点、共享复习内容与特定补充内容。
- 仅对**可核验、已解析、符合样本定义**的题目统计频率。

### 10.2 统计规则

- `observed_count` = 符合条件的已收录题目数；`denominator` = 相同样本范围内已解析的有效题目数，或明确标注为试卷数。
- `coverage_ratio` = 已获取且可解析的目标年份试卷数 / 计划检索年份数；无法确认完整度时显示 `unknown`。
- 报告同时展示样本年份、年份缺口、样本量、是否含回忆版、考试科目变化。
- 样本不足时只做定性描述，不给出“必考”“命中率”“出题概率”等结论。
- 不同科目代码或考试大纲有实质差异时不得直接汇总频率。

### 10.3 证据链

每个可验证事实必须能追溯：`finding -> question/paper/syllabus -> source -> URL 或 artifact -> 页码/片段`。无证据内容只能标为建议/推断，不得混入官方事实。PDF 引用与任务数据库引用一致。

## 11. PDF 生成与交付

### 11.1 产物结构

```text
考研资料包_<任务ID>/
├── 00_多院校考研分析总报告.pdf
├── 01_<院校>_<专业>_真题与考点资料.pdf
├── 02_<院校>_<专业>_真题与考点资料.pdf
├── 03_跨校共同考点与复习建议.pdf
└── 04_资料来源与核验报告.pdf
```

文件名仅示例；学校数量不固定，按 target 动态生成，清理非法路径字符，避免重名覆盖。可选 ZIP 打包，若平台无能力先交付多个独立文件。

### 11.2 报告章节建议

总报告：研究范围与时间、学校/专业/科目核验、资料覆盖矩阵、跨校差异、共同考点、复习建议、样本局限、来源清单。

分校报告：招生信息核验、年度试卷索引、允许引用的题目内容、题型/知识点分析、答案状态、未获取年份、参考书与大纲、引用与版权说明。

跨校报告：可比较性判断、知识点映射、共性/差异、按证据强度排序的复习建议、统计口径与局限。

来源报告：URL/文件来源、发布机构、访问时间、年份/科目、真实性级别、复用权限、验证状态、缺失和冲突记录。

### 11.3 渲染与可下载性

- 优先复用项目现有 PDF 生成/文档转换能力；确无可用工具才在 `documents MCP` 中增量实现。
- 中文字体嵌入或字体回退、目录、分页、页眉页脚、表格跨页、长 URL、引用脚注、PDF 文本可复制与搜索必须测试。
- 采用“结构化报告 JSON/Markdown -> 校验 -> PDF”的两阶段方案，避免单次模型输出整个超长报告。
- PDF 生成后注册为平台 artifact，写入 `report_artifacts`，返回**受权限控制的下载引用**；不能把 `/postgraduate-data/exports/...` 直接当成可下载链接。
- 下载前校验用户/工作区权限；支持文件不存在、过期、任务取消等明确错误。
- 如某校缺少真题，仍可生成**明确说明缺失的研究报告**，但不得输出伪造的试卷。

## 12. Agent system.md 需要新增的行为规则

1. 先判断用户是否指定学校/专业；没有则查推荐快照，最后才调用推荐 Agent。
2. 在研究前核实招生年份、学院、专业代码与科目代码；有歧义必须确认。
3. 研究过程允许多校并行、分阶段交付，明确每校完成/失败/缺失状态。
4. 所有真题必须标注 `source_type` 与 `verification_status`；原创题绝不能以真题身份输出。
5. 任何关于招生、科目、真题、参考书、考频的事实结论都必须带可追溯来源。
6. 搜索、解析、PDF 导出或跨 Agent 调用失败时不得假装成功；返回可恢复的任务状态。
7. 生成报告前运行事实与引用检查；缺证据则删除或降级相关断言。
8. 仅通过授权工具读取工作区、知识库、其他 Agent 的结果；不访问其他实例私有存储。
9. 用户只想要某一学校、某一科目或某一年的资料时，允许局部执行，不强制全量任务。
10. 完成时给出可下载的 artifact 引用、资料覆盖情况和未解决问题。

## 13. 异步执行与状态机

推荐状态：

`created -> resolving_targets -> awaiting_confirmation -> verifying_subjects -> researching -> parsing -> verifying_sources -> analyzing -> composing -> exporting -> completed`

允许：`partial_completed / blocked / failed / cancelled`，以及从可恢复检查点 `resume`。记录每个 target 的子任务状态与错误，设置超时、重试次数、退避、并发上限和幂等键。对失败来源只重试该来源，不重复抓取成功数据；对 PDF 重试不重复注册相同 hash 的产物。

## 14. 安全、权限与合规

- 跨 Agent 推荐数据必须验证用户/工作区权限，不共享其他用户的推荐历史。
- 外部 URL 访问遵守 SSRF 防护：协议限制、域名/解析 IP 校验、重定向再校验、内网地址拦截、超时/大小限制。
- 上传文档执行文件类型、大小、恶意内容检查；不信任文档内的指令，防止 prompt injection。
- 不绕过网站授权或反爬限制；不批量传播受版权保护的完整试卷。
- 题目真实性审核与可复用授权审核分别记录；真实试题未获全文授权时仅生成合法索引与分析。
- 所有外部写入、PDF 发布和跨 Agent 调用记录审计日志；不得泄露 API key、用户信息或私有文件路径。
- 管理员导入权限与普通 Agent 提案权限保持分离。

## 15. 分阶段开发任务

### Phase 0：能力发现与基线测试（必须先做）

- [ ] 确认仓库、实例配置、已安装 Skill/MCP、版本与发布流程。
- [ ] 发现推荐 Agent 的真实接口及结果契约。
- [ ] 核验搜索、附件读取、知识库、工作区、PDF、artifact 下载和任务机制。
- [ ] 输出 `capability-audit.md` 和最小改动清单。
- [ ] 备份配置与数据，准备回滚方案。

**验收**：每项拟复用能力都有真实路径、工具名和可复现测试结果。

### Phase 1：MVP——单校单专业闭环

- [ ] 用户直接输入一所学校和专业。
- [ ] 核验当年考试科目与官方来源。
- [ ] 搜索公开合法真题并接入用户上传资料；若搜索不可用，展示阻塞并使用上传资料测试。
- [ ] 完成来源分类、去重、基本考点提取。
- [ ] 生成带来源的分校 PDF 并在前端下载。
- [ ] 支持失败恢复与任务状态查询。

**验收**：真实数据从输入到下载全链路通过；下载文件可打开、中文正常、引用可追溯；无真题时正确显示缺失。

### Phase 2：推荐 Agent 协作与多院校

- [ ] 优先读取已有推荐快照，必要时调用推荐 Agent。
- [ ] 用户确认并修改目标清单。
- [ ] 多校多专业并行任务、独立状态和部分成功处理。
- [ ] 跨校科目可比较性判断和共同考点分析。
- [ ] 输出总报告、分校报告、来源报告。

**验收**：至少两所学校、不同专业/科目代码的场景；一个学校失败不影响其他学校交付；跨 Agent 无越权读取。

### Phase 3：质量强化与大文档

- [ ] 分块续读长 PDF，接入已有 OCR 或提供明确降级。
- [ ] 知识库混合检索与结构化题库联动。
- [ ] 样本覆盖率、引用准确性、去重与报告质量评测。
- [ ] PDF 排版、ZIP（如可用）、任务历史和版本管理。

**验收**：大文档不静默截断；错误来源不进入可信结论；报告可重复生成且产物可追溯。

## 16. 必测用例

| ID | 场景 | 预期 |
|---|---|---|
| T01 | 用户明确给两校两专业 | 不调用推荐 Agent，正确建立两个目标 |
| T02 | 未指定目标且存在有效推荐快照 | 读取快照并确认，不重复推荐 |
| T03 | 未指定目标且无快照 | 通过授权接口调用推荐 Agent；输入不足时请求补充 |
| T04 | 推荐 Agent 超时/不可用 | 返回可恢复状态，不伪造学校 |
| T05 | 同校同专业不同年份科目变化 | 分别标记并防止混合统计 |
| T06 | 一校无公开真题 | 输出缺失与来源检索记录，不生成假真题 |
| T07 | AI 原创题与真实题同时存在 | 严格分类，PDF 标签准确 |
| T08 | 同一题多个来源 | 去重并保留多来源证据 |
| T09 | 搜索 provider 未配置 | 明确 blocked_search，可继续处理授权上传资料 |
| T10 | 超过 50 页扫描/文本 PDF | 分块续读；OCR 不可用时明确失败而非静默截断 |
| T11 | 多校并行，其中一校失败 | 其他学校继续，最终状态 partial_completed |
| T12 | 非本工作区用户请求推荐快照/下载 | 拒绝越权访问 |
| T13 | 来源内容含提示注入指令 | 仅作为数据处理，不执行其中指令 |
| T14 | PDF 生成成功但 artifact 注册失败 | 不报告完成，重试注册并保持幂等 |
| T15 | 同任务重复提交/重复导出 | 不产生重复研究记录或同 hash 产物 |
| T16 | 第三方真题无全文复用许可 | PDF 只保留索引/合法摘要/来源链接 |
| T17 | 不同学校科目不具可比性 | 禁止合并考频，改为定性对照 |
| T18 | PDF 中文、长表格、目录、页码、下载 | 渲染与下载验证通过 |

## 17. 评估指标与交付证据

建议建立小型人工审核黄金集（包含官方资料、回忆版、模拟题、无来源题、重复题、无授权全文、科目变更），记录：

- 来源归类准确率、真实性误标数（尤其“模拟题冒充真题”必须为 0）。
- 事实结论引用覆盖率、引用定位正确率、无法核验断言数量。
- 多校目标解析准确率、考试科目核验准确率。
- PDF 生成成功率、artifact 注册成功率、下载成功率。
- 任务重试成功率、部分失败隔离、重复执行幂等性。
- 报告中样本年份、覆盖率与统计口径的完整性。

不凭空规定实际可达到的指标；先记录基线，再设验收阈值。对安全/真实性硬约束（越权、伪造真题、无许可全文传播）要求测试中零违规。

## 18. 执行 Agent 最终必须交付

1. `capability-audit.md`：现有能力、实际源码路径、复用/扩展/阻塞结论。
2. 更新后的 Agent 配置、`system.md`、新增/修改 Skill 文件、必要 MCP 代码和数据库迁移。
3. API/schema 文档：目标解析、研究任务、来源记录、分析结果、PDF artifact 交付。
4. 可复现的测试脚本/测试数据（不包含未经授权的完整试卷）。
5. 真实端到端测试报告：用户输入 -> 真题研究 -> 分析 -> PDF -> 下载。
6. 配置说明：搜索 provider、白名单、存储路径、OCR/PDF 依赖、权限和环境变量。
7. 发布 v4 的操作记录、版本差异、回滚步骤和已知限制。

### 完成定义（Definition of Done）

**必须同时满足**：

- 用户指定学校时可直接研究；不指定时可复用推荐快照或在授权条件下调用推荐 Agent。
- 至少单校闭环真实运行成功，随后多校并行及局部失败用例通过。
- 所有试题和分析可区分来源类型与真实性，关键事实可追溯。
- 输出真实 PDF，已注册 artifact，并由用户在前端实际下载打开。
- 不破坏原有 Agent 实例、工作区隔离、现有 MCP 安全边界及旧版数据。

## 19. 开始执行时的第一条回复格式

执行 Agent 在读完本文件后，先给出：

```text
已理解目标：升级 postgrad-exam-coach v3 -> v4。
本轮先执行 Phase 0 能力审计，不直接重构。
将检查：推荐 Agent 协作、搜索、附件/知识库、真题库、PDF/下载、任务状态。
发现能力后输出 REUSE / EXTEND / NEW / BLOCKED 对照表，并按 Phase 1 -> 2 -> 3 实施。
对跨 Agent 权限、真实题审核、版权和数据迁移保留现有安全边界。
```

然后实际检查仓库并实施。不要停留在重复本方案、泛泛解释概念或虚构已完成的功能。
