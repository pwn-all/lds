// The verdict's cross-surface checks on hand-made observations.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { analyze, gpuOs, platformOs, stableId, uaOs, zoneOffsets } from '../src/app/checks.ts'
import { summarizeRealms } from '../src/app/lies.ts'

const o = (k, value) => {
  const [category, ...rest] = k.split('.')
  return { category, name: rest.join('.'), value, status: 'available', source: '', method: 'api', note: '' }
}
const WIN_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36'
const windows = (extra = []) => [
  o('platform.user_agent', WIN_UA),
  o('platform.navigator_platform', 'Win32'),
  o('platform.ua_data', { platform: 'Windows', mobile: false, brands: [{ brand: 'Google Chrome', version: '158' }, { brand: 'Chromium', version: '158' }] }),
  o('gpu.webgl.unmasked_renderer', 'ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002504) Direct3D11 vs_5_0 ps_5_0, D3D11)'),
  // a real Windows 11 finds about 100 of the page's candidates; Chrome's Intl locale is its UI language (de, not de-DE)
  o('fonts.families', ['Arial', 'Segoe UI', 'Segoe UI Emoji', ...Array.from({ length: 80 }, (_, i) => `Font ${i}`)]),
  o('browser.languages', ['de-DE', 'de']), o('browser.language', 'de-DE'), o('browser.locale', 'de'),
  o('browser.timezone', 'Europe/Berlin'),
  o('browser.timezone_engine', { offset_jan: -60, offset_jul: -120 }),
  o('browser.max_touch_points', 0),
  o('display.screen_width', 1920), o('display.screen_height', 1080), o('display.avail_width', 1920), o('display.avail_height', 1040),
  o('browser.headless_inputs', { chrome_in_window: true, plugins_length: 5, notification_permission: 'default', permissions_notifications: 'prompt' }),
  ...extra,
]
const run = (observations, more = {}) => analyze({ observations, runs: null, lies: null, server: null, stun: null, cdp: 0, ...more })
const status = (a, id) => a.signals.find((s) => s.id === id)?.status

test('a coherent Windows Chrome passes', () => {
  const a = run(windows())
  assert.equal(a.verdict, 'consistent', JSON.stringify(a.signals.filter((s) => s.status !== 'pass')))
})

test('a Mac user agent on Windows parts fails the UA checks', () => {
  const mac = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36'
  const a = run(windows().map((x) => (x.name === 'user_agent' ? o('platform.user_agent', mac) : x)))
  for (const id of ['ua_ch', 'ua_platform', 'ua_gpu', 'ua_fonts']) assert.equal(status(a, id), 'fail', id)
  assert.equal(a.verdict, 'inconsistent')
})

test('a time zone whose offsets disagree with the clock fails', () => {
  const a = run(windows().map((x) => (x.name === 'timezone' ? o('browser.timezone', 'America/New_York') : x)))
  assert.equal(status(a, 'timezone'), 'fail')
})

test('webdriver is automation; software rendering is information on Windows and Linux, not under a Mac or phone', () => {
  const swift = 'ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero)), SwiftShader driver)'
  const gpu = (r, ua) => windows([o('browser.webdriver', true)]).map((x) => (x.name === 'webgl.unmasked_renderer' ? o('gpu.webgl.unmasked_renderer', r) : x.name === 'user_agent' && ua ? o('platform.user_agent', ua) : x))
  const a = run(gpu(swift))
  assert.equal(status(a, 'automation'), 'fail')
  assert.equal(status(a, 'ua_gpu'), 'info', 'a VM or no driver')
  assert.equal(status(run(gpu('ANGLE (Microsoft, Microsoft Basic Render Driver (0x0000008C) Direct3D11 vs_5_0 ps_5_0, D3D11)')), 'ua_gpu'), 'info', 'WARP on Windows')
  const mac = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36'
  assert.equal(status(run(gpu(swift, mac)), 'ua_gpu'), 'warn', 'a Mac always has a GPU')
  assert.equal(status(run(gpu('ANGLE (Microsoft, Microsoft Basic Render Driver (0x0000008C) Direct3D11 vs_5_0 ps_5_0, D3D11)', mac)), 'ua_gpu'), 'fail', 'WARP exists on Windows only')
})

test('lies and realm differences fail the tampering and consistency checks', () => {
  const lies = summarizeRealms({
    top: { flagged: { 'Navigator.prototype.userAgent': ['source-text'] }, values: { 'navigator.userAgent': 'A' }, cssMismatch: [] },
    dedicated: { flagged: {}, values: { 'navigator.userAgent': 'B' } },
    shared: { error: 'SharedWorker is not exposed' },
  })
  assert.equal(lies.answered, 2)
  const a = run(windows(), { lies })
  assert.equal(status(a, 'lies'), 'fail')
  assert.equal(status(a, 'realm_values'), 'fail')
})

