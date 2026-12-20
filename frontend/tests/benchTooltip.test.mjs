// The benchmark chart's tooltip is HTML: a device's name (from its capture) must arrive as text.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { benchTooltip, escapeHtml } from '../src/views/devicelab/benchTooltip.ts'

test('a device name with markup is escaped', () => {
  const name = '<img src=x onerror="alert(1)"> · 14/11/2026'
  const html = benchTooltip('cpu.sort', name, { median: 12.345, p95: 20, ratio: 1.5 })
  assert.equal(html, 'cpu.sort<br/>&lt;img src=x onerror=&quot;alert(1)&quot;&gt; · 14/11/2026<br/>' +
    'median 12.35 ms, p95 20.00 ms<br/>×1.50 of the baseline')
  assert.ok(!html.includes('<img'))
})

test('missing values show a dash and no ratio line', () => {
  assert.equal(benchTooltip('gpu.webgl_fill', 'Pixel 9a', undefined), 'gpu.webgl_fill<br/>Pixel 9a<br/>median —, p95 —')
  assert.equal(benchTooltip('cpu.sort', 'a', { median: 1, p95: null, ratio: null }), 'cpu.sort<br/>a<br/>median 1.00 ms, p95 —')
})

test('escapeHtml covers the five HTML metacharacters', () => {
  assert.equal(escapeHtml(`&<>"'`), '&amp;&lt;&gt;&quot;&#39;')
  assert.equal(escapeHtml('plain'), 'plain')
})

test('the chart tooltip is the escaped benchTooltip text', () => {
  const src = readFileSync(new URL('../src/views/devicelab/BenchChart.vue', import.meta.url), 'utf8')
  assert.match(src, /benchTooltip\(/)
  assert.doesNotMatch(src, /\$\{p\.seriesName\}/)
  assert.doesNotMatch(src, /\$\{names\[p\.dataIndex\]\}/)
})
