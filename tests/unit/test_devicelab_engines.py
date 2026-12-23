"""Engine routing and the WebKit verify report (pure functions always; a real WebKit run when the host can)."""

import base64
import json
import os
import sys
from pathlib import Path

import pytest

from lds.devicelab import engines
from lds.devicelab.capabilities import apply_rows
from lds.devicelab.resolve import NO_DAWN, ON_DEVICE, OPTIONAL_PATCHES, PROFILE_NOISE, HostInfo, resolve
from lds.devicelab.schemas import DeviceSnapshotDoc, ExpectedRow, LabProfileCreate, ReportRow
from lds.runtime import webkit
from lds.runtime.browser.emulation import HIDDEN_FAMILY
from lds.services.consistency import PATCH_REPORTED, PATCHED
from lds.services.font_presets import PRESETS
from tests.conftest import no_webkitgtk, webkit_or_fail

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
SAFARI_APIS = {
    "user_agent_data": False, "device_memory": False, "battery": False, "network_info": False,
    "web_sql": False, "standalone": True, "audio_session": True, "gpu_webgpu": True, "webrtc": True,
}  # fmt: skip
FEATS = ["webgl_caps", "webgl_identity", "profile_noise", "device_memory", "color_depth", "timezone"]
# what the resolver may plan: noise (the patched engine applies it) and what the WebKit runner never applies (WebGL
# caps, throttling, ...)
CHROMIUM_ONLY = {
    "enabled_adapters": {"performance": True},
    "configuration_settings": {"noise": "profile", "noise_seed": "0" * 32, "webgl": {"identity": "device"}},
    "performance_settings": {"mode": "manual", "cpu_rate": 2},
}
NOT_APPLIED = ("cpu_throttling_rate", "gpu.webgl.extensions")
# GTK's and the Windows port's WebTransport is a stub: every run there switches it off (webkit.device_switches)
NO_WEBTRANSPORT = {} if sys.platform == "darwin" else {"WebTransport": False}


def webkit_families_installed(family: str) -> bool:
    import shutil
    import subprocess

    fc = shutil.which("fc-list")
    return bool(fc and subprocess.run([fc, f":family={family}", "family"], capture_output=True, text=True).stdout)


def safari_doc(**values) -> DeviceSnapshotDoc:
    """The hand-written macOS Safari fixture with the Safari API surface; `values` override "category.name"."""
    d = json.loads((FIXTURES / "macos_safari_m1.json").read_text())
    d["observations"] = [o for o in d["observations"] if not (o["category"] == "capabilities" and o["name"] == "apis")]
    d["observations"].append(
        {"category": "capabilities", "name": "apis", "value": SAFARI_APIS, "status": "available", "source": "", "method": "api", "note": ""}
    )
    for o in d["observations"]:
        if f"{o['category']}.{o['name']}" in values:
            o["value"], o["status"] = values[f"{o['category']}.{o['name']}"], "available"
    return DeviceSnapshotDoc.model_validate(d)


def docs_of(doc: DeviceSnapshotDoc) -> dict[str, DeviceSnapshotDoc]:
    return dict.fromkeys(("platform", "browser", "cpu", "gpu", "display", "capabilities"), doc)


ORIENTATION = frozenset({"device_orientation", "orientation_events"})  # build features of every WebKitGTK prefix


def host(webkit_here=True, webkit_features=ORIENTATION):
    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": FEATS}
    return HostInfo("linux", build, True, {"Arial"}, webkit=webkit_here, webkit_features=webkit_features)


def plan(doc=None, webkit_here=True, **profile):
    prof = LabProfileCreate(name="p", source_snapshot_id="s1", **profile)
    return resolve(prof, {"s1": doc or safari_doc()}, host(webkit_here))


def env_of(r):
    return r.env.model_dump(mode="json", exclude_none=True) if r.env else {}


def by_parameter(rep):
    return {r["parameter"]: r for r in rep["rows"]}


def shown(r):
    """What the page shows for the plan's device rows (engines.DEVICE_ROWS) when the engine applies them."""
    return {x.parameter: x.requested for x in r.rows if x.parameter in engines.DEVICE_ROWS}


def test_engine_selection_from_snapshot():
    assert engines.snapshot_engine(docs_of(safari_doc())) == "webkit"
    android = DeviceSnapshotDoc.model_validate(json.loads((FIXTURES / "android_chrome.json").read_text()))
    assert engines.snapshot_engine(docs_of(android)) == "blink"
    assert webkit.wants_webkit("webkit") and not webkit.wants_webkit("blink")


def test_webkit_surface_and_expectations():
    docs = docs_of(safari_doc())
    assert engines.webkit_surface(docs) == {"standalone": False, "audio_session": True}
    exp = engines.webkit_expectations(docs)
    assert exp["platform.navigator_platform"] == "MacIntel" and "Safari" in exp["platform.user_agent"]
    assert exp["platform.vendor"] == "Apple Computer, Inc." and exp["display.screen"] == {"width": 1440, "height": 900}
    assert exp["apis"]["user_agent_data"] is False and exp["apis"]["standalone"] is True


def test_engine_parameters_map_the_profile_and_stay_unset_otherwise():
    """Every value LDS sets on WebKit goes to the patched engine as a parameter (native/webkit); nothing unset."""
    ident = {"mode": "device", "vendor": "WebKit", "renderer": "WebKit WebGL", "unmasked_vendor": "Apple Inc.",
             "unmasked_renderer": "Apple A15 GPU"}  # fmt: skip
    env = {"platform": "iPhone", "hardware_concurrency": 6, "user_agent": "UA", "webgl_identity": ident}
    assert webkit.engine_env(env, standalone=False, audio_session=True) == {
        "LDS_NAVIGATOR_PLATFORM": "iPhone",
        "LDS_HARDWARE_CONCURRENCY": "6",
        "LDS_NAVIGATOR_STANDALONE": "false",
        "LDS_NAVIGATOR_AUDIO_SESSION": "1",
        "LDS_WEBGL_VENDOR": "WebKit",
        "LDS_WEBGL_RENDERER": "WebKit WebGL",
        "LDS_WEBGL_UNMASKED_RENDERER": "Apple A15 GPU",  # "Apple Inc." is WebKit's own: not passed
    }
    # masked: WebKit's own "Apple Inc."/"Apple GPU" are Safari's generalised strings: nothing passed, so
    # WEBGL_debug_renderer_info stays offered (LDS_WEBGL_MASKED would remove it)
    assert webkit.engine_env({"webgl_identity": {"mode": "masked"}}) == {}
    assert webkit.engine_env({"webgl_identity": {"mode": "host"}}) == {}
    assert webkit.engine_env({}, standalone=True) == {"LDS_NAVIGATOR_STANDALONE": "true"}
    assert webkit.engine_env({}) == {}  # unset: the patched library behaves as stock WebKitGTK


def test_noise_key_is_the_reference_models_k():
    """Profile noise reaches the patched WebKitGTK as LDS_NOISE_KEY: K of the reference model (Chromium derives the
    same K from --lds-farbling-seed), 16 lowercase hex digits; device mode or no seed sets nothing."""
    from tests.support import lds_noise_model as M

    for seed in ("0123456789abcdef0123456789abcdef", "f" * 32, "0" * 32):
        key = webkit.noise_key(seed)
        assert key == f"{M.profile_key(seed):016x}" and len(key) == 16, seed
        assert webkit.engine_env({"noise": "profile", "noise_seed": seed}) == {"LDS_NOISE_KEY": key}
    assert webkit.engine_env({"noise": "device", "noise_seed": "0" * 32}) == {}
    assert webkit.engine_env({"noise": "profile"}) == {}


def test_no_script_injection_is_left_in_the_webkit_backend():
    """Project rule: values reach WebKit as parameters only, never by injecting JS into pages."""
    import inspect

    from lds.devicelab import resolve as resolver
    from lds.runtime.webkit import runner

    code = "".join(inspect.getsource(m) for m in (webkit, runner, engines, resolver))
    for banned in ("UserScript", "UserContentManager", "add_script", "defineProperty", "webkit_inject", "JS injection"):
        assert banned not in code, banned
    params = set(inspect.signature(webkit.run).parameters)
    assert "inject" not in params and params >= {"standalone", "audio_session", "font_dir"}


def test_report_gives_every_row_a_mechanism_and_labels_engine_parameters():
    docs = docs_of(safari_doc())
    expect, surface = engines.webkit_expectations(docs), engines.webkit_surface(docs)
    r = plan(**CHROMIUM_ONLY)
    seen = {**{p: v for p, v in expect.items() if p != "apis"}, **shown(r), "platform.navigator_platform": "Linux x86_64",
            "browser.locale": "en-US", "browser.languages": ["en-GB"], "apis": {**SAFARI_APIS, "gpu_webgpu": False}}  # fmt: skip
    rep = engines._report(r.rows, env_of(r), expect, seen, surface)
    rows = by_parameter(rep)
    for row in rep["rows"]:
        ReportRow.model_validate(row)  # the Chromium report's shape: adapter, source, requested, mechanism, reason
        assert row["mechanism"], row
    ua = rows["platform.user_agent"]
    assert (ua["result"], ua["mechanism"], ua["requested"]) == ("APPLIED", "NATIVE", expect["platform.user_agent"])
    plat = rows["platform.navigator_platform"]  # requested, and the page shows the host's: the patch is missing
    assert plat["result"] == "MISMATCH" and plat["mechanism"] == PATCH_REPORTED and "native/webkit" in plat["reason"]
    assert rows["browser.locale"]["result"] == "MISMATCH" and "locale -a" in rows["browser.locale"]["reason"]
    langs = rows["browser.languages"]  # the stock preferred languages: navigator.languages is the primary only
    assert (langs["result"], langs["mechanism"]) == ("APPLIED", engines.port_text(engines.LANGUAGES)), langs
    # values the patched engine reports in every realm: plainly APPLIED
    cores = rows["cpu.logical_processors"]
    assert (cores["result"], cores["mechanism"]) == ("APPLIED", PATCH_REPORTED) and "native/webkit" in cores["reason"]
    for k in ("standalone", "audio_session"):
        assert rows[f"capabilities.apis.{k}"]["result"] == "APPLIED"
        assert rows[f"capabilities.apis.{k}"]["mechanism"] == PATCHED
    # the WebKit engine's own value equals the device's: APPLIED by OWN, also where the plan asked for exactly it
    battery = rows["capabilities.apis.battery"]
    assert (battery["result"], battery["mechanism"], battery["requested"]) == ("APPLIED", engines.OWN, None)
    for p, want in (("platform.vendor", "Apple Computer, Inc."), ("display.color_depth", 24), ("browser.touch", False)):
        assert (rows[p]["result"], rows[p]["mechanism"], rows[p]["requested"]) == ("APPLIED", engines.OWN, want), p
    touch_api = rows["capabilities.apis.touch_event"]  # a Mac's Safari has no Touch Events API: 0011 removes it
    assert (touch_api["result"], touch_api["mechanism"], touch_api["requested"]) == ("APPLIED", PATCHED, False)
    assert touch_api["accuracy"] == "class"  # not captured (collector 1.3.0): macOS Safari's, from WebKit's build
    gpu = rows["gpu.webgl.unmasked_renderer"]  # the snapshot's "Apple GPU" is WebKit's own string: nothing passed
    assert (gpu["result"], gpu["mechanism"], gpu["requested"]) == ("APPLIED", engines.OWN, "Apple GPU")
    assert gpu["reason"] == engines.SAFARI_GPU_REASON
    webgpu = rows["capabilities.apis.gpu_webgpu"]  # irreducible on this headless backend: honest, not faked
    assert (webgpu["result"], webgpu["mechanism"]) == ("UNSUPPORTED", "UNSUPPORTED") and webgpu["alternative"]
    # planned but not applied by the runner: an UNSUPPORTED row each, with the reason; none silently skipped
    planned = {x.parameter: x for x in r.rows}
    for p in NOT_APPLIED:
        row = rows[p]
        assert (row["result"], row["mechanism"]) == ("UNSUPPORTED", "UNSUPPORTED"), row
        assert row["reason"] and row["alternative"] and row["requested"] == planned[p].requested, row
    assert not [p for p in rows if p.startswith("environment.")]  # one row per parameter, named as in the plan
    assert rep["summary"] == {res: sum(1 for x in rep["rows"] if x["result"] == res) for res in rep["summary"]}
    assert not any("injection" in x["mechanism"] for x in rep["rows"])


def test_report_says_what_the_plan_says():
    """The session report and the resolver's plan (the lab profile's preview) agree row by row."""
    docs = docs_of(safari_doc())
    expect = engines.webkit_expectations(docs)
    r = plan(**CHROMIUM_ONLY)
    seen = {**{p: v for p, v in expect.items() if p != "apis"}, **shown(r), "fonts.families": r.env.fonts.families,
            "browser.languages": expect["browser.languages"][:1]}  # fmt: skip
    surface = engines.webkit_surface(docs)
    rows = by_parameter(engines._report(r.rows, env_of(r), expect, seen, surface, features=ORIENTATION))  # the plan's
    for x in r.rows:
        got = rows.get(x.parameter)
        if x.plan == "APPLY":  # profile noise: INFO, as on Chromium (a page cannot tell noise from the device's)
            result = "INFO" if x.parameter == "fingerprint.noise" else "APPLIED"
            assert got and got["result"] == result and got["mechanism"] == engines.port_text(x.mechanism), x
        elif x.plan == "UNSUPPORTED":  # the report names this host's port (engines.on_this_port), as the preview does
            assert got and got["result"] == "UNSUPPORTED" and got["reason"] == engines.port_text(x.reason), x


def test_report_checks_gpu_identity_and_the_font_set():
    """GPU identity and the font set are engine parameters checked against the page; WebGPU adapter info is not."""
    adapter = {"vendor": "apple", "architecture": "metal-3"}
    doc = safari_doc(**{"gpu.webgl.unmasked_renderer": "Apple M2 GPU", "gpu.webgpu.adapter": adapter,
                        "gpu.webgpu.available": True})  # fmt: skip
    fonts = ["DejaVu Sans", "DejaVu Serif"]
    here = HostInfo("linux", host().build, True, set(fonts), webkit=True)
    cfg = {"webgl": {"identity": "device"}, "fonts": {"families": fonts}}
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1", configuration_settings=cfg), {"s1": doc}, here)
    expect = engines.webkit_expectations(docs_of(doc))
    seen = {"gpu.webgl.unmasked_vendor": "Apple Inc.", "gpu.webgl.unmasked_renderer": "Apple M2 GPU",
            "fonts.families": fonts}  # fmt: skip
    rows = by_parameter(engines._report(r.rows, env_of(r), expect, seen, {}))
    gpu = rows["gpu.webgl.unmasked_renderer"]
    assert (gpu["result"], gpu["mechanism"], gpu["requested"]) == ("APPLIED", PATCH_REPORTED, "Apple M2 GPU")
    assert (rows["fonts.families"]["result"], rows["fonts.families"]["mechanism"]) == ("APPLIED", "NATIVE")
    webgpu = rows["gpu.webgpu.adapter"]  # planned for Chromium; WebKitGTK has no adapter to report on
    assert webgpu["result"] == "UNSUPPORTED" and "WebGPU adapter" in webgpu["reason"]
    # a host font outside the set still visible, or an engine without the patch: said so
    leak = {**seen, "fonts.families": [*fonts, "DejaVu Sans Mono"], "gpu.webgl.unmasked_renderer": "Apple GPU"}
    rows = by_parameter(engines._report(r.rows, env_of(r), expect, leak, {}))
    assert rows["fonts.families"]["result"] == "MISMATCH"
    assert rows["gpu.webgl.unmasked_renderer"]["result"] == "MISMATCH"
    assert "native/webkit" in rows["gpu.webgl.unmasked_renderer"]["reason"]
    # masked: Safari's generalised strings with WEBGL_debug_renderer_info offered, WebKit's own
    m = resolve(LabProfileCreate(name="p", source_snapshot_id="s1", configuration_settings={"webgl": {"identity": "masked"}}),
                {"s1": doc}, here)  # fmt: skip
    assert "webgl_identity" not in webkit.engine_env(env_of(m)) and not webkit.engine_env(env_of(m)).get("LDS_WEBGL_MASKED")
    apple = {"gpu.webgl.unmasked_vendor": "Apple Inc.", "gpu.webgl.unmasked_renderer": "Apple GPU"}
    rows = by_parameter(engines._report(m.rows, env_of(m), expect, apple, {}))
    gpu = rows["gpu.webgl.unmasked_vendor"]
    assert (gpu["result"], gpu["observed"], gpu["mechanism"]) == ("APPLIED", "Apple Inc.", engines.OWN)
    rows = by_parameter(engines._report(m.rows, env_of(m), expect, {"gpu.webgl.masked": True}, {}))
    assert rows["gpu.webgl.unmasked_vendor"]["result"] == "MISMATCH"  # the extension removed: a masking tell
    assert engines.font_candidates(env_of(r))[:3] == ["DejaVu Sans", "DejaVu Serif", "DejaVu Sans Mono"]


def test_report_tells_unrequested_from_unsupported():
    docs = docs_of(safari_doc())
    expect = engines.webkit_expectations(docs)
    # nothing planned (the browser adapter is off): a host value that happens to equal the device's is not APPLIED
    same = {p: expect[p] for p in ("browser.locale", "cpu.logical_processors", "browser.timezone")}
    rows = by_parameter(engines._report([], {}, expect, {**same, "platform.user_agent": "WebKitGTK default"}, {}))
    for p in (*same, "platform.user_agent"):
        row = rows[p]
        assert (row["result"], row["mechanism"], row["requested"]) == ("NOT_REQUESTED", engines.NONE, None), p
    # identity off in the profile: the runner could set the UA but was not asked
    off = plan(configuration_settings={"browser": {"apply_identity": False}})
    seen = {"platform.user_agent": "WebKitGTK default"}
    rows = by_parameter(engines._report(off.rows, env_of(off), expect, seen, {}))
    assert rows["platform.user_agent"]["result"] == "NOT_REQUESTED" and rows["platform.user_agent"]["mechanism"]
    # the engine's own value that differs from the device and cannot be set
    assert rows["browser.product_sub"]["result"] == "UNSUPPORTED" and rows["browser.product_sub"]["alternative"]


def test_planned_values_are_requested_even_when_they_equal_a_model_default():
    """Requested means planned by the resolver, not "differs from the model default": an iPhone's touch and
    default-looking languages are still reported, and a Mac's touch=False is the engine's own value, not UNSUPPORTED."""
    iphone = safari_doc(**{"browser.languages": ["en-US", "en"], "browser.touch": True, "browser.max_touch_points": 5})
    docs = docs_of(iphone)
    expect = engines.webkit_expectations(docs)
    seen = {**{p: v for p, v in expect.items() if p != "apis"}, "browser.touch": False, "browser.max_touch_points": 0,
            "browser.languages": ["en-US"]}  # fmt: skip
    r = plan(iphone)
    rows = by_parameter(engines._report(r.rows, env_of(r), expect, seen, {}))
    langs = rows["browser.languages"]  # the preferred languages; navigator.languages shows the primary one
    assert (langs["result"], langs["requested"], langs["mechanism"]) == ("APPLIED", ["en-US", "en"], engines.port_text(engines.LANGUAGES))
    for p in ("browser.touch", "browser.max_touch_points"):
        assert (rows[p]["result"], rows[p]["observed"]) == ("UNSUPPORTED", seen[p]) and "touch" in rows[p]["reason"], p
    r = plan()
    mac = by_parameter(engines._report(r.rows, env_of(r), expect, {"browser.touch": False}, {}))
    assert (mac["browser.touch"]["result"], mac["browser.touch"]["mechanism"]) == ("APPLIED", engines.OWN)
    assert "0007" not in mac["browser.touch"]["reason"]  # no patch parameter is passed for the engine's own value
    prof = LabProfileCreate(name="p", source_snapshot_id="s1")
    for features in (frozenset(), frozenset({"touch"})):
        on = HostInfo("linux", host().build, True, set(), webkit=True, webkit_features=features)
        row = next(x for x in resolve(prof, {"s1": safari_doc()}, on).rows if x.parameter == "browser.touch")
        assert row.mechanism == engines.OWN and "0007" not in row.reason, (features, row.reason)


def test_touch_pointer_and_hover_need_webkit_patch_0007():
    """An iPhone's touch points, pointer and hover reach the engine as LDS_MAX_TOUCH_POINTS / LDS_POINTER /
    LDS_HOVER only where the library has patch 0007 (webkit.features()); elsewhere the rows stay UNSUPPORTED, saying
    so, and nothing is passed."""
    iphone = safari_doc(**{"browser.touch": True, "browser.max_touch_points": 5, "browser.pointer": "coarse",
                           "browser.hover": False})  # fmt: skip
    docs, touch = docs_of(iphone), frozenset({"touch"})
    assert engines.webkit_surface(docs, touch) == {"standalone": False, "audio_session": True, "pointer": "coarse",
                                                   "hover": False}  # fmt: skip
    assert "pointer" not in engines.webkit_surface(docs)
    env = {"touch": True, "max_touch_points": 5}
    assert webkit.engine_env(env, pointer="coarse", hover=False, touch=True) == {
        "LDS_MAX_TOUCH_POINTS": "5", "LDS_POINTER": "coarse", "LDS_HOVER": "none"}  # fmt: skip
    assert webkit.engine_env(env, pointer="coarse", hover=False) == {}  # no 0007: nothing the library would ignore
    assert webkit.engine_env({"touch": False, "max_touch_points": 0}, hover=True, touch=True) == {
        "LDS_MAX_TOUCH_POINTS": "0", "LDS_HOVER": "hover"}  # fmt: skip
    assert webkit.engine_env({"touch": True, "max_touch_points": 11}, touch=True) == {}  # 0..10 only
    expect = engines.webkit_expectations(docs)
    seen = {**{p: v for p, v in expect.items() if p != "apis"}, "browser.pointer": "coarse", "browser.hover": False}
    prof = LabProfileCreate(name="p", source_snapshot_id="s1")
    build = host().build
    with_patch = resolve(prof, {"s1": iphone}, HostInfo("linux", build, True, set(), webkit=True, webkit_features=touch))
    rows = {x.parameter: x for x in with_patch.rows}
    for p in ("browser.touch", "browser.max_touch_points"):
        assert (rows[p].plan, rows[p].mechanism) == ("APPLY", PATCHED) and "0007" in rows[p].reason, p
    rep = by_parameter(engines._report(with_patch.rows, env_of(with_patch), expect, seen,
                                       engines.webkit_surface(docs, touch), features=touch))  # fmt: skip
    for p in ("browser.touch", "browser.max_touch_points", "browser.pointer", "browser.hover"):
        assert (rep[p]["result"], rep[p]["mechanism"]) == ("APPLIED", PATCHED), rep[p]
    assert next(i for i in with_patch.issues if i.code == "engine_not_reproducible").message.count("touch") == 1
    without = plan(iphone)
    rows = {x.parameter: x for x in without.rows}
    for p in ("browser.touch", "browser.max_touch_points"):
        assert (rows[p].plan, rows[p].mechanism) == ("UNSUPPORTED", "UNSUPPORTED") and webkit.NO_TOUCH in rows[p].reason
    host_seen = {**seen, "browser.pointer": "fine", "browser.hover": True, "browser.touch": False}
    rep = by_parameter(engines._report(without.rows, env_of(without), expect, host_seen, engines.webkit_surface(docs)))
    for p in ("browser.pointer", "browser.hover"):
        assert (rep[p]["result"], rep[p]["requested"]) == ("UNSUPPORTED", None)
        assert engines.port_text(webkit.NO_TOUCH) in rep[p]["reason"]  # the report names this host's port
    assert "no WebKit patch 0007" in next(i for i in without.issues if i.code == "engine_not_reproducible").message


