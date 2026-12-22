import copy
import json
from pathlib import Path

import pytest

from lds.devicelab.validator import validate_snapshot

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def obs(doc, category, name):
    return next(o for o in doc["observations"] if o["category"] == category and o["name"] == name)


def codes(report, severity=None):
    return {i.code for i in report.issues if severity is None or i.severity == severity}


def test_fixtures_valid_and_partially_valid():
    assert validate_snapshot(load("windows_chrome_nvidia")).status == "VALID"
    mac = validate_snapshot(load("macos_safari_m1"))
    assert mac.status == "PARTIALLY_VALID" and codes(mac) == {"value_unavailable"}
    assert any(i.parameter == "cpu.device_memory_gb" for i in mac.issues)
    assert not any(i.parameter == "cpu.model" for i in mac.issues)  # never readable: expected, not a warning
    android = validate_snapshot(load("android_chrome"))
    assert android.status == "PARTIALLY_VALID" and android.summary["error"] == 0


@pytest.mark.parametrize("field", ["median", "p95", "variance"])
def test_tampered_stats_are_invalid(field):
    doc = load("windows_chrome_nvidia")
    doc["benchmarks"][0]["stats"][field] *= 1.01
    r = validate_snapshot(doc)
    assert r.status == "INVALID" and "stats_mismatch" in codes(r, "error")


def test_tampered_samples_and_outliers_are_invalid():
    doc = load("windows_chrome_nvidia")
    doc["benchmarks"][1]["samples"][0] *= 0.5
    assert "stats_mismatch" in codes(validate_snapshot(doc), "error")
    doc = load("windows_chrome_nvidia")
    doc["benchmarks"][2]["outliers"] = [99]
    assert "outlier_index" in codes(validate_snapshot(doc), "error")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: obs(d, "platform", "os_family").update(value="macos"),
        lambda d: d["device"].update(platform="android"),
        lambda d: obs(d, "platform", "navigator_platform").update(value="iPhone"),
    ],
)
def test_os_contradiction_is_an_error(mutate):
    doc = load("windows_chrome_nvidia")
    mutate(doc)
    r = validate_snapshot(doc)
    assert r.status == "INVALID" and "os_contradiction" in codes(r, "error")
    assert "re-capture" in next(i.hint for i in r.issues if i.code == "os_contradiction")


def test_ipad_desktop_mode_is_not_a_contradiction():
    doc = load("macos_safari_m1")
    doc["device"]["platform"] = "ipados"  # iPadOS Safari sends a Mac User-Agent and MacIntel
    assert "os_contradiction" not in codes(validate_snapshot(doc))


def test_logic_errors():
    doc = load("windows_chrome_nvidia")
    obs(doc, "display", "avail_width")["value"] = 2000
    assert "avail_exceeds_screen" in codes(validate_snapshot(doc), "error")

    doc = load("windows_chrome_nvidia")
    obs(doc, "gpu", "webgl2.limits")["value"]["MAX_TEXTURE_SIZE"] = 1024  # ES 3.0 requires 2048
    obs(doc, "gpu", "webgl.limits")["value"]["MAX_VERTEX_ATTRIBS"] = 4  # ES 2.0 requires 8
    r = validate_snapshot(doc)
    below = [i for i in r.issues if i.code == "limit_below_minimum"]
    assert {i.parameter for i in below} == {"gpu.webgl2.limits.MAX_TEXTURE_SIZE", "gpu.webgl.limits.MAX_VERTEX_ATTRIBS"}
    assert "OpenGL ES 3.0" in below[0].message or "OpenGL ES 3.0" in below[1].message

    doc = load("windows_chrome_nvidia")
    obs(doc, "cpu", "model").update(value="Intel Core i7-12700", status="available")
    assert "cpu_model_available" in codes(validate_snapshot(doc), "error")

    doc = load("macos_safari_m1")
    obs(doc, "browser", "engine")["value"] = "blink"
    assert "engine_mismatch" in codes(validate_snapshot(doc), "error")

    doc = load("macos_safari_m1")
    obs(doc, "gpu", "webgl.unmasked_renderer")["value"] = "ANGLE (NVIDIA, GeForce Direct3D11 vs_5_0 ps_5_0, D3D11)"
    assert "renderer_os_mismatch" in codes(validate_snapshot(doc), "error")

    doc = load("android_chrome")
    obs(doc, "fonts", "complete")["value"] = True  # a probe never knows it found every font
    assert "fonts_complete" in codes(validate_snapshot(doc), "error")

    doc = load("windows_chrome_nvidia")
    obs(doc, "gpu", "webgl.extensions")["value"].append("EXT_bad name;")
    assert "extension_name" in codes(validate_snapshot(doc), "error")


