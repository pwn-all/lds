"""Real Chromium: isolation, persistence, emulation, proxy mode, fail-closed, crash and adoption."""

import asyncio
import json
import os
import socket

import psutil
import pytest

from lds.core.container import Container
from lds.platform import cpu_affinity
from lds.platform.process import still_running
from lds.runtime import control
from tests.conftest import UNLOCATED, allow_local_destinations, chromium_or_skip

pytestmark = pytest.mark.chromium


@pytest.fixture(autouse=True)
def _need_chromium():
    chromium_or_skip()


async def start(api, body):
    p = (await api.post("/profiles", json=body)).json()
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "RUNNING"
    return p["id"]


async def call(container, pid, method, **params):
    return await control.call(container.browsers.socket_path(pid), method, params, timeout=30)


async def test_a_desktop_link_opens_in_the_chosen_profile(api, container, lab):
    await lab.start_ip_echo()
    url = "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])
    profile = (await api.post("/profiles", json={"name": "Desktop links", "environment": {"headless": True}})).json()
    profile_id = profile["id"]

    waiting = await api.post("/open", json={"url": url})
    choice = await api.post(
        "/open", json={"url": url, "profile_id": profile_id, "request_id": waiting.json()["request_id"]}
    )
    try:
        assert choice.status_code == 200, choice.text
        target = choice.json()["target_id"]
        for _ in range(50):
            target_info = await control.call(
                container.browsers.socket_path(profile_id),
                "cdp",
                {"method": "Target.getTargetInfo", "params": {"targetId": target}},
            )
            if target_info["targetInfo"]["url"] == url:
                break
            await asyncio.sleep(0.1)
        assert target_info["targetInfo"]["url"] == url
    finally:
        await api.post(f"/profiles/{profile_id}/stop")


async def test_storage_isolation_between_profiles_and_persistence(api, container, lab):
    await lab.start_ip_echo()
    origin = "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])
    a = await start(api, {"name": "A"})
    b = await start(api, {"name": "B"})
    for pid in (a, b):
        assert (await call(container, pid, "navigate", url=origin))["ok"]
    await call(container, a, "evaluate", expression="localStorage.setItem('k','from-A');"
               "document.cookie='c=from-A; max-age=3600'; true")
    assert await call(container, b, "evaluate", expression="localStorage.getItem('k')") is None
    assert await call(container, b, "evaluate", expression="document.cookie") == ""
    await api.post(f"/profiles/{a}/stop")
    assert (await api.post(f"/profiles/{a}/start", params={"wait": True})).json()["status"] == "RUNNING"
    assert (await call(container, a, "navigate", url=origin))["ok"]
    assert await call(container, a, "evaluate", expression="localStorage.getItem('k')") == "from-A"
    assert await call(container, a, "evaluate", expression="document.cookie") == "c=from-A"


def _thread_cpus(tid: int) -> frozenset[int] | None:
    try:
        return frozenset(os.sched_getaffinity(tid))
    except ProcessLookupError:  # ended since it was listed
        return None