def test_the_webkit_warning_says_what_this_librarys_optional_patches_apply():
    """engine_not_reproducible on WebKit names each optional patch the library has as applied and each one it lacks as
    not applied, as the capability matrix does (OPTIONAL_PATCHES): the device's WebGL restrictions (0018) and audio
    rate (0025) are never called UNSUPPORTED where the plan applies them."""
    prof = LabProfileCreate(name="p", source_snapshot_id="s1")

    def warning(features: frozenset[str]) -> tuple[str, str]:
        h = HostInfo("linux", host().build, True, set(), webkit=True, webkit_features=features)
        r = resolve(prof, {"s1": iphone_doc()}, h)
        message = next(i for i in r.issues if i.code == "engine_not_reproducible").message
        applied, missing = message.split("so not applied")
        return applied, missing

    applied, missing = warning(frozenset({f for f, _n, _what in OPTIONAL_PATCHES} | {"touch"}))
    bare_applied, bare_missing = warning(frozenset())
    for _f, n, what in OPTIONAL_PATCHES:
        assert f"{what} (patch {n})" in applied and n not in missing, n
        assert f"{what} (no WebKit patch {n} here)" in bare_missing and n not in bare_applied, n
    assert "WebGL" not in missing and "sample rate" not in missing and "touch" not in missing, missing
    assert "touch (no WebKit patch 0007 here)" in bare_missing


def test_the_audio_output_channel_count_is_a_stock_webkitgtk_parameter():
    """The planned channel count reaches AudioContext through WEBKIT_GST_MAX_NUMBER_OF_AUDIO_OUTPUT_CHANNELS (so
    WebKitGTK never enumerates audio devices for it), and LDS_AUDIO_CHANNELS on the Cocoa port (mac 0014); the sample
    rate stays WebKitGTK's 44100 Hz: UNSUPPORTED."""
    assert webkit.engine_env({"audio_output": {"sample_rate": 48000, "channels": 2}}) == {
        "WEBKIT_GST_MAX_NUMBER_OF_AUDIO_OUTPUT_CHANNELS": "2", "LDS_AUDIO_CHANNELS": "2"}  # fmt: skip
    doc = safari_doc(**{"audio.sample_rate": 48000, "audio.max_channel_count": 2})
    r = plan(doc)
    rows = {x.parameter: x for x in r.rows}
    ch, rate = rows["audio.max_channel_count"], rows["audio.sample_rate"]
    # GTK: its stock switch and the session's PulseAudio; the Cocoa port: mac 0014's LDS_AUDIO_CHANNELS
    audio, how = (PATCHED, "LDS_AUDIO_CHANNELS") if webkit.MAC else (engines.AUDIO, "PulseAudio")
    assert (ch.plan, ch.mechanism) == ("APPLY", audio) and how in ch.reason
    assert (rate.plan, rate.mechanism) == ("UNSUPPORTED", "UNSUPPORTED") and "44100" in rate.reason
    expect = engines.webkit_expectations(docs_of(doc))
    seen = {"audio.max_channel_count": 2, "audio.sample_rate": 44100}
    rep = by_parameter(engines._report(r.rows, env_of(r), expect, seen, {}))
    assert (rep["audio.max_channel_count"]["result"], rep["audio.max_channel_count"]["mechanism"]) == (
        "APPLIED", engines.port_text(audio))  # fmt: skip
    assert rep["audio.sample_rate"]["result"] == "UNSUPPORTED" and rep["audio.sample_rate"]["observed"] == 44100
    mac = plan()  # a 44100 Hz device: WebKitGTK's own rate is the device's, nothing to set
    rate = {x.parameter: x for x in mac.rows}["audio.sample_rate"]
    assert (rate.plan, rate.mechanism) == ("APPLY", engines.OWN)


def test_safari_generic_families_and_a_closed_session_fontconfig(monkeypatch, tmp_path):
    """Safari's generic families (iOS or macOS) where the session's set has them, else the CSS generic; the
    session's fontconfig names only the set's families and its generic choices, never /etc/fonts (distribution
    aliases) or a user configuration; with no set, macOS's preset, a family this host lacks drawn by its nearest
    installed one under its own name: no family of this host by its name, said in the plan."""
    s = webkit.font_settings({"platform": "iPhone"}, ["Times", "Courier"])
    assert (s["default-font-family"], s["serif-font-family"], s["monospace-font-family"]) == ("Times", "Times", "Courier")
    assert (s["sans-serif-font-family"], s["cursive-font-family"]) == ("sans-serif", "cursive")
    assert (s["default-font-size"], s["default-monospace-font-size"]) == (16, 13)
    mac = webkit.font_settings({"user_agent": "Macintosh"}, ["Apple Chancery", "Snell Roundhand", "AppleColorEmoji"])
    assert mac["cursive-font-family"] == "Apple Chancery" and mac["pictograph-font-family"] == "serif"
    calls = []

    def fc_match(conf, home, generics):
        calls.append((conf.read_text() if conf else None, generics))
        if conf is None:
            return {"serif": "DejaVu Serif", "sans-serif": "DejaVu Sans", "monospace": "DejaVu Sans Mono"}
        return {g: "Arimo" for g in generics}

    monkeypatch.setattr(webkit, "_fc_match", fc_match)
    families, conf = webkit.session_fonts({"fonts": {"families": ["Arimo"], "aliases": {}}}, tmp_path / "lib", tmp_path)
    assert families == ["Arimo"] and "/etc/fonts" not in conf and "<include" not in conf
    assert "<string>Arimo</string>" in conf and "DejaVu" not in conf and str(tmp_path / "lib") in conf
    assert "<alias binding=\"same\"><family>monospace</family><prefer><family>Arimo</family>" in conf
    assert calls[0][0] and "<string>Arimo</string>" in calls[0][0]  # generics ordered by the host's rules, in the set
    host = {"DejaVu Sans", "DejaVu Sans Mono", "DejaVu Serif", "Georgia"}
    monkeypatch.setattr(webkit, "_installed_families", lambda font_dir, tmp, reject=None: host)
    families, conf = webkit.session_fonts({}, None, tmp_path)
    assert families == next(p["families"] for p in PRESETS if p["id"] == "macos") and "/etc/fonts" not in conf
    assert not {"DejaVu Sans", "DejaVu Sans Mono", "DejaVu Serif"} & set(families) and "Georgia" in families
    assert (
        '<test name="family" ignore-blanks="false"><string>Menlo</string></test>'
        '<edit name="family" mode="prepend" binding="same"><string>DejaVu Sans Mono</string></edit>' in conf
    )
    hidden = f'<edit name="family" mode="assign" binding="same"><string>{HIDDEN_FAMILY}</string>'
    assert f"<string>DejaVu Sans</string></test>{hidden}" in conf  # the host's own name finds nothing
    monkeypatch.setattr(webkit, "_installed_families", lambda font_dir, tmp, reject=None: set())
    with pytest.raises(RuntimeError, match="no font"):  # WebKitGTK would abort without a font: said instead
        webkit.session_fonts({}, None, tmp_path)
    r = plan(safari_doc(**{"fonts.families": ["Helvetica Neue"]}))
    fonts = next(x for x in r.rows if x.parameter == "fonts.families")
    assert fonts.plan == "UNSUPPORTED" and engines.FALLBACK_FONTS in fonts.reason


def test_webkit_font_aliases_preserve_spacing(monkeypatch, tmp_path):
    import shutil
    import subprocess
    import xml.etree.ElementTree as ET

    monkeypatch.setattr(webkit, "_fc_match", lambda conf, home, generics: dict.fromkeys(generics, "Noto Sans CJK JP"))
    env = {"platform": "MacIntel", "fonts": {"families": ["YuGothic"], "aliases": {"YuGothic": "Noto Sans CJK JP"}}}
    _families, conf_text = webkit.session_fonts(env, None, tmp_path, apple=True)
    rules = ET.fromstring(conf_text).findall("match[@target='pattern']")
    matched = [
        m
        for m in rules
        if m.find("test[@name='family'][@ignore-blanks='false']") is not None
        and m.findtext("test/string") == "YuGothic"
    ]
    assert len(matched) == 1
    assert matched[0].findtext("edit[@name='family'][@mode='prepend'][@binding='same']/string") == "Noto Sans CJK JP"
    if shutil.which("fc-pattern"):
        conf = tmp_path / "webkit.conf"
        conf.write_text(conf_text, encoding="utf-8")

        def first(name):
            return subprocess.check_output(
                ["fc-pattern", "-c", "-f", "%{family[0]}", name],
                env={"FONTCONFIG_FILE": str(conf)},
                text=True,
            )

        assert first("YUGOTHIC") == "Noto Sans CJK JP"
        assert first("Yu Gothic") == "Yu Gothic"


def test_a_macs_safari_session_names_faces_as_coretext_does(monkeypatch, tmp_path):
    """Safari on macOS 27.2 finds Al Bayan by its Arabic name "البيان", Geeza Pro by "جيزة" (not by its
    Persian or Hindi name), a legacy family ("Noto Sans Armenian Blk") and not "Arial Negrita", which fontconfig lists:
    a Mac Safari session's scan rules give each face CoreText's names after the set's own (before them the closed set
    deletes every family); an iPhone's and a Chrome identity's sessions have none of them."""
    from lds.runtime.browser import emulation

    monkeypatch.setattr(webkit, "_fc_match", lambda conf, home, generics: dict.fromkeys(generics, "Geeza Pro"))
    mac = {"user_agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
           "Version/27.2 Safari/605.1.15", "platform": "MacIntel", "fonts": {"families": ["Geeza Pro"], "aliases": {}}}  # fmt: skip
    rules = emulation.coretext_localized_rules()
    _families, conf = webkit.session_fonts(mac, None, tmp_path, apple=True)
    geeza = '<test name="postscriptname"><string>GeezaPro</string></test><edit name="family" mode="append_last">'
    assert geeza + "<string>جيزة</string></edit>" in rules and "گیزا پرو" not in rules and "गीज़ा" not in rules
    assert "<string>البيان</string>" in rules and "<string>Noto Sans Armenian Blk</string>" in rules
    arial = rules[rules.index("<string>Arial-BoldMT</string>") :].split("</match>")[0]
    assert '<edit name="fullname" mode="delete_all"/>' in arial and "Arial Negrita" not in arial
    assert "<string>Arial Bold</string></edit>" in arial  # its English full name stays
    assert rules in conf and conf.index('<edit name="family" mode="delete_all"/>') < conf.index(rules)
    iphone = {**mac, "user_agent": mac["user_agent"].replace("Macintosh; Intel Mac OS X 10_15_7", "iPhone; CPU iPhone "
              "OS 19_2 like Mac OS X"), "platform": "iPhone", "mobile": True}  # fmt: skip
    assert rules not in webkit.session_fonts(iphone, None, tmp_path, apple=True)[1]
    assert rules not in webkit.session_fonts(mac, None, tmp_path)[1]  # not apple: Chrome's text


def test_a_safari_sessions_design_generics_alias_new_york_sf_rounded_and_sf_mono(monkeypatch, tmp_path):
    """Safari 27.2 draws ui-serif in New York, ui-rounded in SF Rounded and ui-monospace in SF Mono;
    WebKitGTK takes them as family names, which a Safari session's fontconfig aliases where its set has the hidden
    family (the resolver adds .SF NS Rounded and .SF NS Mono to a Mac Safari identity's set); a Chrome session not."""
    monkeypatch.setattr(webkit, "_fc_match", lambda conf, home, generics: dict.fromkeys(generics, "Helvetica"))
    env = {"fonts": {"families": ["Helvetica", ".New York", ".SF NS Mono"], "aliases": {}}}
    conf = webkit.session_fonts(env, None, tmp_path, apple=True)[1]
    assert "<family>ui-serif</family><prefer><family>.New York</family>" in conf
    assert "<family>ui-monospace</family><prefer><family>.SF NS Mono</family>" in conf
    assert "<family>ui-rounded</family>" not in conf  # not in the set
    assert "ui-serif" not in webkit.session_fonts(env, None, tmp_path)[1]


@pytest.mark.skipif(webkit.WINDOWS or webkit.MAC, reason="Linux's fontconfig tool")
def test_a_webkit_session_shows_a_face_only_under_the_sets_names(monkeypatch, tmp_path):
    """The session's closed fontconfig has Chromium's scan rules (emulation.fontconfig_scan): a face's other family
    names are no family a page finds; they rename families in the cache, so the session has its own, not the system's
    (whose faces keep every name)."""
    import shutil
    import subprocess

    if not shutil.which("fc-list"):
        pytest.skip("needs fontconfig")
    out = subprocess.run(["fc-list", "--format", "%{file}|%{index}|%{family}\n"], capture_output=True,
                         text=True).stdout  # fmt: skip
    faces = [x.split("|") for x in out.splitlines() if x.count("|") == 2 and "," in x]
    face = next((f for f in faces if f[0].startswith(tuple(webkit.FONT_DIRS))), None)
    if face is None:
        pytest.skip("no installed face with two family names")
    key, (first, extra, *_) = "|".join(face[:2]), face[2].split(",")
    monkeypatch.setattr(webkit, "_fc_match", lambda conf, home, generics: dict.fromkeys(generics, first))
    _families, conf = webkit.session_fonts({"fonts": {"families": [first], "aliases": {}}}, None, tmp_path)
    caches = [line.strip() for line in conf.splitlines() if "<cachedir>" in line]
    assert len(caches) == 1 and caches[0].startswith(f"<cachedir>{tmp_path / 'fontconfig'}/")  # its rule set's
    assert "/var/cache/fontconfig" not in conf and '<match target="scan">' in conf
    (tmp_path / "fonts.conf").write_text(conf)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "FONTCONFIG_FILE": str(tmp_path / "fonts.conf")}
    got = subprocess.run(["fc-list", "--format", "%{file}|%{index}|%{family}\n"], capture_output=True, text=True,
                         env=env).stdout  # fmt: skip
    assert [x for x in got.splitlines() if x.startswith(f"{key}|")] == [f"{key}|{first}"], extra


def test_the_system_fonts_css_names_are_not_compared():
    """A Safari profile's set names -apple-system (the system font's CSS alias, which the session's fontconfig
    maps); no capture lists it, so the resolver's row leaves it out, and the session's probe is compared without it
    (before, the iPhone's row was a MISMATCH even with every captured family seen)."""
    families = ["Damascus", "Helvetica", "Times"]
    planned = ExpectedRow(adapter="fonts", parameter="fonts.families", source=families, requested=families,
                          mechanism="NATIVE", plan="APPLY")  # fmt: skip
    env = {"fonts": {"families": ["-apple-system", *families], "aliases": {"-apple-system": "System Font"}}}
    row = by_parameter(engines._report([planned], env, {}, {"fonts.families": families}, {}))["fonts.families"]
    assert row["result"] == "APPLIED", row
    leak = {"fonts.families": [*families, "DejaVu Sans"]}
    assert by_parameter(engines._report([planned], env, {}, leak, {}))["fonts.families"]["result"] == "MISMATCH"
    short = {"fonts.families": families[1:]}  # a captured family the session does not show
    assert by_parameter(engines._report([planned], env, {}, short, {}))["fonts.families"]["result"] == "MISMATCH"
    # a Mac Chrome set's faces of CoreText's cascade lists (patch 0111) no capture's probe names, nor compared
    mac = {"fonts": {"families": [*families, "Noto Serif Myanmar", "Kefa III"], "aliases": {}}}
    row = by_parameter(engines._report([planned], mac, {}, {"fonts.families": families}, {}))["fonts.families"]
    assert row["result"] == "APPLIED", row


@pytest.mark.skipif(webkit.WINDOWS or webkit.MAC, reason="Linux's fontconfig tool")
def test_a_hidden_font_has_no_full_name_in_the_session(monkeypatch, tmp_path):
    """An iPhone's WebKit session: a font that only stands in (an alias target, a hidden fallback) is renamed in a
    request under its own name, but a lookup by full or PostScript name lists faces without request rules (FcFontList:
    WebKit patch 0055's full-name match under LDS_APPLE_CSS, Chrome's local()) and found "DejaVu Sans" and "Liberation
    Sans". At scan time such a face loses both names; the alias and the fallback still reach it by family."""
    import shutil
    import subprocess

    if not shutil.which("fc-list"):
        pytest.skip("needs fontconfig")
    out = subprocess.run(["fc-list", "--format", "%{family[0]}|%{fullname[0]}|%{postscriptname}\n"],
                         capture_output=True, text=True).stdout  # fmt: skip
    named = sorted({tuple(x.split("|")) for x in out.splitlines() if x.count("|") == 2 and all(x.split("|"))})
    if len({f for f, _n, _p in named}) < 2:
        pytest.skip("needs two installed families with full names")
    (keep, keep_full, _), (stand_in, full, ps) = named[0], next(x for x in named if x[0] != named[0][0])
    monkeypatch.setattr(webkit, "_fc_match", lambda conf, home, generics: dict.fromkeys(generics, keep))
    env = {"fonts": {"families": [keep, "Device Font"], "aliases": {"Device Font": stand_in}}}
    _families, conf = webkit.session_fonts(env, None, tmp_path)
    (tmp_path / "fonts.conf").write_text(conf)
    fc = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "FONTCONFIG_FILE": str(tmp_path / "fonts.conf")}

    def run(*argv: str) -> str:
        return subprocess.run(argv, capture_output=True, text=True, env=fc).stdout

    assert run("fc-list", f":fullname={full}", "family") == "" and run("fc-list", f":postscriptname={ps}", "file") == ""
    assert run("fc-pattern", "-c", "--format", "%{family[0]}", stand_in) == HIDDEN_FAMILY  # renamed by its own name
    assert run("fc-match", "--format", "%{family[0]}", "Device Font") == stand_in  # the alias still draws with it
    assert run("fc-list", f":fullname={keep_full}", "family")  # the set's own faces keep their names


# Linux's WebKitGTK prefix: /opt/lds-webkitgtk-*, its .so, LD_LIBRARY_PATH, xvfb-run and pulseaudio (Windows' prefix:
# test_webkit_windows)
@pytest.fixture
def linux_port(monkeypatch):
    """The Linux port's constants (set at import: a Mac's are the Cocoa port's), for the tests of a WebKitGTK prefix."""
    monkeypatch.setattr(webkit, "MAC", False)
    monkeypatch.setattr(webkit, "ABSENT", {})
    monkeypatch.setattr(webkit, "BUILD", "native/webkit/build.sh")


def linux_prefix(test):
    """A test of the Linux WebKitGTK prefix (xvfb-run, pulseaudio, LD_LIBRARY_PATH): on any POSIX host as Linux's."""
    test = pytest.mark.usefixtures("linux_port")(test)
    return pytest.mark.skipif(sys.platform == "win32", reason="the Linux WebKitGTK prefix, xvfb-run, pulseaudio")(test)


def fake_prefix(
    root: Path,
    name: str = "lds-webkitgtk-2.52.6",
    built_at: str = "2026-11-19T00:00:00Z",
    lib_name: str = "libwebkit2gtk-4.1.so.0.21.10",
    **extra,
):
    """A prefix with a stand-in library and a manifest that matches it (`extra` overrides manifest keys)."""
    import hashlib

    where = root / name
    lib = where / "lib" / lib_name
    lib.parent.mkdir(parents=True)
    lib.write_bytes(b"stand-in for libwebkit2gtk")
    data = {"lib": f"lib/{lib_name}", "lib_sha256": hashlib.sha256(lib.read_bytes()).hexdigest(),
            "built_at": built_at, "webkit_version": "2.52.6", "features": ["gamepad", "webrtc", "no_such_feature"],
            "not_built": {"apple_pay": "Cocoa only"}, "patches": [{"name": "0008-lds-build-features.patch"}]}  # fmt: skip
    (where / webkit.MANIFEST).write_text(json.dumps({**data, **extra}))
    return where


PRECISION = {f"{s}.{p}": [127, 127, 23] if p.endswith("FLOAT") else [31, 30, 0] for s, p in
             (k.split(".") for k in webkit.PRECISIONS)}  # the iPhone 17e's capture: highp everywhere  # fmt: skip
GL_FEATURES = frozenset({"webgl_workers", "webgl_caps", "webgl_msl"})


def iphone_gl(**values) -> dict[str, DeviceSnapshotDoc]:
    """The Safari fixture with the device's WebGL as the capture records it (webgl.precision's real keys, Safari's
    WEBGL_debug_shaders)."""
    apis = {**SAFARI_APIS, "webgl": True, "offscreen_canvas": True}
    gl = {"capabilities.apis": apis, "gpu.webgl.precision": PRECISION,
          "gpu.webgl.extensions": ["EXT_sRGB", "WEBGL_debug_renderer_info", "WEBGL_debug_shaders"]}  # fmt: skip
    return docs_of(safari_doc(**{**gl, **values}))


