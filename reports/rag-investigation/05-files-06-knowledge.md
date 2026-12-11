# 第 5 节 文件/附件 与 第 6 节 知识库 调查报告

- 仓库：`/home/hil/Work/base_agent/enterprise-agent-platform`（分支 `hil`，HEAD `f387a33`）
- 方法：只读静态阅读后端代码、迁移、前端路由；**未启动/重启服务，未查询数据库，未运行 pytest，未运行迁移**。
- 工作区存在用户未提交改动（`backend/app/modules/model/*`、`frontend/src/api/platform.ts` 等）；本报告引用的是**当前工作区内容（含未提交改动）**。
- 状态口径：`已实现` = 代码链路完整；`部分实现` = 主链路存在但有明确缺口；`未实现` = 无代码路径；`无法确认` = 依赖运行环境/配置，静态无法证明。
- 除特别注明外，所有结论均为**静态阅读确认**，不是运行验证。

---

# 第 5 节 文件与附件

## 5.1 聊天附件与工作区上传是否同一入口；保存路径、所有者、配额、大小限制、类型检测

### 结论：不是同一入口，四条链路相互独立

| 场景 | 上传入口（路由） | 服务函数 | 落盘位置 | 所有者 |
|---|---|---|---|---|
| 聊天附件 | `POST /api/v1/artifacts`（`execution/router.py:409-416`） | `ArtifactService.save`（`execution/artifacts.py:76-144`） | `storage_dir/artifacts/{artifact_id}{ext}`（`artifacts.py:123`） | `actor.user_id`（`artifacts.py:128-140`） |
| 个人文件空间 | `POST /api/v1/user/files/upload`（`files/router.py:39-47`） | `FilesService.upload`（`files/service.py:410-509`） | `storage_dir/users/{owner}/data/{virtual_path}`（`files/service.py:87-101`） | `owner_id`，缺省本人；可代传到被授权的他人目录（`files/service.py:233-253`） |
| Agent 工作区文件根 | `POST /api/v1/agents/{agent_id}/file-roots/{root_id}/files`（`workspace/router.py:200-213`） | `WorkspaceService.upload`（`workspace/service.py:642-689`） | `FileRoot.storage_path` 下（`workspace/service.py:528-542`） | 文件根 `owner_id`；写入需 Agent 与文件根授权（`workspace/service.py:651-653`） |
| 知识库文档 | `POST /api/v1/knowledge-bases/{base_id}/documents`（`knowledge/router.py:68-83`） | `KnowledgeService.upload_document`（`knowledge/service.py:379-449`） | `storage_dir/knowledge/{document_id}/1.ext`（`knowledge/service.py:413-415`） | `actor.user_id` + `knowledge_base_id`（`knowledge/service.py:416-431`） |

补充：运行时所谓 `ArtifactWorkspace` 不是上传入口，而是**只读视图**：把会话附件与显式 `artifact_ids` 列成资源清单（`execution/environments.py:35-57,100-114`）。

### 大小限制

- 四条链路共用单文件上限 `max_upload_mb`，默认 50 MB（`core/config.py:33`）。
- 聊天附件：流式累计，超过上限报 `ValidationError`（`execution/artifacts.py:93-103`）。
- 个人文件：流式写临时文件，超过报 `PayloadTooLargeError`（`files/service.py:438-454`）。
- 工作区：把整个文件读入内存后检查（`workspace/service.py:664-677`）。
- 知识库：`upload.size` 与读完后的 `len(data)` 双重检查（`knowledge/service.py:396-407`）。

### 配额

| 链路 | 是否计入用户存储配额 | 证据 |
|---|---|---|
| 聊天附件 | 计入：`sum_artifact_size` + `storage_limit_bytes` | `execution/artifacts.py:104-112`；`execution/artifact_manager.py:45-67` |
| 个人文件 | 计入：文件大小 + Artifact 大小，共享 `user_storage_quota_mb` / 用户覆盖值 | `files/service.py:456-477,644-657`；`permission/quota.py:13-21` |
| Agent 工作区 | **不计入**，仅检查单文件上限与文件根 ACL | `workspace/service.py:642-689` 无配额分支 |
| 知识库文档 | **不计入**，仅检查单文件上限 | `knowledge/service.py:396-407`；无 quota 调用 |

### 类型检测（magic/MIME 实际情况）

- 聊天附件：**只按扩展名白名单**（`ALLOWED_EXTENSIONS`，`execution/artifacts.py:41-65`），`content_type` 由 `mimetypes.guess_type(filename)` 推断（`artifacts.py:124-126`）。**没有 magic 字节校验**。
- 个人文件 / 工作区：**完全不检测类型**，任意字节可上传（`files/service.py:410-509`；`workspace/service.py:642-689`）。
- 知识库：
  - `detect_kind` **扩展名优先，其次 MIME**（`knowledge/parsers.py:119-131`）；白名单见 `parsers.py:18-91`。
  - 仅对需要 LibreOffice 转换的旧格式做魔数/签名校验：`doc/odt/rtf/xls/ods/ppt/pptx/odp`（`parsers.py:94-105,156-175`）。
  - **PDF、DOCX、XLSX、图片没有 magic 校验**：伪造扩展名会进入对应解析器，失败后文档状态为 `failed`（异步阶段），而不是上传时拒绝。
- 路径穿越防护：
  - 知识库文件名只取 `Path(upload.filename).name`（`knowledge/service.py:391`），存储 key 由服务端生成 UUID（`:413-414`）。
  - 对象存储 `LocalFileStorage._path` 强制 key 解析后仍在根目录内（`infrastructure/storage/local.py:18-24`）。
  - 个人文件/工作区用 `normalize_relative` + `safe_target/safe_entry` 双重包含校验（`files/paths.py:12-59`；`files/service.py:424-436`；`workspace/service.py:572-585,654-662`）。
  - 上传目标是符号链接时拒绝（`files/service.py:425-426`；`workspace/service.py:659-660`）。

---

## 5.2 各文件类型的真实解析能力

统一入口：`knowledge/parsers.py:582-606 parse_document(filename, data, content_type)`；返回 `ParsedDocument(text, sections, metadata)`（`parsers.py:107-116`）。聊天附件的 `platform_read_artifact` / `platform_parse_artifact` 复用同一 `parse_document`（`tool/builtin/artifacts.py:95-111,143-243`）。

