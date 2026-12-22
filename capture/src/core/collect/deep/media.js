// Encoders, decoders and WebRTC: the system's codecs by what they do.
import { hex, limit } from './util.js'

/** The video encoder's own bitstream: a fixed 12-frame drawing encoded per codec with prefer-hardware and prefer-software;
 *  codec configuration, NAL/OBU sizes, SHA-256, time per frame, and the pixel format the decoder gives back. */
export async function videoEncoder() {
  if (typeof VideoEncoder !== 'function') return null
  const W = 640,
    H = 368,
    N = 12
  const sha = async (b) => (globalThis.crypto && crypto.subtle ? hex(await crypto.subtle.digest('SHA-256', b)).slice(0, 32) : null)
  const c = document.createElement('canvas')
  c.width = W
  c.height = H
  const g = c.getContext('2d', { willReadFrequently: true })
  const out = {}
  const t00 = performance.now()
  for (const codec of ['avc1.42001f', 'avc1.640028', 'hvc1.1.6.L93.B0', 'vp8', 'vp09.00.31.08', 'av01.0.05M.08']) {
    for (const hw of ['prefer-hardware', 'prefer-software']) {
      const key = `${codec} ${hw}`
      if (performance.now() - t00 > 12000) {
        out[key] = 'skipped'
        continue
      }
      let enc, dec
      try {
        const cfg = {
          codec,
          width: W,
          height: H,
          bitrate: 1_000_000,
          framerate: 30,
          hardwareAcceleration: hw,
          latencyMode: 'realtime',
          ...(codec.startsWith('avc1') ? { avc: { format: 'avc' } } : {}),
        }
        if (!(await limit(VideoEncoder.isConfigSupported(cfg), 2000)).supported) {
          out[key] = null
          continue
        }
        const chunks = [],
          times = [],
          started = []
        let meta = null,
          failed = null
        enc = new VideoEncoder({
          output: (ch, m) => {
            const b = new Uint8Array(ch.byteLength)
            ch.copyTo(b)
            times.push(Math.round((performance.now() - started[chunks.length]) * 10) / 10)
            chunks.push({ type: ch.type, b, ts: ch.timestamp })
            if (m && m.decoderConfig && !meta) meta = m.decoderConfig
          },
          error: (e) => (failed = String(e)),
        })
        enc.configure(cfg)
        for (let i = 0; i < N; i++) {
          g.fillStyle = '#204060'
          g.fillRect(0, 0, W, H)
          for (let k = 0; k < 40; k++) {
            g.fillStyle = `rgb(${(k * 37 + i * 5) & 255},${(k * 91) & 255},${(k * 53 + i * 9) & 255})`
            g.fillRect((k * 97 + i * 6) % W, (k * 61 + i * 3) % H, 48, 32)
          }
          const f = new VideoFrame(c, { timestamp: i * 33333, duration: 33333 })
          started.push(performance.now())
          enc.encode(f, { keyFrame: i === 0 })
          f.close()
        }
        await limit(enc.flush(), 4000)
        const all = new Uint8Array(chunks.reduce((s, x) => s + x.b.length, 0))
        chunks.reduce((o, x) => (all.set(x.b, o), o + x.b.length), 0)
        const first = chunks[0] ? chunks[0].b : new Uint8Array()
        const nals = [] // H.264/HEVC: [NAL type, size] of the first access unit (SPS, PPS, SEI, slices)
        if (/^(avc|hvc)/.test(codec))
          for (let p = 0; p + 5 < first.length;) {
            const n = ((first[p] << 24) | (first[p + 1] << 16) | (first[p + 2] << 8) | first[p + 3]) >>> 0
            nals.push([codec[0] === 'a' ? first[p + 4] & 31 : (first[p + 4] >> 1) & 63, n])
            p += 4 + n
          }
        const r = {
          failed,
          frames: chunks.length,
          sizes: chunks.map((x) => x.b.length),
          ms: times,
          description: meta && meta.description ? hex(meta.description.buffer || meta.description) : null,
          color: meta && meta.colorSpace ? JSON.parse(JSON.stringify(meta.colorSpace)) : null,
          nals,
          head: hex(first.slice(0, 64)),
          sha: await sha(all),
        }
        if (typeof VideoDecoder === 'function' && meta && chunks.length) {
          const frames = []
          const t0 = performance.now()
          dec = new VideoDecoder({
            output: (f) => {
              frames.push([
                f.format,
                f.codedWidth,
                f.codedHeight,
                f.colorSpace && f.colorSpace.matrix,
                f.colorSpace && f.colorSpace.fullRange,
                Math.round((performance.now() - t0) * 10) / 10,
              ])
              f.close()
            },
            error: (e) => (r.decode_error = String(e)),
          })
          dec.configure({ ...meta, hardwareAcceleration: hw })
          for (const x of chunks) dec.decode(new EncodedVideoChunk({ type: x.type, timestamp: x.ts, data: x.b }))
          await limit(dec.flush(), 3000).catch((e) => (r.decode_error = String(e)))
          r.decoded = { first: frames[0] || null, ms: frames.map((x) => x[5]) }
        }
        out[key] = r
      } catch (e) {
        out[key] = { error: String(e).slice(0, 160) }
      } finally {
        try {
          if (enc && enc.state !== 'closed') enc.close()
        } catch {
          /* closed */
        }
        try {
          if (dec && dec.state !== 'closed') dec.close()
        } catch {
          /* closed */
        }
      }
    }
  }
  return out
}

