// Collector 1.13.0: MixVisit's "Mime Types" entry as checker pages that use MixVisit show it, re-implemented (no code
// copied): for each type the canPlayType() of an Audio and of a <video>, MediaSource.isTypeSupported() and
// MediaRecorder.isTypeSupported(); the types with any answer, in list order, as JSON.stringify'd; its hash the first 16
// hex digits of that JSON's SHA-256.
import { ok, probe } from './catalog'
import type { Probe } from './catalog'
import type { Json } from '../types'

// MixVisit's 58 types, in its order (the order is part of the hash)
export const MIXVISIT_TYPES = [
  'audio/mpeg', 'audio/mp3', 'audio/mp4', 'audio/mp4; codecs="mp4a.40.2"', 'audio/aac', 'audio/aacp', 'audio/ogg',
  'audio/ogg; codecs="vorbis"', 'audio/ogg; codecs="opus"', 'audio/opus', 'audio/wav', 'audio/wav; codecs="1"',
  'audio/webm', 'audio/webm; codecs="opus"', 'audio/flac', 'audio/x-flac', 'audio/x-wav', 'audio/x-m4a', 'audio/3gpp',
  'audio/3gpp2', 'audio/amr', 'audio/amr-wb', 'audio/midi', 'audio/x-midi', 'audio/vnd.wave', 'audio/vnd.rn-realaudio',
  'audio/basic', 'video/mp4', 'video/mp4; codecs="avc1.42E01E"', 'video/mp4; codecs="avc1.640028, mp4a.40.2"',
  'video/mp4; codecs="hev1"', 'video/mp4; codecs="hvc1"', 'video/mp4; codecs="av01.0.05M.08"', 'video/webm',
  'video/webm; codecs="vp8"', 'video/webm; codecs="vp9"', 'video/webm; codecs="vp8, opus"',
  'video/webm; codecs="vp9, opus"', 'video/ogg', 'video/ogg; codecs="theora"', 'video/x-matroska', 'video/mkv',
  'video/quicktime', 'video/x-quicktime', 'application/vnd.apple.mpegurl', 'application/x-mpegURL',
  'application/dash+xml', 'video/3gpp', 'video/3gpp2', 'video/x-msvideo', 'video/x-ms-wmv', 'video/x-ms-asf',
  'video/mpeg', 'video/mp2t', 'video/x-flv', 'video/x-f4v', 'application/vnd.rn-realmedia', 'video/vnd.rn-realvideo',
]

type Answer = { audioSupport: string; videoSupport: string; mediaSourceSupport: boolean; mediaRecorderSupport: boolean }
type Typed = { isTypeSupported?: (t: string) => boolean }

/** Every type's four answers (MixVisit's key names), the types it keeps and its hash (null without crypto.subtle). */
async function mimeTypes(): Promise<unknown> {
  const w = window as unknown as { MediaSource?: Typed; MediaRecorder?: Typed }
  const audio = new Audio()
  const video = document.createElement('video')
  const answers: Record<string, Answer> = {}
  for (const t of MIXVISIT_TYPES) {
    answers[t] = {
      audioSupport: audio.canPlayType(t), videoSupport: video.canPlayType(t),
      mediaSourceSupport: w.MediaSource?.isTypeSupported?.(t) || false,
      mediaRecorderSupport: w.MediaRecorder?.isTypeSupported?.(t) || false,
    }
  }
  const kept = Object.fromEntries(Object.entries(answers).filter(([, a]) =>
    a.audioSupport || a.videoSupport || a.mediaSourceSupport || a.mediaRecorderSupport))
  let hash: string | null = null
  if (globalThis.crypto?.subtle) {
    const d = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(kept)))
    hash = [...new Uint8Array(d)].map((v) => v.toString(16).padStart(2, '0')).join('').slice(0, 16)
  }
  return ok({ hash, kept: Object.keys(kept), answers } as unknown as Json,
    hash ? '' : 'no hash: crypto.subtle needs a secure context (https or file)')
}

export function probes(): Record<'mixvisit_mime', Probe> {
  return {
    mixvisit_mime: probe('MixVisit\'s 58 types: Audio/<video> canPlayType, MediaSource/MediaRecorder.isTypeSupported',
      mimeTypes),
  }
}

