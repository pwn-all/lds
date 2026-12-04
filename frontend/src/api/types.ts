// Shapes of the LDS REST API (backend/lds/schemas/*.py, backend/lds/api/*.py).
import type {
  Accuracy,
  BenchCategory,
  Category,
  DeviceHint,
  DeviceSnapshotDoc,
  DeviceType,
  ExpectedRow,
  Issue,
  Json,
  PlatformName,
  ReportResult,
  ReportRow,
  Stability,
  ValidationReport as LabValidationReport,
  ValidationStatus as LabStatus,
} from '../../../capture/src/core/types'

export const PROFILE_STATES = [
  'CREATED',
  'VALIDATING',
  'QUEUED',
  'STARTING',
  'RUNNING',
  'STOPPING',
  'STOPPED',
  'ERROR',
  'CRASHED',
  'IMPORT_FAILED',
] as const
export type ProfileState = (typeof PROFILE_STATES)[number]

// Mirrors PERMISSION_NAMES in backend/lds/schemas/profile.py.
export const PERMISSION_NAMES = [
  'geolocation',
  'notifications',
  'camera',
  'microphone',
  'clipboard-read',
  'clipboard-write',
  'midi',
  'background-sync',
  'persistent-storage',
  'screen-wake-lock',
  'accelerometer',
  'gyroscope',
  'magnetometer',
  'idle-detection',
  'local-fonts',
  'window-management',
  'storage-access',
  'payment-handler',
] as const
export type PermissionSetting = 'granted' | 'denied' | 'prompt'

export type Runtime = 'chromium' | 'chromium_mobile' | 'android_avd'
export type Isolation = 'process' | 'os' | 'vm'

export interface Size {
  width: number
  height: number
}
export interface Brand {
  brand: string
  version: string
}
/** environment.py ClientHints; a brand list left null is the build's own (Chromium and its GREASE entry). */
export interface ClientHints {
  brands: Brand[] | null
  full_version_list: Brand[] | null
  brand?: string | null // the device browser's brand ("Google Chrome"): its lists from the build (patch 0060)
  platform: string
  platform_version: string
  architecture: string
  bitness: string
  model: string
  mobile: boolean
  wow64: boolean
}
export interface Geolocation {
  latitude: number
  longitude: number
  accuracy: number
}
export type WebRtcPolicy =
  | 'auto' // LDS picks at every start: UDP takes the route TCP takes, never around a proxy
  | 'default'
  | 'default_public_and_private_interfaces'
  | 'default_public_interface_only'
  | 'disable_non_proxied_udp'
  | 'off' // no RTCPeerConnection (LDS patch 0009)

