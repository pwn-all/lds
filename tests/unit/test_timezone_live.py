"""the zone of a profile that follows its exit moves to a new exit's mid-session, natively. Chromium patch
0091 (timezone_live) reads the runtime host's zone file, patch 0094 (languages_live) its languages file: a new exit in a
country of other languages moves navigator.languages and Accept-Language too (the Intl locale stays the start's, as in
Chrome until a restart); the manager re-checks a rotating proxy's exit (network.exit_recheck_s); a WebKitGTK session takes the zone at its next
navigation (runner.py)."""

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from lds.core.errors import LdsError
from lds.runtime.browser.manager import BrowserRuntimeManager
from lds.runtime.host import RuntimeHost
from lds.runtime.spec import RuntimeSpec
from lds.schemas.network import NetworkBody

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("patchtool", REPO / "native/chromium/patchtool.py")
pt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pt)


def runtime(tmp_path, features=("timezone", "timezone_live"), zone="America/New_York"):
    spec = RuntimeSpec(profile_id="p", chrome_path="/bin/false", args=[], env={"TMPDIR": str(tmp_path)},
                       user_data_dir="/x", lock_path="/x", log_dir="/x", socket_path="/nonexistent/s",
                       status_path="/x", environment={"timezone": zone}, native_features=list(features))  # fmt: skip
    return RuntimeHost(spec, install_signal_handlers=False)


async def test_the_runtime_hands_the_browser_a_zone_file_and_rewrites_it(tmp_path):
    host = runtime(tmp_path)
    zone = tmp_path / "lds-timezone"
    assert f"--lds-timezone-file={zone}" in host._argv() and zone.read_text() == "America/New_York\n"
    assert await host.m_timezone_update({"timezone": "America/Chicago"}) == {"timezone": "America/Chicago",
                                                                           "error": None}  # fmt: skip
    assert zone.read_text() == "America/Chicago\n" and host.env.timezone == "America/Chicago"
    with pytest.raises(LdsError) as err:
        await host.m_timezone_update({"timezone": "Mars/Olympus_Mons"})
    assert err.value.code == "bad_params" and zone.read_text() == "America/Chicago\n"
    old = runtime(tmp_path, features=("timezone",))  # a build without patch 0091
    assert not any(a.startswith("--lds-timezone-file") for a in old._argv())
    assert (await old.m_timezone_update({"timezone": "Asia/Tokyo"}))["error"]


async def test_the_runtime_hands_the_browser_a_languages_file_and_rewrites_it(tmp_path):
    host = runtime(tmp_path, features=("timezone", "timezone_live", "languages_live"))
    langs = tmp_path / "lds-languages"
    assert f"--lds-languages-file={langs}" in host._argv() and langs.read_text() == "en-US\nen-US,en\n"
    got = await host.m_timezone_update({"timezone": "Europe/Berlin", "languages": ["de-DE", "de", "en-US", "en"],
                                        "locale": "de"})  # fmt: skip
    assert got == {"timezone": "Europe/Berlin", "languages": ["de-DE", "de", "en-US", "en"], "error": None}
    # the Intl locale stays the start's (Chrome's is its UI locale: a change of languages leaves it until a restart)
    assert langs.read_text() == "en-US\nde-DE,de,en-US,en\n" and host.env.locale == "en-US"
    zone_only = runtime(tmp_path / "z", features=("timezone", "timezone_live"))  # a build without patch 0094
    (tmp_path / "z").mkdir()
    assert not any(a.startswith("--lds-languages-file") for a in zone_only._argv())
    assert "no live languages" in (await zone_only.m_timezone_update({"timezone": "Europe/Berlin",
                                                                      "languages": ["de-DE"]}))["error"]  # fmt: skip


def test_the_languages_go_through_the_prefs_where_they_follow_the_exit():
    """--accept-lang is a command-line pref above the profile's own: with patch 0094 the languages are the prefs' only,
    so the browser can move them; an older build keeps the switch."""
    from lds.runtime.browser import emulation
    from lds.schemas.environment import BrowserEnvironmentConfig

    env = BrowserEnvironmentConfig(languages=["de-DE", "de"], locale="de")
    assert "--accept-lang=de-DE,de" in emulation.chromium_flags(env)
    assert not any(f.startswith("--accept-lang") for f in emulation.chromium_flags(env, {"languages_live"}))
    assert emulation.profile_prefs(env, "block")["intl"] == {"selected_languages": "de-DE,de",
                                                             "accept_languages": "de-DE,de"}  # fmt: skip


def test_only_proxies_and_ssh_take_an_exit_recheck_of_a_minute_or_more():
    proxy = {"name": "n", "kind": "socks5", "proxy": {"host": "127.0.0.1", "port": 1}}
    assert NetworkBody.model_validate({**proxy, "exit_recheck_s": 300}).exit_recheck_s == 300
    for bad in ({**proxy, "exit_recheck_s": 5},
                {"name": "w", "kind": "wireguard", "wireguard": {}, "exit_recheck_s": 300}):  # fmt: skip
        with pytest.raises(ValidationError):
            NetworkBody.model_validate(bad)


