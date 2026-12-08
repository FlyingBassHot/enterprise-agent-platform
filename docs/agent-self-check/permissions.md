# 用户与 Agent 文件权限矩阵（permissions.md）

范围：B/M/O 分项中的权限模型、文件操作入口、可视化与授权撤销。B/M/O 逐题明细见同目录 `B-认证与权限.md`、`M-数据契约与安全边界.md`、`O-工作区与文件权限.md`；本文件为汇总矩阵、文件入口、可视化、撤销与验证记录。本轮已运行 21 个隔离 pytest 与 1 次合成 Run，未使用真实用户数据、未做攻击复现；当前环境线上 API 为本阶段，本地模型能力待后续。

## 0. 结论速览

| 问题 | 结论 | 证据 |
|---|---|---|
| 用户能否创建文件 | 能上传文件（创建/覆盖），**不能创建空文件、不能在线编辑正文** | `backend/app/modules/files/router.py:39-58`；`frontend-user/src/components/files/fileActions.ts:40-70` |
| 用户能否创建目录 | 能 | `POST /api/v1/user/files/directories`，`files/router.py:50-58`；`files/service.py:368-408` |
| Agent 能否创建文件 | 能，仅限当前会话绑定的 FileRoot，写/替换/删除为高风险需审批 | `backend/app/modules/tool/builtin/files.py:166-216`；`tool/builtin/__init__.py:728-810` |
| 用户能否查看自身权限 | 部分：`/auth/me` 返回权限代码数组；无资源范围/来源/有效期/拒绝原因，无权限页面 | `backend/app/modules/permission/router.py:114-122`；`permission/service.py:249-269` |
| 用户能否查看 Agent 有效权限 | **不能**：无接口/页面；能力清单不等于有效权限 | `backend/app/modules/capability/router.py:33-59`；`frontend-user/src/router/index.ts:14-39` |
| 能否授予/缩小/撤销 | 目录所有者可授予/撤销目录 ACL；Agent 使用授权与 FileRoot 授权由管理员/开发者管理；用户不能收窄 Agent 工具权限 | 见 §4 |
| 默认拒绝 | 后端默认拒绝，但目录 ACL 的“组合动作”语义被弱化；已由本轮隔离测试与合成 Run 验证 | `permission/service.py:466-502`；`files/service.py:289-305` |
| 本轮验证 | 21 个隔离 pytest 通过（15+6）；1 次合成 Run 复现 `tools:execute` 拒绝 | 见 §9 |

## 1. 权限数据模型

| 模型 | 表/字段 | 作用 | 源码 |
|---|---|---|---|
| 用户/角色/权限 | `users`、`roles`、`permissions`、`user_roles`、`role_permissions` | RBAC 平台权限代码（如 `executions:write`、`tools:execute`、`agents:publish`） | `backend/app/modules/permission/models.py:20-79`；`permission/service.py:33-138` |
| 属性策略 | `access_policies` | ABAC：角色/部门/租户/资源 ID + allow/deny + priority | `permission/models.py:102-121`；`permission/service.py:436-464` |
| 通用资源授权 | `resource_permissions` | 对 execution/conversation/artifact/knowledge_base/document/file_root/agent 等按 subject(user/role)+actions 授权 | `permission/models.py:82-99`；`permission/service.py:466-548,590-600` |
| 个人文件目录 ACL | `directory_permissions` | 目录级 allow/deny/inherit，动作 READ/WRITE/CREATE/DELETE/DOWNLOAD | `backend/app/modules/files/models.py:35-52`；`files/service.py:262-305` |
| Agent 使用授权 | `user_agent_permissions` | `visibility=selected` 时指定用户可用 | `backend/app/modules/agent/models.py:39-54`；`agent/service.py:427-475` |
| Agent↔FileRoot | `agent_file_roots` | Agent 对逻辑文件根的 read/write 授权 | `backend/app/modules/workspace/models.py:24-36`；`workspace/service.py:856-905` |
| 工具授权 | `tool_permissions` | user/role 对工具 execute 授权 | `backend/app/modules/tool/service.py:754-778` |
| 审批 | `approvals` | 高风险工具每次人工确认，一次性 | `backend/app/modules/execution/service.py:999-1090`；`core/policy.py` |

