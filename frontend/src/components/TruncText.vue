<script setup lang="ts">
// A value cut with an ellipsis (§3.13). When it is cut, or `full` differs from the shown text, it becomes a button
// (named by its own text) whose lazy popover holds the full value and a Copy button: no hover title, one copy in the DOM.
// mode="middle" shortens IDs and hashes in the middle (671209ad…a6b1). The dotted underline means "cut": a value that
// is whole but has details (`full`: a description, an exact time) underlines only on hover and focus, so a table of
// whole values stays calm.
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import CopyButton from './CopyButton.vue'
import InfoTip from './InfoTip.vue'

const props = defineProps<{ text: string; full?: string; mode?: 'end' | 'middle'; copy?: boolean; mono?: boolean }>()
const el = ref<HTMLElement>()
const cut = ref(false)
const shown = computed(() => (props.mode === 'middle' && props.text.length > 16 ? `${props.text.slice(0, 8)}…${props.text.slice(-4)}` : props.text))
const value = computed(() => props.full ?? props.text)
const tip = computed(() => cut.value || value.value !== shown.value)
const shortened = computed(() => cut.value || shown.value !== props.text)
let ro: ResizeObserver | undefined

function measure(): void {
  const t = el.value?.querySelector<HTMLElement>('.trunc')
  cut.value = !!t && t.scrollWidth > t.clientWidth
}
onMounted(() => {
  measure()
  ro = new ResizeObserver(measure)
  if (el.value) ro.observe(el.value)
})
onBeforeUnmount(() => ro?.disconnect())
</script>

<template>
  <span ref="el" class="inline-flex max-w-full min-w-0 align-bottom">
    <InfoTip v-if="tip" :label="shown" kind="info" lazy :trigger-class="shortened ? 'trunc min-w-0' : 'trunc trunc-details min-w-0'" :class="{ 'font-mono': mono }" class="max-w-full">
      <template #trigger>{{ shown }}</template>
      <div class="flex items-start gap-2">
        <span class="min-w-0 flex-1" :class="mono ? 'font-mono text-xs break-all' : 'break-words'">{{ value }}</span>
        <CopyButton v-if="copy" :value="value" />
      </div>
    </InfoTip>
    <span v-else class="trunc" :class="{ 'font-mono': mono }">{{ shown }}</span>
  </span>
</template>
