// The once-per-capture part (src/core/collect/deep): its names, its documentation, what a failing probe leaves.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { repeatsFor } from '../src/core/bench/runner.ts'
import { CATALOG } from '../src/core/collect/catalog.ts'
import { collectDeep, deepProbes } from '../src/core/collect/deep/index.ts'
import { behaviour } from '../src/core/collect/deep/behaviour.js'
import { errorMessages } from '../src/core/collect/deep/messages.js'
import { coreTimes } from '../src/core/collect/deep/cpu.js'
import { readDevicesEarly, devicesBefore } from '../src/core/collect/deep/answers.js'
import { rtcCodecs, sentLines, statNumbers, statShape } from '../src/core/collect/deep/media.js'
import { framePacing } from '../src/core/collect/deep/timing.js'
import { fnv, guard, packed } from '../src/core/collect/deep/util.js'

const opts = { instructionSetUrl: '', headersUrl: '', camera: false }
const names = deepProbes(opts).map(([c, n]) => `${c}.${n}`)

test('deep names are new, unique and valid observation names', () => {
  assert.equal(new Set(names).size, names.length)
  const catalog = new Set(Object.entries(CATALOG).flatMap(([c, ns]) => ns.map((n) => `${c}.${n}`)))
  assert.deepEqual(names.filter((n) => catalog.has(n)), [])
  for (const n of names) assert.match(n, /^[a-z]+\.[a-z0-9_]{1,64}$/)
})

test('docs/DEEP.md lists every deep observation once, with whether it varies', () => {
  const text = readFileSync(new URL('../docs/DEEP.md', import.meta.url), 'utf8')
  const rows = [...text.matchAll(/^\| `([a-z]+\.[a-z_0-9]+)` \|.*\| (stable|varies) \|$/gm)]
  assert.deepEqual(rows.map((m) => m[1]).sort(), [...names].sort())
  const kind = Object.fromEntries(rows.map((m) => [m[1], m[2]]))
  for (const [c, n, p] of deepProbes(opts)) assert.equal(kind[`${c}.${n}`], p.method === 'measurement' ? 'varies' : 'stable', `${c}.${n}`)
})

test('a page opened again goes on after the measurement that closed it', async () => {
  const at = names.indexOf('capabilities.web_crypto')
  const had = names.slice(0, at + 1).map((k, i) => {
    const [category, name] = k.split('.')
    return { category, name, source: '', method: 'measurement', note: i === at ? 'closed' : '', status: i === at ? 'error' : 'available', value: i === at ? null : i }
  })
  const log = []
  const out = await collectDeep(opts, () => {}, { start: async (c, n) => void log.push(`${c}.${n}`), done: async (o) => void log.push(o) }, had)
  assert.deepEqual(out.map((o) => `${o.category}.${o.name}`), names)
  assert.deepEqual(out.slice(0, at).map((o) => o.value), [...Array(at).keys()])
  assert.deepEqual([out[at].status, out[at].note, out[at].value], ['error', 'closed', null])
  assert.ok(out.every((o) => o.source)) // the catalogue's, a dead page could not say
  const rest = names.slice(at + 1)
  assert.deepEqual(log.filter((x) => typeof x === 'string'), rest)
  // each value is written down before the next one starts, one that is read twice after its first reading too
  const kept = log.filter((x, i) => typeof x !== 'string' && typeof (log[i + 1] ?? '') === 'string')
  assert.deepEqual(kept, out.slice(at + 1))
  const twice = kept.filter((o) => o.note?.startsWith('read twice')).length
  assert.ok(twice > 0 && log.length === 2 * rest.length + twice)
})

test('without a browser every probe still gives its observation, none throws', async () => {
  const seen = []
  const out = await collectDeep(opts, (label, share) => seen.push([label, share]))
  assert.deepEqual(out.map((o) => `${o.category}.${o.name}`), names)
  assert.ok(seen.every(([, s]) => s >= 0 && s < 1))
  for (const o of out) if (o.status !== 'available') assert.equal(o.value, null, o.name)
  const bits = out.find((o) => o.name === 'math_bits')
  assert.deepEqual([bits.status, bits.note], ['available', 'read twice: the same'])
  assert.equal(Buffer.from(bits.value.sin, 'base64').length, 64 * 4)
})

test('the refresh rate comes from the whole span: 60 Hz on a clock of whole milliseconds', async () => {
  let n = 0
  const real = { raf: globalThis.requestAnimationFrame }
  // frame k at floor(k * 1000 / 60) ms, one frame dropped
  globalThis.requestAnimationFrame = (f) => setImmediate(() => { n += n === 40 ? 2 : 1; f(Math.floor((n * 1000) / 60)) })
  try {
    const r = await framePacing(90)
    assert.ok(Math.abs(r.hz - 60) < 0.05, String(r.hz))
    assert.equal(r.dt.length, 90)
    assert.ok(Math.abs(r.hz_median - 60) > 1) // what a median of such intervals says
    assert.equal(r.complete, true)
  } finally {
    globalThis.requestAnimationFrame = real.raf
  }
})

