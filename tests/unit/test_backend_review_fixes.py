"""Regression tests for review findings fixed in shared backend code (Strict schemas, build resolution)."""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from lds.devicelab.schemas import BenchStats, Calibration, DeviceSnapshotDoc, Observation, canonical_json
from lds.models.orm import BrowserBuild, Profile
from lds.runtime.browser import discovery

FIXTURE = Path(__file__).parents[1] / "fixtures" / "devicelab" / "windows_chrome_nvidia.json"


@pytest.mark.parametrize("bad", [math.inf, -math.inf, math.nan])
def test_strict_models_reject_non_finite_floats(bad):
    stats = {"n": 3, "median": 1, "min": 1, "max": 1, "p95": 1, "mean": 1, "variance": 0, "stdev": 0, "cv": 0}
    with pytest.raises(ValidationError):
        BenchStats(**{**stats, "median": bad})
    with pytest.raises(ValidationError):
        Calibration(
            target_snapshot_id="s",
            rate=bad,
            error=0,
            tolerance=0.25,
            status="within_tolerance",
            measured_at="2026-11-15T00:00:00Z",
        )
    with pytest.raises(ValidationError):  # JsonValue fields too (python mode: API bodies, imports)
        Observation(category="audio", name="base_latency", value=[1, {"x": bad}], status="available")