@pytest.mark.skipif(
    not cpu_affinity.supported() or len(cpu_affinity.host_cpus()) <= cpu_affinity.MIN_CORES,
    reason="no CPU affinity",
)
async def test_cpu_cores_hold_every_chromium_process_to_that_many_cpus(api, container):
    """resource_limits.cpu_cores is the browser's affinity. A request of 1 or 2 is raised to MIN_CORES
    (fewer hangs the browser on Windows): every Chromium process runs on that many CPUs, the page is told
    that count when the profile sets none (Windows' own count is the host's), and SwiftShader's workers
    start on them (patch 0093: in a Windows job they never started and WebGL hung; on Linux they left for
    CPUs 0 and 1)."""
    held = cpu_affinity.cores(2, None, len(cpu_affinity.host_cpus()))
    assert held == cpu_affinity.MIN_CORES
    pid = await start(api, {"name": "cores", "environment": {"headless": True, "webgl": "swiftshader"},
                            "resource_limits": {"cpu_cores": 2}})  # fmt: skip
    try:
        assert await call(container, pid, "evaluate", expression="navigator.hardwareConcurrency") == held
        drawn = ("(() => { const g = document.createElement('canvas').getContext('webgl'); g.clearColor(1, 0, 0, 1);"
                 " g.clear(g.COLOR_BUFFER_BIT); const px = new Uint8Array(4);"
                 " g.readPixels(0, 0, 1, 1, g.RGBA, g.UNSIGNED_BYTE, px); return [...px]; })()")  # fmt: skip
        assert await call(container, pid, "evaluate", expression=drawn) == [255, 0, 0, 255]
        info = (await api.get(f"/profiles/{pid}")).json()["isolation_effective"]
        assert info["cpu_affinity"].startswith("NATIVE")
        ud = str(container.profiles.paths(pid).user_data)
        main = next(p for p in psutil.process_iter(["cmdline"]) if any(ud in a for a in p.info["cmdline"] or [])
                    and not any(a.startswith("--type=") for a in p.info["cmdline"]))  # fmt: skip
        procs = [main, *main.children(recursive=True)]  # the browser, its zygotes, GPU and network, renderers
        cpus = set(main.cpu_affinity())
        assert len(cpus) == held and len(procs) > 2 and all(set(p.cpu_affinity()) == cpus for p in procs)
        if hasattr(os, "sched_getaffinity"):  # Linux: every thread too, SwiftShader's workers included
            threads = {t.id for p in procs for t in p.threads()}
            assert {frozenset(cpus)} == {a for t in threads if (a := _thread_cpus(t)) is not None}
    finally:
        await api.post(f"/profiles/{pid}/stop")


async def test_environment_is_observed_by_the_page(api, container, lab):
    await lab.start_ip_echo()
    pid = await start(api, {"name": "env", "template_id": "android-chrome-phone",
                            "environment": None, "permissions": {"geolocation": "granted"}})
    env = (await api.get(f"/profiles/{pid}")).json()["environment"]
    env.update(timezone="America/Sao_Paulo", languages=["pt-BR", "pt"], hardware_concurrency=3,
               geolocation={"latitude": -23.55, "longitude": -46.63})
    await api.post(f"/profiles/{pid}/stop")
    await api.patch(f"/profiles/{pid}", json={"environment": env})
    await api.post(f"/profiles/{pid}/start", params={"wait": True})
    rep = (await api.post(f"/profiles/{pid}/diagnostics")).json()
    raw, analysis = rep["raw"], rep["analysis"]
    assert analysis["mismatches"] == [], analysis
    assert raw["intl"]["timeZone"] == "America/Sao_Paulo"
    assert raw["navigator"]["languages"] == ["pt-BR", "pt"]
    assert raw["navigator"]["userAgentData"]["mobile"] is True
    assert raw["screen"]["width"] == 412 and raw["input"]["touchEvents"] is True
    assert raw["http_headers"]["sec-ch-ua-mobile"] == "?1"
    assert raw["http_headers"]["accept-language"].startswith("pt-BR")
    assert all(analysis["consistency"].values()), analysis["consistency"]
    # geolocation needs a secure context; http://127.0.0.1 is one
    assert (await call(container, pid, "navigate", url="http://{}:{}/".format(*lab.endpoints["http_ip_echo"])))["ok"]
    geo = await call(container, pid, "evaluate", expression=(
        "new Promise(r => navigator.geolocation.getCurrentPosition(p => r([p.coords.latitude, p.coords.longitude]),"
        " e => r(String(e.message))))"))
    assert geo == [-23.55, -46.63]