| 类型 | 状态 | 解析器 / 关键函数 | 说明 |
|---|---|---|---|
| PNG / JPG / JPEG / WebP / BMP / TIFF | 部分实现 | `_parse_image`（`parsers.py:322-398`） | 只做 **Tesseract OCR 取文本**，不是图片理解；需 `ocr_enabled`、`tesseract`、语言包；>40MP 拒绝；OCR 关闭或失败会抛 `DocumentParseError` |
| PDF（文本层） | 已实现 | `_parse_pdf`（`parsers.py:401-432`） | `pypdf` 按页抽取；加密 PDF 拒绝；页数上限 `knowledge_max_pages=500`（`core/config.py:115`） |
| PDF（扫描件 OCR） | 部分实现 | `_ocr_pdf`（`parsers.py:262-320`） | 仅当**所有页都没有文本**时才触发（`parsers.py:421-426`）；最多 `ocr_max_pages=20` 页（`config.py:91`）；需要 `pdftoppm` + `tesseract`，缺失则静默返回空（`parsers.py:267-271`）；混合扫描页不会补 OCR |
| DOCX | 已实现 | `_parse_docx`（`parsers.py:446-478`） | `python-docx`；按 Heading/Title 切 section；表格行拼成 `a | b | c` |
| XLSX / XLSM | 已实现（受限） | `_parse_xlsx`（`parsers.py:489-526`） | `openpyxl` 只读、`data_only=True`；每 sheet 一段；最多 5000 行、单单元格 2000 字符（`parsers.py:80-81`） |
| TXT | 已实现 | `_decode_text` + `_parse_plain`（`parsers.py:133-140,572-580`） | 编码回退 `utf-8-sig → utf-8 → latin-1`；latin-1 兜底可能产生乱码 |
| Markdown | 已实现 | `_parse_markdown`（`parsers.py:528-551`） | 按 `#` 标题切 section；代码块不特殊处理 |
| CSV | 已实现 | `_parse_csv`（`parsers.py:553-570`） | 行上限 5000；无类型推断 |
| HTML | 未实现 | `detect_kind`（`parsers.py:18-91,119-131`） | `.html/.htm` 与 `text/html` 均不在映射表 → `UnsupportedDocumentTypeError`（HTTP 415）。聊天附件扩展名白名单同样不含 `.html`（`artifacts.py:41-65`） |
| JSON | 未实现 | 同上 | `.json` / `application/json` 不在知识库映射；附件白名单也不含 `.json` → 无法作为聊天附件上传 |
| 代码文件（.py/.js/.ts/.java…） | 未实现 | 同上 | 知识库与聊天附件均拒绝扩展名；个人文件/工作区可存，但没有解析器，只有工作区 `platform_read_file` 可按文本读取（需 Agent 绑定工作区工具） |
| DOC / XLS / PPT / PPTX / ODT / ODS / ODP / RTF | 部分实现（依赖外部二进制） | `_parse_converted` / `_convert_with_soffice`（`parsers.py:178-260`） | 先做签名校验，再调 `soffice` 转 DOCX/XLSX/PDF；120s 超时；PPT/PPTX/ODP 转 PDF 后按页出 section |

### 运行时依赖风险（重要）

- Python 依赖已在 `backend/pyproject.toml:20-22,30` 声明：`openpyxl`、`pypdf`、`python-docx`、`pillow`。
- 但默认容器镜像 `backend/Dockerfile:1-35` **没有安装** `tesseract`、`poppler`（`pdftoppm`）或 `libreoffice`；`docker-compose.yml:3-5` 用的正是该 Dockerfile。
- 因此：PDF 文本层、DOCX、XLSX、TXT、MD、CSV 在默认镜像可用；**扫描 PDF OCR、图片 OCR、DOC/XLS/PPT/PPTX/ODT/ODS/ODP/RTF 在默认容器内不可用**（会返回“需要 LibreOffice/OCR 不可用”或空结果）。宿主机直接运行时是否安装这些二进制，静态无法确认。

---

## 5.3 图片能否直接传多模态模型；是否有视觉 Provider/OCR/图表理解/图片转 Markdown；消息构造处如何携带图片

### 结论：支持原生视觉，但仅限聊天附件中的图片，且依赖模型能力声明

- 视觉输入链路：`RuntimeService.run(artifact_ids=...)` → `_load_vision_images`（`runtime/service.py:190-294,349-369`）。
- 触发条件（全部满足）：
  1. `settings.vision_enabled=True`（默认 `True`，`core/config.py:79`）；
  2. 解析出的模型 `supports_vision=True`（`runtime/service.py:210-215`）；
  3. 存在 `artifact_image_loader`（`execution/service.py:1532` 注入）；
  4. Artifact 的 content-type 以 `image/` 开头，且格式在 `vision_formats` 内（`runtime/service.py:243-249`）；
  5. 单图 ≤ `vision_image_max_mb=8`（`config.py:81`），数量 ≤ `vision_max_images=4`（`config.py:80`）。
- 视觉消息构造：
  - `build_initial_messages` 把图片挂到**用户消息**的 `images` 字段，并在写 checkpoint 前 Fernet 加密（`runtime/context.py:343-377`；`context.py:322-338`）。
  - 调模型前 `to_chat_messages` 解密（`context.py:661-681`）。
  - `ChatMessage.to_provider()` 生成 OpenAI 多模态 content blocks：`{"type":"image_url","image_url":{"url":...}}`（`core/contracts.py:59-67`）。
  - Provider 请求体直接使用 `message.to_provider()`（`infrastructure/model_gateway/openai_compatible.py:263-265`）。
- 模型能力声明：
  - `ModelConfigResolver.supports_vision/vision_formats`（`core/contracts.py:149-154`）。
  - 模型目录对 DeepSeek V4、Qwen3.5/3.6、Qwen3-VL、Qwen2.5-VL、Qwen-VL 标 `supports_vision=True`（`model/catalog.py:39,52,71,117,128,139,162,179`）。
  - 模型配置可显式覆盖（`model/schemas.py:93-101`；`model/service.py:219-225`）。
- 没有的东西：
  - **没有独立“视觉 Provider”**：只有 OpenAI-compatible 聊天协议承载 `image_url`（`model/schemas.py:14`）。
  - **没有图表理解 / 图片转 Markdown**：图片解析器只做 OCR（`parsers.py:322-398`），没有版面/图表/表格结构还原。
  - **知识库图片不会走视觉**：知识库上传图片只 OCR 成文本（`parsers.py:322-398`）；视觉只对 execution 的 `artifact_ids` 生效（`runtime/service.py:362-369`）。
  - OCR 是图片的“非视觉兜底”，但代码明确注释模型只收到抽取文本、不收到图片字节（`parsers.py:323-330`）。

---

## 5.4 图片传输形式；支持哪些协议与能力检测字段

- 传输形式：**base64 data URI**。
  - `execution/service.py:581-583`：`base64.b64encode(data)` → `data:{content_type};base64,...`，塞入 `ChatImage.url`。
  - `ChatImage` 字段：`url/mime_type/artifact_id/filename/size/encrypted`（`core/contracts.py:31-46`）。
- 持久化形式：
  - 原始字节在 Artifact 存储（`artifacts/{id}{ext}`，`execution/artifacts.py:123-141`）；
  - checkpoint 中只保存加密后的 data URI（`runtime/context.py:322-338,371-375`）；
  - 事件流只发元数据，不发图片（`runtime/service.py:274-293`）。
- 支持的协议：
  - 模型 Provider 类型仅 `mock`、`openai_compatible`、`local`（`model/schemas.py:14`）。
  - 视觉载荷按 OpenAI `image_url` 内容块发送（`core/contracts.py:66`）；没有 Anthropic/Gemini 原生图片块协议。
