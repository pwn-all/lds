// Standalone single-file capture page (vite.capture.config.ts): no API client, stores or WebSocket.
import { createApp } from 'vue'
import '../composables/theme'
import './capture.css'
import CaptureApp from './CaptureApp.vue'

createApp(CaptureApp).mount('#app')
