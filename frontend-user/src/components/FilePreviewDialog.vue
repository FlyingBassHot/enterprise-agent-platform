<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Download } from '@element-plus/icons-vue'
import MarkdownRenderer from '@shared/components/renderers/MarkdownRenderer.vue'
import { describeError } from '@own/api/client'
import { filesApi } from '@own/api/user'
import type { UserFileEntry } from '@own/types'
import { formatBytes, formatDate } from '@shared/utils/format'

const props = defineProps<{
  modelValue: boolean
  file: UserFileEntry | null
  ownerId?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()

type PreviewKind = 'markdown' | 'text' | 'image' | 'pdf' | 'other'

const TEXT_EXTENSIONS = new Set([
  'txt', 'md', 'json', 'yaml', 'yml', 'csv', 'tsv', 'ts', 'js', 'vue', 'py',
  'html', 'css', 'xml', 'log', 'ini', 'conf', 'sql', 'sh', 'toml',
])
const IMAGE_EXTENSIONS = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp'])
const TEXT_LIMIT = 1024 * 1024

const loading = ref(false)
const downloading = ref(false)
const error = ref('')
const kind = ref<PreviewKind>('other')
const textContent = ref('')
const objectUrl = ref('')
const blob = ref<Blob | null>(null)
let token = 0

const extension = computed(() => {
  const name = props.file?.name || ''
  const index = name.lastIndexOf('.')
  return index > 0 ? name.slice(index + 1).toLowerCase() : ''
})

function detectKind(): PreviewKind {
  if (TEXT_EXTENSIONS.has(extension.value)) {
    return extension.value === 'md' ? 'markdown' : 'text'
  }
  if (IMAGE_EXTENSIONS.has(extension.value)) return 'image'
  if (extension.value === 'pdf') return 'pdf'
  return 'other'
}

function revoke() {
  if (objectUrl.value) {
    URL.revokeObjectURL(objectUrl.value)
    objectUrl.value = ''
  }
}

async function load() {
  const current = ++token
  revoke()
  blob.value = null
  textContent.value = ''
  error.value = ''
  kind.value = 'other'
  if (!props.modelValue || !props.file || props.file.type !== 'file') return

  const file = props.file
  loading.value = true
  try {
    const data = await filesApi.download(file.path, props.ownerId)
    if (current !== token) return
    blob.value = data
    const detected = detectKind()
    if (detected === 'markdown' || detected === 'text') {
      if (data.size > TEXT_LIMIT) {
        kind.value = 'other'
        return
      }
      textContent.value = await data.text()
      if (current !== token) return
      kind.value = detected
      return
    }
    if (detected === 'image' || detected === 'pdf') {
      const url = URL.createObjectURL(data)
      if (current !== token) {
        URL.revokeObjectURL(url)
        return
      }
      kind.value = detected
      objectUrl.value = url
      return
    }
    kind.value = 'other'
  } catch (err) {
    if (current === token) error.value = describeError(err)
  } finally {
    if (current === token) loading.value = false
  }
}

async function download() {
  if (!props.file || downloading.value) return
  downloading.value = true
  try {
    const data =
      blob.value && kind.value !== 'other'
        ? blob.value
        : await filesApi.download(props.file.path, props.ownerId)
    const url = URL.createObjectURL(data)
    try {
      const link = document.createElement('a')
      link.href = url
      link.download = props.file.name
      link.rel = 'noopener'
      document.body.appendChild(link)
      link.click()
      link.remove()
    } finally {
      window.setTimeout(() => URL.revokeObjectURL(url), 4000)
    }
  } catch (err) {
    ElMessage.error(`下载失败：${describeError(err)}`)
  } finally {
    downloading.value = false
  }
}

function close() {
  emit('update:modelValue', false)
}

watch(
  () => [props.modelValue, props.file?.path, props.ownerId] as const,
  () => void load(),
  { immediate: true },
)

onBeforeUnmount(() => {
  token += 1
  revoke()
})
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    width="min(900px, 92vw)"
    top="5vh"
    destroy-on-close
    class="file-preview-dialog"
    @update:model-value="emit('update:modelValue', $event)"
    @closed="revoke"
  >
    <template #header>
      <div class="preview-head">
        <div class="preview-title">
          <span class="preview-name" :title="file?.name">{{ file?.name }}</span>
          <span class="preview-meta">
            {{ file ? formatBytes(file.size) : '' }}
            <template v-if="file?.modified_at"> · {{ formatDate(file.modified_at) }}</template>
          </span>
        </div>
        <el-button size="small" :icon="Download" :loading="downloading" @click="download">
          下载
        </el-button>
      </div>
    </template>

    <div v-loading="loading" class="preview-body">
      <div v-if="error" class="preview-error">{{ error }}</div>
      <MarkdownRenderer v-else-if="kind === 'markdown'" :content="textContent" />
      <pre v-else-if="kind === 'text'" class="preview-text">{{ textContent }}</pre>
      <img v-else-if="kind === 'image'" class="preview-image" :src="objectUrl" :alt="file?.name" />
      <iframe
        v-else-if="kind === 'pdf'"
        class="preview-pdf"
        :src="objectUrl"
        :title="file?.name || 'PDF 预览'"
      />
      <div v-else-if="!loading" class="preview-other">
        <p>该文件类型暂不支持在线预览，请下载后查看。</p>
        <el-button type="primary" plain size="small" :icon="Download" @click="download">
          下载文件
        </el-button>
      </div>
      <div class="preview-close-row">
        <el-button size="small" @click="close">关闭</el-button>
      </div>
    </div>
  </el-dialog>
</template>

<style scoped>
.preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-right: 20px;
}

.preview-title {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.preview-name {
  font-size: 14px;
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-meta {
  font-size: 11px;
  color: var(--app-muted);
}

.preview-body {
  min-height: 240px;
  max-height: 72vh;
  overflow: auto;
}

.preview-text {
  margin: 0;
  padding: 14px;
  background: #fbfcfe;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  font-size: 11.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.preview-image {
  max-width: 100%;
  max-height: 62vh;
  display: block;
  margin: 0 auto;
  border-radius: 8px;
}

.preview-pdf {
  width: 100%;
  height: 64vh;
  border: 0;
  border-radius: 8px;
  background: #f4f6fb;
}

.preview-error {
  padding: 16px;
  color: var(--el-color-danger);
  font-size: 12.5px;
}

.preview-other {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  padding: 40px 20px;
  text-align: center;
  color: var(--app-muted);
  font-size: 12.5px;
}

.preview-other p {
  margin: 0;
}

.preview-close-row {
  display: flex;
  justify-content: flex-end;
  padding-top: 12px;
}
</style>
