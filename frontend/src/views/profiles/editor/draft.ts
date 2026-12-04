// Editable profile document: defaults mirror backend/lds/schemas/{profile,environment}.py.
import type { DeviceTemplate, Environment, GpuIdentityMode, Profile, ProfileEditable, Runtime, WebGLIdentity, WebGpuIdentityKey } from '../../../api/types'
import { clone } from '../../../util'

const DEFAULT_ENV: Environment = {
  schema_version: 1,
  user_agent: null,
  client_hints: null,
  languages: ['en-US', 'en'],
  locale: null,
  follow_exit: true,
  timezone: null,
  viewport: null,
  screen: null,
  device_scale_factor: null,
  mobile: false,
  touch: null,
  max_touch_points: 5,
  hardware_concurrency: null,
  device_memory: null,
  platform: null,
  color_depth: null,
  color_scheme: null,
  reduced_motion: null,
  forced_colors: null,
  geolocation: null,
  webrtc_policy: 'auto', // every profile: LDS picks by the route; 'off' breaks calls and stays selectable
  webrtc_no_udp: 'exit_ip', // a page's STUN the proxy does not carry still shows the exit
  ip_family: null, // LDS decides at every start
  block_trackers: false, // a new profile starts with it on (NEW_PROFILE_ENV)
  quic: true,
  tcp_fingerprint: 'auto', // the presented OS's SYN where the profile's namespace sends it
  tcp_window_scale: null, // Android on Wi-Fi: the vendor's (Device Lab: the device's)
  tls_min_version: null,
  tls_trust_anchor_ids: null, // Device Lab: the device's ClientHello's
  webgl: 'auto',
  webgl_identity: null,
  noise: 'device',
  noise_seed: null,
  noise_readback: false,
  portable_rendering: false,
  raster_arch: null, // the identity's device class (emulation.raster_arch)
  raster_vendor: null, // an Intel Mac's Intel, else this machine's CPU (emulation.raster_vendor)
  libm: null,
  font_platform: null, // the identity's OS (emulation.font_platform)
  audio_arch: null, // the identity's device class (emulation.audio_arch)
  default_nan: null, // the identity's CPU (emulation.default_nan)
  cpu_throttling_rate: null,
  gpu_throttling_rate: null,
  headless: null,
  keep_active: false,
  vendor: null,
  webgl_caps: null,
  webgl_max_contexts: null,
  media_hw: null,
  shader_precision: null,
  webgl_render: null,
  fonts: null,
  disable_background_networking: false, // a new profile starts with it on (NEW_PROFILE_ENV)
  block_sensors: false,
  webgpu: 'gpu',
  webgpu_caps: null,
  battery: 'host',
  netinfo: 'host',
  strip_tracking_params: false,
  global_privacy_control: false,
  do_not_track: null,
  max_fps: null,
  enable_widevine: null,
  class_devices: false,
}

/** Every protection on for a new browser profile (services/profiles.py NEW_PROFILE_ENV);
 * DEFAULT_ENV is the schema's defaults. */
const NEW_PROFILE_ENV: Partial<Environment> = {
  noise: 'profile',
  noise_readback: true, // one noise on every 2D canvas read path
  webgl_identity: { mode: 'masked' },
  global_privacy_control: true,
  strip_tracking_params: true,
  battery: 'fixed',
  netinfo: '4g',
  block_trackers: true,
  disable_background_networking: true,
  block_sensors: true,
  webgpu: 'disabled',
}

/** The API stores environments without null keys; the editor wants every key present. */
export function fullEnv(raw?: Partial<Environment>): Environment {
  return { ...clone(DEFAULT_ENV), ...clone(raw ?? {}) }
}

export function emptyDraft(): ProfileEditable {
  return {
    name: '',
    group_name: 'default',
    tags: [],
    description: '',
    notes: '',
    runtime: 'chromium',
    isolation: 'process',
    template_id: null,
    browser_build_id: null,
    network_id: null,
    camera_id: null,
    environment: fullEnv(NEW_PROFILE_ENV), // a new profile's protective defaults
    permissions: {},
    media: {
      microphone: 'none',
      microphone_file: null,
      microphone_source: null,
      microphone_label: 'Microphone',
      speakers_label: 'Speakers',
      sample_rate: 48000,
      channels: 1,
    },
    automation: { cdp_enabled: false, stealth: true, input_speed: null },
    storage: { password_store: 'basic', third_party_cookies: 'block', ephemeral: false },
    resource_limits: { cpu_cores: null, ram_mb: null },
    start_urls: [],
    priority: 0,
  }
}

const KEYS = Object.keys(emptyDraft()) as (keyof ProfileEditable)[]

export function draftFrom(p: Profile): ProfileEditable {
  const d = emptyDraft()
  const src = clone(p) as unknown as Record<string, unknown>
  for (const k of KEYS) if (src[k] !== undefined) (d as unknown as Record<string, unknown>)[k] = src[k]
  d.environment = fullEnv(p.environment)
  d.media = { ...emptyDraft().media, ...p.media }
  d.automation = { ...emptyDraft().automation, ...p.automation }
  d.resource_limits = { ...emptyDraft().resource_limits, ...p.resource_limits }
  d.storage = { ...p.storage }
  d.automation = { ...emptyDraft().automation, ...p.automation }
  return d
}

