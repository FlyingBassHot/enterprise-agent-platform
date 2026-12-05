<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Download } from '@element-plus/icons-vue'
import MarkdownRenderer from '@shared/components/renderers/MarkdownRenderer.vue'
import { DOCX_RENDER_OPTIONS, scrubDocxContainer } from '@shared/components/renderers/docxPreview'
import { describeError } from '@own/api/client'
import { filesApi } from '@own/api/user'
import type { UserFileEntry } from '@own/types'
import { formatBytes, formatDate } from '@shared/utils/format'

const props = defineProps<{
  modelValue: boolean
  file: UserFileEntry | null
  ownerId?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()

type PreviewKind = 'markdown' | 'text' | 'image' | 'pdf' | 'docx' | 'xlsx' | 'other'

interface SheetData {
  name: string
  rows: string[][]
  truncated: boolean
}

const TEXT_EXTENSIONS = new Set([
  'txt', 'md', 'json', 'yaml', 'yml', 'csv', 'tsv', 'ts', 'js', 'vue', 'py',
  'html', 'css', 'xml', 'log', 'ini', 'conf', 'sql', 'sh', 'toml',
])
const IMAGE_EXTENSIONS = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp'])
const TEXT_LIMIT = 1024 * 1024
const XLSX_MAX_ROWS = 500
const XLSX_MAX_COLUMNS = 40

const loading = ref(false)
const downloading = ref(false)
const error = ref('')
const kind = ref<PreviewKind>('other')
const textContent = ref('')
const objectUrl = ref('')
const blob = ref<Blob | null>(null)
const docxContainer = ref<HTMLElement | null>(null)
const sheets = ref<SheetData[]>([])
const activeSheet = ref('')
let token = 0

const extension = computed(() => {
  const name = props.file?.name || ''
  const index = name.lastIndexOf('.')
  return index > 0 ? name.slice(index + 1).toLowerCase() : ''
})

const activeSheetData = computed(
  () => sheets.value.find((sheet) => sheet.name === activeSheet.value) || sheets.value[0] || null,
)

const sheetColumns = computed(() => {
  let width = 0
  for (const row of activeSheetData.value?.rows || []) width = Math.max(width, row.length)
  return Math.min(width, XLSX_MAX_COLUMNS)
})

const sheetRows = computed(() => {
  const columns = sheetColumns.value
  return (activeSheetData.value?.rows || []).map((row) => {
    const cells = row.slice(0, columns)
    while (cells.length < columns) cells.push('')
    return cells
  })
})

const sheetTruncated = computed(() => activeSheetData.value?.truncated ?? false)

function columnName(index: number): string {
  let name = ''
  let value = index
  do {
    name = String.fromCharCode(65 + (value % 26)) + name
    value = Math.floor(value / 26) - 1
  } while (value >= 0)
  return name
}

function cellText(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (value instanceof Date) return value.toISOString().slice(0, 16).replace('T', ' ')
  return String(value)
}

function detectKind(): PreviewKind {
  if (TEXT_EXTENSIONS.has(extension.value)) {
    return extension.value === 'md' ? 'markdown' : 'text'
  }
  if (IMAGE_EXTENSIONS.has(extension.value)) return 'image'
  if (extension.value === 'pdf') return 'pdf'
  if (extension.value === 'docx') return 'docx'
  if (extension.value === 'xlsx' || extension.value === 'xls') return 'xlsx'
  return 'other'
}

function revoke() {
  if (objectUrl.value) {
    URL.revokeObjectURL(objectUrl.value)
    objectUrl.value = ''
  }
}

function clearDocx() {
  docxContainer.value?.replaceChildren()
}

async function mountDocx(data: Blob, current: number) {
  const { renderAsync } = await import('docx-preview')
  const stage = document.createElement('div')
  await renderAsync(data, stage, undefined, DOCX_RENDER_OPTIONS)
  scrubDocxContainer(stage)
  if (current !== token) return
  await nextTick()
  if (current !== token) return
  docxContainer.value?.replaceChildren(...Array.from(stage.childNodes))
}

async function readSheets(data: Blob, current: number) {
  const XLSX = await import('xlsx')
  const workbook = XLSX.read(await data.arrayBuffer(), { type: 'array' })
  const parsed = workbook.SheetNames.slice(0, 8).map((name) => {
    const sheet = workbook.Sheets[name]
    const raw = (sheet
      ? XLSX.utils.sheet_to_json(sheet, { header: 1, blankrows: false, defval: '' })
      : []) as unknown[][]
    const rows = raw.slice(0, XLSX_MAX_ROWS).map((row) =>
      (Array.isArray(row) ? row : []).slice(0, XLSX_MAX_COLUMNS).map(cellText),
    )
    return { name, rows, truncated: raw.length > XLSX_MAX_ROWS }
  })
  if (current !== token) return
  sheets.value = parsed
  activeSheet.value = parsed[0]?.name || ''
}

async function load() {
  const current = ++token
  revoke()
  clearDocx()
  blob.value = null
  textContent.value = ''
  error.value = ''
  kind.value = 'other'
  sheets.value = []
  activeSheet.value = ''
  if (!props.modelValue || !props.file || props.file.type !== 'file') return

  const file = props.file
  loading.value = true
  try {
    const data = await filesApi.download(file.path, props.ownerId)
    if (current !== token) return
    blob.value = data
    const detected = detectKind()
    if (detected === 'markdown' || detected === 'text') {
      if (data.size > TEXT_LIMIT) {
        kind.value = 'other'
        return
      }
      textContent.value = await data.text()
      if (current !== token) return
      kind.value = detected
      return
    }
    if (detected === 'image' || detected === 'pdf') {
      const url = URL.createObjectURL(data)
      if (current !== token) {
        URL.revokeObjectURL(url)
        return
      }
      kind.value = detected
      objectUrl.value = url
      return
    }
    if (detected === 'docx') {
      kind.value = 'docx'
      await mountDocx(data, current)
      return
    }
    if (detected === 'xlsx') {
      kind.value = 'xlsx'
      await readSheets(data, current)
      return
    }
    kind.value = 'other'
  } catch (err) {
    if (current === token) error.value = describeError(err)
  } finally {
    if (current === token) loading.value = false
  }
}

async function download() {
  if (!props.file || downloading.value) return
  downloading.value = true
  try {
    const data =
      blob.value && kind.value !== 'other'
        ? blob.value
        : await filesApi.download(props.file.path, props.ownerId)
    const url = URL.createObjectURL(data)
    try {
      const link = document.createElement('a')
      link.href = url
      link.download = props.file.name
      link.rel = 'noopener'
      document.body.appendChild(link)
      link.click()
      link.remove()
    } finally {
      window.setTimeout(() => URL.revokeObjectURL(url), 4000)
    }
  } catch (err) {
    ElMessage.error(`下载失败：${describeError(err)}`)
  } finally {
    downloading.value = false
  }
}

function close() {
  emit('update:modelValue', false)
}

function onClosed() {
  revoke()
  clearDocx()
  sheets.value = []
  activeSheet.value = ''
}

watch(
  () => [props.modelValue, props.file?.path, props.ownerId] as const,
  () => void load(),
  { immediate: true },
)

onBeforeUnmount(() => {
  token += 1
  revoke()
})
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    :width="kind === 'docx' || kind === 'xlsx' ? 'min(1080px, 94vw)' : 'min(900px, 92vw)'"
    top="5vh"
    destroy-on-close
    class="file-preview-dialog"
    @update:model-value="emit('update:modelValue', $event)"
    @closed="onClosed"
  >
    <template #header>
      <div class="preview-head">
        <div class="preview-title">
          <span class="preview-name" :title="file?.name">{{ file?.name }}</span>
          <span class="preview-meta">
            {{ file ? formatBytes(file.size) : '' }}
            <template v-if="file?.modified_at"> · {{ formatDate(file.modified_at) }}</template>
          </span>
        </div>
        <el-button size="small" :icon="Download" :loading="downloading" @click="download">
          下载
        </el-button>
      </div>
    </template>

    <div v-loading="loading" class="preview-body">
      <div v-if="error" class="preview-error">{{ error }}</div>
      <MarkdownRenderer v-else-if="kind === 'markdown'" :content="textContent" />
      <pre v-else-if="kind === 'text'" class="preview-text">{{ textContent }}</pre>
      <img v-else-if="kind === 'image'" class="preview-image" :src="objectUrl" :alt="file?.name" />
      <iframe
        v-else-if="kind === 'pdf'"
        class="preview-pdf"
        :src="objectUrl"
        :title="file?.name || 'PDF 预览'"
      />
      <div v-else-if="kind === 'docx'" ref="docxContainer" class="preview-docx" />
      <div v-else-if="kind === 'xlsx'" class="preview-xlsx">
        <div class="xlsx-bar">
          <el-select
            v-if="sheets.length > 1"
            v-model="activeSheet"
            size="small"
            class="xlsx-select"
            placeholder="工作表"
          >
            <el-option v-for="sheet in sheets" :key="sheet.name" :label="sheet.name" :value="sheet.name" />
          </el-select>
          <span v-else class="xlsx-sheet">{{ activeSheetData?.name || '工作表' }}</span>
          <span class="preview-meta">
            {{ sheetRows.length }} 行
            <template v-if="sheetTruncated">（最多显示 {{ XLSX_MAX_ROWS }} 行）</template>
          </span>
        </div>
        <div class="xlsx-scroll">
          <table class="xlsx-table">
            <thead>
              <tr>
                <th class="xlsx-index">#</th>
                <th v-for="column in sheetColumns" :key="column">{{ columnName(column - 1) }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, rowIndex) in sheetRows" :key="rowIndex">
                <td class="xlsx-index">{{ rowIndex + 1 }}</td>
                <td v-for="(cell, cellIndex) in row" :key="cellIndex" :title="cell">{{ cell }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <div v-else-if="!loading" class="preview-other">
        <p>该文件类型暂不支持在线预览，请下载后查看。</p>
        <el-button type="primary" plain size="small" :icon="Download" @click="download">
          下载文件
        </el-button>
      </div>
      <div class="preview-close-row">
        <el-button size="small" @click="close">关闭</el-button>
      </div>
    </div>
  </el-dialog>
</template>

<style scoped>
.preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-right: 20px;
}

.preview-title {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.preview-name {
  font-size: 14px;
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-meta {
  font-size: 11px;
  color: var(--muted);
}

.preview-body {
  min-height: 240px;
  max-height: 72vh;
  overflow: auto;
}

.preview-text {
  margin: 0;
  padding: 14px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  font-family: var(--font-mono);
  font-size: 11.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.preview-image {
  max-width: 100%;
  max-height: 62vh;
  display: block;
  margin: 0 auto;
  border-radius: 8px;
}

.preview-pdf {
  width: 100%;
  height: 64vh;
  border: 0;
  border-radius: 8px;
  background: var(--surface);
}

.preview-docx {
  padding: 14px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
}

.preview-docx :deep(.docx-wrapper) {
  background: transparent;
  padding: 0;
}

.preview-docx :deep(.docx-wrapper > section.docx) {
  background: var(--bg);
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
  margin: 0 auto 12px;
}

.preview-xlsx {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-height: 240px;
}

.xlsx-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.xlsx-select {
  width: 180px;
}

.xlsx-sheet {
  font-size: 12px;
  font-weight: 600;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.xlsx-scroll {
  max-height: 60vh;
  overflow: auto;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg);
}

.xlsx-table {
  border-collapse: collapse;
  font-size: 11.5px;
  width: max-content;
  min-width: 100%;
}

.xlsx-table th,
.xlsx-table td {
  border-bottom: 1px solid var(--border);
  border-right: 1px solid var(--border);
  padding: 5px 9px;
  text-align: left;
  white-space: nowrap;
  max-width: 320px;
  overflow: hidden;
  text-overflow: ellipsis;
  color: var(--text);
}

.xlsx-table th {
  position: sticky;
  top: 0;
  z-index: 1;
  background: var(--surface);
  color: var(--muted);
  font-weight: 600;
}

.xlsx-table tbody tr:hover td {
  background: var(--hover);
}

.xlsx-index {
  width: 44px;
  min-width: 44px;
  text-align: right;
  color: var(--muted);
  background: var(--sidebar);
  font-variant-numeric: tabular-nums;
}

.xlsx-table th.xlsx-index {
  background: var(--surface);
}

.preview-error {
  padding: 16px;
  color: var(--danger);
  font-size: 12.5px;
}

.preview-other {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  padding: 40px 20px;
  text-align: center;
  color: var(--muted);
  font-size: 12.5px;
}

.preview-other p {
  margin: 0;
}

.preview-close-row {
  display: flex;
  justify-content: flex-end;
  padding-top: 12px;
}
</style>
