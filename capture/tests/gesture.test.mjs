// The autosave page's first gesture: when it asks for the fonts, when it adds them, when it starts the capture.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { firstGesturePlan } from '../src/app/gesture.ts'

const base = { autoStarted: false, lfa: true, supported: true, done: false }

test('a tap before the capture starts it, and the capture asks for the fonts itself', () => {
  assert.deepEqual(firstGesturePlan(base), { askFonts: false, addNow: false, start: true })
})

test('a tap after the 8 s start asks for the fonts in the tap; after the capture it adds them at once', () => {
  assert.deepEqual(firstGesturePlan({ ...base, autoStarted: true }), { askFonts: true, addNow: false, start: false })
  assert.deepEqual(firstGesturePlan({ ...base, autoStarted: true, done: true }), { askFonts: true, addNow: true, start: false })
})

test('no fonts without Local Font Access or with the switch off', () => {
  for (const s of [{ ...base, autoStarted: true, supported: false }, { ...base, autoStarted: true, lfa: false }]) {
    assert.equal(firstGesturePlan(s).askFonts, false)
  }
})
