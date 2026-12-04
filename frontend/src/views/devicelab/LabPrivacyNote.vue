<script setup lang="ts">
// What GPU identity and noise mean for the rows of a session report or a resolved preview, from the environment the
// session gets (webgl_identity, noise).
import { computed } from 'vue'
import InfoTip from '../../components/InfoTip.vue'
import type { Json } from '../../../../capture/src/core/types'

const props = defineProps<{ env: Record<string, Json> | null | undefined }>()
// the resolved env holds the WebGLIdentity model ({mode, ...}), not the switch document ({masked: true})
const identity = computed(() => {
  const id = props.env?.webgl_identity
  const mode = id && typeof id === 'object' && !Array.isArray(id) ? id.mode : null
  return mode === 'masked' || mode === 'device' ? mode : 'host'
})
const noise = computed(() => props.env?.noise === 'profile')
</script>

<template>
  <!-- a visible lead per state (tested texts) and the rest in an adjacent tip (design/SPEC.md §6.13.1) -->
  <div v-if="identity !== 'host' || noise" class="space-y-0.5 text-xs text-muted">
    <p v-if="identity === 'device'">
      GPU identity: the GPU strings are reported values only.
      <InfoTip label="GPU identity">Rendering, extensions, limits and the GPU benchmarks are still this host's GPU.</InfoTip>
    </p>
    <p v-else-if="identity === 'masked'">
      GPU identity masked: pages read a generalised GPU of the profile's OS, not this host's.
      <InfoTip label="GPU identity">Its bucket's strings and WebGPU adapter info. Rendering is still this host's GPU or SwiftShader.</InfoTip>
    </p>
    <p v-if="noise">
      Profile noise is on
      <InfoTip kind="warn" label="Profile noise">
        The noise row and the offline-audio hash are not compared with the device (a session report lists them as Info). With
        noise a hash shows this profile's static value, which by design differs from the device's.
      </InfoTip>
    </p>
  </div>
</template>