def test_the_device_webgl_needs_webkit_patches_0017_to_0019(monkeypatch):
    """The device's WebGL beyond env.webgl_caps goes to the engine only where the library has its patch
    (0017 WebGL in workers with the AllowWebGLInWorkers switch, never one without the other; 0018 precision; 0019 the
    Metal translated source of an Apple device that offered WEBGL_debug_shaders), and a run checks the library it loads
    for exactly those markers."""
    import subprocess
    from types import SimpleNamespace

    docs = iphone_gl()
    want = {"workers": True, "precision": PRECISION, "translated_source": "msl"}
    assert engines.webkit_surface(docs, GL_FEATURES)["webgl"] == want
    assert "webgl" not in engines.webkit_surface(docs)  # no 0017-0019
    assert engines.webkit_surface(docs, frozenset({"webgl_workers"}))["webgl"] == {"workers": True}
    old = iphone_gl(**{"gpu.webgl.precision": {"vertex_high_float": [127, 127, 23]}})  # an older collector's shape
    assert "precision" not in engines.webkit_surface(old, GL_FEATURES)["webgl"]
    no_offscreen = iphone_gl(**{"capabilities.apis": {**SAFARI_APIS, "webgl": True, "offscreen_canvas": False}})
    assert "workers" not in engines.webkit_surface(no_offscreen, GL_FEATURES)["webgl"]
    params = webkit.engine_env({}, webgl=want)
    assert params["LDS_WEBGL_IN_WORKERS"] == "1" and params["LDS_WEBGL_TRANSLATED_SOURCE"] == "msl"
    assert params["LDS_WEBGL_PRECISION"].split(";")[0] == "VERTEX_SHADER.LOW_FLOAT=127,127,23"
    assert params["LDS_WEBGL_PRECISION"].count("=") == 12
    seen: dict = {}

    def fake_run(cmd, *, input, env, **kw):
        seen.update(req=json.loads(input), env=env)
        return SimpleNamespace(stdout=json.dumps({"ok": True, "result": "1"}), stderr="")

    monkeypatch.setattr(webkit, "status", lambda: ("ok", "/x/libwebkit2gtk-4.1.so.0"))
    monkeypatch.setattr(webkit, "features", lambda: GL_FEATURES)
    monkeypatch.setattr(webkit, "session_fonts", lambda env, font_dir, tmp, **kw: (["Times"], "<fontconfig/>"))
    monkeypatch.setattr(webkit, "_audio_server", lambda directory, env: None)
    monkeypatch.setattr(webkit, "_stop", lambda proc: None)
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.delenv("LDS_WEBGL_IN_WORKERS", raising=False)
    for webgl in ({"workers": True}, None):
        webkit.run({}, "about:blank", webgl=webgl)
        on = webgl is not None
        assert ("LDS_WEBGL_IN_WORKERS" in seen["env"]) is on and ("LDS_WEBGL_IN_WORKERS" in seen["req"]["markers"]) is on
        assert seen["req"]["switches"].get(webkit.WEBGL_IN_WORKERS) is (True if on else None)
    assert webkit.WEBGL_GPU_PROCESS not in seen["req"]["switches"]  # a prefix without 0072: WebGL stays in-process
    # 0072: with 0071's SwiftShader, WebGL in the GPU process (the stock switch); without 0071 never
    for have, on in ((GL_FEATURES | {"webgl_swiftshader", "webgl_gpu_process"}, True), (GL_FEATURES | {"webgl_gpu_process"}, None)):
        monkeypatch.setattr(webkit, "features", lambda have=have: have)
        webkit.run({}, "about:blank")
        assert seen["req"]["switches"].get(webkit.WEBGL_GPU_PROCESS) is on, have
    # 0038's portable raster: the 2D canvas on Skia's CPU raster (the stock switch off), never the host's GL
    raster, apple = GL_FEATURES | {"portable_raster"}, {"raster": "apple"}
    for have, device, off in ((raster, apple, False), (raster, None, None), (GL_FEATURES, apple, None)):
        monkeypatch.setattr(webkit, "features", lambda have=have: have)
        webkit.run({}, "about:blank", device=device)
        assert seen["req"]["switches"].get(webkit.CANVAS_GPU) is off, (have, device)


def test_the_device_webgl_caps_on_webkit_lower_angle_caps():
    """env.webgl_caps on a WebKit session (patch 0018): the device's allow-lists and every limit ANGLE's caps take,
    shader-visible ones included (not only Chromium 0005's sizes); WebKit's own lists are not probed, so the report
    names what this host lacks and a device value above the host's is UNSUPPORTED there, never a MISMATCH."""
    gl = {"gpu.webgl.extensions": ["EXT_sRGB", "WEBGL_debug_shaders", "WEBGL_compressed_texture_pvrtc",
                                   "WEBGL_depth_texture"],
          "gpu.webgl2.extensions": [],
          "gpu.webgl.limits": {"MAX_TEXTURE_SIZE": 16384, "MAX_TEXTURE_IMAGE_UNITS": 16, "MAX_VARYING_VECTORS": 31},
          "gpu.webgl2.limits": {"MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS": 128, "MIN_PROGRAM_TEXEL_OFFSET": -8,
                                "MAX_ELEMENTS_VERTICES": 2147483647}}  # fmt: skip
    docs = iphone_gl(**gl)
    prof = LabProfileCreate(name="p", source_snapshot_id="s1")
    patched = HostInfo("linux", None, True, {"Arial"}, webkit=True, webkit_features=GL_FEATURES)
    r = resolve(prof, {"s1": docs["gpu"]}, patched)
    rows = {x.parameter: x for x in r.rows}
    caps = env_of(r)["webgl_caps"]
    assert caps["ext1"] == sorted(gl["gpu.webgl.extensions"]) and caps["ext2"] == []
    # the size limits as on Chromium; the others apart (webkit_limits), which Chromium's switch never carries
    assert caps["limits"] == {"MAX_TEXTURE_SIZE": 16384}
    assert caps["webkit_limits"]["MAX_TEXTURE_IMAGE_UNITS"] == 16 and caps["webkit_limits"]["MIN_PROGRAM_TEXEL_OFFSET"] == -8
    for p in ("gpu.webgl.extensions", "gpu.webgl.limits.MAX_TEXTURE_IMAGE_UNITS", "gpu.webgl.limits.MAX_VARYING_VECTORS"):
        assert (rows[p].plan, rows[p].mechanism, rows[p].accuracy) == ("APPLY", PATCHED, "bit_exact"), p
    assert (rows["gpu.webgl.precision"].mechanism, rows["gpu.webgl.precision"].accuracy) == (PATCH_REPORTED, "bit_exact")
    assert (rows["gpu.webgl.workers"].mechanism, rows["gpu.webgl.workers"].accuracy) == (PATCHED, "class")
    assert rows["gpu.webgl.translated_source"].requested == "msl"
    env = webkit.engine_env(env_of(r), webgl_caps=True)
    assert env["LDS_WEBGL2_EXTENSIONS"] == "none" and "MAX_TEXTURE_IMAGE_UNITS=16" in env["LDS_WEBGL_LIMITS"].split(",")
    assert "LDS_WEBGL_LIMITS" not in webkit.engine_env(env_of(r))  # a library without 0018 gets none of it
    # the report: the allow-list held although the host lacks PVRTC; a limit the host has less of is UNSUPPORTED
    seen = {"gpu.webgl.extensions": ["EXT_sRGB", "WEBGL_debug_shaders"], "gpu.webgl2.extensions": [],
            "gpu.webgl.limits.MAX_TEXTURE_SIZE": 16384, "gpu.webgl.limits.MAX_TEXTURE_IMAGE_UNITS": 16,
            "gpu.webgl.limits.MAX_VARYING_VECTORS": 31, "gpu.webgl.limits.MIN_PROGRAM_TEXEL_OFFSET": -8,
            "gpu.webgl.limits.MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS": 64,
            "gpu.webgl.limits.MAX_ELEMENTS_VERTICES": 2147483647, "gpu.webgl.precision": PRECISION,
            "gpu.webgl.workers": True, "gpu.webgl.translated_source": "glsl"}  # fmt: skip
    surface = engines.webkit_surface(docs, GL_FEATURES)
    rep = by_parameter(engines._report(r.rows, env_of(r), engines.webkit_expectations(docs), seen, surface,
                                       features=GL_FEATURES))  # fmt: skip
    assert rep["gpu.webgl.extensions"]["result"] == "APPLIED"
    lacks = rep["gpu.webgl.extensions.missing_on_host"]
    assert (lacks["result"], lacks["requested"]) == (
        "UNSUPPORTED", ["WEBGL_compressed_texture_pvrtc", "WEBGL_depth_texture"])  # fmt: skip
    # each with this host's cause (engines.HOST_GL_GAPS): Mesa has no PVRTC; 0046 backs depth textures
    assert "PowerVR" in lacks["reason"] and "0046" in lacks["reason"], lacks["reason"]
    feedback = rep["gpu.webgl.limits.MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS"]
    assert feedback["result"] == "UNSUPPORTED" and "allows only 64" in feedback["reason"]
    assert "llvmpipe" in feedback["reason"]  # the host GL's own limit, OpenGL ES and desktop GL alike
    for p in ("gpu.webgl.limits.MAX_VARYING_VECTORS", "gpu.webgl.limits.MIN_PROGRAM_TEXEL_OFFSET",
              "gpu.webgl.limits.MAX_ELEMENTS_VERTICES", "gpu.webgl.precision", "gpu.webgl.workers"):  # fmt: skip
        assert rep[p]["result"] == "APPLIED", rep[p]
    assert rep["gpu.webgl.translated_source"]["result"] == "MISMATCH"  # GLSL: 0019's MSL did not apply
    # with 0071 the causes are ANGLE's Vulkan backend's and SwiftShader's, the same on every host, never this host's GL
    vk = GL_FEATURES | {"webgl_swiftshader"}
    rep = by_parameter(engines._report(r.rows, env_of(r), engines.webkit_expectations(docs), seen, surface, features=vk))
    lacks = rep["gpu.webgl.extensions.missing_on_host"]["reason"]
    assert "VK_IMG_format_pvrtc" in lacks and "the same on every host" in lacks and "Mesa" not in lacks, lacks
    assert "llvmpipe" not in rep["gpu.webgl.limits.MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS"]["reason"]
    # without the patches: the same rows are UNSUPPORTED, each naming the patch it needs
    bare = {x.parameter: x for x in resolve(prof, {"s1": docs["gpu"]}, HostInfo("linux", None, True, {"Arial"},
                                                                                 webkit=True)).rows}  # fmt: skip
    for p, patch in (("gpu.webgl.workers", "0017"), ("gpu.webgl.precision", "0018"), ("gpu.webgl.limits", "0018"),
                     ("gpu.webgl.extensions", "0018"), ("gpu.webgl.translated_source", "0019")):  # fmt: skip
        assert bare[p].plan == "UNSUPPORTED" and patch in bare[p].reason, (p, bare[p].reason)


@linux_prefix
def test_the_webkit_backend_needs_its_tools_and_maps_optional_patches(monkeypatch, tmp_path):
    """status(): without fc-match WebKit is missing (a run would fail), without pulseaudio too for a library without
    0063 (a run would crash); without an LDS prefix
    the host's WebKitGTK is stock; a prefix whose manifest does not match its library is unverified; then the probe of
    the library the runner loads from the prefix decides: a base marker missing is a stock library, one 0007 marker
    missing is no touch feature (0017's no webgl_workers, 0018's no webgl_caps), and the manifest adds its build
    features (only those LDS knows)."""
    import shutil
    import subprocess
    import sys
    from types import SimpleNamespace

    where = fake_prefix(tmp_path)
    lib = where / "lib" / "libwebkit2gtk-4.1.so.0.21.10"
    monkeypatch.setenv(webkit.PREFIX_ENV, str(where))
    missing: list[str] = []
    loaded = {"lib": str(lib)}
    seen_env: list[dict] = []

    def probe(*a, **kw):
        seen_env.append(kw.get("env") or {})
        return SimpleNamespace(returncode=0, stdout=json.dumps({**loaded, "missing": missing}))

    monkeypatch.setattr(subprocess, "run", probe)
    monkeypatch.setattr(webkit, "SYS_PY", sys.executable)
    tools = {"xvfb-run", "pulseaudio", "fc-match"}
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}" if name in tools else None)
    built = {"gamepad", "webrtc"}
    optional = set(webkit.FEATURE_MARKERS)  # every optional patch's markers are in the library
    for case, want in (([], ("ok", optional | built)), (["LDS_POINTER"], ("ok", optional - {"touch"} | built)),
                       (["LDS_WEBGL_IN_WORKERS"], ("ok", optional - {"webgl_workers"} | built)),
                       (["LDS_WEBGL_PRECISION"], ("ok", optional - {"webgl_caps"} | built)),
                       (["LDS_NOISE_KEY"], ("stock", set())), (["LdsOrientationEventsEnabled"], ("stock", set()))):  # fmt: skip
        missing[:] = case
        webkit._probe.cache_clear()
        assert (webkit.status()[0], set(webkit.features())) == want, case
    # 0063 runs a session without an audio server; a library without it needs pulseaudio
    tools.discard("pulseaudio")
    for case, want in (([], "ok"), (["LDS_AUDIO_SINK"], "missing")):
        missing[:] = case
        webkit._probe.cache_clear()
        assert webkit.status()[0] == want, case
    assert "pulseaudio" in webkit.status()[1]
    tools.add("pulseaudio")
    # the runner loads the prefix's library and typelibs first
    assert seen_env[-1]["LD_LIBRARY_PATH"].split(":")[0] == str(where / "lib")
    assert seen_env[-1]["GI_TYPELIB_PATH"].split(":")[0] == str(where / "lib" / "girepository-1.0")
    missing[:] = []
    loaded["lib"] = "/usr/lib/x86_64-linux-gnu/libwebkit2gtk-4.1.so.0.21.10"  # not the prefix's
    webkit._probe.cache_clear()
    state, why = webkit.status()
    assert state == "stock" and "not the prefix's" in why, why
    loaded["lib"] = str(lib)
    webkit._probe.cache_clear()
    info = webkit.build_info()
    assert info and info["prefix"] == str(where) and info["patches"] == ["0008-lds-build-features.patch"], info
    lib.write_bytes(b"another library")  # replaced under a running LDS: the manifest no longer matches
    state, why = webkit.status()
    assert state == "unverified" and "replaced" in why and str(lib) in why, why
    assert webkit.build_info() is None and webkit.features() == frozenset()
    monkeypatch.delenv(webkit.PREFIX_ENV)
    monkeypatch.setattr(webkit, "OPT", tmp_path / "opt")
    webkit._probe.cache_clear()
    state, why = webkit.status()
    assert state == "stock" and "no LDS WebKitGTK prefix" in why and "native/webkit/build.sh" in why, why
    tools.discard("fc-match")
    webkit._probe.cache_clear()
    state, why = webkit.status()
    assert state == "missing" and "fc-match" in why
    webkit._probe.cache_clear()


@linux_prefix
def test_a_prefix_of_another_release_is_taken_by_its_manifest(monkeypatch, tmp_path):
    """build.sh names each release's library by its libtool triple (2.54.3: .so.0.24.6, 2.52.6: .so.0.21.10); the
    backend loads the library the manifest names and passes the source on."""
    import shutil
    import subprocess
    import sys
    from types import SimpleNamespace

    source = {"package": "webkit2gtk 2.54.3-1", "tarball_sha256": "03" * 32}
    where = fake_prefix(tmp_path, "lds-webkitgtk-2.54.3", lib_name="libwebkit2gtk-4.1.so.0.24.6",
                        webkit_version="2.54.3", source=source)  # fmt: skip
    lib = str(where / "lib" / "libwebkit2gtk-4.1.so.0.24.6")
    monkeypatch.setenv(webkit.PREFIX_ENV, str(where))
    monkeypatch.setattr(webkit, "SYS_PY", sys.executable)
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=json.dumps({"lib": lib, "missing": []})))  # fmt: skip
    webkit._probe.cache_clear()
    assert webkit.status() == ("ok", lib)
    info = webkit.build_info()
    assert info and info["source"] == source and info["lib"].endswith(".so.0.24.6"), info
    webkit._probe.cache_clear()


@linux_prefix
def test_the_webkit_prefix_is_the_configured_or_the_newest_built(monkeypatch, tmp_path):
    """LDS_WEBKIT_PREFIX wins; else the /opt/lds-webkitgtk-* whose manifest was built last (a directory without one,
    like a staged library, is not a prefix); the runner's paths put the prefix first."""
    opt = tmp_path / "opt"
    old = fake_prefix(opt, "lds-webkitgtk-2.52.6-s", built_at="2026-11-19T10:00:00Z")
    new = fake_prefix(opt, "lds-webkitgtk-2.52.6", built_at="2026-11-20T10:00:00Z")
    candidate = fake_prefix(opt, "lds-webkitgtk-2.52.6-candidate", built_at="2026-11-21T10:00:00Z")
    (opt / "lds-webkitgtk-2.52.6-rm").mkdir()
    monkeypatch.setattr(webkit, "OPT", opt)
    monkeypatch.delenv(webkit.PREFIX_ENV, raising=False)
    assert webkit.prefix() == new
    monkeypatch.setenv(webkit.PREFIX_ENV, str(candidate))
    assert webkit.prefix() == candidate
    monkeypatch.setenv(webkit.PREFIX_ENV, str(old))
    assert webkit.prefix() == old
    monkeypatch.setenv("LD_LIBRARY_PATH", "/x")
    monkeypatch.delenv("GI_TYPELIB_PATH", raising=False)
    assert webkit.runner_env(old) == {"LD_LIBRARY_PATH": f"{old}/lib:/x", "GI_TYPELIB_PATH": f"{old}/lib/girepository-1.0",
                                      "GST_PLUGIN_PATH": f"{old}/lib/gstreamer-1.0"}  # fmt: skip
    assert webkit.manifest(old)[0] is not None
    (old / webkit.MANIFEST).write_text("{}")
    assert webkit.manifest(old) == (None, f"{old / webkit.MANIFEST} names no library and SHA-256 (build the prefix "
                                          f"with {webkit.BUILD})")  # fmt: skip


def test_build_features_are_switched_off_unless_asked(monkeypatch):
    """Every session sets every build feature switch of the prefix: off unless run(build_features=...) asks; a feature
    the prefix lacks, or one LDS does not know, is refused before anything runs."""
    import subprocess

    monkeypatch.setattr(webkit, "status", lambda: ("ok", "/x/lib.so"))
    monkeypatch.setattr(webkit, "features", lambda: frozenset({"gamepad", "touch"}))
    with pytest.raises(webkit.WebKitUnavailable, match="lacks build features webrtc"):
        webkit.run({}, "about:blank", build_features={"webrtc"})
    with pytest.raises(ValueError, match="no WebKit build features touch"):
        webkit.run({}, "about:blank", build_features={"touch"})
    sent: list[dict] = []

    def runner(cmd, input, **kw):
        sent.append(json.loads(input))
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(webkit, "_audio_server", lambda *a: SimpleProc())
    monkeypatch.setattr(webkit, "session_fonts", lambda env, font_dir, tmp, **kw: (["DejaVu Sans"], "<fontconfig/>"))
    monkeypatch.setattr(subprocess, "run", runner)
    with pytest.raises(RuntimeError, match="did not answer"):
        webkit.run({}, "about:blank", build_features={"gamepad"})
    mac_own = {"WebAuthentication": False} if webkit.MAC else {}  # mac/0028: off without the device's answers
    assert sent[0]["switches"] == {sw: name == "gamepad" for name, sws in webkit.BUILD_SWITCHES.items() for sw in sws
                                   } | mac_own | NO_WEBTRANSPORT  # fmt: skip
    assert sent[0]["switches"]["Gamepads"] and not sent[0]["switches"]["WebRTCEncodedTransform"]


class SimpleProc:
    """A stand-in audio server process for webkit.run's cleanup."""

    def terminate(self) -> None: ...

    def wait(self, timeout: float | None = None) -> int:
        return 0


def test_report_names_the_engine_build_it_ran_on():
    """An INFO row says which LDS WebKitGTK prefix the session ran: its verified manifest, the build features (each off
    unless a row applies it) and what the GTK port cannot build."""
    docs = docs_of(safari_doc())
    r = plan()
    expect = engines.webkit_expectations(docs)
    build = {"prefix": "/opt/lds-webkitgtk-2.52.6", "webkit_version": "2.52.6", "lib_sha256": "ab" * 32,
             "features": ["webrtc", "gamepad"], "not_built": {"web_authn": "no transport", "apple_pay": "Cocoa"}}  # fmt: skip
    rows = by_parameter(engines._report(r.rows, env_of(r), expect, {}, {}, build=build))
    row = rows["browser.engine_build"]
    ReportRow.model_validate(row)
    assert (row["result"], row["mechanism"], row["observed"]) == ("INFO", engines.port_text(engines.ENGINE_BUILD),
                                                                  build), row  # fmt: skip
    assert "webrtc, gamepad" in row["reason"] and "apple_pay, web_authn" in row["reason"], row["reason"]
    assert "browser.engine_build" not in by_parameter(engines._report(r.rows, env_of(r), expect, {}, {}))


def test_resolved_webkit_plan_has_no_chromium_claims():
    """The lab profile's preview for a WebKit device on a WebKitGTK host: what the session applies has the WebKit
    runner's mechanism, everything else is UNSUPPORTED with the WebKit reason; a host without WebKitGTK keeps the
    Chromium plan."""
    r = plan(**CHROMIUM_ONLY)
    rows = {x.parameter: x for x in r.rows}
    webkit_mechanisms = {*engines.MECHANISM.values(), engines.OWN, engines.PREFERENCE, engines.BUILT}
    for x in r.rows:
        if x.plan == "APPLY":
            assert x.mechanism in webkit_mechanisms, x
        if x.plan == "UNSUPPORTED":
            assert x.mechanism == "UNSUPPORTED" and x.alternative == ON_DEVICE, x
    for p in NOT_APPLIED:
        assert rows[p].plan == "UNSUPPORTED" and rows[p].reason, p
    noise = rows["fingerprint.noise"]  # LDS_NOISE_KEY (native/webkit 0006), with the noise mode's own reason
    assert (noise.plan, noise.mechanism) == ("APPLY", PATCHED) and "0006" in noise.reason and "static seed" in noise.reason
    assert next(x for x in r.rows if x.parameter == "audio.offline_render_hash").reason.startswith("profile noise on")
    # no WebKit patch 0018 here: the WebKit library's, not Chromium's patch 0005 (which this host's build has)
    assert rows["gpu.webgl.limits"].plan == "UNSUPPORTED" and "WebKit patch 0018" in rows["gpu.webgl.limits"].reason
    # engine parameters of the patched WebKitGTK (native/webkit); the font set by fontconfig, as on Chromium
    for p in ("platform.navigator_platform", "cpu.logical_processors"):  # reported values of the patched engine
        assert (rows[p].plan, rows[p].mechanism) == ("APPLY", PATCH_REPORTED) and "native/webkit" in rows[p].reason, p
    gpu = rows["gpu.webgl.unmasked_vendor"]  # the snapshot's "Apple Inc." is WebKit's own: nothing passed
    assert (gpu.plan, gpu.mechanism, gpu.reason) == ("APPLY", engines.OWN, engines.SAFARI_GPU_REASON)
    assert (rows["fonts.families"].plan, rows["fonts.families"].mechanism) == ("APPLY", "NATIVE")
    assert rows["browser.locale"].mechanism == "NATIVE" and "locale -a" in rows["browser.locale"].reason
    assert rows["client_hints"].plan == "INFO"  # WebKit has no Client Hints, like the device: nothing to empty
    masked = {x.parameter: x for x in plan(configuration_settings={"webgl": {"identity": "masked"}}).rows}
    gpu = masked["gpu.webgl.unmasked_vendor"]  # Safari's generalised string, WebKit's own
    assert (gpu.plan, gpu.mechanism, gpu.requested) == ("APPLY", engines.OWN, "Apple Inc.") and "Safari" in gpu.reason
    # the WebKit host gets an honest engine warning: a verify and the interactive session, its conditions, what is not applied
    issue = next(i for i in r.issues if i.code == "engine_not_reproducible")
    for word in ("WebKitGTK", "not applied", "profile noise", "locale -a", "native/webkit", "interactive WebKit session"):
        assert word in issue.message, word
    chromium = {x.parameter: x for x in plan(webkit_here=False, **CHROMIUM_ONLY).rows}
    assert (chromium["fingerprint.noise"].plan, chromium["fingerprint.noise"].mechanism) == ("APPLY", "NATIVE (LDS patch)")


