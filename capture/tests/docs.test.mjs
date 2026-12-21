import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { stableId } from '../src/app/checks.ts'
import { CATALOG } from '../src/core/collect/catalog.ts'
import { COLLECTOR_VERSION } from '../src/core/types.ts'

const read = (file) => readFileSync(new URL('../' + file, import.meta.url), 'utf8')

test('the release and design notes identify the collector and form controls', () => {
  const { version } = JSON.parse(read('package.json'))
  for (const file of ['README.md', 'docs/DESIGN.md']) {
    const text = read(file)
    assert.ok(text.includes(`lds-capture ${version}`), file)
    assert.ok(text.includes(`collector ${COLLECTOR_VERSION}`), file)
    assert.ok(text.includes('render.form_controls'), file)
    assert.ok(text.includes('--autosave'), file)
  }
})

test('the documented stable ID component limit matches the complete catalogue', () => {
  const observations = Object.entries(CATALOG).flatMap(([category, names]) =>
    names.map((name) => ({ category, name, status: 'available', value: true })))
  const { components } = stableId(observations, null)
  assert.ok(read('docs/BENCHMARK.md').includes(`up to ${components.length} components`))
})
