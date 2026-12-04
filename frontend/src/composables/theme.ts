// Theme: follows prefers-color-scheme unless the user picked one (persisted in localStorage).
import { computed, ref } from 'vue'

export type ThemeChoice = 'system' | 'light' | 'dark'
const KEY = 'lds.theme'
const media = window.matchMedia('(prefers-color-scheme: dark)')
const systemDark = ref(media.matches)

function stored(): ThemeChoice {
  try {
    const v = localStorage.getItem(KEY)
    return v === 'light' || v === 'dark' ? v : 'system'
  } catch {
    return 'system'
  }
}

export const theme = ref<ThemeChoice>(stored())
export const isDark = computed(() => (theme.value === 'system' ? systemDark.value : theme.value === 'dark'))

function apply(): void {
  document.documentElement.classList.toggle('dark', isDark.value)
}

export function setTheme(t: ThemeChoice): void {
  theme.value = t
  try {
    if (t === 'system') localStorage.removeItem(KEY)
    else localStorage.setItem(KEY, t)
  } catch {
    // storage blocked: the choice lasts for this page only
  }
  apply()
}

media.addEventListener('change', (e) => {
  systemDark.value = e.matches
  apply()
})
apply()