async def test_proxy_mode_routes_through_upstream_and_fails_closed(api, container, lab):
    await allow_local_destinations(api)  # the lab's echo is on loopback
    await lab.start_ip_echo()
    await lab.start_socks5()
    await lab.start_stun()
    sh, sp = lab.endpoints["socks5"]
    net = (await api.post("/networks", json={"name": "lab", "kind": "socks5",
                                             "proxy": {"host": sh, "port": sp}})).json()
    pid = await start(api, {"name": "proxied", "network_id": net["id"], "environment": UNLOCATED})
    rt = (await api.get(f"/profiles/{pid}/runtime")).json()
    assert rt["gateway"]["upstream"]["kind"] == "socks5"
    target = "{}:{}".format(*lab.endpoints["http_ip_echo"])
    assert (await call(container, pid, "navigate", url=f"http://{target}/"))["ok"]
    assert target in lab.stats.tcp_connects  # the page load went through the upstream proxy
    stun = "{}:{}".format(*lab.endpoints["stun"])
    rep = (await api.post(f"/profiles/{pid}/diagnostics", params={"stun": stun})).json()
    # The proxy relays no UDP: Chrome's own policy on the placeholder network, nothing reaches STUN
    cands = rep["raw"]["webrtc"]["candidates"]
    assert not [c for c in cands if c["type"] != "host" or not str(c.get("address", "")).endswith(".local")], cands
    assert lab.stats.stun_from == []
    await lab.stop()  # upstream gone: no silent direct fallback
    # a destination never visited needs a new CONNECT (an open keep-alive tunnel could still serve the old one)
    res = await call(container, pid, "navigate", url="http://127.0.0.2:9/")
    assert res["ok"] is False and "ERR_" in res["error"], res


async def test_diagnostics_see_exit_ipv6_and_dns_through_the_profile_network(api, container, lab, tmp_path):
    """The page's own requests go through the profile's proxy (only the page itself bypasses it): the exit IP,
    IPv6 and the DNS beacon are what a site sees; the timezone is compared with that exit. Endpoints and the STUN
    server come from Settings → Diagnostics."""
    from tests.network.test_network_check import make_mmdb

    await allow_local_destinations(api)  # the lab's endpoints are on loopback
    await lab.start_socks5()
    await lab.start_dns()
    await lab.start_ip_echo()
    await lab.start_ip_echo(ipv6=True)
    await lab.start_stun()
    beacon = await lab.start_dns_beacon()
    stun = "{}:{}".format(*lab.endpoints["stun"])
    r = await api.put("/settings/diagnostics", json={
        "ip_echo_url": "http://{}:{}/".format(*lab.endpoints["http_ip_echo"]),
        "ip6_echo_url": "http://[{}]:{}/".format(*lab.endpoints["http_ip_echo_v6"]),
        "dns_beacon_url": beacon, "geoip_db": str(make_mmdb(tmp_path / "geo.mmdb")), "stun_server": stun})
    assert r.status_code == 200, r.text
    sh, sp = lab.endpoints["socks5"]
    net = (await api.post("/networks", json={"name": "lab", "kind": "socks5", "proxy": {"host": sh, "port": sp},
                          "expected_exit_ipv4": "127.0.0.1", "expected_exit_ipv6": "::1"},
                          params={"check": True})).json()
    assert net["last_test"]["summary"]["ip"] == "127.0.0.1"
    env = {"timezone": "Europe/Berlin", "webrtc_policy": "default_public_interface_only",  # WebRTC UDP relayed
           "follow_exit": False}  # the zone stays Berlin: the mismatch is what this test checks
    pid = await start(api, {"name": "leaks", "network_id": net["id"], "environment": env})
    before = len(lab.stats.tcp_connects)
    rep = (await api.post(f"/profiles/{pid}/diagnostics")).json()
    n = rep["analysis"]["network"]
    assert (n["egress_ip"]["observed"], n["egress_ip"]["result"]) == ("127.0.0.1", "match"), n
    assert (n["egress_ipv6"]["observed"], n["egress_ipv6"]["result"]) == ("::1", "match"), n
    name = n["dns"]["name"]
    assert name.startswith("lds-") and (name, "127.0.0.1") in lab.stats.dns_from  # the proxy's resolver asked
    assert (n["dns"]["observed"], n["dns"]["result"]) == ([{"ip": "127.0.0.1", "country_code": "PE"}], "match"), n
    proxied = set(lab.stats.tcp_connects[before:])
    assert {"{}:{}".format(*lab.endpoints["http_ip_echo"]), "::1:{}".format(lab.endpoints["http_ip_echo_v6"][1]),
            "{}:{}".format(name, lab.endpoints["dns_beacon"][1])} <= proxied, proxied
    # the exit is "in Lima" (test database), the page's timezone is Berlin
    tz = n["timezone_vs_egress"]
    assert (tz["expected"], tz["observed"], tz["result"]) == ("America/Lima", "Europe/Berlin", "mismatch"), tz
    assert rep["analysis"]["network_mismatches"] == ["timezone_vs_egress"]
    assert rep["raw"]["webrtc"]["stun"] == stun  # the STUN server saved in Settings → Diagnostics


