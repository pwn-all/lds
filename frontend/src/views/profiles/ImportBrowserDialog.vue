<script setup lang="ts">
import FilePicker from '../../components/FilePicker.vue'
import { ref } from 'vue'
import { api } from '../../api/client'
import Field from '../../components/Field.vue'
import InfoTip from '../../components/InfoTip.vue'
import Modal from '../../components/Modal.vue'
import { useProfiles } from '../../stores/profiles'
import { useUi } from '../../stores/ui'

const emit = defineEmits<{ close: [] }>()
const store = useProfiles()
const ui = useUi()
const source = ref('chrome')
const name = ref('')
const bookmarks = ref<File | null>(null)
const preferences = ref<File | null>(null)
const busy = ref(false)

function pick(event: Event): File | null {
  return (event.target as HTMLInputElement).files?.[0] ?? null
}

async function importFiles(): Promise<void> {
  if (busy.value) return
  busy.value = true
  try {
    const body = new FormData()
    body.set('source', source.value)
    body.set('name', name.value.trim())
    if (bookmarks.value) body.set('bookmarks', bookmarks.value)
    if (preferences.value) body.set('preferences', preferences.value)
    const result = await api<{ bookmarks: number; skipped_bookmarks: number }>('imports/browser', { method: 'POST', body })
    await store.load().catch((error) => ui.error(error, 'Profile list could not be refreshed'))
    ui.toast({
      kind: 'success',
      title: 'Browser profile imported',
      message: result.skipped_bookmarks ? result.bookmarks + ' bookmarks imported. '
        + result.skipped_bookmarks + ' unsupported links skipped.' : undefined,
    })
    emit('close')
  } catch (error) {
    ui.error(error, 'Browser profile could not be imported')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal title="Import from browser" size="md" @close="!busy && emit('close')">
    <template #header>
      <InfoTip label="Which files">
        Select the Bookmarks file, the Preferences file, or both from the source profile folder. LDS creates a new profile with links, languages and startup pages.
      </InfoTip>
    </template>
    <form id="browser-import" class="space-y-4" @submit.prevent="importFiles">
      <Field label="Source browser">
        <select v-model="source" class="input">
          <option value="chrome">Google Chrome</option>
          <option value="edge">Microsoft Edge</option>
          <option value="brave">Brave</option>
        </select>
      </Field>
      <Field label="New profile name">
        <input v-model="name" class="input" maxlength="128" required />
      </Field>
      <Field label="Bookmarks file">
        <FilePicker @change="bookmarks = pick($event)" />
      </Field>
      <Field label="Preferences file">
        <FilePicker @change="preferences = pick($event)" />
      </Field>
    </form>
    <template #footer>
      <button class="btn btn-text" :disabled="busy" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" form="browser-import" :disabled="busy || !name.trim() || (!bookmarks && !preferences)">
        {{ busy ? 'Importing…' : 'Import profile' }}
      </button>
    </template>
  </Modal>
</template>
