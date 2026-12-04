<!-- Frozen for the public capture page (vite.capture.config.ts): the ProgressBar of before the redesign, unchanged. -->
<script setup lang="ts">
defineProps<{ value: number; label: string }>()
</script>

<template>
  <div
    class="h-1.5 w-full overflow-hidden rounded bg-raised"
    role="progressbar"
    :aria-label="label"
    aria-valuemin="0"
    aria-valuemax="100"
    :aria-valuenow="Math.round(value * 100)"
  >
    <div class="h-full rounded bg-accent transition-[width]" :style="{ width: `${Math.round(value * 100)}%` }" />
  </div>
</template>
