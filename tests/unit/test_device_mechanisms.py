"""Device parameters (WebGL caps, fonts, audio output, CPU throttling): flags, process env, CDP commands,
fontconfig, PulseAudio setup, validator statuses, diagnostics checks and the in-session verification transport."""

import asyncio
import base64
import json
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from lds.core.errors import LdsError
from lds.diagnostics import browser as diag_browser
from lds.diagnostics.service import analyze, realism
from lds.media.audio import VirtualAudio
from lds.platform import fontconfig
from lds.runtime.browser import emulation
from lds.runtime.browser.manager import BrowserRuntimeManager
from lds.runtime.browser.supervisor import Supervisor
from lds.schemas.environment import BrowserEnvironmentConfig, FontSet
from lds.services.consistency import Context, validate


def env(**kw):
    return BrowserEnvironmentConfig.model_validate(kw)


CAPS = {
    "webgl2": True,
    "ext1": ["OES_texture_float"],
    "ext2": ["EXT_color_buffer_float"],
    "limits": {"MAX_TEXTURE_SIZE": 4096},
}


def test_webgl_caps_switch_only_with_the_patch_and_webgl2_off_is_stock():
    assert "webgl_caps" in emulation.NATIVE_FEATURES
    e = env(webgl_caps=CAPS)
    flags = emulation.native_flags(e, frozenset({"webgl_caps"}))
    (caps,) = [f for f in flags if f.startswith("--lds-webgl-caps=")]
    assert json.loads(base64.b64decode(caps.split("=", 1)[1])) == CAPS
    assert emulation.native_flags(e, frozenset()) == []  # a build without patch 0005 ignores it
    assert "--disable-webgl2" not in emulation.chromium_flags(e)
    off = env(webgl_caps={"webgl2": False})
    assert "--disable-webgl2" in emulation.chromium_flags(off)
    assert emulation.chromium_flags(env(webgl="disabled", webgl_caps={"webgl2": False})).count("--disable-webgl2") == 1
    for limits in ({"MAX_VERTEX_ATTRIBS": 8}, {"MAX_3D_TEXTURE_SIZE": 128}):  # not enforced by patch 0005 / ignored
        with pytest.raises(ValueError):
            env(webgl_caps={"limits": limits})


def test_cpu_throttling_is_the_patchs_switch_not_devtools():
    """Patch 0070: the profile's rate is --lds-cpu-throttling, labelled as the build's; a build
    without it has no throttling at all (no DevTools fallback) and the validator says so."""
    patched = ctx(build_patch={"features": ["cpu_throttling"]})
    assert validate(env(cpu_throttling_rate=4), patched).params["cpu_throttling_rate"] == "NATIVE (LDS patch)"
    r = validate(env(cpu_throttling_rate=4), ctx(build_patch={"features": ["locale"]}))
    assert r.params["cpu_throttling_rate"] == "UNSUPPORTED"
    assert "cpu_throttling_unsupported" in {i["code"] for i in r.issues}


def test_fontconfig_allow_list_is_escaped_xml():
    library = Path("/data/fonts & more")
    conf = emulation.fontconfig_conf(["DejaVu Serif", "Bob's Font"], library)
    root = ET.fromstring(conf.split("\n", 2)[2])  # past the XML declaration and DOCTYPE
    assert root.find("include").text == fontconfig.system_conf()  # /etc/fonts/fonts.conf, Windows: the prefix's
    assert root.find("dir").text == str(library)
    assert "&amp;" in conf
    rejected = [p.find("patelt/bool").text for p in root.findall("selectfont/rejectfont/pattern")]
    assert rejected == ["true", "false"]  # by pattern: a glob reject-all would also drop the system font dirs
    accepted = [p.find("patelt/string").text for p in root.findall("selectfont/acceptfont/pattern")]
    assert accepted == ["DejaVu Serif", "Bob's Font"]
    assert emulation.fontconfig_conf(["A<b>"], None).count("<dir>") == 0 and "A&lt;b&gt;" in emulation.fontconfig_conf(
        ["A<b>"], None
    )


