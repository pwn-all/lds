<script setup lang="ts">
import FilePicker from '../../components/FilePicker.vue'
import { computed, ref } from 'vue'
import { api, formData } from '../../api/client'
import type { CookieImportResult, Profile } from '../../api/types'
import Field from '../../components/Field.vue'
import Icon from '../../components/Icon.vue'
import Modal from '../../components/Modal.vue'
import { useProfiles } from '../../stores/profiles'
import { useUi } from '../../stores/ui'

// Two steps, as for packages: a dry run shows what the file holds and what is skipped, then the import.
const props = defineProps<{ profile: Profile }>()
const emit = defineEmits<{ close: [] }>()
const ui = useUi()
const store = useProfiles()
const file = ref<File | null>(null)
const preview = ref<CookieImportResult | null>(null)
const busy = ref(false)
const running = computed(() => (store.byId.get(props.profile.id) ?? props.profile).status === 'RUNNING')

function post(dryRun: boolean): Promise<CookieImportResult> {
  return api<CookieImportResult>(store.path(props.profile.id, '/cookies/import'), {
    method: 'POST',
    body: formData(file.value!, { dry_run: String(dryRun) }),
  })
}

async function run(dryRun: boolean): Promise<void> {
  busy.value = true
  try {
    const r = await post(dryRun)
    if (dryRun) {
      preview.value = r
      return
    }
    const failed = r.failed_count ?? 0
    ui.toast({
      kind: failed ? 'info' : 'success',
      title: `Imported ${r.imported ?? 0} cookie(s)`,
      message: failed ? `${failed} refused by Chromium: ${(r.failed ?? []).map((f) => `${f.name} (${f.domain})`).join(', ')}` : undefined,
    })
    emit('close')
  } catch (e) {
    ui.error(e, dryRun ? 'Cookie file rejected' : 'Import failed')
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
  <Modal :title="`Import cookies — ${profile.name}`" size="md" @close="emit('close')">
    <form id="cookies-form" class="space-y-4" @submit.prevent="run(!preview)">
      <Field label="Cookie file (JSON or Netscape cookies.txt)">
        <FilePicker accept=".json,.txt" required @change="pick" />
      </Field>
      <!-- a security caveat at the point of an irreversible import: always visible -->
      <p class="note note-warn flex items-start gap-1.5 text-xs">
        <Icon name="alert-triangle" :size="14" class="mt-0.5 shrink-0 text-warn-icon" />
        Cookie files are not encrypted: anyone who has the file can use these sessions. Delete it after the import.
      </p>
      <div v-if="preview" class="rounded-xl bg-low p-4" role="status" aria-label="Import preview">
        <p class="mb-2 font-semibold">Preview (dry run — nothing imported yet)</p>
        <dl class="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-xs">
          <dt class="text-muted">Format</dt><dd>{{ preview.format }}</dd>
          <dt class="text-muted">Cookies</dt><dd>{{ preview.cookies }}</dd>
          <dt class="text-muted">Sites</dt>
          <dd>{{ Object.entries(preview.domains).map(([d, n]) => `${d} (${n})`).join(', ') || 'none' }}</dd>
          <dt class="text-muted">Skipped</dt><dd>{{ preview.skipped_count }}</dd>
        </dl>
        <ul v-if="preview.skipped.length" class="mt-2 list-disc space-y-0.5 pl-5 text-xs">
          <li v-for="s in preview.skipped" :key="s.row">row {{ s.row }}: {{ s.reason }}</li>
        </ul>
        <ul v-if="preview.warnings.length" class="mt-3 space-y-1 text-xs">
          <li v-for="w in preview.warnings" :key="w" class="note note-warn flex items-start gap-1.5">
            <Icon name="alert-triangle" :size="14" class="mt-0.5 shrink-0 text-warn-icon" />{{ w }}
          </li>
        </ul>
      </div>
      <p v-if="preview && !running" class="hint">Start the profile to import: its running Chromium writes the cookie store.</p>
    </form>
    <template #footer>
      <button class="btn btn-text" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" form="cookies-form" :disabled="busy || !file || (!!preview && !running)">
        {{ busy ? 'Working…' : preview ? `Import ${preview.cookies} cookie(s)` : 'Preview (dry run)' }}
      </button>
    </template>
  </Modal>
</template>
