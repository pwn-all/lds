"""Profile diagnostics: what sites see of the profile's network (egress IPv4/IPv6, DNS beacon, timezone vs exit)."""

import json

import pytest
from pydantic import ValidationError

from lds.diagnostics.service import network_checks
from lds.models.orm import Profile
from lds.schemas.network import DiagnosticsSettings

LAST = {"ip": "203.0.113.5", "country_code": "DE", "timezone": "Europe/Berlin"}
GEO = {"203.0.113.5": ("DE", "Europe/Berlin"), "198.51.100.7": ("PE", "America/Lima"),
       "2001:db8::1": ("DE", "Europe/Berlin"), "2001:db8:bad::1": ("US", "America/New_York"),
       "192.0.2.53": ("DE", "Europe/Berlin"), "192.0.2.99": ("US", "America/New_York")}


def geoip(ip):
    cc, tz = GEO.get(ip, (None, None))
    return {"found": cc is not None, "country_code": cc, "timezone": tz}


def ok(body):
    return {"url": "x", "status": 200, "body": body if isinstance(body, str) else json.dumps(body)}


def rows(probes, last=LAST, geo=geoip, tz="Europe/Berlin", field=None, kind="socks5", **expected):
    return network_checks(probes, ip_field=field, last=last, geoip=geo, page_tz=tz, tz_mechanism="NATIVE",
                          dns_name="lds-x.beacon.example", net_kind=kind, **expected)


def test_nothing_configured_compares_the_timezone_with_the_last_check_only():
    r = rows({})
    assert {k: v["result"] for k, v in r.items()} == {
        "egress_ip": "not_configured", "egress_ipv6": "not_configured", "dns": "not_configured",
        "timezone_vs_egress": "match"}
    assert "last check" in r["timezone_vs_egress"]["note"]
    assert rows({}, last=None)["timezone_vs_egress"]["result"] == "not_configured"


def test_the_ip_sites_see_is_compared_with_the_exit_of_the_last_check():
    r = rows({"ip": ok({"ip": "203.0.113.5"})}, field="ip")
    assert (r["egress_ip"]["result"], r["egress_ip"]["mechanism"]) == ("match", "NATIVE")
    r = rows({"ip": ok("198.51.100.7\n")})
    assert r["egress_ip"]["result"] == "mismatch" and r["egress_ip"]["observed"] == "198.51.100.7"
    # the timezone is compared with the exit the page has, not with the last check (Berlin)
    assert (r["timezone_vs_egress"]["expected"], r["timezone_vs_egress"]["result"]) == ("America/Lima", "mismatch")
    assert "GeoIP" in r["timezone_vs_egress"]["note"]
    assert rows({"ip": ok("198.51.100.7")}, tz="America/Lima")["timezone_vs_egress"]["result"] == "match"
    assert rows({"ip": ok("198.51.100.7")}, last=None)["egress_ip"]["result"] == "unverified"
    # no exit IP to compare with: the note names the real cause
    for kind, why in (("wireguard", "skips tunnels"), (None, "no network"), ("socks5", "IP check URL")):
        r = rows({"ip": ok("198.51.100.7")}, last=None, kind=kind)["egress_ip"]
        assert r["result"] == "unverified" and why in r["note"], kind
    # a geolocation answer whose ip is not an address is not an exit
    r = rows({"geo": ok({"ip": "unknown", "country": "PE"})})["egress_ip"]
    assert (r["result"], r["observed"]) == ("unverified", None) and "no IP" in r["note"]
    # an address the database does not know: the last check still locates the same exit
    r = rows({"ip": ok("203.0.113.5")}, geo=lambda ip: {"found": False})
    assert r["timezone_vs_egress"]["expected"] == "Europe/Berlin" and "last check" in r["timezone_vs_egress"]["note"]
    # without a database, a geolocation service read by the page locates the exit
    svc = {"ip": "198.51.100.7", "country": "PE", "timezone": "America/Lima"}
    r = rows({"geo": ok(svc)}, geo=None)
    assert r["egress_ip"]["observed"] == "198.51.100.7" and r["timezone_vs_egress"]["expected"] == "America/Lima"
    assert "through the profile's network" in r["timezone_vs_egress"]["note"]