def test_fontconfig_hides_a_substitute_under_its_own_name():
    aliases = {"Arial": "Liberation Sans", "Helvetica": "Liberation Sans", "Times": "Tinos", "Menlo": "sans-serif"}
    conf = emulation.fontconfig_conf(["Arial", "Helvetica", "Times", "Tinos", "Menlo"], None, aliases)
    root = ET.fromstring(conf.split("\n", 2)[2])
    hidden = [m.find("test/string").text for m in root.findall("match")]
    assert hidden == ["Liberation Sans"]  # once; not a family of the device's own (Tinos) nor a generic
    assert conf.index("<match") < conf.index("<alias>")  # before the aliases: "Arial" still gets Liberation Sans
    assert root.find("match/edit/string").text == emulation.HIDDEN_FAMILY


def test_a_closed_sets_hidden_substitute_loses_its_full_name_at_scan_time(tmp_path):
    """Chrome's local() and WebKit 0055's full-name match list faces without the request rules, so a substitute
    hidden under its own name (fontconfig_hidden) loses its full and PostScript names when the closed set scans it;
    the rule is part of the scan rules, so the set's cache is another one."""
    aliases = {"Arial": "Liberation Sans", "Times": "Tinos"}
    closed = emulation.fontconfig_conf(["Arial", "Times", "Tinos"], None, aliases, cache=tmp_path / "cache")
    root = ET.fromstring(closed.split("\n", 2)[2])
    unnamed = [m for m in root.findall("match") if m.get("target") == "scan" and m.find("edit[@name='fullname']") is not None]
    assert [m.find("test/string").text for m in unnamed] == ["Liberation Sans"]  # not the set's own Tinos
    assert {e.get("name") for e in unnamed[0].findall("edit")} == {"fullname", "fullnamelang", "postscriptname"}
    plain = emulation.fontconfig_conf(["Arial", "Times", "Tinos"], None, {}, cache=tmp_path / "cache")
    assert root.find("cachedir").text != ET.fromstring(plain.split("\n", 2)[2]).find("cachedir").text


@pytest.mark.skipif(shutil.which("fc-list") is None, reason="fontconfig missing")
async def test_fontconfig_restricts_and_refuses_an_empty_set(tmp_path):
    if not subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True).stdout.strip():
        pytest.skip("no fonts installed")
    family = subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True).stdout.splitlines()[0]
    family = family.split(",")[0]
    mgr = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path))
    procenv = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
    }
    conf, _, _ = await BrowserRuntimeManager._fontconfig(
        mgr, tmp_path / "p", BrowserEnvironmentConfig(), FontSet(families=[family]), procenv
    )
    assert conf == str(tmp_path / "p" / "fontconfig" / "fonts.conf")
    listed = subprocess.run(
        ["fc-list", ":", "family"], capture_output=True, text=True, env={**procenv, "FONTCONFIG_FILE": conf}
    ).stdout
    assert {line.split(",")[0] for line in listed.splitlines()} == {family}
    with pytest.raises(LdsError) as err:
        await BrowserRuntimeManager._fontconfig(mgr, tmp_path / "p", BrowserEnvironmentConfig(), FontSet(families=["No Such Font Family"]), procenv)
    assert err.value.code == "font_set_empty" and err.value.status == 422


def test_pulseaudio_output_only_and_with_a_microphone(tmp_path):
    out = VirtualAudio(tmp_path, {"output": {"sample_rate": 44100, "channels": 6}})
    argv = " ".join(out.argv("pulseaudio"))
    assert out.source is None and "module-pipe-source" not in argv  # no microphone appears
    assert "module-null-sink sink_name=speakers rate=44100 channels=6" in argv
    assert out.daemon_conf().startswith("default-sample-rate = 44100\ndefault-sample-channels = 6\n")
    mic = {"microphone_source": {"kind": "silence"}, "sample_rate": 48000, "channels": 1}
    both = VirtualAudio(tmp_path, {**mic, "output": {"sample_rate": 96000, "channels": 2}})
    argv = " ".join(both.argv("pulseaudio"))
    assert "rate=48000 channels=1" in argv.split("module-pipe-source", 1)[1]  # the mic keeps its own format
    assert both.daemon_conf().startswith("default-sample-rate = 96000\ndefault-sample-channels = 2\n")
    # no output format set: a mono microphone must not make the speakers mono
    plain = VirtualAudio(tmp_path, mic)
    assert plain.daemon_conf().startswith("default-sample-rate = 48000\ndefault-sample-channels = 2\n")


