<script setup lang="ts">
import { computed, ref } from 'vue'
import { ChatDotRound, Delete, Folder, FolderOpened, Plus, Refresh } from '@element-plus/icons-vue'
import type { SessionItem, WorkspaceSessionGroup } from '@own/types'

const props = withDefaults(
  defineProps<{
    groups?: WorkspaceSessionGroup[]
    activeSessionId?: string
    activeWorkspacePath?: string
    loading?: boolean
    error?: string
    query?: string
    /** 64px icon rail: workspace icons and session dots only. */
    rail?: boolean
  }>(),
  {
    groups: () => [],
    activeSessionId: '',
    activeWorkspacePath: '',
    loading: false,
    error: '',
    query: '',
    rail: false,
  },
)

const emit = defineEmits<{
  'select-session': [id: string]
  'select-workspace': [path: string]
  'new-chat-in-workspace': [path: string]
  'remove-workspace': [path: string]
  'delete-session': [id: string]
  refresh: []
}>()

const collapsed = ref<Record<string, boolean>>({})

const isFiltering = computed(() => props.query.trim().length > 0)

const visibleGroups = computed<WorkspaceSessionGroup[]>(() => {
  const keyword = props.query.trim().toLowerCase()
  if (!keyword) return props.groups
  return props.groups
    .map((group) => ({
      ...group,
      sessions: group.sessions.filter((session) =>
        titleOf(session).toLowerCase().includes(keyword),
      ),
    }))
    .filter((group) => group.sessions.length > 0)
})

const hasSessions = computed(() =>
  props.groups.some((group) => group.sessions.length > 0),
)
const visibleCount = computed(() =>
  visibleGroups.value.reduce((total, group) => total + group.sessions.length, 0),
)

function isCollapsed(path: string): boolean {
  return !isFiltering.value && collapsed.value[path] === true
}

function toggle(path: string) {
  const next = { ...collapsed.value }
  if (next[path]) delete next[path]
  else next[path] = true
  collapsed.value = next
}

function expand(path: string) {
  if (!collapsed.value[path]) return
  const next = { ...collapsed.value }
  delete next[path]
  collapsed.value = next
}

function selectGroup(group: WorkspaceSessionGroup) {
  expand(group.path)
  emit('select-workspace', group.path)
}

function selectSession(session: SessionItem) {
  emit('select-session', session.id)
}

type StatusTone = 'running' | 'queued' | 'waiting' | 'failed' | 'completed' | 'cancelled' | 'neutral'

const STATUS_TEXT: Record<StatusTone, string> = {
  running: '运行中',
  queued: '排队中',
  waiting: '等待审批',
  failed: '失败',
  completed: '已完成',
  cancelled: '已取消',
  neutral: '',
}

const STATUS_ALIASES: Record<string, StatusTone> = {
  running: 'running',
  in_progress: 'running',
  processing: 'running',
  active: 'running',
  queued: 'queued',
  pending: 'queued',
  scheduled: 'queued',
  waiting: 'waiting',
  waiting_approval: 'waiting',
  waiting_for_approval: 'waiting',
  awaiting_approval: 'waiting',
  failed: 'failed',
  error: 'failed',
  completed: 'completed',
  done: 'completed',
  succeeded: 'completed',
  success: 'completed',
  cancelled: 'cancelled',
  canceled: 'cancelled',
  aborted: 'cancelled',
}

function statusTone(session: SessionItem): StatusTone | '' {
  const raw = session.status?.trim().toLowerCase()
  if (!raw) return ''
  return STATUS_ALIASES[raw] ?? 'neutral'
}

function statusText(session: SessionItem): string {
  const tone = statusTone(session)
  if (!tone) return ''
  return STATUS_TEXT[tone] || (session.status ?? '').trim()
}

function pad(value: number): string {
  return String(value).padStart(2, '0')
}

function titleOf(session: SessionItem): string {
  return session.title || '未命名会话'
}

function isSameDay(a: Date, b: Date): boolean {
  return (
    a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate()
  )
}

function timeLabel(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  const now = new Date()
  if (isSameDay(date, now)) return `${pad(date.getHours())}:${pad(date.getMinutes())}`
  if (date.getFullYear() === now.getFullYear()) {
    return `${date.getMonth() + 1}月${date.getDate()}日`
  }
  return `${date.getFullYear()}/${date.getMonth() + 1}/${date.getDate()}`
}

