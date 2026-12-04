<script setup lang="ts">
import FilePicker from '../../components/FilePicker.vue'
import { ref } from 'vue'
import { api, formData } from '../../api/client'
import type { PackagePreview, PackageSyncPreview } from '../../api/types'
import Field from '../../components/Field.vue'
import Icon from '../../components/Icon.vue'
import Modal from '../../components/Modal.vue'
import { useProfiles } from '../../stores/profiles'
import { useUi } from '../../stores/ui'

// Two steps: a dry run shows what the package contains and what will not carry over, then the import.
const emit = defineEmits<{ close: [] }>()
const ui = useUi()
const store = useProfiles()
const file = ref<File | null>(null)
const mode = ref<'new' | 'replace' | 'merge' | 'sync'>('new')
const target = ref('')
const passphrase = ref('')
const preview = ref<PackagePreview | PackageSyncPreview | null>(null)
const busy = ref(false)
const MODES = {
  new: 'New profile',
  replace: 'Replace an existing profile (its settings and, if included, browser data)',
  merge: 'Merge into an existing profile (environment, permissions, start URLs, tags, notes)',
  sync: 'Synchronize portable settings into an existing profile',
}

function post(m: string): Promise<PackagePreview | PackageSyncPreview> {
  return api<PackagePreview | PackageSyncPreview>('imports/package', {
    method: 'POST',
    body: formData(file.value!, {
      mode: m,
      passphrase: mode.value === 'sync' ? null : passphrase.value,
      target_profile_id: mode.value === 'new' ? null : target.value,
      sync_revision: preview.value && 'sync_revision' in preview.value ? preview.value.sync_revision : null,
    }),
  })
}

async function dryRun(): Promise<void> {
  busy.value = true
  try {
    preview.value = await post(mode.value === 'sync' ? 'sync_preview' : 'dry_run')
  } catch (e) {
    ui.error(e, 'Package rejected')
  } finally {
    busy.value = false
  }
}

async function importPackage(): Promise<void> {
  busy.value = true
  try {
    const r = await post(mode.value)
    const action = mode.value === 'sync' ? 'Synchronized' : 'Imported'
    ui.toast({ kind: r.warnings.length ? 'info' : 'success', title: `${action} ${r.profile}`, message: r.warnings.join('; ') || undefined })
    await store.load()
    emit('close')
  } catch (e) {
    if (mode.value === 'sync') preview.value = null
    ui.error(e, 'Import failed')
  } finally {
    busy.value = false
  }
}

function pick(e: Event): void {
  file.value = (e.target as HTMLInputElement).files?.[0] ?? null
  preview.value = null
}
</script>

<template>
  <Modal title="Import profile package" size="md" @close="emit('close')">
    <form id="pkg-form" class="space-y-4" @submit.prevent="preview ? importPackage() : dryRun()">
      <Field label="Package file (.ldsprofile)">
        <FilePicker accept=".ldsprofile,.zip" required @change="pick" />
      </Field>
      <fieldset class="space-y-1">
        <legend class="label mb-1">Mode</legend>
        <label v-for="(label, m) in MODES" :key="m" class="opt-label flex min-h-7 items-start">
          <input v-model="mode" type="radio" :value="m" class="mt-0.5" @change="preview = null" /> {{ label }}
        </label>
      </fieldset>
      <Field v-if="mode !== 'new'" label="Target profile">
        <select v-model="target" class="input" required @change="preview = null">
          <option value="" disabled>Choose a profile</option>
          <option v-for="p in store.items" :key="p.id" :value="p.id">{{ p.name }} ({{ p.status }})</option>
        </select>
      </Field>
      <Field v-if="mode !== 'sync'" label="Passphrase (if the package has encrypted secrets or browser data)">
        <input v-model="passphrase" class="input" type="password" autocomplete="off" @change="preview = null" />
      </Field>

      <div v-if="preview && 'sync_fields' in preview" class="rounded-xl bg-low p-4" role="status" aria-label="Synchronization preview">
        <p>Copy portable settings from <strong>{{ preview.source_profile }}</strong> to <strong>{{ preview.profile }}</strong>.</p>
        <ul v-if="preview.sync_fields.length" class="mt-2 list-disc space-y-0.5 pl-5 text-xs">
          <li v-for="field in preview.sync_fields" :key="field">{{ field }}</li>
        </ul>
        <p v-else class="mt-2 text-xs text-muted">Portable settings already match.</p>
      </div>
      <div v-else-if="preview" class="rounded-xl bg-low p-4" role="status" aria-label="Import preview">
        <p class="mb-2 font-semibold">Preview (dry run — nothing imported yet)</p>
        <dl class="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-xs">
          <dt class="text-muted">Profile</dt><dd>{{ preview.profile }}</dd>
          <dt class="text-muted">Network</dt><dd>{{ preview.network ?? 'none' }}</dd>
          <dt class="text-muted">Camera</dt><dd>{{ preview.camera ?? 'none' }}</dd>
          <dt class="text-muted">Template</dt><dd>{{ preview.template ?? 'none' }}</dd>
          <dt class="text-muted">Browser data</dt><dd>{{ preview.user_data ? (preview.user_data_encrypted ? 'included (encrypted)' : 'included') : 'not included' }}</dd>
          <dt class="text-muted">Secrets</dt><dd>{{ preview.secrets ? 'decrypted with the passphrase' : 'none imported' }}</dd>
        </dl>
        <ul v-if="preview.warnings.length" class="mt-3 space-y-1 text-xs">
          <li v-for="w in preview.warnings" :key="w" class="note note-warn flex items-start gap-1.5">
            <Icon name="alert-triangle" :size="14" class="mt-0.5 shrink-0 text-warn-icon" />{{ w }}
          </li>
        </ul>
      </div>
    </form>
    <template #footer>
      <button class="btn btn-text" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" form="pkg-form" :disabled="busy || !file">
        {{ busy ? 'Working…' : preview ? (mode === 'sync' ? 'Synchronize' : `Import (${mode})`) : 'Preview (dry run)' }}
      </button>
    </template>
  </Modal>
</template>
