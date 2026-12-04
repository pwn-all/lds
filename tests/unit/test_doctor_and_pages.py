import asyncio
import sys

import pytest

from lds.runtime.browser.supervisor import Supervisor
from lds.schemas.environment import BrowserEnvironmentConfig


async def test_doctor_completes_and_does_not_call_itself(container):
    report = await asyncio.wait_for(container.extras["diagnostics"].doctor(), 120)
    names = [c["name"] for c in report["checks"]]
    assert "python" in names and "secrets" in names and names.count("python") == 1
    wk = next(c for c in report["checks"] if c["name"] == "webkit")  # the WebKit backend says what it runs on, or why not
    assert wk["status"] in ("ok", "missing") and wk["message"] and (wk["status"] == "ok") == (wk["hint"] is None)
    import shutil
    import sys

    if sys.platform == "linux" and shutil.which("fc-list"):  # fewer fonts than a Linux desktop is a warning
        fonts = next(c for c in report["checks"] if c["name"] == "fonts")
        assert fonts["status"] in ("ok", "warning") and "font families" in fonts["message"]
        assert (fonts["status"] == "ok") == (fonts["hint"] is None)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux's cgroup (Windows: the job object's rate)")
async def test_doctor_says_whether_webkit_cpu_throttling_has_a_delegated_cgroup(container, monkeypatch):
    from lds.platform.linux import cgroup

    for state, want in (((False, f"{cgroup.NEEDS}: /sys/fs/cgroup/x is not delegated to LDS"), "missing"),
                        ((True, "/sys/fs/cgroup/system.slice/lds.service"), "ok")):  # fmt: skip
        monkeypatch.setattr(cgroup, "status", lambda state=state: state)
        report = await asyncio.wait_for(container.extras["diagnostics"].doctor(), 120)
        row = next(c for c in report["checks"] if c["name"] == "cgroup_cpu")
        assert row["status"] == want and state[1] in row["message"], row
        assert (row["hint"] is None) if want == "ok" else "Delegate=yes" in row["hint"], row


async def test_doctor_says_how_to_get_the_safari_tls_fingerprint_for_webkit_sessions(container, monkeypatch):
    from lds.runtime import tls_proxy

    # (curl_cffi importable, it has safari270): an older curl_cffi (0.7-0.16) lacks the newest Safari targets
    for here, newest, want in ((False, False, "missing"), (True, False, "warning"), (True, True, "ok")):
        monkeypatch.setattr(tls_proxy, "available", lambda here=here: here)
        monkeypatch.setattr(tls_proxy, "supports", lambda _t, newest=newest: newest)
        report = await asyncio.wait_for(container.extras["diagnostics"].doctor(), 120)
        row = next(c for c in report["checks"] if c["name"] == "tls")
        assert row["status"] == want and "WebKit Device Lab sessions" in row["message"], row
        assert (row["hint"] is None) if want == "ok" else "local-device-studio[tls]" in row["hint"], row
        assert ("curl_cffi>=0.17" in row["message"]) == (want == "warning"), row


def test_the_cli_doctor_prints_the_tls_check(settings, monkeypatch, capsys):
    from argparse import Namespace

    from lds.cli.main import cmd_doctor
    from lds.runtime import tls_proxy
    from lds.runtime.browser import discovery

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(discovery, "candidate_paths", lambda extra=None, opt=None: [])
    for here, newest, want in ((False, False, "MISSING"), (True, False, "WARNING"), (True, True, "OK")):
        monkeypatch.setattr(tls_proxy, "available", lambda here=here: here)
        monkeypatch.setattr(tls_proxy, "supports", lambda _t, newest=newest: newest)
        cmd_doctor(Namespace(), settings)
        out = capsys.readouterr().out
        assert f"tls           {want}  " in out and "WebKit Device Lab sessions" in out, out
        assert ("local-device-studio[tls]" in out) == (want != "OK"), out
        assert "\nwebkit        " in out, out  # the CLI names the WebKitGTK it would run on, or why not
        import shutil

        assert ("\nfonts         " in out) == bool(shutil.which("fc-list")), out  # the Linux desktop fonts