export interface Environment {
  schema_version: number
  user_agent: string | null
  client_hints: ClientHints | null
  languages: string[]
  locale: string | null
  /** at every start the exit country's time zone, geolocation, languages and locale */
  follow_exit: boolean
  timezone: string | null
  viewport: Size | null
  screen: Size | null
  device_scale_factor: number | null
  mobile: boolean
  touch: boolean | null
  max_touch_points: number
  hardware_concurrency: number | null
  device_memory: number | null
  platform: string | null
  color_depth: number | null
  color_scheme: 'light' | 'dark' | 'no-preference' | null
  reduced_motion: 'reduce' | 'no-preference' | null
  forced_colors: 'active' | 'none' | null
  geolocation: Geolocation | null
  webrtc_policy: WebRtcPolicy
  webrtc_no_udp: 'exit_ip' | 'hide'
  /** ipv4: A records only, no IPv6 connections (--lds-ipv4-only, the LDS gateway), no IPv6 WebRTC candidates;
   * null: LDS decides at start (ipv4 where WebRTC can show an address on this machine's or a direct network) */
  ip_family: 'auto' | 'ipv4' | null
  /** the profile's LDS gateway refuses connections to the block lists' domains (proxy and SSH networks only) */
  block_trackers: boolean
  quic: boolean // false: --disable-quic
  /** auto: the presented OS's TCP SYN where the profile's namespace sends it (OS isolation on WireGuard/OpenVPN); host: this host's own */
  tcp_fingerprint: 'auto' | 'host'
  tcp_window_scale: 8 | 9 | 10 | null
  tls_min_version: 'tls1.2' | 'tls1.3' | null
  /** the ClientHello's Trust Anchor IDs (0xca34): false none (Brave, Samsung Internet); null: by brand, else the build's */
  tls_trust_anchor_ids: boolean | null
  webgl: 'auto' | 'gpu' | 'swiftshader' | 'disabled' // auto: this machine's GPU, SwiftShader (software) without one
  webgl_identity: WebGLIdentity | null // null: the host's GPU strings
  noise: NoiseMode
  noise_seed: string | null // 32 lowercase hex; the server draws it at create
  /** with noise 'profile': getImageData gets the exports' noise too (--lds-farbling-readback, patch 0059); on for a new profile */
  noise_readback: boolean
  /** opt-in: stock --disable-skia-runtime-opts and --disable-accelerated-2d-canvas (slower drawing) */
  portable_rendering: boolean
  /** --lds-raster-arch (patch 0031): the device class's CPU raster code paths; null: the identity's class */
  raster_arch: 'arm64' | 'x64-ml3' | 'x64-ml4' | null
  /** --lds-raster-vendor (patch 0071): whose x86 reciprocal estimates canvas blending and Opus use; null: an Intel
   *  Mac's Intel, else this machine's CPU */
  raster_vendor: 'intel' | 'amd' | null
  /** --lds-libm (patch 0032): Android's sin/cos/sincos; cr (patch 0056): CORE-MATH for a Mac; null: the identity's */
  libm: 'bionic' | 'cr' | null
  /** --lds-font-platform (patch 0033): the OS whose text parameters and metric rules apply; null: the identity's */
  font_platform: 'android' | 'mac' | 'win' | null
  /** --lds-audio-arch (patch 0034): the device class's WebAudio code paths and FFT planner; null: the identity's */
  audio_arch: 'arm64' | 'arm64-apple' | 'x64-avx' | 'x64-sse41' | null
  /** --lds-arm-default-nan (patch 0036): the device CPU's default NaN in float typed arrays; null: the identity's */
  default_nan: 'arm' | 'x86' | null
  /** Device Lab: class switches left to this host (no --lds-raster-arch, --lds-audio-arch, ...) */
  host_classes?: ('raster' | 'audio' | 'libm' | 'nan' | 'webgl')[]
  /** portable: LDS's text stack; system: this host's (--lds-font-render=system, build feature font_render_system) */
  font_render?: 'portable' | 'system'
  /** the surfaces profile noise covers (--lds-noise-surfaces, feature noise_surfaces); null: every one */
  noise_surfaces?: ('canvas' | 'webgl' | 'audio')[] | null
  audio_input?: 'file' | 'live' | 'none' // Device Lab's microphone
  cpu_throttling_rate: number | null
  /** the GPU process under a cgroup cpu.max of 1/rate of this host's CPUs (Device Lab calibrates it) */
  gpu_throttling_rate: number | null
  headless: boolean | null
  keep_active: boolean
  vendor: string | null // navigator.vendor (patch 0008)
  webgl_caps: WebGLCaps | null
  webgl_max_contexts: number | null // --lds-webgl-max-contexts (patch 0021): Chrome 16, on Android 8
  media_hw: string[] | null // --lds-media-hw (patch 0022): codecs decodingInfo calls powerEfficient
  // mediump/lowp on SwiftShader (patch 0024): binary16 as mobile GPUs, highp as desktop/Apple; null: LDS decides
  shader_precision: 'fp16' | 'highp' | null
  // WebGL drawing on SwiftShader as a GPU (patch 0027, stock emulateDithering); null fields and null: LDS decides
  webgl_render: { dither: boolean | null; filter_bits: number | null; filter_floor: boolean; math: boolean | null } | null
  fonts: FontSet | null
  disable_background_networking: boolean
  block_sensors: boolean
  // privacy protections (environment.py): defaults are the browser's own behaviour
  webgpu: 'gpu' | 'disabled'
  // the device's WebGPU (patch 0028): features allow-list, limits lowered in Dawn, getPreferredCanvasFormat()
  webgpu_caps: { features: string[] | null; limits: Record<string, number>; canvas_format: 'bgra8unorm' | 'rgba8unorm' | null } | null
  battery: 'host' | 'fixed'
  netinfo: 'host' | '4g'
  strip_tracking_params: boolean
  global_privacy_control: boolean
  do_not_track: boolean | null // null: the profile's own Chromium setting is left alone
  max_fps: number | null // --lds-max-fps (patch 0016): lowers the frame rate only; Device Lab sets the device's
  /** protected content (DRM): null or false blocked (Chrome's "Don't allow sites to use content protection services"); true
   * allowed, only on a build whose manifest lists widevine (the CDM) */
  enable_widevine: boolean | null
  /** a profile without its own camera, microphone or speakers lists its device class's (a laptop's, by OS) */
  class_devices: boolean
}
/** environment.py WebGLCaps (patches 0005, 0020): restricts the host's WebGL, never adds to it. */
export interface WebGLCaps {
  webgl2: boolean
  ext1: string[] | null // null: no filtering
  ext2: string[] | null
  limits: Record<string, number>
  precision: Record<string, number[]> // "VERTEX_SHADER.MEDIUM_FLOAT": [rangeMin, rangeMax, precision]
  samples: Record<string, number[]> // renderbuffer format -> sample counts (WebGL2)
  webkit_limits?: Record<string, number> // a WebKit session's other limits (LDS WebKit patch 0018)
}
/** environment.py FontSet: the families pages may use (Linux, per-profile fontconfig). */
export interface FontSet {
  families: string[]
  aliases: Record<string, string>
  auto_substitute?: boolean
  /** The Android release whose fonts.xml builds the closed fontconfig (families and aliases are its names) */
  android?: number | null
  /** The device's faces the font library has byte for byte (Device Lab): such a family offers only these faces */
  faces?: FontFace[]
}
/** environment.py FontFace: one face of a device's font file, pinned by PostScript name and file */
export interface FontFace {
  family: string
  postscript_name: string
  sha256: string
}
/** GET /profiles/font-presets */
export interface FontPresets {
  presets: { id: string; name: string; families: string[]; aliases: Record<string, string>; android?: number | null }[]
  available: string[]
  metric_substitutions?: Record<string, string>
  /** The set a profile without one shows here while it keeps this host's identity (the Linux desktop fonts the font
   * library adds at launch); null: the host's fonts as they are. */
  host_identity: FontSet | null
}
export type NoiseMode = 'device' | 'profile'
/** GPU identity pages are told (LDS patch 0006, `--lds-webgl-identity`); environment.py WebGLIdentity. Reported values:
 * rendering stays on the host GPU (or SwiftShader). masked: the generalised bucket of this machine's GPU (strings,
 * GPUAdapterInfo, WebGL limits and extensions), set at launch. device: the strings; an absent one keeps the host's. */
