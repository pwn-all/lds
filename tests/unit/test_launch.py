"""How a profile run is launched, without a browser: navigator.webdriver only with an automation channel, an
LDS-managed Xvfb instead of headless, the CDP relay multiplexed over the pipe with no debugging port,
Android-class prefs in the launch spec, QUIC through the UDP relay, the network service's relay switches
and every feature of the candidate build at launch."""

import asyncio
import base64
import json
import os
import shutil
import subprocess
import sys
from types import SimpleNamespace

import psutil
import pytest

from lds.core.errors import LdsError
from lds.runtime.browser import manager as manager_mod
from lds.runtime.browser.cdp import CdpConnection, RelayClient
from lds.runtime.display import DESKTOP, VirtualDisplay, screen_size
from lds.runtime.host import RuntimeHost
from lds.runtime.spec import RuntimeSpec
from lds.schemas.environment import PLS_REPORTED, BrowserEnvironmentConfig
from lds.services import variations
from tests.conftest import NATIVE_CHROME, lds_build_json, schema_env, stand_in
from tests.network.test_network_protections import fake_build, network

AUTOMATION_OFF = "--disable-blink-features=AutomationControlled"


def argv(**spec):
    s = RuntimeSpec(profile_id="p", chrome_path="/b/chrome", args=[], env={}, user_data_dir="/u", lock_path="/l",
                    log_dir="/d", socket_path="/s", status_path="/t", environment={}, **spec)  # fmt: skip
    return RuntimeHost(s, install_signal_handlers=False)._argv()


def test_a_launch_chromium_could_not_start_fails_before_it_runs():
    """A Mac Chrome snapshot's 38 KB switches file did not start on Windows (win-0014 read 32 KiB; patch
    0014 now passes 100 KiB everywhere, in parts). Above that, a Windows command line above CreateProcess's or a
    Linux argument above MAX_ARG_STRLEN, the start fails with the longest switches named, not their values."""
    from lds.runtime import host

    host.check_launch_limits(["C:\\b\\chrome.exe"], {"lds-speech-voices": "v" * 38_000}, "win32")
    with pytest.raises(LdsError) as e:
        host.check_launch_limits(["/b/chrome"], {"lds-speech-voices": "v" * host.SWITCHES_FILE_MAX}, "darwin")
    assert e.value.code == "switches_file_too_large" and "lds-speech-voices" in e.value.message
    assert "vvv" not in e.value.message
    long = ["C:\\b\\chrome.exe", "--lds-font-fallback=" + "f" * 33_000, "--no-first-run"]
    with pytest.raises(LdsError) as e:
        host.check_launch_limits(long, None, "win32")
    assert e.value.code == "command_line_too_long" and e.value.message.endswith("--lds-font-fallback (33020 bytes), "
                                                                               "--no-first-run (14 bytes)")
    host.check_launch_limits(long, None, "linux")  # Linux takes 33 KB in one argument
    with pytest.raises(LdsError, match="Linux passes as one argument"):
        host.check_launch_limits(["/b/chrome", "--lds-x=" + "x" * host.ARG_MAX_LINUX], {}, "linux")


def test_automation_controlled_only_with_an_automation_channel():
    assert AUTOMATION_OFF in argv() and "--remote-debugging-pipe" in argv()


def test_a_profile_without_a_gateway_never_takes_this_machines_proxy_settings():
    """No gateway: --no-proxy-server, so neither the OS's proxy nor Windows' WPAD lookups apply; with one, its proxy."""
    assert "--no-proxy-server" in argv()
    s = RuntimeSpec(profile_id="p", chrome_path="/b/chrome", args=[], env={}, user_data_dir="/u", lock_path="/l",
                    log_dir="/d", socket_path="/s", status_path="/t", environment={})  # fmt: skip
    proxied = host_argv(s)
    assert "--proxy-server=socks5://127.0.0.1:1080" in proxied and "--no-proxy-server" not in proxied
    automated = argv(cdp_relay=True)
    assert AUTOMATION_OFF not in automated  # pages see navigator.webdriver true, as the WebDriver spec requires
    assert not [a for a in automated if a.startswith("--remote-debugging-port")]  # no port, the pipe carries it
    assert AUTOMATION_OFF in argv(cdp_relay=True, automation_stealth=True)  # the project's opt-in: webdriver false


async def test_automation_stealth_is_passed_only_with_its_feature(api, container, tmp_path, monkeypatch):
    """automation.stealth (patch 0063): a build without automation_stealth does not start it (422, also when the
    manifest lost it after the validated start); with the feature --lds-automation-stealth is on the command line and
    webdriver stays false, only with the automation channel it hides, and the start is in the audit log."""
    from lds.runtime.browser.emulation import NATIVE_FEATURES
    from lds.services.consistency import FAIL_CLOSED

    good = await fake_build(container, tmp_path)
    old = await fake_build(container, tmp_path, NATIVE_FEATURES - {"automation_stealth"})
    flag = "--lds-automation-stealth"

    async def spec(automation, build=good):
        body = {"name": "s", "browser_build_id": build, "automation": automation}
        p = (await api.post("/profiles", json=body)).json()
        return (await container.browsers._build_spec(await container.profiles.get(p["id"])))[0], p

    s, p = await spec({"cdp_enabled": True, "stealth": True})
    assert flag in s.args and s.automation_stealth and s.cdp_relay
    said = {i["code"]: i["message"] for i in p["validation"]["issues"]}
    assert "stealth mode" in said["automation_webdriver"]
    s, _ = await spec({"cdp_enabled": True})  # stealth is the default with a channel
    assert flag in s.args and s.automation_stealth
    for automation in ({"cdp_enabled": True, "stealth": False}, {"cdp_enabled": False, "stealth": True}):  # stock
        s, _ = await spec(automation)
        assert flag not in s.args and not s.automation_stealth
    with pytest.raises(LdsError) as e:
        await spec({"cdp_enabled": True, "stealth": True}, old)
    assert e.value.code == "automation_stealth_unsupported" and e.value.status == 422
    assert "automation_stealth_unsupported" in FAIL_CLOSED
    p = (await api.post("/profiles", json={"name": "v", "browser_build_id": old,
                                           "automation": {"cdp_enabled": True, "stealth": True}})).json()  # fmt: skip
    assert {i["code"]: i["level"] for i in p["validation"]["issues"]}["automation_stealth_unsupported"] == "error"
    queued: list[str] = []
    monkeypatch.setattr(container.browsers.scheduler, "submit", lambda pid, *a, **k: queued.append(pid))
    for automation in ({"cdp_enabled": True, "stealth": True}, {"cdp_enabled": True, "stealth": False}):
        _, p = await spec(automation)
        await container.browsers.request_start(p["id"], "tester")
    starts = [e.details for e in await container.audit.list(100, None) if e.action == "profile.start"]
    assert len(queued) == 2 and sorted(map(str, starts)) == ["{'automation_stealth': True}", "{}"]


