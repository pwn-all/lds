// A page that dies in the hardware detail: what is kept in the browser and what the page opened again finds.
import assert from 'node:assert/strict'
import { beforeEach, test } from 'node:test'
import { beginLog, pendingLog } from '../src/app/resume.ts'
import { mediaGrid } from '../src/core/collect/deep/media.js'

/** The little of IndexedDB that the log uses: one store, writes applied when their transaction completes. */
let rows
const later = (o, v) => (setImmediate(() => { o.result = v; o.onsuccess?.() }), o)
globalThis.indexedDB = {
  open: () => {
    const db = {
      createObjectStore: () => {}, close() {},
      transaction(_, mode) {
        const t = {}, sorted = () => [...rows].sort(([a], [b]) => (a < b ? -1 : 1))
        t.objectStore = () => ({
          put: (v, k) => rows.set(k, structuredClone(v)), delete: (k) => rows.delete(k), clear: () => rows.clear(),
          getAllKeys: () => later({}, sorted().map(([k]) => k)), getAll: () => later({}, sorted().map(([, v]) => v)),
        })
        if (mode === 'readwrite') setImmediate(() => t.oncomplete?.())
        return t
      },
    }
    return later({ result: db }, db)
  },
}
const base = { result: { docs: [{ observations: [] }], startedAt: 'x' }, camera: true, kept: { capture: 'c', last: '1', stage: 'runs', complete: false } }
const value = (name, v) => ({ category: 'cpu', name, value: v, status: 'available', source: 's', method: 'api', note: '' })
beforeEach(() => {
  rows = new Map()
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: {} })
})

test('the page opened again finds the capture, its values and the measurement that ended it', async () => {
  const log = await beginLog(base)
  await log.start('cpu', 'timers')
  await log.done(value('timers', 1))
  await log.start('capabilities', 'web_crypto') // and the page dies
  const { pending } = await pendingLog()
  assert.deepEqual([pending.result, pending.camera, pending.kept], [base.result, true, base.kept])
  const by = Object.fromEntries(pending.observations.map((o) => [o.name, o]))
  assert.deepEqual(Object.keys(by).sort(), ['timers', 'web_crypto'])
  assert.deepEqual([by.timers.value, by.web_crypto.status, by.web_crypto.value], [1, 'error', null])
  // it dies again in the next one: both names are known
  const { log: second } = await pendingLog()
  await second.start('capabilities', 'quirks')
  const errors = (await pendingLog()).pending.observations.filter((o) => o.status === 'error').map((o) => o.name)
  assert.deepEqual(errors.sort(), ['quirks', 'web_crypto'])
})

/** One page's codec table, on a phone that ends the page at the first question of `deadly`: what stays on disk then. */
async function gridPage(log, deadly) {
  let disk = null
  const at = (key) => { if (deadly?.(key)) disk ??= structuredClone(rows) }
  const info = (kind) => async ({ type, video }) => (at(`${kind}/${type}/${video.contentType}/${video.width}`), { supported: true, smooth: true, powerEfficient: false })
  navigator.mediaCapabilities = { decodingInfo: info('decode'), encodingInfo: info('encode') }
  globalThis.VideoDecoder = Object.assign(() => {}, { isConfigSupported: async () => ({ supported: true }) })
  globalThis.VideoEncoder = Object.assign(() => {}, {
    isConfigSupported: async (c) => (asks.push(`${c.codec} ${c.width}x${c.framerate}`), at(`hw_encode/${c.codec}/${c.width}`), { supported: c.width < 7000 }),
  })
  const asks = []
  await log.start('capabilities', 'media_grid')
  const grid = await mediaGrid(log.parts)
  if (disk) rows = disk
  return { grid: disk ? null : grid, asks }
}

test('the codec table goes on after the question that ended the page', async () => {
  const log = await beginLog(base)
  await log.done(value('timers', 1))
  const av1 = (key) => key.startsWith('hw_encode/av01') && key.endsWith('/3840')
  assert.equal((await gridPage(log, av1)).grid, null)
  const second = await pendingLog()
  assert.deepEqual(second.pending.observations.map((o) => o.name), ['timers']) // the table is not given up
  assert.deepEqual(second.log.parts.died, ['hw_encode/av1/3'])
  const { grid, asks } = await gridPage(second.log, av1)
  assert.deepEqual(grid.ended_page, ['hw_encode/av1/3'])
  assert.deepEqual([grid.hw_encode.h264, grid.hw_encode.av1, grid.hw_encode.av1_10, grid.hw_decode.av1], ['11111100', '111!!!!!', '111!!!!!', '11111111'])
  assert.equal(grid.decode.vvc, Array(8).fill('sS').join(' '))
  assert.ok(!asks.some((a) => a.startsWith('avc1') || a.includes('3840'))) // nothing twice, nothing as heavy again
  await second.log.done({ ...value('media_grid', grid), category: 'capabilities' })
  assert.ok(!rows.has('parts') && !rows.has('step'))
})

test('a page that every codec question ends is given its table at the fourth try', async () => {
  let log = await beginLog(base)
  const encode = (key) => key.startsWith('encode/') || key.startsWith('hw_encode/')
  for (const died of [1, 2, 3]) {
    assert.equal((await gridPage(log, encode)).grid, null)
    log = (await pendingLog()).log
    assert.equal(log.parts.died.length, died)
  }
  const { grid, asks } = await gridPage(log, encode)
  assert.deepEqual([asks, grid.ended_page.length], [[], 3])
  assert.match(grid.decode.h264, /^sS/)
  assert.match(grid.encode_record.h264, /^!/)
})

test('nothing stays in the browser after the capture, and an old one is not taken up', async () => {
  const log = await beginLog(base)
  await log.done(value('timers', 1))
  await log.clear()
  assert.equal(rows.size, 0)
  assert.equal(await pendingLog(), null)
  await beginLog(base)
  rows.get('base').at -= 16 * 60000
  assert.equal(await pendingLog(), null)
  assert.equal(rows.size, 0)
})

test('another tab that still measures keeps its capture', async () => {
  let held = null
  navigator.locks = {
    request: (_, { signal }, f) => held
      ? new Promise((_, no) => signal.addEventListener('abort', () => no(signal.reason)))
      : (held = f()),
  }
  await beginLog(base)
  assert.equal(await beginLog({ ...base, camera: false }), null)
  assert.equal(await pendingLog(), null)
  assert.equal(rows.get('base').camera, true)
})

test('a browser that keeps nothing captures as before', async () => {
  const { open } = indexedDB
  indexedDB.open = () => { throw new DOMException('no storage', 'SecurityError') }
  try {
    assert.deepEqual([await beginLog(base), await pendingLog()], [null, null])
  } finally {
    indexedDB.open = open
  }
})