def test_user_declared_is_info_and_unconfirmed():
    doc = load("windows_chrome_nvidia")
    obs(doc, "cpu", "model").update(value="AMD Ryzen 7 5800X", status="user_declared", method="user")
    r = validate_snapshot(doc)
    assert r.status == "VALID" and "user_declared" in codes(r, "info")


def test_headless_and_automated_captures_are_reported_not_rewritten():
    host = load("capture-host")  # a real capture by headless LDS Chromium; navigator.webdriver was not captured
    r = validate_snapshot(host)
    assert "headless_browser" in codes(r, "info") and "automation_controlled" not in codes(r)
    assert "HeadlessChrome/157" in obs(host, "platform", "user_agent")["value"]  # the fact stays in the snapshot
    assert not any(o["name"] == "webdriver" for o in host["observations"])
    doc = load("windows_chrome_nvidia")
    obs(doc, "browser", "webdriver")["value"] = True
    r = validate_snapshot(doc)
    assert "automation_controlled" in codes(r, "info") and "headless_browser" not in codes(r)
    assert r.status == "VALID"  # information, not a defect of the capture


def test_warnings_for_conditions_and_software_renderer():
    doc = load("windows_chrome_nvidia")
    doc["conditions"].update(visibility="hidden", battery={"level": 0.4, "charging": False})
    obs(doc, "gpu", "webgl.unmasked_renderer")["value"] = "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device), SwiftShader)"
    r = validate_snapshot(doc)
    assert r.status == "PARTIALLY_VALID"
    assert {"page_hidden", "on_battery", "software_renderer"} <= codes(r, "warning")


def test_structure_errors_become_issues():
    doc = load("windows_chrome_nvidia")
    del doc["captured_at"]
    doc["schema_version"] = 2
    r = validate_snapshot(doc)
    assert r.status == "INVALID" and {i.parameter for i in r.issues} >= {"captured_at", "schema_version"}
    doc = load("windows_chrome_nvidia")
    obs(doc, "display", "color_depth")["value"] = "24"
    obs(doc, "display", "device_pixel_ratio")["value"] = 9
    assert {"type", "range"} <= codes(validate_snapshot(doc), "error")
    big = copy.deepcopy(load("android_chrome"))
    big["errors"] = [{"collector": "x", "message": "y" * 1000}] * 200
    big["observations"].append({"category": "browser", "name": "padding", "value": "z" * (4 << 20), "status": "available"})
    assert codes(validate_snapshot(big)) == {"too_large"}


def test_missing_and_failed_benchmarks():
    doc = load("android_chrome")
    doc["benchmarks"] = [b for b in doc["benchmarks"] if b["name"] != "gpu.webgl_fill"]
    doc["benchmarks"][0].update(correct=False, stability="failed", check={"expected": 1, "actual": 2})
    r = validate_snapshot(doc)
    assert {"benchmarks_missing", "benchmark_failed"} <= codes(r, "warning") and r.status == "PARTIALLY_VALID"


def test_constant_samples_as_the_page_reports_them_are_valid():
    """A quantized timer gives constant samples; the server must agree with what stats.ts computed for them."""
    doc = load("windows_chrome_nvidia")
    b = doc["benchmarks"][0]
    b["samples"] = [0.1] * 10
    b["stats"] = {"n": 10, "median": 0.1, "min": 0.1, "max": 0.1, "p95": 0.1, "mean": 0.09999999999999999,
                  "variance": 2.139922160430262e-34, "stdev": 1.4628472785736255e-17, "cv": 1.4628472785736256e-16}
    b["outliers"], b["stability"] = [], "stable"
    assert "stats_mismatch" not in codes(validate_snapshot(doc))


# Collector 1.11.0's names with values of their shape (a Chrome on Windows behind a network echo)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
SCOPE = {"status": "ok", "user_agent": UA, "platform": "Win32", "hardware_concurrency": 16, "device_memory": 8,
         "languages": ["en-US", "en"], "timezone": "Europe/Berlin", "locale": "en-US", "date_offsets": [-60, -120],
         "ua_data": {"brands": [{"brand": "Chromium", "version": "158"}], "platform": "Windows", "mobile": False},
         "webgl": {"vendor": "WebKit", "renderer": "WebKit WebGL", "unmasked_vendor": "Google Inc. (NVIDIA)",
                   "unmasked_renderer": "ANGLE (NVIDIA, NVIDIA GeForce RTX 3070 Direct3D11 vs_5_0 ps_5_0, D3D11)"}}