def test_virtual_display_size():
    env = BrowserEnvironmentConfig.model_validate
    assert screen_size(env({})) == DESKTOP
    assert screen_size(env({"screen": {"width": 412, "height": 915}, "device_scale_factor": 2.625})) == (1082, 2402)
    assert screen_size(env({"viewport": {"width": 2560, "height": 900}})) == (2560, 1080)  # the window fits
    full = {"screen": {"width": 1280, "height": 720}, "window": {"x": 0, "y": 0, "width": 1280, "height": 720}}
    assert screen_size(env(full)) == (1280, 721)  # never a window of the X screen's exact size (X11 shrinks it)
    placed = {"screen": {"width": 1470, "height": 956}, "window": {"x": 0, "y": 37, "width": 1470, "height": 940}}
    assert screen_size(env({**placed, "device_scale_factor": 2})) == (2940, 1954)  # the window as placed fits
    phone = env({"screen": {"width": 412, "height": 924}, "viewport": {"width": 411, "height": 724},
                 "device_scale_factor": 2.625})  # fmt: skip
    mac = env({"screen": {"width": 1470, "height": 956}, "viewport": {"width": 1470, "height": 752},
               "device_scale_factor": 2})  # fmt: skip
    assert screen_size(env({}), True) == DESKTOP  # no --lds-screen: pages see this X screen
    assert screen_size(phone, False) == (1082, 2426)  # without the native screen pages see it too: the profile's
    assert screen_size(env({"viewport": {"width": 2560, "height": 900}}), False) == (2560, 1080)  # the window fits
    # pages see --lds-screen: the X screen holds Chrome's real windows as measured on Chrome 157 (Xvfb, no window
    # manager): the phone's 1313x1901 px at 26,26 (500 DIP, its narrowest), the Mac's 2940x1504 px at 20,20
    assert screen_size(phone, True) == (1365, 2426) and 26 + 1313 <= 1365
    assert screen_size(mac, True) == (2980, 1912) and 20 + 2940 <= 2980


def test_a_window_beyond_the_hosts_own_screen_does_not_start():
    """LD9: Windows kept a Mac identity's window (1470x835 at scale 2) on its 1920x1080 desktop, 970x550: outerWidth
    under innerWidth. On this host's own screen (display, desktop) such a start fails before Chromium runs; a
    virtual or private screen is sized for the window, headless has none."""
    from lds.runtime.host import check_window_fits

    mac = BrowserEnvironmentConfig.model_validate(
        {"platform": "MacIntel", "screen": {"width": 1470, "height": 956}, "viewport": {"width": 1470, "height": 835},
         "device_scale_factor": 2})  # fmt: skip
    for mode in ("desktop", "display"):
        with pytest.raises(LdsError) as e:
            check_window_fits(mac, mode, (1920, 1080))
        assert e.value.code == "window_exceeds_screen" and "2940x1846" in e.value.message
    check_window_fits(mac, "desktop", (2940, 1912))  # the window in its frame fits a Retina screen
    for mode, screen in (("headless", (1920, 1080)), ("xvfb", (1920, 1080)), ("desktop", None)):
        check_window_fits(mac, mode, screen)


def test_a_device_lab_session_whose_window_exceeds_the_desktop_runs_headless():
    """Round 12 (Windows host, desktop session 1 at 1920x1080): every Device Lab session of a Mac identity (scale 2)
    or a phone failed with window_exceeds_screen, as a session has no mode to choose. It runs headless with the
    device's viewport and scale instead, and its plan says why; a window that fits, a profile already headless and
    a host without a screen of its own (Linux: Xvfb is sized for the window) keep their mode."""
    from lds.devicelab.sessions import headless_fallback

    mac = BrowserEnvironmentConfig.model_validate(
        {"platform": "MacIntel", "screen": {"width": 1470, "height": 956}, "viewport": {"width": 1470, "height": 835},
         "device_scale_factor": 2})  # fmt: skip
    row = headless_fallback(mac, (1920, 1080))
    assert row is not None and row.parameter == "display.headless" and row.plan == "INFO" and "1920x1080" in row.reason
    assert headless_fallback(mac.model_copy(update={"headless": False}), (1920, 1080)) is None  # the profile's choice
    assert headless_fallback(mac, (2940, 1912)) is None  # a Retina screen: headed
    assert headless_fallback(mac, None) is None


async def test_a_service_reads_the_screen_of_the_desktop_session_its_windows_open_in(monkeypatch):
    """A server outside the desktop (a Windows service or SSH login: its own screen is 1024x768) whose sessions open in
    the person's 1920x1080 desktop session judged every Device Lab window against 1024x768, so a Windows device that
    fits that desktop ran headless. The screen is read in that session through the relay; in the session itself, or
    without a desktop session (a window station of its own), it is this process' own."""
    from lds.platform import desktop
    from lds.runtime import display

    win = BrowserEnvironmentConfig.model_validate({"screen": {"width": 1920, "height": 1080}})
    asked = []

    class Relayed:
        returncode = None

        def __init__(self, out):
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data(out)
            self.stdout.feed_eof()

        async def wait(self):
            self.returncode = 0

    async def open_pipes(session, argv, env, cwd):
        asked.append((session, argv[-1]))
        return Relayed(b"1920 1080\r\n")

    monkeypatch.setattr(display.sys, "platform", "win32")
    monkeypatch.setattr(manager_mod, "display_available", lambda: False)
    monkeypatch.setattr(display, "screen_here", lambda: (1024, 768))
    monkeypatch.setattr(desktop, "find", lambda: desktop.Desktop("1"))
    monkeypatch.setattr(desktop, "open_pipes", open_pipes)
    assert await display.window_screen(win, True) == (1920, 1080)
    assert asked == [("1", "from lds.runtime import display; print(*display.screen_here())")]
    assert await display.window_screen(win.model_copy(update={"headless": True}), True) is None  # no window to place
    assert await display.window_screen(win, False) == (1024, 768)  # desktop_session off: its own screen
    monkeypatch.setattr(desktop, "find", lambda: None)
    assert await display.window_screen(win, True) == (1024, 768)  # no desktop session: a station of its own
    monkeypatch.setattr(manager_mod, "display_available", lambda: True)
    assert await display.window_screen(win, True) == (1024, 768)  # the server in the desktop session
    assert len(asked) == 1


def test_the_hosts_screen_is_read_in_the_windows_units(monkeypatch):
    """A Mac's display in points at the profile's scale (macOS places windows in points); 0x0 (no window server
    session) is no screen, so nothing is refused for it."""
    from lds.platform import macos
    from lds.runtime import display

    mac = BrowserEnvironmentConfig.model_validate({"device_scale_factor": 2})
    monkeypatch.setattr(display.sys, "platform", "darwin")
    monkeypatch.setattr(macos, "screen_points", lambda: (1470.0, 956.0))
    assert display.host_screen(mac) == (2940, 1912)
    monkeypatch.setattr(macos, "screen_points", lambda: (0.0, 0.0))
    assert display.host_screen(mac) is None


async def test_no_display_runs_headed_on_an_lds_xvfb(api, container, tmp_path, monkeypatch):
    build = await fake_build(container, tmp_path)
    monkeypatch.setattr(manager_mod, "display_available", lambda: False)
    monkeypatch.setattr(manager_mod, "xvfb_path", lambda: "/usr/bin/Xvfb")

    async def spec(environment):
        body = {"name": "x", "browser_build_id": build, "environment": environment}
        p = (await api.post("/profiles", json=body)).json()
        return (await container.browsers._build_spec(await container.profiles.get(p["id"])))[0], p

    s, p = await spec({"screen": {"width": 1366, "height": 768}})
    # pages see --lds-screen; the X screen holds the 1366x768 window at its 10, 10 DIP origin and as much room again
    assert not s.headless and s.display == {"xvfb": "/usr/bin/Xvfb", "width": 1386, "height": 788}
    assert not [a for a in s.args if a.startswith(("--user-agent", "--screen-info"))]  # nothing rewritten
    assert {i["code"]: i["level"] for i in p["validation"]["issues"]}["virtual_display"] == "info"
    s, p = await spec({"headless": True})  # an explicit choice stays, labelled
    assert s.headless and s.display is None and "headless" in {i["code"] for i in p["validation"]["issues"]}
    monkeypatch.setattr(manager_mod, "xvfb_path", lambda: None)
    s, p = await spec({})  # no Xvfb: today's headless, with a warning
    assert s.headless and s.display is None
    assert {i["code"]: i["level"] for i in p["validation"]["issues"]}["headless_fallback"] == "warning"


