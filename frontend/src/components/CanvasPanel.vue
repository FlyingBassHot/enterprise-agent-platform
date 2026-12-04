<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Close, VideoPlay } from '@element-plus/icons-vue'
import { sandboxApi } from '@/api/platform'
import type { SandboxRunResult } from '@/types/api'

const emit = defineEmits<{ close: [] }>()

type CanvasTab = 'code' | 'preview'
type SandboxLanguage = 'python' | 'javascript'

const PYTHON_STARTER = 'print(6 * 7)'
const JAVASCRIPT_STARTER = 'console.log(6 * 7)'

const activeTab = ref<CanvasTab>('code')
const language = ref<SandboxLanguage>('python')
const code = ref(PYTHON_STARTER)
const running = ref(false)
const result = ref<SandboxRunResult | null>(null)
const runError = ref('')

const canRun = computed(() => !running.value && code.value.trim().length > 0)

watch(language, (next, previous) => {
  const previousStarter = previous === 'python' ? PYTHON_STARTER : JAVASCRIPT_STARTER
  if (code.value.trim() !== previousStarter) return
  code.value = next === 'python' ? PYTHON_STARTER : JAVASCRIPT_STARTER
})

function describeError(value: unknown): string {
  if (typeof value === 'object' && value !== null && 'response' in value) {
    const response = (value as { response?: { data?: { message?: string } } }).response
    if (response?.data?.message) return response.data.message
  }
  return value instanceof Error ? value.message : '运行失败'
}

async function run() {
  if (!canRun.value) return
  running.value = true
  runError.value = ''
  result.value = null
  try {
    result.value = await sandboxApi.run({
      code: code.value,
      language: language.value,
      timeout_seconds: 10,
    })
  } catch (err) {
    runError.value = describeError(err)
  } finally {
    running.value = false
  }
}
</script>

<template>
  <aside class="canvas-panel">
    <div class="canvas-head">
      <div class="canvas-title">
        <span class="canvas-mark">C</span>
        <span>Canvas</span>
        <span class="canvas-sub">代码画布</span>
      </div>
      <el-button link :icon="Close" title="关闭 Canvas" @click="emit('close')" />
    </div>

    <div class="canvas-tabs">
      <button
        type="button"
        class="canvas-tab"
        :class="{ active: activeTab === 'code' }"
        @click="activeTab = 'code'"
      >
        Code
      </button>
      <button
        type="button"
        class="canvas-tab"
        :class="{ active: activeTab === 'preview' }"
        @click="activeTab = 'preview'"
      >
        Preview
      </button>
    </div>

    <div v-show="activeTab === 'code'" class="canvas-body">
      <div class="canvas-toolbar">
        <el-select v-model="language" size="small" class="canvas-language">
          <el-option label="Python" value="python" />
          <el-option label="JavaScript" value="javascript" />
        </el-select>
        <el-button
          type="primary"
          size="small"
          :icon="VideoPlay"
          :loading="running"
          :disabled="!canRun"
          @click="run"
        >
          Run
        </el-button>
      </div>

      <el-input
        v-model="code"
        type="textarea"
        class="canvas-editor"
        :autosize="{ minRows: 8, maxRows: 20 }"
        resize="none"
        spellcheck="false"
      />

      <div class="output-card">
        <div class="output-head">
          <span>Output</span>
          <span v-if="result" class="output-meta">
            exit {{ result.exit_code }} · {{ result.duration_ms }}ms
          </span>
        </div>
        <div v-if="runError" class="output-error">{{ runError }}</div>
        <template v-else-if="result">
          <pre v-if="result.stdout" class="output-stdout">{{ result.stdout }}</pre>
          <pre v-if="result.stderr" class="output-stderr">{{ result.stderr }}</pre>
          <div v-if="!result.stdout && !result.stderr" class="output-empty">（无输出）</div>
          <div v-if="result.timed_out || result.truncated" class="output-flags">
            <el-tag v-if="result.timed_out" type="warning" size="small">Timed out</el-tag>
            <el-tag v-if="result.truncated" type="info" size="small">
              Output truncated
            </el-tag>
          </div>
        </template>
        <div v-else class="output-empty">运行代码后在此查看输出。</div>
      </div>
    </div>

    <div v-if="activeTab === 'preview'" class="canvas-body preview-body">
      <div class="preview-note">
        Code 中的内容作为 HTML 在隔离 iframe 中渲染（sandbox="allow-scripts"，不启用同源权限）。
      </div>
      <iframe
        class="preview-frame"
        title="Canvas HTML preview"
        sandbox="allow-scripts"
        :srcdoc="code"
      />
    </div>
  </aside>
</template>

<style scoped>
.canvas-panel {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--app-surface);
}

.canvas-head {
  flex: none;
  padding: 13px 14px 10px;
  border-bottom: 1px solid var(--app-border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.canvas-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 660;
}

.canvas-mark {
  width: 22px;
  height: 22px;
  border-radius: 6px;
  display: grid;
  place-items: center;
  font-size: 11px;
  font-weight: 700;
  color: #fff;
  background: linear-gradient(135deg, #6d28d9, #7c3aed);
}

.canvas-sub {
  font-size: 10.5px;
  font-weight: 500;
  color: var(--app-muted);
}

.canvas-tabs {
  flex: none;
  display: flex;
  gap: 4px;
  padding: 8px 12px 0;
  border-bottom: 1px solid var(--app-border);
}

.canvas-tab {
  border: 0;
  background: transparent;
  padding: 7px 10px 8px;
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  color: var(--app-muted);
  border-bottom: 2px solid transparent;
  cursor: pointer;
}

.canvas-tab.active {
  color: var(--el-color-primary);
  border-bottom-color: var(--el-color-primary);
}

.canvas-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.canvas-toolbar {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.canvas-language {
  width: 126px;
}

.canvas-editor :deep(.el-textarea__inner) {
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  font-size: 11.5px;
  line-height: 1.6;
  tab-size: 2;
}

.output-card {
  flex: none;
  border: 1px solid #1e293b;
  border-radius: 10px;
  background: #0f172a;
  color: #e2e8f0;
  padding: 9px 10px;
  min-height: 78px;
  max-height: 260px;
  overflow-y: auto;
}

.output-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 5px;
  font-size: 10px;
  font-weight: 650;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  color: #94a3b8;
}

.output-meta {
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  font-size: 9.5px;
  text-transform: none;
  letter-spacing: 0;
}

.output-stdout,
.output-stderr {
  margin: 0;
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  font-size: 11px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
}

.output-stderr,
.output-error {
  color: #fca5a5;
}

.output-error {
  font-size: 11.5px;
  line-height: 1.55;
  word-break: break-word;
}

.output-empty {
  color: #64748b;
  font-size: 11px;
  line-height: 1.55;
}

.output-flags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 6px;
}

.preview-body {
  overflow: hidden;
}

.preview-note {
  flex: none;
  font-size: 10.5px;
  line-height: 1.55;
  color: var(--app-muted);
}

.preview-frame {
  flex: 1;
  width: 100%;
  min-height: 280px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: #fff;
}
</style>
