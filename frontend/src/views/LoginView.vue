<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import Field from '../components/Field.vue'
import { useAuth } from '../stores/auth'
import AuthCard from './AuthCard.vue'

const auth = useAuth()
const route = useRoute()
const router = useRouter()
const username = ref('')
const password = ref('')
const error = ref('')
const busy = ref(false)

async function submit(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    await auth.login(username.value, password.value)
    const next = typeof route.query.next === 'string' ? route.query.next : '/'
    await router.replace(next)
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <AuthCard title="Sign in">
    <form class="space-y-4" @submit.prevent="submit">
      <Field label="Username">
        <input v-model="username" class="input" autocomplete="username" required autofocus />
      </Field>
      <Field label="Password">
        <input v-model="password" class="input" type="password" autocomplete="current-password" required />
      </Field>
      <p v-if="error" class="note note-danger" role="alert">{{ error }}</p>
      <button class="btn btn-primary w-full" :disabled="busy">Sign in</button>
    </form>
  </AuthCard>
</template>
