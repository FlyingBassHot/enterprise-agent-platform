import 'axios'

declare module 'axios' {
  export interface AxiosRequestConfig {
    /** Suppress the global error toast for best-effort requests. */
    silent?: boolean
  }
}
