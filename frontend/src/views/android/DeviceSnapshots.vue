<script setup lang="ts">
import { onMounted, ref, useId } from 'vue'
import { api } from '../../api/client'
import Icon from '../../components/Icon.vue'
import { useUi } from '../../stores/ui'

const props = defineProps<{ deviceId: string; softwareCpu?: boolean }>()
const ui = useUi()
const why = useId() // the reason line of the disabled Save snapshot
const names = ref<string[]>([])
const name = ref('')
const busy = ref(false)

async function run(action: 'list' | 'save' | 'load' | 'delete', snap?: string): Promise<void> {
  busy.value = true
  try {
    const r = await api<{ snapshots?: string[]; output: string }>(`devices/${encodeURIComponent(props.deviceId)}/snapshot`, {
      method: 'POST',
      body: { action, name: snap ?? null },
    })
    if (action === 'list') names.value = r.snapshots ?? []
    else {
      ui.toast({ kind: 'success', title: `Snapshot ${action}: ${snap}` })
      if (action !== 'load') await run('list')
    }
  } catch (e) {
    ui.error(e, `Snapshot ${action} failed`)
  } finally {
    busy.value = false
  }
}

async function remove(snap: string): Promise<void> {
  if (await ui.confirm({ title: `Delete snapshot ${snap}?`, message: 'The emulator snapshot is deleted.', confirmLabel: 'Delete', danger: true })) {
    await run('delete', snap)
  }
}

onMounted(() => void run('list'))
</script>

<template>
  <div class="max-w-md space-y-3">
    <p v-if="softwareCpu" :id="why" class="hint mt-0 flex items-center gap-1">
      <Icon name="alert-triangle" :size="14" class="text-warn-icon" />Saving and loading snapshots requires hardware acceleration.
    </p>
    <form class="flex gap-2" @submit.prevent="run('save', name.trim())">
      <label class="flex-1"><span class="sr-only">Snapshot name</span>
        <input v-model="name" class="input" placeholder="snapshot name" pattern="[\w.\-]{1,64}" required />
      </label>
      <button class="btn btn-tonal" :disabled="busy || softwareCpu" :aria-describedby="softwareCpu ? why : undefined">Save snapshot</button>
    </form>
    <table class="tbl">
      <thead><tr><th>Snapshot</th><th /></tr></thead>
      <tbody>
        <tr v-for="n in names" :key="n">
          <td class="font-mono text-xs">{{ n }}</td>
          <td class="text-right whitespace-nowrap">
            <button class="btn btn-text btn-sm" :disabled="busy || softwareCpu" @click="run('load', n)">Load</button>
            <button class="btn btn-text btn-sm danger ml-1" :disabled="busy" @click="remove(n)">Delete</button>
          </td>
        </tr>
        <tr v-if="!names.length"><td colspan="2" class="py-3 text-center text-muted">No snapshots</td></tr>
      </tbody>
    </table>
  </div>
</template>
