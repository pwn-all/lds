import copy
import json
from pathlib import Path

from lds.devicelab import stats
from lds.devicelab.report import TLS_HELLO_EQUAL, UNOBSERVED_HELLO, build_report, throttle_row
from lds.devicelab.resolve import (
    COMPARED,
    COMPARED_REASON,
    NOT_CAPTURED,
    OWN,
    TLS_HELLO_SWITCHED,
    TLS_TAI,
    HostInfo,
    resolve,
)
from lds.devicelab.schemas import CONTROL_SET, BenchmarkResult, DeviceSnapshotDoc, ExpectedRow, LabProfileCreate
from lds.devicelab.validator import validate_snapshot
from lds.schemas.environment import BrowserEnvironmentConfig
from tests.unit.test_devicelab_validator import SAMPLE_1_11, upgrade

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
FONTS = ["DejaVu Sans", "DejaVu Serif"]
DROPPED = ["EXT_texture_filter_anisotropic", "WEBGL_compressed_texture_s3tc", "WEBGL_compressed_texture_s3tc_srgb"]
VERSION = "157.0.8103.78"


def host_doc():
    """A real capture of this host (tests/integration/test_capture_page.py)."""
    return json.loads((FIXTURES / "capture-host.json").read_text())


def weaker_device(slower=3.0, names=CONTROL_SET):
    """A weaker device derived from the host's real capture: fewer WebGL extensions, MAX_TEXTURE_SIZE 4096, no
    WebGL2, two of the host's font families (and the scripts they draw), 48 kHz / 6 channels, the control set `slower` times slower (stats
    recomputed; `names`: which benchmarks); the Chrome identity is kept."""
    d = host_doc()
    d["device"] = {**d["device"], "name": "Weaker test device", "description": "derived from capture-host.json"}
    obs = {(o["category"], o["name"]): o for o in d["observations"]}

    def put(cat, name, value, status="available"):
        obs[cat, name].update(value=value, status=status)

    put("gpu", "webgl.extensions", [e for e in obs["gpu", "webgl.extensions"]["value"] if e not in DROPPED])
    put("gpu", "webgl.limits", {**obs["gpu", "webgl.limits"]["value"], "MAX_TEXTURE_SIZE": 4096})
    put("gpu", "webgl2.available", False)
    for name in ("webgl2.version", "webgl2.glsl_version", "webgl2.extensions", "webgl2.limits", "webgl2.samples"):
        put("gpu", name, None, "unavailable")
    put("capabilities", "apis", {**obs["capabilities", "apis"]["value"], "webgl2": False})
    put("fonts", "families", FONTS)
    # what the two DejaVu families draw (measured in a session): none of these scripts, a monochrome emoji
    no = ("syriac", "thaana", "devanagari", "bengali", "gurmukhi", "gujarati", "oriya", "tamil", "telugu", "kannada",
          "malayalam", "sinhala", "thai", "tibetan", "myanmar", "khmer", "mongolian", "ethiopic", "cherokee", "yi",
          "javanese")  # fmt: skip
    put("fonts", "coverage", {**obs["fonts", "coverage"]["value"], **dict.fromkeys(no, False), "emoji": "mono"})
    put("audio", "sample_rate", 48000)
    put("audio", "max_channel_count", 6)
    for b in d["benchmarks"]:
        if b["name"] in names:
            b["samples"] = [x * slower for x in b["samples"]]
            res = BenchmarkResult.model_validate(b)
            st, out, stability = stats.recompute(res)
            b.update(stats=st.model_dump(), outliers=out, stability=stability)
    assert validate_snapshot(d).status != "INVALID", validate_snapshot(d).issues
    return d


def patched_host():
    feats = ["user_agent", "client_hints", "ch_build_grease", "platform", "hardware_concurrency", "device_memory",
             "color_depth", "timezone", "locale", "webgl_caps", "screen", "viewport", "max_fps", "cpu_throttling"]
    build = {"id": "b1", "version": VERSION, "major": 157, "features": feats}
    return HostInfo("linux", build, True, {"DejaVu Sans", "DejaVu Sans Mono", "DejaVu Serif"})


def resolved_weaker():
    spec = LabProfileCreate(name="weaker", source_snapshot_id="s1",
                            enabled_adapters={"performance": True},
                            performance_settings={"mode": "relative"},
                            configuration_settings={"browser": {"timezone": "UTC", "follow_exit": False}, "webgl": {"identity": "host"}})  # the captured one (R4: else the exit's)
    r = resolve(spec, {"s1": DeviceSnapshotDoc.model_validate(weaker_device())}, patched_host())
    assert r.env is not None
    return r


def by_param(report):
    return {row["parameter"]: row for row in report["rows"]}


def lfa(d, families):
    """The page's fonts as Local Font Access reports them (verify mode grants the permission)."""
    d = copy.deepcopy(d)
    for o in d["observations"]:
        if o["category"] == "fonts" and o["name"] in ("families", "method"):
            o["value"] = families if o["name"] == "families" else "local_font_access"
    return DeviceSnapshotDoc.model_validate(d)