def ctx(**kw):
    base = dict(
        runtime="chromium", isolation="process", build_version="157.0.8103.78", host="linux", pulseaudio_available=True
    )
    base.update(kw)
    return Context(**base)


def codes(report):
    return {i["code"]: i["level"] for i in report.issues}


def test_parameter_statuses_and_validation(x86_host, linux_gpu_host):  # a Linux PC's class rows
    e = env(
        webgl_caps=CAPS,
        fonts={"families": ["DejaVu Serif"]},
        audio_output={"sample_rate": 48000, "channels": 2},
        cpu_throttling_rate=3,
        timezone="Europe/Berlin",  # no exit zone or IPv4-only notes: this test is about the device mechanisms
        ip_family="auto",
        follow_exit=False,  # nor the exit's place (test_emulation_consistency)
    )
    r = validate(e, ctx(build_patch={"features": ["webgl_caps", "locale", "cpu_throttling"]}))  # locale: patch 0008
    assert r.params["webgl_caps"] == "NATIVE (LDS patch)" and r.params["fonts"] == "NATIVE"
    assert r.params["audio_output"] == "NATIVE" and r.params["cpu_throttling_rate"] == "NATIVE (LDS patch)"
    # every profile reports Widevine off; the WebGL caps go on the command line of a build without switches_file;
    # a build without raster_arch draws canvas on the CPU with this host's code paths (patch 0031), one without
    # audio_arch renders WebAudio with them (patch 0034), one without keyboard_layout shows this host's layout, not the
    # one of the profile's language (patch 0043); one without 0065 lists this machine's cameras
    # (media_devices-1; the profile's own PulseAudio server for its output format lists none of its microphones)
    info = ("cpu_throttling_js_threads", "widevine_off", "switches_on_command_line", "camera_host")
    assert codes(r) == dict.fromkeys(info, "info") | {
        "raster_arch_unsupported": "warning", "audio_arch_unsupported": "warning",
        "screen_window_unsupported": "warning"}  # fmt: skip
    full = validate(e, ctx(build_patch={"features": ["webgl_caps", "locale", "cpu_throttling", "file_cameras",
                                                     "audio_devices"]}))  # fmt: skip
    assert "camera_host" not in codes(full) and "audio_host" not in codes(full)  # none of this machine's devices
    bare = validate(e.model_copy(update={"audio_output": None}), ctx(build_patch={"features": ["locale"]}))
    assert codes(bare)["audio_host"] == "info"  # no 0066 and no PulseAudio server: the host's microphones
    r = validate(e, ctx(pulseaudio_available=False))
    assert r.params["webgl_caps"] == "UNSUPPORTED" and r.params["audio_output"] == "UNAVAILABLE"
    assert codes(r)["webgl_caps_unsupported"] == "warning" and codes(r)["pulseaudio_missing"] == "error"
    r = validate(e, ctx(host="macos"))
    assert r.params["fonts"] == r.params["audio_output"] == "UNSUPPORTED"
    assert codes(r)["fonts_unsupported"] == codes(r)["audio_output_unsupported"] == "warning"
    # a build with its own fontconfig stack (win-0033, mac-0033: feature font_platform) takes the profile's set there
    assert validate(e, ctx(host="windows", build_patch={"features": ["font_platform"]})).params["fonts"] == "NATIVE"
    with pytest.raises(ValueError, match="below the WebGL2 minimum"):
        env(webgl_caps={"limits": {"MAX_TEXTURE_SIZE": 1024}})


RAW = {
    "webgl_caps": {
        "webgl": {
            "extensions": ["OES_texture_float"],
            "limits": {"MAX_TEXTURE_SIZE": 4096, "MAX_VIEWPORT_DIMS": [4096, 4096]},
        },
        "webgl2": {"extensions": ["EXT_color_buffer_float"], "limits": {"MAX_TEXTURE_SIZE": 4096}},
        "offscreen": {"webgl": True, "webgl2": True},
    },
    "fonts": {"method": "local_font_access", "families": ["DejaVu Serif"]},
    "audio": {"available": True, "sampleRate": 48000, "maxChannelCount": 6},
    "emulation": {"native": ["cpu_throttling"], "applied": {}, "errors": {}, "cpu_throttling_rate": 4},
}