export interface WebGLIdentity {
  mode: GpuIdentityMode
  vendor?: string | null
  renderer?: string | null
  unmasked_vendor?: string | null
  unmasked_renderer?: string | null
  webgpu?: Partial<Record<WebGpuIdentityKey, string | null>> | null
}
export type WebGpuIdentityKey = 'vendor' | 'architecture' | 'device' | 'description'
export type GpuIdentityMode = 'auto' | 'host' | 'masked' | 'device'
/** Values a real Chrome reports for an environment (POST /profiles/ranges). */
export interface EnvironmentRanges {
  os: string
  chrome_major: number
  device_memory: number[]
  color_depth: number[]
  hardware_concurrency: { min: number; max: number }
  device_scale_factor: { min: number; max: number; typical: number[] }
  max_touch_points: { min: number; max: number; typical: number[] }
  platform: string[]
  client_hints: { platform: string | null; architecture: string[]; bitness: string[] }
  build: { id: string; version: string }
}

export interface ValidationIssue {
  level: 'error' | 'warning' | 'info'
  code: string
  field: string
  message: string
}
export interface ValidationReport {
  state: 'valid' | 'warning' | 'invalid'
  issues: ValidationIssue[]
  params: Record<string, string>
  accuracy?: Record<string, Accuracy> // device-surface params with a working mechanism; older stored reports have none
}

export interface ProfileEditable {
  name: string
  group_name: string
  tags: string[]
  description: string
  notes: string
  runtime: Runtime
  isolation: Isolation
  template_id: string | null
  browser_build_id: string | null
  network_id: string | null
  camera_id: string | null
  environment: Environment
  permissions: Partial<Record<string, PermissionSetting>>
  media: MediaConfig
  automation: { cdp_enabled: boolean; stealth: boolean; input_speed?: number | null }
  storage: { password_store: 'basic' | 'os_keyring'; third_party_cookies: 'allow' | 'block'; ephemeral: boolean }
  resource_limits: { cpu_cores: number | null; ram_mb: number | null }
  start_urls: string[]
  priority: number
}

export interface Profile extends Omit<ProfileEditable, 'environment'> {
  id: string
  status: ProfileState
  status_reason: string | null
  isolation_effective: Record<string, unknown> | null
  environment: Partial<Environment>
  validation_state: ValidationReport['state']
  validation: Partial<ValidationReport>
  archived_at: string | null
  created_at: string
  updated_at: string
  last_started_at: string | null
  last_stopped_at: string | null
  /** the profile has a password: its browser data is encrypted while it is closed */
  data_encrypted: boolean
}

export interface ProfileGroup {
  name: string
  count: number
}

export interface RuntimeStatus {
  state: string
  browser: string | { product: string; userAgent: string }
  headless: boolean
  xvfb?: { display: string; size: string } | null // headed on an LDS-managed virtual display
  // where the window is: the server's display, this user's desktop session, Xvfb, a private window station, headless
  display_mode?: 'display' | 'desktop' | 'xvfb' | 'private' | 'headless'
  webgl_rendering?: string | null // what draws its WebGL: this host's GPU (its renderer string), SwiftShader, or off
  started_at: number
  rss_bytes: number
  cdp_relay?: boolean // automation through the token relay over the DevTools pipe (no debugging port)
  gateway: {
    port: number
    upstream: string
    connections: number
    active: number
    failed?: number
    bytes_up: number
    bytes_down: number
    blocked_local?: number // connections to loopback, link-local or private destinations refused
    block_local?: boolean
    [k: string]: unknown
  } | null
  /** WebRTC UDP relay: the LDS Chromium build in proxy mode (loopback) or a proxy namespace with UDP (tun) */
  udp_relay?: {
    mode: 'relay' | 'web_ports' | 'resolve_only'
    ports: number[] | null // web_ports: the only destination ports relayed
    blocked_port: number // datagrams to other ports, dropped here
    opened: number
    failed: number
    flows: number
    datagrams_up: number
    datagrams_down: number
    dropped: number
    blocked: number // resolve only: datagrams never sent
    blocked_local: number
    block_local: boolean
    resolved?: number // names resolved through the proxy (loopback relay)
    refused?: number // datagrams from another user's sockets
    last_error: string | null
  } | null
  emulation: { mode: string; applied: Record<string, unknown>; errors: Record<string, unknown> }
  pages: { id: string; url: string; title: string }[]
}

export interface DiagCheck {
  expected: unknown
  observed: unknown
  /** unverified: nothing observed to compare; stable: the noise row's output repeats (a page cannot verify noise);
   *  info: an observation only, nothing configured (navigator.webdriver) */
  result: 'match' | 'mismatch' | 'not_configured' | 'unverified' | 'stable' | 'info'
  mechanism?: string
  accuracy?: Accuracy
  note?: string // noise row: what the values were compared with; network rows: why this result; info rows: what the value means
  stable_within_page?: boolean // noise row
  name?: string | null // dns row: the unique beacon name of this run
}
export interface BrowserDiagnostics {
  raw: Record<string, unknown>
  analysis: {
    checks: Record<string, DiagCheck>
    consistency: Record<string, boolean>
    webrtc: {
      candidates: number
      udp_candidates: number
      /** source: candidate address, raddr (related address), ice_error (server) or ice_error_local (hostCandidate);
       *  exit: the address is the profile's exit (what sites see anyway) */
      exposed_addresses: { type: string; address: string; private: boolean; source?: string; exit?: boolean }[]
    }
    storage_persisted: boolean
    mismatches: string[]
    /** What sites see of the profile's network (the page's own requests through it): egress_ip, egress_ipv6, dns, timezone_vs_egress, tcp_syn (the SYN LDS sets, stated). */
    network?: Record<string, DiagCheck>
    network_mismatches?: string[]
    /** What a fingerprinting test would see that a real device of the profile's OS would not show. */
    realism?: { os: string | null; notes: { code: string; message: string }[] }
  }
}