class Networks:
    def __init__(self, reports):
        self.reports, self.tests = list(reports), []

    async def get(self, _id):
        return SimpleNamespace(config={"exit_recheck_s": 0.001})

    async def test(self, network_id, req, actor, geoip, asn, trigger):
        self.tests.append((network_id, req.ip_echo_url, geoip, trigger))
        return {"summary": self.reports.pop(0)} if self.reports else {"summary": {}}


async def test_a_new_exit_in_another_zone_moves_the_running_browser(monkeypatch):
    """The follower asks the network's IP check every exit_recheck_s; only a new exit IP in another zone is sent to
    the runtime (timezone.update); one the runtime did not take is sent again, and a runtime without patch 0091
    ends it."""
    nets = Networks([{"ip": "198.51.100.1", "timezone": "America/New_York"},  # the start's exit
                     {"ip": "198.51.100.2", "timezone": "America/New_York"},  # rotated, same zone
                     {"ip": "198.51.100.3", "timezone": "America/Chicago"},  # rotated into another zone: not taken
                     {"ip": "198.51.100.3", "timezone": "America/Chicago"},  # the same exit again: taken
                     {"ip": "198.51.100.4", "timezone": "Europe/Berlin"}])  # fmt: skip
    calls = []

    async def apply(got):
        zone = got["timezone"]
        calls.append(("timezone.update", zone))
        if len(calls) == 1:
            raise LdsError("runtime_unreachable", "the runtime did not answer")
        return "no patch" if len(calls) > 2 else None

    async def settings(_c):
        return SimpleNamespace(ip_echo_url="https://echo.example/", ip_echo_field=None, geo_url="",
                               geoip_db="/x/city.mmdb", geoip_asn_db="")  # fmt: skip

    monkeypatch.setattr("lds.services.diag_settings.load", settings)
    events = []
    me = SimpleNamespace(networks=nets, socket_path=lambda _p: Path("/s"), exit_applied={},
                         bus=SimpleNamespace(publish=lambda *a, **kw: events.append(kw)))  # fmt: skip
    follow = BrowserRuntimeManager.follow_exit_zone(me, "p", "n", "America/New_York", "198.51.100.1", apply)
    await asyncio.wait_for(follow, 5)
    assert [c[1] for c in calls] == ["America/Chicago", "America/Chicago", "Europe/Berlin"]
    assert events == [{"id": "p", "timezone": "America/Chicago"}]
    assert {t[3] for t in nets.tests} == {"recheck"} and nets.tests[0][2] == Path("/x/city.mmdb")


async def test_a_new_exit_in_another_country_moves_the_languages_too(monkeypatch):
    """With the profile's languages (it follows the exit, patch 0094) a new exit in the same zone but another country
    moves them, a new exit of the same languages does not (Austria: Chrome in German starts with de-DE's list);
    the Device Lab verify expects them from then on."""
    nets = Networks([{"ip": "198.51.100.2", "timezone": "Europe/Berlin", "country_code": "DE"},  # the same languages
                     {"ip": "198.51.100.5", "timezone": "Europe/Berlin", "country_code": "AT"},  # Chrome's same list
                     {"ip": "198.51.100.3", "timezone": "Europe/Berlin", "country_code": "NL"},  # same zone, Dutch
                     {"ip": "198.51.100.4", "timezone": "Europe/Paris", "country_code": "FR"}])  # fmt: skip
    sent = []

    async def apply(got):
        sent.append((got["timezone"], got.get("languages"), got.get("locale")))
        return "stop" if len(sent) == 2 else None

    async def settings(_c):
        return SimpleNamespace(ip_echo_url="https://echo.example/", ip_echo_field=None, geo_url="",
                               geoip_db="/x/city.mmdb", geoip_asn_db="")  # fmt: skip

    monkeypatch.setattr("lds.services.diag_settings.load", settings)
    me = SimpleNamespace(networks=nets, exit_applied={"p": {"timezone": "Europe/Berlin"}},
                         bus=SimpleNamespace(publish=lambda *a, **kw: None))  # fmt: skip
    follow = BrowserRuntimeManager.follow_exit_zone(me, "p", "n", "Europe/Berlin", "198.51.100.1", apply,
                                                    languages=["de", "de-DE", "en-US", "en"], os_name="windows")
    await asyncio.wait_for(follow, 5)
    assert sent == [("Europe/Berlin", ["nl", "nl-NL", "en-US", "en"], "nl"),
                    ("Europe/Paris", ["fr", "fr-FR", "en-US", "en"], "fr")]  # fmt: skip
    assert me.exit_applied["p"]["languages"] == ["nl", "nl-NL", "en-US", "en"]  # the one the runtime took
    assert "locale" not in me.exit_applied["p"]  # the verify expects the start's Intl locale, as Chrome keeps it


