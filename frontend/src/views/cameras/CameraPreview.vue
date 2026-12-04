<script setup lang="ts">
// Live preview of a running feed: the MJPEG stream in an <img> (same-origin cookie auth); if the
// stream fails, a snapshot (preview.jpg) refreshed every second.
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { apiUrl } from '../../api/client'
import type { Camera } from '../../api/types'
import InfoTip from '../../components/InfoTip.vue'

const props = defineProps<{ camera: Camera }>()
const fallback = ref(false)
const tick = ref(0)
const live = computed(() => props.camera.status === 'running' || props.camera.status === 'paused')
const base = computed(() => `cameras/${encodeURIComponent(props.camera.id)}`)
const src = computed(() =>
  fallback.value ? `${apiUrl(`${base.value}/preview.jpg`)}?t=${tick.value}` : apiUrl(`${base.value}/preview.mjpeg`).href,
)

let timer: ReturnType<typeof setInterval> | undefined
watch(
  [fallback, live],
  ([fb, on]) => {
    clearInterval(timer)
    if (fb && on) timer = setInterval(() => tick.value++, 1000)
  },
  { immediate: true },
)
watch([() => props.camera.id, live], () => (fallback.value = false))
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <div
    class="flex aspect-video items-center justify-center overflow-hidden rounded-xl bg-black/90 text-center text-xs text-white/80 [&_.tip-btn]:text-white/80 [&_.tip-btn:hover]:bg-white/15"
  >
    <img
      v-if="live"
      :key="`${camera.id}-${fallback}`"
      :src="src"
      :alt="`Live preview of ${camera.name}`"
      class="max-h-full max-w-full"
      @error="fallback = true"
    />
    <p v-else-if="camera.backend === 'chromium_fake_capture'" class="flex items-center gap-1 p-4">
      No live preview
      <InfoTip label="Why there is no live preview">
        Chromium reads the pre-rendered MJPEG file directly ({{ camera.status === 'ready' ? 'ready' : 'start the camera to render it' }}). Use “Check in Chromium” to see what a page receives.
      </InfoTip>
    </p>
    <p v-else-if="camera.backend === 'host_device'" class="p-4">The physical camera is used directly; LDS does not tap its frames.</p>
    <p v-else class="p-4">Start the camera to see its feed.</p>
  </div>
</template>
