import axios, { AxiosError } from 'axios'

interface ApiErrorBody {
  detail?: string | Array<{ msg?: string }>
}

const http = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL || '/api',
  timeout: 300_000,
})

http.interceptors.response.use(
  (response) => response,
  (error: AxiosError<ApiErrorBody>) => {
    let message = error.message || '请求失败'
    const detail = error.response?.data?.detail
    if (typeof detail === 'string') {
      message = detail
    } else if (Array.isArray(detail)) {
      message = detail
        .map((item) => item.msg || '')
        .filter(Boolean)
        .join('；') || message
    } else if (error.code === 'ECONNABORTED') {
      message = '请求超时，请稍后重试'
    } else if (!error.response) {
      message = '无法连接后端服务，请确认 LLM-Analysis-server 已启动'
    }
    return Promise.reject(new Error(message))
  },
)

export default http
