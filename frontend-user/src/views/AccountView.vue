<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Refresh, SwitchButton } from '@element-plus/icons-vue'
import QuotaBar from '@own/components/QuotaBar.vue'
import { describeError } from '@own/api/client'
import { storageApi } from '@own/api/user'
import { useAuthStore } from '@own/stores/auth'
import type { StorageQuota } from '@own/types'
import { formatBytes, formatDate } from '@shared/utils/format'

const auth = useAuthStore()
const router = useRouter()
const quota = ref<StorageQuota | null>(null)
const loading = ref(false)
const error = ref('')

const initials = computed(() => (auth.displayName || 'U').slice(0, 1).toUpperCase())

const profileQuota = computed(() => {
  const declared = auth.user?.storage_quota_bytes ?? auth.user?.storage_quota ?? 0
  return quota.value ? quota.value.quotaBytes : declared
})

const profileUsed = computed(() => (quota.value ? quota.value.usedBytes : 0))

const roleTag = computed(() => (auth.role === 'admin' ? 'warning' : 'primary'))

async function loadQuota() {
  loading.value = true
  error.value = ''
  try {
    quota.value = await storageApi.quota()
  } catch (err) {
    error.value = describeError(err)
  } finally {
    loading.value = false
  }
}

async function refresh() {
  await Promise.all([auth.fetchMe(), loadQuota()])
  ElMessage.success('账户信息已刷新')
}

async function logout() {
  auth.logout()
  await router.push('/login')
}

onMounted(() => {
  void loadQuota()
})
</script>

<template>
  <div class="account-page">
    <div class="account-grid">
      <section class="card profile-card">
        <div class="profile-head">
          <el-avatar :size="64" :src="auth.avatar || undefined">{{ initials }}</el-avatar>
          <div class="profile-title">
            <h1>{{ auth.displayName }}</h1>
            <div class="profile-sub">
              <span class="mono">@{{ auth.user?.username }}</span>
              <el-tag :type="roleTag" size="small" effect="light">{{ auth.roleLabel }}</el-tag>
            </div>
          </div>
        </div>

        <dl class="meta-list">
          <div>
            <dt>账户 ID</dt>
            <dd class="mono">{{ auth.user?.id || '-' }}</dd>
          </div>
          <div>
            <dt>角色</dt>
            <dd>{{ auth.roleLabel }}</dd>
          </div>
          <div>
            <dt>账户状态</dt>
            <dd>
              <el-tag
                :type="auth.user?.status === 'disabled' ? 'danger' : 'success'"
                size="small"
                effect="plain"
              >
                {{ auth.user?.status === 'disabled' ? '已禁用' : '正常' }}
              </el-tag>
            </dd>
          </div>
          <div>
            <dt>创建时间</dt>
            <dd>{{ formatDate(auth.user?.created_at) }}</dd>
          </div>
        </dl>

        <div class="actions">
          <el-button :icon="Refresh" :loading="loading" @click="refresh">刷新</el-button>
          <el-button type="danger" plain :icon="SwitchButton" @click="logout">退出登录</el-button>
        </div>
      </section>

      <section class="card storage-card">
        <h2>存储</h2>
        <QuotaBar :used="profileUsed" :quota="profileQuota" />
        <dl v-if="quota" class="storage-breakdown">
          <div>
            <dt>文件</dt>
            <dd>{{ formatBytes(quota.fileBytes ?? 0) }}</dd>
          </div>
          <div>
            <dt>生成产物</dt>
            <dd>{{ formatBytes(quota.artifactBytes ?? 0) }}</dd>
          </div>
          <div>
            <dt>剩余</dt>
            <dd>{{ formatBytes(quota.remainingBytes ?? 0) }}</dd>
          </div>
        </dl>
        <el-alert
          v-if="error"
          type="error"
          :closable="false"
          show-icon
          :title="error"
          class="quota-error"
        />
        <div class="storage-note">
          个人文件、对话附件占用同一配额；共享目录中的文件计入目录所有者配额。
        </div>
        <el-button text type="primary" @click="router.push('/files')">前往文件空间 →</el-button>
      </section>
    </div>
  </div>
</template>

<style scoped>
.account-page {
  padding: 24px;
  max-width: 1000px;
  width: 100%;
  margin: 0 auto;
}

.account-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

.profile-card,
.storage-card {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.profile-head {
  display: flex;
  align-items: center;
  gap: 16px;
}

.profile-title h1 {
  margin: 0 0 6px;
  font-size: 20px;
  letter-spacing: -0.2px;
}

.profile-sub {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--app-muted);
  font-size: 12px;
}

.meta-list {
  margin: 0;
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px 18px;
}

.meta-list div {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.meta-list dt {
  font-size: 10.5px;
  color: var(--app-muted);
  text-transform: uppercase;
  letter-spacing: 0.4px;
}

.meta-list dd {
  margin: 0;
  font-size: 12.5px;
  word-break: break-all;
}

.actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  padding-top: 4px;
}

.storage-card h2 {
  margin: 0;
  font-size: 15px;
}

.quota-error {
  margin-top: 4px;
}

.storage-breakdown {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  margin: 0;
}

.storage-breakdown div {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.storage-breakdown dt {
  font-size: 10.5px;
  color: var(--app-muted);
}

.storage-breakdown dd {
  margin: 0;
  font-size: 12.5px;
  font-weight: 600;
}

.storage-note {
  font-size: 11.5px;
  color: var(--app-muted);
  line-height: 1.7;
}

@media (max-width: 860px) {
  .account-page {
    padding: 16px;
  }

  .account-grid {
    grid-template-columns: 1fr;
  }

  .meta-list {
    grid-template-columns: 1fr;
  }
}
</style>
