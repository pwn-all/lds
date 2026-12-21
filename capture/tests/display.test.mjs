// display.safe_area (collect/display.ts): the insets under viewport-fit=auto and =cover, whatever viewport-fit the
// capturing page's own meta has (a WebKit iPhone's: zeros under auto, the notch and the home indicator under cover).
import assert from 'node:assert/strict'
import { test } from 'node:test'

const IPHONE = { auto: ['0px', '0px', '0px', '0px'], cover: ['47px', '0px', '34px', '0px'] }

function page(content) {
  const meta = { content }
  const seen = []
  Object.assign(globalThis, {
    requestAnimationFrame: (f) => setTimeout(() => f(performance.now()), 0),
    document: {
      querySelector: (q) => (q === 'meta[name=viewport]' ? meta : null),
      createElement: () => ({ style: {}, remove() {} }),
      body: { appendChild() {} },
    },
    getComputedStyle: () => {
      seen.push(meta.content)
      const [paddingTop, paddingRight, paddingBottom, paddingLeft] = /viewport-fit=cover/.test(meta.content) ? IPHONE.cover : IPHONE.auto
      return { paddingTop, paddingRight, paddingBottom, paddingLeft }
    },
  })
  return { meta, seen }
}

test('viewport-fit is replaced, the rest of the meta kept', async () => {
  const { withViewportFit } = await import('../src/core/collect/display.ts')
  assert.equal(withViewportFit('width=device-width, initial-scale=1.0', 'cover'), 'width=device-width, initial-scale=1.0, viewport-fit=cover')
  assert.equal(withViewportFit('width=device-width,viewport-fit=cover, initial-scale=1', 'auto'), 'width=device-width, initial-scale=1, viewport-fit=auto')
  assert.equal(withViewportFit('', 'auto'), 'viewport-fit=auto')
})

for (const own of ['width=device-width, initial-scale=1.0', 'width=device-width, initial-scale=1.0, viewport-fit=cover']) {
  test(`safe_area reads auto and cover on a page whose meta is "${own}"`, async () => {
    const { safeArea } = await import('../src/core/collect/display.ts')
    const { meta, seen } = page(own)
    const r = await safeArea()
    assert.deepEqual(r.value, { auto: [0, 0, 0, 0], cover: [47, 0, 34, 0] })
    assert.equal(meta.content, own) // restored
    assert.deepEqual(seen.map((c) => c.match(/viewport-fit=\w+/g)), [['viewport-fit=auto'], ['viewport-fit=cover']])
  })
}

test('safe_area restores the viewport when the page stops drawing during cover', async () => {
  const { safeArea } = await import('../src/core/collect/display.ts')
  const { observe, probe } = await import('../src/core/collect/catalog.ts')
  const own = 'width=device-width, initial-scale=1.0'
  const { meta, seen } = page(own)
  globalThis.requestAnimationFrame = (f) => {
    if (meta.content.includes('viewport-fit=auto')) f(performance.now())
  }
  const o = await observe('display', 'safe_area', probe('insets', safeArea))
  assert.deepEqual([o.status, o.note], ['error', 'Error: requestAnimationFrame did not fire (page hidden?)'])
  assert.deepEqual(seen, [own + ', viewport-fit=auto'])
  assert.equal(meta.content, own)
})
