import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api, setCsrfToken } from '../api/client'
import { connectEvents, disconnectEvents } from '../api/events'

interface AuthStatus {
  setup_required: boolean
  authenticated: boolean
  user: string | null
  csrf_token: string | null
  role?: 'owner' | 'member' | null
}

interface SessionOut {
  user: string
  csrf_token: string
  role?: 'owner' | 'member'
}

export const useAuth = defineStore('auth', () => {
  const loaded = ref(false)
  const setupRequired = ref(false)
  const user = ref<string | null>(null)
  const member = ref(false)

  function apply(s: { user: string | null; csrf_token: string | null; role?: 'owner' | 'member' | null }): void {
    member.value = s.role === 'member'
    user.value = s.user
    setCsrfToken(s.csrf_token)
    if (s.user && !member.value) connectEvents(() => void refresh())
    else disconnectEvents()
  }

  async function refresh(): Promise<void> {
    const s = await api<AuthStatus>('auth/status')
    setupRequired.value = s.setup_required
    apply(s.authenticated ? s : { user: null, csrf_token: null })
    loaded.value = true
  }

  async function login(username: string, password: string): Promise<void> {
    apply(await api<SessionOut>('auth/login', { method: 'POST', body: { username, password } }))
  }

  async function setup(setupToken: string, username: string, password: string): Promise<void> {
    apply(
      await api<SessionOut>('auth/setup', {
        method: 'POST',
        body: { setup_token: setupToken, username, password },
      }),
    )
    setupRequired.value = false
  }

  async function logout(): Promise<void> {
    try {
      await api('auth/logout', { method: 'POST' })
    } finally {
      apply({ user: null, csrf_token: null })
    }
  }

  // Called on any 401: the session expired or was revoked.
  function sessionLost(): void {
    apply({ user: null, csrf_token: null })
  }

  return { loaded, setupRequired, user, member, refresh, login, setup, logout, sessionLost }
})
