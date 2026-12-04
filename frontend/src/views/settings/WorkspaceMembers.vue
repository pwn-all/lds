<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from '../../api/client'
import Field from '../../components/Field.vue'
import Icon from '../../components/Icon.vue'
import Section from '../../components/Section.vue'
import { useUi } from '../../stores/ui'

interface Member {
  id: string
  username: string
}

const ui = useUi()
const members = ref<Member[]>([])
const username = ref('')
const password = ref('')
const busy = ref(false)

onMounted(async () => {
  try {
    members.value = await api<Member[]>('auth/members')
  } catch (e) {
    ui.error(e, 'Workspace members could not be loaded')
  }
})

async function add(): Promise<void> {
  busy.value = true
  try {
    const member = await api<Member>('auth/members', {
      method: 'POST',
      body: { username: username.value, password: password.value },
    })
    members.value.push(member)
    username.value = password.value = ''
  } catch (e) {
    ui.error(e, 'Member not added')
  } finally {
    busy.value = false
  }
}

async function remove(member: Member): Promise<void> {
  if (!(await ui.confirm({
    title: `Revoke access for ${member.username}?`,
    message: 'Their account is removed and their sessions end.',
    confirmLabel: 'Revoke',
    danger: true,
  }))) return
  try {
    await api(`auth/members/${encodeURIComponent(member.id)}`, { method: 'DELETE' })
    members.value = members.value.filter((item) => item.id !== member.id)
  } catch (e) {
    ui.error(e, 'Access not revoked')
  }
}
</script>

<template>
  <Section hid="h-members" title="Workspace members" card>
    <p class="mb-4 text-muted">Members can read summaries and edit notes for all non-archived profiles in this workspace.</p>
    <form class="flex flex-wrap items-end gap-2" @submit.prevent="add">
      <Field label="Member username">
        <input v-model.trim="username" class="input" maxlength="64" pattern="[A-Za-z0-9_.@\-]+" required />
      </Field>
      <Field label="Initial password">
        <input v-model="password" class="input" type="password" autocomplete="new-password" minlength="10" maxlength="256" required />
      </Field>
      <button class="btn btn-tonal" :disabled="busy"><Icon name="plus" />Add member</button>
    </form>
    <ul v-if="members.length" class="list -mx-4 mt-4 -mb-4 border-t border-line">
      <li v-for="member in members" :key="member.id">
        <span class="flex size-7 items-center justify-center rounded-full bg-accent-soft text-xs font-semibold text-on-accent-soft" aria-hidden="true">{{ member.username.charAt(0).toUpperCase() }}</span>
        <span class="flex-1">{{ member.username }}</span>
        <button class="btn btn-text btn-sm danger" :aria-label="`Revoke access for ${member.username}`" @click="remove(member)">Revoke access</button>
      </li>
    </ul>
  </Section>
</template>
