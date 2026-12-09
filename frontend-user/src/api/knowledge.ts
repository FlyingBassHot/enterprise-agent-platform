import client from './client'
import { asRecord, listFrom, readArray, readBoolean, readNumber, readString } from './normalize'
import type {
  AttachmentIngestResult,
  DocumentPreview,
  DocumentVersion,
  KnowledgeBase,
  KnowledgeChunk,
  KnowledgeDocument,
  KnowledgeSearchHit,
  PersonalKnowledgeSettings,
} from '@own/types'

/**
 * Personal knowledge library API. Paths follow the w41a published contract
 * (reports/rag-delivery/w41a.md §2): the user surface is /user/knowledge*,
 * while document preview/original/versions/revision stay under /documents/{id}.
 */

function toBase(raw: unknown): KnowledgeBase | null {
  const record = asRecord(raw)
  if (!record) return null
  const id = readString(record, 'id')
  if (!id) return null
  return {
    id,
    name: readString(record, 'name') || '个人知识库',
    description: readString(record, 'description') || '',
    owner_id: readString(record, 'owner_id', 'ownerId') || '',
    access_scope: readString(record, 'access_scope', 'accessScope') || 'private',
    status: readString(record, 'status') || 'active',
    embedding_model: readString(record, 'embedding_model', 'embeddingModel') || '',
    chunk_size: readNumber(record, 'chunk_size', 'chunkSize'),
    chunk_overlap: readNumber(record, 'chunk_overlap', 'chunkOverlap'),
    document_count: readNumber(record, 'document_count', 'documentCount') || 0,
    index_generation: readString(record, 'index_generation', 'indexGeneration'),
    is_personal: readBoolean(record, 'is_personal', 'isPersonal', 'personal') ?? undefined,
    created_at: readString(record, 'created_at', 'createdAt'),
    updated_at: readString(record, 'updated_at', 'updatedAt'),
  }
}

function readTags(record: Record<string, unknown>): string[] {
  const direct = readArray(record, 'tags').map((tag) => String(tag)).filter(Boolean)
  if (direct.length) return direct
  const metadata = asRecord(record.metadata)
  if (!metadata) return []
  const nested = readArray(metadata, 'tags', 'categories', 'labels')
    .map((tag) => String(tag))
    .filter(Boolean)
  if (nested.length) return nested
  const category = readString(metadata, 'category', 'tag')
  return category ? [category] : []
}

function toDocument(raw: unknown): KnowledgeDocument | null {
  const record = asRecord(raw)
  if (!record) return null
  const id = readString(record, 'id')
  if (!id) return null
  return {
    id,
    knowledge_base_id: readString(record, 'knowledge_base_id', 'knowledgeBaseId') || '',
    owner_id: readString(record, 'owner_id', 'ownerId') || '',
    filename: readString(record, 'filename', 'name') || '未命名文档',
    content_type: readString(record, 'content_type', 'contentType') || '',
    size: readNumber(record, 'size') || 0,
    status: readString(record, 'status') || 'pending',
    version: readNumber(record, 'version') || 1,
    ready_version: readNumber(record, 'ready_version', 'readyVersion'),
    pending_version: readNumber(record, 'pending_version', 'pendingVersion'),
    pending_status: readString(record, 'pending_status', 'pendingStatus'),
    error: readString(record, 'error') || '',
    metadata: asRecord(record.metadata) || {},
    access_scope: readString(record, 'access_scope', 'accessScope') || 'private',
    chunk_count: readNumber(record, 'chunk_count', 'chunkCount', 'chunks') || 0,
    parser_version: readString(record, 'parser_version', 'parserVersion'),
    source: readString(record, 'source'),
    tags: readTags(record),
    original_available:
      readBoolean(record, 'original_available', 'originalAvailable') ?? undefined,
    created_at: readString(record, 'created_at', 'createdAt'),
    updated_at: readString(record, 'updated_at', 'updatedAt'),
  }
}

function toChunk(raw: unknown): KnowledgeChunk | null {
  const record = asRecord(raw)
  if (!record) return null
  const id = readString(record, 'id')
  if (!id) return null
  return {
    id,
    document_id: readString(record, 'document_id', 'documentId') || '',
    version: readNumber(record, 'version') || 1,
    chunk_index: readNumber(record, 'chunk_index', 'chunkIndex', 'index') || 0,
    content: readString(record, 'content', 'text') || '',
    char_count: readNumber(record, 'char_count', 'charCount') || 0,
    metadata: asRecord(record.metadata) || {},
  }
}

