// Mode detection: static unless the page carries the server's meta tag; malformed values are dropped.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { detectMode } from '../src/app/mode.ts'

const docWith = (content) => ({ querySelector: () => (content === undefined ? null : { content }) })

test('no meta: static mode, no server', () => {
  assert.deepEqual(detectMode(docWith(undefined)), { mode: 'static', server: null })
})

test('the server meta: server mode with its echo, STUN, submit and p0f', () => {
  const m = detectMode(docWith(JSON.stringify({ echo: 'https://cap.example:8444/fp', stun: 'stun:cap.example:3478', submit: true, p0f: true })))
  assert.deepEqual(m, { mode: 'server', server: { echo: 'https://cap.example:8444/fp', stun: 'stun:cap.example:3478', submit: true, p0f: true, autosave: false } })
})

test('bad values are dropped, bad JSON stays static', () => {
  const m = detectMode(docWith(JSON.stringify({ echo: 'javascript:alert(1)', stun: 'stun:a b:1', submit: 'yes' })))
  assert.deepEqual(m.server, { echo: null, stun: null, submit: false, p0f: false, autosave: false })
  assert.equal(detectMode(docWith('{nope')).mode, 'static')
})
