<script setup lang="ts">
// "N caveats" (§3.20): the active (!) of a form, listed by field label only (never the caveat text, which exists once
// on its field); an item's go() switches tab, scrolls and focuses that field. Renders nothing without caveats.
import { computed } from 'vue'
import Icon from './Icon.vue'
import InfoTip from './InfoTip.vue'

const props = defineProps<{ items: { label: string; kind: 'warn' | 'block'; go: () => void }[] }>()
const block = computed(() => props.items.some((i) => i.kind === 'block'))
const name = computed(() => `${props.items.length} caveat${props.items.length === 1 ? '' : 's'}`)
</script>

<template>
  <InfoTip v-if="items.length" :label="name" :kind="block ? 'block' : 'warn'" lazy trigger-class="chip-caveat">
    <template #trigger><Icon :name="block ? 'alert-octagon' : 'alert-triangle'" :size="14" />{{ name }}</template>
    <ul class="-mx-2 flex flex-col">
      <li v-for="it in items" :key="it.label">
        <button type="button" class="menu-item min-h-8" @click="it.go()">
          <Icon :name="it.kind === 'block' ? 'alert-octagon' : 'alert-triangle'" :class="it.kind === 'block' ? 'text-danger' : 'text-warn-icon'" />
          {{ it.label }}
        </button>
      </li>
    </ul>
  </InfoTip>
</template>
