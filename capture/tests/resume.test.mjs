// A page that dies in the hardware detail: what is kept in the browser and what the page opened again finds.
import assert from 'node:assert/strict'
import { beforeEach, test } from 'node:test'
import { beginLog, pendingLog } from '../src/app/resume.ts'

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
