// The texts of failures. A page reads them in every catch block, and many come from the system's libraries (network, media,
// images, GPU, keys), not from the engine: another library, another sentence. Nothing here can succeed or ask the person.
import { guard } from './util.js'

/** What `f` fails with: [name, message], or 'ok'. The names of this server and its echo are left out of the text. */
async function failure(f) {
  try {
    await f()
    return 'ok'
  } catch (e) {
    return words(e)
  }
}
const echoUrl = () => {
  const url = globalThis.document?.querySelector?.('meta[name="lds-echo"]')?.content
  return url ? new URL(url, location.href) : null
}
const own = (s) => {
  let text = String(s ?? '')
  for (const at of [echoUrl(), location]) {
    if (at) text = text.replaceAll(at.origin, 'ORIGIN').replaceAll(at.host, 'HOST').replaceAll(at.hostname, 'HOST')
  }
  return text.slice(0, 400)
}
const words = (e) => (e instanceof Object ? [String(e.name ?? e.constructor?.name ?? ''), own(e.message)] : [typeof e, own(e)])
const event = (target, ...names) => new Promise((ok) => names.forEach((n) => target.addEventListener(n, ok, { once: true })))

const JUNK = new Uint8Array(64).fill(7)
/** Where a connection ends without an answer: the echo server's own path for it, or a port nobody listens on (a firewall
 *  may leave that one waiting). server.py's policy lets the page ask either. */
const CLOSED = () => {
  const echo = echoUrl()
  return echo ? new URL('/closed/', echo).href : `${location.protocol}//${location.hostname}:10099/`
}
const junk = (type) => new Blob([JUNK], { type })
/** <video> or <audio> that cannot play: its error, and what play() is refused with. */
const media = async (tag, src) => {
  const m = document.createElement(tag)
  m.src = src
  const played = m.play().then(() => 'ok', words)
  if (!m.error) await event(m, 'error')
  const out = [m.error?.code ?? null, own(m.error?.message), await played]
  m.removeAttribute('src')
  m.load()
  return out
}
const blobUrl = (type, f) => async () => {
  const url = URL.createObjectURL(junk(type))
  try {
    return await f(url)
  } finally {
    URL.revokeObjectURL(url)
  }
}
const codec = (name, config, chunk) => () =>
  new Promise((ok) => {
    try {
      const d = new globalThis[name]({ output: () => ok('output'), error: (e) => ok(words(e)) })
      d.configure(config)
      d.decode(chunk())
      d.flush().then(() => ok('flushed'), (e) => setTimeout(() => ok(words(e)), 50))
    } catch (e) {
      ok(words(e))
    }
  })