- 能力检测字段：
  - `supports_vision: bool`（默认 False）、`vision_formats: list[str]`（默认 `["png","jpeg","webp","gif"]`，`model/schemas.py:93-101`）。
  - 运行时读取 `capabilities.supports_vision/vision_formats`（`model/service.py:219-225`）。
  - 格式归一化把 `jpg→jpeg`，Schema 只允许 `png/jpeg/webp/gif`（`model/schemas.py:122-130`）。
  - **注意**：聊天附件白名单允许 `bmp/tif/tiff`（`execution/artifacts.py:54-57`），但视觉格式集合不含它们，会被记为 `unsupported_format` 跳过（`runtime/service.py:243-249`）；这些格式仍可走 OCR。

---

## 5.5 是否有统一解析器接口；解析结果字段；原始图片是否保留

- **有统一接口**：`parse_document(filename, data, content_type) -> ParsedDocument`（`parsers.py:582-606`）。
- 数据结构（`parsers.py:107-116`）：
  - `ParsedSection(text, metadata)`
  - `ParsedDocument(text, sections, metadata)`
- 是否包含：
  - 原文件 ID：**不包含**。解析器不接触数据库；调用方（知识库/附件工具）另行携带 `document_id` / `artifact_id`。
  - 页码/来源：包含在 `section.metadata`：
    - PDF：`{"page": n}`（`parsers.py:412-417`）
    - DOCX：`{"section": 标题}`（`parsers.py:435-444`）
    - XLSX：`{"sheet": 名称}`（`parsers.py:512-518`）
    - PPT：`{"slide": n}`（`parsers.py:239-246`）
    - 图片：`{"image": true, "ocr": true, "width":…, "height":…}`（`parsers.py:385-398`）
  - 解析版本：**没有**独立 parser version 字段；仅有 `metadata["parser"]`（如 `pdf/docx/xlsx/md`）与 `converted_to`（`parsers.py:228-260`）。
  - 错误状态：**不在解析结果中**；解析抛 `DocumentParseError/UnsupportedDocumentTypeError`（`knowledge/exceptions.py:6-26`）；知识库把错误写入 `documents.status/error`（`knowledge/service.py:600-611`）。
  - 原文件 ID/页码/来源在**检索引用**中：`RetrievalChunk` 只带 `chunk_id/document_id/document_title/knowledge_base_id/metadata`（`core/contracts.py:433-440`）；`metadata` 里含 chunk 的 `page/section/sheet` 等，但运行时引用 payload 没有把 page/section 提升为引用字段（`runtime/service.py:547-557`）。
- 原始文件保留：
  - 知识库：`documents.storage_key` + `document_versions.storage_key` 保留原文件（`knowledge/models.py:56,74`；`knowledge/service.py:413-440`）。
  - 聊天附件：`artifacts.storage_key` 保留原文件（`execution/models.py:75`；`execution/artifacts.py:123-141`）。
  - 个人文件/工作区：原始文件直接落盘（`files/service.py:479`；`workspace/service.py:680`）。
- 附件工具额外提供 `sha256`、`parser`、定位片段与续读偏移（`tool/builtin/artifacts.py:164-243`），但这是工具返回值，不是统一解析结果结构。

---

## 5.6 图片与普通文档本轮能否参与推理；解析/切片/索引同步还是异步；索引未完成时如何回答

### 本轮参与能力

- **图片**：
  - 模型声明视觉能力时，以 data URI 直接附加到本轮用户消息（`runtime/service.py:362-369`；`runtime/context.py:370-376`）；不满足条件时记录 `vision_input_skipped`（`runtime/service.py:204-221`）。
  - 模型不支持视觉时，仍可经 `platform_read_artifact` 调 `_parse_image` 做 OCR 取文本；但依赖 tesseract 且 `ocr_enabled=True`（`parsers.py:322-398`；`tool/builtin/artifacts.py:95-111`）。
- **普通文档**：能“被发现”，但不保证“被读入”：
  - 运行时会话附件/显式附件被列进 system prompt 的资源清单，提示模型用 `platform_read_artifact` 读取（`runtime/context.py:247-274`；`execution/environments.py:40-57`）。
  - 用户消息只附加 `[附件] filename artifact_id=...` 标记（`execution/service.py:750-751`；`runtime/context.py:587-594`）。
  - `platform_read_artifact` 属于 L1 基线工具（`tool/builtin/__init__.py:62-74`），会调用 `parse_document` 取正文（`tool/builtin/artifacts.py:78-123`）。
  - `platform_parse_artifact` **不在基线**，需要 Agent 绑定或工具发现（`tool/builtin/__init__.py:36-74`；README 也标注为可选）。
  - 结论：文档内容是否进入本轮上下文，取决于模型是否实际调用读取工具；附件不会自动全文注入。

### 同步 / 异步

- 聊天附件解析：**同步按需**，在工具调用线程中执行（`asyncio.to_thread(parse_document, ...)`，`tool/builtin/artifacts.py:98-100,156`）。
- 知识库入库：**异步**。
  - 上传接口只做 `storage.put` + DB 写入 `pending`，然后 `asyncio.create_task` 后台处理（`knowledge/service.py:413-448,525-528,825-827`）。
  - 后台任务内解析、切片、Embedding、写 chunk/向量（`knowledge/service.py:545-611`）。
  - 上传响应返回 `DocumentOut(status="pending")`（`knowledge/service.py:449`）。
- 重新处理：同样异步（`knowledge/service.py:483-516`）。

### 索引未完成时如何回答

- 检索只取 `document.status == "ready"` 的文档（`knowledge/service.py:720-725`；`knowledge/repository.py:149-161`）。
- 未完成/失败文档被**静默排除**：`search()` 不返回“正在索引”的提示，只返回空结果或其它 ready 文档（`knowledge/service.py:717-727`）。
- 运行时若检索为空：不注入 knowledge block，事件 `knowledge_retrieved` 的 `count=0`（`runtime/service.py:519-563`；`runtime/context.py:202-224`）。
- UI 可通过文档列表轮询看到 `pending/processing/ready/failed`（`frontend/src/views/knowledge/KnowledgeView.vue:166-215,545-584`），但聊天回答本身不会说明“索引未完成”。

---

## 5.7 自动入库/手动入库/仅本轮使用；普通聊天文本与上传文档是否区别处理

- **没有自动入库**：聊天附件只写 `artifacts` 表，不会进入 `documents/document_chunks`；知识库入库必须显式调用 `POST /knowledge-bases/{id}/documents`（`knowledge/router.py:68-83`；`knowledge/service.py:379-449`）。聊天界面也没有“加入知识库”入口（`frontend-user` 无知识库路由，`frontend-user/src/router/index.ts:4-40`）。
- **手动入库**：管理员/开发者通过在知识库页面选择文件上传（`frontend/src/views/knowledge/KnowledgeView.vue:508-519`），或直接调用 API。
- **仅本轮使用**：聊天附件的作用域是“本 execution 的会话附件 + 显式 `artifact_ids`”（`execution/environments.py:8-10,100-114`）；跨会话不自动复用，除非再次上传/附加。
- **普通聊天文本与上传文档区别处理**：
  - 普通文本：直接作为用户消息 `user_text`（`execution/service.py:750-751`）。
  - 上传文档：只在用户消息里加 `[附件] ... artifact_id=...` 标记，并在 system prompt 中列资源清单；正文要模型调用 `platform_read_artifact` 才读取（`runtime/context.py:247-274,587-594`）。
  - 知识库文档：检索结果被当作不可信资料注入 system prompt 的 `## Retrieved Knowledge` 区块，带 `[K#]` 标签（`runtime/context.py:202-224`）。