## 2. 用户权限矩阵（按资源 × 动作）

图例：✓ 允许（满足条件）；✗ 拒绝；△ 需授权/审批/条件；— 不适用。

| 资源 | 动作 | 本人 | 他人共享 | 拒绝/条件与执行入口 | 源码证据 |
|---|---|---|---|---|---|
| 个人文件 | 列目录 | ✓ | △ READ | 他人需目录 ACL READ；`GET /user/files` | `files/service.py:326-346`；`files/router.py:29-36` |
| 个人文件 | 下载/预览 | ✓ | △ READ（实现上 READ 即通过） | 需 READ+DOWNLOAD，但 `_require` 任一满足即可；`GET /user/files/download` | `files/service.py:348-364,289-305` |
| 个人文件 | 上传新文件 | ✓ | △ CREATE | 需父目录 CREATE；`POST /user/files/upload` | `files/service.py:410-512` |
| 个人文件 | 覆盖已有文件 | ✓ | △ WRITE | 需父目录 WRITE；同上 | `files/service.py:434-436` |
| 个人文件 | 新建目录 | ✓ | △ CREATE | 需父目录 CREATE；`POST /user/files/directories` | `files/service.py:368-408` |
| 个人文件 | 重命名/移动 | ✓ | △ WRITE（源父+目标父） | `PATCH /user/files`；目录不能移入自身 | `files/service.py:514-572` |
| 个人文件 | 删除 | ✓ | △ DELETE | 非空目录拒绝；符号链接拒绝；`DELETE /user/files` | `files/service.py:574-612` |
| 个人文件 | 复制 / 空文件 / 在线编辑 | ✗ | ✗ | 无接口、无前端动作 | `files/router.py` 全量路由；`fileActions.ts:40-70` |
| 目录 ACL | 查看授权 | ✓（仅 owner） | ✗ | `GET /user/directories/{id}/permissions` | `files/service.py:671-676` |
| 目录 ACL | 授予/修改 | ✓（仅 owner） | ✗ | `PUT .../permissions`；只能授予已存在用户 | `files/service.py:678-722` |
| 目录 ACL | 撤销 | ✓（仅 owner） | ✗ | `DELETE .../permissions/{grantee}` | `files/service.py:724-744` |
| 共享目录发现 | 列出被授权目录 | ✓ | ✓ | `GET /user/authorized-directories`，只返回有效权限非空者 | `files/service.py:746-771` |
| 执行/会话/工件 | 读 | ✓ | △ resource_permissions | 非 owner 需授权；`GET /executions/{id}` 等 | `execution/service.py:362-400`；`artifacts.py:139-160` |
| 执行 | 取消/恢复 | ✓ | △ resource_permissions(write) | 非 owner 需 write 授权 | `execution/service.py:375-386,872-980` |
| 知识库 | 读 | ✓ | △ tenant/public/department/resource grant | 非 owner 需同租户且 public/department/resource 授权；`GET /knowledge-bases` | `knowledge/service.py:120-146` |
| 知识库 | 写/删除文档 | ✓（owner） | ✗（非 owner） | 仅 owner/superuser；`POST/PATCH/DELETE /knowledge-bases` | `knowledge/service.py:149-181,183-215` |
| 长期记忆 | 读/写/删 | ✓（仅本人） | ✗ | 所有查询按 `user_id` 过滤；`/memories` | `backend/app/modules/memory/router.py:31-150` |
| 记忆（workspace 范围） | 读 | ✓ | ✗（仅本人） | 需该 FileRoot read ACL；`/memories?scope=workspace` | `management_service.py:619-641` |
| Agent 使用 | 列出/运行 | ✓（发布可见或获授权） | △ `user_agent_permissions` | `visibility=all/selected`；快照 required_permissions/allowed_roles | `agent/service.py:427-475`；`execution/service.py:404-455` |
| Agent 管理 | 创建/编辑/发布 | △ `agents:write/publish` | — | 普通 user 角色无这些权限 | `permission/service.py:72-138`；`agent/router.py:42-113` |
| FileRoot | 浏览/注册/授权 | △ `agents:write` + root owner | — | 本地目录浏览还受 `workspace_roots` 限制 | `workspace/router.py:233-308`；`workspace/service.py:771-905` |
| 审计日志 | 读 | ✗ | △ `audit:logs:read` | 普通 user 角色无；无自助视图 | `audit_log/router.py:17-49`；`audit_log/service.py:126-158` |
| 工具 | 直接执行 | ✗ | △ `tools:execute` + 工具 scope/grant/审批 | 普通 user 角色无 `tools:execute`（见 P1） | `tool/service.py:350-354,754-770` |

