<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ChatDotRound, FolderOpened, SwitchButton, User } from '@element-plus/icons-vue'
import { useAuthStore } from '@own/stores/auth'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

const navItems = [
  { path: '/chat', label: '对话', icon: ChatDotRound },
  { path: '/files', label: '文件', icon: FolderOpened },
  { path: '/account', label: '账户', icon: User },
]

const activePath = computed(() => {
  if (route.path.startsWith('/chat')) return '/chat'
  if (route.path.startsWith('/files')) return '/files'
  if (route.path.startsWith('/account')) return '/account'
  return '/chat'
})

const initials = computed(() => {
  const name = auth.displayName || ''
  return name.slice(0, 1).toUpperCase() || 'U'
})

async function handleCommand(command: string) {
  if (command !== 'logout') return
  auth.logout()
  await router.push('/login')
}
</script>

<template>
  <div class="user-shell">
    <header class="topbar">
      <router-link class="brand" to="/chat">
        <span class="brand-mark">A</span>
        <span class="brand-text">
          <strong>Agent 工作台</strong>
          <small>个人空间 · 授权 Agent</small>
        </span>
      </router-link>

      <nav class="nav" aria-label="主导航">
        <router-link
          v-for="item in navItems"
          :key="item.path"
          :to="item.path"
          class="nav-item"
          :class="{ active: activePath === item.path }"
        >
          <el-icon><component :is="item.icon" /></el-icon>
          <span>{{ item.label }}</span>
        </router-link>
      </nav>

      <el-dropdown trigger="click" @command="handleCommand">
        <button type="button" class="user-chip">
          <el-avatar :size="30" :src="auth.avatar || undefined">{{ initials }}</el-avatar>
          <span class="user-meta">
            <span>{{ auth.displayName }}</span>
            <small>{{ auth.roleLabel }}</small>
          </span>
        </button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="account" @click="router.push('/account')">
              <el-icon><User /></el-icon> 账户信息
            </el-dropdown-item>
            <el-dropdown-item command="logout" divided>
              <el-icon><SwitchButton /></el-icon> 退出登录
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </header>

    <main class="page">
      <router-view v-slot="{ Component }">
        <transition name="fade" mode="out-in">
          <component :is="Component" />
        </transition>
      </router-view>
    </main>
  </div>
</template>

<style scoped>
.user-shell {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  background: var(--app-bg);
}

.topbar {
  height: 56px;
  flex: none;
  display: flex;
  align-items: center;
  gap: 20px;
  padding: 0 20px;
  background: var(--app-surface);
  border-bottom: 1px solid var(--app-border);
  position: sticky;
  top: 0;
  z-index: 100;
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.brand-mark {
  width: 32px;
  height: 32px;
  border-radius: 9px;
  display: grid;
  place-items: center;
  color: #fff;
  font-weight: 750;
  background: linear-gradient(135deg, #2f6bff, #7c3aed);
}

.brand-text {
  display: flex;
  flex-direction: column;
  line-height: 1.2;
}

.brand-text strong {
  font-size: 13.5px;
}

.brand-text small {
  font-size: 10.5px;
  color: var(--app-muted);
}

.nav {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: 1 1 auto;
}

.nav-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 12px;
  border-radius: 9px;
  color: var(--app-muted);
  font-size: 13px;
  font-weight: 550;
}

.nav-item:hover {
  background: rgba(47, 107, 255, 0.06);
}

.nav-item.active {
  color: var(--el-color-primary);
  background: rgba(47, 107, 255, 0.1);
}

.user-chip {
  display: flex;
  align-items: center;
  gap: 8px;
  border: 0;
  background: transparent;
  font: inherit;
  color: inherit;
  cursor: pointer;
  padding: 4px 6px;
  border-radius: 9px;
}

.user-chip:hover {
  background: rgba(47, 107, 255, 0.06);
}

.user-meta {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  line-height: 1.25;
  font-size: 12px;
}

.user-meta small {
  color: var(--app-muted);
  font-size: 10.5px;
}

.page {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

@media (max-width: 720px) {
  .topbar {
    gap: 8px;
    padding: 0 10px;
  }

  .brand-text small,
  .user-meta {
    display: none;
  }

  .nav {
    justify-content: center;
  }

  .nav-item {
    padding: 7px 9px;
  }
}
</style>
