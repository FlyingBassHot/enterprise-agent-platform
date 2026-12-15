<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowRight } from '@element-plus/icons-vue'

interface MemoryReportItem {
  id: string
  scope?: string
  kind?: string
  content: string
  tokens?: number
}

interface MemoryReport {
  candidates: number
  accepted: number
  tokens: number
  max_tokens?: number
  tokens_by_scope?: Record<string, number>
  dropped?: Array<{ id?: string; reason?: string }>
  items?: MemoryReportItem[]
}

const props = defineProps<{ report: MemoryReport | null }>()

const open = ref(false)
const items = computed(() => props.report?.items ?? [])
const used = computed(() => (props.report?.accepted ?? 0) > 0)

const label = computed(() => {
  const report = props.report
  if (!report) return ''
  if (!used.value) {
    return report.candidates > 0
      ? `长期记忆：未引入（候选 ${report.candidates} 条）`
      : '长期记忆：未引入'
  }
  return `长期记忆：已引入 ${report.accepted} 条`
})

const title = computed(() => {
  const report = props.report
  if (!report) return ''
  const parts = [
    `候选 ${report.candidates} 条`,
    `引入 ${report.accepted} 条`,
    `${report.tokens} tokens`,
  ]
  if (report.max_tokens) parts.push(`上限 ${report.max_tokens}`)
  return parts.join(' · ')
})

const SCOPE_LABELS: Record<string, string> = {
  user: '用户级',
  workspace: '工作区级',
  agent: 'Agent 级',
}

const KIND_LABELS: Record<string, string> = {
  fact: '事实',
  preference: '偏好',
  goal: '目标',
  profile: '画像',
}

function scopeLabel(scope?: string): string {
  return SCOPE_LABELS[scope || ''] || scope || '记忆'
}

function kindLabel(kind?: string): string {
  return KIND_LABELS[kind || ''] || kind || ''
}

function cleanContent(content: string): string {
  return content.replace(/^\[[^/\]]+\/[^\]]+\]\s*/, '').trim() || content.trim()
}
</script>

<template>
  <div v-if="report" class="memory-references">
    <button
      v-if="items.length"
      type="button"
      class="memory-pill"
      :class="{ used }"
      :title="title"
      :aria-expanded="open"
      @click="open = !open"
    >
      <span class="memory-dot" aria-hidden="true" />
      {{ label }}
      <el-icon class="memory-arrow" :class="{ open }">
        <ArrowRight />
      </el-icon>
    </button>
    <span
      v-else
      class="memory-pill"
      :class="{ used }"
      :title="title"
    >
      <span class="memory-dot" aria-hidden="true" />
      {{ label }}
    </span>

    <div v-if="open && items.length" class="memory-list">
      <div
        v-for="(item, index) in items"
        :key="item.id || index"
        class="memory-item"
      >
        <span class="memory-meta">
          {{ scopeLabel(item.scope) }}<template v-if="kindLabel(item.kind)"> · {{ kindLabel(item.kind) }}</template>
        </span>
        <span class="memory-text">{{ cleanContent(item.content) }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.memory-references {
  display: contents;
}

.memory-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 24px;
  padding: 0 9px;
  border: 1px solid var(--app-border, var(--border));
  border-radius: 999px;
  background: var(--app-surface, var(--surface));
  color: var(--app-muted, var(--muted));
  font: inherit;
  font-size: 12px;
  white-space: nowrap;
  cursor: pointer;
}

.memory-pill:not(button) {
  cursor: default;
}

.memory-pill.used {
  border-color: rgba(15, 118, 110, 0.25);
  background: rgba(13, 148, 136, 0.08);
  color: #0f766e;
}

.memory-pill:focus-visible {
  outline: 2px solid var(--app-accent, var(--accent, #1f6fa8));
  outline-offset: 1px;
}

.memory-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.7;
}

.memory-arrow {
  font-size: 11px;
  color: inherit;
  opacity: 0.7;
  transition: transform 0.15s ease;
}

.memory-arrow.open {
  transform: rotate(90deg);
}

.memory-list {
  flex-basis: 100%;
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 2px;
}

.memory-item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 7px 10px;
  border: 1px solid var(--app-border, var(--border));
  border-radius: 9px;
  background: var(--app-surface, var(--surface));
  font-size: 12px;
  line-height: 1.55;
}

.memory-meta {
  flex: 0 0 auto;
  padding: 1px 6px;
  border-radius: 5px;
  background: rgba(13, 148, 136, 0.1);
  color: #0f766e;
  font-size: 10.5px;
  font-weight: 600;
  white-space: nowrap;
}

.memory-text {
  flex: 1;
  min-width: 0;
  color: inherit;
  overflow-wrap: anywhere;
}
</style>
