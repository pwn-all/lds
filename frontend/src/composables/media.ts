// The media library (photos, videos, audio for cameras and microphones), shared by every view that picks a file.
import { ref } from 'vue'
import { api } from '../api/client'
import type { MediaFile } from '../api/types'

export const mediaFiles = ref<MediaFile[]>([])

export async function loadMedia(): Promise<void> {
  mediaFiles.value = await api<MediaFile[]>('media')
}

/** Upload a new file, or new content for `replace` (same name: cameras using it switch live). */
export async function uploadMedia(file: File, replace?: string): Promise<MediaFile & { applied_to?: string[] }> {
  const fd = new FormData()
  fd.append('file', file)
  const entry = await api<MediaFile & { applied_to?: string[] }>(replace ? `media/${encodeURIComponent(replace)}` : 'media', {
    method: replace ? 'PUT' : 'POST',
    body: fd,
  })
  await loadMedia()
  return entry
}

export const ACCEPT: Record<MediaFile['kind'], string> = {
  image: '.jpg,.jpeg,.png,.webp,.bmp,.gif',
  video: '.mp4,.mkv,.webm,.mov,.avi,.m4v,.y4m,.mjpeg',
  audio: '.wav,.mp3,.ogg,.oga,.opus,.flac,.m4a,.aac',
}