def test_configured_exit_addresses_work_without_a_tunnel_network_check():
    probes = {"ip": ok("198.51.100.7"), "ip6": ok("2001:0db8::0001")}
    both = rows(probes, last=None, kind="wireguard", expected_ipv4="198.51.100.7", expected_ipv6="2001:db8::1")
    assert both["egress_ip"]["result"] == both["egress_ipv6"]["result"] == "match"
    for other in ("openvpn", "wireguard"):
        mismatched = rows(probes, kind=other, expected_ipv4="203.0.113.5", expected_ipv6="2001:db8::2")
        assert mismatched["egress_ip"]["result"] == mismatched["egress_ipv6"]["result"] == "mismatch"
        assert mismatched["egress_ipv6"]["expected"] == "2001:db8::2"
    absent = rows({"ip": probes["ip"], "ip6": {"reachable": False}}, expected_ipv6="2001:db8::1")
    assert absent["egress_ipv6"]["result"] == "mismatch"


def test_unreadable_answers_say_why():
    no_cors = {"url": "x", "error": "Failed to fetch", "reachable": True}
    down = {"url": "x", "error": "Failed to fetch", "reachable": False}
    assert "Access-Control-Allow-Origin" in rows({"ip": no_cors})["egress_ip"]["note"]
    assert "no answer" in rows({"ip": down})["egress_ip"]["note"]
    assert "HTTP 503" in rows({"ip": {"url": "x", "status": 503, "body": ""}})["egress_ip"]["note"]
    assert rows({"ip": ok("<html>")})["egress_ip"]["result"] == "unverified"


def test_ipv6_route_and_location():
    v4 = ok("203.0.113.5")
    down = {"url": "x", "error": "Failed to fetch", "reachable": False}
    assert rows({"ip": v4, "ip6": down})["egress_ipv6"]["result"] == "match"  # no IPv6 route: nothing leaks
    assert rows({"ip6": down})["egress_ipv6"]["result"] == "unverified"  # nothing answered at all
    # any answer over IPv6 proves a route, even one the page cannot read
    for answered in ({"url": "x", "status": 429, "body": ""}, {"url": "x", "error": "Failed", "reachable": True},
                     {"error": "the step failed"}):
        assert rows({"ip": v4, "ip6": answered})["egress_ipv6"]["result"] == "unverified", answered
    assert "HTTP 429" in rows({"ip": v4, "ip6": {"url": "x", "status": 429, "body": ""}})["egress_ipv6"]["note"]
    assert rows({"ip": v4, "ip6": ok("2001:db8::1")})["egress_ipv6"]["result"] == "match"
    r = rows({"ip": v4, "ip6": ok("2001:db8:bad::1")})
    assert r["egress_ipv6"]["result"] == "mismatch" and "egress_ipv6" in [k for k, v in r.items()
                                                                         if v["result"] == "mismatch"]
    assert rows({"ip": v4, "ip6": ok("2001:db8:bad::1")}, geo=None)["egress_ipv6"]["result"] == "unverified"
    assert "IPv6-only" in rows({"ip": v4, "ip6": ok("203.0.113.5")})["egress_ipv6"]["note"]


def test_dns_beacon_resolvers_are_compared_with_the_exit():
    v4 = ok("203.0.113.5")
    r = rows({"ip": v4, "dns": ok([{"ip": "192.0.2.53"}])})["dns"]
    assert (r["result"], r["expected"], r["name"]) == ("match", "DE", "lds-x.beacon.example")
    r = rows({"ip": v4, "dns": ok({"resolvers": ["192.0.2.53", "192.0.2.99"]})})["dns"]
    assert r["result"] == "mismatch" and r["observed"][1] == {"ip": "192.0.2.99", "country_code": "US"}
    assert rows({"ip": v4, "dns": ok(["203.0.113.5"])}, geo=None)["dns"]["result"] == "match"  # the exit itself
    assert rows({"ip": v4, "dns": ok(["192.0.2.53"])}, geo=None)["dns"]["result"] == "unverified"
    assert rows({"dns": ok([])})["dns"]["result"] == "unverified"
    assert rows({"dns": ok("not json")})["dns"]["result"] == "unverified"


