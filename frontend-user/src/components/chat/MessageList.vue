<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowDown, ChatDotRound } from '@element-plus/icons-vue'
import MessageItem from './MessageItem.vue'
import AgentThinkingPanel from '@shared/components/AgentThinkingPanel.vue'
import type { ReasoningState, ThinkingStep } from '@shared/components/thinking'
import type { ArtifactInfo, ChatMessage, ToolCallView } from '@own/types'

const props = defineProps<{
  messages: ChatMessage[]
  loading: boolean
  streaming: boolean
  toolCalls: ToolCallView[]
  thinkingSteps: ThinkingStep[]
  thinkingHint: string
  reasoning: ReasoningState
  answering: boolean
  usage: Record<string, number>
  error?: string
}>()

const emit = defineEmits<{
  'open-artifact': [artifact: ArtifactInfo]
  'open-citation': [documentId: string]
  copy: [text: string]
}>()

const hasThinking = computed(
  () =>
    props.thinkingSteps.length > 0 ||
    props.toolCalls.length > 0 ||
    props.reasoning.text.length > 0 ||
    props.streaming,
)

/** Attach the thinking panel directly above the run's answer, DeepSeek-style. */
const thinkingAnchorId = computed(() => {
  if (!hasThinking.value) return ''
  const last = props.messages[props.messages.length - 1]
  return last && last.role === 'assistant' ? last.id : ''
})

/** Distance from the bottom (px) still treated as "following". */
const NEAR_BOTTOM = 80

const scroller = ref<HTMLElement | null>(null)
const content = ref<HTMLElement | null>(null)
/** True while the view is pinned to the bottom; user scroll-up clears it. */
const atBottom = ref(true)
const showJump = ref(false)

let rafId = 0
let resizeObserver: ResizeObserver | null = null


function syncPosition() {
  const el = scroller.value
  if (!el) return
  const near = el.scrollHeight - el.scrollTop - el.clientHeight <= NEAR_BOTTOM
  atBottom.value = near
  showJump.value = !near
}

function scrollToBottom(behavior: ScrollBehavior = 'auto') {
  const el = scroller.value
  if (!el) return
  el.scrollTo({ top: el.scrollHeight, behavior })
  atBottom.value = true
  showJump.value = false
}

function follow() {
  if (!atBottom.value) return
  cancelAnimationFrame(rafId)
  rafId = requestAnimationFrame(() => scrollToBottom())
}

function onJump() {
  atBottom.value = true
  scrollToBottom('smooth')
}

function lastKey() {
  const last = props.messages[props.messages.length - 1]
  return last ? `${last.id}:${last.content.length}` : ''
}

// Follow the stream only while pinned to the bottom.
watch(
  () => [
    props.messages.length,
    lastKey(),
    props.toolCalls.length,
    props.thinkingSteps.length,
    props.streaming,
    props.thinkingHint,
    props.reasoning.text.length,
    props.reasoning.running,
    props.answering,
    props.streaming ? props.toolCalls[props.toolCalls.length - 1]?.status : '',
  ],
  follow,
)

// A finished load always lands on the newest message.
watch(
  () => props.loading,
  (loading) => {
    if (loading) return
    nextTick(() => scrollToBottom())
  },
)

watch(
  () => props.messages.length === 0,
  (empty) => {
    if (empty) {
      atBottom.value = true
      showJump.value = false
    }
  },
)

onMounted(() => {
  nextTick(() => scrollToBottom())
  if (typeof ResizeObserver !== 'undefined' && content.value) {
    resizeObserver = new ResizeObserver(() => follow())
    resizeObserver.observe(content.value)
  }
})

onBeforeUnmount(() => {
  cancelAnimationFrame(rafId)
  resizeObserver?.disconnect()
})
</script>

<template>
  <div class="message-list">
    <div
      ref="scroller"
      class="scroller"
      :aria-busy="loading || streaming"
      @scroll.passive="syncPosition"
    >
      <div ref="content" class="content-col">
        <template v-if="loading && !messages.length">
          <div class="skeleton" aria-hidden="true">
            <span class="sk-line w-40" />
            <span class="sk-line w-90" />
            <span class="sk-line w-72" />
            <span class="sk-line w-55" />
          </div>
        </template>

        <template v-else>
          <div v-if="!messages.length" class="empty-state">
            <el-icon :size="20"><ChatDotRound /></el-icon>
            <span>还没有消息，开始新的对话吧。</span>
          </div>

          <template v-for="message in messages" :key="message.id">
            <AgentThinkingPanel
              v-if="thinkingAnchorId === message.id"
              :steps="thinkingSteps"
              :running="streaming"
              :hint="thinkingHint"
              :usage="usage"
              :reasoning="reasoning"
              :answering="answering"
            />
            <MessageItem
              :message="message"
              @copy="emit('copy', $event)"
              @open-artifact="emit('open-artifact', $event)"
              @open-citation="emit('open-citation', $event)"
            />
          </template>

          <AgentThinkingPanel
            v-if="hasThinking && !thinkingAnchorId"
            :steps="thinkingSteps"
            :running="streaming"
            :hint="thinkingHint"
            :usage="usage"
            :reasoning="reasoning"
            :answering="answering"
          />

          <el-alert
            v-if="error"
            class="list-error"
            type="error"
            show-icon
            :closable="false"
            :title="error"
          />
        </template>
      </div>
    </div>

    <transition name="fade">
      <button
        v-if="showJump"
        type="button"
        class="jump-btn"
        title="回到底部"
        @click="onJump"
      >
        <el-icon :size="14"><ArrowDown /></el-icon>
        <span>回到底部</span>
      </button>
    </transition>
  </div>
</template>

<style scoped>
.message-list {
  position: relative;
  height: 100%;
  min-height: 0;
}

.scroller {
  height: 100%;
  overflow-y: auto;
  overflow-x: hidden;
  overscroll-behavior: contain;
  scrollbar-gutter: stable;
}

.content-col {
  display: flex;
  flex-direction: column;
  gap: 22px;
  width: 100%;
  max-width: 800px;
  margin: 0 auto;
  padding: 20px 24px 48px;
}

.skeleton {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 6px;
}

.sk-line {
  display: block;
  height: 12px;
  border-radius: 6px;
  background: var(--surface);
  animation: sk-pulse 1.4s ease-in-out infinite;
}

.sk-line:first-child {
  height: 18px;
  margin-bottom: 4px;
}

.sk-line.w-40 {
  width: 40%;
}

.sk-line.w-90 {
  width: 90%;
}

.sk-line.w-72 {
  width: 72%;
}

.sk-line.w-55 {
  width: 55%;
}

.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 64px 16px;
  color: var(--muted);
  font-size: 13.5px;
  text-align: center;
}

.jump-btn {
  position: absolute;
  bottom: 16px;
  left: 50%;
  transform: translateX(-50%);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--bg);
  color: var(--text);
  font: inherit;
  font-size: 12.5px;
  line-height: 1.4;
  cursor: pointer;
  box-shadow: 0 2px 10px rgba(15, 23, 42, 0.08);
  transition:
    background 0.12s ease,
    border-color 0.12s ease;
}

.jump-btn:hover {
  border-color: var(--placeholder);
  background: var(--surface);
}

.jump-btn:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.list-error {
  flex: 0 0 auto;
}

@keyframes sk-pulse {
  50% {
    opacity: 0.45;
  }
}

@media (max-width: 720px) {
  .content-col {
    padding: 14px 14px 40px;
    gap: 18px;
  }
}
</style>
