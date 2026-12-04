<script setup lang="ts">
import { ref, watch } from 'vue'

// Edits a string list as comma-separated text (or one item per line when multiline).
const model = defineModel<string[]>({ required: true })
const props = defineProps<{ multiline?: boolean; placeholder?: string }>()

const sep = props.multiline ? '\n' : ', '
const parse = (s: string): string[] =>
  s
    .split(props.multiline ? /\n/ : /,/)
    .map((x) => x.trim())
    .filter(Boolean)
const text = ref(model.value.join(sep))

watch(model, (v) => {
  if (parse(text.value).join() !== v.join()) text.value = v.join(sep)
})

function onInput(e: Event): void {
  text.value = (e.target as HTMLInputElement).value
  model.value = parse(text.value)
}
</script>

<template>
  <textarea v-if="multiline" class="input font-mono text-xs" rows="3" :value="text" :placeholder="placeholder" @input="onInput" />
  <input v-else class="input" :value="text" :placeholder="placeholder" @input="onInput" />
</template>