async def test_a_profile_without_a_zone_takes_the_exit_timezone_at_start(api, container, lab, tmp_path):
    """A profile without a zone of its own: pages see the zone the network check located the exit in (here
    "Lima", the test database), applied at start like an explicit zone, and diagnostics compare it by name."""
    from tests.network.test_network_check import make_mmdb

    await lab.start_socks5()
    await lab.start_ip_echo()
    r = await api.put("/settings/diagnostics", json={
        "ip_echo_url": "http://{}:{}/".format(*lab.endpoints["http_ip_echo"]),
        "geoip_db": str(make_mmdb(tmp_path / "geo.mmdb"))})  # fmt: skip
    assert r.status_code == 200, r.text
    sh, sp = lab.endpoints["socks5"]
    net = (await api.post("/networks", json={"name": "lab", "kind": "socks5", "proxy": {"host": sh, "port": sp}},
                          params={"check": True})).json()  # fmt: skip
    assert net["last_test"]["summary"]["timezone"] == "America/Lima"
    pid = await start(api, {"name": "exit-zone", "network_id": net["id"]})
    assert "timezone" not in (await api.get(f"/profiles/{pid}")).json()["environment"]  # nothing copied
    zone = await call(container, pid, "evaluate", expression="Intl.DateTimeFormat().resolvedOptions().timeZone")
    assert zone == "America/Lima"
    rep = (await api.post(f"/profiles/{pid}/diagnostics")).json()
    tz = rep["analysis"]["network"]["timezone_vs_egress"]
    assert (tz["expected"], tz["observed"], tz["result"]) == ("America/Lima", "America/Lima", "match"), tz


PLACE = """JSON.stringify([navigator.languages, navigator.language, Intl.DateTimeFormat().resolvedOptions().locale,
  Intl.DateTimeFormat().resolvedOptions().timeZone, new Intl.NumberFormat().format(1234.5)])"""