def test_endpoint_settings_are_validated():
    DiagnosticsSettings(dns_beacon_url="https://{token}.dnsleak.example.net/", ip6_echo_url="https://api6.ipify.org")
    for bad in ({"dns_beacon_url": "https://dnsleak.example.net/{token}"}, {"dns_beacon_url": "dns.example"},
                {"ip6_echo_url": "ftp://x"}):
        with pytest.raises(ValidationError):
            DiagnosticsSettings(**bad)


async def test_profile_diagnostics_use_the_stored_settings(api, container, monkeypatch):
    """STUN and the endpoints saved in Settings → Diagnostics reach the page; a new beacon name every run."""
    from lds.diagnostics import service

    settings = {"stun_server": "stun.lab.example:3478", "ip_echo_url": "http://echo.lab.example/",
                "ip6_echo_url": "http://echo6.lab.example/", "geo_url": "http://geo.lab.example/json",
                "dns_beacon_url": "http://{token}.beacon.lab.example/"}
    assert (await api.put("/settings/diagnostics", json=settings)).status_code == 200
    pid = (await api.post("/profiles", json={"name": "diag"})).json()["id"]
    async with container.db.session() as s:
        (await s.get(Profile, pid)).status = "RUNNING"
        await s.commit()
    sent = []

    async def fake_call(_sock, method, params=None, timeout=None):
        if method == "status":
            return {"emulation": {}}
        sent.append(params)
        return {"intl": {"timeZone": "UTC"}, "network": {"ip": ok("198.51.100.7")}}

    monkeypatch.setattr(service.control, "call", fake_call)
    for _ in range(2):
        rep = (await api.post(f"/profiles/{pid}/diagnostics")).json()
    assert sent[0]["stun"] == "stun.lab.example:3478"
    assert set(sent[0]["net"]) == {"ip", "ip6", "geo", "dns"}
    names = [p["net"]["dns"] for p in sent]
    assert names[0] != names[1] and names[0].startswith("http://lds-") and names[0].endswith(".beacon.lab.example/")
    assert rep["analysis"]["network"]["egress_ip"]["observed"] == "198.51.100.7"
    assert rep["analysis"]["network"]["dns"]["result"] == "unverified"  # the page did not answer for it
    # a STUN server given for this run wins over the stored one
    await api.post(f"/profiles/{pid}/diagnostics", params={"stun": "10.0.0.1:3478"})
    assert sent[-1]["stun"] == "10.0.0.1:3478"


def test_webrtc_addresses_include_related_and_ice_error_addresses():
    """A srflx candidate's raddr is the local address it was gathered from, and an ICE error names the local
    address that tried (hostCandidate): both leak like a host candidate; mDNS names and 0.0.0.0 do not."""
    from lds.diagnostics.service import webrtc_addresses

    webrtc = {
        "candidates": [
            {"type": "host", "address": "1b2c.local", "raw": "candidate:1 1 udp 1 1b2c.local 5000 typ host"},
            {"type": "srflx", "address": "203.0.113.5", "relatedAddress": "192.168.1.20",
             "raw": "candidate:2 1 udp 1 203.0.113.5 6000 typ srflx raddr 192.168.1.20 rport 5000"},
            {"type": "srflx", "address": "203.0.113.5",
             "raw": "candidate:3 1 udp 1 203.0.113.5 6001 typ srflx raddr 10.0.0.7 rport 5001"},  # no field: raw
            {"type": "relay", "address": "198.51.100.1", "relatedAddress": "0.0.0.0", "raw": ""},
        ],
        "errors": [{"address": "198.51.100.9", "port": 3478, "hostCandidate": "192.168.1.20:5000"},
                   {"address": None, "hostCandidate": "[fd00::5]:5002"}],
    }
    got = {(x["address"], x["source"]) for x in webrtc_addresses(webrtc)}
    assert got == {("203.0.113.5", "candidate"), ("192.168.1.20", "raddr"), ("10.0.0.7", "raddr"),
                   ("198.51.100.1", "candidate"), ("192.168.1.20", "ice_error_local"),
                   ("198.51.100.9", "ice_error"), ("fd00::5", "ice_error_local")}