- 终端用户侧：`frontend-user` 只有对话/文件/长期记忆三个页面（`frontend-user/src/router/index.ts:16-35`）；`user` 角色权限集也不含 `knowledge:read/write`（`permission/service.py:72-78`）。因此“普通用户自己选择知识库/文件范围”**未实现**。

---

## 5.8 哈希去重、解析重试、恶意文件检查、路径穿越、解析结果修正、删除联动

| 能力 | 状态 | 证据与说明 |
|---|---|---|
| 哈希去重 | 未实现 | `DocumentVersion.checksum`（`knowledge/models.py:76`）与 `Artifact.checksum`（`execution/models.py:85`）只记录 SHA-256（`knowledge/service.py:438`；`execution/artifacts.py:139`），**没有按 checksum 查询/复用/拒绝重复**。重复上传同一文件会新建 Document/Artifact 行。 |
| 解析重试 | 部分实现（仅手动） | `POST /documents/{id}/reprocess`（`knowledge/router.py:145-151`）→ `reprocess_document`（`knowledge/service.py:483-516`）。失败只写 `status=failed/error`（`knowledge/service.py:600-611`），**没有自动重试/退避/死信**。进程重启后处于 `processing` 的文档**没有恢复任务**；启动恢复只处理执行记录（`main.py:37-69`）。 |
| 恶意文件检查 | 未实现（无杀毒） | 全仓无 ClamAV/病毒扫描调用。仅有：知识库旧 Office/RTF 签名校验（`parsers.py:94-105,169-175`）、LibreOffice 子进程 120s 超时（`parsers.py:178-226`）、图片 OCR 40MP 上限（`parsers.py:353-357`）。PDF/DOCX/XLSX/图片无 magic 检查，Zip 炸弹无专门防护。 |
| 路径穿越防护 | 已实现 | 个人文件/工作区：`normalize_relative` 拒绝绝对路径、`..`、NUL、超长（`files/paths.py:12-30`）；`safe_target/safe_entry` 解析后必须仍在根内（`paths.py:33-59`）；存储 key 再次包含校验（`infrastructure/storage/local.py:18-24`）。知识库文件名 `Path(...).name` + 服务端 UUID key（`knowledge/service.py:391,413-415`）。符号链接上传目标拒绝（`files/service.py:425-426`；`workspace/service.py:659-660`）。 |
| 解析结果修正 | 未实现 | 没有编辑 `document_chunks.content/metadata` 的 API；路由只有列表/删除/重处理/检索（`knowledge/router.py:118-151`）。只能重处理或删除重传。 |
| 删除联动 | 部分实现 | 文档删除：删 chunks + embeddings + versions + document + 存储对象（`knowledge/service.py:469-481`；`repository.py:114-122`）。知识库删除：遍历所有文档做同样清理再删 base（`knowledge/service.py:353-369`）。外键 CASCADE：`documents→knowledge_bases`、`chunks→documents`、`versions→documents`、`embedding→chunks`（`knowledge/models.py:45-46,70-71,93-94,110-112`）。存储删除是**提交后 best-effort**，失败只记日志（`knowledge/service.py:371-375,368-369,480-481`）。聊天附件**没有删除接口**（`execution/router.py` 无 DELETE artifacts），个人文件删除不涉及索引。 |

---

# 第 6 节 知识库

## 6.1 知识库数据模型；一个用户能创建几个；注册时是否自动创建

- 模型：`KnowledgeBase`（`knowledge/models.py:20-35`），表 `knowledge_bases`。
  - 字段：`name(120, unique) / description / owner_id / tenant_id / department_id / access_scope / status / embedding_model / index_version / chunk_size / chunk_overlap`。
- 一个用户能创建几个：**代码中没有数量限制**。
  - `create_base` 只检查名称全局唯一（`knowledge/service.py:283-284`）与 department 参数（`:285-287`），没有 count/配额/订阅限制。
  - 上传频率限流存在：`POST /knowledge-bases/*/documents` 受 `rate_limit_upload_per_minute=20` 限制（`core/rate_limit.py:85-89`；`core/config.py:145`），但创建知识库本身不在限流分支。
- 注册时自动创建：**没有**。
  - `create_user` 只创建 `users` + 角色关联（`permission/service.py:280-307`），没有 KnowledgeBase 调用。
  - 演示 seed 会为管理员创建一个 `audit-rules` 公共知识库（`domain_plugins/audit/seed.py:171-206`），但这是 demo 数据，不是“每个用户注册自动创建”。
- 权限现实：`user` 角色没有 `knowledge:read/write`（`permission/service.py:72-78`），因此普通终端用户即使调用 API 也会被 `require_permission` 拒绝（`knowledge/router.py:25,34`）。

---

## 6.2 知识库/文档/切片/文件/权限表字段、索引、外键、唯一约束、ORM

### 知识库相关 5 张表

| 表 | 关键字段 | 索引 / 唯一约束 / 外键 | ORM 位置 |
|---|---|---|---|
| `knowledge_bases` | `name, description, owner_id, tenant_id, department_id, access_scope, status, embedding_model, index_version, chunk_size, chunk_overlap` | `name` 唯一；`owner_id/tenant_id/department_id` 普通索引 | `knowledge/models.py:20-35`；迁移 `cfa7c53d3554:24-44` |
| `documents` | `knowledge_base_id, owner_id, department_id, tenant_id, filename, content_type, size, storage_key, status, version, error, metadata(JSON), access_scope` | FK `knowledge_base_id → knowledge_bases.id ON DELETE CASCADE`；`(knowledge_base_id,status)`、`(owner_id,access_scope)` 复合索引；`knowledge_base_id/owner_id/tenant_id/department_id` 单列索引 | `knowledge/models.py:38-61`；迁移 `cfa7c53d3554:85-111` |
| `document_versions` | `document_id, version, storage_key, size, checksum, created_by, created_at` | FK `document_id → documents.id CASCADE`；`(document_id,version)` 唯一索引 | `knowledge/models.py:64-80`；迁移 `cfa7c53d3554:159-173` |
| `document_chunks` | `document_id, knowledge_base_id, version, chunk_index, content, char_count, metadata(JSON), created_at` | FK `document_id → documents.id CASCADE`；`UNIQUE(document_id,version,chunk_index)`；`(document_id,version)`、`(knowledge_base_id,document_id)` 索引；`knowledge_base_id` 单列索引（**无 FK**） | `knowledge/models.py:83-104`；迁移 `cfa7c53d3554:140-157`；唯一约束 `5c27a2d57d53:28-29` |
| `embedding_records` | `chunk_id, model, dim, index_version, vector(JSON), created_at` | FK `chunk_id → document_chunks.id CASCADE`；`chunk_id` 唯一索引 | `knowledge/models.py:107-122`；迁移 `cfa7c53d3554:175-189`；`index_version` 迁移 `f7c1a2b3d4e5` |

