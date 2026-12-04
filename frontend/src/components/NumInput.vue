<script setup lang="ts">
// Number input whose empty state is null (unset) rather than "" or 0.
const model = defineModel<number | null>({ required: true })
defineProps<{ min?: number; max?: number; step?: number | 'any'; placeholder?: string }>()

function onInput(e: Event): void {
  const el = e.target as HTMLInputElement
  model.value = el.value === '' || Number.isNaN(el.valueAsNumber) ? null : el.valueAsNumber
}
</script>

<template>
  <input
    class="input"
    type="number"
    :value="model ?? ''"
    :min="min"
    :max="max"
    :step="step ?? 'any'"
    :placeholder="placeholder ?? 'unset'"
    @input="onInput"
  />
</template>
