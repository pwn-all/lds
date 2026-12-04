<script setup lang="ts">
import { computed } from 'vue'
import InfoTip from './InfoTip.vue'
import { humanise } from './status'

// of: whose status (a row's name), so each row's reason button has its own name
const props = defineProps<{ status: string; reason?: string | null; of?: string }>()

// Shared by profile states, job/test/check statuses, capability and parameter statuses (design/SPEC.md §3.10). The raw
// code stays in data-status (tests and scripts read it); the label is humanised; a reason is a lazy (i) after the chip.
const TONE: Record<string, 'accent' | 'ok' | 'warn' | 'danger'> = {
  QUEUED: 'accent',
  STARTING: 'accent',
  STOPPING: 'accent',
  VALIDATING: 'accent',
  queued: 'accent',
  starting: 'accent',
  stopping: 'accent',
  running: 'accent',
  info: 'accent',
  INFO: 'accent',
  user_declared: 'accent',
  RUNNING: 'ok',
  ok: 'ok',
  succeeded: 'ok',
  valid: 'ok',
  VALID: 'ok',
  match: 'ok',
  AVAILABLE: 'ok',
  available: 'ok',
  NATIVE: 'ok',
  'NATIVE (LDS patch)': 'ok',
  ready: 'ok',
  stable: 'ok',
  APPLIED: 'ok',
  APPLY: 'ok',
  WITHIN_TOLERANCE: 'ok',
  supported: 'ok',
  paused: 'warn',
  PARTIAL: 'warn',
  partial: 'warn',
  PARTIALLY_VALID: 'warn',
  OUTDATED: 'warn',
  EMULATED: 'warn',
  'EMULATED (LDS patch)': 'warn',
  warning: 'warn',
  missing: 'warn',
  unsupported: 'warn',
  mismatch: 'warn',
  MISMATCH: 'warn',
  OUT_OF_TOLERANCE: 'warn',
  conflict: 'warn',
  unstable: 'warn',
  ERROR: 'danger',
  CRASHED: 'danger',
  IMPORT_FAILED: 'danger',
  failed: 'danger',
  denied: 'danger',
  invalid: 'danger',
  INVALID: 'danger',
  error: 'danger',
  UNSUPPORTED: 'danger',
}
const tone = computed(() => TONE[props.status] ?? 'neutral')
</script>

<template>
  <span class="inline-flex items-center align-middle">
    <span class="chip-status" :data-status="status" :data-tone="tone">{{ humanise(status) }}</span>
    <InfoTip v-if="reason" kind="info" :label="of ? `Status reason: ${of}` : 'Status reason'" lazy :text="reason" />
  </span>
</template>