async def test_android_class_spec_turns_the_pdf_viewer_off(api, container, tmp_path):
    build = await fake_build(container, tmp_path)
    env = {"platform": "Linux armv81", "mobile": True, "viewport": {"width": 412, "height": 915}}
    p = (await api.post("/profiles", json={"name": "a", "browser_build_id": build, "environment": env})).json()
    s = (await container.browsers._build_spec(await container.profiles.get(p["id"])))[0]
    assert s.prefs["plugins"] == {"always_open_pdf_externally": True}


@pytest.mark.skipif(not (shutil.which("Xvfb") and shutil.which("xdpyinfo")), reason="Xvfb and xdpyinfo needed")
async def test_virtual_display_admits_only_its_cookie(tmp_path):
    d = VirtualDisplay(shutil.which("Xvfb"), 1366, 768, tmp_path)
    env = await d.start()
    try:
        assert oct(os.stat(env["XAUTHORITY"]).st_mode & 0o777) == "0o600"

        def info(xauthority):
            e = {**os.environ, "DISPLAY": env["DISPLAY"], "XAUTHORITY": xauthority}
            return subprocess.run(["xdpyinfo"], env=e, capture_output=True, text=True, timeout=20)

        assert "1366x768 pixels" in (await asyncio.to_thread(info, env["XAUTHORITY"])).stdout
        assert (await asyncio.to_thread(info, str(tmp_path / "none"))).returncode != 0  # no cookie, no client
    finally:
        await d.stop()
    assert d.proc.returncode is not None and not (tmp_path / "Xauthority").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Xvfb is Linux's")
async def test_virtual_display_that_does_not_start_leaves_nothing(tmp_path):
    fake = tmp_path / "Xvfb"
    fake.write_text("#!/bin/sh\nexit 1\n")  # exits without writing a display number
    fake.chmod(0o700)
    d = VirtualDisplay(str(fake), 800, 600, tmp_path)
    with pytest.raises(LdsError) as e:
        await d.start()
    assert e.value.code == "xvfb_failed" and d.proc.returncode is not None  # reaped
    assert not (tmp_path / "Xauthority").exists()


async def test_virtual_display_capability_follows_xvfb(container, monkeypatch):
    from lds.services.capabilities import capability_report

    which = shutil.which
    for found, status in ((None, "UNAVAILABLE"), ("/usr/bin/Xvfb", "AVAILABLE")):
        monkeypatch.setattr(shutil, "which", lambda n, *a, f=found, **k: f if n == "Xvfb" else which(n, *a, **k))
        caps = {c["feature"]: c for c in (await capability_report(container))["capabilities"]}
        assert caps["browser.virtual_display"]["status"] == status
        assert ("apt install xvfb" in caps["browser.virtual_display"]["reason"]) == (found is None)


async def test_relay_client_drives_only_its_own_sessions():
    """An automation client shares the pipe with LDS's supervisor: its own browser session, own ids, own events."""
    reader, sent = asyncio.StreamReader(), []

    async def write(data):
        sent.append(json.loads(data[:-1]))

    cdp = CdpConnection(reader, write)
    supervisor = []
    cdp.on("Target.attachedToTarget", lambda p, s: supervisor.append((p["sessionId"], s)))

    def feed(msg):
        reader.feed_data(json.dumps(msg).encode() + b"\0")

    client = RelayClient(cdp)
    opening = asyncio.create_task(client.open())
    await asyncio.sleep(0.01)
    assert sent[-1]["method"] == "Target.attachToBrowserTarget"
    feed({"id": sent[-1]["id"], "result": {"sessionId": "B"}})
    await opening
    lds_call = asyncio.create_task(cdp.send("Browser.getVersion"))  # LDS's own call, in flight meanwhile
    await asyncio.sleep(0.01)
    lds_id = sent[-1]["id"]
    await client.send({"id": lds_id, "method": "Target.setAutoAttach", "params": {"flatten": True}})  # same id
    out = sent[-1]
    assert out["sessionId"] == "B" and out["id"] != lds_id  # sessionless -> its browser session, a pipe id of its own
    feed({"id": out["id"], "result": {}, "sessionId": "B"})
    feed({"id": lds_id, "result": {"product": "Chrome/157"}})
    feed({"method": "Target.attachedToTarget", "params": {"sessionId": "P", "targetInfo": {}}, "sessionId": "B"})
    feed({"method": "Target.attachedToTarget", "params": {"sessionId": "S", "targetInfo": {}}})  # the supervisor's
    feed({"method": "Page.loadEventFired", "params": {}, "sessionId": "P"})
    assert (await lds_call)["product"] == "Chrome/157"
    await asyncio.sleep(0.01)
    got = [client.out.get_nowait() for _ in range(client.out.qsize())]
    assert got[0] == {"id": lds_id, "result": {}}  # its own id back, the browser session id taken off
    assert [m.get("method") for m in got[1:]] == ["Target.attachedToTarget", "Page.loadEventFired"]
    assert "sessionId" not in got[1] and got[2]["sessionId"] == "P"
    assert supervisor == [("S", None)]  # LDS never sees the client's attach, the client never sees LDS's
    n = len(sent)
    await client.send({"id": 7, "method": "Runtime.evaluate", "sessionId": "S"})  # not the client's to drive
    assert len(sent) == n and client.out.get_nowait()["error"]["code"] == -32001
    await client.send({"id": 8, "method": "Runtime.evaluate", "sessionId": "P"})
    assert sent[-1]["sessionId"] == "P"
    closing = asyncio.create_task(client.close())
    await asyncio.sleep(0.01)
    assert sent[-1] == {"id": sent[-1]["id"], "method": "Target.detachFromTarget", "params": {"sessionId": "B"}}
    # a popup of the client's appearing while it detaches stays the client's, never adopted by LDS's supervisor
    feed({"method": "Target.attachedToTarget", "params": {"sessionId": "Q", "targetInfo": {}}, "sessionId": "B"})
    feed({"id": sent[-1]["id"], "result": {}})
    await closing
    assert cdp.routers == [] and supervisor == [("S", None)]
    await cdp.close()


# ---- QUIC relay, network-service guard, the build's features at launch ---------------------------------------------


def host_argv(spec, relay_port=40000):
    """The runtime host's command line for `spec`, with a gateway and a UDP relay listening (as at launch)."""
    host = RuntimeHost(spec, install_signal_handlers=False)
    host.gateway, host.udp_relay = SimpleNamespace(port=1080), SimpleNamespace(port=relay_port)
    return host._argv()


def codes(profile):
    return {i["code"] for i in profile["validation"]["issues"]}


