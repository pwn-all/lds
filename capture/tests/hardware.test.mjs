// The device-hardware checks: cameras, audio devices, sensors, speed, cores, timer.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { benchAverages, cameras, hardware } from '../src/app/hardware.ts'

const PHONE = { phone: true, os: 'android', engine: 'chromium', kind: 'android-phone' }
const IPHONE = { phone: true, os: 'ios', engine: 'webkit', kind: 'ios-phone' }
const DESKTOP = { phone: false, os: 'windows', engine: 'chromium', kind: 'windows' }
const obs = (o) => (k) => o[k]
const sig = (list, id) => list.find((s) => s.id === id)
const dev = (kind, label = '', facing = null) => ({ kind, label, facing })

test('a phone without cameras fails; one listed camera before permission passes; one of all listed warns', () => {
  const none = hardware(PHONE, obs({ 'capabilities.media_devices': [dev('audioinput'), dev('audiooutput')], 'capabilities.permissions': { camera: 'prompt' } }), [], null)
  assert.equal(sig(none, 'cam_count').status, 'fail')
  const before = hardware(PHONE, obs({ 'capabilities.media_devices': [dev('videoinput'), dev('audioinput'), dev('audiooutput')] }), [], null)
  assert.equal(sig(before, 'cam_count').status, 'pass')
  const one = hardware(PHONE, obs({ 'capabilities.media_devices': [dev('videoinput', 'camera 1, facing front', 'user'), dev('audioinput', 'mic'), dev('audiooutput', 'spk')] }), [], null)
  assert.equal(sig(one, 'cam_count').status, 'warn')
})

test('phone cameras on a desktop and webcams on a phone fail; a virtual camera warns', () => {
  const d = hardware(DESKTOP, obs({ 'capabilities.media_devices': [dev('videoinput', 'camera 0, facing back', 'environment'), dev('audiooutput')] }), [], null)
  assert.equal(sig(d, 'cam_kind').status, 'fail')
  const p = hardware(PHONE, obs({ 'capabilities.media_devices': [dev('videoinput', 'Integrated Webcam (0bda:5634)'), dev('videoinput', 'camera 0, facing back', 'environment'), dev('audioinput', 'm'), dev('audiooutput', 's')] }), [], null)
  assert.equal(sig(p, 'cam_kind').status, 'fail')
  const v = hardware(DESKTOP, obs({ 'capabilities.media_devices': [dev('videoinput', 'OBS Virtual Camera'), dev('audiooutput')] }), [], null)
  assert.equal(sig(v, 'cam_kind').status, 'warn')
  const ok = hardware(PHONE, obs({ 'capabilities.media_devices': [dev('videoinput', 'camera 1, facing front', 'user'), dev('videoinput', 'camera 0, facing back', 'environment'), dev('audioinput', 'm'), dev('audiooutput', 's')] }), [], null)
  assert.equal(sig(ok, 'cam_kind').status, 'pass')
  assert.equal(sig(ok, 'cam_count').status, 'pass')
})

test('camera_modes: a phone back camera without controls warns; capabilities are read', () => {
  const modes = { main: { label: 'camera 0, facing back', settings: { facingMode: 'environment', aspectRatio: 1.7778 }, capabilities: {} }, cameras: [] }
  const devs = [dev('videoinput', 'camera 1, facing front', 'user'), dev('videoinput', 'camera 0, facing back', 'environment'), dev('audioinput', 'm'), dev('audiooutput', 's')]
  assert.equal(sig(hardware(PHONE, obs({ 'capabilities.media_devices': devs, 'capabilities.camera_modes': modes }), [], null), 'cam_kind').status, 'warn')
  modes.main.capabilities = { torch: true, zoom: { min: 1, max: 8 } }
  assert.equal(sig(hardware(PHONE, obs({ 'capabilities.media_devices': devs, 'capabilities.camera_modes': modes }), [], null), 'cam_kind').status, 'pass')
  const c = cameras(devs, modes).find((x) => x.facing === 'environment')
  assert.equal(c.torch && c.zoom, true)
})

test('speakers listed before permission are Chromium behaviour under a Safari user agent', () => {
  const s = hardware(IPHONE, obs({ 'capabilities.media_devices': [dev('videoinput'), dev('audioinput'), dev('audiooutput')], 'capabilities.permissions': { camera: 'prompt', microphone: 'prompt' } }), [], null)
  assert.equal(sig(s, 'audio_devices').status, 'warn')
  const real = hardware(IPHONE, obs({ 'capabilities.media_devices': [dev('videoinput'), dev('audioinput')], 'capabilities.permissions': { camera: 'prompt' } }), [], null)
  assert.equal(sig(real, 'audio_devices').status, 'pass')
})

