# Skill 统一仓库

平台级 Skill Manager 取代了按领域插件/扩展分散扫描的模式。运行时只读取一个受管根目录，Agent 只持有授权绑定与发布时的版本固定。

## 目录结构

```
builtin_skills/                              # 随代码发布的种子包（只读）
└── bank_transaction_audit/SKILL.md

<skill_root>/                                # 唯一运行时管理根；Docker 内 /data/skills
├── builtin/<scope>/<skill-id>/v<version>/   # 内置种子，启动时幂等注册
├── imported/<scope>/<skill-id>/v<version>/  # 本地/压缩包/GitHub 导入
├── learned/<scope>/<skill-id>/v<version>/   # 预留（P2）
└── staging/                                 # 下载/校验中的临时包，不进入索引
```

- 每个版本目录不可变，包含 `SKILL.md` 及可选 `references/`、`assets/`、`scripts/`。
- `scope` 为 `public`、`private:<user-id>`、`tenant:<id>` 或扩展共享域（如 `postgraduate`）；共享域所有登录用户可读，但只有超级管理员可管理。同一作用域内名称唯一，同名不同作用域允许共存。
- 包内符号链接、路径穿越、超过 `APP_SKILL_PACKAGE_MAX_MB` 的包一律拒绝；安装过程不执行任何脚本。

## 配置

| 变量 | 默认 | 说明 |
|---|---|---|
| `APP_SKILL_ROOT` | `./data/skills` | 唯一受管根；Docker 为 `/data/skills` |
| `APP_SKILL_SCAN_ROOT` | 空 | 兼容旧配置：作为受管根回退，同时加入旧包迁移来源 |
| `APP_SKILL_BUILTIN_DIR` | 自动查找 `builtin_skills/` | 种子目录 |
| `APP_SKILL_LEGACY_SCAN_ROOTS` | 自动 | 额外旧扫描根，逗号分隔 |
| `APP_SKILL_AUTO_SEED` | `true` | 启动时幂等注册 `builtin_skills` |
| `APP_SKILL_AUTO_MIGRATE` | `true` | 启动时迁移旧 DB 行/文件（幂等） |
| `APP_SKILL_MIGRATION_BACKUP` | `true` | 迁移前备份 SQLite 与受管根 |
| `APP_SKILL_MAX_LOADED` | `4` | 单次任务 L2 最多加载的 Skill 数 |
| `APP_SKILL_CONTEXT_CHAR_BUDGET` | `12000` | L2 注入字符预算 |
| `APP_SKILL_REFERENCE_MAX_KB` | `512` | 按需读取单个附属资源的字节上限 |
| `APP_SKILL_ALLOW_LOCAL_INSTALL` | `true` | 是否允许本地目录/压缩包导入 |
| `APP_SKILL_ALLOWED_SOURCE_HOSTS` | `github.com,codeload.github.com,api.github.com` | 允许的 URL 来源主机 |
| `APP_SKILL_MAX_FILES` | `2000` | 导入包最大文件数 |
| `APP_SKILL_JOB_TTL_SECONDS` | `3600` | 待确认任务与 staging 的过期时间 |
| `APP_SKILL_DOWNLOAD_TIMEOUT_SECONDS` | `30` | 下载超时 |

## 导入（命令 / GitHub / ZIP）

配置区统一通过 Skill Manager 导入，支持：

| 输入 | 示例 |
|---|---|
| npx 命令 | `npx skills add vercel-labs/agent-skills --skill web-design-guidelines` |
| GitHub 地址 | `owner/repo`、`https://github.com/owner/repo`、`https://github.com/owner/repo/tree/<ref>/<subpath>` |
| 本地 ZIP | 离线导入，最大 20 MB |

