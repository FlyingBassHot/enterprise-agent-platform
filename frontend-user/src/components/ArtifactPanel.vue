<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Collection, EditPen, RefreshRight, Upload } from '@element-plus/icons-vue'
import { artifactsApi } from '@own/api/user'
import { artifactKnowledgeApi } from '@own/api/knowledge'
import { describeError, httpStatus } from '@own/api/client'
import type { ArtifactInfo } from '@own/types'
import { resolveArtifactFormat } from '@shared/components/artifacts/artifactFormat'
import UniversalPreview from '@shared/components/preview/UniversalPreview.vue'
import type { PreviewAction, PreviewSibling } from '@shared/components/preview/types'
import { createArtifactPreviewSource } from './preview/artifactPreviewSource'

const props = withDefaults(
  defineProps<{
    artifact: ArtifactInfo
    siblings?: ArtifactInfo[]
    open?: boolean
  }>(),
  { siblings: () => [], open: true },
)

const emit = defineEmits<{ close: []; select: [id: string]; updated: [artifact: ArtifactInfo] }>()

const EDITABLE_FORMATS = new Set([
  'html',
  'md',
  'markdown',
  'txt',
  'svg',
  'json',
  'xml',
  'yaml',
  'yml',
  'csv',
])

const normalizedFormat = computed(() =>
  resolveArtifactFormat(props.artifact.format, props.artifact.filename),
)
const isReady = computed(
  () =>
    props.artifact.status !== 'pending' &&
    props.artifact.status !== 'generating' &&
    props.artifact.status !== 'failed',
)
const canEdit = computed(
  () => isReady.value && EDITABLE_FORMATS.has(normalizedFormat.value),
)

const source = computed(() => createArtifactPreviewSource(props.artifact))

const siblingArtifacts = computed<ArtifactInfo[]>(() => {
  const seen = new Set<string>()
  const result: ArtifactInfo[] = []
  for (const item of [props.artifact, ...(props.siblings ?? [])]) {
    if (seen.has(item.id)) continue
    seen.add(item.id)
    result.push(item)
  }
  return result
})

function siblingLabel(item: ArtifactInfo): string {
  switch (item.status) {
    case 'pending':
      return `${item.filename}（待处理）`
    case 'generating':
      return `${item.filename}（生成中）`
    case 'failed':
      return `${item.filename}（生成失败）`
    default:
      return item.filename
  }
}

const previewSiblings = computed<PreviewSibling[]>(() =>
  siblingArtifacts.value.map((item) => ({
    id: item.id,
    label: siblingLabel(item),
  })),
)

function handleSelect(id: string) {
  if (!id || id === props.artifact.id) return
  const target = siblingArtifacts.value.find((item) => item.id === id)
  if (!target || target.status !== 'ready') return
  emit('select', id)
}

const ingestStatus = ref<string | null>(props.artifact.ingestion_status ?? null)
const ingestKnown = ref(false)
const ingestBusy = ref(false)
let ingestRequestId = 0

const ingestTag = computed(() => {
  switch (ingestStatus.value) {
    case 'ready':
    case 'succeeded':
      return { label: '已入库', type: 'success' as const }
    case 'pending':
    case 'processing':
    case 'indexing':
      return { label: '入库中', type: 'warning' as const }
    case 'failed':
      return { label: '入库失败', type: 'danger' as const }
    default:
      return null
  }
})

let ingestPoll: number | undefined

function stopIngestPoll() {
  if (ingestPoll !== undefined) {
    window.clearInterval(ingestPoll)
    ingestPoll = undefined
  }
}

function ensureIngestPoll() {
  const active = ['pending', 'processing', 'indexing'].includes(ingestStatus.value || '')
  if (!active) {
    stopIngestPoll()
    return
  }
  if (ingestPoll === undefined) {
    ingestPoll = window.setInterval(() => {
      void loadIngestStatus()
    }, 2500)
  }
}

async function loadIngestStatus() {
  if (!isReady.value) return
  const artifactId = props.artifact.id
  const requestId = ++ingestRequestId
  try {
    const result = await artifactKnowledgeApi.status(artifactId)
    if (requestId !== ingestRequestId || props.artifact.id !== artifactId) return
    ingestStatus.value = result.status
    ingestKnown.value = true
  } catch (error) {
    if (requestId !== ingestRequestId || props.artifact.id !== artifactId) return
    // No ingestion row yet is a normal state, not an error to surface.
    if (httpStatus(error) === 404) ingestStatus.value = null
    ingestKnown.value = true
  }
  if (requestId === ingestRequestId && props.artifact.id === artifactId) {
    ensureIngestPoll()
  }
}

async function ingestToKnowledge() {
  if (ingestBusy.value || !isReady.value) return
  const artifactId = props.artifact.id
  ingestBusy.value = true
  try {
    const result = await artifactKnowledgeApi.ingest(artifactId)
    if (props.artifact.id !== artifactId) return
    ingestStatus.value = result.status || 'pending'
    ingestKnown.value = true
    if (result.status === 'ready') {
      ElMessage.success('已存入个人知识库')
    } else if (result.status === 'failed') {
      ElMessage.error(`入库失败：${result.error || '请查看后端错误信息'}`)
    } else {
      ElMessage.success('已提交入库，后台解析与索引完成后可用')
    }
    ensureIngestPoll()
  } catch (error) {
    if (props.artifact.id === artifactId) {
      ElMessage.error(`入库失败：${describeError(error)}`)
    }
  } finally {
    ingestBusy.value = false
  }
}

