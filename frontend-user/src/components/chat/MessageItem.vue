<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { ArrowRight, Check, CopyDocument } from '@element-plus/icons-vue'
import MessageBubble from '@shared/components/MessageBubble.vue'
import ArtifactCard from '@shared/components/artifacts/ArtifactCard.vue'
import KnowledgeCitations from '@shared/components/KnowledgeCitations.vue'
import MemoryReferences from '@shared/components/MemoryReferences.vue'
import AttachmentPreview from './AttachmentPreview.vue'
import type { ArtifactInfo, ChatMessage } from '@own/types'

const props = defineProps<{ message: ChatMessage }>()
const emit = defineEmits<{
  copy: [text: string]
  'open-artifact': [artifact: ArtifactInfo]
  'open-citation': [documentId: string]
}>()

const tone = computed(() => {
  if (props.message.role === 'user') return 'user'
  if (props.message.role === 'assistant') return 'agent'
  return 'note'
})

const displayContent = computed(() => {
  if (tone.value !== 'user' || !props.message.artifacts?.length) {
    return props.message.content
  }
  const text = props.message.content
    .replace(/\[附件\][^\n]*/g, '')
    .trim()
  return text || ' '
})

const copied = ref(false)
const citationsOpen = ref(false)
let copiedTimer: ReturnType<typeof setTimeout> | undefined

function openArtifact(artifact: ArtifactInfo) {
  emit('open-artifact', artifact)
}

async function copyContent() {
  const text = props.message.content
  if (!text) return
  emit('copy', text)
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      copied.value = true
      clearTimeout(copiedTimer)
      copiedTimer = setTimeout(() => {
        copied.value = false
      }, 1600)
    }
  } catch {
    // Clipboard denied (insecure context or permission): the copy event is
    // still emitted so the host can surface its own feedback.
  }
}

onBeforeUnmount(() => clearTimeout(copiedTimer))
</script>

<template>
  <div
    class="message-item"
    :class="`is-${tone}`"
    :title="message.created_at || undefined"
  >
    <MessageBubble
      :role="message.role"
      :content="displayContent"
      :created-at="message.created_at"
      :streaming="message.streaming"
      :pending="message.pending"
      :error="message.error"
    >
      <template
        v-if="tone === 'user' && message.artifacts?.length"
        #before-content
      >
        <div class="user-attachments">
          <AttachmentPreview
            v-for="artifact in message.artifacts"
            :key="artifact.id"
            :artifact="artifact"
            @open="openArtifact"
          />
        </div>
      </template>
      <template
        v-if="tone !== 'user' && message.artifacts?.length"
        #artifacts
      >
        <div class="message-artifacts">
          <ArtifactCard
            v-for="artifact in message.artifacts"
            :key="artifact.id"
            :artifact="artifact"
            @open="openArtifact"
          />
        </div>
      </template>
    </MessageBubble>

    <div
      v-if="tone === 'agent' && (message.citations?.length || message.memory)"
      class="message-context"
    >
      <button
        v-if="message.citations?.length"
        type="button"
        class="context-toggle"
        :aria-expanded="citationsOpen"
        @click="citationsOpen = !citationsOpen"
      >
        <span class="context-title">知识引用</span>
        <span class="context-count">{{ message.citations.length }}</span>
        <el-icon class="context-arrow" :class="{ open: citationsOpen }">
          <ArrowRight />
        </el-icon>
      </button>
      <MemoryReferences v-if="message.memory" :report="message.memory" />
    </div>

    <div
      v-if="tone === 'agent' && message.citations?.length && citationsOpen"
      class="message-citations"
    >
      <KnowledgeCitations
        :citations="message.citations"
        compact
        selectable
        hide-header
        title="知识引用"
        @select="(citation) => citation.document_id && emit('open-citation', citation.document_id)"
      />
    </div>

    <div v-if="tone === 'agent' && message.content" class="hover-actions">
      <button
        type="button"
        class="copy-btn"
        :aria-label="copied ? '已复制' : '复制消息'"
        :title="copied ? '已复制' : '复制'"
        @click="copyContent"
      >
        <el-icon :size="14">
          <Check v-if="copied" />
          <CopyDocument v-else />
        </el-icon>
        <span>{{ copied ? '已复制' : '复制' }}</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.message-item {
  position: relative;
  min-width: 0;
  max-width: 100%;
}

