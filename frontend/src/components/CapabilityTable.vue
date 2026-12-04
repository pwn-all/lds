<script setup lang="ts">
import type { Capability } from '../api/types'
import StatusBadge from './StatusBadge.vue'

defineProps<{ capabilities: Capability[] }>()
</script>

<template>
  <table class="tbl">
    <thead><tr><th>Feature</th><th>Status</th><th>Backend</th><th>Reason</th></tr></thead>
    <tbody>
      <tr v-for="c in capabilities" :key="c.feature">
        <td class="font-mono text-xs">{{ c.feature }}</td>
        <td><StatusBadge :status="c.status" /></td>
        <td>{{ c.backend }}</td>
        <td class="text-muted">{{ c.reason }}</td>
      </tr>
      <tr v-if="!capabilities.length"><td colspan="4" class="py-4 text-center text-muted">Not installed: the server reports no such capabilities</td></tr>
    </tbody>
  </table>
</template>
