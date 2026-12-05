<script setup lang="ts">
import { computed } from 'vue'
import { ChatDotRound, Refresh } from '@element-plus/icons-vue'
import type { SessionItem } from '@own/types'

const props = withDefaults(
  defineProps<{
    sessions: SessionItem[]
    activeSessionId?: string
    loading?: boolean
    error?: string
    query?: string
  }>(),
  {
    activeSessionId: '',
    loading: false,
    error: '',
    query: '',
  },
)

const emit = defineEmits<{
  'select-session': [id: string]
  refresh: []
}>()

type GroupKey = 'today' | 'yesterday' | 'week' | 'earlier'

interface SessionGroup {
  key: GroupKey
  label: string
  sessions: SessionItem[]
}

const GROUP_ORDER: ReadonlyArray<{ key: GroupKey; label: string }> = [
  { key: 'today', label: '今天' },
  { key: 'yesterday', label: '昨天' },
  { key: 'week', label: '过去七天' },
  { key: 'earlier', label: '更早' },
]

function timestampOf(value: string): number {
  const parsed = Date.parse(value)
  return Number.isNaN(parsed) ? Number.MIN_SAFE_INTEGER : parsed
}

function startOfDay(now: Date, offsetDays: number): number {
  // Calendar arithmetic instead of millisecond subtraction keeps day
  // boundaries correct across DST transitions.
  return new Date(now.getFullYear(), now.getMonth(), now.getDate() + offsetDays).getTime()
}

const groups = computed<SessionGroup[]>(() => {
  const keyword = props.query.trim().toLowerCase()
  const now = new Date()
  const todayStart = startOfDay(now, 0)
  const yesterdayStart = startOfDay(now, -1)
  const weekStart = startOfDay(now, -6)

  const buckets: Record<GroupKey, SessionItem[]> = {
    today: [],
    yesterday: [],
    week: [],
    earlier: [],
  }

  for (const session of props.sessions) {
    const title = (session.title || '未命名会话').toLowerCase()
    if (keyword && !title.includes(keyword)) continue

    const updated = timestampOf(session.updated_at)
    if (updated >= todayStart) buckets.today.push(session)
    else if (updated >= yesterdayStart) buckets.yesterday.push(session)
    else if (updated >= weekStart) buckets.week.push(session)
    else buckets.earlier.push(session)
  }

  const result: SessionGroup[] = []
  for (const { key, label } of GROUP_ORDER) {
    const bucket = buckets[key]
    if (!bucket.length) continue
    bucket.sort((a, b) => timestampOf(b.updated_at) - timestampOf(a.updated_at))
    result.push({ key, label, sessions: bucket })
  }
  return result
})

const hasSessions = computed(() => props.sessions.length > 0)
const isFiltering = computed(() => props.query.trim().length > 0)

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
  const active = session.id === props.activeSessionId ? '，当前会话' : ''
  return `${titleOf(session)}${when ? `，${when}` : ''}${active}`
}
</script>

<template>
  <nav class="session-list" aria-label="会话列表">
    <div
      v-if="loading && !hasSessions"
      class="session-loading"
      role="status"
      aria-live="polite"
    >
      <span class="sr-only">正在加载会话</span>
      <span v-for="row in 4" :key="row" class="skeleton-row" aria-hidden="true" />
    </div>
    <div v-else-if="loading" class="session-refreshing" role="status" aria-live="polite">
      <el-icon class="spin" aria-hidden="true"><Refresh /></el-icon>
      <span>正在刷新会话</span>
    </div>

    <div v-if="error" class="session-error" role="alert">
      <p class="session-error-text">{{ error }}</p>
      <button type="button" class="session-retry" title="重新加载会话" @click="emit('refresh')">
        <el-icon aria-hidden="true"><Refresh /></el-icon>
        <span>重试</span>
      </button>
    </div>

    <template v-if="!loading || hasSessions">
      <div
        v-for="group in groups"
        :key="group.key"
        class="session-group"
        role="group"
        :aria-label="group.label"
      >
        <div class="session-group-title">{{ group.label }}</div>
        <button
          v-for="session in group.sessions"
          :key="session.id"
          type="button"
          class="session-item"
          :class="{ active: session.id === activeSessionId }"
          :aria-current="session.id === activeSessionId ? 'page' : undefined"
          :aria-label="ariaLabel(session)"
          :title="fullTime(session.updated_at)"
          @click="emit('select-session', session.id)"
        >
          <span class="session-title">{{ titleOf(session) }}</span>
          <span class="session-time" aria-hidden="true">{{ timeLabel(session.updated_at) }}</span>
        </button>
      </div>

      <div v-if="!loading && !groups.length && !error" class="session-empty">
        <el-icon class="empty-icon" aria-hidden="true"><ChatDotRound /></el-icon>
        <p class="empty-title">{{ isFiltering ? '没有匹配的会话' : '还没有对话' }}</p>
        <p class="empty-hint">
          {{ isFiltering ? '换个关键词试试。' : '点击上方「新建对话」，或发送第一条消息开始。' }}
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
  gap: 10px;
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

.session-group {
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.session-group-title {
  padding: 6px 8px 4px;
  font-size: 12px;
  font-weight: 500;
  line-height: 1.4;
  letter-spacing: 0.02em;
  color: var(--muted);
}

.session-item {
  position: relative;
  display: flex;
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
  outline-offset: 2px;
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

@media (prefers-reduced-motion: reduce) {
  .session-item,
  .session-time,
  .session-retry {
    transition: none;
  }

  .skeleton-row,
  .spin {
    animation: none;
  }
}
</style>