function fullTime(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return `${date.getFullYear()}/${pad(date.getMonth() + 1)}/${pad(date.getDate())} ${pad(
    date.getHours(),
  )}:${pad(date.getMinutes())}`
}

function ariaLabel(session: SessionItem): string {
  const when = fullTime(session.updated_at)
  const status = statusText(session)
  const active = session.id === props.activeSessionId ? '，当前会话' : ''
  return `${titleOf(session)}${when ? `，${when}` : ''}${status ? `，${status}` : ''}${active}`
}

function sessionTitle(session: SessionItem): string {
  const when = fullTime(session.updated_at)
  const status = statusText(session)
  return [titleOf(session), status, when].filter(Boolean).join(' · ')
}
</script>

<template>
  <nav class="session-list" :class="{ 'is-rail': rail }" aria-label="工作区与会话列表">
    <div
      v-if="loading && !hasSessions"
      class="session-loading"
      role="status"
      aria-live="polite"
    >
      <span class="sr-only">正在加载会话</span>
      <span v-for="row in 4" :key="row" class="skeleton-row" aria-hidden="true" />
    </div>
    <div v-else-if="loading && !rail" class="session-refreshing" role="status" aria-live="polite">
      <el-icon class="spin" aria-hidden="true"><Refresh /></el-icon>
      <span>正在刷新会话</span>
    </div>

    <div v-if="error && !rail" class="session-error" role="alert">
      <p class="session-error-text">{{ error }}</p>
      <button type="button" class="session-retry" title="重新加载会话" @click="emit('refresh')">
        <el-icon aria-hidden="true"><Refresh /></el-icon>
        <span>重试</span>
      </button>
    </div>

    <template v-if="!loading || hasSessions">
      <div
        v-for="group in visibleGroups"
        :key="group.path || '__root__'"
        class="ws-group"
        role="group"
        :aria-label="group.label"
      >
        <div v-if="rail" class="ws-rail">
          <button
            type="button"
            class="ws-rail-button"
            :class="{ active: group.path === activeWorkspacePath }"
            :title="group.label"
            :aria-label="`工作区 ${group.label}`"
            @click="selectGroup(group)"
          >
            <el-icon aria-hidden="true">
              <FolderOpened v-if="!isCollapsed(group.path)" />
              <Folder v-else />
            </el-icon>
          </button>
        </div>

        <div v-else class="ws-head" :class="{ active: group.path === activeWorkspacePath }">
          <button
            type="button"
            class="ws-caret"
            :class="{ open: !isCollapsed(group.path) }"
            :aria-label="isCollapsed(group.path) ? '展开工作区' : '折叠工作区'"
            :aria-expanded="!isCollapsed(group.path)"
            @click="toggle(group.path)"
          >
            <svg viewBox="0 0 12 12" width="10" height="10" aria-hidden="true">
              <path d="M4 2.5 8 6l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
          <button
            type="button"
            class="ws-name"
            :title="group.label"
            @click="selectGroup(group)"
          >
            <el-icon class="ws-icon" aria-hidden="true">
              <FolderOpened v-if="!isCollapsed(group.path)" />
              <Folder v-else />
            </el-icon>
            <span class="ws-label">{{ group.label }}</span>
            <span v-if="!group.path" class="ws-default">默认</span>
            <span class="ws-count" aria-hidden="true">{{ group.sessions.length }}</span>
          </button>
          <button
            type="button"
            class="ws-action"
            title="在此工作区新建会话"
            :aria-label="`在 ${group.label} 新建会话`"
            @click.stop="emit('new-chat-in-workspace', group.path)"
          >
            <el-icon aria-hidden="true"><Plus /></el-icon>
          </button>
          <button
            v-if="group.removable"
            type="button"
            class="ws-action ws-remove"
            title="从侧栏移除工作区（不删除文件）"
            :aria-label="`从侧栏移除 ${group.label}`"
            @click.stop="emit('remove-workspace', group.path)"
          >
            <el-icon aria-hidden="true"><Delete /></el-icon>
          </button>
        </div>

        <div v-show="!isCollapsed(group.path)" class="ws-body">
          <div
            v-for="session in group.sessions"
            :key="session.id"
            class="session-item"
            :class="{ active: session.id === activeSessionId }"
            role="button"
            tabindex="0"
            :aria-current="session.id === activeSessionId ? 'page' : undefined"
            :aria-label="ariaLabel(session)"
            :title="rail ? sessionTitle(session) : fullTime(session.updated_at)"
            @click="selectSession(session)"
            @keydown.enter.prevent="selectSession(session)"
            @keydown.space.prevent="selectSession(session)"
          >
            <span
              v-if="rail"
              class="rail-dot"
              :class="statusTone(session) ? `status-${statusTone(session)}` : 'status-none'"
              aria-hidden="true"
            />
            <template v-else>
              <span
                v-if="statusTone(session)"
                class="session-status-dot"
                :class="`status-${statusTone(session)}`"
                aria-hidden="true"
              />
              <span class="session-title">{{ titleOf(session) }}</span>
              <span class="session-time" aria-hidden="true">{{ timeLabel(session.updated_at) }}</span>
              <button
                type="button"
                class="session-delete"
                title="删除会话"
                :aria-label="`删除会话 ${titleOf(session)}`"
                @click.stop="emit('delete-session', session.id)"
                @keydown.stop
              >
                <el-icon aria-hidden="true"><Delete /></el-icon>
              </button>
            </template>
          </div>
          <p v-if="!group.sessions.length && !rail" class="ws-empty">暂无会话</p>
        </div>
      </div>

      <div v-if="!rail && !loading && !visibleCount && !error" class="session-empty">
        <el-icon class="empty-icon" aria-hidden="true"><ChatDotRound /></el-icon>
        <p class="empty-title">{{ isFiltering ? '没有匹配的会话' : '还没有对话' }}</p>
        <p class="empty-hint">
          {{ isFiltering ? '换个关键词试试。' : '点击「新建对话」，或发送第一条消息开始。' }}
        </p>
      </div>
    </template>
  </nav>
