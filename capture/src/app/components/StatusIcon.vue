<script setup lang="ts">
// A status as icon and word: the word is for screen readers (and colour-blind readers get the shape).
import type { Status } from '../checks'

defineProps<{ status: Status }>()
const WORD: Record<Status, string> = { pass: 'Pass', warn: 'Warning', fail: 'Fail', info: 'Info' }
</script>

<template>
  <span class="status-icon" :data-status="status">
    <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true">
      <path v-if="status === 'pass'" d="M9 16.2 4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4z" />
      <path v-else-if="status === 'warn'" d="M1 21h22L12 2 1 21zm12-3h-2v-2h2v2zm0-4h-2v-4h2v4z" />
      <path v-else-if="status === 'fail'" d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm5 13.6L15.6 17 12 13.4 8.4 17 7 15.6 10.6 12 7 8.4 8.4 7l3.6 3.6L15.6 7 17 8.4 13.4 12z" />
      <path v-else d="M11 7h2v2h-2zm0 4h2v6h-2zm1-9a10 10 0 1 0 0 20 10 10 0 0 0 0-20z" />
    </svg>
    <span class="sr-only">{{ WORD[status] }}</span>
  </span>
</template>
