<script setup lang="ts">
import { ref } from 'vue'
import Field from '../../components/Field.vue'
import Modal from '../../components/Modal.vue'
import { useCatalog } from '../../stores/catalog'
import { useProfiles } from '../../stores/profiles'

// Asks for the parameter of a bulk "move group" / "set network" action.
const props = defineProps<{ mode: 'move_group' | 'set_network'; count: number }>()
const emit = defineEmits<{ close: []; submit: [{ group_name?: string; network_id?: string | null }] }>()
const catalog = useCatalog()
const profiles = useProfiles()
const group = ref('default')
const network = ref<string | null>(null)

function submit(): void {
  emit('submit', props.mode === 'move_group' ? { group_name: group.value.trim() || 'default' } : { network_id: network.value })
}
</script>

<template>
  <Modal :title="mode === 'move_group' ? `Move ${count} profile(s) to group` : `Set network of ${count} profile(s)`" size="sm" @close="emit('close')">
    <form id="bulk-param" @submit.prevent="submit">
      <Field v-if="mode === 'move_group'" label="Group">
        <input v-model="group" class="input" list="bulk-groups" maxlength="64" required autofocus />
        <datalist id="bulk-groups">
          <option v-for="g in profiles.groups" :key="g.name" :value="g.name" />
        </datalist>
      </Field>
      <Field v-else label="Network">
        <select v-model="network" class="input">
          <option :value="null">Host network (no proxy)</option>
          <option v-for="n in catalog.networks" :key="n.id" :value="n.id">{{ n.name }} ({{ n.kind }})</option>
        </select>
      </Field>
    </form>
    <template #footer>
      <button class="btn btn-text" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" form="bulk-param">Apply</button>
    </template>
  </Modal>
</template>
