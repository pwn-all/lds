"""A browser's own noise in a device capture. Safari's fingerprinting protection (WebKit
NoiseInjectionPolicy: CanvasNoiseInjection on drawn pixels, AudioUtilities::applyNoise on offline audio) and Brave's
farbling change canvas and audio readouts, so a captured hash of them is not the device's own value and LDS must not
reproduce or compare it. Recognised by, in this order:

1. the capture's known-answer probes (collector 1.1.0): render.canvas_noise draws an exact image that every engine
   reads back unchanged, audio.noise renders a constant 0.5 that every engine reads back exactly; a changed readout,
   or a recipe that differs within the page, is the browser's noise;
2. Brave's own marker (capabilities.apis.brave, navigator.brave) for a capture without those probes;
3. for a capture without either, other captures of the same browser (family, engine, major version, OS) on the same
   device: a value that is not the one most of them agree on (or no two agree) varies between captures.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

from lds.devicelab.schemas import DeviceSnapshotDoc

# The captured values each surface's noise changes.
SURFACES: dict[str, tuple[str, ...]] = {
    "canvas": ("render.canvas_geometry", "render.canvas_text", "render.canvas_encoders", "render.canvas_cpu"),
    "audio": ("audio.offline_render_hash", "audio.compressor_sum", "audio.offline_render_masked"),
}
PROBES = {"canvas": ("render", "canvas_noise"), "audio": ("audio", "noise")}
BRAVE = (
    "Brave's farbling (navigator.brave): Brave changes canvas and audio readouts per session and site unless its "
    "Shields are down"
)
NOT_REPRODUCED = (
    "LDS does not reproduce a browser's own noise: a Chromium session without navigator.brave that farbled per site "
    "and session would be neither Chrome nor Brave, and per-launch randomisation is out of scope; "
    "the profile's static noise (noise: profile) or the engine's own output (device) applies instead"
)


def _who(doc: DeviceSnapshotDoc) -> str:
    apis = doc.value("capabilities", "apis")
    if isinstance(apis, dict) and apis.get("brave") is True:
        return "Brave's farbling (navigator.brave)"
    if doc.value("browser", "engine") == "webkit":
        return "Safari's fingerprinting protection (WebKit noise injection)"
    return "the browser's own noise"


def _browser(doc: DeviceSnapshotDoc) -> tuple[Any, ...]:
    major = str(doc.value("browser", "version") or "").split(".")[0]
    v = doc.value
    return v("browser", "family"), v("browser", "engine"), v("platform", "os_family"), major


def _value(doc: DeviceSnapshotDoc, parameter: str) -> Any:
    category, _, name = parameter.partition(".")
    return doc.value(category, name)


def browser_noise(doc: DeviceSnapshotDoc, others: Iterable[DeviceSnapshotDoc] = ()) -> dict[str, str]:
    """surface ("canvas", "audio") -> why the device's own browser noised its values in this capture."""
    out: dict[str, str] = {}
    who = _who(doc)
    same = [o for o in others if o is not doc and _browser(o) == _browser(doc)]
    for surface, (category, name) in PROBES.items():
        probe = doc.value(category, name)
        if isinstance(probe, dict):  # a known-answer probe decides
            if probe.get("exact") is False:
                out[surface] = f"{who}: the known-answer {surface} probe ({category}.{name}) read back changed values"
            elif probe.get("repeat_same") is False:
                out[surface] = f"{who}: the same {surface} recipe gave another value within the page"
            continue
        if who.startswith("Brave"):
            out[surface] = BRAVE
            continue
        for parameter in SURFACES[surface]:
            mine = _value(doc, parameter)
            seen = [v for o in same if (v := _value(o, parameter)) is not None]
            if mine is None or not seen:
                continue
            counts = Counter(map(repr, [mine, *seen]))
            leaders = [v for v, n in counts.items() if n == max(counts.values())]
            if max(counts.values()) == 1 or leaders != [repr(mine)]:  # no single value most captures agree on
                out[surface] = (
                    f"{parameter} varies between {len(seen) + 1} captures of this browser on this device: "
                    f"{who}, not the device's own value"
                )
                break
    return out


def noised(noise: dict[str, str], parameter: str) -> str | None:
    """Why `parameter`'s captured value is the browser's noise, not the device's (None: it is the device's)."""
    return next((noise[s] for s, params in SURFACES.items() if parameter in params and s in noise), None)