function toVersion(raw: unknown): DocumentVersion | null {
  const record = asRecord(raw)
  if (!record) return null
  const id = readString(record, 'id')
  if (!id) return null
  return {
    id,
    document_id: readString(record, 'document_id', 'documentId') || '',
    version: readNumber(record, 'version') || 1,
    kind: readString(record, 'kind') || 'original',
    status: readString(record, 'status') || 'ready',
    size: readNumber(record, 'size') || 0,
    checksum: readString(record, 'checksum') || '',
    created_by: readString(record, 'created_by', 'createdBy'),
    created_at: readString(record, 'created_at', 'createdAt'),
  }
}

function toHit(raw: unknown): KnowledgeSearchHit | null {
  const record = asRecord(raw)
  if (!record) return null
  return {
    chunk_id: readString(record, 'chunk_id', 'chunkId') || '',
    document_id: readString(record, 'document_id', 'documentId') || '',
    document_title: readString(record, 'document_title', 'documentTitle') || '',
    knowledge_base_id: readString(record, 'knowledge_base_id', 'knowledgeBaseId') || '',
    content: readString(record, 'content', 'text') || '',
    score: readNumber(record, 'score'),
    metadata: asRecord(record.metadata) || {},
  }
}

export const knowledgeApi = {
  /** Idempotently provisions and returns the caller's personal base. */
  personalBase: async (): Promise<KnowledgeBase> => {
    const { data } = await client.get<unknown>('/user/knowledge')
    const base = toBase(data)
    if (!base) throw new Error('后端返回的个人知识库结构无法识别')
    return base
  },
  documents: async (): Promise<KnowledgeDocument[]> => {
    const { data } = await client.get<unknown>('/user/knowledge/documents')
    return listFrom<unknown>(data, 'items', 'documents')
      .map(toDocument)
      .filter((item): item is KnowledgeDocument => item !== null)
  },
  document: async (documentId: string): Promise<KnowledgeDocument> => {
    const { data } = await client.get<unknown>(
      `/documents/${encodeURIComponent(documentId)}`,
    )
    const document = toDocument(data)
    if (!document) throw new Error('后端返回的文档结构无法识别')
    return document
  },
  upload: async (
    file: File,
    metadata: { tags?: string[]; category?: string } = {},
  ): Promise<KnowledgeDocument> => {
    const form = new FormData()
    form.append('file', file)
    const payload: Record<string, unknown> = { source: 'upload' }
    if (metadata.tags?.length) payload.tags = metadata.tags
    if (metadata.category) payload.category = metadata.category
    form.append('metadata', JSON.stringify(payload))
    const { data } = await client.post<unknown>('/user/knowledge/documents', form)
    const document = toDocument(data)
    if (!document) throw new Error('后端返回的文档结构无法识别')
    return document
  },
  remove: (documentId: string) =>
    client.delete(`/documents/${encodeURIComponent(documentId)}`).then(() => undefined),
  reprocess: async (documentId: string): Promise<KnowledgeDocument> => {
    const { data } = await client.post<unknown>(
      `/documents/${encodeURIComponent(documentId)}/reprocess`,
    )
    const document = toDocument(data)
    if (!document) throw new Error('后端返回的文档结构无法识别')
    return document
  },
  preview: async (documentId: string): Promise<DocumentPreview> => {
    const { data } = await client.get<unknown>(
      `/documents/${encodeURIComponent(documentId)}/preview`,
    )
    const record = asRecord(data) || {}
    return {
      document_id: readString(record, 'document_id', 'documentId', 'id'),
      version: readNumber(record, 'version'),
      markdown: readString(record, 'markdown', 'content', 'text') || '',
      text: readString(record, 'text') || '',
      sections: listFrom<unknown>(record, 'sections').flatMap((item) => {
        const section = asRecord(item)
        if (!section) return []
        return [
          {
            title: readString(section, 'title') || '',
            page: readNumber(section, 'page'),
            content: readString(section, 'content', 'text') || '',
          },
        ]
      }),
      original_available:
        readBoolean(record, 'original_available', 'originalAvailable') ?? undefined,
      parser_version: readString(record, 'parser_version', 'parserVersion'),
      warnings: readArray(record, 'warnings').map((warning) => String(warning)),
    }
  },
  original: (documentId: string) =>
    client
      .get<Blob>(`/documents/${encodeURIComponent(documentId)}/original`, {
        responseType: 'blob',
      })
      .then((response) => response.data),
  versions: async (documentId: string): Promise<DocumentVersion[]> => {
    const { data } = await client.get<unknown>(
      `/documents/${encodeURIComponent(documentId)}/versions`,
    )
    return listFrom<unknown>(data, 'items', 'versions')
      .map(toVersion)
      .filter((item): item is DocumentVersion => item !== null)
  },
  update: async (
    documentId: string,
    payload: { content_markdown: string; expected_version?: number },
  ): Promise<KnowledgeDocument> => {
    const { data } = await client.patch<unknown>(
      `/documents/${encodeURIComponent(documentId)}`,
      payload,
    )
    const document = toDocument(data)
    if (!document) throw new Error('后端返回的文档结构无法识别')
    return document
  },
  chunks: async (documentId: string): Promise<KnowledgeChunk[]> => {
    const { data } = await client.get<unknown>(
      `/documents/${encodeURIComponent(documentId)}/chunks`,
    )
    return listFrom<unknown>(data, 'items', 'chunks')
      .map(toChunk)
      .filter((item): item is KnowledgeChunk => item !== null)
  },
  search: async (payload: {
    query: string
    top_k?: number
  }): Promise<KnowledgeSearchHit[]> => {
    const { data } = await client.post<unknown>('/user/knowledge/search', payload)
    return listFrom<unknown>(data, 'results', 'items', 'hits')
      .map(toHit)
      .filter((item): item is KnowledgeSearchHit => item !== null)
  },
}

