// Standalone single-file viewer of a share link (vite.capture.config.ts with LDS_ENTRY=share.html): served at
// <base>/s/<token> by the LDS listener, no API client, stores or login.
import { createApp } from 'vue'
import '../composables/theme'
import '../style.css'
import ShareApp from './ShareApp.vue'

createApp(ShareApp).mount('#app')
