<script setup lang="ts">
// A centred empty, filtered or error state: icon circle, title (a <p>, not a heading), one line, actions (§3.23).
import Icon from './Icon.vue'
import type { IconName } from './icons'

defineProps<{ title: string; text?: string; icon?: IconName }>()
</script>

<template>
  <div class="empty">
    <span v-if="icon" class="empty-icon"><Icon :name="icon" :size="20" /></span>
    <p class="text-sm font-semibold">{{ title }}</p>
    <p v-if="text" class="text-muted">{{ text }}</p>
    <div v-if="$slots.actions" class="mt-2 flex flex-wrap justify-center gap-2"><slot name="actions" /></div>
  </div>
</template>
