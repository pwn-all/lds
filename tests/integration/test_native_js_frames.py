"""ARM64's JS frame sizes on x86-64 in the LDS Chromium build (patch 0115, --js-flags=--lds-arm64-frames, feature
arm64_frames).

V8 on ARM64 keeps the stack pointer 16-byte aligned: the receiver with the arguments is padded to an even slot count,
and so is each frame (the interpreter's and Sparkplug's register file, Maglev's stack slots, Turbofan's frame). x86-64
pads nothing, so a recursion went deeper there by a factor that depends on the function and its tier (a fingerprinting
script's warmed-up recursion 6 slots a frame where ARM64 takes 8, the capture page's cold probe 10 for 12) and no one
--stack-size gave an ARM device's depths. With the flag each x86-64 frame takes ARM64's slots.

Each tier is pinned by V8's own flags (the others off) and forced with natives syntax; a frame's size is the stack
difference of two --stack-size values over the depth difference. Needs a build installed by native/chromium/build.sh
(LDS_NATIVE_CHROME selects it).
"""

import platform

import pytest

from tests.integration.test_native_switches import FEATURES, evaluate, needs, port  # noqa: F401 (fixture)

pytestmark = [pytest.mark.chromium, pytest.mark.skipif(not FEATURES, reason="no LDS Chromium build")]

ARM_HOST = platform.machine().lower() in ("arm64", "aarch64")
# V8's flags that keep a function in one tier, and the natives that put it there
TIERS = {
    "ignition": ("--no-sparkplug --no-maglev --no-turbofan", "%NeverOptimizeFunction(f);"),
    "sparkplug": ("--no-maglev --no-turbofan", "%CompileBaseline(f);"),
    "maglev": ("--no-turbofan", "%PrepareFunctionForOptimization(f); f(); %OptimizeMaglevOnNextCall(f); f();"),
    "turbofan": ("--no-maglev", "%PrepareFunctionForOptimization(f); f(); %OptimizeFunctionOnNextCall(f); f();"),
}
PARAMS = (0, 1, 2, 3)
SIZES = (600, 800)  # KB
RUN = """(() => {
  const out = {};
  for (const n of %s) {
    const p = ['a', 'b', 'c'].slice(0, n).join(', ');
    // a fingerprinting script's recursion with n parameters: the depth is the value, nothing outside the frame changes
    const f = new Function(`return function f(${p}) { try { return 1 + f(${p}); } catch (e) { return 1; } }`)();
    %s
    out[n] = [f(1, 2, 3), %%GetOptimizationStatus(f)];
  }
  return out;
})()"""
TIER_BIT = {"ignition": 1 << 6, "sparkplug": 1 << 14, "maglev": 1 << 4, "turbofan": 1 << 5}


async def frames(port: int, tier: str, frames_flag: bool) -> dict[int, int]:  # noqa: F811
    """{parameters: bytes of one frame with its receiver and arguments} of the recursion in `tier`."""
    flags, force = TIERS[tier]
    depths = []
    for kb in SIZES:
        js = f"--js-flags=--allow-natives-syntax --stack-size={kb} {flags}" + " --lds-arm64-frames" * frames_flag
        got = await evaluate(port, RUN % (list(PARAMS), force), js)
        for n, (_depth, status) in got.items():
            assert status & TIER_BIT[tier], (tier, n, status)  # it ran in that tier
        depths.append({int(n): depth for n, (depth, _status) in got.items()})
    return {n: round((SIZES[1] - SIZES[0]) * 1024 / (depths[1][n] - depths[0][n]) / 8) * 8 for n in PARAMS}


def arm64(tier: str, size: int, n: int) -> int:
    """An ARM64 frame's bytes from an x86-64 one's: its receiver and n arguments, and the frame itself (the
    interpreter's 8 fixed slots and register file; Maglev's and Turbofan's 5 fixed slots and stack slots), each
    rounded to an even slot count."""
    args = n + 1
    own = size // 8 - args
    if tier in ("ignition", "sparkplug"):
        own = 8 + (own - 8) + (own - 8) % 2
    else:
        own += own % 2
    return (own + args + args % 2) * 8


@pytest.mark.parametrize("tier", TIERS)
async def test_every_tiers_frame_takes_arm64s_slots(port, tier):  # noqa: F811
    needs("arm64_frames")
    if ARM_HOST:
        pytest.skip("an arm64 host's frames are ARM64's: LDS passes no --lds-arm64-frames there")
    own, padded = await frames(port, tier, False), await frames(port, tier, True)
    assert padded == {n: arm64(tier, size, n) for n, size in own.items()}, (tier, own, padded)
    assert any(padded[n] > own[n] for n in PARAMS)  # x86-64's own frames are smaller


@pytest.mark.parametrize("tier", TIERS)
async def test_an_arm64_hosts_frames_are_what_the_padding_models(port, tier):  # noqa: F811
    """The model the padding follows, on ARM64 itself: every frame with its arguments is an even slot count."""
    if not ARM_HOST:
        pytest.skip("checks the ARM64 frames themselves")
    for n, size in (await frames(port, tier, False)).items():
        assert size % 16 == 0, (tier, n, size)
