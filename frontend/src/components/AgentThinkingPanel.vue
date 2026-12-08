<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ArrowRight, CircleCheck, Loading, Warning } from '@element-plus/icons-vue'
import ToolCallCard from '@/components/ToolCallCard.vue'
import {
  createReasoningState,
  formatTokenCount,
  type ReasoningState,
  type ThinkingStep,
} from '@/components/thinking'
import { formatDuration } from '@/utils/format'

const props = withDefaults(
  defineProps<{
    steps?: ThinkingStep[]
    running?: boolean
    hint?: string
    usage?: Record<string, number>
    reasoning?: ReasoningState
    /** The current run has started streaming its final answer. */
    answering?: boolean
  }>(),
  {
    steps: () => [],
    running: false,
    hint: '',
    usage: () => ({}),
    reasoning: () => createReasoningState(),
    answering: false,
  },
)

const expanded = ref(false)
/** The user explicitly toggled this run's disclosure; auto-open must not override it. */
const manual = ref(false)
/** The user expanded/collapsed after the answer started or the run ended. */
const manualAfterAnswer = ref(false)
const now = ref(Date.now())
let clock: number | null = null

const promptTokens = computed(() => Number(props.usage?.prompt_tokens || 0))
const completionTokens = computed(() => Number(props.usage?.completion_tokens || 0))
const hasUsage = computed(() => promptTokens.value > 0 || completionTokens.value > 0)
const hasTrace = computed(() => props.steps.length > 0)
const reasoningText = computed(() => props.reasoning.text)
const hasReasoning = computed(() => reasoningText.value.length > 0)
const reasoningChars = computed(() => reasoningText.value.length.toLocaleString('zh-CN'))
const reasoningBody = ref<HTMLElement | null>(null)
const reasoningPinned = ref(true)
let followFrame = 0

const elapsedMs = computed(() => {
  const base = Math.max(0, Number(props.reasoning.durationMs) || 0)
  if (!props.reasoning.running || !props.reasoning.startedAt) return base
  return base + Math.max(0, now.value - props.reasoning.startedAt)
})
const reasoningSeconds = computed(() =>
  elapsedMs.value > 0 ? Math.max(1, Math.round(elapsedMs.value / 1000)) : 0,
)

const headline = computed(() => {
  if (hasReasoning.value) {
    if (props.reasoning.running) {
      return reasoningSeconds.value
        ? `思考中… · ${reasoningSeconds.value} 秒`
        : '思考中…'
    }
    const suffix = reasoningSeconds.value ? `（用时 ${reasoningSeconds.value} 秒）` : ''
    return props.reasoning.stopped ? `思考中断${suffix}` : `已深度思考${suffix}`
  }
  if (props.hint) return props.hint
  if (props.running) return '正在思考…'
  return hasTrace.value ? '思考过程' : '等待模型返回…'
})

function stepStatus(step: ThinkingStep): string {
  if (step.status === 'running') return 'running'
  if (step.status === 'failed' || step.status === 'denied' || step.status === 'timeout') {
    return 'failed'
  }
  if (step.status === 'success' || step.status === 'completed') return 'success'
  return step.status || ''
}

function stepTokens(step: ThinkingStep): string {
  const prompt = Number(step.tokens?.prompt_tokens || 0)
  const completion = Number(step.tokens?.completion_tokens || 0)
  if (!prompt && !completion) return ''
  return `输入 ${formatTokenCount(prompt)} · 输出 ${formatTokenCount(completion)}`
}

function syncClock(running: boolean): void {
  if (running) {
    now.value = Date.now()
    if (clock === null) {
      clock = window.setInterval(() => {
        now.value = Date.now()
      }, 1000)
    }
    return
  }
  if (clock !== null) {
    window.clearInterval(clock)
    clock = null
  }
  now.value = Date.now()
}

watch(() => props.reasoning.running, syncClock, { immediate: true })

let wasRunning = props.running
watch(
  () => props.running,
  (running) => {
    if (running && !wasRunning) {
      // A new execution starts collapsed; the first reasoning delta opens it.
      manual.value = false
      manualAfterAnswer.value = false
      expanded.value = false
      reasoningPinned.value = true
    }
    if (!running && wasRunning && hasReasoning.value && !manualAfterAnswer.value) {
      expanded.value = false
    }
    wasRunning = running
  },
)

watch(
  () => props.reasoning.running,
  (running) => {
    if (running && !manual.value) expanded.value = true
  },
  { immediate: true },
)

watch(
  () => props.answering,
  (answering) => {
    if (answering && hasReasoning.value && !manualAfterAnswer.value) {
      expanded.value = false
    }
  },
)

