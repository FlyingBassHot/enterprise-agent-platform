<script setup lang="ts">
import { ref } from 'vue'
import { formatBytes, formatDate } from '@shared/utils/format'
import FileIcon from './FileIcon.vue'
import { typeLabel } from './fileTypes'
import type { FileSort } from './fileView'
import type { UserFileEntry } from '@own/types'

const props = withDefaults(
  defineProps<{
    entries: UserFileEntry[]
    loading?: boolean
    error?: string
    selectedPath?: string
    sort?: FileSort
    emptyText?: string
    hintText?: string
  }>(),
  {
    loading: false,
    error: '',
    selectedPath: '',
    sort: () => ({ field: 'name', order: 'asc' }),
    emptyText: '目录为空',
    hintText: '',
  },
)

const emit = defineEmits<{
  open: [entry: UserFileEntry]
  select: [entry: UserFileEntry]
  menu: [payload: { entry: UserFileEntry; x: number; y: number }]
  sort: [field: FileSort['field']]
  retry: []
}>()

const listRef = ref<HTMLElement | null>(null)

function sortMark(field: FileSort['field']): string {
  if (props.sort.field !== field) return ''
  return props.sort.order === 'asc' ? '↑' : '↓'
}

function openMore(event: MouseEvent, entry: UserFileEntry) {
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
  emit('menu', { entry, x: rect.left, y: rect.bottom + 2 })
}

function onRowKeydown(event: KeyboardEvent, entry: UserFileEntry) {
  if (event.key === 'Enter') {
    event.preventDefault()
    emit('open', entry)
    return
  }
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
  event.preventDefault()
  const rows = Array.from(listRef.value?.querySelectorAll<HTMLElement>('.file-row') || [])
  const index = rows.indexOf(event.currentTarget as HTMLElement)
  const next = event.key === 'ArrowDown' ? index + 1 : index - 1
  rows[next]?.focus()
}
</script>

<template>
  <div class="file-list">
    <div class="file-list-head" role="row">
      <button
        type="button"
        class="col-name sortable"
        :aria-sort="sort.field === 'name' ? (sort.order === 'asc' ? 'ascending' : 'descending') : 'none'"
        @click="emit('sort', 'name')"
      >
        名称 <span class="sort-mark">{{ sortMark('name') }}</span>
      </button>
      <button
        type="button"
        class="col-size sortable"
        :aria-sort="sort.field === 'size' ? (sort.order === 'asc' ? 'ascending' : 'descending') : 'none'"
        @click="emit('sort', 'size')"
      >
        大小 <span class="sort-mark">{{ sortMark('size') }}</span>
      </button>
      <button
        type="button"
        class="col-time sortable"
        :aria-sort="sort.field === 'time' ? (sort.order === 'asc' ? 'ascending' : 'descending') : 'none'"
        @click="emit('sort', 'time')"
      >
        修改时间 <span class="sort-mark">{{ sortMark('time') }}</span>
      </button>
      <span class="col-more" aria-hidden="true" />
    </div>

    <div ref="listRef" class="file-list-body" role="rowgroup">
      <div v-if="error" class="list-state error">
        <span>{{ error }}</span>
        <el-button link type="primary" size="small" @click="emit('retry')">重试</el-button>
      </div>

      <div v-else-if="loading" class="list-state">加载中…</div>

      <div v-else-if="!entries.length" class="list-state">
        <p>{{ emptyText }}</p>
        <span v-if="hintText" class="list-hint">{{ hintText }}</span>
      </div>

      <template v-else>
        <div
          v-for="entry in entries"
          :key="entry.path || entry.name"
          class="file-row"
          :class="{ selected: entry.path === selectedPath }"
          role="row"
          tabindex="0"
          @click="emit('select', entry)"
          @dblclick.prevent="emit('open', entry)"
          @keydown="onRowKeydown($event, entry)"
          @contextmenu.prevent.stop="
            emit('menu', { entry, x: $event.clientX, y: $event.clientY })
          "
        >
          <span class="col-name">
            <FileIcon :name="entry.name" :type="entry.type" :size="17" />
            <span class="entry-name" :title="entry.name">{{ entry.name }}</span>
            <span class="entry-type">{{ typeLabel(entry.name, entry.type) }}</span>
          </span>
          <span class="col-size muted">{{ entry.type === 'file' ? formatBytes(entry.size) : '—' }}</span>
          <span class="col-time muted">{{ formatDate(entry.modified_at) }}</span>
          <span class="col-more">
            <button
              type="button"
              class="row-more"
              aria-label="更多操作"
              title="更多操作"
              @click.stop="openMore($event, entry)"
            >
              <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                <circle cx="3.5" cy="8" r="1.2" fill="currentColor" />
                <circle cx="8" cy="8" r="1.2" fill="currentColor" />
                <circle cx="12.5" cy="8" r="1.2" fill="currentColor" />
              </svg>
            </button>
          </span>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.file-list {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
}

.file-list-head,
.file-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 88px 150px 34px;
  align-items: center;
  gap: 8px;
  padding: 0 12px;
}

.file-list-head {
  flex: 0 0 auto;
  height: 34px;
  border-bottom: 1px solid var(--border);
  color: var(--muted);
  font-size: 11.5px;
}

.sortable {
  display: flex;
  align-items: center;
  gap: 3px;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 11.5px;
  text-align: left;
  cursor: pointer;
}

.sortable:hover {
  color: var(--text);
}

.col-name.sortable {
  justify-self: start;
}

.col-size,
.col-time {
  overflow: hidden;
  font-size: 11.5px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.col-more {
  display: grid;
  place-items: center;
  width: 34px;
}

.sort-mark {
  color: var(--accent);
}

.file-list-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  scrollbar-width: thin;
}

.file-row {
  height: 46px;
  border-bottom: 1px solid var(--border);
  cursor: default;
  user-select: none;
}

.file-row:hover {
  background: var(--hover);
}

.file-row.selected {
  background: var(--el-color-primary-light-9);
}

.file-row:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.file-row .col-name {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.entry-name {
  overflow: hidden;
  font-size: 13px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.entry-type {
  flex: 0 0 auto;
  overflow: hidden;
  max-width: 40%;
  color: var(--placeholder);
  font-size: 10.5px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.row-more {
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  padding: 0;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  opacity: 0;
  transition: opacity 120ms ease, background-color 120ms ease;
}

.file-row:hover .row-more,
.file-row.selected .row-more,
.file-row:focus-within .row-more {
  opacity: 1;
}

.row-more:hover {
  background: var(--border);
  color: var(--text);
}

.list-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 180px;
  padding: 24px;
  color: var(--muted);
  font-size: 12.5px;
  text-align: center;
}

.list-state p {
  margin: 0;
}

.list-state.error {
  color: var(--danger);
}

.list-hint {
  color: var(--placeholder);
  font-size: 11.5px;
}

.muted {
  color: var(--muted);
}

@media (max-width: 780px) {
  .file-list-head,
  .file-row {
    grid-template-columns: minmax(0, 1fr) 80px 34px;
  }

  .col-time {
    display: none;
  }
}

@media (max-width: 560px) {
  .file-list-head,
  .file-row {
    grid-template-columns: minmax(0, 1fr) 34px;
  }

  .col-size {
    display: none;
  }

  .entry-type {
    display: none;
  }
}

@media (hover: none) {
  .row-more {
    opacity: 1;
  }
}
</style>
