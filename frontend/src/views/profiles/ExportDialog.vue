<script setup lang="ts">
import { ref } from 'vue'
import { api, apiUrl, ApiError } from '../../api/client'
import type { Profile } from '../../api/types'
import Field from '../../components/Field.vue'
import Icon from '../../components/Icon.vue'
import Modal from '../../components/Modal.vue'
import { provideFieldErrors } from '../../components/fieldErrors'
import { useProfiles } from '../../stores/profiles'
import { useUi } from '../../stores/ui'
import { fmtBytes } from '../../util'

const props = defineProps<{ profile: Profile }>()
const emit = defineEmits<{ close: [] }>()
const ui = useUi()
const store = useProfiles()
const form = ref({ include_user_data: false, include_network: true, passphrase: '' })
const result = ref<{ file: string; size_bytes: number } | null>(null)
const busy = ref(false)
const errors = ref<Record<string, string>>({})
provideFieldErrors(errors)
const keyring = props.profile.storage.password_store === 'os_keyring'

async function exportProfile(): Promise<void> {
  busy.value = true
  errors.value = {}
  try {
    result.value = await api(store.path(props.profile.id, '/export'), {
      method: 'POST',
      body: { ...form.value, passphrase: form.value.passphrase || null },
    })
  } catch (e) {
    if (e instanceof ApiError && e.status === 422) errors.value = e.fieldErrors
    ui.error(e, 'Export failed')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal :title="`Export — ${profile.name}`" size="sm" @close="emit('close')">
    <!-- the keyring warning, the secrets sentence and the passphrase hint stay visible before this irreversible export -->
    <form v-if="!result" id="export-form" class="space-y-4" @submit.prevent="exportProfile">
      <div>
        <label class="opt-label">
          <input v-model="form.include_user_data" type="checkbox" aria-describedby="export-data-hint" />
          Include browser data (cookies, storage, history)
        </label>
        <span id="export-data-hint" class="ml-[26px] mt-1 flex items-start gap-1 text-xs" :class="keyring ? 'note note-warn' : 'text-muted'">
          <Icon v-if="keyring" name="alert-triangle" :size="14" class="mt-px text-warn-icon" />
          {{
            keyring
              ? 'This profile uses the OS keyring password store: its cookies and saved passwords will not decrypt on another machine (not portable).'
              : 'This profile uses the basic password store: its browser data is portable to another machine.'
          }}
        </span>
      </div>
      <div>
        <label class="opt-label">
          <input v-model="form.include_network" type="checkbox" aria-describedby="export-net-hint" />
          Include the network configuration
        </label>
        <span id="export-net-hint" class="hint ml-[26px]">Its secrets are exported only when encrypted with a passphrase.</span>
      </div>
      <Field label="Passphrase (optional, 8+ characters)" path="passphrase" hint="Encrypts network secrets and browser data in the package; without it secrets are left out and browser data is stored unencrypted">
        <input v-model="form.passphrase" class="input" type="password" autocomplete="new-password" minlength="8" />
      </Field>
    </form>
    <div v-else class="space-y-3" role="status">
      <p class="flex items-center gap-2"><Icon name="check" class="text-ok" />Package created: <span class="font-mono">{{ result.file }}</span> ({{ fmtBytes(result.size_bytes) }})</p>
      <a class="btn btn-primary" :href="apiUrl(`exports/${encodeURIComponent(result.file)}`).href" download><Icon name="download" />Download .ldsprofile</a>
    </div>
    <template #footer>
      <button class="btn btn-text" @click="emit('close')">{{ result ? 'Close' : 'Cancel' }}</button>
      <button v-if="!result" class="btn btn-primary" form="export-form" :disabled="busy">{{ busy ? 'Exporting…' : 'Export' }}</button>
    </template>
  </Modal>
</template>
