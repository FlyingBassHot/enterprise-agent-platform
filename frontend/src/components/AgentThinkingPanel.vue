<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowRight, CircleCheck, Loading, Warning } from '@element-plus/icons-vue'
import ToolCallCard from '@/components/ToolCallCard.vue'
import { formatTokenCount, type ThinkingStep } from '@/components/thinking'
import { formatDuration } from '@/utils/format'

const props = withDefaults(
  defineProps<{
    steps?: ThinkingStep[]
    running?: boolean
    hint?: string
    usage?: Record<string, number>
  }>(),
  {
    steps: () => [],
    running: false,
    hint: '',
    usage: () => ({}),
  },
)

const expanded = ref(false)

const promptTokens = computed(() => Number(props.usage?.prompt_tokens || 0))
const completionTokens = computed(() => Number(props.usage?.completion_tokens || 0))
const hasUsage = computed(() => promptTokens.value > 0 || completionTokens.value > 0)
const hasTrace = computed(() => props.steps.length > 0)

const headline = computed(() => {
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
</script>

<template>
  <section class="thinking-panel" :class="{ 'is-running': running }" aria-live="polite">
    <button
      type="button"
      class="thinking-head"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      <span class="thinking-state" aria-hidden="true">
        <el-icon v-if="running" class="spin"><Loading /></el-icon>
        <el-icon v-else-if="hasTrace" class="done"><CircleCheck /></el-icon>
        <el-icon v-else><Warning /></el-icon>
      </span>
      <span class="thinking-hint">{{ headline }}</span>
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

        <p v-if="!steps.length" class="thinking-empty">模型尚未返回可展示的步骤。</p>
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
  border-color: var(--el-color-primary-light-7, #b9ceff);
  background: var(--bg, #f7f9ff);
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
</style>
