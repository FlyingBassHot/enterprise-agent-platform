# 考研院校推荐 Agent 重构决策书

> 版本：v1.0 | 日期：2026-11-23 | 状态：待实施
> 目标读者：负责实现项目的 Coding Agent

## 0. 核心决策

重新实现考研院校推荐 Agent，采用 **主控 Agent + 可复用 Skills + 现有通用工具/MCP + 证据库 + 可解释决策层**。不为每个高校或每种指标单独开发 MCP。允许 DeepSeek 或其他 LLM 规划搜索、理解网页、提取结构化字段，但 **LLM 输出不等于真实数据**；只有经原始证据核验的数据才可以参与核心分析。不得假定普通 DeepSeek API 自带联网能力。

### 不可妥协原则
1. **先检查现有能力**：扫描当前项目的 Agent、Skill、MCP、模型配置、存储、任务执行与日志接口；优先复用，禁止未经确认重写框架或污染全局能力。
2. **搜索与证据分离**：LLM 生成查询、解释材料；通用 Web Search / HTTP Fetch / Browser / PDF 工具负责实际获取内容。模型给出的 URL 必须真实访问并检查内容。
3. **字段级溯源**：每个招生指标单独保存年份、专业代码、学习方式、招生口径、来源 URL、原文位置、获取时间、验证状态。
4. **不允许补造**：无法核实的数据为 null，状态为 missing/unverified；不得用模型常识填数、不得把不同年份/专业/学院/全日制口径混合。
5. **风险不是概率**：无经校准的真实历史数据时，不输出“录取概率 80%”之类伪精确结论。
6. **保留人工控制**：用户可以直接指定院校/专业；支持查看、纠正候选院校和证据；推荐必须给出理由与局限。
7. **接口优先**：兼容既有多 Agent 框架的实例隔离与工作区机制；不新增全局行为。向后续“考研资料生成 Agent”提供版本化结构化输出。

## 1. 系统边界与模块

```text
用户输入 / 指定院校专业
       ↓
主控 Orchestrator（任务规划、状态、失败恢复、权限边界）
       ├── 画像与专业匹配 Skills
       ├── 候选院校发现 Skill
       ├── 检索规划 → LLM 联网检索 → 来源核验 → 数据标准化
       │                  ↑ 通用搜索/抓取/PDF 工具
       │                  ↓ Evidence Store（原始材料、字段证据、版本）
       ├── 招生分析 / 地理分析 / 风险评估 / 排序
       └── 报告输出 + recommendation-result.json
                         ↓
                 考研资料生成 Agent（独立实例）
```

**Skills 是工作流程与规则包**，不是远程数据接口。**MCP/Tools 是能力接口**，用于联网、抓取、解析、存储和计算。**LLM 是推理/提取组件**，不是可验证的事实数据库。**Evidence Store 是数据层**，不是 Skill。

## 2. Skills 完整清单