DEVICE = {
    "webgl2",
    "webgl_extensions",
    "webgl2_extensions",
    "webgl_limits",
    "fonts",
    "audio_output",
    "cpu_throttling_rate",
}


def test_diagnostics_check_the_device_parameters():
    e = env(
        webgl_caps={**CAPS, "limits": {"MAX_TEXTURE_SIZE": 4096, "MAX_VIEWPORT_DIMS": 4096}},
        fonts={"families": ["DejaVu Serif"]},
        audio_output={"sample_rate": 48000, "channels": 6},
        cpu_throttling_rate=4,
    )
    a = analyze(e, {}, RAW)
    for name in DEVICE:
        assert a["checks"][name]["result"] == "match", (name, a["checks"][name])
    bad = json.loads(json.dumps(RAW))
    bad["webgl_caps"]["webgl"]["extensions"].append("WEBGL_debug_renderer_info")  # not on the allow-list
    bad["webgl_caps"]["webgl2"]["limits"]["MAX_TEXTURE_SIZE"] = 8192  # clamp not applied
    bad["fonts"]["families"].append("DejaVu Sans")
    bad["audio"]["maxChannelCount"] = 2
    bad["emulation"]["native"] = []  # a build without patch 0070: no throttling
    assert set(analyze(e, {}, bad)["mismatches"]) & DEVICE == {
        "webgl_extensions",
        "webgl_limits",
        "fonts",
        "audio_output",
        "cpu_throttling_rate",
    }
    # WebGL2 off must hold for OffscreenCanvas too
    off = analyze(
        env(webgl_caps={"webgl2": False}), {}, {"webgl_caps": {"webgl2": None, "offscreen": {"webgl2": True}}}
    )
    assert set(off["mismatches"]) & DEVICE == {"webgl2"}
    # a width probe sees only its candidates
    probe = {"method": "probe", "candidates": ["Arial", "DejaVu Serif"], "families": ["DejaVu Serif"]}
    assert analyze(e, {}, {**RAW, "fonts": probe})["checks"]["fonts"]["result"] == "match"
    probe["families"] = []
    assert analyze(e, {}, {**RAW, "fonts": probe})["checks"]["fonts"]["result"] == "mismatch"
    probe["candidates"] = ["Arial"]
    assert analyze(e, {}, {**RAW, "fonts": probe})["checks"]["fonts"]["result"] == "unverified"
    assert set(analyze(env(), {}, RAW)["checks"]).isdisjoint(DEVICE)  # rows only for configured parameters


def test_device_checks_without_an_observation_are_unverified_and_limits_exact():
    e = env(webgl_caps={"webgl2": False, "limits": {"MAX_TEXTURE_SIZE": 4096}}, fonts={"families": ["Arial"]})
    checks = analyze(e, {}, {"errors": {"webgl_caps": "boom", "fonts": "boom"}})["checks"]
    assert {checks[k]["result"] for k in ("webgl2", "webgl_limits", "fonts")} == {"unverified"}
    raw = {"webgl_caps": {"webgl": {"extensions": [], "limits": {"MAX_TEXTURE_SIZE": 8192}}, "webgl2": None}}
    for target, result in ((16384, "mismatch"), (8192, "match"), (4096, "mismatch")):  # 16384: the host is lower
        e = env(webgl_caps={"limits": {"MAX_TEXTURE_SIZE": target}})
        assert analyze(e, {}, raw)["checks"]["webgl_limits"]["result"] == result, target