### 文件表与权限表

- 文件表：
  - `artifacts`（聊天附件/生成物）：`owner_id, filename, content_type, size, storage_key, conversation_id, format, status, version, execution_id, message_id, checksum, ...`（`execution/models.py:68-91`）。与知识库**没有 FK 关联**。
  - `file_metadata`（个人文件空间）：`owner_id, parent_id, name, virtual_path, kind, size`；`UNIQUE(owner_id, virtual_path)`；`parent_id` 自 FK CASCADE（`files/models.py:14-37`）。
  - `file_roots`（Agent 工作区）：`name, description, owner_id, storage_path`（`workspace/models.py:9-24`）；`agent_file_roots` 授权表（`workspace/models.py:27-39`）。
  - 知识库文档本身不存二进制，只存 `storage_key` 指向对象存储（`knowledge/models.py:56`）；没有指向 Artifact/FileMetadata 的外键。
- 权限表：
  - `resource_permissions`：`resource_type, resource_id, subject_type(user|role), subject_id, actions[]`；`UNIQUE(resource_type,resource_id,subject_type,subject_id)`（`permission/models.py:82-99`）。
  - `access_policies`：`effect, resource_type, action, subject_roles[], subject_departments[], tenant_ids[], resource_ids[], priority, enabled`（`permission/models.py:102-121`）。
  - `users.department_id / tenant_id`（`permission/models.py:35-37`）是 `public/department/private` 判定的数据来源。
  - 知识库 ACL 走通用 `PermissionService.can_access_resource`，resource_type 为 `knowledge_base` / `document`（`knowledge/service.py:135-140,169-174`）；没有专用知识库权限表。

---

## 6.3 知识库与 Agent 绑定方式；不绑定能否检索；是否自动选择个人知识库

- 绑定方式：Agent 配置 JSON 字段 `knowledge_base_ids: list[str]`（`agent/schemas.py:58-66`）。
  - 发布快照时写入 `AgentSnapshot.knowledge_base_ids`，并令 `retrieval_enabled = retrieval.enabled && knowledge_base_ids`（`agent/service.py:179-181`）。
  - 发布/校验时 `validate_bindings` 检查存在、启用、可读（`agent/service.py:607-615`；`knowledge/service.py:789-822`）。
  - 存储在 `agents.draft_config` / `agent_versions.config` / `snapshot` 的 JSON 中（`agent/models.py:24,57-67`），**没有 `agent_knowledge_bindings` 关联表**。
- 不绑定能否检索：**不能**。
  - 运行时条件：`snapshot.retrieval_enabled and snapshot.knowledge_base_ids and user_text.strip()`（`runtime/service.py:409-420`）。
  - 没绑定但 `retrieval.enabled=True` 时只产生 warning：“Retrieval is enabled but no knowledge base is bound; retrieval will be skipped”（`agent/service.py:616-619`）。
- 是否自动选择个人知识库：**没有**。
  - 没有“个人知识库”字段或自动创建逻辑；检索只使用 Agent 快照里的显式 ID（`runtime/service.py:415-417`）。
  - 终端用户也不能在单次执行中选择知识库：`ExecutionCreate` 没有 knowledge 字段（`execution/schemas.py:104` 附近仅 `artifact_ids`），`frontend-user` 无知识库 UI。
- 工作流节点也可以配置 `knowledge_base_ids`（`workflow/engine.py:630-634,1048-1060`），同样不自动选库。

---

## 6.4 文档入库完整调用链（解析→切片→Embedding→向量写入）

```mermaid
flowchart TD
  A["POST /knowledge-bases/{id}/documents"] --> B["KnowledgeService.upload_document"]
  B --> C["detect_kind：扩展名优先，其次 MIME"]
  C --> D["storage.put：knowledge/{document_id}/1.ext"]
  D --> E[("documents + document_versions<br/>status=pending")]
  E --> F["_schedule_processing<br/>asyncio.create_task"]
  F --> G["_run_processing → process_document<br/>按 document_id 加锁 + 版本校验"]
  G --> H["parse_document（线程池）<br/>knowledge/parsers.py"]
  H --> I["chunk_sections<br/>knowledge/chunking.py"]
  I --> J["embeddings.embed<br/>Hash 或 OpenAI-compatible"]
  J --> K[("document_chunks + embedding_records<br/>vector 存 JSON 列")]
  K --> L["documents.status=ready / failed + error + metadata"]
  L --> M["search：权限过滤 + list_retrieval_rows"]
  M --> N["LocalVectorStore：余弦 + 关键词<br/>可选 HeuristicReranker + 相邻合并"]
  N --> O["Runtime 注入 ## Retrieved Knowledge<br/>[K#] 与 knowledge_citations"]
```

各环节负责模块：

| 环节 | 模块/函数 | 证据 |
|---|---|---|
| 接收与存储 | `KnowledgeService.upload_document` + `LocalFileStorage.put` | `knowledge/service.py:379-448`；`infrastructure/storage/local.py:26-30` |
| 解析 | `knowledge/parsers.py:parse_document` | `knowledge/service.py:552-554`；`parsers.py:582-606` |
| 切片 | `knowledge/chunking.py:chunk_sections/chunk_text` | `knowledge/service.py:555-560`；`chunking.py:80-151` |
| Embedding | `knowledge/embeddings.py`（`HashEmbeddingProvider` / `OpenAICompatibleEmbeddingProvider`） | `knowledge/service.py:563-565`；`embeddings.py:32-138` |
| 向量写入 | 写 `DocumentChunk` + `EmbeddingRecord(vector JSON)`，同一事务 commit | `knowledge/service.py:566-598`；`knowledge/models.py:107-122` |
| 检索 | `KnowledgeRepository.list_retrieval_rows` + `LocalVectorStore.search` | `knowledge/repository.py:139-165`；`vector_store.py:106-173` |
| 上下文注入 | `_knowledge_block` / `ContextItem(source="knowledge")` / citations | `runtime/context.py:202-224,466-486`；`runtime/service.py:547-563` |

**重要架构事实**：没有独立向量数据库/索引；向量以 Python list 存 `embedding_records.vector`（JSON 列），检索时把候选全部读入内存暴力打分（`vector_store.py:106-107`）。所谓“向量索引”就是 DB 行。

---

## 6.5 切片策略、长度、重叠、表格/代码处理、层级与来源引用

- 默认参数：
  - 全局默认 `rag_chunk_size=900`、`rag_chunk_overlap=120`（`core/config.py:100-101`）。
  - 知识库级可覆盖，默认同样 900/120（`knowledge/models.py:34-35`；`schemas.py:20-21` 允许 100–8000 / 0–4000）。
  - 总切片上限 `knowledge_max_chunks=5000`，达到后标记 `truncated`（`core/config.py:116`；`knowledge/service.py:594-595`）。
