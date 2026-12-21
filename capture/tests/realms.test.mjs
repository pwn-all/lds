import assert from 'node:assert/strict'
import { test } from 'node:test'
import { checkRealms } from '../src/app/lies.ts'

test('the nested probe inherits a page URL for script-src self after the blank frame is checked', async (t) => {
  const page = 'https://capture.example/'
  function frameWindow(url, parentUrl) {
    const win = {}
    const doc = win.document = {
      baseURI: page,
      open() { url = page }, write() {}, close() {},
      createElement: () => ({ setAttribute() {}, remove() {} }),
      body: { append(f) {
        f.contentWindow = frameWindow(f.srcdoc ? 'about:srcdoc' : 'about:blank', url)
        f.onload?.()
      } },
      head: { append(script) {
        if (new URL(script.src).origin !== new URL(parentUrl).origin) return script.onerror()
        win.realmProbe = async () => ({ flagged: {}, values: { url } })
        script.onload()
      } },
    }
    return win
  }
  globalThis.window = frameWindow(page, page)
  globalThis.document = window.document
  globalThis.fetch = async () => ({ text: async () => '' })
  t.mock.method(globalThis, 'setTimeout', () => {})
  const { realms } = await checkRealms()
  assert.equal(realms.frame.values.url, 'about:blank')
  assert.equal(realms.frame_nested.values?.url, 'about:blank')
})
