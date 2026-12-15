<script setup lang="ts">
import { computed, reactive, watch } from 'vue'
import FileIcon from './FileIcon.vue'
import { useFilesStore } from '@own/stores/files'
import type { UserFileEntry } from '@own/types'

export interface FileTreeSection {
  key: string
  label: string
  ownerId: string
  basePath: string
  readOnly?: boolean
  group?: string
  hint?: string
}

const props = withDefaults(
  defineProps<{
    sections: FileTreeSection[]
    showFiles?: boolean
    showHeaders?: boolean
    activePath?: string
    activeOwnerId?: string
    activeFilePath?: string
    activeFileOwnerId?: string
    refreshKey?: number
    revealPath?: string
    revealOwnerId?: string
    filter?: string
  }>(),
  {
    showFiles: true,
    showHeaders: true,
    activePath: '',
    activeOwnerId: '',
    activeFilePath: '',
    activeFileOwnerId: '',
    refreshKey: 0,
    revealPath: '',
    revealOwnerId: '',
    filter: '',
  },
)

const emit = defineEmits<{
  'open-dir': [payload: { ownerId: string; path: string; sectionKey: string }]
  'open-file': [payload: {
    ownerId: string
    path: string
    entry: UserFileEntry
    sectionKey: string
  }]
  menu: [payload: {
    x: number
    y: number
    ownerId: string
    path: string
    entry: UserFileEntry | null
    readOnly: boolean
    sectionKey: string
  }]
}>()

const store = useFilesStore()
const expanded = reactive<Record<string, boolean>>({})

interface Row {
  key: string
  kind: 'group' | 'section' | 'dir' | 'file' | 'state' | 'caption'
  level: number
  section?: FileTreeSection
  entry?: UserFileEntry
  path?: string
  open?: boolean
  loading?: boolean
  error?: boolean
  retry?: boolean
  text?: string
  subtitle?: string
}

const HEADER = '#header'

function expandKey(section: FileTreeSection, path: string): string {
  return `${section.key}\u0000${path}`
}

function isExpanded(section: FileTreeSection, path: string): boolean {
  return expanded[expandKey(section, path)] === true
}

function setExpanded(section: FileTreeSection, path: string, value: boolean) {
  expanded[expandKey(section, path)] = value
}

function joinPath(base: string, name: string): string {
  return base ? `${base}/${name}` : name
}

function entryPath(entry: UserFileEntry, base: string): string {
  return entry.path || joinPath(base, entry.name)
}

function sectionFor(ownerId: string, path: string): FileTreeSection | undefined {
  return props.sections.find((section) => {
    if (section.ownerId !== ownerId) return false
    if (section.basePath === path) return true
    return section.basePath
      ? path.startsWith(`${section.basePath}/`)
      : true
  })
}

