// lds-client: the Local Device Studio API from Node >= 20, no dependencies.
//
//   import { Client } from 'lds-client'
//   const lds = new Client() // LDS_URL (default http://127.0.0.1:8765), LDS_TOKEN or LDS_TOKEN_FILE
//   const [p] = await lds.profiles()
//   await lds.start(p.id)
//   await lds.navigate(p.id, 'http://127.0.0.1:8000/')
//   console.log((await lds.snapshot(p.id)).text)
//
// The same surface as the Python (sdk/python) and Rust (sdk/rust) clients. The agent's tools need a profile with
// Automation enabled in LDS. click, type, press and scroll act as a person on the profile's device by default (input
// 'natural', the result's duration_ms says how long it took); { input: 'instant' } in opts sends the events at once:
// lds.type(p.id, 'hello', undefined, { input: 'instant' }).
import { readFileSync } from 'node:fs'

export const DEFAULT_URL = 'http://127.0.0.1:8765'
const JOB_DONE = new Set(['succeeded', 'failed', 'cancelled', 'interrupted'])

/** Exactly one of css, text, role (+ name), ref, xy; exact: the whole text or name. */
export interface Target {
  css?: string
  text?: string
  role?: string
  name?: string
  ref?: number
  xy?: [number, number]
  exact?: boolean
}
export type Json = Record<string, any> // eslint-disable-line @typescript-eslint/no-explicit-any

/** An error answer of LDS ({code, message, hint, correlation_id} with the HTTP status), or no answer (status 0). */
export class LdsError extends Error {
  constructor(
    readonly code: string,
    message: string,
    readonly hint: string | null = null,
    readonly status = 0,
    readonly correlationId: string | null = null,
  ) {
    super(`${status} ${code}: ${message}${hint ? ` (hint: ${hint})` : ''}`)
    this.name = 'LdsError'
  }
}

export interface ClientOptions {
  url?: string
  token?: string
  tokenFile?: string
  timeoutMs?: number // past the server's longest wait (120 s)
}

const q = encodeURIComponent

export class Client {
  readonly url: string
  readonly token: string
  readonly timeoutMs: number

  constructor(opts: ClientOptions = {}) {
    this.url = (opts.url ?? process.env.LDS_URL ?? DEFAULT_URL).replace(/\/+$/, '')
    if (!/^https?:\/\//.test(this.url)) throw new LdsError('bad_url', `${this.url}: LDS's URL starts with http:// or https://`)
    const file = opts.tokenFile ?? process.env.LDS_TOKEN_FILE
    const token = opts.token ?? process.env.LDS_TOKEN ?? (file ? readFileSync(file, 'utf8').trim() : '')
    if (!token) throw new LdsError('no_token', 'set LDS_TOKEN or LDS_TOKEN_FILE, or pass token or tokenFile')
    this.token = token
    this.timeoutMs = opts.timeoutMs ?? 150_000
  }

  /** One call of the REST API (/api/v1/<path>): the answer's JSON, or LdsError. */
  async request<T = Json>(method: string, path: string, body?: unknown, query: Json = {}): Promise<T> {
    const url = new URL(`${this.url}/api/v1/${path.replace(/^\/+/, '')}`)
    for (const [k, v] of Object.entries(query)) if (v !== undefined && v !== null) url.searchParams.set(k, String(v))
    const headers: Record<string, string> = { Authorization: `Bearer ${this.token}`, Accept: 'application/json' }
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    let resp: Response
    try {
      resp = await fetch(url, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: AbortSignal.timeout(this.timeoutMs),
      })
    } catch (e) {
      throw new LdsError('unreachable', `cannot reach LDS at ${this.url}: ${(e as Error).message}`)
    }
    const raw = await resp.text()
    if (!resp.ok) {
      let err: Json
      try {
        err = JSON.parse(raw) as Json
      } catch {
        err = { message: raw.slice(0, 500) }
      }
      const cid = err.correlation_id ?? resp.headers.get('X-Correlation-ID')
      throw new LdsError(err.code ?? 'http_error', err.message ?? '', err.hint ?? null, resp.status, cid)
    }
    return (raw ? JSON.parse(raw) : null) as T
  }

  // ---- profiles ----
  async profiles(): Promise<Json[]> {
    return (await this.request<{ items: Json[] }>('GET', 'profiles')).items
  }
  profile(id: string): Promise<Json> {
    return this.request('GET', `profiles/${q(id)}`)
  }
  start(id: string, wait = true): Promise<Json> {
    return this.request('POST', `profiles/${q(id)}/start`, undefined, { wait })
  }
  stop(id: string): Promise<Json> {
    return this.request('POST', `profiles/${q(id)}/stop`)
  }
  runtime(id: string): Promise<Json> {
    return this.request('GET', `profiles/${q(id)}/runtime`)
  }

