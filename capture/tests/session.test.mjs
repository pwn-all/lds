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
