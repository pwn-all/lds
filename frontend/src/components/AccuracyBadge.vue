<script setup lang="ts">
// How close a device surface LDS applies is to the device's own (backend lds/services/accuracy.py); a row without a
// working mechanism has none. The three meanings are ACCURACY_HELP, shown by one (?) "Accuracy" in the section head of
// each table with an Accuracy column (design/SPEC.md §3.10), not as a hover title per chip.
import { computed } from 'vue'
import type { Accuracy } from '../../../capture/src/core/types'
import { ACCURACY_LABELS } from './accuracy'

const props = defineProps<{ accuracy?: Accuracy | null }>()
const TONE: Record<Accuracy, string> = { bit_exact: 'ok', class: 'accent', plausible: 'warn' }
const label = computed(() => (props.accuracy ? ACCURACY_LABELS[props.accuracy][0] : null))
</script>

<template>
  <span v-if="label" class="chip-status" :data-tone="accuracy ? TONE[accuracy] : undefined" :data-accuracy="accuracy">{{ label }}</span>
</template>