async def test_snapshot_with_infinity_is_rejected_at_the_api(api):
    d = json.loads(FIXTURE.read_text())
    o = next(o for o in d["observations"] if (o["category"], o["name"]) == ("audio", "base_latency"))
    o["value"] = math.inf
    r = await api.post(
        "/device-lab/snapshots",
        content=json.dumps({"doc": d}),  # json.dumps writes Infinity
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 422, r.text
    DeviceSnapshotDoc.model_validate_json(FIXTURE.read_text())  # the untouched fixture still validates


async def test_resolve_build_reads_the_manifest_on_disk(api, container, tmp_path):
    """A binary swapped after the last refresh: the plan and the session record list what the binary has now."""
    (tmp_path / "chrome").write_bytes(b"fake chrome")
    sha = hashlib.sha256(b"fake chrome").hexdigest()
    (tmp_path / "lds-build.json").write_text(
        json.dumps({"patches": [], "chrome_sha256": sha, "features": ["webgl_identity"]})
    )
    async with container.db.session() as s:
        b = BrowserBuild(
            name="fake",
            path=str(tmp_path / "chrome"),
            version="157.0.8103.78",
            major=157,
            source="imported",
            available=True,
            lds_patch={"patches": [], "features": ["webgl_identity", "profile_noise"]},
        )  # stale cache
        s.add(b)
        await s.commit()
        bid = b.id
    build = await container.browsers.resolve_build(Profile(browser_build_id=bid))
    assert build is not None and build.lds_patch["features"] == ["webgl_identity"]
    host = await container.extras["device_lab"].host_info(bid)
    assert host.build is not None and host.build["features"] == ["webgl_identity"]
    (tmp_path / "lds-build.json").unlink()  # swapped for an unpatched binary
    assert (await container.browsers.resolve_build(Profile(browser_build_id=bid))).lds_patch is None


async def test_a_session_plan_waits_for_the_gpu_probe_of_its_launch_context(container, tmp_path, monkeypatch):
    """DeviceLabSessions.create planned WebGL from host_info's baseline, read before the launch context's GPU
    probe had run (none: Chromium's own choice, the masked bucket unknown). With probe=True it waits for that probe
    (BrowserManager.host_gpu) of a verified build; other callers (validation, the matrix) keep reading the stored one,
    and an unverified binary is never run to probe it."""
    (tmp_path / "chrome").write_bytes(b"fake chrome")
    sha = hashlib.sha256(b"fake chrome").hexdigest()
    (tmp_path / "lds-build.json").write_text(json.dumps({"patches": [], "chrome_sha256": sha, "features": []}))
    async with container.db.session() as s:
        b = BrowserBuild(name="fake", path=str(tmp_path / "chrome"), version="158.0.8127.88", major=158,
                         source="imported", available=True, lds_patch={})  # fmt: skip
        s.add(b)
        await s.commit()
        bid = b.id
    probed = {"gpu.hardware": False, "gpu.unmasked_renderer": "SwiftShader"}
    calls = []

    async def host_gpu(build, ctx=None, desk=None):
        calls.append((build.id, ctx))
        return probed

    monkeypatch.setattr(container.browsers, "host_gpu", host_gpu)
    monkeypatch.setattr(discovery, "refusal", lambda info: None)  # a verified build
    lab = container.extras["device_lab"]
    assert (await lab.host_info(bid)).webgl_host != probed and calls == []  # validation: the stored baseline
    assert (await lab.host_info(bid, probe=True)).webgl_host == probed
    assert calls == [(bid, container.browsers.launch_context()[0])]
    # a session whose device window does not fit the desktop runs headless, and plans with that context's probe
    from lds.schemas.environment import BrowserEnvironmentConfig

    headless = BrowserEnvironmentConfig(headless=True)
    await lab.host_info(bid, probe=True, env=headless)
    assert calls[-1] == (bid, container.browsers.launch_context(headless)[0]) == (bid, "headless")
    monkeypatch.setattr(discovery, "refusal", lambda info: "unverified")
    await lab.host_info(bid, probe=True)
    assert len(calls) == 2


def test_a_rebuilt_mac_or_windows_build_is_probed_again():
    """On a Mac: a Mac app's and a Windows build's chrome_sha256 is their launcher's, the same after every rebuild,
    so the GPU baseline of the old framework or chrome.dll stayed current. It follows all the manifest's binaries."""
    from lds.runtime.browser.manager import binaries_digest

    old = {"chrome_sha256": "a" * 64, "binaries_sha256": {"Chromium.app/Contents/MacOS/Chromium": "a" * 64,
                                                            "Chromium Framework": "b" * 64}}  # fmt: skip
    new = {**old, "binaries_sha256": {**old["binaries_sha256"], "Chromium Framework": "c" * 64}}
    one, two = (BrowserBuild(name="b", path="/x", version="158.0.8127.88", major=158, source="imported",
                             available=True, lds_patch=m) for m in (old, new))  # fmt: skip
    assert binaries_digest(one) != binaries_digest(two) and binaries_digest(one) == binaries_digest(one)
    linux = BrowserBuild(name="b", path="/x", version="158.0.8127.88", major=158, source="imported", available=True,
                         lds_patch={"chrome_sha256": "d" * 64})  # fmt: skip
    assert binaries_digest(linux) == "d" * 64  # Linux's chrome is the browser itself


# ---- stage-3 review: standard JSON only (NaN, Infinity, lone surrogates) --------------------------------------------
@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_json_text_with_non_finite_values_is_refused(token):
    """JsonValue ignores allow_inf_nan when parsing JSON text (the LAN listener's path)."""
    d = json.loads(FIXTURE.read_text())
    d["observations"][0]["value"] = "@@"
    text = json.dumps(d).replace('"@@"', f"[1, {{\"x\": {token}}}]")
    with pytest.raises(ValidationError, match="not standard JSON"):
        DeviceSnapshotDoc.model_validate_json(text)
    with pytest.raises(ValueError):
        canonical_json({"x": math.nan})


@pytest.mark.parametrize("value", ["\ud800", {"\udfff": 1}, [1, "a\ud800b"]])
def test_lone_surrogates_are_refused_in_json_values(value):
    with pytest.raises(ValidationError, match="not standard JSON"):
        Observation(category="audio", name="base_latency", value=value, status="available")
    with pytest.raises(ValidationError):
        Calibration(
            target_snapshot_id="s",
            rate=2,
            error=0,
            tolerance=0.25,
            status="within_tolerance",
            iterations=[{"x": value}],
            measured_at="2026-11-15T00:00:00Z",
        )


# ---- stage-3 review: wrong-typed observation values never crash the resolver (AC-012) -------------------------------
WRONG_TYPES = [5, "x", True, [], [1, {"a": 1}], [["x"]], {"a": [1]}, {"MAX_TEXTURE_SIZE": "big"}, [None]]


def _host(os_name="linux"):
    """`os_name`: this host's OS (masked is the bucket of the profile's OS)."""
    from lds.devicelab.resolve import HostInfo

    feats = ["webgl_caps", "webgl_identity", "profile_noise", "device_memory", "color_depth", "timezone"]
    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": feats}
    webgl = {"webgl.extensions": ["A"], "webgl.limits": {"MAX_TEXTURE_SIZE": 8192}}
    return HostInfo(os_name, build, True, {"DejaVu Sans", "Arial"}, webgl)


@pytest.mark.parametrize("identity", ["host", "masked", "device"])
def test_wrong_typed_observations_give_an_invalid_report_not_a_crash(identity):
    from lds.devicelab.resolve import resolve
    from lds.devicelab.schemas import LabProfileCreate
    from lds.devicelab.validator import CATALOG, validate_profile, validate_snapshot

    base = json.loads(FIXTURE.read_text())
    other = json.loads((FIXTURE.parent / "android_chrome.json").read_text())
    good = DeviceSnapshotDoc.model_validate(other)
    for cat, names in CATALOG.items():
        for name in names:
            for v in WRONG_TYPES:
                d = json.loads(json.dumps(base))
                d["observations"] = [o for o in d["observations"] if (o["category"], o["name"]) != (cat, name)]
                d["observations"].append({"category": cat, "name": name, "value": v, "status": "available"})
                snap = DeviceSnapshotDoc.model_validate(d)
                status = validate_snapshot(snap).status
                cfg = {"noise": "profile", "noise_seed": "ab" * 16, "webgl": {"identity": identity}}
                for sources in ({}, {"audio": "g", "fonts": "g", "browser": "g"}):  # plain and composite
                    prof = LabProfileCreate(
                        name="p",
                        source_snapshot_id="s",
                        enabled_adapters={"performance": True},
                        configuration_settings={**cfg, "sources": sources},
                        performance_settings={"mode": "relative"},
                    )
                    docs = {"s": snap, "g": good}
                    rep = validate_profile(prof, docs, _host(), {"s": status, "g": "VALID"})
                    resolve(prof, docs, _host()).to_dict()
                    if status == "INVALID":
                        assert rep.status == "INVALID" and "source_invalid" in {i.code for i in rep.issues}


# ---- stage-3 review: capability matrix ------------------------------------------------------------------------------
def test_capability_rows_name_the_right_build_and_the_masked_caveat():
    from lds.devicelab.capabilities import apply_rows
    from lds.devicelab.resolve import BUILD_ALT, HostInfo

    full = {r["group"]: r for r in apply_rows(_host())}
    identity = next(r for g, r in full.items() if g.startswith("gpu identity"))
    assert "masked: the generalised bucket of the profile's OS" in identity["reason"]
    assert "without WEBGL_debug_shaders on this build" in identity["reason"]
    host = _host()
    host.build["features"].append("webgl_identity_debug_shaders")  # patch 0006
    identity = next(r for r in apply_rows(host) if r["group"].startswith("gpu identity"))
    assert "WEBGL_debug_shaders" not in identity["reason"]
    stock ={"id": "b", "version": "157.0.8103.78", "major": 157, "features": []}
    bare = {r["group"]: r for r in apply_rows(HostInfo("linux", stock, True, set()))}
    for group in ("browser: device memory", "display: color depth (24/30)"):  # patch 0002, not 0005
        assert bare[group]["status"] == "unsupported" and bare[group]["alternative"] == BUILD_ALT
    # Chrome snapshots leave the brand lists to the build: their Client Hints need ch_build_grease
    ua = {**stock, "features": ["user_agent", "client_hints", "platform"]}
    row = next(r for r in apply_rows(HostInfo("linux", ua, True, set())) if r["group"].startswith("browser: user"))
    assert row["status"] == "unsupported" and "ch_build_grease" in row["reason"]
    ua["features"].append("ch_build_grease")
    row = next(r for r in apply_rows(HostInfo("linux", ua, True, set())) if r["group"].startswith("browser: user"))
    assert row["status"] == "partial" and "Chrome snapshots in full" in row["reason"]


def test_masked_identity_plans_and_checks_the_bucket_of_this_host(linux_gpu_host):
    """Masked in Device Lab is the generalised bucket of this host's GPU, as for browser profiles: the unmasked
    strings and GPUAdapterInfo rows request the bucket's; without a bucket WEBGL_debug_renderer_info is unavailable
    and GPUAdapterInfo empty (patch 0011). Diagnostics checks what the launch applied."""
    from lds.devicelab.resolve import MASKED, resolve
    from lds.devicelab.schemas import LabProfileCreate
    from lds.diagnostics.service import analyze
    from lds.runtime.browser import gpu
    from lds.schemas.environment import BrowserEnvironmentConfig
    from tests.unit.test_gpu_buckets import AMPERE

    prof = LabProfileCreate(name="p", source_snapshot_id="s", configuration_settings={"webgl": {"identity": "masked"}})
    docs = {"s": DeviceSnapshotDoc.model_validate(json.loads(FIXTURE.read_text()))}

    def plan(host):
        res = resolve(prof, docs, host)
        rows = {r.parameter: r for r in res.rows}
        return rows["gpu.webgl.unmasked_renderer"], rows["gpu.webgpu.adapter"], res.env

    host = _host("windows")  # the Windows device's profile on a Windows host
    # the registration probe saw an NVIDIA Ampere GPU; on SwiftShader (chosen) the bucket follows the device's OS
    #: the Windows (Direct3D 11) one, never Linux Mesa's
    host.webgl_host = dict(AMPERE)
    webgl = {"identity": "masked", "backend": "swiftshader"}
    prof = LabProfileCreate(name="p", source_snapshot_id="s", configuration_settings={"webgl": webgl})
    renderer, adapter, env = plan(host)
    windows = gpu.table()["windows"][0]
    assert env.webgl == "swiftshader" and renderer.requested == windows["strings"][1]
    assert "Direct3D11" in renderer.requested and "every windows profile" in renderer.reason
    # WebGL auto keeps this platform's GPU (two modes); an NVIDIA GPU has no Windows bucket (none
    # captured), so WEBGL_debug_renderer_info is unavailable, never a Linux string
    prof = LabProfileCreate(name="p", source_snapshot_id="s", configuration_settings={"webgl": {"identity": "masked"}})
    renderer, adapter, env = plan(host)
    assert (renderer.plan, renderer.requested) == ("APPLY", MASKED) and "no Windows bucket" in renderer.reason
    assert env.webgl == "auto"
    webgl = {"identity": "masked", "extensions": "host", "limits": "host"}
    prof = LabProfileCreate(name="p", source_snapshot_id="s", configuration_settings={"webgl": webgl})
    renderer, adapter, env = plan(host)
    assert (renderer.plan, renderer.requested) == ("APPLY", MASKED) and "no Windows bucket" in renderer.reason
    assert env.webgl == "auto" and env.webgl_identity.model_dump(exclude_none=True) == {"mode": "masked"}
    assert resolve(prof, docs, host).to_dict()["rows"]  # serialisable as a session stores it

    safari = {"s": DeviceSnapshotDoc.model_validate(json.loads((FIXTURE.parent / "macos_safari_m1.json").read_text()))}
    host.webkit = True  # a WebKit session: the buckets are Chromium's; masked is Safari's own "Apple GPU"
    rows = {r.parameter: r for r in resolve(prof, safari, host).rows}
    assert rows["gpu.webgl.unmasked_renderer"].requested == "Apple GPU" and "Safari" in rows["gpu.webgl.unmasked_renderer"].reason

    renderer, adapter, _ = plan(_host("windows"))  # not checked: no bucket, this build cannot empty GPUAdapterInfo
    assert renderer.requested == MASKED and "no bucket" in renderer.reason
    assert adapter.plan == "INFO" and "lacks webgpu_adapter_masked" in adapter.reason
    host = _host("windows")
    host.build["features"].append("webgpu_adapter_masked")
    _, adapter, _ = plan(host)
    assert (adapter.plan, adapter.requested) == ("APPLY", dict.fromkeys(("vendor", "architecture", "device", "description"), ""))
    gpu_row = next(r for r in resolve(prof, docs, host).rows if r.parameter == "gpu.webgpu")
    assert gpu_row.plan == "INFO" and "host's own WebGPU adapter" in gpu_row.reason  # nothing to apply

    env = gpu.resolve(BrowserEnvironmentConfig(webgl_identity={"mode": "masked"}), AMPERE)  # as the launch did
    params = {"webgl_identity": "EMULATED (LDS patch)"}
    seen = {"available": True, "vendor": "nvidia", "architecture": "ampere", "device": "", "description": ""}
    other = {**seen, "architecture": "turing"}
    for raw, result in (({"webgpu": seen}, "match"), ({"webgpu": other}, "mismatch"), ({}, "unverified")):
        assert analyze(env, params, raw)["checks"]["webgpu_identity"]["result"] == result
    # WebGPU off: no adapter, so no row that could only stay unverified
    off = env.model_copy(update={"webgpu": "disabled"})
    assert "webgpu_identity" not in analyze(off, params, {"webgpu": {"available": False}})["checks"]
    device = BrowserEnvironmentConfig(webgl_identity={"mode": "device", "webgpu": {"vendor": "nvidia"}}, webgpu="disabled")
    assert "webgpu_identity" not in analyze(device, params, {"webgpu": {"available": False}})["checks"]


def test_device_lab_says_host_webgl_is_known_only_after_its_own_verification():
    """The registration probe's gpu.* keys do not make the host's WebGL extensions and limits known."""
    from lds.devicelab.resolve import HostInfo
    from tests.unit.test_gpu_buckets import NO_GPU

    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": []}
    assert HostInfo("linux", build, True, set(), dict(NO_GPU)).summary()["webgl_host"] is False
    assert HostInfo("linux", build, True, set(), {**NO_GPU, "webgl.extensions": []}).summary()["webgl_host"] is True


def test_masked_identity_note_does_not_overclaim():
    from lds.diagnostics.service import realism
    from lds.schemas.environment import BrowserEnvironmentConfig

    env = BrowserEnvironmentConfig(webgl_identity={"mode": "masked"})
    notes = {n["code"]: n["message"] for n in realism(env, {"webgl": {"available": True}})["notes"]}
    assert "resistFingerprinting" in notes["webgl_masked"] and "Firefox and Tor users" not in notes["webgl_masked"]


# ---- stage-3 review: font library ----------------------------------------------------------------------------------
@pytest.mark.skipif(not shutil.which("fc-query"), reason="fontconfig is not installed")
async def test_concurrent_uploads_with_one_name_keep_both_files(tmp_path):
    import asyncio

    from lds.devicelab.fonts import FontLibrary

    files = sorted(Path("/usr/share/fonts").rglob("*.ttf"))[:2]
    if len(files) < 2:
        pytest.skip("needs two .ttf files under /usr/share/fonts")
    lib = FontLibrary(tmp_path)
    a, b = (f.read_bytes() for f in files)
    first, second = await asyncio.gather(lib.add("same.ttf", a), lib.add("same.ttf", b))
    assert {first["name"], second["name"]} == {"same.ttf", "same (1).ttf"}
    assert {(lib.dir / first["name"]).read_bytes(), (lib.dir / second["name"]).read_bytes()} == {a, b}


@pytest.mark.skipif(sys.platform != "linux", reason="lds-helper's network namespaces are Linux's")
def test_a_namespace_whose_rules_failed_is_removed(tmp_path, monkeypatch):
    """`ip netns add` succeeded, nft did not (not installed, refused): no namespace stays without its kill switch, and
    while it is being made the state directory names it, so the next helper reaps it after a crash."""
    from lds.core.errors import LdsError
    from lds.helper import ops
    from lds.helper.server import Helper, HelperConfig

    h = Helper(HelperConfig(state_dir=tmp_path / "state"))
    live, recorded = set(), []

    def run(*argv, check=True, input_=None):
        if argv[1:3] == ("netns", "add"):
            live.add(argv[3])
            recorded.append((h.cfg.state_dir / argv[3]).is_dir())
        elif argv[1:3] == ("netns", "del"):
            live.discard(argv[3])
        elif "-f" in argv:
            raise LdsError("tool_missing", "nft is not installed")
        return ""

    monkeypatch.setattr(ops, "run", run)
    monkeypatch.setattr(ops, "tool", lambda name: name)
    monkeypatch.setattr(ops, "ns_exists", lambda ns: ns in live)
    monkeypatch.setattr(ops, "NETNS_DIR", tmp_path / "netns")
    with pytest.raises(LdsError, match="nft is not installed"):
        h.netns_prepare(0, 0, {"profile_id": "00000000-0000-4000-8000-000000000001", "kind": "none"})
    assert recorded == [True] and not live and not h.sessions
    assert not list((tmp_path / "netns").iterdir()) and not list(h.cfg.state_dir.iterdir())


@pytest.mark.skipif(sys.platform == "win32", reason="lds-helper and its network namespaces are Linux's")
def test_helper_never_connects_the_udp_relay_to_this_hosts_network(tmp_path):
    """The relay address comes from the proxy; as root the helper refuses loopback, private and link-local ones
    unless it is the proxy's own address, and resolves a name itself."""
    import os
    import socket

    from lds.core.errors import LdsError
    from lds.helper.server import Helper, HelperConfig, Session

    h = Helper(HelperConfig(state_dir=tmp_path / "state"))
    uid = os.getuid()
    h.sessions["p"] = Session("p", uid, "proxy", {}, endpoints={("127.0.0.1", 1080), ("proxy.lds.test", 1080)},
                              info={"udp_tun": "lt0"})  # fmt: skip
    for host in ("10.0.0.5", "192.168.1.1", "127.0.0.2", "169.254.169.254", "::1", "0.0.0.0", "100.64.0.9",
                 "::ffff:100.64.0.1", "::ffff:10.0.0.5", "lds-relay.invalid"):  # IPv4-mapped: the IPv4 address
        with pytest.raises(LdsError) as e:
            h.netns_udp(uid, 0, {"profile_id": "p", "host": host, "port": 5000})
        assert e.value.code in {"forbidden_endpoint", "bad_endpoint"}, host
    for host in ("127.0.0.1", "localhost"):  # the proxy's own address (a proxy on this host), also by name
        try:
            res, fd = h.netns_udp(uid, 0, {"profile_id": "p", "host": host, "port": 5000})
        except LdsError as e:  # "localhost" resolving to ::1 first is not the proxy's address
            assert host == "localhost" and e.code == "forbidden_endpoint"
            continue
        s = socket.socket(fileno=fd)
        assert res["connected"] == "127.0.0.1:5000" and s.getpeername() == ("127.0.0.1", 5000)
        s.close()


@pytest.mark.skipif(sys.platform == "win32", reason="lds-helper and its network namespaces are Linux's")
def test_helper_connect_refuses_a_proxy_name_that_later_resolves_locally(tmp_path, monkeypatch):
    """netns.connect re-resolves a registered proxy name and dials the checked address: a later link-local or
    foreign LAN answer is refused, and a still-allowed answer is dialed as that IP, not as the name."""
    import os
    import socket

    from lds.core.errors import LdsError
    from lds.helper import ops
    from lds.helper.server import Helper, HelperConfig, Session

    h = Helper(HelperConfig(state_dir=tmp_path / "state"))
    uid = os.getuid()
    h.sessions["p"] = Session(
        "p", uid, "proxy", {}, endpoints={("rebind.test", 9), ("203.0.113.10", 9), ("127.0.0.1", 9)}
    )
    real = socket.getaddrinfo
    answers = {"rebind.test": "169.254.169.254"}

    def gai(host, port, *a, **k):
        if host in answers:
            ip = answers[host]
            family = socket.AF_INET6 if ":" in ip else socket.AF_INET
            return [(family, socket.SOCK_STREAM, 6, "", (ip, port))]
        return real(host, port, *a, **k)

    monkeypatch.setattr(socket, "getaddrinfo", gai)
    called: list[tuple[str, int]] = []

    def fake(host, port, timeout=15):
        called.append((host, port))
        raise OSError("simulated")

    monkeypatch.setattr(ops, "connect_tcp", fake)
    with pytest.raises(LdsError) as e:
        h.netns_connect(uid, 0, {"profile_id": "p", "host": "rebind.test", "port": 9})
    assert e.value.code == "forbidden_endpoint" and called == []
    answers["rebind.test"] = "10.0.0.9"  # another LAN address, not the one prepared
    with pytest.raises(LdsError) as e:
        h.netns_connect(uid, 0, {"profile_id": "p", "host": "rebind.test", "port": 9})
    assert e.value.code == "forbidden_endpoint" and called == []
    answers["rebind.test"] = "203.0.113.10"
    with pytest.raises(LdsError) as e:
        h.netns_connect(uid, 0, {"profile_id": "p", "host": "rebind.test", "port": 9})
    assert e.value.code == "connect_failed" and called == [("203.0.113.10", 9)]
    called.clear()
    with pytest.raises(LdsError) as e:  # the proxy's own loopback address stays reachable
        h.netns_connect(uid, 0, {"profile_id": "p", "host": "127.0.0.1", "port": 9})
    assert e.value.code == "connect_failed" and called == [("127.0.0.1", 9)]


@pytest.mark.skipif(sys.platform == "win32", reason="lds-helper and its network namespaces are Linux's")
def test_helper_connect_tries_each_checked_address_of_a_proxy_name(tmp_path, monkeypatch):
    """A proxy name with an IPv6 and an IPv4 address whose IPv6 refuses: netns.connect goes on to the IPv4 address,
    as a connection by name did, and skips an answer it may not dial."""
    import os
    import socket

    from lds.helper import ops
    from lds.helper.server import Helper, HelperConfig, Session

    h = Helper(HelperConfig(state_dir=tmp_path / "state"))
    uid = os.getuid()
    h.sessions["p"] = Session("p", uid, "proxy", {}, endpoints={("dual.test", 9)})
    answers = ["2606:4700::1111", "169.254.169.254", "93.184.215.14"]

    def gai(host, port, *a, **k):
        assert host == "dual.test"
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
                for ip in answers]  # fmt: skip

    called: list[str] = []

    def connect(host, port, timeout=15):
        called.append(host)
        if ":" in host:
            raise ConnectionRefusedError("refused")
        return socket.socket()

    monkeypatch.setattr(socket, "getaddrinfo", gai)
    monkeypatch.setattr(ops, "connect_tcp", connect)
    res, fd = h.netns_connect(uid, 0, {"profile_id": "p", "host": "dual.test", "port": 9})
    os.close(fd)
    assert res == {"connected": "93.184.215.14:9"}
    assert called == ["2606:4700::1111", "93.184.215.14"]


