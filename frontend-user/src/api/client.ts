import axios from 'axios'
import { ElMessage } from 'element-plus'

const client = axios.create({
  baseURL: '/api/v1',
  timeout: 120000,
})

client.interceptors.request.use((config) => {
  const token = localStorage.getItem('access_token')
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})

client.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error.response?.status as number | undefined
    const payload = error.response?.data as
      | { message?: string; detail?: string; error?: string }
      | string
      | undefined
    const backendMessage =
      typeof payload === 'string' ? '' : payload?.message || payload?.detail || payload?.error
    const message =
      backendMessage ||
      (status === 401
        ? '登录已过期，请重新登录'
        : status === 403
          ? '没有权限执行该操作'
          : status === 404
            ? '请求的资源不存在'
            : status === 409
              ? '当前状态不允许该操作，请刷新后重试'
              : status === 413
                ? '文件或请求超过平台限制'
                  : status === 502
                    ? '后端服务不可用（HTTP 502），请稍后重试'
                    : status === 504
                      ? '后端响应超时（HTTP 504），请稍后重试'
                      : status === 500
                        ? '服务器内部错误（HTTP 500），请稍后重试'
                        : !error.response
                          ? error.code === 'ECONNABORTED'
                            ? '请求超时，请稍后重试'
                            : '网络请求失败，请检查网络连接或后端服务'
                          : '请求失败')

    if (status === 401) {
      localStorage.removeItem('access_token')
      localStorage.removeItem('user_profile')
      if (!window.location.pathname.startsWith('/login')) {
        const redirect = encodeURIComponent(window.location.pathname + window.location.search)
        window.location.assign(`/login?redirect=${redirect}`)
      }
    } else if (!error.config?.silent) {
      ElMessage.error(message)
    }
    return Promise.reject(error)
  },
)

/** Runtime-safe HTTP status read for axios-like errors. */
export function httpStatus(value: unknown): number | null {
  if (typeof value !== 'object' || value === null || !('response' in value)) return null
  const response = value.response
  if (typeof response !== 'object' || response === null || !('status' in response)) return null
  return typeof response.status === 'number' ? response.status : null
}

export function describeError(value: unknown): string {
  if (typeof value === 'object' && value !== null && 'response' in value) {
    const response = (
      value as {
        response?: {
          status?: number
          data?: { message?: string; detail?: string; error?: string } | string | null
        }
      }
    ).response
    const payload = response?.data
    const message =
      typeof payload === 'string' ? payload : payload?.message || payload?.detail || payload?.error
    if (typeof message === 'string' && message) return message
    switch (response?.status) {
      case 401:
        return '登录已过期，请重新登录'
      case 403:
        return '没有权限执行该操作'
      case 404:
        return '请求的资源不存在'
      case 409:
        return '当前状态不允许该操作，请刷新后重试'
      case 413:
        return '文件或请求超过平台限制'
      case 502:
        return '后端服务不可用（HTTP 502），请稍后重试'
      case 504:
        return '后端响应超时（HTTP 504），请稍后重试'
      default:
        break
    }
  }
  return value instanceof Error && /[\u4e00-\u9fff]/.test(value.message) ? value.message : '请求失败'
}

export default client
