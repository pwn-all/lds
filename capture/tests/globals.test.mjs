// capabilities.global_keys (collect/globals.ts) lists the engine's surface: a custom property of the capturing page's
// own stylesheet is not the browser's (the public page's and the session page's differ).
import assert from 'node:assert/strict'
import { test } from 'node:test'

test('computed_style leaves out custom properties', async () => {
  const style = ['zoom', '--accent', 'color', '--color-amber-300', 'accent-color']
  Object.assign(globalThis, {
    window: { Navigator: { prototype: { userAgent: '' } }, chrome: {}, 0: {} },
    HTMLElement: { prototype: { hidden: false } },
    Document: { prototype: { title: '' } },
    document: { documentElement: {} },
    getComputedStyle: () => style,
  })
  const { probes } = await import('../src/core/collect/globals.ts')
  const v = probes().global_keys.read()
  assert.deepEqual(v.computed_style, ['accent-color', 'color', 'zoom'])
  assert.equal(v.counts.computed_style, 3)
  assert.deepEqual(v.window, ['Navigator', 'chrome']) // a child frame's index is not a key either (1.15.0)
})
