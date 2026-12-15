import client from './client'
import { asRecord, listFrom, readArray, readBoolean, readNumber, readString } from './normalize'
import type {
  ArtifactInfo,
  AuthorizedDirectory,
  ConversationInfo,
  DirectoryPermission,
  ExecutionInfo,
  ExecutionDetailInfo,
  MemoryConsolidationRun,
  MemoryCreatePayload,
  MemoryDetail,
  MemoryInfo,
  MemoryListParams,
  MemorySettings,
  MemorySource,
  MemoryStats,
  MemoryUpdatePayload,
  MemoryVersion,
  AvailableModel,
  MessageInfo,
  StorageQuota,
  UserFileEntry,
  UserProfile,
} from '@own/types'

interface ListPayload<T> {
  items?: T[]
  entries?: T[]
  conversations?: T[]
}

function memoryQuery(params: MemoryListParams): Record<string, string | number> {
  const query: Record<string, string | number> = {}
  const text = params.query?.trim()
  if (text) query.query = text
  if (params.kind) query.kind = params.kind
  if (params.scope) query.scope = params.scope
  if (params.status) query.status = params.status
  const workspaceId = params.workspace_id?.trim()
  if (workspaceId) query.workspace_id = workspaceId
  const agentId = params.agent_id?.trim()
  if (agentId) query.agent_id = agentId
  if (params.offset) query.offset = params.offset
  if (params.limit) query.limit = params.limit
  return query
}

interface RawFileEntry {
  id: string
  owner_id: string
  parent_id?: string | null
  name: string
  path: string
  kind: 'file' | 'dir'
  size: number
  created_at: string
  updated_at: string
}

function unwrapList<T>(data: T[] | ListPayload<T>, key: keyof ListPayload<T>): T[] {
  if (Array.isArray(data)) return data
  const direct = data[key]
  if (Array.isArray(direct)) return direct
  return data.items || []
}

function toFileEntry(raw: RawFileEntry): UserFileEntry {
  return {
    id: raw.id,
    owner_id: raw.owner_id,
    name: raw.name,
    path: raw.path,
    type: raw.kind === 'dir' ? 'directory' : 'file',
    size: Number(raw.size) || 0,
    modified_at: raw.updated_at || raw.created_at,
  }
}

export const authApi = {
  login: (username: string, password: string) =>
    client
      .post<{ access_token?: string; token?: string; user?: UserProfile }>('/auth/login', {
        username,
        password,
      })
      .then((r) => r.data),
  me: () =>
    client.get<UserProfile | { user: UserProfile }>('/auth/me').then((r) => {
      if ('user' in r.data && r.data.user) return r.data.user
      return r.data as UserProfile
    }),
}

export const userAgentsApi = {
  conversations: (agentId: string, params?: { limit?: number }) =>
    client
      .get<ConversationInfo[] | ListPayload<ConversationInfo>>(
        `/workspaces/agents/${agentId}/conversations`,
        { params },
      )
      .then((r) => unwrapList(r.data, 'conversations')),
  createConversation: (
    agentId: string,
    payload: { title?: string; root_id?: string | null; workspace_path?: string } = {},
  ) =>
    client
      .post<ConversationInfo>(`/workspaces/agents/${agentId}/conversations`, payload)
      .then((r) => r.data),
  messages: (agentId: string, conversationId: string, limit = 500) =>
    client
      .get<MessageInfo[] | ListPayload<MessageInfo>>(
        `/workspaces/agents/${agentId}/conversations/${conversationId}/messages`,
        { params: { limit } },
      )
      .then((r) => unwrapList(r.data, 'items')),
  deleteConversation: (agentId: string, conversationId: string) =>
    client
      .delete(`/workspaces/agents/${agentId}/conversations/${conversationId}`)
      .then((r) => r.data),
}

export const modelsApi = {
  available: () =>
    client.get<AvailableModel[]>('/model-configs/available').then((r) => r.data),
}

export const executionsApi = {
  listForAgent: (agentId: string, limit = 100) =>
    client
      .get<ExecutionInfo[] | ListPayload<ExecutionInfo>>(
        `/workspaces/agents/${agentId}/executions`,
        { params: { limit }, silent: true },
      )
      .then((r) => unwrapList(r.data, 'items')),
  create: (payload: {
    agent_id: string
    conversation_id?: string | null
    input: string
    model_config_id?: string | null
    artifact_ids?: string[]
  }) => client.post<ExecutionInfo>('/executions', payload).then((r) => r.data),
  detail: (id: string) =>
    client
      .get<ExecutionDetailInfo>(`/executions/${encodeURIComponent(id)}`, { silent: true })
      .then((r) => r.data),
  queue: (id: string) =>
    client
      .get<{ status?: string; position?: number | null }>(`/executions/${id}/queue`, {
        silent: true,
      })
      .then((r) => r.data),
  cancel: (id: string) =>
    client.post<{ execution_id: string; status: string }>(`/executions/${id}/cancel`).then((r) => r.data),
}

