"""Profile noise v2 over the platform modes in the LDS Chromium build.

The static noise of patch 0007 reads only the bitmap or the samples and the profile's key, so it lies over whatever
the engine computed. With a platform mode the engine computes the device class's output, not this machine's:

* offline audio (--lds-audio-arch=arm64, --lds-libm=bionic): without a seed the capture page's graph renders a
  Pixel 9a's samples bit for bit (its Device Lab hash); with the seed the samples are the reference model's noise over
  exactly those samples, and the low 8 bits cleared (audio.offline_render_masked) give the same hash as without noise;
* canvas drawn on the CPU (--lds-raster-arch): the export is the model's noise over the getImageData raster; in arm64
  mode the raster, and so the noised export, stays the same when this host's own code-path choice changes
  (--disable-skia-runtime-opts), and two x86 classes (x64-ml3 and x64-ml4: an AVX2 and an AVX-512 machine) draw the
  blend modes differently and give one profile two exports.

Needs a build installed by native/chromium/build.sh (LDS_NATIVE_CHROME selects it) with profile_noise, raster_arch,
audio_arch and libm_bionic_math.
"""

import base64
import hashlib
import struct

import pytest

from lds.runtime import control
from tests.integration.test_browser_runtime import start
from tests.integration.test_native_audio_arch import GRAPH, PIXEL_9A
from tests.integration.test_native_switches import FEATURES, NATIVE, evaluate, needs, port  # noqa: F401 (fixture)
from tests.support import lds_noise_model as M

R = M.Build(FEATURES)  # the model of this build's rules (profile_noise_v4: keyed pairs)

pytestmark = [pytest.mark.chromium, pytest.mark.skipif(not FEATURES, reason="no LDS Chromium build")]

SEED = "0123456789abcdef0123456789abcdef"
NOISE = f"--lds-farbling-seed={SEED}"
ANDROID = ("--lds-audio-arch=arm64", "--lds-libm=bionic")
# the capture page's graph (test_native_audio_arch.GRAPH) returning its samples as well
SAMPLES = GRAPH.replace(
    "return {hash, sum};",
    "let s = ''; const u8 = new Uint8Array(all.buffer);"
    " for (let i = 0; i < u8.length; i += 8192) s += String.fromCharCode.apply(null, u8.subarray(i, i + 8192));"
    " return {hash, sum, samples: btoa(s)};",
)
# render.ts canvasCpu's blend recipe on a willReadFrequently canvas (Skia's CPU raster): multiply over every 8-bit
# value and the modes that divide through a reciprocal estimate (color-dodge, color-burn, hue, luminosity)
BLEND = r"""(() => {
  const c = document.createElement('canvas'); c.width = 256; c.height = 20;
  const g = c.getContext('2d', {willReadFrequently: true});
  const row = new ImageData(256, 4);
  for (let i = 0; i < 1024; i++) row.data.set([i % 256, i % 256, i % 256, 255], 4 * i);
  g.putImageData(row, 0, 0);
  g.globalCompositeOperation = 'multiply'; g.fillStyle = 'rgb(100,203,17)'; g.fillRect(0, 0, 256, 4);
  g.globalCompositeOperation = 'source-over';
  const base = g.createLinearGradient(0, 0, 256, 0); base.addColorStop(0, '#102030'); base.addColorStop(1, '#f0e0d0');
  g.fillStyle = base; g.fillRect(0, 4, 256, 16);
  for (const [mode, y] of [['color-dodge', 4], ['color-burn', 8], ['hue', 12], ['luminosity', 16]]) {
    g.globalCompositeOperation = mode;
    const s = g.createLinearGradient(0, 0, 0, 256);
    s.addColorStop(0, 'rgba(250, 40, 90, 0.8)'); s.addColorStop(1, 'rgba(30, 200, 240, 0.6)');
    g.fillStyle = s; g.fillRect(0, y, 256, 4);
  }
  const b64 = (u8) => { let s = ''; for (let i = 0; i < u8.length; i += 8192) s += String.fromCharCode.apply(null, u8.subarray(i, i + 8192)); return btoa(s); };
  return {raw: b64(g.getImageData(0, 0, 256, 20).data), png: c.toDataURL()};
})()"""


def masked(samples: bytes) -> str:
    n = len(samples) // 4
    bits = struct.unpack(f"<{n}I", samples)
    return hashlib.sha256(struct.pack(f"<{n}I", *(b & 0xFFFFFF00 for b in bits))).hexdigest()