</template>

<style scoped>
.session-list {
  flex: 1 1 auto;
  min-height: 0;
  overflow-x: hidden;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 2px 8px 12px;
  scrollbar-width: thin;
  scrollbar-color: #d5dae3 transparent;
}

.session-list::-webkit-scrollbar {
  width: 6px;
}

.session-list::-webkit-scrollbar-thumb {
  background: #d5dae3;
  border-radius: 999px;
}

.session-list::-webkit-scrollbar-track {
  background: transparent;
}

.ws-group {
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.ws-head {
  display: flex;
  align-items: center;
  gap: 1px;
  min-width: 0;
  padding: 1px 0;
}

.ws-caret {
  display: grid;
  flex: 0 0 18px;
  place-items: center;
  width: 18px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.ws-caret svg {
  transition: transform 120ms ease;
}

.ws-caret.open svg {
  transform: rotate(90deg);
}

.ws-caret:hover {
  color: var(--text);
}

.ws-name {
  display: flex;
  flex: 1 1 auto;
  align-items: center;
  gap: 6px;
  min-width: 0;
  min-height: 28px;
  padding: 0 5px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text);
  font-family: inherit;
  font-size: 12.5px;
  font-weight: 600;
  text-align: left;
  cursor: pointer;
}

.ws-name:hover {
  background: var(--hover);
}

.ws-head.active .ws-name {
  background: var(--el-color-primary-light-9);
  color: var(--accent);
}

.ws-icon {
  flex: 0 0 auto;
  color: #d97706;
  font-size: 15px;
}

.ws-head.active .ws-icon {
  color: var(--accent);
}

.ws-label {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.ws-default {
  flex: 0 0 auto;
  padding: 0 5px;
  border: 1px solid var(--border);
  border-radius: 999px;
  color: var(--muted);
  font-size: 9.5px;
  font-weight: 500;
  line-height: 15px;
}

.ws-count {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 10.5px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}

.ws-action {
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
  transition: opacity 120ms ease, background-color 120ms ease, color 120ms ease;
}

.ws-head:hover .ws-action,
.ws-action:focus-visible {
  opacity: 1;
}

.ws-action:hover {
  background: var(--border);
  color: var(--text);
}

.ws-remove:hover {
  color: var(--danger);
}

.ws-body {
  display: flex;
  flex-direction: column;
  gap: 1px;
  padding-left: 19px;
}

.ws-empty {
  margin: 0;
  padding: 4px 8px 6px;
  color: var(--muted);
  font-size: 11.5px;
}

.session-item {
  position: relative;
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  width: 100%;
  min-height: 34px;
  padding: 0 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text);
  font-family: inherit;
  font-size: 13.5px;
  line-height: 1.4;
  text-align: left;
  cursor: pointer;
  transition:
    background-color 140ms ease,
    border-color 140ms ease;
}

.session-item:hover {
  background: var(--hover);
}

.session-item.active {
  background: var(--surface);
}

.session-item.active:hover {
  background: var(--hover);
}

.session-item:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.session-status-dot {
  flex: 0 0 auto;
  width: 7px;
  height: 7px;
  margin-right: 7px;
  border-radius: 50%;
  background: var(--muted);
}

.status-running {
  background: var(--accent);
}

.status-queued {
  background: var(--warning, #f59e0b);
}

.status-waiting {
  background: var(--muted);
}

.status-failed {
  background: var(--danger, #ef4444);
}

.status-completed {
  background: var(--success, #22c55e);
}

.status-cancelled,
.status-none,
.status-neutral {
  background: var(--placeholder, var(--muted));
}

.session-title {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.session-time {
  position: absolute;
  top: 50%;
  right: 8px;
  padding: 0 4px;
  border-radius: 4px;
  background: var(--sidebar);
  color: var(--muted);
  font-size: 11px;
  line-height: 18px;
  white-space: nowrap;
  opacity: 0;
  transform: translateY(-50%);
  pointer-events: none;
  transition: opacity 140ms ease;
}

.session-item:hover .session-time,
.session-item:focus-visible .session-time {
  opacity: 1;
}

.session-item:hover .session-time {
  background: var(--hover);
}

.session-item.active .session-time {
  background: var(--surface);
}

.session-item.active:hover .session-time {
  background: var(--hover);
}

.session-delete {
  display: grid;
  flex: 0 0 24px;
  place-items: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  opacity: 0;
  transition: opacity 120ms ease, background-color 120ms ease, color 120ms ease;
}

.session-item:hover .session-delete,
.session-item.active .session-delete,
.session-delete:focus-visible {
  opacity: 1;
}

.session-delete:hover {
  background: var(--border);
  color: var(--danger);
}

.session-item:hover .session-time {
  right: 34px;
}

.session-list.is-rail {
  align-items: center;
  gap: 8px;
  padding: 2px 0 8px;
}

.ws-rail {
  display: grid;
  place-items: center;
  width: 100%;
}

.ws-rail-button {
  display: grid;
  place-items: center;
  width: 36px;
  height: 32px;
  padding: 0;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.ws-rail-button .el-icon {
  color: #d97706;
  font-size: 17px;
}

.ws-rail-button:hover {
  background: var(--hover);
}

.ws-rail-button.active {
  background: var(--hover);
  box-shadow: inset 0 0 0 1px var(--border);
}

.session-list.is-rail .ws-body {
  align-items: center;
  padding-left: 0;
}

.session-list.is-rail .session-item {
  justify-content: center;
  width: 36px;
  min-height: 22px;
  padding: 0;
}

.session-list.is-rail .rail-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.session-list.is-rail .session-item.active {
  background: var(--hover);
  box-shadow: inset 0 0 0 1px var(--border);
}

.session-loading {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 0;
}

.skeleton-row {
  display: block;
  height: 32px;
  border-radius: var(--radius-sm);
  background: var(--surface);
  animation: skeleton-pulse 1.2s ease-in-out infinite;
}

.skeleton-row:nth-child(odd) {
  width: 92%;
}

@keyframes skeleton-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.55;
  }
}

.session-refreshing {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  font-size: 12px;
  color: var(--muted);
}

.spin {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

.session-error {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  padding: 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg);
}

.session-error-text {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--danger);
  word-break: break-word;
}

.session-retry {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 28px;
  padding: 0 8px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg);
  color: var(--text);
  font-family: inherit;
  font-size: 12px;
  cursor: pointer;
  transition: background-color 140ms ease;
}

.session-retry:hover {
  background: var(--surface);
}

.session-retry:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.session-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 28px 14px;
  text-align: center;
}

.empty-icon {
  margin-bottom: 4px;
  font-size: 26px;
  color: var(--placeholder);
}

.empty-title {
  margin: 0;
  font-size: 13px;
  font-weight: 500;
  color: var(--text);
}

.empty-hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--muted);
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

@media (hover: none) {
  .ws-action,
  .session-delete {
    opacity: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .session-item,
  .session-time,
  .session-retry,
  .ws-caret svg,
  .ws-action,
  .session-delete {
    transition: none;
  }

  .skeleton-row,
  .spin {
    animation: none;
  }
}
</style>