export interface ArtifactUploadOptions {
  /** true = save into the personal library, false = this run only, null = server default. */
  ingest?: boolean | null
  knowledgeBaseId?: string | null
}

export const artifactsApi = {
  upload: (
    file: File,
    conversationId?: string | null,
    options: ArtifactUploadOptions = {},
  ) => {
    const form = new FormData()
    form.append('file', file)
    if (conversationId) form.append('conversation_id', conversationId)
    // w42b contract: the per-run override travels with the multipart upload,
    // so the server can decide before the artifact row is written.
    if (options.ingest === true) form.append('ingest', 'true')
    else if (options.ingest === false) form.append('ingest', 'false')
    if (options.knowledgeBaseId) form.append('knowledge_base_id', options.knowledgeBaseId)
    return client.post<ArtifactInfo>('/artifacts', form).then((r) => r.data)
  },
  listForConversation: (conversationId: string) =>
    client
      .get<ArtifactInfo[] | ListPayload<ArtifactInfo>>(
        `/conversations/${encodeURIComponent(conversationId)}/artifacts`,
        { silent: true },
      )
      .then((r) => unwrapList(r.data, 'items')),
  preview: (id: string, signal?: AbortSignal) =>
    client
      .get<Blob>(`/artifacts/${id}/preview`, { responseType: 'blob', signal })
      .then((r) => r.data),
  download: (id: string) =>
    client
      .get<Blob>(`/artifacts/${id}/download`, { responseType: 'blob' })
      .then((r) => r.data),
  createVersion: (id: string, content: string) =>
    client
      .post<ArtifactInfo>(`/artifacts/${id}/versions`, { content })
      .then((r) => r.data),
}

export const filesApi = {
  list: async (params: { path?: string; ownerId?: string } = {}): Promise<UserFileEntry[]> => {
    const { data } = await client.get<RawFileEntry[] | { entries?: RawFileEntry[] }>('/user/files', {
      params: {
        path: params.path || '',
        ...(params.ownerId ? { owner_id: params.ownerId } : {}),
      },
    })
    const list = Array.isArray(data) ? data : data.entries || []
    return list.map(toFileEntry)
  },
  upload: (file: File, params: { path: string; ownerId?: string }) => {
    const form = new FormData()
    form.append('file', file)
    form.append('path', params.path)
    if (params.ownerId) form.append('owner_id', params.ownerId)
    return client
      .post<RawFileEntry>('/user/files/upload', form)
      .then((r) => toFileEntry(r.data))
  },
  createDirectory: (path: string, ownerId?: string) =>
    client
      .post<RawFileEntry>('/user/files/directories', {
        path,
        ...(ownerId ? { owner_id: ownerId } : {}),
      })
      .then((r) => toFileEntry(r.data)),
  download: (path: string, ownerId?: string, signal?: AbortSignal) =>
    client
      .get<Blob>('/user/files/download', {
        params: { path, ...(ownerId ? { owner_id: ownerId } : {}) },
        responseType: 'blob',
        ...(signal ? { signal } : {}),
      })
      .then((r) => r.data),
  remove: (path: string, ownerId?: string) =>
    client
      .delete('/user/files', {
        params: { path, ...(ownerId ? { owner_id: ownerId } : {}) },
      })
      .then((r) => r.data),
  move: (path: string, newPath: string, ownerId?: string) =>
    client
      .patch<RawFileEntry>('/user/files', {
        path,
        new_path: newPath,
        ...(ownerId ? { owner_id: ownerId } : {}),
      })
      .then((r) => toFileEntry(r.data)),
}

export const storageApi = {
  quota: async (): Promise<StorageQuota> => {
    const { data } = await client.get<unknown>('/user/storage/quota')
    const record = asRecord(data) || {}
    return {
      usedBytes: readNumber(record, 'used_bytes', 'usedBytes', 'used') || 0,
      quotaBytes: readNumber(record, 'limit_bytes', 'quota_bytes', 'quotaBytes') || 0,
      remainingBytes: readNumber(record, 'remaining_bytes', 'remainingBytes'),
      fileBytes: readNumber(record, 'file_bytes', 'fileBytes'),
      artifactBytes: readNumber(record, 'artifact_bytes', 'artifactBytes'),
    }
  },
}