def test_webkit_cpu_throttling_is_a_cgroup_quota_where_lds_has_a_delegated_cgroup():
    """CPU throttling on WebKit: an OS quota (cgroup cpu.max) where systemd delegates a cgroup to LDS, labelled as a
    whole-process quota; its row reports the measured slowdown. Without delegation: UNSUPPORTED, saying what
    lds.service needs, in the plan, the report, the engine warning and the capability matrix."""
    quota = HostInfo("linux", host().build, True, {"Arial"}, webkit=True, cpu_quota=True)
    perf_settings = {"mode": "manual", "cpu_rate": 2, "categories": ["cpu", "gpu", "audio"]}
    prof = LabProfileCreate(name="p", source_snapshot_id="s1", **{**CHROMIUM_ONLY, "performance_settings": perf_settings})
    r = resolve(prof, {"s1": safari_doc()}, quota)
    rows = {x.parameter: x for x in r.rows}
    row = rows["cpu_throttling_rate"]
    assert (row.plan, row.mechanism, row.requested) == ("APPLY", engines.CGROUP, 2)
    assert "whole-process" in row.reason and "main thread" in row.reason  # the difference from Chromium, said
    for p in ("throttling.gpu", "throttling.audio"):  # not Chromium's DevTools reason on WebKit
        assert rows[p].plan == "UNSUPPORTED" and rows[p].reason == engines.WEBKIT_REASON[p], rows[p]
    issue = next(i for i in r.issues if i.code == "engine_not_reproducible")
    assert "cgroup cpu.max" in issue.message and "Delegate=yes" not in issue.message
    expect = engines.webkit_expectations(docs_of(safari_doc()))
    base = {"cpu.sort": 60.0, "cpu.matmul": 30.0}
    perf = {"mode": "manual", "rate": 1.7, "tolerance": 0.25, "base": base,
            "measured": {"cpu.sort": 126.0, "cpu.matmul": 57.0}, "calibration": {"status": "within_tolerance"}}  # fmt: skip
    t = by_parameter(engines._report(r.rows, env_of(r), expect, {}, {}, perf))["cpu_throttling_rate"]
    assert (t["result"], t["mechanism"], t["requested"]) == ("WITHIN_TOLERANCE", engines.CGROUP, 2)
    assert t["observed"]["rate"] == 1.7 and t["observed"]["slowdown"] == pytest.approx(2.0)
    assert engines.QUOTA_NOTE in t["reason"]
    slow = {**perf, "measured": {"cpu.sort": 240.0, "cpu.matmul": 120.0}}  # x4 for a requested x2
    t = by_parameter(engines._report(r.rows, env_of(r), expect, {}, {}, slow))["cpu_throttling_rate"]
    assert t["result"] == "OUT_OF_TOLERANCE" and t["observed"]["slowdown"] == pytest.approx(4.0)
    t = by_parameter(engines._report(r.rows, env_of(r), expect, {}, {}, None))["cpu_throttling_rate"]
    assert t["result"] == "MISMATCH"  # not measured: never reported as applied
    relative = {**perf, "mode": "relative", "target": {"cpu.sort": 120.0, "cpu.matmul": 60.0}}
    t = by_parameter(engines._report(r.rows, env_of(r), expect, {}, {}, relative))["cpu_throttling_rate"]
    assert t["result"] == "WITHIN_TOLERANCE" and t["observed"]["error"] == pytest.approx(0.05)
    # no delegated cgroup: UNSUPPORTED everywhere, with what lds.service needs
    off = {x.parameter: x for x in plan(**CHROMIUM_ONLY).rows}["cpu_throttling_rate"]
    assert (off.plan, off.mechanism) == ("UNSUPPORTED", "UNSUPPORTED")
    assert off.reason.startswith("lds.service needs Delegate=yes"), off.reason
    issue = next(i for i in plan(**CHROMIUM_ONLY).issues if i.code == "engine_not_reproducible")
    assert "lds.service needs Delegate=yes" in issue.message
    group = "performance: CPU throttling on WebKit (whole process)"
    on = {x["group"]: x for x in apply_rows(quota)}[group]
    assert (on["status"], on["mechanism"]) == ("partial", engines.CGROUP) and "main-thread" in on["reason"]
    why = "lds.service needs Delegate=yes: /sys/fs/cgroup/system.slice/lds.service is not delegated to LDS"
    no = HostInfo("linux", host().build, True, set(), webkit=True, cpu_quota_reason=why)
    assert {x["group"]: x for x in apply_rows(no)}[group]["reason"] == why
    assert {x["group"]: x for x in apply_rows(no)}[group]["status"] == "unsupported"
    # the plan names this host's cause too, and GPU/audio do not claim a calibrated quota the host does not have
    rows = {x.parameter: x for x in resolve(prof, {"s1": safari_doc()}, no).rows}
    assert rows["cpu_throttling_rate"].plan == "UNSUPPORTED" and rows["cpu_throttling_rate"].reason.startswith(why)
    for p in ("throttling.gpu", "throttling.audio"):
        assert rows[p].reason.startswith(why) and "calibrated" not in rows[p].reason, rows[p]


def test_a_webkit_session_ignores_the_profiles_chromium_calibration():
    """The lab profile's stored calibration is a Chromium DevTools rate: a WebKit session plans the cgroup quota at
    requested 1.0 and calibrates its own, whether that calibration says 'unsupported' or gives a rate."""
    quota = HostInfo("linux", host().build, True, {"Arial"}, webkit=True, cpu_quota=True)
    rate = {"host": quota.key, "target_snapshot_id": "s1", "rate": 3, "error": 0.1, "tolerance": 0.25,
            "status": "within_tolerance", "measured_at": "2026-11-14T10:00:00Z"}  # fmt: skip
    for cal in (rate, {**rate, "rate": 1, "error": 0.6, "status": "unsupported"}):
        perf = {"mode": "relative", "calibration": cal}
        prof = LabProfileCreate(name="p", source_snapshot_id="s1", **{**CHROMIUM_ONLY, "performance_settings": perf})
        row = {x.parameter: x for x in resolve(prof, {"s1": safari_doc()}, quota).rows}["cpu_throttling_rate"]
        assert (row.plan, row.mechanism, row.requested) == ("APPLY", engines.CGROUP, 1.0), row
    # the same calibration still holds for a Chromium session of this profile (no WebKit backend here)
    chromium = resolve(prof, {"s1": safari_doc()}, HostInfo("linux", host().build, True, {"Arial"}))
    row = {x.parameter: x for x in chromium.rows}["cpu_throttling_rate"]
    assert row.plan == "UNSUPPORTED" and "accelerate" in row.reason


async def test_a_stopped_webkit_calibration_keeps_the_measuring_lock_until_its_run_ends(monkeypatch):
    """asyncio cannot stop the thread of a WebKit control-set run: a stop waits for it, so the next session's
    calibration never overlaps an orphaned run."""
    import asyncio
    import threading
    from types import SimpleNamespace

    from lds.devicelab.sessions import Sessions

    started, release, ended = threading.Event(), threading.Event(), threading.Event()

    def control_set(*_a, **_k):
        started.set()
        release.wait(10)
        ended.set()
        return {"cpu.sort": 1.0}

    monkeypatch.setattr(engines, "webkit_control_set", control_set)
    s = Sessions(SimpleNamespace(), SimpleNamespace(fonts=SimpleNamespace(dir=None)))
    sess = SimpleNamespace(
        profile_doc={"profile": {"performance_settings": {"mode": "manual", "cpu_rate": 2}}, "host": {"key": "h"}},
        benchmark_results={"target": {"snapshot_id": "s1", "versions": {}, "medians": {}}},
    )

    async def calibrating():
        async with s._measuring:
            await s._webkit_throttle(sess, {}, {}, None)

    task = asyncio.create_task(calibrating())
    assert await asyncio.to_thread(started.wait, 10)
    task.cancel()
    await asyncio.sleep(0.2)
    assert s._measuring.locked() and not task.done()  # the run goes on, and so does the lock
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ended.is_set() and not s._measuring.locked()


def test_the_control_set_reaches_only_its_capture_page_past_the_route(monkeypatch):
    """WebKit loads LDS's loopback capture page itself (the route may run in the profile's namespace, which has no
    loopback of this host); every other request of the page still goes through the route; the full scan runs."""
    from types import SimpleNamespace

    from lds.core.errors import LdsError

    route, seen = SimpleNamespace(url="http://127.0.0.1:1"), []
    monkeypatch.setattr(webkit, "run", lambda env, url, **kw: seen.append((url, kw)))
    with pytest.raises(LdsError, match="no valid document"):  # the fake run posted nothing
        engines.webkit_control_set({}, {}, 1.0, None, route=route)  # type: ignore[arg-type]
    url, kw = seen[0]
    port = url.split("127.0.0.1:", 1)[1].split("/", 1)[0]
    assert kw["proxy"] == route.url and kw["bypass"] == [f"127.0.0.1:{port}"] and "scan=" not in url, seen
    with pytest.raises(LdsError, match="no valid document"):
        engines.webkit_control_set({}, {}, 1.0, None)
    assert seen[1][1]["proxy"] is None and seen[1][1]["bypass"] is None


def test_the_capture_page_reaches_the_echo_with_the_routes_certificate(monkeypatch):
    """The capture page fetches the lab's tls_echo_url through the route, whose proxy presents its own leaf
    for the echo's host; run_capture (webkit_verify's capture) allows WebKit that leaf, so browser.http_headers is
    observed instead of 'Load failed' under WebKit's fatal TLS errors; without an echo nothing is trusted."""
    from types import SimpleNamespace

    from lds.core.errors import LdsError

    echo, seen = "https://echo.example:8443/fp", []
    route = SimpleNamespace(url="http://127.0.0.1:1", trust=lambda url: {"echo.example": f"PEM of {url}"}, udp=None)
    monkeypatch.setattr(webkit, "run", lambda env, url, **kw: seen.append(kw))
    for kw in ({"route": route, "echo": echo}, {"route": route}, {"echo": echo}):
        with pytest.raises(LdsError, match="no valid document"):
            engines.run_capture({}, {}, (), **kw)  # type: ignore[arg-type]
    assert [s["trust"] for s in seen] == [{"echo.example": f"PEM of {echo}"}, None, None], seen


@pytest.mark.skipif(no_webkitgtk(), reason="WebKitGTK / xvfb not available on this host")
def test_the_webkit_control_set_runs_the_capture_pages_full_scan(monkeypatch):
    """The capture page's full scan (audio, media devices, ...) completes on WebKit with the session's own audio
    server, as on Chromium, instead of a benchmarks-only run that avoided GStreamer's device monitor."""
    from lds.diagnostics.browser import CAPTURE_PAGE

    if not CAPTURE_PAGE.is_file():
        pytest.skip("the capture page is not built (npm run build)")
    webkit_or_fail()
    pages, real = [], engines._CapturePage
    monkeypatch.setattr(engines, "_CapturePage", lambda *a: pages.append(real(*a)) or pages[-1])
    r = plan(**CHROMIUM_ONLY)
    medians = engines.webkit_control_set(env_of(r), docs_of(safari_doc()), 1.0, None)
    doc = json.loads(pages[0].result or b"{}")
    assert medians and {o["category"] for o in doc["observations"]} >= {"audio", "browser", "fonts", "gpu"}, doc


def test_capability_matrix_has_a_webkit_row():
    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": []}
    on = {r["group"]: r for r in apply_rows(HostInfo("linux", build, True, set(), webkit=True))}
    off = {r["group"]: r for r in apply_rows(HostInfo("linux", build, True, set()))}
    group = next(g for g in on if g.startswith("engine: WebKit"))
    assert on[group]["status"] == "partial" and "profile noise" in on[group]["reason"] and on[group]["mechanism"]
    assert "locale -a" in on[group]["reason"] and "LDS WebKitGTK prefix" in on[group]["reason"]  # conditions, said
    assert off[group]["status"] == "unsupported" and "WebKitGTK" in off[group]["reason"]
    # a stock WebKitGTK: unavailable, and the row says why (lds.runtime.webkit.status)
    why = "the WebKitGTK this host loads (/usr/lib/libwebkit2gtk-4.1.so.0) is not the LDS-patched library (no LDS_NOISE_KEY)"
    stock = {r["group"]: r for r in apply_rows(HostInfo("linux", build, True, set(), webkit_reason=why))}
    assert stock[group]["status"] == "unsupported" and why in stock[group]["reason"]
    # ... and a WebKit device's profile on that host gets the Chromium string-level warning with the reason
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": safari_doc()},
                HostInfo("linux", build, True, set(), webkit_reason=why))  # fmt: skip
    issue = next(i for i in r.issues if i.code == "engine_not_reproducible")
    assert "Blink" in issue.message and why in issue.message


@pytest.mark.skipif(no_webkitgtk(), reason="WebKitGTK / xvfb not available on this host")
def test_webkit_verify_reproduces_the_safari_surface_on_the_real_engine():
    from lds.diagnostics.browser import CAPTURE_PAGE

    if not CAPTURE_PAGE.is_file():  # SB10 below runs it: without it the run waits out its timeout
        pytest.skip("the capture page is not built (npm run build)")
    webkit_or_fail()  # the engine parameters need the patched library (native/webkit)
    docs = docs_of(safari_doc())
    r = plan(**CHROMIUM_ONLY)
    rep = engines.webkit_verify(env_of(r), docs, r.rows)
    by = {x["parameter"]: x["result"] for x in rep["rows"]}
    # the engine-distinguishing navigator surface matches the device on a real WebKit engine
    for k in ("user_agent_data", "device_memory", "battery", "network_info", "web_sql"):
        assert by[f"capabilities.apis.{k}"] == "APPLIED", (k, rep["rows"])
    for k in ("standalone", "audio_session"):  # native in the patched engine (native/webkit 0003/0004)
        assert by[f"capabilities.apis.{k}"] == "APPLIED", (k, rep["rows"])
    assert by["cpu.logical_processors"] == "APPLIED" and by["platform.navigator_platform"] == "APPLIED"
    assert by["platform.user_agent"] == "APPLIED" and by["display.screen"] == "APPLIED"
    assert by["display.device_pixel_ratio"] == "APPLIED"
    for p in ("platform.vendor", "display.color_depth", "browser.touch"):
        assert by[p] == "APPLIED", (p, rep["rows"])  # the engine's own value, as the plan said
    assert by["gpu.webgl.unmasked_renderer"] == "APPLIED"  # GPU identity "Apple GPU": WebKit's own
    # navigator.gpu/WebGPU is irreducible on this headless WebKit backend (no GPU): flagged UNSUPPORTED, not a fake
    assert by["capabilities.apis.gpu_webgpu"] == "UNSUPPORTED"
    for p in NOT_APPLIED:
        assert by[p] == "UNSUPPORTED", p
    noise = next(x for x in rep["rows"] if x["parameter"] == "fingerprint.noise")
    assert (noise["result"], noise["mechanism"]) == ("INFO", PATCHED)  # LDS_NOISE_KEY reached the engine
    assert all(x["mechanism"] for x in rep["rows"])
    # compare measurements from the capture page against the same snapshot on both WebKit builds.
    rows = by_parameter(rep)
    nan = rows["cpu.nan_sign"]
    expected_nan = 127 if "nan_canonical" in webkit.features() else 255
    assert nan["observed"] == expected_nan
    for p in ("cpu.nan_sign", "cpu.math", "render.text_metrics"):
        row = rows[p]
        assert row["reason"] and row["observed"] is not None, row
        assert row["result"] == ("APPLIED" if row["observed"] == row["source"] else "UNSUPPORTED"), row
    for p in ("render.canvas_geometry", "render.canvas_text", "audio.offline_render_hash"):  # profile noise is on
        assert rows[p]["result"] == "INFO" and rows[p]["reason"] == PROFILE_NOISE and rows[p]["observed"], rows[p]
    assert rows["render.canvas_encoders"]["observed"]["webp"] is None  # no WebP encoder on WebKit, as on Safari
    for p in ("render.canvas_noise", "audio.noise"):  # WebKitGTK adds no noise of its own
        assert (rows[p]["result"], rows[p]["observed"]["exact"]) == ("INFO", True), rows[p]


@pytest.mark.skipif(no_webkitgtk(), reason="WebKitGTK / xvfb not available on this host")
def test_webkit_font_probe_sees_the_family_every_generic_falls_back_to():
    """In the iPhone's font set without a Latin font, all three generics
    resolve to Noto Sans Adlam, so a width probe against the generics cannot see it; against the other families it
    found it can, and a family that is not in the set still changes nothing."""
    webkit_or_fail()
    families = ["Noto Nastaliq Urdu", "Noto Sans Adlam", "Noto Sans Armenian", "Noto Sans Kannada", "Noto Sans Myanmar"]
    if missing := [f for f in families if not webkit_families_installed(f)]:
        pytest.skip(f"not installed here: {missing}")
    planned = ExpectedRow(adapter="fonts", parameter="fonts.families", source=families, requested=families,
                          mechanism="NATIVE", plan="APPLY")  # fmt: skip
    env = {"fonts": {"families": families, "aliases": {}}}
    rep = engines.webkit_verify(env, docs_of(safari_doc()), [planned])
    row = by_parameter(rep)["fonts.families"]
    assert (row["result"], sorted(row["observed"])) == ("APPLIED", families), row
    assert row["accuracy"] == "class"


def with_values(doc: DeviceSnapshotDoc, **values) -> DeviceSnapshotDoc:
    """`doc` with "category.name" observations set (added where the capture lacks them, as a 1.3.0 collector's)."""
    d = doc.model_dump(mode="json")
    for key, value in values.items():
        cat, name = key.split(".", 1)
        found = [o for o in d["observations"] if (o["category"], o["name"]) == (cat, name)]
        if not found:
            found = [{"category": cat, "name": name, "source": "", "method": "api", "note": ""}]
            d["observations"].append(found[0])
        found[0]["value"], found[0]["status"] = value, "available"
    return DeviceSnapshotDoc.model_validate(d)


COLLECTOR_13 = {("display", n) for n in ("avail_left", "avail_top", "orientation_angle", "safe_area")}


def older(doc: DeviceSnapshotDoc) -> DeviceSnapshotDoc:
    """`doc` as a collector before 1.3.0 recorded it: without the 1.3.0 display observations and Safari event APIs."""
    keep = [o for o in doc.observations if (o.category, o.name) not in COLLECTOR_13]
    return doc.model_copy(update={"observations": keep})


def iphone_doc(**values) -> DeviceSnapshotDoc:
    """The iPhone 17e's Safari capture as collector 1.0.0 recorded it."""
    return with_values(older(safari_doc()), **{
        "platform.os_family": "ios", "platform.mobile": True, "platform.navigator_platform": "iPhone",
        "browser.max_touch_points": 5, "browser.touch": True, "display.screen_width": 390,
        "display.screen_height": 844, "display.avail_width": 390, "display.avail_height": 844,
        "display.inner_width": 390, "display.inner_height": 699, "display.outer_width": 390,
        "display.outer_height": 699, "display.device_pixel_ratio": 3, "display.orientation": "portrait-primary",
        "display.color_gamut": "p3", "display.dynamic_range": "high", **values})  # fmt: skip


# What the iPhone capture (collector 1.0.0: no Safari API set) gives the WebKit session for its API set: iOS Safari's API
# set from WebKit's own conditions, ARM's NaN and the correctly rounded Math the fixture's values fit, vDSP's FFT layout
IPHONE_SAFARI = {
    "notifications": False, "push": False, "speech_recognition": True, "managed_media_source": True,
    "media_source": "managed", "web_page_namespace": True, "airplay": True, "video_presentation_mode": True,
    "gamepad": True, "speech_synthesis": True, "ios_css": True, "picture_in_picture": True, "apple_pay": "can-pay",
    "audio_dsp": "apple", "nan": "arm", "math_library": "apple", "path_coverage": "apple", "coretext": "ios",
}  # fmt: skip
# Safari's on every Apple device since 17: the fixture is Safari 17.1's
SAFARI_17 = {
    "apple_ice": True, "safari_rtc": True, "rtc_reference_time": False, "canvas_color_space": True, "hyphenation": "safari",
    "image_decoders": "heif,tiff", "image_encoder": "safari", "media_capabilities": "safari",
    "media_requests": "safari", "webrtc_h265": True, "webrtc_vp9_profile2": True,
}  # fmt: skip
SAFARI_17_PREFS = {"WebRTCH265Codec": True, "WebRTCVP9Profile2Codec": True}
IPHONE_PREFS = {webkit.NOTIFICATIONS: False, webkit.PUSH: False, webkit.SPEECH_RECOGNITION: True,
                webkit.MANAGED_MEDIA_SOURCE: True}  # fmt: skip
EVERYTHING = frozenset({*webkit.PATCH_FEATURES, *webkit.BUILD_SWITCHES, "touch"})
PLATFORM_KEYS = ("media_types", "media_encode_types", "eme", "storage_api", "audio_gesture", "hls", "storage_quota", "accept_language",
                 "apple_css", "render_theme", "raster", "capture_devices", "speech_voices", "webauthn")  # fmt: skip
# Safari's navigator.storage and its AudioContext that waits for a gesture (stock preferences)
STORAGE = {**dict.fromkeys(webkit.STORAGE_API, True), webkit.AUDIO_GESTURE: True}
PLATFORM_ENV = ({n for ms in webkit.FEATURE_MARKERS.values() for n in ms} - set(webkit.FEATURE_MARKERS["touch"])) | {
    "WEBKIT_GST_ENABLE_HLS_SUPPORT"}


