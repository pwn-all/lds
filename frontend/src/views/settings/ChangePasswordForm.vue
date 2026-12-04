<script setup lang="ts">
import { ref } from 'vue'
import { api, ApiError } from '../../api/client'
import Field from '../../components/Field.vue'
import { provideFieldErrors } from '../../components/fieldErrors'
import { useUi } from '../../stores/ui'

const emit = defineEmits<{ done: [] }>()
const ui = useUi()
const current = ref('')
const next = ref('')
const repeat = ref('')
const busy = ref(false)
const errors = ref<Record<string, string>>({})
provideFieldErrors(errors)

async function submit(): Promise<void> {
  if (next.value !== repeat.value) {
    errors.value = { repeat: 'passwords differ' }
    return
  }
  busy.value = true
  errors.value = {}
  try {
    await api('auth/password', { method: 'POST', body: { current: current.value, new: next.value } })
    ui.toast({ kind: 'success', title: 'Password changed' })
    current.value = next.value = repeat.value = ''
    emit('done')
  } catch (e) {
    if (e instanceof ApiError && e.status === 422) errors.value = e.fieldErrors
    else ui.error(e, 'Password not changed')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <!-- three fields in a row where there is room (Settings, Workspace), one column in the dialog -->
  <form class="@container space-y-3" @submit.prevent="submit">
    <div class="grid gap-3 @2xl:grid-cols-3">
    <Field label="Current password" path="current">
      <input v-model="current" class="input" type="password" autocomplete="current-password" required />
    </Field>
    <Field label="New password" path="new" hint="At least 10 characters">
      <input v-model="next" class="input" type="password" autocomplete="new-password" minlength="10" required />
    </Field>
    <Field label="Repeat new password" path="repeat">
      <input v-model="repeat" class="input" type="password" autocomplete="new-password" required />
    </Field>
    </div>
    <button class="btn btn-primary" :disabled="busy">Change password</button>
  </form>
</template>