/** A new Android VM leaves the new-profile protective defaults to the server, which sets none there (no LDS gateway,
 * no Chromium switches or prefs); a value the user changed from the draft's default is still sent. */
export function leaveAndroidDefaults(body: ProfileEditable): void {
  if (body.runtime !== 'android_avd') return
  const d = emptyDraft()
  const env = body.environment as Partial<Environment>
  for (const k of Object.keys(NEW_PROFILE_ENV) as (keyof Environment)[]) {
    if (JSON.stringify(env[k]) === JSON.stringify(d.environment[k])) delete env[k]
  }
  if (body.storage.third_party_cookies === d.storage.third_party_cookies) body.storage.third_party_cookies = 'allow' // the server's
}

/** PATCH body: only the fields that changed (runtime/isolation may not be sent while running). */
export function changedFields(before: ProfileEditable, after: ProfileEditable): Partial<ProfileEditable> {
  const out: Record<string, unknown> = {}
  for (const k of KEYS) {
    if (JSON.stringify(before[k]) !== JSON.stringify(after[k])) out[k] = after[k]
  }
  const env = out.environment as Environment | undefined
  // an unchanged seed is left out, so the server keeps the stored one: a stale draft cannot write an old seed back
  if (env?.noise_seed && env.noise_seed === before.environment.noise_seed) {
    const { noise_seed: _, ...rest } = env
    out.environment = rest
  }
  return out as Partial<ProfileEditable>
}

const RUNTIME_FOR_BACKEND: Record<DeviceTemplate['backend'], Runtime> = {
  chromium_desktop: 'chromium',
  chromium_mobile_emulation: 'chromium_mobile',
  android_avd: 'android_avd',
}

/** Environment keys a template never overrides: the Privacy tab (with tracking protection), the network
 * protections and the address family are the profile's own, not the device's. */
const OWN_KEYS = [
  'webgl_identity', 'noise', 'noise_seed', 'noise_readback', 'cpu_throttling_rate', 'gpu_throttling_rate',
  'block_trackers', 'quic', 'disable_background_networking', 'block_sensors', 'webgpu', 'battery', 'netinfo', 'strip_tracking_params',
  'global_privacy_control', 'do_not_track', 'portable_rendering', 'ip_family', 'enable_widevine',
  'tls_min_version', 'tcp_fingerprint',
] as const satisfies readonly (keyof Environment)[]

/** A template's environment and runtime, like the server does for an empty env. The OWN_KEYS stay the profile's:
 * a template describes a device, and the noise seed changes only through "New seed" (a null seed draws a new one).
 * WebRTC "auto", "off" and "disable_non_proxied_udp" are protections too and stay; another policy comes from the
 * template. */
export function applyTemplate(d: ProfileEditable, t: DeviceTemplate): void {
  const own = d.environment
  d.template_id = t.id
  d.environment = { ...fullEnv(t.data.environment), ...Object.fromEntries(OWN_KEYS.map((k) => [k, own[k]])) }
  if (own.webrtc_policy === 'auto' || own.webrtc_policy === 'off' || own.webrtc_policy === 'disable_non_proxied_udp') {
    d.environment.webrtc_policy = own.webrtc_policy
  }
  d.runtime = RUNTIME_FOR_BACKEND[t.backend]
  if (d.runtime === 'android_avd') d.isolation = 'vm'
  else if (d.isolation === 'vm') d.isolation = 'process'
}

/** Text inputs leave "" behind; for optional environment strings that means "not set". */
export function cleaned(d: ProfileEditable): ProfileEditable {
  const out = clone(d)
  const env = out.environment
  for (const k of ['user_agent', 'locale', 'timezone', 'platform', 'vendor'] as const) if (!env[k]) env[k] = null
  const id = env.webgl_identity
  if (id) {
    // the switch takes 1..256 characters per key: an empty field means "this host's value", i.e. no key
    for (const k of IDENTITY_KEYS) if (!id[k]) delete id[k]
    if (id.webgpu) for (const k of WEBGPU_KEYS) if (!id.webgpu[k]) delete id.webgpu[k]
    if (id.webgpu && !Object.keys(id.webgpu).length) delete id.webgpu
  }
  out.camera_id ||= null
  out.media.microphone_file ||= null
  if (out.media.microphone !== 'virtual') out.media.microphone_source = null
  return out
}

// networks whose traffic goes through the profile's LDS gateway (proxy mode and OS isolation alike)
export const GATEWAY_KINDS = ['http', 'https', 'socks4', 'socks4a', 'socks5', 'ssh']

export const IDENTITY_KEYS = ['vendor', 'renderer', 'unmasked_vendor', 'unmasked_renderer'] as const
export const WEBGPU_KEYS: WebGpuIdentityKey[] = ['vendor', 'architecture', 'device', 'description']

export function identityMode(id: WebGLIdentity | null): GpuIdentityMode {
  return id?.mode ?? 'host'
}
/** The identity for a mode; "device" keeps strings already entered. */
export function identityFor(mode: GpuIdentityMode, current: WebGLIdentity | null): WebGLIdentity | null {
  if (mode === 'host') return null
  if (mode === 'masked') return { mode }
  return current?.mode === 'device' ? current : { mode }
}