HEADERS = [[":method", "GET"], ["user-agent", UA], ["origin", "https://192.168.1.5:8443"]]
SAMPLE_1_11 = {
    ("platform", "ua_data"): {"brands": [{"brand": "Chromium", "version": "158"},
                                         {"brand": "Not-A.Brand", "version": "24"}],
                              "mobile": False, "platform": "Windows",
                              "high_entropy": {"architecture": "x86", "bitness": "64", "wow64": False}},
    ("cpu", "js_engine"): {"errors": {"null_property": "TypeError: Cannot read properties of null (reading 'bar')"},
                           "recursion_depth": 11402, "recursion_error": "RangeError: Maximum call stack size exceeded"},
    ("gpu", "webgl.context_attributes"): {"alpha": True, "antialias": True, "depth": True, "stencil": False},
    ("gpu", "webgl.extension_parameters"): {"webgl.EXT_texture_filter_anisotropic.MAX_TEXTURE_MAX_ANISOTROPY_EXT": 16,
                                            "webgl.core.ALIASED_LINE_WIDTH_RANGE": [1, 1]},
    ("gpu", "webgpu.wgsl_features"): ["packed_4x8_integer_dot_product", "pointer_composite_access"],
    ("display", "media_features"): {"display-mode": "browser", "forced-colors": "none", "monochrome": 0,
                                    "device_width": 1920, "device_height": 1080, "resolution_dppx": 1.0},
    ("audio", "buffer_integrity"): {"compressor_reduction": -20.538, "channel_data_is_copy": True,
                                    "written_read_back": True, "frequency_sum": -103516.5, "frequency_not_finite": 0,
                                    "time_domain_sum": 1.25},
    ("fonts", "preferences"): {"default": 149.3125, "apple": 149.3125, "serif": 149.3125, "sans": 144.015625,
                               "mono": 121.515625, "min": 9.234375, "system": 147.859375},
    ("browser", "navigator_extras"): {"plugins": [{"name": "PDF Viewer", "filename": "internal-pdf-viewer",
                                                   "description": "Portable Document Format",
                                                   "mime_types": ["application/pdf", "text/pdf"]}],
                                      "do_not_track": None, "global_privacy_control": None, "on_line": True},
    ("browser", "headless_inputs"): {"notification_permission": "default", "permissions_notifications": "prompt",
                                     "chrome_in_window": True, "worker_swiftshader": False},
    ("browser", "worker_scopes"): {"dedicated": {**SCOPE, "ms": 31}, "shared": {**SCOPE, "ms": 44},
                                   "service": {**SCOPE, "ms": 187}},
    ("browser", "iframe_parity"): {"iframe": {"screen_width": 1920, "user_agent": UA}, "differs": []},
    ("browser", "timezone_engine"): {"offset_jan": -60, "offset_jul": -120, "zone_jan": "Central European Standard Time",
                                     "offset_1113": -53, "time_zone": "Europe/Berlin", "hour_cycle": "h23"},
    ("browser", "tls_hello"): {"ja3": "771,4865-4866-4867,0-23-65281-10-11,29-23-24,0",
                               "ja4": "t13d1516h2_8daaf6152771_d8a2da3f94cd", "extensions": [0, 23, 65281, 10, 11]},
    ("browser", "http2"): {"akamai_fingerprint": "1:65536;2:0;4:6291456;6:262144|15663105|0|m,a,s,p",
                           "akamai_fingerprint_hash": "52d84b11737d980aef856699f885ca86", "headers": HEADERS},
    ("browser", "http_headers"): {"http_version": "h2", "headers": HEADERS},
    ("browser", "tcp_syn"): {"ttl": 128, "window": 64240, "mss": 1460,
                             "p0f": "4:128+0:0:1460:mss*44,8:mss,nop,ws,nop,nop,sok:df,id+:0"},
    ("browser", "quic_hello"): {"ja3": "771,4865,,,", "ja4": "q13d0310h3_55b375c5d22e_cd85d2d88918",
                                "transport_parameters": [1, 3, 4]},
    ("capabilities", "global_keys"): {"window": ["Array", "chrome", "window"], "navigator": ["userAgent"],
                                      "counts": {"window": 3, "navigator": 1}},
    ("capabilities", "webrtc_codecs"): {"sender.audio": {"codecs": [{"mime_type": "audio/opus", "clock_rate": 48000}],
                                                         "header_extensions": ["urn:ietf:params:rtp-hdrext:sdes:mid"]}},
    ("capabilities", "intl_output"): {"date_to_locale_string": "3/9/2024, 6:45:30 PM", "collation": ["a", "A", "á"]},
    ("capabilities", "storage_flags"): {"local_storage": True, "session_storage": True, "indexed_db": True,
                                        "open_database": False, "attribution_source_id": False, "cookie_store": True},
    ("render", "dom_rects"): {"boxes": [[25.5, 18.25, 110.765625, 81.03125]], "text": {}},
    ("render", "emoji_metrics"): {"\U0001f600": {"canvas": [36.5, 0, 36.5, 30, 6, 29, 7], "dom": [36.5, 37],
                                                 "svg": [36.5, 0, 21, 36.5, 37]}},
}


