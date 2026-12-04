<script setup lang="ts">
// Connect an agent (Claude Code, another MCP client, the SDKs): a new automation token, shown once, in ready snippets.
import { computed, ref } from 'vue'
import { api, apiUrl } from '../../api/client'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import Section from '../../components/Section.vue'
import { useUi } from '../../stores/ui'

const props = defineProps<{ tokenName?: string }>()
const emit = defineEmits<{ created: [] }>()
const ui = useUi()
const token = ref<string | null>(null)
const busy = ref(false)
const shown = computed(() => token.value ?? '<automation token>')
const mcpUrl = apiUrl('mcp').toString()
const ldsUrl = new URL('../..', apiUrl('')).toString().replace(/\/$/, '')
const httpConfig = computed(() =>
  JSON.stringify({ mcpServers: { lds: { type: 'http', url: mcpUrl, headers: { Authorization: `Bearer ${shown.value}` } } } }, null, 2),
)
const stdioConfig = computed(() =>
  JSON.stringify({ mcpServers: { lds: { command: 'lds', args: ['mcp', '--url', ldsUrl], env: { LDS_TOKEN: shown.value } } } }, null, 2),
)
const claudeCode = computed(() => `claude mcp add --transport http lds ${mcpUrl} --header "Authorization: Bearer ${shown.value}"`)
const sdk = computed(() => `LDS_URL=${ldsUrl} LDS_TOKEN=${shown.value}`)

async function create(): Promise<void> {
  busy.value = true
  try {
    const name = `${props.tokenName ?? 'agent'} ${new Date().toISOString().slice(0, 16).replace('T', ' ')}`
    token.value = (await api<{ token: string }>('auth/tokens', { method: 'POST', body: { name: name.slice(0, 128), scope: 'automation' } })).token
    emit('created')
  } catch (e) {
    ui.error(e, 'Token not created')
  } finally {
    busy.value = false
  }
}

async function copy(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
    ui.toast({ kind: 'success', title: 'Copied to the clipboard' })
  } catch {
    ui.toast({ kind: 'error', title: 'Clipboard unavailable', message: 'Select the text and copy it manually.' })
  }
}
</script>

<template>
  <Section hid="h-agent-setup" title="Connect an agent (MCP, SDK)" card>
    <template #help>
      <InfoTip label="Connect an agent (MCP, SDK)">
        The agent's tools (snapshot, click, type, screenshot, handoff …) control profiles.
        An <b>automation token</b> gives the agent access to these tools.
      </InfoTip>
      <InfoTip kind="warn" label="Connect an agent (MCP, SDK)">
        Only profiles where you enabled Automation and restarted the browser.
      </InfoTip>
    </template>
    <!-- the card's one action in its head, the one-time notice next to it -->
    <template #actions>
      <span v-if="token" class="chip-caveat" role="status"><Icon name="alert-triangle" :size="14" />Shown once: copy a snippet now.</span>
      <button class="btn btn-primary" :disabled="busy || !!token" @click="create"><Icon name="key-round" />Create an automation token</button>
    </template>
    <!-- the one-line snippets open, the two JSON configs folded (Copy works on a folded one) -->
    <div class="space-y-3">
      <div
        v-for="[label, text, fold] in [['Claude Code (HTTP)', claudeCode, false], ['MCP client config, HTTP', httpConfig, true], ['MCP client config, stdio (lds mcp)', stdioConfig, true], ['SDK environment', sdk, false]] as const"
        :key="label"
        class="flex items-start gap-1"
      >
        <details v-if="fold" class="min-w-0 flex-1">
          <summary class="label mb-0 inline-flex min-h-7 items-center">{{ label }}</summary>
          <pre class="mt-1 overflow-x-auto rounded-lg bg-low p-3 font-mono text-xs">{{ text }}</pre>
        </details>
        <div v-else class="min-w-0 flex-1">
          <span class="label mb-0 inline-flex min-h-7 items-center">{{ label }}</span>
          <pre class="mt-1 overflow-x-auto rounded-lg bg-low p-3 font-mono text-xs">{{ text }}</pre>
        </div>
        <button class="btn btn-icon btn-sm shrink-0" :aria-label="`Copy: ${label}`" data-tip="Copy" data-tip-end @click="copy(text)"><Icon name="copy" /></button>
      </div>
    </div>
  </Section>
</template>
