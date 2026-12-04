// What WebGL and WebGPU the build shows in one launch context, by the capture page's own probes of the values Device
// Lab weighs a host GPU by: the browser manager runs it with each context's GPU probe (lds.runtime.browser.gpu.probe),
// so no Device Lab session has to record them. Keys as the snapshot's; a probe that read nothing
// is left out.
import { observe } from '../../../capture/src/core/collect/catalog'
import { probes } from '../../../capture/src/core/collect/gpu'

const KEYS = [
  'webgl.extensions', 'webgl2.extensions', 'webgl.limits', 'webgl2.limits', 'webgl.precision', 'webgl2.samples',
  'webgpu.available', 'webgl.computed_precision', 'webgl2.msaa_levels', 'webgpu.features', 'webgpu.limits',
  'webgpu.adapter',
] as const

async function run(): Promise<Record<string, unknown>> {
  const p = probes()
  const out: Record<string, unknown> = {}
  for (const k of KEYS) {
    const o = await observe('gpu', k, p[k])
    if (o.status === 'available') out[k] = o.value
  }
  return out
}

void run().then(
  (r) => console.log('LDS-GPU-CAPS' + JSON.stringify(r)),
  (e: unknown) => console.log('LDS-GPU-CAPS' + JSON.stringify({ error: String(e) })),
)
