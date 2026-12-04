<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api, ApiError } from '../../api/client'
import type { DiagnosticsSettings, GeoIpInfo } from '../../api/types'
import Field from '../../components/Field.vue'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import Section from '../../components/Section.vue'
import { provideFieldErrors } from '../../components/fieldErrors'
import { useUi } from '../../stores/ui'

type Stored = DiagnosticsSettings & { geoip: GeoIpInfo | null; geoip_asn: GeoIpInfo | null }

const ui = useUi()
const form = ref<DiagnosticsSettings>({
  ip_echo_url: '',
  ip_echo_field: '',
  geoip_db: '',
  geoip_asn_db: '',
  geo_url: '',
  ping_url: '',
  stun_server: '',
  quic_probe: '',
  ip6_echo_url: '',
  dns_beacon_url: '',
  tls_echo_url: '',
})
const geoip = ref<GeoIpInfo | null>(null)
const geoipAsn = ref<GeoIpInfo | null>(null)
const busy = ref(false)
const loaded = ref(false) // fields stay disabled until the stored values arrive, so nothing typed is overwritten
const errors = ref<Record<string, string>>({})
provideFieldErrors(errors)

function apply(r: Stored): void {
  const { geoip: info, geoip_asn: asnInfo, ...rest } = r
  form.value = rest
  geoip.value = info
  geoipAsn.value = asnInfo
  loaded.value = true
}

async function save(): Promise<void> {
  busy.value = true
  errors.value = {}
  try {
    apply(await api<Stored>('settings/diagnostics', { method: 'PUT', body: form.value }))
    ui.toast({ kind: 'success', title: 'Diagnostics settings saved' })
  } catch (e) {
    if (e instanceof ApiError && e.status === 422) errors.value = e.fieldErrors
    else if (e instanceof ApiError && e.code === 'geoip_asn_invalid') errors.value = { geoip_asn_db: e.message }
    else if (e instanceof ApiError && e.code.startsWith('geoip')) errors.value = { geoip_db: e.message }
    ui.error(e, 'Settings not saved')
  } finally {
    busy.value = false
  }
}

async function upload(ev: Event, asn = false): Promise<void> {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  busy.value = true
  try {
    const fd = new FormData()
    fd.append('file', file)
    const info = await api<GeoIpInfo>('settings/diagnostics/geoip', { method: 'POST', body: fd, query: { asn } })
    apply(await api<Stored>('settings/diagnostics'))
    ui.toast({ kind: 'success', title: 'GeoIP database uploaded', message: `${info.database_type}, built ${info.built}` })
  } catch (e) {
    ui.error(e, 'Database not uploaded')
  } finally {
    busy.value = false
    input.value = ''
  }
}

onMounted(() => {
  api<Stored>('settings/diagnostics').then(apply).catch((e: unknown) => ui.error(e, 'Diagnostics settings'))
})
</script>