def test_a_session_that_shows_the_requested_values_is_applied_row_by_row():
    r = resolved_weaker()
    # the session's capture page (collector 1.12.1) shows navigator.cpuPerformance, which the device's capture lacks
    tier = next(row.requested for row in r.rows if row.parameter == "cpu.performance")
    session = weaker_device()
    session["observations"].append({"category": "cpu", "name": "performance", "source": "navigator.cpuPerformance",
                                    "method": "api", "value": tier, "status": "available", "note": ""})  # fmt: skip
    seen = lfa(session, FONTS)
    rep = by_param(build_report(r.rows, seen, r.env, VERSION, [["DejaVu Sans"], ["DejaVu Serif"]], None))
    applied = [p for p, row in rep.items() if row["result"] == "APPLIED"]
    assert not [p for p, row in rep.items() if row["result"] == "MISMATCH" and p != "cpu_throttling_rate"], rep
    for p in ("gpu.webgl.extensions", "gpu.webgl.limits.MAX_TEXTURE_SIZE", "gpu.webgl2.available", "fonts.families",
              "audio.sample_rate", "audio.max_channel_count", "display.screen", "display.viewport",
              "display.device_pixel_ratio", "display.color_depth", "browser.languages", "browser.timezone",
              "browser.locale", "platform.user_agent", "client_hints", "platform.navigator_platform",
              "cpu.logical_processors", "cpu.device_memory_gb", "cpu.performance"):
        assert p in applied, (p, rep.get(p))
    assert rep["gpu.webgl.limits.MAX_TEXTURE_SIZE"]["observed"] == 4096
    assert rep["platform.user_agent"]["observed"].count("HeadlessChrome/157.0.0.0") == 1  # {major} expanded
    gpu = rep["gpu.webgl.unmasked_renderer"]  # not substituted: the host's own renderer is shown
    assert gpu["result"] == "UNSUPPORTED" and "SwiftShader" in gpu["observed"] and gpu["reason"] and gpu["alternative"]
    rate = rep["display.refresh_rate_hz"]  # the limit 60 (--lds-max-fps), measured as rAF intervals: within 5%
    assert (rate["result"], rate["requested"], rate["observed"]) == ("APPLIED", 60, 59.9)
    attribs = rep["gpu.webgl.limits.MAX_VERTEX_ATTRIBS"]  # this build has 0005 only: the host's value is shown
    assert attribs["result"] == "UNSUPPORTED" and attribs["observed"] == 16
    assert "no brands" in rep["client_hints"]["reason"]  # APPLIED covers only what the page reads back
    # throttling was requested but not measured: never claimed
    assert rep["cpu_throttling_rate"]["result"] == "MISMATCH"


def test_the_unrestricted_host_shows_every_mismatch_with_its_value():
    r = resolved_weaker()
    host = DeviceSnapshotDoc.model_validate(host_doc())  # a session where nothing was applied
    rep = build_report(r.rows, host, r.env, VERSION, None, None)
    rows = by_param(rep)
    for p, value in (("gpu.webgl.limits.MAX_TEXTURE_SIZE", 8192), ("gpu.webgl2.available", True),
                     ("audio.sample_rate", 44100), ("audio.max_channel_count", 2),
                     ("fonts.families", ["DejaVu Sans", "DejaVu Sans Mono", "DejaVu Serif"])):
        assert rows[p]["result"] == "MISMATCH" and rows[p]["observed"] == value, rows[p]
    assert set(rows["gpu.webgl.extensions"]["observed"]) > set(rows["gpu.webgl.extensions"]["requested"])
    assert rows["gpu.webgl.extensions"]["result"] == "MISMATCH"
    assert rep["summary"]["MISMATCH"] >= 6 and sum(rep["summary"].values()) == len(rep["rows"])


def row(parameter, requested, plan="APPLY", **kw):
    return ExpectedRow(adapter="browser", parameter=parameter, requested=requested, plan=plan, **kw)


def test_comparisons_are_exact():
    seen = DeviceSnapshotDoc.model_validate(host_doc())
    env = BrowserEnvironmentConfig()
    rows = [
        row("browser.languages", ["en", "en-US"]),  # the order of languages matters
        row("browser.timezone", "Etc/UTC"),  # another zone name is not the same value
        row("display.device_pixel_ratio", 1.0),  # 1 == 1.0
        row("gpu.webgl.limits.MAX_VIEWPORT_DIMS", 8192),  # both contexts, both dimensions
        row("gpu.webgl.limits.MAX_CUBE_MAP_TEXTURE_SIZE", 8192),
        row("gpu.backend", "swiftshader"),
        row("cpu.device_memory_gb", 8.0),
        row("platform.mobile", False),
        row("fonts.missing", ["Arial"], plan="UNSUPPORTED", reason="not installed", alternative="upload it"),
        row("display.avail_width", None, plan="NOT_REQUESTED"),
        row("gpu.webgl2.extensions.missing_on_host", ["EXT_x"], plan="UNSUPPORTED"),
        row("display.screen", {"width": 1, "height": 1}),
    ]
    rep = by_param(build_report(rows, seen, env, VERSION, None, None))
    assert [rep[p]["result"] for p in rep] == ["MISMATCH", "MISMATCH", "APPLIED", "APPLIED", "MISMATCH", "APPLIED",
                                               "MISMATCH", "APPLIED", "UNSUPPORTED", "NOT_REQUESTED", "UNSUPPORTED",
                                               "MISMATCH"]
    assert rep["cpu.device_memory_gb"]["observed"] == 32 and "another value" in rep["cpu.device_memory_gb"]["reason"]
    assert rep["fonts.missing"]["reason"] == "not installed" and rep["fonts.missing"]["alternative"] == "upload it"
    assert rep["display.avail_width"]["observed"] == 1280
    # UNSUPPORTED shows what the host has instead
    assert rep["fonts.missing"]["observed"] == ["DejaVu Sans", "DejaVu Sans Mono", "DejaVu Serif"]
    assert "EXT_color_buffer_float" in rep["gpu.webgl2.extensions.missing_on_host"]["observed"]
    # nothing observed is not "another value"
    blind = copy.deepcopy(host_doc())
    blind["observations"] = [o for o in blind["observations"] if o["category"] != "display"]
    screen = build_report(rows[-1:], DeviceSnapshotDoc.model_validate(blind), env, VERSION, None, None)["rows"][0]
    assert screen["observed"] is None and screen["reason"] == "nothing observed"