export const directoriesApi = {
  authorized: async (): Promise<AuthorizedDirectory[]> => {
    const { data } = await client.get<unknown>('/user/authorized-directories')
    const list = listFrom<unknown>(data, 'directories', 'items')
    return list.flatMap((item) => {
      const record = asRecord(item)
      if (!record) return []
      const permissions = readArray(record, 'permissions').map((code) => String(code).toUpperCase())
      const write = permissions.includes('WRITE')
      const ownerId = readString(record, 'owner_id') || ''
      return [
        {
          id: readString(record, 'directory_id', 'id') || '',
          name: readString(record, 'name') || '未命名目录',
          ownerId,
          ownerName: ownerId,
          permission: write ? 'write' : 'read',
          isOwner: false,
          path: readString(record, 'path') || '',
          permissions,
          raw: record,
        },
      ]
    })
  },
  grants: async (directoryId: string): Promise<DirectoryPermission[]> => {
    const { data } = await client.get<unknown>(`/user/directories/${directoryId}/permissions`)
    return listFrom<unknown>(data, 'items').flatMap((item) => {
      const record = asRecord(item)
      if (!record) return []
      return [
        {
          id: readString(record, 'id') || '',
          directory_id: readString(record, 'directory_id') || directoryId,
          owner_id: readString(record, 'owner_id') || '',
          grantee_id: readString(record, 'grantee_id') || '',
          allow: readArray(record, 'allow').map((code) => String(code).toUpperCase()),
          deny: readArray(record, 'deny').map((code) => String(code).toUpperCase()),
          inherit: readBoolean(record, 'inherit') ?? true,
          created_at: readString(record, 'created_at'),
          updated_at: readString(record, 'updated_at'),
        },
      ]
    })
  },
  grant: (directoryId: string, payload: { granteeId: string; allow: string[]; deny?: string[] }) =>
    client
      .put(`/user/directories/${directoryId}/permissions`, {
        grantee_id: payload.granteeId,
        allow: payload.allow,
        deny: payload.deny || [],
        inherit: true,
      })
      .then((r) => r.data),
  revoke: (directoryId: string, granteeId: string) =>
    client
      .delete(
        `/user/directories/${directoryId}/permissions/${encodeURIComponent(granteeId)}`,
      )
      .then((r) => r.data),
}

export const memoryApi = {
  list: (params: MemoryListParams = {}) =>
    client
      .get<MemoryInfo[] | { items?: MemoryInfo[]; memories?: MemoryInfo[] }>('/memories', {
        params: memoryQuery(params),
      })
      .then((r) => {
        if (Array.isArray(r.data)) return r.data
        return r.data.items || r.data.memories || []
      }),
  create: (payload: MemoryCreatePayload) =>
    client.post<MemoryInfo>('/memories', payload, { silent: true }).then((r) => r.data),
  update: (id: string, payload: MemoryUpdatePayload) =>
    client
      .patch<MemoryInfo>(`/memories/${encodeURIComponent(id)}`, payload, { silent: true })
      .then((r) => r.data),
  remove: (id: string) =>
    client
      .delete<void>(`/memories/${encodeURIComponent(id)}`, { silent: true })
      .then(() => undefined),
  clear: (params: MemoryListParams = {}) =>
    client.delete<void>('/memories', { params: memoryQuery(params), silent: true }).then(() => undefined),
  stats: () => client.get<MemoryStats>('/memories/stats').then((r) => r.data),
  getSettings: () => client.get<MemorySettings>('/memories/settings').then((r) => r.data),
  updateSettings: (payload: MemorySettings) =>
    client.put<MemorySettings>('/memories/settings', payload, { silent: true }).then((r) => r.data),
  detail: (id: string) =>
    client
      .get<MemoryDetail>(`/memories/${encodeURIComponent(id)}`)
      .then((r) => r.data),
  conflicts: (limit = 100) =>
    client
      .get<MemoryDetail[] | { items?: MemoryDetail[] }>('/memories/conflicts', {
        params: { limit },
      })
      .then((r) => (Array.isArray(r.data) ? r.data : r.data.items || [])),
  versions: (id: string) =>
    client
      .get<MemoryVersion[] | { items?: MemoryVersion[] }>(
        `/memories/${encodeURIComponent(id)}/versions`,
      )
      .then((r) => (Array.isArray(r.data) ? r.data : r.data.items || [])),
  sources: (id: string) =>
    client
      .get<MemorySource[] | { items?: MemorySource[] }>(
        `/memories/${encodeURIComponent(id)}/sources`,
      )
      .then((r) => (Array.isArray(r.data) ? r.data : r.data.items || [])),
  archive: (id: string) =>
    client
      .post<MemoryInfo>(`/memories/${encodeURIComponent(id)}/archive`, {}, { silent: true })
      .then((r) => r.data),
  resolve: (
    id: string,
    payload: {
      resolution: 'accept' | 'reject' | 'merge'
      supersedes?: string
      merged_content?: string
    },
  ) =>
    client
      .post<MemoryInfo>(`/memories/${encodeURIComponent(id)}/resolve`, payload, {
        silent: true,
      })
      .then((r) => r.data),
  consolidate: (payload: { scope?: string; agent_id?: string; workspace_id?: string } = {}) =>
    client
      .post<MemoryConsolidationRun>('/memories/consolidate', payload)
      .then((r) => r.data),
  consolidationRuns: (params: { offset?: number; limit?: number } = {}) =>
    client
      .get<MemoryConsolidationRun[] | { items?: MemoryConsolidationRun[] }>(
        '/memories/consolidation-runs',
        { params },
      )
      .then((r) => (Array.isArray(r.data) ? r.data : r.data.items || [])),
  consolidationRun: (runId: string) =>
    client
      .get<MemoryConsolidationRun>(`/memories/consolidation-runs/${encodeURIComponent(runId)}`)
      .then((r) => r.data),
}
