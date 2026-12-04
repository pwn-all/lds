<script setup lang="ts">
import { useUi } from '../stores/ui'
import Modal from './Modal.vue'

const ui = useUi()
// A destructive confirm starts on Cancel (Enter does not delete); password fields take the focus first either way.
</script>

<template>
  <Modal v-if="ui.confirmRequest" :title="ui.confirmRequest.title" size="sm" @close="ui.settleConfirm(false)">
    <p class="whitespace-pre-line">{{ ui.confirmRequest.message }}</p>
    <label v-if="ui.confirmRequest.option" class="mt-3 flex items-start gap-2">
      <input v-model="ui.confirmRequest.option.value" type="checkbox" class="mt-0.5 shrink-0" />
      <span>{{ ui.confirmRequest.option.label }}</span>
    </label>
    <form v-if="ui.confirmRequest.inputs" class="mt-3 space-y-2" @submit.prevent="ui.settleConfirm(true)">
      <label v-for="(f, i) in ui.confirmRequest.inputs" :key="i" class="block">
        <span class="label">{{ f.label }}</span>
        <input v-model="f.value" type="password" class="input w-full" :autocomplete="f.autocomplete" :autofocus="i === 0" />
      </label>
      <button type="submit" class="hidden" />
    </form>
    <template #footer>
      <button class="btn btn-text" :autofocus="ui.confirmRequest.danger" @click="ui.settleConfirm(false)">Cancel</button>
      <button
        class="btn"
        :class="ui.confirmRequest.danger ? 'btn-danger' : 'btn-primary'"
        :autofocus="!ui.confirmRequest.danger"
        @click="ui.settleConfirm(true)"
      >
        {{ ui.confirmRequest.confirmLabel ?? 'Confirm' }}
      </button>
    </template>
  </Modal>
</template>