def test_collector_1_11_names_compare_the_session_with_the_device():
    """Collector 1.11.0's names are compared rows: an equal value is the engine's own (APPLIED), what changes per run
    or connection is left out (a worker's timing, V8's stack depth, the extension order Chrome permutes and JA4
    sorts, header values), another value is UNSUPPORTED with what is not reproduced. A device or session of an earlier
    collector has none: the row says it was not captured, or not observed."""
    device = DeviceSnapshotDoc.model_validate(upgrade(host_doc()))
    profile = LabProfileCreate(name="p", source_snapshot_id="s1")
    r = resolve(profile, {"s1": device}, patched_host())
    assert r.env is not None
    rows = {x.parameter: x for x in r.rows}
    new = {f"{c}.{n}" for c, n in SAMPLE_1_11}
    assert new <= set(COMPARED)
    for p in new:
        why = TLS_HELLO_SWITCHED if p == "browser.tls_hello" else COMPARED_REASON  # LDS turns its 17th extension off
        assert (rows[p].adapter, rows[p].plan, rows[p].reason) == (COMPARED[p][0], "INFO", why), p
    assert r.env.tls_trust_anchor_ids is False  # s7: this sample's hello has no Trust Anchor IDs: the session neither
    tai = rows[TLS_TAI]
    assert (tai.plan, tai.source, tai.requested, tai.mechanism) == ("APPLY", False, False, "NATIVE")
    assert tai.accuracy == "bit_exact" and "TLSTrustAnchorIDs off" in tai.reason
    assert rows["browser.tls_hello"].source == "t13d1516h2_8daaf6152771_d8a2da3f94cd"
    assert rows["browser.http_headers"].source == {"http_version": "h2", "names": [":method", "user-agent", "origin"]}
    assert all("ms" not in s for s in rows["browser.worker_scopes"].source.values())

    values = copy.deepcopy(SAMPLE_1_11)
    values["browser", "worker_scopes"]["service"]["ms"] = 2210
    values["cpu", "js_engine"]["recursion_depth"] = 20510  # V8's tiers compile the recursion at their own time
    values["browser", "tls_hello"].update(ja3="771,4865-4866-4867,10-0-11-65281-23,29-23-24,0", extensions=[10, 0, 11])
    values["browser", "http_headers"]["headers"][2] = ["origin", "http://127.0.0.1:20417"]
    values["render", "emoji_metrics"]["\U0001f600"]["canvas"][0] = 37.0
    session = DeviceSnapshotDoc.model_validate(upgrade(host_doc(), values=values))
    rep = by_param(build_report(r.rows, session, r.env, VERSION, None, None))
    for p in new - {"render.emoji_metrics"}:
        assert (rep[p]["result"], rep[p]["mechanism"]) == ("APPLIED", OWN), (p, rep[p])
    assert rep["browser.tls_hello"]["reason"] == TLS_HELLO_EQUAL and rep[TLS_TAI]["result"] == "APPLIED"
    values["browser", "tls_hello"]["extensions"].append(0xCA34)  # a session that still sent it
    rep = by_param(build_report(r.rows, DeviceSnapshotDoc.model_validate(upgrade(host_doc(), values=values)), r.env,
                                VERSION, None, None))  # fmt: skip
    assert (rep[TLS_TAI]["observed"], rep[TLS_TAI]["result"]) == (True, "MISMATCH")
    emoji = rep["render.emoji_metrics"]
    assert (emoji["result"], emoji["reason"]) == ("UNSUPPORTED", COMPARED["render.emoji_metrics"][1])
    assert rep["fonts.preferences"]["accuracy"] == "class" and rep["platform.ua_data"]["accuracy"] == "bit_exact"

    older = DeviceSnapshotDoc.model_validate(host_doc())  # a session page of collector 1.9.0: nothing observed
    rep = by_param(build_report(r.rows, older, r.env, VERSION, None, None))
    assert {rep[p]["result"] for p in new} == {"INFO"} and "did not observe" in rep["render.emoji_metrics"]["reason"]
    assert rep[TLS_TAI]["result"] == "INFO" and rep[TLS_TAI]["reason"].endswith(UNOBSERVED_HELLO)  # no echo: unknown
    r = resolve(profile, {"s1": older}, patched_host())  # a device captured by 1.9.0: nothing to compare
    assert r.env is not None
    rep = by_param(build_report(r.rows, session, r.env, VERSION, None, None))
    assert {(rep[p]["result"], rep[p]["reason"]) for p in new} == {("NOT_REQUESTED", NOT_CAPTURED)}


def test_a_fixture_sessions_rows_and_classes_hold_behind_an_exit_that_decides_its_languages():
    """A fixture device's session that shows the device's values has this many rows of each class, and
    the same session behind an exit that decides its languages (follow_exit) has the same: browser.iframe_parity
    compares the iframe's languages with its window's, the session's (a German exit made a Russian Mac's Safari and a
    Pixel's iframe UNSUPPORTED). A row or class that silently drops fails here."""
    from lds.devicelab.sessions import exit_rows
    from tests.unit.test_devicelab_validator import UA

    def doc(languages, ua=UA):
        values = {**SAMPLE_1_11, ("browser", "iframe_parity"): {
            "iframe": {"screen_width": 1920, "user_agent": ua, "languages": languages}, "differs": []}}  # fmt: skip
        # This fixture uses the Linux host UA, while the generic sample records Windows.
        values["platform", "ua_data"] = {**values["platform", "ua_data"], "platform": "Linux"}
        d = upgrade(host_doc(), values=values)
        next(o for o in d["observations"] if o["name"] == "languages")["value"] = languages
        return DeviceSnapshotDoc.model_validate(d)

    device = doc(["en-US", "en"])
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": device}, patched_host())
    assert r.env is not None
    rep = build_report(r.rows, device, r.env, VERSION, None, None)
    # MISMATCH: the host capture as its own session (no control set measured, its WebGL extension lists)
    pinned = {"APPLIED": 78, "INFO": 17, "MISMATCH": 3, "UNSUPPORTED": 60, "NOT_REQUESTED": 10}  # form_controls: 1.18
    assert (len(rep["rows"]), rep["summary"]) == (sum(pinned.values()), pinned), rep["summary"]

    german = ["de-DE", "de", "en-US", "en"]
    rows = exit_rows([x.model_dump(mode="json") for x in r.rows], {"languages": german}, "chromium")
    env = r.env.model_copy(update={"languages": german})
    exit_rep = build_report([ExpectedRow.model_validate(x) for x in rows], doc(german), env, VERSION, None, None)
    assert exit_rep["summary"] == pinned, exit_rep["summary"]
    iframe = by_param(exit_rep)["browser.iframe_parity"]
    assert (iframe["result"], iframe["mechanism"]) == ("APPLIED", OWN) and "exit decides" in iframe["reason"]
    off = build_report([ExpectedRow.model_validate(x) for x in rows], doc(german), env.model_copy(update={
        "follow_exit": False}), VERSION, None, None)  # fmt: skip
    assert "the profile decides" in by_param(off)["browser.iframe_parity"]["reason"]
    older = doc(german, UA.replace("Chrome/158", "Chrome/157"))  # the session's build is another major: its own UA
    rep = by_param(build_report([ExpectedRow.model_validate(x) for x in rows], older, env, VERSION, None, None))
    assert rep["browser.iframe_parity"]["result"] == "APPLIED"

    unlike = doc(german)  # an iframe that answers other languages than its window: what the row is for
    o = next(o for o in unlike.observations if o.name == "iframe_parity")
    o.value = {"iframe": {**o.value["iframe"], "languages": ["en-US", "en"]}, "differs": ["languages"]}
    rep = by_param(build_report([ExpectedRow.model_validate(x) for x in rows], unlike, env, VERSION, None, None))
    assert rep["browser.iframe_parity"]["result"] == "UNSUPPORTED"