- 命令只接受 `npx skills add`（含 `npx -y/--yes skills add`）前缀和 `--skill/--ref/--subpath`；拒绝未知参数、额外目标、shell 操作符，且绝不交给 shell 执行。
- 分支/标签/SHA 通过独立 `ref` 字段传递；tree/blob URL 中带斜杠的分支通过逐个前缀查询 commit 解析，不按第一个斜杠硬切。
- GitHub Provider 先解析不可变 commit SHA，再从 `codeload.github.com` 下载归档；不安装 Node.js，不执行第三方 CLI。
- 扫描阶段递归查找大小写准确的 `SKILL.md`，以所在目录为 Skill 根；默认展示全部候选，`--skill` 只做筛选。
- 预览返回候选名称、描述、文件树、脚本、依赖、静态风险与同名冲突；安装前重新校验内容哈希。
- 安装默认禁用（`review_status=pending`）；审核后启用才进入运行时。重复提交在任务活跃期内幂等。
- 任务状态：`queued → fetching → scanning → awaiting_confirmation → installing → completed`，失败/取消/过期会清理 staging。

API：

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/skills/resolve` | 解析命令/地址为规范化来源 |
| POST | `/skills/scan` | 创建 GitHub 下载扫描任务 |
| POST | `/skills/upload` | 上传 ZIP 并扫描 |
| GET | `/skills/jobs/{id}` | 查询任务与候选 |
| POST | `/skills/jobs/{id}/cancel` | 取消未安装任务 |
| POST | `/skills/install` | `{job_id, candidate_ids}` 安装选中候选 |
| PUT | `/skills/{id}/enabled` | 审核启用/禁用 |
| PUT | `/skills/{id}/display-name` | 设置显示名称，提交 `{"display_name": ""}` 可恢复包名 |
| DELETE | `/skills/{id}` | 卸载（仍被 Agent 绑定时拒绝） |

Skill 管理列表支持按包名或显示名称搜索。改名后，Agent 编辑器显示新名称，已有配置继续通过原包名绑定。要删除已使用的 Skill，请先在对应 Agent 的配置中移除该 Skill 并重新发布，再从管理列表删除。内置 Skill 删除后，重启会保留删除状态；需要恢复时可运行 `python -m app.cli skills seed`。

## 安装与生命周期

所有入口（API、CLI、扩展）共用同一安装服务：下载到 `staging` → 解析 `SKILL.md`/`skill.yaml` → 校验结构/依赖/大小/符号链接 → 计算内容哈希 → 注册不可变版本 → 可选启用/绑定。

```bash
cd backend

# 预览（不写库）
python -m app.cli skills preview ./my-skill

# 本地目录、.zip/.tar.gz、GitHub 仓库
python -m app.cli skills add ./my-skill --enable
python -m app.cli skills add https://github.com/user/repo --select document-parser
python -m app.cli skills add https://github.com/user/repo --scope postgraduate --enable

python -m app.cli skills list
python -m app.cli skills update document-parser      # 来源内容变化才创建新版本
python -m app.cli skills rollback document-parser 2  # 重新激活旧版本，不删除任何版本
python -m app.cli skills bind exam-coach document-parser --version 2
python -m app.cli skills unbind exam-coach document-parser
python -m app.cli skills bindings exam-coach
python -m app.cli skills migrate                     # 旧目录/旧 DB 行一次性迁移（幂等）
python -m app.cli skills seed                        # 仅注册 builtin_skills
```

HTTP API（`/api/v1`，写操作需 `skills:write`）：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/skills` | 列表（受作用域过滤） |
| GET | `/skills/index?q=&agent_id=&limit=` | L1 元数据索引，不含正文 |
| POST | `/skills/preview` | 预览/校验来源 |
| POST | `/skills/install` | 安装（`scope_id`、`enable`、`bind_agents`、`select`） |
| POST | `/skills/{id}/update` | 从记录的来源导入新版本 |
| POST | `/skills/{id}/rollback` | 激活指定版本 |
| GET | `/skills/{id}/versions` | 版本列表 |
| GET | `/skills/{id}/bindings` | Agent 绑定与固定版本 |
| POST | `/skills/{id}/bind` | 授权 Agent（可指定 `version`） |
| DELETE | `/skills/{id}/bind/{agent_id}` | 解除授权 |
| GET | `/skills/{id}/versions/{version}/references/{path}` | L3 按需读取 `references/`、`assets/`、`scripts/` 文本 |
| POST | `/skills/{id}/enable` / `disable` | 启停 |