- 切片算法：**按字符数**，不是 token、不是语义切分。
  - `chunk_text` 从 `start` 取 `chunk_size`，优先在段落/换行/句号处切（`_preferred_cut`，`chunking.py:70-77`）；
  - 表格行保护：切点落在 `|`/Tab 行内时向后扩到表格块结束（`_avoid_table_split`，`chunking.py:35-67`）；
  - 重叠：`next_start = end - overlap`，且保证前进（`chunking.py:121-124`）。
- 每个 section 独立切片，保留 section 元数据，并生成全局 `chunk_index`（`chunk_sections`，`chunking.py:128-151`）。
- 表格处理：
  - XLSX 每个 sheet 一段，行内单元格用 `" | "` 拼接（`parsers.py:489-526`）；
  - DOCX 表格行用 `" | "` 追加（`parsers.py:461-471`）；
  - Markdown 表格不特殊解析，只作为普通文本；切片阶段尽量避免拆行（`chunking.py:30-67`）。
- 代码处理：**没有语法感知切片**。Markdown 代码块按普通字符/换行切；`_preferred_cut` 会尽量在换行处切，但可能拆开代码块。
- 层级：
  - DOCX/Markdown 按标题形成 section，chunk metadata 里带 `section_title`（`chunking.py:18-27`）；
  - PDF/XLSX/PPT 的 page/sheet/slide 作为 section metadata；
  - 没有父子 chunk、摘要层级或文档树结构。
- 来源引用：
  - 注入格式 `[K1] 文件名 (chunk=..., document=..., score=...)`（`runtime/context.py:202-224`）；
  - 引用对象字段：`label, chunk_id, document_id, document_title, knowledge_base_id, score, content[:1200]`（`runtime/service.py:547-557`）；
  - **引用不包含页码/工作表/章节字段**；这些只在 `RetrievalChunk.metadata` 中存在（`vector_store.py:156-168`），未提升到 citation。
  - 相邻 chunk 合并后保留首个 chunk 的 id/score，其余 id 记录在 `metadata.merged_chunk_ids`（`vector_store.py:175-250`）。

---

## 6.6 更新/重新索引/删除/失败恢复/重复上传；SQL 与向量索引一致性

| 操作 | 实际行为 | 证据 |
|---|---|---|
| 更新知识库 | `PATCH /knowledge-bases/{id}` 只改名称/描述/scope/status/embedding_model/chunk_size/chunk_overlap；**不会重切已有文档** | `knowledge/router.py:49-56`；`knowledge/service.py:327-351` |
| 重新索引 | 只有文档级 `POST /documents/{id}/reprocess`：读旧文件 → 新版本号 → 新 storage_key → 删除旧 chunks → `pending` → 异步重解析/重嵌入 | `knowledge/router.py:145-151`；`knowledge/service.py:483-516` |
| 删除文档 | 删除 chunks/embeddings/versions/document，再尽量删存储对象 | `knowledge/service.py:469-481`；`repository.py:114-122` |
| 删除知识库 | 遍历文档做同样清理，再删 base，再删存储 | `knowledge/service.py:353-369` |
| 失败恢复 | 失败写 `status=failed` + `error[:2000]`；**无自动重试**；重启后 `processing` 文档无恢复任务 | `knowledge/service.py:600-611`；`main.py:37-69` 只恢复 execution |
| 重复上传 | **不去重**：同文件名再次上传会新建一个 `Document`（version=1），不是新版本；没有 `(knowledge_base_id, filename)` 唯一约束 | `knowledge/service.py:412-441`；`knowledge/models.py:38-61` |
| SQL 与向量一致性 | chunk 与 embedding 在**同一事务**写入并 commit；删除也在同一事务删 embedding 再删 chunk；检索只取 `chunk.version == document.version` 且 `document.status=ready` | `knowledge/service.py:566-598`；`repository.py:114-122,149-161` |

### 一致性缺口与风险

1. **重新处理先删 chunk 再解析**：`reprocess_document` 在调度前执行 `delete_chunks`（`knowledge/service.py:494`），该删除随 commit 落库；若后续解析/嵌入失败，文档会变成 `failed` 且**没有旧切片可回退**。
2. **存储与 DB 不是分布式事务**：先 `storage.put`，DB 失败才删文件（`knowledge/service.py:415-447`）；删除时 DB 先 commit，存储删除失败只记日志（`:368-369,480-481`），可能留下孤儿文件。
3. **索引版本/模型不一致**：
   - base 的 `embedding_model/index_version` 与当前 provider 不一致时，`search` 抛 `ValidationError` 要求重索引（`knowledge/service.py:635-694`）。
   - `index_version` 不一致的 embedding 行会被过滤并记 warning（`:730-751`）。
4. **修改 chunk_size/chunk_overlap 不会自动重建索引**；需要逐文档 reprocess。
5. **前端文案与后端行为不符**：知识库页面写“重新上传同一文档会生成新版本并重建切片”（`frontend/src/views/knowledge/KnowledgeView.vue:420-421`）；实际重复上传新建 Document，只有“重处理”才生成新版本。
6. 没有独立向量索引需要同步；向量就是 DB 行，因此不存在“SQL 与外部向量库双写”问题。

---

## 6.7 普通用户知识库管理界面与管理员端展示；实际页面与接口

### 普通用户端（frontend-user）

- **没有知识库页面**。路由只有 `/chat`、`/files`、`/memory`（`frontend-user/src/router/index.ts:4-40`）。
- **没有知识库 API 调用**：`rg knowledge frontend-user/src` 无结果；聊天上传统一走 `artifactsApi`（`frontend-user/src/views/ChatView.vue:1428-1441`）。
- 权限上也不支持：`user` 角色没有 `knowledge:read/write`（`permission/service.py:72-78`）。

结论：**普通用户知识库管理界面未实现**（不是占位，是完全没有路由/组件/API）。

### 管理员/开发者端（frontend 平台控制台）

- 页面：`frontend/src/views/knowledge/KnowledgeView.vue`，路由 `/knowledge`，meta 权限 `knowledge:read`（`frontend/src/router/index.ts:66-70`），侧边栏入口（`layouts/MainLayout.vue:52`）。
- 实际能力：
  - 知识库列表/新建/编辑/删除（`KnowledgeView.vue:448-481,664-697`）；
  - 访问范围选择 `public/department/private`（`:52-56`）；
  - 文档上传（`:508-519`），状态/版本/切片数/大小/更新时间表格（`:536-588`）；
  - 文档重处理/删除（`:564-584`）；
  - 检索测试（Top K + `metadata_filter` + 结果卡片）（`:591-656`）；
  - 轮询处理中状态（`:166-215`）。
- 实际接口（`frontend/src/api/platform.ts:399-435`）：
  - `GET/POST /knowledge-bases`
  - `GET/PATCH/DELETE /knowledge-bases/{id}`
  - `GET/POST /knowledge-bases/{id}/documents`
  - `POST /knowledge-bases/{id}/search`
  - `GET /documents/{id}`、`DELETE /documents/{id}`、`POST /documents/{id}/reprocess`
  - `GET /documents/{id}/chunks`（前端 API 已定义，但 KnowledgeView 未使用）
