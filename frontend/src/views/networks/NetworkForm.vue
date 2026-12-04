<script setup lang="ts">
import { computed, ref } from 'vue'
import { api, ApiError } from '../../api/client'
import type { Network, NetworkTestResult } from '../../api/types'
import Field from '../../components/Field.vue'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import ListInput from '../../components/ListInput.vue'
import Modal from '../../components/Modal.vue'
import NumInput from '../../components/NumInput.vue'
import Section from '../../components/Section.vue'
import { provideFieldErrors } from '../../components/fieldErrors'
import { useCatalog } from '../../stores/catalog'
import { useUi } from '../../stores/ui'
import NetworkCheckResult from './NetworkCheckResult.vue'
import { draftFrom, hasStoredSecret, KINDS, newPeer, sectionOf, toBody } from './networkDraft'

const props = defineProps<{ network?: Network }>()
const emit = defineEmits<{ close: []; saved: [Network] }>()
const ui = useUi()
const catalog = useCatalog()
const d = ref(draftFrom(props.network))
const errors = ref<Record<string, string>>({})
const busy = ref(false)
const setInvalid = provideFieldErrors(errors)

const section = computed(() => sectionOf(d.value.kind))
const tunnel = computed(() => d.value.kind === 'wireguard' || d.value.kind === 'openvpn')
const secretHint = (path: string): string | undefined =>
  hasStoredSecret(props.network, path) ? 'stored — leave empty to keep' : undefined

// Proxies and SSH are checked before they are saved; tunnels change the whole stack and are tested in a namespace.
const checked = computed(() => !tunnel.value && d.value.kind !== 'direct')
const check = ref<NetworkTestResult | null>(null)
const checking = ref(false)

async function runCheck(trustHostKey?: string): Promise<void> {
  checking.value = true
  errors.value = {}
  try {
    check.value = await api<NetworkTestResult>('networks/check', {
      method: 'POST',
      body: { network: toBody(d.value), network_id: props.network?.id, trust_host_key: trustHostKey },
    })
    if (trustHostKey && !check.value.ssh_host_key) {
      // the key the user approved is saved with the network
      d.value.ssh.known_hosts = [d.value.ssh.known_hosts.trim(), trustHostKey].filter(Boolean).join('\n')
    }
  } catch (e) {
    if (e instanceof ApiError && e.status === 422) setInvalid(e)
    ui.error(e, 'Check failed to run')
  } finally {
    checking.value = false
  }
}

