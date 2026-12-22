<script setup lang="ts">
import { computed } from 'vue'
import type { ClientHints, Environment, ProfileEditable } from '../../../api/types'
import Field from '../../../components/Field.vue'
import InfoTip from '../../../components/InfoTip.vue'
import ListInput from '../../../components/ListInput.vue'
import Section from '../../../components/Section.vue'
import { shows, useFieldErrors } from '../../../components/fieldErrors'
import BrandList from './BrandList.vue'

const props = defineProps<{ d: ProfileEditable }>()

const timezones = Intl.supportedValuesOf('timeZone')

function toggleHints(on: boolean): void {
  const hints: ClientHints = {
    brands: null, // the build's own, with the GREASE entry of its version
    full_version_list: null,
    brand: null, // Chromium's own; 'Google Chrome' for its lists (patch 0060)
    platform: '',
    platform_version: '',
    architecture: '',
    bitness: '',
    model: '',
    mobile: props.d.environment.mobile,
    wow64: false,
  }
  props.d.environment.client_hints = on ? hints : null
}

// "Rendering code paths": the options live here so the closed section can summarise the selected ones
type Opts<K extends keyof Environment> = [Environment[K], string][]
const RASTER: Opts<'raster_arch'> = [
  [null, "Auto (the identity's class)"],
  ['arm64', "arm64 (Skia's NEON code, bit for bit)"],
  ['x64-ml3', 'x86-64-v3 (AVX2)'],
  ['x64-ml4', 'x86-64-v4 (AVX-512; this CPU must have it)'],
]
const VENDOR: Opts<'raster_vendor'> = [
  [null, 'Auto'],
  ['intel', 'Intel'],
  ['amd', 'AMD'],
]
const AUDIO: Opts<'audio_arch'> = [
  [null, "Auto (the identity's class)"],
  ['arm64', 'arm64 (NEON code and planner, bit for bit)'],
  ['arm64-apple', "arm64 on a Mac (with vDSP's biquad; plausible)"],
  ['x64-avx', 'x86-64 with AVX'],
  ['x64-sse41', 'x86-64 without AVX (SSE4.1)'],
]
const NAN: Opts<'default_nan'> = [
  [null, "Auto (the identity's class)"],
  ['arm', 'ARM (sign bit clear)'],
  ['x86', "x86 (sign bit set, this machine's own)"],
]
const FONT_PLATFORM: Opts<'font_platform'> = [
  [null, "Auto (the identity's OS)"],
  ['android', 'Android'],
  ['mac', 'macOS'],
  ['win', 'Windows'],
]
const short = <T,>(opts: [T, string][], v: T): string => (opts.find(([k]) => k === v)?.[1] ?? String(v)).split(' (')[0] ?? ''
const codeSummary = computed(() => {
  const e = props.d.environment
  return [
    short(RASTER, e.raster_arch),
    short(VENDOR, e.raster_vendor),
    short(AUDIO, e.audio_arch),
    short(NAN, e.default_nan),
    short(FONT_PLATFORM, e.font_platform),
  ].join(' · ')
})
const CODE_PATHS = ['raster_arch', 'raster_vendor', 'audio_arch', 'default_nan', 'font_platform'].map((k) => `environment.${k}`)
const form = useFieldErrors()
const codeError = computed(() => Object.keys(form?.errors.value ?? {}).some((k) => CODE_PATHS.some((p) => shows(p, k))))
</script>

