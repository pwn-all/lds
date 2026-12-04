<script setup lang="ts">
// Median per benchmark and snapshot (bar) with the p95 as an outlined extension above it. Log scale: benchmarks
// differ by two orders of magnitude. ECharts core + canvas renderer only (CSP-safe), as CpuRamChart.
import { BarChart } from 'echarts/charts'
import { GridComponent, LegendPlainComponent, TooltipComponent } from 'echarts/components'
import { init, use, type ECharts } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { LabCompare } from '../../api/types'
import { isDark } from '../../composables/theme'

use([BarChart, GridComponent, LegendPlainComponent, TooltipComponent, CanvasRenderer])

const props = defineProps<{ compare: LabCompare; labels: string[] }>()
const el = ref<HTMLDivElement>()
let chart: ECharts | undefined
let resize: ResizeObserver | undefined

// Categorical slots of the validated dataviz palette in fixed order, stepped per theme (max 8 snapshots).
const SERIES = {
  light: ['#2a78d6', '#eb6834', '#1baf7a', '#eda100', '#e87ba4', '#008300', '#6250d6', '#e34948'],
  dark: ['#3987e5', '#d95926', '#199e70', '#c98500', '#d55181', '#0ca30c', '#9085e9', '#e66767'],
}
// the style.css tokens (muted, line, pop, fg, surface) of each theme: echarts draws on a canvas, not with CSS
const INK = {
  light: { text: '#4b5361', grid: '#dde2ea', tooltipBg: '#ffffff', fg: '#191c21', surface: '#ffffff' },
  dark: { text: '#a4adba', grid: '#2e353f', tooltipBg: '#242a33', fg: '#e3e6eb', surface: '#161a20' },
}

function render(): void {
  if (!chart) return
  const mode = isDark.value ? 'dark' : 'light'
  const c = INK[mode]
  const names = props.compare.benchmarks.map((b) => b.name)
  const cell = (bi: number, sid: string) => props.compare.benchmarks[bi]?.values.find((v) => v.snapshot_id === sid)
  const series = props.compare.snapshots.flatMap((s, i) => {
    const color = SERIES[mode][i % 8]!
    const label = props.labels[i] ?? s.id
    return [
      {
        name: label,
        type: 'bar' as const,
        stack: s.id,
        barMaxWidth: 18,
        itemStyle: { color, borderRadius: 0 },
        data: names.map((_, bi) => cell(bi, s.id)?.median ?? null),
      },
      {
        name: label,
        type: 'bar' as const,
        stack: s.id,
        barMaxWidth: 18,
        itemStyle: { color: 'transparent', borderColor: color, borderWidth: 1.5, borderType: 'dashed' as const, borderRadius: [4, 4, 0, 0] },
        tooltip: { show: false },
        data: names.map((_, bi) => {
          const v = cell(bi, s.id)
          return v?.median != null && v.p95 != null ? Math.max(0, v.p95 - v.median) : null
        }),
      },
    ]
  })
  chart.setOption(
    {
      animation: false,
      color: SERIES[mode],
      grid: { left: 64, right: 16, top: 36, bottom: 72 },
      legend: { top: 0, left: 0, textStyle: { color: c.text }, itemWidth: 12, itemHeight: 8 },
      tooltip: {
        trigger: 'item',
        backgroundColor: c.tooltipBg,
        borderColor: c.grid,
        textStyle: { color: c.fg },
        formatter: (p: { seriesName?: string; dataIndex: number; seriesIndex?: number }) => {
          const s = props.compare.snapshots[Math.floor((p.seriesIndex ?? 0) / 2)]
          const v = s ? cell(p.dataIndex, s.id) : undefined
          const ms = (n: number | null | undefined) => (n == null ? '—' : `${n.toFixed(2)} ms`)
          return `${names[p.dataIndex]}<br/>${p.seriesName}<br/>median ${ms(v?.median)}, p95 ${ms(v?.p95)}${v?.ratio != null ? `<br/>×${v.ratio.toFixed(2)} of the baseline` : ''}`
        },
      },
      xAxis: {
        type: 'category',
        data: names,
        axisLine: { lineStyle: { color: c.grid } },
        axisLabel: { color: c.text, rotate: 35, fontSize: 12 },
      },
      yAxis: {
        type: 'log',
        axisLabel: { color: c.text, formatter: '{value} ms' },
        splitLine: { lineStyle: { color: c.grid } },
      },
      series,
    },
    true,
  )
}

onMounted(() => {
  if (!el.value) return
  chart = init(el.value)
  render()
  resize = new ResizeObserver(() => chart?.resize())
  resize.observe(el.value)
})
onBeforeUnmount(() => {
  resize?.disconnect()
  chart?.dispose()
})
watch([() => props.compare, () => props.labels, isDark], render)
</script>

<template>
  <div
    ref="el"
    class="h-80 w-full"
    role="img"
    :aria-label="`Benchmark medians with p95 for ${compare.snapshots.length} snapshots; the table below has the numbers`"
  />
</template>
