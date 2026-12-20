"""WebRTC of WebKit Device Lab sessions without an engine: the plan row from the device's ICE shape
(capture page 1.2.0, capabilities.webrtc_ice; synthetic in the fixtures), and the report row's checks on candidate lines: host candidates under mDNS only, no related address, no
ICE-TCP, the server-reflexive address the STUN server sees through the network. The traffic is checked in
tests/integration/test_tls_proxy_http3.py (the relay) and tests/integration/test_webkit_webrtc.py (the engine)."""

from types import SimpleNamespace

import pytest

from lds.devicelab import engines, tls, webrtc
from lds.devicelab.resolve import ON_DEVICE, HostInfo, resolve
from lds.devicelab.schemas import LabProfileCreate
from lds.runtime import tls_proxy
from tests.unit.test_devicelab_engines import safari_doc

SHAPE = {"types": ["host"], "protocols": ["udp"], "host": ["mdns"], "raddr_hidden": True}
HOST = "candidate:0 1 UDP 2015363327 3f1c0f5e-8a2b-4c1d-9e3f-0a1b2c3d4e5f.local 35932 typ host"
SRFLX = "candidate:1 1 UDP 1679819007 198.51.100.7 51234 typ srflx raddr 0.0.0.0 rport 0"


@pytest.fixture(autouse=True)
def curl_cffi_has_every_target(monkeypatch):
    """Hermetic in any venv (one without the tls extra, curl_cffi): every target exists (test_devicelab_tls.py)."""
    monkeypatch.setattr(tls_proxy, "supports", lambda _t: True)


def _plan(tls_here=True, features=frozenset({"webrtc"}), **values):
    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": []}
    host = HostInfo("linux", build, True, {"Arial"}, webkit=True, tls=tls_here, tls_reason="" if tls_here else tls.NEEDS,
                    webkit_features=features)  # fmt: skip
    doc = safari_doc(**{"capabilities.apis": {"webrtc": True, "standalone": True}, **values})
    return resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": doc}, host)


def _row(r):
    return next(x for x in r.rows if x.parameter == webrtc.PARAMETER)


def test_a_safari_device_plans_webrtc_on_the_sessions_relay_or_says_why_not():
    row = _row(_plan())
    assert (row.plan, row.mechanism, row.accuracy) == ("APPLY", webrtc.MECHANISM, webrtc.ACCURACY)
    assert row.source == SHAPE and row.requested == SHAPE  # the device's own shape (the fixture's)
    no_tls = _row(_plan(False))
    assert (no_tls.plan, no_tls.mechanism, no_tls.alternative) == ("UNSUPPORTED", "UNSUPPORTED", ON_DEVICE)
    assert "has no route" in no_tls.reason and tls.NEEDS in no_tls.reason
    old = _row(_plan(**{"capabilities.webrtc_ice": None}))  # an older capture: Safari's default is planned
    assert old.source is None and old.requested == SHAPE
    # an iPhone's page had the camera (collector 1.14.0), Safari listed its LAN address; LDS gives none
    cam = _row(_plan(**{"capabilities.webrtc_ice": {**SHAPE, "host": ["ipv4"]}}))
    assert cam.source["host"] == ["ipv4"] and cam.requested == SHAPE and "capture permission" in cam.reason
    no_rtc = _plan(**{"capabilities.apis": {"standalone": True}})
    assert all(x.parameter != webrtc.PARAMETER for x in no_rtc.rows)
    not_built = _row(_plan(features=frozenset()))  # a prefix without WebRTC (the Cocoa port's not_built)
    assert (not_built.plan, not_built.mechanism, not_built.reason) == ("UNSUPPORTED", "UNSUPPORTED", engines.NO_WEBRTC)