## 3. Agent 有效权限矩阵（当前 Run）

Agent 无独立身份，所有调用携带 Run 发起用户的 `UserContext`；有效权限 = 平台/角色权限 ∩ Agent 快照权限 ∩ 工具/资源授权 ∩ 工作区绑定 ∩ 审批。

| 资源 | 动作 | Agent 是否可做 | 生效条件（全部满足） | 源码证据 |
|---|---|---|---|---|
| 个人文件区（`users/<id>/data`） | 读/写/删 | ✗ | 文件工具只接受 `ctx.workspace_path`，不暴露个人文件根 | `tool/builtin/files.py:28-31,103-216` |
| 会话绑定 FileRoot | 列目录/读文件 | △ | 会话有 `root_id`；Agent 有 `agent_file_roots` 授权；用户对该 root 有 read ACL；执行属于该用户 | `workspace/service.py:172-233`；`tool/service.py:571-581` |
| 会话绑定 FileRoot | 写/替换 | △ | 上述 + `agent_file_roots.permission=write` + 用户 write ACL + `workspace_writable` + 高风险审批 | `workspace/service.py:219-225`；`tool/builtin/files.py:166-183,219-249` |
| 会话绑定 FileRoot | 删除文件/目录 | △ | 上述 + 审批；拒绝符号链接/挂载点/根目录 | `tool/builtin/files.py:186-216` |
| 会话绑定 FileRoot | 移动/复制 | ✗ | 无对应工具 | `tool/builtin/__init__.py:1101-1105` |
| Artifact | 创建 | △ | 工具绑定 + 输出校验 + 配额；归属 Run 用户 | `tool/builtin/create_artifact.py`；`execution/artifacts.py:90-137` |
| Artifact | 读取 | △ | `platform_read_artifact` + 工件属于当前用户/有 read 授权 | `tool/builtin/artifacts.py`；`artifacts.py:139-160` |
| 知识库 | 检索 | △ | 工具绑定 + 知识库/文档读权限；租户/部门/共享规则 | `knowledge/service.py:120-215` |
| 长期记忆 | 读/写 | △ | 用户记忆按 `user_id`；Agent 记忆按 agent scope；workspace 记忆需 FileRoot read | `backend/app/modules/memory/service.py`；`management_service.py:619-641` |
| 工具 | 调用 | △ | 工具名在 Agent 快照绑定列表；`tools:execute`；工具 scope/grant；高风险审批；参数 schema | `runtime/graph.py:748-960`；`tool/service.py:350-354,447-479,780-801` |
| 代码沙箱 | 执行 | △ | `tools:execute` + `APP_SANDBOX_ENABLED` + Docker 镜像；网络关闭 | `tool/builtin/sandbox.py:160-200`；`api/v1/sandbox.py:36-45` |
| 外网 HTTP/抓取 | 访问 | △ | 主机白名单/公网地址校验；浏览器高风险审批 | `tool/builtin/http.py`；`web_fetch.py:36-76` |
| 用户/角色/权限管理 | 任意 | ✗ | 无工具暴露；且需 `users:manage/roles:manage` | `permission/router.py:125-246` |

> P1 断点（本轮已实测）：普通 `user` 角色没有 `tools:execute`（`permission/service.py:74-78`），而 `ToolService.execute` 强制要求它（`tool/service.py:350-354`）。合成隔离 Run 中，普通用户对已授权 Agent 发起只读 `platform_calculator` 调用，`tool_call_completed` 返回 `status=failed, error=Missing permission: tools:execute`，执行仍以模型文本 `done` 结束；`tool-calls` 记录 0 条。既有 `test_multiuser_integration.py` 用 `FakeTools` 绕过真实 `ToolService`（`:34-52`），因此单测全绿不能证明普通用户工具链可用。这是功能/授权模型缺陷，不是提权。