async def test_everything_a_page_ties_to_a_place_follows_the_exit(api, container, lab, tmp_path):
    """follow_exit, the default: the exit country's (Peru: "Lima" in the test database) time zone,
    languages, Intl locale and number format at start, whatever the profile's own fields say; with follow_exit off the
    profile's apply."""
    from tests.network.test_network_check import make_mmdb

    await lab.start_socks5()
    await lab.start_ip_echo()
    r = await api.put("/settings/diagnostics", json={
        "ip_echo_url": "http://{}:{}/".format(*lab.endpoints["http_ip_echo"]),
        "geoip_db": str(make_mmdb(tmp_path / "geo.mmdb"))})  # fmt: skip
    assert r.status_code == 200, r.text
    sh, sp = lab.endpoints["socks5"]
    net = (await api.post("/networks", json={"name": "lab", "kind": "socks5", "proxy": {"host": sh, "port": sp}},
                          params={"check": True})).json()  # fmt: skip
    assert net["last_test"]["summary"]["country_code"] == "PE"
    own = {"languages": ["ja-JP", "ja"], "locale": "ja-JP", "timezone": "Asia/Tokyo"}
    pid = await start(api, {"name": "follows", "network_id": net["id"], "environment": own})
    langs, lang, locale, zone, number = json.loads(await call(container, pid, "evaluate", expression=PLACE))
    # Chrome's own list of its es-419 UI (IDS_ACCEPT_LANGUAGES), as Chrome set up in Peru starts
    assert (langs, lang, locale, zone) == (["es-419", "es"], "es-419", "es-419", "America/Lima")
    assert number == "1,234.5"  # es-419's grouping and decimal marks (Chrome's UI locale for es-PE)
    report = (await api.post(f"/profiles/{pid}/validate")).json()
    assert any(i["code"] == "place_from_network" and "PE" in i["message"] for i in report["issues"]), report
    off = await start(api, {"name": "own", "network_id": net["id"], "environment": {**own, "follow_exit": False}})
    langs, _lang, locale, zone, _n = json.loads(await call(container, off, "evaluate", expression=PLACE))
    assert (langs, locale, zone) == (["ja-JP", "ja"], "ja-JP", "Asia/Tokyo")


async def test_tracker_block_lists_are_applied_in_the_gateway(api, container, lab):
    await allow_local_destinations(api)  # localhost: the lab
    await lab.start_ip_echo()
    await lab.start_socks5()
    r = await api.post("/networks/blocklists", files={"file": ("hosts", b"0.0.0.0 tracker.lds.test\n")})
    assert r.status_code == 201, r.text
    sh, sp = lab.endpoints["socks5"]
    net = (await api.post("/networks", json={"name": "lab", "kind": "socks5",
                                             "proxy": {"host": sh, "port": sp}})).json()
    pid = await start(api, {"name": "blocking", "network_id": net["id"], "environment": UNLOCATED})  # blocks by default
    port = lab.endpoints["http_ip_echo"][1]
    res = await call(container, pid, "navigate", url=f"http://pixel.tracker.lds.test:{port}/")
    assert res["ok"] is False and "ERR_" in res["error"], res
    assert not [t for t in lab.stats.tcp_connects if "tracker.lds.test" in t]  # it never reached the proxy
    assert (await call(container, pid, "navigate", url=f"http://localhost:{port}/"))["ok"]
    gw = (await api.get(f"/profiles/{pid}/runtime")).json()["gateway"]
    assert gw["blocked"] >= 1 and gw["blocklist_domains"] == 1, gw


async def test_quic_never_goes_around_the_proxy(api, container, lab, monkeypatch):
    """Chromium is told to speak QUIC to one origin; a UDP socket there counts what arrives."""
    from lds.runtime.browser import emulation

    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", 0))
    udp.setblocking(False)
    port = udp.getsockname()[1]
    flags = emulation.chromium_flags
    monkeypatch.setattr(emulation, "chromium_flags",
                        lambda env, features=(): [*flags(env, features), f"--origin-to-force-quic-on=127.0.0.1:{port}"])

    def datagrams():
        n = 0
        while True:
            try:
                udp.recv(65536)
            except BlockingIOError:
                return n
            n += 1

    async def visit(body):
        pid = await start(api, body)
        await call(container, pid, "navigate", url=f"https://127.0.0.1:{port}/", timeout=5)
        await api.post(f"/profiles/{pid}/stop")
        return datagrams()

    try:
        on = dict(UNLOCATED)  # a new profile leaves QUIC to Chromium
        assert await visit({"name": "direct", "environment": on}) > 0  # control: without a proxy the origin is tried over QUIC
        assert await visit({"name": "no quic", "environment": {"quic": False}}) == 0  # --disable-quic
        await lab.start_socks5()
        await allow_local_destinations(api)  # the QUIC origin is on loopback
        sh, sp = lab.endpoints["socks5"]
        net = (await api.post("/networks", json={"name": "lab", "kind": "socks5",
                                                 "proxy": {"host": sh, "port": sp}})).json()
        assert await visit({"name": "proxied", "network_id": net["id"], "environment": on}) == 0  # TCP through the proxy
        assert f"127.0.0.1:{port}" in lab.stats.tcp_connects
    finally:
        udp.close()