test('an Android phone without motion readings warns; iOS is info', () => {
  assert.equal(sig(hardware(PHONE, obs({ 'capabilities.sensors': { motion: { events: 1, acceleration: false } } }), [], null), 'sensors').status, 'warn')
  assert.equal(sig(hardware(PHONE, obs({ 'capabilities.sensors': { motion: { events: 50, acceleration: true } } }), [], null), 'sensors').status, 'pass')
  assert.equal(sig(hardware(IPHONE, obs({ 'capabilities.sensors': { motion: { events: 0 } } }), [], null), 'sensors').status, 'info')
})

test('a phone faster than any measured phone on several benchmarks warns; within range passes', () => {
  const fast = ['cpu.int_arith@2', 'cpu.matmul@1', 'cpu.sort@1', 'runtime.js_objects@1'].map((k) => ({ name: k.split('@')[0], version: Number(k.split('@')[1]), median: 0.5 }))
  assert.equal(sig(hardware(PHONE, obs({}), fast, null), 'speed').status, 'warn')
  const normal = [{ name: 'cpu.matmul', version: 1, median: 33 }]
  assert.equal(sig(hardware(PHONE, obs({}), normal, null), 'speed').status, 'pass')
  assert.equal(sig(hardware(PHONE, obs({}), [], null), 'speed').status, 'info')
})

test('speed: several slow GPU workloads under a hardware GPU warn; one, a slow CPU or software rendering is information', () => {
  const b = (names) => names.map((n) => ({ name: n, version: 1, median: 100000 }))
  const uhd = obs({ 'gpu.webgl.unmasked_renderer': 'ANGLE (Intel, Intel(R) UHD Graphics (0x00009A60) Direct3D11 vs_5_0 ps_5_0, D3D11)' })
  const warp = obs({ 'gpu.webgl.unmasked_renderer': 'ANGLE (Microsoft, Microsoft Basic Render Driver (0x0000008C) Direct3D11 vs_5_0 ps_5_0, D3D11)' })
  assert.equal(sig(hardware(DESKTOP, uhd, b(['gpu.webgl_geometry']), null), 'speed').status, 'info', 'a real iGPU: one slow workload')
  assert.equal(sig(hardware(DESKTOP, uhd, b(['gpu.webgl_geometry', 'gpu.webgl_fill']), null), 'speed').status, 'warn', 'software under a hardware name')
  assert.equal(sig(hardware(DESKTOP, warp, b(['gpu.webgl_geometry', 'gpu.webgl_fill']), null), 'speed').status, 'pass', 'WARP is not compared with GPUs')
  assert.equal(sig(hardware(DESKTOP, warp, b(['gpu.webgl_fill', 'cpu.float_arith', 'cpu.matmul', 'cpu.typed_array']), null), 'speed').status, 'info', 'a virtual machine')
})

test('cores: far fewer or far more than hardwareConcurrency warns', () => {
  const p = (hc, s) => ({ hardwareConcurrency: hc, workers: 2 * hc, single: 100, together: 100, speedup: s })
  assert.equal(sig(hardware(DESKTOP, obs({}), [], p(16, 3)), 'cores').status, 'warn')
  assert.equal(sig(hardware(PHONE, obs({}), [], p(8, 20)), 'cores').status, 'warn')
  assert.equal(sig(hardware(PHONE, obs({}), [], p(8, 5.5)), 'cores').status, 'pass')
  // WebKit caps hardwareConcurrency at 8: real Safari on a 12-core Mac ran about 12.6 in parallel
  const MAC_SAFARI = { phone: false, os: 'macos', engine: 'webkit', kind: 'macos' }
  assert.equal(sig(hardware(MAC_SAFARI, obs({}), [], p(8, 12.6)), 'cores').status, 'pass')
})

test('timer: Chromium 0.1 ms and WebKit 1 ms pass, swapped they warn', () => {
  assert.equal(sig(hardware(DESKTOP, obs({ 'cpu.timer_resolution_ms': 0.1 }), [], null), 'timer').status, 'pass')
  assert.equal(sig(hardware(IPHONE, obs({ 'cpu.timer_resolution_ms': 1 }), [], null), 'timer').status, 'pass')
  assert.equal(sig(hardware(IPHONE, obs({ 'cpu.timer_resolution_ms': 0.1 }), [], null), 'timer').status, 'warn')
})

test('benchmark medians are averaged per name and version over the runs', () => {
  const b = (m) => ({ benchmarks: [{ name: 'cpu.sort', version: 1, stats: { median: m }, correct: true, stability: 'stable' }] })
  assert.deepEqual(benchAverages([b(10), b(20), b(30)]), [{ name: 'cpu.sort', version: 1, median: 20 }])
})