async function reveal(ownerId: string, path: string) {
  if (!path || path === '/') return
  const section = sectionFor(ownerId, path)
  if (!section) return
  const relative = section.basePath ? path.slice(section.basePath.length).replace(/^\//, '') : path
  const parts = relative.split('/').filter(Boolean)
  let prefix = section.basePath
  if (props.showHeaders) setExpanded(section, HEADER, true)
  for (const part of parts) {
    prefix = joinPath(prefix, part)
    setExpanded(section, prefix, true)
    void store.load(section.ownerId, prefix)
  }
}

const sectionSignature = computed(() =>
  props.sections.map((s) => `${s.key}:${s.ownerId}:${s.basePath}:${s.readOnly}`).join('|'),
)

const filterQuery = computed(() => props.filter.trim().toLowerCase())

function walkSection(section: FileTreeSection, out: Row[]) {
  const rootOpen = !props.showHeaders || isExpanded(section, HEADER)
  if (!rootOpen) return
  walkDir(section, section.basePath, props.showHeaders ? 1 : 0, out)
}

function walkDir(section: FileTreeSection, path: string, level: number, out: Row[]) {
  const state = store.peek(section.ownerId, path)
  if (state.loading && !state.loaded) {
    out.push({
      key: `${section.key}\u0000${path}\u0000loading`,
      kind: 'state',
      level,
      loading: true,
      text: '加载中…',
    })
    return
  }
  if (state.error && !state.loaded) {
    out.push({
      key: `${section.key}\u0000${path}\u0000error`,
      kind: 'state',
      level,
      error: true,
      retry: true,
      path,
      section,
      text: `加载失败：${state.error}`,
    })
    return
  }
  const entries = [...state.entries]
    .filter((entry) => props.showFiles || entry.type === 'directory')
    .sort((a, b) => {
      if (a.type !== b.type) return a.type === 'directory' ? -1 : 1
      return a.name.localeCompare(b.name, 'zh-CN')
    })
  if (!entries.length) {
    if (state.loaded) {
      out.push({
        key: `${section.key}\u0000${path}\u0000empty`,
        kind: 'state',
        level,
        text: path === section.basePath ? '暂无子目录' : '空目录',
      })
    }
    return
  }
  for (const entry of entries) {
    const target = entryPath(entry, path)
    if (entry.type === 'directory') {
      const open = isExpanded(section, target)
      out.push({
        key: `${section.key}\u0000${target}`,
        kind: 'dir',
        level,
        section,
        entry,
        path: target,
        open,
      })
      if (open) {
        walkDir(section, target, level + 1, out)
      }
    } else {
      out.push({
        key: `${section.key}\u0000${target}`,
        kind: 'file',
        level,
        section,
        entry,
        path: target,
      })
    }
  }
}

const searchRows = computed<Row[]>(() => {
  const query = filterQuery.value
  if (!query) return []
  const results: Row[] = []
  const seen = new Set<string>()
  for (const section of props.sections) {
    const prefix = `${section.ownerId || 'me'}\u0000`
    for (const [key, state] of Object.entries(store.dirs)) {
      if (!key.startsWith(prefix) || !state.loaded) continue
      const dirPath = key.slice(prefix.length)
      if (section.basePath && dirPath !== section.basePath && !dirPath.startsWith(`${section.basePath}/`)) {
        continue
      }
      for (const entry of state.entries) {
        if (!props.showFiles && entry.type !== 'directory') continue
        if (!entry.name.toLowerCase().includes(query)) continue
        const path = entryPath(entry, dirPath)
        const id = `${section.key}\u0000${path}`
        if (seen.has(id)) continue
        seen.add(id)
        results.push({
          key: id,
          kind: entry.type === 'directory' ? 'dir' : 'file',
          level: 0,
          section,
          entry,
          path,
          open: false,
          subtitle: path,
        })
      }
    }
  }
  return results
})

const rows = computed<Row[]>(() => {
  if (filterQuery.value) {
    const result: Row[] = [
      {
        key: 'caption',
        kind: 'caption',
        level: 0,
        text: `仅搜索已加载的目录 · ${searchRows.value.length} 项`,
      },
    ]
    return result.concat(searchRows.value)
  }
  const result: Row[] = []
  let lastGroup = ''
  for (const section of props.sections) {
    if (props.showHeaders && section.group && section.group !== lastGroup) {
      lastGroup = section.group
      result.push({ key: `group:${section.group}`, kind: 'group', level: 0, text: section.group })
    }
    if (props.showHeaders) {
      result.push({
        key: `section:${section.key}`,
        kind: 'section',
        level: 0,
        section,
        path: section.basePath,
        open: isExpanded(section, HEADER),
        text: section.label,
        subtitle: section.hint,
      })
    }
    walkSection(section, result)
  }
  return result
})

function toggleSection(section: FileTreeSection) {
  const next = !isExpanded(section, HEADER)
  setExpanded(section, HEADER, next)
  if (next) void store.load(section.ownerId, section.basePath, true)
  emit('open-dir', { ownerId: section.ownerId, path: section.basePath, sectionKey: section.key })
}

function openDir(section: FileTreeSection, path: string) {
  const open = isExpanded(section, path)
  setExpanded(section, path, !open)
  // Expand always refetches: agent/tool writes happen outside the store cache.
  if (!open) void store.load(section.ownerId, path, true)
  emit('open-dir', { ownerId: section.ownerId, path, sectionKey: section.key })
}

function openFile(row: Row) {
  if (!row.section || !row.entry || !row.path) return
  emit('open-file', {
    ownerId: row.section.ownerId,
    path: row.path,
    entry: row.entry,
    sectionKey: row.section.key,
  })
}

function retry(row: Row) {
  if (row.section && row.path) void store.load(row.section.ownerId, row.path, true)
}

function isRowActive(row: Row): boolean {
  if (!row.section) return false
  if (row.kind === 'file') {
    return row.path === props.activeFilePath && row.section.ownerId === props.activeFileOwnerId
  }
  if (row.kind === 'dir') {
    return row.path === props.activePath && row.section.ownerId === props.activeOwnerId
  }
  if (row.kind === 'section') {
    return row.path === props.activePath && row.section.ownerId === props.activeOwnerId
  }
  return false
}

function emitMenu(event: MouseEvent | null, row: Row, trigger?: HTMLElement) {
  if (!row.section || !row.path) return
  const rect = trigger?.getBoundingClientRect()
  const x = rect ? rect.left : event?.clientX || 0
  const y = rect ? rect.bottom + 2 : event?.clientY || 0
  const isFile = row.kind === 'file'
  const index = row.path.lastIndexOf('/')
  emit('menu', {
    x,
    y,
    ownerId: row.section.ownerId,
    path: isFile
      ? index > 0
        ? row.path.slice(0, index)
        : row.section.basePath
      : row.path,
    entry: row.entry || null,
    readOnly: row.section.readOnly === true,
    sectionKey: row.section.key,
  })
}

function activateRow(row: Row) {
  if (row.kind === 'section' && row.section) toggleSection(row.section)
  else if (row.kind === 'dir' && row.section && row.path) openDir(row.section, row.path)
  else if (row.kind === 'file') openFile(row)
  else if (row.kind === 'state' && row.retry) retry(row)
}

function openMore(event: MouseEvent, row: Row) {
  emitMenu(null, row, event.currentTarget as HTMLElement)
}

async function refreshTree(force: boolean) {
  for (const section of props.sections) {
    if (props.showHeaders) setExpanded(section, HEADER, true)
    await store.load(section.ownerId, section.basePath, force)
  }
  const jobs: Promise<void>[] = []
  for (const section of props.sections) {
    for (const key of Object.keys(expanded)) {
      const [sectionKey, path] = key.split('\u0000')
      if (sectionKey !== section.key || path === HEADER || !path) continue
      jobs.push(store.load(section.ownerId, path, force))
    }
  }
  await Promise.all(jobs)
}

watch(
  () => props.refreshKey,
  () => void refreshTree(true),
  { immediate: true },
)

watch(sectionSignature, () => {
  void refreshTree(false)
})

watch(
  () => [props.revealPath, props.revealOwnerId] as const,
  ([path, ownerId]) => {
    if (!path) return
    void reveal(ownerId || '', path)
  },
  { immediate: true },
)

watch(
  () => props.activePath,
  (path) => {
    if (path) void reveal(props.activeOwnerId || '', path)
  },
)

function onRowKeydown(event: KeyboardEvent, row: Row) {
  if (event.key === 'Enter') {
    event.preventDefault()
    if (row.kind === 'dir' && row.section && row.path) openDir(row.section, row.path)
    else if (row.kind === 'file') openFile(row)
    else if (row.kind === 'section' && row.section) toggleSection(row.section)
    else if (row.kind === 'state' && row.retry) retry(row)
    return
  }
  if (event.key === 'ArrowRight' && row.kind === 'dir' && row.section && row.path) {
    event.preventDefault()
    if (!isExpanded(row.section, row.path)) openDir(row.section, row.path)
    return
  }
  if (event.key === 'ArrowLeft' && row.kind === 'dir' && row.section && row.path) {
    event.preventDefault()
    if (isExpanded(row.section, row.path)) openDir(row.section, row.path)
  }
}
</script>

<template>
  <div class="file-tree" role="tree">
    <template v-for="row in rows" :key="row.key">
      <div v-if="row.kind === 'group'" class="tree-group">{{ row.text }}</div>

      <div v-else-if="row.kind === 'caption'" class="tree-caption">{{ row.text }}</div>

      <div v-else-if="row.kind === 'state'" class="tree-state" :class="{ error: row.error }">
        <span class="tree-state-text">{{ row.text }}</span>
        <button v-if="row.retry" type="button" class="tree-retry" @click="retry(row)">重试</button>
      </div>

      <div
        v-else
        class="tree-row"
        :class="{
          active: isRowActive(row),
          file: row.kind === 'file',
          dir: row.kind === 'dir',
          section: row.kind === 'section',
        }"
        role="treeitem"
        tabindex="0"
        :aria-level="row.level + 1"
        :aria-expanded="row.kind === 'dir' || row.kind === 'section' ? row.open : undefined"
        :aria-selected="isRowActive(row)"
        :title="row.subtitle || row.path"
        @keydown="onRowKeydown($event, row)"
        @click="activateRow(row)"
        @dblclick.prevent
        @contextmenu.prevent.stop="emitMenu($event, row)"
      >
        <span
          v-for="index in row.level"
          :key="index"
          class="tree-guide"
          aria-hidden="true"
        />
        <button
          v-if="row.kind === 'dir' || row.kind === 'section'"
          type="button"
          class="tree-caret"
          :class="{ open: row.open }"
          tabindex="-1"
          :aria-label="row.open ? '折叠' : '展开'"
          @click.stop="activateRow(row)"
        >
          <svg viewBox="0 0 12 12" width="10" height="10" aria-hidden="true">
            <path d="M4 2.5 8 6l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
        <span v-else class="tree-caret-space" aria-hidden="true" />

        <FileIcon
          :name="row.kind === 'section' ? row.text : row.entry?.name"
          :type="row.kind === 'section' ? 'directory' : (row.entry?.type || 'file')"
          :open="row.open"
          :size="16"
        />

        <span class="tree-name" :class="{ 'has-subtitle': row.subtitle }">
          <span class="tree-name-text">{{ row.kind === 'section' ? row.text : row.entry?.name }}</span>
          <span v-if="row.subtitle" class="tree-subtitle">{{ row.subtitle }}</span>
        </span>

        <button
          v-if="row.kind !== 'section'"
          type="button"
          class="tree-more"
          tabindex="-1"
          aria-label="更多操作"
          title="更多操作"
          @click.stop="openMore($event, row)"
        >
          <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
            <circle cx="3.5" cy="8" r="1.2" fill="currentColor" />
            <circle cx="8" cy="8" r="1.2" fill="currentColor" />
            <circle cx="12.5" cy="8" r="1.2" fill="currentColor" />
          </svg>
        </button>
      </div>
    </template>

    <p v-if="!rows.length" class="tree-empty">暂无文件</p>
  </div>