def test_privacy_checks_compare_what_the_page_sees():
    """Tracking protection: a row per setting the profile turns on, from diag.js's privacy step and the headers."""
    e = env(webrtc_policy="off", battery="fixed", webgpu="disabled", netinfo="4g", global_privacy_control=True,
            do_not_track=True)  # fmt: skip
    battery = {"charging": True, "level": 1, "chargingTime": 0, "dischargingTime": None}
    seen = {"rtcPeerConnection": "undefined", "battery": battery, "effectiveType": "4g",
            "globalPrivacyControl": True, "doNotTrack": "1"}  # fmt: skip
    raw = {"privacy": seen, "webgpu": {"available": False}, "http_headers": {"sec-gpc": "1", "dnt": "1"}}
    keys = {"webrtc_off", "battery", "webgpu", "netinfo", "global_privacy_control", "do_not_track"}
    checks = analyze(e, {"battery": "NATIVE (LDS patch)"}, raw)["checks"]
    assert {k: checks[k]["result"] for k in keys} == dict.fromkeys(keys, "match")
    assert checks["battery"]["mechanism"] == "NATIVE (LDS patch)"
    leak = {"privacy": {**seen, "rtcPeerConnection": "function", "battery": {**battery, "level": 0.42},
                        "effectiveType": "3g", "globalPrivacyControl": False, "doNotTrack": None},
            "webgpu": {"available": True}, "http_headers": {}}  # fmt: skip
    assert set(analyze(e, {}, leak)["mismatches"]) >= keys
    assert {analyze(e, {}, {})["checks"][k]["result"] for k in keys} == {"unverified"}  # the steps failed
    slow = {**raw, "webgpu": {"available": None, "timeout": True}}  # diag.js: requestAdapter() outlived its 3 s
    assert analyze(e, {}, slow)["checks"]["webgpu"]["result"] == "unverified"  # slow is not off
    off = analyze(env(do_not_track=False), {}, {**raw, "privacy": {**seen, "doNotTrack": None}, "http_headers": {}})
    assert off["checks"]["do_not_track"]["result"] == "match"  # DNT managed off: no header, navigator null
    assert set(analyze(env(), {}, raw)["checks"]).isdisjoint(keys)  # rows only for what the profile turns on


def test_font_check_follows_fontconfig_names():
    # fontconfig matches names ignoring case and blanks; pages list the first family name of each font
    e = env(fonts={"families": ["dejavu  SERIF", "Lab Serif Light"]})
    fc = [["DejaVu Serif"], ["Lab Serif", "Lab Serif Light"]]
    raw = {"fonts": {"method": "local_font_access", "families": ["DejaVu Serif", "Lab Serif"]}, "fontconfig": fc}
    assert analyze(e, {}, raw)["checks"]["fonts"]["result"] == "match"
    raw["fonts"]["families"].append("DejaVu Sans")  # outside the set
    assert analyze(e, {}, raw)["checks"]["fonts"]["result"] == "mismatch"
    raw = {"fonts": {"method": "local_font_access", "families": ["DejaVu Serif"]}, "fontconfig": fc[:1]}
    assert analyze(e, {}, raw)["checks"]["fonts"]["result"] == "mismatch"  # a requested family is not installed


def test_mono_output_is_a_realism_note():
    notes = realism(env(), {"audio": {"available": True, "sampleRate": 48000, "maxChannelCount": 1}})["notes"]
    assert [n["code"] for n in notes] == ["audio_channels"]


class FakeCdp:
    def __init__(self, fail: set[str] = frozenset()):
        self.sent: list[tuple[str, dict, str | None]] = []
        self.fail = fail

    async def send(self, method, params=None, session=None, timeout=30):
        from lds.runtime.browser.cdp import CdpError

        self.sent.append((method, params or {}, session))
        if session in self.fail:
            raise CdpError(method, {"message": "Operation is only supported for pages, not workers"})
        return {}


