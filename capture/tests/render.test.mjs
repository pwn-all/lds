// Default form controls and their contribution to the three-run result.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { stableId } from '../src/app/checks.ts'
import { summarize } from '../src/app/runs.ts'
import { observe } from '../src/core/collect/catalog.ts'
import { probes } from '../src/core/collect/render.ts'

const probe = probes().form_controls
const read = () => observe('render', 'form_controls', probe)

function frame({ appearance = '', width = 182.1254, blocked = false } = {}) {
  const element = { getBoundingClientRect: () => ({ width, height: 21 }) }
  const doc = {
    open() {}, close() {},
    write(html) {
      if (blocked) throw new TypeError('write refused')
      this.html = html
      this.body = { children: Array.from(html.matchAll(/<div>/g), () => ({ firstElementChild: element })) }
    },
    documentElement: { style: { set: {}, setProperty(k, v) { this.set[k] = v } } },
  }
  const style = { appearance, '-webkit-appearance': 'textfield', 'font-size': '13px' }
  const f = {
    style: {}, removed: false,
    contentWindow: { document: doc, getComputedStyle: () => ({ getPropertyValue: (k) => style[k] ?? '' }) },
    remove() { this.removed = true },
  }
  globalThis.document = { createElement: () => f, body: { append() {} } }
  return f
}

test('the frame turns text autosizing off through the CSSOM, which a strict CSP allows', async () => {
  const f = frame()
  await read()
  const doc = f.contentWindow.document
  assert.doesNotMatch(doc.html, /style=/)
  assert.deepEqual(doc.documentElement.style.set, { '-webkit-text-size-adjust': '100%', 'text-size-adjust': '100%' })
})

test('form controls use the standard appearance or the prefixed value when needed', async () => {
  for (const appearance of ['', 'auto']) {
    const f = frame({ appearance })
    const { value, status } = await read()
    assert.equal(status, 'available')
    assert.equal(Object.keys(value).length, 18)
    assert.equal(value.text.appearance, appearance || 'textfield')
    assert.equal(value.text['font-size'], '13px')
    assert.deepEqual(value.text.box, [182.125, 21])
    assert.equal(f.removed, true)
  }
})

test('a refused frame write is isolated and the frame is removed', async () => {
  const f = frame({ blocked: true })
  const o = await read()
  assert.deepEqual([o.status, o.value, o.note, f.removed], ['error', null, 'TypeError: write refused', true])
})

test('a frame without layout cannot report a default text field', async () => {
  const f = frame({ width: 0 })
  const o = await read()
  assert.deepEqual([o.status, o.value, f.removed], ['unavailable', null, true])
})

test('a changed form control is a measurement and drops out of the stable ID', async () => {
  const docs = []
  for (const width of [180, 185, 185]) {
    frame({ width })
    docs.push({ observations: [await read()], benchmarks: [] })
  }
  const runs = summarize(docs)
  assert.deepEqual(runs.noise, [])
  assert.deepEqual(runs.varying, ['render.form_controls'])
  assert.deepEqual(stableId(docs[0].observations, runs).excluded, ['render.form_controls'])
  const same = summarize([docs[1], docs[1], docs[2]])
  assert.deepEqual(stableId(docs[1].observations, same).components, ['render.form_controls'])
})