/** MediaCapabilities and WebCodecs over a grid of codec profile, size, rate, bit depth and HDR: "sSe" letters per cell
 *  (supported, smooth, power efficient; "-" no, "x" refused, "!" not asked), and prefer-hardware support for decode and encode.
 *  Each question is written down before it is asked (`parts`, app/resume.ts): iOS ends a page that asks one too heavy for it,
 *  and the page opened again asks the others. */
export async function mediaGrid(parts) {
  const mc = navigator.mediaCapabilities
  if (!mc) return null
  const D = {
    // [contentType, WebCodecs codec, HDR]
    h264: ['video/mp4; codecs="avc1.640034"', 'avc1.640034'],
    h264_10: ['video/mp4; codecs="avc1.6E0033"', 'avc1.6E0033'],
    hevc: ['video/mp4; codecs="hvc1.1.6.L186.B0"', 'hvc1.1.6.L186.B0'],
    hevc_10: ['video/mp4; codecs="hvc1.2.4.L186.B0"', 'hvc1.2.4.L186.B0', 'pq'],
    hevc_422: ['video/mp4; codecs="hvc1.4.10.L186.B0"', 'hvc1.4.10.L186.B0'],
    dovi: ['video/mp4; codecs="dvh1.05.09"', 'dvh1.05.09'],
    vp8: ['video/webm; codecs="vp8"', 'vp8'],
    vp9: ['video/webm; codecs="vp09.00.61.08"', 'vp09.00.61.08'],
    vp9_2: ['video/webm; codecs="vp09.02.61.10"', 'vp09.02.61.10', 'pq'],
    av1: ['video/mp4; codecs="av01.0.16M.08"', 'av01.0.16M.08'],
    av1_10: ['video/mp4; codecs="av01.0.16M.10"', 'av01.0.16M.10', 'pq'],
    av1_high: ['video/mp4; codecs="av01.1.16M.08"', 'av01.1.16M.08'],
    vvc: ['video/mp4; codecs="vvc1.1.L99.CQA.O1+3"', 'vvc1.1.L99.CQA.O1+3'],
  }
  const S = [
    [1280, 720, 30],
    [1920, 1080, 60],
    [2560, 1440, 60],
    [3840, 2160, 30],
    [3840, 2160, 60],
    [3840, 2160, 120],
    [7680, 4320, 30],
    [7680, 4320, 60],
  ]
  const out = { sizes: S.map((s) => s.join('x')), decode: {}, encode_webrtc: {}, encode_record: {}, hw_decode: {}, hw_encode: {}, not_reached: [] }
  const t0 = performance.now()
  const late = () => performance.now() - t0 > 16000
  const cell = async (p) => {
    try {
      const r = await Promise.race([p(), new Promise((_, j) => setTimeout(j, 1000))])
      return !r.supported ? '-' : 's' + (r.smooth ? 'S' : '') + (r.powerEfficient ? 'e' : '')
    } catch {
      return 'x'
    }
  }
  const all = (f) => Promise.all(S.map(f))
  const died = (parts?.died ?? []).map((k) => k.split('/'))
  /** What an earlier page got, else the answer. Not asked where that is unwise, nor by a page that ended three times. */
  const asked = async (key, none, unwise, ask) => {
    if (parts && key in parts.had) return parts.had[key]
    if (unwise || died.length > 2) return none
    await parts?.start(key)
    const v = await ask()
    await parts?.done(key, v)
    return v
  }
  /** One row of the table: eight answers at once. Not asked where this row ended the page, or two of its kind did. */
  const row = (kind, name, ask, gap = ' ') => {
    const of = died.filter(([k]) => k === kind)
    const unwise = of.length > 1 || of.some(([, n]) => n === name)
    return asked(`${kind}/${name}`, S.map(() => '!').join(gap), unwise, async () => (await all(ask)).join(gap))
  }
  /** Encoders one after the other: some live in the page's own process, and eight of up to 8K at once are more memory than a
   *  phone gives a page. A size that ended the page, and every larger one, is not asked again for any codec. */
  const encoders = async (name, ask) => {
    const from = Math.min(S.length, ...died.filter(([k]) => k === 'hw_encode').map(([, , i]) => Number(i)))
    let cells = ''
    for (let i = 0; i < S.length; i++) {
      if (late() && !out.not_reached.includes(name)) out.not_reached.push(name)
      cells += await asked(`hw_encode/${name}/${i}`, '!', i >= from || late(), () => ask(S[i]))
    }
    return cells
  }
  for (const [name, [contentType, codec, hdr]] of Object.entries(D)) {
    if (late()) {
      out.not_reached.push(name)
      continue
    }
    const video = (s) => ({ contentType, width: s[0], height: s[1], framerate: s[2], bitrate: Math.round(s[0] * s[1] * s[2] * 0.08) })
    out.decode[name] = await row('decode', name, (s) =>
      cell(() =>
        mc.decodingInfo({
          type: 'media-source',
          video: { ...video(s), ...(hdr ? { hdrMetadataType: 'smpteSt2086', colorGamut: 'rec2020', transferFunction: hdr } : {}) },
        }),
      ),
    )
    if (typeof mc.encodingInfo === 'function') {
      out.encode_record[name] = await row('encode_record', name, (s) => cell(() => mc.encodingInfo({ type: 'record', video: video(s) })))
      const rtc = {
        h264: 'video/H264;level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=640c34',
        hevc: 'video/H265',
        vp8: 'video/VP8',
        vp9: 'video/VP9',
        av1: 'video/AV1',
      }[name]
      if (rtc)
        out.encode_webrtc[name] = await row('encode_webrtc', name, (s) =>
          cell(() => mc.encodingInfo({ type: 'webrtc', video: { ...video(s), contentType: rtc } })),
        )
    }
    const wc = async (K, extra) => {
      try {
        return (
          await Promise.race([
            K.isConfigSupported({ codec, hardwareAcceleration: 'prefer-hardware', ...extra }),
            new Promise((_, j) => setTimeout(j, 1000)),
          ])
        ).supported
          ? '1'
          : '0'
      } catch {
        return 'x'
      }
    }
    if (typeof VideoDecoder === 'function')
      out.hw_decode[name] = await row('hw_decode', name, (s) => wc(VideoDecoder, { codedWidth: s[0], codedHeight: s[1] }), '')
    if (typeof VideoEncoder === 'function')
      out.hw_encode[name] = await encoders(name, (s) => wc(VideoEncoder, { width: s[0], height: s[1], framerate: s[2], bitrate: 8_000_000 }))
  }
  if (died.length) out.ended_page = died.map((k) => k.join('/'))
  return out
}

