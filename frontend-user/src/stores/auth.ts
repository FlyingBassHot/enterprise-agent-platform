import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { authApi } from '@own/api/user'
import { useFilesStore } from '@own/stores/files'
import { describeError } from '@own/api/client'
import type { UserProfile } from '@own/types'

const TOKEN_KEY = 'access_token'
const PROFILE_KEY = 'user_profile'

function loadProfile(): UserProfile | null {
  try {
    const raw = localStorage.getItem(PROFILE_KEY)
    return raw ? (JSON.parse(raw) as UserProfile) : null
  } catch {
    return null
  }
}

export const useAuthStore = defineStore('user-auth', () => {
  const token = ref(localStorage.getItem(TOKEN_KEY) || '')
  const user = ref<UserProfile | null>(loadProfile())
  const loading = ref(false)
  const error = ref('')

  const isAuthenticated = computed(() => Boolean(token.value))
  const displayName = computed(() => user.value?.display_name || user.value?.username || '用户')
  const role = computed(() => user.value?.role || user.value?.roles?.[0] || 'user')
  const roleLabel = computed(() => (role.value === 'admin' ? '管理员' : '普通用户'))
  const avatar = computed(() => user.value?.avatar || '')
  const permissions = computed(() => user.value?.permissions || [])

  function has(permission: string): boolean {
    return permissions.value.includes(permission)
  }

  function persist(nextToken: string, profile: UserProfile | null) {
    token.value = nextToken
    user.value = profile
    if (nextToken) localStorage.setItem(TOKEN_KEY, nextToken)
    else localStorage.removeItem(TOKEN_KEY)
    if (profile) localStorage.setItem(PROFILE_KEY, JSON.stringify(profile))
    else localStorage.removeItem(PROFILE_KEY)
  }

  async function login(username: string, password: string) {
    loading.value = true
    error.value = ''
    try {
      const data = await authApi.login(username, password)
      const nextToken = data.access_token || data.token || ''
      if (!nextToken) throw new Error('登录响应缺少访问令牌')
      const profile = data.user || (await authApi.me())
      useFilesStore().reset()
      persist(nextToken, profile)
      return profile
    } catch (err) {
      error.value = describeError(err)
      throw err
    } finally {
      loading.value = false
    }
  }

  async function fetchMe() {
    if (!token.value) return null
    try {
      const profile = await authApi.me()
      persist(token.value, profile)
      return profile
    } catch {
      // A rejected token must clear the in-memory session too: the HTTP
      // interceptor only removes localStorage, and leaving ``token`` set makes
      // the router guard retry /auth/me forever on the login page.
      logout()
      return null
    }
  }

  function updateProfile(patch: Partial<UserProfile>) {
    if (!user.value) return
    const next = { ...user.value, ...patch }
    persist(token.value, next)
  }

  function logout() {
    useFilesStore().reset()
    persist('', null)
  }

  return {
    token,
    user,
    loading,
    error,
    isAuthenticated,
    displayName,
    role,
    roleLabel,
    avatar,
    permissions,
    has,
    login,
    fetchMe,
    updateProfile,
    logout,
  }
})