async def test_quic_goes_through_the_udp_relay_only_in_relay_mode(api, container, tmp_path):
    """--lds-quic-relay with the build's quic_udp_relay, a SOCKS5 proxy that relays UDP (relay mode) and QUIC on;
    the runtime host passes it next to --lds-udp-relay. Otherwise QUIC stays off behind the proxy (TCP), as stock,
    and the label, the validator and isolation_effective say why."""
    build = await fake_build(container, tmp_path, ["udp_relay", "quic_udp_relay", "proxy_locked", "webrtc_off"])
    old = await fake_build(container, tmp_path, ["udp_relay", "proxy_locked", "webrtc_off"])
    socks_udp = (await network(api, proxy={"host": "127.0.0.1", "port": 1, "udp_associate": True}))["id"]
    http = (await network(api, kind="http"))["id"]

    async def launch(net, build_id=build, start_check=None, **env):
        env = schema_env(follow_exit=False, **env)  # unlocated test networks: the profile's own place
        body = {"name": "q", "network_id": net, "browser_build_id": build_id, "environment": env}
        p = (await api.post("/profiles", json=body)).json()
        return (await container.browsers._build_spec(await container.profiles.get(p["id"]), start_check))[0], p

    spec, p = await launch(socks_udp)
    assert spec.udp_relay == "relay" and "--lds-quic-relay" in spec.args
    assert {"--lds-udp-relay=40000", "--lds-quic-relay"} <= set(host_argv(spec))
    assert manager_mod.quic_label(spec).startswith("NATIVE (LDS patch, --lds-quic-relay)")
    assert p["compatibility"]["params"]["quic"] == "NATIVE (LDS patch)" and "quic_relayed" in codes(p)
    # QuicUseReadMultiple (no ReadMultiple on 0018's relay socket) is off by default: without the field-trial
    # testing config nothing turns it on, so LDS names no feature for the relay
    assert "--disable-field-trial-config" in spec.args and not any("QuicUseReadMultiple" in a for a in spec.args)

    for why, (spec, _p) in [
        ("the proxy relays no UDP", await launch(socks_udp, start_check={"summary": {"udp": "none"}})),
        ("the proxy relays no UDP", await launch(http)),
        ("no quic_udp_relay feature", await launch(socks_udp, old)),
        ("WebRTC is off", await launch(socks_udp, webrtc_policy="off")),
        ("--disable-quic", await launch(socks_udp, quic=False)),
    ]:
        assert "--lds-quic-relay" not in host_argv(spec), why
        assert why in manager_mod.quic_label(spec), (why, manager_mod.quic_label(spec))
    _spec, p = await launch(socks_udp, quic=False)
    assert p["compatibility"]["params"]["quic"] == "NATIVE" and not codes(p) & {"quic_relayed", "quic_tcp_in_proxy_mode"}
    _spec, p = await launch(http)
    assert p["compatibility"]["params"]["quic"] == "NATIVE" and "quic_tcp_in_proxy_mode" in codes(p)


async def test_a_proxy_without_udp_keeps_chromes_policy_on_the_placeholder_network(api, container, tmp_path):
    """Behind a proxy that relays no UDP (or only to ports 80/443) the relay still runs, so
    patch 0003's placeholder network keeps Chrome's own policy: one mDNS host candidate, every datagram dropped by the
    relay. A build without webrtc_mdns_host, or the profile's own disable_non_proxied_udp, sends no UDP as before."""
    mdns = await fake_build(container, tmp_path, ["udp_relay", "webrtc_mdns_host", "webrtc_off"])
    old = await fake_build(container, tmp_path, ["udp_relay", "webrtc_off"])
    http = (await network(api, kind="http"))["id"]
    socks_udp = (await network(api, proxy={"host": "127.0.0.1", "port": 1, "udp_associate": True}))["id"]

    async def launch(net, build_id=mdns, start_check=None, **env):
        env = schema_env(follow_exit=False, **env)
        body = {"name": "w", "network_id": net, "browser_build_id": build_id, "environment": env}
        p = (await api.post("/profiles", json=body)).json()
        spec = (await container.browsers._build_spec(await container.profiles.get(p["id"]), start_check))[0]
        return spec, spec.prefs["webrtc"]["ip_handling_policy"], p

    from lds.runtime.browser.emulation import WEBRTC_NO_IPV6

    one_network = f"--force-fieldtrials={WEBRTC_NO_IPV6}"
    for net, check in [(http, None), (socks_udp, {"summary": {"udp": "none"}}),
                       (socks_udp, {"summary": {"udp": "web_ports"}})]:  # fmt: skip
        spec, policy, _p = await launch(net, start_check=check)
        assert spec.udp_relay in {"resolve_only", "web_ports"} and policy == "default", (net, check)
        assert one_network in spec.args and "--lds-webrtc-placeholder" not in spec.args  # the relay's network, not 0092
        assert "--lds-udp-relay=40000" in host_argv(spec)
    assert "webrtc_mdns_host" in codes((await launch(http))[2])
    for why, (spec, policy, _p) in [
        ("an older build", await launch(http, old)),
        ("the profile's own choice", await launch(http, webrtc_policy="disable_non_proxied_udp")),
    ]:
        assert policy == "disable_non_proxied_udp" and one_network not in spec.args, why
    assert (await launch(http, webrtc_policy="default_public_interface_only"))[1] == "disable_non_proxied_udp"
    # T5 (0117): the placeholder network drops IPv6 itself, so WebRTC keeps its IPv6 any-address ports as stock Chrome
    # on a device without IPv6 (getStats: two host candidates per protocol), also for an IPv4-only profile
    v6 = await fake_build(container, tmp_path, ["udp_relay", "webrtc_mdns_host", "webrtc_placeholder_ipv6"])
    for env in ({}, {"ip_family": "ipv4"}):
        spec, policy, _p = await launch(http, v6, **env)
        assert spec.udp_relay == "resolve_only" and policy == "default" and one_network not in spec.args, env
    assert one_network in (await launch(http, ip_family="ipv4"))[0].args  # a build without 0117 keeps the trial


def _stop_tree(proc):
    for child in psutil.Process(proc.pid).children(recursive=True):
        child.kill()
    proc.kill()
    proc.wait()


SLEEP = "import time; time.sleep(30)"


async def test_the_network_service_must_carry_the_relay_switches():
    """The run stops when Chromium's network service lacks the relay's switches, or never appears; it goes on when
    the service carries them, also in a rewritten process title (one space-joined string, as headed Chromium has)."""
    from lds.runtime.host import NETWORK_SERVICE, guard_network_service

    def browser(*service_args):  # a stand-in browser whose child has the network service's command line
        if sys.platform == "win32":  # no process titles: the child's own arguments
            child = [sys.executable, "-c", SLEEP, "--type=utility", NETWORK_SERVICE, *service_args]
            return subprocess.Popen([sys.executable, "-c", "import subprocess, sys; subprocess.run(sys.argv[1:])",
                                     *child])  # fmt: skip
        title = " ".join(["chrome", "--type=utility", NETWORK_SERVICE, *service_args])
        return subprocess.Popen(["bash", "-c", f'(exec -a "{title}" sleep 30) & wait'])

    required = ["--lds-udp-relay=40000", "--lds-quic-relay"]
    for args, missing in [
        (["--lds-udp-relay=40001", "--lds-quic-relay"], "--lds-udp-relay=40000"),
        (["--lds-udp-relay=40000"], "--lds-quic-relay"),
        ([], "--lds-udp-relay=40000, --lds-quic-relay"),
    ]:
        proc = browser(*args)
        try:
            with pytest.raises(LdsError) as e:
                await guard_network_service(proc.pid, required, timeout=5)
            assert e.value.code == "udp_relay_unguarded" and f"without {missing}:" in e.value.message, e.value.message
        finally:
            _stop_tree(proc)
    proc = browser("--lds-udp-relay=40000", "--lds-quic-relay")
    try:
        await guard_network_service(proc.pid, required, timeout=5)
    finally:
        _stop_tree(proc)
    lone = subprocess.Popen([sys.executable, "-c", SLEEP])  # no network service at all
    try:
        with pytest.raises(LdsError) as e:
            await guard_network_service(lone.pid, required, timeout=0.5)
        assert e.value.code == "udp_relay_unguarded" and "did not start" in e.value.message
    finally:
        _stop_tree(lone)


