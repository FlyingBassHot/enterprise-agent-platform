/**
 * Turn an approval's raw tool call into a short, readable summary.
 *
 * Approval dialogs sit in front of a paused execution, so the reader needs to
 * know what is about to happen to which file or service, not the JSON shape.
 * The raw arguments stay available for debugging, collapsed by default.
 */

export interface ApprovalField {
  label: string
  value: string
  mono?: boolean
}

export interface ApprovalTextPreview {
  label: string
  text: string
  totalChars: number
  truncated: boolean
}

export interface ApprovalView {
  toolLabel: string
  title: string
  fields: ApprovalField[]
  previews: ApprovalTextPreview[]
  rawText: string
}

const PREVIEW_CHARS = 800

const TOOL_LABELS: Record<string, string> = {
  platform_list_files: '查看目录',
  platform_read_file: '读取文件',
  platform_write_file: '写入文件',
  platform_replace_in_file: '修改文件内容',
  platform_delete_file: '删除文件',
  platform_read_artifact: '读取附件',
  platform_parse_artifact: '解析附件',
  create_artifact: '生成交付物',
  platform_http_request: 'HTTP 请求',
  platform_web_search: '网页搜索',
  platform_web_fetch: '读取网页',
  platform_browser: '浏览器操作',
  platform_run_code: '运行代码',
  platform_calculator: '计算',
  platform_current_time: '获取当前时间',
  platform_search_tools: '检索工具',
  platform_capabilities: '查询平台能力',
  platform_update_plan: '更新任务计划',
}

const ARG_LABELS: Record<string, string> = {
  path: '路径',
  url: 'URL',
  method: '方法',
  content: '内容',
  old: '查找内容',
  new: '替换为',
  append: '追加写入',
  count: '替换次数',
  max_chars: '最多字符',
  max_bytes: '最多字节',
  query: '查询词',
  code: '代码',
  language: '语言',
  filename: '文件名',
  title: '标题',
  format: '格式',
  artifact_id: '附件 ID',
  headers: '请求头',
  body: '请求体',
  steps: '计划步骤',
  browser_action: '浏览器动作',
  action: '动作',
  timezone: '时区',
}

export function toolLabel(name: string): string {
  return TOOL_LABELS[name] || name || '工具'
}

