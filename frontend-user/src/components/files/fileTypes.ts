export type FileCategory =
  | 'folder'
  | 'word'
  | 'excel'
  | 'pdf'
  | 'markdown'
  | 'image'
  | 'archive'
  | 'code'
  | 'text'
  | 'other'

const WORD: Record<string, true> = { doc: true, docx: true, rtf: true, odt: true }
const EXCEL: Record<string, true> = { xls: true, xlsx: true, ods: true }
const IMAGE: Record<string, true> = {
  png: true, jpg: true, jpeg: true, gif: true, webp: true, svg: true,
  bmp: true, tif: true, tiff: true, avif: true,
}
const ARCHIVE: Record<string, true> = {
  zip: true, rar: true, '7z': true, tar: true, gz: true, tgz: true, bz2: true, xz: true,
}
const MARKDOWN: Record<string, true> = { md: true, markdown: true, mdx: true }
const CODE: Record<string, true> = {
  js: true, mjs: true, cjs: true, ts: true, tsx: true, jsx: true, vue: true, py: true,
  java: true, go: true, rs: true, c: true, cpp: true, h: true, hpp: true, cs: true,
  rb: true, php: true, html: true, htm: true, css: true, scss: true, less: true,
  json: true, yaml: true, yml: true, xml: true, sql: true, sh: true, bash: true,
  zsh: true, toml: true, ini: true, conf: true, log: true, env: true,
}
const TEXT: Record<string, true> = { txt: true, csv: true, tsv: true, rst: true, tex: true }

export function extensionOf(name: string): string {
  const index = name.lastIndexOf('.')
  return index > 0 ? name.slice(index + 1).toLowerCase() : ''
}

export function categoryOf(name: string, type: 'file' | 'directory' = 'file'): FileCategory {
  if (type === 'directory') return 'folder'
  const ext = extensionOf(name)
  if (WORD[ext]) return 'word'
  if (EXCEL[ext]) return 'excel'
  if (ext === 'pdf') return 'pdf'
  if (MARKDOWN[ext]) return 'markdown'
  if (IMAGE[ext]) return 'image'
  if (ARCHIVE[ext]) return 'archive'
  if (CODE[ext] && (ext === 'html' || ext === 'htm')) return 'code'
  if (TEXT[ext]) return 'text'
  return CODE[ext] ? 'code' : 'other'
}

export const CATEGORY_LABEL: Record<FileCategory, string> = {
  folder: '文件夹',
  word: 'Word 文档',
  excel: 'Excel 表格',
  pdf: 'PDF 文档',
  markdown: 'Markdown 文档',
  image: '图片',
  archive: '压缩包',
  code: '代码文件',
  text: '文本文件',
  other: '文件',
}

/** Type marker that does not rely on colour alone. */
export function typeLabel(name: string, type: 'file' | 'directory' = 'file'): string {
  if (type === 'directory') return CATEGORY_LABEL.folder
  const ext = extensionOf(name)
  const category = CATEGORY_LABEL[categoryOf(name, type)]
  return ext ? `${ext.toUpperCase()} · ${category}` : category
}
