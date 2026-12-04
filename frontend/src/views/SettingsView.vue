<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from '../api/client'
import { STOCK_SOURCES, type ApiToken, type BrowserBuild, type LinkSettings, type SystemInfo, type TokenScope } from '../api/types'
import Field from '../components/Field.vue'
import Icon from '../components/Icon.vue'
import InfoTip from '../components/InfoTip.vue'
import PageHeader from '../components/PageHeader.vue'
import Section from '../components/Section.vue'
import SectionIndex from '../components/SectionIndex.vue'
import StatusBadge from '../components/StatusBadge.vue'
import TruncText from '../components/TruncText.vue'
import { setTheme, theme, type ThemeChoice } from '../composables/theme'
import { useCatalog } from '../stores/catalog'
import { useProfiles } from '../stores/profiles'
import { useUi } from '../stores/ui'
import { fmtTime } from '../util'
import AgentSetupCard from './automation/AgentSetupCard.vue'
import ChangePasswordForm from './settings/ChangePasswordForm.vue'
import DiagnosticsSettingsForm from './settings/DiagnosticsSettingsForm.vue'
import NetworkSettingsForm from './settings/NetworkSettingsForm.vue'
import WorkspaceMembers from './settings/WorkspaceMembers.vue'

const catalog = useCatalog()
const profiles = useProfiles()
const ui = useUi()
const links = ref<LinkSettings>({ default_profile_id: null })
const tokens = ref<ApiToken[]>([])
const tokenName = ref('')
const tokenScope = ref<TokenScope>('full')
const newToken = ref<{ name: string; token: string } | null>(null)
const refreshing = ref(false)
const about = ref<{ version: string; system: SystemInfo | null }>({ version: '', system: null })
const THEMES: { value: ThemeChoice; label: string }[] = [
  { value: 'system', label: 'System' },
  { value: 'light', label: 'Light' },
  { value: 'dark', label: 'Dark' },
]
// "On this page" (≥ 1280 px): the heading ids of the sections below, some rendered by the child components
const INDEX = [
  { id: 'h-theme', label: 'Appearance' },
  { id: 'h-links', label: 'Links from other programs' },
  { id: 'h-tokens', label: 'API tokens' },
  { id: 'h-agent-setup', label: 'Connect an agent' },
  { id: 'h-builds', label: 'Browser builds' },
  { id: 'h-diag', label: 'Diagnostics — network checks' },
  { id: 'h-network', label: 'Network — tracker blocking and WebRTC resolvers' },
  { id: 'h-members', label: 'Workspace members' },
  { id: 'h-password', label: 'Change password' },
  { id: 'h-about', label: 'About' },
]

async function loadTokens(): Promise<void> {
  tokens.value = await api<ApiToken[]>('auth/tokens')
}

async function createToken(): Promise<void> {
  try {
    const r = await api<{ name: string; token: string }>('auth/tokens', { method: 'POST', body: { name: tokenName.value.trim(), scope: tokenScope.value } })
    newToken.value = r
    tokenName.value = ''
    await loadTokens()
  } catch (e) {
    ui.error(e, 'Token not created')
  }
}

async function deleteToken(t: ApiToken): Promise<void> {
  if (!(await ui.confirm({ title: `Delete token ${t.name}?`, message: 'Scripts using it stop working immediately.', confirmLabel: 'Delete', danger: true }))) return
  try {
    await api(`auth/tokens/${encodeURIComponent(t.id)}`, { method: 'DELETE' })
    await loadTokens()
  } catch (e) {
    ui.error(e, 'Token not deleted')
  }
}

async function copy(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
    ui.toast({ kind: 'success', title: 'Copied to the clipboard' })
  } catch {
    ui.toast({ kind: 'error', title: 'Clipboard unavailable', message: 'Select the token and copy it manually.' })
  }
}

async function saveLinks(): Promise<void> {
  try {
    links.value = await api<LinkSettings>('open/settings', { method: 'PUT', body: links.value })
    ui.toast({ kind: 'success', title: 'Links setting saved' })
  } catch (e) {
    ui.error(e, 'Links setting not saved')
  }
}