- Agent 编辑器绑定知识库：`frontend/src/views/agent/AgentEditorView.vue:188-208,633-656`，调用 `knowledgeApi.listBases()`。
- 管理员用户页只有权限分组标签 `knowledge: '知识库'`（`frontend/src/views/users/AdminView.vue:82`），**没有知识库内容展示/管理**。
- 上传前端限制比后端窄：页面只允许 `xlsx/xls/csv/pdf/docx/txt/md`（`KnowledgeView.vue:58-59,223-224`），后端支持更多类型（`parsers.py:18-91`）。

---

## 6.8 public/department/private 权限模型是否真实存在；能否不破坏数据地限制为 private

### 模型真实存在：是

- 枚举（Pydantic Literal）：`AccessScope = Literal["public","department","private"]`（`knowledge/schemas.py:8`）。
- 服务层集合：`_ACCESS_SCOPES = {"public","department","private"}`（`knowledge/service.py:57`）。
- 数据字段：
  - `knowledge_bases.access_scope`，默认 `private`（`knowledge/models.py:30`）；
  - `documents.access_scope`，默认 `private`（`knowledge/models.py:61`）；
  - 迁移中只是 `String(16)`，**没有数据库 ENUM/CHECK 约束**（`cfa7c53d3554:30,98`）。
- 读取过滤逻辑（真实执行）：
  - 知识库：superuser → 同 tenant → owner → `public` → `department` 且 department 匹配 → 显式资源授权（`knowledge/service.py:120-140`）。
  - 文档：superuser → （可选）base 可读 → owner → `public` → `department` 匹配 → 显式授权（`knowledge/service.py:147-174`）。
  - 检索时先过滤 base，再逐文档过滤，且只取 `ready`（`knowledge/service.py:710-727`）。
  - 写权限：仅 base owner / superuser；文档写：文档 owner 或 base owner / superuser（`knowledge/service.py:142-145,176-181`）。
- `public` 是**同 tenant 内公开**，不是跨租户：`base.tenant_id != user.tenant_id` 直接拒绝（`knowledge/service.py:123-124`）。
- `department` 依赖 `users.department_id` 与资源 `department_id` 相等（`knowledge/service.py:129-134,163-168`）。

### 能否不破坏数据地限制为 private：可以，但有前提

- 可以：
  - API `PATCH /knowledge-bases/{id}` 接受 `access_scope`（`knowledge/schemas.py:34-42`；`knowledge/service.py:336-338`），把 base 改成 `private` 即可；不需要改表结构/迁移。
  - 文档也可单独 `access_scope` 改；上传时默认继承 base（`knowledge/service.py:408`），也允许表单覆盖（`knowledge/router.py:73-83`）。
  - 现有 `public/department` 行不会丢失；只是读取判定变严。
- 必须同时做：
  1. 逐个把 **documents** 也改为 `private`，因为文档级 `public` 仍会被 `_document_readable` 放行（`knowledge/service.py:161-162`）。
  2. 检查显式授权/策略：`resource_permissions` 与 `access_policies` 仍可放行（`knowledge/service.py:135-140,169-174`；`permission/service.py:466-502`）。
  3. 接受 superuser 永远可读（`knowledge/service.py:121-122,155-156`）。
- 设计缺口/风险（现状）：
  - `GET /documents/{id}` 走 `_require_document_read`，内部 `check_base=False`（`knowledge/service.py:199-210`）。因此**一个 `public` 文档即使属于 `private` 知识库，只要知道 document_id，就可能被同 tenant 其他用户直接读取**；列表接口不会泄露，但直读会。
  - 知识库 `name` 是**全局唯一**（`knowledge/models.py:23`），多用户/多租户下命名冲突，不适合“每人一个私有库”的默认体验。
  - 没有“强制私有”开关；想禁止 `public/department` 只能改数据或改代码。
  - `department_id` 可在 private base 上仍被写入（`create_base` 用 `payload.department_id or actor.department_id`，`knowledge/service.py:305`），不影响 private 判定，但会造成数据语义混乱。

---

# 证据索引

