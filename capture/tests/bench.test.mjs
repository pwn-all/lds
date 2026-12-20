// runtime.dom's result check (bench/runtime.ts): the nodes and their heights, within a phone's layout rounding.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { domDone } from '../src/core/bench/runtime.ts'

test('runtime.dom accepts a zoomed phone layout and refuses missing work', () => {
  assert.equal(domDone(2000, 4000), true)
  assert.equal(domDone(2000, 3995), true) // Chrome on real Android phones
  assert.equal(domDone(2000, 4040), true)
  assert.equal(domDone(1999, 4000), false)
  assert.equal(domDone(2000, 3900), false)
  assert.equal(domDone(2000, 0), false)
})

test('runtime.dom uses the layout-rounding check', () => {
  const src = readFileSync(new URL('../src/core/bench/runtime.ts', import.meta.url), 'utf8')
  assert.match(src, /ok: domDone\(count, height\)/)
  assert.doesNotMatch(src, /height === DOM_N \* 2/)
})