def test_gpu_identity_auto_keeps_a_host_gpus_strings_from_every_page():
    """GPU identity auto (the default; migration 0013 moves the old default host to it)
    reports the captured device's strings where WebGL renders on this machine's GPU and on SwiftShader alike, masked
    when the snapshot has none; a build without patch 0006 cannot start such a session."""
    from lds.devicelab.resolve import NO_GPU_STRINGS, resolve
    from lds.devicelab.schemas import LabProfileCreate, WebGLSettings
    from lds.devicelab.validator import validate_profile
    from tests.unit.test_gpu_buckets import AMPERE, NO_GPU

    assert WebGLSettings().identity == "auto"
    prof = LabProfileCreate(name="p", source_snapshot_id="s")
    snap = DeviceSnapshotDoc.model_validate(json.loads(FIXTURE.read_text()))
    captured = snap.value("gpu", "webgl.unmasked_renderer")

    def plan(baseline, doc=snap, features=None, os_name="linux"):
        host = _host(os_name)
        host.webgl_host = dict(baseline)  # WebGL auto keeps a GPU whose WebGL Device Lab has not weighed
        if features is not None:
            host.build["features"] = features
        res = resolve(prof, {"s": doc}, host)
        rows = {r.parameter: r for r in res.rows}
        rep = validate_profile(prof, {"s": doc}, host, {"s": "VALID"})
        return rows["gpu.webgl.unmasked_renderer"], res.env, {i.code for i in rep.issues}

    row, env, _ = plan(AMPERE)  # a machine with a GPU: the device's strings
    assert (row.plan, row.requested) == ("APPLY", captured) and env.webgl_identity.mode == "device"
    row, env, _ = plan(NO_GPU)  # SwiftShader: the device's strings too (a phone or a Mac named SwiftShader reads as a VM)
    assert (row.plan, row.requested) == ("APPLY", captured) and env.webgl_identity.mode == "device"
    assert row.reason != NO_GPU_STRINGS
    bare = json.loads(FIXTURE.read_text())
    bare["observations"] = [o for o in bare["observations"] if not o["name"].startswith("webgl.unmasked_")]
    bare_doc = DeviceSnapshotDoc.model_validate(bare)
    row, env, _ = plan(AMPERE, bare_doc, os_name="windows")  # no captured strings: the bucket's, on a Windows host
    assert row.plan == "APPLY" and env.webgl_identity.mode == "masked"
    row, _, codes = plan(AMPERE, bare_doc)  # on this Linux host SwiftShader shows the Windows bucket
    assert row.plan == "APPLY" and "Direct3D11" in row.requested and "gpu_strings_missing" not in codes
    # on a GPU no Windows bucket covers (this NVIDIA, WebGL backend gpu): refused, never this host's strings
    host = _host()
    host.webgl_host = {**AMPERE, "webgl.extensions": ["A"]}
    on_gpu = LabProfileCreate(name="p", source_snapshot_id="s", configuration_settings={"webgl": {"backend": "gpu"}})
    res = resolve(on_gpu, {"s": bare_doc}, host)
    row = next(r for r in res.rows if r.parameter == "gpu.webgl.unmasked_renderer")
    bad = next(i for i in res.issues if i.code == "gpu_strings_missing")
    assert row.plan == "UNSUPPORTED" and "no windows bucket here" in bad.message, (row, bad)
    assert "webgl_identity_unsupported" in plan(AMPERE, features=["webgl_caps"])[2]
    assert "webgl_identity_unsupported" in plan(NO_GPU, features=["webgl_caps"])[2]