async def test_live_cpu_throttling_update_rewrites_the_rate_file(tmp_path):
    """The runtime starts Chromium with --lds-cpu-throttling=<its file> (patch 0070) and a live update (calibration)
    rewrites the file, which the browser reads every 250 ms; no DevTools command is sent."""
    from lds.runtime.host import RuntimeHost
    from lds.runtime.spec import RuntimeSpec

    host = RuntimeHost(
        RuntimeSpec(
            profile_id="p",
            chrome_path="/bin/false",
            args=[],
            env={"TMPDIR": str(tmp_path)},
            user_data_dir="/x",
            lock_path="/x",
            log_dir="/x",
            socket_path="/nonexistent/s",
            status_path="/x",
            environment={"cpu_throttling_rate": 4},
            native_features=["cpu_throttling"],
        ),
        install_signal_handlers=False,
    )
    cdp = FakeCdp()
    host.cdp = cdp
    host.supervisor = Supervisor(cdp, host.env)
    rate = tmp_path / "lds-cpu-rate"
    assert f"--lds-cpu-throttling={rate}" in host._argv() and rate.read_text() == "4\n"
    res = await host.m_emulation_update({"cpu_throttling_rate": None})
    assert res == {"cpu_throttling_rate": None, "error": None} and rate.read_text() == "1\n"
    await host.m_emulation_update({"cpu_throttling_rate": 2.5})
    assert rate.read_text() == "2.5\n" and (await host.m_status({}))["emulation"]["mode"] == "native"
    with pytest.raises(LdsError) as err:
        await host.m_emulation_update({"cpu_throttling_rate": 0.5})  # cannot make the machine faster
    assert err.value.code == "bad_params"
    assert cdp.sent == []
    # the control socket's CDP passthrough sets no value: no Emulation domain, not even throttling
    cdp.sent.clear()
    for method in ("Emulation.setDeviceMetricsOverride", "Emulation.setCPUThrottlingRate"):
        with pytest.raises(LdsError) as err:
            await host.m_cdp({"method": method, "params": {}})
        assert err.value.code == "cdp_denied"
    assert await host.m_cdp({"method": "Target.getTargets"}) == {} and [m for m, _, _ in cdp.sent] == ["Target.getTargets"]


async def test_workers_get_no_devtools_emulation():
    """Workers take the profile's values from the LDS build's switches: the supervisor only lets them run."""
    cdp = FakeCdp()
    sup = Supervisor(cdp, env(user_agent="UA", platform="Win32", hardware_concurrency=4, cpu_throttling_rate=2))
    info = {"targetId": "w", "type": "service_worker"}
    await sup._on_attached({"sessionId": "s", "targetInfo": info, "waitingForDebugger": True}, None)
    assert cdp.sent == [("Runtime.runIfWaitingForDebugger", {}, "s")]


async def http(port: int, method: str, path: str, body: bytes = b"") -> tuple[int, bytes]:
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(
        f"{method} {path} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n\r\n".encode()
        + body
    )
    await w.drain()
    data = await r.read()
    w.close()
    head, _, rest = data.partition(b"\r\n\r\n")
    return int(head.split()[1]), rest


