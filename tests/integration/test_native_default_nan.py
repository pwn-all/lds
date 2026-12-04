"""The default NaN of an ARM CPU in the LDS Chromium build (patch 0036, --lds-arm-default-nan, feature default_nan).

x86 arithmetic makes a NaN with the sign bit set (Infinity - Infinity, 0 * Infinity, sqrt(-Infinity)), ARM's has it
clear; V8 runs a page's arithmetic on this CPU, so the bytes of a float typed array or DataView show the CPU
(a page's architecture probe: the high byte of a float32 NaN, 255 on x86, 127 on ARM). With the switch every V8 store
of a Number into a Float16Array, Float32Array, Float64Array or DataView writes ARM's NaN for exactly x86's: the
interpreter's and baseline code's builtins (CSA, Torque), Maglev and Turbofan code (each forced with natives syntax and
checked with %GetOptimizationStatus), the runtime (fill, set, from, of, the constructors), in pages and workers.
Other values, and NaN itself, are stored as before.

The limits it has (default_nan): a NaN whose bits the page wrote itself with the sign bit set is stored with
it clear when copied (an ARM CPU keeps it), and a generated NaN the page negated is stored positive in every tier (an
ARM CPU stores it negative). WebAssembly's own float stores are not changed. Needs a build installed by
native/chromium/build.sh (LDS_NATIVE_CHROME selects it).
"""

import json
import platform

import pytest

from tests.integration.test_native_switches import FEATURES, evaluate, needs, port  # noqa: F401 (fixture)

pytestmark = [pytest.mark.chromium, pytest.mark.skipif(not FEATURES, reason="no LDS Chromium build")]

SWITCH = "--lds-arm-default-nan"
NATIVES = "--js-flags=--allow-natives-syntax"
TIERS = ("ignition", "sparkplug", "maglev", "turbofan")
# Each probe: the body of a function (hex, x), called with x = Infinity, returning what it stored (hex bytes of the
# little-endian view, the DataView's own order) or a byte. Expected: (an ARM device's, this x86 host's own).
PROBES: dict[str, tuple[str, object, object]] = {
    "nan_high_byte": ("const f = new Float32Array(1), u = new Uint8Array(f.buffer); f[0] = x; f[0] = f[0] - f[0];"
                      " return u[3];", 127, 255),
    "f16": ("const f = new Float16Array(1); f[0] = x - x; return hex(f);", "007e", "00fe"),
    "f32": ("const f = new Float32Array(1); f[0] = x - x; return hex(f);", "0000c07f", "0000c0ff"),
    "f64": ("const f = new Float64Array(1); f[0] = x - x; return hex(f);", "000000000000f87f", "000000000000f8ff"),
    "f64_mul": ("const f = new Float64Array(1); f[0] = 0 * x; return hex(f);", "000000000000f87f",
                "000000000000f8ff"),
    "f64_sqrt": ("const f = new Float64Array(1); f[0] = Math.sqrt(-x); return hex(f);", "000000000000f87f",
                 "000000000000f8ff"),
    "dv16le": ("const d = new DataView(new ArrayBuffer(2)); d.setFloat16(0, x - x, true); return hex(d);", "007e",
               "00fe"),
    "dv16be": ("const d = new DataView(new ArrayBuffer(2)); d.setFloat16(0, x - x); return hex(d);", "7e00", "fe00"),
    "dv32le": ("const d = new DataView(new ArrayBuffer(4)); d.setFloat32(0, x - x, true); return hex(d);",
               "0000c07f", "0000c0ff"),
    "dv32be": ("const d = new DataView(new ArrayBuffer(4)); d.setFloat32(0, x - x); return hex(d);", "7fc00000",
               "ffc00000"),
    "dv64le": ("const d = new DataView(new ArrayBuffer(8)); d.setFloat64(0, x - x, true); return hex(d);",
               "000000000000f87f", "000000000000f8ff"),
    "dv64be": ("const d = new DataView(new ArrayBuffer(8)); d.setFloat64(0, x - x); return hex(d);",
               "7ff8000000000000", "fff8000000000000"),
    "fill": ("const f = new Float32Array(1); f.fill(x - x); return hex(f);", "0000c07f", "0000c0ff"),
    # from a JS array: V8's C++ runtime stores a NaN into a double array as its own (positive) NaN, its builtins and
    # JIT code keep the sign, so without the switch the bytes depend on the tier (None: not checked there)
    "set": ("const f = new Float64Array(1); f.set([x - x]); return hex(f);", "000000000000f87f", None),
    "from": ("return hex(Float32Array.from([x - x]));", "0000c07f", None),
    "ctor": ("return hex(new Float32Array([x - x, 1]));", "0000c07f0000803f", None),
    "of": ("return hex(Float64Array.of(x - x));", "000000000000f87f", "000000000000f8ff"),
    "map": ("return hex(new Float32Array(1).map(() => x - x));", "0000c07f", "0000c0ff"),
    "with": ("return hex(new Float64Array(1).with(0, x - x));", "000000000000f87f", "000000000000f8ff"),
    # stored as before with the switch: NaN itself (positive in V8), -0, -Infinity, a finite number
    "literal": ("const f = new Float32Array(1); f[0] = NaN; return hex(f);", "0000c07f", "0000c07f"),
    "minus_zero": ("const f = new Float64Array(1); f[0] = -0; return hex(f);", "0000000000000080",
                   "0000000000000080"),
    "minus_inf": ("const f = new Float32Array(1); f[0] = -x; return hex(f);", "000080ff", "000080ff"),
    "one_third": ("const f = new Float64Array(1); f[0] = 1 / 3; return hex(f);", "555555555555d53f",
                  "555555555555d53f"),
    # the limits: x86's NaN written by its bits and copied; ARM keeps the sign, the switch clears it. A generated NaN
    # negated: negative on ARM, positive here in every tier (Ignition's Negate is Float64Neg too), which the switch
    # leaves (checked without it on the deployed build)
    "copied_bits": ("const s = new Float32Array(new Uint32Array([0xffc00000]).buffer), f = new Float32Array(1);"
                    " f[0] = s[0]; return hex(f);", "0000c0ff", "0000c0ff"),
    "negated": ("const f = new Float64Array(1); f[0] = -(x - x); return hex(f);", "000000000000f8ff",
                "000000000000f87f"),
}  # fmt: skip
WITH_SWITCH = {name: arm for name, (_body, arm, _x86) in PROBES.items()} | {
    "copied_bits": "0000c07f", "negated": "000000000000f87f"}  # fmt: skip

