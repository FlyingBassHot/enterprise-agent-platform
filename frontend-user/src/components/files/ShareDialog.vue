<script setup lang="ts">
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { describeError } from '@own/api/client'
import { directoriesApi } from '@own/api/user'
import type { DirectoryPermission, UserFileEntry } from '@own/types'

const props = defineProps<{
  modelValue: boolean
  directory: UserFileEntry | null
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()

const grants = ref<DirectoryPermission[]>([])
const loading = ref(false)
const granteeId = ref('')
const permission = ref<'read' | 'write'>('read')

const READ_ALLOW = ['READ', 'DOWNLOAD']
const WRITE_ALLOW = ['READ', 'WRITE', 'CREATE', 'DELETE', 'DOWNLOAD']

function permissionLabel(grant: DirectoryPermission): string {
  if (grant.allow.includes('WRITE')) return '可写'
  if (grant.allow.includes('READ')) return '只读'
  return grant.allow.join(', ') || '无'
}

async function load() {
  const directory = props.directory
  if (!directory?.id) {
    grants.value = []
    return
  }
  loading.value = true
  try {
    grants.value = await directoriesApi.grants(directory.id)
  } catch (err) {
    grants.value = []
    ElMessage.error(`读取授权失败：${describeError(err)}`)
  } finally {
    loading.value = false
  }
}

async function add() {
  const directory = props.directory
  const target = granteeId.value.trim()
  if (!directory?.id || !target) {
    ElMessage.warning('请输入被授权用户的 ID')
    return
  }
  loading.value = true
  try {
    await directoriesApi.grant(directory.id, {
      granteeId: target,
      allow: permission.value === 'write' ? WRITE_ALLOW : READ_ALLOW,
    })
    ElMessage.success('授权已保存')
    granteeId.value = ''
    grants.value = await directoriesApi.grants(directory.id)
  } catch (err) {
    ElMessage.error(`授权失败：${describeError(err)}`)
  } finally {
    loading.value = false
  }
}

async function revoke(grant: DirectoryPermission) {
  const directory = props.directory
  if (!directory?.id) return
  try {
    await directoriesApi.revoke(directory.id, grant.grantee_id)
  } catch (err) {
    ElMessage.error(`撤销失败：${describeError(err)}`)
    return
  }
  ElMessage.success('授权已移除')
  await load()
}

function onOpen() {
  granteeId.value = ''
  permission.value = 'read'
  void load()
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="共享权限"
    width="min(520px, calc(100vw - 32px))"
    @update:model-value="emit('update:modelValue', $event)"
    @open="onOpen"
  >
    <div class="share-body">
      <p class="share-target">
        <strong>{{ directory?.name || '目录' }}</strong>
        <span class="muted">为其他用户配置此目录的访问权限；权限始终由服务端校验。</span>
      </p>

      <div v-loading="loading" class="share-grants">
        <div v-for="grant in grants" :key="grant.grantee_id" class="grant-row">
          <span class="grantee">{{ grant.grantee_id }}</span>
          <el-tag size="small" :type="grant.allow.includes('WRITE') ? 'success' : 'info'">
            {{ permissionLabel(grant) }}
          </el-tag>
          <el-button link type="danger" size="small" @click="revoke(grant)">移除</el-button>
        </div>
        <p v-if="!loading && !grants.length" class="muted share-empty">该目录还没有授权记录。</p>
      </div>

      <div class="share-add">
        <el-input v-model="granteeId" placeholder="被授权用户 ID" size="small" class="share-id" />
        <el-select v-model="permission" size="small" class="share-perm">
          <el-option label="只读" value="read" />
          <el-option label="可写" value="write" />
        </el-select>
        <el-button size="small" type="primary" :loading="loading" @click="add">添加</el-button>
      </div>
    </div>
  </el-dialog>
</template>

<style scoped>
.share-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.share-target {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  font-size: 13px;
}

.share-target .muted {
  font-size: 12px;
}

.share-grants {
  min-height: 72px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
}

.grant-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--border);
}

.grant-row:last-child {
  border-bottom: 0;
}

.grantee {
  flex: 1 1 auto;
  overflow: hidden;
  font-family: var(--font-mono);
  font-size: 12px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.share-empty {
  margin: 0;
  padding: 18px 12px;
  font-size: 12px;
  text-align: center;
}

.share-add {
  display: flex;
  gap: 8px;
}

.share-id {
  flex: 1 1 auto;
}

.share-perm {
  width: 96px;
}
</style>
