import axios from 'axios'
import { ElMessage } from 'element-plus'

const client = axios.create({
  baseURL: '/api/v1',
  timeout: 60000,
})

client.interceptors.request.use((config) => {
  const token = localStorage.getItem('access_token')
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

client.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error.response?.status
    const payload = error.response?.data as
      | { message?: string; detail?: string; error?: string }
      | string
      | undefined
    const backendMessage =
      typeof payload === 'string'
        ? ''
        : payload?.message || payload?.detail || payload?.error
    const message =
      backendMessage ||
      (status === 502
        ? '后端服务不可用（HTTP 502）：后端可能正在重启，或反向代理无法连接上游。请稍后重试。'
        : status === 504
          ? '后端响应超时（HTTP 504），请稍后重试。'
          : status === 500
            ? '服务器内部错误（HTTP 500），请稍后重试。'
            : !error.response
              ? error.code === 'ECONNABORTED'
                ? '请求超时，请稍后重试。'
                : '网络请求失败，请检查网络连接或后端服务。'
              : '请求失败')
    if (status === 401) {
      localStorage.removeItem('access_token')
      if (!window.location.pathname.startsWith('/login')) {
        window.location.href = '/login'
      }
    } else if (!error.config?.silent) {
      ElMessage.error(message)
    }
    return Promise.reject(error)
  },
)

export default client

export interface ApiError {
  code: string
  message: string
  details?: unknown
}