async def test_the_runtime_is_sent_the_languages_without_a_locale(monkeypatch):
    sent = []

    async def call(sock, method, params, timeout):
        sent.append((method, params))
        return {"error": None}

    monkeypatch.setattr("lds.runtime.browser.manager.control.call", call)
    me = SimpleNamespace(socket_path=lambda pid: f"/run/{pid}.sock")
    got = {"timezone": "Europe/Paris", "languages": ["fr-FR", "fr"], "locale": "fr", "speech_voices": [{"name": "x"}]}
    assert await BrowserRuntimeManager._runtime_zone(me, "p", got) is None
    assert sent == [("timezone.update", {"timezone": "Europe/Paris", "languages": ["fr-FR", "fr"]})]


async def test_only_a_zone_that_follows_the_exit_is_followed():
    started = []
    me = SimpleNamespace(_exit_followers={}, follow_exit_zone=lambda *a, **kw: _record(started, (*a, kw)))
    spec = SimpleNamespace(environment={"timezone": "Europe/Berlin", "languages": ["de-DE", "de"]},
                           native_features=["timezone", "timezone_live"])  # fmt: skip
    for env, net, feats, want in [
        ({}, "n", spec.native_features, True),  # follow_exit by default
        ({"follow_exit": False}, "n", spec.native_features, True),  # no zone of its own: the exit's
        ({"follow_exit": False, "timezone": "Asia/Tokyo"}, "n", spec.native_features, False),  # its own zone
        ({}, None, spec.native_features, False),  # no network: this machine's exit
        ({}, "n", ["timezone"], False),  # a build without patch 0091
    ]:
        me._exit_followers.clear()
        p = SimpleNamespace(id="p", environment=env, network_id=net)
        BrowserRuntimeManager._follow_exit(me, p, SimpleNamespace(**{**vars(spec), "native_features": feats}), None)
        assert ("p" in me._exit_followers) is want, env
        for t in me._exit_followers.values():
            await t
    started.clear()
    for env, feats, langs in [({}, ["timezone_live", "languages_live"], ["de-DE", "de"]),  # it follows: its languages
                              ({"follow_exit": False}, ["timezone_live", "languages_live"], None),  # the zone only
                              ({}, ["timezone_live"], None)]:  # a build without patch 0094  # fmt: skip
        me._exit_followers.clear()
        p = SimpleNamespace(id="p", environment=env, network_id="n")
        BrowserRuntimeManager._follow_exit(me, p, SimpleNamespace(**{**vars(spec), "native_features": feats}), None)
        await me._exit_followers["p"]
        assert started.pop()[-1]["languages"] == langs, env


async def _record(log, args):
    log.append(args)


def test_patch_0091_follows_the_profiles_zone_only():
    """Text of the patch: the browser's monitor drops this host's zone changes and reads the file; the renderer's
    override follows the monitor; a later renderer starts with the zone of now; the file needs the start zone."""
    (patch,) = [p for p in pt.series() if "timezone_live" in p.features]
    files = {path: "\n".join(added) for path, (_new, added) in pt.parse(patch.text).items()}
    monitor = files["services/device/time_zone_monitor/time_zone_monitor.cc"]
    assert "if (lds_zone_) {\n    return;  // patch 0091" in monitor and "base::Seconds(1)" in monitor
    assert "*zone == icu::TimeZone::getUnknown()" in monitor  # an unknown zone is ignored, not applied
    assert "LdsFollowProfileZone(file_task_runner_)" in files["services/device/device_service.cc"]
    blink = files["third_party/blink/renderer/core/timezone/timezone_controller.cc"]
    assert "lds_follows && HasTimeZoneOverride()" in blink and "SetIcuTimeZoneAndNotifyV8(timezone_id)" in blink
    assert 'AppendSwitchASCII("lds-timezone", utf8)' in files["content/browser/child_process_launcher.cc"]
    assert "icu::TimeZone::adoptDefault" in files["content/app/content_main_runner_impl.cc"]
    row = files["content/app/lds_switches_c.inc"]
    assert '.name = "lds-timezone-file"' in row and '.needs = "lds-timezone"' in row


def test_patch_0094_moves_the_prefs_only():
    """Text of the patch: the browser reads the file every second on the thread pool and sets Chrome's own language
    prefs (their observers carry them to pages and Accept-Language); the Intl locale of every renderer stays the
    start's --lds-locale, as Chrome's stays its UI locale; the file must be an absolute path."""
    (patch,) = [p for p in pt.series() if "languages_live" in p.features]
    files = {path: "\n".join(added) for path, (_new, added) in pt.parse(patch.text).items()}
    main = files["chrome/browser/chrome_browser_main.cc"]
    assert "language::prefs::kSelectedLanguages" in main and "language::prefs::kAcceptLanguages" in main
    assert "base::MayBlock()" in main and "base::Seconds(1)" in main and "prefs_->SetString(pref, lines[1])" in main
    assert 'HasSwitch("lds-languages-file")' in main and "is_initial_profile" in main
    assert "lines[0]" not in main and "LdsLiveLocale" not in patch.text and "CleanupSpares" not in patch.text
    assert set(files) == {"chrome/browser/chrome_browser_main.cc", "content/app/lds_switches_c.inc"}
    row = files["content/app/lds_switches_c.inc"]
    assert '.name = "lds-languages-file"' in row and "IsAbsolute()" in row