| ID | Skill 目录 | 职责 | 输入 | 输出 | 优先级 |
|---|---|---|---|---|---|
| 01 | `user-profile` | 收集本科专业、目标专业、分数预估、地区、预算、偏好、风险承受程度；标记缺失信息 | 用户描述 | `candidate_profile.json` | P0 |
| 02 | `major-matcher` | 专业代码映射、学硕/专硕、跨考条件、考试科目匹配 | 画像、专业目录 | `major_options.json` | P1 |
| 03 | `university-discovery` | 搜索候选院校，保留用户指定候选并记录初筛原因 | 画像、专业条件 | `candidate_universities.json` | P0 |
| 04 | `research-planner` | 按学校×专业×年份×指标拆分任务、分配优先级和重试策略 | 候选列表、字段需求 | `research_tasks.json` | P0 |
| 05 | `llm-data-retrieval` | 用模型生成查询并调用真实搜索/抓取工具；提取原文证据 | 检索任务、工具 | `raw_extractions.jsonl` | P0 |
| 06 | `source-verification` | 检查 URL、来源主体、标题、年份、原文数值、招生口径与证据位置 | 原始文件、提取结果 | `verified_facts.jsonl` | P0 |
| 07 | `data-normalization` | 统一学校代码、专业代码、单位、年份、学制、招生人数口径，处理冲突 | 已验证字段 | `normalized_dataset.json` | P0 |
| 08 | `admission-analysis` | 分析招生计划、复试线、拟录取、推免、调剂及竞争趋势，明确数据限制 | 规范数据 | `admission_analysis.json` | P1 |
| 09 | `geographic-analysis` | 分析城市位置、生活成本、就业区域与个人偏好；动态指标需证据 | 院校、偏好、地理数据 | `geo_analysis.json` | P1 |
| 10 | `success-estimation` | 评估相对录取难度、冲稳保分层和不确定性；仅经校准后才可输出概率 | 分析结果、用户能力 | `risk_assessment.json` | P1 |
| 11 | `university-ranking` | 过滤硬约束、按权重排序、敏感性分析、输出推荐解释 | 各分析结果 | `recommendation-result.json` | P0 |
| 12 | `report-generator` | 生成可阅读报告、证据索引、缺失数据清单，预留 PDF 输出接口 | 推荐结果、证据 | `report.md`/可选 PDF | P1 |
| 13 | `history-trends` | 可选：历年指标可比性与趋势分析 | 多年规范数据 | `trends.json` | P2 |
| 14 | `feedback-learning` | 可选：用户修正、偏好权重更新与评估反馈，不暗改事实 | 用户反馈 | `preferences.json` | P2 |

### P0 首版必做的 7 个 Skills
`01-user-profile`、`03-university-discovery`、`04-research-planner`、`05-llm-data-retrieval`、`06-source-verification`、`07-data-normalization`、`11-university-ranking`。

首版可先用规则完成专业代码的基础过滤，并在报告中展示简化分析；P1 再补全独立的专业匹配、招生分析、地理分析、风险评估、报告生成 Skill。不要为了追求目录完整而实现空壳 Skill。

## 3. 每个 Skill 的统一文件约定

```text
skills/postgraduate-advisor/
  01-user-profile/SKILL.md
  02-major-matcher/SKILL.md
  03-university-discovery/SKILL.md
  04-research-planner/SKILL.md
  05-llm-data-retrieval/
    SKILL.md
    references/query-strategies.md
    references/extraction-schema.json
    scripts/validate_extraction.py
    tests/
  06-source-verification/
    SKILL.md
    references/source-priority.md
    references/verification-rules.md
    references/conflict-resolution.md
    references/evidence-schema.json
    scripts/check_url.py
    scripts/verify_evidence.py
    scripts/validate_schema.py
    tests/
  07-data-normalization/SKILL.md
  08-admission-analysis/SKILL.md
  09-geographic-analysis/SKILL.md
  10-success-estimation/SKILL.md
  11-university-ranking/SKILL.md
  12-report-generator/SKILL.md
  13-history-trends/SKILL.md
  14-feedback-learning/SKILL.md
```

> 以上是逻辑目录，Coding Agent 应先检查现有 Skill 加载机制、命名规范、目录扫描方式；若不支持数字前缀则采用兼容命名，并提供映射表。不要破坏现有框架。

每个 `SKILL.md` 必须定义：`name`、`description`、触发条件、输入 JSON Schema、输出 JSON Schema、允许使用的工具、步骤、数据来源规则、错误处理、超时/重试、验收条件、示例。大型规则放 references；确定性操作放 scripts；测试覆盖正常、缺失、冲突、伪造来源。

## 4. 数据检索和事实核验协议

### 4.1 任务粒度
检索任务主键建议为 `(school_code, major_code, exam_year, study_mode, metric, admission_unit)`；必要时追加方向、培养方式、专项计划、招生批次。招生年份应明确是考试年份还是入学年份，避免混用。