export const knowledgeSettingsApi = {
  get: async (): Promise<PersonalKnowledgeSettings> => {
    const { data } = await client.get<unknown>('/user/knowledge/settings')
    return parseSettings(data, null)
  },
  update: async (
    payload: Partial<PersonalKnowledgeSettings>,
  ): Promise<PersonalKnowledgeSettings> => {
    const { data } = await client.put<unknown>('/user/knowledge/settings', payload)
    return parseSettings(data, payload)
  },
}

function parseSettings(
  data: unknown,
  fallback: Partial<PersonalKnowledgeSettings> | null,
): PersonalKnowledgeSettings {
  const record = asRecord(data) || {}
  return {
    auto_ingest_attachments:
      readBoolean(record, 'auto_ingest_attachments', 'autoIngestAttachments') ??
      fallback?.auto_ingest_attachments ??
      false,
    auto_ingest_scope:
      readString(record, 'auto_ingest_scope', 'autoIngestScope') ||
      fallback?.auto_ingest_scope ||
      'personal',
    search_top_k:
      readNumber(record, 'search_top_k', 'searchTopK') ?? fallback?.search_top_k ?? 5,
  }
}

export const artifactKnowledgeApi = {
  // w42b contract: manual ingest is POST /artifacts/{id}/ingest; the row state
  // is readable at GET /artifacts/{id}/ingestion.
  ingest: async (artifactId: string): Promise<AttachmentIngestResult> => {
    const { data } = await client.post<unknown>(
      `/artifacts/${encodeURIComponent(artifactId)}/ingest`,
    )
    const record = asRecord(data) || {}
    return {
      document_id: readString(record, 'document_id', 'documentId'),
      knowledge_base_id: readString(record, 'knowledge_base_id', 'knowledgeBaseId'),
      status: readString(record, 'ingestion_status', 'status', 'state'),
      error: readString(record, 'ingestion_error', 'error'),
    }
  },
  status: async (artifactId: string): Promise<AttachmentIngestResult> => {
    const { data } = await client.get<unknown>(
      `/artifacts/${encodeURIComponent(artifactId)}/ingestion`,
      { silent: true },
    )
    const record = asRecord(data) || {}
    return {
      document_id: readString(record, 'knowledge_document_id', 'document_id'),
      knowledge_base_id: readString(record, 'knowledge_base_id', 'knowledgeBaseId'),
      status: readString(record, 'ingestion_status', 'status', 'state'),
      error: readString(record, 'ingestion_error', 'error'),
    }
  },
}