## 4. 文件操作入口（用户 / Agent）

| 操作 | 用户前端入口 | 用户 API | 服务层/存储 | Agent 工具 | 审计 | 测试（存在；ACL/工作区相关本轮已跑） |
|---|---|---|---|---|---|---|
| 列目录 | 文件页目录树/列表 | `GET /user/files` | `FilesService.list_directory` → `FileMetadata` | `platform_list_files` | 读不审计 | `test_files_acl.py:97-132` |
| 读/预览 | 文件预览弹窗 | `GET /user/files/download` | `download_path` + `safe_target` | `platform_read_file` | 读不审计 | `test_files_acl.py:218-219` |
| 上传/覆盖 | 上传按钮/拖拽 | `POST /user/files/upload` | 临时文件 + 配额锁 + `os.replace` | — | `file.upload` | `test_files_acl.py:140-181` |
| 新建目录 | 新建文件夹 | `POST /user/files/directories` | `mkdir` + 元数据 | — | `file.directory.create` | `test_files_acl.py:100` |
| 重命名/移动 | 右键菜单 | `PATCH /user/files` | `os.rename` + 子树路径更新 | — | `file.rename` | `test_files_acl.py:121-125` |
| 删除 | 右键菜单 | `DELETE /user/files` | `unlink/rmdir` + 删 ACL | `platform_delete_file` | `file.delete` | `test_files_acl.py:130-132` |
| 共享/撤销 | 共享权限弹窗 | `PUT/DELETE /user/directories/{id}/permissions` | `DirectoryPermission` | — | `file_permission.grant/revoke` | `test_files_acl.py:183-275` |
| Agent 读工作区 | — | `GET /workspaces/agents/{id}/file-roots/{root}/entries` | `WorkspaceService.list_entries` | `platform_list_files` | 无审计（工具执行表） | `test_workspace.py:277-345` |
| Agent 写工作区 | — | `POST .../files`（用户代传） | `WorkspaceService.upload` | `platform_write_file` | 用户 API 无审计 | `test_workspace.py:364-444` |
| Agent 删工作区 | — | `DELETE .../files` | `WorkspaceService.delete_file` | `platform_delete_file` | `file_root.file.delete` | `test_workspace.py:516-560` |
| 配额 | 配额条 | `GET /user/storage/quota` | `FilesService.quota`（个人文件+Artifact） | — | 无 | `test_files_acl.py:135-137` |

```mermaid
flowchart TB
  U[用户浏览器] -->|Bearer JWT| API[FastAPI /user/files]
  API --> S[FilesService]
  S --> ACL[DirectoryPermission 链]
  S --> FS[(users/id/data)]
  A[Agent Run] --> T[ToolService]
  T --> W[WorkspaceService.resolve_execution_workspace]
  W --> G[AgentFileRoot]
  W --> P[FileRoot 用户 ACL]
  T --> F[builtin files 工具]
  F --> R[(FileRoot 存储目录)]
```

## 5. 可视化现状

| 能力 | 现状 | 入口/源码 | 缺口 |
|---|---|---|---|
| 个人/共享文件视图 | 有；共享区标注“可写共享/只读共享” | `frontend-user/src/components/files/FileExplorer.vue:52-68` | 只按 WRITE 推断只读，未展示逐动作权限 |
| 共享授权管理 | 有：输入用户 ID，选择只读/可写，移除 | `frontend-user/src/components/files/ShareDialog.vue:22-23,48-81`；`api/user.ts:228-288` | 不展示授权来源/时间；不能按单文件授权；不能设有效期 |
| 配额可视化 | 有配额条 | `frontend-user/src/components/QuotaBar.vue`；`api/user.ts:214-226` | 不含 FileRoot 占用 |
| 用户自身权限页 | **无** | `frontend-user/src/router/index.ts:14-39` 仅 chat/files/memory | `/auth/me` 仅有权限代码 |
| Agent 有效权限页 | **无** | 用户端无路由；`capability/router.py:33-59` 是能力清单 | 无法在切换 Agent/工作区后查看实际可执行动作 |
| 管理端角色/权限 | 有 | `frontend/src/views/users/AdminView.vue:18,101,153-176`；`AgentEditorView.vue:904-965` | 面向管理员，不是终端用户 |
| 拒绝原因 | 仅 HTTP 403 文本 | `core/exceptions.py`；`files/service.py:303-305` | 无结构化“缺哪个动作/哪条授权” |

