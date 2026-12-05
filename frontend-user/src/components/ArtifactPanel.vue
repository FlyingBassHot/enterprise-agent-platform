<script setup lang="ts">
import { computed, defineAsyncComponent, ref, watch, type Component } from 'vue'
import { ElMessage } from 'element-plus'
import { Close, Document, Download } from '@element-plus/icons-vue'
import { artifactsApi } from '@own/api/user'
import { describeError } from '@own/api/client'
import type { ArtifactInfo } from '@own/types'
import { formatBytes } from '@shared/utils/format'
import { resolveArtifactFormat } from '@shared/components/artifacts/artifactFormat'

const props = defineProps<{ artifact: ArtifactInfo }>()
const emit = defineEmits<{ close: [] }>()

const renderers: Record<string, Component> = {
  md: defineAsyncComponent(() =>
    import('@shared/components/renderers/MarkdownArtifactRenderer.vue'),
  ),
  markdown: defineAsyncComponent(() =>
    import('@shared/components/renderers/MarkdownArtifactRenderer.vue'),
  ),
  html: defineAsyncComponent(() =>
    import('@shared/components/renderers/HtmlArtifactRenderer.vue'),
  ),
  docx: defineAsyncComponent(() =>
    import('@shared/components/renderers/DocxArtifactRenderer.vue'),
  ),
  pdf: defineAsyncComponent(() => import('@shared/components/renderers/PdfArtifactRenderer.vue')),
  xlsx: defineAsyncComponent(() =>
    import('@shared/components/renderers/XlsxArtifactRenderer.vue'),
  ),
}

const TEXT_FORMATS = new Set(['txt', 'csv', 'json', 'log', 'xml', 'yaml', 'yml', 'tsv', 'code'])

const downloading = ref(false)
const textContent = ref('')
const textLoading = ref(false)
const textError = ref('')
let textToken = 0

const previewFormat = computed(() =>
  resolveArtifactFormat(props.artifact.format, props.artifact.filename),
)

const renderer = computed<Component | null>(() => renderers[previewFormat.value] || null)

const isText = computed(() => !renderer.value && TEXT_FORMATS.has(previewFormat.value))

const formatLabel = computed(() => {
  switch (previewFormat.value) {
    case 'md':
    case 'markdown':
      return 'Markdown'
    case 'docx':
      return 'Word'
    case 'xlsx':
      return 'Excel'
    case 'html':
      return 'HTML'
    case 'pdf':
      return 'PDF'
    default:
      return previewFormat.value.toUpperCase() || '文件'
  }
})

async function loadText() {
  const token = ++textToken
  textContent.value = ''
  textError.value = ''
  if (!isText.value) return
  textLoading.value = true
  try {
    const blob = await artifactsApi.preview(props.artifact.id)
    if (token !== textToken) return
    textContent.value = await blob.text()
  } catch (err) {
    if (token === textToken) textError.value = describeError(err)
  } finally {
    if (token === textToken) textLoading.value = false
  }
}

async function download() {
  if (downloading.value) return
  downloading.value = true
  try {
    const blob = await artifactsApi.download(props.artifact.id)
    const url = URL.createObjectURL(blob)
    try {
      const link = document.createElement('a')
      link.href = url
      link.download = props.artifact.filename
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

watch(
  () => [props.artifact.id, props.artifact.version] as const,
  () => void loadText(),
  { immediate: true },
)
</script>

<template>
  <section class="artifact-panel">
    <header class="panel-head">
      <div class="panel-title">
        <span class="panel-name" :title="artifact.filename">{{ artifact.filename }}</span>
        <span class="panel-meta">
          {{ formatLabel }} · {{ formatBytes(artifact.size) }}
          <template v-if="artifact.version > 1"> · v{{ artifact.version }}</template>
        </span>
      </div>
      <div class="panel-actions">
        <el-button link size="small" :icon="Download" :loading="downloading" @click="download">
          下载
        </el-button>
        <el-button link size="small" :icon="Close" title="关闭预览" @click="emit('close')" />
      </div>
    </header>

    <div class="panel-body">
      <component
        :is="renderer"
        v-if="renderer"
        :key="`${artifact.id}:${artifact.version}`"
        :artifact="artifact"
      />
      <div v-else-if="isText" v-loading="textLoading" class="text-preview">
        <div v-if="textError" class="preview-error">{{ textError }}</div>
        <pre v-else>{{ textContent }}</pre>
      </div>
      <div v-else class="unsupported">
        <el-icon class="unsupported-icon"><Document /></el-icon>
        <p>暂不支持在线预览 {{ formatLabel }}，请下载原文件查看。</p>
        <el-button type="primary" plain size="small" :icon="Download" @click="download">
          下载文件
        </el-button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.artifact-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: #fff;
}

.panel-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--app-border);
}

.panel-title {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.panel-name {
  font-size: 12.5px;
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.panel-meta {
  font-size: 10.5px;
  color: var(--app-muted);
}

.panel-actions {
  flex: 0 0 auto;
  display: flex;
  gap: 2px;
}

.panel-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow: hidden;
  display: flex;
}

.panel-body > * {
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
}

.text-preview {
  overflow: auto;
  height: 100%;
  background: #fbfcfe;
}

.text-preview pre {
  margin: 0;
  padding: 14px;
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  font-size: 11.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.preview-error {
  padding: 14px;
  color: var(--el-color-danger);
  font-size: 12px;
}

.unsupported {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 28px;
  text-align: center;
  color: var(--app-muted);
  font-size: 12px;
}

.unsupported-icon {
  font-size: 30px;
  color: var(--app-muted);
}

.unsupported p {
  margin: 0;
  line-height: 1.6;
}
</style>
