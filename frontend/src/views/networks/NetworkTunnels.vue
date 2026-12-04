<script setup lang="ts">
import type { NetworkStatus } from '../../api/types'
import Section from '../../components/Section.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import TruncText from '../../components/TruncText.vue'
import { useProfiles } from '../../stores/profiles'
import { fmtBytes } from '../../util'

defineProps<{ status: NetworkStatus }>()
defineEmits<{ refresh: [] }>()
const profiles = useProfiles()
const name = (id: string) => profiles.byId.get(id)?.name ?? id
const age = (s: number | null) => (s === null ? 'never' : s < 120 ? `${s} s ago` : `${Math.round(s / 60)} min ago`)
</script>

<template>
  <Section hid="h-tunnels" :title="`Running profiles (${status.active_profiles.length})`" :level="3">
    <template #actions><button class="btn btn-text btn-sm" @click="$emit('refresh')">Refresh</button></template>
    <p v-if="!status.active_profiles.length" class="text-muted">No running profile uses this network.</p>
    <div v-for="pid in status.active_profiles" :key="pid" class="space-y-1 border-b border-line py-2 text-xs last:border-b-0">
      <p class="flex flex-wrap items-center gap-2 text-[13px]">
        <b>{{ name(pid) }}</b>
        <template v-if="status.tunnels[pid]">
          <template v-if="status.tunnels[pid].tunnel_up !== undefined">
            <StatusBadge :status="status.tunnels[pid].tunnel_up ? 'ok' : 'failed'" />
            <span>interface {{ status.tunnels[pid].tunnel_up ? 'up' : 'down' }}</span>
          </template>
          <span class="text-muted">{{ status.tunnels[pid].kind }} · namespace {{ status.tunnels[pid].ns }}</span>
        </template>
        <span v-else class="text-muted">proxy mode (LDS gateway) — no OS tunnel</span>
      </p>
      <template v-if="status.tunnels[pid]">
        <p v-if="status.tunnels[pid].error" class="text-danger">{{ status.tunnels[pid].error }}</p>
        <div v-if="status.tunnels[pid].wireguard" class="overflow-x-auto">
          <table class="tbl tbl-dense">
            <thead><tr><th>Peer</th><th>Endpoint</th><th>Last handshake</th><th>Received</th><th>Sent</th></tr></thead>
            <tbody>
              <tr v-for="p in status.tunnels[pid].wireguard!.peers" :key="p.public_key">
                <td><TruncText :text="p.public_key" mode="middle" mono copy /></td>
                <td class="font-mono">{{ p.endpoint }}</td>
                <td :class="p.handshake_age_s === null || p.handshake_age_s > 180 ? 'text-danger' : ''">{{ age(p.handshake_age_s) }}</td>
                <td class="text-right tabular-nums">{{ fmtBytes(p.rx_bytes) }}</td>
                <td class="text-right tabular-nums">{{ fmtBytes(p.tx_bytes) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="status.tunnels[pid].link" class="text-muted">
          {{ status.tunnels[pid].link!.interface }}: {{ status.tunnels[pid].link!.operstate }} · MTU {{ status.tunnels[pid].link!.mtu }}
          · rx {{ fmtBytes(status.tunnels[pid].link!.rx_bytes) }} · tx {{ fmtBytes(status.tunnels[pid].link!.tx_bytes) }}
        </p>
        <details v-if="status.tunnels[pid].log_tail">
          <summary class="cursor-pointer font-medium text-muted hover:text-fg">Log tail</summary>
          <pre class="mt-1 max-h-48 overflow-auto rounded-lg bg-low p-2 font-mono text-xs">{{ status.tunnels[pid].log_tail }}</pre>
        </details>
      </template>
    </div>
  </Section>
</template>
