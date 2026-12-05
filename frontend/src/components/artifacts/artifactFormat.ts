/**
 * Legacy artifact rows may predate the `format` column and store an empty value.
 * The preview format is then inferred from the filename extension, as documented
 * in docs/artifacts.md ("历史旧 artifact 记录 format 为空时，预览按扩展名推断").
 */
const EXTENSION_ALIASES: Record<string, string> = {
  markdown: 'md',
  htm: 'html',
  doc: 'docx',
  xls: 'xlsx',
  text: 'txt',
  csv: 'xlsx',
}

export function resolveArtifactFormat(format: string | null | undefined, filename: string): string {
  const direct = (format || '').trim().toLowerCase()
  if (direct) return EXTENSION_ALIASES[direct] || direct
  const name = (filename || '').trim().toLowerCase()
  const dot = name.lastIndexOf('.')
  if (dot < 0 || dot === name.length - 1) return ''
  const extension = name.slice(dot + 1)
  return EXTENSION_ALIASES[extension] || extension
}
