// Test vectors for docs/SIGNALS.md: per signal, a coherent device (values as real devices gave them) passes, and one
// changed value gives the catalogued status. The bases are the shapes the collectors return, trimmed to what the
// checks read; no capture's identifiers are in them.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { analyze, judge } from '../src/app/checks.ts'
import { summarizeRealms } from '../src/app/lies.ts'
import { FONT_CANDIDATES } from '../src/core/fontCandidates.ts'

const o = (k, value, status = 'available') => {
  const [category, ...rest] = k.split('.')
  return { category, name: rest.join('.'), value, status, source: '', method: 'api', note: '' }
}
const CLEAN_PROBES = {
  webgl: { early: null, over_limit_error: 0x501, listed_null: [], same_object: true, rate: 8, caveat: true },
  readback: { flat_changed: 0, png_vs_read: 0, draw_vs_read: 0 },
  canvas: { subrect_changed: 0, shift_changed: 0, offscreen_changed: 0, cleared_nonzero: 0 },
  geometry: { rect_apis_differ: [], rect: [10.5, 20.25, 100.75, 50.5], empty_metrics: [], canvas_vs_dom: 0.01 },
  audio_replay: 0,
  cost: { ratio: 1.4, prepare_stack_trace: false, stack_trace_limit: 10 },
  webp: true,
}
const V8 = { errors: { null_property: "TypeError: Cannot read properties of null (reading 'bar')" } }
const JSC = { errors: { null_property: "TypeError: null is not an object (evaluating 'JSON.parse(`null`).bar')" } }
const CHROME_APIS = { service_workers: true, device_memory: true, battery: true, user_agent_data: true, gesture_event: false, apple_pay: false, web_page_namespace: false, webrtc: true, media_source: true }
const SAFARI_APIS = { service_workers: true, device_memory: false, battery: false, user_agent_data: false, gesture_event: true, apple_pay: true, web_page_namespace: true, webrtc: true, media_source: true, managed_media_source: true }
const KEYS = ['Float16Array', 'Iterator', 'ViewTransition', 'CloseWatcher', 'ToggleEvent']
const PLUGINS = Array.from({ length: 5 }, (_, i) => ({ name: `PDF ${i}` }))
const HEADLESS = { chrome_in_window: true, plugins_length: 5, mime_types_length: 2, notification_permission: 'default', permissions_notifications: 'prompt',
  active_text: 'rgb(255, 0, 0)', screen_is_available_area: false, inner_is_screen: false, share: true, content_index: true, contacts_manager: true, downlink_max: null }
const brands = (v) => [{ brand: 'Chromium', version: v }, { brand: 'Not.A/Brand', version: '24' }, { brand: 'Google Chrome', version: v }]
const full = (v) => [{ brand: 'Chromium', version: v }, { brand: 'Not.A/Brand', version: '24.0.0.0' }, { brand: 'Google Chrome', version: v }]

const WIN_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36'
const windows = () => [
  o('platform.user_agent', WIN_UA), o('platform.navigator_platform', 'Win32'), o('platform.vendor', 'Google Inc.'),
  o('platform.ua_data', { platform: 'Windows', mobile: false, brands: brands('158'), high_entropy: { architecture: 'x86', bitness: '64', platformVersion: '19.0.0', uaFullVersion: '158.0.8127.108', fullVersionList: full('158.0.8127.108') } }),
  o('browser.product_sub', '20030107'),
  o('browser.navigator_extras', { app_version: WIN_UA.slice(8), pdf_viewer_enabled: true, plugins: PLUGINS, mime_types: [{}, {}] }),
  o('cpu.js_engine', V8), o('capabilities.apis', CHROME_APIS), o('capabilities.global_keys', { window: KEYS }),
  o('capabilities.permissions', { geolocation: 'prompt', notifications: 'prompt', camera: 'prompt', microphone: 'prompt', 'idle-detection': 'prompt' }),
  o('cpu.nan_sign', 255), o('cpu.device_memory_gb', 8), o('cpu.logical_processors', 8), o('browser.pointer', 'fine'), o('browser.max_touch_points', 0),
  o('fonts.system_keywords', { caption: { family: 'Arial' }, menu: { family: 'Segoe UI' }, 'status-bar': { family: 'Segoe UI' } }),
  o('fonts.families', ['Arial', 'Segoe UI', 'Segoe UI Emoji', 'Segoe UI Variable Display', 'Segoe Fluent Icons', 'Sitka Small', ...Array.from({ length: 100 }, (_, i) => `W${i}`)]),
  o('fonts.preferences', { system: 147.859375, serif: 149.3125, mono: 121.515625, sans: 144.015625 }),
  o('capabilities.system_colors', { light: { highlight: '0078d4ff', linktext: '0066ccff' } }),
  o('gpu.webgl.available', true),
  o('gpu.webgl.unmasked_renderer', 'ANGLE (Intel, Intel(R) UHD Graphics (0x00009A60) Direct3D11 vs_5_0 ps_5_0, D3D11)'),
  o('gpu.webgl.translated_shader', { language: 'hlsl' }),
  o('gpu.webgl.limits', { MAX_TEXTURE_SIZE: 16384, MAX_CUBE_MAP_TEXTURE_SIZE: 16384, MAX_RENDERBUFFER_SIZE: 16384 }),
  o('gpu.webgl2.limits', { MAX_SAMPLES: 16 }), o('gpu.webgl2.samples', { RGBA8: [16, 8, 4, 2, 1] }),
  o('gpu.webgl.precision', { 'FRAGMENT_SHADER.MEDIUM_FLOAT': [127, 127, 23] }),
  o('gpu.webgl.extensions', ['EXT_color_buffer_half_float', 'WEBGL_debug_renderer_info']),
  o('gpu.webgpu.adapter', { vendor: 'intel', architecture: 'gen-12lp' }),
  o('capabilities.video_codecs', { 'video/mp4; codecs="avc1.42E01E"': true }),
  o('capabilities.media_decoding', { 'video/mp4; codecs="av01.0.05M.08"': { supported: true, smooth: true, power_efficient: true } }),
  o('capabilities.eme', { 'com.widevine.alpha': ['SW_SECURE_CRYPTO'], 'com.apple.fps': null, 'org.w3.clearkey': [''] }),
  o('capabilities.media_devices', [{ kind: 'videoinput' }, { kind: 'audiooutput' }]),
  o('capabilities.speech_voices', [{ name: 'Microsoft David', lang: 'en-US', local: true, default: true }]),
  o('browser.languages', ['en-US', 'en']), o('browser.language', 'en-US'), o('browser.locale', 'en-US'),
  o('browser.worker_scopes', { dedicated: { languages: ['en-US', 'en'], locale: 'en-US' } }),
  o('browser.headless_inputs', HEADLESS), o('browser.color_scheme', 'dark'),
  o('audio.buffer_integrity', { channel_data_is_copy: true, written_read_back: true }),
  o('capabilities.webrtc_ice', { types: ['host'], protocols: ['udp'], host: ['mdns'], raddr_hidden: true }),
  o('display.screen_width', 1920), o('display.screen_height', 1080), o('display.avail_width', 1920), o('display.avail_height', 1032),
  o('display.outer_width', 1920), o('display.outer_height', 1032), o('display.inner_width', 1920), o('display.inner_height', 945),
  o('display.orientation', 'landscape-primary'),
]
const MAC_SAFARI_UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.2 Safari/605.1.15'
const macSafari = () => [
  o('platform.user_agent', MAC_SAFARI_UA), o('platform.navigator_platform', 'MacIntel'), o('platform.vendor', 'Apple Computer, Inc.'),
  o('platform.ua_data', null, 'unsupported'), o('browser.product_sub', '20030107'),
  o('browser.navigator_extras', { app_version: MAC_SAFARI_UA.slice(8), pdf_viewer_enabled: true, plugins: PLUGINS, mime_types: [{}, {}] }),
  o('cpu.js_engine', JSC), o('capabilities.apis', SAFARI_APIS), o('capabilities.global_keys', { window: KEYS.filter((k) => k !== 'CloseWatcher') }),
  o('capabilities.permissions', { geolocation: 'prompt', notifications: 'prompt', camera: 'prompt', 'idle-detection': 'TypeError', 'background-sync': 'TypeError' }),
  o('cpu.nan_sign', 127), o('browser.pointer', 'fine'), o('browser.max_touch_points', 0),
  o('fonts.system_keywords', { caption: { family: 'system-ui' }, menu: { family: '-apple-menu' }, 'status-bar': { family: '-apple-status-bar' } }),
  o('capabilities.system_colors', { light: { highlight: '80bcfe99', linktext: '0000eeff' } }),
  o('gpu.webgl.available', true), o('gpu.webgl.unmasked_renderer', 'Apple GPU'), o('gpu.webgl.translated_shader', { language: 'msl' }),
  o('gpu.webgl2.limits', { MAX_SAMPLES: 4 }), o('gpu.webgl2.samples', { RGBA8: [4, 2] }),
  o('gpu.webgpu.adapter', { vendor: 'apple', architecture: 'apple' }),
  o('capabilities.eme', { 'com.widevine.alpha': null, 'com.apple.fps': [''], 'org.w3.clearkey': [''] }),
  o('capabilities.media_devices', [{ kind: 'audioinput' }, { kind: 'videoinput' }, { kind: 'videoinput' }, { kind: 'audiooutput' }, { kind: 'audiooutput' }]),
  o('capabilities.speech_voices', [{ name: 'Samantha', lang: 'en-US', local: true, default: true, uri: 'com.apple.voice.compact.en-US.Samantha' }]),
  o('browser.languages', ['en-US']), o('browser.language', 'en-US'), o('browser.locale', 'en-US'),
  o('capabilities.webrtc_ice', { types: ['host'], protocols: ['udp'], host: ['mdns'], raddr_hidden: true }),
]
const PIXEL_UA = 'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36'
const pixel = () => [
  o('platform.user_agent', PIXEL_UA), o('platform.navigator_platform', 'Linux armv81'), o('platform.vendor', 'Google Inc.'),
  o('platform.ua_data', { platform: 'Android', mobile: true, brands: brands('158'), high_entropy: { architecture: '', platformVersion: '17.0.0', uaFullVersion: '158.0.8127.92', fullVersionList: full('158.0.8127.92') } }),
  o('cpu.js_engine', V8), o('capabilities.apis', CHROME_APIS), o('cpu.nan_sign', 127), o('browser.pointer', 'coarse'), o('browser.max_touch_points', 5),
  o('gpu.webgl.available', true), o('gpu.webgl.unmasked_renderer', 'ANGLE (ARM, Mali-G715, OpenGL ES 3.2)'), o('gpu.webgl.translated_shader', { language: 'essl' }),
  o('gpu.webgl2.limits', { MAX_SAMPLES: 4 }), o('gpu.webgl2.samples', { RGBA8: [4] }),
  o('gpu.webgl.precision', { 'FRAGMENT_SHADER.MEDIUM_FLOAT': [15, 15, 10] }), o('gpu.webgl.extensions', ['WEBGL_compressed_texture_astc']),
  o('capabilities.permissions', { geolocation: 'prompt', notifications: 'prompt', 'idle-detection': 'denied' }),
  o('browser.languages', ['cs-CZ', 'cs']), o('browser.language', 'cs-CZ'), o('browser.locale', 'cs'),
  o('display.screen_width', 412), o('display.screen_height', 924), o('display.orientation', 'portrait-primary'),
]

