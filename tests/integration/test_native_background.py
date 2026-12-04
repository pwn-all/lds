"""A profile with environment.disable_background_networking (every new profile) asks nobody for anything
the page or the user did not cause. Chromium 157 with the stock --disable-background-networking and
--disable-component-update still contacts Google within the first second of a start: the network time
(clients2.google.com/time), a spell-check dictionary (redirector.gvt1.com, en-us-*.bdic), a preconnect to the search
engine (www.google.com/, then every minute) and the AI Mode eligibility check (www.google.com/async/folae?udm=50). LDS
turns those off with stock features (emulation.QUIET_START) and the stock spell-check pref (no default dictionary);
spell check the user turns on for a language still downloads its dictionary.

LDS profiles on the build LDS_NATIVE_CHROME names (headed on Xvfb, LDS's default without a display, and headless), each
with a NetLog: a default profile opens a local page and stays idle for two minutes. Control: the same start without
those switches and the pref shows each request, so the check sees them.
"""

import asyncio
import json
import re
import sys
from pathlib import Path

import psutil
import pytest

from tests.conftest import chromium_or_skip
from tests.integration.test_native_network import serve
from tests.integration.test_native_switches import FEATURES, NATIVE

pytestmark = [pytest.mark.chromium, pytest.mark.skipif(not FEATURES, reason="no LDS Chromium build")]

IDLE = 120  # seconds after the page loaded
# Each trigger's request, as the stock start makes it (control)
STOCK = {
    "network time": r"^http://clients2\.google\.com/time/1/current\?",
    "spell-check dictionary": r"^https://redirector\.gvt1\.com/edgedl/chrome/dict/en-us-[\d-]+\.bdic$",
    "search engine preconnect": r"^https://www\.google\.com/$",
    "AI Mode eligibility": r"^https://www\.google\.com/async/folae\?.*udm=50",
}


@pytest.fixture
def settings(settings):
    settings.chromium_path = NATIVE
    return settings


def netlog(path: Path) -> dict:
    text = path.read_text()
    for tail in ("", "]}", "}]}"):  # a log that was not finished (killed browser)
        try:
            return json.loads(text.rstrip().rstrip(",") + tail)
        except ValueError:
            continue
    raise AssertionError(f"unreadable NetLog {path}")


REQUEST = "URL_REQUEST_START_JOB"


def contacted(path: Path, page_port: int) -> list[tuple[str, str]]:
    """(event, value) of what the browser asked for or connected to, except the page's own server: request and
    preconnect URLs, DNS names, TCP connects and UDP datagrams. (Chromium's IPv6 probe, a UDP connect() to
    2001:4860:4860::8888 that sends nothing, is no datagram.)"""
    log = netlog(path)
    names = {v: k for k, v in log["constants"]["logEventTypes"].items()}
    keys = {
        REQUEST: "url",
        "HTTP_STREAM_JOB_CONTROLLER": "url",  # requests and preconnects
        "HOST_RESOLVER_MANAGER_REQUEST": "host",
        "TCP_CONNECT_ATTEMPT": "address",
        "UDP_BYTES_SENT": "address",
    }
    out = set()
    for e in log["events"]:
        event = names.get(e["type"], "")
        value = (e.get("params") or {}).get(keys[event]) if event in keys else None
        if isinstance(value, str) and f"127.0.0.1:{page_port}" not in value:
            out.add((event, value))
    return sorted(out)


async def started(api, name: str, env: dict) -> str:
    p = (await api.post("/profiles", json={"name": name, "environment": env})).json()
    assert p["compatibility"]["params"]["disable_background_networking"] == "NATIVE", p["compatibility"]
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.json()["status"] == "RUNNING", r.text
    return p["id"]


async def test_a_default_profile_asks_nobody_for_anything_while_it_idles(api, container, monkeypatch, tmp_path):
    chromium_or_skip()  # a regular user (sandbox)
    from lds.runtime import control
    from lds.runtime.browser import emulation
    from lds.runtime.browser.manager import display_available, xvfb_path

    flags = emulation.chromium_flags
    logs: list[Path] = []

    def with_netlog(env, features=()):
        logs.append(tmp_path / f"net{len(logs)}.json")
        return [*flags(env, features), f"--log-net-log={logs[-1]}"]

    monkeypatch.setattr(emulation, "chromium_flags", with_netlog)
    page = serve("page")
    url = f"http://127.0.0.1:{page.server_port}/"
    try:
        quiet = {}  # headed where a window can show: a display or Xvfb (not a Windows service or SSH session)
        if display_available() or xvfb_path():
            quiet["headed (Xvfb)"] = await started(api, "quiet headed", {"headless": False})
        quiet["headless"] = await started(api, "quiet headless", {"headless": True})
        for mode, pid in quiet.items():
            sock = container.browsers.socket_path(pid)
            assert (await control.call(sock, "navigate", {"url": url}))["ok"]
            browser = (await api.get(f"/profiles/{pid}/runtime")).json()["browser_pid"]
            assert ("--headless=new" in psutil.Process(browser).cmdline()) is (mode == "headless"), mode
        await asyncio.sleep(IDLE)
        for pid in quiet.values():
            await api.post(f"/profiles/{pid}/stop")
        quiet_logs = dict(zip(quiet, logs, strict=True))

        # the user turned spell check on for en-US (stored in the profile): its dictionary downloads, nothing else
        p = (await api.post("/profiles", json={"name": "spell check", "environment": {"headless": True}})).json()
        prefs = container.profiles.paths(p["id"]).user_data / "Default" / "Preferences"
        prefs.parent.mkdir(parents=True, exist_ok=True)
        prefs.write_text(json.dumps({"spellcheck": {"dictionaries": ["en-US"]}}))
        assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
        await asyncio.sleep(15)
        await api.post(f"/profiles/{p['id']}/stop")
        assert json.loads(prefs.read_text())["spellcheck"]["dictionaries"] == ["en-US"]  # LDS kept the user's choice
        spell = logs[-1]

        # control: the stock start (no QUIET_START, Chromium's own default dictionary)
        monkeypatch.setattr(emulation, "QUIET_START", ())
        profile_prefs = emulation.profile_prefs
        monkeypatch.setattr(
            emulation, "profile_prefs", lambda env, tpc: {**profile_prefs(env, tpc), "spellcheck": {"dictionary": None}}
        )
        stock = await started(api, "stock", {"headless": True})
        await asyncio.sleep(15)
        await api.post(f"/profiles/{stock}/stop")
        stock_log = logs[-1]
    finally:
        page.shutdown()

    seen = [v for _e, v in contacted(stock_log, page.server_port)]
    # Windows and macOS spell-check with the OS's checker and load a Hunspell dictionary only on demand, for a
    # language the OS lacks: no start downloads one there (the Windows build turns on none under
    # --disable-background-networking, win-0090), so only Linux's start shows that request
    hunspell = sys.platform.startswith("linux")
    stock_requests = {k: v for k, v in STOCK.items() if hunspell or k != "spell-check dictionary"}
    missing = [what for what, rx in stock_requests.items() if not any(re.search(rx, u) for u in seen)]
    assert missing == [], (missing, seen)  # the check sees each request of the stock start
    for mode, log in quiet_logs.items():
        assert contacted(log, page.server_port) == [], mode
    requests = [v for e, v in contacted(spell, page.server_port) if e == REQUEST]
    assert any(re.search(STOCK["spell-check dictionary"], u) for u in requests) or not hunspell, requests
    # the dictionary and its redirect to a gvt1.com mirror, nothing else
    assert [u for u in requests if "gvt1.com/edgedl/chrome/dict/en-us-" not in u] == [], requests
