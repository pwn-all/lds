<script setup lang="ts">
// Title (h1: the title only), tips after it (#help), chips (#meta), actions (default slot), an optional back link
// and a sticky variant for long pages (design/SPEC.md §3.22). A sticky header publishes its height as --lds-sticky-h on
// its scroll container: main's scroll-padding and sticky side columns keep focused and linked content out from under it.
import { onBeforeUnmount, onMounted, ref } from 'vue'
import type { RouteLocationRaw } from 'vue-router'
import Icon from './Icon.vue'

const props = defineProps<{ title: string; subtitle?: string; back?: { label: string; to: RouteLocationRaw }; sticky?: boolean }>()
const root = ref<HTMLElement>()
let ro: ResizeObserver | undefined
let host: HTMLElement | null = null

onMounted(() => {
  if (!props.sticky || !root.value) return
  host = root.value.closest('main')
  ro = new ResizeObserver(() => host?.style.setProperty('--lds-sticky-h', `${root.value?.offsetHeight ?? 0}px`))
  ro.observe(root.value)
})
onBeforeUnmount(() => {
  ro?.disconnect()
  host?.style.removeProperty('--lds-sticky-h')
})
</script>

<template>
  <div ref="root" class="page-head" :class="{ 'page-sticky': sticky }">
    <RouterLink v-if="back" :to="back.to" class="link mb-1 inline-flex items-center gap-1 text-xs"><Icon name="chevron-left" :size="14" />{{ back.label }}</RouterLink>
    <div class="flex flex-wrap items-center gap-x-3 gap-y-2">
      <div class="mr-auto min-w-0">
        <div class="flex flex-wrap items-center gap-x-1 gap-y-1">
          <h1 class="text-xl font-semibold">{{ title }}</h1>
          <slot name="help" />
          <span v-if="$slots.meta" class="ml-2 flex flex-wrap items-center gap-1.5"><slot name="meta" /></span>
        </div>
        <p v-if="subtitle" class="text-xs text-muted">{{ subtitle }}</p>
      </div>
      <div v-if="$slots.default" class="flex flex-wrap items-center gap-2"><slot /></div>
    </div>
  </div>
</template>
