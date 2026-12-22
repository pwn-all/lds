"""LDS-patched Chromium (native/chromium): the browser itself reports the profile's values, in pages,
workers and HTTP headers, with no DevTools emulation command sent for them.

Needs a build installed by native/chromium/build.sh; set LDS_NATIVE_CHROME to its `chrome` (default
/opt/lds-chromium-159.0.8154.112/chrome). Runs as a regular user (sandbox).
"""

import os
from pathlib import Path

import psutil
import pytest

from lds.runtime import control
from lds.runtime.browser.discovery import lds_patch_info
from lds.runtime.host import network_service_switches
from tests.conftest import NATIVE_CHROME, allow_local_destinations, chromium_or_skip

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))


def build_features():
    """The features LDS uses: none when lds-build.json does not name this binary's SHA-256."""
    return set((lds_patch_info(NATIVE) or {}).get("features", [])) if NATIVE.is_file() else set()


pytestmark = [pytest.mark.chromium,
              pytest.mark.skipif(not build_features(),
                                 reason="no LDS-patched Chromium whose lds-build.json matches the binary")]


@pytest.fixture
def settings(settings):
    settings.chromium_path = NATIVE
    return settings


WORKER_PROBE = """new Promise(resolve => {
  const src = `onmessage = async () => postMessage({hc: navigator.hardwareConcurrency, dm: navigator.deviceMemory,
     tz: Intl.DateTimeFormat().resolvedOptions().timeZone, platform: navigator.userAgentData.platform,
     navPlatform: navigator.platform,
     model: (await navigator.userAgentData.getHighEntropyValues(['model'])).model})`;
  const w = new Worker(URL.createObjectURL(new Blob([src], {type: 'text/javascript'})));
  w.onmessage = e => resolve(e.data); w.postMessage(0);
})"""


