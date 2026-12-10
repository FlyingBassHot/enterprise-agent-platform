<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { formatBytes } from '@shared/utils/format'
import AttachmentPreview from './AttachmentPreview.vue'
import type { ArtifactInfo, AvailableModel } from '@own/types'

const props = withDefaults(
  defineProps<{
    modelValue: string
    attachments: ArtifactInfo[]
    models: AvailableModel[]
    modelId: string
    modelDisabled: boolean
    sending: boolean
    uploading: boolean
    canSend: boolean
    canStop: boolean
    disabled: boolean
    hint?: string
    attachmentIngest?: 'default' | 'save' | 'skip'
  }>(),
  {
    modelValue: '',
    attachments: () => [],
    models: () => [],
    modelId: '',
    modelDisabled: false,
    sending: false,
    uploading: false,
    canSend: false,
    canStop: false,
    disabled: false,
    hint: 'Enter 发送 · Shift + Enter 换行',
    attachmentIngest: 'default',
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
  send: []
  stop: []
  attach: [files: File[]]
  'remove-attachment': [index: number]
  'update:model-id': [value: string]
  'update:attachment-ingest': [value: 'default' | 'save' | 'skip']
}>()

const TEXTAREA_MIN_HEIGHT = 56
const TEXTAREA_MAX_HEIGHT = 240

const textareaRef = ref<HTMLTextAreaElement | null>(null)
const fileInputRef = ref<HTMLInputElement | null>(null)
const composing = ref(false)
const dragging = ref(false)
let dragDepth = 0

const hasContent = computed(
  () => props.modelValue.trim().length > 0 || props.attachments.length > 0,
)

const canSubmit = computed(
  () =>
    props.canSend &&
    hasContent.value &&
    !props.sending &&
    !props.uploading &&
    !props.disabled &&
    !props.canStop,
)

const canAcceptFiles = computed(() => !props.disabled && !props.uploading)

function resizeTextarea() {
  const el = textareaRef.value
  if (!el) return
  el.style.height = 'auto'
  const next = Math.min(
    Math.max(el.scrollHeight, TEXTAREA_MIN_HEIGHT),
    TEXTAREA_MAX_HEIGHT,
  )
  el.style.height = `${next}px`
  el.style.overflowY = el.scrollHeight > TEXTAREA_MAX_HEIGHT ? 'auto' : 'hidden'
}

watch(
  () => props.modelValue,
  () => {
    void nextTick(resizeTextarea)
  },
)

function onInput(event: Event) {
  resizeTextarea()
  emit('update:modelValue', (event.target as HTMLTextAreaElement).value)
}

onMounted(resizeTextarea)

function onKeydown(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey) return
  if (event.isComposing || composing.value || event.keyCode === 229) return
  event.preventDefault()
  requestSend()
}

function requestSend() {
  if (!canSubmit.value) return
  emit('send')
}

function openFilePicker() {
  if (props.disabled || props.uploading) return
  fileInputRef.value?.click()
}

function onFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  input.value = ''
  if (!files.length) return
  emit('attach', files)
}

let clipboardSequence = 0

function modelOptionLabel(model: AvailableModel): string {
  const provider = model.provider_name || model.provider_type
  return `${provider} · ${model.model_name}`
}

function onModelChange(event: Event) {
  emit('update:model-id', (event.target as HTMLSelectElement).value)
}

function onIngestChange(event: Event) {
  const value = (event.target as HTMLSelectElement).value
  if (value === 'save' || value === 'skip') emit('update:attachment-ingest', value)
  else emit('update:attachment-ingest', 'default')
}

function onPaste(event: ClipboardEvent) {
  if (!canAcceptFiles.value) return
  const items = event.clipboardData?.items
  if (!items) return
  const files: File[] = []
  for (const item of Array.from(items)) {
    if (item.kind !== 'file' || !item.type.startsWith('image/')) continue
    const file = item.getAsFile()
    if (!file) continue
    const extension = item.type.split('/')[1]?.replace('jpeg', 'jpg') || 'png'
    clipboardSequence += 1
    files.push(
      new File([file], file.name || `clipboard-${Date.now()}-${clipboardSequence}.${extension}`, {
        type: item.type,
        lastModified: Date.now(),
      }),
    )
  }
  if (!files.length) return
  event.preventDefault()
  emit('attach', files)
}

function isFileDrag(event: DragEvent) {
  const types = event.dataTransfer?.types
  return types ? Array.from(types).includes('Files') : false
}

function onDragEnter(event: DragEvent) {
  if (!isFileDrag(event)) return
  event.preventDefault()
  dragDepth += 1
  if (canAcceptFiles.value) dragging.value = true
}

function onDragOver(event: DragEvent) {
  if (!isFileDrag(event)) return
  event.preventDefault()
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy'
  if (canAcceptFiles.value) dragging.value = true
}

function onDragLeave() {
  if (!dragging.value && dragDepth === 0) return
  dragDepth = Math.max(0, dragDepth - 1)
  if (dragDepth === 0) resetDrag()
}

