// REST client. All URLs are relative to the page so the UI also works behind a sub-path proxy.
import { plain, plainTexts } from '../components/plain'

const API_BASE = new URL('api/v1/', document.baseURI)

export function apiUrl(path: string): URL {
  return new URL(path, API_BASE)
}

export function wsUrl(path: string): string {
  const u = apiUrl(path)
  u.protocol = u.protocol === 'https:' ? 'wss:' : 'ws:'
  return u.toString()
}

export interface ValidationDetail {
  loc: (string | number)[]
  msg: string
  type: string
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly hint?: string,
    readonly details?: unknown,
    readonly correlationId?: string,
  ) {
    super(message)
  }

  /** 422 request-validation errors keyed by dotted field path ("environment.viewport.width"). */
  get fieldErrors(): Record<string, string> {
    const out: Record<string, string> = {}
    if (!Array.isArray(this.details)) return out
    for (const d of this.details as ValidationDetail[]) {
      const loc = d.loc?.[0] === 'body' ? d.loc.slice(1) : (d.loc ?? [])
      out[loc.join('.')] = d.msg
    }
    return out
  }
}

const session = {
  csrf: null as string | null,
  onUnauthorized: (): void => undefined,
}

export function setCsrfToken(token: string | null): void {
  session.csrf = token
}

export function onUnauthorized(fn: () => void): void {
  session.onUnauthorized = fn
}

// A 401 from these means "wrong password", not "session expired".
const CREDENTIAL_CHECKS = new Set(['auth/login', 'auth/setup', 'auth/password'])

type Query = Record<string, string | number | boolean | null | undefined>

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  body?: unknown
  query?: Query
}

async function send(path: string, opts: RequestOptions): Promise<Response> {
  const method = opts.method ?? 'GET'
  const url = apiUrl(path)
  for (const [k, v] of Object.entries(opts.query ?? {})) {
    if (v !== null && v !== undefined && v !== '') url.searchParams.set(k, String(v))
  }
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (method !== 'GET' && session.csrf) headers['X-CSRF-Token'] = session.csrf
  let body: BodyInit | undefined
  if (opts.body instanceof FormData) body = opts.body
  else if (opts.body !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(opts.body)
  }
  let res: Response
  try {
    res = await fetch(url, { method, headers, body, credentials: 'same-origin' })
  } catch {
    throw new ApiError(0, 'network', 'The LDS server is not reachable', 'Check that `lds serve` is running.')
  }
  if (!res.ok) {
    const e = ((await res.json().catch(() => null)) ?? {}) as {
      code?: string
      message?: string
      hint?: string
      details?: unknown
      correlation_id?: string
    }
    if (res.status === 401 && !CREDENTIAL_CHECKS.has(path)) session.onUnauthorized()
    throw new ApiError(res.status, e.code ?? 'http_' + res.status, plain(e.message ?? res.statusText), e.hint && plain(e.hint), e.details, e.correlation_id)
  }
  return res
}

export async function api<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const res = await send(path, opts)
  return (res.status === 204 ? null : plainTexts(await res.json())) as T
}

/** Binary responses (recordings) that need a POST with the CSRF header, so a plain link cannot fetch them. */
export async function apiBlob(path: string, opts: RequestOptions = {}): Promise<Blob> {
  return (await send(path, opts)).blob()
}

/** Form upload: `file` plus string fields (multipart/form-data). */
export function formData(file: File, fields: Record<string, string | boolean | null | undefined> = {}): FormData {
  const form = new FormData()
  form.append('file', file)
  for (const [k, v] of Object.entries(fields)) if (v !== null && v !== undefined && v !== '') form.append(k, String(v))
  return form
}
