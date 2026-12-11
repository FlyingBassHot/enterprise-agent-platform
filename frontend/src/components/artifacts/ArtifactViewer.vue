<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref } from 'vue'
import { Close, Download, FullScreen } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

const renderers = {
  md: defineAsyncComponent(() => import('@/components/renderers/MarkdownArtifactRenderer.vue')),
  markdown: defineAsyncComponent(
    () => import('@/components/renderers/MarkdownArtifactRenderer.vue'),
  ),
  html: defineAsyncComponent(() => import('@/components/renderers/HtmlArtifactRenderer.vue')),
  docx: defineAsyncComponent(() => import('@/components/renderers/DocxArtifactRenderer.vue')),
  pdf: defineAsyncComponent(() => import('@/components/renderers/PdfArtifactRenderer.vue')),
  xlsx: defineAsyncComponent(() => import('@/components/renderers/XlsxArtifactRenderer.vue')),
  csv: defineAsyncComponent(() => import('@/components/renderers/TextArtifactRenderer.vue')),
  json: defineAsyncComponent(() => import('@/components/renderers/TextArtifactRenderer.vue')),
  txt: defineAsyncComponent(() => import('@/components/renderers/TextArtifactRenderer.vue')),
  log: defineAsyncComponent(() => import('@/components/renderers/TextArtifactRenderer.vue')),
}
import { artifactsApi } from '@/api/platform'
import type { ArtifactInfo } from '@/types/api'
import { formatBytes } from '@/utils/format'
import { resolveArtifactFormat } from '@/components/artifacts/artifactFormat'

const props = defineProps<{ artifact: ArtifactInfo }>()
const emit = defineEmits<{ close: [] }>()

const fullscreen = ref(false)
const downloading = ref(false)

const previewFormat = computed(() => resolveArtifactFormat(props.artifact.format, props.artifact.filename))

const renderer = computed(() => {
  return renderers[previewFormat.value as keyof typeof renderers] ?? null
})

const formatLabel = computed(() => previewFormat.value.toUpperCase() || 'FILE')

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
      // Revoking synchronously after click() cancels the download in some browsers.
      window.setTimeout(() => URL.revokeObjectURL(url), 4000)
    }
  } catch (err) {
    ElMessage.error(`下载失败：${err instanceof Error && /[\u4e00-\u9fff]/.test(err.message) ? err.message : '未知错误'}`)
  } finally {
    downloading.value = false
  }
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && fullscreen.value) {
    fullscreen.value = false
  }
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <section class="artifact-viewer" :class="{ fullscreen }">
    <header class="viewer-head">
      <div class="viewer-title">
        <span class="viewer-name" :title="artifact.filename">{{ artifact.filename }}</span>
        <span class="viewer-meta">
          {{ formatLabel }} · {{ formatBytes(artifact.size) }}
          <template v-if="artifact.version > 1"> · v{{ artifact.version }}</template>
        </span>
      </div>
      <div class="viewer-actions">
        <el-button link size="small" :icon="Download" :loading="downloading" @click="download">
          下载
        </el-button>
        <el-button
          link
          size="small"
          :icon="FullScreen"
          :title="fullscreen ? '退出全屏' : '全屏'"
          @click="fullscreen = !fullscreen"
        />
        <el-button link size="small" :icon="Close" title="关闭" @click="emit('close')" />
      </div>
    </header>
    <div class="viewer-body">
      <component
        :is="renderer"
        v-if="renderer"
        :key="`${artifact.id}:${artifact.version}`"
        :artifact="artifact"
      />
      <div v-else class="unsupported">
        暂不支持预览 {{ formatLabel }}，请下载原文件。
        <el-button size="small" type="primary" plain @click="download">下载</el-button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.artifact-viewer {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: #fff;
}

.artifact-viewer.fullscreen {
  position: fixed;
  inset: 0;
  z-index: 2600;
  height: 100vh;
}

.viewer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 9px 10px;
  border-bottom: 1px solid var(--app-border);
  flex: 0 0 auto;
  background: #fff;
}

.viewer-title {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.viewer-name {
  font-size: 12.5px;
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.viewer-meta {
  font-size: 10.5px;
  color: var(--app-muted);
}

.viewer-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex: 0 0 auto;
}

.viewer-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow: hidden;
}

.viewer-body > * {
  height: 100%;
  min-height: 0;
  overflow: auto;
}

.unsupported {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 24px;
  color: var(--app-muted);
  font-size: 12px;
  text-align: center;
}
</style>