def test_migration_0013_moves_the_old_default_host_to_auto():
    import importlib.util

    path = Path(__file__).parents[2] / "backend" / "migrations" / "versions" / "0013_gpu_identity_auto.py"
    spec = importlib.util.spec_from_file_location("lds_migration_0013", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.lab_upgrade({"webgl": {"identity": "host", "limits": "snapshot"}}) == {
        "webgl": {"identity": "auto", "limits": "snapshot"}
    }
    for kept in ({"webgl": {"identity": "device"}}, {"webgl": {"identity": "masked"}}, {"noise": "device"}, None):
        assert mod.lab_upgrade(kept) == kept


async def test_the_camera_check_starts_chromium_without_resolving_a_name(tmp_path, monkeypatch):
    """The camera check runs a throwaway Chromium on this host's network for a local page: it sends no background
    request and resolves no name, as the GPU probe and the sandbox check."""
    import asyncio
    from types import SimpleNamespace

    import lds.diagnostics.browser as diag
    import lds.runtime.host as runtime_host
    from lds.media.cameras.manager import CameraVirtualizationManager

    specs = []

    class Host:
        def __init__(self, spec, install_signal_handlers=True):
            specs.append(spec)
            self.state, self.stop_event, self.extensions = "running", asyncio.Event(), []

        async def run(self):
            await self.stop_event.wait()

    class Extension:
        async def run(self, _params):
            return {}

    monkeypatch.setattr(runtime_host, "RuntimeHost", Host)
    monkeypatch.setattr(diag, "DiagnosticsExtension", Extension)
    monkeypatch.setattr(discovery, "refusal", lambda _patch: None)
    build = SimpleNamespace(path="/opt/chrome", lds_patch={})

    async def resolve_build(_profile):
        return build

    browsers = SimpleNamespace(resolve_build=resolve_build, run_dir=tmp_path)
    settings = SimpleNamespace(data_dir=tmp_path / "data")
    mgr = CameraVirtualizationManager(SimpleNamespace(browsers=browsers, settings=settings), None)
    cam = SimpleNamespace(backend="chromium_fake_capture", status="ready", device_path=tmp_path / "cam.mjpeg",
                          os_label="Camera", settings={}, name="Camera")  # fmt: skip

    async def get(_camera_id):
        return cam

    async def keep(_camera_id, **_fields):
        return None

    monkeypatch.setattr(mgr, "get", get)
    monkeypatch.setattr(mgr, "_set", keep)
    await mgr.check("c1")
    (spec,) = specs
    assert "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1" in spec.args
    assert "--disable-background-networking" in spec.args and "--disable-component-update" in spec.args
    assert f"--use-file-for-fake-video-capture={cam.device_path}" in spec.args


@pytest.mark.skipif(sys.platform == "win32", reason="lds-helper and its network namespaces are Linux's")
def test_the_helper_queues_many_concurrent_connections(tmp_path):
    """Every proxied connection of an OS-isolated runtime is a helper call, made with a timeout: on a unix socket such
    a connect fails at once (EAGAIN) when the listen backlog is full instead of waiting for the accept."""
    import os
    import socket

    from lds.helper.server import HelperConfig, serve

    server = serve(HelperConfig(socket=tmp_path / "h.sock", allowed_uids={os.getuid()}, state_dir=tmp_path / "state"))
    clients: list[socket.socket] = []
    try:
        for _ in range(64):  # nothing accepts yet: each waits in the backlog, as during a burst
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            clients.append(s)
            s.settimeout(1)
            s.connect(str(tmp_path / "h.sock"))
        assert len(clients) == 64
    finally:
        for s in clients:
            s.close()
        server.server_close()
