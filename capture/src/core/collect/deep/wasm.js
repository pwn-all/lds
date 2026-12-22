// WebAssembly proposals the engine validates: small modules built byte by byte (validate() compiles nothing, no CSP applies).
import { tryv } from './util.js'

const leb = (n) => {
  const o = []
  do {
    let b = n & 0x7f
    n >>>= 7
    if (n) b |= 0x80
    o.push(b)
  } while (n)
  return o
}

const sec = (id, body) => [id, ...leb(body.length), ...body]

const vec = (items) => [...leb(items.length), ...items.flat()]

const WASM_HEAD = [0, 97, 115, 109, 1, 0, 0, 0]

const I32 = 0x7f,
  I64 = 0x7e,
  F32 = 0x7d

const simd = (op) => [0xfd, ...leb(op)]

function wasmModule(types, funcs, extra = {}) {
  // types: [[params],[results]]; funcs: [name, typeIndex, bodyBytes]
  const t = sec(1, vec(types.map(([p, r]) => [0x60, ...vec(p.map((x) => [x])), ...vec(r.map((x) => [x]))])))
  const f = sec(3, vec(funcs.map(([, ti]) => leb(ti))))
  const e = sec(7, vec(funcs.map(([name], i) => [...leb(name.length), ...[...name].map((c) => c.charCodeAt(0)), 0, ...leb(i)])))
  const c = sec(
    10,
    vec(
      funcs.map(([, , body]) => {
        const b = [0, ...body, 0x0b]
        return [...leb(b.length), ...b]
      }),
    ),
  )
  return new Uint8Array([...WASM_HEAD, ...t, ...f, ...(extra.memory || []), ...(extra.tag || []), ...(extra.global || []), ...e, ...c])
}

const G = (i) => [0x20, i]

function relaxedModule() {
  const f32splat = simd(0x13),
    i8splat = simd(0x0f),
    i16splat = simd(0x10)
  const types = [
    [[F32, F32, F32], [F32]],
    [[F32], [I32]],
    [[I32, I32], [I32]],
    [[F32, F32], [F32]],
    [[I32, I32, I32], [I32]],
  ]
  return wasmModule(types, [
    ['madd', 0, [...G(0), ...f32splat, ...G(1), ...f32splat, ...G(2), ...f32splat, ...simd(0x105), ...simd(0x1f), 0]],
    ['nmadd', 0, [...G(0), ...f32splat, ...G(1), ...f32splat, ...G(2), ...f32splat, ...simd(0x106), ...simd(0x1f), 0]],
    ['trunc_s', 1, [...G(0), ...f32splat, ...simd(0x101), ...simd(0x1b), 0]],
    ['trunc_u', 1, [...G(0), ...f32splat, ...simd(0x102), ...simd(0x1b), 0]],
    ['swizzle', 2, [...G(0), ...i8splat, ...G(1), ...i8splat, ...simd(0x100), ...simd(0x16), 0]],
    ['min', 3, [...G(0), ...f32splat, ...G(1), ...f32splat, ...simd(0x10d), ...simd(0x1f), 0]],
    ['max', 3, [...G(0), ...f32splat, ...G(1), ...f32splat, ...simd(0x10e), ...simd(0x1f), 0]],
    ['q15mulr', 2, [...G(0), ...i16splat, ...G(1), ...i16splat, ...simd(0x111), ...simd(0x18), 0]],
    ['laneselect8', 4, [...G(0), ...i8splat, ...G(1), ...i8splat, ...G(2), ...i8splat, ...simd(0x109), ...simd(0x16), 0]],
    ['laneselect16', 4, [...G(0), ...i16splat, ...G(1), ...i16splat, ...G(2), ...i16splat, ...simd(0x10a), ...simd(0x19), 0]],
    ['dot', 2, [...G(0), ...i8splat, ...G(1), ...i8splat, ...simd(0x112), ...simd(0x18), 0]],
  ])
}

const FEATURE_MODULES = {
  tail_call: () => wasmModule([[[], []]], [['f', 0, [0x12, 0]]]),
  exceptions_legacy: () => new Uint8Array([...WASM_HEAD, ...sec(1, vec([[0x60, 0, 0]])), ...sec(13, vec([[0, 0]]))]),
  exnref_try_table: () => wasmModule([[[], []]], [['f', 0, [0x1f, 0x40, 0, 0x0b]]]),
  gc_struct: () => new Uint8Array([...WASM_HEAD, ...sec(1, vec([[0x5f, 0]]))]),
  typed_func_refs: () => wasmModule([[[], []]], [['f', 0, [0xd0, 0, 0x1a]]]),
  memory64: () => new Uint8Array([...WASM_HEAD, ...sec(5, vec([[0x04, 0]]))]),
  multi_memory: () =>
    new Uint8Array([
      ...WASM_HEAD,
      ...sec(
        5,
        vec([
          [0, 0],
          [0, 0],
        ]),
      ),
    ]),
  extended_const: () => new Uint8Array([...WASM_HEAD, ...sec(6, vec([[I32, 0, 0x41, 1, 0x41, 2, 0x6a, 0x0b]]))]),
  wide_arithmetic: () =>
    wasmModule(
      [
        [
          [I64, I64, I64, I64],
          [I64, I64],
        ],
      ],
      [['f', 0, [...G(0), ...G(1), ...G(2), ...G(3), 0xfc, 0x13]]],
    ),
  simd: () => wasmModule([[[], [I32]]], [['f', 0, [0x41, 0, ...simd(0x11), ...simd(0x1b), 0]]]),
  relaxed_simd: relaxedModule,
  sat_float: () => wasmModule([[[F32], [I32]]], [['f', 0, [...G(0), 0xfc, 0]]]),
  sign_ext: () => wasmModule([[[I32], [I32]]], [['f', 0, [...G(0), 0xc0]]]),
  bulk_memory: () => wasmModule([[[], []]], [['f', 0, [0x41, 0, 0x41, 0, 0x41, 0, 0xfc, 0x0b, 0]]], { memory: sec(5, vec([[0, 1]])) }),
  multi_value: () => wasmModule([[[], [I32, I32]]], [['f', 0, [0x41, 0, 0x41, 0]]]),
  shared_memory: () => new Uint8Array([...WASM_HEAD, ...sec(5, vec([[0x03, 1, 1]]))]),
}

/** Which proposals WebAssembly.validate() accepts, and the names on WebAssembly: the engine's release. */
export function wasmFeatures() {
  if (typeof WebAssembly !== 'object') return undefined
  const out = { features: {}, names: {} }
  for (const [k, make] of Object.entries(FEATURE_MODULES)) out.features[k] = tryv(() => WebAssembly.validate(make()))
  for (const k of [
    'WebAssembly',
    'WebAssembly.Memory.prototype',
    'WebAssembly.Table.prototype',
    'WebAssembly.Global.prototype',
    'WebAssembly.Module',
    'WebAssembly.Instance.prototype',
  ]) {
    out.names[k] = tryv(() =>
      Object.getOwnPropertyNames(
        k
          .split('.')
          .slice(1)
          .reduce((o, p) => o[p], WebAssembly),
      ).sort(),
    )
  }
  return out
}