| 问题 | 文件:行 | 符号 |
|---|---|---|
| 5.1 | `backend/app/modules/execution/router.py:409-416` | `upload_artifact` / `POST /artifacts` |
| 5.1 | `backend/app/modules/execution/artifacts.py:41-65,76-144` | `ALLOWED_EXTENSIONS` / `ArtifactService.save` |
| 5.1 | `backend/app/modules/files/router.py:39-47` | `upload_file` / `POST /user/files/upload` |
| 5.1 | `backend/app/modules/files/service.py:233-253,410-509` | `FilesService._resolve_owner/upload` |
| 5.1 | `backend/app/modules/workspace/router.py:200-213` | `upload_workspace_file` |
| 5.1 | `backend/app/modules/workspace/service.py:642-689` | `WorkspaceService.upload` |
| 5.1 | `backend/app/modules/knowledge/router.py:68-83` | `upload_document` |
| 5.1 | `backend/app/modules/knowledge/service.py:379-449` | `KnowledgeService.upload_document` |
| 5.1 | `backend/app/modules/files/paths.py:12-59` | `normalize_relative/safe_target/safe_entry` |
| 5.2 | `backend/app/modules/knowledge/parsers.py:119-131` | `detect_kind` |
| 5.2 | `backend/app/modules/knowledge/parsers.py:262-320,322-398` | `_ocr_pdf` / `_parse_image` |
| 5.2 | `backend/app/modules/knowledge/parsers.py:401-432` | `_parse_pdf` |
| 5.2 | `backend/app/modules/knowledge/parsers.py:446-478` | `_parse_docx` |
| 5.2 | `backend/app/modules/knowledge/parsers.py:489-526` | `_parse_xlsx` |
| 5.2 | `backend/app/modules/knowledge/parsers.py:528-551,553-580` | `_parse_markdown` / `_parse_csv` / `_parse_plain` |
| 5.2 | `backend/app/modules/knowledge/parsers.py:582-606` | `parse_document` |
| 5.2 | `backend/Dockerfile:1-35` | 未安装 tesseract/poppler/libreoffice |
| 5.3 | `backend/app/modules/runtime/service.py:190-294,349-369` | `_load_vision_images` / `RuntimeService.run` |
| 5.3 | `backend/app/modules/execution/service.py:561-588` | `_load_chat_image` |
| 5.3 | `backend/app/modules/runtime/context.py:343-377` | `build_initial_messages` |
| 5.3 | `backend/app/core/contracts.py:31-92` | `ChatImage` / `ChatMessage.to_provider` |
| 5.4 | `backend/app/modules/execution/service.py:581-583` | base64 data URI |
| 5.4 | `backend/app/modules/runtime/context.py:322-338,661-681` | 图片加解密 |
| 5.4 | `backend/app/modules/model/schemas.py:14,93-101,122-130` | Provider 类型 / 能力字段 / 格式归一化 |
| 5.4 | `backend/app/modules/model/service.py:219-225` | 解析 `supports_vision/vision_formats` |
| 5.5 | `backend/app/modules/knowledge/parsers.py:107-116,582-606` | `ParsedSection/ParsedDocument/parse_document` |
| 5.5 | `backend/app/modules/knowledge/models.py:56,74` | `storage_key` 原文件 |
| 5.5 | `backend/app/modules/tool/builtin/artifacts.py:143-243` | `parse_artifact_tool` |
| 5.6 | `backend/app/modules/runtime/context.py:247-274,587-594` | 资源清单 / 附件标记 |
| 5.6 | `backend/app/modules/tool/builtin/__init__.py:62-74` | `BASELINE_TOOL_NAMES` |
| 5.6 | `backend/app/modules/knowledge/service.py:413-448,525-528,545-611,720-727` | 异步处理 / 状态过滤 |
| 5.7 | `backend/app/modules/execution/environments.py:8-10,100-114` | `ArtifactWorkspace` 作用域 |
| 5.7 | `backend/app/modules/execution/service.py:750-751` | `render_user_text` |
| 5.7 | `frontend-user/src/router/index.ts:4-40` | 用户端无知识库路由 |
| 5.7 | `backend/app/modules/permission/service.py:72-78` | `user` 角色权限集 |
| 5.8 | `backend/app/modules/knowledge/service.py:353-375,469-481,483-516,600-611` | 删除/重处理/失败 |
| 5.8 | `backend/app/modules/knowledge/repository.py:114-122` | `delete_chunks` |
| 5.8 | `backend/app/infrastructure/storage/local.py:18-24` | 存储 key 包含校验 |
| 5.8 | `backend/app/modules/knowledge/parsers.py:94-105,169-175` | 签名校验 |
| 6.1 | `backend/app/modules/knowledge/models.py:20-35` | `KnowledgeBase` |
| 6.1 | `backend/app/modules/knowledge/service.py:280-316` | `create_base`（无数量限制） |
| 6.1 | `backend/app/modules/permission/service.py:280-307` | `create_user`（不建知识库） |
| 6.1 | `backend/app/domain_plugins/audit/seed.py:171-206` | demo 知识库 seed |
| 6.2 | `backend/app/modules/knowledge/models.py:20-122` | 5 张知识库表 |
| 6.2 | `backend/migrations/versions/cfa7c53d3554_knowledge_skills_mcp.py:24-44,85-111,140-189` | 知识库迁移 |
| 6.2 | `backend/migrations/versions/5c27a2d57d53_approval_keys_and_chunk_uniqueness.py:28-29` | chunk 唯一约束 |
| 6.2 | `backend/migrations/versions/f7c1a2b3d4e5_knowledge_index_version.py` | `index_version` |
| 6.2 | `backend/app/modules/permission/models.py:35-37,82-121` | 用户部门/租户、ACL 表 |
| 6.3 | `backend/app/modules/agent/schemas.py:53-66` | `RetrievalSettings` / `knowledge_base_ids` |
| 6.3 | `backend/app/modules/agent/service.py:179-181,607-619` | 快照/绑定校验 |
| 6.3 | `backend/app/modules/runtime/service.py:409-420` | 检索门控 |
| 6.4 | `backend/app/modules/knowledge/service.py:545-598` | 解析→切片→嵌入→写入 |
| 6.4 | `backend/app/modules/knowledge/vector_store.py:106-173` | `LocalVectorStore.search` |
| 6.5 | `backend/app/modules/knowledge/chunking.py:30-151` | 表格保护/切分/重叠 |
| 6.5 | `backend/app/core/config.py:100-101,116` | chunk 默认值与总上限 |
| 6.5 | `backend/app/modules/runtime/service.py:547-557` | citations 字段（无页码） |
| 6.5 | `backend/app/modules/runtime/context.py:202-224` | `[K#]` 注入 |
| 6.6 | `backend/app/modules/knowledge/service.py:327-351,483-516,566-598` | 更新/重处理/事务 |
| 6.6 | `backend/app/modules/knowledge/repository.py:139-165` | 版本过滤检索 |
| 6.6 | `backend/app/main.py:37-69` | 启动只恢复 execution |
| 6.6 | `frontend/src/views/knowledge/KnowledgeView.vue:420-421` | 错误文案：重复上传=新版本 |
| 6.7 | `frontend/src/router/index.ts:66-70` | `/knowledge` 路由 |
| 6.7 | `frontend/src/views/knowledge/KnowledgeView.vue:448-697` | 知识库管理 UI |
| 6.7 | `frontend/src/api/platform.ts:399-435` | `knowledgeApi` |
| 6.7 | `frontend-user/src/router/index.ts:4-40` | 用户端无知识库页面 |
| 6.7 | `frontend/src/views/agent/AgentEditorView.vue:188-208,633-656` | Agent 绑定知识库 UI |
| 6.8 | `backend/app/modules/knowledge/schemas.py:8,34-42` | `AccessScope` / 更新字段 |
| 6.8 | `backend/app/modules/knowledge/service.py:57,120-181,696-787` | scope 过滤逻辑 |
| 6.8 | `backend/app/modules/knowledge/models.py:30,61` | scope 字段默认 private |
| 6.8 | `backend/app/modules/knowledge/service.py:199-210` | 文档直读 `check_base=False` |

---

# 无法确认清单

1. **运行时依赖是否可用**：默认 `backend/Dockerfile` 未安装 `tesseract`、`pdftoppm`、`libreoffice`；宿主机/生产镜像是否另行安装，静态无法确认。因此 5.2 中 OCR、旧 Office/PPT 转换的“运行时成功”未验证。
2. **OCR 实际质量与语言包**：默认 `ocr_languages="chi_sim"`（`config.py:90`）；是否安装 `chi_sim`/多语言包、识别准确率如何，未验证。
3. **模型视觉能力是否真实启用**：代码支持 `supports_vision`，但当前部署的模型配置是否开启、Provider 是否接受 `image_url`、真实多模态效果，未验证。
4. **文档内容是否一定进入本轮上下文**：依赖模型调用 `platform_read_artifact`；若模型不调用，附件仅以资源清单/文件名出现。未做运行时对话验证。
5. **数据库实际 schema/迁移状态**：未连接数据库，未确认迁移是否已应用到当前实例；结论基于 ORM 与迁移文件。
6. **前端路由权限是否只在客户端**：`meta.permission` 是前端守卫；后端 `require_permission` 才是强约束。未验证前端实际拦截行为。
7. **知识库“索引未完成”的用户提示**：聊天回复本身不会提示；若 Agent/前端另有提示逻辑，未在本次静态扫描中发现。
8. **文件哈希去重、失败自动重试、恶意文件扫描**：代码中未发现实现；不排除部署侧反向代理/WAF/杀毒层存在，但不在仓库内，无法确认。
9. **测试结果**：按要求未运行 pytest，因此所有“已实现”均为静态链路判断，不是测试通过证明。
10. **Artifact 删除/清理策略**：未发现 `DELETE /artifacts` 路由；会话/用户删除时附件文件是否由其他清理任务回收，未在本次范围内确认。
