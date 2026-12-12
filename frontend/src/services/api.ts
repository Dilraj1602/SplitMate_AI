export type ApiErrorBody = {
  error?: { code?: string; message?: string; details?: unknown[] }
  detail?: string | ApiValidationIssue[]
}

export type ApiValidationIssue = { loc?: Array<string | number>; msg?: string; type?: string }

export type Collection<T> = {
  data: T[]
  pagination?: { limit: number; offset: number; total: number }
}

export type GroupSummary = {
  id: string
  name: string
  description?: string | null
  member_count?: number
  status?: 'active' | 'archived'
}

const browserHost = typeof window === 'undefined' ? '127.0.0.1' : window.location.hostname
const configuredApiUrl = import.meta.env.VITE_API_BASE_URL || `http://${browserHost}:8000`
const resolvedApiBaseUrl = (() => {
  const url = new URL(configuredApiUrl)
  const loopbackHosts = new Set(['localhost', '127.0.0.1'])
  if (loopbackHosts.has(browserHost) && loopbackHosts.has(url.hostname)) url.hostname = browserHost
  return url.toString().replace(/\/$/, '')
})()
// In Vite development, route API calls through the local dev server so a
// remote backend does not need to expose permissive localhost CORS rules.
// `server.proxy` uses the same VITE_API_BASE_URL as its upstream target.
const apiBaseUrl = import.meta.env.DEV ? '' : resolvedApiBaseUrl
const API_REQUEST_TIMEOUT_MS = 15_000
const AI_REQUEST_TIMEOUT_MS = 90_000
let accessToken: string | undefined

export function setAccessToken(token?: string) {
  accessToken = token
}

export function getAccessToken() {
  return accessToken
}

export function getApiWebSocketUrl(path: string) {
  const baseUrl = import.meta.env.DEV ? window.location.origin : resolvedApiBaseUrl
  const url = new URL(`/api/v1${path}`, baseUrl)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.toString()
}

export class ApiError extends Error {
  readonly status?: number
  readonly code?: string
  readonly validationIssues?: ApiValidationIssue[]

  constructor(message: string, status?: number, code?: string, validationIssues?: ApiValidationIssue[]) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.validationIssues = validationIssues
  }
}

export async function apiRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  headers.set('Accept', 'application/json')
  const usesPasswordResetCookie = path.startsWith('/auth/password-reset/')
  const bearerToken = usesPasswordResetCookie ? undefined : accessToken
  if (bearerToken) headers.set('Authorization', `Bearer ${bearerToken}`)

  let response: Response
  const timeoutSignal = AbortSignal.timeout(path.startsWith('/ai/') ? AI_REQUEST_TIMEOUT_MS : API_REQUEST_TIMEOUT_MS)
  const signal = init.signal ? AbortSignal.any([init.signal, timeoutSignal]) : timeoutSignal
  try {
    response = await fetch(`${apiBaseUrl}/api/v1${path}`, {
      ...init,
      headers,
      signal,
      credentials: usesPasswordResetCookie ? 'include' : init.credentials,
    })
  } catch (cause) {
    if (typeof cause === 'object' && cause !== null && 'name' in cause && cause.name === 'TimeoutError') {
      throw new ApiError('The request timed out. Please try again.')
    }
      throw new ApiError('We couldn’t connect. Check your internet connection and try again.')
  }

  if (!response.ok) {
    const body = (await response.json().catch(() => ({}))) as ApiErrorBody
    if (response.status === 401 && bearerToken) window.dispatchEvent(new Event('splitmate:unauthorized'))
    const safeAuthServiceError = response.status === 503 && path.startsWith('/auth/') && typeof body.detail === 'string'
      ? body.detail
      : undefined
    const message = response.status >= 500
      ? safeAuthServiceError || 'We couldn’t complete that request. Please try again.'
      : response.status === 422 && typeof body.detail !== 'string'
        ? 'Please check the information and try again.'
        : body.error?.message || (typeof body.detail === 'string' ? body.detail : undefined) || 'We couldn’t complete that request. Please try again.'
    throw new ApiError(message, response.status, body.error?.code, Array.isArray(body.detail) ? body.detail : undefined)
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

export const api = {
  get: <T>(path: string, signal?: AbortSignal) => apiRequest<T>(path, { method: 'GET', signal }),
  post: <T>(path: string, body?: unknown) =>
    apiRequest<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) }),
  upload: <T>(path: string, body: FormData) => apiRequest<T>(path, { method: 'POST', body }),
  patch: <T>(path: string, body: unknown) =>
    apiRequest<T>(path, { method: 'PATCH', body: JSON.stringify(body) }),
}

export const endpoints = {
  dashboard: '/dashboard',
  groups: '/groups',
  invitations: '/invitations',
  notifications: '/notifications',
  activity: '/activity',
}
