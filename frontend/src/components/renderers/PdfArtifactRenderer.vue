<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import * as pdfjsLib from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import type { PreviewRenderProps } from '../preview/types'

pdfjsLib.GlobalWorkerOptions.workerSrc = `${workerUrl}${workerUrl.includes('?') ? '&' : '?'}v=2`

const props = defineProps<PreviewRenderProps>()
const canvas = ref<HTMLCanvasElement | null>(null)
const textLayer = ref<HTMLElement | null>(null)
const pageBox = ref<HTMLElement | null>(null)
const error = ref('')
const page = ref(1)
const pages = ref(0)
const scale = ref(1.15)
let documentProxy: pdfjsLib.PDFDocumentProxy | null = null
let loadingTask: pdfjsLib.PDFDocumentLoadingTask | null = null
let renderTask: pdfjsLib.RenderTask | null = null
let textLayerRender: pdfjsLib.TextLayer | null = null
let token = 0
let renderSeq = 0

const scaleLabel = computed(() => `${Math.round(scale.value * 100)}%`)

function describe(errorValue: unknown): string {
  return errorValue instanceof Error ? errorValue.message : 'PDF 加载失败'
}

async function cancelRender() {
  renderSeq += 1
  const previous = renderTask
  renderTask = null
  if (previous) {
    previous.cancel()
    try {
      await previous.promise
    } catch {
      // Superseded renders reject with RenderingCancelledException.
    }
  }
  const layer = textLayerRender
  textLayerRender = null
  layer?.cancel()
}

async function disposeDocument() {
  const doc = documentProxy
  const task = loadingTask
  documentProxy = null
  loadingTask = null
  if (task) {
    try {
      // Destroying the loading task terminates the worker and releases the
      // document/transport resources it owns.
      await task.destroy()
    } catch {
      // Ignore teardown of an already terminated loading task.
    }
  } else if (doc) {
    try {
      await doc.cleanup()
    } catch {
      // Ignore cleanup of an already released document.
    }
  }
}

async function renderPage() {
  const doc = documentProxy
  if (!doc || !canvas.value || !pageBox.value || !textLayer.value) return
  const current = ++renderSeq
  error.value = ''
  const canvasElement = canvas.value
  const layerElement = textLayer.value
  const context = canvasElement.getContext('2d')
  if (!context) {
    error.value = '无法创建 PDF 画布'
    return
  }
  // pdf.js refuses a canvas that still has an unfinished render task, so the
  // cancelled task has to settle before the next render starts.
  const previous = renderTask
  renderTask = null
  if (previous) {
    previous.cancel()
    try {
      await previous.promise
    } catch {
      // Superseded renders reject with RenderingCancelledException.
    }
  }
  const previousLayer = textLayerRender
  textLayerRender = null
  previousLayer?.cancel()
  if (current !== renderSeq || !documentProxy) return
  try {
    const pdfPage = await doc.getPage(page.value)
    if (current !== renderSeq) return
    const viewport = pdfPage.getViewport({ scale: scale.value })
    const ratio = Math.min(window.devicePixelRatio || 1, 2)
    canvasElement.width = Math.floor(viewport.width * ratio)
    canvasElement.height = Math.floor(viewport.height * ratio)
    canvasElement.style.width = `${Math.floor(viewport.width)}px`
    canvasElement.style.height = `${Math.floor(viewport.height)}px`
    layerElement.innerHTML = ''
    layerElement.style.width = `${Math.floor(viewport.width)}px`
    layerElement.style.height = `${Math.floor(viewport.height)}px`
    layerElement.style.setProperty('--total-scale-factor', String(scale.value))
    layerElement.style.setProperty('--scale-factor', String(scale.value))
    layerElement.style.setProperty('--scale-round-x', '1px')
    layerElement.style.setProperty('--scale-round-y', '1px')
    layerElement.style.setProperty('--min-font-size', '1')
    layerElement.style.setProperty('--min-font-size-inv', '1')
    layerElement.style.setProperty(
      '--text-scale-factor',
      `calc(${scale.value} * var(--min-font-size))`,
    )
    const task = pdfPage.render({
      canvas: canvasElement,
      viewport,
      transform: ratio === 1 ? undefined : [ratio, 0, 0, ratio, 0, 0],
    })
    renderTask = task
    await task.promise
    if (renderTask === task) renderTask = null
    if (current !== renderSeq) return
    const textContent = await pdfPage.getTextContent()
    if (current !== renderSeq) return
    const layer = new pdfjsLib.TextLayer({
      textContentSource: textContent,
      container: layerElement,
      viewport,
    })
    textLayerRender = layer
    await layer.render()
    if (textLayerRender === layer) textLayerRender = null
  } catch (err) {
    if (current !== renderSeq) return
    const name = (err as { name?: string })?.name
    if (name === 'RenderingCancelledException') return
    error.value = describe(err)
  }
}

