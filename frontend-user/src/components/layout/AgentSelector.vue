<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import type { AgentView } from '@own/types'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    agents: AgentView[]
    activeId?: string
    loading?: boolean
    error?: string
  }>(),
  { activeId: '', loading: false, error: '' },
)

const emit = defineEmits<{
  'update:modelValue': [v: boolean]
  select: [id: string]
}>()

const overlayRef = ref<HTMLElement | null>(null)
const focusedIndex = ref(0)
const optionRefs: HTMLButtonElement[] = []
let lastFocused: HTMLElement | null = null
let previousOverflow = ''
let locked = false

const activeIndex = computed(() => props.agents.findIndex((agent) => agent.id === props.activeId))

function agentName(agent: AgentView): string {
  return agent.displayName || agent.name || '未知'
}

function initials(agent: AgentView): string {
  return agentName(agent).slice(0, 1).toUpperCase()
}

function runningText(agent: AgentView): string {
  if (!agent.metricsKnown || agent.running === null) return '未知'
  return agent.maxConcurrency !== null ? `${agent.running}/${agent.maxConcurrency}` : `${agent.running}`
}

function queueText(agent: AgentView): string {
  if (!agent.metricsKnown || agent.queued === null) return '未知'
  return agent.maxQueueSize !== null ? `${agent.queued}/${agent.maxQueueSize}` : `${agent.queued}`
}