async def test_direct_profile_shows_webrtc_candidates_from_stun(api, container, lab):
    await lab.start_stun()
    pid = await start(api, {"name": "direct", "environment": {"webrtc_policy": "default"}})
    stun = "{}:{}".format(*lab.endpoints["stun"])
    rep = (await api.post(f"/profiles/{pid}/diagnostics", params={"stun": stun})).json()
    assert rep["analysis"]["webrtc"]["udp_candidates"] >= 1


async def test_background_networking_switches_and_sensor_block_reach_the_browser(api, container, lab):

    await lab.start_ip_echo()  # sensors need a secure context; http://127.0.0.1 is one
    origin = "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])
    quiet = await start(api, {"name": "quiet"})  # a new profile: background requests off, sensors blocked
    off = {"disable_background_networking": False, "block_sensors": False}
    plain = await start(api, {"name": "plain", "environment": off})
    state = "navigator.permissions.query({name: 'accelerometer'}).then(s => s.state)"
    sensor = ("new Promise(r => { const s = new Accelerometer(); s.onerror = e => r(e.error.name);"
              " s.onreading = () => r('reading'); s.start(); })")
    seen = {}
    for pid in (quiet, plain):
        status = await call(container, pid, "status")
        # headed (LDS's Xvfb) Chromium rewrites its process title: one space-joined string instead of NUL-separated
        argv = set(" ".join(psutil.Process(status["browser_pid"]).cmdline()).split())
        # a content setting written before launch, no DevTools (Browser.setPermission is gone)
        prefs = json.loads((container.profiles.paths(pid).user_data / "Default" / "Preferences").read_text())
        sensors = prefs["profile"]["content_settings"]["exceptions"]["sensors"]
        assert sensors.get("*,*", {}).get("setting") == (2 if pid == quiet else None), sensors
        assert (await call(container, pid, "navigate", url=origin))["ok"]
        seen[pid] = ({"--disable-background-networking", "--disable-component-update"} <= argv,
                     await call(container, pid, "evaluate", expression=state),
                     await call(container, pid, "evaluate", expression=sensor))
    assert seen[quiet] == (True, "denied", "NotAllowedError"), seen
    assert seen[plain][:2] == (False, "granted") and seen[plain][2] != "NotAllowedError", seen


async def test_crash_is_detected_and_leaves_no_orphans(api, container):
    pid = await start(api, {"name": "crashy"})
    rt = (await api.get(f"/profiles/{pid}/runtime")).json()
    xvfb = [c for c in psutil.Process(rt["host_pid"]).children() if c.name() == "Xvfb"]  # no display: LDS's own
    assert bool(xvfb) == bool(rt["xvfb"]), rt
    psutil.Process(rt["host_pid"]).kill()  # SIGKILL; TerminateProcess on Windows
    for _ in range(100):
        p = (await api.get(f"/profiles/{pid}")).json()
        if p["status"] == "CRASHED":
            break
        await asyncio.sleep(0.1)
    assert p["status"] == "CRASHED"
    for _ in range(50):
        if not psutil.pid_exists(rt["browser_pid"]) or psutil.Process(rt["browser_pid"]).status() == "zombie":
            break
        await asyncio.sleep(0.1)
    else:
        pytest.fail("Chromium outlived its runtime host")
    assert not still_running(xvfb, 5), "the virtual display outlived its runtime host"
    assert (await api.post(f"/profiles/{pid}/start", params={"wait": True})).json()["status"] == "RUNNING"