def test_a_webkit_iframe_shows_the_sessions_primary_language():
    """WebKit (as Safari) lists the primary language only: a Russian Mac's Safari identity behind a German exit shows
    ["de-DE"] in its window and iframe, which is the session's, not the capture's ["ru"]."""
    from lds.devicelab.report import compared_row

    frame = {"screen_width": 0, "device_pixel_ratio": 2, "languages": ["ru"]}
    row = ExpectedRow(adapter="browser", parameter="browser.iframe_parity", plan="INFO", reason=COMPARED_REASON,
                      source={"iframe": frame, "differs": ["screen_width"]})  # fmt: skip
    seen = {"iframe": {**frame, "languages": ["de-DE"]}, "differs": ["screen_width"]}
    assert compared_row(row, seen).result == "UNSUPPORTED"  # no session languages given: the capture's
    assert compared_row(row, seen, languages=["de-DE", "de"]).result == "APPLIED"
    assert compared_row(row, {**seen, "differs": []}, languages=["de-DE"]).result == "UNSUPPORTED"
    assert compared_row(row, {**seen, "iframe": {**frame, "languages": ["fr"]}}, languages=["de-DE"]).result == (
        "UNSUPPORTED"
    )
    assert compared_row(row, {**seen, "iframe": frame}, languages=["ru"]).result == "APPLIED"


def test_a_chromium_sessions_ice_is_checked_against_the_devices_one_mdns_host():
    """Chrome gives a page one mDNS host candidate (no STUN server); a Chromium session's capture page
    records its own ICE shape, compared with the device's (patch 0003's placeholder network under Chrome's policy)."""
    from lds.devicelab.resolve import WEBRTC_ICE

    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab" / "windows_chrome_nvidia.json"
    device = DeviceSnapshotDoc.model_validate(json.loads(fixture.read_text()))

    def plan(*features):
        host = patched_host()
        host = HostInfo("linux", {**host.build, "features": [*host.build["features"], *features]}, True, host.font_families)
        r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": device}, host)
        return r, next(x for x in r.rows if x.parameter == WEBRTC_ICE)

    _r, older = plan()  # no 0003 network: no host candidate, said so instead of a red row without a mechanism
    assert older.plan == "UNSUPPORTED" and older.mechanism == "UNSUPPORTED" and "webrtc_mdns_host" in older.reason
    _r, relay_only = plan("webrtc_mdns_host")  # 0003 without 0092: only through the proxy's UDP relay
    assert relay_only.accuracy == "class" and "lacks 0092" in relay_only.reason and "relay" in relay_only.mechanism
    r, planned = plan("webrtc_mdns_host", "webrtc_mdns_direct")
    chrome = {"types": ["host"], "protocols": ["udp"], "host": ["mdns"], "raddr_hidden": True}
    assert planned.plan == "APPLY" and planned.requested == chrome and "placeholder network" in planned.reason
    assert planned.mechanism.startswith("NATIVE (LDS patches 0003 and 0092") and planned.accuracy == "class"
    rep = by_param(build_report([planned], device, r.env, VERSION, None, None))
    assert rep[WEBRTC_ICE]["result"] == "APPLIED"  # the session saw what the device saw
    old = copy.deepcopy(json.loads(fixture.read_text()))  # a build without 0003's network: no host candidate
    ice = next(o for o in old["observations"] if o["name"] == "webrtc_ice")
    ice["value"] = {"types": [], "protocols": [], "host": [], "raddr_hidden": True}
    rep = by_param(build_report([planned], DeviceSnapshotDoc.model_validate(old), r.env, VERSION, None, None))
    assert rep[WEBRTC_ICE]["result"] == "MISMATCH"
    # a session whose network gives WebRTC no placeholder network asks for no candidate, and sees none
    from lds.devicelab.resolve import NO_ICE, direct_ice

    direct = direct_ice(planned)
    assert direct.requested == NO_ICE and "no placeholder network" in direct.reason
    assert direct.mechanism.startswith("NATIVE (Chrome's own policy") and planned.mechanism.startswith("NATIVE (LDS")
    rep = by_param(build_report([direct], DeviceSnapshotDoc.model_validate(old), r.env, VERSION, None, None))
    assert rep[WEBRTC_ICE]["result"] == "APPLIED"
    # the device's own addresses (a capture with the camera permission) are never what LDS gives a page
    raw = copy.deepcopy(json.loads(fixture.read_text()))
    ice = next(o for o in raw["observations"] if o["name"] == "webrtc_ice")
    ice["value"] = {"types": ["host"], "protocols": ["tcp", "udp"], "host": ["ipv4", "ipv6"], "raddr_hidden": True}
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": DeviceSnapshotDoc.model_validate(raw)},
                patched_host())  # fmt: skip
    planned = next(x for x in r.rows if x.parameter == WEBRTC_ICE)
    assert planned.requested == chrome and "the device's page saw" in planned.reason


