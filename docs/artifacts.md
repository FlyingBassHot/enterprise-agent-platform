# 内置输出与 Artifact 工作台

平台级能力，不属于 Skill，不依赖 MCP。所有已发布 Agent 与新建 Agent 自动继承：
普通回复统一按 Markdown 渲染；需要独立成果时由内置 `create_artifact` 生成真实文件，
并在右侧工作台按原格式预览。

## 架构

```text
Agent Runtime
  ├─ 固定输出规范（runtime/context.py::PLATFORM_OUTPUT_RULES）
  ├─ Markdown 流式消息（SSE message_delta / message_completed）
  └─ 基线工具 create_artifact
        └─ ArtifactManager
              ├─ 按格式校验 JSON content（generators/base.py）
              ├─ 平台生成器：md / html / docx / pdf / xlsx / csv / json，文档支持内置图表 / csv / json
              ├─ LocalFileStorage（临时文件 → 原子 promote → ready）
              └─ 元数据 + artifact_created / artifact_completed / artifact_failed
前端
  ├─ MarkdownRenderer（markdown-it + DOMPurify + highlight.js + KaTeX + Mermaid）
  ├─ ArtifactCard（消息内文件卡片）
  └─ ArtifactViewer → MD / HTML / DOCX / PDF / XLSX Renderer
```

生成器只接受结构化数据，从不执行模型生成的 Python、Shell 或其他代码。

## 内置工具

`create_artifact` 位于 `app/modules/tool/builtin/create_artifact.py`，与 Skill 工具分开，
作为 L1 基线注册到 `BASELINE_TOOL_NAMES`。输入：

```json
{
  "filename": "项目分析报告.docx",
  "format": "docx",
  "content": {
    "title": "项目分析报告",
    "sections": [{"heading": "项目概况", "body": "目前共有三个项目。"}]
  }
}
```

按 `format` 使用独立 JSON Schema 校验 `content`：

| format | content |
| --- | --- |
| md | `{text}` |
| html | `{html}` |
| docx / pdf | `{title, subtitle?, author?, sections:[{heading?, body?, bullets?, table?:{headers, rows}, image?:{data(base64), mime?, caption?, width_inches?}}], footer?}` |
| xlsx | `{title?, sheets:[{name, columns?:[{header,width?}], rows:[[cell]], freeze_header?}]}` |
| csv | `{headers:[string], rows:[[string|number|boolean|null]]}` |
| json | `{value: any JSON value}` |

XLSX 单元格为字符串/数字/布尔值，或 `{value, type: text|number|boolean|formula, bold?, italic?, fill?, number_format?}`。
公式必须以 `=` 开头，并拒绝外部工作簿引用以及 `WEBSERVICE`、`HYPERLINK`、`DDE`、`EXEC` 等危险函数；
未声明 `type=formula` 的文本即使以 `=` 开头也按文本写入。

对不支持工具调用的模型，运行时接受唯一的 ```artifact JSON 代码块，校验字段与格式后再转成
`create_artifact` 调用。普通聊天文本不会被当作工具指令执行。

## 存储与状态

复用 `artifacts` 表，新增字段：`format`、`status`、`version`、`execution_id`、
`message_id`、`tool_call_id`、`checksum`、`error`、`tenant_id`、`agent_id`。
迁移：`backend/migrations/versions/a7b8c9d0e1f2_artifact_generation_metadata.py`。

- 磁盘路径由服务端 UUID 生成：`artifacts/{id}.{ext}`；用户文件名只作为展示名。
- 先生成到 `artifacts/.tmp/`，校验大小与 MIME 后原子 `promote` 到最终路径。
- 状态：`pending → generating → ready | failed`；失败会清理临时文件并保留错误元数据。
- `(execution_id, tool_call_id)` 幂等：相同调用重放返回已有 ready 文件，不重复生成。
- 用户存储配额沿用 `APP_USER_STORAGE_QUOTA_MB`；单文件上限 `APP_ARTIFACT_MAX_MB`。
- 会话结束保存 assistant 消息后，把该执行生成的 artifact 关联到 `message_id`。

## API

所有接口均需要登录，并校验会话/用户权限；不返回服务器绝对路径。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/artifacts` | 上传附件（兼容旧接口，status=ready） |
| GET | `/api/v1/artifacts/{id}/meta` | 元数据 |
| GET | `/api/v1/artifacts/{id}/preview` | 预览内容（HTML 带严格 CSP + sandbox） |
| GET | `/api/v1/artifacts/{id}/download` | 下载原文件 |
| GET | `/api/v1/artifacts/{id}` | 旧版下载路径，保留兼容 |
| GET | `/api/v1/conversations/{id}/artifacts` | 会话成果列表 |

