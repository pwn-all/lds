// Where WebAssembly leaves the result to the processor: relaxed SIMD at edge inputs and the default NaN's bits (an ARM and
// an x86 processor answer differently). A worker of its own: the capture server sends this file with a CSP that allows
// WebAssembly, so the page's own CSP need not. Collector 1.19.0, cpu.instruction_set. Copied as it is to the build.
const RELAXED = 'AGFzbQEAAAABBAFgAAADAgEABQMBAAEHCQIBbQIAAWYAAArQAgHNAgBBAEEA/QAEAEEA/QAEEEEA/QAEIP2FAv0LBIACQQBBAP0ABABBAP0ABBBBAP0ABCD9hgL9CwSQAkEAQQD9AAQAQQD9AAQQQQD9AAQg/YcC/QsEoAJBAEEA/QAEMEEA/QAEQP2SAv0LBLACQQBBAP0ABDBBAP0ABEBBAP0ABFD9kwL9CwTAAkEAQQD9AAQwQQD9AARA/YAC/QsE0AJBAEEA/QAEYP2BAv0LBOACQQBBAP0ABGD9ggL9CwTwAkEAQQD9AARg/YMC/QsEgANBAEEA/QAEMEEA/QAEQEEA/QAEoAH9iQL9CwSQA0EAQQD9AAQwQQD9AARAQQD9AASgAf2LAv0LBKADQQBBAP0ABJABQQD9AAQA/Y0C/QsEsANBAEEA/QAEAEEA/QAEkAH9jgL9CwTAA0EAQQD9AARwQQD9AASAAf2RAv0LBNADCw=='
const NAN = 'AGFzbQEAAAABBAFgAAADAgEABQMBAAEHCQIBbQIAAWYAAApDAUEAQQBBACoCAEEAKgIAlTgCgAJBAEEAKgIEQQAqAgSTOAKEAkEAQQAqAgiROAKIAkEAQQAqAgRBACoCAJQ4AowCCw=='
const NAMES = ['f32_madd', 'f32_nmadd', 'f64_madd', 'dot_i16', 'dot_add_i32', 'swizzle', 'trunc_s', 'trunc_u', 'trunc_f64_s', 'laneselect_i8', 'laneselect_i32', 'min', 'max', 'q15mulr']
const bytes = (b64) => Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))
const hex = (u8) => [...u8].map((v) => v.toString(16).padStart(2, '0')).join('')
async function read() {
  const out = {}
  try {
    const i = (await WebAssembly.instantiate(bytes(NAN))).instance.exports
    const f = new Float32Array(i.m.buffer)
    f.set([0, Infinity, -1])
    i.f()
    out.nan = [...new Uint32Array(i.m.buffer, 256, 4)].map((v) => v.toString(16)) // 0/0, inf-inf, sqrt(-1), inf*0
  } catch (e) { out.nan_error = String(e).slice(0, 200) }
  try {
    if (!WebAssembly.validate(bytes(RELAXED))) return { ...out, relaxed: null }
    const i = (await WebAssembly.instantiate(bytes(RELAXED))).instance.exports
    const B = i.m.buffer
    new Float32Array(B, 0, 12).set([0.1, 1.1, 16777217, -3.3, 10, 1.1, 0.3, 3.3, -1, -1.21, 1, 10.89])
    new Int8Array(B, 48, 16).set([127, 127, -128, -128, 1, 2, 3, 4, 100, 100, -100, -100, 5, 6, 7, 8])
    new Uint8Array(B, 64, 16).set([255, 255, 255, 255, 127, 127, 17, 0x85, 200, 200, 200, 200, 1, 31, 64, 15])
    new Int32Array(B, 80, 4).set([1, 2, 3, 4])
    new Float32Array(B, 96, 4).set([NaN, 3e9, -5, 1e20])
    new Int16Array(B, 112, 16).set([-32768, -32768, 12345, 1, 2, 3, 4, 5, -32768, 32767, 23456, 1, 2, 3, 4, 5])
    new Float32Array(B, 144, 4).set([NaN, -0, 0, NaN])
    new Uint8Array(B, 160, 16).set([0x80, 0x7f, 0x0f, 0xf0, 0xff, 0, 1, 0xfe, 0x80, 0x80, 0x7f, 0x7f, 0xaa, 0x55, 0xcc, 0x33])
    i.f()
    out.relaxed = Object.fromEntries(NAMES.map((n, k) => [n, hex(new Uint8Array(B, 256 + 16 * k, 16))]))
  } catch (e) { out.relaxed_error = String(e).slice(0, 200) }
  return out
}
self.onmessage = () => read().then((r) => self.postMessage(r), (e) => self.postMessage({ error: String(e) }))