<template>
  <Section hid="h-diag" title="Diagnostics — network checks" card>
    <template #help>
      <!-- one paragraph split at a sentence: explanation (?), then the caveat (!); props, so "<port>" stays literal text -->
      <InfoTip
        label="Network checks"
        text="Network checks and profile diagnostics contact only what is set here, and through the network being checked. Empty fields are skipped. The diagnostics page of a profile reads the answers as a site's script would, so these endpoints must send Access-Control-Allow-Origin."
      />
      <InfoTip
        text="A profile's diagnostics requests carry Origin http://127.0.0.1:<port> with a port that stays the same for each profile, so an endpoint can link a profile's runs: use your own endpoints when that matters."
        kind="warn"
        label="Network checks"
      />
    </template>
    <form @submit.prevent="save">
      <!-- the controls are disabled until the values load, not the fieldset: its (?)/(!) stay open-able (a failed load too) -->
      <fieldset class="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        <legend class="sr-only">Diagnostics endpoints</legend>
        <Field label="IP check URL" path="ip_echo_url" hint="e.g. https://api.ipify.org or https://ipinfo.io/json" help="Answers with the caller's IP.">
          <input v-model.trim="form.ip_echo_url" class="input font-mono" :disabled="!loaded" placeholder="https://…" />
        </Field>
        <Field label="JSON field with the IP" path="ip_echo_field" hint="Empty: the answer is the IP as plain text. Nested fields: data.ip">
          <input v-model.trim="form.ip_echo_field" class="input font-mono" :disabled="!loaded" placeholder="ip" />
        </Field>
        <Field
          label="GeoIP database (.mmdb on the LDS host)"
          path="geoip_db"
          help="City, country and timezone of the exit IP, looked up locally. MaxMind GeoLite2/GeoIP2 City has timezones; DB-IP City Lite works too (timezone only where the country has one)."
        >
          <div class="flex gap-2">
            <input v-model.trim="form.geoip_db" class="input font-mono" :disabled="!loaded" placeholder="/var/lib/GeoIP/GeoLite2-City.mmdb" />
            <label class="btn shrink-0 cursor-pointer has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-accent">
              <Icon name="upload" />Upload…
              <input type="file" accept=".mmdb" class="sr-only" :disabled="busy || !loaded" @change="upload" />
            </label>
          </div>
          <p v-if="geoip" class="mt-1">
            <span :class="geoip.error ? 'text-xs text-danger' : 'chip'">{{ geoip.error ?? `${geoip.database_type}, built ${geoip.built}, ${geoip.size_mb} MB` }}</span>
          </p>
        </Field>
        <Field
          label="AS database (GeoLite2-ASN .mmdb, optional)"
          path="geoip_asn_db"
          help="AS number and organisation of the exit IP, looked up locally; network checks flag hosting and data-centre networks (information: detectors classify them as datacenter proxies). Empty: the network check says the AS is unknown unless the geolocation service reports it."
        >
          <div class="flex gap-2">
            <input v-model.trim="form.geoip_asn_db" class="input font-mono" :disabled="!loaded" placeholder="/var/lib/GeoIP/GeoLite2-ASN.mmdb" />
            <label class="btn shrink-0 cursor-pointer has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-accent">
              <Icon name="upload" />Upload…
              <input type="file" accept=".mmdb" class="sr-only" :disabled="busy || !loaded" @change="upload($event, true)" />
            </label>
          </div>
          <p v-if="geoipAsn" class="mt-1">
            <span :class="geoipAsn.error ? 'text-xs text-danger' : 'chip'">{{ geoipAsn.error ?? `${geoipAsn.database_type}, built ${geoipAsn.built}, ${geoipAsn.size_mb} MB` }}</span>
          </p>
        </Field>
        <Field
          label="Ping URL"
          path="ping_url"
          help="A server with a fixed location, e.g. a university or ISP mirror. Anycast CDNs (Google, Cloudflare) answer from the nearest data centre and hide the real distance."
        >
          <input v-model.trim="form.ping_url" class="input font-mono" :disabled="!loaded" placeholder="http://ftp.halifax.rwth-aachen.de/" />
        </Field>
        <Field label="STUN server (host:port)" path="stun_server" hint="SOCKS5 UDP check; shows the UDP exit address">
          <input v-model.trim="form.stun_server" class="input font-mono" :disabled="!loaded" placeholder="stun.example.org:3478" />
        </Field>
        <Field
          label="QUIC probe (host or host:443)"
          path="quic_probe"
          help="SOCKS5 UDP check of port 443, through the proxy only: a proxy that relays it but not the STUN server relays web ports only (QUIC through the proxy, no WebRTC UDP). Empty: not tested"
        >
          <input v-model.trim="form.quic_probe" class="input font-mono" :disabled="!loaded" placeholder="cloudflare-quic.com:443" />
        </Field>
        <Field label="Geolocation service (instead of a database)" path="geo_url" help="JSON service such as https://ipinfo.io/json; used only when no GeoIP database is set">
          <input v-model.trim="form.geo_url" class="input font-mono" :disabled="!loaded" placeholder="https://…" />
        </Field>
        <Field label="IPv6 check URL" path="ip6_echo_url" help="IPv6-only, e.g. https://api6.ipify.org: profile diagnostics show whether pages reach the internet over IPv6 and where">
          <input v-model.trim="form.ip6_echo_url" class="input font-mono" :disabled="!loaded" placeholder="https://…" />
        </Field>
        <Field label="DNS leak beacon URL" path="dns_beacon_url">
          <template #help>
            {token} in the host name becomes a new name each run; the beacon's DNS server notes which resolvers asked for it and the URL answers them as JSON ([{"ip": …}] or ["ip", …])
          </template>
          <input v-model.trim="form.dns_beacon_url" class="input font-mono" :disabled="!loaded" placeholder="https://{token}.dnsleak.example.net/" />
        </Field>
        <Field label="TLS fingerprint echo URL" path="tls_echo_url">
          <template #help>
            WebKit Device Lab sessions read it through the session's network, as Safari (through the LDS TLS proxy) and as curl_cffi, and compare JA3, JA4
            and the HTTP/2 fingerprint. JSON in the tls.peet.ws /api/all shape (lds testlab runs one).
          </template>
          <template #caveat>Empty: the session's requests are routed through the LDS TLS proxy, but the fingerprint is not checked</template>
          <input v-model.trim="form.tls_echo_url" class="input font-mono" :disabled="!loaded" placeholder="https://tls.example.net/api/all" />
        </Field>
        <!-- in the last row's free cell (11 fields: one free cell at two and at three columns) -->
        <div class="self-end"><button class="btn btn-primary" :disabled="busy || !loaded">Save</button></div>
      </fieldset>
    </form>
  </Section>
</template>
