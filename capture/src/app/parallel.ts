// How many cores the page really gets: the same integer loop in one worker, then in 2 × hardwareConcurrency workers
// at once. The speed-up says how many run in parallel; a hardwareConcurrency far above it (a changed value, a small VM)
// or far below it (an identity that claims a phone's 8 cores on a 32-core host) does not fit.

export interface Parallel {
  hardwareConcurrency: number
  workers: number
  /** one worker's time for the loop, ms */
  single: number
  /** wall time of all workers running the loop at once, ms */
  together: number
  /** workers × single / together: how many ran in parallel */
  speedup: number
}

// a worker: counts a loop on "go" and answers its time; plain code in a blob (CSP: worker-src blob:)
const WORKER = `onmessage = (e) => {
  const n = e.data, t0 = performance.now(); let x = 0
  for (let i = 0; i < n; i++) x = (x + Math.imul(i, 2654435761)) | 0
  postMessage([performance.now() - t0, x])
}`

function run(workers: Worker[], n: number): Promise<number> {
  return new Promise((resolve, reject) => {
    let left = workers.length
    const t0 = performance.now()
    setTimeout(() => reject(new Error('a worker did not answer')), 20000)
    for (const w of workers) {
      w.onmessage = () => --left === 0 && resolve(performance.now() - t0)
      w.onerror = (e) => reject(new Error(e.message || 'worker failed'))
      w.postMessage(n)
    }
  })
}

export async function measureParallel(): Promise<Parallel | null> {
  const hc = navigator.hardwareConcurrency || 0
  if (!hc || typeof Worker !== 'function') return null
  const url = URL.createObjectURL(new Blob([WORKER], { type: 'text/javascript' }))
  const k = Math.min(2 * hc, 32)
  const pool: Worker[] = []
  try {
    while (pool.length < k) pool.push(new Worker(url))
    await run(pool, 1e5) // start and warm up every worker (its JIT) before timing
    let n = 2e6
    let single = await run(pool.slice(0, 1), n)
    while (single < 120 && n < 4e9) { // ~120 ms of work: well above Safari's 1 ms timer
      n *= 2
      single = await run(pool.slice(0, 1), n)
    }
    single = Math.min(single, await run(pool.slice(0, 1), n))
    const together = await run(pool, n)
    return { hardwareConcurrency: hc, workers: k, single, together, speedup: (k * single) / together }
  } catch {
    return null
  } finally {
    for (const w of pool) w.terminate()
    URL.revokeObjectURL(url)
  }
}