FAKE_BROWSER = """import json, os, sys
r, w = 3, 4
for a in sys.argv:  # Windows: the pipe's two inherited handles
    if a.startswith("--remote-debugging-io-pipes="):
        import msvcrt
        r, w = (msvcrt.open_osfhandle(int(h), 0) for h in a.split("=", 1)[1].split(","))
buf = b""
while chunk := os.read(r, 65536):  # pipe CDP: NUL-terminated JSON; every call answered with an empty result
    buf += chunk
    while b"\\0" in buf:
        msg, buf = buf.split(b"\\0", 1)
        os.write(w, json.dumps({"id": json.loads(msg)["id"], "result": {}}).encode() + b"\\0")
"""


async def test_the_relay_guard_runs_before_any_target(tmp_path, monkeypatch):
    """The network-service guard fails closed: the network service is checked right after the browser answers, before the supervisor or
    any start page exists, so a start page cannot send UDP around the proxy while the check runs."""
    from lds.runtime import host as host_mod

    chrome = stand_in(tmp_path / "chrome", FAKE_BROWSER)
    (tmp_path / "ud").mkdir()
    spec = RuntimeSpec(profile_id="p", chrome_path=str(chrome), args=["--lds-quic-relay"], env={},
                       user_data_dir=str(tmp_path / "ud"), lock_path="l", log_dir=str(tmp_path), socket_path="s",
                       status_path="st", environment={}, udp_relay="relay", start_urls=["https://example.com/"])  # fmt: skip
    seen = []

    async def guard(pid, required, timeout=15):
        seen.append(("guard", required))
        raise LdsError("udp_relay_unguarded", "no relay switches")

    monkeypatch.setattr(host_mod, "guard_network_service", guard)
    monkeypatch.setattr(host_mod, "Supervisor", lambda *a: seen.append("supervisor"))
    rt = host_mod.RuntimeHost(spec, install_signal_handlers=False)
    rt.udp_relay = SimpleNamespace(port=40000)
    try:
        with pytest.raises(LdsError) as e:
            await rt._launch()
        assert e.value.code == "udp_relay_unguarded"
        assert seen == [("guard", ["--lds-udp-relay=40000", "--lds-quic-relay"])]  # no supervisor, no page
    finally:
        await rt._close_browser()


# the lane's build (tests.conftest.NATIVE_CHROME: LDS_NATIVE_CHROME, LDS_CHROMIUM, else the deployed -wv)
RM_MANIFEST = lds_build_json(NATIVE_CHROME)  # beside the binary, or beside a macOS app bundle
# that build's features, for a machine without it
RM_FEATURES = [
    "user_agent", "client_hints", "ch_build_grease", "platform", "hardware_concurrency", "device_memory",
    "color_depth", "timezone", "color_media", "udp_relay", "keep_visible", "webgl_caps", "webgl_identity",
    "webgpu_masked", "webgl_identity_debug_shaders", "webgl_identity_caveat", "profile_noise", "profile_noise_v3",
    "vendor", "locale", "battery_fixed", "webrtc_off", "strip_tracking_params", "webgpu_adapter_masked", "screen",
    "viewport", "color_scheme", "forced_colors", "geolocation", "keep_focused", "child_switches",
    "switch_validation", "switches_file", "proxy_locked", "ipv4_only", "max_fps", "quic_udp_relay",
    "proprietary_codecs",
]  # fmt: skip


MAC_RENDERER = "ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)"
AMD_RENDERER = "ANGLE (AMD, ANGLE Metal Renderer: AMD Radeon Pro 5500M, Unspecified Version)"


def _has(name):
    return lambda r: name in r.switches