export type NetworkKind =
  | 'direct'
  | 'http'
  | 'https'
  | 'socks4'
  | 'socks4a'
  | 'socks5'
  | 'ssh'
  | 'wireguard'
  | 'openvpn'

export interface ProxySettings {
  host: string
  port: number
  username: string | null
  password?: string
  password_ref?: string
  verify_tls: boolean
  ca_file: string | null
  udp_associate: boolean
}
export interface SshSettings {
  host: string
  port: number
  username: string
  auth: 'password' | 'key' | 'agent'
  password?: string
  password_ref?: string
  private_key?: string
  private_key_ref?: string
  passphrase?: string
  passphrase_ref?: string
  known_hosts: string
  keepalive_s: number
}
export interface WireGuardPeer {
  public_key: string
  preshared_key?: string
  preshared_key_ref?: string
  endpoint: string | null
  allowed_ips: string[]
  persistent_keepalive: number | null
}
export interface WireGuardSettings {
  private_key?: string
  private_key_ref?: string
  addresses: string[]
  dns: string[]
  mtu: number | null
  listen_port: number | null
  peers: WireGuardPeer[]
  amnezia?: Record<string, number> | null // AmneziaWG's Jc, Jmin, Jmax, S1, S2, H1-H4 (from its .conf)
}
export interface OpenVpnSettings {
  config: string
  username: string | null
  password?: string
  password_ref?: string
  inline_refs: Record<string, string>
  remotes: Record<string, unknown>[]
}
export interface NetworkBody {
  name: string
  kind: NetworkKind
  proxy?: ProxySettings
  ssh?: SshSettings
  wireguard?: WireGuardSettings
  openvpn?: OpenVpnSettings
  check_on_start: boolean
  dns_servers: string[]
  expected_exit_ipv4?: string
  expected_exit_ipv6?: string
  notes: string
}
export interface NetworkCompatibility {
  browser_proxy_mode: boolean
  full_stack_mode: string
  tcp: boolean
  udp: boolean | string
  requires_os_isolation: boolean
  notes: string
  warnings: string[]
}
export interface NetworkTestCheck {
  name: string
  status: 'ok' | 'failed' | 'skipped' | 'unsupported' | 'warning' // warning: passed, with a problem (a dead DNS server)
  ms?: number
  message?: string
  code?: string
  hint?: string | null
  [k: string]: unknown
}
export interface NetworkCheckSummary {
  valid: boolean
  failed: string[]
  ip: string | null
  country: string | null
  country_code: string | null
  region: string | null
  city: string | null
  timezone: string | null
  latitude: number | null
  longitude: number | null
  org: string | null
  /** what the proxy relays: full (any port), web_ports (80/443 only: QUIC yes, WebRTC UDP no), none */
  udp: 'full' | 'web_ports' | 'none' | 'unsupported' | 'untested' | null
  /** QUIC probe to 443 through the proxy; failed: launches send no QUIC through the relay */
  quic?: 'ok' | 'failed' | 'untested' | null
  udp_ip: string | null
  ping_ms: number | null
  ping_direct_ms?: number | null
  ping_via_proxy_ms?: number | null
  exit_to_target_ms?: number | null
  ping_target?: string | null
  geo_source?: string | null
  /** the exit's autonomous system; hosting: a hosting/data-centre network (information) */
  asn?: number | null
  as_org?: string | null
  hosting?: boolean | null
  warnings: string[]
  info?: string[]
}
export interface NetworkTestResult {
  status: 'ok' | 'failed' | 'skipped' | 'warning'
  kind?: string
  checks: NetworkTestCheck[]
  ssh_host_key?: { fingerprint: string; known_hosts_line: string }
  summary?: NetworkCheckSummary
}
/** Settings → Diagnostics: endpoints used by network checks (empty = not used). */
export interface DiagnosticsSettings {
  ip_echo_url: string
  ip_echo_field: string
  geoip_db: string
  geoip_asn_db: string
  geo_url: string
  ping_url: string
  stun_server: string
  /** QUIC server (host or host:443) for the UDP check of port 443 through the proxy */
  quic_probe: string
  ip6_echo_url: string
  dns_beacon_url: string
  tls_echo_url: string
}
/** Settings → Network */
export interface NetworkSettings {
  stun_fallback_resolvers: string[]
  stun_redirect_servers: string[]
  /** gateways, WebKit TLS routes and UDP relays refuse loopback, link-local and private destinations */
  block_local_destinations: boolean
}
export interface BlockList {
  id: string
  name: string
  filename: string
  domains: number
  skipped_lines: number
  imported_at: string
}
export interface GeoIpInfo {
  path: string
  database_type?: string
  built?: string
  ip_version?: number
  size_mb?: number
  error?: string
}
export interface Network {
  id: string
  name: string
  kind: NetworkKind
  config: Partial<NetworkBody>
  secret_refs: Record<string, unknown>
  notes: string
  validation_state: string
  compatibility: NetworkCompatibility
  last_test: NetworkTestResult | null
  last_test_at: string | null
  created_at: string
  updated_at: string
}