def test_the_report_row_checks_the_candidates_against_the_network_and_the_device():
    planned = _row(_plan())
    route = SimpleNamespace(udp_path=tls.UDP_RELAY, udp_none="proxy")
    ok = webrtc.report_row(planned, route, [HOST, SRFLX], "stun.example:3478", "198.51.100.7")
    assert (ok.result, ok.mechanism, ok.accuracy) == ("APPLIED", webrtc.MECHANISM, webrtc.ACCURACY)
    assert ok.observed == {**SHAPE, "types": ["host", "srflx"], "srflx": ["198.51.100.7"]}
    assert tls.UDP_RELAY in ok.reason and "exit 198.51.100.7" in ok.reason
    for lines, why in (
        ([HOST.replace("3f1c0f5e-8a2b-4c1d-9e3f-0a1b2c3d4e5f.local", "192.168.1.20"), SRFLX], "instead of an mDNS"),
        ([HOST, SRFLX.replace("raddr 0.0.0.0", "raddr 192.168.1.20")], "related address"),
        ([HOST, "candidate:2 1 TCP 1015022079 x.local 9 typ host tcptype active"], "ICE-TCP"),
        ([HOST, SRFLX.replace("198.51.100.7", "203.0.113.9")], "the STUN server sees the network as 198.51.100.7"),
        ([], "no candidate"),
    ):
        bad = webrtc.report_row(planned, route, lines, "stun.example:3478", "198.51.100.7")
        assert bad.result == "MISMATCH" and why in bad.reason, (why, bad.reason)
    # a network without UDP: the relay is resolve-only, so a server-reflexive candidate would be a leak
    none = SimpleNamespace(udp_path="", udp_none="proxy")
    assert webrtc.report_row(planned, none, [HOST], "stun.example:3478", None).result == "APPLIED"
    assert webrtc.report_row(planned, none, [HOST, SRFLX], "stun.example:3478", None).result == "MISMATCH"
    # no STUN server set: only the shape is checked; another device shape is a mismatch
    assert webrtc.report_row(planned, route, [HOST], "", None).result == "APPLIED"
    other = planned.model_copy(update={"source": {**SHAPE, "raddr_hidden": False}})
    assert "the device's ICE shape" in webrtc.report_row(other, route, [HOST], "", None).reason
    cam = webrtc.report_row(planned.model_copy(update={"source": {**SHAPE, "host": ["ipv4"]}}), route, [HOST], "", None)
    assert cam.result == "APPLIED" and "capture permission" in cam.reason  # the address the device's page saw: never
    gone = webrtc.report_row(planned, route, "the ICE probe did not run on WebKit: x", "", None)
    assert (gone.result, gone.mechanism) == ("UNSUPPORTED", "UNSUPPORTED")


def test_webrtc_runs_only_with_the_routes_relay(monkeypatch):
    from lds.runtime import webkit

    docs = {"platform": safari_doc(**{"capabilities.apis": {"webrtc": True}})}
    monkeypatch.setattr(webkit, "features", frozenset)  # a prefix without WebRTC: off whatever the route
    assert engines.webrtc_run(docs, SimpleNamespace(udp_port=4242)) == {}
    monkeypatch.setattr(webkit, "features", lambda: frozenset({"webrtc"}))
    assert engines.webrtc_run(docs, None) == {}
    assert engines.webrtc_run(docs, SimpleNamespace(udp_port=None)) == {}
    assert engines.webrtc_run(docs, SimpleNamespace(udp_port=4242)) == {
        "build_features": ("webrtc",),
        "webrtc_relay": 4242,
    }
    assert engines.webrtc_run({"platform": safari_doc(**{"capabilities.apis": {}})}, SimpleNamespace(udp_port=1)) == {}


def test_the_webkit_runner_refuses_webrtc_without_a_relay(monkeypatch):
    import pytest

    from lds.runtime import webkit

    monkeypatch.setattr(webkit, "status", lambda: ("ok", "lib"))
    monkeypatch.setattr(webkit, "features", lambda: frozenset({"webrtc"}))
    with pytest.raises(ValueError, match="UDP relay"):
        webkit.run({}, "about:blank", build_features=("webrtc",))


def test_rtcpeerconnection_on_the_relay_is_the_devices_api():
    row = engines._row("capabilities.apis.webrtc", "browser", True, True, True, "webrtc")
    assert (row.result, row.mechanism, row.accuracy) == ("APPLIED", engines.MECHANISM["webrtc"], "bit_exact")
    off = engines._row("capabilities.apis.webrtc", "browser", True, None, False, "", features=frozenset({"webrtc"}))
    assert (off.result, off.accuracy) == ("UNSUPPORTED", None) and "UDP relay" in off.reason
    assert engines._row("capabilities.apis.webrtc", "browser", True, None, False, "").reason == engines.NO_WEBRTC


def test_candidates_must_match_the_captured_types_except_for_requested_stun():
    route = SimpleNamespace(udp_path=tls.UDP_RELAY, udp_none="proxy")
    planned = _row(_plan())
    extra = SRFLX.replace("typ srflx", "typ relay")
    for candidate in (SRFLX, extra):
        assert webrtc.report_row(planned, route, [HOST, candidate], "", None).result == "MISMATCH"
    assert webrtc.report_row(planned, route, [HOST, SRFLX], "stun.example:3478", "198.51.100.7").result == "APPLIED"
