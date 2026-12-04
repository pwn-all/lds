// lds-client against a stub HTTP server: headers, paths, bodies, errors, cdpUrl (node --test test/, after tsc).
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { after, before, beforeEach, test } from 'node:test'
import { Client, LdsError } from '../dist/index.js'

const seen = []
let server
let url

const SCHEMA = { type: 'object', properties: { profile_id: { type: 'string' } }, required: ['profile_id'] }
const MCP = {
  'tools/list': { jsonrpc: '2.0', id: 1, result: { tools: [{ name: 'click', description: 'Click.', inputSchema: SCHEMA }] } },
  'tools/call': { jsonrpc: '2.0', id: 1, result: { content: [{ type: 'text', text: '{}' }], isError: false } },
  nope: { jsonrpc: '2.0', id: 1, error: { code: -32602, message: "unknown tool 'nope'" } },
}

function answer(req, res, body) {
  const path = req.url
  const reply = (status, out, headers = {}) => {
    res.writeHead(status, { 'Content-Type': 'application/json', ...headers })
    res.end(typeof out === 'string' ? out : JSON.stringify(out))
  }
  seen.push({ method: req.method, path, auth: req.headers.authorization, type: req.headers['content-type'], body })
  if (path.endsWith('/agent/click')) return reply(409, { code: 'obscured', message: 'div#x covers button', hint: 'close it', correlation_id: 'c-1' })
  if (path.endsWith('/agent/screenshot')) return reply(200, { mime: 'image/jpeg', data: Buffer.from([0xff, 0xd8, 1]).toString('base64') })
  if (path.endsWith('/agent/handoff')) {
    const n = seen.filter((s) => s.path.endsWith('/agent/handoff')).length
    return reply(200, n < 3 ? { status: 'waiting', left_s: 5 } : { status: 'done', by: 'me' })
  }
  if (path.startsWith('/api/v1/jobs/')) {
    const n = seen.filter((s) => s.path.startsWith('/api/v1/jobs/')).length
    return reply(200, { id: 'j1', status: n >= 2 ? 'succeeded' : 'running' })
  }
  if (path === '/api/v1/profiles') return reply(200, { items: [{ id: 'p1' }], total: 1 })
  if (path === '/api/v1/mcp') return reply(200, MCP[body.params.name === 'nope' ? 'nope' : body.method])
  if (path.endsWith('/broken')) return reply(502, '<html>bad gateway</html>', { 'Content-Type': 'text/html', 'X-Correlation-ID': 'c-2' })
  return reply(200, { ok: true })
}

before(async () => {
  server = createServer((req, res) => {
    let raw = ''
    req.on('data', (c) => (raw += c))
    req.on('end', () => answer(req, res, raw ? JSON.parse(raw) : null))
  })
  await new Promise((r) => server.listen(0, '127.0.0.1', r))
  url = `http://127.0.0.1:${server.address().port}`
})
after(() => server.close())
beforeEach(() => (seen.length = 0))

test('token from the environment or a file', () => {
  const env = { ...process.env }
  try {
    process.env.LDS_URL = url + '/'
    process.env.LDS_TOKEN = 'env'
    let c = new Client()
    assert.deepEqual([c.url, c.token], [url, 'env'])
    delete process.env.LDS_TOKEN
    delete process.env.LDS_URL
    const file = join(mkdtempSync(join(tmpdir(), 'lds-sdk-')), 'token')
    writeFileSync(file, 'from-file\n')
    assert.equal(new Client({ tokenFile: file }).token, 'from-file')
    process.env.LDS_TOKEN_FILE = file
    c = new Client()
    assert.deepEqual([c.url, c.token], ['http://127.0.0.1:8765', 'from-file'])
    delete process.env.LDS_TOKEN_FILE
    assert.throws(() => new Client(), (e) => e instanceof LdsError && e.code === 'no_token')
    assert.throws(() => new Client({ url: 'ftp://x', token: 't' }), (e) => e.code === 'bad_url')
  } finally {
    process.env = env
  }
})

test('headers, paths and bodies', async () => {
  const lds = new Client({ url, token: 'lds_tok/en+' })
  assert.deepEqual(await lds.profiles(), [{ id: 'p1' }])
  await lds.start('p 1/x')
  await lds.navigate('p1', 'https://example.com/')
  await lds.type('p1', 'hi', { css: '#q' }, { input: 'instant' })
  await lds.wait('p1')
  assert.deepEqual(seen.map((s) => [s.method, s.path, s.body]), [
    ['GET', '/api/v1/profiles', null],
    ['POST', '/api/v1/profiles/p%201%2Fx/start?wait=true', null],
    ['POST', '/api/v1/profiles/p1/agent/navigate', { url: 'https://example.com/' }],
    ['POST', '/api/v1/profiles/p1/agent/type', { text: 'hi', target: { css: '#q' }, input: 'instant' }],
    ['POST', '/api/v1/profiles/p1/agent/wait', { timeout_ms: 10000 }],
  ])
  assert.ok(seen.every((s) => s.auth === 'Bearer lds_tok/en+'))
  assert.equal(seen[2].type, 'application/json')
})

test('an error answer is an LdsError', async () => {
  const lds = new Client({ url, token: 't' })
  await assert.rejects(lds.click('p1', { css: 'button' }), (e) =>
    e instanceof LdsError && e.code === 'obscured' && e.status === 409 && e.hint === 'close it' && e.correlationId === 'c-1')
  await assert.rejects(lds.request('GET', 'broken'), (e) => e.code === 'http_error' && e.status === 502 && e.correlationId === 'c-2')
  await assert.rejects(new Client({ url: 'http://127.0.0.1:1', token: 't' }).profiles(), (e) => e.code === 'unreachable' && e.status === 0)
})

test('screenshot, handoff and jobs', async () => {
  const lds = new Client({ url, token: 't' })
  assert.deepEqual([...(await lds.screenshot('p1'))], [0xff, 0xd8, 1])
  assert.equal((await lds.handoff('p1', 'log in please')).status, 'done')
  assert.equal(seen.filter((s) => s.path.endsWith('/handoff')).length, 3)
  await lds.runFlow('f 1', 'p1', { q: 'x' })
  assert.equal(seen.at(-1).path, '/api/v1/automation/flows/f%201/run')
  assert.deepEqual(seen.at(-1).body, { profile_id: 'p1', vars: { q: 'x' } })
  assert.equal((await lds.waitJob('j1', 5000, 10)).status, 'succeeded')
})

test('cdpUrl escapes the token', () => {
  assert.equal(new Client({ url, token: 'lds_tok/en+' }).cdpUrl('p1'), `ws${url.slice(4)}/api/v1/profiles/p1/cdp?token=lds_tok%2Fen%2B`)
  assert.ok(new Client({ url: 'https://lds.example', token: 't' }).cdpUrl('p').startsWith('wss://lds.example/api/v1/'))
})

test('openaiTools and callTool go through MCP', async () => {
  const lds = new Client({ url, token: 't' })
  assert.deepEqual(await lds.openaiTools(), [
    { type: 'function', function: { name: 'click', description: 'Click.', parameters: SCHEMA } },
  ])
  assert.equal((await lds.callTool('click', { profile_id: 'p1', target: { ref: 3 } })).isError, false)
  assert.deepEqual(seen.at(-1).body, {
    jsonrpc: '2.0',
    id: 1,
    method: 'tools/call',
    params: { name: 'click', arguments: { profile_id: 'p1', target: { ref: 3 } } },
  })
  await assert.rejects(lds.callTool('nope'), (e) => e instanceof LdsError && e.code === 'mcp_error' && e.message.includes('-32602'))
})