async def test_page_list_follows_navigation():
    class FakeCdp:
        def on(self, *_a):
            pass

    sup = Supervisor(FakeCdp(), BrowserEnvironmentConfig())  # type: ignore[arg-type]
    sup.sessions["s1"] = {"targetId": "t1", "type": "page", "url": "about:blank", "title": ""}
    sup.by_target["t1"] = "s1"
    await sup._on_info_changed({"targetInfo": {"targetId": "t1", "url": "https://example.org/", "title": "Ex"}}, None)
    assert sup.pages()[0]["url"] == "https://example.org/" and sup.pages()[0]["title"] == "Ex"


async def test_connection_data_matches_the_main_document_and_omits_cache_tls():
    frame = {"id": "root", "loaderId": "current"}

    class FakeCdp:
        async def send(self, *_args, **_kwargs):
            return {"frameTree": {"frame": frame}}

    sup = Supervisor(FakeCdp(), BrowserEnvironmentConfig())  # type: ignore[arg-type]
    sup.sessions["s1"] = {"targetId": "tab", "type": "page"}
    sup._on_frame_navigated({"frame": frame}, "s1")
    response = {"url": "https://example.test/path?private=1", "status": 200, "protocol": "h2", "fromDiskCache": True,
                "securityDetails": {"protocol": "TLS 1.3", "cipher": "AES_128_GCM"}}  # fmt: skip
    base = {"type": "Document", "loaderId": "current"}
    sup._on_response({**base, "frameId": "root", "response": response}, "s1")
    sup._on_frame_navigated({"frame": {"id": "iframe", "parentId": "root"}}, "s1")
    sup._on_response({**base, "frameId": "iframe", "response": {**response, "status": 404}}, "s1")
    sup._on_response({**base, "frameId": "root", "response": {**response, "url": "about:blank"}}, "s1")
    assert await sup.page_connection("s1") == {
        "http_status": 200, "http_protocol": "h2", "source": "disk_cache", "connection_reused": None, "tls": None,
    }
    frame["loaderId"] = "new-document"
    assert await sup.page_connection("s1") is None
    await sup._on_detached({"sessionId": "s1"}, None)
    frame["loaderId"] = "current"
    assert await sup.page_connection("s1") is None


def test_timezone_aliases_are_the_same_zone():
    from lds.diagnostics.service import same_timezone

    assert same_timezone("Asia/Calcutta", "Asia/Kolkata")
    assert same_timezone("Europe/Kiev", "Europe/Kyiv")
    assert not same_timezone("Europe/Berlin", "Europe/London")


def test_doctor_warns_about_host_chromium_policies(tmp_path, settings, monkeypatch, capsys):
    """A managed ProxyMode/DnsOverHttps/WebRtc policy on the host overrides every profile's proxy; the doctor
    names the file and keys; with proxy_locked it says that only proxy and SSH profiles keep their settings."""
    import json
    from argparse import Namespace

    from lds.cli.main import cmd_doctor
    from lds.diagnostics import service
    from lds.runtime.browser import discovery

    managed, other = tmp_path / "managed", tmp_path / "recommended"
    managed.mkdir()
    (managed / "corp.json").write_text(json.dumps({"ProxyMode": "direct", "WebRtcIPHandling": "default",
                                                   "HomepageLocation": "x"}))  # fmt: skip
    (managed / "broken.json").write_text("{")
    assert service.policy_check(False, (other,))[0] == "ok"  # no directory, no policy
    status, message, hint = service.policy_check(False, (managed, other))
    assert status == "warning" and "corp.json: ProxyMode, WebRtcIPHandling" in message and "Homepage" not in message
    assert "broken.json (unreadable" in message and "proxy_locked" in hint
    status, message, hint = service.policy_check(True, (managed,))  # the switch goes to proxy and SSH profiles
    assert status == "warning" and "proxy and SSH profiles keep" in message and "without a network" in message
    assert "without a network" in hint
    monkeypatch.setattr(service, "POLICY_DIRS", (managed,))
    monkeypatch.setattr(service.policy_check, "__defaults__", ((managed,),))
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(discovery, "candidate_paths", lambda extra=None, opt=None: [])
    cmd_doctor(Namespace(), settings)
    assert "policies      WARNING  host Chromium policies override" in capsys.readouterr().out
