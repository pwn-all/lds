// CPU benchmarks: main thread only (the thread DevTools CPU throttling slows). Work per sample is fixed per version.
import { wall } from './runner'
import type { BenchDef } from './runner'

const INT_N = 8_000_000
const INT_EXPECTED = 3485664492 // for INT_N; cross-checked with an independent Python implementation
// Only int32 ops in the loop: v1's `(imul + i) | 0` ran 3.3x slower in V8's Maglev/Turbofan-OSR code than in Turbolev,
// so the result depended on the browser's JIT configuration instead of the CPU.
export function intArith(n: number): number {
  let x = 0x9e3779b9 | 0
  let h = 0x811c9dc5 | 0
  for (let i = 0; i < n; i++) {
    x ^= x << 13
    x ^= x >>> 17
    x ^= x << 5
    h = Math.imul(h ^ x, 0x01000193)
  }
  return h >>> 0
}

const FLOAT_N = 30_000_000
function leibniz(n: number): number {
  let s = 0
  for (let k = 0; k < n; k++) s += (k & 1 ? -4 : 4) / (2 * k + 1)
  return s
}

const MAT = 128
const MAT_REPS = 20
function matrices(): [Float64Array, Float64Array, Float64Array] {
  const a = new Float64Array(MAT * MAT)
  const b = new Float64Array(MAT * MAT)
  for (let i = 0; i < a.length; i++) {
    a[i] = ((i * 7919) % 1000) / 1000 - 0.5
    b[i] = ((i * 104729) % 1000) / 1000 - 0.5
  }
  return [a, b, new Float64Array(MAT * MAT)]
}
function matmul(a: Float64Array, b: Float64Array, c: Float64Array): void {
  for (let i = 0; i < MAT; i++) {
    for (let j = 0; j < MAT; j++) {
      let s = 0
      for (let k = 0; k < MAT; k++) s += a[i * MAT + k]! * b[k * MAT + j]!
      c[i * MAT + j] = s
    }
  }
}
/** Sum of all C entries computed independently: Σ_k colsum(A)_k · rowsum(B)_k. */
function matChecksum(a: Float64Array, b: Float64Array): number {
  let s = 0
  for (let k = 0; k < MAT; k++) {
    let col = 0
    let row = 0
    for (let i = 0; i < MAT; i++) {
      col += a[i * MAT + k]!
      row += b[k * MAT + i]!
    }
    s += col * row
  }
  return s
}

const TA_N = 1 << 22 // 4M floats
const TA_PASSES = 4
const TA_EXPECTED = TA_PASSES * (TA_N / 256) * 65536 // Σ (2·(i mod 256) + 1) per pass, exact by construction

const SORT_N = 200_000
const SORT_REPS = 6

const MEM_N = 1 << 24 // 64 MiB of Int32
const MEM_RANDOM_READS = 3_000_000
const MEM_PASSES = 3
const memFill = (i: number) => (i * 31) & 1023
function memArray(): Int32Array {
  const a = new Int32Array(MEM_N)
  for (let i = 0; i < MEM_N; i++) a[i] = memFill(i)
  return a
}
// The xorshift index walk is written out in both loops so the timed one has no call per read.
function randomExpected(): number {
  let x = 0x1234567
  let s = 0
  for (let i = 0; i < MEM_RANDOM_READS; i++) {
    x ^= x << 13
    x ^= x >>> 17
    x ^= x << 5
    s += memFill(x & (MEM_N - 1))
  }
  return s
}
function randomReads(a: Int32Array): number {
  let x = 0x1234567
  let s = 0
  for (let i = 0; i < MEM_RANDOM_READS; i++) {
    x ^= x << 13
    x ^= x >>> 17
    x ^= x << 5
    s += a[x & (MEM_N - 1)]!
  }
  return s
}