async def test_native_parameters_reach_pages_workers_and_headers(api, container, lab):
    chromium_or_skip()
    builds = {b["path"]: b for b in (await api.get("/browser-builds")).json()}
    build = builds[str(NATIVE.resolve())]
    assert build["lds_patch"] and build["major"] >= 157
    await lab.start_ip_echo()
    # SwiftShader's bucket on every host: a Windows identity's masked WebGL has none for another OS's GPU
    env = {"timezone": "Asia/Tokyo", "platform": "Win32", "hardware_concurrency": 3, "device_memory": 4, "color_depth": 30,
           "webgl": "swiftshader",
           "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/{major}.0.0.0 Safari/537.36",
           # explicit lists pass as they are (the build's own: test_client_hints_without_brands_...)
           "client_hints": {"brands": [{"brand": "Chromium", "version": "{major}"}],
                            "full_version_list": [{"brand": "Chromium", "version": "{full}"}],
                            "platform": "Windows", "platform_version": "15.0.0", "model": "", "mobile": False,
                            "architecture": "x86", "bitness": "64"}}
    p = (await api.post("/profiles", json={"name": "native", "environment": env,
                                           "browser_build_id": build["id"]})).json()
    assert p["compatibility"]["params"]["device_memory"] == "EMULATED (LDS patch)"  # a reported value
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    rt = (await api.get(f"/profiles/{p['id']}/runtime")).json()
    assert rt["emulation"]["mode"] == "native" and rt["emulation"]["applied"] == {}  # no DevTools emulation at all
    applied = rt["emulation"]["applied"]
    for method in ("Emulation.setUserAgentOverride", "Emulation.setTimezoneOverride",
                   "Emulation.setHardwareConcurrencyOverride"):
        assert method not in applied, applied  # the browser does it itself
    rep = (await api.post(f"/profiles/{p['id']}/diagnostics")).json()
    raw, analysis = rep["raw"], rep["analysis"]
    assert analysis["mismatches"] == [], analysis
    assert raw["navigator"]["hardwareConcurrency"] == 3 and raw["navigator"]["deviceMemory"] == 4
    assert raw["screen"]["colorDepth"] == 30 and raw["intl"]["timeZone"] == "Asia/Tokyo"
    assert raw["navigator"]["platform"] == "Win32"
    uad = raw["navigator"]["userAgentData"]
    assert uad["platform"] == "Windows" and uad["highEntropy"]["platformVersion"] == "15.0.0"
    assert uad["brands"] == [{"brand": "Chromium", "version": str(build["major"])}]
    assert raw["http_headers"]["sec-ch-ua-platform"] == '"Windows"'
    sock = container.browsers.socket_path(p["id"])
    assert (await control.call(sock, "navigate", {"url": "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])}))["ok"]
    worker = await control.call(sock, "evaluate", {"expression": WORKER_PROBE})
    assert worker == {"hc": 3, "dm": 4, "tz": "Asia/Tokyo", "platform": "Windows", "navPlatform": "Win32",
                      "model": ""}, worker
    modified, hour = await control.call(sock, "evaluate", {"expression": LAST_MODIFIED})
    assert modified.split(" ")[1][:2] == hour, (modified, hour)  # 0091: the profile's zone (ICU's), every OS
    await api.post(f"/profiles/{p['id']}/stop")


# document.lastModified (now, without a Last-Modified header) and the hour in the profile's zone
LAST_MODIFIED = """[document.lastModified, new Intl.DateTimeFormat('en-US', {timeZone: 'Asia/Tokyo', hour: '2-digit',
  hourCycle: 'h23'}).format(new Date())]"""
UI_LANGUAGE = """(() => { const i = document.createElement('input'); i.required = true;
  return [i.validationMessage, Intl.DateTimeFormat().resolvedOptions().locale]; })()"""


async def test_the_ui_language_is_the_profiles_on_every_host(api, container, lab):
    """The browser's UI language (form validation messages) is the profile's locale: LANGUAGE on Linux, --lang on
    Windows, and on macOS mac-0008 (language-1: Cocoa's preferred localization, this Mac's language, overrode --lang)."""
    chromium_or_skip()
    build = {b["path"]: b for b in (await api.get("/browser-builds")).json()}[str(NATIVE.resolve())]
    await lab.start_ip_echo()
    env = {"languages": ["ru-RU", "ru"], "locale": "ru", "follow_exit": False}
    p = (await api.post("/profiles", json={"name": "ui ru", "environment": env, "browser_build_id": build["id"]})).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    try:
        sock = container.browsers.socket_path(p["id"])
        assert (await control.call(sock, "navigate", {"url": "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])}))["ok"]
        message, locale = await control.call(sock, "evaluate", {"expression": UI_LANGUAGE})
        assert locale == "ru" and any("а" <= ch <= "я" for ch in message.lower()), (message, locale)  # Cyrillic
    finally:
        await api.post(f"/profiles/{p['id']}/stop")


UA_FULL_VERSION = "navigator.userAgentData.getHighEntropyValues(['uaFullVersion']).then(v => v.uaFullVersion)"


async def client_hints_run(api, container, lab, client_hints):
    """(build, diagnostics raw, uaFullVersion) of a Windows profile with these Client Hints on a ch_build_grease build."""
    chromium_or_skip()
    if "ch_build_grease" not in build_features():
        pytest.skip("this build lacks ch_build_grease: LDS then passes no Client Hints for a profile without brands")
    build = {b["path"]: b for b in (await api.get("/browser-builds")).json()}[str(NATIVE.resolve())]
    # SwiftShader: the Windows software bucket (LDS refuses a Windows identity on a Linux GPU without a bucket)
    env = {"webgl": "swiftshader",
           "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/{major}.0.0.0 Safari/537.36",
           "client_hints": {"platform": "Windows", "platform_version": "15.0.0", "architecture": "x86", "bitness": "64",
                            **client_hints}}
    p = (await api.post("/profiles", json={"name": "brands", "environment": env, "browser_build_id": build["id"]})).json()
    assert p["compatibility"]["params"]["client_hints"] == "NATIVE (LDS patch)"
    assert "ch_grease_wrong_for_major" not in str(p["validation"]["issues"])
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    raw = (await api.post(f"/profiles/{p['id']}/diagnostics")).json()["raw"]
    sock = container.browsers.socket_path(p["id"])
    await lab.start_ip_echo()  # a page on loopback: a secure context, where navigator.userAgentData exists
    assert (await control.call(sock, "navigate", {"url": "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])}))["ok"]
    full = await control.call(sock, "evaluate", {"expression": UA_FULL_VERSION})
    await api.post(f"/profiles/{p['id']}/stop")
    return build, raw, full


async def test_client_hints_without_brands_send_the_builds_own_list(api, container, lab):
    """No brand list in the profile: patch 0001 sends the build's own, with the GREASE entry the build's major
    itself sends (157: "Not-A.Brand";v="99", 158: "Not.A/Brand";v="24"), in the header and in navigator.userAgentData
    alike, and as full version the one most Windows Chrome of that major runs (ua_hints-1), else the build's."""
    from lds.services import chrome_releases
    from lds.services.chrome_ranges import grease_brand

    build, raw, full_version = await client_hints_run(api, container, lab, {})
    grease, version = grease_brand(build["major"])
    served = chrome_releases.most_served(build["major"], chrome_releases.platform_key("Windows", "x86", "64"))
    want = served or build["version"]
    uad = raw["navigator"]["userAgentData"]
    assert {(b["brand"], b["version"]) for b in uad["brands"]} == {("Chromium", str(build["major"])), (grease, version)}
    full = {(b["brand"], b["version"]) for b in uad["highEntropy"]["fullVersionList"]}
    assert full == {("Chromium", want), (grease, f"{version}.0.0.0")}, full
    header = ", ".join(f'"{b["brand"]}";v="{b["version"]}"' for b in uad["brands"])
    assert raw["http_headers"]["sec-ch-ua"] == header and uad["platform"] == "Windows"
    assert full_version == want, full_version


async def test_client_hints_with_empty_brand_lists_send_no_brands(api, container, lab):
    """Explicitly empty lists (Device Lab's foreign-engine identities) stay empty; only a list left
    out is the build's own."""
    _build, raw, full_version = await client_hints_run(api, container, lab, {"brands": [], "full_version_list": []})
    uad = raw["navigator"]["userAgentData"]
    assert uad["brands"] == [] and uad["highEntropy"]["fullVersionList"] == [], uad
    assert full_version == "" and uad["platform"] == "Windows", full_version


async def udp_profile(api, lab, *, proxy_udp: bool, stun_host: str | None = None):
    await allow_local_destinations(api)  # the lab's STUN server is on loopback
    await lab.start_socks5(udp=proxy_udp)
    await lab.start_stun()
    sh, sp = lab.endpoints["socks5"]
    net = (await api.post("/networks", json={"name": "socks udp", "kind": "socks5", "proxy": {
        "host": sh, "port": sp, "udp_associate": True}})).json()["id"]
    # "default" would offer this machine's addresses as host candidates: LDS narrows it in proxy mode
    p = (await api.post("/profiles", json={"name": "webrtc via proxy", "network_id": net,
                                           "environment": {"webrtc_policy": "default", "follow_exit": False}})).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    # the run started, so the network service carries the browser's relay port (the runtime host checked it)
    pid = (await api.get(f"/profiles/{p['id']}/runtime")).json()["browser_pid"]
    relay_switch = next(a for a in " ".join(psutil.Process(pid).cmdline()).split() if a.startswith("--lds-udp-relay="))
    assert relay_switch in (network_service_switches(pid) or []), relay_switch
    stun = "{}:{}".format(stun_host or lab.endpoints["stun"][0], lab.endpoints["stun"][1])
    rep = (await api.post(f"/profiles/{p['id']}/diagnostics", params={"stun": stun})).json()
    relay = (await api.get(f"/profiles/{p['id']}/runtime")).json()["udp_relay"]
    await api.post(f"/profiles/{p['id']}/stop")
    return rep["raw"]["webrtc"]["candidates"], relay


async def test_webrtc_udp_goes_through_the_socks5_proxy_in_proxy_mode(api, lab):
    chromium_or_skip()
    cands, relay = await udp_profile(api, lab, proxy_udp=True)
    srflx = [c for c in cands if c["type"] == "srflx"]
    assert srflx and srflx[0]["protocol"] == "udp", cands
    host = [c for c in cands if c["type"] == "host"]
    if "webrtc_mdns_host" in build_features():  # 0003's placeholder network under Chrome's own policy
        assert len(host) == 1 and host[0]["address"].endswith(".local"), cands  # Chrome's one mDNS host candidate
        assert all(c.get("relatedAddress") in (None, "", "0.0.0.0") for c in srflx), cands
    else:
        assert not host, cands  # no address of this machine is offered
    # every STUN request reached the server from a SOCKS5 UDP relay of the proxy, none directly
    assert lab.stats.stun_from and all(port in lab.stats.udp_relay_ports for _, port in lab.stats.stun_from)
    assert relay["opened"] >= 1 and relay["datagrams_down"] >= 1 and relay["refused"] == 0


async def test_webrtc_udp_without_proxy_support_does_not_go_direct(api, lab):
    chromium_or_skip()
    cands, relay = await udp_profile(api, lab, proxy_udp=False)
    assert not [c for c in cands if c["type"] == "srflx"], cands
    host = [c for c in cands if c["type"] == "host"]
    if "webrtc_mdns_host" in build_features():  # Chrome's one mDNS host of 0003's placeholder network
        assert len(host) == 1 and host[0]["address"].endswith(".local"), cands  # never an address of this machine
    else:
        assert not host, cands
    assert lab.stats.stun_from == []  # nothing reached the STUN server around the proxy
    assert relay["failed"] >= 1 and relay["last_error"] == "SOCKS5: command not supported"


# Two peer connections of one page without a STUN server, as a page tests its own WebRTC: their host candidates
# only; "open" when the data channel opened, else the ICE state after 15 s. Also the offer's candidates.
LOOPBACK_PAIR = """(async () => {
  const a = new RTCPeerConnection(), b = new RTCPeerConnection(), lines = [];
  a.onicecandidate = (e) => { if (e.candidate) { lines.push(e.candidate.candidate); b.addIceCandidate(e.candidate); } };
  b.onicecandidate = (e) => { if (e.candidate) a.addIceCandidate(e.candidate); };
  const ch = a.createDataChannel('lds');
  const open = new Promise((r) => { ch.onopen = () => r('open'); });
  await a.setLocalDescription(); await b.setRemoteDescription(a.localDescription);
  await b.setLocalDescription(); await a.setRemoteDescription(b.localDescription);
  const state = await Promise.race([open, new Promise((r) => setTimeout(() => r(a.iceConnectionState), 15000))]);
  a.close(); b.close();
  return JSON.stringify({state, lines});
})()"""


async def loopback_pair(api, container, lab, profile_id):
    import json

    assert (await api.post(f"/profiles/{profile_id}/start", params={"wait": True})).json()["status"] == "RUNNING"
    try:
        sock = container.browsers.socket_path(profile_id)  # the lab's IP echo: a page on loopback, a secure context
        assert (await control.call(sock, "navigate", {"url": "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])}))[
            "ok"]  # fmt: skip
        out = await control.call(sock, "evaluate", {"expression": LOOPBACK_PAIR})
        return json.loads(out if isinstance(out, str) else out.get("result"))
    finally:
        await api.post(f"/profiles/{profile_id}/stop")


async def test_a_pages_two_peer_connections_connect_on_the_placeholder_network(api, container, lab):
    """as on a device's LAN, a page's own pair connects without STUN: the network service answers the page's
    mDNS names with the placeholder address and delivers between its own sockets on loopback (0003), through the relay
    and, with 0092, on a direct network, where the page gets Chrome's one mDNS host candidate (no interface of this
    machine) instead of none."""
    chromium_or_skip()
    features = build_features()
    if "webrtc_mdns_direct" not in features:
        pytest.skip("this build lacks 0092 (webrtc_mdns_direct)")
    await lab.start_ip_echo()
    direct = (await api.post("/profiles", json={"name": "pair direct", "environment": {"follow_exit": False}})).json()
    got = await loopback_pair(api, container, lab, direct["id"])
    hosts = [ln for ln in got["lines"] if " typ host" in ln and " udp " in ln.lower()]
    assert got["state"] == "open" and len(hosts) == 1 and ".local " in hosts[0], got
    await allow_local_destinations(api)
    await lab.start_socks5(udp=True)
    sh, sp = lab.endpoints["socks5"]
    net = (await api.post("/networks", json={"name": "pair relay", "kind": "socks5", "proxy": {
        "host": sh, "port": sp, "udp_associate": True}})).json()["id"]
    relayed = (await api.post("/profiles", json={"name": "pair relay", "network_id": net,
                                                 "environment": {"follow_exit": False}})).json()  # fmt: skip
    got = await loopback_pair(api, container, lab, relayed["id"])
    assert got["state"] == "open" and lab.stats.udp_datagrams == 0, got  # nothing of the pair went through the proxy


# One data-channel offer without servers: the offer's candidate lines and getStats' local candidates
ICE_STATS = """(async () => {
  const pc = new RTCPeerConnection(), lines = [];
  pc.onicecandidate = (e) => { if (e.candidate && e.candidate.candidate) lines.push(e.candidate.candidate); };
  pc.createDataChannel('lds');
  await pc.setLocalDescription(await pc.createOffer());
  await new Promise((r) => { const t = setTimeout(r, 10000); pc.onicegatheringstatechange = () => {
    if (pc.iceGatheringState === 'complete') { clearTimeout(t); r(); } }; });
  const local = [];
  (await pc.getStats()).forEach((s) => { if (s.type === 'local-candidate')
    local.push({type: s.candidateType, protocol: s.protocol, address: s.address, port: s.port, tcpType: s.tcpType}); });
  pc.close();
  return JSON.stringify({lines, local});
})()"""


async def test_resolve_only_lists_stock_chromes_host_candidates_in_get_stats(api, container, lab):
    """Chrome for Testing 158 under its default policy (mDNS, no capture permission) lists two host
    candidates per protocol in getStats, its IPv4 and IPv6 any-address ports', every address empty (a name), TCP's on
    port 9 (active), on a device without IPv6 too, and offers one mDNS host. LDS's placeholder network behind a proxy
    without UDP listed one per protocol (the IPv6 trial); its IPv6 port now stays and sends nothing."""
    import json

    chromium_or_skip()
    if "webrtc_placeholder_ipv6" not in build_features():
        pytest.skip("this build lacks 0117 (webrtc_placeholder_ipv6)")
    await lab.start_http_proxy()
    h, port = lab.endpoints["http_proxy"]
    net = (await api.post("/networks", json={"name": "http", "kind": "http", "proxy": {"host": h, "port": port}})).json()
    p = (await api.post("/profiles", json={"name": "t5", "network_id": net["id"],
                                           "environment": {"follow_exit": False}})).json()  # fmt: skip
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    try:
        sock = container.browsers.socket_path(p["id"])
        out = await control.call(sock, "evaluate", {"expression": ICE_STATS}, timeout=30)
        got = json.loads(out if isinstance(out, str) else out.get("result"))
        relay = (await api.get(f"/profiles/{p['id']}/runtime")).json()["udp_relay"]
    finally:
        await api.post(f"/profiles/{p['id']}/stop")
    assert relay["mode"] == "resolve_only", relay
    hosts = [ln for ln in got["lines"] if " typ host" in ln]
    assert len(got["lines"]) == 1 and len(hosts) == 1 and ".local " in hosts[0] and " udp " in hosts[0].lower(), got
    local = got["local"]
    assert all(c["type"] == "host" and c["address"] == "" for c in local), local  # never 0.0.0.0, :: or an address
    assert sorted(c["protocol"] for c in local) == ["tcp", "tcp", "udp", "udp"], local
    assert all(c["port"] == 9 and c["tcpType"] == "active" for c in local if c["protocol"] == "tcp"), local


async def test_webrtc_stun_name_is_resolved_through_the_proxy(api, container, lab):
    chromium_or_skip()
    await lab.start_dns()
    lab.dns_records["stun.lds.test"] = "127.0.0.1"  # unknown to this machine's resolver
    # the fallback resolver of Settings → Network (the lab resolver is not on port 53: no network DNS server)
    resolver = "{}:{}".format(*lab.endpoints["dns_tcp"])
    r = await api.put("/networks/settings", json={"stun_fallback_resolvers": [resolver]})
    assert r.status_code == 200, r.text
    cands, relay = await udp_profile(api, lab, proxy_udp=True, stun_host="stun.lds.test")
    assert [c for c in cands if c["type"] == "srflx"], cands
    assert "stun.lds.test" in lab.stats.dns_queries and relay["resolved"] >= 1
    assert "{}:{}".format(*lab.endpoints["dns_tcp"]) in lab.stats.tcp_connects  # DNS went through the proxy


@pytest.fixture
def xvfb():
    """A display, so the browser has real windows and tabs (headless pages are never hidden)."""
    import shutil
    import subprocess
    import time

    if shutil.which("Xvfb") is None:
        pytest.skip("Xvfb missing")
    proc = subprocess.Popen(["Xvfb", ":87", "-screen", "0", "1280x1024x24", "-nolisten", "tcp"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    old = os.environ.get("DISPLAY")
    os.environ["DISPLAY"] = ":87"
    time.sleep(1)
    yield ":87"
    proc.terminate()
    proc.wait(5)
    if old is None:
        os.environ.pop("DISPLAY", None)
    else:
        os.environ["DISPLAY"] = old


async def page_after_tab_switch(api, container, url, keep_active):
    import asyncio

    p = (await api.post("/profiles", json={"name": f"keep {keep_active}",
                                           "environment": {"keep_active": keep_active, "headless": False}})).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    sock = container.browsers.socket_path(p["id"])
    try:
        assert (await control.call(sock, "navigate", {"url": url}))["ok"]
        first = (await api.get(f"/profiles/{p['id']}/runtime")).json()["pages"][0]["id"]
        await control.call(sock, "evaluate", {"target_id": first, "expression": (
            "window.__ev = []; document.addEventListener('visibilitychange', () => __ev.push(document.visibilityState));"
            " addEventListener('blur', () => __ev.push('blur')); true")})
        await control.call(sock, "open_url", {"url": "about:blank"})  # another tab comes to the front
        await asyncio.sleep(1.5)
        applied = (await api.get(f"/profiles/{p['id']}/runtime")).json()["emulation"]["applied"]
        assert not [m for m in applied if m.startswith("Emulation.")], applied  # focus is --lds-keep-focused
        return await control.call(sock, "evaluate", {"target_id": first, "expression": (
            "({vis: document.visibilityState, focus: document.hasFocus(), ev: window.__ev})")})
    finally:
        await api.post(f"/profiles/{p['id']}/stop")


async def test_keep_active_page_stays_visible_and_focused_behind_another_tab(api, container, lab, xvfb):
    chromium_or_skip()
    if not {"keep_visible", "keep_focused"} <= build_features():
        pytest.skip("the installed build has no keep_visible and keep_focused patches")
    await lab.start_ip_echo()
    url = "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])
    plain = await page_after_tab_switch(api, container, url, keep_active=False)
    assert plain["vis"] == "hidden" and "hidden" in plain["ev"], plain  # the test can tell the difference
    kept = await page_after_tab_switch(api, container, url, keep_active=True)
    assert kept == {"vis": "visible", "focus": True, "ev": []}, kept


async def test_patched_build_plays_h264_and_aac_like_google_chrome(api):
    chromium_or_skip()
    if "proprietary_codecs" not in build_features():
        pytest.skip("the installed build has no proprietary codecs")
    p = (await api.post("/profiles", json={"name": "codecs"})).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    rep = (await api.post(f"/profiles/{p['id']}/diagnostics")).json()
    await api.post(f"/profiles/{p['id']}/stop")
    codecs = rep["raw"]["codecs"]
    assert codecs["h264"]["mse"] and codecs["aac"]["mse"] and codecs["mp3"]["canPlay"], codecs
    assert "codecs_not_chrome" not in {n["code"] for n in rep["analysis"]["realism"]["notes"]}


async def test_without_proxy_udp_the_relay_resolves_names_and_drops_every_datagram(api, container, lab, monkeypatch):
    """An HTTP proxy carries no UDP; the build's relay still runs ("resolve only"): a STUN name is resolved
    through the proxy, and even with the WebRTC pref relaxed (as an extension or a host policy could) no datagram
    leaves, because every P2P socket of the network service sends to the relay."""
    chromium_or_skip()
    if "udp_relay" not in build_features():
        pytest.skip("this build has no udp_relay feature")
    from lds.runtime.browser import emulation

    prefs = emulation.profile_prefs

    def relaxed(env, third_party_cookies):  # what an extension's chrome.privacy could set
        out = prefs(env, third_party_cookies)
        out["webrtc"] = {"ip_handling_policy": "default"}
        return out

    monkeypatch.setattr(emulation, "profile_prefs", relaxed)
    await lab.start_http_proxy()
    await lab.start_stun()
    await lab.start_dns()
    lab.dns_records["stun.lds.test"] = "203.0.113.50"
    r = await api.put("/networks/settings", json={"stun_fallback_resolvers": ["{}:{}".format(*lab.endpoints["dns_tcp"])]})
    assert r.status_code == 200, r.text
    h, port = lab.endpoints["http_proxy"]
    net = (await api.post("/networks", json={"name": "http", "kind": "http", "proxy": {"host": h, "port": port}})).json()
    p = (await api.post("/profiles", json={"name": "resolve only", "network_id": net["id"],
                                           "environment": {"webrtc_policy": "default", "follow_exit": False}})).json()  # fmt: skip
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    try:
        for stun in ("stun.lds.test:3478", "{}:{}".format(*lab.endpoints["stun"])):
            rep = (await api.post(f"/profiles/{p['id']}/diagnostics", params={"stun": stun})).json()
            cands = rep["raw"]["webrtc"]["candidates"]
            assert not [c for c in cands if c["type"] == "srflx"], cands
        relay = (await api.get(f"/profiles/{p['id']}/runtime")).json()["udp_relay"]
        assert relay["mode"] == "resolve_only" and relay["opened"] == 0 and relay["blocked"] >= 1, relay
        assert relay["resolved"] >= 1 and "stun.lds.test" in lab.stats.dns_queries
        assert "{}:{}".format(*lab.endpoints["dns_tcp"]) in lab.stats.tcp_connects  # DNS went through the proxy
        assert lab.stats.stun_from == []  # nothing reached the STUN server
        effective = (await api.get(f"/profiles/{p['id']}")).json()["isolation_effective"]
        assert "resolve" in effective["webrtc_udp"], effective
    finally:
        await api.post(f"/profiles/{p['id']}/stop")


async def stun_tier_candidates(api, net, stun, no_udp):
    """The candidates a page's data channel gathers with `stun` on a profile of `net` (webrtc_no_udp `no_udp`), and the
    relay's counts."""
    env = {"webrtc_policy": "auto", "follow_exit": False, "webrtc_no_udp": no_udp}
    p = (await api.post("/profiles", json={"name": f"stun {no_udp}", "network_id": net, "environment": env})).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    try:
        rep = (await api.post(f"/profiles/{p['id']}/diagnostics", params={"stun": stun})).json()
        return rep["raw"]["webrtc"]["candidates"], (await api.get(f"/profiles/{p['id']}/runtime")).json()["udp_relay"]
    finally:
        await api.post(f"/profiles/{p['id']}/stop")


async def test_a_pages_stun_gets_the_exit_ip_through_a_proxy_without_udp(api, container, lab):
    """Tier 3: through a SOCKS5 proxy that carries no UDP the relay answers the page's STUN request
    with the exit IP the network's check saw (the lab's IP echo through the proxy): a srflx candidate on it, one mDNS
    host candidate, nothing reaches the STUN server. webrtc_no_udp hide: no srflx, as before."""
    chromium_or_skip()
    if "webrtc_mdns_host" not in build_features():
        pytest.skip("this build has no webrtc_mdns_host feature")
    await allow_local_destinations(api)
    await lab.start_socks5(udp=False)
    await lab.start_stun()
    await lab.start_ip_echo()
    sh, sp = lab.endpoints["socks5"]
    net = (await api.post("/networks", json={"name": "no udp", "kind": "socks5",
                                             "proxy": {"host": sh, "port": sp}})).json()["id"]  # fmt: skip
    echo = "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])
    rep = (await api.post(f"/networks/{net}/test", json={"ip_echo_url": echo})).json()
    assert rep["summary"]["ip"] == "127.0.0.1", rep["summary"]  # the exit as the check saw it through the proxy
    stun = "{}:{}".format(*lab.endpoints["stun"])
    cands, relay = await stun_tier_candidates(api, net, stun, "exit_ip")
    assert {c["address"] for c in cands if c["type"] == "srflx"} == {"127.0.0.1"}, cands
    host = [c for c in cands if c["type"] == "host"]
    assert len(host) == 1 and host[0]["address"].endswith(".local"), cands
    assert relay["mode"] == "resolve_only" and relay["stun_tier3"] >= 1 and relay["opened"] == 0, relay
    cands, relay = await stun_tier_candidates(api, net, stun, "hide")
    assert not [c for c in cands if c["type"] == "srflx"] and relay["stun_tier3"] == 0 and relay["stun"] is None, cands
    assert lab.stats.stun_from == []  # neither run reached the STUN server


async def test_a_pages_stun_to_a_port_the_proxy_drops_gets_a_real_mapping(api, container, lab):
    """Tier 2: a SOCKS5 proxy that relays UDP only to one port (as some residential proxies to 443), a page asking a
    STUN server on another: after the page's server got its two sends, the relay asks the redirect server of Settings →
    Network through the proxy, and the page gets the address that server saw (the proxy's relay), from the server it
    asked."""
    chromium_or_skip()
    if "webrtc_mdns_host" not in build_features():
        pytest.skip("this build has no webrtc_mdns_host feature")
    await allow_local_destinations(api)
    await lab.start_stun()
    stun_host, stun_port = lab.endpoints["stun"]
    await lab.start_socks5(udp_ports=frozenset({stun_port}))
    sh, sp = lab.endpoints["socks5"]
    current = (await api.get("/networks/settings")).json()
    r = await api.put("/networks/settings", json={**current, "stun_redirect_servers": [f"{stun_host}:{stun_port}"]})
    assert r.status_code == 200, r.text
    net = (await api.post("/networks", json={"name": "web ports", "kind": "socks5",
                                             "proxy": {"host": sh, "port": sp, "udp_associate": True}})).json()["id"]  # fmt: skip
    cands, relay = await stun_tier_candidates(api, net, f"{stun_host}:19302", "exit_ip")
    srflx = [c for c in cands if c["type"] == "srflx"]
    assert {c["address"] for c in srflx} == {"127.0.0.1"}, cands
    assert {int(c["port"]) for c in srflx} <= set(lab.stats.udp_relay_ports), (cands, lab.stats.udp_relay_ports)
    assert relay["stun_tier2"] >= 1 and relay["stun_tier3"] == 0, relay
    assert lab.stats.stun_from and all(port in lab.stats.udp_relay_ports for _, port in lab.stats.stun_from)


@pytest.mark.parametrize(("platform", "low", "high"), [
    ("Windows", 49152, 65535), ("macOS", 49152, 65535), ("Linux", 32768, 60999), ("Android", 32768, 60999)])
async def test_chrome_anchor_and_udp_ports(api, container, lab, platform, low, high):
    import json

    chromium_or_skip()
    if not {"ice_ports", "href_translate", "webrtc_mdns_direct"} <= build_features():
        pytest.skip("requires Chromium patches 0092 and 0136")
    await lab.start_ip_echo()
    mobile = platform == "Android"
    env = {"follow_exit": False, "mobile": mobile,
           "client_hints": {"brand": "Google Chrome", "platform": platform, "mobile": mobile}}
    profile = (await api.post("/profiles", json={"name": "Chrome ICE", "environment": env})).json()
    path = f"/profiles/{profile['id']}"
    assert (await api.post(path + "/start", params={"wait": True})).json()["status"] == "RUNNING"
    try:
        sock = container.browsers.socket_path(profile["id"])
        address = "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])
        assert (await control.call(sock, "navigate", {"url": address}))["ok"]
        probe = """(async () => {
          const f = document.body.appendChild(document.createElement('iframe'));
          const attrs = [window, f.contentWindow].map(w => {
            const a = w.document.createElement('a');
            a.hrefTranslate = 'fr';
            return [Object.hasOwn(w.HTMLAnchorElement.prototype, 'hrefTranslate'), a.getAttribute('hreftranslate')];
          });
          const ice = await Promise.all(Array.from({length: 8}, async () => JSON.parse(await ICE_PROBE)));
          return JSON.stringify({attrs, ice});
        })()""".replace("ICE_PROBE", ICE_STATS)
        out = await control.call(sock, "evaluate", {"expression": probe}, timeout=30)
        got = json.loads(out if isinstance(out, str) else out["result"])
    finally:
        await api.post(path + "/stop")
    assert got["attrs"] == [[True, "fr"], [True, "fr"]]
    for ice in got["ice"]:
        hosts = [int(line.split()[5]) for line in ice["lines"] if " typ host" in line and " udp " in line.lower()]
        stats = [c["port"] for c in ice["local"] if c["type"] == "host" and c["protocol"] == "udp"]
        assert hosts and stats and all(low <= port <= high for port in hosts + stats), ice
