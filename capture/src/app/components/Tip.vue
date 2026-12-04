<script setup lang="ts">
// (?) help or (!) caveat: a small button that shows its text below, in the flow (no popover: phones, old Safari, zoom
// and screen readers all get the same thing). The text stays in the DOM, named by the button through aria-controls.
import { ref, useId } from 'vue'

withDefaults(defineProps<{ label: string; text: string; kind?: 'help' | 'warn' }>(), { kind: 'help' })
const open = ref(false)
const id = useId()
</script>

<template>
  <button type="button" class="tip-btn" :data-kind="kind" :aria-expanded="open" :aria-controls="id" @click="open = !open">
    <span aria-hidden="true">{{ kind === 'warn' ? '!' : '?' }}</span>
    <span class="sr-only">{{ kind === 'warn' ? 'Caveat' : 'Help' }}: {{ label }}</span>
  </button>
  <p v-show="open" :id="id" class="tip-text" :data-kind="kind">{{ text }}</p>
</template>
