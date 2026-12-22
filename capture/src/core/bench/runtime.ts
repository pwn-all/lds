// JS runtime benchmarks on the main thread: allocation/closures, the event loop, timers, DOM layout, promises.
import { wall } from './runner'
import type { BenchDef } from './runner'

const OBJ_N = 2_000_000
const OBJ_BATCH = 10_000 // short-lived batches: young-generation GC only, which keeps samples steady
interface Item {
  id: number
  v: number
  tag: string
  next: Item | null
}
function jsObjects(): number {
  const scale = (k: number) => (o: Item) => o.v * k + o.tag.length
  const f = scale(3)
  let s = 0
  for (let b = 0; b < OBJ_N; b += OBJ_BATCH) {
    let head: Item | null = null
    for (let i = b; i < b + OBJ_BATCH; i++) head = { id: i, v: i & 255, tag: 'k' + (i & 15), next: head }
    for (let o: Item | null = head; o; o = o.next) s += f(o)
  }
  return s
}

const ROUND_TRIPS = 1000
function pingPong(n: number): Promise<number> {
  return new Promise((resolve) => {
    const ch = new MessageChannel()
    let count = 0
    ch.port2.onmessage = (e: MessageEvent<number>) => ch.port2.postMessage(e.data)
    ch.port1.onmessage = (e: MessageEvent<number>) => {
      if (e.data !== count) return resolve(-1) // out of order
      if (++count === n) {
        ch.port1.close()
        ch.port2.close()
        return resolve(count)
      }
      ch.port1.postMessage(count)
    }
    ch.port1.postMessage(0)
  })
}

const TIMER_BATCH = 10
async function timerBatch(): Promise<number[]> {
  const delays: number[] = []
  for (let i = 0; i < TIMER_BATCH; i++) {
    const t0 = performance.now()
    await new Promise((r) => setTimeout(r, 0))
    delays.push(performance.now() - t0)
  }
  return delays
}

const DOM_N = 2000
/** domRound did the work: every node, and their 2 px heights within 1 % (layout rounding: Chrome on real Android
 *  phones with a fractional CSS viewport laid them out 3995 of 4000 px high). */
export const domDone = (count: number, height: number) => count === DOM_N && Math.abs(height - DOM_N * 2) <= (DOM_N * 2) / 100
function domRound(): [number, number] {
  const box = document.createElement('div')
  box.style.position = 'absolute'
  box.style.left = '-10000px'
  box.style.top = '0'
  box.style.width = '200px'
  box.style.visibility = 'hidden'
  for (let i = 0; i < DOM_N; i++) {
    const d = document.createElement('div')
    d.style.height = '2px'
    d.textContent = String(i)
    box.appendChild(d)
  }
  document.body.appendChild(box)
  const res: [number, number] = [box.childElementCount, box.offsetHeight] // offsetHeight forces layout
  box.remove()
  return res
}

const AWAITS = 1_000_000
async function step(i: number): Promise<number> {
  return i
}
async function awaitChain(n: number): Promise<number> {
  let s = 0
  for (let i = 0; i < n; i++) s += await step(i)
  return s
}

export const RUNTIME: BenchDef[] = [
  {
    name: 'runtime.js_objects', version: 1, warmup: 5, samples: 40,
    description: `Allocate ${OBJ_N / 1e6}M linked objects in batches, walk each batch through a closure; checksum computed without objects`,
    prepare: () => {
      let expected = 0
      for (let i = 0; i < OBJ_N; i++) expected += 3 * (i & 255) + ((i & 15) < 10 ? 2 : 3)
      return {
        expected,
        iterate: () => {
          const [ms, s] = wall(jsObjects)
          return { ms, ok: s === expected, actual: s }
        },
      }
    },
  },
  {
    name: 'runtime.event_loop', version: 1, warmup: 5, samples: 40,
    description: `${ROUND_TRIPS} MessageChannel ping-pong round trips (ms per ${ROUND_TRIPS})`,
    prepare: () => ({
      expected: ROUND_TRIPS,
      iterate: async () => {
        const t0 = performance.now()
        const n = await pingPong(ROUND_TRIPS)
        return { ms: performance.now() - t0, ok: n === ROUND_TRIPS, actual: n }
      },
    }),
  },
  {
    name: 'runtime.timer_latency', version: 1, warmup: 3, samples: 40, averaged: true,
    description: `Mean actual delay of ${TIMER_BATCH} chained setTimeout(0) calls (browsers clamp nested timers to 4 ms)`,
    prepare: () => ({
      expected: TIMER_BATCH,
      iterate: async () => {
        const d = await timerBatch()
        return { ms: d.reduce((a, b) => a + b, 0) / d.length, ok: d.length === TIMER_BATCH && d.every((x) => x >= 0), actual: d.length }
      },
    }),
  },
  {
    name: 'runtime.dom', version: 1, warmup: 5, samples: 40,
    description: `Create ${DOM_N} nodes in a detached container, attach, force layout, measure, remove`,
    prepare: () => {
      const expected = [DOM_N, DOM_N * 2]
      return {
        expected,
        iterate: () => {
          const [ms, [count, height]] = wall(domRound)
          return { ms, ok: domDone(count, height), actual: [count, height] }
        },
      }
    },
  },
  {
    name: 'runtime.async', version: 1, warmup: 5, samples: 40,
    description: `A chain of ${AWAITS / 1e6}M awaited async calls`,
    prepare: () => {
      const expected = (AWAITS * (AWAITS - 1)) / 2
      return {
        expected,
        iterate: async () => {
          const t0 = performance.now()
          const s = await awaitChain(AWAITS)
          return { ms: performance.now() - t0, ok: s === expected, actual: s }
        },
      }
    },
  },
]