重点指标：院校及学院、专业代码/名称、考试科目、招生计划、是否含推免、复试线、复试名单、拟录取人数、实际录取人数、调剂要求、报考人数（仅公开时）、学费学制、跨考限制。**报录比不可在缺乏报考人数时凭空计算。**

### 4.2 检索流程
1. Planner 产生检索词及候选官方域名，不预设搜索结果存在。
2. Retrieval 调用已有通用搜索工具取得 URL，调用 Fetch/Browser 获取网页正文或下载 PDF。
3. 保存原始材料、来源标题、最终跳转 URL、HTTP 状态、抓取时间、内容哈希、网页快照/文件路径。
4. LLM 只能针对已取得的原始材料抽取字段，并给出短原文摘录和定位（页码/段落/表格单元格）。
5. 验证器程序核对证据确实存在、数值一致、学校/学院/专业/年份/口径一致。LLM 可帮助判断语义，但不能独自决定 `verified`。
6. 多来源冲突时保留所有版本，优先使用更直接、更权威、更新且口径匹配的原始材料；无法消除则 `conflicted`。
7. 数据缺失时允许限次重试，最终返回 null；不得无休止搜索。

### 4.3 来源优先级
- P0：教育部、研招网等权威主管平台（适用于政策、国家线、官方汇总）。
- P1：高校研究生院及招生学院官网（适用于该校具体招生、复试、录取公告）。
- P2：其他可核实的公开资料（辅助交叉验证）。
- P3：论坛、自媒体、经验帖（仅供线索与主观经验，不能直接认证招生事实）。

**来源优先级按指标适用性判断**：高校的专业招生计划通常应以高校对应年度官方文件为准，不因教育部平台优先级高而覆盖更具体的学校原文。

### 4.4 状态机
`pending → fetched → extracted → verified | partially_verified | conflicted | unverified | missing`。
允许 `stale` 标记（数据过期或后续更新），不应覆盖旧证据。对 `unverified/missing/conflicted` 字段，默认不得参与核心数值评分；如用户要求可展示为待核实信息，但必须显著注明。

### 4.5 字段级数据示例（全部为占位示例，不是真实招生数据）
```json
{
  "school_code": "EXAMPLE",
  "school_name": "示例大学",
  "admission_unit": "示例学院",
  "major_code": "085404",
  "major_name": "计算机技术",
  "exam_year": 2026,
  "study_mode": "full_time",
  "metric": "planned_enrollment",
  "value": 80,
  "unit": "person",
  "scope": { "includes_recommended": null, "special_program": null },
  "evidence": {
    "source_title": "示例大学2026年硕士招生目录",
    "source_url": "https://example.edu.cn/example.pdf",
    "snapshot_path": "evidence/example.pdf",
    "content_sha256": "<actual-hash>",
    "page": 12,
    "original_text": "计划招生80人",
    "retrieved_at": "2026-11-23T12:00:00Z"
  },
  "verification": { "status": "verified", "checks": ["document_identity", "field_match", "scope_match"] }
}
```

URL、内容哈希、引用位置必须由实际工具结果生成；严禁照抄示例。证据可信度若使用分数，必须定义评分规则，不能解释为事实为真的统计概率。

## 5. 决策层设计

### 5.1 先过滤硬约束
目标专业是否招生、是否允许报考、学习方式、考试科目适配、用户明确排除地区等。无法确认的硬约束应标记待核实，而不是默认通过。

### 5.2 再做多维度分析
可配置维度：专业匹配、考试科目匹配、招生竞争、院校与学科偏好、地区与生活成本、用户备考基础、数据完整性。权重由用户偏好或显式配置决定；记录版本和来源。

