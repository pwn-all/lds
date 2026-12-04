<script setup lang="ts">
import StatusBadge from '../../components/StatusBadge.vue'
import type { Issue } from '../../../../capture/src/core/types'

// compact: a list for a narrow column (the lab profile's side column), the same texts as the table
defineProps<{ issues: Issue[]; compact?: boolean }>()
</script>

<template>
  <p v-if="!issues.length" class="py-2 text-muted">No issues.</p>
  <ul v-else-if="compact" class="space-y-2 [overflow-wrap:anywhere]">
    <li v-for="(i, n) in issues" :key="n" class="space-y-0.5">
      <span class="flex flex-wrap items-center gap-x-2">
        <StatusBadge :status="i.severity" /><span class="text-xs text-muted">{{ i.area }}</span>
        <span class="min-w-0 font-mono text-xs break-all">{{ [i.category, i.parameter].filter(Boolean).join(': ') || '—' }}</span>
      </span>
      <span class="block">{{ i.message }} <span class="font-mono text-xs text-muted">({{ i.code }})</span></span>
      <span v-if="i.hint" class="block text-xs text-muted">{{ i.hint }}</span>
    </li>
  </ul>
  <table v-else class="tbl tbl-dense">
    <thead><tr><th>Severity</th><th>Area</th><th>Parameter</th><th>Problem</th><th>Hint</th></tr></thead>
    <tbody>
      <tr v-for="(i, n) in issues" :key="n">
        <td><StatusBadge :status="i.severity" /></td>
        <td>{{ i.area }}</td>
        <td class="font-mono text-xs">{{ [i.category, i.parameter].filter(Boolean).join(': ') || '—' }}</td>
        <td>{{ i.message }} <span class="font-mono text-xs text-muted">({{ i.code }})</span></td>
        <td class="text-xs text-muted">{{ i.hint }}</td>
      </tr>
    </tbody>
  </table>
</template>