RUN = r"""(async ([probes, tiers]) => {
  const hex = (v) => [...new Uint8Array(v.buffer, v.byteOffset, v.byteLength)]
    .map((b) => b.toString(16).padStart(2, '0')).join('');
  const id = (v) => v;  // the probe's "hex": the bytes are read outside the forced code, which would inline hex
  const out = {};
  for (const [name, body] of Object.entries(probes)) {
    out[name] = {};
    for (const tier of tiers) {
      // a source of its own per tier: V8 caches new Function by source, and code and %NeverOptimizeFunction belong to
      // the shared function
      const f = new Function('hex', 'x', `/* ${tier} */ ${body}`);
      if (tier === 'ignition') %NeverOptimizeFunction(f);
      if (tier === 'sparkplug') %CompileBaseline(f);
      if (tier === 'maglev' || tier === 'turbofan') {
        %PrepareFunctionForOptimization(f); f(id, Infinity); f(id, Infinity);
        if (tier === 'maglev') %OptimizeMaglevOnNextCall(f); else %OptimizeFunctionOnNextCall(f);
      }
      const v = f(id, Infinity), status = %GetOptimizationStatus(f);
      out[name][tier] = [typeof v === 'number' ? v : hex(v), status];
    }
  }
  return out;
})"""
WORKER = r"""(async () => {
  const src = 'const f = new Float32Array(1), u = new Uint8Array(f.buffer); f[0] = Infinity; f[0] = f[0] - f[0];'
    + 'postMessage(u[3]);';
  const w = new Worker(URL.createObjectURL(new Blob([src], {type: 'text/javascript'})));
  return await new Promise((resolve) => { w.onmessage = (e) => resolve(e.data); });
})()"""
# the status bit each forced tier shows (V8's OptimizationStatus, src/runtime/runtime.h)
TIER_BIT = {"ignition": 1 << 6, "sparkplug": 1 << 14, "maglev": 1 << 4, "turbofan": 1 << 5}


async def _run(port: int, *switches: str) -> dict[str, dict[str, list]]:  # noqa: F811
    probes = {name: body for name, (body, _arm, _x86) in PROBES.items()}
    return await evaluate(port, f"{RUN}({json.dumps([probes, TIERS])})", NATIVES, *switches)


def _check(got: dict[str, dict[str, list]], want: dict[str, object]) -> None:
    for name, tiers in got.items():
        for tier, (value, status) in tiers.items():
            assert status & TIER_BIT[tier], (name, tier, status)  # the function ran in that tier
            assert want[name] is None or value == want[name], (name, tier, value, want[name])


# an arm64 host (an Apple Silicon Mac) is an ARM CPU: its bytes are an ARM device's with or without the switch
ARM_HOST = platform.machine().lower() in ("arm64", "aarch64")
ARM = {name: arm for name, (_body, arm, _x86) in PROBES.items()}


async def test_every_v8_store_of_a_generated_nan_writes_arms(port):  # noqa: F811
    needs("default_nan")
    if ARM_HOST:
        pytest.skip("an arm64 host is ARM: LDS passes no --lds-arm-default-nan there (emulation.ARM_HOST)")
    _check(await _run(port, SWITCH), WITH_SWITCH)


async def test_without_the_switch_the_bytes_are_this_x86_hosts(port):  # noqa: F811
    needs("default_nan")
    _check(await _run(port), ARM if ARM_HOST else {name: x86 for name, (_body, _arm, x86) in PROBES.items()})


async def test_workers_get_it_too(port):  # noqa: F811
    needs("default_nan")
    assert await evaluate(port, WORKER, SWITCH) == 127
    assert await evaluate(port, WORKER) == (127 if ARM_HOST else 255)