const NETWORK = {
  fetch_closed: () => failure(() => fetch(CLOSED())),
  fetch_unknown_host: () => failure(() => fetch(`${location.protocol}//no-such-host.invalid/`)),
  fetch_blocked_port: () => failure(() => fetch(`${location.protocol}//${location.hostname}:9/`)),
  fetch_scheme: () => failure(() => fetch('foo:bar')),
  fetch_data_url: () => failure(() => fetch('data:bad')),
  fetch_gone_blob: () => failure(() => fetch(`blob:${location.origin}/00000000-0000-4000-8000-000000000000`)),
  fetch_integrity: () => failure(async () => (await fetch('data:text/plain,a', { integrity: 'sha256-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=' })).text()),
  fetch_aborted: () => failure(() => fetch(location.href, { signal: AbortSignal.abort() })),
  fetch_timeout: () => failure(() => fetch(CLOSED(), { signal: AbortSignal.timeout(0) })),
  body_not_json: () => failure(() => new Response('<').json()),
  import_missing: () => failure(() => import(/* @vite-ignore */ `${location.origin}/no-such-module.js`)),
  import_closed: () => failure(() => import(/* @vite-ignore */ `${CLOSED()}m.js`)),
  service_worker: () => failure(() => navigator.serviceWorker.register('/no-such-worker.js')),
  cache_add: async () => {
    const c = await caches.open('lds-messages')
    try {
      return await failure(() => c.add('/no-such-file.txt'))
    } finally {
      await caches.delete('lds-messages')
    }
  },
  websocket: async () => {
    const s = new WebSocket(CLOSED().replace('http', 'ws'))
    const e = await event(s, 'close')
    return [e.code, e.reason, e.wasClean]
  },
}
/** A session nobody answers: the refusal and after how many seconds it comes. */
async function webTransport() {
  const t = new WebTransport(CLOSED()) // the echo reads QUIC and never answers it
  t.closed.catch(() => {})
  const from = performance.now()
  const why = await t.ready.then(() => 'ok', (e) => [...words(e), e.source ?? null])
  return [why, Math.round((performance.now() - from) / 1000)]
}
const MEDIA = {
  video_junk: blobUrl('video/mp4', (url) => media('video', url)),
  audio_junk: blobUrl('audio/mpeg', (url) => media('audio', url)),
  video_type: blobUrl('text/plain', (url) => media('video', url)),
  video_missing: () => media('video', '/no-such-file.mp4'),
  video_closed: () => media('video', `${CLOSED()}v.mp4`),
  decode_audio: () => failure(() => new OfflineAudioContext(1, 1, 44100).decodeAudioData(JUNK.slice().buffer)),
  audio_rate: () => failure(() => new OfflineAudioContext(1, 1, 1)),
  source_buffer: async () => {
    const Source = globalThis.MediaSource ?? globalThis.ManagedMediaSource
    const v = document.createElement('video')
    v.disableRemotePlayback = true
    const s = new Source()
    const url = URL.createObjectURL(s)
    v.src = url
    try {
      await event(s, 'sourceopen')
      const b = s.addSourceBuffer('video/mp4; codecs="avc1.42E01E"')
      b.appendBuffer(new Uint8Array([0, 0, 0, 2, 0x6d, 0x6f, 0x6f, 0x76, 0, 0, 0, 0])) // a box shorter than its own header
      const e = await event(v, 'error').then(() => v.error)
      return [e?.code ?? null, own(e?.message)]
    } finally {
      URL.revokeObjectURL(url)
      v.removeAttribute('src')
      v.load()
    }
  },
  video_decoder: codec(
    'VideoDecoder',
    { codec: 'vp8' },
    () => new EncodedVideoChunk({ type: 'key', timestamp: 0, data: JUNK }),
  ),
  audio_decoder: codec(
    'AudioDecoder',
    { codec: 'opus', sampleRate: 48000, numberOfChannels: 1 },
    () => new EncodedAudioChunk({ type: 'key', timestamp: 0, data: JUNK }),
  ),
  image_bitmap: () => failure(() => createImageBitmap(junk('image/png'))),
  image_decode: blobUrl('image/png', (url) => failure(() => Object.assign(new Image(), { src: url }).decode())),
  image_decoder: () => failure(() => new ImageDecoder({ type: 'image/png', data: JUNK }).decode()),
  font: () => failure(() => new FontFace('x', JUNK).load()),
  font_url: () => failure(() => new FontFace('x', 'url(/no-such-font.woff2)').load()),
}
const SYSTEM = {
  rtc_description: async () => {
    const p = new RTCPeerConnection()
    try {
      return [
        await failure(() => p.setRemoteDescription({ type: 'offer', sdp: 'x' })),
        await failure(() => p.setRemoteDescription({ type: 'offer', sdp: 'v=0\r\no=- 0 0 IN IP4 0.0.0.0\r\ns=-\r\nt=0 0\r\nm=audio 9 RTP/AVP 0\r\n' })),
        await failure(() => p.setLocalDescription({ type: 'answer', sdp: '' })),
        await failure(() => p.addIceCandidate({ candidate: 'candidate:x', sdpMid: '0' })),
      ]
    } finally {
      p.close()
    }
  },
  crypto: async () => {
    const aes = await crypto.subtle.importKey('raw', new Uint8Array(16), 'AES-GCM', false, ['decrypt'])
    return [
      await failure(() => crypto.subtle.decrypt({ name: 'AES-GCM', iv: new Uint8Array(12) }, aes, JUNK)),
      await failure(() => crypto.subtle.importKey('raw', new Uint8Array(3), 'AES-GCM', false, ['decrypt'])),
      await failure(() => crypto.subtle.importKey('spki', JUNK, { name: 'ECDSA', namedCurve: 'P-256' }, false, ['verify'])),
      await failure(() => crypto.subtle.digest('MD5', JUNK)),
    ]
  },
  files: async () => failure(async () => (await navigator.storage.getDirectory()).getFileHandle('no-such-file')),
  database: async () => {
    const open = (version) =>
      new Promise((ok, no) => {
        const r = indexedDB.open('lds-messages', version)
        r.onsuccess = () => (r.result.close(), ok('ok'))
        r.onerror = () => no(r.error)
      })
    await open(2)
    try {
      return await failure(() => open(1))
    } finally {
      indexedDB.deleteDatabase('lds-messages')
    }
  },
  share: () => failure(() => navigator.share({})),
  key_access: () => failure(() => navigator.requestMediaKeySystemAccess('x.y', [{ videoCapabilities: [{ contentType: 'video/mp4' }] }])),
  legacy_keys: () =>
    ['com.apple.fps', 'com.apple.fps.1_0', 'com.apple.fps.2_0', 'com.apple.fps.3_0', 'org.w3c.clearkey', 'com.widevine.alpha'].map((k) =>
      [undefined, 'video/mp4', 'video/mp4; codecs="avc1.42E01E"', 'application/vnd.apple.mpegurl', 'application/x-mpegurl', 'keyrelease'].map((t) => WebKitMediaKeys.isTypeSupported(k, t)),
    ),
  credential_protocols: () =>
    ['org-iso-mdoc', 'org.iso.mdoc', 'openid4vp', 'openid4vp-v1-unsigned', 'openid4vp-v1-signed', 'openid4vp-v1-multisigned'].filter((p) => DigitalCredential.userAgentAllowsProtocol(p)),
}
const GRAPHICS = {
  shader_log: () => {
    const g = document.createElement('canvas').getContext('webgl2')
    const log = (type, src) => {
      const s = g.createShader(type)
      g.shaderSource(s, src)
      g.compileShader(s)
      return [s, own(g.getShaderInfoLog(s))]
    }
    const [v, ok] = log(g.VERTEX_SHADER, '#version 300 es\nout vec3 c;void main(){gl_Position=vec4(0);c=vec3(1);}')
    const [f] = log(g.FRAGMENT_SHADER, '#version 300 es\nprecision highp float;in vec4 c;out vec4 o;void main(){o=c;}')
    const p = g.createProgram()
    for (const s of [v, f]) g.attachShader(p, s)
    g.linkProgram(p)
    const out = [ok, log(g.FRAGMENT_SHADER, 'void main(){x=1;}')[1], log(g.FRAGMENT_SHADER, '#version 300 es\nfloat a;')[1], own(g.getProgramInfoLog(p))]
    g.getExtension('WEBGL_lose_context')?.loseContext()
    return out
  },
  /** WGSL that does not compile: what getCompilationInfo() says and where. */
  wgsl: async () => {
    const d = await (await navigator.gpu.requestAdapter()).requestDevice()
    try {
      d.onuncapturederror = (e) => e.preventDefault()
      return await Promise.all(
        [
          'fn f() { x = 1; }',
          'fn f() -> f32 { return 1u; }',
          'fn f() { let a = 1; a = 2; }',
          'fn f( {',
          '@compute fn f() {}',
          '@vertex fn f() -> f32 { return 1.0; }',
          'var<storage> a: array<bool>;',
          'fn f() { let a = array<i32, 2>(1, 2)[5]; }',
          'enable nothing;',
          'fn f() { f(); }',
        ].map(async (code) => (await d.createShaderModule({ code }).getCompilationInfo()).messages.map((m) => [m.type, own(m.message), m.lineNum, m.linePos, m.offset, m.length])),
      )
    } finally {
      d.destroy()
    }
  },
  /** Calls a WebGPU device refuses: [error class, text]. */
  webgpu: async () => {
    const d = await (await navigator.gpu.requestAdapter()).requestDevice()
    const out = {}
    const U = GPUBufferUsage
    const module = d.createShaderModule({ code: '@group(0) @binding(0) var<storage, read_write> a: array<f32>; @compute @workgroup_size(1) fn m() { a[0] = 1; }' })
    const calls = {
      buffer_size: () => d.createBuffer({ size: d.limits.maxBufferSize + 4, usage: U.STORAGE }),
      buffer_usage: () => d.createBuffer({ size: 4, usage: 0 }),
      buffer_map: () => d.createBuffer({ size: 4, usage: U.MAP_READ | U.STORAGE }),
      buffer_write: () => d.queue.writeBuffer(d.createBuffer({ size: 4, usage: U.STORAGE }), 0, new Uint8Array(4)),
      texture_size: () => d.createTexture({ size: [0, 1], format: 'rgba8unorm', usage: 4 }),
      texture_format: () => d.createTexture({ size: [3, 3], format: 'bc1-rgba-unorm', usage: 4 }),
      sampler: () => d.createSampler({ maxAnisotropy: 0 }),
      bind_group: () => d.createBindGroup({ layout: d.createBindGroupLayout({ entries: [{ binding: 0, visibility: 4, buffer: {} }] }), entries: [] }),
      pipeline: () => d.createComputePipeline({ layout: 'auto', compute: { module, entryPoint: 'none' } }),
      encoder: () => {
        const e = d.createCommandEncoder()
        e.beginComputePass()
        e.finish()
      },
      dispatch: () => {
        const e = d.createCommandEncoder()
        const p = e.beginComputePass()
        p.dispatchWorkgroups(1)
        p.end()
        e.finish()
      },
      unbound: () => {
        const e = d.createCommandEncoder()
        const p = e.beginComputePass()
        p.setPipeline(d.createComputePipeline({ layout: 'auto', compute: { module } }))
        p.dispatchWorkgroups(1)
        p.end()
        e.finish()
      },
    }
    try {
      for (const [name, call] of Object.entries(calls)) {
        d.pushErrorScope('validation')
        const thrown = await failure(call)
        const e = await d.popErrorScope()
        out[name] = e ? [e.constructor.name, own(e.message)] : thrown
      }
      out.map = await failure(() => d.createBuffer({ size: 4, usage: U.MAP_READ }).mapAsync(GPUMapMode.WRITE).finally(() => {}))
      out.pipeline_async = await failure(() => d.createComputePipelineAsync({ layout: 'auto', compute: { module, entryPoint: 'none' } }))
      out.limit = await failure(async () => (await navigator.gpu.requestAdapter()).requestDevice({ requiredLimits: { maxBindGroups: 1000 } }))
      out.feature = await failure(async () => (await navigator.gpu.requestAdapter()).requestDevice({ requiredFeatures: ['x'] }))
      const lost = d.lost
      d.destroy()
      const info = await lost
      out.lost = [info.reason, own(info.message)]
      return out
    } finally {
      d.destroy()
    }
  },
}

export async function errorMessages() {
  const out = {}
  const ask = async (group) => Object.fromEntries(await Promise.all(Object.entries(group).map(async ([name, f]) => [name, await guard(f, 4000)])))
  const transport = guard(webTransport, 40000) // beside the others: it may wait half a minute
  // what waits for the network only: all at once; what starts a decoder or the GPU: a group at a time
  out.network = await ask(NETWORK)
  out.media = await ask(MEDIA)
  out.system = await ask(SYSTEM)
  out.graphics = await ask(GRAPHICS)
  out.network.webtransport = await transport
  return out
}
