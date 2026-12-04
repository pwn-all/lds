<script setup lang="ts">
// A file control (§3.2), for use inside a Field: the native input stays (sr-only, out of the Tab order) for the Field's
// label and set_input_files; a "Choose file…" button opens it and the chosen name shows next to it.
import { ref } from 'vue'
import Icon from './Icon.vue'

defineProps<{ accept?: string; required?: boolean; disabled?: boolean }>()
const emit = defineEmits<{ change: [Event] }>()
const input = ref<HTMLInputElement>()
const name = ref('')

function onChange(e: Event): void {
  name.value = [...((e.target as HTMLInputElement).files ?? [])].map((f) => f.name).join(', ')
  emit('change', e)
}
function clear(): void {
  if (input.value) input.value.value = ''
  name.value = ''
}
defineExpose({ clear })
</script>

<template>
  <input ref="input" class="sr-only" type="file" tabindex="-1" :accept="accept" :required="required" :disabled="disabled" @change="onChange" />
  <div class="flex min-w-0 items-center gap-3">
    <button type="button" class="btn" :disabled="disabled" @click="input?.click()"><Icon name="file-up" />Choose file…</button>
    <span class="min-w-0 truncate" :class="name ? '' : 'text-muted'">{{ name || 'No file chosen' }}</span>
  </div>
</template>