async function load(blob: Blob) {
  const current = ++token
  error.value = ''
  pages.value = 0
  page.value = 1
  await cancelRender()
  await disposeDocument()
  if (current !== token) return
  try {
    const data = new Uint8Array(await blob.arrayBuffer())
    if (current !== token) return
    const task = pdfjsLib.getDocument({
      data,
      useWorkerFetch: false,
      disableAutoFetch: true,
      disableStream: true,
    })
    loadingTask = task
    const loaded = await task.promise
    if (current !== token) {
      if (loadingTask === task) loadingTask = null
      await task.destroy().catch(() => undefined)
      return
    }
    documentProxy = loaded
    pages.value = loaded.numPages
    await nextTick()
    if (current === token) await renderPage()
  } catch (err) {
    if (current !== token) return
    error.value = describe(err)
    const task = loadingTask
    loadingTask = null
    documentProxy = null
    if (task) void task.destroy().catch(() => undefined)
  }
}

function previousPage() {
  if (page.value <= 1) return
  page.value -= 1
  void renderPage()
}

function nextPage() {
  if (page.value >= pages.value) return
  page.value += 1
  void renderPage()
}

function zoom(delta: number) {
  scale.value = Math.min(3, Math.max(0.5, Number((scale.value + delta).toFixed(2))))
  void renderPage()
}

watch(() => props.blob, (blob) => void load(blob), { immediate: true })

onBeforeUnmount(() => {
  token += 1
  renderSeq += 1
  const task = renderTask
  renderTask = null
  task?.cancel()
  const layer = textLayerRender
  textLayerRender = null
  layer?.cancel()
  const doc = documentProxy
  documentProxy = null
  const loading = loadingTask
  loadingTask = null
  if (loading) void loading.destroy().catch(() => undefined)
  else if (doc) void doc.cleanup().catch(() => undefined)
})
</script>

<template>
  <div class="artifact-pdf">
    <div class="pdf-toolbar">
      <button type="button" :disabled="page <= 1" @click="previousPage">上一页</button>
      <span class="pdf-page-label">{{ page }} / {{ pages || '…' }}</span>
      <button type="button" :disabled="page >= pages" @click="nextPage">下一页</button>
      <span class="pdf-divider" />
      <button type="button" @click="zoom(-0.15)">−</button>
      <span class="pdf-page-label">{{ scaleLabel }}</span>
      <button type="button" @click="zoom(0.15)">+</button>
    </div>
    <div v-if="error" class="renderer-error">{{ error }}</div>
    <div class="pdf-scroll">
      <div ref="pageBox" class="pdf-page">
        <canvas ref="canvas" />
        <div ref="textLayer" class="textLayer pdf-text-layer" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.artifact-pdf {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 200px;
  background: var(--app-bg, #eef1f5);
}

.pdf-toolbar {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 9px;
  border-bottom: 1px solid var(--app-border, #e1e9f1);
  background: var(--app-surface, #fff);
  flex: 0 0 auto;
}

.pdf-toolbar button {
  border: 1px solid var(--app-border, #e1e9f1);
  border-radius: 5px;
  background: var(--app-surface, #fff);
  color: var(--app-text, #152436);
  font-size: 11px;
  padding: 3px 8px;
  cursor: pointer;
}

.pdf-toolbar button:disabled {
  opacity: 0.4;
  cursor: default;
}

.pdf-page-label {
  font-size: 11px;
  color: var(--app-muted, #63788d);
  min-width: 44px;
  text-align: center;
}

.pdf-divider {
  width: 1px;
  height: 16px;
  background: var(--app-border, #e1e9f1);
  margin: 0 3px;
}

.pdf-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
  padding: 12px;
}

.pdf-page {
  position: relative;
  margin: 0 auto;
  width: fit-content;
  background: var(--app-surface, #fff);
  box-shadow: 0 2px 10px color-mix(in srgb, var(--app-text, #152436) 14%, transparent);
}

.pdf-page canvas {
  display: block;
}

.pdf-text-layer {
  position: absolute;
  inset: 0;
  overflow: hidden;
  line-height: 1;
  text-align: initial;
  transform-origin: 0 0;
  color: transparent;
}

.pdf-text-layer :deep(span) {
  position: absolute;
  white-space: pre;
  cursor: text;
  transform-origin: 0% 0%;
  color: transparent;
  user-select: text;
  z-index: 1;
}

.pdf-text-layer :deep(span::selection) {
  background: color-mix(in srgb, var(--el-color-primary, #1f6fa8) 28%, transparent);
}

.renderer-error {
  color: var(--el-color-danger, #c45656);
  font-size: 12px;
  padding: 12px;
}
</style>
