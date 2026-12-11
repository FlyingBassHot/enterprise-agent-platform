import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@own/stores/auth'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('@own/views/LoginView.vue'),
      meta: { public: true, title: '登录' },
    },
    {
      path: '/',
      component: () => import('@own/layouts/UserLayout.vue'),
      children: [
        { path: '', redirect: '/chat' },
        {
          path: 'chat/:agentId?',
          name: 'chat',
          component: () => import('@own/views/ChatView.vue'),
          meta: { title: '对话' },
        },
        {
          path: 'files',
          name: 'files',
          component: () => import('@own/views/FilesView.vue'),
          meta: { title: '文件' },
        },
        {
          path: 'knowledge',
          name: 'knowledge',
          component: () => import('@own/views/KnowledgeView.vue'),
          meta: { title: '我的知识库' },
        },
        {
          path: 'memory',
          name: 'memory',
          component: () => import('@own/views/MemoryView.vue'),
          meta: { title: '长期记忆' },
        },
      ],
    },
    { path: '/:pathMatch(.*)*', redirect: '/chat' },
  ],
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  if (to.meta.public) {
    if (to.name === 'login' && auth.isAuthenticated) return { name: 'chat' }
    return true
  }
  if (!auth.isAuthenticated) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  if (!auth.user) {
    await auth.fetchMe()
  }
  if (!auth.isAuthenticated || !auth.user) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  return true
})

router.afterEach((to) => {
  document.title = to.meta.title ? `${to.meta.title} · Agent 工作台` : 'Agent 工作台'
})

export default router
