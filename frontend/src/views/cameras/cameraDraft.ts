// Camera form state; defaults mirror backend/lds/schemas/camera.py.
import type { Camera, CameraBody, CameraSource } from '../../api/types'
import { clone } from '../../util'

export const BACKENDS: { value: CameraBody['backend']; label: string; feature: string }[] = [
  { value: 'v4l2loopback', label: 'v4l2loopback — virtual OS camera (/dev/videoN)', feature: 'camera.v4l2loopback' },
  { value: 'chromium_fake_capture', label: 'Engine file camera — any OS, no driver (photo or video as a camera)', feature: 'camera.chromium_fake_capture' },
  { value: 'host_device', label: 'Host device — a physical camera passed through', feature: 'camera.host_device' },
]

export const PATTERNS: Record<'test_pattern' | 'synthetic', CameraSource['pattern'][]> = {
  test_pattern: ['testsrc2', 'smptehdbars', 'rgbtestsrc'],
  synthetic: ['mandelbrot', 'life'],
}

/** Native modes and rates of real webcams (backend/lds/schemas/camera.py WEBCAM_MODES / WEBCAM_FPS). */
export const PRESETS = [
  { width: 640, height: 480 },
  { width: 1280, height: 720 },
  { width: 1280, height: 960 },
  { width: 1920, height: 1080 },
  { width: 2560, height: 1440 },
  { width: 3840, height: 2160 },
]
export const WEBCAM_FPS = [15, 24, 25, 30, 60]

export function draftFrom(cam?: Camera): CameraBody {
  if (cam) {
    const { name, os_label, backend, source, settings } = clone(cam)
    const blank = draftFrom()
    // a camera saved before the framing fields: its keep_aspect says contain or stretch
    const fit = settings.fit ?? (settings.keep_aspect === false ? 'stretch' : 'contain')
    return { name, os_label, backend, source: { ...blank.source, ...source }, settings: { ...blank.settings, ...settings, fit } }
  }
  return {
    name: '',
    os_label: null,
    backend: 'v4l2loopback',
    source: { kind: 'test_pattern', path: null, device: null, url: null, pattern: 'testsrc2', listen: false },
    settings: {
      width: 1280,
      height: 720,
      fps: 30,
      keep_aspect: true,
      fit: 'contain',
      zoom: 1,
      pan_x: 0,
      pan_y: 0,
      background: 'black',
      mirror: false,
      rotate: 0,
      crop: null,
      loop: true,
      brightness: 0,
      contrast: 1,
      timestamp: false,
    },
  }
}

/** Only the source field that belongs to the kind is sent; an empty OS name means "derive it". */
export function toBody(d: CameraBody): CameraBody {
  const body = clone(d)
  const k = body.source.kind
  body.os_label = body.backend !== 'host_device' && body.os_label?.trim() ? body.os_label.trim() : null
  body.source.path = k === 'file' || k === 'image' ? body.source.path : null
  body.source.device = k === 'v4l2_device' ? body.source.device : null
  body.source.url = k === 'rtsp' || k === 'stream' ? body.source.url : null
  body.source.listen = (k === 'rtsp' || k === 'stream') && body.source.listen
  body.settings.keep_aspect = body.settings.fit !== 'stretch'
  return body
}

/** Programs and protocols a camera's stream comes from: pulled by LDS, or received (`listen`, the program sends). */
export interface StreamPreset {
  id: string
  label: string
  kind: 'stream' | 'rtsp'
  listen: boolean
  url: string
  how: string
}

const passphrase = (): string => Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => b.toString(16).padStart(2, '0')).join('')

export function streamPresets(): StreamPreset[] {
  const key = passphrase()
  return [
    {
      id: 'obs-rtmp',
      label: 'OBS Studio, Streamlabs, XSplit on this computer (RTMP)',
      kind: 'stream',
      listen: true,
      url: 'rtmp://127.0.0.1:1935/live/lds',
      how: 'OBS: Settings → Stream → Service “Custom…”, Server rtmp://127.0.0.1:1935/live, Stream Key lds, then Start Streaming.',
    },
    {
      id: 'srt',
      label: 'OBS, vMix, Larix Broadcaster on another device (SRT, encrypted)',
      kind: 'stream',
      listen: true,
      url: `srt://0.0.0.0:9000?passphrase=${key}`,
      how: `The program sends to srt://<this computer's address>:9000 with the passphrase ${key}. OBS: Service “Custom…”, Server srt://<address>:9000?passphrase=${key}. Larix: Connections → new, SRT, mode Caller, the same passphrase. vMix: Outputs → SRT, Caller.`,
    },
    {
      id: 'udp',
      label: 'ffmpeg, GStreamer, VLC on this computer (UDP, MPEG-TS)',
      kind: 'stream',
      listen: true,
      url: 'udp://127.0.0.1:5000',
      how: 'For example: ffmpeg -re -i video.mp4 -c:v libx264 -f mpegts udp://127.0.0.1:5000',
    },
    {
      id: 'rtsp-push',
      label: 'A program that publishes RTSP, on this computer',
      kind: 'rtsp',
      listen: true,
      url: 'rtsp://127.0.0.1:8554/live',
      how: 'The program publishes (RTSP ANNOUNCE/RECORD) to rtsp://127.0.0.1:8554/live, e.g. ffmpeg -re -i video.mp4 -c:v libx264 -f rtsp rtsp://127.0.0.1:8554/live',
    },
    {
      id: 'ipwebcam',
      label: 'IP Webcam (Android phone, HTTP MJPEG)',
      kind: 'stream',
      listen: false,
      url: 'http://<phone address>:8080/video',
      how: 'Start the server in IP Webcam and put the phone’s address from its screen into the URL; the phone and this computer on one network.',
    },
    {
      id: 'droidcam',
      label: 'DroidCam (phone, HTTP MJPEG)',
      kind: 'stream',
      listen: false,
      url: 'http://<phone address>:4747/video',
      how: 'The address DroidCam shows (“WiFi IP”), port 4747.',
    },
    {
      id: 'ipcam',
      label: 'IP camera: Hikvision, Dahua, Reolink, … (RTSP)',
      kind: 'rtsp',
      listen: false,
      url: 'rtsp://user:password@<camera address>:554/<path>',
      how: 'The path is in the camera’s manual: Hikvision /Streaming/Channels/101, Dahua /cam/realmonitor?channel=1&subtype=0, Reolink /h264Preview_01_main.',
    },
    {
      id: 'server',
      label: 'A media server: MediaMTX, go2rtc, nginx-rtmp, VLC (RTSP or RTMP)',
      kind: 'rtsp',
      listen: false,
      url: 'rtsp://<server>:8554/<path>',
      how: 'Any RTSP or RTMP address the server gives (rtmp://<server>/live/<key> as a network stream).',
    },
    {
      id: 'hls',
      label: 'A live HLS stream (.m3u8) or an HTTP video',
      kind: 'stream',
      listen: false,
      url: 'https://<host>/live/index.m3u8',
      how: 'Any http(s):// address of HLS, MJPEG or a progressive MP4/WebM/TS stream.',
    },
  ]
}