# What each feature the backend knows changes in a launch: a switch, a key of a switch's JSON, or a label.
WINDOWS_TWO_SCREENS = {
    "client_hints": {"platform": "Windows", "platform_version": "15.0.0"}, "screen": {"width": 1920, "height": 1080},
    "viewport": {"width": 1920, "height": 937}, "screen_rotation": 180,  # a viewport: the window frame's view_offset
    "screens": [
        {"rect": {"x": 0, "y": 0, "width": 1920, "height": 1080}, "avail": {"x": 0, "y": 0, "width": 1920,
         "height": 1032}, "primary": True, "current": True},
        {"rect": {"x": 1920, "y": 0, "width": 1280, "height": 1024}, "avail": {"x": 1920, "y": 0, "width": 1280,
         "height": 976}, "label": "DELL P1917S"},
    ],
}  # fmt: skip
USES = {
    "user_agent": lambda r: r.params["user_agent"] == "NATIVE (LDS patch)",
    "client_hints": _has("lds-ua-metadata"),
    "xhe_aac": _has("lds-xhe-aac"),
    "ai_models": _has("lds-ai-models"),
    "ch_brand": lambda r: r.ua and r.ua.get("brand") == "Google Chrome",  # its lists as Google Chrome sends them
    "ch_full_version": lambda r: r.ua.get("fullVersion") == "157.0.8103.42",  # the lists' full version (0060)
    "timezone_live": _has("lds-timezone-file"),  # patch 0091: the runtime's zone file, a new exit's zone mid-session
    "languages_live": _has("lds-languages-file"),  # patch 0094: the runtime's languages file, a new exit's languages
    "ch_build_grease": lambda r: r.ua and "brands" not in r.ua and "fullVersionList" not in r.ua,  # the build's
    "platform": _has("lds-platform"),
    "hardware_concurrency": _has("lds-hardware-concurrency"),
    "device_memory": _has("lds-device-memory"),
    "color_depth": _has("lds-color-depth"),
    "color_media": lambda r: "color_depth_css_host" not in r.issues,
    "timezone": _has("lds-timezone"),
    "vendor": _has("lds-vendor"),
    "locale": _has("lds-locale"),
    "keep_visible": _has("lds-keep-visible"),
    "cpu_throttling": _has("lds-cpu-throttling"),  # patch 0070: the runtime's rate file, on every launch
    "keep_focused": _has("lds-keep-focused"),
    "webgl_caps": _has("lds-webgl-caps"),
    "webgl_caps_angle": lambda r: "precision" in json.loads(base64.b64decode(r.switches["lds-webgl-caps"])),
    # patch 0020: the values extensions add, from the Android bucket's capture
    "webgl_caps_ext_params": lambda r: "ALIASED_POINT_SIZE_RANGE"
    in json.loads(base64.b64decode(r.switches["lds-webgl-caps"]))["limits"],
    # patch 0020: the Windows bucket's 16 pixel local storage planes reach the launch (any profile's caps)
    "webgl_caps_pls_reported": lambda r: any(PLS_REPORTED in c.get("limits", {}) for c in r.caps),
    "view_offset": lambda r: any(a.startswith("--lds-view-offset=") for a in r.args),  # the desktop profiles' frame
    "webgl_max_contexts": _has("lds-webgl-max-contexts"),
    "media_hw": _has("lds-media-hw"),
    # SwiftShader as the class (patches 0023, 0024): the bucket's limits above its stock ones, Android's binary16
    "packed_targets": lambda r: "rgba8_4444" in r.switches.get("lds-swiftshader", "").split(","),
    # the Mac profile's class
    "shader_arithmetic": lambda r: any(
        "apple" in a.partition("=")[2].split(",") for a in r.args if a.startswith("--lds-swiftshader=")
    ),
    "swiftshader_ubo": lambda r: "ubo16" in r.switches.get("lds-swiftshader", "").split(","),
    "swiftshader_limits": lambda r: "limits" in r.switches.get("lds-swiftshader", "").split(","),
    "swiftshader_fp16": lambda r: "fp16" in r.switches.get("lds-swiftshader", "").split(","),
    # patch 0182: the subgroup sizes of the profile's GPU
    "swiftshader_subgroups": lambda r: "sg16-16" in r.switches.get("lds-swiftshader", "").split(","),
    "angle_precision_highp": lambda r: "--disable-angle-features=enablePrecisionQualifiers" in r.args,
    # patch 0025: the software bucket's allow-lists name WEBGL_blend_func_extended and the other ext-mode extensions
    "swiftshader_ext": lambda r: "ext" in r.switches.get("lds-swiftshader", "").split(","),
    "swiftshader_shader_f16": lambda r: "ext" in r.switches.get("lds-swiftshader", "").split(","),
    "swiftshader_primitive_index": lambda r: "ext" in r.switches.get("lds-swiftshader", "").split(","),
    "swiftshader_atomic_vec2u": lambda r: "ext" in r.switches.get("lds-swiftshader", "").split(","),
    # patch 0026: a device's Metal renderer; patch 0027: every SwiftShader launch (GPU math, 8-bit filtering weights)
    "angle_shader_output": lambda r: r.switches.get("lds-angle-shader-output") == "msl:apple",
    "swiftshader_render": lambda r: r.switches.get("lds-swiftshader-render") == "math,filter8",
    "swiftshader_math_modes": lambda r: "--lds-swiftshader-render=math_precise,tan_rcp12,filter8" in r.args,
    "swiftshader_threads": lambda r: r.switches.get("lds-swiftshader-threads", "").isdigit(),  # the device's cores
    # patch 0073 with the stock variations switches: Google's seed for the Android Chrome identity, its client state
    "variations_client": lambda r: "--fake-variations-platform=android" in r.args
    and json.loads(base64.b64decode(r.switches.get("lds-variations-client", "e30=")))
    == {"form_factor": "phone", "cpu": "arm64", "os_version": "14.0.0", "hardware_class": "Pixel 8"},
    # patch 0028: WebGPU on SwiftShader on the GPU-less machine; the masked identity's adapter is a GPU's
    "webgpu_software": lambda r: "lds-webgpu-software" in r.switches and "--use-webgpu-adapter=swiftshader" in r.args,
    "webgpu_caps": lambda r: json.loads(base64.b64decode(r.switches["lds-webgpu-caps"])).get("fallback") is False,
    # its GL texture for the canvas: no Vulkan, so Skia rasters every 2D canvas on GL (as on Windows)
    "webgpu_canvas_gl": lambda r: "--use-vulkan=swiftshader" not in r.args and "lds-webgpu-software" in r.switches,
    # patch 0097: the Android identity's MediaRecorder AAC, Chrome's own feature turned on (FFmpeg's encoder)
    # a Mac or Windows host encodes AAC with the platform's encoder: patch 0097 has nothing to pass there
    "aac_encoder": lambda r: sys.platform.startswith(("darwin", "win"))
    or any(a.startswith("--enable-features=") and "PlatformAudioEncoder" in a for a in r.args),
    "webgl_identity": _has("lds-webgl-identity"),
    "webgl_identity_debug_shaders": lambda r: r.ident.get("debug_shaders") is True,
    "webgl_identity_caveat": lambda r: r.ident.get("performance_caveat") is False,
    "gpu_power_preference": lambda r: any("power" in i for i in r.idents),  # patch 0126: a Mac's second GPU
    "profile_noise": _has("lds-farbling-seed"),
    "profile_noise_readback": _has("lds-farbling-readback"),  # patch 0059, the profile's opt-in
    "noise_surfaces": _has("lds-noise-surfaces"),  # patch 0079: a lab profile noising some surfaces
    "battery_fixed": _has("lds-battery-fixed"),
    "webrtc_off": _has("lds-webrtc-off"),
    "strip_tracking_params": _has("lds-strip-tracking-params"),
    "webgpu_adapter_masked": _has("lds-webgpu-masked"),
    "screen": _has("lds-screen"),
    "viewport": lambda r: {"lds-viewport", "lds-mobile"} <= set(r.switches),
    "color_scheme": _has("lds-color-scheme"),
    "forced_colors": _has("lds-forced-colors"),
    "geolocation": _has("lds-geolocation"),
    "ipv4_only": _has("lds-ipv4-only"),
    "max_fps": lambda r: "lds-max-fps" in r.switches or "lds-frame-rate" in r.switches,
    "udp_relay": _has("lds-udp-relay"),
    "quic_udp_relay": _has("lds-quic-relay"),
    "proxy_locked": _has("lds-proxy-locked"),
    "switches_file": lambda r: "lds-switches-file" in r.switches and "lds-farbling-seed" in r.files,
    "switches_file_long": lambda r: "lds-system-colors" in r.files,  # the Mac profile's 3 KB of colors
    "widevine": lambda r: r.widevine,
    "widevine_switch": _has("lds-widevine"),
    "raster_arch": lambda r: r.switches.get("lds-raster-arch") == "arm64",  # the Android identity's class
    # Intel's estimates unless an identity names its vendor; arm64 has none (test_raster_arch.py)
    "raster_vendor": lambda r: r.switches.get("lds-raster-vendor") in (None, "intel"),
    # x64-ml4 on a CPU without AVX-512 (test_raster_arch.py); the Android identity here is arm64's, which it leaves
    "raster_ml4_model": lambda r: r.switches.get("lds-raster-arch") == "arm64",
    "libm_bionic": lambda r: r.switches.get("lds-libm") == "bionic",
    "font_platform": lambda r: r.switches.get("lds-font-platform") == "android",
    # Chrome on Windows' font: menu, status-bar, small-caption (the Windows profile's)
    "system_fonts": lambda r: r.switches.get("lds-system-fonts")
    == "menu:Segoe UI:12,small-caption:Segoe UI:12,status-bar:Segoe UI:12",
    "audio_arch": lambda r: r.switches.get("lds-audio-arch") == "arm64",  # the Android identity's class
    "libm_bionic_math": lambda r: r.switches.get("lds-libm") == "bionic"
    and r.accuracy.get("audio_arch") == "class",  # bionic's whole libm: Android's WebAudio is the class's
    "default_nan": _has("lds-arm-default-nan"),  # the Android identity's ARM CPU
    "api_platform": _has("lds-api-platform"),  # the Android profile's answers (patch 0040)
    # a phone's screen, window, toolbar, keyboard and touches (patches 0041-0043)
    "screen_avail": lambda r: r.switches.get("lds-screen-avail") == "0,0,412,890",
    "screen_label": lambda r: {"lds-screen-label", "lds-screen-internal"} <= set(r.switches),
    # the Windows profile's two screens, turned to 180 degrees at the start
    "screens": lambda r: len(json.loads(base64.b64decode(r.switches.get("lds-screens", "W10=")))) == 2,
    "screen_rotation": lambda r: r.switches.get("lds-screen-rotation") == "180",
    "browser_controls": lambda r: r.switches.get("lds-browser-controls") == "56",
    "viewport_pixels": lambda r: r.switches.get("lds-viewport-px") == "1082x2402",
    "virtual_keyboard": lambda r: r.switches.get("lds-virtual-keyboard") == "300",
    "orientation_lock": _has("lds-orientation-lock"),
    "touch_input": lambda r: r.switches.get("lds-touch-input") == "12,0.45,0,80",
    "keyboard_layout": lambda r: r.switches.get("lds-keyboard-layout") == "none",  # Android reports no layout
    "soft_keyboard": _has("lds-soft-keyboard"),
    # the device's sensors, battery, link, cameras, voices, speech recognition and WebAuthn (patches 0044-0048)
    "sensors": lambda r: r.switches.get("lds-sensors", "").startswith("agm,"),  # the Android phone at rest
    "battery_status": lambda r: r.switches.get("lds-battery") == "1,1,0,0",  # a desktop on mains
    "connection": lambda r: r.switches.get("lds-connection") == "wifi,inf",
    "camera_facing": lambda r: "lds-camera-facing" in r.switches or not r.cameras,  # needs the profile's camera
    "speech_voices": _has("lds-speech-voices"),
    "speech_recognition": lambda r: r.switches.get("lds-speech-recognition") == "no-speech",
    "webauthn_answers": _has("lds-webauthn"),
    # the device's codecs, media answers, display, system colors, wheel and platform UI (patch 0049)
    "codecs_deny": lambda r: r.switches.get("lds-codecs-deny") == "ac3",
    "media_containers": lambda r: r.switches.get("lds-media-containers") == "audio/3gpp",
    "hevc_software": lambda r: r.switches.get("lds-hevc-decoder") == "software",  # an Android identity
    "media_grid": _has("lds-media-grid"),
    "hardware_video": _has("lds-hardware-video"),
    "media_caps": _has("lds-media-caps"),
    "webrtc_codecs": _has("lds-webrtc-codecs"),  # patch 0087: the device's WebRTC video codecs
    "display_color": lambda r: r.switches.get("lds-display-color") == "srgb,1",  # an Android phone's class
    "system_colors": _has("lds-system-colors"),
    "wheel": lambda r: r.switches.get("lds-wheel") == "100",
    "barcode_formats": lambda r: r.switches.get("lds-barcode-formats", "").startswith("aztec,"),
    "barcode_none": lambda r: "--lds-barcode-formats=none" in r.args,
    "chrome_app": _has("lds-chrome-app"),  # patch 0193: an Android browser that is not Chrome
    "policy_denied": lambda r: r.switches.get("lds-policy-denied") == "idle-detection,keyboard-map",  # the same one
    "webxr": lambda r: r.switches.get("lds-xr") == "immersive-ar",
    "physical_memory": lambda r: r.switches.get("lds-physical-memory") == "8192",
    "icu_android": lambda r: r.switches.get("lds-icu-data") == "android",
    "frame_rate": lambda r: r.switches.get("lds-frame-rate") == "60",
    # patches 0050, 0052, 0053: the profile's own cameras (none here), a Mac's wheel, Android's font fallback
    "video_devices": lambda r: r.switches.get("lds-video-devices") == "",
    "wheel_mac": lambda r: "--lds-wheel=mac" in r.args,  # the Mac profile's
    "font_fallback": lambda r: "lds-font-fallback" in r.switches or not r.android_fonts,  # needs fonts.xml's files
    # an Apple Silicon Mac's WebAudio and libm stand-in (patch 0056)
    "audio_arch_apple": lambda r: "--lds-audio-arch=arm64-apple" in r.args,
    "libm_cr": lambda r: "--lds-libm=cr" in r.args,
    "automation_stealth": _has("lds-automation-stealth"),  # patch 0063: the profile's automation in stealth mode
}


