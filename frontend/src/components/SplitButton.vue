<script setup lang="ts">
// The page's create action plus a caret menu of the other ways to add (§3.16); menu items keep their labels.
import { ref } from 'vue'
import ContextMenu from './ContextMenu.vue'
import Icon from './Icon.vue'
import type { MenuItem } from './menu'

defineProps<{ label: string; menuLabel: string; items: MenuItem[] }>()
const emit = defineEmits<{ click: [] }>()
const caret = ref<HTMLButtonElement>()
const at = ref<{ x: number; y: number } | null>(null)

function toggle(): void {
  const r = caret.value?.getBoundingClientRect()
  at.value = at.value || !r ? null : { x: r.right - 176, y: r.bottom + 4 }
}

function close(): void {
  at.value = null
  caret.value?.focus()
}
</script>

<template>
  <span class="split inline-flex">
    <button type="button" class="btn btn-primary" @click="emit('click')">{{ label }}</button>
    <button ref="caret" type="button" class="btn btn-primary split-caret" aria-haspopup="menu" :aria-expanded="!!at" @click="toggle">
      <Icon name="chevron-down" /><span class="sr-only">{{ menuLabel }}</span>
    </button>
    <ContextMenu v-if="at" :x="at.x" :y="at.y" :items="items" :label="menuLabel" :anchor="caret" @close="close" />
  </span>
</template>