export interface DeviceTemplate {
  id: string
  name: string
  kind: string
  backend: 'chromium_desktop' | 'chromium_mobile_emulation' | 'android_avd'
  os: string
  builtin: boolean
  data: {
    description?: string
    compatibility_preset?: boolean
    environment?: Partial<Environment>
    android?: { device: string; api_level: number; abi: string; ram_mb: number; cores: number }
  }
  validation_state: string
  compatibility: { backend_label?: string; compatibility_preset?: boolean }
}

/** manager.py STOCK_SOURCES: rows of stock builds an older LDS discovered (never run: stock is not supported). */
export const STOCK_SOURCES = ['system', 'playwright']

export interface BrowserBuild {
  id: string
  name: string
  path: string
  version: string
  major: number
  source: string
  available: boolean
  lds_patch: Record<string, unknown> | null
  sha256: string | null
}

export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted'
export interface Job {
  id: string
  kind: string
  status: JobStatus
  progress: number
  message: string | null
  params: Record<string, unknown>
  result: Record<string, unknown> | null
  error: { code?: string; message?: string } | null
  created_at: string | null
  started_at: string | null
  finished_at: string | null
}

export interface AuditEvent {
  id: number
  ts: string
  actor: string
  action: string
  target_type: string | null
  target_id: string | null
  outcome: string
  correlation_id: string | null
  details: Record<string, unknown> | null
}

export interface Capability {
  feature: string
  status: string
  backend: string
  reason: string
}

export interface StatsSample {
  ts: number
  cpu: number
  ram_used: number
  ram_total: number
  disk_free: number
  disk_total: number
}

export interface SystemInfo {
  version: string
  python: string
  platform: string
  data_dir: string
  profiles_total: number
  profiles_by_status: Partial<Record<ProfileState, number>>
  scheduler: {
    queued: { profile_id: string; kind: string; priority: number; waiting: string | null }[]
    limits: Record<string, number>
    running: Record<string, number>
  }
  stats: StatsSample[]
}

export interface DoctorCheck {
  name: string
  status: string
  message: string
  hint: string | null
}
export interface DoctorReport {
  status: string
  checks: DoctorCheck[]
  report_id?: string
}
export interface ReportSummary {
  id: string
  kind: string
  target_type: string | null
  target_id: string | null
  status: string
  created_at: string
}
export interface ReportFull extends ReportSummary {
  data: unknown
}

export type TokenScope = 'full' | 'automation'

export interface AgentState {
  last: { actor: string; tool: string; at: number; mode: string } | null
  relay_clients: number
  relay_actors: string[]
}

export interface AgentActivityEvent {
  type: 'automation.activity'
  profile_id: string
}

export interface Handoff {
  request_id: string
  profile_id: string
  actor: string
  message: string
  deadline: number
  state: 'pending' | 'done' | 'cancelled' | 'timeout'
}

export interface HandoffEvent extends Handoff {
  type: 'automation.handoff'
}

export interface ApiToken {
  scope: TokenScope
  id: string
  name: string
  prefix: string
  created_at: string
  last_used_at: string | null
}

export type CameraBackend = 'v4l2loopback' | 'chromium_fake_capture' | 'host_device'
/** A photo, video or audio file in the media library (GET /media). */
export interface MediaFile {
  name: string
  kind: 'image' | 'video' | 'audio'
  path: string
  size: number
  modified: number
  width: number | null
  height: number | null
  video_codec: string | null
  audio_codec: string | null
  sample_rate: number | null
  channels: number | null
  duration: number | null
}
export interface AudioSource {
  kind: 'tone' | 'file' | 'stream' | 'silence'
  path: string | null
  url: string | null
  loop: boolean
  frequency: number
}
export interface MediaConfig {
  microphone: 'none' | 'fake_file' | 'virtual'
  microphone_file: string | null
  microphone_source: AudioSource | null
  microphone_label: string
  speakers_label: string
  microphone_extra_labels?: string[] // patch 0066: further microphones by name (a phone's Speakerphone, Headset earpiece)
  sample_rate: 44100 | 48000
  channels: 1 | 2
}
export type SourceKind = 'file' | 'image' | 'test_pattern' | 'synthetic' | 'v4l2_device' | 'rtsp' | 'stream'
export interface Crop {
  x: number
  y: number
  width: number
  height: number
}
export interface CameraSource {
  kind: SourceKind
  path: string | null
  device: string | null
  url: string | null
  pattern: 'testsrc2' | 'smptehdbars' | 'rgbtestsrc' | 'mandelbrot' | 'life'
  listen: boolean
}
export type CameraFit = 'contain' | 'cover' | 'stretch'
export interface CameraSettings {
  width: number
  height: number
  fps: number
  keep_aspect: boolean
  fit: CameraFit
  zoom: number
  pan_x: number
  pan_y: number
  background: 'black' | 'blur'
  mirror: boolean
  rotate: 0 | 90 | 180 | 270
  crop: Crop | null
  loop: boolean
  brightness: number
  contrast: number
  timestamp: boolean
}
export interface CameraBody {
  name: string
  os_label: string | null
  backend: CameraBackend
  source: CameraSource
  settings: CameraSettings
}
export interface CameraCheck {
  browser_label: string | null
  os_label: string | null
  internal_name: string
  settings: { width?: number; height?: number; frameRate?: number; [k: string]: unknown }
  capabilities: Record<string, unknown> | null
  measured_fps: number | null
  video_size: { width: number; height: number } | null
  devices_before_permission: { kind: string; label: string; hasId: boolean }[] | null
  devices_after_permission: { kind: string; label: string; hasId: boolean }[] | null
  track_state_after_stop: string | null
  matches: { resolution: boolean; fps_within_20pct: boolean; label: boolean | null; released: boolean }
  errors: Record<string, unknown> | null
}
export interface Camera extends Omit<CameraBody, 'os_label'> {
  id: string
  os_label: string
  status: 'stopped' | 'ready' | 'running' | 'paused' | 'error'
  device_path: string | null
  pid: number | null
  last_check: CameraCheck | null
  validation_state: string
  compatibility: {
    os_device_name?: string
    browser_label?: string
    real_mediastream?: boolean
    android_bridge?: string | null
    visibility?: string
  }
  created_at: string
  updated_at: string
}

