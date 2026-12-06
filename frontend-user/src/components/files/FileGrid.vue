<script setup lang="ts">
import { formatBytes } from '@shared/utils/format'
import FileIcon from './FileIcon.vue'
import { typeLabel } from './fileTypes'
import type { UserFileEntry } from '@own/types'

withDefaults(
  defineProps<{
    entries: UserFileEntry[]
    loading?: boolean
    error?: string
    selectedPath?: string
    emptyText?: string
    hintText?: string
  }>(),
  {
    loading: false,
    error: '',
    selectedPath: '',
    emptyText: '目录为空',
    hintText: '',
  },
)

const emit = defineEmits<{
  open: [entry: UserFileEntry]
  select: [entry: UserFileEntry]
  menu: [payload: { entry: UserFileEntry; x: number; y: number }]
  retry: []
}>()

function openMore(event: MouseEvent, entry: UserFileEntry) {
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
  emit('menu', { entry, x: rect.left, y: rect.bottom + 2 })
}

function onKeydown(event: KeyboardEvent, entry: UserFileEntry) {
  if (event.key !== 'Enter') return
  event.preventDefault()
  emit('open', entry)
}
</script>

<template>
  <div class="file-grid">
    <div v-if="error" class="grid-state error">
      <span>{{ error }}</span>
      <el-button link type="primary" size="small" @click="emit('retry')">重试</el-button>
    </div>

    <div v-else-if="loading" class="grid-state">加载中…</div>

    <div v-else-if="!entries.length" class="grid-state">
      <p>{{ emptyText }}</p>
      <span v-if="hintText" class="grid-hint">{{ hintText }}</span>
    </div>

    <div v-else class="grid-items">
      <div
        v-for="entry in entries"
        :key="entry.path || entry.name"
        class="grid-item"
        :class="{ selected: entry.path === selectedPath }"
        tabindex="0"
        role="button"
        :title="entry.name"
        @click="emit('select', entry)"
        @dblclick.prevent="emit('open', entry)"
        @keydown="onKeydown($event, entry)"
        @contextmenu.prevent.stop="
          emit('menu', { entry, x: $event.clientX, y: $event.clientY })
        "
      >
        <span class="grid-icon">
          <FileIcon :name="entry.name" :type="entry.type" :size="30" />
        </span>
        <span class="grid-name">{{ entry.name }}</span>
        <span class="grid-meta">
          {{ entry.type === 'file' ? formatBytes(entry.size) : '文件夹' }}
          · {{ entry.type === 'file' ? typeLabel(entry.name, entry.type).split(' · ')[0] : '目录' }}
        </span>
        <button
          type="button"
          class="grid-more"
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
      </div>
    </div>
  </div>
</template>

<style scoped>
.file-grid {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
}

.grid-items {
  display: grid;
  flex: 1 1 auto;
  grid-template-columns: repeat(auto-fill, minmax(132px, 1fr));
  gap: 8px;
  align-content: start;
  min-height: 0;
  padding: 12px;
  overflow-y: auto;
  scrollbar-width: thin;
}

.grid-item {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 5px;
  min-width: 0;
  padding: 12px 8px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg);
  text-align: center;
  cursor: default;
  user-select: none;
}

.grid-item:hover {
  background: var(--hover);
}

.grid-item.selected {
  border-color: var(--el-color-primary-light-5);
  background: var(--el-color-primary-light-9);
}

.grid-item:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.grid-icon {
  display: grid;
  place-items: center;
  width: 38px;
  height: 38px;
}

.grid-name {
  display: -webkit-box;
  width: 100%;
  overflow: hidden;
  color: var(--text);
  font-size: 12px;
  line-height: 1.35;
  overflow-wrap: anywhere;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.grid-meta {
  width: 100%;
  overflow: hidden;
  color: var(--muted);
  font-size: 10.5px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.grid-more {
  position: absolute;
  top: 4px;
  right: 4px;
  display: grid;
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

.grid-item:hover .grid-more,
.grid-item.selected .grid-more,
.grid-more:focus-visible {
  opacity: 1;
}

.grid-more:hover {
  background: var(--border);
  color: var(--text);
}

.grid-state {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 32px;
  color: var(--muted);
  font-size: 12.5px;
  text-align: center;
}

.grid-state p {
  margin: 0;
}

.grid-state.error {
  color: var(--danger);
}

.grid-hint {
  color: var(--placeholder);
  font-size: 11.5px;
}

@media (hover: none) {
  .grid-more {
    opacity: 1;
  }
}
</style>
