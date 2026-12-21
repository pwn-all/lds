<script setup lang="ts">
import { onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { routeViewKey } from '../../routeViewKey'
import { useDeviceLab } from '../../stores/deviceLab'
import { useUi } from '../../stores/ui'

const lab = useDeviceLab()
const ui = useUi()
const route = useRoute()
const TABS = [
  { name: 'lab-capture', label: 'Device Capture' },
  { name: 'lab-devices', label: 'My Devices' },
  { name: 'lab-benchmarks', label: 'Benchmarks' },
  { name: 'lab-profiles', label: 'Configuration Profiles' },
  { name: 'lab-validator', label: 'Validator' },
  { name: 'lab-sessions', label: 'LDS Sessions' },
  { name: 'lab-transfer', label: 'Import / Export' },
  { name: 'lab-capabilities', label: 'Capabilities' },
]

onMounted(() => lab.loadAll().catch((e: unknown) => ui.error(e, 'Could not load the Device Lab')))
</script>

<template>
  <div class="page space-y-4">
    <nav aria-label="Device Lab" class="tabs">
      <RouterLink
        v-for="t in TABS"
        :key="t.name"
        :to="{ name: t.name }"
        :class="{ 'tab-on font-semibold': route.name === t.name || route.meta.tab === t.name }"
      >
        {{ t.label }}
      </RouterLink>
    </nav>
    <RouterView v-slot="{ Component, route: shown }">
      <component :is="Component" :key="routeViewKey(shown, 2)" />
    </RouterView>
  </div>
</template>