export interface AndroidSpec {
  device: string
  api_level: number
  variant: string
  abi: 'x86_64' | 'x86' | 'arm64-v8a'
  ram_mb: number
  cores: number
  screen: { width: number; height: number; density: number } | null
  sdcard_mb: number
}
export interface AndroidDevice {
  id: string
  name: string
  avd_name: string
  system_image: string
  config: Partial<AndroidSpec> & { software_cpu?: boolean }
  status: 'created' | 'starting' | 'running' | 'stopping' | 'stopped' | 'error'
  status_reason: string | null
  console_port: number | null
  adb_serial: string | null
  camera_id: string | null
  network_id: string | null
  created_at: string
  last_started_at: string | null
}
export interface AndroidSdk {
  sdk: string | null
  kvm: boolean
  accel_mode?: 'hardware' | 'software' | 'unavailable'
  accel_reason?: string | null
  tools?: Record<string, boolean>
  system_images?: { package: string; api: string; variant: string; abi: string; description: string; revision: string }[]
  emulator?: { installed: boolean; version?: string | null; accel_ok?: boolean; accel?: string; webcams?: { name: string; device: string }[] }
}

export interface ProfileSnapshot {
  id: string
  profile_id: string
  created_at: string
  size_bytes: number
  sha256: string
  file_count: number
  note: string
  encrypted: boolean
}

export interface PackagePreview {
  mode: string
  profile: string
  network: string | null
  camera: string | null
  template: string | null
  user_data: boolean
  user_data_encrypted: boolean
  secrets: boolean
  warnings: string[]
  profile_id?: string
}

export interface PackageSyncPreview {
  profile: string
  source_profile: string
  sync_fields: string[]
  sync_revision: string | null
  warnings: string[]
}

export interface CookieImportResult {
  format: 'json' | 'netscape'
  cookies: number
  domains: Record<string, number>
  skipped: { row: number; reason: string }[]
  skipped_count: number
  warnings: string[]
  dry_run: boolean
  imported?: number
  failed?: { name: string; domain: string; reason: string }[]
  failed_count?: number
}

export interface ProfilesImportResult {
  format: string
  valid_rows: number
  created: { row: number; id: string }[]
  errors: { row: number; code: string; message: string; details?: unknown }[]
  dry_run: boolean
}

/** One entry of a network's check history (GET /networks/{id}/checks, /networks/host-exit/checks). */
export interface NetworkCheckEntry {
  id: string
  network_id: string | null
  trigger: 'manual' | 'save' | 'start'
  status: NetworkTestResult['status']
  created_at: string
  report: NetworkTestResult
}
/** POST /networks/import-proxies: one item per non-empty line; passwords are never returned. */
export interface ProxyImportResult {
  dry_run: boolean
  valid: number
  errors: number
  items: {
    line: number
    ok: boolean
    error: string | null
    name?: string
    kind?: string
    host?: string
    port?: number
    username?: string | null
    password?: boolean
  }[]
  created: { line: number; id: string; name: string }[]
}
export interface NetworkImportResult {
  kind: string
  networks: { name: string; kind: string; inline_blocks: string[]; id?: string }[]
  warnings: string[]
  dry_run: boolean
}

export interface TunnelStatus {
  error?: string
  ns?: string
  kind?: string
  exists?: boolean
  tunnel_up?: boolean
  wireguard?: {
    interface: string
    up: boolean
    peers: {
      public_key: string
      endpoint: string
      allowed_ips: string[]
      handshake_age_s: number | null
      rx_bytes: number
      tx_bytes: number
    }[]
  }
  link?: { interface: string; operstate: string | null; mtu: number | null; rx_bytes: number | null; tx_bytes: number | null } | null
  log_tail?: string
}
export interface NetworkStatus {
  active_profiles: string[]
  tunnels: Record<string, TunnelStatus>
}

export type JobEventType =
  | 'job.queued'
  | 'job.started'
  | 'job.progress'
  | 'job.succeeded'
  | 'job.failed'
  | 'job.cancelled'
  | 'job.cancel'

// ---- Device Lab (backend/lds/devicelab/schemas.py, api/devicelab*.py; documents in capture/src/core/types.ts) ----