def test_a_phones_page_is_told_its_lan_address():
    """Chrome on Android has no mDNS responder, so the one host candidate names the phone's address (patch 0176)."""
    from lds.devicelab.resolve import ANDROID_ICE, MDNS_ICE, WEBRTC_ICE

    folder = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"
    network = ("webrtc_mdns_host", "webrtc_mdns_direct", "api_platform")

    def plan(name, device, *features):
        raw = json.loads((folder / name).read_text())
        ice = [o for o in raw["observations"] if o["name"] == "webrtc_ice"]
        raw["observations"] = [o for o in raw["observations"] if o["name"] != "webrtc_ice"]
        entry = {**(ice[0] if ice else raw["observations"][0]), "category": "capabilities", "name": "webrtc_ice"}
        raw["observations"].append({**entry, "status": "available", "value": device})
        doc, host = DeviceSnapshotDoc.model_validate(raw), patched_host()
        build = {**host.build, "features": [*host.build["features"], *network, *features]}
        host = HostInfo("linux", build, True, host.font_families)
        rows = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": doc}, host).rows
        return next(x for x in rows if x.parameter == WEBRTC_ICE)

    phone = plan("android_chrome.json", ANDROID_ICE, "android_ice")
    assert phone.requested == ANDROID_ICE and "no mDNS" in phone.reason and "page saw" not in phone.reason
    older = plan("android_chrome.json", ANDROID_ICE)  # a build without 0176 gives a phone's page the name too
    assert older.requested == MDNS_ICE and "page saw" in older.reason
    desktop = plan("windows_chrome_nvidia.json", MDNS_ICE, "android_ice")
    assert desktop.requested == MDNS_ICE and "Android" not in desktop.reason and "192.0.2.1" in desktop.reason
    home = plan("windows_chrome_nvidia.json", MDNS_ICE, "android_ice", "lan_ice")
    assert "a home address made for the profile" in home.reason and "192.0.2.1" not in home.reason


def test_fonts_follow_fontconfig_names():
    env = BrowserEnvironmentConfig(fonts={"families": ["DejaVu Sans"]})
    fc = [["DejaVu Sans"], ["DejaVu Sans", "DejaVu Sans Condensed"]]
    rows = [row("fonts.families", ["DejaVu Sans"])]
    ok = build_report(rows, lfa(host_doc(), ["DejaVu Sans"]), env, VERSION, fc, None)["rows"][0]
    leak = build_report(rows, lfa(host_doc(), ["DejaVu Sans", "DejaVu Serif"]), env, VERSION, fc, None)["rows"][0]
    probe = build_report(rows, DeviceSnapshotDoc.model_validate(host_doc()), env, VERSION, fc, None)["rows"][0]
    assert ok["result"] == "APPLIED" and leak["result"] == "MISMATCH" and probe["result"] == "MISMATCH"
    # a family the device has itself, left out of the set, that the host draws anyway: the device's, no mismatch (a
    # Windows host's Arial Narrow); one the device does not have stays a leak
    own = [row("fonts.families", ["DejaVu Sans"], source=["DejaVu Sans", "DejaVu Serif"])]
    assert build_report(own, lfa(host_doc(), ["DejaVu Sans", "DejaVu Serif"]), env, VERSION, fc, None)["rows"][0][
        "result"] == "APPLIED"  # fmt: skip
    # a Windows set's families' other file names, which the launch accepts with them (Yu Gothic's "Yu Gothic UI")
    win = BrowserEnvironmentConfig(client_hints={"platform": "Windows", "platform_version": "15.0.0"},
                                   fonts={"families": ["Yu Gothic"]})  # fmt: skip
    wfc = [["Yu Gothic"], ["Yu Gothic UI", "Yu Gothic UI Light"]]
    seen = lfa(host_doc(), ["Yu Gothic", "Yu Gothic UI"])
    assert build_report([row("fonts.families", ["Yu Gothic"])], seen, win, VERSION, wfc, None)["rows"][0]["result"] == "APPLIED"


THROTTLE = ExpectedRow(adapter="performance", parameter="cpu_throttling_rate", requested=1.0, plan="APPLY")
MANUAL = THROTTLE.model_copy(update={"requested": 3.0})


def test_manual_throttling_is_judged_by_the_measured_slowdown():
    perf = {"mode": "manual", "rate": 3.0, "tolerance": 0.25, "base": {"a": 10.0, "b": 20.0, "c": 5.0},
            "measured": {"a": 29.0, "b": 61.0, "c": 30.0}, "target": {}, "calibration": None}
    r = throttle_row(MANUAL, perf)
    assert r.result == "WITHIN_TOLERANCE" and r.requested == 3.0 and r.observed["slowdown"] == 3.05
    assert r.observed["error"] < 0.02 and "3.05x" in r.reason
    weak = throttle_row(MANUAL, {**perf, "measured": {"a": 15.0, "b": 30.0, "c": 7.5}})
    assert weak.result == "OUT_OF_TOLERANCE" and weak.observed["slowdown"] == 1.5 and weak.observed["error"] == 0.5
    # the profile's rate stays the request: a session running at another live rate is not "as requested"
    other = throttle_row(MANUAL, {**perf, "rate": 1.0, "measured": perf["base"]})
    assert other.requested == 3.0 and other.observed["rate"] == 1.0 and other.result == "OUT_OF_TOLERANCE"
    # no benchmark ran at both rates: not measured, never a made-up slowdown
    none = throttle_row(MANUAL, {**perf, "measured": {"x": 1.0}})
    assert none.result == "MISMATCH" and none.observed is None and "not measured" in none.reason


def test_relative_throttling_is_judged_against_the_target():
    perf = {"mode": "relative", "rate": 2.5, "tolerance": 0.25, "base": {"a": 10.0, "b": 20.0},
            "measured": {"a": 28.0, "b": 66.0, "x": 1.0}, "target": {"a": 30.0, "b": 60.0}, "calibration": None}
    r = throttle_row(THROTTLE, perf)
    assert r.result == "WITHIN_TOLERANCE" and abs(r.observed["error"] - (2 / 30 + 0.1) / 2) < 1e-9
    assert set(r.observed["benchmarks"]) == {"a", "b"}
    assert r.requested == 1.0 and r.observed["rate"] == 2.5 and "live rate 2.5" in r.reason  # the resolver's request
    far = throttle_row(THROTTLE, {**perf, "measured": {"a": 10.0, "b": 20.0}})
    assert far.result == "OUT_OF_TOLERANCE" and abs(far.observed["error"] - 2 / 3) < 1e-9 and "67%" in far.reason
    cal = {"status": "unsupported", "error": 0.6}
    assert throttle_row(THROTTLE, {**perf, "calibration": cal}).result == "UNSUPPORTED"
    assert throttle_row(THROTTLE, None).result == "MISMATCH"
    off = THROTTLE.model_copy(update={"plan": "NOT_REQUESTED", "requested": None})
    assert throttle_row(off, perf).result == "NOT_REQUESTED"