  // ---- the agent's tools ----
  /** Any tool (POST /profiles/{id}/agent/{name}); undefined arguments are not sent. */
  tool(id: string, name: string, args: Json = {}): Promise<Json> {
    const body = Object.fromEntries(Object.entries(args).filter(([, v]) => v !== undefined))
    return this.request('POST', `profiles/${q(id)}/agent/${q(name)}`, body)
  }
  async tabs(id: string): Promise<Json[]> {
    return (await this.tool(id, 'tabs')).tabs as Json[]
  }
  open(id: string, url = 'about:blank'): Promise<Json> {
    return this.tool(id, 'open', { url })
  }
  navigate(id: string, url: string, targetId?: string): Promise<Json> {
    return this.tool(id, 'navigate', { url, target_id: targetId })
  }
  snapshot(id: string, targetId?: string): Promise<Json> {
    return this.tool(id, 'snapshot', { target_id: targetId })
  }
  pageConnection(id: string, targetId?: string): Promise<Json> {
    return this.tool(id, 'page_connection', { target_id: targetId })
  }
  /** The viewport as JPEG bytes. */
  async screenshot(id: string, targetId?: string): Promise<Uint8Array> {
    const b64 = (await this.tool(id, 'screenshot', { target_id: targetId })).data as string
    return Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))
  }
  click(id: string, target: Target, opts: Json = {}): Promise<Json> {
    return this.tool(id, 'click', { target, ...opts })
  }
  type(id: string, text: string, target?: Target, opts: Json = {}): Promise<Json> {
    return this.tool(id, 'type', { text, target, ...opts })
  }
  press(id: string, key: string, opts: Json = {}): Promise<Json> {
    return this.tool(id, 'press', { key, ...opts })
  }
  scroll(id: string, dx = 0, dy = 0, target?: Target, opts: Json = {}): Promise<Json> {
    return this.tool(id, 'scroll', { dx, dy, target, ...opts })
  }
  wait(id: string, target?: Target, timeoutMs = 10_000, opts: Json = {}): Promise<Json> {
    return this.tool(id, 'wait', { target, timeout_ms: timeoutMs, ...opts })
  }
  extract(id: string, target?: Target, opts: Json = {}): Promise<Json> {
    return this.tool(id, 'extract', { target, ...opts })
  }
  locate(id: string, target: Target, opts: Json = {}): Promise<Json> {
    return this.tool(id, 'locate', { target, ...opts })
  }
  /** Ask a person to act in the live view; their answer (done or cancelled), calling again while the server waits. */
  async handoff(id: string, message: string, timeoutS = 300): Promise<Json> {
    for (;;) {
      const res = await this.tool(id, 'handoff', { message, timeout_s: timeoutS })
      if (res.status !== 'waiting') return res
    }
  }

  // ---- flows and jobs ----
  runFlow(flowId: string, profileId: string, vars?: Json, rows?: Json[]): Promise<Json> {
    const body = Object.fromEntries(Object.entries({ profile_id: profileId, vars, rows }).filter(([, v]) => v !== undefined))
    return this.request('POST', `automation/flows/${q(flowId)}/run`, body)
  }
  async waitJob(jobId: string, timeoutMs = 600_000, pollMs = 1000): Promise<Json> {
    const deadline = Date.now() + timeoutMs
    for (;;) {
      const job = await this.request('GET', `jobs/${q(jobId)}`)
      if (JOB_DONE.has(job.status as string)) return job
      if (Date.now() > deadline) throw new LdsError('timeout', `job ${jobId} is still ${String(job.status)}`)
      await new Promise((r) => setTimeout(r, pollMs))
    }
  }

  // ---- MCP, and function calling of OpenAI-compatible chat APIs ----
  /** One MCP request to POST /api/v1/mcp (initialize, tools/list, tools/call): its result; an RPC error (an unknown
   * tool, bad arguments) is LdsError mcp_error. */
  async mcp(method: string, params: Json = {}): Promise<Json> {
    const out = await this.request('POST', 'mcp', { jsonrpc: '2.0', id: 1, method, params })
    if (out.error) throw new LdsError('mcp_error', `${out.error.code}: ${out.error.message}`)
    return out.result
  }
  /** Every agent tool (MCP's tools/list; profile_id is one of the arguments) as OpenAI's function-calling format has
   * it, for chat APIs that take it: DeepSeek, Qwen on Alibaba Model Studio, vLLM, Ollama. The schemas stay as MCP
   * gives them (JSON Schema with $defs and anyOf): for the APIs' default, non-strict mode. */
  async openaiTools(): Promise<Json[]> {
    const { tools } = await this.mcp('tools/list')
    return tools.map((t: Json) => ({
      type: 'function',
      function: { name: t.name, description: t.description, parameters: t.inputSchema },
    }))
  }
  /** Run a tool as MCP's tools/call does: { content: [text and image blocks], isError }. A tool that fails (no such
   * element, a stopped profile) is a result with isError for the model to read, not LdsError. */
  callTool(name: string, args: Json = {}): Promise<Json> {
    return this.mcp('tools/call', { name, arguments: args })
  }

  // ---- CDP ----
  /** The CDP relay of a profile with Automation on and a full API token: Puppeteer connect({browserWSEndpoint}), Playwright
   *  connectOverCDP, chromiumoxide Browser::connect. */
  cdpUrl(id: string): string {
    return `${this.url.replace(/^http/, 'ws')}/api/v1/profiles/${q(id)}/cdp?token=${q(this.token)}`
  }
}