async def test_devicelab_run_serves_the_capture_page_and_returns_the_posted_doc(tmp_path, monkeypatch):
    page = tmp_path / "capture.html"
    page.write_text("<!doctype html><title>capture</title>")
    monkeypatch.setattr(diag_browser, "CAPTURE_PAGE", page)
    sw = tmp_path / "capture-sw.js"  # the page's service worker, beside it (browser.worker_scopes)
    sw.write_text("self.postMessage({})")
    monkeypatch.setattr(diag_browser, "SERVICE_WORKER", sw)
    fc_list = tmp_path / "bin" / "fc-list"  # the profile's fontconfig as the runtime lists it
    fc_list.parent.mkdir()
    fc_list.write_text("#!/bin/sh\nprintf 'Lab Serif,Lab Serif Light\\nA\\\\, B\\nLab Serif,Lab Serif Light\\n'\n")
    fc_list.chmod(0o755)
    # Chromium on Windows reads no fontconfig (DirectWrite): its profile has none, and no list
    fc_env = {} if sys.platform == "win32" else {"PATH": str(fc_list.parent), "FONTCONFIG_FILE": "x"}
    ext = diag_browser.DiagnosticsExtension()
    cdp = FakeCdp()
    seen: dict = {"result": {"format": "doc"}}

    async def open_page(url: str) -> str:
        async def page_runs():
            u = urlsplit(url)
            seen["query"] = parse_qs(u.query)
            seen["page"] = await http(u.port, "GET", f"{u.path}?{u.query}")
            nonce = seen["query"]["nonce"][0]
            seen["sent_before_capture"] = list(cdp.sent)  # the scan runs without capture permission
            seen["capture"] = await http(u.port, "POST", f"/capture?nonce={nonce}")
            try:
                seen["post"] = await http(u.port, "POST", f"/result?nonce={nonce}", json.dumps(seen["result"]).encode())
            except (ConnectionResetError, BrokenPipeError):  # a 413 is answered before the body is read (macOS: EPIPE)
                seen["post"] = (413,)

        seen["task"] = asyncio.get_running_loop().create_task(page_runs())
        return "T1"

    host = SimpleNamespace(
        spec=SimpleNamespace(profile_id="p1", env=fc_env),
        gateway=None,
        control=SimpleNamespace(methods={}),
        env=env(cpu_throttling_rate=2),
        cdp=cdp,
        open_page=open_page,
        supervisor=SimpleNamespace(forget=lambda t: seen.setdefault("forgot", t)),
    )

    async def m_status(_p):
        return {"emulation": {"cpu_throttling_rate": 2}, "browser": {"product": "Chrome/157"}}

    host.m_status = m_status
    await ext.start(host)
    try:
        assert "devicelab.run" in host.control.methods
        res = await ext.devicelab_run({"bench": ["cpu.int_arith", "cpu.sort"], "fonts": True, "timeout": 5})
        assert res == {
            "doc": {"format": "doc"},
            "emulation": {"cpu_throttling_rate": 2},
            "browser": {"product": "Chrome/157"},
            "fontconfig": [["A, B"], ["Lab Serif", "Lab Serif Light"]] if fc_env else None,
        }
        await seen["task"]
        q = seen["query"]
        assert q["mode"] == ["verify"] and q["bench"] == ["cpu.int_arith,cpu.sort"] and q["fonts"] == ["1"]
        assert seen["page"] == (200, page.read_bytes()) and seen["post"][0] == 204
        origin = f"http://127.0.0.1:{ext.port}"
        assert (
            "Browser.setPermission",
            {"permission": {"name": "local-fonts"}, "setting": "granted", "origin": origin},
            None,
        ) in cdp.sent
        assert seen["capture"][0] == 204
        for name in ("camera", "microphone"):  # capture only after the scan (POST /capture), reset after the run
            grant = ("Browser.setPermission", {"permission": {"name": name}, "setting": "granted", "origin": origin},
                     None)  # fmt: skip
            assert grant not in seen["sent_before_capture"] and grant in cdp.sent
            assert ("Browser.setPermission", {**grant[1], "setting": "prompt"}, None) in cdp.sent
        assert ("Target.closeTarget", {"targetId": "T1"}, None) in cdp.sent and seen["forgot"] == "T1"
        # getScreenDetails() for the page only when the device's capture had window-management (its screens, label)
        wm = {"permission": {"name": "window-management"}, "setting": "granted", "origin": origin}
        assert ("Browser.setPermission", wm, None) not in cdp.sent
        host.env = env(cpu_throttling_rate=2, screen_label="DELL P2419H")
        await ext.devicelab_run({"timeout": 5})
        await seen["task"]
        assert ("Browser.setPermission", wm, None) in cdp.sent
        seen["result"] = {"error": "WebGL benchmark crashed"}  # the page reports its failure: no waiting for timeout
        with pytest.raises(LdsError) as err:
            await asyncio.wait_for(ext.devicelab_run({"timeout": 60}), 5)
        assert err.value.code == "page_failed" and "crashed" in err.value.message
        seen["result"] = {"x": "y" * diag_browser.MAX_BODY}
        with pytest.raises(LdsError) as err:
            await asyncio.wait_for(ext.devicelab_run({"timeout": 60}), 5)
        await seen["task"]
        assert err.value.code == "result_too_large" and seen["post"][0] == 413
        assert (await http(ext.port, "GET", "/other.html"))[0] == 404
        assert await http(ext.port, "GET", "/capture-sw.js") == (200, sw.read_bytes())
        monkeypatch.setattr(diag_browser, "CAPTURE_PAGE", tmp_path / "missing.html")
        with pytest.raises(LdsError) as err:
            await ext.devicelab_run({})
        assert err.value.code == "web_ui_not_built" and err.value.status == 409
        assert (await http(ext.port, "GET", "/lab.html"))[0] == 404
    finally:
        await ext.stop()