def test_host_gpu_on_a_software_renderer_is_not_claimed():
    env = BrowserEnvironmentConfig()
    rows = [row("gpu.backend", "gpu")]
    soft = build_report(rows, DeviceSnapshotDoc.model_validate(host_doc()), env, VERSION, None, None)["rows"][0]
    assert soft["observed"] == "SwiftShader" and soft["result"] == "MISMATCH", soft
    assert soft["reason"] == "no hardware GPU on this host: Chromium fell back to SwiftShader"
    hw = json.loads((FIXTURES / "windows_chrome_nvidia.json").read_text())
    real = build_report(rows, DeviceSnapshotDoc.model_validate(hw), env, VERSION, None, None)["rows"][0]
    assert real["observed"] == "ANGLE Direct3D11" and real["result"] == "APPLIED"


def test_a_masked_mac_on_swiftshader_reports_the_apple_bucket_and_the_backend_it_asked_for():
    """GPU identity masked (a Mac profile on a Mac) on SwiftShader, chosen (two modes: auto is the Mac's GPU): the rows ask
    for the Apple bucket's strings, never Intel Mesa's, and the capture page, which derives gpu.backend from the
    renderer it reads (ANGLE Metal), does not turn SwiftShader's row into a MISMATCH."""
    from lds.runtime.browser import gpu
    from tests.unit.test_swiftshader_class import with_obs
    from tests.unit.test_webgl_device_caps import ANGLE, host, pixel, plan

    vendor, renderer = gpu.table()["apple"]["strings"]
    mac = with_obs(pixel(), **{"platform:os_family": "macos"})
    h = host({"gpu.hardware": True, "gpu.unmasked_renderer": renderer.replace("M4", "M5 Pro")}, [*ANGLE, "webgl_identity"])
    h.host_os = "macos"
    r, rows = plan(mac, h, configuration_settings={"webgl": {"identity": "masked", "backend": "swiftshader"}})
    assert rows["gpu.backend"].requested == "swiftshader" and r.env.webgl_identity.mode == "masked"
    assert (rows["gpu.webgl.unmasked_vendor"].requested, rows["gpu.webgl.unmasked_renderer"].requested) == (
        vendor, renderer)  # fmt: skip
    seen = with_obs(mac, **{"gpu:webgl.available": True, "gpu:webgl.unmasked_vendor": vendor,
                            "gpu:webgl.unmasked_renderer": renderer, "gpu:backend": "ANGLE Metal"})  # fmt: skip
    out = by_param(build_report(r.rows, seen, r.env, VERSION, None, None))
    assert [out[p]["result"] for p in ("gpu.backend", "gpu.webgl.unmasked_renderer")] == ["APPLIED", "APPLIED"]
    unmasked = r.env.model_copy(update={"webgl_identity": None})  # what the page reads is what draws: compared
    assert by_param(build_report(r.rows, seen, unmasked, VERSION, None, None))["gpu.backend"]["result"] == "MISMATCH"


# What sessions.WEBGL_PROBE returns in a session of the weaker device (MAX_TEXTURE_SIZE 4096, WebGL2 off).
ENFORCED = {"webgl2": {"canvas": False, "offscreen": False, "worker": False},
            "texture": {"canvas": {"max": 4096, "at": 0, "above": 0x0501},
                        "worker": {"max": 4096, "at": 0, "above": 0x0501}},
            "render": {"pixel": [255, 128, 64, 255], "gl_error": 0}}


def test_the_webgl_probe_holds_restrictions_to_what_pages_can_do():
    r = resolved_weaker()
    seen = lfa(weaker_device(), FONTS)
    fc = [["DejaVu Sans"], ["DejaVu Serif"]]
    keys = ("gpu.webgl2.available", "gpu.webgl.limits.MAX_TEXTURE_SIZE", "gpu.webgl.render_check")

    def report(probe):
        rep = by_param(build_report(r.rows, seen, r.env, VERSION, fc, None, probe))
        return [rep[k] for k in keys]

    webgl2, tex, render = report(ENFORCED)
    assert [x["result"] for x in (webgl2, tex, render)] == ["APPLIED"] * 3
    assert webgl2["reason"].startswith("in-page: no WebGL2 context in a canvas, an OffscreenCanvas or a worker")
    assert "texImage2D 4096 wide succeeds and 4097 fails with INVALID_VALUE" in tex["reason"]
    assert render["observed"] == [255, 128, 64, 255] and "verification render" in render["reason"]
    assert "gpu.webgl.render_check" not in by_param(build_report(r.rows, seen, r.env, VERSION, fc, None))  # WebGL off

    leaky = copy.deepcopy(ENFORCED)  # getParameter says 4096 and no WebGL2, but pages get around it
    leaky["webgl2"]["worker"] = True
    leaky["texture"]["worker"]["above"] = 0
    leaky["render"] = {"pixel": [0, 0, 0, 0], "gl_error": 0}
    webgl2, tex, render = report(leaky)
    assert [x["result"] for x in (webgl2, tex, render)] == ["MISMATCH"] * 3
    assert "WebGL2 is available in: worker" in webgl2["reason"] and "texImage2D" in tex["reason"]
    assert render["observed"] == [0, 0, 0, 0]

    no_worker = {**copy.deepcopy(ENFORCED), "worker_error": "worker timeout"}
    del no_worker["webgl2"]["worker"], no_worker["texture"]["worker"]
    webgl2, tex, render = report(no_worker)  # not shown is not enforced
    assert webgl2["result"] == tex["result"] == "MISMATCH" and "worker timeout" in tex["reason"]
    assert render["result"] == "APPLIED"

    webgl2, tex, render = report({"error": "js_exception: boom"})
    assert [x["result"] for x in (webgl2, tex, render)] == ["MISMATCH"] * 3
    assert all("boom" in x["reason"] for x in (webgl2, tex, render))


