<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { PreviewRenderProps } from '../preview/types'
import { escapeHtml, hljs } from './highlight'

const props = defineProps<PreviewRenderProps>()
const text = ref('')
const error = ref('')
const loaded = ref(false)
let token = 0

const EXTENSION_LANGUAGES: Record<string, string> = {
  bash: 'bash',
  sh: 'bash',
  zsh: 'bash',
  shell: 'bash',
  css: 'css',
  go: 'go',
  java: 'java',
  js: 'javascript',
  mjs: 'javascript',
  cjs: 'javascript',
  jsx: 'javascript',
  ts: 'typescript',
  mts: 'typescript',
  cts: 'typescript',
  tsx: 'typescript',
  json: 'json',
  jsonc: 'json',
  md: 'markdown',
  markdown: 'markdown',
  py: 'python',
  pyw: 'python',
  rs: 'rust',
  sql: 'sql',
  html: 'xml',
  htm: 'xml',
  xml: 'xml',
  svg: 'xml',
  vue: 'xml',
  yaml: 'yaml',
  yml: 'yaml',
}

function resolveLanguage(filename: string, rawFormat?: string | null): string {
  const raw = (rawFormat || '').trim().toLowerCase()
  if (raw) {
    const mapped = EXTENSION_LANGUAGES[raw] ?? raw
    if (hljs.getLanguage(mapped)) return mapped
  }
  const base = (filename || '').trim().toLowerCase().split(/[\\/]/).pop() || ''
  const dot = base.lastIndexOf('.')
  if (dot >= 0) {
    const mapped = EXTENSION_LANGUAGES[base.slice(dot + 1)] ?? base.slice(dot + 1)
    if (hljs.getLanguage(mapped)) return mapped
  }
  return ''
}

const language = computed(() => resolveLanguage(props.filename, props.rawFormat))
const highlighted = computed(() => {
  const source = text.value
  if (!source) return ''
  if (language.value) {
    try {
      return hljs.highlight(source, { language: language.value, ignoreIllegals: true }).value
    } catch {
      return escapeHtml(source)
    }
  }
  return escapeHtml(source)
})
const lineCount = computed(() => (text.value ? text.value.split('\n').length : 0))

async function decode(blob: Blob) {
  const current = ++token
  error.value = ''
  text.value = ''
  loaded.value = false
  try {
    const value = await blob.text()
    if (current !== token) return
    text.value = value
    loaded.value = true
  } catch (err) {
    if (current === token) {
      error.value = err instanceof Error && /[\u4e00-\u9fff]/.test(err.message)
        ? err.message
        : '代码加载失败'
    }
  }
}

watch(() => props.blob, (blob) => void decode(blob), { immediate: true })
onBeforeUnmount(() => {
  token += 1
})
</script>

<template>
  <div class="artifact-code">
    <div v-if="error" class="renderer-error">{{ error }}</div>
    <div v-else-if="text" class="code-view">
      <div class="code-gutter" aria-hidden="true">
        <span v-for="line in lineCount" :key="line">{{ line }}</span>
      </div>
      <pre class="code-content"><code class="hljs" :class="language ? `language-${language}` : ''" v-html="highlighted"></code></pre>
    </div>
    <div v-else-if="loaded" class="renderer-empty">文件内容为空</div>
  </div>
</template>

<style scoped>
.artifact-code {
  height: 100%;
  min-height: 160px;
  overflow: auto;
  background: var(--app-surface, #fff);
  color: var(--app-text, #1f2937);
}

.code-view {
  display: flex;
  align-items: stretch;
  min-width: max-content;
  min-height: 100%;
  font: 12.5px/1.65 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
}

.code-gutter {
  position: sticky;
  left: 0;
  z-index: 1;
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
  padding: 14px 10px 14px 12px;
  border-right: 1px solid var(--app-border, #e1e9f1);
  background: var(--app-bg, #f3f7fb);
  color: var(--app-muted, #63788d);
  font: inherit;
  line-height: inherit;
  text-align: right;
  user-select: none;
}

.code-gutter span {
  display: block;
  line-height: inherit;
}

.code-content {
  flex: 1 1 auto;
  margin: 0;
  padding: 14px 16px;
  overflow: visible;
  background: transparent;
  font: inherit;
  line-height: inherit;
  tab-size: 2;
}

.code-content code {
  display: block;
  color: inherit;
  background: transparent;
  font: inherit;
  line-height: inherit;
  white-space: pre;
}

.renderer-error {
  color: var(--el-color-danger, #c45656);
  font-size: 12px;
  padding: 12px;
}

.renderer-empty {
  padding: 20px;
  text-align: center;
  color: var(--app-muted, #63788d);
  font-size: 12px;
}
</style>
