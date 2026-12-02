# 验收报告（2026-11-18）

> 2026-11-23（晚间）：旧院校推荐实例已删除后重建 Phase 1，仅绑定 `user-profile`，当前发布 v2；旧 `university-data`/`admission-ml` 未恢复。下文历史测试数字不包含本次重建。

## 已执行

| 检查 | 结果 |
| --- | --- |
| 全扩展测试：`pytest -c extensions/postgraduate/pytest.ini extensions/postgraduate/tests extensions/postgraduate/mcp/tests -q` | **66 passed，10.18 秒** |
| 原平台回归：`pytest -c backend/pyproject.toml backend/tests -q` | **240 passed，20.61 秒** |
| 原有受跟踪文件 diff | 空；仅新增 extensions/postgraduate/，用户原计划书保留 |
| 依赖安装 | 无；使用现有 backend/.venv，新增依赖清单限扩展内 |
| Ruff / compileall / Compose override 配置验证 | 全部通过 |
| Herdr 协作 | pg-data（招生/ML + 独立审查）、pg-knowledge（知识/通知）、pg-skills（14 Skills/提示词），实际使用 omp；专用 wE:tA/wE:tB，主 tag wE:t6 未分屏 |

测试在临时平台库/业务库运行。限制进程或线程通信的沙箱曾导致挂起，终止后在获准的沙箱外重跑，以上通过结果来自完整执行，不是超时后推断。

## 覆盖范围

- 六个真实 stdio MCP 的工具清单与平台同步契约；ping 和结构化返回；默认不暴露写入/审核工具。
- 招生五类分数线与来源记录、学校/学院/专业/校区/年份隔离、无数据回退；ML 无模型 null 概率和禁止假指标。
- 课程五元组隔离、未审核提案不可见、知识关系审核、先修环检查、题目考点约束、作答幂等。
- 普通 Agent 即便提供格式合法来源也不能导入已验证真题/改编题；管理员导入要求版权说明；原创与真题标签分离。
- 白名单、授权、幂等冲突、限流、失败/不确定状态；单次 dry-run 在真实模式下仍不外发；缺失或空企微白名单拒绝。
- 精确域名、HTTPS/443、私网/混合/多播 DNS 拒绝、解析 IP 固定连接、robots、外部内容不可信标记、跨调用持久配额。
- 文档路径越界、文件/根目录软链接拒绝、Word 导出回读。
- 两 Agent 发布与重复安装无新增版本；院校实例不绑定通知/知识写入；运行时拒绝越权工具调用；Skill/Server 停用生效；卸载保留原 Agent 和共享提示词。
- 14 Skills 全部被现有 loader 解析；所需工具依赖缺失时发布校验拒绝；提示词与工具边界一致。

独立 omp 审查编写了 8 项回归，主 Codex 补充 Workflow 直接工具引用的第 9 项回归；发现的缺陷修复后均作为普通必过测试执行，**没有 xfail/skip 豁免**。

## 未作为已通过事项

- 初次交付时旧镜像缺少 Skill/MCP 模块；随后用户确认升级，现已完成实际生产迁移、实例发布和连通性检查，详见 [deployment-report.md](deployment-report.md)。
- 没有真实搜索/地图 Key，没有执行付费 API 请求，没有发送真实邮件/企微消息。
- 未导入至少五所真实同专业院校数据、真实大纲或真题；测试样本不得用于业务报告。
- 业务生成采用脚本化模型验证链路，未评估真实 LLM 推荐/出题质量。
- 未训练 ML，未提供概率模型、向量检索、OCR、浏览器、PDF 导出、附件发送或定时调度。
- 备份恢复流程已提供，但未对生产卷执行恢复演练；文档资源限额已加在 stdio 进程，未用真实恶意 PDF 做资源耗尽攻击演练。

## 结论

仓库当前版平台上的两实例注册、发布、权限隔离与卸载 MVP 已验证；用户确认升级后，生产接入及 Mock 模型执行也已通过。不能将本报告表述为计划书 P0–P5 所有真实业务数据、模型和外部集成已验收。

## 2026-11-23 学院数据能力增量

- 扩展测试：**71 passed**（新增学校/校区/计划/统计导入与查询测试）。
- 新增 MCP 工具：`search_schools`、`get_campus_location`、`get_enrollment_plan`、`get_admission_stats`；扩展 `search_programs`、`get_admission_history`。
- 导入学校主数据：教育部 2026 全国普通高等学校名单 **2952 所**。
- 导入招生数据：浙江工商大学 2026 年 **8 个专业**的专业目录计划与录取统计；**0 条分数线**。
- 校区：浙江工商大学下沙校区地址 1 条；**无坐标**（`AMAP_API_KEY` 未配置）。
- Agent：`postgrad-university-advisor` **v8**，26 个工具（18 MCP + 8 平台原生）、7 个 Skill。
- 真实执行验证：查询 085404 计算机技术，调用 `search_schools`、`search_programs`、`get_enrollment_plan`、`get_admission_stats`、`get_campus_location`、`get_source_evidence`；返回计划 63、实际录取 74、校区地址，并明确标注专业培养校区未知、无坐标、无推免/统考拆分。
- 未完成：10 所院校覆盖、2024/2025 历史数据、分数线、地图坐标、搜索/抓取 Key、引用校验。

## 2026-11-23 院校推荐能力删除

- 删除 `postgrad-university-advisor` Agent。
- 删除 7 个 advisor Skill：`university-research`、`admission-extraction`、`source-verification`、`geo-analysis`、`admission-risk-analysis`、`school-recommendation`、`workspace-document-crud`。
- 删除 MCP：`postgrad-university-data`、`postgrad-admission-ml`。
- 删除 `/postgraduate-data/university_data.sqlite3`。
- 保留 `postgrad-exam-coach` 及其 9 个 Skill；共享 MCP 保持不变。
- 调整扩展测试为 coach-only：**46 passed**。

## 2026-11-23 晚间 Phase 1 重建

- 新增 `postgrad-university-advisor` Agent，绑定 `user-profile`，线上发布 **v2**。
- 新增 `user-profile` Skill、`profile-schema.json`、`profile-example.json`。
- 扩展测试：`test_advisor_skills.py`、`test_skills.py`、`test_integration.py` 共 **11 passed**。
- Ruff 检查通过。
- 真实执行验证：输入计算机专硕画像，执行 `completed`；返回 `candidate_profile`，JSON Schema 校验 **0 错误**；`score_scale` 为字符串 `"500"`，`cross_major` 为 `null`，未输出院校推荐或录取概率。
- 当前限制：不联网、不查院校、不写工作区；后续 Skill 与联网检索底座尚未实现。