const run = (observations, more = {}) => analyze({ observations, runs: null, lies: null, server: null, stun: null, cdp: 0, probes: CLEAN_PROBES, ...more })
const sig = (a, id) => a.signals.find((s) => s.id === id)
const status = (a, id) => sig(a, id)?.status
const set = (obs, k, value, st) => obs.map((x) => (`${x.category}.${x.name}` === k ? o(k, value, st) : x))
const patch = (obs, k, f) => obs.map((x) => (`${x.category}.${x.name}` === k ? o(k, f(structuredClone(x.value))) : x))
// the device group (hardware.ts) needs camera, sensor and benchmark readings these bases leave out
const bad = (a) => a.signals.filter((s) => s.group !== 'device' && (s.status === 'fail' || s.status === 'warn')).map((s) => `${s.id}: ${s.value}`)

test('the real-device bases pass every check', () => {
  for (const [name, base, probes] of [['Windows Chrome', windows(), CLEAN_PROBES], ['Mac Safari', macSafari(), { ...CLEAN_PROBES, webp: false }], ['Pixel Chrome', pixel(), CLEAN_PROBES]]) {
    const a = run(base, { probes })
    assert.deepEqual(bad(a), [], name)
  }
})

test('judge keeps the worst status and every text', () => {
  assert.deepEqual(judge([false, ['warn', 'a'], null, ['fail', 'b']], 'ok'), ['fail', 'a; b'])
  assert.deepEqual(judge([false, 0, ''], 'ok'), ['pass', 'ok'])
})

