<script setup lang="ts">
import { ref } from 'vue'
import { api, ApiError } from '../../api/client'
import type { Profile } from '../../api/types'
import Field from '../../components/Field.vue'
import Modal from '../../components/Modal.vue'
import { provideFieldErrors } from '../../components/fieldErrors'
import { useProfiles } from '../../stores/profiles'
import { useUi } from '../../stores/ui'

const props = defineProps<{ profile: Profile }>()
const emit = defineEmits<{ close: [] }>()
const ui = useUi()
const store = useProfiles()
const form = ref({ name: '', count: 1, include_user_data: false, include_network: true })
const errors = ref<Record<string, string>>({})
const busy = ref(false)
provideFieldErrors(errors)

async function submit(): Promise<void> {
  busy.value = true
  errors.value = {}
  try {
    const out = await api<Profile[]>(store.path(props.profile.id, '/clone'), {
      method: 'POST',
      body: { ...form.value, name: form.value.name || null },
    })
    out.forEach(store.upsert)
    ui.toast({ kind: 'success', title: `Cloned ${props.profile.name}`, message: `${out.length} new profile(s)` })
    emit('close')
  } catch (e) {
    if (e instanceof ApiError && e.status === 422) errors.value = e.fieldErrors
    ui.error(e, 'Clone failed')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal :title="`Clone ${profile.name}`" size="sm" @close="emit('close')">
    <form id="clone-form" class="space-y-4" @submit.prevent="submit">
      <Field label="Name" path="name" hint="Empty: derived from the source name">
        <input v-model="form.name" class="input" maxlength="128" />
      </Field>
      <Field label="Number of copies" path="count">
        <input v-model.number="form.count" class="input w-32" type="number" min="1" max="500" required />
      </Field>
      <div>
        <label class="opt-label">
          <input v-model="form.include_user_data" type="checkbox" aria-describedby="clone-data-hint" />
          Copy browser data (cookies, storage, history)
        </label>
        <span id="clone-data-hint" class="hint ml-[26px]">Off: the clones start with an empty user-data-dir.</span>
      </div>
      <div>
        <label class="opt-label">
          <input v-model="form.include_network" type="checkbox" aria-describedby="clone-net-hint" />
          Keep the network assignment
        </label>
        <span id="clone-net-hint" class="hint ml-[26px]">Only the reference is copied; secrets are never duplicated.</span>
      </div>
    </form>
    <template #footer>
      <button class="btn btn-text" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" form="clone-form" :disabled="busy">Clone</button>
    </template>
  </Modal>
</template>