function toggleExpanded(): void {
  expanded.value = !expanded.value
  manual.value = true
  if (expanded.value) {
    reasoningPinned.value = true
    void nextTick(followReasoning)
  }
  if (props.answering || !props.running) {
    manualAfterAnswer.value = expanded.value
  }
}

function onReasoningScroll(): void {
  const el = reasoningBody.value
  if (!el) return
  reasoningPinned.value = el.scrollHeight - el.scrollTop - el.clientHeight <= 24
}

function followReasoning(): void {
  if (!expanded.value || !reasoningPinned.value) return
  cancelAnimationFrame(followFrame)
  followFrame = requestAnimationFrame(() => {
    const el = reasoningBody.value
    if (el) el.scrollTop = el.scrollHeight
  })
}

watch(
  () => reasoningText.value.length,
  () => {
    void nextTick(followReasoning)
  },
)

watch(
  () => props.reasoning.running,
  (running) => {
    if (!running) return
    void nextTick(followReasoning)
  },
)

watch(expanded, (open) => {
  if (open) void nextTick(followReasoning)
})

onBeforeUnmount(() => {
  if (clock !== null) window.clearInterval(clock)
  cancelAnimationFrame(followFrame)
})
</script>

<template>
  <section class="thinking-panel" :class="{ 'is-running': running }" aria-live="polite">
    <button
      type="button"
      class="thinking-head"
      :aria-expanded="expanded"
      @click="toggleExpanded"
    >
      <span class="thinking-state" aria-hidden="true">
        <el-icon v-if="running" class="spin"><Loading /></el-icon>
        <el-icon v-else-if="hasTrace || hasReasoning" class="done"><CircleCheck /></el-icon>
        <el-icon v-else><Warning /></el-icon>
      </span>
      <span
        class="thinking-hint"
        :class="{ 'is-live': hasReasoning && reasoning.running }"
      >
        {{ headline }}
      </span>
      <span class="thinking-meta">
        <span v-if="hasTrace" class="meta-item">{{ steps.length }} 步</span>
        <span v-if="hasUsage" class="meta-item token-item">
          输入 {{ formatTokenCount(promptTokens) }} · 输出
          {{ formatTokenCount(completionTokens) }}
        </span>
      </span>
      <el-icon class="chevron" :class="{ open: expanded }" aria-hidden="true">
        <ArrowRight />
      </el-icon>
    </button>

    <el-collapse-transition>
      <div v-if="expanded" class="thinking-body">
        <section v-if="hasReasoning" class="reasoning-block" aria-label="推理过程">
          <div class="reasoning-head">
            <span class="reasoning-label">推理过程</span>
            <span class="reasoning-count">{{ reasoningChars }} 字</span>
          </div>
          <div
            ref="reasoningBody"
            class="reasoning-body"
            @scroll.passive="onReasoningScroll"
          >
            <span class="reasoning-text">{{ reasoningText }}</span><span
              v-if="reasoning.running"
              class="reasoning-caret"
              aria-hidden="true"
            />
          </div>
          <p v-if="reasoning.truncated" class="reasoning-note">
            推理内容过长，已截断显示。
          </p>
        </section>

        <div
          v-for="step in steps"
          :key="step.id"
          class="thinking-step"
          :class="`is-${step.kind}`"
        >
          <div class="step-head">
            <span class="step-dot" :class="stepStatus(step)" aria-hidden="true" />
            <span class="step-title">{{ step.title }}</span>
            <span class="step-meta">
              <span v-if="step.durationMs !== null && step.durationMs !== undefined">
                {{ formatDuration(step.durationMs) }}
              </span>
              <span v-if="stepTokens(step)" class="step-tokens">{{ stepTokens(step) }}</span>
            </span>
          </div>

          <ToolCallCard
            v-if="step.kind === 'tool'"
            :name="step.title"
            :status="step.status"
            :ok="step.status === 'success' || step.status === 'completed'"
            :duration-ms="step.durationMs"
            :arguments="step.arguments"
            :error="step.error"
            :output="step.output"
          />
          <div v-else-if="step.detail" class="step-detail">{{ step.detail }}</div>
          <div v-else-if="step.error" class="step-error">{{ step.error }}</div>
        </div>

        <p v-if="!steps.length && !hasReasoning" class="thinking-empty">
          模型尚未返回可展示的步骤。
        </p>
      </div>
    </el-collapse-transition>
  </section>
</template>

