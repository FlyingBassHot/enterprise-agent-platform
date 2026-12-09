<script setup lang="ts">
import { computed } from 'vue'
import { ElMessage } from 'element-plus'

type JsonSchema = Record<string, unknown>

const props = withDefaults(
  defineProps<{
    schema?: Record<string, unknown>
    applyLabel?: string
  }>(),
  { schema: () => ({}), applyLabel: '' },
)

const emit = defineEmits<{ apply: [text: string] }>()

interface ParamGuide {
  kind: 'none' | 'optional' | 'required'
  required: string[]
  optional: string[]
  template: string
}

function isRecord(value: unknown): value is JsonSchema {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function primaryType(schema: JsonSchema): string | undefined {
  if (typeof schema.type === 'string') return schema.type
  if (Array.isArray(schema.type)) {
    const found = schema.type.find((item) => typeof item === 'string' && item !== 'null')
    return typeof found === 'string' ? found : undefined
  }
  return undefined
}

function sampleString(schema: JsonSchema, name: string): string {
  const format = typeof schema.format === 'string' ? schema.format : ''
  if (format === 'date') return '2026-01-01'
  if (format === 'date-time') return '2026-01-01T00:00:00Z'
  if (format === 'email') return 'user@example.com'
  if (format === 'uri' || format === 'url') return 'https://example.com'
  if (format === 'uuid') return '00000000-0000-0000-0000-000000000000'
  const lower = name.toLowerCase()
  if (/(^|_)(to|email)$/.test(lower)) return 'user@example.com'
  if (/(url|link|href)/.test(lower)) return 'https://example.com'
  if (/(date|deadline)/.test(lower)) return '2026-01-01'
  if (lower.endsWith('_id') || lower === 'id') return '示例ID'
  if (/(^|_)year$/.test(lower)) return '2026'
  if (lower.endsWith('_code') || lower === 'code') return '001'
  if (/(filename|file_name)/.test(lower)) return '示例文件.pdf'
  if (/(query|keyword|search)/.test(lower)) return '示例查询'
  if (/(content|body|stem|answer|summary|title|name|description)/.test(lower)) {
    return '示例内容'
  }
  const minLength = typeof schema.minLength === 'number' ? schema.minLength : 0
  return minLength > 2 ? '示例'.repeat(Math.ceil(minLength / 2)).slice(0, minLength) : '示例'
}

function sampleValue(
  schema: JsonSchema,
  defs: JsonSchema,
  name = '',
  depth = 0,
): unknown {
  if (depth > 8) return null
  if (typeof schema.$ref === 'string' && schema.$ref.startsWith('#/$defs/')) {
    const target = defs[schema.$ref.slice('#/$defs/'.length)]
    if (isRecord(target)) return sampleValue(target, defs, name, depth + 1)
  }
  if ('const' in schema) return schema.const
  if (Array.isArray(schema.enum) && schema.enum.length > 0) return schema.enum[0]
  if ('default' in schema && schema.default !== undefined) return schema.default

  const alternatives = [
    ...(Array.isArray(schema.anyOf) ? schema.anyOf : []),
    ...(Array.isArray(schema.oneOf) ? schema.oneOf : []),
  ].filter(isRecord)
  if (alternatives.length > 0) {
    const chosen = alternatives.find((item) => primaryType(item) !== 'null') ?? alternatives[0]
    return sampleValue(chosen, defs, name, depth + 1)
  }

  const type = primaryType(schema)
  if (type === 'object' || isRecord(schema.properties)) {
    const propsMap = isRecord(schema.properties) ? schema.properties : {}
    const required = Array.isArray(schema.required)
      ? schema.required.filter((item): item is string => typeof item === 'string')
      : []
    const result: Record<string, unknown> = {}
    for (const key of required) {
      result[key] = sampleValue(
        isRecord(propsMap[key]) ? propsMap[key] : {},
        defs,
        key,
        depth + 1,
      )
    }
    return result
  }
  if (type === 'array') {
    const minItems = typeof schema.minItems === 'number' ? schema.minItems : 0
    const itemSchema = Array.isArray(schema.items) ? schema.items[0] : schema.items
    if (minItems > 0) {
      const item = isRecord(itemSchema) ? itemSchema : {}
      return Array.from({ length: minItems }, () => sampleValue(item, defs, name, depth + 1))
    }
    return []
  }
  if (type === 'integer' || type === 'number') {
    if (typeof schema.minimum === 'number') return schema.minimum
    if (/(^|_)year$/.test(name.toLowerCase())) return new Date().getFullYear()
    return 0
  }
  if (type === 'boolean') return false
  if (type === 'null') return null
  if (type === 'string') return sampleString(schema, name)
  return null
}

function buildGuide(schema: Record<string, unknown> | undefined): ParamGuide {
  const root = isRecord(schema) ? schema : {}
  const propsMap = isRecord(root.properties) ? root.properties : {}
  const required = Array.isArray(root.required)
    ? root.required.filter((item): item is string => typeof item === 'string')
    : []
  const optional = Object.keys(propsMap).filter((key) => !required.includes(key))
  const defs = isRecord(root.$defs) ? root.$defs : {}
  const sample: Record<string, unknown> = {}
  for (const key of required) {
    sample[key] = sampleValue(isRecord(propsMap[key]) ? propsMap[key] : {}, defs, key)
  }
  const kind: ParamGuide['kind'] =
    Object.keys(propsMap).length === 0
      ? 'none'
      : required.length > 0
        ? 'required'
        : 'optional'
  return {
    kind,
    required,
    optional,
    template: JSON.stringify(sample, null, 2),
  }
}

const guide = computed(() => buildGuide(props.schema))

const allowExtra = computed(() => {
  const root = isRecord(props.schema) ? props.schema : {}
  return root.additionalProperties !== false
})

function applyTemplate() {
  emit('apply', guide.value.template)
}

function fallbackCopy(text: string) {
  const area = document.createElement('textarea')
  area.value = text
  area.style.position = 'fixed'
  area.style.opacity = '0'
  document.body.appendChild(area)
  area.select()
  const ok = document.execCommand('copy')
  document.body.removeChild(area)
  if (!ok) throw new Error('copy failed')
}

async function copyTemplate() {
  const text = guide.value.template
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      fallbackCopy(text)
    }
    ElMessage.success('参数模板已复制')
  } catch {
    try {
      fallbackCopy(text)
      ElMessage.success('参数模板已复制')
    } catch {
      ElMessage.warning('复制失败，请手动选择文本')
    }
  }
}
</script>