function onDrop(event: DragEvent) {
  if (!isFileDrag(event)) return
  event.preventDefault()
  resetDrag()
  if (!canAcceptFiles.value) return
  const files = Array.from(event.dataTransfer?.files ?? [])
  if (files.length) emit('attach', files)
}

function resetDrag() {
  dragDepth = 0
  dragging.value = false
}
</script>

<template>
  <div class="composer-shell">
    <div
      class="composer"
      :class="{ 'is-disabled': disabled, 'is-dragging': dragging }"
      :aria-busy="sending || uploading"
      @dragenter="onDragEnter"
      @dragover="onDragOver"
      @dragleave="onDragLeave"
      @dragend="resetDrag"
      @drop="onDrop"
    >
      <div v-if="attachments.length" class="attachment-strip" aria-label="已选附件">
        <span v-for="(file, index) in attachments" :key="file.id || `${file.filename}-${index}`" class="chip">
          <AttachmentPreview :artifact="file" compact :interactive="false" />
          <span class="chip-name" :title="file.filename">{{ file.filename }}</span>
          <span class="chip-size">{{ formatBytes(file.size) }}</span>
          <button
            type="button"
            class="chip-remove"
            :disabled="disabled"
            :aria-label="`移除附件 ${file.filename}`"
            :title="`移除附件 ${file.filename}`"
            @click="emit('remove-attachment', index)"
          >
            <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true">
              <path d="M3 3l6 6M9 3l-6 6" stroke-linecap="round" />
            </svg>
          </button>
        </span>
      </div>

      <textarea
        ref="textareaRef"
        class="input"
        rows="1"
        :value="modelValue"
        :disabled="disabled"
        placeholder="描述你的任务…"
        aria-label="消息内容"
        title="Enter 发送，Shift + Enter 换行"
        @input="onInput"
        @keydown="onKeydown"
        @paste="onPaste"
        @compositionstart="composing = true"
        @compositionend="composing = false"
      />

      <div class="toolbar">
        <div class="tools-left">
          <button
            type="button"
            class="attach"
            :disabled="disabled || uploading"
            aria-label="添加附件"
            title="添加附件"
            @click="openFilePicker"
          >
            <svg v-if="!uploading" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
              <path
                d="M12.8 6.4l-5 5a2.1 2.1 0 0 0 2.9 3l5.6-5.6a3.7 3.7 0 0 0-5.2-5.2L5.4 9.3a5.3 5.3 0 0 0 7.4 7.4l4.1-4.1"
                stroke-linecap="round"
                stroke-linejoin="round"
              />
            </svg>
            <span v-else class="spinner" aria-hidden="true" />
          </button>

          <input
            ref="fileInputRef"
            class="file-input"
            type="file"
            multiple
            tabindex="-1"
            aria-hidden="true"
            @change="onFileChange"
          />

          <label
            v-if="attachments.length"
            class="model-picker"
            title="附件上传时按此设置决定是否存入个人知识库"
          >
            <span class="model-label">附件入库</span>
            <select
              class="model-select"
              :value="attachmentIngest"
              aria-label="附件是否存入个人知识库"
              @change="onIngestChange"
            >
              <option value="default">跟随设置</option>
              <option value="save">本次保存</option>
              <option value="skip">本次不保存</option>
            </select>
          </label>

          <label v-if="models.length" class="model-picker" title="选择本次对话使用的模型">
            <span class="model-label">模型</span>
            <select
              class="model-select"
              :value="modelId"
              :disabled="modelDisabled"
              aria-label="选择模型"
              @change="onModelChange"
            >
              <option v-for="model in models" :key="model.id" :value="model.id">
                {{ modelOptionLabel(model) }}
              </option>
            </select>
          </label>

          <span v-if="uploading" class="upload-state" role="status">上传中…</span>

        </div>

        <div class="tools-right">
          <button
            v-if="canStop"
            type="button"
            class="action stop"
            :disabled="disabled"
            aria-label="停止生成"
            title="停止生成"
            @click="emit('stop')"
          >
            <svg viewBox="0 0 16 16" aria-hidden="true">
              <rect x="4.5" y="4.5" width="7" height="7" rx="1.5" fill="currentColor" />
            </svg>
          </button>
          <button
            v-else
            type="button"
            class="action send"
            :disabled="!canSubmit"
            aria-label="发送"
            title="发送（Enter）"
            @click="requestSend"
          >
            <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.9" aria-hidden="true">
              <path d="M10 15.5V4.5M5.2 9.3L10 4.5l4.8 4.8" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </div>
      </div>

      <div v-if="dragging" class="drop-overlay" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
          <path d="M12 16V5m0 0L7.5 9.5M12 5l4.5 4.5" stroke-linecap="round" stroke-linejoin="round" />
          <path d="M4.5 15.5v2a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-2" stroke-linecap="round" />
        </svg>
        <span>松开以添加文件</span>
      </div>
    </div>

    <p v-if="hint" class="hint">{{ hint }}</p>
  </div>