function formatScalar(value: unknown): string {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

function textPreview(label: string, value: unknown): ApprovalTextPreview | null {
  if (typeof value !== 'string' || !value) return null
  return {
    label,
    text: value.slice(0, PREVIEW_CHARS),
    totalChars: value.length,
    truncated: value.length > PREVIEW_CHARS,
  }
}

function pushField(
  view: ApprovalView,
  label: string,
  value: unknown,
  mono = false,
): void {
  if (value === null || value === undefined || value === '') return
  view.fields.push({ label, value: formatScalar(value), mono })
}

function workspacePathLabel(value: unknown): string {
  const path = typeof value === 'string' ? value.trim() : ''
  return path && path !== '.' ? path : '工作区根目录'
}

function describeFileTool(
  view: ApprovalView,
  toolName: string,
  args: Record<string, unknown>,
): void {
  const target = workspacePathLabel(args.path)
  switch (toolName) {
    case 'platform_list_files':
      view.title = '查看工作区目录中的内容'
      view.fields.push({ label: '目录', value: target, mono: true })
      pushField(view, '最多返回', args.limit)
      return
    case 'platform_read_file':
      view.title = '读取工作区文件'
      view.fields.push({ label: '文件', value: target, mono: true })
      pushField(view, '最多字符', args.max_chars)
      return
    case 'platform_write_file': {
      const content = typeof args.content === 'string' ? args.content : ''
      view.title = args.append ? '向工作区文件追加内容' : '写入工作区文件'
      view.fields.push({ label: '文件', value: target, mono: true })
      view.fields.push({
        label: '写入方式',
        value: args.append ? '追加到文件末尾' : '覆盖整个文件',
      })
      view.fields.push({
        label: '内容大小',
        value: `${content.length.toLocaleString()} 字符`,
      })
      const preview = textPreview('写入的内容', content)
      if (preview) view.previews.push(preview)
      return
    }
    case 'platform_replace_in_file':
      view.title = '修改工作区文件中的文本'
      view.fields.push({ label: '文件', value: target, mono: true })
      pushField(
        view,
        '替换次数',
        args.count === undefined ? '1 次' : formatScalar(args.count),
      )
      for (const [label, value] of [
        ['查找的内容', args.old],
        ['替换为', args.new],
      ] as const) {
        const preview = textPreview(label, value)
        if (preview) view.previews.push(preview)
      }
      return
    case 'platform_delete_file':
      view.title = '删除工作区中的文件或目录'
      view.fields.push({ label: '路径', value: target, mono: true })
      view.fields.push({
        label: '说明',
        value: '如果目标是目录，会连同目录内的全部内容一起删除',
      })
      return
  }
}

function describePreviewTool(
  view: ApprovalView,
  toolName: string,
  args: Record<string, unknown>,
): boolean {
  switch (toolName) {
    case 'platform_read_artifact':
    case 'platform_parse_artifact': {
      const filename = typeof args.filename === 'string' ? args.filename : ''
      view.title = filename ? `读取附件「${filename}」` : '读取会话附件'
      pushField(view, '附件 ID', args.artifact_id, true)
      pushField(view, '文件名', filename)
      pushField(view, '最多字符', args.max_chars)
      return true
    }
    case 'create_artifact': {
      const filename = typeof args.filename === 'string' ? args.filename : ''
      view.title = filename ? `生成交付物「${filename}」` : '生成交付物'
      pushField(view, '格式', args.format)
      pushField(view, '说明', args.description)
      const preview = textPreview('交付物内容', args.content)
      if (preview) view.previews.push(preview)
      return true
    }
    case 'platform_http_request':
      view.title = '发起 HTTP 请求'
      pushField(view, '方法', args.method || 'GET')
      pushField(view, 'URL', args.url, true)
      pushField(view, '请求头', args.headers)
      {
        const preview = textPreview('请求体', args.body)
        if (preview) view.previews.push(preview)
      }
      return true
    case 'platform_web_search':
      view.title = '搜索网页'
      pushField(view, '查询词', args.query || args.q)
      pushField(view, '数量上限', args.limit || args.top_k)
      return true
    case 'platform_web_fetch':
      view.title = '读取网页内容'
      pushField(view, 'URL', args.url, true)
      pushField(view, '最多字符', args.max_chars)
      return true
    case 'platform_run_code':
      view.title = '运行代码'
      pushField(view, '语言', args.language)
      {
        const preview = textPreview('代码', args.code)
        if (preview) view.previews.push(preview)
      }
      return true
    case 'platform_browser':
      view.title = '执行浏览器操作'
      pushField(view, '动作', args.action || args.browser_action)
      pushField(view, 'URL', args.url, true)
      return true
    case 'platform_update_plan':
      view.title = '更新任务计划'
      pushField(
        view,
        '步骤数',
        Array.isArray(args.steps) ? args.steps.length : undefined,
      )
      if (Array.isArray(args.steps)) {
        const preview = textPreview(
          '计划步骤',
          args.steps
            .map((step, index) => {
              const record =
                typeof step === 'object' && step !== null
                  ? (step as Record<string, unknown>)
                  : null
              const title = record ? formatScalar(record.title || record.goal || '') : ''
              return `${index + 1}. ${title || formatScalar(step)}`
            })
            .join('\n'),
        )
        if (preview) view.previews.push(preview)
      }
      return true
    case 'platform_calculator':
      view.title = '执行计算'
      pushField(view, '表达式', args.expression || args.expr)
      return true
    case 'platform_current_time':
      view.title = '获取当前时间'
      pushField(view, '时区', args.timezone)
      return true
  }
  return false
}

export function describeApproval(
  toolName: string,
  args: Record<string, unknown> | null,
): ApprovalView {
  const record = args || {}
  const view: ApprovalView = {
    toolLabel: toolLabel(toolName),
    title: `执行「${toolLabel(toolName)}」`,
    fields: [],
    previews: [],
    rawText: '',
  }

  describeFileTool(view, toolName, record)
  describePreviewTool(view, toolName, record)

  if (!view.fields.length && !view.previews.length) {
    // Unknown tool: show the plausible arguments as labelled rows, never JSON.
    for (const [key, value] of Object.entries(record)) {
      if (value === null || value === undefined) continue
      const label = ARG_LABELS[key] || key
      if (typeof value === 'string' && value.length > 160) {
        const preview = textPreview(label, value)
        if (preview) view.previews.push(preview)
        continue
      }
      view.fields.push({
        label,
        value: typeof value === 'object' ? JSON.stringify(value) : formatScalar(value),
        mono: key === 'path' || key === 'url',
      })
    }
  }

  if (Object.keys(record).length) view.rawText = JSON.stringify(record, null, 2)
  return view
}
