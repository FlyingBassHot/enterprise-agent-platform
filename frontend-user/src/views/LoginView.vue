<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Lock, User } from '@element-plus/icons-vue'
import { useAuthStore } from '@own/stores/auth'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()
const form = reactive({ username: '', password: '' })
const submitting = ref(false)

async function submit() {
  if (!form.username.trim() || !form.password) {
    ElMessage.warning('请输入用户名和密码')
    return
  }
  submitting.value = true
  try {
    await auth.login(form.username.trim(), form.password)
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/chat'
    await router.replace(redirect.startsWith('/') ? redirect : '/chat')
  } catch {
    // The API client already surfaced the backend message.
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="login-page">
    <div class="login-panel">
      <div class="login-brand">
        <div class="logo">A</div>
        <h1>Agent 工作台</h1>
        <p>使用管理员分配的账号登录，与获授权的 Agent 对话并管理个人文件。</p>
        <ul class="highlights">
          <li>流式对话与产物预览</li>
          <li>个人文件空间与配额</li>
          <li>授权目录共享</li>
        </ul>
      </div>

      <div class="login-card">
        <h2>登录</h2>
        <el-form label-position="top" @submit.prevent="submit">
          <el-form-item label="用户名">
            <el-input
              v-model="form.username"
              size="large"
              :prefix-icon="User"
              autocomplete="username"
              placeholder="请输入用户名"
            />
          </el-form-item>
          <el-form-item label="密码">
            <el-input
              v-model="form.password"
              type="password"
              size="large"
              show-password
              :prefix-icon="Lock"
              autocomplete="current-password"
              placeholder="请输入密码"
              @keyup.enter="submit"
            />
          </el-form-item>
          <el-button
            type="primary"
            size="large"
            class="submit"
            :loading="submitting || auth.loading"
            @click="submit"
          >
            进入工作台
          </el-button>
        </el-form>
        <p class="hint">账号由管理员创建；若忘记密码请联系管理员重置。</p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.login-page {
  min-height: 100vh;
  display: grid;
  place-items: center;
  padding: 32px;
  background:
    radial-gradient(900px 600px at 15% 10%, rgba(47, 107, 255, 0.18), transparent 60%),
    radial-gradient(800px 500px at 90% 90%, rgba(124, 58, 237, 0.14), transparent 60%),
    #0b1220;
}

.login-panel {
  width: min(920px, 100%);
  display: grid;
  grid-template-columns: 1.1fr 1fr;
  gap: 16px;
  align-items: center;
}

.login-brand {
  color: #fff;
  padding: 24px 20px;
}

.logo {
  width: 52px;
  height: 52px;
  border-radius: 14px;
  display: grid;
  place-items: center;
  font-weight: 750;
  font-size: 22px;
  background: linear-gradient(135deg, #2f6bff, #7c3aed);
  margin-bottom: 22px;
}

.login-brand h1 {
  font-size: 30px;
  margin: 0 0 12px;
  line-height: 1.25;
}

.login-brand p {
  color: #93a4c3;
  margin: 0;
  line-height: 1.7;
  font-size: 13px;
}

.highlights {
  margin: 20px 0 0;
  padding: 0;
  list-style: none;
  color: #c3d0e6;
  font-size: 12.5px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.highlights li::before {
  content: '·';
  color: #7c9cff;
  margin-right: 8px;
  font-weight: 700;
}

.login-card {
  background: rgba(255, 255, 255, 0.97);
  border-radius: 18px;
  padding: 28px;
  box-shadow: 0 24px 80px rgba(0, 0, 0, 0.35);
}

.login-card h2 {
  margin: 0 0 18px;
  font-size: 18px;
}

.submit {
  width: 100%;
  margin-top: 6px;
}

.hint {
  margin: 14px 0 0;
  color: var(--app-muted);
  font-size: 11.5px;
  line-height: 1.6;
}

@media (max-width: 820px) {
  .login-page {
    padding: 18px;
  }

  .login-panel {
    grid-template-columns: 1fr;
  }

  .login-brand {
    padding: 8px 4px 0;
  }

  .login-brand h1 {
    font-size: 24px;
  }

  .highlights {
    display: none;
  }
}
</style>
