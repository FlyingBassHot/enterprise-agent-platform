<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as XLSX from 'xlsx'
import { artifactsApi } from '@/api/platform'
import type { ArtifactInfo } from '@/types/api'

const props = defineProps<{ artifact: ArtifactInfo }>()
const loading = ref(false)
const error = ref('')
const sheetNames = ref<string[]>([])
const activeSheet = ref('')
const rows = ref<unknown[][]>([])
const scrollTop = ref(0)
const viewportHeight = ref(500)
const truncated = ref(false)
const scrollBox = ref<HTMLElement | null>(null)
let workbook: XLSX.WorkBook | null = null
let token = 0
let controller: AbortController | null = null
let observer: ResizeObserver | null = null

const ROW_HEIGHT = 26
const BUFFER = 8
const MAX_ROWS = 20000
const MAX_COLUMNS = 100

const columns = computed(() => {
  let width = 0
  for (const row of rows.value) width = Math.max(width, row.length)
  return Math.min(width, MAX_COLUMNS)
})

const windowStart = computed(() =>
  Math.max(0, Math.floor(scrollTop.value / ROW_HEIGHT) - BUFFER),
)
const windowEnd = computed(() =>
  Math.min(
    rows.value.length,
    Math.ceil((scrollTop.value + viewportHeight.value) / ROW_HEIGHT) + BUFFER,
  ),
)
const visibleRows = computed(() =>
  rows.value.slice(windowStart.value, windowEnd.value),
)
const topSpacer = computed(() => windowStart.value * ROW_HEIGHT)
const bottomSpacer = computed(
  () => Math.max(0, rows.value.length - windowEnd.value) * ROW_HEIGHT,
)

function cellText(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (value instanceof Date) return value.toISOString().slice(0, 19).replace('T', ' ')
  return String(value)
}

function activateSheet(name: string) {
  activeSheet.value = name
  scrollTop.value = 0
  truncated.value = false
  if (scrollBox.value) scrollBox.value.scrollTop = 0
  const sheet = workbook?.Sheets[name]
  if (!sheet) {
    rows.value = []
    return
  }
  // Clamp the parsed range up front so huge workbooks are never converted whole.
  const ref = typeof sheet['!ref'] === 'string' ? sheet['!ref'] : ''
  const range = ref ? XLSX.utils.decode_range(ref) : null
  const endRow = range ? Math.min(range.e.r, range.s.r + MAX_ROWS - 1) : MAX_ROWS - 1
  const endCol = range ? Math.min(range.e.c, range.s.c + MAX_COLUMNS - 1) : MAX_COLUMNS - 1
  truncated.value = Boolean(range && (range.e.r > endRow || range.e.c > endCol))
  const data = XLSX.utils.sheet_to_json<unknown[]>(sheet, {
    header: 1,
    raw: true,
    defval: '',
    blankrows: false,
    range: range
      ? { s: { r: range.s.r, c: range.s.c }, e: { r: endRow, c: endCol } }
      : undefined,
  })
  rows.value = data.slice(0, MAX_ROWS).map((row) => row.slice(0, MAX_COLUMNS))
}

function onScroll() {
  scrollTop.value = scrollBox.value?.scrollTop || 0
}

async function load() {
  const current = ++token
  controller?.abort()
  controller = new AbortController()
  loading.value = true
  error.value = ''
  rows.value = []
  sheetNames.value = []
  activeSheet.value = ''
  truncated.value = false
  scrollTop.value = 0
  workbook = null
  try {
    const blob = await artifactsApi.preview(props.artifact.id, controller.signal)
    if (current !== token) return
    const buffer = await blob.arrayBuffer()
    workbook = XLSX.read(buffer, { type: 'array', cellDates: true, dense: false })
    if (current !== token) return
    sheetNames.value = workbook.SheetNames
    if (sheetNames.value.length) activateSheet(sheetNames.value[0] as string)
    await nextTick()
    if (current === token) measure()
  } catch (err) {
    if (current === token)
      error.value = err instanceof Error && /[\u4e00-\u9fff]/.test(err.message) ? err.message : '表格加载失败'
  } finally {
    if (current === token) loading.value = false
  }
}

