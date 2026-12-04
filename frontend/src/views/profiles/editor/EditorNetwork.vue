<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import type { Profile, ProfileEditable } from '../../../api/types'
import Field from '../../../components/Field.vue'
import Icon from '../../../components/Icon.vue'
import InfoTip from '../../../components/InfoTip.vue'
import Section from '../../../components/Section.vue'
import { useCatalog } from '../../../stores/catalog'
import { GATEWAY_KINDS } from './draft'

const props = defineProps<{ d: ProfileEditable; profile: Profile | null }>()
const catalog = useCatalog()
const networkCenter = useRouter().resolve({ name: 'networks' }).href
const net = computed(() => (props.d.network_id ? catalog.networkById.get(props.d.network_id) : undefined))
const osIsolation = computed(() => catalog.capabilities.find((c) => c.feature === 'network.os_isolation'))
// the emulator uses its own -http-proxy and takes no Chromium switches
const android = computed(() => props.d.runtime === 'android_avd')
const gateway = computed(() => !!net.value && GATEWAY_KINDS.includes(net.value.kind))

// Where the network's last check located the exit: copied into the profile once, on request (never on launch).
const exit = computed(() => net.value?.last_test?.summary)
const hasLocation = computed(() => !!exit.value?.timezone || (exit.value?.latitude != null && exit.value?.longitude != null))
const applied = ref('')
function useExit(): void {
  const s = exit.value
  if (!s) return
  const env = props.d.environment
  if (s.timezone) env.timezone = s.timezone
  if (s.latitude != null && s.longitude != null) {
    env.geolocation = { latitude: s.latitude, longitude: s.longitude, accuracy: env.geolocation?.accuracy ?? 50 }
  }
  applied.value = [s.timezone && 'timezone', s.latitude != null && s.longitude != null && 'location'].filter(Boolean).join(' and ')
}
// the closed "Effective isolation (last start)" section's summary
const effective = computed(() => {
  const e = props.profile?.isolation_effective ?? {}
  return [e.level, e.network].filter((v) => typeof v === 'string').join(' · ')
})
</script>