元数据包含 `id`、`filename`、`format`、`mime_type`、`size`、`version`、`status`、
`checksum`、`conversation_id`、`execution_id`、`message_id`、`preview_url`、`download_url`。

## 流式事件

沿用执行 SSE（`/api/v1/executions/{id}/stream`，按 seq 去重/重连）：

```text
artifact_created   {id, execution_id, conversation_id, filename, format, status:"generating"}
artifact_completed {id, ..., status:"ready", size, checksum, preview_url, download_url}
artifact_failed    {id, ..., status:"failed", error}
model_output_truncated {finish_reason, max_tokens, completion_tokens, tool_names, hint}
```

`model_output_truncated` 在模型输出达到 `max_tokens`、或工具参数不是完整 JSON（通常由截断导致）时发出。
前端显示可关闭的“模型输出被截断”警告；工具错误也会提示提高 Agent 的 `max_tokens` 或缩小文件内容，
而不是只报 `'filename' is a required property`。

文件卡片只由这些后端事件或历史会话的 artifact 列表创建，不从模型回复文本里正则识别文件名。

## 前端预览

- MD：读取 UTF-8 文本，复用公共 `MarkdownRenderer`，支持源文切换。
- HTML：DOMPurify 清洗后写入 `sandbox=""` iframe，并注入 `default-src 'none'` CSP；脚本、外部资源、表单全部禁止。
- DOCX：鉴权获取 Blob，`docx-preview.renderAsync` 隔离样式渲染。
- PDF：本地 `pdfjs-dist` worker，分页、缩放、Canvas 渲染与文本选择层。
- XLSX：SheetJS 解析，只读表格 + 工作表切换 + 行窗口虚拟滚动；不执行宏、外部链接或活动内容。
- 右侧工作台支持切换/关闭/拖动宽度/全屏；切换文件不重建聊天，不中断流式回复；窄屏变为全屏抽屉。

## 离线与安全

- 前端依赖全部由 `npm install` 锁定并打包，运行时不访问 CDN；SheetJS CE 0.20.3
  以官方 tarball 锁定，**构建镜像时需要可访问 cdn.sheetjs.com**（运行时不联网）。
- 后端镜像已包含 `generators/fonts/wqy-microhei.ttc`，无需额外安装系统字体；
  `docker compose build backend frontend` 后即可离线生成/预览五种格式。
- PDF 中文字体：仓库内置 `backend/app/modules/execution/generators/fonts/wqy-microhei.ttc`
  （文泉驿微米黑，GPL + 字体嵌入例外），不依赖系统字体或网络。也可通过
  `APP_ARTIFACT_PDF_FONT_PATH` 指定其他 TrueType 字体；Noto CJK 的 CFF 轮廓无法被
  ReportLab 正确嵌入，遇到时回退 STSong-Light。
- HTML 预览隔离；下载原文件由用户主动触发。
- 生成过程不联网、不执行任意代码、不读取未授权文件；大小、时间、配额均有上限。

## 已知边界

- XLSX 为只读预览，使用 SheetJS 网格而不是 Univer；不计算完整公式、图表或宏兼容。
- DOCX 复杂分页可能与其他 Office 实现略有差异。
- 交互式 HTML（需要脚本）不在本版本预览范围内，只能下载后自行打开。
- 历史旧 artifact 记录 `format` 为空时，预览按扩展名推断。
