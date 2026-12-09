import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/LoginView.vue'),
      meta: { public: true, title: '登录' },
    },
    {
      path: '/forbidden',
      name: 'forbidden',
      component: () => import('@/views/ForbiddenView.vue'),
      meta: { title: '无权限' },
    },
    {
      path: '/',
      component: () => import('@/layouts/MainLayout.vue'),
      redirect: '/dashboard',
      children: [
        {
          path: 'dashboard',
          name: 'dashboard',
          component: () => import('@/views/dashboard/DashboardView.vue'),
          meta: { title: '仪表盘', permission: 'dashboard:read' },
        },
        {
          path: 'agents',
          name: 'agents',
          component: () => import('@/views/agent/AgentListView.vue'),
          meta: { title: 'Agent 管理', permission: 'agents:read' },
        },
        {
          path: 'agents/new',
          name: 'agent-new',
          component: () => import('@/views/agent/AgentEditorView.vue'),
          meta: { title: '新建 Agent', permission: 'agents:write' },
        },
        {
          path: 'agents/:id/edit',
          name: 'agent-edit',
          component: () => import('@/views/agent/AgentEditorView.vue'),
          meta: { title: '编辑 Agent', permission: 'agents:write' },
        },
        {
          path: 'settings/file-roots',
          name: 'file-roots',
          component: () => import('@/views/settings/FileRootsView.vue'),
          meta: { title: '文件根目录', permission: 'agents:write' },
        },
        {
          path: 'settings/memory',
          name: 'settings-memory',
          component: () => import('@/views/settings/MemoryView.vue'),
          meta: { title: '长期记忆' },
        },
        {
          path: 'settings/context-inspector',
          name: 'settings-context-inspector',
          component: () => import('@/views/settings/ContextInspectorView.vue'),
          meta: { title: '上下文检查器' },
        },
        {
          path: 'settings/rag',
          name: 'settings-rag',
          component: () => import('@/views/settings/RagOpsView.vue'),
          meta: { title: 'RAG 运维' },
        },
        {
          path: 'knowledge',
          name: 'knowledge',
          component: () => import('@/views/knowledge/KnowledgeView.vue'),
          meta: { title: '知识库', permission: 'knowledge:read' },
        },
        {
          path: 'skills',
          name: 'skills',
          component: () => import('@/views/skill/SkillListView.vue'),
          meta: { title: 'Skill 管理', permission: 'skills:read' },
        },
        {
          path: 'workflows',
          name: 'workflows',
          component: () => import('@/views/workflow/WorkflowListView.vue'),
          meta: { title: '工作流', permission: 'workflows:read' },
        },
        {
          path: 'prompts',
          name: 'prompts',
          component: () => import('@/views/prompt/PromptListView.vue'),
          meta: { title: 'Prompt 管理', permission: 'prompts:read' },
        },
        {
          path: 'models',
          name: 'models',
          component: () => import('@/views/model/ModelView.vue'),
          meta: { title: '模型管理', permission: 'models:read' },
        },
        {
          path: 'tools',
          name: 'tools',
          component: () => import('@/views/tool/ToolListView.vue'),
          meta: { title: '工具管理', permission: 'tools:read' },
        },
        {
          path: 'capabilities',
          name: 'capabilities',
          component: () => import('@/views/capability/CapabilityView.vue'),
          meta: { title: '平台能力', permission: 'tools:read' },
        },
        {
          path: 'workspaces',
          name: 'workspaces',
          component: () => import('@/views/chat/WorkspaceSelectView.vue'),
          meta: { title: 'Agent 工作中心', permission: 'executions:write' },
        },
        {
          path: 'workspace',
          redirect: '/workspaces',
        },
        {
          path: 'executions',
          name: 'executions',
          component: () => import('@/views/executions/ExecutionListView.vue'),
          meta: { title: '执行中心', permission: 'executions:read' },
        },
        {
          path: 'executions/:id',
          name: 'execution-detail',
          component: () => import('@/views/executions/ExecutionDetailView.vue'),
          meta: { title: '执行详情', permission: 'executions:read' },
        },
        {
          path: 'audit-logs',
          name: 'audit-logs',
          component: () => import('@/views/settings/AuditLogsView.vue'),
          meta: { title: '审计日志', permission: 'audit:logs:read' },
        },
        {
          path: 'users',
          name: 'users',
          component: () => import('@/views/users/AdminView.vue'),
          meta: { title: '用户与角色', permission: 'users:manage' },
        },
        {
          path: 'audit',
          name: 'audit',
          component: () => import('@/views/audit/AuditDemoView.vue'),
          meta: { title: '审计演示', permission: 'audit:read' },
        },
      ],
    },
    {
      path: '/workspaces/:agentId',
      name: 'workspace',
      component: () => import('@/views/chat/WorkspaceView.vue'),
      meta: { title: 'Agent 工作台', permission: 'executions:write', immersive: true },
    },
    {
      path: '/workspaces/:agentId/chat/:sessionId',
      name: 'workspace-chat',
      component: () => import('@/views/chat/WorkspaceView.vue'),
      meta: { title: 'Agent 工作台', permission: 'executions:write', immersive: true },
    },
    {
      path: '/:pathMatch(.*)*',
      name: 'not-found',
      component: () => import('@/views/NotFoundView.vue'),
      meta: { public: true, title: '未找到' },
    },
  ],
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  if (to.meta.public) {
    if (to.name === 'login' && auth.isAuthenticated) return { name: 'dashboard' }
    return true
  }
  if (!auth.isAuthenticated) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  if (!auth.user) {
    await auth.fetchMe()
  }
  if (!auth.user) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  const permission = to.meta.permission as string | undefined
  if (permission && !auth.has(permission)) {
    return { name: 'forbidden' }
  }
  return true
})

router.afterEach((to) => {
  document.title = to.meta.title ? `${to.meta.title} · Agent Platform` : 'Agent Platform'
})

export default router
