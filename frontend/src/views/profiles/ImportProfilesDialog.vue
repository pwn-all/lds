<script setup lang="ts">
import FilePicker from '../../components/FilePicker.vue'
import { ref } from 'vue'
import { api, formData } from '../../api/client'
import type { ProfilesImportResult } from '../../api/types'
import Field from '../../components/Field.vue'
import Modal from '../../components/Modal.vue'
import { useProfiles } from '../../stores/profiles'
import { useUi } from '../../stores/ui'

const emit = defineEmits<{ close: [] }>()
const ui = useUi()
const store = useProfiles()
const file = ref<File | null>(null)
const dryRun = ref(true)
const result = ref<ProfilesImportResult | null>(null)
const busy = ref(false)

async function run(dry: boolean): Promise<void> {
  if (!file.value) return
  busy.value = true
  try {
    result.value = await api<ProfilesImportResult>('imports/profiles', { method: 'POST', body: formData(file.value, { dry_run: dry }) })
    if (!dry) {
      ui.toast({ kind: 'success', title: `Created ${result.value.created.length} profile(s)` })
      await store.load()
    }
  } catch (e) {
    ui.error(e, 'Import failed')
  } finally {
    busy.value = false
  }
}

function pick(e: Event): void {
  file.value = (e.target as HTMLInputElement).files?.[0] ?? null
  result.value = null
}
</script>

<template>
  <Modal title="Import profiles from CSV / JSON / YAML / TOML" size="md" @close="emit('close')">
    <form id="rows-form" class="space-y-4" @submit.prevent="run(dryRun)">
      <Field label="File" hint="One profile per CSV row, or a list (or {profiles: [...]}) in JSON, YAML or TOML">
        <FilePicker accept=".csv,.json,.yaml,.yml,.toml" required @change="pick" />
      </Field>
      <label class="opt-label"><input v-model="dryRun" type="checkbox" /> Dry run (validate only, create nothing)</label>
    </form>
    <div v-if="result" class="mt-5 space-y-3" role="status">
      <p class="rounded-xl bg-low px-4 py-3">
        Format <b>{{ result.format }}</b> · {{ result.valid_rows }} valid row(s) · {{ result.errors.length }} error(s)
        · {{ result.dry_run ? 'dry run — nothing created' : `${result.created.length} created` }}
      </p>
      <table v-if="result.errors.length" class="tbl tbl-dense">
        <thead><tr><th>Row</th><th>Code</th><th>Error</th></tr></thead>
        <tbody>
          <tr v-for="(e, i) in result.errors" :key="i">
            <td class="tabular-nums">{{ e.row }}</td>
            <td class="font-mono text-xs">{{ e.code }}</td>
            <td class="text-xs break-words">
              {{ e.message }}
              <ul v-if="Array.isArray(e.details)" class="mt-0.5 list-disc pl-4">
                <li v-for="(d, j) in e.details as { loc?: (string | number)[]; msg?: string }[]" :key="j">
                  <span class="font-mono">{{ d.loc?.join('.') }}</span>: {{ d.msg }}
                </li>
              </ul>
            </td>
          </tr>
        </tbody>
      </table>
      <button v-if="result.dry_run && result.valid_rows" class="btn btn-primary" :disabled="busy" @click="run(false)">
        Create {{ result.valid_rows }} valid profile(s)
      </button>
    </div>
    <template #footer>
      <button class="btn btn-text" @click="emit('close')">Close</button>
      <button class="btn" :class="result ? '' : 'btn-primary'" form="rows-form" :disabled="busy || !file">{{ dryRun ? 'Validate' : 'Import' }}</button>
    </template>
  </Modal>
</template>
