// observe() (collect/catalog.ts): every probe gives one observation, whatever it does: a value, nothing, a throw or
// no answer in time, each with the status Device Lab reads (only "available" and "user_declared" carry a value).
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { none, observe, ok, probe } from '../src/core/collect/catalog.ts'

test('a probe that never answers is an error after its timeout, not a lost observation', async () => {
  const o = await observe('cpu', 'math', probe('Math', () => new Promise(() => {}), 'measurement', 50))
  assert.deepEqual(o, { category: 'cpu', name: 'math', value: null, status: 'error', source: 'Math', method: 'measurement',
    note: 'Error: timed out after 50 ms' })
})

test('values, undefined, null, readings and throws map to their statuses', async () => {
  const run = (read) => observe('browser', 'language', probe('navigator.language', read))
  assert.deepEqual(await run(() => 'de-DE'), { category: 'browser', name: 'language', value: 'de-DE', status: 'available',
    source: 'navigator.language', method: 'api', note: '' })
  assert.equal((await run(() => undefined)).status, 'unsupported')
  assert.equal((await run(() => null)).status, 'unavailable')
  assert.equal((await run(async () => 0)).value, 0) // a falsy value is a value
  const reading = await run(() => ok(1.5, 'measured', 'performance.now()', 'measurement'))
  assert.deepEqual([reading.value, reading.status, reading.note, reading.source, reading.method], [1.5, 'available', 'measured', 'performance.now()', 'measurement'])
  const denied = await run(() => none('denied', 'refused'))
  assert.deepEqual([denied.value, denied.status, denied.note], [null, 'denied', 'refused'])
  const thrown = await run(() => { throw new TypeError('x'.repeat(600)) })
  assert.equal(thrown.status, 'error')
  assert.equal(thrown.note.length, 500) // the backend's Observation.note limit
})

test('a thrown value with no string conversion stays inside its probe', async () => {
  const o = await observe('render', 'form_controls', probe('frame', () => { throw Object.create(null) }))
  assert.deepEqual(o, { category: 'render', name: 'form_controls', value: null, status: 'error', source: 'frame',
    method: 'api', note: 'Could not describe the thrown value' })
})