def test_an_iphone_capture_gives_the_webkit_session_its_screen_window_and_event_surface(monkeypatch):
    """The window, viewport, screen and Safari event surface from the snapshot; what collector 1.0.0 did not
    capture is iOS Safari's (accuracy class) and the plan says so."""
    docs = docs_of(iphone_doc())
    device = engines.webkit_device(docs)
    screen = {
        "window": {"inner": {"width": 390, "height": 699}, "outer": {"width": 390, "height": 699}},
        "avail": {"left": 0, "top": 0, "width": 390, "height": 844}, "color_gamut": "p3", "dynamic_range": "high",
        "orientation": {"type": "portrait-primary", "angle": 0}, "mobile": True, "touch_events": True,
        "gesture_events": "ios", "orientation_events": True, "device_orientation": "ios",
        **{k: device[k] for k in PLATFORM_KEYS},  # Safari's platform surfaces: test_safari_platform_surfaces...
    }  # fmt: skip
    assert {k: v for k, v in device.items() if k in screen} == screen
    # Safari's API set (its own test) and what its engine gives; an iPhone plays HEVC, but never says smooth
    assert device["media_grid"]["decode/hevc"] == "e" * 8 and device["media_grid"]["decode/h264"] == "E" * 8
    # what WebGL names the GPU selects the software renderer's arithmetic (test_gpu_arithmetic)
    gpu = {"mode": "device", "unmasked_renderer": "Apple GPU", "unmasked_vendor": "Apple Inc.", "webgpu": {}}
    assert device["gpu_identity"] == gpu
    rest = {k: v for k, v in device.items() if k not in screen and k not in ("media_grid", "gpu_identity")}
    assert rest == {**IPHONE_SAFARI, **SAFARI_17}
    monkeypatch.setattr(webkit, "plays_usac", lambda: False)  # xHE-AAC where the host's FFmpeg decodes it
    without = webkit.device_env(device)
    monkeypatch.setattr(webkit, "plays_usac", lambda: True)
    assert webkit.device_env(device) == {**without, "WEBKIT_GST_CAN_PLAY_USAC": "true"}
    assert {k: v for k, v in without.items() if k not in PLATFORM_ENV} == {
        "LDS_SCREEN_AVAIL": "0,0,390,844", "LDS_COLOR_GAMUT": "p3", "LDS_DYNAMIC_RANGE": "high",
        "LDS_SCREEN_ORIENTATION": "portrait-primary,0", "LDS_GESTURE_EVENTS": "ios", "LDS_DEVICE_ORIENTATION": "ios",
        "LDS_MOBILE_VIEWPORT": "1", "LDS_TOUCH_EVENTS": "touch",  # mac 0022's (GTK: present, as stock)
    }  # fmt: skip
    assert webkit.device_switches(device) == (
        {"device_orientation", "orientation_events", "encrypted_media"},
        {webkit.ORIENTATION_PERMISSION: True, webkit.SCREEN_ORIENTATION: True, **IPHONE_PREFS, **STORAGE, **SAFARI_17_PREFS,
         "InputTypeMonth": True, "InputTypeWeek": True, "DateTimeInputsEditableComponents": False, **NO_WEBTRANSPORT},
    )
    rows = {x.parameter: x for x in plan(iphone_doc()).rows}
    for k in engines.DEVICE_APIS:  # not captured: iOS Safari's, from WebKit's build conditions
        row = rows[f"capabilities.apis.{k}"]
        assert (row.plan, row.requested, row.accuracy) == ("APPLY", True, "class"), row
        assert "not captured" in row.reason, row
    prof = LabProfileCreate(name="p", source_snapshot_id="s1")  # a prefix without them (the Cocoa port's not_built)
    bare = {x.parameter: x for x in resolve(prof, {"s1": iphone_doc()}, host(webkit_features=frozenset())).rows}
    for k, feature in engines.DEVICE_API_FEATURES.items():
        row = bare[f"capabilities.apis.{k}"]
        assert (row.plan, row.mechanism) == ("UNSUPPORTED", "UNSUPPORTED") and feature in row.reason, row
    assert bare["capabilities.apis.touch_event"].plan == "APPLY"
    assert rows["capabilities.apis.touch_event"].mechanism == engines.OWN  # WebKitGTK has Touch Events itself
    assert rows["capabilities.apis.gesture_event"].mechanism == PATCHED
    assert rows["platform.mobile"].mechanism == PATCHED and rows["platform.mobile"].accuracy == "class"
    assert rows["display.viewport"].mechanism == engines.WINDOW
    assert rows["display.outer"].requested == {"width": 390, "height": 699}
    assert rows["display.avail"].accuracy == "plausible" and "availTop" in rows["display.avail"].reason
    assert rows["display.color_gamut"].accuracy == "bit_exact"
    for gone in ("display.avail_width", "display.outer_height", "display.orientation_angle"):
        assert gone not in rows  # display's INFO rows became the device rows above


def test_a_mac_capture_removes_the_touch_api_and_keeps_the_desktop_shape():
    """Safari on macOS has no Touch Events API; GestureEvent without handlers, the W3C DeviceOrientationEvent,
    the menu bar above the available area (not captured: plausible)."""
    device = engines.webkit_device(docs_of(older(safari_doc())))
    assert (device["touch_events"], device["gesture_events"], device["device_orientation"]) == (False, "mac", "w3c")
    assert device["avail"] == {"left": 0, "top": 25, "width": 1440, "height": 875}  # min(33, 900 - 875)
    rows = {r[1]: r for r in engines.device_plan(docs_of(older(safari_doc())))}
    assert rows["display.avail"][5] == "plausible"  # the menu bar's height is not the device's own value
    assert {r[1]: r for r in engines.device_plan(docs_of(safari_doc()))}["display.avail"][5] == "bit_exact"
    assert "mobile" not in device and "orientation_events" not in device
    env = webkit.device_env(device)
    assert env["LDS_TOUCH_EVENTS"] == "none" and "LDS_DEVICE_ORIENTATION" not in env and "LDS_MOBILE_VIEWPORT" not in env
    mac_prefs = {webkit.NOTIFICATIONS: True, webkit.PUSH: True, webkit.SPEECH_RECOGNITION: True,
                 webkit.MANAGED_MEDIA_SOURCE: True}  # fmt: skip
    assert webkit.device_switches(device) == (
        {"device_orientation", "encrypted_media"},
        {"InputTypeMonth": False, "InputTypeWeek": False, webkit.SCREEN_ORIENTATION: True,
         **mac_prefs, **STORAGE, **SAFARI_17_PREFS, **NO_WEBTRANSPORT},
    )
    assert {k: device[k] for k in SAFARI_17} == SAFARI_17
    assert device["media_grid"]["decode/hevc"] == "E" * 8  # a Mac's HEVC is smooth


def test_values_a_1_3_collector_captured_are_the_devices_own():
    """A recapture (collector 1.3.0) replaces the platform's values: bit_exact rows, the safe area applied."""
    apis = {**SAFARI_APIS, **dict.fromkeys(engines.DEVICE_APIS, True), "gesture_handlers": False}
    safe = {"auto": [0, 0, 0, 0], "cover": [47, 0, 34, 0]}
    doc = iphone_doc(**{"capabilities.apis": apis, "display.avail_left": 0, "display.avail_top": 0,
                        "display.orientation_angle": 0, "display.safe_area": safe})  # fmt: skip
    doc = doc.model_copy(update={"collector_version": "1.17.2"})  # auto is used only from collector 1.17.2
    rows = {r[1]: r for r in engines.device_plan(docs_of(doc))}
    exact = [p for p in rows if p.startswith(("display.", "capabilities.apis."))
             and p.removeprefix("capabilities.apis.") not in engines.SAFARI_APIS]  # collector 1.4.0's  # fmt: skip
    assert all(rows[p][5] == "bit_exact" for p in exact), rows
    assert rows["capabilities.apis.gesture_handlers"][3] is False  # the capture wins over iOS's rule
    device = engines.webkit_device(docs_of(doc))
    assert device["gesture_events"] == "mac" and device["safe_area"] == safe
    assert webkit.device_env(device)["LDS_SAFE_AREA_INSETS"] == "auto:0,0,0,0;cover:47,0,34,0"


def test_safe_area_auto_before_collector_1_17_2_is_not_requested():
    """Captures before collector 1.17.2 read safe_area.auto under the capturing page's viewport meta. The public
    capture page used viewport-fit=cover, so auto held cover's insets. Device Lab does not request that auto:
    a WebKit identity applies no insets on a page that never asked for cover; Chromium identities never apply
    safe-area insets. Cover of the old capture is still applied. Collector 1.17.2's own auto is used."""
    captured = {"auto": [47, 0, 34, 0], "cover": [47, 0, 34, 0]}
    old = iphone_doc(**{"display.safe_area": captured}).model_copy(update={"collector_version": "1.17.1"})
    rows = {r[1]: r for r in engines.device_plan(docs_of(old))}
    want = rows["display.safe_area"][3]
    assert want["auto"] == [0, 0, 0, 0] and want["auto"] != captured["auto"], want
    assert want["cover"] == [47, 0, 34, 0], want
    assert rows["display.safe_area"][5] == "plausible"
    device = engines.webkit_device(docs_of(old))
    assert device["safe_area"] == {"auto": [0, 0, 0, 0], "cover": [47, 0, 34, 0]}
    assert webkit.device_env(device)["LDS_SAFE_AREA_INSETS"] == "auto:0,0,0,0;cover:47,0,34,0"
    planned = {x.parameter: x for x in plan(old).rows}
    assert planned["display.safe_area"].requested == {"auto": [0, 0, 0, 0], "cover": [47, 0, 34, 0]}

    measured = {"auto": [0, 47, 21, 47], "cover": [0, 47, 21, 47]}
    current = iphone_doc(**{"display.safe_area": measured}).model_copy(update={"collector_version": "1.17.2"})
    device = engines.webkit_device(docs_of(current))
    assert device["safe_area"] == measured
    assert webkit.device_env(device)["LDS_SAFE_AREA_INSETS"] == "auto:0,47,21,47;cover:0,47,21,47"

    android = DeviceSnapshotDoc.model_validate(json.loads((FIXTURES / "android_chrome.json").read_text()))
    android = with_values(android, **{"display.safe_area": captured}).model_copy(update={"collector_version": "1.17.1"})
    chromium = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": android},
                       HostInfo("linux", host().build, True, {"Arial"}))
    assert all(x.parameter != "display.safe_area" or x.requested is None for x in chromium.rows)
    env = chromium.env.model_dump(mode="json", exclude_none=True) if chromium.env else {}
    assert "safe_area" not in env
    assert "LDS_SAFE_AREA_INSETS" not in env


def test_a_non_apple_device_has_no_webkit_device_rows():
    assert engines.device_plan(docs_of(with_values(safari_doc(), **{"platform.os_family": "android"}))) == []


def apple_host(features=EVERYTHING):
    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": FEATS}
    return HostInfo("linux", build, True, {"Arial"}, webkit=True, webkit_features=frozenset(features))


def iphone_plan(features=EVERYTHING, doc=None):
    prof = LabProfileCreate(name="p", source_snapshot_id="s1")
    return {x.parameter: x for x in resolve(prof, {"s1": doc or iphone_doc()}, apple_host(features)).rows}


def test_the_devices_appearance_and_motion_reach_a_webkit_session():
    """The runner's GTK settings show them; the capture's, never this host's, and a device's default without one."""
    doc = iphone_doc().model_dump(mode="json")
    keep = [o for o in doc["observations"] if o["name"] not in ("color_scheme", "reduced_motion")]
    seen = [{"category": "browser", "name": n, "value": x, "status": "available", "method": "api"}
            for n, x in (("color_scheme", "dark"), ("reduced_motion", True))]  # fmt: skip
    dark, bare = (DeviceSnapshotDoc.model_validate({**doc, "observations": o}) for o in (keep + seen, keep))
    rows = iphone_plan(doc=dark)
    for name, want in (("color_scheme", "dark"), ("reduced_motion", True)):
        row = rows[f"browser.{name}"]
        assert (row.plan, row.requested, row.mechanism) == ("APPLY", want, "NATIVE")
    prof = LabProfileCreate(name="p", source_snapshot_id="s1")
    env = env_of(resolve(prof, {"s1": dark}, apple_host()))
    assert (env["color_scheme"], env["reduced_motion"]) == ("dark", "reduce")
    env = env_of(resolve(prof, {"s1": bare}, apple_host()))
    assert env["reduced_motion"] == "no-preference" and "color_scheme" not in env


def test_safari_api_set_and_engine_output_reach_the_engine_only_with_the_prefixs_features():
    """Each parameter of patches 0025-0031 goes to the engine only when the prefix's manifest lists its
    feature; Gamepad, speech synthesis and iOS's CSS only when the prefix has the build feature; Notification,
    PushManager, ManagedMediaSource and webkitSpeechRecognition are stock preferences of every WebKitGTK."""
    device = engines.webkit_device(docs_of(iphone_doc()))
    patched = {"LDS_AUDIO_DSP": "apple", "JSC_ldsCanonicalNaNStores": "1", "JSC_ldsMathLibrary": "cr",
               "LDS_MEDIA_SOURCE": "managed", "LDS_WEB_PAGE_NAMESPACE": "1", "LDS_AIRPLAY": "1",
               "LDS_VIDEO_PRESENTATION_MODE": "1", "LDS_APPLE_PAY": "can-pay", "LDS_PICTURE_IN_PICTURE": "1",
               "LDS_PATH_COVERAGE": "apple", "LDS_SAFARI_RTC": "27", "LDS_IMAGE_ENCODER": "safari",
               "LDS_IMAGE_DECODERS": "heif,tiff", "LDS_MEDIA_REQUESTS": "safari",
               "LDS_MEDIA_CAPABILITIES": "safari"}  # fmt: skip
    assert {k: v for k, v in webkit.device_env(device, EVERYTHING).items() if k in patched} == patched
    assert not set(webkit.device_env(device)) & set(webkit.PATCH_FEATURES.values())  # a prefix without them: stock
    # 0051: CriOS; 0068: WebGPU's (engine_env, webgpu_env); 0071: WebGL on SwiftShader; 0074: noise per surface
    others = {"LDS_AUDIO_SAMPLE_RATE", "LDS_CRIOS_SCRIPTS", "LDS_WEBGPU_FEATURES", "LDS_WEBGL_SWIFTSHADER",
              "LDS_NOISE_SURFACES", "LDS_AUDIO_OUTPUT_LATENCY",  # 0076: engine_env's audio output
              "LDS_CORETEXT",  # 0084, 0183: Safari's text rules
              # 0190-0194, 0210: Safari's WebGL and WebGPU, a Mac's buffer limits (test_webkit_safari_gpu)
              "LDS_SAFARI_GPU", "LDS_SWIFTSHADER_BUFFERS",
              "LDS_FINGERPRINTING_PROTECTIONS",  # 0087: a Mac's Safari captured with it (test_device_accuracy)
              # the prefix's dictionaries, the locale, the ports, the captured codecs and the release's names
              # (test_webkit_safari_b, test_rtc_identity, test_webkit_safari27)
              "LDS_HYPHENATION_DIR", "LDS_UI_LOCALE", "LDS_ICE_PORTS", "LDS_WEBRTC_CODECS",
              "LDS_SAFARI_KEYS", "LDS_SAFARI_PLATFORM", "JSC_ldsSafari",
              # Safari 26.2's cookies and video planes, the profile's address on its network (test_webkit_partitions,
              # test_rtc_identity)
              "LDS_PARTITIONED_COOKIES", "LDS_EXTERNAL_TEXTURE", "LDS_RTC_LAN_ADDRESS",
              "LDS_LARGE_VIEWPORT"}  # fmt: skip
    assert set(patched) | others == set(webkit.PATCH_FEATURES.values())
    built, prefs = webkit.device_switches(device, EVERYTHING)
    assert {"gamepad", "speech_synthesis", *webkit.IOS_CSS} <= built and prefs[webkit.NOTIFICATIONS] is False
    assert not {"gamepad", "speech_synthesis", *webkit.IOS_CSS} & webkit.device_switches(device)[0]
    out = {"audio_output": {"sample_rate": 48000, "channels": 2}}
    assert webkit.engine_env(out, features={"audio_sample_rate"})["LDS_AUDIO_SAMPLE_RATE"] == "48000"  # 0025
    assert "LDS_AUDIO_SAMPLE_RATE" not in webkit.engine_env(out)
    for bad in (44100.5, True, 1000, 400000):
        assert "LDS_AUDIO_SAMPLE_RATE" not in webkit.engine_env({"audio_output": {"sample_rate": bad}},
                                                                 features={"audio_sample_rate"})  # fmt: skip
    mac = engines.webkit_device(docs_of(older(safari_doc())))
    assert "media_source" not in mac and "ios_css" not in mac and mac["notifications"] is True  # Safari on macOS
    android = engines.webkit_device(docs_of(with_values(safari_doc(), **{"platform.os_family": "android"})))
    assert not {"audio_dsp", "nan", "math_library", "web_page_namespace"} & set(android)


def test_the_plan_says_which_safari_apis_this_prefix_shows_and_by_what():
    """A stock preference is NATIVE everywhere, a build feature or an LDS patch only where the prefix has it;
    the rest of Safari's API set is UNSUPPORTED with what the prefix lacks."""
    rows = iphone_plan()
    mech = {k: rows[f"capabilities.apis.{k}"].mechanism for k in engines.SAFARI_APIS}
    assert mech["notifications"] == engines.PREFERENCE  # off on an iPhone: a stock preference
    assert mech["push"] == mech["managed_media_source"] == engines.OWN  # WebKitGTK has none and has it, as an iPhone
    assert mech["gamepad"] == mech["speech_synthesis"] == mech["ios_css"] == engines.BUILT
    for k in ("media_source", "web_page_namespace", "airplay", "video_presentation_mode", "apple_pay",
              "payment_request", "picture_in_picture"):  # fmt: skip
        assert mech[k] == PATCHED, k
    for k in engines.SAFARI_APIS:
        assert rows[f"capabilities.apis.{k}"].accuracy == "class", k  # not captured: iOS Safari's rule
    bare = iphone_plan(features=())
    for k in ("media_source", "web_page_namespace", "gamepad", "airplay", "ios_css", "apple_pay", "picture_in_picture"):
        row = bare[f"capabilities.apis.{k}"]
        assert (row.plan, row.mechanism) == ("UNSUPPORTED", "UNSUPPORTED") and "lacks" in row.reason, row
    assert bare["capabilities.apis.notifications"].mechanism == engines.PREFERENCE
    rate = iphone_plan(doc=iphone_doc(**{"audio.sample_rate": 48000}))["audio.sample_rate"]  # the iPhone 17e's
    assert (rate.mechanism, rate.requested, rate.accuracy) == (PATCHED, 48000, "bit_exact")  # 0025
    bare = iphone_plan(features=(), doc=iphone_doc(**{"audio.sample_rate": 48000}))
    assert bare["audio.sample_rate"].plan == "UNSUPPORTED" and "0025" in bare["audio.sample_rate"].reason
    assert rows["audio.sample_rate"].mechanism == engines.OWN  # the fixture's 44100: WebKitGTK's own


def test_apple_pay_answers_the_captured_can_make_payments_and_picture_in_picture_follows_the_capture():
    """0043, 0044 (collector 1.10.0): LDS_APPLE_PAY is the capture's ApplePaySession.canMakePayments() (can-pay
    without the answer: an Apple Pay device's), nothing without ApplePaySession; LDS_PICTURE_IN_PICTURE where the
    device has document.pictureInPictureEnabled; each only to a prefix that lists the patch, bit_exact once captured."""
    apis = {**SAFARI_APIS, "apple_pay": True, "payment_request": True, "picture_in_picture": True}
    answers = {"apple_pay.can_make_payments": False}
    doc = iphone_doc(**{"capabilities.apis": apis, "capabilities.answers": answers})
    device = engines.webkit_device(docs_of(doc))
    assert (device["apple_pay"], device["picture_in_picture"]) == ("cannot-pay", True)
    env = webkit.device_env(device, EVERYTHING)
    assert (env["LDS_APPLE_PAY"], env["LDS_PICTURE_IN_PICTURE"]) == ("cannot-pay", "1")
    assert not {"LDS_APPLE_PAY", "LDS_PICTURE_IN_PICTURE"} & set(webkit.device_env(device))  # prefix without them
    rows = iphone_plan(doc=doc)
    for k in ("apple_pay", "payment_request", "picture_in_picture"):
        row = rows[f"capabilities.apis.{k}"]
        assert (row.requested, row.accuracy, row.mechanism) == (True, "bit_exact", PATCHED), row
    none = engines.webkit_device(docs_of(iphone_doc(**{"capabilities.apis": {**apis, "apple_pay": False,
                                                                                "picture_in_picture": False}})))  # fmt: skip
    assert "apple_pay" not in none and "picture_in_picture" not in none
    assert webkit.device_env({"apple_pay": "maybe"}, EVERYTHING) == {}  # only the two answers the patch reads
    old = iphone_plan()["capabilities.apis.apple_pay"]  # collector 1.0.0: not captured, Safari's (class)
    assert old.accuracy == "class" and "collector 1.10.0" in old.reason, old


def test_chrome_on_an_iphone_gets_its_page_world_scripts():
    """0051: a device whose window had Chrome for iOS's __gCrWeb gets its _injected_<id> feature ids (gcrweb and
    setup_frame first, as Chrome injects them) as LDS_CRIOS_SCRIPTS, only to a prefix with the patch, and with it the
    stock message handlers of window.webkit; Safari gets none."""
    keys = {"window": ["Array", "__gCrWeb", "_injected_navigation", "_injected_setup_frame", "_injected_gcrweb",
                       "gcrweb", "webkit"], "navigator": [], "document": []}  # fmt: skip
    device = engines.webkit_device(docs_of(iphone_doc(**{"capabilities.global_keys": keys})))
    assert device["crios_scripts"] == ["gcrweb", "setup_frame", "navigation"]
    assert webkit.device_env(device, EVERYTHING)["LDS_CRIOS_SCRIPTS"] == "gcrweb,setup_frame,navigation"
    assert "LDS_CRIOS_SCRIPTS" not in webkit.device_env(device)  # a prefix without 0051
    safari = {"window": ["Array", "browser"], "navigator": [], "document": []}
    assert "crios_scripts" not in engines.webkit_device(docs_of(iphone_doc(**{"capabilities.global_keys": safari})))