</template>

<style scoped>
.file-tree {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
  overflow-y: auto;
  padding: 4px 4px 8px;
  scrollbar-width: thin;
}

.tree-row {
  position: relative;
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 5px;
  height: 32px;
  border-radius: 6px;
  color: var(--text);
  font-size: 12.5px;
  cursor: pointer;
  user-select: none;
}

.tree-row:hover {
  background: var(--hover);
}

.tree-row.active {
  background: var(--el-color-primary-light-9);
  color: var(--accent);
}

.tree-row.active .tree-name-text {
  font-weight: 600;
}

.tree-row:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.tree-row.section {
  margin-top: 2px;
  font-weight: 600;
}

.tree-guide {
  flex: 0 0 16px;
  width: 16px;
  height: 100%;
  border-left: 1px solid var(--border);
  opacity: 0.7;
}

.tree-caret,
.tree-caret-space {
  display: grid;
  flex: 0 0 14px;
  place-items: center;
  width: 14px;
  height: 20px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.tree-caret svg {
  transition: transform 120ms ease;
}

.tree-caret.open svg {
  transform: rotate(90deg);
}

.tree-name {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-width: 0;
  line-height: 1.25;
}

.tree-name.has-subtitle {
  gap: 1px;
}

.tree-name-text {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.tree-subtitle {
  overflow: hidden;
  color: var(--muted);
  font-size: 10.5px;
  font-weight: 400;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.tree-size {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
}

.tree-more {
  display: grid;
  flex: 0 0 22px;
  place-items: center;
  width: 22px;
  height: 22px;
  padding: 0;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  opacity: 0;
  transition: opacity 120ms ease, background-color 120ms ease;
}

.tree-row:hover .tree-more,
.tree-row.active .tree-more,
.tree-more:focus-visible {
  opacity: 1;
}

.tree-more:hover {
  background: var(--border);
  color: var(--text);
}

.tree-group {
  padding: 10px 8px 4px;
  color: var(--muted);
  font-size: 10.5px;
  font-weight: 650;
  letter-spacing: 0.4px;
  text-transform: uppercase;
}

.tree-caption {
  padding: 6px 8px;
  color: var(--muted);
  font-size: 10.5px;
}

.tree-state {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 28px;
  padding: 4px 8px;
  color: var(--muted);
  font-size: 11.5px;
}

.tree-state.error {
  color: var(--danger);
}

.tree-state-text {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.tree-retry {
  flex: 0 0 auto;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--accent);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}

.tree-empty {
  margin: 0;
  padding: 18px 10px;
  color: var(--muted);
  font-size: 12px;
  text-align: center;
}

@media (hover: none) {
  .tree-more {
    opacity: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .tree-caret svg,
  .tree-more {
    transition: none;
  }
}
</style>