/** AAC and Opus encoders: which configurations exist and the bitstream of a fixed 0.25 s signal (AAC is the OS's own encoder:
 *  AudioToolbox, Media Foundation, Android's codec; none on Linux). */
export async function audioEncoder() {
  if (typeof AudioEncoder !== 'function' || typeof AudioData !== 'function') return null
  const out = {}
  try {
    const N = 12000,
      pcm = new Float32Array(N)
    for (let i = 0; i < N; i++) pcm[i] = 0.4 * Math.sin(i * 0.0523) + 0.2 * Math.sin(i * 0.31 + i * i * 1e-6)
    for (const codec of ['mp4a.40.2', 'mp4a.40.5', 'opus', 'flac', 'mp3', 'pcm-s16']) {
      const cfg = { codec, sampleRate: 48000, numberOfChannels: 1, bitrate: 96000 }
      const r = {
        supported: await limit(AudioEncoder.isConfigSupported(cfg), 2000).then(
          (s) => s.supported,
          (e) => String(e.name),
        ),
      }
      out[codec] = r
      if (r.supported !== true || !/^(mp4a|opus)/.test(codec)) continue
      let enc
      try {
        const chunks = []
        let desc = null,
          err = null
        enc = new AudioEncoder({
          output: (c, m) => {
            const b = new Uint8Array(c.byteLength)
            c.copyTo(b)
            chunks.push(b)
            if (m && m.decoderConfig && m.decoderConfig.description && !desc) {
              const d = m.decoderConfig.description
              desc = hex(ArrayBuffer.isView(d) ? d.buffer.slice(d.byteOffset, d.byteOffset + d.byteLength) : d)
            }
          },
          error: (e) => {
            err = String(e).slice(0, 120)
          },
        })
        enc.configure(cfg)
        const data = new AudioData({ format: 'f32-planar', sampleRate: 48000, numberOfFrames: N, numberOfChannels: 1, timestamp: 0, data: pcm })
        enc.encode(data)
        data.close()
        await limit(enc.flush(), 3000)
        Object.assign(r, { description: desc, error: err, sizes: chunks.map((c) => c.length), third: chunks[2] ? hex(chunks[2].slice(0, 64)) : null })
      } catch (e) {
        r.error = String(e).slice(0, 120)
      } finally {
        try {
          if (enc && enc.state !== 'closed') enc.close()
        } catch {
          /* closed */
        }
      }
    }
    return out
  } catch (e) {
    return { ...out, error: String(e).slice(0, 200) }
  }
}

