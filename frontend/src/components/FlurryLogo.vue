<script setup lang="ts">
import { useId } from 'vue'

const props = withDefaults(
  defineProps<{
    mode?: 'idle' | 'thinking' | 'output'
    /** ``ice`` for dark surfaces, ``deep`` for light surfaces. */
    tone?: 'ice' | 'deep'
    size?: number
  }>(),
  { mode: 'idle', tone: 'ice', size: 32 },
)

const gradientId = `flurry-ice-${useId()}`
const branchId = `flurry-branch-${useId()}`
</script>

<template>
  <svg
    class="flurry-mark"
    :width="props.size"
    :height="props.size"
    viewBox="0 0 120 120"
    role="img"
    aria-label="Flurry"
  >
    <defs>
      <linearGradient :id="gradientId" x1="0" y1="0" x2="1" y2="1">
        <template v-if="props.tone === 'deep'">
          <stop stop-color="#8ec9f0" />
          <stop offset=".55" stop-color="#4d9fd8" />
          <stop offset="1" stop-color="#1f6fa8" />
        </template>
        <template v-else>
          <stop stop-color="#fafdff" />
          <stop offset=".55" stop-color="#d4eaff" />
          <stop offset="1" stop-color="#76b7ee" />
        </template>
      </linearGradient>
    </defs>

    <g
      class="snowflake"
      :class="props.mode"
      fill="none"
      :stroke="`url(#${gradientId})`"
      stroke-width="6.5"
      stroke-linecap="round"
      stroke-linejoin="round"
    >
      <g :id="branchId">
        <path d="M60 60V15 M44 26L60 41L76 26" />
        <circle cx="60" cy="10" r="2.5" fill="#a3d2f6" stroke="none" />
      </g>

      <use :href="`#${branchId}`" transform="rotate(60 60 60)" />
      <use :href="`#${branchId}`" transform="rotate(120 60 60)" />
      <use :href="`#${branchId}`" transform="rotate(180 60 60)" />
      <use :href="`#${branchId}`" transform="rotate(240 60 60)" />
      <use :href="`#${branchId}`" transform="rotate(300 60 60)" />

      <circle
        cx="60"
        cy="60"
        r="7"
        :fill="props.tone === 'deep' ? '#eaf6ff' : '#f5fbff'"
        :stroke="props.tone === 'deep' ? '#5aa3d4' : '#b4d8f6'"
        stroke-width="2"
      />
    </g>
  </svg>
</template>

<style scoped>
.flurry-mark {
  display: block;
  flex: 0 0 auto;
  overflow: visible;
}

.snowflake {
  transform-box: view-box;
  transform-origin: 60px 60px;
}

.snowflake.idle {
  animation: none;
  transform: rotate(0deg);
  opacity: 1;
}

.snowflake.thinking {
  animation: snowspin 6s linear infinite;
}

.snowflake.output {
  animation: snowpulse 2s ease-in-out infinite;
}

@keyframes snowspin {
  from {
    transform: rotate(0deg);
  }

  to {
    transform: rotate(360deg);
  }
}

@keyframes snowpulse {
  0%,
  100% {
    transform: scale(1);
    opacity: 1;
  }

  50% {
    transform: scale(0.94);
    opacity: 0.65;
  }
}

@media (prefers-reduced-motion: reduce) {
  .snowflake {
    animation: none !important;
  }
}
</style>