async def test_launch_uses_every_feature_of_the_rm_build(api, container, tmp_path, monkeypatch, x86_host, linux_gpu_host):
    """Every feature of the candidate build's lds-build.json is known to the backend, and each one the backend can use
    reaches the launch: three profiles (everything on through a SOCKS5 proxy with UDP on a GPU-less machine; WebRTC
    off; masked GPU with no bucket) on a build with exactly those features."""
    from lds.runtime.browser import emulation

    features = json.loads(RM_MANIFEST.read_text())["features"] if RM_MANIFEST.is_file() else RM_FEATURES
    if "widevine" in features and "widevine_switch" not in features:
        # a CDM without patch 0030 (the deployed -wv build): LDS refuses every launch on it
        # (test_storage_options.test_widevine_fails_closed_and_off_keeps_component_updates); the rest still must reach one
        features = [*features, "widevine_switch"]
    assert not emulation.NATIVE_FEATURES & emulation.BUILD_ONLY_FEATURES and set(USES) == emulation.NATIVE_FEATURES
    known = emulation.NATIVE_FEATURES | emulation.BUILD_ONLY_FEATURES | emulation.GATED_FEATURES
    assert set(features) - known == set()  # nothing unknown
    build = await fake_build(container, tmp_path, features)
    seed = tmp_path / "seed.json"  # Google's seed of the Chrome identity's platform (lds.services.variations)

    async def seed_file(*_a):
        return seed

    monkeypatch.setattr(variations, "seed_file", seed_file)
    socks_udp = (await network(api, proxy={"host": "127.0.0.1", "port": 1, "udp_associate": True}))["id"]
    everything = {
        "client_hints": {"platform": "Android", "platform_version": "14.0.0", "mobile": True, "model": "Pixel 8",
                         "brand": "Google Chrome", "full_version": "157.0.8103.42"},
        "platform": "Linux armv81", "hardware_concurrency": 8, "device_memory": 8, "color_depth": 30,
        "timezone": "Europe/Berlin", "vendor": "Google Inc.", "locale": "de-DE", "languages": ["de-DE", "de"],
        "follow_exit": False,  # its own place on an unlocated test network (else the fallback's)
        "keep_active": True, "webgl_identity": {"mode": "masked"}, "webgpu": "gpu",  # new profiles: off by default
        "noise": "profile", "battery": "fixed",
        "noise_readback": "profile_noise_readback" in features,  # the opt-in fails closed on a build without it
        **({"noise_surfaces": ["canvas", "audio"]} if "noise_surfaces" in features else {}),  # patch 0079
        "strip_tracking_params": True, "screen": {"width": 412, "height": 915}, "mobile": True,
        "viewport": {"width": 412, "height": 915}, "color_scheme": "dark", "forced_colors": "active",
        "viewport_pixels": {"width": 1082, "height": 2402},  # patch 0130: a phone's view in its screen's pixels
        "geolocation": {"latitude": 52.52, "longitude": 13.4}, "ip_family": "ipv4", "max_fps": 60,
        "disable_background_networking": True, "enable_widevine": "widevine" in features,
        "webgl_caps": {"precision": {"VERTEX_SHADER.MEDIUM_FLOAT": [15, 15, 10]}}, "webgl_max_contexts": 8,
        "webgl_render": {"packed_rgba8": {"RGBA4": True}}, "webgpu_caps": {"subgroup_sizes": [16, 16]},
        "media_hw": ["h264", "vp9"],
        "screen_avail": {"x": 0, "y": 0, "width": 412, "height": 890}, "screen_label": "Built-in screen",
        "screen_internal": True, "camera_facing": {"LDS Cam": "user"},
        "speech_voices": [{"name": "English United States", "lang": "en-US"}],
        "codecs_deny": ["ac3"], "media_containers": ["audio/3gpp"],
        "system_colors": {"light": {"highlight": "b3d7ffff"}}, "wheel_delta": 100,
        "media_grid": {"decode/h264": "EEEEEESS", "hw_encode/h264": "11111xxx"},
        "webrtc_codecs": {"send": [["VP8", ""]], "receive": [["VP8", ""], ["VP9", "profile-id=0"]]},
    }  # fmt: skip
    no_gpu = {"gpu.hardware": False, "gpu.unmasked_vendor": None, "gpu.unmasked_renderer": None}
    runs = []
    for net, env, baseline in [
        (socks_udp, everything, no_gpu),  # WebGL auto: SwiftShader with the software bucket's identity
        (None, {"webrtc_policy": "off", "battery": "host"}, None),  # a desktop's battery: on mains
        (None, {"webgl_identity": {"mode": "masked"}}, None),  # GPU not checked: no bucket, empty GPUAdapterInfo
        (None, {"shader_precision": "highp", "webgl_render": {"math_precise": True, "tan_rcp": True, "uniform_alignment": 16}},
         no_gpu),  # a desktop class on SwiftShader: mediump as highp; an Apple GPU's sin, a Mali's tan
        (None, {"webgl_identity": {"mode": "device", "unmasked_renderer": MAC_RENDERER}}, no_gpu),
        (None, {"webgl_identity": {"mode": "device", "unmasked_renderer": MAC_RENDERER,  # Metal translations
                                   "power": {"high-performance": {"unmasked_renderer": AMD_RENDERER}}}}, None),
        # an Apple Silicon Mac: its wheel too, and memory for Chrome's built-in model
        (None, {"client_hints": {"platform": "macOS", "architecture": "arm", "brand": "Google Chrome"},
                "device_memory": 16}, None),
        (None, {"client_hints": {"platform": "Android"}, "mobile": True, "barcode_formats": [], "chrome_app": True,
                "policy_denied": ["idle-detection", "keyboard-map"]}, None),
        (None, WINDOWS_TWO_SCREENS, no_gpu),  # Windows' system fonts, two screens, turned; SwiftShader's bucket
    ]:
        monkeypatch.setattr(container.browsers, "host_gpu", lambda _b, *_where, seen=baseline: asyncio.sleep(0, seen))
        env = {"noise_readback": everything["noise_readback"], **env}  # new profiles' default: on, if the build has it
        body = {"name": "f", "network_id": net, "browser_build_id": build, "environment": env,
                "automation": {"cdp_enabled": True, "stealth": "automation_stealth" in features}}  # fmt: skip
        p = (await api.post("/profiles", json=body)).json()
        runs.append(((await container.browsers._build_spec(await container.profiles.get(p["id"])))[0], p))
    switches, files = {}, {}
    for s, _ in reversed(runs):  # the first profile's values win; every profile's switches file counts
        switches |= {a[2:].partition("=")[0]: a.partition("=")[2] for a in host_argv(s) if a.startswith("--lds-")}
        files |= s.file_switches
    spec, p = runs[0]
    found = {**switches, **files}
    run = SimpleNamespace(
        switches=found,
        args=[a for s, _ in runs for a in host_argv(s)],
        files=files,
        ua=json.loads(base64.b64decode(found["lds-ua-metadata"])) if "lds-ua-metadata" in found else {},
        ident=json.loads(base64.b64decode(found.get("lds-webgl-identity", "e30="))),
        params=p["compatibility"]["params"],
        accuracy=p["compatibility"]["accuracy"],
        issues=codes(p),
        widevine=spec.environment["enable_widevine"] and "--disable-component-update" not in spec.args,  # updates
        android_fonts="FONTCONFIG_FILE" in spec.env,  # the Android profile's fonts.xml found files here
        cameras=any(p.get("camera_id") for _, p in runs),
        caps=[json.loads(base64.b64decode(c)) for s, _ in runs if (c := {**s.file_switches, **{
            a[2:].partition("=")[0]: a.partition("=")[2] for a in host_argv(s)}}.get("lds-webgl-caps"))],
        idents=[json.loads(base64.b64decode(c)) for s, _ in runs if (c := {**s.file_switches, **{
            a[2:].partition("=")[0]: a.partition("=")[2] for a in host_argv(s)}}.get("lds-webgl-identity"))],
    )
    unused = sorted(f for f in features if f in USES and not USES[f](run))
    assert unused == [], (unused, sorted(found), run.ident)


