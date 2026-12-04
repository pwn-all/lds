<script setup lang="ts">
import type { Size } from '../../../api/types'
import NumInput from '../../../components/NumInput.vue'

// width × height; both empty means "not set" (null).
const model = defineModel<Size | null>({ required: true })
const props = defineProps<{ label: string }>()

function set(key: keyof Size, v: number | null): void {
  const next = { width: model.value?.width ?? null, height: model.value?.height ?? null, [key]: v }
  model.value = next.width === null && next.height === null ? null : (next as Size)
}
</script>

<template>
  <div class="flex items-center gap-1">
    <NumInput :model-value="model?.width ?? null" :min="200" :max="16384" :step="1" placeholder="width" :aria-label="`${props.label} width`" @update:model-value="set('width', $event)" />
    <span aria-hidden="true">×</span>
    <NumInput :model-value="model?.height ?? null" :min="200" :max="16384" :step="1" placeholder="height" :aria-label="`${props.label} height`" @update:model-value="set('height', $event)" />
  </div>
</template>