<template>
  <div class="space-y-5">
    <Field
      label="User-Agent"
      path="environment.user_agent"
      help="{major} and {full} expand to the version of the browser build that runs the profile. Empty: the build's own UA."
    >
      <textarea v-model.trim="d.environment.user_agent" class="input font-mono text-xs" rows="2" placeholder="browser default" />
    </Field>

    <div>
      <label class="opt-label">
        <input
          type="checkbox"
          class="switch"
          :checked="d.environment.client_hints !== null"
          @change="toggleHints(($event.target as HTMLInputElement).checked)"
        />
        Override User-Agent Client Hints (navigator.userAgentData, Sec-CH-UA-*)
      </label>
      <div v-if="d.environment.client_hints" class="mt-3 ml-[46px] grid gap-4 md:grid-cols-2">
        <BrandList v-model="d.environment.client_hints.brands" label="Brands" />
        <BrandList v-model="d.environment.client_hints.full_version_list" label="Full version list" />
        <Field label="Browser brand" path="environment.client_hints.brand" class="md:col-span-2"
               help="For brand lists left to the build: the lists that browser of the build's version sends, its brand with Chromium and the GREASE entry in the build's order. Empty: Chromium's own.">
          <input v-model.trim="d.environment.client_hints.brand" class="input" list="ch-brands" placeholder="Chromium (the build's own)"
                 @change="d.environment.client_hints.brand = d.environment.client_hints.brand || null" />
          <datalist id="ch-brands"><option value="Google Chrome" /></datalist>
        </Field>
        <Field label="Platform" path="environment.client_hints.platform">
          <input v-model="d.environment.client_hints.platform" class="input" list="ch-platforms" />
          <datalist id="ch-platforms"><option value="Windows" /><option value="macOS" /><option value="Linux" /><option value="Android" /><option value="Chrome OS" /></datalist>
        </Field>
        <Field label="Platform version" path="environment.client_hints.platform_version">
          <input v-model="d.environment.client_hints.platform_version" class="input" placeholder="19.0.0" />
        </Field>
        <Field label="Architecture" path="environment.client_hints.architecture">
          <input v-model="d.environment.client_hints.architecture" class="input" placeholder="x86 / arm" />
        </Field>
        <Field label="Bitness" path="environment.client_hints.bitness">
          <input v-model="d.environment.client_hints.bitness" class="input" placeholder="64" />
        </Field>
        <Field label="Model" path="environment.client_hints.model">
          <input v-model="d.environment.client_hints.model" class="input" placeholder="Pixel 7" />
        </Field>
        <div class="flex items-end gap-5 pb-1.5">
          <label class="opt-label"><input v-model="d.environment.client_hints.mobile" type="checkbox" /> Mobile</label>
          <label class="opt-label"><input v-model="d.environment.client_hints.wow64" type="checkbox" /> WoW64</label>
        </div>
      </div>
    </div>

    <div class="opt" data-tip-host>
      <label class="opt-label"><input v-model="d.environment.follow_exit" type="checkbox" class="switch" /> Follow the exit</label>
      <InfoTip label="Follow the exit">
        At every start the time zone, geolocation, languages (Accept-Language too) and locale are
        the country the network check located the exit in (the proxy's; without a proxy, this machine's or the VPN's IP).
        The fields below apply with this off, and where a start cannot locate the exit: the profile then runs with them
        (no time zone: this machine's) and its Running status says so.
      </InfoTip>
      <span v-if="d.environment.follow_exit" class="chip ml-2">Languages, locale, time zone: from the exit</span>
    </div>
    <!-- with Follow the exit these values wait (they apply once it is off): still editable, so never faded; the chip
         above says where the values come from meanwhile -->
    <div class="grid gap-4 md:grid-cols-3">
      <Field label="Languages" path="environment.languages" hint="Comma separated, first is primary">
        <ListInput v-model="d.environment.languages" placeholder="en-US, en" />
      </Field>
      <Field label="Locale" path="environment.locale" hint="Empty: the first language">
        <input v-model.trim="d.environment.locale" class="input" placeholder="en-US" />
      </Field>
      <div class="flex items-start gap-2">
        <!-- the button stays outside the <label>: its text would become part of the field's name -->
        <Field
          label="Timezone (IANA)"
          path="environment.timezone"
          class="flex-1"
          help="Empty: each start takes the zone the network check located the exit in (the network's last check; without a network, this machine's exit check in Network Center), else this machine's. UTC, as in Tor and Mullvad Browser, hides the real one."
          caveat="Sites compare the zone name with the IP's location (UTC is flagged)."
        >
          <input v-model.trim="d.environment.timezone" class="input" list="tz-list" placeholder="Europe/Berlin" />
          <datalist id="tz-list"><option v-for="tz in timezones" :key="tz" :value="tz" /></datalist>
        </Field>
        <button type="button" class="btn mt-6 shrink-0" @click="d.environment.timezone = 'UTC'">UTC</button>
      </div>
    </div>

    <div class="grid gap-4 md:grid-cols-3">
      <Field label="Color scheme" path="environment.color_scheme">
        <select v-model="d.environment.color_scheme" class="input">
          <option :value="null">Not overridden</option><option value="light">light</option><option value="dark">dark</option><option value="no-preference">no-preference</option>
        </select>
      </Field>
      <Field label="Reduced motion" path="environment.reduced_motion">
        <select v-model="d.environment.reduced_motion" class="input">
          <option :value="null">Not overridden</option><option value="reduce">reduce</option><option value="no-preference">no-preference</option>
        </select>
      </Field>
      <Field label="Forced colors" path="environment.forced_colors">
        <select v-model="d.environment.forced_colors" class="input">
          <option :value="null">Not overridden</option><option value="active">active</option><option value="none">none</option>
        </select>
      </Field>
    </div>

    <div class="grid gap-4 md:grid-cols-2">
      <Field label="WebRTC IP handling" path="environment.webrtc_policy" hint="Which local addresses WebRTC may expose">
        <select v-model="d.environment.webrtc_policy" class="input">
          <option value="auto">auto (default): UDP where TCP goes, never around a proxy</option>
          <option value="default">default (all interfaces)</option>
          <option value="default_public_and_private_interfaces">public and private interfaces</option>
          <option value="default_public_interface_only">public interface only</option>
          <option value="disable_non_proxied_udp">disable non-proxied UDP (no WebRTC UDP at all)</option>
          <option value="off">off (no RTCPeerConnection: video calls break; LDS Chromium build)</option>
        </select>
        <template v-if="d.environment.webrtc_policy === 'off'" #caveat>
          Pages see no RTCPeerConnection: video calls and other WebRTC sites break, and sites notice, as every Chrome has it.
          "Auto" keeps WebRTC without sending UDP around the proxy.
        </template>
        <template v-if="d.environment.webrtc_policy === 'auto'" #help>
          Direct and VPN networks: the default route only (no local addresses). A SOCKS5 proxy whose UDP the LDS relay
          carries: through the proxy. Any other proxy, with an LDS build: one host candidate as from Chrome (an mDNS name;
          on Android a home address made for the profile), and no WebRTC datagram leaves around the proxy; an older build: no WebRTC UDP (Chromium's "disable non-proxied UDP").
        </template>
      </Field>
      <Field v-if="d.environment.webrtc_policy !== 'off'" label="When the proxy carries no UDP" path="environment.webrtc_no_udp">
        <select v-model="d.environment.webrtc_no_udp" class="input">
          <option value="exit_ip">Show the exit IP (recommended)</option>
          <option value="hide">Hide (as before)</option>
        </select>
        <template #help>
          A page learns its public address from a STUN server over UDP. Many proxies carry UDP only to ports 80/443
          (some residential proxies) or none (HTTP proxies), so a site that asks Google's STUN on port 19302 would
          see no WebRTC IP. "Show": the LDS relay sends the request through the proxy to a STUN server on a port it carries
          (Settings → Network) and gives the page the real address that server sees; with no UDP at all it answers with
          the exit IP from the exit check. Never an address of this machine. "Hide": no address, as before.
        </template>
        <template v-if="d.environment.webrtc_no_udp !== 'hide'" #caveat>
          A site that runs its own STUN server can see that no request reached it while the page got an address.
        </template>
      </Field>
      <Field label="WebGL" path="environment.webgl">
        <select v-model="d.environment.webgl" class="input">
          <option value="auto">Auto (host GPU, software rendering without one)</option>
          <option value="gpu">GPU (host graphics)</option><option value="swiftshader">SwiftShader (software)</option><option value="disabled">disabled</option>
        </select>
        <template #help>Auto: this machine's GPU, or software rendering on SwiftShader where no GPU renders WebGL.</template>
        <template #caveat>SwiftShader lowers security for untrusted pages (Chromium's warning)</template>
      </Field>
    </div>

    <div>
      <div class="opt" data-tip-host>
        <label class="opt-label"><input v-model="d.environment.keep_active" type="checkbox" class="switch" /> Keep pages active</label>
        <InfoTip label="Keep pages active">
          Pages do not see the tab going to the background, the window being minimized or losing focus:
          focus stays on the page, timers are not throttled; with the LDS Chromium build document.visibilityState stays "visible".
        </InfoTip>
      </div>
      <div class="opt" data-tip-host>
        <label class="opt-label"><input v-model="d.environment.portable_rendering" type="checkbox" class="switch" /> Portable rendering</label>
        <InfoTip label="Portable rendering">
          Native (stock switches --disable-skia-runtime-opts, --disable-accelerated-2d-canvas): Skia
          without this CPU's own code paths and a software 2D canvas, so canvas output depends less on this machine.
        </InfoTip>
        <InfoTip kind="warn" label="Portable rendering">Drawing is slower, most on canvas-heavy pages.</InfoTip>
      </div>
    </div>

    <Section hid="h-code-paths" title="Rendering code paths" :level="3" collapsible :default-open="false" :summary="codeSummary" :force-open="codeError">
      <div class="grid gap-4 pt-1 md:grid-cols-2">
        <Field label="CPU raster code paths" path="environment.raster_arch">
          <select v-model="d.environment.raster_arch" class="input">
            <option v-for="[v, text] in RASTER" :key="String(v)" :value="v">{{ text }}</option>
          </select>
          <template #help>
            Canvas Chromium draws on the CPU computes as on this device class. Auto: the identity's class — arm64 for Android, iPhone and Apple Silicon Macs, else x86-64-v3.
          </template>
          <template #caveat>arm64 draws 6-10 times slower than this machine's own code</template>
        </Field>
        <Field label="CPU vendor's estimates" path="environment.raster_vendor"
               help="Whose approximate reciprocals (RCPPS, RSQRTPS) canvas blend modes on x86-64-v3 and the Opus encoder compute with: Intel and AMD give different bits, which a page sees. Auto: Intel for an Intel Mac, else this machine's CPU. Both models are bit-exact; arm64 has none">
          <select v-model="d.environment.raster_vendor" class="input">
            <option v-for="[v, text] in VENDOR" :key="String(v)" :value="v">{{ text }}</option>
          </select>
        </Field>
        <Field label="WebAudio code paths" path="environment.audio_arch"
               help="OfflineAudioContext, AnalyserNode and the output compute as on this device class: Blink's vector kernels and RustFFT's planner. Auto: the identity's class — arm64 for Android, arm64 with the Mac's biquad for Apple Silicon Macs, none for iPhone (WebKit), else x86-64 with AVX. With Android's libm the values are an Android device's; a Mac's are plausible (the rest of vDSP and Apple's libm are not reproduced)">
          <select v-model="d.environment.audio_arch" class="input">
            <option v-for="[v, text] in AUDIO" :key="String(v)" :value="v">{{ text }}</option>
          </select>
        </Field>
        <Field label="Default NaN" path="environment.default_nan"
               help="The NaN the CPU makes for Infinity - Infinity, 0/0 and the like, as float typed arrays and DataViews store it: ARM's has the sign bit clear (a page reads 127), x86's set (255). Auto: the identity's class — ARM for Android, iPhone and Apple Silicon Macs, else x86, this machine's own">
          <select v-model="d.environment.default_nan" class="input">
            <option v-for="[v, text] in NAN" :key="String(v)" :value="v">{{ text }}</option>
          </select>
        </Field>
        <Field label="Text rendering" path="environment.font_platform"
               help="Text as Chrome on this OS renders and measures it: hinting, subpixel positioning, text gamma and contrast, font metric rules. Auto: the identity's OS; a Linux identity keeps this machine's own">
          <select v-model="d.environment.font_platform" class="input">
            <option v-for="[v, text] in FONT_PLATFORM" :key="String(v)" :value="v">{{ text }}</option>
          </select>
        </Field>
      </div>
    </Section>

    <div class="grid gap-4 md:grid-cols-2">
      <Field label="Protected content (DRM)" path="environment.enable_widevine" class="md:col-span-2">
        <select v-model="d.environment.enable_widevine" class="input">
          <option :value="null">Blocked (default)</option>
          <option :value="false">Blocked</option>
          <option :value="true">Allowed</option>
        </select>
        <template #help>
          Blocked by default: Chrome's own setting "Don't allow sites to use content protection services". Pages are told
          Widevine is unsupported, Clear Key still plays. Allowed: Netflix, Spotify, Disney+ and other DRM video play.
        </template>
        <template v-if="d.environment.enable_widevine" #caveat>
          Needs a Chromium build with the Widevine CDM (lds-build.json feature widevine), else the profile does not
          start. The CDM arrives through the profile's network and names this host's system in its license requests;
          on Windows and macOS identities a page that reads them sees another browser (no VMP signature).
        </template>
      </Field>
      <div class="opt md:col-span-2" data-tip-host>
        <label class="opt-label"><input v-model="d.environment.class_devices" type="checkbox" class="switch" /> The device class's camera, microphone and speakers</label>
        <InfoTip label="The device class's camera, microphone and speakers">
          Without a camera or microphone of its own the profile lists a laptop's of its
          OS (Windows: Realtek audio and an Integrated Camera; macOS: a MacBook Pro's), the camera black, the microphone
          silent. Off: none at all. Never this machine's devices.
        </InfoTip>
      </div>
      <Field label="Headless" path="environment.headless"
             help="Auto: a window on the display, or on your own desktop session when LDS runs outside it; else an LDS-managed Xvfb (Windows: a private window station); headless only without either">
        <select v-model="d.environment.headless" class="input">
          <option :value="null">Auto</option><option :value="true">Headless (pages see HeadlessChrome)</option><option :value="false">Headed window</option>
        </select>
      </Field>
    </div>
  </div>
</template>