@pytest.mark.parametrize(
    ("platform", "brand", "memory", "cores", "on"),
    [
        ("macOS", "Google Chrome", 16, 8, True),
        ("Windows", "Google Chrome", 32, 4, True),
        ("Windows", "Google Chrome", 8, 8, False),  # below Chrome's requirement
        ("Windows", "Google Chrome", 16, 2, False),
        ("Windows", "Google Chrome", None, 8, False),  # not told
        ("macOS", "Microsoft Edge", 16, 8, False),  # another browser's own model
        ("Android", "Google Chrome", 16, 8, False),
        ("Linux", "Google Chrome", 16, 8, False),
    ],
)
def test_built_in_model_needs_a_capable_desktop_chrome(platform, brand, memory, cores, on):
    from lds.runtime.browser import emulation

    env = BrowserEnvironmentConfig(client_hints={"platform": platform, "brand": brand}, device_memory=memory,
                                   hardware_concurrency=cores)  # fmt: skip
    for features in (frozenset({"ai_models"}), frozenset()):
        assert ("--lds-ai-models" in emulation.native_flags(env, features)) is (on and bool(features))


def test_every_profile_launches_without_the_field_trial_testing_config():
    """The unbranded build applies fieldtrial_testing_config.json unless told not to: every profile gets
    the stock switch. Its study SkipListAccountsWithoutGaiaCookies had hidden a start request: J9's quiet start
    turns that stock feature on itself, in the one --enable-features."""
    from lds.runtime.browser import emulation
    from lds.schemas.environment import BrowserEnvironmentConfig

    plain = emulation.chromium_flags(BrowserEnvironmentConfig())
    assert "--disable-field-trial-config" in plain and not any(f.startswith("--enable-features=") for f in plain)
    quiet = emulation.chromium_flags(BrowserEnvironmentConfig(disable_background_networking=True,
                                                              global_privacy_control=True))  # fmt: skip
    assert [f for f in quiet if f.startswith("--enable-features=")] == [
        "--enable-features=GlobalPrivacyControlForce,SkipListAccountsWithoutGaiaCookies"
    ]


async def test_a_runtime_that_dies_before_its_socket_is_a_failed_start_not_running(tmp_path):
    """The browser died before the runtime's control socket answered "running": the start fails with the runtime's
    own reason (its status file), never RUNNING."""
    status = tmp_path / "runtime-status.json"
    status.write_text(json.dumps({"reason": "failed", "code": "browser_exited_at_start",
                                  "message": "Chromium exited with code 21 during start"}))  # fmt: skip
    mgr = SimpleNamespace(socket_path=lambda _p: tmp_path / "p.sock", status_path=lambda _p: status)
    proc = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass")
    await proc.wait()
    with pytest.raises(LdsError) as e:
        await manager_mod.BrowserRuntimeManager._wait_ready(mgr, "p", proc.pid, proc)
    assert e.value.code == "browser_exited_at_start" and "code 21" in e.value.message


def test_a_google_chrome_identity_never_sends_gpc_and_brave_does():
    """Real Google Chrome sends no Sec-GPC: the profile's setting applies to Brave and the rest."""
    from lds.runtime.browser import emulation
    from lds.schemas.environment import BrowserEnvironmentConfig

    def gpc(brand):
        env = BrowserEnvironmentConfig(global_privacy_control=True, client_hints={"brand": brand, "platform": "Windows"})
        return any("GlobalPrivacyControlForce" in f for f in emulation.chromium_flags(env))

    assert not gpc("Google Chrome") and gpc("Brave")
