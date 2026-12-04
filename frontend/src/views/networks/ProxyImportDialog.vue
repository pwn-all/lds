<script setup lang="ts">
import { ref } from 'vue'
import { api } from '../../api/client'
import type { ProxyImportResult } from '../../api/types'
import Field from '../../components/Field.vue'
import Modal from '../../components/Modal.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import { useCatalog } from '../../stores/catalog'
import { useUi } from '../../stores/ui'

// Bulk proxy import: preview (dry run) with an error per line first, then create the valid lines.
const emit = defineEmits<{ close: [] }>()
const ui = useUi()
const catalog = useCatalog()
const text = ref('')
const kind = ref<'http' | 'https' | 'socks4' | 'socks4a' | 'socks5'>('http')
const prefix = ref('')
const preview = ref<ProxyImportResult | null>(null)
const busy = ref(false)

async function post(dry: boolean): Promise<ProxyImportResult> {
  return api<ProxyImportResult>('networks/import-proxies', {
    method: 'POST',
    body: { text: text.value, kind: kind.value, name_prefix: prefix.value, dry_run: dry },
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
    ui.toast({
      kind: r.errors ? 'info' : 'success',
      title: `Imported ${r.created.length} proxy network(s)`,
      message: r.errors ? `${r.errors} line(s) skipped` : undefined,
    })
    emit('close')
  } catch (e) {
    ui.error(e, 'Import failed')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal title="Import proxies" size="md" @close="emit('close')">
    <form id="proxy-import" class="space-y-4" @submit.prevent="submit">
      <Field
        label="Proxies, one per line"
        help="host:port, host:port:user:pass, user:pass@host:port, or a URL: http://, https://, socks4://, socks4a://, socks5://, socks5h:// (LDS's SOCKS5 always lets the proxy resolve names). IPv6 proxies need the URL form with [brackets]. Lines starting with # are skipped."
      >
        <textarea
          v-model="text"
          class="input h-48 font-mono text-xs"
          spellcheck="false"
          autocomplete="off"
          required
          :placeholder="'203.0.113.10:8080\nsocks5://user:pass@203.0.113.11:1080'"
          @input="preview = null"
        />
      </Field>
      <div class="grid gap-4 sm:grid-cols-2">
        <Field label="Type of lines without a scheme">
          <select v-model="kind" class="input" @change="preview = null">
            <option value="http">HTTP</option><option value="https">HTTPS</option><option value="socks5">SOCKS5</option>
            <option value="socks4a">SOCKS4a</option><option value="socks4">SOCKS4</option>
          </select>
        </Field>
        <Field label="Name prefix (optional)" hint="Names are host:port and the user name">
          <input v-model="prefix" class="input" maxlength="64" @input="preview = null" />
        </Field>
      </div>
      <div v-if="preview" class="space-y-2" role="status" aria-label="Import preview">
        <p class="font-medium">
          Preview — nothing created yet: {{ preview.valid }} valid, {{ preview.errors }} with errors (skipped)
        </p>
        <div class="tbl-scroll rounded-lg border border-line">
          <table class="tbl tbl-dense">
            <thead><tr><th>Line</th><th>Network</th><th>Type</th><th>User</th><th>Result</th></tr></thead>
            <tbody>
              <tr v-for="i in preview.items" :key="i.line">
                <td class="text-right tabular-nums">{{ i.line }}</td>
                <td class="font-mono text-xs">{{ i.name ?? '' }}</td>
                <td class="uppercase">{{ i.kind ?? '' }}</td>
                <td>{{ i.username ?? '' }}<span v-if="i.password" class="text-muted"> · password (secret store)</span></td>
                <td><StatusBadge v-if="i.ok" status="ok" /><span v-else class="text-danger">{{ i.error }}</span></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <p class="text-xs text-muted">Passwords go to the secret store and are never shown again. Run each network's test afterwards.</p>
    </form>
    <template #footer>
      <button class="btn btn-text" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" form="proxy-import" :disabled="busy || !text.trim() || (preview !== null && !preview.valid)">
        {{ busy ? 'Working…' : preview ? `Create ${preview.valid} network(s)` : 'Preview' }}
      </button>
    </template>
  </Modal>
</template>
