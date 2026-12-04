<script setup lang="ts">
// CPU and RAM usage (both in %, one shared axis). ECharts core + canvas renderer only: no eval, CSP-safe.
import { LineChart } from 'echarts/charts'
import { GridComponent, LegendPlainComponent, TooltipComponent } from 'echarts/components'
import { init, use, type ECharts } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { StatsSample } from '../../api/types'
import { isDark } from '../../composables/theme'

use([LineChart, GridComponent, LegendPlainComponent, TooltipComponent, CanvasRenderer])

const props = defineProps<{ samples: StatsSample[] }>()
const el = ref<HTMLDivElement>()
let chart: ECharts | undefined
let resize: ResizeObserver | undefined

// The theme's own colours (design/SPEC.md §6.3), read at each draw, so a theme switch redraws in the new ones. RAM is
// dashed: the two series differ by more than colour.
function colours(): Record<'cpu' | 'ram' | 'text' | 'grid' | 'fg' | 'pop', string> {
  const css = getComputedStyle(document.documentElement)
  const v = (name: string): string => css.getPropertyValue(`--lds-${name}`).trim()
  return { cpu: v('accent'), ram: v('warn-icon'), text: v('muted'), grid: v('line'), fg: v('fg'), pop: v('pop') }
}

function render(): void {
  if (!chart) return
  const c = colours()
  const cpu = props.samples.map((s) => [s.ts * 1000, s.cpu])
  const ram = props.samples.map((s) => [s.ts * 1000, s.ram_total ? Math.round((s.ram_used / s.ram_total) * 1000) / 10 : 0])
  const line = (name: string, color: string, data: number[][], type: 'solid' | 'dashed') => ({
    name,
    type: 'line' as const,
    data,
    showSymbol: false,
    lineStyle: { width: 2, color, type },
    itemStyle: { color },
  })
  chart.setOption({
    animation: false,
    grid: { left: 40, right: 16, top: 32, bottom: 28 },
    legend: { top: 0, left: 0, textStyle: { color: c.text }, itemWidth: 24 },
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'line' },
      backgroundColor: c.pop,
      borderColor: c.grid,
      textStyle: { color: c.fg },
      valueFormatter: (v: unknown) => `${Number(v).toFixed(1)} %`,
    },
    xAxis: {
      type: 'time',
      axisLine: { lineStyle: { color: c.text } },
      axisLabel: { color: c.text, hideOverlap: true },
      splitLine: { show: false },
    },
    yAxis: {
      type: 'value',
      min: 0,
      max: 100,
      axisLabel: { color: c.text, formatter: '{value}%' },
      splitLine: { lineStyle: { color: c.grid } },
    },
    series: [line('CPU', c.cpu, cpu, 'solid'), line('RAM', c.ram, ram, 'dashed')],
  })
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
watch([() => props.samples, isDark], render)
</script>

<template>
  <div ref="el" class="h-56 w-full" role="img" :aria-label="`CPU and RAM usage over the last ${samples.length} samples`" />
</template>