export type LabEntity = 'device' | 'snapshot' | 'profile' | 'session' | 'font' | 'lan_capture' | 'inbox'
export interface LabList<T> {
  items: T[]
  total: number
}

export interface LabDeviceBody {
  name: string
  device_type: DeviceType
  platform: PlatformName
  description: string
}
export interface LabDevice extends LabDeviceBody {
  id: string
  archived_at: string | null
  created_at: string
  updated_at: string
  snapshot_count: number
  last_captured_at: string | null
  last_validation_status: LabStatus | null
  profile_ids: string[]
}

export interface LabSnapshot {
  id: string
  device_id: string
  schema_version: number
  captured_at: string
  collector_version: string
  origin: 'capture' | 'lan' | 'import'
  sha256: string
  validation_status: LabStatus
  validation: LabValidationReport
  note: string
  created_at: string
  data: DeviceSnapshotDoc | null // omitted in lists
  os_family: string | null // the platform a profile of it has: its dimensions take only that platform's devices
}

export type LabAdapter = 'browser' | 'display' | 'webgl' | 'audio' | 'fonts' | 'performance'
export type LabAdapters = Record<LabAdapter, boolean>
/** Where a dimension's values come from: the device's (or sources[category]: a saved device of the
 * profile's platform), custom values, or this host's own (only where the host runs the profile's platform). */
export type LabDimensionSource = 'device' | 'custom' | 'host'
export type LabCpuClass = 'device' | 'host' | 'arm64' | 'arm64-apple' | 'x64-ml3' | 'x64-ml4'
export type LabSurfaceMode = 'noise' | 'config' | 'host'
export type LabSurface = 'canvas' | 'webgl' | 'audio'
export interface LabConfiguration {
  browser: { languages: string[] | null; locale: string | null; timezone: string | null; apply_identity: boolean; follow_exit: boolean }
  display: { source: LabDimensionSource; screen: Size | null; viewport: Size | null; device_scale_factor: number | null }
  webgl: {
    backend: 'auto' | 'gpu' | 'swiftshader' | 'disabled'
    webgl2: boolean | null
    extensions: 'snapshot' | 'host'
    limits: 'snapshot' | 'host'
    identity: GpuIdentityMode // device: the snapshot's GPU strings, reported only; masked: this host's bucket
  }
  audio: { source: LabDimensionSource; sample_rate: number | null; channels: number | null; input: 'file' | 'live' | 'none' }
  fonts: { source: 'device' | 'preset' | 'host'; families: string[] | null; rendering: 'portable' | 'system' }
  cpu: { cpu_class: LabCpuClass }
  surfaces: Record<LabSurface, LabSurfaceMode | null> // null: as the noise mode says
  sources: Partial<Record<Category, string>> // composite: a category taken from another snapshot
  noise: NoiseMode // every session of the profile, whatever the adapters
  noise_seed: string | null // drawn by the server and kept
  noise_readback: boolean // opt-in, with noise 'profile': getImageData gets the exports' noise too
  noise_realtime: boolean // opt-in, with noise on audio: a realtime AudioContext's inputs too (audio_realtime)
}
export interface LabCalibration {
  host: string
  target_snapshot_id: string
  rate: number
  error: number
  tolerance: number
  status: 'within_tolerance' | 'out_of_tolerance' | 'unsupported'
  iterations: Record<string, Json>[]
  measured_at: string
}
export interface LabPerformance {
  mode: 'off' | 'manual' | 'relative'
  cpu_rate: number | null
  target_snapshot_id: string | null
  categories: BenchCategory[]
  tolerance: number
  calibration: LabCalibration | null
}
export interface LabProfileBody {
  name: string
  description: string
  source_snapshot_id: string
  enabled_adapters: LabAdapters
  configuration_settings: LabConfiguration
  performance_settings: LabPerformance
}
export interface LabProfile extends LabProfileBody {
  id: string
  profile_version: number
  validation_status: LabStatus
  validation: LabValidationReport
  archived_at: string | null
  created_at: string
  updated_at: string
  composite: boolean
  device_id: string | null
}
export interface LabHost {
  host_os: string
  build: { id: string; version: string; major: number; features: string[] } | null
  pulseaudio: boolean
  font_families: number
  webgl_host: boolean
  key: string
}
/** GET device-lab/capabilities: what a capture page can read per platform and what this host can apply. */
export interface LabCapabilities {
  host: LabHost
  platforms: string[]
  collect: { group: string; platforms: Record<string, { status: 'supported' | 'partial' | 'unavailable'; reason: string }> }[]
  apply: { group: string; status: 'supported' | 'partial' | 'unsupported'; mechanism: string; accuracy: Accuracy | null; reason: string; alternative: string }[]
}
/** A choice this host suits the profile's platform with (resolve.recommendations); level warning: a mismatch. */
export interface LabRecommendation {
  setting: string // "fonts.source": configuration_settings' section and key
  value: string
  reason: string
  level: 'recommended' | 'warning'
}
export interface LabResolved {
  env: Record<string, Json> | null
  rows: ExpectedRow[]
  issues: Issue[]
  composite: boolean
  sources: Record<Category, string>
  host: LabHost
  platform: string | null // the profile's platform (its source snapshot's OS)
  host_choices: boolean // this host runs that platform: its own values may be chosen
  recommendations: LabRecommendation[]
}
export interface LabHistoryEntry {
  id: number
  ts: string
  actor: string
  action: string
  outcome: string
  details: Record<string, Json> | null
}

