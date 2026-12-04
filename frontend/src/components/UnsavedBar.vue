<script setup lang="ts">
// Save, Discard and the caller's extra buttons, only while there are unsaved changes (§3.21); the live region stays,
// so the bar's appearance is announced. Save submits the form by id, so it stays the page's one "Save".
defineProps<{ dirty: boolean; busy?: boolean; form: string }>()
const emit = defineEmits<{ discard: [] }>()
</script>

<template>
  <div aria-live="polite" class="sticky bottom-0 z-10">
    <div v-if="dirty" class="unsaved-bar flex flex-wrap items-center gap-2 rounded-xl border border-transparent bg-surface px-4 py-2 shadow-e1 dark:bg-raised">
      <span class="mr-auto font-medium">Unsaved changes</span>
      <button type="button" class="btn btn-text" :disabled="busy" @click="emit('discard')">Discard changes</button>
      <slot />
      <button type="submit" class="btn btn-primary" :form="form" :disabled="busy">{{ busy ? 'Saving…' : 'Save' }}</button>
    </div>
  </div>
</template>
