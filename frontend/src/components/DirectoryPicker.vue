<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { ArrowUp, Folder, FolderOpened, Refresh } from '@element-plus/icons-vue'
import { fileRootsApi } from '@/api/platform'
import type { DirectoryEntry, DirectoryListing, FileRootInfo } from '@/types/api'

const props = defineProps<{
  modelValue: boolean
  title?: string
  ownerId?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  created: [root: FileRootInfo]
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

const listing = ref<DirectoryListing | null>(null)
const loading = ref(false)
const creating = ref(false)
const error = ref('')
const name = ref('')

let requestToken = 0

function describeError(value: unknown): string {
  if (typeof value === 'object' && value !== null && 'response' in value) {
    const response = (
      value as { response?: { data?: { message?: string } } }
    ).response
    if (response?.data?.message) return response.data.message
  }
  return value instanceof Error && /[\u4e00-\u9fff]/.test(value.message) ? value.message : '请求失败'
}

async function load(path?: string) {
  const token = ++requestToken
  loading.value = true
  error.value = ''
  try {
    const data = await fileRootsApi.browse(path)
    if (token !== requestToken) return
    listing.value = data
    name.value = data.name || ''
  } catch (err) {
    if (token === requestToken) {
      listing.value = null
      error.value = describeError(err)
    }
  } finally {
    if (token === requestToken) loading.value = false
  }
}

function enter(entry: DirectoryEntry) {
  void load(entry.path)
}

function goUp() {
  if (listing.value?.parent) void load(listing.value.parent)
}

async function choose() {
  const current = listing.value
  if (!current) return
  creating.value = true
  error.value = ''
  try {
    const root = await fileRootsApi.registerPath({
      path: current.path,
      name: name.value.trim(),
      owner_id: props.ownerId || undefined,
    })
    ElMessage.success(`已添加工作区：${root.name}`)
    emit('created', root)
    visible.value = false
  } catch (err) {
    error.value = describeError(err)
  } finally {
    creating.value = false
  }
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) void load()
  },
)
</script>

<template>
  <el-dialog
    v-model="visible"
    :title="title || '选择本地目录作为工作区'"
    width="620px"
    destroy-on-close
  >
    <div class="directory-picker">
      <div class="picker-toolbar">
        <el-button
          size="small"
          :icon="ArrowUp"
          :disabled="!listing?.parent"
          @click="goUp"
        >
          上一级
        </el-button>
        <span class="picker-path" :title="listing?.path">
          {{ listing?.path || '正在加载…' }}
        </span>
        <el-button
          size="small"
          :icon="Refresh"
          :loading="loading"
          circle
          @click="load(listing?.path)"
        />
      </div>

      <el-alert
        v-if="error"
        type="error"
        :closable="false"
        show-icon
        :title="error"
      />

      <div v-loading="loading" class="directory-list">
        <button
          v-for="entry in listing?.entries || []"
          :key="entry.path"
          type="button"
          class="directory-row"
          @click="enter(entry)"
        >
          <el-icon><Folder /></el-icon>
          <span>{{ entry.name }}</span>
        </button>
        <div
          v-if="!loading && listing && listing.entries.length === 0"
          class="empty-hint"
        >
          当前目录没有子目录，可以直接选择此目录。
        </div>
        <div
          v-if="!loading && !listing && !error"
          class="empty-hint"
        >
          未配置可浏览的本地根目录。
        </div>
      </div>

      <div class="picker-footer">
        <div class="picker-name">
          <el-icon><FolderOpened /></el-icon>
          <el-input
            v-model="name"
            size="small"
            maxlength="120"
            placeholder="工作区名称"
          />
        </div>
        <el-button
          type="primary"
          :loading="creating"
          :disabled="!listing || loading"
          @click="choose"
        >
          选择此目录
        </el-button>
      </div>
    </div>
  </el-dialog>
</template>

<style scoped>
.directory-picker {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.picker-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.picker-path {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 4px 8px;
  border-radius: 6px;
  background: var(--app-bg);
  color: var(--app-muted);
  font-size: 12px;
}

.directory-list {
  min-height: 240px;
  max-height: 360px;
  overflow-y: auto;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  padding: 6px;
}

.directory-row {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  padding: 9px 10px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--app-text);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}

.directory-row:hover {
  background: var(--app-bg);
}

.empty-hint {
  padding: 24px 12px;
  text-align: center;
  color: var(--app-muted);
  font-size: 12px;
}

.picker-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.picker-name {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--app-muted);
  flex: 1 1 auto;
  min-width: 0;
}
</style>
