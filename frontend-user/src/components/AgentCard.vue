<script setup lang="ts">
import { computed } from 'vue'
import { ChatDotRound } from '@element-plus/icons-vue'
import { formatDuration } from '@shared/utils/format'
import type { AgentView } from '@own/types'

const props = defineProps<{ agent: AgentView; active?: boolean }>()
const emit = defineEmits<{ select: [agent: AgentView] }>()

const runningText = computed(() => {
  const agent = props.agent
  if (agent.running === null) return '未知'
  return agent.maxConcurrency ? `${agent.running}/${agent.maxConcurrency}` : `${agent.running}`
})

const queueText = computed(() => {
  const agent = props.agent
  if (agent.queued === null) return '未知'
  return agent.maxQueueSize ? `${agent.queued}/${agent.maxQueueSize}` : `${agent.queued}`
})

const durationText = computed(() =>
  props.agent.avgDurationMs === null ? '未知' : formatDuration(props.agent.avgDurationMs),
)

const successText = computed(() =>
  props.agent.successRate === null ? '未知' : `${props.agent.successRate.toFixed(1)}%`,
)

const utilizationText = computed(() =>
  props.agent.utilization === null ? '未知' : `${props.agent.utilization.toFixed(0)}%`,
)

const utilizationTone = computed(() => {
  const value = props.agent.utilization
  if (value === null) return '#1f6fa8'
  if (value >= 85) return '#dc4446'
  if (value >= 60) return '#e6a23c'
  return '#1f6fa8'
})

const initials = computed(() => (props.agent.displayName || 'A').slice(0, 1).toUpperCase())
</script>

<template>
  <article class="agent-card" :class="{ active, offline: !agent.online }">
    <header class="agent-head">
      <el-avatar :size="42" :src="agent.avatar || undefined">{{ initials }}</el-avatar>
      <div class="agent-title">
        <div class="agent-name-row">
          <h3>{{ agent.displayName }}</h3>
          <span class="status" :class="{ online: agent.online }">
            <i class="dot" />{{ agent.online ? '在线' : '离线' }}
          </span>
        </div>
        <p>{{ agent.description || '暂无描述' }}</p>
      </div>
    </header>

    <div class="metrics">
      <div class="metric">
        <span class="metric-label">运行 / 最大并发</span>
        <span class="metric-value">{{ runningText }}</span>
      </div>
      <div class="metric">
        <span class="metric-label">排队</span>
        <span class="metric-value">{{ queueText }}</span>
      </div>
      <div class="metric">
        <span class="metric-label">平均耗时</span>
        <span class="metric-value">{{ durationText }}</span>
      </div>
      <div class="metric">
        <span class="metric-label">成功率</span>
        <span class="metric-value">{{ successText }}</span>
      </div>
    </div>

    <div class="occupancy">
      <div class="occupancy-head">
        <span>占用率</span>
        <span>{{ utilizationText }}</span>
      </div>
      <el-progress
        v-if="agent.utilization !== null"
        :percentage="Number(agent.utilization.toFixed(1))"
        :stroke-width="6"
        :show-text="false"
        :color="utilizationTone"
      />
    </div>

    <footer class="agent-foot">
      <el-tag type="info" size="small" effect="plain">
        {{ agent.version ? `v${agent.version}` : '已发布' }}
      </el-tag>
      <el-button type="primary" size="small" :icon="ChatDotRound" @click="emit('select', agent)">
        开始对话
      </el-button>
    </footer>
  </article>
</template>

<style scoped>
.agent-card {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 18px;
  background: var(--app-surface);
  border: 1px solid var(--app-border);
  border-radius: 16px;
  box-shadow: 0 1px 2px rgba(23, 32, 51, 0.03);
  transition:
    border-color 0.12s ease,
    box-shadow 0.12s ease,
    transform 0.12s ease;
}

.agent-card:hover {
  border-color: rgba(47, 107, 255, 0.4);
  box-shadow: 0 8px 24px rgba(47, 107, 255, 0.1);
  transform: translateY(-1px);
}

.agent-card.active {
  border-color: var(--el-color-primary);
}

.agent-head {
  display: flex;
  gap: 12px;
  min-width: 0;
}

.agent-title {
  min-width: 0;
  flex: 1 1 auto;
}

.agent-name-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.agent-name-row h3 {
  margin: 0;
  font-size: 15px;
  letter-spacing: -0.1px;
}

.agent-title p {
  margin: 5px 0 0;
  font-size: 12px;
  color: var(--app-muted);
  line-height: 1.55;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.status {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 10.5px;
  color: var(--app-muted);
}

.status .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #cbd5e1;
}

.status.online .dot {
  background: #22c55e;
  box-shadow: 0 0 0 3px rgba(34, 197, 94, 0.16);
}

.metrics {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px 14px;
}

.metric {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.metric-label {
  font-size: 10.5px;
  color: var(--app-muted);
}

.metric-value {
  font-size: 13px;
  font-weight: 620;
}

.occupancy {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.occupancy-head {
  display: flex;
  justify-content: space-between;
  font-size: 11px;
  color: var(--app-muted);
}

.agent-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 2px;
}

@media (max-width: 620px) {
  .metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