const editorOpen = ref(false)
const editorContent = ref('')
const editorLoading = ref(false)
const editorSaving = ref(false)
let editRequestId = 0

async function startEditing() {
  if (!canEdit.value) return
  const artifactId = props.artifact.id
  const requestId = ++editRequestId
  editorOpen.value = true
  editorContent.value = ''
  editorLoading.value = true
  try {
    const blob = await artifactsApi.preview(artifactId)
    const text = await blob.text()
    if (requestId !== editRequestId || props.artifact.id !== artifactId) return
    editorContent.value = text
  } catch (err) {
    if (requestId !== editRequestId || props.artifact.id !== artifactId) return
    ElMessage.error(`读取文件失败：${describeError(err)}`)
    editorOpen.value = false
  } finally {
    if (requestId === editRequestId) editorLoading.value = false
  }
}

async function saveVersion() {
  if (!editorContent.value.trim() || editorSaving.value || editorLoading.value) return
  const artifactId = props.artifact.id
  editorSaving.value = true
  try {
    const next = await artifactsApi.createVersion(artifactId, editorContent.value)
    if (props.artifact.id !== artifactId) return
    emit('updated', next)
    editorOpen.value = false
    ElMessage.success(`已保存为 v${next.version}`)
  } catch (err) {
    if (props.artifact.id === artifactId) {
      ElMessage.error(`保存失败：${describeError(err)}`)
    }
  } finally {
    editorSaving.value = false
  }
}

const extraActions = computed<PreviewAction[]>(() => {
  const actions: PreviewAction[] = []
  if (canEdit.value) {
    actions.push({
      key: 'edit',
      label: '编辑此文件',
      title: '编辑此文件并保存为新版本',
      icon: EditPen,
      handler: startEditing,
    })
  }
  if (
    isReady.value &&
    ingestKnown.value &&
    ingestStatus.value !== 'ready' &&
    ingestStatus.value !== 'succeeded'
  ) {
    const failed = ingestStatus.value === 'failed'
    actions.push({
      key: 'ingest',
      label: failed ? '重新入库' : '存入个人知识库',
      title: failed ? '重新入库' : '存入个人知识库',
      icon: failed ? RefreshRight : Upload,
      disabled: ingestBusy.value,
      handler: ingestToKnowledge,
    })
  } else if (isReady.value && !ingestKnown.value) {
    actions.push({
      key: 'ingest',
      label: '存入个人知识库',
      title: '存入个人知识库',
      icon: Collection,
      disabled: ingestBusy.value,
      handler: ingestToKnowledge,
    })
  }
  return actions
})

function onPreviewLoaded() {
  if (isReady.value && !ingestKnown.value) void loadIngestStatus()
}

watch(
  () => props.artifact.id,
  () => {
    ingestRequestId += 1
    stopIngestPoll()
    ingestStatus.value = props.artifact.ingestion_status ?? null
    ingestKnown.value = false
    editRequestId += 1
    editorOpen.value = false
    editorContent.value = ''
    editorLoading.value = false
    editorSaving.value = false
    void loadIngestStatus()
  },
  { immediate: true },
)

watch(
  () => props.artifact.status,
  () => {
    if (isReady.value) {
      void loadIngestStatus()
    } else {
      ingestRequestId += 1
      stopIngestPoll()
    }
  },
)

onBeforeUnmount(() => {
  ingestRequestId += 1
  stopIngestPoll()
  editRequestId += 1
})
</script>

<template>
  <section
    v-show="open"
    class="artifact-panel"
    role="region"
    :aria-label="`产物预览：${artifact.filename}`"
  >
    <UniversalPreview
      class="artifact-preview"
      :source="source"
      :siblings="previewSiblings"
      :active-id="artifact.id"
      fill
      :show-header="true"
      :show-close="true"
      :extra-actions="extraActions"
      @select="handleSelect"
      @close="emit('close')"
      @loaded="onPreviewLoaded"
    >
      <template #header-extra>
        <el-tag
          v-if="isReady && ingestTag"
          size="small"
          effect="light"
          round
          class="ingest-tag"
          :type="ingestTag.type"
        >
          {{ ingestTag.label }}
        </el-tag>
      </template>
    </UniversalPreview>

    <el-dialog
      v-model="editorOpen"
      :title="`编辑 ${artifact.filename}`"
      width="min(900px, 92vw)"
      destroy-on-close
    >
      <el-input
        v-model="editorContent"
        type="textarea"
        :rows="22"
        spellcheck="false"
        class="artifact-editor"
        :disabled="editorLoading"
        :placeholder="editorLoading ? '正在加载文件内容…' : '编辑文件内容…'"
      />
      <template #footer>
        <el-button @click="editorOpen = false">取消</el-button>
        <el-button
          type="primary"
          :loading="editorSaving"
          :disabled="editorLoading"
          @click="saveVersion"
        >
          保存为新版本
        </el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.artifact-panel {
  position: relative;
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  background: var(--bg);
  color: var(--text);
}

.artifact-preview {
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
}

.ingest-tag {
  margin-right: 2px;
}

.artifact-editor :deep(textarea) {
  font-family: var(--app-mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: 12px;
  line-height: 1.55;
}
</style>