def test_the_timezone_engine_row_compares_the_exits_zone_by_its_offsets():
    """Section 7 «Часовой пояс»: with follow_exit the session's zone and locale are the exit's, so the row compares
    that zone's offsets with tzdata's (an engine with older zone rules differs) and says the place is the exit's; the
    capture's own zone and locale are still compared whole, and the locale-bound fields where only the zone moved."""
    from lds.devicelab.report import compared_row, tzdata_offsets

    device = {"offset_jan": 0, "offset_jul": -60, "zone_jan": "Greenwich Mean Time", "zone_jul": "British Summer Time",
              "offset_1113": 1.25, "calendar": "gregory", "numbering_system": "latn", "time_zone": "Europe/London",
              "locale": "en-GB", "hour_cycle": "h23"}  # fmt: skip
    row = ExpectedRow(adapter="browser", parameter="browser.timezone_engine", source=device, plan="INFO",
                      reason=COMPARED_REASON)  # fmt: skip
    assert compared_row(row, device).result == "APPLIED"
    assert tzdata_offsets("America/Asuncion", 2026) == {"offset_jan": 180, "offset_jul": 180}  # tz 2024c: -03 all year
    exit_ = {**device, "time_zone": "America/Asuncion", "locale": "es-419", "offset_jan": 180, "offset_jul": 180,
             "zone_jan": "hora de Paraguay", "zone_jul": "hora de Paraguay", "offset_1113": 230.6667}  # fmt: skip
    got = compared_row(row, exit_)
    assert (got.result, got.mechanism) == ("APPLIED", OWN) and "exit decides" in got.reason and "tzdata" in got.reason
    old_rules = {**exit_, "offset_jul": 240}  # WebKit's Apple ICU with tz 2024b: DST in July
    got = compared_row(row, old_rules)
    assert got.result == "UNSUPPORTED" and "'offset_jul': 240" in got.reason and "'offset_jul': 180" in got.reason
    moved = {**device, "time_zone": "Europe/Dublin", "offset_jul": -60, "zone_jan": "x", "offset_1113": 25.35}
    assert compared_row(row, moved).result == "APPLIED"  # the locale's fields equal; names and LMT are the zone's
    assert compared_row(row, {**moved, "hour_cycle": "h12"}).result == "UNSUPPORTED"
    # Chromium's ICU names the exit's Asia/Kolkata by its old canonical Asia/Calcutta, a link tzdata without
    # tzdata-legacy lacks: the offsets are the zone the session started with's
    india = {**device, "time_zone": "Asia/Calcutta", "locale": "en-IN", "offset_jan": -330, "offset_jul": -330}
    got = compared_row(row, india, "Asia/Kolkata")
    assert got.result == "APPLIED" and "tzdata's for Asia/Kolkata" in got.reason and "exit decides" in got.reason
    got = compared_row(row, {**india, "offset_jul": -300}, "Asia/Kolkata")
    assert got.result == "UNSUPPORTED" and "'offset_jul': -330" in got.reason
    assert compared_row(row, exit_, "No/Such_Zone").result == "APPLIED"  # else the engine's name
    assert "tzdata's for Asia/Kolkata" in compared_row(row, india).reason  # ICU's legacy name as tzdata's
    got = compared_row(row, india, "Asia/Kolkata", follow_exit=False)  # the profile's own zone
    assert got.result == "APPLIED" and "follow_exit off" in got.reason and "exit decides" not in got.reason


def verdict(parameter, requested, **values):
    data = host_doc()
    for key, value in values.items():
        cat, name = key.split(".", 1)
        data["observations"] = [o for o in data["observations"] if (o["category"], o["name"]) != (cat, name)]
        data["observations"].append(dict(category=cat, name=name, value=value,
                                         status="available" if value is not None else "unavailable"))
    session = DeviceSnapshotDoc.model_validate(data)
    return build_report([row(parameter, requested)], session, BrowserEnvironmentConfig(), VERSION, None, None)["rows"][0]


def test_inclusive_tolerances_for_touch_and_battery():
    battery = dict(level=0.5, charging=False, charging_time=False, discharging_time=False)
    for delta, expected in ((0.01, "APPLIED"), (0.02, "MISMATCH")):
        assert verdict("browser.tap", {"pressure": 0.5}, **{"browser.tap": {"pressure": 0.5 + delta}})["result"] == expected
        seen = dict(level=0.51 + delta, charging=False)
        assert verdict("capabilities.battery", battery, **{"capabilities.battery": seen})["result"] == expected


def test_missing_or_malformed_evidence_cannot_confirm_a_setting():
    assert verdict("browser.do_not_track", False, **{"browser.navigator_extras": {"vendor": ""}})["result"] == "MISMATCH"
    assert verdict("browser.do_not_track", False, **{"browser.navigator_extras": {"do_not_track": None}})["result"] == "APPLIED"
    assert verdict("display.device_pixel_ratio", 1, **{"display.device_pixel_ratio": True})["result"] == "MISMATCH"
    assert verdict("gpu.webgl.limits.MAX_TEXTURE_SIZE", 8192,
                   **{"gpu.webgl.limits": {"MAX_TEXTURE_SIZE": {}}})["result"] == "MISMATCH"


def test_disabled_webgl_has_no_renderer():
    readings = {"gpu.backend": None, "gpu.webgl.available": False, "gpu.webgl2.available": False}
    assert verdict("gpu.backend", "disabled", **readings)["result"] == "APPLIED"
    readings["gpu.webgl2.available"] = True
    assert verdict("gpu.backend", "disabled", **readings)["result"] == "MISMATCH"


def test_client_hints_require_the_raw_platform_and_brand_list_when_recorded():
    brands = [{"brand": "Browser", "version": "157"}]
    request = dict(platform="Linux", platform_version="", architecture="x86", bitness="64", model="", mobile=False,
                   brands=brands, wow64=False)
    raw = dict(platform="Linux", mobile=False, brands=brands, high_entropy={"wow64": False})
    values = {"platform.os_family": "linux", "platform.os_version": None, "platform.mobile": False,
              "platform.architecture": "x86", "platform.bitness": "64", "platform.model": ""}
    for data in (raw, None, dict(raw, platform="Windows"), dict(raw, brands=[]), dict(raw, high_entropy={"wow64": True})):
        values["platform.ua_data"] = data
        result = verdict("client_hints", request, **values)
        assert result["result"] == ("APPLIED" if data == raw else "MISMATCH")


