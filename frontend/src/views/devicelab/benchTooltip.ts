// The benchmark chart's tooltip text. ECharts puts a formatter's string into the page as HTML (innerHTML), and a
// device's name comes from its capture (a LAN submission or an imported file), so every text is escaped.

const ENTITIES: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }

export function escapeHtml(text: string): string {
  return text.replace(/[&<>"']/g, (c) => ENTITIES[c] ?? c)
}

export interface BenchValue {
  median?: number | null
  p95?: number | null
  ratio?: number | null
}

const ms = (n: number | null | undefined) => (n == null ? '—' : `${n.toFixed(2)} ms`)

/** The tooltip of one bar: the benchmark, the snapshot's label, its median and p95 and the ratio to the baseline. */
export function benchTooltip(bench: string, series: string, v: BenchValue | undefined): string {
  const ratio = v?.ratio != null ? `<br/>×${v.ratio.toFixed(2)} of the baseline` : ''
  return `${escapeHtml(bench)}<br/>${escapeHtml(series)}<br/>median ${ms(v?.median)}, p95 ${ms(v?.p95)}${ratio}`
}
