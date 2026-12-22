// What the capture's session keeps when a part of it comes late or not at all.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { CATALOG } from '../src/core/collect/catalog.ts'

globalThis.window ??= globalThis
globalThis.addEventListener ??= () => {} // the audio probes listen for the first tap at load
const { withLocalFonts } = await import('../src/app/session.ts')

const o = (category, name) => ({ category, name, source: '', method: 'api', status: 'available', note: '', value: 1 })

test('fonts allowed after the runs replace the font list and leave the hardware detail', async () => {
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { userAgent: '', maxTouchPoints: 0 } })
  const deep = ['metrics', 'languages', 'hyphenation']
  const doc = { observations: [...CATALOG.fonts, ...deep].map((n) => o('fonts', n)).concat(o('cpu', 'timers')), benchmarks: [], errors: [] }
  const runs = { runs: 1, rows: [], statusChanged: [] }
  const lies = { realms: {}, lies: [], differs: {}, css: [], answered: 0 }
  const r = await withLocalFonts({ docs: [doc], realms: [], runs, lies, server: null, stun: null, cdp: 0, exportNoise: { canvas: null, audio: null }, probes: {}, parallel: null }, Promise.resolve([]))
  const names = r.docs[0].observations.map((x) => `${x.category}.${x.name}`)
  assert.equal(new Set(names).size, names.length)
  assert.deepEqual([...names].sort(), doc.observations.map((x) => `${x.category}.${x.name}`).sort())
  assert.ok(deep.every((n) => r.docs[0].observations.find((x) => x.name === n).value === 1))
})

test('a WebRTC agent that stalls before the camera request is an error of that run, never a reading made after it', async (t) => {
  let made = 0, closed = 0
  globalThis.RTCPeerConnection = class {
    iceGatheringState = 'new'
    constructor() { this.n = made++ }
    createDataChannel() {}
    createOffer() { return this.n === 1 ? new Promise(() => {}) : Promise.resolve({}) }
    async setLocalDescription() {
      this.onicecandidate({ candidate: { candidate: 'candidate:1 1 udp 1 x.local 5000 typ host' } })
      setImmediate(() => { this.iceGatheringState = 'complete'; this.onicegatheringstatechange?.() })
    }
    close() { closed++ }
  }
  t.after(() => { delete globalThis.RTCPeerConnection })
  const { probes, readIceEarly } = await import('../src/core/collect/capabilities.ts')
  const real = globalThis.setTimeout
  const clock = t.mock.method(globalThis, 'setTimeout', (f, ms) => real(f, ms / 100))
  await readIceEarly(3)
  clock.mock.restore()
  const read = async () => probes().webrtc_ice.read()
  const got = [await read(), await read(), await read()]
  assert.deepEqual(got.map((g) => g.status), ['available', 'error', 'available'])
  assert.deepEqual([made, closed], [3, 3])
})