function measure() {
  viewportHeight.value = scrollBox.value?.clientHeight || 500
}

watch(
  () => [props.artifact.id, props.artifact.version] as const,
  () => void load(),
  { immediate: true },
)

onMounted(() => {
  measure()
  if (typeof ResizeObserver !== 'undefined' && scrollBox.value) {
    observer = new ResizeObserver(() => measure())
    observer.observe(scrollBox.value)
  }
  window.addEventListener('resize', measure)
})

onBeforeUnmount(() => {
  token += 1
  controller?.abort()
  controller = null
  workbook = null
  observer?.disconnect()
  observer = null
  window.removeEventListener('resize', measure)
})
</script>

<template>
  <div class="artifact-xlsx">
    <div v-if="sheetNames.length > 1" class="sheet-tabs">
      <button
        v-for="name in sheetNames"
        :key="name"
        type="button"
        :class="{ active: name === activeSheet }"
        @click="activateSheet(name)"
      >
        {{ name }}
      </button>
    </div>
    <div v-if="truncated" class="sheet-note">
      仅预览前 {{ MAX_ROWS }} 行 / {{ MAX_COLUMNS }} 列，完整内容请下载原文件。
    </div>
    <div v-if="error" class="renderer-error">{{ error }}</div>
    <div v-loading="loading" class="sheet-scroll" ref="scrollBox" @scroll="onScroll">
      <table v-if="rows.length" class="sheet-table">
        <colgroup>
          <col v-for="index in columns" :key="index" />
        </colgroup>
        <tbody>
          <tr v-if="topSpacer" :style="{ height: `${topSpacer}px` }">
            <td :colspan="columns" />
          </tr>
          <tr
            v-for="(row, rowIndex) in visibleRows"
            :key="windowStart + rowIndex"
            :class="{ 'header-row': windowStart + rowIndex === 0 }"
          >
            <td v-for="columnIndex in columns" :key="columnIndex">
              {{ cellText(row[columnIndex - 1]) }}
            </td>
          </tr>
          <tr v-if="bottomSpacer" :style="{ height: `${bottomSpacer}px` }">
            <td :colspan="columns" />
          </tr>
        </tbody>
      </table>
      <div v-else-if="!loading && !error" class="empty-sheet">工作表为空</div>
    </div>
  </div>
</template>

<style scoped>
.artifact-xlsx {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 200px;
  background: #fff;
}

.sheet-tabs {
  display: flex;
  gap: 3px;
  overflow-x: auto;
  padding: 5px 8px;
  border-bottom: 1px solid var(--app-border);
  background: #f7f9fc;
  flex: 0 0 auto;
}

.sheet-tabs button {
  border: 1px solid transparent;
  border-radius: 5px;
  background: transparent;
  color: var(--app-muted);
  font-size: 11px;
  padding: 3px 9px;
  white-space: nowrap;
  cursor: pointer;
}

.sheet-tabs button.active {
  background: #fff;
  border-color: var(--app-border);
  color: var(--app-fg);
  font-weight: 600;
}

.sheet-note {
  flex: 0 0 auto;
  padding: 4px 9px;
  border-bottom: 1px solid var(--app-border);
  background: #fff8e6;
  color: #8a6414;
  font-size: 10.5px;
}

.sheet-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
}

.sheet-table {
  border-collapse: collapse;
  font-size: 12px;
  table-layout: auto;
  min-width: 100%;
}

.sheet-table td {
  border: 1px solid #e3e8ef;
  padding: 3px 7px;
  min-width: 64px;
  max-width: 320px;
  height: 26px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  vertical-align: middle;
}

.sheet-table tr.header-row td {
  background: #f3f6fb;
  font-weight: 600;
}

.renderer-error {
  color: var(--el-color-danger);
  font-size: 12px;
  padding: 12px;
}

.empty-sheet {
  padding: 30px;
  text-align: center;
  color: var(--app-muted);
  font-size: 12px;
}
</style>