def upgrade(doc, version="1.11.0", values=SAMPLE_1_11):
    """`doc` (a dict) as collector `version` captures it: with the 1.11.0 names and `values`."""
    doc = copy.deepcopy(doc)
    doc["collector_version"] = version
    doc["observations"] += [{"category": c, "name": n, "value": copy.deepcopy(v), "status": "available", "source": "",
                             "method": "api", "note": ""} for (c, n), v in values.items()]  # fmt: skip
    return doc


def test_documents_of_collector_1_10_and_1_11_validate():
    """1.11.0 adds names: a 1.10.0 document lacks them and is complete for its own catalog, a 1.11.0 one must have
    them; a capture server without a network echo leaves the network names unavailable, which is normal."""
    old = load("windows_chrome_nvidia")
    old["collector_version"] = "1.10.0"
    assert validate_snapshot(old).status == "VALID"
    new = upgrade(load("windows_chrome_nvidia"))
    r = validate_snapshot(new)
    assert r.status == "VALID", r.issues
    for name in ("tls_hello", "http2", "http_headers", "tcp_syn", "quic_hello"):  # no echo on the capture server
        obs(new, "browser", name).update(value=None, status="unavailable", note="no network echo on this capture server")
    assert validate_snapshot(new).status == "VALID"
    new["observations"] = [o for o in new["observations"] if o["name"] != "emoji_metrics"]
    r = validate_snapshot(new)
    missing = [i for i in r.issues if i.code == "not_collected"]
    assert r.status == "PARTIALLY_VALID" and len(missing) == 1 and "emoji_metrics" in missing[0].message
    obs(new, "browser", "worker_scopes")["value"] = ["dedicated"]
    assert "type" in codes(validate_snapshot(new), "error")


def test_a_collector_1_11_2_document_has_safaris_apple_system_colors():
    """1.11.2 adds capabilities.apple_system_colors (unsupported outside WebKit): a 1.11.1 document is complete without
    it, a 1.11.2 one is not."""
    assert validate_snapshot(upgrade(load("windows_chrome_nvidia"), "1.11.1")).status == "VALID"
    r = validate_snapshot(upgrade(load("windows_chrome_nvidia"), "1.11.2"))
    missing = [i for i in r.issues if i.code == "not_collected"]
    assert r.status == "PARTIALLY_VALID" and len(missing) == 1 and "apple_system_colors" in missing[0].message
    colors = {("capabilities", "apple_system_colors"): {"light": {"-apple-system-blue": "007affff"}, "dark": {}}}
    doc = upgrade(load("windows_chrome_nvidia"), "1.11.2", {**SAMPLE_1_11, **colors})
    assert validate_snapshot(doc).status == "VALID"


