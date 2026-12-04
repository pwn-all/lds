<script setup lang="ts">
// Copies a long read-only value (UA, seed, hash, path, token, snippet); named "Copy" or "Copy {what}" by sr-only text.
import { useUi } from '../stores/ui'
import Icon from './Icon.vue'

const props = defineProps<{ value: string; what?: string }>()
const ui = useUi()

async function copy(): Promise<void> {
  try {
    await navigator.clipboard.writeText(props.value)
    ui.toast({ kind: 'success', title: 'Copied' })
  } catch (e) {
    ui.error(e, 'Not copied')
  }
}
</script>

<template>
  <button type="button" class="btn btn-icon btn-sm" data-tip="Copy" @click="copy">
    <Icon name="copy" /><span class="sr-only">{{ what ? `Copy ${what}` : 'Copy' }}</span>
  </button>
</template>