def test_an_apple_devices_api_switches_follow_its_captured_global_names():
    """WebKit's stock switches of the APIs in KEY_FEATURES are on where the capture has their global name and off
    where it has not (an iPhone: no element fullscreen, CloseWatcher or Temporal; WebTransport, navigator.share and
    the file system handles); an empty or missing key list leaves the library's defaults."""
    keys = {"window": ["Array", "WebTransport", "FileSystemHandle"], "navigator": ["userAgent", "share", "canShare"],
            "document": ["title", "ariaNotify"]}  # fmt: skip
    device = engines.webkit_device(docs_of(iphone_doc(**{"capabilities.global_keys": keys})))
    own = device["key_features"]
    assert own["WebTransport"] and own["FileSystem"] and own["WebShare"] and own["WebShareFileAPI"]
    assert own["IsARIANotify"] and not own["CloseWatcher"] and not own["Temporal"] and not own["FullScreen"]
    _features, prefs = webkit.device_switches({**device, "key_features": {**own, "NotASwitch": True}})
    assert prefs["FullScreen"] is False and "NotASwitch" not in prefs
    # WebTransport as the device has it on Cocoa only: GTK's and Windows' backend is a stub that makes no session
    assert prefs["WebTransport"] is (sys.platform == "darwin")
    assert prefs["RequiresUserGestureForAudioPlayback"] is True  # an AudioContext waits for a gesture, as in Safari
    empty = {"window": [], "navigator": [], "document": []}
    assert "key_features" not in engines.webkit_device(docs_of(iphone_doc(**{"capabilities.global_keys": empty})))


def test_a_macs_safari_gets_coretexts_text_rules_where_the_prefix_has_them():
    """WebKit 0084: a Mac's Safari gets LDS_CORETEXT=mac where the prefix has coretext_text, and its four
    text rows are the patch's (plausible: INFO where they differ, APPLIED where equal); this host's own text stack (font_render system) none; the Cocoa port's text is CoreText itself."""
    mac = docs_of(safari_doc())
    device = engines.webkit_device(mac)
    assert device["coretext"] == "mac"
    assert webkit.device_env(device, {"coretext_text"})["LDS_CORETEXT"] == "mac"
    assert "LDS_CORETEXT" not in webkit.device_env(device, set())
    patched = engines.engine_output_patches(mac, EVERYTHING)
    assert all(patched[p][:2] == (PATCHED, "plausible") for p in engines.CORETEXT_ROWS)
    assert not set(engines.CORETEXT_ROWS) & set(engines.engine_output_patches(mac, EVERYTHING, ["text"]))
    assert engines.host_classes({"font_render": "system", "host_classes": ["audio"]}) == ["audio", "text"]
    assert "coretext" not in engines.session_device(mac, {"font_render": "system"})
    assert "LDS_CORETEXT" in webkit.MAC_ABSENT


def test_an_iphone_gets_coretexts_text_rules_of_ios():
    """WebKit 0183: LDS_CORETEXT=ios where the prefix has coretext_ios, never the Mac's rules in a prefix without it."""
    for extra in ({}, {"platform.os_family": "ipados"}):
        docs = docs_of(iphone_doc(**extra))
        device = engines.webkit_device(docs)
        assert device["coretext"] == "ios"
        assert webkit.device_env(device, {"coretext_text", "coretext_ios"})["LDS_CORETEXT"] == "ios"
        assert "LDS_CORETEXT" not in webkit.device_env(device, {"coretext_text"})
        patched = engines.engine_output_patches(docs, EVERYTHING | {"coretext_ios"})
        assert all(patched[p][:2] == (PATCHED, "plausible") for p in engines.CORETEXT_ROWS)
        assert not set(engines.CORETEXT_ROWS) & set(engines.engine_output_patches(docs, {"coretext_text"}))
        assert "coretext" not in engines.session_device(docs, {"font_render": "system"})


def test_a_safari_identity_fills_paths_as_coregraphics_where_the_prefix_has_it():
    """WebKit 0086: a Safari identity of an Apple system gets LDS_PATH_COVERAGE=apple where the prefix has
    path_coverage_apple (a fingerprinting script's 2x2 arc then reads Safari's 185/229/47, not Blink's 192/244/53), its canvas geometry
    row the patch's (plausible); the raster class left to this host none; the Cocoa port's canvas is CoreGraphics."""
    mac, iphone = docs_of(safari_doc()), docs_of(iphone_doc())
    for docs in (mac, iphone):
        device = engines.webkit_device(docs)
        assert device["path_coverage"] == "apple"
        assert webkit.device_env(device, {"path_coverage_apple"})["LDS_PATH_COVERAGE"] == "apple"
        assert "LDS_PATH_COVERAGE" not in webkit.device_env(device, set())
    patched = engines.engine_output_patches(mac, EVERYTHING)
    assert patched["render.canvas_geometry"][:2] == (PATCHED, "plausible")
    assert "render.canvas_geometry" not in engines.engine_output_patches(mac, EVERYTHING, ["raster"])
    assert "path_coverage" not in engines.session_device(mac, {"host_classes": ["raster"]})
    assert "LDS_PATH_COVERAGE" in webkit.MAC_ABSENT


def test_safaris_system_font_names_are_not_probed_as_families():
    """With 0084 -apple-system draws Safari's system font, so a probe of the set's aliases found a family the
    device's probe never lists (fonts.families MISMATCH); Safari's system font names are left out of the candidates."""
    env = {"fonts": {"families": ["Helvetica", "-apple-system"], "aliases": {"-apple-system": "System Font"}}}
    assert "-apple-system" not in engines.font_candidates(env) and "Helvetica" in engines.font_candidates(env)


def test_an_apple_devices_engine_output_is_arms_nan_correctly_rounded_math_and_vdsp_layout():
    """The plan and the report agree on what the session's patches change: ARM's default NaN (class),
    Math from CORE-MATH (class when the captured values are its own, else plausible), the FFT layout (plausible)."""
    patched = engines.engine_output_patches(docs_of(iphone_doc()), EVERYTHING)
    assert patched["cpu.nan_sign"][:2] == (PATCHED, "class")
    assert "negates is stored positive (ARM keeps its sign)" in patched["cpu.nan_sign"][2]  # 0027's purifyNaN
    assert patched["cpu.math"][:2] == (PATCHED, "plausible")  # the fixture's expm1 is neither glibc's nor CORE-MATH's
    assert patched["audio.offline_render_hash"][:2] == (PATCHED, "plausible")
    math = safari_doc().value("cpu", "math")
    newer_build = EVERYTHING | {"math_library_apple"}
    apple = with_values(iphone_doc(), **{"cpu.math": {**math, **engines.MATH_APPLE_ALL}})
    assert engines.engine_output_patches(docs_of(apple), newer_build)["cpu.math"][1] == "class"
    # correctly rounded tan and atan, which no Apple device has: planned "class", the session's row was a MISMATCH
    cr = with_values(iphone_doc(), **{"cpu.math": {**math, **engines.MATH_CR_ALL}})
    assert engines.engine_output_patches(docs_of(cr), newer_build)["cpu.math"][1] == "plausible"
    assert engines.engine_output_patches(docs_of(cr), EVERYTHING)["cpu.math"][1] == "class"
    assert engines.engine_output_patches(docs_of(iphone_doc()), frozenset()) == {}  # a prefix without them
    glibc = with_values(iphone_doc(), **{"cpu.math": engines.MATH_GLIBC, "cpu.nan_sign": 255})  # an x86 device
    device = engines.webkit_device(docs_of(glibc))
    assert "math_library" not in device and "nan" not in device
    intel = with_values(older(safari_doc()), **{"cpu.math": engines.MATH_CR_ALL, "cpu.nan_sign": 255})
    assert engines.webkit_device(docs_of(intel))["math_library"] == "cr"  # Apple's own fused rounding is arm64's
    rows = iphone_plan()
    assert (rows["cpu.nan_sign"].plan, rows["cpu.nan_sign"].mechanism) == ("INFO", PATCHED)
    # the report: the session's capture shows ARM's NaN, the device's own value
    captured = with_values(iphone_doc(), **{"cpu.nan_sign": 127})
    row = engines._engine_output(rows["cpu.nan_sign"], captured, patched["cpu.nan_sign"])
    assert (row.result, row.mechanism, row.accuracy) == ("APPLIED", PATCHED, "class")
    x86 = with_values(iphone_doc(), **{"cpu.nan_sign": 255})
    assert engines._engine_output(rows["cpu.nan_sign"], x86, patched["cpu.nan_sign"]).result == "MISMATCH"
    other = with_values(x86, **{"audio.offline_render_hash": "0" * 64})
    hashed = engines._engine_output(rows["audio.offline_render_hash"], other, patched["audio.offline_render_hash"])
    assert (hashed.result, hashed.accuracy) == ("INFO", "plausible")  # Apple-shaped, not the device's value


def test_base_latency_follows_the_rate_patch_0025():
    """baseLatency is WebKit's 128 frames at the context's rate: with 0025 the device's (PATCHED), without it the
    engine's own 128/44100 against the device's (UNSUPPORTED with the reason)."""
    expect = {"audio.base_latency": 128 / 48000}
    seen = {"audio.base_latency": 128 / 48000}
    rep = engines._report([], {}, expect, seen, {"base_latency": 128 / 48000}, features=EVERYTHING)
    row = by_parameter(rep)["audio.base_latency"]
    assert (row["result"], row["mechanism"], row["accuracy"]) == ("APPLIED", PATCHED, "bit_exact"), row
    rep = engines._report([], {}, expect, {"audio.base_latency": 128 / 44100}, {})
    row = by_parameter(rep)["audio.base_latency"]
    assert row["result"] == "UNSUPPORTED" and "0025" in row["reason"], row
    # the resolver plans the row UNSUPPORTED (no key of its own): the session that set the rate still applied it
    planned = ExpectedRow(adapter="audio", parameter="audio.base_latency", source=128 / 48000, requested=None,
                          plan="UNSUPPORTED", reason="the WebKit runner does not apply it")  # fmt: skip
    rep = engines._report([planned], {}, expect, seen, {"base_latency": 128 / 48000}, features=EVERYTHING)
    row = by_parameter(rep)["audio.base_latency"]
    assert (row["result"], row["mechanism"]) == ("APPLIED", PATCHED) and "0025" in row["reason"], row


PLATFORM_FEATURES = frozenset(webkit.FEATURE_MARKERS) | webkit.MANIFEST_FEATURES


def platform_iphone() -> DeviceSnapshotDoc:
    """The iPhone 17e's capture with its languages, quota and some of its media types (collector 1.0.0)."""
    return iphone_doc(**{
        "browser.languages": ["en-US"], "browser.storage_quota_mb": 1000,
        "capabilities.video_codecs": {'video/mp4; codecs="avc1.42E01E"': True, 'video/webm; codecs="vp8"': True,
                                      'video/mp4; codecs="hvc1.1.6.L93.B0"': True},
        "capabilities.audio_codecs": {"audio/mpeg": True, 'audio/mp4; codecs="mp4a.40.2"': True,
                                      'audio/mp4; codecs="opus"': False},
    })  # fmt: skip


def test_safari_platform_surfaces_become_engine_parameters():
    """The device's media types (the captured answers, Safari's other containers), Safari's
    FairPlay key system, the quota in bytes, Safari's Accept-Language, the Apple CSS and form controls of its platform,
    the portable raster and its cameras and microphone go to patches 0033-0039 as parameters."""
    device = engines.webkit_device(docs_of(platform_iphone()))
    types = device["media_types"].split()
    for want in ("video/mp4:avc1", "video/mp4:hvc1", "video/mp4:hev1", "video/webm:vp8", "audio/mpeg",
                 "audio/mp4:mp4a.40", "audio/x-m4a:mp4a.40", "video/quicktime:avc1", "audio/wav"):  # fmt: skip
        assert want in types, (want, types)
    assert "audio/mp4:opus" not in types and not any(t.startswith("video/ogg") for t in types)
    env = webkit.device_env(device)
    keys = ("LDS_EME", "LDS_STORAGE_QUOTA_BYTES", "LDS_ACCEPT_LANGUAGE", "LDS_APPLE_CSS", "LDS_RENDER_THEME",
            "LDS_SKIA_PORTABLE", "LDS_TEXT_RENDERING")  # fmt: skip
    assert {k: env[k] for k in keys} == {
        "LDS_EME": "fairplay", "LDS_STORAGE_QUOTA_BYTES": str(1000 * 1048576), "LDS_ACCEPT_LANGUAGE": "en-US,en;q=0.9",
        "LDS_APPLE_CSS": "ios", "LDS_RENDER_THEME": "ios", "LDS_SKIA_PORTABLE": "1", "LDS_TEXT_RENDERING": "apple",
    }  # fmt: skip
    cams = "camera:Front Camera:user;camera:Back Camera:environment;microphone:iPhone Microphone"
    assert env["LDS_CAPTURE_DEVICES"] == cams
    # 0056 (a library with LDS_CAPTURE_LIST): any label, and the first camera playing the session's camera file
    filed = {**device, "capture_devices": [(*device["capture_devices"][0], "/c/feed.mjpeg"),
                                           *device["capture_devices"][1:]]}  # fmt: skip
    listed = webkit.device_env(filed, {"capture_files"})
    assert "LDS_CAPTURE_DEVICES" not in listed and json.loads(base64.b64decode(listed["LDS_CAPTURE_LIST"])) == [
        {"kind": "camera", "label": "Front Camera", "facing": "user", "file": "/c/feed.mjpeg"},
        {"kind": "camera", "label": "Back Camera", "facing": "environment"},
        {"kind": "microphone", "label": "iPhone Microphone", "facing": ""}]  # fmt: skip
    assert webkit.device_env(filed)["LDS_CAPTURE_DEVICES"] == cams  # an older library: 0039's list, no file
    # no capture device (or only speakers): an empty mock list, so this host's own cameras never show (0039: "none")
    assert webkit.device_env({}, {"capture_devices"})["LDS_CAPTURE_DEVICES"] == "none"
    speakers = {"capture_devices": [("speaker", "Speakers", "")]}
    assert webkit.device_env(speakers, {"capture_devices", "capture_speakers"})["LDS_CAPTURE_DEVICES"] == "none"
    assert "LDS_CAPTURE_DEVICES" not in webkit.device_env({})  # a library without 0039: nothing it would ignore
    # 0063: a microphone playing LDS's live ring (a stream) is "live"; a library without 0063 gets it as no WAV
    ringed = {**device, "capture_devices": [*device["capture_devices"][:2],
                                            (*device["capture_devices"][2], "/tmp/lds-mic-x/mic.ring")]}  # fmt: skip
    live = json.loads(base64.b64decode(webkit.device_env(ringed, {"capture_files", "audio_live"})["LDS_CAPTURE_LIST"]))
    assert live[2] == {"kind": "microphone", "label": "iPhone Microphone", "facing": "", "live": "/tmp/lds-mic-x/mic.ring"}
    # a capture that named the devices (granted): its own cameras and microphone, not Safari's usual English ones
    czech = [{"kind": "audioinput", "label": "Mikrofon iPhonu", "facing": None},
             {"kind": "videoinput", "label": "Přední fotoaparát", "facing": "user"},
             {"kind": "videoinput", "label": "Zadní trojný fotoaparát", "facing": "environment"},
             {"kind": "audiooutput", "label": "Výchozí - Reproduktor", "facing": None},
             {"kind": "audiooutput", "label": "Reproduktor", "facing": None}]  # fmt: skip
    named = engines.webkit_device(docs_of(iphone_doc(**{"capabilities.media_devices": czech})))
    assert named["capture_devices"] == [("camera", "Přední fotoaparát", "user"),
                                        ("camera", "Zadní trojný fotoaparát", "environment"),
                                        ("microphone", "Mikrofon iPhonu", ""),
                                        ("speaker", "Reproduktor", "")]  # fmt: skip
    # 0059's speakers only with a library that has it, and WebKit's speaker preferences with them
    spoken = json.loads(base64.b64decode(webkit.device_env(named, {"capture_files", "capture_speakers"})["LDS_CAPTURE_LIST"]))
    assert spoken[-1] == {"kind": "speaker", "label": "Reproduktor", "facing": ""}
    plain = json.loads(base64.b64decode(webkit.device_env(named, {"capture_files"})["LDS_CAPTURE_LIST"]))
    assert [d["kind"] for d in plain] == ["camera", "camera", "microphone"]
    assert "speaker" not in webkit.device_env(named)["LDS_CAPTURE_DEVICES"]
    assert webkit.device_switches(named, {"capture_speakers"})[1]["ExposeSpeakers"] is True
    assert "ExposeSpeakers" not in webkit.device_switches(named)[1]
    # a French exit: the iPhone's own names and WebKit's "Default" word in French, as iOS writes them (0060)
    french = webkit.engine_env({"locale": "fr-FR", "languages": ["fr-FR"]}, device=named,
                               features={"capture_files", "capture_speakers", "default_speaker_label"})  # fmt: skip
    assert [d["label"] for d in json.loads(base64.b64decode(french["LDS_CAPTURE_LIST"]))] == [
        "Caméra avant", "Triple caméra arrière", "Micro de l’iPhone", "Haut-parleur"]
    assert french["LDS_DEFAULT_SPEAKER_LABEL"] == "Par défaut"
    czech_exit = webkit.engine_env({"languages": ["cs-CZ"]}, device=named, features={"capture_files", "capture_speakers"})
    assert json.loads(base64.b64decode(czech_exit["LDS_CAPTURE_LIST"]))[0]["label"] == "Přední fotoaparát"
    assert "LDS_DEFAULT_SPEAKER_LABEL" not in webkit.engine_env({"languages": ["fr-FR"]}, device=named,
                                                                features={"capture_files"})  # no speakers listed
    assert env["LDS_MEDIA_ENCODE_TYPES"] == engines.SAFARI_RECORDER
    # 0061: Safari's MediaRecorder defaults and gst-libav's AAC encoder for its MP4, with a library that has it
    recorder = webkit.device_env(device, {"safari_recorder"})
    assert (recorder["LDS_MEDIA_RECORDER"], recorder["GST_PLUGIN_FEATURE_RANK"]) == ("safari", "avenc_aac:primary")
    assert "LDS_MEDIA_RECORDER" not in env and "GST_PLUGIN_FEATURE_RANK" not in env
    mac = engines.webkit_device(docs_of(older(safari_doc())))
    assert (mac["apple_css"], mac["render_theme"], mac["accept_language"]) == ("mac", "mac", "en-GB,en;q=0.9")
    android = engines.webkit_device(docs_of(with_values(safari_doc(), **{"platform.os_family": "android"})))
    assert "media_types" not in android and "apple_css" not in android


SAMANTHA = {"name": "Samantha", "lang": "en-US", "local": True, "default": True,
            "uri": "com.apple.voice.compact.en-US.Samantha"}  # the fixture's capture  # fmt: skip


def test_safaris_voices_and_webauthn_answers_become_engine_parameters():
    """Patches 0041, 0042: the captured voices in their order with Safari's voiceURI, and the captured WebAuthn
    answers in LDS Chromium 0048's document (hybrid: an Apple device's radio; capabilities: the captured ones, else
    WebKit's own answer without AuthenticationServices); what a capture lacks is the platform Safari's class."""
    import base64

    def decoded(env, name):
        return json.loads(base64.b64decode(env[name]))

    second = {"name": "Grandma (English (US))", "lang": "en-US", "local": True, "default": False, "uri": None}
    caps = {"conditionalCreate": True, "hybridTransport": False, "relatedOrigins": True}
    doc = with_values(safari_doc(), **{
        "capabilities.speech_voices": [SAMANTHA, second],
        "capabilities.webauthn": {"uvpaa": False, "conditional": None, "capabilities": caps},
    })  # fmt: skip
    device = engines.webkit_device(docs_of(doc))
    assert device["speech_voices"] == [SAMANTHA, second]
    assert device["webauthn"] == {"uvpaa": False, "conditional": True, "hybrid": False, "capabilities": caps}
    env = webkit.device_env(device)
    no_uri = {k: v for k, v in second.items() if k != "uri"}  # voiceURI is the name: the patch's default
    assert decoded(env, "LDS_SPEECH_VOICES") == [SAMANTHA, no_uri]
    assert decoded(env, "LDS_WEBAUTHN") == device["webauthn"]
    # the fixture: one voice; WebAuthn without client capabilities (WebKit's relatedOrigins, class)
    device = engines.webkit_device(docs_of(safari_doc()))
    assert device["speech_voices"] == [SAMANTHA]
    assert device["webauthn"]["capabilities"] == engines.SAFARI_CAPABILITIES
    rows = {x.parameter: x for x in plan(safari_doc()).rows}
    assert rows["capabilities.webauthn"].requested == {"uvpaa": True, "conditional": True,
                                                       "capabilities": engines.SAFARI_CAPABILITIES}  # fmt: skip
    # a device without voices; a capture before collector 1.4.0: iOS Safari's class values
    assert webkit.device_env(engines.webkit_device(docs_of(with_values(
        safari_doc(), **{"capabilities.speech_voices": []}))))["LDS_SPEECH_VOICES"] == "W10="  # fmt: skip
    old = iphone_doc()
    old = old.model_copy(update={"observations": [o for o in old.observations
                                                  if o.name not in ("speech_voices", "webauthn")]})  # fmt: skip
    device = engines.webkit_device(docs_of(old))
    assert device["speech_voices"] == engines.SAFARI_VOICES
    assert (device["webauthn"]["uvpaa"], device["webauthn"]["conditional"]) == (True, True)
    # no speechSynthesis on the device: no voices row
    quiet = engines.webkit_device(docs_of(safari_doc(**{"capabilities.apis": {**SAFARI_APIS, "speech_synthesis": False}})))
    assert "speech_voices" not in quiet


def test_a_safari_without_captured_voices_lists_safaris_system_voices_every_one_default():
    """A macOS Safari capture of collector 1.0.0 has no voices: the fallback was Samantha alone, default, and on a
    German exit the one default local voice's language was not Intl's, which fingerprinting scripts compare. Now Safari's English system voices (macOS 27.2 = iOS 18.7), every one default as WebKit's Cocoa list
    makes them, the exit language's voice first."""
    from lds.services import exit_locale

    old = safari_doc()
    old = old.model_copy(update={"observations": [o for o in old.observations if o.name != "speech_voices"]})
    voices = engines.webkit_device(docs_of(old))["speech_voices"]
    assert voices == engines.SAFARI_VOICES and len(voices) == 68 and voices[0]["name"] == "Samantha"
    assert all(v["default"] and v["local"] and v["uri"].startswith("com.apple.") for v in voices)
    got = exit_locale.exit_values({"country_code": "DE"}, "webkit", voices=voices)
    session = engines.session_device(docs_of(old), {"speech_voices": got["speech_voices"]})["speech_voices"]
    assert session[0] == {**engines.SAFARI_VOICES[[v["name"] for v in voices].index("Anna")]} and len(session) == 68
    assert len([v for v in session if v["default"] and v["local"]]) != 1  # no single default to compare


