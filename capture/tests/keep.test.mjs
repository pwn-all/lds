// The autosave page's saves: a lost answer, a slow link, a refusal, a second capture on the same page.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { submissionBody } from '../src/app/export.ts'
import { keep, newKept } from '../src/app/keep.ts'

const faces = (list) => ({ category: 'fonts', name: 'faces', status: 'available', value: list, note: '' })
const doc = (n, list) => ({ format: 'lds.device-snapshot', observations: [{ category: 'cpu', name: 'timers', value: n }, ...(list ? [faces(list)] : [])] })
const result = (...docs) => ({ docs, runs: { rows: [], noise: ['x'] } })

/** The server's answers in order (a status, or an Error for no answer), and what was sent; waits pass at once. */
function wire(t, answers) {
  const sent = []
  t.mock.method(globalThis, 'fetch', async (_, { body }) => {
    sent.push(JSON.parse(body))
    const a = answers.shift()
    if (a instanceof Error) throw a
    if (typeof a === 'object') return a
    return { status: a, json: async () => ({ id: `run-${sent.length}` }) }
  })
  const real = globalThis.setTimeout
  t.mock.method(globalThis, 'setTimeout', (f, ms) => real(f, ms > 200000 ? ms : 0))
  return sent
}

test('the complete capture is sent again until the server has it, under one id', async (t) => {
  const sent = wire(t, [201, new Error('network'), 503, 201])
  const kept = newKept(), said = []
  await keep(result(doc(1), doc(2)), 'runs', kept, (s) => said.push(s))
  assert.match(said.at(-1), /three runs are saved.*keep this page open/)
  await keep(result(doc(1), doc(2)), 'complete', kept, (s) => said.push(s))
  assert.deepEqual(sent.map((s) => s.stage), ['runs', 'complete', 'complete', 'complete'])
  assert.equal(new Set(sent.map((s) => s.capture)).size, 1)
  assert.equal(sent[3].replaces, 'run-1')
  assert.match(said.at(-1), /You can close/)
  assert.ok(kept.complete)
  assert.notEqual(newKept().capture, kept.capture)
})

test('a refusal is said once and not tried again', async (t) => {
  const sent = wire(t, [413])
  const said = []
  await keep(result(doc(1)), 'complete', newKept(), (s) => said.push(s))
  assert.equal(sent.length, 1)
  assert.deepEqual(said, ['Not saved: HTTP 413.'])
})

test('a capture that cannot be written down does not end the capture', async (t) => {
  const sent = wire(t, [])
  const said = []
  await keep(result({ observations: [{ category: 'cpu', name: 'x', value: 1n }] }), 'runs', newKept(), (s) => said.push(s))
  assert.equal(sent.length, 0)
  assert.match(said[0], /^Not saved: /)
})

test('a slow first save holds the hardware detail only for a while, and says nothing after the next one', async (t) => {
  let answer
  const slow = new Promise((ok) => (answer = ok))
  const real = globalThis.fetch
  const kept = newKept(), said = []
  let calls = 0
  globalThis.fetch = () => (calls++ ? Promise.resolve({ status: 201, json: async () => ({ id: 'b' }) }) : slow)
  t.after(() => { globalThis.fetch = real })
  const timers = globalThis.setTimeout
  const clock = t.mock.method(globalThis, 'setTimeout', (f, ms) => timers(f, ms === 30000 ? 0 : ms))
  await keep(result(doc(1)), 'runs', kept, (s) => said.push(s)) // returns although nothing was answered
  await keep(result(doc(1)), 'complete', kept, (s) => said.push(s))
  clock.mock.restore()
  answer({ status: 201, json: async () => ({ id: 'a' }) })
  await new Promise(setImmediate)
  assert.equal(said.length, 1)
  assert.match(said[0], /You can close/)
  assert.equal(kept.last, 'b') // not the earlier stage's, which answered last
})

test('the same installed fonts are sent once, and a body over the limit goes without the later runs', () => {
  const list = ['Arial', 'Verdana'], r = result(doc(1, list), doc(2, list), doc(3, ['Arial']))
  const whole = JSON.parse(submissionBody(r))
  assert.deepEqual(whole.snapshot.observations[1].value, list)
  assert.equal(whole.report.runs.docs[1].observations[1].value, null)
  assert.match(whole.report.runs.docs[1].observations[1].note, /same list/)
  assert.deepEqual(whole.report.runs.docs[2].observations[1].value, ['Arial'])
  const small = JSON.parse(submissionBody(r, { stage: 'complete' }, 100))
  assert.deepEqual(small.report.runs.docs, [null])
  assert.ok(small.report.runs.left_out && small.stage === 'complete')
  assert.match(small.snapshot.observations[1].note, /too large to send: 2 fonts/)
  const one = submissionBody(r, {}, whole && JSON.stringify(whole).length - 1)
  assert.deepEqual([JSON.parse(one).report.runs.docs, JSON.parse(one).snapshot.observations[1].value], [[null], list])
  assert.deepEqual(r.docs[1].observations[1].value, list) // the page's own copy is whole
})
