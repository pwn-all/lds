<script setup lang="ts">
import { onMounted, shallowRef } from 'vue'
import { api } from '../../api/client'
import type { LabCapabilities } from '../../api/types'
import PageHeader from '../../components/PageHeader.vue'
import Section from '../../components/Section.vue'
import AccuracyBadge from '../../components/AccuracyBadge.vue'
import AccuracyHelp from '../../components/AccuracyHelp.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import { useUi } from '../../stores/ui'
import { onLabChange } from './lab'

const ui = useUi()
const m = shallowRef<LabCapabilities | null>(null)

async function load(): Promise<void> {
  try {
    m.value = await api<LabCapabilities>('device-lab/capabilities')
  } catch (e) {
    ui.error(e, 'Could not load the capability matrix')
  }
}
onMounted(load)
onLabChange(['font'], () => void load()) // fontconfig and the font library change what this host applies
</script>

<template>
  <div class="space-y-4">
    <PageHeader title="Capabilities" subtitle="What a capture page can read on each platform, and what this LDS host can apply" />
    <template v-if="m">
      <Section hid="h-apply" title="Apply on this host" card>
        <template #help><AccuracyHelp /></template>
        <p class="text-xs text-muted">Host: {{ m.host.host_os }}, Chromium {{ m.host.build?.version ?? 'none registered' }}</p>
        <details class="mb-3 text-xs">
          <summary class="cursor-pointer py-1">
            Features ({{ m.host.build?.features.length ?? 0 }})
            <span class="text-muted">{{ (m.host.build?.features ?? []).slice(0, 3).join(', ') }}{{ (m.host.build?.features.length ?? 0) > 3 ? ', …' : '' }}</span>
          </summary>
          <p class="mt-1 break-words text-muted">
            Host: {{ m.host.host_os }}, Chromium {{ m.host.build?.version ?? 'none registered' }} (features:
            <span class="font-mono">{{ m.host.build?.features.join(', ') || 'none' }}</span>), PulseAudio {{ m.host.pulseaudio ? 'yes' : 'no' }},
            {{ m.host.font_families }} font families.
          </p>
        </details>
        <div class="tbl-scroll -mx-4 -mb-4 rounded-b-xl">
          <table class="tbl tbl-dense">
            <thead><tr><th>Parameter group</th><th>Status</th><th>Mechanism</th><th>Accuracy</th><th>Reason</th><th>Alternative</th></tr></thead>
            <tbody>
              <tr v-for="r in m.apply" :key="r.group">
                <td>{{ r.group }}</td>
                <td><StatusBadge :status="r.status" /></td>
                <td><StatusBadge v-if="r.mechanism !== '-'" :status="r.mechanism" /><span v-else class="text-muted">none</span></td>
                <td><AccuracyBadge :accuracy="r.accuracy" /></td>
                <td class="min-w-56 text-xs">{{ r.reason }}</td>
                <td class="min-w-40 text-xs text-muted">{{ r.alternative }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </Section>

      <Section hid="h-collect" title="Capture: what a browser exposes on each platform" card>
        <p class="mb-3 text-xs text-muted">Unavailable values are recorded as such, never guessed.</p>
        <div class="tbl-scroll -mx-4 -mb-4 rounded-b-xl">
          <table class="tbl tbl-dense">
            <thead>
              <tr><th>Parameter group</th><th v-for="p in m.platforms" :key="p">{{ p }}</th></tr>
            </thead>
            <tbody>
              <tr v-for="r in m.collect" :key="r.group">
                <td>{{ r.group }}</td>
                <td v-for="p in m.platforms" :key="p" class="min-w-32">
                  <StatusBadge :status="r.platforms[p]?.status ?? 'unknown'" />
                  <span v-if="r.platforms[p]?.reason" class="block text-xs text-muted">{{ r.platforms[p]?.reason }}</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </Section>
    </template>
    <p v-else class="text-muted">Loading…</p>
  </div>
</template>
