import assert from 'node:assert/strict'
import { test } from 'node:test'
import { probes } from '../src/core/collect/gpu.ts'

test('the WebGL context limit probe releases only the contexts still alive', () => {
  const released = []
  let made = 0
  globalThis.document = { createElement: () => ({ getContext() {
    const id = ++made
    return {
      clear() {}, flush() {},
      isContextLost: () => id === 1 && made > 2,
      getExtension: () => ({ loseContext: () => released.push(id) }),
    }
  } }) }
  assert.equal(probes()['webgl.max_contexts'].read(), 2)
  assert.deepEqual(released, [2, 3])
})