async def test_runtime_survives_server_restart_and_is_adopted(settings):
    first = Container(settings)
    await first.start()
    from lds.schemas.profile import ProfileCreate

    p = await first.profiles.create(ProfileCreate(name="survivor"))
    await first.browsers.request_start(p.id, wait=True)
    host_pid = (await first.browsers.runtime_status(p.id))["host_pid"]
    await first.stop()  # server stops, runtime keeps running
    assert psutil.pid_exists(host_pid)
    second = Container(settings)
    await second.start()
    try:
        assert (await second.profiles.get(p.id)).status == "RUNNING"
        assert (await second.browsers.runtime_status(p.id))["host_pid"] == host_pid
        stopped = await second.browsers.stop(p.id)
        assert stopped.status == "STOPPED"
    finally:
        await second.stop()


async def test_fake_microphone_plays_a_wav_file(api, container, tmp_path, lab):
    import shutil
    import subprocess

    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg missing")
    wav = tmp_path / "tone.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(wav)],
                   check=True)
    pid = await start(api, {"name": "mic", "media": {"microphone": "fake_file", "microphone_file": str(wav)},
                            "permissions": {"microphone": "granted"}})
    await lab.start_ip_echo()  # getUserMedia needs a secure context; http://127.0.0.1 is one
    assert (await call(container, pid, "navigate", url="http://{}:{}/".format(*lab.endpoints["http_ip_echo"])))["ok"]
    label = await call(container, pid, "evaluate", expression=(
        "navigator.mediaDevices.getUserMedia({audio: true}).then(s => {const t = s.getAudioTracks()[0];"
        " const l = t.label; t.stop(); return l;})"))
    assert label  # Chromium's fake audio input, fed from the WAV file
    r = await api.post("/profiles", json={"name": "bad mic", "media": {"microphone": "fake_file"}})
    assert r.status_code == 422


async def test_a_proxy_profile_cannot_reach_this_hosts_loopback(api, container, lab):
    """With the default settings the gateway refuses the lab's loopback echo (the page gets an error, the proxy
    sees nothing), while LDS's own diagnostics page, reached through the same gateway, still loads."""
    await lab.start_ip_echo()
    await lab.start_socks5()
    sh, sp = lab.endpoints["socks5"]
    net = (await api.post("/networks", json={"name": "lab", "kind": "socks5",
                                             "proxy": {"host": sh, "port": sp}})).json()  # fmt: skip
    pid = await start(api, {"name": "no loopback", "network_id": net["id"], "environment": UNLOCATED})
    target = "{}:{}".format(*lab.endpoints["http_ip_echo"])
    for url in (f"http://{target}/", f"http://localhost:{lab.endpoints['http_ip_echo'][1]}/"):
        res = await call(container, pid, "navigate", url=url)
        assert res["ok"] is False and "ERR_" in res["error"], (url, res)
    assert not [c for c in lab.stats.tcp_connects if c.endswith(f":{lab.endpoints['http_ip_echo'][1]}")]
    rep = (await api.post(f"/profiles/{pid}/diagnostics")).json()
    assert rep["raw"]["navigator"]["userAgent"]  # the LDS page (local_bypass) still loads through the gateway
    gw = (await api.get(f"/profiles/{pid}/runtime")).json()["gateway"]
    assert gw["blocked_local"] >= 2 and gw["block_local"] is True, gw


NETLOG_DNS = ("DNS_TRANSACTION", "HOST_RESOLVER_DNS_TASK", "HOST_RESOLVER_SYSTEM_TASK", "HOST_RESOLVER_MANAGER_JOB")


