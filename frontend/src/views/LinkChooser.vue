<script setup lang="ts">
// A link from the desktop (`lds open`, LDS as default browser) waits for the person to choose a profile.
import { computed, onBeforeUnmount, ref, useId } from 'vue'
import { api } from '../api/client'
import { onEvent } from '../api/events'
import Field from '../components/Field.vue'
import Modal from '../components/Modal.vue'
import TruncText from '../components/TruncText.vue'
import { useProfiles } from '../stores/profiles'
import { useUi } from '../stores/ui'

const profiles = useProfiles()
const ui = useUi()
const link = ref<{ request_id: string; url: string } | null>(null)
const chosen = ref('')
const always = ref(false)
const busy = ref(false)
const formId = useId() // the footer's Open submits the form from outside it
const browsers = computed(() => profiles.items.filter((p) => p.runtime !== 'android_avd' && !p.archived_at))

const off = onEvent(async (e) => {
  if (e.type !== 'links.choose') return
  try {
    link.value = await api<{ request_id: string; url: string }>(`open/pending/${encodeURIComponent(e.request_id)}`)
    if (!profiles.items.length) await profiles.load()
    if (!browsers.value.some((profile) => profile.id === chosen.value)) chosen.value = browsers.value[0]?.id || ''
  } catch (err) {
    ui.error(err, 'Link not shown')
  }
})
onBeforeUnmount(off)

async function open(): Promise<void> {
  const current = link.value
  const profileId = chosen.value
  const remember = always.value
  if (!current || !profileId || busy.value) return
  busy.value = true
  try {
    await api('open', { method: 'POST', body: { ...current, profile_id: profileId } })
    if (link.value?.request_id === current.request_id) link.value = null
    if (remember) await api('open/settings', { method: 'PUT', body: { default_profile_id: profileId } })
  } catch (err) {
    ui.error(err, 'Link not opened')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal v-if="link" title="Open the link in a profile" size="sm" @close="link = null">
    <form :id="formId" class="space-y-4" @submit.prevent="open">
      <p class="flex rounded-lg bg-low px-3 py-2"><TruncText :text="link.url" mono copy /></p>
      <Field label="Profile (started if it is not running)">
        <select v-model="chosen" class="input" required autofocus>
          <option v-for="p in browsers" :key="p.id" :value="p.id">{{ p.name }} — {{ p.status }}</option>
        </select>
      </Field>
      <label class="flex items-center gap-2">
        <input v-model="always" type="checkbox" /> Open links in this profile from now on (Settings → Links)
      </label>
    </form>
    <template #footer>
      <button type="button" class="btn btn-text" @click="link = null">Ignore</button>
      <button class="btn btn-primary" :form="formId" :disabled="busy || !chosen">Open</button>
    </template>
  </Modal>
</template>
