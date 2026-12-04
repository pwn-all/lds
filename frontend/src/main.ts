import { createPinia } from 'pinia'
import { createApp } from 'vue'
import App from './App.vue'
import './composables/theme'
import { router } from './router'
import './style.css'

// Esc hides a shown [data-tip] name tooltip (WCAG 1.4.13) until the pointer or the focus moves
const root = document.documentElement
addEventListener('keydown', (e) => e.key === 'Escape' && root.setAttribute('data-tips-off', ''), true)
for (const ev of ['pointermove', 'focusin']) addEventListener(ev, () => root.removeAttribute('data-tips-off'), true)

createApp(App).use(createPinia()).use(router).mount('#app')