/** EME beyond H.264 and four key systems: hardware-only and HEVC/AV1 configurations, PlayReady's hardware key system, HDCP.
 *  Skipped on Android, where Widevine may show a permission prompt: also with "Desktop site" on, which says Linux. */
export async function emePolicy() {
  const android =
    /Android/.test(navigator.userAgent + navigator.userAgentData?.platform) ||
    (/Linux/.test(navigator.platform) && navigator.maxTouchPoints > 0 && !/CrOS/.test(navigator.userAgent))
  if (!navigator.requestMediaKeySystemAccess || android) return null
  const orTimeout = (p, ms) => Promise.race([p, new Promise((r) => setTimeout(() => r('timeout'), ms))])
  const V = {
    avc: 'video/mp4; codecs="avc1.640028"',
    hevc: 'video/mp4; codecs="hvc1.2.4.L153.B0"',
    av1: 'video/mp4; codecs="av01.0.08M.08"',
    dovi: 'video/mp4; codecs="dvh1.05.06"',
  }
  const K = {
    'com.widevine.alpha': ['HW_SECURE_ALL', 'HW_SECURE_DECODE', 'SW_SECURE_DECODE', 'SW_SECURE_CRYPTO'],
    'com.microsoft.playready.recommendation': ['3000', '2000', '150'],
    'com.microsoft.playready.recommendation.3000': [''],
    'com.apple.fps': [''],
    'com.huawei.wiseplay': [''],
  }
  const out = {}
  try {
    for (const [ks, levels] of Object.entries(K))
      for (const l of levels)
        for (const [vn, ct] of Object.entries(V)) {
          const r = await orTimeout(
            navigator
              .requestMediaKeySystemAccess(ks, [{ initDataTypes: ['cenc', 'sinf', 'skd'], videoCapabilities: [{ contentType: ct, robustness: l }] }])
              .then(
                (a) => a,
                () => null,
              ),
            1500,
          )
          if (r && r !== 'timeout') {
            ;(out[`${ks}|${l}`] = out[`${ks}|${l}`] || []).push(vn)
            if (vn === 'avc' && !out[`${ks} hdcp`]) {
              const mk = await orTimeout(
                r.createMediaKeys().catch(() => null),
                2000,
              )
              if (mk && mk !== 'timeout' && mk.getStatusForPolicy) {
                const h = {}
                for (const v of ['1.0', '1.4', '2.2', '2.3'])
                  h[v] = await orTimeout(
                    mk.getStatusForPolicy({ minHdcpVersion: v }).catch((e) => String(e.name)),
                    1500,
                  )
                out[`${ks} hdcp`] = h
              }
            }
          }
        }
    return out
  } catch (e) {
    return { ...out, error: String(e).slice(0, 200) }
  }
}