<style scoped>
.thinking-panel {
  border: 1px solid var(--border, var(--app-border));
  border-radius: 12px;
  background: var(--sidebar, #f8fafc);
  overflow: hidden;
}

.thinking-panel.is-running {
  background: var(--sidebar, #f8fafc);
}

.thinking-head {
  display: flex;
  width: 100%;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  border: 0;
  background: transparent;
  color: var(--muted, var(--app-muted));
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}

.thinking-head:hover {
  background: var(--surface, #fff);
}

.thinking-head:focus-visible {
  outline: 2px solid var(--accent, var(--el-color-primary));
  outline-offset: -2px;
}

.thinking-state {
  display: inline-grid;
  flex: 0 0 auto;
  place-items: center;
  color: var(--accent, var(--el-color-primary));
}

.thinking-state .done {
  color: var(--success, #16a34a);
}

.thinking-hint {
  min-width: 0;
  overflow: hidden;
  color: var(--text, var(--app-text));
  font-weight: 550;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.thinking-hint.is-live {
  color: transparent;
  background: linear-gradient(
      90deg,
      var(--text, var(--app-text)) 0%,
      var(--muted, var(--app-muted)) 45%,
      var(--text, var(--app-text)) 90%
    )
    0 0 / 220% 100%;
  background-clip: text;
  -webkit-background-clip: text;
  animation: thinking-shimmer 2.2s ease-in-out infinite;
}

.thinking-meta {
  display: flex;
  flex: 1 1 auto;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 4px 10px;
  min-width: 0;
  color: var(--muted, var(--app-muted));
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
}

.meta-item {
  white-space: nowrap;
}

.token-item {
  color: var(--el-color-primary);
}

.chevron {
  flex: 0 0 auto;
  transition: transform 0.15s ease;
}

.chevron.open {
  transform: rotate(90deg);
}

.spin {
  animation: thinking-spin 0.9s linear infinite;
}

.thinking-body {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 0 10px 10px;
}

.reasoning-block {
  min-width: 0;
  padding: 9px 11px 10px;
  border-radius: 10px;
  background: var(--sidebar, #f7f8fa);
}

.reasoning-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.reasoning-label {
  color: var(--muted, var(--app-muted));
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.reasoning-count {
  margin-left: auto;
  color: var(--muted, var(--app-muted));
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.reasoning-body {
  max-height: 240px;
  margin-top: 5px;
  padding-right: 4px;
  overflow-y: auto;
  overscroll-behavior: contain;
  color: var(--muted, var(--app-muted));
  font-size: 13px;
  font-style: italic;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  scrollbar-width: thin;
}

.reasoning-text {
  white-space: pre-wrap;
}

.reasoning-caret {
  display: inline-block;
  width: 2px;
  height: 13px;
  margin-left: 1px;
  border-radius: 1px;
  background: var(--accent, var(--el-color-primary));
  vertical-align: -2px;
  animation: reasoning-blink 1.05s steps(2, start) infinite;
}

.reasoning-note {
  margin: 6px 0 0;
  color: var(--warning, #b45309);
  font-size: 11.5px;
}

.thinking-step {
  padding: 7px 8px;
  border-radius: 9px;
  background: var(--surface, #fff);
}

.step-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.step-dot {
  width: 7px;
  height: 7px;
  flex: 0 0 auto;
  border-radius: 50%;
  background: var(--muted, #94a3b8);
}

.step-dot.running {
  background: var(--accent, var(--el-color-primary));
  animation: thinking-pulse 1.1s ease-in-out infinite;
}

.step-dot.success {
  background: var(--success, #16a34a);
}

.step-dot.failed {
  background: var(--danger, #dc2626);
}

.step-title {
  min-width: 0;
  overflow: hidden;
  color: var(--text, var(--app-text));
  font-size: 12.5px;
  font-weight: 550;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.step-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-left: auto;
  color: var(--muted, var(--app-muted));
  font-size: 11px;
  white-space: nowrap;
}

.step-tokens {
  color: var(--el-color-primary);
}

.step-detail,
.step-error {
  margin-top: 5px;
  padding-left: 15px;
  color: var(--muted, var(--app-muted));
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

.step-error {
  color: var(--danger, #dc2626);
}

.thinking-step :deep(.tool-card) {
  margin-top: 7px;
  border: 0;
  padding: 0;
  background: transparent;
}

.thinking-empty {
  margin: 0;
  padding: 2px 4px 4px;
  color: var(--muted, var(--app-muted));
  font-size: 12px;
}

@keyframes thinking-spin {
  to {
    transform: rotate(360deg);
  }
}

@keyframes thinking-pulse {
  50% {
    opacity: 0.3;
  }
}

@keyframes thinking-shimmer {
  from {
    background-position: 100% 0;
  }
  to {
    background-position: 0 0;
  }
}

@keyframes reasoning-blink {
  50% {
    opacity: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .thinking-hint.is-live {
    color: var(--text, var(--app-text));
    background: none;
    animation: none;
  }

  .reasoning-caret,
  .spin,
  .step-dot.running {
    animation: none;
  }
}
</style>