<template>
  <div class="space-y-5">
    <div class="grid gap-4 md:grid-cols-2">
      <Field label="Network" path="network_id">
        <select v-model="d.network_id" class="input">
          <option :value="null">Host network (no proxy)</option>
          <option v-for="n in catalog.networks" :key="n.id" :value="n.id">{{ n.name }} — {{ n.kind }}</option>
        </select>
        <a :href="networkCenter" target="_blank" rel="noopener" class="link mt-1 inline-block text-xs">Manage networks in Network Center ↗</a>
      </Field>
      <Field label="Isolation" path="isolation">
        <select v-model="d.isolation" class="input" :disabled="d.runtime === 'android_avd'">
          <option value="process">Process — own browser process and user-data-dir; traffic via the LDS gateway</option>
          <option value="os">OS — own network namespace (Linux), full-stack routing and kill switch</option>
          <option value="vm" disabled>VM — Android AVD runtime only</option>
        </select>
      </Field>
    </div>

    <div v-if="net" class="space-y-2 rounded-xl bg-low p-4">
      <p class="font-medium">{{ net.name }} ({{ net.kind }})</p>
      <ul class="flex flex-wrap items-center gap-1.5 text-xs">
        <li class="chip">TCP: {{ net.compatibility.tcp ? 'yes' : 'no' }}</li>
        <li class="chip">UDP: {{ net.compatibility.udp === true ? 'yes' : net.compatibility.udp === false ? 'no' : net.compatibility.udp }}</li>
        <li v-if="net.compatibility.notes" class="basis-full text-muted">{{ net.compatibility.notes }}</li>
        <li v-for="w in net.compatibility.warnings" :key="w" class="chip-caveat h-auto min-h-[22px] py-0.5 whitespace-normal">
          <Icon name="alert-triangle" :size="14" class="shrink-0" />{{ w }}
        </li>
        <li v-if="net.compatibility.requires_os_isolation" class="flex items-center">
          <span class="chip-caveat" data-kind="block"><Icon name="alert-octagon" :size="14" />Requires OS isolation</span>
          <InfoTip kind="block" label="Requires OS isolation">
            This tunnel changes the whole network stack: it requires OS isolation ({{ net.compatibility.full_stack_mode }}).
          </InfoTip>
        </li>
      </ul>
    </div>

    <p v-if="d.isolation === 'os' && osIsolation" class="note note-warn flex items-center gap-1.5 text-xs">
      <Icon name="alert-triangle" :size="14" class="shrink-0 text-warn-icon" />
      {{ osIsolation.status }}: {{ osIsolation.reason }}
    </p>

    <Section v-if="net" hid="h-exit-location" title="Exit location from the last check" :level="3">
      <template #help>
        <InfoTip label="Exit location from the last check">
          Copies them into this profile once (Browser and Device tabs): later checks and launches change nothing, and the validation
          report names the check they match. IP geolocation is approximate (city level); the page also needs the geolocation permission.
          Without a timezone (Browser tab) every start takes the exit's zone itself, without copying it.
        </InfoTip>
      </template>
      <div class="space-y-3">
        <p v-if="exit && hasLocation" class="text-xs">
          {{ [exit.city, exit.country_code].filter(Boolean).join(', ') || exit.ip }} · {{ exit.timezone ?? 'no timezone' }}
          <template v-if="exit.latitude != null && exit.longitude != null"> · {{ exit.latitude }}, {{ exit.longitude }}</template>
          <span class="text-muted">
            · checked {{ net.last_test_at ? new Date(net.last_test_at).toLocaleString() : '' }}{{ exit.geo_source ? ` · ${exit.geo_source}` : '' }}
          </span>
        </p>
        <div v-else class="flex items-center gap-1 text-xs text-muted">
          No location
          <InfoTip label="No location">
            The last check found no location. Check the network in Network Center with a GeoIP database or a geolocation service set
            (Settings → Diagnostics).
          </InfoTip>
        </div>
        <button type="button" class="btn btn-tonal" :disabled="!hasLocation" @click="useExit">Use the exit's timezone and location</button>
        <p v-if="applied" class="text-xs" role="status">Applied the exit's {{ applied }}; save the profile to keep it.</p>
      </div>
    </Section>

    <Section v-if="!android" hid="h-ip-family" title="Address family" :level="3">
      <Field label="IP family" path="environment.ip_family">
        <select v-model="d.environment.ip_family" class="input">
          <option :value="null">default (LDS decides at start: IPv4 where WebRTC can show an address on this machine's or a direct network)</option>
          <option value="auto">auto (the browser's choice: IPv6 where this machine has it)</option>
          <option value="ipv4">IPv4 only</option>
        </select>
        <template #help>
          IPv4 only: site names resolve to A records and nothing connects over IPv6 (LDS build feature ipv4_only), and WebRTC gathers
          no IPv6 candidates (stock field trial), so pages and STUN show the same IPv4 address instead of "IP addresses are different".
        </template>
        <template #caveat>
          Through a proxy the profile's LDS gateway refuses IPv6 addresses, and the proxy resolves names and picks the family itself.
        </template>
      </Field>
    </Section>

    <Section v-if="!android" hid="h-tcp-fingerprint" title="TCP fingerprint" :level="3">
      <template #help>
        <InfoTip label="TCP fingerprint">
          Passive OS fingerprinting (p0f, JA4T) reads the TTL, window, window scale, timestamps and TCP option order of a connection's
          first packet. With OS isolation on a WireGuard or OpenVPN network lds-helper gives the profile's namespace the presented
          Windows, macOS, iOS or Android values (sysctls, a route window clamp and a tc eBPF program); through an HTTP, SOCKS or SSH
          proxy sites see the proxy server's SYN, and without OS isolation this machine's.
        </InfoTip>
      </template>
      <div class="grid gap-4 md:grid-cols-2">
        <Field label="TCP SYN" path="environment.tcp_fingerprint">
          <select v-model="d.environment.tcp_fingerprint" class="input">
            <option value="auto">auto (the presented OS's SYN where the traffic leaves through the profile's namespace)</option>
            <option value="host">host (this machine's own SYN)</option>
          </select>
        </Field>
        <Field label="Android Wi-Fi window scale" path="environment.tcp_window_scale">
          <select v-model="d.environment.tcp_window_scale" class="input">
            <option :value="null">Android's own (8)</option>
            <option :value="9">9 (Xiaomi)</option>
            <option :value="10">10 (Samsung)</option>
          </select>
        </Field>
      </div>
    </Section>

    <Section hid="h-net-protection" title="Tracking protection" :level="3">
      <template v-if="android" #badges>
        <span class="chip-caveat"><Icon name="alert-triangle" :size="14" />Not applied</span>
        <InfoTip kind="warn" label="Not applied">
          Not applied to an Android VM (Unsupported): the emulator reaches the network through its own HTTP proxy setting, without the
          LDS gateway, and takes no Chromium switches.
        </InfoTip>
      </template>
      <div class="space-y-1">
        <div class="opt" data-tip-host>
          <label class="opt-label"><input v-model="d.environment.block_trackers" type="checkbox" class="switch" /> Block trackers and ads by domain</label>
          <InfoTip label="Block trackers and ads by domain">
            <p>
              The profile's LDS gateway refuses connections to the domains (and their subdomains) of the block lists imported in
              <RouterLink to="/settings" class="link">Settings → Network</RouterLink>; changes apply at the next start.
            </p>
          </InfoTip>
          <InfoTip kind="warn" label="Block trackers and ads by domain">
            Domain level only: requests to bare IP addresses pass, and sites see fewer requests from the profile.
          </InfoTip>
          <template v-if="d.environment.block_trackers && !gateway && !android">
            <span class="chip-caveat ml-2"><Icon name="alert-triangle" :size="14" />Not applied</span>
            <InfoTip kind="warn" label="Not applied">
              Not applied (Unsupported): only proxy and SSH networks go through the LDS gateway; with
              {{ net ? `a ${net.kind} network` : 'the host network' }} nothing is blocked.
            </InfoTip>
          </template>
        </div>
        <div class="opt" data-tip-host>
          <label class="opt-label">
            <input
              type="checkbox"
              class="switch"
              :checked="!d.environment.quic"
              @change="d.environment.quic = !($event.target as HTMLInputElement).checked"
            />
            Disable QUIC (HTTP/3)
          </label>
          <InfoTip label="Disable QUIC (HTTP/3)">
            <p>Chromium's --disable-quic: every request uses TCP.</p>
            <p>
              Through a proxy Chromium never uses QUIC anyway; this matters with the
              host network, WireGuard and OpenVPN.
            </p>
          </InfoTip>
        </div>
        <Field v-if="!android" label="Minimum TLS version" path="environment.tls_min_version" hint="Applies on the next start." class="pt-3 md:w-1/2">
          <select v-model="d.environment.tls_min_version" class="input">
            <option :value="null">Browser default</option>
            <option value="tls1.2">TLS 1.2</option>
            <option value="tls1.3">TLS 1.3</option>
          </select>
        </Field>
      </div>
    </Section>

    <Section
      v-if="profile?.isolation_effective"
      hid="h-effective-isolation"
      title="Effective isolation (last start)"
      :level="3"
      collapsible
      :default-open="false"
      :summary="effective"
    >
      <dl class="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-xs">
        <template v-for="(v, k) in profile.isolation_effective" :key="k">
          <dt class="text-muted">{{ k }}</dt>
          <dd class="font-mono break-all">{{ typeof v === 'object' ? JSON.stringify(v) : v }}</dd>
        </template>
      </dl>
    </Section>
  </div>
</template>