def test_a_failed_draw_cannot_confirm_webgl_even_with_the_right_pixel():
    from lds.devicelab.report import render_row

    render = {"pixel": [255, 128, 64, 255], "gl_error": 0}
    assert render_row({"render": render, "error": "lost context"}).result == "MISMATCH"
    assert render_row({"render": dict(render, error="draw failed")}).result == "MISMATCH"


def test_relative_performance_requires_successful_common_measurements():
    spec = LabProfileCreate(name="target", source_snapshot_id="s", enabled_adapters={"performance": True},
                            performance_settings={"mode": "relative"})
    doc = DeviceSnapshotDoc.model_validate(host_doc())
    for benchmark in doc.benchmarks:
        benchmark.error = "failed after timing"
    plan = resolve(spec, {"s": doc}, patched_host())
    assert next(r for r in plan.rows if r.parameter == "cpu_throttling_rate").plan == "UNSUPPORTED"
    perf = dict(mode="relative", rate=2, tolerance=0.1, base={}, measured={"a": 2}, target={"b": 2})
    assert throttle_row(THROTTLE, perf).result == "MISMATCH"

def test_out_of_range_condition_does_not_override_battery_defaults():
    from lds.devicelab.resolve import battery_view

    assert battery_view({"level": 2, "charging": True}) is None
    assert battery_view({"level": True, "charging": False}) is None


def test_subgroup_bounds_keep_their_order():
    adapter = {"subgroup_min_size": 32, "subgroup_max_size": 128}
    for pair, result in (([32, 128], "APPLIED"), ([128, 32], "MISMATCH")):
        assert verdict("gpu.webgpu.subgroup_sizes", pair, **{"gpu.webgpu.adapter": adapter})["result"] == result


def test_desktop_font_report_keeps_spacing_for_unrequested_device_families():
    # A Windows device capture has "Yu Gothic" missing from the profile's requested set; a session
    # leaking the Mac spelling "YuGothic" must not be filtered out as that missing device family.
    env = BrowserEnvironmentConfig(platform="Win32", fonts={"families": ["Arial"]})
    r = row("fonts.families", ["Arial"], source=["Arial", "Yu Gothic"])
    d = copy.deepcopy(host_doc())
    for o in d["observations"]:
        if o["category"] == "fonts" and o["name"] == "method":
            o["value"] = "probe"
        if o["category"] == "fonts" and o["name"] == "families":
            o["value"] = ["Arial", "YuGothic"]
    seen = DeviceSnapshotDoc.model_validate(d)
    rep = build_report([r], seen, env, VERSION, [["Arial"]], None)
    assert rep["rows"][0]["result"] == "MISMATCH"
    for o in d["observations"]:
        if o["category"] == "fonts" and o["name"] == "families":
            o["value"] = ["Arial", "Yu Gothic"]
    same_spelling = DeviceSnapshotDoc.model_validate(d)
    assert build_report([r], same_spelling, env, VERSION, [["Arial"]], None)["rows"][0]["result"] == "APPLIED"


def form_doc(controls, major=157):
    doc = upgrade(host_doc(), "1.18.0", {("render", "form_controls"): controls})
    next(o for o in doc["observations"] if o["name"] == "user_agent")["value"] = f"Android Chrome/{major}.0.0.0"
    return DeviceSnapshotDoc.model_validate(doc)


def test_form_control_styles_and_fixed_boxes_are_checked_even_without_the_system_font(monkeypatch):
    from lds.devicelab import engines
    from lds.runtime import webkit

    monkeypatch.setattr(webkit, "MAC", False)
    source = {"text": {"width": "83px"}, "month": {"line-height": "14px"}, "button": {"color": "purple"}}
    planned = row("render.form_controls", None, "INFO", source=source, reason=COMPARED_REASON)

    def compare(seen, family="Fallback"):
        env = {"platform": "MacIntel", "fonts": {"families": [family]}}
        return engines._engine_output(planned, form_doc(seen), env=env)

    assert compare(source).result == "APPLIED"
    sizes = {**source, "text": {"width": "92px"}, "month": {"line-height": "15px"}}
    missing = compare(sizes)
    assert missing.result == "UNSUPPORTED" and all(k in missing.reason for k in ("font", "text", "month"))
    assert compare(sizes, "System Font").result == "MISMATCH"
    wrong = compare({**sizes, "button": {"color": "orange"}})
    assert wrong.result == "MISMATCH" and all(k in wrong.reason for k in ("button", "color", "purple", "orange"))
    for control in ("radio", "range", "progress", "checkbox", "meter", "color"):
        planned.source = {control: {"box": [9, 8]}}
        wrong = compare({control: {"box": [7, 6]}})
        assert wrong.result == "MISMATCH" and all(k in wrong.reason for k in (control, "box", "[9, 8]", "[7, 6]"))


def test_form_controls_compare_chromium_majors_only_on_a_difference():
    source = {"radio": {"width": "7px"}}
    changed = {"radio": {"width": "8px"}}

    def compare(major, observed):
        prof = LabProfileCreate(name="p", source_snapshot_id="s1")
        plan = resolve(prof, {"s1": form_doc(source, major)}, patched_host())
        report = build_report(plan.rows, form_doc(observed), plan.env, VERSION, None, None)
        return by_param(report)["render.form_controls"]

    assert compare(157, changed)["result"] == "MISMATCH"
    assert compare(148, source)["result"] == "APPLIED"
    old = compare(148, changed)
    assert old["result"] == "UNSUPPORTED" and all(v in old["reason"] for v in ("148", "157"))


def test_chromium_control_uses_the_sessions_real_font_families():
    source = {"search": {"height": "12px", "font-family": "Arial"}}
    seen = form_doc({"search": {"height": "13px", "font-family": "Arial"}})
    planned = row("render.form_controls", None, "INFO", source=source, reason=COMPARED_REASON)
    env = BrowserEnvironmentConfig(platform="Win32")
    for available, result in ((["Arimo"], "UNSUPPORTED"), (["Arial"], "MISMATCH")):
        report = build_report([planned], seen, env, VERSION, [available], None)
        assert report["rows"][0]["result"] == result