function durationText(agent: AgentView): string {
  const ms = agent.avgDurationMs
  if (!agent.metricsKnown || ms === null) return '未知'
  if (ms < 1000) return `${Math.round(ms)} ms`
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`
  const minutes = Math.floor(ms / 60000)
  const seconds = Math.round((ms % 60000) / 1000)
  return `${minutes}m ${seconds}s`
}

function successText(agent: AgentView): string {
  if (!agent.metricsKnown || agent.successRate === null) return '未知'
  return `${agent.successRate.toFixed(1)}%`
}

function utilizationText(agent: AgentView): string {
  if (!agent.metricsKnown || agent.utilization === null) return '未知'
  return `${agent.utilization.toFixed(0)}%`
}

function utilizationWidth(agent: AgentView): string | null {
  if (!agent.metricsKnown || agent.utilization === null) return null
  const value = Math.min(100, Math.max(0, agent.utilization))
  return `${value}%`
}

function setOptionRef(el: unknown, index: number): void {
  if (el instanceof HTMLButtonElement) optionRefs[index] = el
}

function close(): void {
  if (props.modelValue) emit('update:modelValue', false)
}

function choose(agent: AgentView): void {
  emit('select', agent.id)
  close()
}

function onOptionFocus(index: number): void {
  focusedIndex.value = index
}

function focusOption(index: number): void {
  focusedIndex.value = index
  void nextTick(() => optionRefs[index]?.focus())
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' || props.loading || !props.agents.length) return
  const count = props.agents.length
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    const step = event.key === 'ArrowDown' ? 1 : -1
    focusOption((focusedIndex.value + step + count) % count)
  } else if (event.key === 'Home') {
    event.preventDefault()
    focusOption(0)
  } else if (event.key === 'End') {
    event.preventDefault()
    focusOption(count - 1)
  }
}

function onDocumentKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && props.modelValue) {
    event.preventDefault()
    close()
  }
}

function lockScroll(): void {
  if (locked) return
  previousOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
  locked = true
}

function unlockScroll(): void {
  if (!locked) return
  document.body.style.overflow = previousOverflow
  locked = false
}

watch(
  () => props.modelValue,
  async (open) => {
    if (open) {
      lastFocused = document.activeElement instanceof HTMLElement ? document.activeElement : null
      focusedIndex.value = activeIndex.value >= 0 ? activeIndex.value : 0
      lockScroll()
      document.addEventListener('keydown', onDocumentKeydown)
      await nextTick()
      overlayRef.value?.focus()
    } else {
      document.removeEventListener('keydown', onDocumentKeydown)
      unlockScroll()
      if (lastFocused?.isConnected) lastFocused.focus()
      lastFocused = null
    }
  },
)

watch(
  () => props.agents.length,
  (count) => {
    if (!count) {
      focusedIndex.value = 0
    } else if (focusedIndex.value > count - 1) {
      focusedIndex.value = count - 1
    }
  },
)

onBeforeUnmount(() => {
  document.removeEventListener('keydown', onDocumentKeydown)
  unlockScroll()
})
</script>

<template>
  <Teleport to="body">
    <div
      v-if="modelValue"
      ref="overlayRef"
      class="selector-overlay"
      tabindex="-1"
      @click.self="close"
      @keydown="onKeydown"
    >
      <section
        class="selector-panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="agent-selector-title"
      >
        <header class="panel-head">
          <div class="panel-heading">
            <h2 id="agent-selector-title">选择 Agent 实例</h2>
            <p>切换后当前会话将使用所选实例。</p>
          </div>
          <button class="close-btn" type="button" aria-label="关闭" @click="close">
            <svg
              viewBox="0 0 24 24"
              width="18"
              height="18"
              fill="none"
              stroke="currentColor"
              stroke-width="1.8"
              stroke-linecap="round"
              aria-hidden="true"
            >
              <path d="M6 6l12 12M18 6 6 18" />
            </svg>
          </button>
        </header>

        <div v-if="error" class="error-banner" role="alert">{{ error }}</div>

        <div class="panel-body">
          <div v-if="loading" class="skeleton" role="status" aria-label="正在加载 Agent 实例">
            <div v-for="index in 3" :key="index" class="skeleton-row" aria-hidden="true">
              <span class="skeleton-avatar" />
              <span class="skeleton-lines">
                <span class="skeleton-line wide" />
                <span class="skeleton-line" />
              </span>
            </div>
          </div>

          <div v-else-if="!agents.length" class="empty-state">
            <svg
              viewBox="0 0 24 24"
              width="28"
              height="28"
              fill="none"
              stroke="currentColor"
              stroke-width="1.6"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <rect x="3" y="4" width="18" height="7" rx="2" />
              <rect x="3" y="13" width="18" height="7" rx="2" />
            </svg>
            <p class="empty-title">暂无可用 Agent 实例</p>
            <p class="empty-hint">请稍后重试，或联系管理员发布实例。</p>
          </div>

          <div v-else class="agent-list" role="listbox" aria-label="Agent 实例列表">
            <button
              v-for="(agent, index) in agents"
              :key="agent.id"
              :ref="(el) => setOptionRef(el, index)"
              class="agent-option"
              :class="{ active: agent.id === activeId }"
              type="button"
              role="option"
              :aria-selected="agent.id === activeId"
              :tabindex="index === focusedIndex ? 0 : -1"
              @focus="onOptionFocus(index)"
              @click="choose(agent)"
            >
              <span class="avatar" aria-hidden="true">
                <img v-if="agent.avatar" :src="agent.avatar" alt="" />
                <span v-else>{{ initials(agent) }}</span>
              </span>

              <span class="option-body">
                <span class="option-head">
                  <span class="option-name">{{ agentName(agent) }}</span>
                  <span v-if="agent.id === activeId" class="tag current">当前</span>
                  <span class="tag" :class="agent.online ? 'online' : 'offline'">
                    {{ agent.online ? '在线' : '离线' }}
                  </span>
                </span>

                <span class="option-desc">{{ agent.description || '暂无描述' }}</span>

                <span class="metrics">
                  <span class="metric">
                    <span class="metric-label">运行 / 最大并发</span>
                    <span class="metric-value">{{ runningText(agent) }}</span>
                  </span>
                  <span class="metric">
                    <span class="metric-label">排队 / 队列上限</span>
                    <span class="metric-value">{{ queueText(agent) }}</span>
                  </span>
                  <span class="metric">
                    <span class="metric-label">平均耗时</span>
                    <span class="metric-value">{{ durationText(agent) }}</span>
                  </span>
                  <span class="metric">
                    <span class="metric-label">成功率</span>
                    <span class="metric-value">{{ successText(agent) }}</span>
                  </span>
                  <span class="metric metric-utilization">
                    <span class="metric-label">占用率</span>
                    <span class="metric-value">{{ utilizationText(agent) }}</span>
                    <span
                      v-if="utilizationWidth(agent)"
                      class="utilization-track"
                      aria-hidden="true"
                    >
                      <span
                        class="utilization-fill"
                        :style="{ width: utilizationWidth(agent) ?? '0%' }"
                      />
                    </span>
                  </span>
                </span>
              </span>

              <svg
                v-if="agent.id === activeId"
                class="check"
                viewBox="0 0 24 24"
                width="18"
                height="18"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="m5 12 5 5 9-10" />
              </svg>
            </button>
          </div>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.selector-overlay {
  position: fixed;
  inset: 0;
  z-index: 3000;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
  background: rgba(32, 36, 44, 0.24);
}

.selector-panel {
  display: flex;
  flex-direction: column;
  width: min(820px, calc(100vw - 32px));
  max-height: min(680px, calc(100vh - 48px));
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  box-shadow: 0 12px 40px rgba(15, 23, 42, 0.14);
  overflow: hidden;
}

.panel-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px 14px;
  border-bottom: 1px solid var(--border);
}

.panel-heading {
  min-width: 0;
}

.panel-heading h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
}

.panel-heading p {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--muted);
}

.close-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  flex: 0 0 auto;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.close-btn:hover {
  background: var(--surface);
  color: var(--text);
}

.error-banner {
  margin: 12px 18px 0;
  padding: 8px 12px;
  border: 1px solid color-mix(in srgb, var(--danger) 24%, var(--border));
  border-radius: var(--radius-sm);
  background: color-mix(in srgb, var(--danger) 7%, var(--bg));
  color: var(--danger);
  font-size: 13px;
}

.panel-body {
  min-height: 0;
  padding: 12px 18px 18px;
  overflow-y: auto;
}

.agent-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.agent-option {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  width: 100%;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg);
  color: var(--text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.agent-option:hover {
  border-color: color-mix(in srgb, var(--accent) 32%, var(--border));
  background: color-mix(in srgb, var(--accent) 3%, var(--bg));
}

.agent-option.active {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 5%, var(--bg));
}

.avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 36px;
  height: 36px;
  flex: 0 0 auto;
  border: 1px solid var(--border);
  border-radius: 50%;
  background: var(--surface);
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
  overflow: hidden;
}

.avatar img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.option-body {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
  flex: 1 1 auto;
}

.option-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.option-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
}

.tag {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 7px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 1;
}

.tag.online {
  background: color-mix(in srgb, var(--success) 10%, var(--bg));
  color: var(--success);
}

.tag.offline {
  background: var(--surface);
  color: var(--muted);
}

.tag.current {
  background: color-mix(in srgb, var(--accent) 10%, var(--bg));
  color: var(--accent);
}

.option-desc {
  font-size: 12px;
  line-height: 1.55;
  color: var(--muted);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(104px, 1fr));
  gap: 8px 14px;
  margin-top: 2px;
}

.metric {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.metric-label {
  font-size: 11px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.metric-value {
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  color: var(--text);
}

.utilization-track {
  display: block;
  height: 3px;
  margin-top: 3px;
  border-radius: 999px;
  background: var(--surface);
  overflow: hidden;
}

.utilization-fill {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--accent);
}

.check {
  flex: 0 0 auto;
  margin-top: 9px;
  color: var(--accent);
}

.agent-option:focus-visible,
.close-btn:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 1px;
}

.skeleton {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.skeleton-row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
}

.skeleton-avatar {
  width: 36px;
  height: 36px;
  flex: 0 0 auto;
  border-radius: 50%;
  background: var(--surface);
}

.skeleton-lines {
  display: flex;
  flex-direction: column;
  gap: 8px;
  flex: 1 1 auto;
}

.skeleton-line {
  height: 10px;
  width: 45%;
  border-radius: 999px;
  background: var(--surface);
  animation: skeleton-fade 1.4s ease-in-out infinite;
}

.skeleton-line.wide {
  width: 70%;
}

.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 44px 16px;
  color: var(--muted);
  text-align: center;
}

.empty-state svg {
  color: var(--placeholder);
}

.empty-title {
  margin: 6px 0 0;
  font-size: 14px;
  color: var(--text);
}

.empty-hint {
  margin: 0;
  font-size: 12px;
}

@keyframes skeleton-fade {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.45;
  }
}

@media (max-width: 640px) {
  .selector-overlay {
    padding: 8px;
  }

  .selector-panel {
    width: calc(100vw - 16px);
    max-height: calc(100vh - 32px);
  }

  .panel-head {
    padding: 14px 14px 12px;
  }

  .panel-body {
    padding: 10px 14px 14px;
  }

  .metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (prefers-reduced-motion: reduce) {
  .skeleton-line {
    animation: none;
  }
}
</style>