## 6. 授权撤销与生效时点

| 撤销对象 | 机制 | 生效时点 | 对正在运行任务 | 源码 |
|---|---|---|---|---|
| 目录共享 | `DELETE /user/directories/{id}/permissions/{grantee}` | 下一次 `_require`（每次文件 API/工具调用） | 不主动中断；下一次文件操作失败 | `files/service.py:724-744,289-305` |
| Agent↔FileRoot | `DELETE /file-roots/{root}/permissions/{agent}` | 下一次 `resolve_execution_workspace`（每次文件工具调用） | 已开始的 Run 在下一次工具调用变为“未绑定工作区” | `workspace/service.py:172-233,887-905` |
| 用户使用 Agent | `DELETE /agents/{id}/access/{user}` | 新执行创建/恢复前 `_revalidate_agent_access` | 运行中不中断；恢复时重验 | `agent/router.py:153-160`；`execution/service.py:439-455,714-738` |
| 角色权限变更 | `PATCH /roles/{id}` | 下一次请求 `load_context` | 运行中使用启动时 `actor` 快照，权限不会中途刷新 | `permission/service.py:403-424,230-247` |
| 停用用户 | `PATCH /users/{id}` | 下一次请求鉴权 | 运行中不中断（已捕获 actor） | `permission/service.py:230-233,309-357` |
| Token 吊销/登出 | **无** | — | — | `security.py:48-72`；无 jti/黑名单 |
| 工具审批 | 每次高风险调用中断，用户批准/拒绝 | 立即（该次调用） | 拒绝后模型收到拒绝结果继续 | `runtime/graph.py:748-930`；`execution/service.py:999-1090` |

## 7. 权限判定顺序（实现）

```mermaid
flowchart TD
  A[请求] --> B[require_permission 平台码]
  B --> C{is_superuser?}
  C -->|是| Z[允许]
  C -->|否| D[AccessPolicy 匹配]
  D -->|有显式结论| E[allow/deny]
  D -->|无| F[resource_type:manage]
  F --> G[owner_id == user_id]
  G --> H[resource_permissions grant]
  H --> I[目录 ACL allow-deny / FileRoot+Agent 授权]
  I --> J[默认拒绝]
```

## 8. 缺陷优先级（权限专项）

| 编号 | 缺陷 | 影响 | 优先级 | 建议 |
|---|---|---|---|---|
| P-01 | 普通 `user` 缺 `tools:execute`，真实工具链全部失败 | 普通用户 Agent 只能文本作答；与“共享 Agent 能力”目标冲突 | P1 | 将 `tools:execute` 纳入 user 角色，或改为按 Agent 快照 + 工具 scope/资源 ACL 授权；补真实 `ToolService` 多用户测试 |
| P-02 | 目录 ACL `isdisjoint` 弱化组合动作 | READ 可下载；动作位不可独立表达 | P2 | 改为 `needed.issubset(effective)`；明确 READ 是否蕴含 DOWNLOAD 并同步测试/UI |
| P-03 | 无 Agent 有效权限视图 | 用户无法判断当前 Agent 能做什么、为何被拒 | P2 | 新增 `GET /workspaces/agents/{id}/effective-permissions?root_id=`，聚合快照/工具/ACL/审批并返回来源；用户端加页 |
| P-04 | 无 token 吊销/登出 | 被盗 token 在 12h 内有效 | P1 | jti 黑名单或 token_version；登出接口 |
| P-05 | 文件级共享缺失 | 只能共享整个目录 | P2 | 复用 `DirectoryPermission` 扩展 `resource_type=file`，或在目录 ACL 上支持文件例外 |
| P-06 | Agent 写文件非原子、无版本/回收站 | 崩溃/并发可丢数据 | P2 | 临时文件+替换、文件版本表、回收站 |
| P-07 | FileRoot 文件不计配额 | Agent 可占用未计量磁盘 | P2 | 将 FileRoot 用量纳入 owner 配额或独立配额 |
| P-08 | 审计主体不统一、用户无自助审计 | Agent 文件操作不在审计日志；用户无法自查 | P2 | 工具文件操作写统一审计（actor=user+agent、run_id）；提供本人审计视图 |