def _dns_events(path):
    """Names of the resolver events in a Chromium NetLog: a DNS-over-HTTPS or port-53 lookup from this host."""
    text = path.read_text()
    for tail in ("", "]}", "}]}"):  # a log that was not finished (killed browser)
        try:
            log = json.loads(text.rstrip().rstrip(",") + tail)
            break
        except ValueError:
            continue
    else:
        raise AssertionError(f"unreadable NetLog {path}")
    names = {v: k for k, v in log["constants"]["logEventTypes"].items()}
    seen = {names.get(e["type"], "") for e in log.get("events", [])}
    return sorted(n for n in seen if n.startswith(NETLOG_DNS))


async def test_proxy_profiles_send_no_doh_and_no_dns_around_the_proxy(api, container, lab, monkeypatch, tmp_path):
    """Chromium sends DNS-over-HTTPS around a proxy (LOAD_BYPASS_PROXY) and resolves WebRTC names itself; a proxy
    profile in process isolation gets Local State dns_over_https.mode=off and --host-resolver-rules, so its NetLog
    shows no DoH and no port-53 lookup, although its Local State asked for DoH. The same page in a profile without a
    network does both: the check works."""
    from lds.runtime.browser import emulation

    await lab.start_dns()
    await lab.start_socks5()
    await lab.start_ip_echo()
    doh = "https://127.0.0.1:{}/dns-query".format(lab.endpoints["doh"][1])
    # WebRTC names of the proxy profile resolve through the proxy at the lab's resolver, not a public one
    resolver = "{}:{}".format(*lab.endpoints["dns_tcp"])
    assert (await api.put("/networks/settings", json={"stun_fallback_resolvers": [resolver]})).status_code == 200
    flags = emulation.chromium_flags
    logs = iter(tmp_path / f"net{i}.json" for i in range(2))
    current = []

    def with_netlog(env, features=()):
        current.append(next(logs))
        return [*flags(env, features), f"--log-net-log={current[-1]}"]

    monkeypatch.setattr(emulation, "chromium_flags", with_netlog)
    sh, sp = lab.endpoints["socks5"]
    net = (await api.post("/networks", json={"name": "lab", "kind": "socks5",
                                             "proxy": {"host": sh, "port": sp}})).json()  # fmt: skip
    page = """new Promise(async (done) => {
      const pc = new RTCPeerConnection({iceServers: [{urls: 'stun:stun-probe.lds.test:3478'},
        {urls: 'turn:turn-probe.lds.test:3478?transport=tcp', username: 'u', credential: 'p'}]});
      pc.createDataChannel('x'); await pc.setLocalDescription(await pc.createOffer());
      try { await fetch('http://name-probe.lds.test:9/', {mode: 'no-cors'}); } catch (e) {}
      setTimeout(() => { pc.close(); done(true); }, 4000);
    })"""
    events = {}
    for name, body in (("direct", {}), ("proxy", {"network_id": net["id"]})):
        env = {"webrtc_policy": "default_public_interface_only", **UNLOCATED}  # WebRTC on: a new profile has it off
        p = (await api.post("/profiles", json={"name": name, "environment": env, **body})).json()
        ud = container.profiles.paths(p["id"]).user_data
        ud.mkdir(parents=True, exist_ok=True)
        (ud / "Local State").write_text(json.dumps({"dns_over_https": {"mode": "secure", "templates": doh}}))
        assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
        target = "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])
        await call(container, p["id"], "navigate", url=target)
        await call(container, p["id"], "evaluate", expression=page)
        await api.post(f"/profiles/{p['id']}/stop")
        events[name] = _dns_events(current[-1])
        if name == "proxy":
            state = json.loads((ud / "Local State").read_text())["dns_over_https"]
            assert state["mode"] == "off", state
    assert events["direct"], "the NetLog check sees no lookup at all: it would prove nothing"
    assert events["proxy"] == [], events
    # beyond DNS: TURN over TCP connected through the proxy, by name (the proxy resolved it), never from here
    assert "turn-probe.lds.test:3478" in lab.stats.tcp_connects, lab.stats.tcp_connects
