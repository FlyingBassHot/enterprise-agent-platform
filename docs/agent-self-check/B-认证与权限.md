# B 认证与权限分项审查（B01–B07）

审查方式：静态源码审查 + 隔离 pytest + 合成 Run；未运行攻击复现、未读取 `.env`/真实用户数据、未执行破坏性操作。当前部署为本阶段线上 API；本地模型能力待后续，不作为本报告结论依据。
证据强度：**强**＝源码调用链完整且本轮有运行证据或对应测试已执行；**中**＝源码完整但本轮无运行证据；**弱**＝仅配置/界面存在，接线未确认。本轮执行 `test_auth.py`、`test_files_acl.py`、`test_multiuser_integration.py` 共 15 passed。

| 题号 | 状态 | 源码证据（路径:行号/函数） | 实际实现与调用链 | 问题与建议 | 优先级 | 证据强度 |
|---|---|---|---|---|---|---|
| B01 | 部分实现 | `backend/app/modules/permission/router.py:34-72`（bootstrap）、`:75-111`（login）、`:114-122`（me）；`backend/app/core/security.py:48-72`（create/decode_access_token）；`backend/app/modules/permission/service.py:213-228`（authenticate/issue_token） | `POST /api/v1/auth/login` → `PermissionService.authenticate`（scrypt 校验、写 `last_login_at`）→ `issue_token`（HS256 JWT，`sub`=用户 ID）→ 后续请求 `get_current_user`（`backend/app/api/dependencies.py:22-33`）解 token 并 `load_context`（`service.py:230-247`）每次查库取角色/权限。 | 仅登录、bootstrap、me；**无退出、刷新、密码重置、会话列表/踢出**。`refresh_token_ttl_days`（`backend/app/core/config.py:25`）定义但无使用点。自实现认证协议但使用成熟原语；建议至少补 logout（jti 黑名单/版本号）、refresh 轮换、密码重置与登录审计闭环。 | P1 | 强 |
| B02 | 部分实现 | 身份全部本地：`permission/router.py:34-122`；依赖清单未见 OIDC/OAuth 客户端（`backend/pyproject.toml`）；`config.py` 无 issuer/client 配置 | 无外部身份服务调用；离线启动不依赖 IdP。企业 SSO/OIDC 无扩展点：`UserContext` 由本地 `users` 表构造，无外部 subject 映射表。 | 离线可用已满足；企业 SSO 需新增 `external_identity` 映射与 OIDC 校验适配层，不应侵入现有 RBAC。建议以插件式 `IdentityProvider` 接口扩展，默认关闭。 | P3 | 中 |
| B03 | 部分实现 | `backend/app/core/security.py:13-16`（scrypt N=2^14,r=8,p=1）、`:21-27`（hash_password）、`:48-72`（JWT）、`:74-87`（Fernet 加密模型密钥）；`config.py:198-216`（生产密钥校验）、`:220-226`（fernet_key 由 secret_key 派生） | 密码 scrypt+随机盐；token HS256、`exp` 默认 720 分钟；模型 Provider API Key 用 Fernet 加密存 `api_key_encrypted`（`backend/app/modules/model/service.py:114,197,222`）。 | 无 `jti`/吊销表，登出仅前端清 token，被盗 token 在 TTL 内仍有效；轮换 `secret_key` 会使全部 token 失效且已存模型密钥无法解密，且无重加密迁移工具。Cookie 未使用，Bearer 由前端存储（需前端 XSS 面另行评估）。建议：token 版本号/吊销、密钥版本前缀与重加密迁移、`verify_password` 支持参数升级。 | P1 | 强 |
| B04 | 已实现 | `backend/app/api/dependencies.py:35-48`（require_permission/superuser）；全路由示例 `backend/app/modules/agent/router.py:42-76`、`backend/app/modules/permission/router.py:125-185` | 路由依赖 `require_permission(code)` → `UserContext.has` 查角色聚合权限；管理员操作另有 `require_superuser`（`:45-48`）。前端隐藏按钮不构成授权。 | 后端强制已成立；`user.has` 对 `is_superuser` 的处理在 `contracts.UserContext` 内，需保持“超级用户仅显式授予”而不隐式通配。本轮 `pytest tests/test_auth.py` 实测通过（含 403、提权拒绝）；测试文件同左。 | P3 | 强（E4） |
| B05 | 部分实现 | `backend/app/modules/execution/service.py:362-386`（执行读写校验）、`:601-815`（create_execution 只用 actor）、`:1356-1380`（revalidate）；`backend/app/modules/tool/service.py:350-354`（execute 全局 `tools:execute`）；`backend/app/modules/permission/service.py:72-78`（user 角色权限集）；`backend/app/modules/files/service.py:289-305`（_require） | 执行/会话/工件/知识库/记忆均在服务层校验归属；但 Agent 工具执行链为 `graph._invoke`（`backend/app/modules/runtime/graph.py:949-960`）→ `SessionToolGateway.execute`（`execution/tool_gateway.py:38-44`）→ `ToolService.execute`，后者要求 **全局 `tools:execute`**；默认 `user` 角色仅有 `executions:read/write, approvals:read`，因此普通用户运行 Agent 时任何工具调用都会返回 `permission_denied`。另 `FilesService._require` 用 `effective.isdisjoint(needed)`，`download_path` 要求 `("READ","DOWNLOAD")` 时只要具备 READ 即通过，DOWNLOAD 位无法独立约束（`files/service.py:363`）。 | ①普通用户工具链被全局权限卡死：要么把 `tools:execute` 纳入 user 角色，要么把工具执行授权改为“绑定到 Agent 快照 + 工具自身 permission_scope/资源 ACL”，不应要求平台级工具管理权限。现有 `test_multiuser_integration.py` 用 `FakeTools` 绕过了真实 `ToolService`，未暴露此问题。②目录 ACL 的动作组合语义需改为“所需动作全部满足”，并补 READ-only 不可下载/或明确 READ 蕴含 DOWNLOAD 的契约与测试。 | P1 | 强（E4：隔离 pytest 15 通过；合成 Run 复现拒绝） |
| B06 | 部分实现 | `backend/app/modules/execution/service.py:362-386`；`backend/app/modules/execution/artifacts.py:139-160`；`backend/app/modules/workspace/service.py:235-246`；`backend/app/modules/files/service.py:289-305` | 跨用户读取路径统一走“所有者判断 → `PermissionService.require_resource_access`（ABAC → `*:manage` → owner → resource_permissions）”；文件另走目录 ACL。UUID 仅作定位，不替代授权。 | 已有跨用户拒绝测试：`backend/tests/test_executions.py:412`、`test_artifacts_generation.py:259-264,778-786`、`test_files_acl.py:240-275`、`test_workspace.py:165,714-763`。文件跨用户拒绝已由本轮 `test_files_acl.py` 实测；执行/工件跨用户拒绝仅有静态代码与既有测试文件，本轮未运行。建议补“同账户多客户端 + 共享目录撤销后正在运行任务”的联动测试。 | P3 | 中 |
| B07 | 已实现 | `backend/app/modules/files/models.py:35-52`（DirectoryPermission）；`backend/app/modules/files/service.py:262-305`（继承/deny）、`:678-744`（授予/撤销）；`backend/app/modules/files/paths.py:12-59`；`backend/app/modules/workspace/service.py:172-233,496-514` | 目录级 ACL 支持 READ/WRITE/CREATE/DELETE/DOWNLOAD、`inherit`、`deny` 覆盖 allow；所有者可授予/撤销；路径统一 `normalize_relative`+`safe_target/safe_entry` 拒绝绝对路径、`..`、越界符号链接；Agent 工作区另由 FileRoot + AgentFileRoot + 用户 ACL 三重校验。 | 已覆盖目录共享与撤销；未覆盖单文件 ACL（见 O17）、无“仅目录列表”独立权限（列表与文件读取都依赖 READ）。符号链接与挂载点有拒绝逻辑（`tool/builtin/files.py:82-88,194-209`）。建议补“共享子目录被移动到未共享父目录后”的权限保持测试（当前靠 directory_id 与 virtual_path 更新，`files/service.py:554-559`）。 | P2 | 强（E4：本轮 15 passed 含 `test_files_acl.py` 全量） |

## 调用链（权限判定）

```mermaid
flowchart LR
  A[Bearer JWT] --> B[get_current_user]
  B --> C[PermissionService.load_context]
  C --> D{资源类型}
  D -->|执行/会话/工件| E[require_resource_access]
  D -->|个人文件| F[DirectoryPermission 链]
  D -->|FileRoot 工作区| G[AgentFileRoot + 用户 ACL]
  E --> H[ABAC AccessPolicy]
  H --> I[resource_permissions]
  I --> J[owner 判定]
  G --> K[resolve_execution_workspace 失败即未绑定]
  F --> L[allow - deny]
```

## 未完成 / 待复核

- 已运行：`test_auth.py`、`test_files_acl.py`、`test_multiuser_integration.py`（15 passed）；`test_workspace.py` 目标用例（6 passed）。
- B05 的普通用户工具链已用隔离合成 Run 复现：`tool_call_completed` 返回 `Missing permission: tools:execute`；未使用真实数据、未联网。
- 未运行：执行/工件跨用户专项、审计 HTTP、沙箱 API 测试。
- SSO/OIDC、密码重置、token 吊销均未实现；属建议，不冒充现状。
