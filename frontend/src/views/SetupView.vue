<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiError } from '../api/client'
import Field from '../components/Field.vue'
import { provideFieldErrors } from '../components/fieldErrors'
import { useAuth } from '../stores/auth'
import AuthCard from './AuthCard.vue'

const auth = useAuth()
const route = useRoute()
const router = useRouter()
const token = ref(typeof route.query.token === 'string' ? route.query.token : '')
const username = ref('admin')
const password = ref('')
const repeat = ref('')
const error = ref('')
const busy = ref(false)
const errors = ref<Record<string, string>>({})
provideFieldErrors(errors)

const mismatch = computed(() => repeat.value !== '' && repeat.value !== password.value)

async function submit(): Promise<void> {
  if (mismatch.value) return
  busy.value = true
  error.value = ''
  errors.value = {}
  try {
    await auth.setup(token.value, username.value, password.value)
    await router.replace({ name: 'dashboard' })
  } catch (e) {
    if (e instanceof ApiError) {
      errors.value = e.fieldErrors
      error.value = e.hint ? `${e.message}. ${e.hint}` : e.message
    } else error.value = String(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <AuthCard title="Create the administrator">
    <form class="space-y-4" @submit.prevent="submit">
      <Field label="Setup token" path="setup_token">
        <template #help>
          First run. The setup link printed by <code>lds serve</code> carries a one-time token; it is also stored in
          <code>setup-token</code> in the data directory.
        </template>
        <input v-model="token" class="input font-mono" required autocomplete="off" />
      </Field>
      <Field label="Username" path="username" hint="Letters, digits and _ . @ -">
        <input v-model="username" class="input" autocomplete="username" required pattern="[A-Za-z0-9_.@\-]+" />
      </Field>
      <Field label="Password" path="password" hint="At least 10 characters">
        <input v-model="password" class="input" type="password" autocomplete="new-password" minlength="10" required autofocus />
      </Field>
      <Field label="Repeat password">
        <input v-model="repeat" class="input" type="password" autocomplete="new-password" required />
        <span v-if="mismatch" class="field-error">Passwords differ</span>
      </Field>
      <p v-if="error" class="note note-danger" role="alert">{{ error }}</p>
      <button class="btn btn-primary w-full" :disabled="busy || mismatch">Create and sign in</button>
    </form>
  </AuthCard>
</template>
