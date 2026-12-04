<script setup lang="ts">
defineProps<{ value: number; label: string; danger?: boolean }>()
</script>

<template>
  <div
    class="h-1 w-full overflow-hidden rounded-full bg-raised"
    role="progressbar"
    :aria-label="label"
    aria-valuemin="0"
    aria-valuemax="100"
    :aria-valuenow="Math.round(value * 100)"
  >
    <div class="h-full rounded-full transition-[width] duration-200" :class="danger ? 'bg-danger' : 'bg-accent'" :style="{ width: `${Math.round(value * 100)}%` }" />
  </div>
</template>
