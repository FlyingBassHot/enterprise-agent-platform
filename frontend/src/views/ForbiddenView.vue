<script setup lang="ts">
import { useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const auth = useAuthStore()

function signOut() {
  auth.logout()
  router.replace({ name: 'login' })
}
</script>

<template>
  <div class="forbidden">
    <div class="code">403</div>
    <p>当前账号没有管理端访问权限。</p>
    <p class="hint">普通用户请使用用户端入口（默认 8081 端口），或联系管理员分配角色。</p>
    <div class="actions">
      <el-button type="primary" @click="signOut">退出登录</el-button>
    </div>
  </div>
</template>

<style scoped>
.forbidden {
  min-height: 100vh;
  display: grid;
  place-content: center;
  justify-items: center;
  gap: 12px;
  padding: 32px;
  text-align: center;
  background: var(--app-bg);
}

.code {
  font-size: 72px;
  font-weight: 800;
  letter-spacing: -4px;
  color: var(--el-color-primary);
}

p {
  margin: 0;
  color: var(--app-text);
}

.hint {
  max-width: 360px;
  color: var(--app-muted);
  font-size: 13px;
  line-height: 1.6;
}

.actions {
  margin-top: 8px;
}
</style>
