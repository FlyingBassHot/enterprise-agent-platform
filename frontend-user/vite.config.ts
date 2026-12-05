import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// The user app reuses rendering components from ../frontend/src. Those files
// import their siblings through '@/', so '@' maps to the admin source tree as
// well; user-app code uses '@own/' to avoid ambiguity.
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: [
      { find: '@own', replacement: fileURLToPath(new URL('./src', import.meta.url)) },
      { find: '@shared', replacement: fileURLToPath(new URL('../frontend/src', import.meta.url)) },
      { find: '@', replacement: fileURLToPath(new URL('../frontend/src', import.meta.url)) },
    ],
    dedupe: ['vue', 'vue-router', 'pinia', 'element-plus'],
  },
  server: {
    port: 5174,
    proxy: {
      '/api': {
        target: process.env.VITE_PROXY_TARGET || 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
})