async function save(force = false): Promise<void> {
  busy.value = true
  errors.value = {}
  try {
    const body = toBody(d.value)
    const query = checked.value ? { check: true, force } : undefined
    const n = props.network
      ? await api<Network>(`networks/${encodeURIComponent(props.network.id)}`, { method: 'PUT', body, query })
      : await api<Network>('networks', { method: 'POST', body, query })
    await catalog.loadNetworks()
    ui.toast({ kind: 'success', title: `Network ${n.name} saved`, message: checked.value ? undefined : 'Test it from the Network Center.' })
    emit('saved', n)
  } catch (e) {
    if (e instanceof ApiError && e.code === 'network_check_failed') {
      check.value = (e.details as { report: NetworkTestResult }).report
      busy.value = false
      const failed = check.value.summary?.failed.join(', ') || 'no check succeeded'
      if (await ui.confirm({ title: 'The network did not pass the check', message: `Failed: ${failed}. Save it anyway?`, confirmLabel: 'Save anyway', danger: true })) {
        await save(true)
      }
      return
    }
    if (e instanceof ApiError && e.status === 422) setInvalid(e)
    ui.error(e, 'Network not saved')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal :title="network ? `Edit network — ${network.name}` : 'New network'" size="lg" variant="sheet" @close="emit('close')">
    <form id="network-form" class="space-y-6" autocomplete="off" @submit.prevent="save()">
      <p v-if="errors['']" class="text-xs text-danger" role="alert">{{ errors[''] }}</p>
      <div class="grid gap-4 sm:grid-cols-2">
        <Field label="Name" path="name"><input v-model="d.name" class="input" maxlength="128" required autofocus /></Field>
        <Field label="Kind" path="kind" :flag="tunnel ? 'Needs OS isolation' : d.kind === 'socks4' ? 'DNS leak' : undefined">
          <select v-model="d.kind" class="input">
            <option v-for="k in KINDS" :key="k.kind" :value="k.kind">{{ k.label }}</option>
          </select>
          <template v-if="tunnel" #block>
            {{ d.kind === 'wireguard' ? 'WireGuard' : 'OpenVPN' }} changes the whole network stack of a profile: profiles using it need
            <b>OS isolation</b> (Linux network namespace). Browser proxy mode cannot carry it.
          </template>
          <template v-if="d.kind === 'socks4'" #caveat>
            DNS leak: SOCKS4 takes IP addresses only, so LDS resolves every site name on this machine instead of the proxy. Use
            SOCKS4a or SOCKS5 if the server supports them.
          </template>
        </Field>
      </div>

      <!-- proxy kinds -->
      <fieldset v-if="section === 'proxy'" class="space-y-4">
        <legend class="sec-sub mb-3 w-full border-b border-line pb-2">Proxy</legend>
        <div class="grid gap-4 sm:grid-cols-[1fr_8rem]">
          <Field label="Host" path="proxy.host"><input v-model.trim="d.proxy.host" class="input" required /></Field>
          <Field label="Port" path="proxy.port"><input v-model.number="d.proxy.port" class="input" type="number" min="1" max="65535" required /></Field>
        </div>
        <div class="grid gap-4 sm:grid-cols-2">
          <Field label="Username" path="proxy.username"><input v-model="d.proxy.username" class="input" autocomplete="off" /></Field>
          <Field label="Password" path="proxy.password" :hint="secretHint('proxy.password_ref')">
            <input v-model="d.proxy.password" class="input" type="password" autocomplete="new-password" />
          </Field>
        </div>
        <template v-if="d.kind === 'https'">
          <label class="opt-label"><input v-model="d.proxy.verify_tls" type="checkbox" class="switch" /> Verify the proxy's TLS certificate</label>
          <Field label="CA file (on the LDS host)" path="proxy.ca_file">
            <input v-model="d.proxy.ca_file" class="input font-mono" placeholder="system trust store" />
          </Field>
        </template>
        <div v-if="d.kind === 'socks5'" class="opt" data-tip-host>
          <label class="opt-label"><input v-model="d.proxy.udp_associate" type="checkbox" class="switch" /> The server relays UDP (UDP ASSOCIATE)</label>
          <InfoTip label="UDP relay">
            Verified by the check with the STUN server from Settings → Diagnostics. With “Check on start”, a proxy that relays no UDP gives the profile no WebRTC UDP at all (resolve only) instead of a relay that fails.
          </InfoTip>
        </div>
      </fieldset>

      <!-- ssh -->
      <fieldset v-else-if="section === 'ssh'" class="space-y-4">
        <legend class="sec-sub mb-3 w-full border-b border-line pb-2">SSH</legend>
        <div class="grid gap-4 sm:grid-cols-[1fr_8rem]">
          <Field label="Host" path="ssh.host"><input v-model.trim="d.ssh.host" class="input" required /></Field>
          <Field label="Port" path="ssh.port"><input v-model.number="d.ssh.port" class="input" type="number" min="1" max="65535" required /></Field>
        </div>
        <div class="grid gap-4 sm:grid-cols-2">
          <Field label="Username" path="ssh.username"><input v-model="d.ssh.username" class="input" required /></Field>
          <Field label="Authentication" path="ssh.auth">
            <select v-model="d.ssh.auth" class="input">
              <option value="key">Private key</option>
              <option value="password">Password</option>
              <option value="agent">SSH agent of the LDS user</option>
            </select>
          </Field>
          <Field v-if="d.ssh.auth === 'password'" label="Password" path="ssh.password" :hint="secretHint('ssh.password_ref')">
            <input v-model="d.ssh.password" class="input" type="password" autocomplete="new-password" />
          </Field>
          <Field v-if="d.ssh.auth === 'key'" label="Key passphrase" path="ssh.passphrase" :hint="secretHint('ssh.passphrase_ref')">
            <input v-model="d.ssh.passphrase" class="input" type="password" autocomplete="new-password" />
          </Field>
          <Field label="Keepalive (s)" path="ssh.keepalive_s">
            <input v-model.number="d.ssh.keepalive_s" class="input" type="number" min="0" max="600" />
          </Field>
        </div>
        <Field v-if="d.ssh.auth === 'key'" label="Private key (OpenSSH / PEM)" path="ssh.private_key" :hint="secretHint('ssh.private_key_ref')">
          <textarea v-model="d.ssh.private_key" class="input font-mono text-xs" rows="4" placeholder="-----BEGIN OPENSSH PRIVATE KEY-----" spellcheck="false" />
        </Field>
        <Field label="Trusted host keys (known_hosts lines)" path="ssh.known_hosts" hint="Empty: the network test shows the server's fingerprint and offers to trust it">
          <textarea v-model="d.ssh.known_hosts" class="input font-mono text-xs" rows="2" spellcheck="false" />
        </Field>
      </fieldset>

      <!-- wireguard -->
      <fieldset v-else-if="section === 'wireguard'" class="space-y-4">
        <legend class="sec-sub mb-3 w-full border-b border-line pb-2">WireGuard</legend>
        <div class="grid gap-4 sm:grid-cols-2">
          <Field label="Interface private key" path="wireguard.private_key" :hint="secretHint('wireguard.private_key_ref')">
            <input v-model.trim="d.wireguard.private_key" class="input font-mono" type="password" autocomplete="new-password" />
          </Field>
          <Field label="Addresses" path="wireguard.addresses" hint="Comma separated, e.g. 10.0.0.2/32, fd00::2/128">
            <ListInput v-model="d.wireguard.addresses" />
          </Field>
          <Field label="DNS servers" path="wireguard.dns"><ListInput v-model="d.wireguard.dns" /></Field>
          <div class="grid grid-cols-2 gap-4">
            <Field label="MTU" path="wireguard.mtu"><NumInput v-model="d.wireguard.mtu" :min="1280" :max="9000" :step="1" /></Field>
            <Field label="Listen port" path="wireguard.listen_port"><NumInput v-model="d.wireguard.listen_port" :min="1" :max="65535" :step="1" /></Field>
          </div>
        </div>
        <p v-if="d.wireguard.amnezia" class="text-xs text-muted">
          AmneziaWG (from the imported .conf; runs on amneziawg with awg):
          {{ Object.entries(d.wireguard.amnezia).map(([k, v]) => `${k.toUpperCase().replace('JMIN', 'Jmin').replace('JMAX', 'Jmax').replace('JC', 'Jc')} ${v}`).join(', ') }}
        </p>
        <fieldset v-for="(p, i) in d.wireguard.peers" :key="i" class="grid gap-4 border-t border-line pt-3 sm:grid-cols-2">
          <legend class="mb-1 flex w-full items-center text-sm font-medium">
            <span class="mr-auto">Peer {{ i + 1 }}</span>
            <button type="button" class="btn btn-text btn-sm danger" :disabled="d.wireguard.peers.length < 2" @click="d.wireguard.peers.splice(i, 1)">Remove peer {{ i + 1 }}</button>
          </legend>
          <Field label="Public key" :path="`wireguard.peers.${i}.public_key`"><input v-model.trim="p.public_key" class="input font-mono" required /></Field>
          <Field label="Endpoint (host:port)" :path="`wireguard.peers.${i}.endpoint`"><input v-model.trim="p.endpoint" class="input font-mono" /></Field>
          <Field label="Preshared key" :path="`wireguard.peers.${i}.preshared_key`" :hint="secretHint(`wireguard.peers.${i}.preshared_key_ref`)">
            <input v-model.trim="p.preshared_key" class="input font-mono" type="password" autocomplete="new-password" />
          </Field>
          <Field label="Allowed IPs" :path="`wireguard.peers.${i}.allowed_ips`"><ListInput v-model="p.allowed_ips" /></Field>
          <Field label="Persistent keepalive (s)" :path="`wireguard.peers.${i}.persistent_keepalive`">
            <NumInput v-model="p.persistent_keepalive" :min="0" :max="65535" :step="1" />
          </Field>
        </fieldset>
        <button type="button" class="btn btn-text btn-sm" @click="d.wireguard.peers.push(newPeer())"><Icon name="plus" />Add peer</button>
      </fieldset>

      <!-- openvpn -->
      <fieldset v-else-if="section === 'openvpn'" class="space-y-4">
        <legend class="sec-sub mb-3 w-full border-b border-line pb-2">OpenVPN</legend>
        <Field label="Configuration (.ovpn)" path="openvpn.config" hint="Inline key material is moved to the secret store on import">
          <textarea v-model="d.openvpn.config" class="input font-mono text-xs" rows="8" required spellcheck="false" />
        </Field>
        <div class="grid gap-4 sm:grid-cols-2">
          <Field label="Username" path="openvpn.username"><input v-model="d.openvpn.username" class="input" /></Field>
          <Field label="Password" path="openvpn.password" :hint="secretHint('openvpn.password_ref')">
            <input v-model="d.openvpn.password" class="input" type="password" autocomplete="new-password" />
          </Field>
        </div>
        <p v-if="Object.keys(d.openvpn.inline_refs).length" class="text-xs text-muted">
          Stored inline secrets: {{ Object.keys(d.openvpn.inline_refs).join(', ') }}
        </p>
        <p v-if="d.openvpn.remotes.length" class="text-xs text-muted">
          Remotes: {{ d.openvpn.remotes.map((r) => `${r.host}:${r.port} ${r.proto ?? ''}`).join(', ') }}
        </p>
      </fieldset>

      <div class="space-y-4 border-t border-line pt-4">
        <Field
          label="Resolvers of the profiles' names"
          path="dns_servers"
          help="Up to 4, comma separated: IP addresses or DoH URLs (https://…). A WireGuard/OpenVPN namespace uses the addresses as its resolvers; through a proxy the profile's gateway resolves page, WebRTC and QUIC names with them through the proxy (DNS over TCP or DoH); a direct network takes the DoH URLs (Chromium's secure DNS). Many proxies refuse DNS over TCP to port 53: give such a resolver as its DoH URL; the network check asks each of them. Empty: the proxy's or tunnel's own resolver"
        >
          <ListInput v-model="d.dns_servers" placeholder="1.1.1.1, https://dns.quad9.net/dns-query" />
        </Field>
        <p class="flex items-center gap-1">
          <span class="font-medium">Kill switch: always on, by construction.</span>
          <InfoTip label="Kill switch">
            A profile never reaches the internet around its network: in OS isolation its namespace has no other route; in proxy mode the
            LDS gateway never connects directly when the proxy is down.
          </InfoTip>
        </p>
        <div v-if="checked" class="opt" data-tip-host>
          <label class="opt-label"><input v-model="d.check_on_start" type="checkbox" class="switch" /> Check on start</label>
          <InfoTip label="Check on start">
            <div class="tip-part">
              On: every browser profile on this network runs the network check before it starts; a failed check, or an exit it never reached,
              stops the start with its reason (adds the check's time to every start). Android devices start without it.
            </div>
            <div class="tip-part">
              Off (the default): a profile that follows the exit, as new profiles do, still checks it at every start when Settings → Diagnostics
              has an IP-check or geolocation URL. A failed connection stops that start too; an exit it could not locate starts with the
              profile's own place and a warning.
            </div>
          </InfoTip>
        </div>
        <div class="grid gap-4 sm:grid-cols-2">
          <Field label="Expected IPv4 exit" path="expected_exit_ipv4" hint="Optional address for running profile diagnostics">
            <input v-model.trim="d.expected_exit_ipv4" class="input" spellcheck="false" />
          </Field>
          <Field label="Expected IPv6 exit" path="expected_exit_ipv6" hint="Optional address for running profile diagnostics">
            <input v-model.trim="d.expected_exit_ipv6" class="input" spellcheck="false" />
          </Field>
        </div>
        <Field label="Notes" path="notes"><textarea v-model="d.notes" class="input" rows="2" maxlength="4000" /></Field>
      </div>

      <Section v-if="checked" hid="h-check" title="Check before saving" :level="3">
        <template #help>
          <InfoTip label="Check before saving">
            <p>
              Reachability and ping, credentials, exit IP with city, country and timezone, UDP. Saving runs the check too.
              Endpoints: <RouterLink to="/settings" class="link underline">Settings → Diagnostics</RouterLink>.
            </p>
          </InfoTip>
        </template>
        <template #actions>
          <button type="button" class="btn btn-tonal btn-sm" :disabled="checking" @click="runCheck()">{{ checking ? 'Checking…' : 'Check' }}</button>
        </template>
        <div v-if="check?.ssh_host_key" class="note note-warn mb-3" role="alert">
          <p class="font-medium">Unknown SSH host key</p>
          <p class="mt-1">Fingerprint: <code class="font-mono">{{ check.ssh_host_key.fingerprint }}</code></p>
          <div class="mt-2 flex items-center gap-1">
            <button type="button" class="btn" :disabled="checking" @click="runCheck(check.ssh_host_key.known_hosts_line)">Trust this key and check again</button>
            <InfoTip label="Trusting a host key">Compare it with the server's real fingerprint before trusting it; the key is saved with the network.</InfoTip>
          </div>
        </div>
        <NetworkCheckResult v-if="check" :result="check" />
      </Section>
    </form>
    <template #footer>
      <button class="btn btn-text" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" form="network-form" :disabled="busy || checking">
        {{ busy && checked ? 'Checking…' : checked ? (network ? 'Check and save' : 'Check and create') : network ? 'Save' : 'Create network' }}
      </button>
    </template>
  </Modal>
</template>