def test_srflx_is_compared_with_the_exit():
    from lds.diagnostics.service import srflx_check

    cands = {"candidates": [{"type": "srflx", "address": "203.0.113.5"}]}
    assert srflx_check(cands, {"203.0.113.5"}, "relay")["result"] == "match"
    bad = srflx_check(cands, {"198.51.100.7"}, "relay")
    assert bad["result"] == "mismatch" and "UDP exit differs" in bad["note"]
    assert srflx_check(cands, set(), None)["result"] == "unverified"
    # a dual-stack host: an IPv6 srflx is the IPv6 exit, or unverified without an IPv6 check; never a false mismatch
    dual = {"candidates": [{"type": "srflx", "address": "203.0.113.5"}, {"type": "srflx", "address": "2001:db8::5"}]}
    assert srflx_check(dual, {"203.0.113.5", "2001:db8::5"}, None)["result"] == "match"
    assert srflx_check(dual, {"203.0.113.5"}, None)["result"] == "unverified"
    assert srflx_check(dual, {"203.0.113.5", "2001:db8::9"}, None)["result"] == "mismatch"  # another IPv6 exit
    none = srflx_check({"candidates": []}, {"198.51.100.7"}, "resolve_only")
    assert none["result"] == "info" and "resolve only" in none["note"]


async def test_profile_diagnostics_flag_a_srflx_other_than_the_exit(api, container, monkeypatch):
    from lds.diagnostics import service

    assert (await api.put("/settings/diagnostics", json={"ip_echo_url": "http://echo.lab.example/"})).status_code == 200
    env = {"webrtc_policy": "default_public_interface_only"}  # WebRTC on: a new profile has it off
    pid = (await api.post("/profiles", json={"name": "diag", "environment": env})).json()["id"]
    async with container.db.session() as s:
        (await s.get(Profile, pid)).status = "RUNNING"
        await s.commit()

    async def fake_call(_sock, method, params=None, timeout=None):
        if method == "status":
            return {"emulation": {}, "udp_relay": {"mode": "relay"}}
        return {"intl": {"timeZone": "UTC"}, "network": {"ip": ok("198.51.100.7")},
                "webrtc": {"candidates": [{"type": "srflx", "address": "203.0.113.5", "relatedAddress": "198.51.100.7",
                                           "protocol": "udp"}]}}  # fmt: skip

    monkeypatch.setattr(service.control, "call", fake_call)
    a = (await api.post(f"/profiles/{pid}/diagnostics")).json()["analysis"]
    assert a["network"]["webrtc_srflx"]["result"] == "mismatch" and "webrtc_srflx" in a["network_mismatches"]
    exits = {x["address"]: x["exit"] for x in a["webrtc"]["exposed_addresses"]}
    assert exits == {"203.0.113.5": False, "198.51.100.7": True}


def test_ipv6_spelling_does_not_change_the_stun_exit():
    from lds.diagnostics.service import srflx_check

    ice = {"candidates": [{"type": "srflx", "address": "2001:0DB8:0:0:0:0:0:5"}]}
    assert srflx_check(ice, {"2001:db8::5"}, None)["result"] == "match"


