import { createRouter, createWebHashHistory } from 'vue-router'
import { onUnauthorized } from './api/client'
import { useAuth } from './stores/auth'

export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/login', name: 'login', component: () => import('./views/LoginView.vue'), meta: { public: true } },
    { path: '/setup', name: 'setup', component: () => import('./views/SetupView.vue'), meta: { public: true } },
    { path: '/workspace', name: 'workspace', component: () => import('./views/WorkspaceView.vue') },
    {
      path: '/',
      component: () => import('./views/AppShell.vue'),
      children: [
        { path: '', name: 'dashboard', component: () => import('./views/DashboardView.vue') },
        { path: 'profiles', name: 'profiles', component: () => import('./views/ProfilesView.vue') },
        { path: 'profiles/:id/live', name: 'live', component: () => import('./views/LiveView.vue'), props: true },
        {
          path: 'profiles/:id/diagnostics',
          name: 'profile-diagnostics',
          component: () => import('./views/ProfileDiagnosticsView.vue'),
          props: true,
        },
        { path: 'networks', name: 'networks', component: () => import('./views/NetworkCenterView.vue') },
        { path: 'devices', name: 'devices', component: () => import('./views/DeviceLabView.vue') },
        {
          // meta.tab: the Device Lab tab a detail page belongs to
          path: 'device-lab',
          name: 'device-lab',
          component: () => import('./views/devicelab/DeviceLabLayout.vue'),
          redirect: { name: 'lab-devices' },
          children: [
            { path: 'capture', name: 'lab-capture', component: () => import('./views/devicelab/CaptureView.vue') },
            { path: 'devices', name: 'lab-devices', component: () => import('./views/devicelab/DevicesView.vue') },
            {
              path: 'devices/:id',
              name: 'lab-device',
              component: () => import('./views/devicelab/DeviceDetailView.vue'),
              props: true,
              meta: { tab: 'lab-devices' },
            },
            { path: 'benchmarks', name: 'lab-benchmarks', component: () => import('./views/devicelab/BenchmarksView.vue') },
            { path: 'profiles', name: 'lab-profiles', component: () => import('./views/devicelab/LabProfilesView.vue') },
            {
              path: 'profiles/:id',
              name: 'lab-profile',
              component: () => import('./views/devicelab/ProfileEditorView.vue'),
              props: true,
              meta: { tab: 'lab-profiles' },
            },
            { path: 'validator', name: 'lab-validator', component: () => import('./views/devicelab/ValidatorView.vue') },
            { path: 'sessions', name: 'lab-sessions', component: () => import('./views/devicelab/SessionsView.vue') },
            {
              path: 'sessions/:id',
              name: 'lab-session',
              component: () => import('./views/devicelab/SessionReportView.vue'),
              props: true,
              meta: { tab: 'lab-sessions' },
            },
            { path: 'transfer', name: 'lab-transfer', component: () => import('./views/devicelab/TransferView.vue') },
            { path: 'capabilities', name: 'lab-capabilities', component: () => import('./views/devicelab/CapabilitiesView.vue') },
          ],
        },
        { path: 'android', name: 'android', component: () => import('./views/AndroidView.vue') },
        { path: 'camera', name: 'camera', component: () => import('./views/CameraStudioView.vue') },
        { path: 'diagnostics', name: 'diagnostics', component: () => import('./views/DiagnosticsView.vue') },
        { path: 'automation', name: 'automation', component: () => import('./views/automation/FlowsView.vue') },
        { path: 'jobs', name: 'jobs', component: () => import('./views/JobsEventsView.vue') },
        { path: 'settings', name: 'settings', component: () => import('./views/SettingsView.vue') },
      ],
    },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

router.beforeEach(async (to) => {
  const auth = useAuth()
  if (!auth.loaded) {
    try {
      await auth.refresh()
    } catch {
      // server unreachable: the login page shows the error on submit
    }
  }
  if (auth.setupRequired) return to.name === 'setup' ? true : { name: 'setup', query: to.query }
  if (!auth.user) {
    if (to.meta.public && to.name !== 'setup') return true
    return { name: 'login', query: to.fullPath !== '/' ? { next: to.fullPath } : {} }
  }
  if (auth.member) return to.name === 'workspace' ? true : { name: 'workspace' }
  if (to.meta.public) return { name: 'dashboard' }
  return true
})

onUnauthorized(() => useAuth().sessionLost())