### 5.3 冲稳保定义
“冲/稳/保”是相对难度标签，**不是录取保证**。缺少用户成绩、往年分布或关键录取数据时，必须输出 `insufficient_evidence`，而不是强行分组。允许输出推荐依据与不确定性；禁止用 LLM 主观编造成功率百分比。

### 5.4 可解释输出
每所院校必须输出：匹配的专业/学院、主要推荐理由、主要风险、参与评分的指标、来源证据引用、缺失/冲突字段、数据更新时间、权重与算法版本。支持改变权重后重算，不需要重新搜索全部数据。

## 6. MCP / Tools 策略

优先复用项目已有能力，不强制引入新的高校专用 MCP。最小工具能力清单：

| 能力 | 用途 | 优先策略 |
|---|---|---|
| Web Search | 找招生目录、公告、政策原始链接 | 复用已有搜索工具；没有再接通用搜索接口 |
| HTTP Fetch / Browser | 真实访问 URL、处理跳转与动态页面 | 复用已有网络/浏览器工具 |
| PDF/HTML Parser | 解析招生目录、名单、表格、扫描件 | 复用解析器；复杂 PDF 保留页码和表格坐标 |
| Evidence Store | 存储快照、哈希、版本、字段证据 | 复用数据库与文件存储 |
| Schema Validator | JSON Schema、枚举、口径一致性 | 本地脚本优先，不必做远程 MCP |
| Ranking Calculator | 规则、权重、排序、敏感性分析 | 本地确定性计算优先 |
| Geo / Maps（P1） | 地理位置、距离、城市信息 | 先评估已有地图工具，再决定是否接入 |
| PDF Export（P1） | 报告生成 | 优先复用现有导出能力 |

LLM Provider 应是可配置的：模型名称、API、超时、token 预算、工具调用支持、联网能力检测。**不能把“LLM 返回搜索结果”当作已经完成联网。**

## 7. 数据存储与缓存

建议使用项目现有数据库存元数据、文件系统/对象存储保存原始网页和 PDF；若现有项目使用 SQLite，可沿用，避免为个人规模项目引入不必要基础设施。至少有以下逻辑表：

- `research_jobs`：任务状态、重试、耗时、模型、费用。
- `source_documents`：URL、标题、发布日期、获取时间、快照、内容哈希、可信主体。
- `extracted_facts`：指标值、专业/年份/口径、来源定位、验证状态。
- `fact_conflicts`：冲突值、各自证据、解决理由。
- `recommendation_runs`：用户约束快照、权重、模型/规则版本、输出。
- `user_corrections`：用户反馈与人工核实记录。

缓存必须支持有效期、重新验证、官方更新覆盖逻辑；不要删除历史版本。不同 Agent 实例的会话上下文隔离，但经权限控制的公开证据可以复用。

## 8. 输出契约与跨 Agent 交接

输出 `recommendation-result.json`，定义 `schema_version`（如 `1.0.0`），包含：

```json
{
  "schema_version": "1.0.0",
  "run_id": "generated-at-runtime",
  "generated_at": "runtime-iso8601",
  "profile_snapshot": {},
  "constraints": {},
  "research_coverage": { "verified": 0, "missing": 0, "conflicted": 0 },
  "recommendations": [
    {
      "school_code": "EXAMPLE",
      "school_name": "示例大学",
      "admission_unit": "示例学院",
      "major_code": "085404",
      "major_name": "计算机技术",
      "tier": "insufficient_evidence",
      "score": null,
      "reasons": [],
      "risks": [],
      "evidence_ids": [],
      "missing_metrics": []
    }
  ],
  "methodology_version": "1.0.0"
}
```

下游“考研资料生成 Agent”读取 `school_code`、`major_code`、`exam_year`、`evidence_ids` 等字段，按相同证据协议查询考试科目、真题来源和复习资料。不得把用户推荐报告里的自然语言当作事实源。

## 9. 主控 Agent 执行伪代码