async def test_ipv6_exit_spelling_marks_exposed_address_as_exit(api, container, monkeypatch):
    from lds.diagnostics import service

    assert (await api.put("/settings/diagnostics", json={"ip6_echo_url": "http://echo6.lab.example/"})).status_code == 200
    env = {"webrtc_policy": "default_public_interface_only"}
    pid = (await api.post("/profiles", json={"name": "diag6", "environment": env})).json()["id"]
    async with container.db.session() as s:
        (await s.get(Profile, pid)).status = "RUNNING"
        await s.commit()

    async def fake_call(_sock, method, params=None, timeout=None):
        if method == "status":
            return {"emulation": {}, "udp_relay": {"mode": "relay"}}
        return {"intl": {"timeZone": "UTC"}, "network": {"ip6": ok("2001:0DB8:0:0:0:0:0:5")},
                "webrtc": {"candidates": [{"type": "srflx", "address": "2001:db8::5", "protocol": "udp"}]}}

    monkeypatch.setattr(service.control, "call", fake_call)
    a = (await api.post(f"/profiles/{pid}/diagnostics")).json()["analysis"]
    assert a["network"]["webrtc_srflx"]["result"] == "match"
    assert a["webrtc"]["exposed_addresses"] == [
        {"type": "srflx", "address": "2001:db8::5", "private": True, "source": "candidate", "exit": True}
    ]


def test_diagnostics_need_both_http_and_page_values():
    from lds.diagnostics.service import analyze
    from lds.schemas.environment import BrowserEnvironmentConfig

    env = BrowserEnvironmentConfig()
    missing = analyze(env, {}, {})["consistency"]
    assert not missing["ua_header_matches_navigator"] and not missing["accept_language_primary"]
    page = {"navigator": {"userAgent": "UA", "languages": ["en-US"]},
            "http_headers": {"user-agent": "UA", "accept-language": "en-us;q=1, en;q=0.9"}}
    checked = analyze(env, {}, page)["consistency"]
    assert checked["ua_header_matches_navigator"] and checked["accept_language_primary"]


def test_webgl_limits_must_match_in_both_contexts():
    from lds.diagnostics.service import _device_checks
    from lds.schemas.environment import BrowserEnvironmentConfig

    env = BrowserEnvironmentConfig(webgl_caps={"limits": {"MAX_TEXTURE_SIZE": 8192}})
    caps = {"webgl": {"limits": {"MAX_TEXTURE_SIZE": 4096}}, "webgl2": {"limits": {"MAX_TEXTURE_SIZE": 8192}}}
    result = _device_checks(env, {}, {"webgl_caps": caps})
    assert result["webgl_limits"]["result"] == "mismatch"
    assert result["webgl_limits"]["observed"]["MAX_TEXTURE_SIZE"] == [4096, 8192]
    env.webgl_caps.webgl2 = False
    assert _device_checks(env, {}, {"webgl_caps": {}})["webgl2"]["result"] == "unverified"


async def test_failed_diagnostic_tabs_leave_no_pending_report():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from lds.diagnostics.browser import DiagnosticsExtension
    from lds.schemas.environment import BrowserEnvironmentConfig

    ext = DiagnosticsExtension()

    async def fail(url):
        ext._headers[next(iter(ext._waiting))] = {"user-agent": "UA"}
        raise RuntimeError("closed tab")

    ext.host = SimpleNamespace(env=BrowserEnvironmentConfig(), cdp=AsyncMock(), open_page=fail)
    with pytest.raises(RuntimeError, match="closed tab"):
        await ext._collect("diag.html", {}, 1)
    assert not ext._waiting and not ext._headers


async def test_negative_diagnostic_body_size_fails_the_waiter():
    import asyncio
    from unittest.mock import AsyncMock, Mock

    from lds.diagnostics.browser import DiagnosticsExtension, LdsError

    ext = DiagnosticsExtension()
    waiting = asyncio.get_running_loop().create_future()
    ext._waiting["test"] = waiting
    reader = asyncio.StreamReader()
    reader.feed_data(b"POST /result?nonce=test HTTP/1.1\r\nContent-Length: -1\r\n\r\n{}")
    reader.feed_eof()
    writer = Mock(drain=AsyncMock())
    await ext._handle(reader, writer)
    assert writer.write.call_args.args[0].startswith(b"HTTP/1.1 413")
    with pytest.raises(LdsError, match="exceeds"):
        waiting.result()