test('a platform answer that hangs, throws or is missing costs only itself', async (t) => {
  Object.assign(globalThis, { KeyboardEvent: class { constructor(_, o) { this.o = o } getModifierState() { return !!this.o.metaKey } }, PaymentRequest: { securePaymentConfirmationAvailability: () => new Promise(() => {}) } })
  t.after(() => { delete globalThis.KeyboardEvent; delete globalThis.PaymentRequest })
  const real = globalThis.setTimeout
  const clock = t.mock.method(globalThis, 'setTimeout', (f, ms) => real(f, ms / 100))
  const out = await behaviour()
  clock.mock.restore()
  assert.deepEqual([out.accel_key, out.blob_native_ending], [['metaKey'], 1])
  assert.deepEqual(out.payment_confirmation, { error: 'Error: timeout' })
  assert.match(out.focus_ring.error, /^ReferenceError/)
  const text = readFileSync(new URL('../docs/DEEP.md', import.meta.url), 'utf8')
  assert.match(text, new RegExp(`\\| ${Object.keys(out).length} one-line answers`))
})

test('a failure is told by its name and text, without this server\'s name; one that is missing costs only itself', async (t) => {
  const at = { protocol: 'https:', origin: 'https://a.test:8443', host: 'a.test:8443', hostname: 'a.test', href: 'https://a.test:8443/' }
  const real = { fetch: globalThis.fetch, setTimeout: globalThis.setTimeout, location: globalThis.location }
  globalThis.location = at
  globalThis.fetch = async (url) => { throw new TypeError(`no answer from ${url} (${at.origin}, ${at.hostname})`) }
  t.after(() => Object.assign(globalThis, real))
  const clock = t.mock.method(globalThis, 'setTimeout', (f, ms) => real.setTimeout(f, ms / 100))
  const out = await errorMessages()
  clock.mock.restore()
  assert.deepEqual(Object.keys(out), ['network', 'media', 'system', 'graphics'])
  assert.deepEqual(out.network.fetch_closed, ['TypeError', 'no answer from https://HOST:10099/ (ORIGIN, HOST)'])
  assert.equal(out.network.body_not_json[0], 'SyntaxError')
  assert.match(out.network.webtransport.error, /WebTransport/)
  assert.match(out.graphics.webgpu.error, /Error/)
  assert.ok(!JSON.stringify(out).includes('a.test'))
  const text = readFileSync(new URL('../docs/DEEP.md', import.meta.url), 'utf8')
  assert.match(text, new RegExp(`texts of ${Object.values(out).reduce((n, g) => n + Object.keys(g).length, 0)} failures`))
})

test('a benchmark sample repeats its work only on a coarse clock', () => {
  assert.equal(repeatsFor(0.1, 2), 1) // Chromium: 100 us steps
  assert.equal(repeatsFor(1, 5), 8)
  assert.equal(repeatsFor(1, 0), 64)
  assert.equal(repeatsFor(1, 120), 1)
})

test('helpers: FNV-1a, a deadline, gzip that reads back', async () => {
  assert.equal(fnv('a'), 'e40c292c')
  assert.deepEqual(await guard(() => new Promise(() => {}), 20), { error: 'Error: timeout' })
  const z = await packed('x'.repeat(5000))
  const { gunzipSync } = await import('node:zlib')
  assert.equal(gunzipSync(Buffer.from(z.gzip, 'base64')).toString(), 'x'.repeat(5000))
})

test('a page hidden in the middle of the frames leaves a sample that no longer changes', async (t) => {
  let asked = 0, cancelled = 0
  let pending
  Object.assign(globalThis, { requestAnimationFrame: (f) => { asked++; if (asked <= 12) setImmediate(() => f(asked * 16.7)); else pending = f; return asked },
    cancelAnimationFrame: () => { cancelled++; pending = null } })
  t.after(() => { delete globalThis.requestAnimationFrame; delete globalThis.cancelAnimationFrame })
  const real = globalThis.setTimeout
  const clock = t.mock.method(globalThis, 'setTimeout', (f, ms) => real(f, ms / 100))
  const r = await framePacing(90)
  clock.mock.restore()
  assert.deepEqual([r.complete, r.late.length, cancelled, pending], [false, 12, 1, null])
})

test('a worker that gives no time ends the core measurement instead of growing its work', async (t) => {
  const posted = []
  let ended = 0
  globalThis.Worker = class {
    postMessage(m) { posted.push(m[0]); queueMicrotask(() => this.onerror()) }
    terminate() { ended++ }
  }
  t.after(() => { delete globalThis.Worker })
  const r = await coreTimes()
  assert.match(r.error, /gave no time/)
  assert.equal(Math.max(...posted), 1e5)
  assert.ok(ended >= 12)
})

test('a device list that never comes, or fails, is an error of its own and not the end of the capture', async (t) => {
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { mediaDevices: { enumerateDevices: () => new Promise(() => {}) } } })
  const real = globalThis.setTimeout
  const clock = t.mock.method(globalThis, 'setTimeout', (f, ms) => real(f, ms / 100))
  await readDevicesEarly() // answers, never rejects
  clock.mock.restore()
  assert.match((await devicesBefore()).error, /timeout/)
})