/** Local UDP/TCP ports the kernel gives to WebRTC host candidates: the OS's ephemeral range (Linux and Android 32768-60999,
 *  Windows, macOS and iOS 49152-65535). Host candidates only, no STUN server; addresses are not kept. */
export async function rtcPorts() {
  const PC = window.RTCPeerConnection
  if (!PC) return null
  const pcs = []
  try {
    const one = async () => {
      const pc = new PC({ iceServers: [] }),
        got = []
      pcs.push(pc)
      pc.onicecandidate = (e) => {
        const t = e.candidate && e.candidate.candidate ? e.candidate.candidate.split(' ') : null
        if (t && t[7] === 'host')
          got.push([
            t[2].toLowerCase(),
            +t[5],
            +t[3],
            (e.candidate.candidate.match(/tcptype (\w+)/) || [])[1] || '',
            +((e.candidate.candidate.match(/network-cost (\d+)/) || [])[1] || 0),
          ])
      }
      pc.createDataChannel('p')
      await pc.setLocalDescription(await pc.createOffer())
      await new Promise((r) => {
        const t = setTimeout(r, 1500)
        pc.onicegatheringstatechange = () => {
          if (pc.iceGatheringState === 'complete') {
            clearTimeout(t)
            r()
          }
        }
      })
      return got
    }
    const rows = []
    for (let i = 0; i < 6; i++) rows.push(...(await one())) // sequential: the order shows a random or a counting allocator
    const udp = rows.filter((r) => r[0] === 'udp').map((r) => r[1])
    return {
      columns: ['protocol', 'port', 'priority', 'tcptype', 'network_cost'],
      rows,
      udp_min: Math.min(...udp),
      udp_max: Math.max(...udp),
      below_49152: udp.filter((p) => p < 49152).length,
    }
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  } finally {
    for (const p of pcs)
      try {
        p.close()
      } catch {
        /* closed */
      }
  }
}

/** The WebRTC offer in the browser's own order (codecs, payload types, header extensions), ids, ports and addresses taken out, and per
 *  candidate its type, transport, priority parts and network cost. */
export async function rtcOffer() {
  if (typeof RTCPeerConnection !== 'function') return null
  let pc
  try {
    pc = new RTCPeerConnection({ iceServers: [] })
    const cands = []
    pc.onicecandidate = (e) => {
      const t = e.candidate && e.candidate.candidate ? e.candidate.candidate.split(' ') : null
      if (t) {
        const p = Number(t[3]),
          at = (k) => (t.includes(k) ? t[t.indexOf(k) + 1] : null)
        cands.push({
          mid: e.candidate.sdpMid,
          transport: t[2].toLowerCase(),
          type: t[7],
          type_pref: p >>> 24,
          local_pref: (p >>> 8) & 65535,
          address: t[4].endsWith('.local') ? 'mdns' : t[4].includes(':') ? 'ipv6' : 'ipv4',
          tcptype: at('tcptype'),
          network_id: at('network-id'),
          network_cost: at('network-cost'),
        })
      }
    }
    pc.addTransceiver('audio')
    pc.addTransceiver('video')
    pc.createDataChannel('d')
    const o = await pc.createOffer()
    await pc.setLocalDescription(o)
    await Promise.race([
      new Promise((r) => {
        pc.onicegatheringstatechange = () => pc.iceGatheringState === 'complete' && r()
      }),
      new Promise((r) => setTimeout(r, 3000)),
    ])
    const sdp = o.sdp
      .split('\r\n')
      .filter((l) => l && !/^a=(ice-ufrag|ice-pwd|candidate|ssrc|msid)/.test(l))
      .map((l) => l.replace(/^o=.*/, (x) => 'o=' + x.slice(2).split(' ')[0]).replace(/^(a=fingerprint:\S+) .*/, '$1'))
    return { sdp, candidates: cands }
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  } finally {
    if (pc) pc.close()
  }
}

