// The three-run statistics: Device Lab's formulas, flattening, and noise against measurements.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { fillFromLaterRuns, flatten, numStats, summarize } from '../src/app/runs.ts'

const obs = (category, name, value, method = 'api') => ({ category, name, value, status: 'available', source: '', method, note: '' })
const doc = (observations, benchmarks = []) => ({ observations, benchmarks })

test('AVG is the mean, ± the farther Tukey fence from it, as Device Lab computes', () => {
  const s = numStats([10, 12, 14])
  assert.equal(s.avg, 12)
  assert.equal(s.median, 12)
  // Q1 = 11, Q3 = 13 (linear interpolation), IQR = 2: fences 8 and 16, both 4 from the mean
  assert.equal(s.threshold, 4)
  assert.equal(numStats([100, 101, 102]).stability, 'stable')
  const wide = numStats([10, 20, 30])
  assert.equal(wide.stability, 'unstable')
  assert.ok(Math.abs(wide.cv - 0.5) < 1e-12)
  assert.equal(numStats([0.1, 0.1, 0.1]).threshold, 0) // equal readings: exactly 0
})

test('cv 0.1667 counts as unstable (Device Lab: cv > 0.15)', () => {
  assert.equal(numStats([10, 12, 14]).cv > 0.15, true)
})

test('flatten walks objects and short arrays, and hashes long ones', () => {
  const m = flatten({ a: 1, b: [true, 'x'], c: { d: null }, e: [], long: Array.from({ length: 65 }, (_, i) => i) }, 'k', new Map())
  assert.deepEqual([...m.keys()], ['k.a', 'k.b[0]', 'k.b[1]', 'k.c.d', 'k.e', 'k.long'])
  assert.match(String(m.get('k.long')), /^\[65\] [0-9a-f]{14}$/)
})

test('a deterministic value that changes is noise; a measurement that varies is not', () => {
  const runs = [
    doc([obs('render', 'canvas_text', { hash: 'a' }), obs('display', 'refresh_rate_hz', 60, 'measurement'), obs('cpu', 'logical_processors', 8)]),
    doc([obs('render', 'canvas_text', { hash: 'b' }), obs('display', 'refresh_rate_hz', 59.9, 'measurement'), obs('cpu', 'logical_processors', 8)]),
    doc([obs('render', 'canvas_text', { hash: 'c' }), obs('display', 'refresh_rate_hz', 60.1, 'measurement'), obs('cpu', 'logical_processors', 8)]),
  ]
  const s = summarize(runs)
  assert.deepEqual(s.noise, ['render.canvas_text'])
  assert.deepEqual(s.varying, ['display.refresh_rate_hz'])
  const hz = s.rows.find((r) => r.path === 'display.refresh_rate_hz')
  assert.ok(Math.abs(hz.numeric.avg - 60) < 1e-9)
  assert.equal(s.rows.find((r) => r.path === 'cpu.logical_processors').changed, false)
})

test('timings inside an API value vary without counting as noise; status changes are listed', () => {
  const runs = [
    doc([obs('browser', 'worker_scopes', { dedicated: { status: 'ok', ms: 12 } })]),
    doc([obs('browser', 'worker_scopes', { dedicated: { status: 'ok', ms: 30 } })]),
    doc([{ ...obs('browser', 'worker_scopes', null), status: 'error' }]),
  ]
  const s = summarize(runs)
  assert.deepEqual(s.statusChanged, ['browser.worker_scopes'])
  assert.ok(s.rows.find((r) => r.path === 'browser.worker_scopes.dedicated.ms').expected)
})

test('the list of screens, allowed between two runs, is no noise; another list is', () => {
  const none = doc([{ ...obs('display', 'screens', null), status: 'unavailable' }])
  const list = (n) => doc([obs('display', 'screens', [{ label: n }])])
  assert.deepEqual(summarize([none, list('a'), list('a')]).noise, [])
  assert.deepEqual(summarize([list('a'), list('b'), list('b')]).noise, ['display.screens'])
})

test('benchmark medians get AVG ± threshold', () => {
  const b = (m) => [{ name: 'cpu.int_arith', stats: { median: m } }]
  const s = summarize([doc([], b(10)), doc([], b(11)), doc([], b(12))])
  const r = s.rows.find((x) => x.path === 'bench.cpu.int_arith.median')
  assert.equal(r.numeric.avg, 11)
  assert.equal(r.expected, true)
})

test('a reading that needed a touch comes from the first later run that has it', () => {
  const missing = (category, name) => ({ ...obs(category, name, null), status: 'unavailable', note: 'nobody pressed the page before the scan' })
  const still = { motion: { events: 0 } }
  const moving = { motion: { events: 60 } }
  const docs = [
    doc([missing('browser', 'tap'), obs('capabilities', 'sensors', still), missing('capabilities', 'wheel'), missing('cpu', 'model')]),
    doc([missing('browser', 'tap'), obs('capabilities', 'sensors', moving), missing('capabilities', 'wheel'), obs('cpu', 'model', 'x')]),
    doc([obs('browser', 'tap', { width: 23 }), obs('capabilities', 'sensors', still), missing('capabilities', 'wheel'), obs('cpu', 'model', 'x')]),
  ]
  fillFromLaterRuns(docs)
  const [tap, sensors, wheel, model] = docs[0].observations
  assert.deepEqual([tap.status, tap.value, tap.note], ['available', { width: 23 }, 'read in run 3, after the first touch'])
  assert.deepEqual([sensors.value, sensors.note], [moving, 'read in run 2, after the first touch'])
  assert.equal(wheel.status, 'unavailable') // no run had it
  assert.equal(model.status, 'unavailable') // not a gesture's: a difference between runs stays visible
})
