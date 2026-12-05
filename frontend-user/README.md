# frontend-user

普通用户工作台，独立入口、独立构建、独立部署（默认用户端口 8081，管理端 8080）。
仅调用普通用户 API，不包含 Skill / MCP / 模型 / Prompt / 系统提示词等管理入口。

## 本地开发

```bash
# 复用管理端依赖（node_modules 已被 .gitignore 忽略）
ln -s ../frontend/node_modules frontend-user/node_modules
cd frontend-user
npm run dev     # http://127.0.0.1:5174 ，/api 代理到 127.0.0.1:8000
npm run build   # vue-tsc -b && vite build
```

## 部署

```bash
docker build -f frontend-user/Dockerfile -t agent-platform-user .
docker run --rm -p 8081:80 --network <backend-network> agent-platform-user
```

构建上下文必须是仓库根，因为 `vite.config.ts` 把 `@shared` / `@` 指向
`../frontend/src`：管理端的 Markdown、代码高亮、HTML/PDF/Word/Excel 渲染器、
MessageBubble、ArtifactCard 与 `useExecutionStream` 被直接复用。

## 复用的共享模块

- `@shared/components/MessageBubble.vue`
- `@shared/components/artifacts/ArtifactCard.vue`
- `@shared/components/renderers/*`（Markdown/HTML/PDF/DOCX/XLSX）
- `@shared/composables/useExecutionStream.ts`
- `@shared/utils/format.ts`

`WorkspaceFilePreview` 依赖 `/workspaces/agents/{id}/file-roots` 管理端接口，
不在普通用户 API 白名单内，因此文件页使用结构相同的
`src/components/FilePreviewDialog.vue`，渲染入口仍复用共享 Markdown 渲染器。

## 普通用户 API 契约

所有请求以 `/api/v1` 为前缀，`Authorization: Bearer <token>`，token 存
`localStorage.access_token`；401 统一清理 token 并跳转 `/login?redirect=...`。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| POST | `/auth/login` | `{username,password}` → `{access_token,user}` |
| GET | `/auth/me` | 当前用户资料（`UserOut`，配额字段 `storage_quota_bytes`） |
| GET | `/agents/available` | 已发布且获授权的 Agent 列表 |
| GET | `/agents/{id}/metrics` | `online,running,queued,max_concurrency,max_queue_size,utilization,avg_response_time_ms,success_rate`；无数据时返回 `null` |
| GET | `/workspaces/agents/{agentId}/conversations?limit=` | 会话列表 |
| POST | `/workspaces/agents/{agentId}/conversations` | `{title}` 新建会话 |
| GET | `/workspaces/agents/{agentId}/conversations/{id}/messages` | 历史消息 |
| POST | `/executions` | `{agent_id,conversation_id,input,artifact_ids}` |
| GET | `/executions/{id}/stream?after=` | SSE，事件 `type/payload/seq` |
| POST | `/executions/{id}/cancel` | 停止生成 |
| POST | `/artifacts` | multipart `file`、可选 `conversation_id` |
| GET | `/artifacts/{id}/preview` | 预览/下载 Blob |
| GET | `/user/files?path=&owner_id=` | 目录列表 `{owner_id,path,name,entries}`；`kind` 为 `file`/`dir` |
| POST | `/user/files/upload` | multipart `file`、`path`（完整虚拟路径）、可选 `owner_id` |
| GET | `/user/files/download?path=&owner_id=` | 下载 Blob |
| PATCH | `/user/files` | `{path,new_path,owner_id?}`，重命名与移动共用 |
| DELETE | `/user/files?path=&owner_id=` | 删除 |
| GET | `/user/storage/quota` | `{used_bytes,limit_bytes,remaining_bytes,file_bytes,artifact_bytes}` |
| GET | `/user/authorized-directories` | 他人授权给当前用户的目录，含 `directory_id,path,permissions` |
| GET | `/user/directories/{id}/permissions` | 目录授权列表（仅所有者；用于授权管理展示） |
| PUT | `/user/directories/{id}/permissions` | `{grantee_id,allow,deny,inherit}`，权限码 `READ/WRITE/CREATE/DELETE/DOWNLOAD` |
| DELETE | `/user/directories/{id}/permissions/{granteeId}` | 撤销授权 |

`utilization` / `success_rate` 兼容 0–1 比例与 0–100 百分比。
个人空间的「我的目录（可授权）」来自 `/user/files?path=` 根目录下的 `kind=dir` 条目，
每个条目携带稳定 `id`，与授权接口的 `{id}` 对应。