<template>
  <div class="param-guide">
    <div class="param-guide-head">
      <span class="param-guide-title">参数模板</span>
      <div class="param-guide-actions">
        <el-button size="small" text type="primary" @click="copyTemplate">复制</el-button>
        <el-button
          v-if="applyLabel && guide.kind !== 'none'"
          size="small"
          text
          type="primary"
          @click="applyTemplate"
        >
          {{ applyLabel }}
        </el-button>
      </div>
    </div>

    <template v-if="guide.kind === 'none'">
      <div class="param-note">
        {{
          allowExtra
            ? '该工具没有声明参数；保持 {} 最安全，额外字段是否接受由工具自身决定。'
            : '该工具不接受参数，请保持 {}。'
        }}
      </div>
    </template>
    <template v-else>
      <div class="param-row">
        <span class="param-key required">必填</span>
        <span v-if="guide.required.length" class="param-value">
          {{ guide.required.join('、') }}
        </span>
        <span v-else class="param-value">无，保持 {} 即可</span>
      </div>
      <div v-if="guide.optional.length" class="param-row">
        <span class="param-key">可选</span>
        <span class="param-value">{{ guide.optional.join('、') }}</span>
      </div>
      <pre class="param-template">{{ guide.template }}</pre>
      <div class="param-note">
        模板只保证通过参数 Schema 校验；示例值（尤其 ID、日期、URL）需替换为真实业务值。
      </div>
    </template>
  </div>
</template>

<style scoped>
.param-guide {
  border: 1px solid var(--app-border);
  border-radius: 10px;
  padding: 10px 12px;
  margin-bottom: 12px;
  background: #f8fafc;
}

.param-guide-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}

.param-guide-title {
  font-size: 12.5px;
  font-weight: 650;
}

.param-guide-actions {
  display: flex;
  gap: 2px;
}

.param-row {
  display: flex;
  gap: 8px;
  font-size: 12px;
  line-height: 1.7;
}

.param-key {
  flex: none;
  width: 34px;
  color: var(--app-muted);
}

.param-key.required {
  color: var(--el-color-danger);
}

.param-value {
  min-width: 0;
  word-break: break-word;
}

.param-template {
  margin: 8px 0 6px;
  padding: 8px 10px;
  border: 1px solid var(--app-border);
  border-radius: 8px;
  background: #fff;
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  font-size: 11.5px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 220px;
  overflow: auto;
}

.param-note {
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--app-muted);
}
</style>
