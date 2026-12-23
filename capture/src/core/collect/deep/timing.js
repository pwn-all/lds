// Clocks, timers and frames as distributions: every reading, not a median.
/** Frame pacing: raw requestAnimationFrame timestamps and callback lateness, and the rate from the whole span (a median of
 *  intervals read on a 1 ms timer gives 58.8 Hz on a 60 Hz iPhone). */
export async function framePacing(frames = 90) {
  const ts = [],
    late = []
  const t0 = performance.now()
  let next = 0
  let timer
  await new Promise((done) => {
    const f = (t) => {
      ts.push(t)
      late.push(Math.round((performance.now() - t) * 100) / 100)
      if (ts.length <= frames) next = requestAnimationFrame(f)
      else done()
    }
    next = requestAnimationFrame(f)
    timer = setTimeout(done, 4000)
  })
  clearTimeout(timer)
  if (ts.length <= frames) cancelAnimationFrame(next) // a hidden page gets no frames: what there is stays as it is
  if (ts.length < 6) return { complete: false, frames: ts.length, ms: Math.round(performance.now() - t0) }
  const dt = ts.slice(1).map((t, i) => Math.round((t - ts[i]) * 1000) / 1000)
  const steady = dt.slice(2) // the first callbacks can come mid-frame
  const median = [...steady].sort((a, b) => a - b)[steady.length >> 1]
  const span = ts[ts.length - 1] - ts[2]
  let slots = steady.length
  let period = median || 16.7
  for (let i = 0; i < 4; i++) {
    slots = steady.reduce((s, d) => s + Math.round(d / period), 0) || steady.length // a dropped frame counts as the slots it took
    period = span / slots
  }
  return { hz: Math.round((slots * 1e6) / span) / 1000, hz_median: Math.round(1e4 / median) / 10, complete: ts.length > frames, dt, late }
}

/** Timer behaviour as distributions: performance.now() steps, setTimeout lateness per delay (Windows' 15.6 ms tick, WebKit's and
 *  Gecko's clamps, coalescing), MessageChannel latency. */
export async function timers() {
  const q = (a) => {
    const s = [...a].sort((x, y) => x - y)
    return [0, 0.05, 0.25, 0.5, 0.75, 0.95, 1].map((p) => Math.round(s[Math.min(s.length - 1, Math.floor(p * s.length))] * 1000) / 1000)
  }
  const steps = {}
  let last = performance.now()
  const end = last + 25
  while (last < end) {
    const t = performance.now()
    if (t !== last) {
      const k = (Math.round((t - last) * 1000) / 1000).toString()
      steps[k] = (steps[k] || 0) + 1
      last = t
    }
  }
  const frac = {}
  for (let i = 0; i < 200; i++) {
    const k = (Math.round((performance.now() % 1) * 1000) / 1000).toString()
    frac[k] = (frac[k] || 0) + 1
  }
  const timeouts = {}
  await new Promise((r) => {
    const c = new MessageChannel()
    c.port1.onmessage = () => {
      c.port1.close()
      r()
    }
    c.port2.postMessage(0)
  }) // a fresh task: timers nest from level 0, so the first delays show the clamp's level
  const t00 = performance.now()
  for (const d of [0, 1, 2, 4, 5, 8, 10, 15, 16, 20, 33]) {
    const n = 24
    const a = (timeouts[d] = [])
    for (let i = 0; i < n && performance.now() - t00 < 6000; i++) {
      const t = performance.now()
      await new Promise((r) => setTimeout(r, d))
      a.push(Math.round((performance.now() - t) * 100) / 100)
    }
  }
  const ch = new MessageChannel()
  const hops = []
  for (let i = 0; i < 300; i++) {
    const t = performance.now()
    await new Promise((r) => {
      ch.port1.onmessage = r
      ch.port2.postMessage(0)
    })
    hops.push(performance.now() - t)
  }
  ch.port1.close()
  return {
    steps,
    fractions: Object.keys(frac).length,
    origin_fraction: performance.timeOrigin % 1,
    timeouts,
    message_quantiles: q(hops),
    date_step: (() => {
      const a = Date.now()
      let b = a
      while (b === a) b = Date.now()
      return b - a
    })(),
  }
}
