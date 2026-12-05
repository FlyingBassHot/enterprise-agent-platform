<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Collection, Delete, Refresh } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import { memoriesApi } from '@/api/platform'
import type { MemoryInfo } from '@/types/api'
import { formatDate } from '@/utils/format'

const memories = ref<MemoryInfo[]>([])
const loading = ref(false)
const error = ref('')
const deletingId = ref('')
const clearing = ref(false)

const kindLabels: Record<string, string> = {
  fact: '事实',
  preference: '偏好',
  goal: '目标',
  profile: '画像',
}

const kindTagTypes: Record<string, 'success' | 'warning' | 'danger' | 'info'> = {
  fact: 'info',
  preference: 'success',
  goal: 'warning',
  profile: 'danger',
}

const summary = computed(() => {
  if (!memories.value.length) return ''
  const confidence =
    memories.value.reduce((total, item) => total + item.confidence, 0) / memories.value.length
  return `共 ${memories.value.length} 条 · 平均置信度 ${(confidence * 100).toFixed(0)}%`
})

function describeError(value: unknown): string {
  if (typeof value === 'object' && value !== null && 'response' in value) {
    const response = (value as { response?: { data?: { message?: string } } }).response
    if (response?.data?.message) return response.data.message
  }
  return value instanceof Error ? value.message : '请求失败'
}

function kindLabel(kind: string): string {
  return kindLabels[kind] || kind || '未知'
}

function kindTagType(kind: string): 'success' | 'warning' | 'danger' | 'info' {
  return kindTagTypes[kind] || 'info'
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    memories.value = await memoriesApi.list()
  } catch (err) {
    memories.value = []
    error.value = describeError(err)
  } finally {
    loading.value = false
  }
}

async function removeMemory(memory: MemoryInfo) {
  try {
    await ElMessageBox.confirm(
      `确定删除这条记忆吗？\n\n「${memory.content}」\n\n删除后该记忆将不再用于后续对话。`,
      '删除记忆',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  deletingId.value = memory.id
  try {
    await memoriesApi.remove(memory.id)
    memories.value = memories.value.filter((item) => item.id !== memory.id)
    ElMessage.success('记忆已删除')
  } catch {
    // interceptor surfaces the backend message
  } finally {
    deletingId.value = ''
  }
}

async function clearMemories() {
  try {
    await ElMessageBox.confirm(
      `确定清空全部 ${memories.value.length} 条长期记忆吗？该操作不可撤销。`,
      '清空长期记忆',
      {
        confirmButtonText: '全部清空',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  clearing.value = true
  try {
    await memoriesApi.clear()
    memories.value = []
    ElMessage.success('长期记忆已清空')
  } catch {
    // interceptor surfaces the backend message
  } finally {
    clearing.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="page-stack">
    <PageHeader
      title="长期记忆"
      subtitle="平台会自动提取跨对话仍有用的用户事实、偏好与目标，你也可以在这里查看并删除它们"
    >
      <template #actions>
        <span v-if="summary" class="muted summary">{{ summary }}</span>
        <el-button :loading="loading" @click="load">
          <el-icon><Refresh /></el-icon>
          刷新
        </el-button>
        <el-button
          type="danger"
          plain
          :icon="Delete"
          :disabled="!memories.length || loading"
          :loading="clearing"
          @click="clearMemories"
        >
          清空全部
        </el-button>
      </template>
    </PageHeader>

    <el-alert type="info" :closable="false" show-icon
      title="记忆仅对你本人可见，用于让 Agent 在后续对话中延续你的偏好与背景；平台不会在此展示其他用户的数据。" />

    <el-alert v-if="error" type="error" :closable="false" show-icon :title="error">
      <el-button link type="primary" @click="load">重试</el-button>
    </el-alert>

    <div class="card table-card">
      <el-table
        v-loading="loading"
        :data="memories"
        row-key="id"
        class="memory-table"
        empty-text="暂时没有长期记忆"
      >
        <el-table-column label="类型" width="96">
          <template #default="{ row }">
            <el-tag size="small" effect="light" round :type="kindTagType(row.kind)">
              {{ kindLabel(row.kind) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="记忆内容" min-width="320">
          <template #default="{ row }">
            <div class="memory-content">{{ row.content }}</div>
            <div v-if="row.conversation_id" class="muted mono memory-source">
              来源对话 {{ row.conversation_id }}
            </div>
          </template>
        </el-table-column>
        <el-table-column label="置信度" width="120">
          <template #default="{ row }">
            <el-progress
              :percentage="Math.round(row.confidence * 100)"
              :stroke-width="7"
              :show-text="false"
            />
            <span class="muted confidence">{{ (row.confidence * 100).toFixed(0) }}%</span>
          </template>
        </el-table-column>
        <el-table-column label="更新时间" width="168">
          <template #default="{ row }">
            {{ formatDate(row.updated_at) }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="80" fixed="right">
          <template #default="{ row }">
            <el-button
              link
              type="danger"
              :loading="deletingId === row.id"
              @click="removeMemory(row)"
            >
              删除
            </el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty
            :image-size="90"
            description="暂时没有长期记忆，持续对话后平台会自动积累"
          />
        </template>
      </el-table>
    </div>

    <div class="card hint-card">
      <div class="hint-icon">
        <el-icon><Collection /></el-icon>
      </div>
      <div>
        <div class="hint-title">关于长期记忆</div>
        <p class="muted">
          记忆由对话自动抽取并按内容去重，不会记录一次性任务细节或密钥等敏感信息。删除后立即生效，后续对话将不再引用。
        </p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.summary {
  align-self: center;
  font-size: 12px;
  margin-right: 4px;
}

.table-card {
  padding: 4px 4px 8px;
}

.memory-content {
  font-size: 13.5px;
  line-height: 1.6;
  color: var(--app-text);
  white-space: pre-wrap;
  word-break: break-word;
}

.memory-source {
  font-size: 11px;
  margin-top: 4px;
}

.confidence {
  display: block;
  font-size: 11px;
  margin-top: 2px;
}

.hint-card {
  display: flex;
  gap: 14px;
  align-items: flex-start;
  padding: 16px 18px;
}

.hint-icon {
  width: 34px;
  height: 34px;
  flex: none;
  border-radius: 10px;
  display: grid;
  place-items: center;
  color: var(--el-color-primary);
  background: rgba(47, 107, 255, 0.1);
  font-size: 17px;
}

.hint-title {
  font-size: 13px;
  font-weight: 620;
  margin-bottom: 6px;
}

.hint-card p {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.7;
}
</style>