def test_voices_and_webauthn_rows_need_their_optional_patches():
    """0041 and 0042 are optional patches (FEATURE_MARKERS): with them the rows are planned PATCHED, bit-exact where
    captured; without them UNSUPPORTED, naming the patch, and the runner passes neither parameter."""
    prof = LabProfileCreate(name="p", source_snapshot_id="s1")
    for features, how in ((frozenset(), "UNSUPPORTED"), (frozenset({"speech_voices", "webauthn"}), PATCHED)):
        on = HostInfo("linux", host().build, True, set(), webkit=True, webkit_features=features)
        rows = {x.parameter: x for x in resolve(prof, {"s1": safari_doc()}, on).rows}
        voices, answers = rows["capabilities.speech_voices"], rows["capabilities.webauthn"]
        assert (voices.mechanism, answers.mechanism) == (how, how), (voices, answers)
        if features:
            assert (voices.requested, voices.accuracy, answers.accuracy) == ([SAMANTHA], "bit_exact", "class")
        else:
            assert "needs LDS WebKit patch 0041 (LDS_SPEECH_VOICES)" in voices.reason
            assert "needs LDS WebKit patch 0042 (LDS_WEBAUTHN)" in answers.reason


def test_the_report_compares_the_probed_voices_and_webauthn_answers():
    """The probe reads getVoices() and PublicKeyCredential as the capture page does; equal: APPLIED, else MISMATCH."""
    for key in ("'capabilities.speech_voices': voices", "'capabilities.webauthn': webauthn"):
        assert key in engines.PROBE
    want = {"uvpaa": True, "conditional": True, "capabilities": engines.SAFARI_CAPABILITIES}
    features = frozenset({"speech_voices", "webauthn"})
    for seen, result in (([SAMANTHA], "APPLIED"), ([{**SAMANTHA, "name": "kal", "uri": ""}], "MISMATCH")):
        row = engines._row("capabilities.speech_voices", "browser", [SAMANTHA], [SAMANTHA], seen, "speech_voices",
                           features=features)  # fmt: skip
        assert (row.result, row.mechanism) == (result, PATCHED), row
    row = engines._row("capabilities.webauthn", "browser", None, want, dict(want), "webauthn", features=features)
    assert row.result == "APPLIED" and "NotAllowedError" in row.reason


def test_safaris_accept_language_lists_each_base_language():
    assert engines.safari_accept_language(["en-US"]) == "en-US,en;q=0.9"
    assert engines.safari_accept_language(["ru"]) == "ru"
    assert engines.safari_accept_language(["en-GB", "ru-RU", "en"]) == "en-GB,en;q=0.9,ru-RU;q=0.8,ru;q=0.7"


def test_platform_rows_need_their_optional_patches():
    """Each row of 0033-0039 is planned with the patch's mechanism only on a library that has it; without it the row is
    UNSUPPORTED and names the patch. The raster parameters and Apple's ICU are INFO rows of the engine build."""
    prof = LabProfileCreate(name="p", source_snapshot_id="s1")
    for features, how in ((frozenset(), "UNSUPPORTED"), (PLATFORM_FEATURES, PATCHED)):
        on = HostInfo("linux", host().build, True, set(), webkit=True, webkit_features=features)
        resolved = resolve(prof, {"s1": platform_iphone()}, on).rows
        rows = {x.parameter: x for x in resolved}
        for p in ("capabilities.video_codecs", "capabilities.eme", "browser.storage_quota_mb",
                  "browser.accept_language", "capabilities.media_device_kinds", "css.apple_keywords",
                  "css.system_colors", "fonts.system_font_sizes", "css.form_controls"):  # fmt: skip
            assert rows[p].mechanism == how, (p, rows[p])
            if how == "UNSUPPORTED":
                assert rows[p].plan == "UNSUPPORTED" and "needs LDS WebKit patch 00" in rows[p].reason, rows[p]
        perms = rows["capabilities.permission_states"]  # the stock WebKitGTK answers: no patch
        assert (perms.mechanism, perms.requested) == (
            engines.PERMISSIONS, {**engines.UNDECIDED, "notifications": "prompt", "push": "prompt"})  # fmt: skip
        raster, intl = rows[engines.RASTER], rows[engines.INTL]
        if features:
            accuracy = (rows["capabilities.video_codecs"].accuracy, rows["browser.storage_quota_mb"].accuracy)
            assert accuracy == ("bit_exact", "bit_exact")
            assert rows["capabilities.eme"].accuracy == "class" and rows["css.system_colors"].accuracy == "plausible"
            assert (raster.mechanism, intl.mechanism) == (PATCHED, engines.ICU)
            assert "never bit-exact" in raster.reason
        else:
            assert (raster.plan, intl.plan) == ("UNSUPPORTED", "UNSUPPORTED") and "this host's ICU" in intl.reason
        assert sum(x.parameter == "capabilities.video_codecs" for x in resolved) == 1  # applied, no longer compared


def test_safari_control_metrics_need_0045():
    """0037's style sheet alone is not Safari's controls: without 0045 (manifest feature form_control_metrics) the
    css.form_controls row is UNSUPPORTED and names 0045; the device's values are Safari's for its platform."""
    prof = LabProfileCreate(name="p", source_snapshot_id="s1")
    on = HostInfo("linux", host().build, True, set(), webkit=True,
                  webkit_features=PLATFORM_FEATURES - {"form_control_metrics"})  # fmt: skip
    row = {x.parameter: x for x in resolve(prof, {"s1": platform_iphone()}, on).rows}["css.form_controls"]
    assert row.plan == "UNSUPPORTED" and "0045" in row.reason, row
    assert row.requested == engines.APPLE_FORM["ios"] and engines.APPLE_FORM["mac"]["checkbox_width"] == 12


def test_a_run_passes_an_optional_patchs_parameters_only_to_a_library_with_it(monkeypatch):
    device = engines.webkit_device(docs_of(platform_iphone()))
    monkeypatch.setattr(webkit, "status", lambda: ("ok", "/x/lib.so"))
    monkeypatch.setattr(webkit, "prefix", lambda: None)
    have = frozenset({"media_types", "capture_devices", "encrypted_media", "device_orientation", "orientation_events"})
    monkeypatch.setattr(webkit, "features", lambda: have)
    launch = webkit._launch({"languages": ["en-US"]}, "about:blank", action="evaluate", script=None, standalone=None,
                            audio_session=False, pointer=None, hover=None, build_features=(), timeout_ms=1,
                            settle_ms=0, proxy=None, bypass=None, trust=None, cgroup=None, webrtc_relay=None,
                            device=device, permissions={"geolocation": "granted"})  # fmt: skip
    env = launch.procenv
    assert env["LDS_MEDIA_TYPES"] == device["media_types"] and "LDS_CAPTURE_DEVICES" in env
    for gone in ("LDS_EME", "LDS_APPLE_CSS", "LDS_RENDER_THEME", "LDS_SKIA_PORTABLE", "LDS_STORAGE_QUOTA_BYTES"):
        assert gone not in env, gone  # 0034-0038 are not in this library
    assert {"LDS_MEDIA_TYPES", "LDS_CAPTURE_DEVICES"} <= set(launch.req["markers"])
    assert "LDS_APPLE_CSS" not in launch.req["markers"] and not launch.apple_fonts
    assert launch.req["mock_capture"] and launch.req["permissions"] == {"geolocation": "granted"}


def test_apple_system_font_names_alias_the_devices_system_font(monkeypatch, tmp_path):
    monkeypatch.setattr(webkit, "_fc_match", lambda conf, home, generics: dict.fromkeys(generics, "Arimo"))
    sf = {"fonts": {"families": ["SF Pro", "Arimo"], "aliases": {}}}
    _families, conf = webkit.session_fonts(sf, None, tmp_path, apple=True)
    for name in ("system-ui", "-apple-system", "UICTFontTextStyleBody"):
        assert f"<alias binding=\"same\"><family>{name}</family><prefer><family>SF Pro</family></prefer></alias>" in conf, name
    arimo = {"fonts": {"families": ["Arimo"], "aliases": {}}}
    _families, conf = webkit.session_fonts(arimo, None, tmp_path, apple=True)
    assert "<alias binding=\"same\"><family>system-ui</family><prefer><family>sans-serif</family></prefer></alias>" in conf
    _families, plain = webkit.session_fonts(arimo, None, tmp_path)
    assert "system-ui" not in plain


def test_permission_answers_are_the_devices():
    """A tab on iOS cannot ask for notifications: every iPhone on iOS 27 answers "denied". A Mac answers "prompt", and so
    does the engine for an older iPhone. What the user chose for the capture page is no state of the device; a
    geolocation denied to every page is. The profile's own choice stands over the device's, an undecided one does not."""
    states = lambda doc: engines.permission_states(docs_of(doc))  # noqa: E731
    asked = lambda state: {**engines.UNDECIDED, "notifications": state, "push": state}  # noqa: E731
    phone = iphone_doc(**{"browser.version": "27.2"})
    assert states(phone) == asked("denied")
    assert states(safari_doc()) == states(platform_iphone()) == asked("prompt")
    seen = {"geolocation": "denied", "camera": "denied", "notifications": "granted", "push": "denied", "midi": "error"}
    denied = with_values(phone, **{"capabilities.permissions": seen})
    assert states(denied) == {**asked("denied"), "geolocation": "denied"}
    assert engines.session_permissions(docs_of(phone)) == {"notifications": "denied", "push": "denied"}
    chosen = {"notifications": "granted", "push": "prompt", "camera": "denied"}
    assert engines.session_permissions(docs_of(phone), chosen) == {"notifications": "granted", "push": "denied", "camera": "denied"}
    assert engines.session_permissions(docs_of(safari_doc())) == {}


def test_the_report_compares_the_platform_rows_with_the_device():
    """The probe's answers against the plan: the device's entries of each dict (the probe asks for more), the profile's
    own permission states, and the engine build's INFO rows."""
    docs = docs_of(platform_iphone())
    prof = LabProfileCreate(name="p", source_snapshot_id="s1")
    on = HostInfo("linux", host().build, True, set(), webkit=True, webkit_features=PLATFORM_FEATURES)
    r = resolve(prof, {"s1": platform_iphone()}, on)
    expect = engines.webkit_expectations(docs)
    planned = {x.parameter: x.requested for x in r.rows}
    seen = {
        "capabilities.video_codecs": {**planned["capabilities.video_codecs"], 'video/webm; codecs="vp9"': True},
        "capabilities.eme": engines.SAFARI_EME, "browser.storage_quota_mb": 1000,
        "browser.accept_language": "en-US,en;q=0.9", "capabilities.media_device_kinds": ["audioinput", "videoinput"],
        "capabilities.permission_states": {"geolocation": "granted", "camera": "prompt", "microphone": "prompt",
                                           "notifications": "prompt", "push": "prompt"},
        "css.apple_keywords": engines.apple_keywords(True), "css.system_colors": engines.APPLE_COLORS["ios"],
        "fonts.system_font_sizes": {**engines.APPLE_FONT_SIZES["ios"], "menu": "14px"},
        "css.form_controls": {**engines.APPLE_FORM["ios"], "checkbox_width": 13},
    }  # fmt: skip
    rep = engines._report(r.rows, env_of(r), expect, seen, {}, features=PLATFORM_FEATURES,
                          permissions={"geolocation": "granted"})  # fmt: skip
    rows = by_parameter(rep)
    for p in ("capabilities.video_codecs", "capabilities.eme", "browser.storage_quota_mb", "browser.accept_language",
              "capabilities.media_device_kinds", "capabilities.permission_states", "css.apple_keywords",
              "css.system_colors", "fonts.system_font_sizes"):  # fmt: skip
        assert rows[p]["result"] == "APPLIED", rows[p]
    assert rows["css.form_controls"]["result"] == "MISMATCH"  # a 13 px checkbox is not Safari's
    assert rows["capabilities.permission_states"]["requested"]["geolocation"] == "granted"
    assert rows[engines.RASTER]["result"] == "INFO" and rows[engines.INTL]["result"] == "INFO"
    assert sum(x["parameter"] == "capabilities.video_codecs" for x in rep["rows"]) == 1


@pytest.mark.parametrize(("state", "result"), [("adapter_unavailable", "UNSUPPORTED"), ("ready", "INFO")])
def test_webgpu_report_distinguishes_the_api_from_a_working_device(state, result):
    expect = {"apis": {"gpu_webgpu": True}}
    seen = {"apis": {"gpu_webgpu": True}, engines.WEBGPU_STATUS: state}
    rows = by_parameter(engines._report([], {}, expect, seen, {}))
    assert rows["capabilities.apis.gpu_webgpu"]["result"] == "APPLIED"
    readback = rows[engines.WEBGPU_STATUS]
    assert readback["observed"] == state and readback["result"] == result
    if state == "ready":
        seen[engines.WEBGPU_CANVAS] = "canvas_failed"
        rows = by_parameter(engines._report([], {}, expect, seen, {}))
        assert rows[engines.WEBGPU_STATUS]["result"] == "INFO"
        assert rows[engines.WEBGPU_CANVAS]["result"] == "UNSUPPORTED"
    else:
        assert engines.WEBGPU_CANVAS not in rows


@pytest.mark.usefixtures("webkit_engine")
def test_webkit_reports_its_webgpu_readback_on_a_real_engine():
    docs = docs_of(safari_doc())
    readback = by_parameter(engines.webkit_verify({}, docs, []))[engines.WEBGPU_STATUS]
    if readback["observed"] == "ready":
        assert readback["result"] == "INFO"
    else:
        assert readback["observed"] in engines.WEBGPU_FAILURES
        assert readback["result"] == "UNSUPPORTED" and readback["reason"]


def test_a_phone_browsers_bars_are_part_of_the_large_viewport():
    """100lvh is 100svh and the bars: 40 px in Safari on an iPhone, at the layout's width (innerWidth is less where the
    page is zoomed in, as after a tap on a field); none on a Mac or without the capture's viewport units."""
    zoomed = {"display.inner_width": 366, "display.inner_height": 656}
    phone = with_values(iphone_doc(**zoomed), **{"display.viewport_units": {"svh": 699, "lvh": 739, "dvh": 699}})
    device = engines.webkit_device(docs_of(phone))
    assert device["large_viewport"] == [390, 40]
    assert webkit.device_env(device, {"large_viewport"})["LDS_LARGE_VIEWPORT"] == "390x40"
    assert "LDS_LARGE_VIEWPORT" not in webkit.device_env(device)
    mac = with_values(safari_doc(), **{"display.viewport_units": {"svh": 871, "lvh": 871, "dvh": 871}})
    for doc in (mac, iphone_doc()):
        assert "large_viewport" not in engines.webkit_device(docs_of(doc))


def test_an_apple_devices_js_stack_follows_its_recursion_depth():
    """An iPhone's JS stack is about a fifth of a Mac's (an iPhone's: 9271 frames of the capture page's
    probe, the Mac's 53232); JSC's own maxPerThreadStackUsage from the captured depth (96 bytes a frame, 1386 frames
    reserved, measured on the LDS WebKitGTK 2.54.3); none without a captured depth."""
    phone = with_values(iphone_doc(), **{"cpu.js_engine": {"errors": {}, "recursion_depth": 9271}})
    device = engines.webkit_device(docs_of(phone))
    reserved = 1382 if sys.platform == "win32" else 1386  # the Windows build (clang-cl) reserves 4 frames fewer
    assert device["js_stack_bytes"] == (9271 + reserved) * 96
    assert webkit.device_env(device)["JSC_maxPerThreadStackUsage"] == str((9271 + reserved) * 96)
    assert "js_stack_bytes" not in engines.webkit_device(docs_of(iphone_doc()))


def test_a_macs_safari_also_lists_its_other_containers():
    """macOS Safari 27.2 answers "maybe" for HLS, 3GPP, MPEG-TS and -PS, AVI, Ogg and WAVE too (the capture's
    list): a Mac's LDS_MEDIA_TYPES lists them (0033 still needs this host's GStreamer elements);
    an iPhone's are not captured, so its list has only HLS (Apple's own, WEBKIT_GST_ENABLE_HLS_SUPPORT) more."""
    assert webkit.device_env({"hls": True})["WEBKIT_GST_ENABLE_HLS_SUPPORT"] == "1"
    mac = engines.media_types({'video/mp4; codecs="avc1.42E01E"': True}, {}, "mac").split()
    phone = engines.media_types({'video/mp4; codecs="avc1.42E01E"': True}, {}, "ios").split()
    assert {"application/vnd.apple.mpegurl:avc1", "video/x-msvideo", "audio/ogg:opus", "video/mp2t:avc1"} <= set(mac)
    assert "application/vnd.apple.mpegurl:avc1" in phone and not any(t.startswith("video/x-msvideo") for t in phone)
    webm = engines.media_types({'video/webm; codecs="vp9"': True}, {'audio/webm; codecs="opus"': True}, "mac").split()
    assert {"video/webm:vp9", "video/webm:opus", "audio/ogg:vorbis", "audio/wav:1", "video/mp4:flac"} <= set(webm)


# WebGPU through Dawn: the build feature webgpu (0067-0069) and patch 0068's parameters (webgpu_caps)
DAWN = frozenset({"webgpu", "webgpu_caps"})
# A Safari WebGPU shape for the tests, not a capture: WebKit's own GPUAdapterInfo ("apple" in every field), feature
# names WebKit 626 knows, limits chosen to cover each rule (above and below the software adapter's, the In*Stage ones)
SAFARI_ADAPTER = {"vendor": "apple", "architecture": "apple", "device": "apple", "description": "apple",
                  "is_fallback": False}  # fmt: skip
SAFARI_FEATURES = ["bgra8unorm-storage", "clip-distances", "core-features-and-limits", "depth-clip-control",
                   "depth32float-stencil8", "float16-renderable", "float32-blendable", "float32-filterable",
                   "float32-renderable", "indirect-first-instance", "primitive-index", "rg11b10ufloat-renderable",
                   "shader-f16", "texture-compression-astc", "texture-compression-astc-sliced-3d",
                   "texture-compression-bc", "texture-compression-bc-sliced-3d", "texture-compression-etc2",
                   "texture-formats-tier1", "texture-formats-tier2", "timestamp-query"]  # fmt: skip
SAFARI_LIMITS = {"maxTextureDimension2D": 16384, "maxBindGroups": 11, "maxStorageBuffersPerShaderStage": 44,
                 "maxStorageBuffersInVertexStage": 44, "maxStorageTexturesPerShaderStage": 44,
                 "maxStorageTexturesInFragmentStage": 8, "minUniformBufferOffsetAlignment": 32}  # fmt: skip


def safari_webgpu(**values) -> DeviceSnapshotDoc:
    return safari_doc(**{"gpu.webgpu.available": True, "gpu.webgpu.adapter": SAFARI_ADAPTER,
                         "gpu.webgpu.features": SAFARI_FEATURES, "gpu.webgpu.limits": SAFARI_LIMITS, **values})  # fmt: skip


def webgpu_plan(features: frozenset[str], doc: DeviceSnapshotDoc | None = None):
    here = HostInfo("linux", host().build, True, {"Arial"}, webkit=True, webkit_features=features)
    return resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": doc or safari_webgpu()}, here)


def test_webkit_webgpu_runs_on_dawns_software_adapter_where_the_prefix_has_it():
    """With the build feature webgpu and patch 0068 a Safari device that had an adapter gets navigator.gpu (the
    stock WebGPU switch) on Dawn's Vulkan CPU adapter, its features as the allow-list and its limits (LDS_WEBGPU_*),
    planned as the device's (no table of lavapipe): the report names what the software adapter lacks. WebKit's own
    GPUAdapterInfo and canvas format are Safari's: nothing passed."""
    r = webgpu_plan(DAWN)
    rows = {x.parameter: x for x in r.rows}
    assert (rows["gpu.webgpu"].plan, rows["gpu.webgpu"].mechanism) == ("APPLY", PATCHED)
    reason = rows["gpu.webgpu"].reason  # WebKit's own text: the prefix's SwiftShader, not Chromium's patch 0028
    assert reason == engines.WEBKIT_WEBGPU and "patch 0028" not in reason and "prefix's SwiftShader" in reason
    feats = rows["gpu.webgpu.features"]  # float16-renderable is WebKit's own name, not a foreign one
    assert (feats.plan, feats.mechanism, feats.requested) == ("APPLY", PATCHED, SAFARI_FEATURES)
    assert "SwiftShader" in feats.reason and "0068" in feats.reason and "gpu.webgpu.features.not_chromium" not in rows
    for p in ("maxBindGroups", "maxStorageBuffersInVertexStage", "minUniformBufferOffsetAlignment"):
        assert (rows[f"gpu.webgpu.limits.{p}"].plan, rows[f"gpu.webgpu.limits.{p}"].mechanism) == ("APPLY", PATCHED), p
    follow = rows["gpu.webgpu.limits.maxStorageTexturesInFragmentStage"]  # 8, not its per-stage 44: WebKit's follows
    assert follow.plan == "UNSUPPORTED" and "maxStorageTexturesPerShaderStage" in follow.reason
    adapter, fmt = rows["gpu.webgpu.adapter"], rows["gpu.webgpu.canvas_format"]
    assert (adapter.plan, adapter.mechanism, adapter.requested) == ("APPLY", engines.OWN, SAFARI_ADAPTER)
    assert adapter.reason == engines.WEBGPU_ROWS["gpu.webgpu.adapter"][engines.OWN]
    assert (fmt.plan, fmt.mechanism, fmt.requested) == ("APPLY", engines.OWN, "bgra8unorm")
    env = env_of(r)
    assert env["webgpu_caps"]["features"] == SAFARI_FEATURES and env["webgpu_caps"]["limits"]["maxBindGroups"] == 11
    params = webkit.engine_env(env, features=DAWN)
    assert params["LDS_WEBGPU_FEATURES"] == ",".join(SAFARI_FEATURES) and "LDS_WEBGPU_ADAPTER" not in params
    assert {"maxBindGroups=11", "minUniformBufferOffsetAlignment=32"} <= set(params["LDS_WEBGPU_LIMITS"].split(","))
    for without in (frozenset({"webgpu"}), frozenset({"webgpu_caps"})):  # 0068's parameters need Dawn's WebGPU too
        assert not any(k.startswith("LDS_WEBGPU_") for k in webkit.engine_env(env, features=without)), without
    other = {"mode": "device", "webgpu": {"vendor": "qualcomm", "architecture": "adreno-7xx"}}
    assert webkit.engine_env({**env, "webgl_identity": other}, features=DAWN)["LDS_WEBGPU_ADAPTER"] == "qualcomm"
    assert webkit.webgpu_env({"features": []}, {})["LDS_WEBGPU_FEATURES"] == "none"  # an empty allow-list: none
    # 0071: WebGL on the prefix's SwiftShader with its LDS parameters, WebGPU on or off; a prefix without 0071: none
    gl = webkit.engine_env({**env, "webgpu": "disabled"}, features={"webgl_swiftshader", "webgpu_swiftshader", *DAWN})
    assert gl["LDS_WEBGL_SWIFTSHADER"] == "1" and gl["LDS_SWIFTSHADER_LIMITS"] == "1" and "LDS_WEBGPU_FEATURES" not in gl
    assert not {"LDS_WEBGL_SWIFTSHADER", "LDS_SWIFTSHADER_LIMITS"} & set(webkit.engine_env(env, features={"webgpu_swiftshader"}))
    device = engines.session_device(docs_of(safari_webgpu()), env)
    assert device["webgpu"] is True and "webgpu" in webkit.device_switches(device, DAWN)[0]
    assert "webgpu" not in webkit.device_switches(device, {"webgpu_caps"})[0]  # a prefix without Dawn: off
    assert "webgpu" not in engines.session_device(docs_of(safari_webgpu()), {"webgpu": "disabled"})
    assert "webgpu" not in engines.webkit_device(docs_of(safari_doc()))  # Safari 17: navigator.gpu, no adapter
    # the report: what lavapipe lacks is named, a limit above its own is UNSUPPORTED, never a MISMATCH
    lavapipe = SAFARI_FEATURES[:4]
    seen = {"gpu.webgpu": True, "gpu.webgpu.adapter": SAFARI_ADAPTER, "gpu.webgpu.features": lavapipe,
            "gpu.webgpu.canvas_format": "bgra8unorm", "gpu.webgpu.limits.maxTextureDimension2D": 16384,
            "gpu.webgpu.limits.maxBindGroups": 4, "gpu.webgpu.limits.minUniformBufferOffsetAlignment": 256,
            "apis": SAFARI_APIS, engines.WEBGPU_STATUS: "ready", engines.WEBGPU_CANVAS: "ready"}  # fmt: skip
    expect = engines.webkit_expectations(docs_of(safari_webgpu()))
    rep = by_parameter(engines._report(r.rows, env, expect, seen, {"gpu_webgpu": True}, features=DAWN))
    api = rep["capabilities.apis.gpu_webgpu"]
    assert (api["result"], api["mechanism"], api["accuracy"]) == ("APPLIED", PATCHED, "bit_exact")
    for p in ("gpu.webgpu", "gpu.webgpu.features", "gpu.webgpu.limits.maxTextureDimension2D"):
        assert (rep[p]["result"], rep[p]["mechanism"]) == ("APPLIED", PATCHED), p
    for p in ("gpu.webgpu.adapter", "gpu.webgpu.canvas_format"):
        assert (rep[p]["result"], rep[p]["mechanism"]) == ("APPLIED", engines.OWN), p
    missing = rep["gpu.webgpu.features.missing_on_host"]
    assert missing["result"] == "UNSUPPORTED" and missing["requested"] == SAFARI_FEATURES[4:]
    assert "SwiftShader" in missing["reason"] and "ANGLE" not in missing["reason"]
    for p, own in (("maxBindGroups", 4), ("minUniformBufferOffsetAlignment", 256)):  # an alignment: higher is less
        row = rep[f"gpu.webgpu.limits.{p}"]
        why = row["reason"]
        assert row["result"] == "UNSUPPORTED" and (f"allows at most {own}" in why or f"at least {own}" in why), p
    assert rep[engines.WEBGPU_STATUS]["result"] == rep[engines.WEBGPU_CANVAS]["result"] == "INFO"