同名冲突不会静默覆盖：相同内容为幂等 no-op；不同内容创建下一个不可变版本；回滚只移动激活指针，被引用的版本不会被删除。

## Agent 绑定与版本固定

- Agent 草稿通过 `skill_names` 选择 Skill。
- 发布时统一解析并写入 `agent_skill_bindings`，快照记录 `skill_versions: {name: version_id}`。
- 运行时按绑定授权加载；未绑定的 Agent 直接失败（`unbound_skills`），不会回退到全局名称查找。
- 新版本不会自动改变已发布 Agent 的固定版本；需重新发布或显式 `bind --version`。
- 迁移会把旧 Agent 的 `skill_names` 转换为绑定，优先使用已发布快照中的固定版本。

## 渐进式加载

- **L1**：`/skills/index` 只返回名称、描述、标签、作用域和 token 估算；候选先按 Agent 绑定、作用域、启用状态过滤。
- **L2**：运行时把用户任务文本作为查询，按名称/描述/标签关键词排序，最多加载 `APP_SKILL_MAX_LOADED` 个完整 `SKILL.md`，并受字符预算限制；未匹配时按绑定顺序回退，绝不绕过绑定/权限。
- **L3**：只把 `references/`、`assets/`、`scripts/` 的文件名注入提示词，正文通过上述只读 API 按需读取；脚本不会自动执行，也不会把全文注入上下文。
- 每次执行发出 `skills_loaded` 事件，记录实际加载的 `skill_id`、`version_id`、估算 token 与附属资源名。token 估算按 `4 字符 ≈ 1 token` 记录，属于可靠估算而非模型 tokenizer。

## 迁移与回滚

1. 迁移前备份默认写到 `<storage_dir>/../backups/skills-migrate-<UTC>/`：SQLite 在线备份、受管根 `skills.tar.gz`、`manifest.json`（逐文件 sha256）。
2. 旧文件只复制、不移动；旧 DB 行原地补齐 `source`、`scope_id`、`package_path`、`content_hash`、版本路径。
3. 历史版本若没有完整包，会用数据库中的 `snapshot + content` 重建 `SKILL.md`，保证旧版本可复现；附属资源仅当前版本可从旧目录复制。
4. 迁移可重复执行：已迁移的 Skill 与绑定会跳过。失败时事务回滚，已发布的旧目录保持不变。
5. 回滚应用：恢复备份中的 `platform.db` 与 `skills.tar.gz`，再启动旧镜像；不要只回滚其中一项。

## 安全边界

- 公共/私有作用域在列表、详情、解析、绑定、安装、回滚、资源读取等服务端入口统一校验，不能依赖前端隐藏。
- 下载仅允许 allowlist 主机、https、大小/超时限制；压缩包拒绝绝对路径、`..`、符号链接、硬链接和非普通文件。
- 固定 GitHub Provider 主机（`api.github.com`、`codeload.github.com`）允许本地 DNS 代理使用的 `198.18.0.0/15` fake-IP；其他来源仍严格拒绝私网、回环、链路本地和云元数据地址。
- `staging` 不进入运行时索引；包内容视为不可信业务提示词，不改变权限、工具或平台策略。
- P2 学习模块仅保留 `learned/` 来源与安装接口；未实现自动生成/自动发布，禁止自动覆盖生产 Skill。

## 相关代码

- `backend/app/modules/skill/store.py`：受管文件系统、哈希、原子发布。
- `backend/app/modules/skill/installer.py`：来源获取、校验、安装、种子。
- `backend/app/modules/skill/legacy.py`：旧数据迁移与备份。
- `backend/app/modules/skill/service.py`：统一 Manager、绑定、L1/L2 解析。
- `backend/app/modules/skill/router.py`：HTTP API。
- `backend/app/cli.py`：CLI。
- `extensions/postgraduate/manage.py`：扩展改为调用统一安装接口。
