<script setup lang="ts">
import { ref } from 'vue'
import { api, formData } from '../../api/client'
import type { NetworkImportResult } from '../../api/types'
import Field from '../../components/Field.vue'
import Icon from '../../components/Icon.vue'
import Modal from '../../components/Modal.vue'
import { useCatalog } from '../../stores/catalog'
import { useUi } from '../../stores/ui'

// WireGuard .conf, OpenVPN .ovpn or an OpenSSH client config: preview (dry run) first, then create.
const emit = defineEmits<{ close: [] }>()
const ui = useUi()
const catalog = useCatalog()
const file = ref<File | null>(null)
const picker = ref<HTMLInputElement>()
const name = ref('')
const preview = ref<NetworkImportResult | null>(null)
const busy = ref(false)

async function post(dry: boolean): Promise<NetworkImportResult> {
  return api<NetworkImportResult>('networks/import', {
    method: 'POST',
    body: formData(file.value!, { name: name.value.trim() || null, dry_run: dry }),
  })
}

async function submit(): Promise<void> {
  busy.value = true
  try {
    if (!preview.value) {
      preview.value = await post(true)
      return
    }
    const r = await post(false)
    await catalog.loadNetworks()
    ui.toast({ kind: 'success', title: `Imported ${r.networks.length} network(s)`, message: r.networks.map((n) => n.name).join(', ') })
    emit('close')
  } catch (e) {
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
  <Modal title="Import WireGuard / OpenVPN / SSH config" size="md" @close="emit('close')">
    <form id="net-import" class="space-y-4" @submit.prevent="submit">
      <Field label="File" hint="WireGuard .conf, OpenVPN .ovpn, or an OpenSSH client config (one network per Host)">
        <!-- the native input stays (sr-only) for its label and set_input_files; the button opens it -->
        <input ref="picker" class="sr-only" type="file" accept=".conf,.ovpn,.config,text/plain" tabindex="-1" required @change="pick" />
        <div class="flex min-w-0 items-center gap-3">
          <button type="button" class="btn" autofocus @click="picker?.click()"><Icon name="file-up" />Choose file…</button>
          <span class="min-w-0 truncate" :class="file ? '' : 'text-muted'">{{ file?.name ?? 'No file chosen' }}</span>
        </div>
      </Field>
      <Field label="Name (optional)" hint="Default: derived from the file / Host entries">
        <input v-model="name" class="input" maxlength="128" @change="preview = null" />
      </Field>
      <div v-if="preview" class="space-y-2" role="status" aria-label="Import preview">
        <p class="font-medium">Preview ({{ preview.kind }}) — nothing created yet</p>
        <ul class="list rounded-lg border border-line">
          <li v-for="n in preview.networks" :key="n.name" class="flex-wrap gap-x-2 gap-y-0">
            <b>{{ n.name }}</b> <span class="chip font-mono uppercase">{{ n.kind }}</span>
            <span v-if="n.inline_blocks.length" class="text-xs text-muted"> · inline {{ n.inline_blocks.join(', ') }} stored as secrets</span>
          </li>
        </ul>
        <ul v-if="preview.warnings.length" class="note note-warn space-y-1 text-xs">
          <li v-for="w in preview.warnings" :key="w" class="flex gap-1.5"><Icon name="alert-triangle" :size="14" class="text-warn-icon" />{{ w }}</li>
        </ul>
      </div>
    </form>
    <template #footer>
      <button class="btn btn-text" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" form="net-import" :disabled="busy || !file">
        {{ busy ? 'Working…' : preview ? `Create ${preview.networks.length} network(s)` : 'Preview' }}
      </button>
    </template>
  </Modal>
</template>
