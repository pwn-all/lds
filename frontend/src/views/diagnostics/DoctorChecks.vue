<script setup lang="ts">
import { computed } from 'vue'
import type { DoctorReport } from '../../api/types'
import Icon from '../../components/Icon.vue'
import StatusBadge from '../../components/StatusBadge.vue'

// A count per status, the checks that need attention, then the passed ones in a closed disclosure (design/SPEC.md §6.16).
const props = defineProps<{ report: DoctorReport }>()
const TONE: Record<string, string> = { ok: 'ok', warning: 'warn', missing: 'warn', failed: 'danger' }
const counts = computed(() => {
  const n: Record<string, number> = {}
  for (const c of props.report.checks) n[c.status] = (n[c.status] ?? 0) + 1
  return n
})
const groups = computed(() => {
  const passed = props.report.checks.filter((c) => c.status === 'ok')
  return [
    { title: '', checks: props.report.checks.filter((c) => c.status !== 'ok') },
    { title: `${passed.length} passed`, checks: passed },
  ].filter((g) => g.checks.length)
})
</script>

<template>
  <div class="space-y-3">
    <p class="flex flex-wrap gap-1.5">
      <span v-for="(n, s) in counts" :key="s" class="chip-status" :data-tone="TONE[s] ?? 'neutral'">{{ n }} {{ s === 'warning' && n > 1 ? 'warnings' : s }}</span>
    </p>
    <component :is="g.title ? 'details' : 'div'" v-for="g in groups" :key="g.title" class="group">
      <summary v-if="g.title" class="mb-1 inline-flex cursor-pointer list-none items-center gap-1 rounded-full px-2 py-1 font-medium [&::-webkit-details-marker]:hidden">
        <Icon name="chevron-right" class="transition-transform group-open:rotate-90" />{{ g.title }}
      </summary>
      <div class="overflow-x-auto">
        <table class="tbl tbl-dense">
          <thead><tr><th>Check</th><th>Status</th><th>Result</th><th>How to fix</th></tr></thead>
          <tbody>
            <tr v-for="c in g.checks" :key="c.name">
              <td class="font-mono text-xs">{{ c.name }}</td>
              <td><StatusBadge :status="c.status" /></td>
              <td class="break-all">{{ c.message }}</td>
              <td class="text-muted">{{ c.hint ?? '' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </component>
  </div>
</template>