test('UA-12, UA-13, CNV-3, PRM-2, MED-3: the engine behind the user agent', () => {
  assert.equal(status(run(set(windows(), 'cpu.js_engine', JSC)), 'ua_engine'), 'fail')
  assert.equal(status(run(set(macSafari(), 'cpu.js_engine', V8), { probes: { ...CLEAN_PROBES, webp: false } }), 'ua_engine'), 'fail')
  assert.equal(status(run(patch(macSafari(), 'capabilities.apis', (x) => ({ ...x, device_memory: true })), { probes: { ...CLEAN_PROBES, webp: false } }), 'ua_engine'), 'fail')
  assert.equal(status(run(macSafari()), 'ua_engine'), 'fail', 'WebP export under Safari')
  assert.equal(status(run(patch(macSafari(), 'capabilities.permissions', (x) => ({ ...x, 'idle-detection': 'prompt' })), { probes: { ...CLEAN_PROBES, webp: false } }), 'ua_engine'), 'fail')
  assert.equal(status(run(patch(windows(), 'capabilities.apis', (x) => ({ ...x, gesture_event: true }))), 'ua_engine'), 'fail')
  assert.equal(status(run(patch(windows(), 'capabilities.apis', (x) => ({ ...x, device_memory: false }))), 'ua_engine'), 'fail')
  assert.equal(status(run(patch(windows(), 'capabilities.apis', (x) => ({ ...x, device_memory: false, service_workers: false }))), 'ua_engine'), 'pass', 'an insecure page has no deviceMemory')
  const iphone = set(set(macSafari(), 'platform.user_agent', 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.2 Mobile/15E148 Safari/604.1'), 'browser.max_touch_points', 5)
  assert.equal(status(run(iphone, { probes: { ...CLEAN_PROBES, webp: false } }), 'ua_engine'), 'warn', 'MediaSource on an iPhone')
  assert.equal(status(run(patch(iphone, 'capabilities.apis', (x) => ({ ...x, media_source: false })), { probes: { ...CLEAN_PROBES, webp: false } }), 'ua_engine'), 'pass')
})

test('UA-6, UA-7, UA-10, UA-11: navigator strings and Client Hints versions', () => {
  assert.equal(status(run(set(windows(), 'platform.vendor', 'Apple Computer, Inc.')), 'ua_strings'), 'fail')
  assert.equal(status(run(patch(windows(), 'browser.navigator_extras', (x) => ({ ...x, app_version: '5.0 (X11; Linux x86_64)' }))), 'ua_strings'), 'fail')
  assert.equal(status(run(set(windows(), 'browser.product_sub', '20100101')), 'ua_strings'), 'fail')
  assert.equal(status(run(patch(windows(), 'platform.ua_data', (x) => ({ ...x, high_entropy: { ...x.high_entropy, fullVersionList: full('157.0.8103.39'), uaFullVersion: '157.0.8103.39' } }))), 'ua_strings'), 'fail')
  // real Edge 158 on Windows: uaFullVersion is Edge's version, fullVersionList has Chromium's beside it
  const edge = [{ brand: 'Chromium', version: '158.0.8127.89' }, { brand: 'Not.A/Brand', version: '24.0.0.0' }, { brand: 'Microsoft Edge', version: '158.0.4370.45' }]
  assert.equal(status(run(patch(windows(), 'platform.ua_data', (x) => ({ ...x, high_entropy: { ...x.high_entropy, fullVersionList: edge, uaFullVersion: '158.0.4370.45' } }))), 'ua_strings'), 'pass', 'Edge')
  assert.equal(status(run(patch(windows(), 'platform.ua_data', (x) => ({ ...x, high_entropy: { ...x.high_entropy, uaFullVersion: '158.0.8127.37' } }))), 'ua_strings'), 'fail', 'uaFullVersion no brand has')
  assert.equal(status(run(patch(windows(), 'platform.ua_data', (x) => ({ ...x, high_entropy: { ...x.high_entropy, platformVersion: '12.0.0' } }))), 'ua_strings'), 'warn')
  assert.equal(status(run(patch(windows(), 'platform.ua_data', (x) => ({ ...x, high_entropy: { ...x.high_entropy, platformVersion: '10.0.0' } }))), 'ua_strings'), 'pass', 'Windows 10')
})

test('UA-14: an engine older than its user agent', () => {
  assert.equal(status(run(set(windows(), 'capabilities.global_keys', { window: ['Iterator', 'ViewTransition', 'CloseWatcher'] })), 'ua_version'), 'warn')
  const old = set(windows(), 'platform.user_agent', WIN_UA.replace('158', '131'))
  assert.equal(status(run(set(old, 'capabilities.global_keys', { window: ['Iterator', 'ViewTransition', 'CloseWatcher'] })), 'ua_version'), 'pass', 'Chrome 131 has no Float16Array')
})

test('HW-1, HW-2, HW-5, HW-6: memory, threads and architecture', () => {
  assert.equal(status(run(set(windows(), 'cpu.device_memory_gb', 12)), 'device_memory'), 'fail')
  assert.equal(status(run(set(windows(), 'cpu.logical_processors', 0)), 'device_memory'), 'fail')
  const armMac = set(set(windows(), 'platform.user_agent', 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36'),
    'platform.ua_data', { platform: 'macOS', mobile: false, brands: brands('158'), high_entropy: { architecture: 'arm', platformVersion: '26.2.0' } })
  assert.equal(status(run(armMac), 'cpu_arch'), 'warn', 'x86 NaN under ARM hints')
  assert.equal(status(run(set(armMac, 'cpu.nan_sign', 127)), 'cpu_arch'), 'pass')
  assert.equal(status(run(set(set(armMac, 'cpu.nan_sign', 255), 'gpu.webgl.unmasked_renderer', 'ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)')), 'cpu_arch'), 'warn')
})

test('SCR-15, FNT-6, SCR-18: inputs, system fonts and colors', () => {
  assert.equal(status(run(set(windows(), 'browser.pointer', 'none')), 'inputs'), 'warn')
  assert.equal(status(run(set(windows(), 'fonts.system_keywords', { menu: { family: 'Arial' } })), 'system_look'), 'warn')
  assert.equal(status(run(set(macSafari(), 'fonts.system_keywords', { menu: { family: 'Segoe UI' } }), { probes: { ...CLEAN_PROBES, webp: false } }), 'system_look'), 'warn')
  assert.equal(status(run(set(windows(), 'capabilities.system_colors', { light: { highlight: '80bcfe99', linktext: '0066ccff' } })), 'system_look'), 'warn', 'a Mac highlight on Windows')
  assert.equal(status(run(set(windows(), 'capabilities.system_colors', { light: { highlight: '0078d4ff', linktext: '0000eeff' } })), 'system_look'), 'warn', 'Linux link color on Windows')
})

test('GPU-4 to GPU-9, GPU-16: shader backend, limits, precision, extensions', () => {
  assert.equal(status(run(set(macSafari(), 'gpu.webgl.translated_shader', { language: 'hlsl' }), { probes: { ...CLEAN_PROBES, webp: false } }), 'gpu_backend'), 'fail')
  assert.equal(status(run(set(windows(), 'gpu.webgl.translated_shader', { language: 'msl' })), 'gpu_backend'), 'fail')
  assert.equal(status(run(set(windows(), 'gpu.webgl.translated_shader', { language: 'spirv' })), 'gpu_backend'), 'warn')
  assert.equal(status(run(set(windows(), 'gpu.webgl2.samples', { RGBA8: [32, 16, 8, 4, 2] })), 'gpu_caps'), 'fail')
  assert.equal(status(run(patch(windows(), 'gpu.webgl.limits', (x) => ({ ...x, MAX_TEXTURE_SIZE: 16000 }))), 'gpu_caps'), 'fail')
  assert.equal(status(run(set(pixel(), 'gpu.webgl.precision', { 'FRAGMENT_SHADER.MEDIUM_FLOAT': [127, 127, 23] })), 'gpu_caps'), 'warn')
  const m4 = set(windows(), 'gpu.webgl.unmasked_renderer', 'ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)')
  assert.equal(status(run(set(set(m4, 'gpu.webgl2.limits', { MAX_SAMPLES: 4 }), 'gpu.webgl2.samples', { RGBA8: [4, 2] })), 'gpu_caps'), 'warn', 'no ASTC on an Apple GPU, and an Intel WebGPU adapter')
  assert.equal(status(run(set(windows(), 'gpu.webgpu.adapter', { vendor: 'nvidia' })), 'gpu_caps'), 'warn')
  assert.equal(status(run(set(windows(), 'gpu.webgl.unmasked_renderer', null, 'unavailable')), 'gpu_caps'), 'warn', 'no debug renderer info')
})

test('GPU-10 to GPU-14: WebGL answers a native engine never gives', () => {
  const w = (p) => run(windows(), { probes: { ...CLEAN_PROBES, webgl: { ...CLEAN_PROBES.webgl, ...p } } })
  assert.equal(status(w({ early: 'ANGLE (NVIDIA, …)' }), 'webgl_probe'), 'fail')
  assert.equal(status(w({ over_limit_error: 0 }), 'webgl_probe'), 'fail')
  assert.equal(status(w({ listed_null: ['WEBGL_debug_renderer_info'] }), 'webgl_probe'), 'fail')
  assert.equal(status(w({ same_object: false }), 'webgl_probe'), 'fail')
  assert.equal(status(w({ rate: 5000 }), 'webgl_probe'), 'warn')
  assert.equal(status(w({ caveat: false }), 'webgl_probe'), 'warn')
})

test('NZ2, NZ3, NZ5, NZ6, NZ7, NZ9, NZ10, NZ11, NZ15, NZ16, NZ17, CNV-4: noise on one path', () => {
  const p = (k, v) => run(windows(), { probes: { ...CLEAN_PROBES, [k]: { ...CLEAN_PROBES[k], ...v } } })
  assert.equal(status(p('readback', { png_vs_read: 47 }), 'webgl_readback'), 'warn')
  assert.equal(status(p('readback', { flat_changed: 3 }), 'webgl_readback'), 'warn')
  assert.equal(status(p('canvas', { subrect_changed: 12 }), 'canvas_paths'), 'warn')
  assert.equal(status(p('canvas', { offscreen_changed: 400 }), 'canvas_paths'), 'warn')
  assert.equal(status(p('canvas', { cleared_nonzero: 4 }), 'canvas_paths'), 'warn')
  assert.equal(status(p('canvas', { shift_changed: 19 }), 'canvas_paths'), 'warn', 'pixel-aligned rectangles differ: noise keyed to the position')
  assert.equal(status(p('geometry', { rect_apis_differ: ['IntersectionObserver'] }), 'text_geometry'), 'fail')
  assert.equal(status(p('geometry', { rect: [10.5507584, 20.3007584, 100.75, 50.5] }), 'text_geometry'), 'warn')
  assert.equal(status(p('geometry', { empty_metrics: ['actualBoundingBoxLeft'] }), 'text_geometry'), 'warn')
  // a real Pixel at DPR 2.55 (GrapheneOS Vanadium): Chromium truncates to 1/64 of a device pixel, off the CSS grid only
  const pixel255 = (rect) => run([...pixel(), o('display.device_pixel_ratio', 2.549999952316284)],
    { probes: { ...CLEAN_PROBES, geometry: { ...CLEAN_PROBES.geometry, rect } } })
  const real = [10.496323585510254, 20.245098114013672, 100.74755096435547, 50.49632263183594]
  assert.equal(status(pixel255(real), 'text_geometry'), 'pass', 'on the device-pixel grid')
  assert.equal(status(pixel255([real[0] + 1e-5, ...real.slice(1)]), 'text_geometry'), 'warn', 'rect noise at DPR 2.55 is off both grids')
  assert.equal(status(p('geometry', { canvas_vs_dom: 4.4 }), 'text_geometry'), 'warn')
  assert.equal(status(run(windows(), { probes: { ...CLEAN_PROBES, audio_replay: 1011 } }), 'audio_paths'), 'warn')
  assert.equal(status(run(set(windows(), 'audio.buffer_integrity', { channel_data_is_copy: false, written_read_back: true })), 'audio_paths'), 'fail')
  assert.equal(status(run(set(windows(), 'audio.buffer_integrity', { channel_data_is_copy: true, written_read_back: false })), 'audio_paths'), 'fail')
})

test('LIE-5, LIE-6: getter cost and the stack API', () => {
  const c = (v) => run(windows(), { probes: { ...CLEAN_PROBES, cost: { ...CLEAN_PROBES.cost, ...v } } })
  assert.equal(status(c({ ratio: 55 }), 'getter_cost'), 'warn')
  assert.equal(status(c({ prepare_stack_trace: true }), 'getter_cost'), 'warn')
  assert.equal(status(c({ stack_trace_limit: 50 }), 'getter_cost'), 'warn')
  assert.equal(status(c({ stack_trace_limit: null }), 'getter_cost'), 'pass', 'JavaScriptCore has its own limit')
})

test('SPK-5, MED-1, MED-2, DRM-2, DRM-3, DEV-1, PRM-3, PRM-4: speech, media, permissions', () => {
  const withGoogle = patch(windows(), 'capabilities.speech_voices', (x) => [...x, { name: 'Google Deutsch', lang: 'de-DE', local: false, default: false }])
  assert.equal(status(run(set(withGoogle, 'browser.languages', ['de-DE', 'de'])), 'voice_language'), 'info', 'the default voice is English, a German one is there')
  assert.equal(status(run(set(windows(), 'capabilities.video_codecs', { 'video/mp4; codecs="avc1.42E01E"': false })), 'codecs'), 'warn')
  const m2 = set(windows(), 'gpu.webgl.unmasked_renderer', 'ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)')
  assert.equal(status(run(m2), 'codecs'), 'warn', 'hardware AV1 on an M2')
  assert.equal(status(run(set(macSafari(), 'capabilities.eme', { 'com.apple.fps': null, 'com.widevine.alpha': null }), { probes: { ...CLEAN_PROBES, webp: false } }), 'eme'), 'warn')
  assert.equal(status(run(set(windows(), 'capabilities.eme', { 'com.widevine.alpha': null, 'com.apple.fps': null })), 'eme'), 'info')
  assert.equal(status(run(set(windows(), 'capabilities.media_devices', [{ kind: 'audioinput' }, { kind: 'audiooutput' }, { kind: 'videoinput' }])), 'device_order'), 'warn')
  assert.equal(status(run(pixel()), 'permissions'), 'info', 'GrapheneOS denies idle-detection itself')
  // a real GrapheneOS Pixel: the per-app Sensors permission is off by default, no motion events at all
  const still = [...pixel(), o('capabilities.sensors', { motion: { events: 0, acceleration: false, rotation: false } })]
  assert.equal(status(run(still), 'sensors'), 'info', 'GrapheneOS blocks sensors by default')
  assert.equal(status(run(set(still, 'platform.navigator_platform', 'Linux x86_64')), 'sensors'), 'warn', 'with an x86 platform: an emulator')
  assert.equal(status(run(set(still, 'gpu.webgl.unmasked_renderer', 'ANGLE (NVIDIA, NVIDIA GeForce RTX 4070 Direct3D11 vs_5_0 ps_5_0, D3D11)')), 'sensors'), 'warn', 'with a desktop GPU')
  assert.equal(status(run(set(windows(), 'capabilities.permissions', { a: 'denied', b: 'denied', c: 'denied', d: 'denied', e: 'denied' })), 'permissions'), 'warn')
})

test('LOC-10, AUT-7, AUT-8, RTC-2 to RTC-5: workers, like-headless, plugins, WebRTC without STUN', () => {
  assert.equal(status(run(set(windows(), 'browser.worker_scopes', { dedicated: { languages: ['ru-RU', 'ru'], locale: 'ru' } })), 'worker_language'), 'info')
  assert.equal(status(run(set(windows(), 'browser.color_scheme', 'light')), 'like_headless'), 'info')
  assert.equal(status(run(patch(windows(), 'browser.navigator_extras', (x) => ({ ...x, plugins: [] }))), 'plugins'), 'fail')
  assert.equal(status(run(set(windows(), 'capabilities.webrtc_ice', { types: ['host', 'srflx'], protocols: ['udp'], host: ['mdns'] })), 'webrtc_ice'), 'fail')
  assert.equal(status(run(set(macSafari(), 'capabilities.webrtc_ice', { types: ['host'], protocols: ['tcp', 'udp'], host: ['mdns'] }), { probes: { ...CLEAN_PROBES, webp: false } }), 'webrtc_ice'), 'warn')
  const raw = set(windows(), 'capabilities.webrtc_ice', { types: ['host'], protocols: ['udp'], host: ['ipv4'] })
  assert.equal(status(run(raw), 'webrtc_ice'), 'warn', 'a desktop Chrome shows mDNS without a camera permission')
  assert.equal(status(run(patch(raw, 'capabilities.permissions', (x) => ({ ...x, camera: 'granted' }))), 'webrtc_ice'), 'info', 'local addresses once the camera is allowed')
  assert.equal(status(run(set(raw, 'capabilities.media_devices', [{ kind: 'videoinput', label: 'USB Camera (0000:0001)' }])), 'webrtc_ice'), 'info', 'a grant kept from an earlier visit')
  assert.equal(status(run([...pixel(), o('capabilities.webrtc_ice', { types: ['host'], protocols: ['udp'], host: ['ipv4'] })]), 'webrtc_ice'), 'info', 'Chrome on Android phones shows them anyway')
})

test('LOC-9: a regional Intl locale Chrome cannot produce', () => {
  assert.equal(status(run(set(set(set(windows(), 'browser.locale', 'de-DE'), 'browser.languages', ['de-DE', 'de']), 'browser.language', 'de-DE')), 'languages'), 'warn')
  assert.equal(status(run(set(set(set(windows(), 'browser.locale', 'de'), 'browser.languages', ['de-DE', 'de']), 'browser.language', 'de-DE')), 'languages'), 'pass')
  assert.equal(status(run(set(set(set(macSafari(), 'browser.locale', 'cs-CZ'), 'browser.languages', ['cs-CZ']), 'browser.language', 'cs-CZ'), { probes: { ...CLEAN_PROBES, webp: false } }), 'languages'), 'pass', 'Safari keeps the region')
})

test('FNT-3, FNT-4, FNT-5, FNT-7, FNT-2: the font set against the OS', () => {
  assert.equal(status(run(set(windows(), 'fonts.families', ['Arial', 'Segoe UI', 'Segoe UI Emoji'])), 'ua_fonts'), 'warn', 'too few for Windows')
  const w10 = patch(windows(), 'platform.ua_data', (x) => ({ ...x, high_entropy: { ...x.high_entropy, platformVersion: '10.0.0' } }))
  assert.equal(status(run(w10), 'ua_fonts'), 'warn', 'Windows 11 fonts under Windows 10 hints')
  assert.equal(status(run(patch(windows(), 'fonts.families', (f) => [...f, 'Segoe UI Variable'])), 'ua_fonts'), 'warn', 'a typographic family name')
  assert.equal(status(run(set(windows(), 'fonts.preferences', { system: 149.3125, serif: 149.3125, mono: 121.5 })), 'ua_fonts'), 'warn')
  assert.equal(status(run(patch(windows(), 'fonts.families', (f) => [...f, 'Noto Color Emoji'])), 'ua_fonts'), 'warn')
})

test('SCR-3, SCR-4, SCR-5, SCR-10: window and orientation', () => {
  assert.equal(status(run(set(windows(), 'display.inner_width', 1930)), 'screen'), 'fail', 'inner wider than outer')
  assert.equal(status(run(set(windows(), 'display.outer_height', 1100)), 'screen'), 'warn', 'window over the screen')
  assert.equal(status(run(set(windows(), 'display.inner_height', 1032)), 'screen'), 'info', 'no window frame')
  assert.equal(status(run(set(pixel(), 'display.orientation', 'landscape-primary')), 'screen'), 'fail')
})

test('RLM-1, RLM-2, RLM-3, SCR-13, SCR-21: realm differences by kind', () => {
  const realms = (vals) => summarizeRealms(Object.fromEntries(Object.entries(vals).map(([r, v]) => [r, { flagged: {}, values: v }])))
  assert.equal(status(run(windows(), { lies: realms({ top: { screenX: 0 }, frame_sandbox: { screenX: 10 } }) }), 'realm_values'), 'fail')
  assert.equal(status(run(windows(), { lies: realms({ top: { 'http.user-agent': 'A' }, dedicated: { 'http.user-agent': 'B' } }) }), 'realm_values'), 'fail')
  assert.equal(status(run(windows(), { lies: realms({ top: { canvas: 'a' }, dedicated: { canvas: 'b' } }) }), 'realm_values'), 'warn')
  assert.equal(status(run(windows(), { lies: realms({ top: { 'screen.width': 1470 }, frame: { 'screen.width': 300 } }) }), 'realm_values'), 'warn')
  assert.equal(status(run(macSafari(), { probes: { ...CLEAN_PROBES, webp: false }, lies: realms({ top: { 'screen.width': 1470 }, frame: { 'screen.width': 300 } }) }), 'realm_values'), 'info', 'Safari\'s protection')
})

test('AUT-2, AUT-4: driver globals and stealth leftovers', () => {
  assert.equal(status(run(set(windows(), 'capabilities.global_keys', { window: [...KEYS, 'cdc_adoQpoasnfa76pfcZLmcfl_Array'] })), 'automation'), 'fail')
  assert.equal(status(run(set(windows(), 'capabilities.global_keys', { window: [...KEYS, '__playwright__binding__'] })), 'automation'), 'fail')
  assert.equal(status(run(patch(windows(), 'browser.headless_inputs', (x) => ({ ...x, chrome_runtime_new: { sendMessage: 'constructed' } }))), 'automation'), 'fail')
  assert.equal(status(run(patch(windows(), 'browser.headless_inputs', (x) => ({ ...x, srcdoc_iframe_content_window: true }))), 'automation'), 'fail')
})

test('UA-17, UA-18, HDR-2, HDR-3, LOC-11: headers against JavaScript', () => {
  const h = (headers) => run(windows(), { server: { ip: '203.0.113.5', http_version: 'HTTP/1.1', headers: [['User-Agent', WIN_UA], ['Accept-Language', 'en-US,en;q=0.9'], ...headers], p0f: null, p0f_note: '' } })
  const ch = [['sec-ch-ua', '"Chromium";v="158"'], ['sec-ch-ua-mobile', '?0'], ['sec-ch-ua-platform', '"Windows"']]
  assert.equal(status(h(ch), 'headers'), 'pass')
  assert.equal(status(h([]), 'headers'), 'fail', 'no Client Hints from Chromium on a secure page')
  assert.equal(status(h([ch[0], ch[1], ['sec-ch-ua-platform', '"Linux"']]), 'headers'), 'fail')
  assert.equal(status(h([...ch, ['Sec-GPC', '1']]), 'headers'), 'warn')
  assert.equal(status(h([...ch, ['DNT', '1']]), 'headers'), 'fail', 'DNT header without navigator.doNotTrack')
  const s = run(macSafari(), { probes: { ...CLEAN_PROBES, webp: false }, server: { ip: '203.0.113.5', http_version: 'HTTP/1.1', headers: [['User-Agent', MAC_SAFARI_UA], ['Accept-Language', 'en-US,en;q=0.90'], ...ch], p0f: null, p0f_note: '' } })
  assert.equal(status(s, 'headers'), 'fail', 'Client Hints from Safari; q=0.90 is WebKitGTK\'s')
})

test('TLS-2, TLS-3, H2-1, H2-2: the network stack against the browser family', () => {
  const chromeHello = { ja4: 't13d1517h2_8daaf6152771_cb7bf5808d99', ciphers: [0x2a2a, 0x1301], groups: [0x2a2a, 0x11ec, 0x1d], ech: true }
  const tls = (hello, obs = windows()) => run([...obs, o('browser.tls_hello', hello)], obs === windows() ? {} : { probes: { ...CLEAN_PROBES, webp: false } })
  assert.equal(status(tls(chromeHello), 'tls'), 'pass')
  assert.equal(status(tls({ ...chromeHello, ja4: 't13d2013h2_a09f3c656075_7f0f34a4126d' }), 'tls'), 'fail', 'Safari ciphers under Chrome')
  assert.equal(status(tls({ ...chromeHello, groups: [0x2a2a, 0x1d], ech: true }), 'tls'), 'warn', 'no ML-KEM from Chrome 158')
  assert.equal(status(tls({ ...chromeHello, ech: false }), 'tls'), 'warn', 'no ECH GREASE')
  const h2 = (akamai, obs = windows()) => run([...obs, o('browser.http2', { akamai_fingerprint: akamai })], obs === windows() ? {} : { probes: { ...CLEAN_PROBES, webp: false } })
  assert.equal(status(h2('1:65536;2:0;4:6291456;6:262144|15663105|0|m,a,s,p'), 'http2'), 'pass')
  assert.equal(status(h2('2:0;3:100;4:2097152;9:1|10420225|0|m,a,s,p'), 'http2'), 'fail', 'Safari SETTINGS with Chrome order')
  const saf = macSafari()
  assert.equal(status(h2('2:0;3:100;4:2097152;9:1|10420225|0|m,s,a,p', saf), 'http2'), 'pass')
  assert.equal(status(h2('1:65536;2:0;4:6291456;6:262144|15663105|0|m,a,s,p', saf), 'http2'), 'fail', 'Chrome\'s HTTP/2 under Safari')
})

test('SPK-2, SPK-3, SPK-4: voices of the wrong browser', () => {
  const sp = (voices) => run(set(macSafari(), 'capabilities.speech_voices', voices), { probes: { ...CLEAN_PROBES, webp: false } })
  assert.equal(status(sp([{ name: 'Google US English', lang: 'en-US', local: false, default: true }]), 'ua_voices'), 'fail')
  assert.equal(status(sp([{ name: 'kal', lang: 'en-US', local: true, default: true }]), 'ua_voices'), 'fail')
  assert.equal(status(sp([]), 'ua_voices'), 'warn')
})

test('FNT-16, HW-10, SPK-9, RLM-5: Office fonts, storage quota, voice languages, text in workers', () => {
  assert.equal(status(run(windows()), 'office_fonts'), 'info', 'a PC without Office')
  assert.equal(status(run(patch(windows(), 'fonts.families', (f) => [...f, 'Century Gothic', 'MS Outlook'])), 'office_fonts'), 'warn', 'two Office families picked by hand')
  const office = ['Agency FB', 'Book Antiqua', 'Bookman Old Style', 'Century', 'Century Gothic', 'Garamond', 'Haettenschweiler', 'Lucida Bright', 'Lucida Sans', 'Monotype Corsiva', 'MS Outlook', 'MS Reference Specialty']
  assert.equal(status(run(patch(windows(), 'fonts.families', (f) => [...f, ...office])), 'office_fonts'), 'pass')
  assert.equal(status(run([...pixel(), o('fonts.families', ['Roboto', 'Century Gothic'])]), 'office_fonts'), 'warn')
  assert.equal(status(run([...windows(), o('browser.storage_quota_mb', 512)]), 'storage_quota'), 'warn', 'Pixelscan: Incognito Window')
  assert.equal(status(run([...windows(), o('browser.storage_quota_mb', 10240)]), 'storage_quota'), 'pass')
  const english = ['en-US', 'en-GB', 'en-AU', 'en-IN', 'en-IE'].map((lang, i) => ({ name: `Voice ${i}`, lang, local: true, default: i === 0 }))
  const de = set(set(set(windows(), 'browser.languages', ['de-DE', 'de']), 'browser.language', 'de-DE'), 'capabilities.speech_voices', english)
  assert.equal(status(run(set(de, 'browser.locale', 'de')), 'voice_language'), 'warn', 'a "Chrome" with English voices only beside German (Google Chrome has Google Deutsch)')
  const many = ['en-US', 'de-DE', 'fr-FR', 'it-IT', 'ja-JP'].map((lang, i) => ({ name: `Voice ${i}`, lang, local: true, default: i === 0 }))
  const cs = set(set(set(macSafari(), 'browser.languages', ['cs-CZ']), 'browser.language', 'cs-CZ'), 'capabilities.speech_voices', many)
  assert.equal(status(run(cs, { probes: { ...CLEAN_PROBES, webp: false } }), 'voice_language'), 'warn', 'a many-language list without Czech')
  const realms = (vals) => summarizeRealms(Object.fromEntries(Object.entries(vals).map(([r, v]) => [r, { flagged: {}, values: v }])))
  assert.equal(status(run(windows(), { lies: realms({ top: { text: 171.5 }, dedicated: { text: 168.2 } }) }), 'realm_values'), 'warn')
})

// Regression fixtures from real devices on the collection page, reduced to the readings the checks use
// (no address, place or device name; Brave's random plugin names replaced by others of the same kind).
const CRIOS_UA = 'Mozilla/5.0 (iPhone; CPU iPhone OS 27_2_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/158.0.8127.86 Mobile/15E148 Safari/604.1'
const IOS_SAFARI_UA = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.2 Mobile/15E148 Safari/604.1'
const MAC_BRAVE_UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36'
const realmVals = (vals, own = {}) => summarizeRealms(Object.fromEntries(Object.entries(vals).map(([r, v]) => [r, { flagged: {}, values: v, instanceOwn: own[r] ?? [] }])))
const iphone = (ua) => [
  o('platform.user_agent', ua), o('platform.navigator_platform', 'iPhone'), o('platform.vendor', 'Apple Computer, Inc.'), o('browser.max_touch_points', 5),
  o('cpu.js_engine', JSC), o('capabilities.apis', { ...SAFARI_APIS, media_source: false, web_page_namespace: !/CriOS/.test(ua) }),
  o('gpu.webgl.available', true), o('gpu.webgl.unmasked_renderer', 'Apple GPU'), o('gpu.webgl.translated_shader', { language: 'msl' }),
  o('display.screen_width', 390), o('display.screen_height', 844), o('display.orientation', 'portrait-primary'),
  o('browser.languages', ['en-US']), o('browser.language', 'en-US'), o('browser.locale', 'en-US'),
]
const AFP = {
  obs: [o('render.canvas_noise', { exact: false, changed: 40, repeat_same: true }), o('audio.noise', { exact: false, max_deviation: 4.44e-5, repeat_same: false }),
    o('audio.buffer_integrity', { channel_data_is_copy: true, written_read_back: true })],
  more: {
    probes: { ...CLEAN_PROBES, webp: false, readback: { flat_changed: 0, png_vs_read: 3, draw_vs_read: 3 }, canvas: { subrect_changed: 0, shift_changed: 2, offscreen_changed: 0, cleared_nonzero: 0 }, audio_replay: 255 },
    exportNoise: { canvas: { changed: 0, max: 0 }, audio: 4.44e-5 },
    runs: { runs: 3, rows: [], noise: ['audio.noise'], varying: [], statusChanged: [] },
    lies: realmVals({ top: { canvas: 'a1' }, frame: { canvas: 'b2' }, dedicated: { canvas: 'c3' } }),
  },
}

test('real Chrome on iOS: its navigator.credentials and globals are its own; elsewhere they are not', () => {
  const lies = realmVals({ top: {}, frame: {} }, { top: ['navigator.credentials'], frame: ['navigator.credentials'] })
  const globals = o('capabilities.global_keys', { window: ['__gCrWeb', 'gcrweb', '_injected_gcrweb', '_injected_passkey_controller', 'webkit'] })
  const a = run([...iphone(CRIOS_UA), globals], { lies, probes: { ...CLEAN_PROBES, webp: false } })
  assert.equal(status(a, 'lies'), 'info')
  assert.equal(status(a, 'ios_chrome'), 'info')
  assert.equal(a.verdict, 'consistent', JSON.stringify(bad(a)))
  const s = run([...iphone(IOS_SAFARI_UA), globals], { lies, probes: { ...CLEAN_PROBES, webp: false } })
  assert.equal(status(s, 'lies'), 'fail', 'navigator.credentials as an own property in Safari is an override')
  assert.equal(status(s, 'ios_chrome'), 'warn', 'Chrome on iOS\'s globals under a Safari user agent')
})

test('real iPhone Safari with its protection: AFP noise is information, the verdict stays consistent', () => {
  const a = run([...iphone(IOS_SAFARI_UA), ...AFP.obs], AFP.more)
  assert.equal(status(a, 'privacy_protection'), 'info')
  for (const id of ['canvas_noise', 'audio_noise', 'audio_export', 'webgl_readback', 'canvas_paths', 'audio_paths', 'noise', 'realm_values']) assert.equal(status(a, id), 'info', id)
  assert.equal(a.verdict, 'consistent', JSON.stringify(bad(a)))
  // the same noise in Chrome warns; Safari's own signature only: a constant moved by 0.01 is not Safari's
  const w = run([...windows(), ...AFP.obs], { ...AFP.more, probes: { ...AFP.more.probes, webp: true } })
  assert.equal(status(w, 'privacy_protection'), undefined)
  for (const id of ['canvas_noise', 'audio_export', 'webgl_readback', 'canvas_paths', 'audio_paths']) assert.equal(status(w, id), 'warn', id)
  const big = run([...iphone(IOS_SAFARI_UA), ...AFP.obs], { ...AFP.more, exportNoise: { canvas: null, audio: 0.01 } })
  assert.equal(status(big, 'audio_export'), 'warn')
  // an LDS Safari identity with the protection gets the same label, and a real gap still fails
  const lds = run([...iphone(IOS_SAFARI_UA), ...AFP.obs, o('gpu.webgl2.limits', { MAX_SAMPLES: 8 }), o('gpu.webgl2.samples', { RGBA8: [16, 8, 4] })], AFP.more)
  assert.equal(status(lds, 'privacy_protection'), 'info')
  assert.equal(status(lds, 'gpu_caps'), 'fail')
})

test('real Brave on a Mac: Shields farbling is information, a genuine mismatch is not', () => {
  const brave = (isBrave, deviceWidth = 1473) => [
    o('platform.user_agent', MAC_BRAVE_UA), o('platform.navigator_platform', 'MacIntel'), o('platform.vendor', 'Google Inc.'),
    o('platform.ua_data', { platform: 'macOS', mobile: false, brands: [{ brand: 'Chromium', version: '158' }, { brand: 'Not.A/Brand', version: '24' }, { brand: isBrave ? 'Brave' : 'Google Chrome', version: '158' }] }),
    o('cpu.js_engine', V8), o('capabilities.apis', { ...CHROME_APIS, brave: isBrave }), o('cpu.nan_sign', 127),
    o('gpu.webgl.available', true), o('gpu.webgl.unmasked_renderer', isBrave ? 'Brave' : 'ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)'),
    o('display.screen_width', 1680), o('display.screen_height', 1050), o('display.avail_width', 1680), o('display.avail_height', 1050),
    o('display.outer_width', 1473), o('display.outer_height', 760), o('display.inner_width', 1470), o('display.inner_height', 752),
    o('display.media_features', { device_width: deviceWidth, device_height: 760 }),
    o('browser.navigator_extras', { app_version: MAC_BRAVE_UA.slice(8), pdf_viewer_enabled: true, mime_types: [{}, {}],
      plugins: ['PDF Viewer', 'x7Qk2Lm', 'OpenSource document Viewer', 'Pq3RtZa', 'WebKit built-in PDF', 'Microsoft Edge PDF Viewer', 'Chromium PDF Viewer'].map((name) => ({ name })) }),
    o('capabilities.media_devices', [{ kind: 'audioinput' }, { kind: 'audiooutput' }, { kind: 'audioinput' }, { kind: 'videoinput' }, { kind: 'audiooutput' }]),
    o('audio.buffer_integrity', { channel_data_is_copy: false, written_read_back: false }),
    o('render.canvas_noise', { exact: false, changed: 120, repeat_same: false }), o('audio.noise', { exact: false, max_deviation: 1.7e-5, repeat_same: false }),
    o('browser.languages', ['en-US', 'en']), o('browser.language', 'en-US'), o('browser.locale', 'en-US'),
  ]
  const more = {
    lies: { ...realmVals({ top: {} }), css: ['(min-device-width: 1679px) and (max-device-width: 1681px)', '(min-device-height: 1049px) and (max-device-height: 1051px)'] },
    probes: { ...CLEAN_PROBES, webgl: { ...CLEAN_PROBES.webgl, same_object: false, rate: 26 }, readback: { flat_changed: 0, png_vs_read: 389, draw_vs_read: 219 },
      canvas: { subrect_changed: 257, shift_changed: 0, offscreen_changed: 0, cleared_nonzero: 12 }, audio_replay: 255 },
    exportNoise: { canvas: { changed: 590, max: 1 }, audio: 1.77e-5 },
  }
  const ids = ['css_js', 'webgl_probe', 'audio_paths', 'plugins', 'device_order', 'canvas_noise', 'webgl_readback', 'canvas_paths', 'canvas_export', 'audio_export']
  const a = run(brave(true), more)
  for (const id of ids) assert.equal(status(a, id), 'info', id)
  assert.match(sig(a, 'privacy_protection').title, /Brave Shields/)
  assert.equal(a.verdict, 'consistent', JSON.stringify(bad(a)))
  const chrome = run(brave(false), more)
  for (const id of ['css_js', 'webgl_probe', 'audio_paths', 'plugins']) assert.equal(status(chrome, id), 'fail', id)
  // Brave reports the window as the device in CSS: another CSS width is a real mismatch
  assert.equal(status(run(brave(true, 1920), more), 'css_js'), 'fail')
})

test('real Samsung Internet: its audio noise is information', () => {
  const ua = 'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/29.0 Chrome/136.0.0.0 Mobile Safari/537.36'
  const obs = [...pixel().filter((x) => x.name !== 'user_agent'), o('platform.user_agent', ua), o('audio.noise', { exact: false, max_deviation: 5.96e-7, repeat_same: false })]
  const a = run(obs)
  assert.equal(status(a, 'audio_noise'), 'info')
  assert.match(sig(a, 'privacy_protection').title, /Samsung Internet/)
  assert.equal(status(run([...pixel(), o('audio.noise', { exact: false, max_deviation: 5.96e-7, repeat_same: false })]), 'audio_noise'), 'warn', 'Chrome has no audio noise')
})

test('real Chrome (Linux, Windows, Mac): a resized window and a device connected are not noise; p0f behind a tunnel', () => {
  const runs = (noise) => ({ runs: 3, rows: [], noise, varying: [], statusChanged: [] })
  const person = ['display.inner_height', 'display.viewport_units', 'display.media_features', 'capabilities.media_devices']
  const a = run(windows(), { runs: runs(person) })
  assert.equal(status(a, 'noise'), 'info')
  assert.match(sig(a, 'noise').value, /window changed size.*devices or permissions changed/)
  assert.equal(status(run(windows(), { runs: runs([...person, 'render.canvas_text']) }), 'noise'), 'warn', 'a canvas that changes is noise')
  assert.equal(status(run(windows(), { runs: runs(['display.screen_width']) }), 'noise'), 'warn', 'the screen itself does not change by a resize')
  const server = (link) => ({ ip: '203.0.113.5', http_version: 'HTTP/1.1', headers: [['User-Agent', WIN_UA], ['Accept-Language', 'en-US,en;q=0.9'], ['sec-ch-ua', '"Chromium";v="158"'], ['sec-ch-ua-platform', '"Windows"']],
    p0f: { os: 'Linux', flavor: '2.2.x-3.x', distance: 16, link, uptime_min: null, match_q: 0 }, p0f_note: '' })
  assert.equal(status(run(windows(), { server: server('IPIP or SIT') }), 'p0f'), 'info', 'p0f sees the tunnel\'s endpoint')
  assert.equal(status(run(windows(), { server: server('Ethernet or modem') }), 'p0f'), 'warn')
})

test('real devices, second batch: Safari\'s per-realm WebGL and editing state, a Windows VM with WARP', () => {
  // an iPhone with its protection whose shared and service workers got no WebGL context, canvas salted per realm
  const lies = realmVals({ top: { webgl: 'Apple Inc. | Apple GPU', canvas: 'a' }, dedicated: { webgl: 'Apple Inc. | Apple GPU', canvas: 'b' }, shared: { webgl: null, canvas: 'c' }, service: { webgl: null, canvas: 'd' } })
  const a = run([...iphone(IOS_SAFARI_UA), ...AFP.obs], { ...AFP.more, lies, runs: { runs: 3, rows: [], noise: ['audio.noise', 'audio.sample_rate'], varying: [], statusChanged: [] } })
  assert.equal(status(a, 'realm_values'), 'info')
  assert.equal(a.verdict, 'consistent', JSON.stringify(bad(a)))
  const other = realmVals({ top: { webgl: 'Apple Inc. | Apple GPU' }, shared: { webgl: 'Google Inc. (Intel) | ANGLE (Intel …)' } })
  assert.equal(status(run([...iphone(IOS_SAFARI_UA), ...AFP.obs], { ...AFP.more, lies: other }), 'realm_values'), 'fail', 'a worker naming another GPU')
  // a Mac's Safari: audio noise only, and Selection.modify answering differently in the first run
  const mac = [...macSafari(), o('audio.noise', { exact: false, max_deviation: 6e-5, repeat_same: false }), o('audio.buffer_integrity', { channel_data_is_copy: true, written_read_back: true })]
  const m = run(mac, { probes: { ...CLEAN_PROBES, webp: false, audio_replay: 255 }, exportNoise: { canvas: { changed: 0, max: 0 }, audio: 6e-5 },
    runs: { runs: 3, rows: [], noise: ['audio.noise', 'capabilities.editing'], varying: [], statusChanged: [] } })
  assert.equal(status(m, 'noise'), 'info')
  assert.match(sig(m, 'privacy_protection').title, /Safari AFP/)
  assert.deepEqual(bad(m), [], 'nothing outside the device group (the base lists speakers without a grant)')
  // Windows in a virtual machine: WARP, a slow CPU, no GPU comparison
  const vm = windows().filter((x) => x.name !== 'webgpu.adapter') // a VM's WebGPU is WARP's too: no Intel adapter
    .map((x) => (x.name === 'webgl.unmasked_renderer' ? o('gpu.webgl.unmasked_renderer', 'ANGLE (Microsoft, Microsoft Basic Render Driver (0x0000008C) Direct3D11 vs_5_0 ps_5_0, D3D11)') : x))
  const slow = ['gpu.webgl_fill', 'gpu.webgl_geometry', 'cpu.int_arith', 'cpu.float_arith', 'cpu.typed_array'].map((n) => ({ name: n, version: n === 'cpu.int_arith' ? 2 : 1, median: 100000 }))
  const v = run(vm, { bench: slow })
  assert.equal(status(v, 'ua_gpu'), 'info')
  assert.equal(status(v, 'speed'), 'info')
  assert.deepEqual(v.signals.filter((s) => s.status === 'warn' || s.status === 'fail').map((s) => s.id), [])
})

test('DRM-1: Widevine\'s first message (iphey whale)', async () => {
  const { widevineMessage, protoFields } = await import('../src/app/probes.ts')
  // protocol buffers: a length-delimited field and a varint
  const enc = new TextEncoder()
  const varint = (n) => { const b = []; do { b.push((n & 0x7f) | (n > 0x7f ? 0x80 : 0)); n >>>= 7 } while (n); return b }
  const field = (n, bytes) => [...varint(n * 8 + 2), ...varint(bytes.length), ...bytes]
  const nv = (k, val) => field(3, [...field(1, enc.encode(k)), ...field(2, enc.encode(val))])
  const licence = (info) => new Uint8Array([0x08, 0x01, ...field(2, field(1, [0x08, 0x01, ...info.flatMap(([k, val]) => nv(k, val))]))])
  // real Google Chrome 158 on Windows: its first message is a service-certificate request, "CAQ="
  const real = widevineMessage(Uint8Array.from(atob('CAQ='), (ch) => ch.charCodeAt(0)))
  assert.deepEqual(real, { type: 4, client: {} })
  const winInfo = [['company_name', 'Google'], ['model_name', 'ChromeCDM'], ['architecture_name', 'x86-64'], ['platform_name', 'Windows'], ['widevine_cdm_version', '4.10.3112.0']]
  const clear = widevineMessage(licence(winInfo))
  assert.equal(clear.type, 1)
  assert.equal(clear.client.platform_name, 'Windows')
  assert.equal(protoFields(new Uint8Array([0x0a, 0x05, 0x01])), null, 'a length past the end')
  const probes = (w) => ({ ...CLEAN_PROBES, widevine: w })
  assert.equal(status(run(windows(), { probes: probes(real) }), 'widevine'), 'pass')
  assert.equal(status(run(windows(), { probes: probes(clear) }), 'widevine'), 'warn', 'clear licence request under Google Chrome: no VMP')
  const mac = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36'
  const asMac = set(set(windows(), 'platform.user_agent', mac), 'platform.navigator_platform', 'MacIntel')
  assert.equal(status(run(asMac, { probes: probes(clear) }), 'widevine'), 'fail', 'a Windows CDM under a Mac user agent')
  assert.equal(sig(run(windows(), { probes: CLEAN_PROBES }), 'widevine'), undefined, 'not read: no row')
})

test('UA-21, MED-7, HDR-5, HW-14, FNT-17 to FNT-19, AUD-6, SPK-10, RLM-6, CNV-4: real iPhones, Macs and phones', () => {
  // UA-21: Safari 26+ freezes iPhone OS 18_x; Chrome on iOS writes the real version
  assert.equal(status(run(iphone(IOS_SAFARI_UA)), 'ios_ua'), 'pass')
  assert.equal(status(run(iphone(CRIOS_UA)), 'ios_ua'), 'pass')
  assert.equal(status(run(iphone(IOS_SAFARI_UA.replace('18_7', '27_2'))), 'ios_ua'), 'fail', 'Safari 27 with an unfrozen version')
  assert.equal(status(run(iphone(CRIOS_UA.replace('27_2_1', '18_7'))), 'ios_ua'), 'warn', 'Chrome on iOS with Safari\'s frozen version')
  // MED-7: reduced from real Safari 27 answers
  const ans = (a, ms = false) => ({ audioSupport: a, videoSupport: a, mediaSourceSupport: ms, mediaRecorderSupport: false })
  const mime = (answers) => o('capabilities.mixvisit_mime', { hash: 'x', answers })
  const IOS_MIME = { 'audio/3gpp': ans('maybe'), 'video/quicktime': ans('maybe'), 'video/mp4; codecs="hvc1"': ans('probably'),
    'video/mp4; codecs="hev1"': ans(''), 'video/x-matroska': ans(''), 'video/ogg': ans('') }
  const MAC_MIME = { ...IOS_MIME, 'video/quicktime': ans('maybe', true), 'video/mp2t': ans('maybe', true), 'audio/ogg': ans('maybe', true), 'video/mp4; codecs="hev1"': ans('', true) }
  const mac = (obs) => run(obs, { probes: { ...CLEAN_PROBES, webp: false } })
  assert.equal(status(run([...iphone(IOS_SAFARI_UA), mime(IOS_MIME)]), 'media_types'), 'pass')
  assert.equal(status(run([...iphone(IOS_SAFARI_UA), mime({ ...IOS_MIME, 'video/mp4; codecs="hev1"': ans('probably'), 'audio/3gpp': ans('') })]), 'media_types'), 'warn', 'another media stack')
  assert.equal(status(run([...iphone(IOS_SAFARI_UA), mime({ ...IOS_MIME, 'video/quicktime': ans('maybe', true) })]), 'media_types'), 'warn', 'MediaSource on an iPhone')
  assert.equal(status(mac([...macSafari(), mime(MAC_MIME)]), 'media_types'), 'pass')
  assert.equal(status(mac([...macSafari(), mime({ ...MAC_MIME, 'video/mp2t': ans('maybe') })]), 'media_types'), 'warn', 'GStreamer MSE under a Mac')
  // HDR-5: fetch() header order
  const hdr = (...names) => o('browser.http_headers', { headers: names.map((n) => [n, 'x']) })
  assert.equal(status(run([...iphone(IOS_SAFARI_UA), hdr('cache-control', 'sec-fetch-dest')]), 'header_order'), 'pass')
  assert.equal(status(run([...iphone(IOS_SAFARI_UA), hdr('sec-fetch-dest', 'cache-control')]), 'header_order'), 'warn')
  assert.equal(status(run([...iphone(CRIOS_UA), hdr('sec-fetch-dest', 'cache-control')]), 'header_order'), 'pass')
  assert.equal(status(run([...iphone(CRIOS_UA), hdr('cache-control', 'sec-fetch-dest')]), 'header_order'), 'warn', 'iPhone Safari\'s order under Chrome on iOS')
  assert.equal(status(mac([...macSafari(), hdr('cache-control', 'sec-fetch-dest')]), 'header_order'), 'warn')
  // HW-14: JavaScriptCore's recursion depth
  const deep = (base, d) => set(base, 'cpu.js_engine', { ...JSC, recursion_depth: d })
  assert.equal(status(run(deep(iphone(IOS_SAFARI_UA), 9271)), 'js_stack'), 'pass')
  assert.equal(status(run(deep(iphone(IOS_SAFARI_UA), 9277)), 'js_stack'), 'pass', 'six frames apart (an LDS identity)')
  assert.equal(status(run(deep(iphone(IOS_SAFARI_UA), 9600)), 'js_stack'), 'info')
  assert.equal(status(run(deep(iphone(IOS_SAFARI_UA), 53232)), 'js_stack'), 'warn', 'a Mac\'s stack under an iPhone')
  assert.equal(sig(run(deep(windows(), 15000)), 'js_stack'), undefined, 'V8 is not compared')
  // FNT-17, FNT-18, FNT-19
  const IOS_SET = ['Helvetica Neue', 'Noto Sans Adlam', 'Noto Sans Armenian', 'Noto Sans Kannada', 'Noto Sans Myanmar', 'Carlito', 'Microsoft JhengHei', 'STIX Two Text', ...Array.from({ length: 90 }, (_, i) => `I${i}`)]
  const iosFonts = (ua, f) => run([...iphone(ua), o('fonts.families', f)])
  assert.equal(status(iosFonts(IOS_SAFARI_UA, IOS_SET), 'ua_fonts'), 'pass')
  assert.equal(status(iosFonts(IOS_SAFARI_UA, [...IOS_SET, 'Geneva', 'Monaco', 'Tahoma']), 'ua_fonts'), 'warn', 'a Mac\'s fonts')
  assert.equal(status(iosFonts(IOS_SAFARI_UA, IOS_SET.filter((f) => !/^Noto Sans/.test(f))), 'ua_fonts'), 'warn', 'iOS fonts missing')
  assert.equal(status(iosFonts(IOS_SAFARI_UA, [...IOS_SET, 'Kefa']), 'ua_fonts'), 'warn', 'Kefa on iOS 27')
  assert.equal(status(iosFonts(IOS_SAFARI_UA.replace('Version/27.2', 'Version/18.7.8'), [...IOS_SET, 'Kefa']), 'ua_fonts'), 'pass', 'iOS 18 had Kefa')
  const MAC_SET = ['Helvetica Neue', 'GB18030 Bitmap', ...Array.from({ length: 160 }, (_, i) => `M${i}`)]
  const macFonts = (f, n = FONT_CANDIDATES.length) => mac([...macSafari().filter((x) => x.category !== 'fonts'), o('fonts.families', f), o('fonts.candidates', n)])
  assert.equal(status(macFonts(MAC_SET), 'ua_fonts'), 'pass')
  assert.equal(status(macFonts(MAC_SET.filter((f) => f !== 'GB18030 Bitmap')), 'ua_fonts'), 'warn', 'no GB18030 Bitmap')
  assert.equal(status(macFonts(MAC_SET.filter((f) => f !== 'GB18030 Bitmap'), FONT_CANDIDATES.length - 1), 'ua_fonts'), 'pass', 'an older collector did not probe it')
  assert.equal(status(run(patch(windows(), 'fonts.families', (f) => [...f, 'Gulim', 'Dotum'])), 'ua_fonts'), 'warn', 'a Windows Server set')
  assert.equal(status(run(patch(windows(), 'fonts.families', (f) => [...f, 'Gulim', 'Mongolian Baiti'])), 'ua_fonts'), 'pass', 'Windows 11 with Korean fonts')
  // AUD-6: 44100 Hz on a phone, alone and beside an x86 platform
  assert.equal(status(run([...pixel(), o('audio.sample_rate', 44100)]), 'audio_rate'), 'info')
  assert.equal(status(run(set([...pixel(), o('audio.sample_rate', 44100)], 'platform.navigator_platform', 'Linux x86_64')), 'audio_rate'), 'warn')
  assert.equal(sig(run([...pixel(), o('audio.sample_rate', 48000)]), 'audio_rate'), undefined)
  // SPK-10: many voices on Android Chrome
  assert.equal(status(run([...pixel(), o('capabilities.speech_voices', Array.from({ length: 80 }, (_, i) => ({ name: `V${i}`, lang: 'as-IN' })))]), 'android_voices'), 'info')
  // RLM-6: frames' pointer, plugins and outer size
  const realms = (vals) => summarizeRealms(Object.fromEntries(Object.entries(vals).map(([r, v]) => [r, { flagged: {}, values: v }])))
  assert.equal(status(run(pixel(), { lies: realms({ top: { pointer: 'coarse' }, frame_sandbox: { pointer: 'fine' } }) }), 'realm_values'), 'fail')
  assert.equal(status(run(pixel(), { lies: realms({ top: { plugins: 0 }, frame: { plugins: 5 } }) }), 'realm_values'), 'fail')
  assert.equal(status(run(windows(), { lies: realms({ top: { 'screen.outer': '2095x1152' }, frame_sandbox: { 'screen.outer': '2560x1392' } }) }), 'realm_values'), 'warn')
  // CNV-4: a text-size setting scales every DOM text alike
  const geo = (g) => run(windows(), { probes: { ...CLEAN_PROBES, geometry: { ...CLEAN_PROBES.geometry, ...g } } })
  assert.equal(status(geo({ canvas_vs_dom: 18.4, text_scale: 0.88 }), 'text_geometry'), 'info', 'Dynamic Type or font scale')
  assert.equal(status(geo({ canvas_vs_dom: 2.1, text_scale: null }), 'text_geometry'), 'warn', 'one text only: another font or noise')
})

test('real devices, third batch: an iPad in desktop mode, a zoomed iPhone, Edge, native GLES (reduced copies)', () => {
  const realms = (vals, css = []) => summarizeRealms(Object.fromEntries(Object.entries(vals).map(([r, v]) => [r, { flagged: {}, values: v, ...(r === 'top' ? { cssMismatch: css } : {}) }])))
  // iPadOS Safari in desktop mode: Mac UA and MacIntel in windows, touch, workers "iPad" and the iPad UA, the screen
  // in portrait with the available area turned
  const IPAD_UA = 'Mozilla/5.0 (iPad; CPU OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148'
  const win = { 'navigator.platform': 'MacIntel', http: `user-agent: ${MAC_SAFARI_UA}` }
  const wrk = { 'navigator.platform': 'iPad', http: `user-agent: ${MAC_SAFARI_UA}` }
  const ipadRealms = realms({ top: { ...win, webgl: 'Apple GPU' }, frame: { ...win, webgl: 'Apple GPU' }, dedicated: { ...wrk, webgl: 'Apple GPU' },
    shared: { ...wrk, webgl: null, http: `user-agent: ${IPAD_UA}` }, service: { ...wrk, webgl: null } })
  const screen = (obs, w, h, aw, ah) => [...obs.filter((x) => !/^display\.(screen|avail)_(width|height)$/.test(`${x.category}.${x.name}`)),
    o('display.screen_width', w), o('display.screen_height', h), o('display.avail_width', aw), o('display.avail_height', ah)]
  const ipad = set(screen(macSafari(), 1024, 1366, 1366, 1024), 'browser.max_touch_points', 5)
  const a = run(ipad, { lies: ipadRealms, probes: { ...CLEAN_PROBES, webp: false } })
  assert.equal(status(a, 'realm_values'), 'info')
  assert.equal(status(a, 'screen'), 'info', 'the screen in portrait, the available area turned')
  assert.equal(status(a, 'device_mode'), 'info')
  const mac = run(set(screen(macSafari(), 1024, 1366, 1366, 1024), 'browser.max_touch_points', 0), { lies: ipadRealms, probes: { ...CLEAN_PROBES, webp: false } })
  assert.equal(status(mac, 'realm_values'), 'fail', 'a Mac user agent without touch cannot have iPad workers')
  assert.equal(status(mac, 'screen'), 'fail')
  assert.equal(sig(mac, 'device_mode'), undefined)
  // a zoomed-in iPhone: Safari's innerWidth (the visual viewport) 377 where CSS lays out 402; a script's innerWidth is
  // the same in the collection and the probe
  const zoomedPhone = (inner) => run([...iphone(IOS_SAFARI_UA), o('display.inner_width', inner)], { lies: realms({ top: {} }, ['(min-width: 376px) and (max-width: 378px)']) })
  assert.equal(status(zoomedPhone(402), 'css_js'), 'info')
  assert.equal(status(zoomedPhone(377), 'css_js'), 'fail', 'innerWidth set by a script')
  assert.equal(status(run(set(windows(), 'display.inner_width', 1920), { lies: realms({ top: {} }, ['(min-width: 1279px) and (max-width: 1281px)']) }), 'css_js'), 'fail')
  // real Edge formats Intl in its UI locale with the region; Chrome in its UI language
  const EDGE_UA = WIN_UA.replace('Safari/537.36', 'Safari/537.36 Edg/158.0.4370.45')
  const lang = (obs) => set(set(set(obs, 'browser.languages', ['cs', 'en']), 'browser.language', 'cs'), 'browser.locale', 'cs-CZ')
  assert.equal(status(run(lang(set(windows(), 'platform.user_agent', EDGE_UA))), 'languages'), 'pass')
  assert.equal(status(run(lang(windows())), 'languages'), 'warn')
  // getter cost: real Edge measured 12×, real Chrome up to 4.3×
  const cost = (ratio) => run(windows(), { probes: { ...CLEAN_PROBES, cost: { ...CLEAN_PROBES.cost, ratio } } })
  assert.equal(status(cost(12), 'getter_cost'), 'pass')
  assert.equal(status(cost(40), 'getter_cost'), 'warn')
  // native GLES on an Android phone answers per-format sample counts above MAX_SAMPLES; through ANGLE it cannot
  const gles = (renderer) => run(set(set(pixel(), 'gpu.webgl.unmasked_renderer', renderer), 'gpu.webgl2.samples', { RGBA8: [16, 8, 4] }))
  assert.equal(status(gles('Mali-G715'), 'gpu_caps'), 'info')
  assert.equal(status(gles('ANGLE (ARM, Mali-G715, OpenGL ES 3.2)'), 'gpu_caps'), 'fail')
})