export const CPU: BenchDef[] = [
  {
    name: 'cpu.int_arith', version: 2, warmup: 5, samples: 40,
    description: `${INT_N / 1e6}M rounds of 32-bit xorshift + multiply hashing; checksum known for the seed`,
    prepare: () => ({
      expected: INT_EXPECTED,
      iterate: () => {
        const [ms, h] = wall(() => intArith(INT_N))
        return { ms, ok: h === INT_EXPECTED, actual: h }
      },
    }),
  },
  {
    name: 'cpu.float_arith', version: 1, warmup: 5, samples: 40,
    description: `Leibniz series for π, ${FLOAT_N / 1e6}M float64 divisions; compared with Math.PI`,
    prepare: () => ({
      expected: Math.PI,
      iterate: () => {
        const [ms, s] = wall(() => leibniz(FLOAT_N))
        return { ms, ok: Math.abs(s - Math.PI) < 2 / FLOAT_N, actual: s }
      },
    }),
  },
  {
    name: 'cpu.matmul', version: 1, warmup: 5, samples: 40,
    description: `${MAT_REPS} × Float64 ${MAT}×${MAT} matrix multiply; verified against an independent row/column checksum`,
    prepare: () => {
      const [a, b, c] = matrices()
      const expected = matChecksum(a, b)
      return {
        expected,
        iterate: () => {
          const [ms] = wall(() => {
            for (let r = 0; r < MAT_REPS; r++) matmul(a, b, c)
          })
          let sum = 0
          for (const v of c) sum += v
          return { ms, ok: Math.abs(sum - expected) <= 1e-9 * Math.max(1, Math.abs(expected)), actual: sum }
        },
      }
    },
  },
  {
    name: 'cpu.typed_array', version: 1, warmup: 5, samples: 40,
    description: `${TA_PASSES} × Float32Array map (2x+1) and reduce over ${TA_N >> 20}M elements; exact expected sum`,
    prepare: () => {
      const src = new Float32Array(TA_N)
      const dst = new Float32Array(TA_N)
      for (let i = 0; i < TA_N; i++) src[i] = i & 255
      return {
        expected: TA_EXPECTED,
        iterate: () => {
          const [ms, sum] = wall(() => {
            let s = 0
            for (let p = 0; p < TA_PASSES; p++) {
              for (let i = 0; i < TA_N; i++) dst[i] = src[i]! * 2 + 1
              for (let i = 0; i < TA_N; i++) s += dst[i]!
            }
            return s
          })
          return { ms, ok: sum === TA_EXPECTED, actual: sum }
        },
      }
    },
  },
  {
    name: 'cpu.sort', version: 1, warmup: 5, samples: 40,
    description: `${SORT_REPS} × sort ${SORT_N / 1000}k seeded Uint32 values; verified monotonic with an unchanged checksum`,
    prepare: () => {
      const src = new Uint32Array(SORT_N)
      let x = 0x2545f491
      let expected = 0
      for (let i = 0; i < SORT_N; i++) {
        x ^= x << 13
        x ^= x >>> 17
        x ^= x << 5
        src[i] = x >>> 0
        expected += x >>> 0
      }
      const work = new Uint32Array(SORT_N)
      return {
        expected,
        iterate: () => {
          const [ms] = wall(() => {
            for (let r = 0; r < SORT_REPS; r++) {
              work.set(src)
              work.sort()
            }
          })
          let sum = work[0]!
          let mono = true
          for (let i = 1; i < SORT_N; i++) {
            if (work[i]! < work[i - 1]!) mono = false
            sum += work[i]!
          }
          return { ms, ok: mono && sum === expected, actual: mono ? sum : 'not sorted' }
        },
      }
    },
  },
  {
    name: 'cpu.memory_seq', version: 1, warmup: 3, samples: 30,
    description: `${MEM_PASSES} × sequential reads over a 64 MiB Int32Array; checksum by construction`,
    prepare: () => {
      const a = memArray()
      const expected = MEM_PASSES * (MEM_N / 1024) * ((1023 * 1024) / 2)
      return {
        expected,
        iterate: () => {
          const [ms, s] = wall(() => {
            let s = 0
            for (let p = 0; p < MEM_PASSES; p++) for (let i = 0; i < MEM_N; i++) s += a[i]!
            return s
          })
          return { ms, ok: s === expected, actual: s }
        },
      }
    },
  },
  {
    name: 'cpu.memory_random', version: 1, warmup: 3, samples: 30,
    description: `${MEM_RANDOM_READS / 1e6}M random-index reads from a 64 MiB Int32Array; checksum computed without the array`,
    prepare: () => {
      const a = memArray()
      const expected = randomExpected()
      return {
        expected,
        iterate: () => {
          const [ms, s] = wall(() => randomReads(a))
          return { ms, ok: s === expected, actual: s }
        },
      }
    },
  },
]
