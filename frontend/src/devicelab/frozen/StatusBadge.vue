<!-- Frozen for the public capture page (vite.capture.config.ts): the StatusBadge of before the redesign, unchanged. -->
<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ status: string; reason?: string | null }>()

// Shared by profile states, job/test/check statuses, capability and parameter statuses.
const TONES: Record<string, string> = {
  green: 'bg-green-600/15 text-green-800 dark:text-green-300',
  blue: 'bg-blue-600/15 text-blue-800 dark:text-blue-300',
  amber: 'bg-amber-500/20 text-amber-900 dark:text-amber-300',
  red: 'bg-red-600/15 text-red-800 dark:text-red-300',
  gray: 'bg-gray-500/15 text-gray-700 dark:text-gray-300',
  teal: 'bg-teal-600/15 text-teal-800 dark:text-teal-300',
  muted_red: 'bg-gray-500/15 text-red-800 dark:text-red-300',
}
const BY_STATUS: Record<string, keyof typeof TONES> = {
  RUNNING: 'green',
  ok: 'green',
  succeeded: 'green',
  valid: 'green',
  match: 'green',
  AVAILABLE: 'green',
  NATIVE: 'green',
  'NATIVE (LDS patch)': 'teal',
  STARTING: 'blue',
  STOPPING: 'blue',
  VALIDATING: 'blue',
  QUEUED: 'blue',
  queued: 'blue',
  running: 'blue',
  starting: 'blue',
  stopping: 'blue',
  ready: 'green',
  paused: 'amber',
  PARTIAL: 'amber',
  OUTDATED: 'amber',
  EMULATED: 'amber',
  'EMULATED (LDS patch)': 'amber',
  warning: 'amber',
  missing: 'amber',
  skipped: 'gray',
  unsupported: 'amber',
  mismatch: 'amber',
  ERROR: 'red',
  CRASHED: 'red',
  IMPORT_FAILED: 'red',
  failed: 'red',
  denied: 'red',
  invalid: 'red',
  error: 'red',
  // Device Lab: observation availability, benchmark stability, validation, plans and report results
  available: 'green',
  stable: 'green',
  VALID: 'green',
  APPLIED: 'green',
  APPLY: 'green',
  WITHIN_TOLERANCE: 'green',
  unstable: 'amber',
  PARTIALLY_VALID: 'amber',
  MISMATCH: 'amber',
  OUT_OF_TOLERANCE: 'amber',
  conflict: 'amber',
  unavailable: 'gray',
  supported: 'green',
  partial: 'amber',
  INVALID: 'red',
  UNSUPPORTED: 'muted_red',
  user_declared: 'blue',
  info: 'blue',
  INFO: 'blue',
  NOT_REQUESTED: 'gray',
}
const tone = computed(() => TONES[BY_STATUS[props.status] ?? 'gray'])
</script>

<template>
  <span
    class="inline-flex items-center rounded px-1.5 py-px text-[11px] font-semibold whitespace-nowrap"
    :class="[tone, reason ? 'cursor-help underline decoration-dotted underline-offset-2' : '']"
    :title="reason ?? undefined"
  >{{ status }}</span>
</template>
