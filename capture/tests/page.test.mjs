// Render the page with each server mode before any capture or permission request starts.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createRenderer, createSSRApp, ssrContextKey } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createServer } from 'vite'

test('the storage notice and mode help agree, including with browser storage denied', async (t) => {
  const vite = await createServer({ server: { middlewareMode: true, hmr: false, watch: null }, optimizeDeps: { noDiscovery: true } })
  t.after(() => vite.close())
  globalThis.addEventListener = () => {}
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { userAgent: 'Browser', maxTouchPoints: 0 } })
  Object.assign(globalThis, { window: globalThis, location: { hash: '' } })
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem: () => null, removeItem() {} } })
  const { default: App } = await vite.ssrLoadModule('/src/app/App.vue')
  const page = (autosave) => {
    globalThis.document = {
      documentElement: { dataset: {} },
      querySelector: () => autosave === undefined ? null : { content: JSON.stringify({ autosave, submit: true }) },
    }
    return renderToString(createSSRApp(App))
  }
  const auto = await page(true)
  assert.match(auto, /All data collected on this page is stored/)
  assert.match(auto, /automatically saves each capture/)
  assert.doesNotMatch(auto, /unless you send it with a token/)
  const manual = await page(false)
  assert.doesNotMatch(manual, /All data collected on this page is stored/)
  assert.match(manual, /unless you send it with a token/)
  assert.match(await page(), /public STUN/)
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, get() { throw new DOMException('denied', 'SecurityError') } })
  assert.match(await page(true), /All data collected on this page is stored/)
  await t.test('the default device name uses the most specific browser token', async () => {
    for (const [ua, expected] of [
      ['(X11; Linux x86_64) Gecko/20100101 Firefox/162.0', 'Linux; Firefox'],
      ['(iPhone) FxiOS/140 Mobile Safari/605', 'iOS; Firefox'],
      ['(Android) SamsungBrowser/28 Chrome/130 Safari/537', 'Android; Samsung Internet'],
      ['(Windows) Chrome/150 Safari/537 Edg/150', 'Windows; Edge'],
      ['(Android) Chrome/150 Safari/537 EdgA/150', 'Android; Edge'],
      ['(iPhone) EdgiOS/150 Safari/605', 'iOS; Edge'],
      ['(Windows) Chrome/150 Safari/537 OPR/125', 'Windows; Opera'],
      ['(iPhone) OPiOS/4 Safari/605', 'iOS; Opera'],
      ['(Linux) Chrome/150 Safari/537 Vivaldi/8', 'Linux; Vivaldi'],
      ['(Windows) Chrome/150 Safari/537 YaBrowser/26', 'Windows; Yandex Browser'],
      ['(iPhone) CriOS/150 Safari/605', 'iOS; Chrome'],
      ['(Linux) Chromium/150 Chrome/150 Safari/537', 'Linux; Chromium'],
      ['(Linux) Chrome/150 Safari/537', 'Linux; Chrome'],
      ['(Macintosh) Version/27 Safari/605', 'macOS; Safari'],
      ['(Linux)', 'Linux; Browser'],
    ]) {
      navigator.userAgent = 'Mozilla/5.0 ' + ua
      assert.ok((await page(true)).includes(`value="${expected}"`), expected)
    }
  })
})

test('the first gesture, Capture button and timer share one capture and autosave', async (t) => {
  const vite = await createServer({
    server: { middlewareMode: true, hmr: false, watch: null }, optimizeDeps: { noDiscovery: true },
    plugins: [{ name: 'mock-capture', load(id) {
      if (id.endsWith('/app/session.ts')) return 'export const RUNS = 3, capture = globalThis.capture'
    } }],
  })
  t.after(() => vite.close())
  const captures = [], posts = []
  globalThis.capture = async (_, opts) => {
    captures.push(opts)
    return { docs: [{ observations: [] }], runs: { rows: [] } }
  }
  globalThis.fetch = async (url) => {
    posts.push(url)
    return { status: 201, json: async () => ({}) }
  }
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { userAgent: 'Browser', maxTouchPoints: 0 } })
  Object.assign(globalThis, { window: globalThis, location: { hash: '' }, addEventListener() {},
    document: { documentElement: { dataset: {} }, querySelector: () => ({ content: '{"autosave":true}' }) } })
  const { default: App } = await vite.ssrLoadModule('/src/app/App.vue')
  const renderer = createRenderer({ createComment: () => ({}), insert() {} })
  for (const first of ['button', 'banner', 'keyboard', 'timer']) {
    captures.length = posts.length = 0
    const fonts = t.mock.fn(async () => [])
    globalThis.queryLocalFonts = fonts
    const events = new EventTarget()
    globalThis.addEventListener = events.addEventListener.bind(events)
    globalThis.removeEventListener = events.removeEventListener.bind(events)
    const app = renderer.createApp({ ...App, render: () => null })
    app.provide(ssrContextKey, {})
    let timer
    const clock = t.mock.method(globalThis, 'setTimeout', (fn) => { timer = fn })
    const { start } = app.mount({}).$.setupState
    clock.mock.restore()
    if (first === 'timer') timer()
    else events.dispatchEvent(new Event(first === 'keyboard' ? 'keydown' : 'click'))
    if (first === 'keyboard') events.dispatchEvent(new Event('click'))
    if (first === 'button') void start() // the same click reaches the button
    void start() // another click before Vue disables the button
    timer()
    await new Promise(setImmediate)
    assert.equal(captures.length, 1, first)
    assert.equal(fonts.mock.callCount(), 1, first)
    assert.deepEqual(posts, ['./api/autosave'], first)
  }
})
