<script setup lang="ts">
import { computed } from 'vue'
import type { ApprovalInfo } from '@own/types'

const props = defineProps<{
  approval: ApprovalInfo
  canDecide: boolean
  loading: boolean
}>()

const emit = defineEmits<{
  decide: [approved: boolean]
}>()

const risk = computed(() => {
  const payload = props.approval.payload || {}
  return String(payload.risk_level || 'high')
})

const reason = computed(() => {
  const policy = (props.approval.payload || {}).policy as
    | { reason?: string }
    | undefined
  return policy?.reason || '该工具调用需要人工确认'
})

const argumentsText = computed(() => {
  const text = JSON.stringify(props.approval.arguments || {}, null, 2)
  return text.length > 4000 ? `${text.slice(0, 4000)}\n…（已截断）` : text
})
</script>

<template>
  <section class="approval-prompt" aria-label="工具调用等待审批">
    <div class="approval-head">
      <div>
        <strong>工具调用等待审批</strong>
        <span class="approval-risk">{{ risk }} 风险</span>
      </div>
      <span class="approval-tool">{{ approval.tool_name }}</span>
    </div>
    <p class="approval-reason">{{ reason }}</p>
    <details class="approval-details">
      <summary>查看调用参数</summary>
      <pre>{{ argumentsText }}</pre>
    </details>
    <div class="approval-actions">
      <template v-if="canDecide">
        <el-button
          type="danger"
          plain
          size="small"
          :loading="loading"
          @click="emit('decide', false)"
        >
          拒绝
        </el-button>
        <el-button
          type="primary"
          size="small"
          :loading="loading"
          @click="emit('decide', true)"
        >
          批准并继续
        </el-button>
      </template>
      <span v-else class="approval-denied">当前账号没有审批权限，请联系管理员处理。</span>
    </div>
  </section>
</template>

<style scoped>
.approval-prompt {
  margin: 0 0 10px;
  padding: 12px 14px;
  border: 1px solid color-mix(in srgb, var(--warning) 42%, var(--border));
  border-radius: 12px;
  background: color-mix(in srgb, var(--warning) 8%, var(--bg));
}
.approval-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  color: var(--text);
  font-size: 13px;
}
.approval-risk {
  margin-left: 8px;
  color: var(--warning);
  font-size: 11px;
  text-transform: uppercase;
}
.approval-tool {
  overflow: hidden;
  max-width: 50%;
  color: var(--muted);
  font-family: var(--app-mono, ui-monospace, monospace);
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.approval-reason {
  margin: 6px 0 8px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}
.approval-details {
  color: var(--muted);
  font-size: 12px;
}
.approval-details summary {
  cursor: pointer;
  user-select: none;
}
.approval-details pre {
  max-height: 180px;
  margin: 8px 0;
  padding: 10px;
  overflow: auto;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text);
  font-family: var(--app-mono, ui-monospace, monospace);
  font-size: 11px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
}
.approval-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 10px;
}
.approval-denied {
  color: var(--muted);
  font-size: 12px;
}
</style>