export interface LabCompareValue {
  snapshot_id: string
  median: number | null
  p95: number | null
  cv: number | null
  stability: Stability
  correct: boolean | null
  ratio: number | null
}
export interface LabCompare {
  snapshots: { id: string; device_id: string; device_name: string; captured_at: string; validation_status: LabStatus }[]
  benchmarks: { name: string; version: number; values: LabCompareValue[] }[]
  observations: { category: Category; name: string; values: { snapshot_id: string; value: Json; status: string }[] }[]
}

export type LabSessionStatus = 'starting' | 'running' | 'stopping' | 'stopped' | 'failed'
export interface LabSession {
  id: string
  profile_id: string | null
  profile_version: number
  // frozen at start: the lab profile, what the resolver planned, its validation and the host
  profile_doc: { profile?: LabProfileBody; resolved?: Omit<LabResolved, 'host'>; host?: LabHost } & Record<string, unknown>
  browser_profile_id: string | null
  base_profile_id: string | null
  keep_browser_profile: boolean
  status: LabSessionStatus
  status_reason: string | null
  runtime_version: Record<string, Json>
  start_time: string | null
  end_time: string | null
  application_results: Record<string, Json>
  benchmark_results: { calibration?: LabCalibration | null } & Record<string, unknown>
  validation_report: { rows?: ReportRow[]; summary?: Partial<Record<ReportResult, number>> } & Record<string, unknown>
  created_at: string
}
// POST sessions answers the new session plus its job; calibrate only the job.
export type LabJobStart = { job_id: string } & Partial<LabSession>

export interface LabImportItem {
  kind: 'device' | 'snapshot' | 'profile'
  id: string
  name: string
  action: 'new' | 'identical' | 'conflict' | 'invalid'
  validation_status: LabStatus | null
  warnings: string[]
  result: string // created | copied | replaced | skipped (planned on a dry run)
  new_id: string | null
}
export interface LabImportResult {
  mode: 'dry_run' | 'apply'
  kind: string
  items: LabImportItem[]
  counts: Record<string, number>
}

export interface LanCaptureStatus {
  active: boolean
  addresses: string[] // private (RFC 1918 / ULA) addresses of this host
  url?: string
  bind?: string
  port?: number
  expires_at?: string
  cert_sha256?: string
  submissions?: number
  max_submissions?: number
  stopped?: string
}
export interface LabInboxItem {
  id: string
  received_at: string
  remote: string | null
  device: DeviceHint | null
  captured_at: string | null
  size: number
}
export interface LabFont {
  name: string
  size: number
  faces: { family: string; style: string; postscript_name: string }[]
  families: string[]
  /** The OS the file is (macos, windows, android, linux); null: every identity's. */
  platform: string | null
  /** How LDS knows it: explicit, host, capture, aosp, path, metadata, postscript, batch. */
  platform_source: string | null
}

/** GET device-lab/fonts/open: the open font sets LDS downloads into the library (lds fonts fetch). */
export interface OpenFontSets {
  sets: Record<string, { description: string; files: number; bytes: number; installed: number }>
  aosp_tag: string
  not_available: string[]
}

export type LdsEvent = { ts?: string } & (
  | { type: 'profile.status'; id: string; status: ProfileState; previous: ProfileState; reason: string | null }
  | { type: 'profile.created' | 'profile.updated' | 'profile.deleted'; id: string }
  | { type: 'profile.queued'; id: string; reason: string }
  | { type: 'profile.error'; id: string; message: string }
  | { type: JobEventType; id: string; kind: string; progress?: number; message?: string; error?: Job['error'] }
  | { type: 'network.created' | 'network.updated' | 'network.deleted' | 'network.tested'; id: string | null } // tested, null: this machine's exit
  | ({ type: 'system.stats' } & StatsSample)
  | { type: 'audit'; action: string; target_type: string | null; target_id: string | null; outcome: string }
  | { type: 'camera.created' | 'camera.deleted' | 'camera.status'; id: string; status?: Camera['status'] | null }
  | { type: 'camera.error'; id: string; message: string }
  | { type: 'device.created' | 'device.deleted'; id: string }
  | { type: 'device.status'; id: string; status: AndroidDevice['status']; reason: string | null }
  | { type: 'device_lab.changed'; entity: LabEntity; id: string | null; action: string }
  // Synthetic: the event socket reconnected; events may have been missed, so reload.
  | { type: 'ws.resync' }
  | LinkChoiceEvent
)

export interface LinkChoiceEvent {
  type: 'links.choose'
  request_id: string
}
/** GET/PUT /open/settings: the profile links from the desktop open in; null asks in the UI. */
export interface LinkSettings {
  default_profile_id: string | null
}
/** Where a flow step acts (lds.automation.tools.Target): exactly one of css, text, role (+ name) or xy. */
export interface StepTarget {
  css?: string
  text?: string
  role?: string
  name?: string
  xy?: [number, number]
  fragile?: boolean
  exact?: boolean
}

/** One flow step as the recorder writes it (lds.automation.tools.Step). */
export interface FlowStep {
  type: 'goto' | 'click' | 'type' | 'press' | 'scroll' | 'wait' | 'extract' | 'screenshot' | 'handoff'
  target?: StepTarget
  value?: string
  key?: string
  optional?: boolean
  timeout_ms?: number
  input?: 'natural' | 'instant' // click, type, press, scroll: a person's timing (default) or all at once
}
