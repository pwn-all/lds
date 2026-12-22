// "Export for LDS" is the first run's lds.device-snapshot, unchanged; the submission wraps it as a capture run.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { ldsSnapshot, submission } from '../src/app/export.ts'

const snap = (n) => ({ format: 'lds.device-snapshot', schema_version: 1, collector_version: 'x', captured_at: '2026-12-02T00:00:00Z',
  device: { name: 'd', device_type: 'phone', platform: 'android', description: '' }, observations: [{ category: 'cpu', name: 'logical_processors', value: n }], benchmarks: [], errors: [] })

test('export for LDS is a copy of run 1', () => {
  const r = { docs: [snap(8), snap(9), snap(10)] }
  const out = ldsSnapshot(r)
  assert.deepEqual(out, r.docs[0])
  assert.notEqual(out, r.docs[0])
})

test('the submission is a capture run that LDS imports by its snapshot', () => {
  const r = { docs: [snap(8)], runs: { rows: [] }, analysis: { stableId: { id: 'example' } }, realms: [], lies: {}, mode: 'server', startedAt: '', finishedAt: '', server: null, serverError: '', stun: null, cdp: 0, exportNoise: null }
  const s = submission(r)
  assert.equal(s.snapshot.format, 'lds.device-snapshot')
  assert.equal(s.report.format, 'lds-capture.report')
  assert.deepEqual(s.report.runs.docs, [null]) // the snapshot, sent once; the server puts it back
  assert.equal(submission({ ...r, docs: [snap(8), snap(9)] }).report.runs.docs[1].observations[0].value, 9)
  assert.ok(r.docs[0])
  assert.equal(s.report.analysis.stableId.id, 'example')
})
