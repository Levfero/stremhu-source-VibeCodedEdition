import type { AxiosRequestConfig } from 'axios'
import axios, { isAxiosError } from 'axios'

export const AXIOS_INSTANCE = axios.create({
  withCredentials: true,
})

// HH-1: on an unexpected 401, do a full navigation to /login once.
let redirectPending = false
const AUTH_PREFIX = '/api/auth/'
const LOGIN_PREFIX = '/login'

AXIOS_INSTANCE.interceptors.response.use(
  (response) => response,
  (error: unknown) => {
    if (
      isAxiosError(error) &&
      error.response?.status === 401 &&
      !redirectPending &&
      !(error.config?.url ?? '').startsWith(AUTH_PREFIX) &&
      !window.location.pathname.startsWith(LOGIN_PREFIX)
    ) {
      redirectPending = true
      window.location.assign('/login')
    }
    return Promise.reject(error) // always propagate (toasts / query error states)
  },
)

export const sourceClientInstance = async <T>(
  config: AxiosRequestConfig,
  options?: AxiosRequestConfig,
): Promise<T> => {
  const response = await AXIOS_INSTANCE<T>({ ...config, ...options })
  return response.data
}