</template>

<style scoped>
.composer-shell {
  width: 100%;
  max-width: 800px;
  margin: 0 auto;
}

.composer {
  position: relative;
  width: 100%;
  padding: 12px 14px 10px;
  border: 1px solid var(--border);
  border-radius: 20px;
  background: var(--bg);
  box-shadow: var(--shadow-composer);
  transition:
    border-color 0.12s ease,
    box-shadow 0.12s ease,
    background-color 0.12s ease;
}

.composer:focus-within {
  border-color: var(--accent);
  box-shadow:
    0 0 0 3px rgba(79, 70, 229, 0.12),
    var(--shadow-composer);
}

.composer.is-dragging {
  border-color: var(--accent);
  box-shadow:
    0 0 0 3px rgba(79, 70, 229, 0.12),
    var(--shadow-composer);
}

.composer.is-disabled {
  background: var(--sidebar);
  box-shadow: none;
}

.input {
  display: block;
  width: 100%;
  min-height: 56px;
  max-height: 240px;
  padding: 4px 4px 0;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--text);
  font: inherit;
  line-height: 1.6;
  resize: none;
  overflow-y: hidden;
}

.input::placeholder {
  color: var(--placeholder);
}

.input:disabled {
  color: var(--muted);
  cursor: not-allowed;
}

.toolbar {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 10px;
  margin-top: 8px;
}

.tools-left {
  display: flex;
  flex: 1;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.attach {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  padding: 0;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  transition:
    background-color 0.12s ease,
    color 0.12s ease;
}

.attach svg {
  width: 19px;
  height: 19px;
}

.attach:hover:not(:disabled) {
  background: var(--surface);
  color: var(--text);
}

.attach:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 1px;
}

.attach:disabled {
  color: var(--placeholder);
  cursor: not-allowed;
}

.file-input {
  display: none;
}

.model-picker {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  max-width: 260px;
  padding: 0 4px;
  font-size: 11px;
  color: var(--app-muted);
}

.model-label {
  flex: 0 0 auto;
}

.model-select {
  min-width: 0;
  max-width: 220px;
  padding: 3px 5px;
  border: 1px solid var(--app-border);
  border-radius: 6px;
  background: var(--app-surface);
  color: var(--app-fg);
  font: inherit;
  outline: none;
}

.model-select:focus-visible {
  border-color: var(--el-color-primary);
}

.upload-state {
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
}

.spinner {
  display: inline-block;
  width: 14px;
  height: 14px;
  border: 2px solid var(--border);
  border-top-color: var(--accent);
  border-radius: 50%;
  animation: spin 0.7s linear infinite;
}

.attachment-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
  padding: 0 4px 10px;
}

.chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 260px;
  min-height: 36px;
  padding: 4px 6px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--surface);
  color: var(--text);
  font-size: 12px;
  line-height: 1;
}

.attachment-strip :deep(.attachment-preview.compact img),
.attachment-strip :deep(.attachment-preview.compact .attachment-placeholder) {
  width: 40px;
  height: 40px;
  border-radius: 8px;
}

.chip-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chip-size {
  flex: none;
  color: var(--muted);
  font-size: 11px;
}

.chip-remove {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.chip-remove svg {
  width: 12px;
  height: 12px;
}

.chip-remove:hover:not(:disabled) {
  background: var(--hover);
  color: var(--text);
}

.chip-remove:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 0;
}

.chip-remove:disabled {
  color: var(--placeholder);
  cursor: not-allowed;
}

.tools-right {
  display: flex;
  flex: none;
  align-items: center;
}

.action {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 38px;
  height: 38px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  cursor: pointer;
  transition:
    background-color 0.12s ease,
    color 0.12s ease,
    border-color 0.12s ease;
}

.action:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.send {
  background: var(--accent);
  color: #ffffff;
}

.send svg {
  width: 18px;
  height: 18px;
}

.send:hover:not(:disabled) {
  background: var(--accent-hover);
}

.send:disabled {
  background: var(--surface);
  color: var(--placeholder);
  cursor: not-allowed;
}

.stop {
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--text);
}

.stop svg {
  width: 16px;
  height: 16px;
}

.stop:hover:not(:disabled) {
  border-color: var(--danger);
  color: var(--danger);
}

.stop:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.drop-overlay {
  position: absolute;
  inset: 0;
  z-index: 2;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  border: 1.5px dashed var(--accent);
  border-radius: inherit;
  background: rgba(255, 255, 255, 0.94);
  color: var(--accent);
  font-size: 13px;
  pointer-events: none;
}

.drop-overlay svg {
  width: 24px;
  height: 24px;
}

.hint {
  margin: 7px 4px 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .spinner {
    animation-duration: 2s;
  }
}

@media (max-width: 640px) {
  .composer {
    padding: 10px 12px 8px;
    border-radius: 18px;
  }

  .input {
    padding: 2px 2px 0;
  }

  .chip {
    max-width: 210px;
  }
}
</style>