test('the codec names never ask for the camera by themselves', async (t) => {
  let asked = 0
  Object.assign(globalThis, { RTCPeerConnection: class {}, HTMLCanvasElement: class { captureStream() {} } })
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { mediaDevices: { getUserMedia: async () => { asked++; throw new Error('no') } } } })
  t.after(() => { delete globalThis.RTCPeerConnection; delete globalThis.HTMLCanvasElement })
  assert.equal(await rtcCodecs(false), null)
  assert.equal(asked, 0)
})

test('the lines of sent streams keep their pattern and lose their ids', () => {
  const names = new Map()
  const sdp = (a, b) =>
    ['v=0', 'a=msid-semantic: WMS st-1', 'm=video 9 UDP/TLS/RTP/SAVPF 96', 'a=ice-pwd:secret', 'a=msid:st-1 tr-1', 'a=msid:- tr-2',
      `a=ssrc-group:FID ${a} ${b}`, `a=ssrc:${a} cname:abcdefghijklmnop`, `a=ssrc:${a} msid:st-1 tr-1`, `a=ssrc:${b} cname:abcdefghijklmnop`, ''].join('\r\n')
  const want = (a, b) => ['a=msid-semantic: WMS stream1', 'm=video', 'a=msid:stream1 track1', 'a=msid:- track2', `a=ssrc-group:FID ${a} ${b}`,
    `a=ssrc:${a} cname:cname1 of 16`, `a=ssrc:${a} msid:stream1 track1`, `a=ssrc:${b} cname:cname1 of 16`]
  assert.deepEqual(sentLines(sdp(11, 22), names), want('ssrc1', 'ssrc2'))
  assert.deepEqual(sentLines(sdp(33, 22), names), want('ssrc3', 'ssrc2'))
})

test('statistics keep their members and order, and neither an address nor an id', () => {
  const report = new Map([
    ['L', { id: 'IabcdEFGH', type: 'local-candidate', address: '192.0.2.7', port: 5000, candidateType: 'host', usernameFragment: 'abcd' }],
    ['T', { id: 'T01', type: 'transport', dtlsState: 'connected', bytesSent: 5, selectedCandidatePairId: 'CPabcd' }],
    ['O', { id: 'OT01V123', type: 'outbound-rtp', kind: 'video', ssrc: 123, totalEncodeTime: 0.5, qualityLimitationDurations: { none: 1, cpu: 0 }, active: true }],
  ])
  assert.deepEqual(statShape(report), [
    ['local-candidate', { id: 'Ia+7', type: 'local-candidate', address: 'string of 9', port: 'int', candidateType: 'host', usernameFragment: 'string of 4' }],
    ['transport', { id: 'T0+1', type: 'transport', dtlsState: 'connected', bytesSent: 'int', selectedCandidatePairId: 'CP+4' }],
    ['outbound-rtp:video', { id: 'OT+6', type: 'outbound-rtp', kind: 'video', ssrc: 'int', totalEncodeTime: 'float', qualityLimitationDurations: ['none', 'cpu'], active: true }],
  ])
})

test('the numbers of a call are averages of what its report has, and null for the rest', () => {
  const report = new Map(
    [
      { id: 'COT01_96', type: 'codec', mimeType: 'video/H264' },
      { id: 'OT01V1', type: 'outbound-rtp', kind: 'video', codecId: 'COT01_96', framesEncoded: 40, keyFramesEncoded: 1, qpSum: 900, bytesSent: 50000, totalEncodeTime: 0.1, targetBitrate: 600000, framesPerSecond: 25 },
      { id: 'IT01V2', type: 'inbound-rtp', kind: 'video', framesDecoded: 30, keyFramesDecoded: 1, packetsLost: 0, firCount: 0, pliCount: 1, totalDecodeTime: 0.03, jitterBufferDelay: 0.6, jitterBufferTargetDelay: 0.9, jitterBufferMinimumDelay: 0.9, jitterBufferEmittedCount: 30 },
    ].map((s) => [s.id, s]),
  )
  const none = [null, null, null]
  assert.deepEqual(statNumbers(report), {
    codec: 'video/H264',
    sent: { frames: 40, keys: 1, qp: 22.5, bytes: 1250, encode: 2.5, target: 600000, fps: 25 },
    audio_target: null,
    video: { delay: [20, 30, 30], lost: 0, frames: 30, keys: 1, qp: null, decode: 1, asked: [0, 1, null] },
    audio: { delay: none, lost: null },
  })
  assert.deepEqual(statNumbers(new Map()), {
    codec: null,
    sent: { frames: null, keys: null, qp: null, bytes: null, encode: null, target: null, fps: null },
    audio_target: null,
    video: { delay: none, lost: null, frames: null, keys: null, qp: null, decode: null, asked: none },
    audio: { delay: none, lost: null },
  })
})