test('headers that differ from JavaScript fail; a WebRTC address that differs warns', () => {
  const server = { ip: '203.0.113.5', http_version: 'HTTP/1.1', headers: [['User-Agent', 'curl/8'], ['Accept-Language', 'de-DE,de;q=0.9']], p0f: null, p0f_note: '' }
  const stun = { server: 'stun:x:3478', public: ['198.51.100.7'], types: ['host', 'srflx'], error: '' }
  const a = run(windows(), { server, stun })
  assert.equal(status(a, 'headers'), 'fail')
  assert.equal(status(a, 'webrtc'), 'warn')
})

test('OS readers', () => {
  assert.equal(uaOs('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15', 5), 'ios')
  assert.equal(platformOs('Linux armv81'), 'android')
  assert.equal(gpuOs('ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)'), 'apple')
  assert.equal(gpuOs('ANGLE (Qualcomm, Adreno (TM) 740, OpenGL ES 3.2)'), 'android')
  assert.deepEqual(zoneOffsets('Europe/Berlin', 2026), [-60, -120])
  assert.deepEqual(zoneOffsets('Asia/Kolkata', 2026), [-330, -330])
})

test('the stable ID leaves out components that changed between runs and does not depend on key order', () => {
  const obs = [o('render.canvas_text', { a: 1, b: 2 }), o('cpu.logical_processors', 8)]
  const a = stableId(obs, null)
  const b = stableId([o('render.canvas_text', { b: 2, a: 1 }), o('cpu.logical_processors', 8)], null)
  assert.equal(a.id, b.id)
  const c = stableId(obs, { noise: ['render.canvas_text'] })
  assert.deepEqual(c.excluded, ['render.canvas_text'])
  assert.notEqual(c.id, a.id)
})

test('export noise: a changed PNG round trip and a moved constant warn', () => {
  const a = run(windows(), { exportNoise: { canvas: { changed: 37, max: 1 }, audio: 3e-7 } })
  assert.equal(status(a, 'canvas_export'), 'warn')
  assert.equal(status(a, 'audio_export'), 'warn')
  const b = run(windows(), { exportNoise: { canvas: { changed: 0, max: 0 }, audio: 0 } })
  assert.equal(b.verdict, 'consistent')
})

test('device emulation on a desktop: an x86 Android platform warns, a desktop GPU under an Android UA fails', () => {
  const ANDROID = 'Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36'
  const a = run([o('platform.user_agent', ANDROID), o('platform.navigator_platform', 'Linux x86_64'),
    o('gpu.webgl.unmasked_renderer', 'ANGLE (Intel, Mesa Intel(R) UHD Graphics 620 (KBL GT2), OpenGL 4.6)'), o('browser.max_touch_points', 5)])
  assert.equal(status(a, 'ua_platform'), 'warn')
  assert.equal(status(a, 'ua_gpu'), 'fail')
})

test('Firefox compares its short appVersion with the user agent platform', () => {
  const check = (platform, app_version) => {
    const ua = `Mozilla/5.0 (${platform}; rv:162.0) Gecko/20100101 Firefox/162.0`
    return status(run([o('platform.user_agent', ua), o('browser.navigator_extras', { app_version })]), 'ua_strings')
  }
  for (const [platform, name] of [
    ['X11; Linux x86_64', 'X11'], ['X11; Ubuntu; Linux x86_64', 'X11; Ubuntu'],
    ['Windows NT 10.0; Win64; x64', 'Windows'], ['Macintosh; Intel Mac OS X 10.15', 'Macintosh'],
    ['Android 15; Mobile', 'Android 15'],
  ]) assert.equal(check(platform, `5.0 (${name})`), 'pass', platform)
  assert.equal(check('X11; Ubuntu; Linux x86_64', '5.0 (X11)'), 'pass')  // Ubuntu's token in the user agent only
  assert.equal(check('X11; Linux x86_64', '5.0 (Windows)'), 'fail')
  assert.equal(check('Android 15; Mobile', '5.0 (Android 14)'), 'fail')
  assert.equal(status(run(windows([o('browser.navigator_extras', { app_version: '5.0 (Windows)' })])), 'ua_strings'), 'fail')
})

test('unspecified Do Not Track agrees only with an absent header', () => {
  const check = (do_not_track, header) => status(run([o('browser.navigator_extras', { do_not_track })], {
    server: { headers: header ? [['DNT', header]] : [] },
  }), 'headers')
  assert.equal(check('unspecified'), 'pass')
  assert.equal(check('unspecified', '1'), 'fail')
  assert.equal(check('1'), 'fail')
  assert.equal(check('1', '1'), 'pass')
  assert.equal(check('0', '1'), 'fail')
})