async def test_audio_noise_lies_over_the_pixel_9as_own_samples(port):  # noqa: F811
    needs("profile_noise")
    needs("audio_arch")
    needs("libm_bionic_math")
    device = await evaluate(port, SAMPLES, *ANDROID)
    assert device["hash"] == PIXEL_9A  # the class's output: a Pixel 9a's samples
    noised = await evaluate(port, SAMPLES, *ANDROID, NOISE)
    clean, seen = base64.b64decode(device["samples"]), base64.b64decode(noised["samples"])
    n = len(clean) // 4
    model = struct.pack(f"<{n}f", *R.noise_audio(struct.unpack(f"<{n}f", clean), SEED))
    assert seen == model and seen != clean  # the profile's noise over exactly the device's samples
    # what Device Lab compares under the noise before profile_noise_v4 (audio.offline_render_masked); v4's keyed pairs
    # leave no mask of the low bits the class's (Device Lab then does not compare it)
    assert (masked(seen) == masked(clean)) is not R.v4
    host = await evaluate(port, SAMPLES, NOISE)
    assert masked(base64.b64decode(host["samples"])) != masked(clean)  # over this host's own paths: another value


def _noised_is_the_model(run: dict) -> tuple[bytes, bytes]:
    raw, exported = base64.b64decode(run["raw"]), M.decode_png(run["png"])[2]
    v3 = "profile_noise_v3" in FEATURES
    assert exported == R.noise_pixels(raw, 256, 20, SEED, "2d", translucent=v3)
    return raw, exported


async def test_canvas_noise_lies_over_the_class_raster_not_this_machines(port):  # noqa: F811
    needs("profile_noise")
    needs("raster_arch")
    from lds.runtime.browser.emulation import RASTER_CPU, cpu_missing

    arm = _noised_is_the_model(await evaluate(port, BLEND, "--lds-raster-arch=arm64", NOISE))
    arm_baseline = _noised_is_the_model(
        await evaluate(port, BLEND, "--lds-raster-arch=arm64", "--disable-skia-runtime-opts", NOISE)
    )
    assert arm_baseline == arm  # this host's code-path choice does not reach the class's raster or its noise
    _noised_is_the_model(await evaluate(port, BLEND, NOISE))  # without a mode: the noise over this host's raster
    if cpu_missing("x64-ml4", RASTER_CPU):
        pytest.skip("this host has no AVX-512: x64-ml4 is refused (UNAVAILABLE)")
    ml3 = _noised_is_the_model(await evaluate(port, BLEND, "--lds-raster-arch=x64-ml3", NOISE))
    ml4 = _noised_is_the_model(await evaluate(port, BLEND, "--lds-raster-arch=x64-ml4", NOISE))
    assert ml3[0] != ml4[0] and ml3[1] != ml4[1]  # an AVX2 and an AVX-512 machine: two exports for one profile
    assert arm[0] not in (ml3[0], ml4[0])


async def test_audio_privacy_follows_the_saved_profile_across_restarts(api, container, port):  # noqa: F811
    needs("profile_noise")
    needs("audio_arch")
    needs("libm_bionic_math")
    container.settings.chromium_path = NATIVE
    assert (await api.post("/browser-builds/refresh")).status_code == 200
    env = {"audio_arch": "arm64", "libm": "bionic", "headless": True}
    profile = {"start_urls": [f"http://127.0.0.1:{port}/"]}

    async def samples(profile_id: str) -> bytes:
        out = await control.call(
            container.browsers.socket_path(profile_id), "evaluate", {"expression": SAMPLES}, timeout=45
        )
        return base64.b64decode(out["samples"])

    baseline = await start(api, {**profile, "name": "Audio baseline", "environment": {**env, "noise": "device"}})
    clean = await samples(baseline)
    await api.post(f"/profiles/{baseline}/stop")

    seen = []
    for name in ("Audio privacy A", "Audio privacy B"):
        profile_id = await start(api, {**profile, "name": name, "environment": {**env, "noise": "profile"}})
        protected = await samples(profile_id)
        assert protected != clean and (masked(protected) == masked(clean)) is not R.v4  # v4: no mask gives it back
        await api.post(f"/profiles/{profile_id}/stop")
        restart = await api.post(f"/profiles/{profile_id}/start", params={"wait": True})
        assert restart.json()["status"] == "RUNNING", restart.text
        assert await samples(profile_id) == protected
        seen.append(protected)
        await api.post(f"/profiles/{profile_id}/stop")

    assert seen[0] != seen[1]
