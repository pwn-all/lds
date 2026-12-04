<script setup lang="ts">
import { computed } from 'vue'
import type { ValidationReport } from '../../../api/types'
import AccuracyBadge from '../../../components/AccuracyBadge.vue'
import AccuracyHelp from '../../../components/AccuracyHelp.vue'
import Section from '../../../components/Section.vue'
import StatusBadge from '../../../components/StatusBadge.vue'

const props = defineProps<{ report: Partial<ValidationReport> | null }>()

// What each mechanism really means; EMULATED values are page-visible overrides, not hardware.
const MEANING: Record<string, string> = {
  NATIVE: 'Real browser/OS behaviour',
  'NATIVE (LDS patch)': 'Implemented inside the LDS Chromium build',
  EMULATED: 'DevTools override visible to pages — not real hardware',
  'EMULATED (LDS patch)': 'Values the LDS Chromium build reports — the hardware behind them is this machine\'s',
  UNSUPPORTED: 'Cannot be applied by this runtime; the real value shows through',
  UNAVAILABLE: 'Needed component is not installed',
}
const params = computed(() => Object.entries(props.report?.params ?? {}))
const LEVEL_ORDER = { error: 0, warning: 1, info: 2 }
const issues = computed(() => [...(props.report?.issues ?? [])].sort((a, b) => LEVEL_ORDER[a.level] - LEVEL_ORDER[b.level]))
</script>

<template>
  <Section hid="h-validation" title="Validation report" :level="3">
    <template v-if="report" #help><AccuracyHelp /></template>
    <template v-if="report?.state" #badges><StatusBadge :status="report.state" /></template>
    <template v-if="$slots.actions" #actions><slot name="actions" /></template>
    <p v-if="!report" class="text-muted">Save the profile to validate it against its runtime.</p>
    <div v-else class="space-y-3">
      <ul v-if="issues.length" class="space-y-1.5">
        <li v-for="(i, n) in issues" :key="n" class="flex items-start gap-2">
          <StatusBadge :status="i.level" class="shrink-0" />
          <span class="min-w-0">{{ i.message }}<span v-if="i.field" class="chip ml-1.5 font-mono">{{ i.field }}</span></span>
        </li>
      </ul>
      <p v-else class="text-muted">No issues.</p>

      <!-- a long mechanism wraps inside its chip, so the table stays within the column; a long list scrolls in its box -->
      <div v-if="params.length" class="tbl-scroll max-h-[50vh] rounded-lg border border-line">
      <table class="tbl tbl-dense [&_.chip-status]:h-auto [&_.chip-status]:py-0.5 [&_.chip-status]:whitespace-normal">
        <thead>
          <tr><th>Parameter</th><th>Mechanism</th><th>Accuracy</th><th>Meaning</th></tr>
        </thead>
        <tbody>
          <tr v-for="[name, status] in params" :key="name">
            <td class="font-mono text-xs">{{ name }}</td>
            <td><StatusBadge :status="status" /></td>
            <td><AccuracyBadge :accuracy="report?.accuracy?.[name]" /></td>
            <td class="min-w-40 text-xs text-muted">{{ MEANING[status] ?? '' }}</td>
          </tr>
        </tbody>
      </table>
      </div>
    </div>
  </Section>
</template>