def test_without_dawn_in_the_prefix_webkit_webgpu_stays_unsupported():
    """A prefix without the build feature webgpu: today's rows (the reason NO_DAWN names), nothing passed or switched on;
    with it, a device whose capture had no adapter keeps navigator.gpu off, saying why."""
    bare = {x.parameter: x for x in webgpu_plan(frozenset()).rows}
    sd7 = NO_DAWN  # on GTK; the Cocoa port's own WebGPU would be this Mac's GPU's
    for p in ("gpu.webgpu", "gpu.webgpu.adapter"):
        assert (bare[p].plan, bare[p].mechanism, bare[p].reason) == ("UNSUPPORTED", "UNSUPPORTED", sd7), p
    assert not [p for p in bare if p.startswith(("gpu.webgpu.features", "gpu.webgpu.limits", "gpu.webgpu.canvas"))]
    device = engines.webkit_device(docs_of(safari_webgpu()))
    assert "webgpu" not in webkit.device_switches(device)[0]
    assert not any(k.startswith("LDS_WEBGPU_") for k in webkit.engine_env({"webgpu_caps": {"features": ["a"]}}))
    expect = {"apis": {"gpu_webgpu": True}}
    seen = {"apis": {"gpu_webgpu": False}, "gpu.webgpu": False}
    api = by_parameter(engines._report([], {}, expect, seen, {}))["capabilities.apis.gpu_webgpu"]
    assert (api["result"], api["reason"]) == ("UNSUPPORTED", engines.port_text(engines.WEBGPU_REASON))
    api = by_parameter(engines._report([], {}, expect, seen, {}, features=DAWN))["capabilities.apis.gpu_webgpu"]
    assert (api["result"], api["reason"]) == ("UNSUPPORTED", engines.port_text(engines.WEBGPU_OFF))
    r = webgpu_plan(frozenset())
    rep = by_parameter(engines._report(r.rows, env_of(r), engines.webkit_expectations(docs_of(safari_webgpu())),
                                       seen, {}))  # fmt: skip
    assert (rep["gpu.webgpu"]["result"], rep["gpu.webgpu"]["reason"]) == ("UNSUPPORTED", engines.port_text(sd7))


def test_a_webgpu_session_loads_only_the_software_vulkan_driver(monkeypatch, tmp_path):
    """The runner turns the WebGPU switch on only for a device that had an adapter, passes 0068's parameters, and
    with WebGPU on points the Vulkan loader at lavapipe alone (lds.platform.vulkan: Ubuntu's lvp_icd.json, Fedora's
    lvp_icd.<arch>.json), dropping the drivers the service's environment names; without WebGPU none of it."""
    import subprocess
    from types import SimpleNamespace

    from lds.platform import vulkan

    linux = sys.platform.startswith("linux")
    monkeypatch.setattr(vulkan, "ICD_DIR", tmp_path)
    assert vulkan.software_driver() == {}  # no lavapipe here: nothing
    for name in ("lvp_icd.x86_64.json", "lvp_icd.i686.json", "radeon_icd.x86_64.json"):
        (tmp_path / name).write_text("{}")
    icds = f"{tmp_path / 'lvp_icd.i686.json'}{os.pathsep}{tmp_path / 'lvp_icd.x86_64.json'}"
    assert vulkan.software_driver() == ({"VK_DRIVER_FILES": icds} if linux else {})
    seen: dict = {}

    def fake_run(cmd, *, input, env, **kw):
        seen.update(req=json.loads(input), env=env)
        return SimpleNamespace(stdout=json.dumps({"ok": True, "result": "1"}), stderr="")

    monkeypatch.setattr(webkit, "status", lambda: ("ok", "/x/libwebkit2gtk-4.1.so.0"))
    monkeypatch.setattr(webkit, "features", lambda: DAWN)
    monkeypatch.setattr(webkit, "prefix", lambda: None)  # a prefix built before its SwiftShader: lavapipe
    monkeypatch.setattr(webkit, "session_fonts", lambda env, font_dir, tmp, **kw: (["Times"], "<fontconfig/>"))
    monkeypatch.setattr(webkit, "_audio_server", lambda directory, env: None)
    monkeypatch.setattr(webkit, "_stop", lambda proc: None)
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.delenv("VK_DRIVER_FILES", raising=False)
    monkeypatch.setenv("VK_ADD_DRIVER_FILES", str(tmp_path / "radeon_icd.x86_64.json"))
    monkeypatch.setenv("VK_INSTANCE_LAYERS", "VK_LAYER_host_overlay")
    env = {"webgpu_caps": {"features": ["shader-f16"], "limits": {"maxBindGroups": 4}}}
    webkit.run(env, "about:blank", device={"webgpu": True})
    assert seen["req"]["switches"]["WebGPU"] is True and "LDS_WEBGPU_FEATURES" in seen["req"]["markers"]
    assert (seen["env"]["LDS_WEBGPU_FEATURES"], seen["env"]["LDS_WEBGPU_LIMITS"]) == ("shader-f16", "maxBindGroups=4")
    assert {k: v for k, v in seen["env"].items() if k.startswith("VK_")} == ({"VK_DRIVER_FILES": icds} if linux else {})
    webkit.run(env, "about:blank", device={})
    assert seen["req"]["switches"]["WebGPU"] is False and "VK_DRIVER_FILES" not in seen["env"]


def test_the_web_process_sandbox_gets_only_the_sessions_own_paths(tmp_path):
    """runner.py turns on WebKitGTK's bubblewrap sandbox for the web process with these paths added to what WebKit's
    launcher binds: the session's fontconfig file (read-only) and cache (writable), its font library, and the
    directories of its capture files and rings (read-only, a ring may be created after the web process starts);
    nothing else of the host, no relative path, no capture file outside LDS_CAPTURE_LIST."""
    session, library, rings = tmp_path / "session", tmp_path / "fonts", tmp_path / "run"
    for d in (session, library, rings):
        d.mkdir()
    (session / "fonts.conf").write_text("<fontconfig/>")
    listed = [{"kind": "camera", "label": "Camera", "file": str(rings / "feed.ring")},
              {"kind": "microphone", "label": "Mic", "live": str(rings / "mic.ring")},
              {"kind": "camera", "label": "Odd", "file": "relative/feed.mjpeg"}]  # fmt: skip
    env = {"LDS_CAPTURE_LIST": base64.b64encode(json.dumps(listed).encode()).decode()}
    assert webkit.sandbox_paths(env, session, library) == [
        (str(session / "fonts.conf"), True), (str(session / "fontconfig"), False), (str(library.resolve()), True),
        (str(rings.resolve()), True)]  # fmt: skip
    assert webkit.sandbox_paths({"LDS_CAPTURE_LIST": "not base64 json"}, session, None) == [
        (str(session / "fonts.conf"), True), (str(session / "fontconfig"), False)]  # fmt: skip
    trust = tmp_path / "ca.pem"  # OpenSSL's trust store named by the environment (TURN over TLS, 0082), read-only
    trust.write_text("-")
    paths = webkit.sandbox_paths({"SSL_CERT_FILE": str(trust), "SSL_CERT_DIR": str(tmp_path / "none")}, session, None)
    assert paths[2:] == [(str(trust.resolve()), True)], paths


def test_webgpu_runs_on_the_prefixs_swiftshader_with_its_raised_limits(tmp_path):
    """A prefix with its own SwiftShader (lib/swiftshader of build.sh and win/build-webgpu.py, manifest feature
    webgpu_swiftshader), on every OS: the loader names its ICD alone, never lavapipe or a GPU of this host, with no
    implicit layer of this host; the LDS Chromium series' SwiftShader parameters go
    with it (raised limits and features, which LDS_WEBGPU_* lower; an Apple GPU's math, 8-bit filtering, the device's
    threads at most 16)."""
    from lds.platform import vulkan

    icd = tmp_path / vulkan.PREFIX_ICD  # lib/swiftshader, Frameworks/swiftshader on macOS
    icd.parent.mkdir(parents=True)
    icd.write_text("{}")
    assert vulkan.software_driver(tmp_path) == {"VK_DRIVER_FILES": str(icd), "VK_LOADER_LAYERS_DISABLE": "~implicit~"}
    features = DAWN | {"webgpu_swiftshader"}
    caps = {"features": ["primitive-index"], "limits": {"maxBindGroups": 11}}
    env = {"webgpu_caps": caps, "hardware_concurrency": 24}
    params = webkit.engine_env(env, features=features)
    assert params["LDS_WEBGPU_LIMITS"] == "maxBindGroups=11"
    assert {k: v for k, v in params.items() if k.startswith("LDS_SWIFTSHADER")} == {
        "LDS_SWIFTSHADER_LIMITS": "1", "LDS_SWIFTSHADER_EXT": "1", "LDS_SWIFTSHADER_RENDER": "math_precise,filter8",
        "LDS_SWIFTSHADER_THREADS": "16"}  # fmt: skip
    chosen = webkit.engine_env({**env, "webgl_render": {"math": False, "filter_bits": 0}}, features=features)
    assert chosen["LDS_SWIFTSHADER_RENDER"] == ""
    assert not any(k.startswith("LDS_SWIFTSHADER") for k in webkit.engine_env(env, features=DAWN))  # lavapipe's prefix


def test_a_webkit_session_on_a_mac_takes_the_families_this_mac_has_by_name():
    """The Cocoa WebKit (mac/0012's LDS_FONT_FAMILIES): a closed set by family name, no fontconfig, so no alias or
    substitute; a captured family this Mac lacks is missing (it was UNSUPPORTED, no set at all: an empty font list)."""
    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": FEATS}
    mac = HostInfo("macos", build, True, {"Arial", "Avenir", "Baskerville"}, webkit=True, webkit_features=ORIENTATION)
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": safari_doc()}, mac)
    fonts = {x.parameter: x for x in r.rows if x.parameter.startswith("fonts.")}
    assert fonts["fonts.families"].plan == "APPLY", fonts["fonts.families"]
    assert env_of(r)["fonts"]["families"] == ["Arial", "Avenir", "Baskerville"], env_of(r)["fonts"]
    assert not env_of(r)["fonts"].get("aliases"), env_of(r)["fonts"]
    assert "Andale Mono" in fonts["fonts.missing"].source  # not drawn in a substitute: Cocoa takes none


def test_a_mac_draws_kefa_as_the_devices_coretext_answers_it():
    """mac/0038: macOS 26 answers "Kefa" with Kefa III, macOS 27.2 with none, so a font probe saw
    another font set on a Mac host; the Cocoa port's alias (LDS_FONT_ALIASES) gives the device's answer, and only
    such a name: another missing family stays missing (no substitute on Cocoa)."""
    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": FEATS}
    mac = HostInfo("macos", build, True, {"Arial", "Kefa III"}, webkit=True, webkit_features=ORIENTATION)
    doc = safari_doc(**{"fonts.families": ["Arial", "Kefa", "Andale Mono"]})
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": doc}, mac)
    fonts = {x.parameter: x for x in r.rows if x.parameter.startswith("fonts.")}
    assert env_of(r)["fonts"]["aliases"] == {"Kefa": "Kefa III"}, env_of(r)["fonts"]
    assert "Kefa" not in str(fonts["fonts.missing"].source) and "Andale Mono" in str(fonts["fonts.missing"].source)
    families = webkit.mac_session_families(env_of(r))
    assert "Kefa" in families and "Kefa III" not in families  # the page's name is allowed, its target is the answer


def test_a_mac_identitys_webkit_session_on_a_mac_registers_the_librarys_macos_files(tmp_path):
    """mac/0038: the Cocoa port drew only this Mac's fonts, so another macOS's Kefa III and the
    downloadable "... MN" families were missing; the web process now registers the library's files of the
    identity's OS (an import's tag), never another OS's, and nothing for a Windows identity."""
    import base64
    import json

    from lds.devicelab import fonts

    for name in ("KefaIII.ttf", "Lao MN.ttc", "arial.ttf", "DejaVuSans.ttf"):
        (tmp_path / name).write_bytes(b"\0\1\0\0" + b"\0" * 60)
    fonts._write_json(tmp_path / fonts.PLATFORM_FILE, {
        n: {"platform": plat, "how": "explicit", "size": 64, "mtime_ns": (tmp_path / n).stat().st_mtime_ns}
        for n, plat in (("KefaIII.ttf", "macos"), ("Lao MN.ttc", "macos"), ("arial.ttf", "windows"))})  # fmt: skip
    mac = {"user_agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
           "Version/27.2 Safari/605.1.15", "platform": "MacIntel"}  # fmt: skip
    env = webkit.mac_font_files(mac, tmp_path)
    assert env["LDS_FONT_DIR"] == str(tmp_path.resolve())
    assert json.loads(base64.b64decode(env["LDS_FONT_FILES"])) == ["KefaIII.ttf", "Lao MN.ttc"]  # no Windows, no untagged
    win = {"user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
           "Chrome/158.0.0.0 Safari/537.36", "platform": "Win32"}  # fmt: skip
    assert webkit.mac_font_files(win, tmp_path) == {} and webkit.mac_font_files(mac, None) == {}


def test_a_reports_texts_name_the_webkit_port_of_the_session():
    """The reasons say WebKitGTK (the Linux port's build); a Mac's or Windows host's report names its own port."""
    text = ("LDS_POINTER of the LDS-patched WebKitGTK (native/webkit 0007); WebKitGTK's fixed-layout viewport; the stock "
            "WebKitGTK API; the LDS WebKitGTK prefix")  # fmt: skip
    assert engines.port_text(text, "linux") == text and engines.port_text(None, "darwin") is None
    mac = engines.port_text(text, "darwin")
    assert mac == ("LDS_POINTER of the LDS-patched WebKit for macOS (native/webkit 0007); the Cocoa port's fixed-layout "
                   "viewport; the stock WebKit API; the LDS WebKit for macOS prefix"), mac  # fmt: skip
    assert "WebKitGTK" not in engines.port_text(text, "win32")
    lacks = "which the WebKitGTK this host loads lacks"  # never "the the Cocoa port"
    assert engines.port_text(lacks, "darwin") == "which the Cocoa port this host loads lacks"
    assert engines.port_text(lacks, "win32") == "which the Windows port this host loads lacks"


def test_the_capture_page_names_msl_before_hlsl():
    """Collector 1.11.3: Metal's MSL has float4 too (metal::float4), so shaderLanguage checks metal_stdlib first; patch
    0026's msl:apple session was reported as hlsl."""
    from pathlib import Path

    ts = (Path(__file__).resolve().parents[2] / "capture/src/core/collect/gpu.ts").read_text(encoding="utf-8")
    body = ts[ts.index("export function shaderLanguage") :]
    assert body.index("metal_stdlib") < body.index("float4")


def test_webkit_uses_selected_categories_and_excludes_the_benchmark_target():
    source = safari_doc()
    other = safari_doc(**{"display.inner_width": 666, "display.inner_height": 555,
                          "browser.pointer": "coarse", "browser.hover": False})
    target = safari_doc(**{"browser.engine": "blink"})
    docs = engines.selected_docs({"target": target, "source": source, "other": other},
                                 {"platform": "source", "browser": "other", "display": "other"})
    assert engines.snapshot_engine(docs) == "webkit"
    viewport = {"width": 666, "height": 555}
    assert engines.webkit_device(docs)["window"]["inner"] == viewport
    assert engines.webkit_expectations(docs)["display.viewport"] == viewport
    assert engines.webkit_surface(docs, frozenset({"touch"}))["pointer"] == "coarse"


def test_webkit_audio_uses_its_own_build_and_verifies_seconds():
    doc = safari_doc(**{"audio.sample_rate": 48000, "audio.max_channel_count": 2, "audio.output_latency": 0.012})
    features = frozenset({"audio_sample_rate", "audio_output_latency"})
    h = HostInfo("linux", None, False, set(), webkit=True, webkit_features=features)
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s"), {"s": doc}, h)
    rows = {x.parameter: x for x in r.rows}
    for name in ("audio.sample_rate", "audio.max_channel_count", "audio.output_latency"):
        assert rows[name].plan == "APPLY"
    env = env_of(r)
    assert webkit.engine_env(env, features=features)["LDS_AUDIO_OUTPUT_LATENCY"] == "0.012"
    for latency, verdict in ((0.012, "APPLIED"), (0.014, "MISMATCH")):
        captured = safari_doc(**{"audio.output_latency": latency})
        result = engines._report(r.rows, env, {}, {}, {}, captured=captured, features=features)
        observed = by_parameter(result)["audio.output_latency"]
        assert (observed["result"], observed["observed"]) == (verdict, latency)
    assert next(x for x in plan(doc).rows if x.parameter == "audio.output_latency").plan == "INFO"


def test_missing_webkit_reading_does_not_embed_the_snapshot():
    planned = ExpectedRow(adapter="browser", parameter="capabilities.camera_modes", requested={}, plan="APPLY")
    captured = safari_doc()
    result = engines._captured_row(planned, captured, frozenset({"camera_modes"}))
    assert result.result == "INFO"
    assert captured.value("platform", "user_agent") not in result.reason
    unobserved = captured.model_copy(
        update={"observations": [o for o in captured.observations if (o.category, o.name) != ("cpu", "math")]}
    )
    patched = ExpectedRow(adapter="browser", parameter="cpu.math", source={"sin": 1}, plan="INFO",
                          mechanism=engines.PATCHED)
    output = engines._engine_output(patched, unobserved, patched=(engines.PATCHED, "class", "math patch"))
    assert output.result == "INFO"
    assert "no reading" in output.reason
    assert unobserved.value("platform", "user_agent") not in output.reason


def test_webkit_gtk_only_applies_integer_scales():
    assert engines.applies("display.device_pixel_ratio", "device_scale_factor", 2.0, platform="linux") == "NATIVE"
    assert engines.applies("display.device_pixel_ratio", "device_scale_factor", 1.5, platform="linux") is None
    assert engines.applies("display.device_pixel_ratio", "device_scale_factor", None, platform="linux") is None
    assert engines.applies("display.device_pixel_ratio", "device_scale_factor", True, platform="linux") is None
    for plat in ("darwin", "win32"):
        assert engines.applies("display.device_pixel_ratio", "device_scale_factor", 1.5, platform=plat) == "NATIVE"
    doc = safari_doc(**{"display.device_pixel_ratio": 1.5})
    for host_os, expected in (("linux", "UNSUPPORTED"), ("macos", "APPLY"), ("windows", "APPLY")):
        r = resolve(LabProfileCreate(name="p", source_snapshot_id="s"), {"s": doc},
                    HostInfo(host_os, None, False, set(), webkit=True))
        dpr = next(x for x in r.rows if x.parameter == "display.device_pixel_ratio")
        assert dpr.plan == expected


def test_engine_inputs_exclude_the_same_invalid_values_as_the_plan():
    doc = safari_doc(**{"capabilities.apis": "bad", "audio.sample_rate": "48000"})
    selected = engines.selected_docs({"s": doc}, {"capabilities": "s", "audio": "s"})
    assert selected["audio"].value("audio", "sample_rate") is None
    assert engines.webrtc_run(selected, None) == {}
    assert doc.value("audio", "sample_rate") == "48000"


def test_webkit_result_requires_a_bounded_complete_body():
    import contextlib
    import http.client
    import socket

    page = engines._CapturePage()
    try:
        for size, expected in (("-1", 400), ("5", 400), (str(engines.MAX_BODY + 1), 413), ("2", 204)):
            conn = http.client.HTTPConnection("127.0.0.1", page.server_port, timeout=3)
            try:
                conn.request("POST", f"/result?nonce={page.nonce}", body=b"{}", headers={"Content-Length": size})
                if size == "5":  # truncated body: signal EOF so rfile.read() returns early
                    with contextlib.suppress(OSError):
                        conn.sock.shutdown(socket.SHUT_WR)
                status = conn.getresponse().status
                assert status == expected
                assert page.result == (b"{}" if expected == 204 else None)
            finally:
                conn.close()
    finally:
        page.shutdown()
        page.server_close()