```python
profile = run_skill("user-profile", user_input)
candidates = user_supplied_schools or run_skill("university-discovery", profile)
research_tasks = run_skill("research-planner", profile, candidates)
for task in research_tasks:
    raw = run_skill("llm-data-retrieval", task, available_tools)
    verified = run_skill("source-verification", raw)
    evidence_store.save(raw, verified)
normalized = run_skill("data-normalization", evidence_store.facts_for(research_tasks))
# P1: major-matcher, admission-analysis, geographic-analysis, success-estimation
recommendations = run_skill("university-ranking", profile, normalized)
export_versioned_json(recommendations)
# P1: report-generator
```

实际实现应支持并发限制、幂等任务、断点续跑、取消、错误分类、缓存命中、成本预算和审计日志。对于被网站限制访问的内容，不绕过认证或访问控制。

## 10. 开发阶段与验收

### Phase 0：现有项目审计
- [ ] 检查框架目录、Skill 加载规范、MCP 注册、模型提供方、工具权限、日志、数据库和工作区隔离。
- [ ] 形成 `integration-audit.md`：现有能力、缺口、复用接口、改动范围；不得假定任何接口已经存在。

### Phase 1：七个 P0 Skills 的 MVP
- [ ] 画像输入、候选院校发现、任务规划、真实联网检索、证据验证、标准化、基础排序闭环。
- [ ] 每个关键数值能打开原始证据；无证据不进入核心计算。
- [ ] 用户直接指定学校和专业时跳过院校发现。
- [ ] 输出版本化 JSON；支持缺失、冲突和失败状态。

### Phase 2：完整分析
- [ ] 加入专业匹配、招生竞争、地理、相对风险评估和报告生成。
- [ ] 支持用户自定义权重、硬约束、重算和敏感性分析。

### Phase 3：增强
- [ ] 历年趋势、增量更新、反馈学习；积累真实标签数据后才考虑概率模型。
- [ ] 对接下游考研资料生成 Agent。

### 必测场景
1. 官方 PDF 存在且字段清晰 → `verified`，定位准确。
2. LLM 编造 URL → Fetch 失败，禁止 `verified`。
3. 同校不同年份数据混合 → 拒绝合并。
4. 计划招生人数含推免但口径未知 → 不作为明确统考名额。
5. 官网与第三方数值冲突 → 保留两者，解释取舍或标 `conflicted`。
6. 没有公开报考人数 → 报录比为 null。
7. 用户仅指定两所院校 → 只分析指定院校，不擅自扩充。
8. 搜索/模型超时 → 可重试、可恢复、可查看错误。
9. 缺少用户成绩与历史录取数据 → 不输出伪精确成功率。
10. 两个 Agent 实例 → 会话隔离、授权证据复用。

## 11. Coding Agent 实施指令

1. **先审计，再写代码**：读取当前仓库，不推断路径、语言、MCP、Skill API 的存在。
2. 输出实际项目适配方案、模块文件变更清单和数据迁移方案，确认不修改不相关实例。
3. 先完成 Evidence Store 与字段级验证协议，再实现 LLM 搜索；禁止只做“模型输出 JSON”的假闭环。
4. 实现 P0 七个 Skills，并逐个提供单元测试与端到端测试。
5. 每次检索记录实际工具、来源 URL、抓取时间、内容哈希和证据定位。
6. 给出至少一个可复现的真实公开招生信息测试用例；测试必须验证来源内容，不能依赖模型自评。
7. 实现版本化输出和下游 Agent 可读取的接口；不修改下游 Agent 的内部业务逻辑。
8. 最终提交：架构说明、Skill 清单、接口 Schema、数据库迁移、测试结果、已知限制和运行方法。

## 12. 最终验收标准

**系统成功不是“能给出 10 所院校的完整漂亮报告”，而是“每项关键推荐依据可追溯、错误可检测、缺失敢于留空、推荐过程可解释、结果可复现”。**