def test_a_collector_1_14_document_has_every_adapter_per_power_preference():
    """1.14.0 adds gpu.webgpu.adapters and gpu.webgl.power_preference (a second GPU where a page reaches one): a 1.13.3
    document is complete without them, a 1.14.0 one is not; both are objects."""
    def gpu_missing(doc):
        return [i.message for i in validate_snapshot(doc).issues if i.code == "not_collected" and i.category == "gpu"]

    assert gpu_missing(upgrade(load("windows_chrome_nvidia"), "1.13.3")) == []
    missing = gpu_missing(upgrade(load("windows_chrome_nvidia"), "1.14.0"))
    assert missing == ["gpu: not in the document: webgl.power_preference, webgpu.adapters"]
    one = {"default": None, "low-power": None, "high-performance": None, "compatibility": None, "fallback": None}
    per = {"default": {"unmasked_renderer": "r"}, "low-power": {"unmasked_renderer": "r", "same_as_default": True}}
    doc = upgrade(load("windows_chrome_nvidia"), "1.14.0",
                  {**SAMPLE_1_11, ("gpu", "webgpu.adapters"): one, ("gpu", "webgl.power_preference"): {"webgl": per}})
    assert gpu_missing(doc) == [] and "type" not in codes(validate_snapshot(doc), "error")
    obs(doc, "gpu", "webgpu.adapters")["value"] = [one]
    assert "type" in codes(validate_snapshot(doc), "error")


def test_a_collector_1_18_document_has_the_default_form_controls():
    """1.18.0 adds render.form_controls (each default form control's box and computed style in a blank frame): a 1.17.2
    document is complete without it, a 1.18.0 one is not; it is an object."""
    def missing(doc):  # the render names a document lacks (this fixture also lacks 1.13.3's text_scripts)
        return [i.message for i in validate_snapshot(doc).issues if i.code == "not_collected" and i.category == "render"]

    assert not any("form_controls" in m for m in missing(upgrade(load("windows_chrome_nvidia"), "1.17.2")))
    assert any("form_controls" in m for m in missing(upgrade(load("windows_chrome_nvidia"), "1.18.0")))
    date = {"box": [131.328, 21], "display": "inline-block", "background-color": "rgb(255, 255, 255)"}
    doc = upgrade(load("windows_chrome_nvidia"), "1.18.0", {**SAMPLE_1_11, ("render", "form_controls"): {"date": date}})
    assert not any("form_controls" in m for m in missing(doc)) and "type" not in codes(validate_snapshot(doc), "error")
    obs(doc, "render", "form_controls")["value"] = [date]
    assert "type" in codes(validate_snapshot(doc), "error")


def test_a_collector_1_13_document_keeps_media_type_answers_and_the_default_camera():
    """1.13.0 adds capabilities.media_type_answers (58 media types and its hash) and capture page 7 adds
    capabilities.camera_default (getUserMedia({video: true}) before any constraint) and the same fields on each other
    camera in camera_modes: the document stays valid and keeps them as given, and the cameras' modes read the same."""
    from lds.devicelab.resolve import camera_modes
    from lds.devicelab.schemas import DeviceSnapshotDoc

    answer = {"audioSupport": "probably", "videoSupport": "probably", "mediaSourceSupport": True,
              "mediaRecorderSupport": False}  # fmt: skip
    mime = {"hash": "6a599d92144373f9", "kept": ["audio/mpeg"], "answers": {"audio/mpeg": answer}}
    seen = {"screen_orientation": {"type": "portrait-primary", "angle": 0}, "window_orientation": None,
            "inner": {"width": 412, "height": 915}}  # fmt: skip
    photo = {"capabilities": {"redEyeReduction": "never", "imageWidth": {"min": 96, "max": 4000, "step": 1}},
             "settings": {"imageWidth": 4000, "imageHeight": 3000}}  # fmt: skip
    default = {"label": "camera 1, facing front", "same_as_main": True, "settings": {"width": 720, "height": 1280,
               "frameRate": 30}, "capabilities": {}, **seen, "photo": photo}  # fmt: skip
    colors = {("capabilities", "apple_system_colors"): {"light": {}, "dark": {}}}
    new = {("capabilities", "media_type_answers"): mime, ("capabilities", "camera_default"): default}
    # the 1.12 line's names, which a 1.13 collector has too (fix-parity merged into the 1.13.0 line)
    v12 = {("fonts", "system_keywords"): {}, ("display", "screens"): [], ("cpu", "performance"): 3}
    doc = upgrade(load("windows_chrome_nvidia"), "1.13.0", {**SAMPLE_1_11, **colors, **v12, **new})
    assert validate_snapshot(doc).status == "VALID"
    stored = DeviceSnapshotDoc.model_validate(doc)
    assert stored.value("capabilities", "media_type_answers") == mime
    # collectors before 1.19.0 named it mixvisit_mime: found by the current name, stored (and hashed) as given, checked
    # like the current one, and never both names at once
    obs(doc, "capabilities", "media_type_answers")["name"] = "mixvisit_mime"
    assert validate_snapshot(doc).status == "VALID"
    earlier = DeviceSnapshotDoc.model_validate(doc)
    assert earlier.value("capabilities", "media_type_answers") == mime
    assert "mixvisit_mime" in [o["name"] for o in earlier.model_dump()["observations"]]
    wrong = {**doc, "observations": [{**o, "value": []} if o["name"] == "mixvisit_mime" else o
                                     for o in doc["observations"]]}  # fmt: skip
    assert "type" in codes(validate_snapshot(wrong), "error")
    doc["observations"].append({**obs(doc, "capabilities", "mixvisit_mime"), "name": "media_type_answers"})
    assert "schema" in codes(validate_snapshot(doc), "error")
    doc["observations"].pop()
    assert stored.value("capabilities", "camera_default") == default
    back = {"label": "camera 0, facing back", "settings": {"width": 640, "height": 480, "frameRate": 30},
            "capabilities": {"width": {"max": 4000}, "height": {"max": 3000}}}  # fmt: skip
    before = {"main": {**default, "ladder": []}, "cameras": [{"label": default["label"], "same_as_main": True}, back]}
    after = copy.deepcopy(before)
    after["cameras"][1] |= {**seen, "photo": "unsupported"}
    assert camera_modes(after, "android") == camera_modes(before, "android") != {}


