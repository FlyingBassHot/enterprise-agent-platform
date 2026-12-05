<script setup lang="ts">
import { computed } from 'vue'
import type { AgentSuggestion } from '@own/types'

const props = defineProps<{
  agentName?: string
  suggestions?: AgentSuggestion[]
}>()

const emit = defineEmits<{ pick: [prompt: string] }>()

const suggestions = computed(() => (props.suggestions ?? []).slice(0, 4))

function pick(prompt: string) {
  if (!prompt) return
  emit('pick', prompt)
}
</script>

<template>
  <section class="empty-state" aria-labelledby="empty-state-title">
    <div class="inner">
      <div class="mark" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
          <path
            d="M12 3.5l1.9 5.1 5.1 1.9-5.1 1.9L12 17.5l-1.9-5.1L5 10.5l5.1-1.9L12 3.5Z"
            stroke-linejoin="round"
          />
          <path d="M18.5 16.5l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7.7-1.8Z" stroke-linejoin="round" />
        </svg>
      </div>

      <p v-if="agentName" class="agent-pill">
        <span class="dot" aria-hidden="true" />
        <span class="agent-name">{{ agentName }}</span>
      </p>

      <h1 id="empty-state-title" class="title">今天想完成什么？</h1>
      <p class="subtitle">选择 Agent，描述任务，或添加需要处理的文件。</p>

      <div v-if="suggestions.length" class="suggestions">
        <button
          v-for="(suggestion, index) in suggestions"
          :key="`${suggestion.label}-${index}`"
          type="button"
          class="chip"
          :title="suggestion.prompt"
          @click="pick(suggestion.prompt)"
        >
          <span class="chip-label">{{ suggestion.label }}</span>
          <svg class="chip-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
            <path d="M4.5 11.5l7-7M6 4.5h5.5V10" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.empty-state {
  display: flex;
  flex: 1;
  align-items: center;
  justify-content: center;
  min-height: 100%;
  width: 100%;
  padding: clamp(48px, 11vh, 112px) 24px clamp(72px, 17vh, 176px);
}

.inner {
  display: flex;
  flex-direction: column;
  align-items: center;
  width: 100%;
  max-width: 640px;
  text-align: center;
}

.mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 46px;
  height: 46px;
  margin-bottom: 18px;
  border-radius: 14px;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--accent);
}

.mark svg {
  width: 24px;
  height: 24px;
}

.agent-pill {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  max-width: 100%;
  margin: 0 0 12px;
  padding: 3px 11px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--sidebar);
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.agent-pill .dot {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--success);
}

.agent-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.title {
  margin: 0;
  color: var(--text);
  font-size: clamp(28px, 2.6vw, 32px);
  font-weight: 600;
  line-height: 1.3;
  letter-spacing: -0.02em;
}

.subtitle {
  margin: 10px 0 0;
  color: var(--muted);
  font-size: 15px;
  line-height: 1.65;
}

.suggestions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 10px;
  margin-top: 26px;
}

.chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  height: 36px;
  padding: 0 13px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--bg);
  color: var(--text);
  font: inherit;
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
  transition:
    background-color 0.12s ease,
    border-color 0.12s ease,
    color 0.12s ease;
}

.chip:hover {
  border-color: var(--accent);
  background: var(--surface);
  color: var(--accent);
}

.chip:focus-visible {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.14);
}

.chip-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chip-icon {
  flex: none;
  width: 13px;
  height: 13px;
  color: var(--placeholder);
}

.chip:hover .chip-icon {
  color: var(--accent);
}

@media (max-width: 640px) {
  .empty-state {
    padding: 40px 20px 96px;
  }

  .suggestions {
    gap: 8px;
    margin-top: 22px;
  }

  .chip {
    height: 34px;
    font-size: 12.5px;
  }
}
</style>