.message-item :deep(.message-row.message-row) {
  margin-bottom: 0;
}

.message-item :deep(.bubble) {
  max-width: 100%;
  min-width: 0;
}

/* User: right-aligned light-gray bubble, no gradient or heavy shadow. */
.message-item.is-user :deep(.message-row .message-col) {
  max-width: min(560px, 88%);
  align-items: flex-end;
}

.message-item.is-user :deep(.message-row .bubble) {
  padding: 10px 14px;
  border-color: transparent;
  border-radius: 14px;
  background: var(--surface);
  color: var(--text);
  box-shadow: none;
}

.message-item.is-user :deep(.message-row .head) {
  display: none;
}

.message-item.is-user :deep(.content) {
  font-size: 15px;
  line-height: 1.65;
}

/* Agent: plain prose, no card chrome. */
.message-item.is-agent :deep(.message-row .message-col) {
  width: 100%;
  max-width: 100%;
  align-items: stretch;
}

.message-item.is-agent :deep(.message-row .bubble) {
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
}

.message-item.is-agent :deep(.message-row .head) {
  display: none;
}

.message-item.is-agent :deep(.message-row .content) {
  max-width: 100%;
  font-size: 15px;
  line-height: 1.7;
  overflow-wrap: anywhere;
}

.message-item.is-agent :deep(.message-row .error-line) {
  margin-top: 10px;
  padding: 8px 10px;
  border-left: 3px solid var(--danger);
  border-radius: var(--radius-sm);
  background: var(--el-color-danger-light-9);
  font-size: 13px;
}

/* Long content scrolls locally instead of widening the column. */
.message-item :deep(.message-row .content) {
  max-width: 100%;
  min-width: 0;
}

.message-item :deep(.message-row .content pre),
.message-item :deep(.message-row .content table) {
  max-width: 100%;
}

.message-item :deep(.message-row .content pre) {
  overflow-x: auto;
}

/* The shared renderer breaks words anywhere; in table cells that collapses a
   wide table instead of letting it scroll inside its wrapper. */
.message-item :deep(.message-row .content th),
.message-item :deep(.message-row .content td) {
  word-break: normal;
  overflow-wrap: break-word;
}

.user-attachments {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}

.user-attachments :deep(.attachment-preview) {
  padding: 5px 7px;
  border: 1px solid var(--app-border);
  border-radius: 9px;
  background: var(--app-surface);
}

.message-artifacts {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.message-artifacts :deep(.artifact-card) {
  margin-top: 0;
}

.message-context {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 8px;
}

.context-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 24px;
  padding: 0 8px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--surface);
  color: var(--text);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  transition:
    border-color 0.12s ease,
    background 0.12s ease;
}

.context-toggle:hover {
  border-color: var(--accent);
}

.context-toggle:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 1px;
}

.context-title {
  font-weight: 600;
}

.context-count {
  display: inline-grid;
  place-items: center;
  min-width: 18px;
  height: 17px;
  padding: 0 5px;
  border-radius: 9px;
  background: rgba(13, 148, 136, 0.12);
  color: #0f766e;
  font-size: 10.5px;
  font-weight: 650;
}

.context-arrow {
  font-size: 11px;
  color: var(--muted);
  transition: transform 0.15s ease;
}

.context-arrow.open {
  transform: rotate(90deg);
}

.message-citations {
  margin-top: 8px;
}

.hover-actions {
  display: flex;
  justify-content: flex-start;
  align-items: center;
  height: 24px;
  margin-top: 2px;
}

.copy-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 24px;
  padding: 0 7px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  opacity: 0;
  transition:
    opacity 0.12s ease,
    background 0.12s ease,
    color 0.12s ease;
}

.message-item:hover .copy-btn,
.copy-btn:focus-visible {
  opacity: 1;
}

.copy-btn:hover {
  border-color: var(--border);
  background: var(--surface);
  color: var(--text);
}

.copy-btn:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 1px;
}

@media (max-width: 720px) {
  .message-item.is-user :deep(.message-row .message-col) {
    max-width: 92%;
  }
}
</style>