const stopAll = (s) => s && s.getTracks().forEach((t) => t.stop())

/** With the camera already allowed and running: the WebRTC encoder's and decoder's implementation names per codec, over a loopback
 *  call of a canvas stream (Chrome names Android's codec component, VideoToolbox, Media Foundation). `camera`: the capture was
 *  allowed it; whether the page still is, is asked here, so that this never prompts. One deadline holds for all of it, within the
 *  observation's own, so that the camera and the calls always end here. */
export async function rtcCodecs(camera, ms = 30000) {
  if (typeof RTCPeerConnection !== 'function' || !HTMLCanvasElement.prototype.captureStream || !camera) return null
  const end = performance.now() + ms
  const step = (p) => limit(p, Math.max(1, Math.min(4000, end - performance.now())))
  const still = await limit(
    Promise.resolve().then(() => navigator.permissions.query({ name: 'camera' })),
    2000,
  ).catch(() => null)
  if (still?.state !== 'granted') return null
  const out = {}
  const asked = navigator.mediaDevices.getUserMedia({ video: true })
  let cam, timer
  try {
    cam = await step(asked)
    const c = document.createElement('canvas')
    c.width = 1280
    c.height = 720
    const g = c.getContext('2d')
    let n = 0
    timer = setInterval(() => {
      g.fillStyle = `hsl(${n++ * 7}, 80%, 50%)`
      g.fillRect((n * 13) % 900, (n * 7) % 500, 300, 200)
    }, 33)
    const caps = RTCRtpSender.getCapabilities('video').codecs
    for (const mime of ['video/H264', 'video/VP8', 'video/VP9', 'video/AV1', 'video/H265']) {
      const want = caps.filter((x) => x.mimeType === mime)
      if (!want.length) out[mime] = null
      else if (performance.now() > end - 1000) out[mime] = { error: 'not reached' }
      else out[mime] = await loopback(c, want, step).catch((e) => ({ error: String(e).slice(0, 120) }))
    }
    return out
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  } finally {
    clearInterval(timer)
    if (cam) stopAll(cam)
    else asked.then(stopAll, () => null) // an answer after the deadline
  }
}

/** One call of the canvas to itself with one codec: what getStats() says of its encoder and decoder. */
async function loopback(canvas, codecs, step) {
  const peers = []
  let stream
  try {
    peers.push(new RTCPeerConnection())
    peers.push(new RTCPeerConnection())
    const [a, b] = peers
    stream = canvas.captureStream(30)
    a.onicecandidate = (e) => b.addIceCandidate(e.candidate || undefined).catch(() => {})
    b.onicecandidate = (e) => a.addIceCandidate(e.candidate || undefined).catch(() => {})
    a.addTransceiver(stream.getVideoTracks()[0], { direction: 'sendonly' }).setCodecPreferences(codecs)
    await step(a.setLocalDescription())
    await step(b.setRemoteDescription(a.localDescription))
    await step(b.setLocalDescription())
    await step(a.setRemoteDescription(b.localDescription))
    const t0 = performance.now()
    let s = null,
      r = null
    while (performance.now() - t0 < 4000 && !(s && s.encoderImplementation && s.framesEncoded > 20 && r && r.decoderImplementation)) {
      await new Promise((k) => setTimeout(k, 200))
      s = [...(await step(a.getStats())).values()].find((x) => x.type === 'outbound-rtp') || null
      r = [...(await step(b.getStats())).values()].find((x) => x.type === 'inbound-rtp') || null
    }
    return {
      encoder: (s && s.encoderImplementation) || null,
      encoder_efficient: s ? (s.powerEfficientEncoder ?? null) : null,
      encode_ms: s && s.framesEncoded ? Math.round((s.totalEncodeTime * 1e5) / s.framesEncoded) / 100 : null,
      decoder: (r && r.decoderImplementation) || null,
      decoder_efficient: r ? (r.powerEfficientDecoder ?? null) : null,
    }
  } finally {
    for (const p of peers) p.close()
    stopAll(stream)
  }
}