@pytest.mark.parametrize(("cat", "name", "value"), [
    ("capabilities", "battery", {"level": 2, "charging": True}),
    ("capabilities", "sensors", {"motion": {}, "orientation": 1}),
    ("capabilities", "connection", {"type": "wifi", "downlink_max": -10}),
    ("capabilities", "camera_modes", {"main": {"ladder": 1}}),
    ("capabilities", "camera_modes", {"cameras": 1}),
    ("capabilities", "webrtc_ice", {"host": [{}]}),
    ("browser", "http_headers", {"headers": [["a"]]}),
    ("platform", "ua_data", {"brands": [{"brand": []}]}),
    ("fonts", "faces", [{"sha256": [1]}]),
])
def test_nested_capture_types_are_invalid_and_excluded_from_planning(cat, name, value):
    from lds.devicelab.resolve import resolve
    from lds.devicelab.schemas import DeviceSnapshotDoc
    from tests.unit.test_devicelab_resolve import host, profile

    doc = load("windows_chrome_nvidia")
    doc["observations"] = [o for o in doc["observations"] if (o["category"], o["name"]) != (cat, name)]
    doc["observations"].append({"category": cat, "name": name, "status": "available", "value": value})
    r = resolve(profile(), {"s1": DeviceSnapshotDoc.model_validate(doc)}, host())
    assert r.env is not None
    assert "type" in codes(validate_snapshot(doc), "error")


def test_extreme_capture_numbers_cannot_overflow_validation():
    doc = load("windows_chrome_nvidia")
    doc["benchmarks"][0]["samples"] = [1.0, 1e240]
    assert validate_snapshot(doc).status == "INVALID"
    doc = load("windows_chrome_nvidia")
    obs(doc, "display", "screen_width")["value"] = 10**400
    assert validate_snapshot(doc).status == "INVALID"


def test_ipados_full_available_screen_can_be_in_the_other_orientation():
    from lds.devicelab import engines
    from lds.devicelab.schemas import DeviceSnapshotDoc

    doc = load("macos_safari_m1")
    doc["device"]["platform"] = "ipados"
    obs(doc, "platform", "os_family")["value"] = "ipados"
    for field, value in (("screen_width", 768), ("screen_height", 1024), ("avail_width", 1024), ("avail_height", 768)):
        obs(doc, "display", field)["value"] = value
    assert "avail_exceeds_screen" not in codes(validate_snapshot(doc))
    avail = engines.webkit_device({"platform": DeviceSnapshotDoc.model_validate(doc)})["avail"]
    assert (avail["width"], avail["height"]) == (1024, 768)
    obs(doc, "display", "avail_width")["value"] = 1025
    assert "avail_exceeds_screen" in codes(validate_snapshot(doc), "error")


def test_bool_for_numeric_observation_reports_type_mismatch():
    doc = load("windows_chrome_nvidia")
    obs(doc, "display", "screen_width")["value"] = True
    rep = validate_snapshot(doc)
    assert [i.message for i in rep.issues if i.code == "type"] == ["display.screen_width must be a int, got bool"]