async function refreshBuilds(): Promise<void> {
  refreshing.value = true
  try {
    catalog.builds = await api<BrowserBuild[]>('browser-builds/refresh', { method: 'POST' })
  } catch (e) {
    ui.error(e, 'Refresh failed')
  } finally {
    refreshing.value = false
  }
}

onMounted(async () => {
  try {
    const [health, system, linkSettings] = await Promise.all([api<{ version: string }>('health'), api<SystemInfo>('system'), api<LinkSettings>('open/settings'), loadTokens(), catalog.loadBuilds()])
    about.value = { version: health.version, system }
    links.value = linkSettings
    if (!profiles.items.length) await profiles.load()
  } catch (e) {
    ui.error(e, 'Settings')
  }
})
</script>

<template>
  <div class="page">
    <PageHeader title="Settings" />
    <!-- a 920 px column: the tables keep one line per row (a 760 px one wrapped build names to four) -->
    <div class="mt-4 xl:grid xl:grid-cols-[200px_minmax(0,920px)] xl:gap-8">
      <div class="hidden xl:block"><SectionIndex :items="INDEX" /></div>
      <div class="max-w-[920px] min-w-0">
        <!-- two short sections side by side from 1280 px -->
        <div class="mb-6 gap-6 xl:grid xl:grid-cols-[auto_minmax(0,1fr)] xl:[&>.sec+.sec]:mt-0">
          <Section hid="h-theme" title="Appearance" card>
            <fieldset class="seg">
              <legend class="sr-only">Theme</legend>
              <label v-for="t in THEMES" :key="t.value">
                <input type="radio" name="theme" :value="t.value" :checked="theme === t.value" @change="setTheme(t.value)" />
                {{ t.label }}
              </label>
            </fieldset>
          </Section>
          <Section hid="h-links" title="Links from other programs" card>
            <template #help>
              <InfoTip label="Links">
                After <code>lds default-browser enable</code> (run it yourself; LDS never registers on its own) links from other
                programs open here: in this profile, started if needed, or in a chooser in this window.
                <code>lds default-browser disable</code> restores the previous browser.
              </InfoTip>
            </template>
            <form class="flex max-w-md items-end gap-2" @submit.prevent="saveLinks">
              <Field label="Profile for links" class="flex-1">
                <select v-model="links.default_profile_id" class="input">
                  <option :value="null">Ask every time</option>
                  <option v-for="p in profiles.items.filter((x) => x.runtime !== 'android_avd')" :key="p.id" :value="p.id">{{ p.name }}</option>
                </select>
              </Field>
              <button class="btn btn-primary">Save</button>
            </form>
          </Section>
        </div>

        <Section hid="h-tokens" title="API tokens" card>
          <template #help>
            <InfoTip label="Token scopes">Use Automation for agent tools, or Full for administration and the Playwright CDP relay. Each token is shown once.</InfoTip>
          </template>
          <div class="space-y-4">
            <form class="flex flex-wrap gap-2" @submit.prevent="createToken">
              <label class="min-w-48 flex-1">
                <span class="sr-only">Token name</span>
                <input v-model="tokenName" class="input" placeholder="Token name, e.g. ci-runner" maxlength="128" required />
              </label>
              <label>
                <span class="sr-only">Token scope</span>
                <select v-model="tokenScope" class="input">
                  <option value="full">Full</option>
                  <option value="automation">Automation</option>
                </select>
              </label>
              <button class="btn btn-primary"><Icon name="plus" />Create token</button>
            </form>
            <div v-if="newToken" class="note space-y-2" role="status">
              <p class="flex flex-wrap items-center gap-2 font-medium">
                <span class="chip-caveat"><Icon name="alert-triangle" :size="14" />Shown once</span>
                Token “{{ newToken.name }}” — copy it now, it will not be shown again.
              </p>
              <div class="flex gap-2">
                <label class="flex-1">
                  <span class="sr-only">New token value</span>
                  <input class="input font-mono text-xs" readonly :value="newToken.token" @focus="($event.target as HTMLInputElement).select()" />
                </label>
                <button class="btn btn-tonal" @click="copy(newToken.token)"><Icon name="copy" />Copy</button>
                <button class="btn btn-text" @click="newToken = null">Done</button>
              </div>
            </div>
          </div>
          <div class="-mx-4 mt-4 -mb-4 overflow-x-auto">
            <table class="tbl tbl-dense">
              <thead><tr><th>Name</th><th>Scope</th><th>Prefix</th><th>Created</th><th>Last used</th><th /></tr></thead>
              <tbody>
                <tr v-for="t in tokens" :key="t.id">
                  <td>{{ t.name }}</td>
                  <td><span class="chip">{{ t.scope === 'automation' ? 'Automation' : 'Full' }}</span></td>
                  <td class="font-mono text-xs">{{ t.prefix }}…</td>
                  <td>{{ fmtTime(t.created_at) }}</td>
                  <td>{{ fmtTime(t.last_used_at) }}</td>
                  <td class="text-right"><button class="btn btn-text btn-sm danger" :aria-label="`Delete token ${t.name}`" @click="deleteToken(t)">Delete</button></td>
                </tr>
                <tr v-if="!tokens.length"><td colspan="6" class="text-muted">No tokens</td></tr>
              </tbody>
            </table>
          </div>
        </Section>

        <AgentSetupCard @created="loadTokens().catch((e) => ui.error(e, 'Tokens could not be refreshed'))" />


        <Section hid="h-builds" title="Browser builds" card>
          <template #actions>
            <button class="btn btn-text btn-sm" :disabled="refreshing" @click="refreshBuilds"><Icon name="refresh-cw" />{{ refreshing ? 'Scanning…' : 'Refresh' }}</button>
          </template>
          <div class="-mx-4 -mb-4 overflow-x-auto">
            <table class="tbl tbl-dense">
              <thead><tr><th>Name</th><th>Version</th><th>Source</th><th>LDS build</th><th>Path</th><th>Status</th></tr></thead>
              <tbody>
                <tr v-for="b in catalog.builds" :key="b.id">
                  <td class="min-w-40">{{ b.name }}</td>
                  <td class="tabular-nums whitespace-nowrap">{{ b.version }}</td>
                  <td>{{ b.source }}</td>
                  <td class="whitespace-nowrap">
                    <span class="chip-status" :data-tone="b.lds_patch ? (b.lds_patch.unverified ? 'danger' : 'ok') : undefined">
                      {{ b.lds_patch ? (b.lds_patch.unverified ? 'not verified: profiles do not start' : 'yes') : 'no' }}
                    </span>
                    <InfoTip v-if="b.lds_patch?.unverified" kind="info" label="Why not verified" lazy :text="String(b.lds_patch.unverified)" />
                  </td>
                  <td><div class="max-w-48"><TruncText :text="b.path" mono copy /></div></td>
                  <td><StatusBadge :status="b.available ? 'available' : STOCK_SOURCES.includes(b.source) ? 'stock, not supported' : 'missing'" /></td>
                </tr>
                <tr v-if="!catalog.builds.length"><td colspan="6" class="text-muted">No Chromium found</td></tr>
              </tbody>
            </table>
          </div>
        </Section>

        <DiagnosticsSettingsForm />

        <NetworkSettingsForm />

        <WorkspaceMembers />

        <Section hid="h-password" title="Change password" card>
          <ChangePasswordForm />
        </Section>

        <Section hid="h-about" title="About" card>
          <dl class="grid grid-cols-[max-content_1fr] gap-x-6 gap-y-2 md:grid-cols-[max-content_1fr_max-content_1fr]">
            <dt class="text-muted">Local Device Studio</dt><dd>{{ about.version || '—' }}</dd>
            <template v-if="about.system">
              <dt class="text-muted">Python</dt><dd>{{ about.system.python }}</dd>
              <dt class="text-muted">Platform</dt><dd>{{ about.system.platform }}</dd>
              <dt class="text-muted">Data directory</dt><dd class="font-mono text-xs break-all">{{ about.system.data_dir }}</dd>
            </template>
          </dl>
        </Section>
      </div>
    </div>
  </div>
</template>
