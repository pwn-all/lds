<script setup lang="ts">
// A Lucide icon (icons.ts), decorative: the control around it carries the name (visible or sr-only text). v-html takes
// the static paths of icons.ts only, never user data.
import { ICONS, type IconName } from './icons'

withDefaults(defineProps<{ name: IconName; size?: number }>(), { size: 16 })
</script>

<template>
  <svg
    aria-hidden="true"
    focusable="false"
    class="shrink-0"
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.75"
    stroke-linecap="round"
    stroke-linejoin="round"
    v-html="ICONS[name]"
  />
</template>