## 9. 验证记录（本轮实际执行）

验证环境：`backend/.venv`，pytest 9.2.0，`tests/conftest.py:9-19` 将 DB/存储/Skill 根全部指向 `tempfile.mkdtemp()`；未读取 `.env`、未连接外部模型、未访问真实用户文件。

| 验证项 | 命令 | 结果 | 覆盖 |
|---|---|---|---|
| 认证/文件 ACL/多用户 | `cd backend && .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_auth.py tests/test_files_acl.py tests/test_multiuser_integration.py` | **15 passed in 3.23s**（分文件复跑：`test_auth.py` 4、`test_files_acl.py` 6、`test_multiuser_integration.py` 5，均通过） | 登录/bootstrap/403、目录 ACL 只读/可写/撤销、跨用户拒绝、路径穿越/符号链接、队列与 Agent 授权 |
| 工作区权限/撤销 | `cd backend && .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_workspace.py -k "file_access_intersects_user_and_agent_permissions or shared_root_and_revocation or workspace_file_tools_are_root_scoped or agent_can_modify_files_in_selected_workspace or agent_can_delete_files_in_selected_workspace or file_delete_requires_write_and_stays_in_root"` | **6 passed, 21 deselected in 1.99s** | 用户+Agent 权限交集、共享根撤销、工具根约束、Agent 写/删、删除需写权限 |
| 普通用户工具门禁（合成） | `cd backend && .venv/bin/python /tmp/check_tools_execute_gate.py`（临时脚本，未入库；temp DB/storage；ASGI 无网络；`FakeModel`） | 普通用户权限 `['approvals:read','executions:read','executions:write']`，`tools:execute=False`；提交 201；执行 `completed`；`tool_call_completed` 事件 2 条，其中失败事件错误为 **`Missing permission: tools:execute`**；`tool-calls` 记录 0 条（在 `ToolService.execute` 入口即拒绝，未落执行记录） | 复现 P-01：已授权 Agent 的只读计算工具调用被全局权限拒绝 |
| 合成数据边界 | 管理员 bootstrap、普通用户、模型 Provider（`provider_type=mock`）、Prompt、Agent 均由脚本在临时库创建；模型为确定性 `FakeModel` | 未使用真实账号/文件；未发送任何外部请求 | 符合隔离要求 |

补充说明：合成 Run 中模型在工具失败后仍输出 `done`，执行状态为 `completed`；这说明“工具失败被回填给模型”的链路正常，但最终文本是否虚构取决于模型与提示，不能据此判定任务成功。

## 10. 交接状态（给主控）

- 已完成：B01–B07、M01–M07、O01–O25 审查；四份文件已落盘；本轮实际执行 21 个隔离测试（15+6）并完成 1 次合成 Run 门禁复现，记录见 §9。
- 已确认关键结论：普通用户工具链全局权限断点（P1）；目录 ACL 组合动作弱化（P2）；无 Agent 有效权限可视化（P2）；离线认证可用但无登出/吊销/SSO 扩展（P1/P3）；沙箱隔离实现较完整但宿主 Docker/home 挂载是残余风险。
- 未完成/待主控安排：
  1. 尚未运行：`test_access_policies.py`、`test_executions.py` 的跨用户用例、`test_artifacts_generation.py` 的跨用户用例、`test_audit_http.py`、`test_sandbox_api.py`；这些项目的状态仍按“静态/部分实现”记录。
  2. 多 worker/多实例下配额锁与缓存行为验证（当前部署单 worker，未测）。
  3. 单文件 ACL、空文件创建、在线编辑、复制、回收站、版本化：当前未实现，未改源码。
  4. P-01 已复现；修复方案未实施（按要求不改源码）。
- 阻塞：无。未修改源码/配置/依赖，未读取 `.env` 或真实用户数据。
