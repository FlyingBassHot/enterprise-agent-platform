import type { PreviewFormatKind } from './types'

const KIND_ALIASES: Record<string, PreviewFormatKind> = {
  md: 'markdown',
  markdown: 'markdown',
  mdx: 'markdown',
  html: 'html',
  htm: 'html',
  xhtml: 'html',
  pdf: 'pdf',
  docx: 'docx',
  doc: 'docx',
  xlsx: 'xlsx',
  xls: 'xlsx',
  csv: 'csv',
  png: 'image',
  jpg: 'image',
  jpeg: 'image',
  gif: 'image',
  webp: 'image',
  bmp: 'image',
  svg: 'image',
  ico: 'image',
  tif: 'image',
  tiff: 'image',
  avif: 'image',
  txt: 'text',
  log: 'text',
  rst: 'text',
  tsv: 'text',
}

const CODE_EXTENSIONS: Record<string, true> = {
  js: true, mjs: true, cjs: true, jsx: true, ts: true, tsx: true, vue: true,
  py: true, go: true, rs: true, java: true, kt: true, kts: true, c: true,
  h: true, cc: true, cpp: true, cxx: true, hpp: true, cs: true, rb: true,
  php: true, sh: true, bash: true, zsh: true, fish: true, ps1: true,
  sql: true, css: true, scss: true, sass: true, less: true, json: true,
  jsonc: true, yaml: true, yml: true, xml: true, toml: true, ini: true,
  conf: true, cfg: true, env: true, dockerfile: true, makefile: true,
  gradle: true, proto: true, graphql: true, gql: true, lua: true, swift: true,
  scala: true, dart: true, tex: true, bat: true, cmd: true,
}

const KIND_BY_EXTENSION: Record<string, PreviewFormatKind> = {
  ...KIND_ALIASES,
  ...Object.fromEntries(Object.keys(CODE_EXTENSIONS).map((ext) => [ext, 'code' as const])),
}

function extensionOf(value: string | null | undefined): string {
  const name = (value || '').trim().toLowerCase()
  if (!name) return ''
  const withoutQuery = name.split(/[?#]/, 1)[0]
  const slash = Math.max(withoutQuery.lastIndexOf('/'), withoutQuery.lastIndexOf('\\'))
  const base = slash >= 0 ? withoutQuery.slice(slash + 1) : withoutQuery
  if (!base) return ''
  const dot = base.lastIndexOf('.')
  if (dot >= 0 && dot < base.length - 1) return base.slice(dot + 1)
  // Extensionless well-known filenames.
  if (base === 'dockerfile' || base === 'makefile') return base
  return ''
}

function kindFromFormat(value: string | null | undefined): PreviewFormatKind | null {
  const raw = (value || '').trim().toLowerCase()
  if (!raw) return null
  if (KIND_ALIASES[raw]) return KIND_ALIASES[raw]
  if (CODE_EXTENSIONS[raw]) return 'code'
  // Backend formats are sometimes MIME-like ("text/markdown") or dotted.
  if (raw.includes('/')) return kindFromMime(raw)
  if (raw.startsWith('.')) {
    const ext = raw.slice(1)
    if (KIND_ALIASES[ext]) return KIND_ALIASES[ext]
    if (CODE_EXTENSIONS[ext]) return 'code'
  }
  return null
}

function kindFromMime(mime: string | null | undefined): PreviewFormatKind | null {
  const raw = (mime || '').trim().toLowerCase()
  if (!raw) return null
  if (raw.startsWith('image/')) return 'image'
  if (raw === 'application/pdf') return 'pdf'
  if (raw === 'text/html' || raw === 'application/xhtml+xml') return 'html'
  if (raw === 'text/markdown' || raw === 'text/x-markdown') return 'markdown'
  if (raw === 'text/csv' || raw === 'text/tab-separated-values') return 'csv'
  if (
    raw.includes('wordprocessingml') ||
    raw === 'application/msword'
  ) {
    return 'docx'
  }
  if (raw.includes('spreadsheetml') || raw === 'application/vnd.ms-excel') return 'xlsx'
  if (raw === 'application/json' || raw.endsWith('+json') || raw === 'application/xml' || raw.endsWith('+xml')) {
    return 'code'
  }
  if (raw.startsWith('text/')) return 'text'
  return null
}

/**
 * Resolve a raw backend format, filename extension and MIME type to the
 * unified preview kind. Raw format wins when recognised, then extension, then
 * MIME type. Unknown inputs fall back to `unknown`.
 */
export function resolvePreviewKind(
  rawFormat?: string | null,
  filename?: string | null,
  mimeType?: string | null,
): PreviewFormatKind {
  const fromFormat = kindFromFormat(rawFormat)
  if (fromFormat) return fromFormat
  const extension = extensionOf(filename)
  if (extension) {
    if (KIND_BY_EXTENSION[extension]) return KIND_BY_EXTENSION[extension]
    if (CODE_EXTENSIONS[extension]) return 'code'
  }
  const fromMime = kindFromMime(mimeType)
  if (fromMime) return fromMime
  return 'unknown'
}

export function previewKindLabel(kind: PreviewFormatKind, rawFormat?: string | null): string {
  switch (kind) {
    case 'markdown':
      return 'Markdown'
    case 'html':
      return 'HTML'
    case 'pdf':
      return 'PDF'
    case 'docx':
      return 'Word'
    case 'xlsx':
      return 'Excel'
    case 'csv':
      return 'CSV'
    case 'image':
      return '图片'
    case 'code': {
      const raw = (rawFormat || '').trim()
      return raw ? `代码 · ${raw.toUpperCase()}` : '代码'
    }
    case 'text':
      return '文本'
    default: {
      const raw = (rawFormat || '').trim()
      return raw ? raw.toUpperCase() : '文件'
    }
  }
}

export function canShowSource(kind: PreviewFormatKind): boolean {
  return kind === 'html' || kind === 'markdown' || kind === 'code' || kind === 'text'
}

export function isSpreadsheetKind(kind: PreviewFormatKind): boolean {
  return kind === 'xlsx' || kind === 'csv'
}
