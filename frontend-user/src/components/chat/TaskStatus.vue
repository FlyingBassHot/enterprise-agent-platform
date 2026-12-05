<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowRight } from '@element-plus/icons-vue'
import ToolCallCard from '@shared/components/ToolCallCard.vue'
import type { ToolCallView } from '@own/types'

type Bucket = 'running' | 'failed' | 'done'

const props = withDefaults(
  defineProps<{ calls: ToolCallView[]; running?: boolean }>(),
  { running: false },
)

function bucketOf(call: ToolCallView): Bucket {
  const status = (call.status || '').toLowerCase()
  if (['failed', 'error', 'rejected', 'denied', 'timeout', 'cancelled', 'canceled'].includes(status)) {
    return 'failed'
  }
  if (['success', 'succeeded', 'completed', 'complete', 'done'].includes(status)) {
    return 'done'
  }
  if (status) return 'running'
  if (call.ok === true) return 'done'
  if (call.ok === false) return 'failed'
  return 'running'
}

const runningCount = computed(
  () => props.calls.filter((call) => bucketOf(call) === 'running').length,
)
const failedCount = computed(
  () => props.calls.filter((call) => bucketOf(call) === 'failed').length,
)
const doneCount = computed(
  () => props.calls.filter((call) => bucketOf(call) === 'done').length,
)

const active = computed(() => props.running || runningCount.value > 0)
const expanded = ref(active.value)

watch(active, (value) => {
  if (value) expanded.value = true
})
</script>

<template>
  <section v-if="calls.length" class="task-status" :class="{ active }">
    <button
      type="button"
      class="ts-head"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      <el-icon class="chevron" :class="{ open: expanded }" :size="14">
        <ArrowRight />
      </el-icon>
      <span class="ts-title">工具调用</span>
      <span class="ts-count">{{ calls.length }}</span>
      <span class="ts-flags">
        <span v-if="runningCount" class="flag running">
          <span class="dot" />进行中 {{ runningCount }}
        </span>
        <span v-if="failedCount" class="flag failed">失败 {{ failedCount }}</span>
        <span v-if="doneCount" class="flag done">完成 {{ doneCount }}</span>
      </span>
    </button>

    <el-collapse-transition>
      <div v-if="expanded" class="ts-body">
        <ToolCallCard
          v-for="call in calls"
          :key="call.id"
          :name="call.name"
          :status="call.status"
          :ok="call.ok"
          :duration-ms="call.durationMs"
          :arguments="call.arguments"
          :error="call.error"
        />
      </div>
    </el-collapse-transition>
  </section>
</template>

<style scoped>
.task-status {
  margin-top: 4px;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--sidebar);
}

.task-status.active {
  border-color: var(--el-color-primary-light-7);
  background: var(--bg);
}

.ts-head {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 8px 12px;
  border: 0;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}

.ts-head:hover {
  background: var(--surface);
}

.ts-head:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.chevron {
  flex: 0 0 auto;
  transition: transform 0.15s ease;
}

.chevron.open {
  transform: rotate(90deg);
}

.ts-title {
  color: var(--text);
  font-weight: 550;
}

.ts-count {
  min-width: 18px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--surface);
  color: var(--muted);
  font-size: 11.5px;
  line-height: 18px;
  text-align: center;
}

.ts-flags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-left: auto;
  font-size: 12px;
}

.flag {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
}

.flag.running {
  color: var(--accent);
}

.flag.failed {
  color: var(--danger);
}

.flag.done {
  color: var(--success);
}

.flag .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  animation: pulse 1.1s ease-in-out infinite;
}

.ts-body {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 0 10px 10px;
}

.ts-body :deep(.tool-card) {
  background: var(--bg);
}

@keyframes pulse {
  50% {
    opacity: 0.3;
  }
}

@media (max-width: 720px) {
  .ts-flags {
    gap: 6px;
  }
}
</style>
