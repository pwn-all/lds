<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, apiUrl } from '../../api/client'
import type { Profile, ProfileSnapshot } from '../../api/types'
import EmptyState from '../../components/EmptyState.vue'
import Field from '../../components/Field.vue'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import Modal from '../../components/Modal.vue'
import { isActive, useProfiles } from '../../stores/profiles'
import { useUi } from '../../stores/ui'
import { fmtBytes, fmtTime } from '../../util'

const props = defineProps<{ profile: Profile }>()
const emit = defineEmits<{ close: [] }>()
const ui = useUi()
const store = useProfiles()
const snapshots = ref<ProfileSnapshot[]>([])
const note = ref('')
const passphrase = ref('') // optional on create (encrypts the archive); needed to restore an encrypted one
const repeat = ref('') // a typo would make the snapshot unrestorable: create needs it twice
const stopIfRunning = ref(false)
const busy = ref(false)
const verified = ref<Record<string, string>>({})
// Live status from the store (the profile may be stopped while the dialog is open).
const current = computed(() => store.byId.get(props.profile.id) ?? props.profile)
const running = computed(() => isActive(current.value))

async function load(): Promise<void> {
  snapshots.value = await api<ProfileSnapshot[]>(store.path(props.profile.id, '/snapshots'))
}

async function guarded(label: string, fn: () => Promise<unknown>): Promise<void> {
  busy.value = true
  try {
    await fn()
  } catch (e) {
    ui.error(e, `${label} failed`)
  } finally {
    busy.value = false
  }
}

const create = () =>
  guarded('Snapshot', async () => {
    await api(store.path(props.profile.id, '/snapshot'), {
      method: 'POST',
      body: { note: note.value, stop_if_running: stopIfRunning.value, passphrase: passphrase.value || null },
    })
    note.value = ''
    repeat.value = ''
    ui.toast({ kind: 'success', title: 'Snapshot created' })
    await load()
  })

const verify = (s: ProfileSnapshot) =>
  guarded('Verify', async () => {
    const r = await api<{ ok: boolean; reason?: string; files?: number; mismatched?: string[]; encrypted?: boolean }>(`snapshots/${s.id}/verify`, { method: 'POST' })
    const ok = r.encrypted ? 'archive ok (contents are checked on restore)' : `ok (${r.files} files)`
    verified.value = { ...verified.value, [s.id]: r.ok ? ok : `FAILED: ${r.reason ?? r.mismatched?.join(', ')}` }
  })

async function restore(s: ProfileSnapshot): Promise<void> {
  if (s.encrypted && !passphrase.value) {
    ui.toast({ kind: 'error', title: 'This snapshot is encrypted', message: 'Enter its passphrase above, then restore.' })
    return
  }
  const ok = await ui.confirm({
    title: 'Restore this snapshot?',
    message: `The browser data of ${props.profile.name} is replaced by the snapshot of ${fmtTime(s.created_at)}. Data saved since then is lost.`,
    confirmLabel: 'Restore',
    danger: true,
  })
  if (ok) await guarded('Restore', async () => {
    await api(`snapshots/${s.id}/restore`, { method: 'POST', body: { passphrase: s.encrypted ? passphrase.value : null } })
    ui.toast({ kind: 'success', title: 'Snapshot restored' })
  })
}

async function remove(s: ProfileSnapshot): Promise<void> {
  if (!(await ui.confirm({ title: 'Delete this snapshot?', message: fmtTime(s.created_at), confirmLabel: 'Delete', danger: true }))) return
  await guarded('Delete', async () => {
    await api(`snapshots/${s.id}`, { method: 'DELETE' })
    await load()
  })
}

onMounted(() => void load().catch((e: unknown) => ui.error(e, 'Could not list snapshots')))
</script>

<template>
  <Modal :title="`Snapshots — ${profile.name}`" size="lg" @close="emit('close')">
    <div class="space-y-5">
      <form class="grid gap-3 rounded-xl bg-low p-4 md:grid-cols-2" @submit.prevent="create">
        <Field label="Note" path="note" class="md:col-span-2"><input v-model="note" class="input" maxlength="500" placeholder="before checkout test" /></Field>
        <!-- the passphrase hint stays visible: without the passphrase the snapshot cannot be restored -->
        <Field label="Passphrase (optional, 8+ characters)" path="passphrase" hint="Encrypts the snapshot archive (scrypt + AES-256-GCM); it cannot be restored without it. Also used to restore an encrypted snapshot.">
          <input v-model="passphrase" class="input" type="password" autocomplete="new-password" minlength="8" maxlength="256" />
        </Field>
        <Field v-if="passphrase" label="Repeat passphrase">
          <input v-model="repeat" class="input" type="password" autocomplete="new-password" maxlength="256" />
          <span v-if="repeat && repeat !== passphrase" class="field-error">Passphrases differ</span>
        </Field>
        <label class="opt-label md:col-span-2">
          <input v-model="stopIfRunning" type="checkbox" />
          Stop the profile first if it is running
        </label>
        <div class="flex flex-wrap items-center gap-1 md:col-span-2">
          <button class="btn btn-primary" :disabled="busy || (running && !stopIfRunning) || (!!passphrase && repeat !== passphrase)">Create snapshot</button>
          <InfoTip label="Snapshot of a running profile">
            Chromium keeps its databases open and half-written while it runs; a consistent snapshot needs a stopped profile.
          </InfoTip>
          <span v-if="running" class="hint mt-0">This profile is running now.</span>
        </div>
      </form>

      <div>
        <p v-if="running && snapshots.length" class="hint mt-0 mb-2">Stop the profile to restore</p>
        <table class="tbl">
          <thead><tr><th>Created</th><th>Note</th><th>Size</th><th>Files</th><th>Integrity</th><th><span class="sr-only">Actions</span></th></tr></thead>
          <tbody>
            <tr v-for="s in snapshots" :key="s.id">
              <td class="whitespace-nowrap">{{ fmtTime(s.created_at) }}</td>
              <td>
                {{ s.note }}<span v-if="s.encrypted" class="ml-1 inline-flex items-center gap-0.5 text-xs text-muted"><Icon name="lock" :size="12" />(encrypted)</span>
              </td>
              <td class="text-right tabular-nums">{{ fmtBytes(s.size_bytes) }}</td>
              <td class="text-right tabular-nums">{{ s.file_count }}</td>
              <td class="text-xs" :class="verified[s.id]?.startsWith('FAILED') ? 'text-danger' : 'text-ok'">{{ verified[s.id] ?? '' }}</td>
              <td class="text-right whitespace-nowrap">
                <button class="btn btn-text btn-sm" :disabled="busy" @click="verify(s)">Verify</button>
                <button class="btn btn-text btn-sm" :disabled="busy || running" @click="restore(s)">Restore</button>
                <a class="btn btn-text btn-sm" :href="apiUrl(`snapshots/${s.id}/download`).href" download>Download</a>
                <button class="btn btn-text btn-sm danger" :disabled="busy" @click="remove(s)">Delete</button>
              </td>
            </tr>
            <tr v-if="!snapshots.length"><td colspan="6" class="border-0"><EmptyState icon="history" title="No snapshots" /></td></tr>
          </tbody>
        </table>
      </div>
    </div>
    <template #footer><button class="btn btn-text" @click="emit('close')">Close</button></template>
  </Modal>
</template>
