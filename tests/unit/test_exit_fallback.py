"""A profile that follows its exit starts even when the exit cannot be located, with the fallback
place values (what was located, else the profile's own languages and zone, else this machine's) and a warning in its
running status; only a network path that failed stops the start (the strict exit_unlocated refusal is gone)."""

import asyncio
from types import SimpleNamespace

import pytest

from lds.core.errors import LdsError
from lds.runtime.browser.manager import BrowserRuntimeManager as M


def manager(place, report=None, check_on_start=False):
    async def exit_place(_net, _check):
        return place

    async def get(_id):
        return SimpleNamespace(name="resi", kind="socks5", config={"check_on_start": check_on_start,
                                                                   "proxy": {"udp_associate": False}})  # fmt: skip

    async def test(*_a, **_kw):
        return report

    return SimpleNamespace(exit_place=exit_place, networks=SimpleNamespace(get=get, test=test))


def test_an_unlocated_exit_starts_with_the_fallback_and_says_so():
    located = {"timezone": "Europe/Berlin", "country_code": "DE", "latitude": 52.5, "longitude": 13.4}
    assert asyncio.run(M.located_exit(manager(located), "n", None)) == (located, None)
    assert asyncio.run(M.located_exit(manager({}), None, None)) == ({}, None)  # no network: this machine's exit
    country = {"timezone": None, "country_code": "DE"}
    place, warning = asyncio.run(M.located_exit(manager(country), "n", {"summary": {"ip": "198.51.100.7"}}))
    assert place == country and "198.51.100.7 and located no zone" in warning and "network resi" in warning
    assert "its own time zone (else this machine's)" in warning and "languages" not in warning, warning
    _, warning = asyncio.run(M.located_exit(manager({}), "n", None))
    assert "no check on start could test the exit" in warning and "languages and locale" in warning, warning
    geo_429 = {"summary": {"ip": None}, "checks": [{"name": "geo", "status": "failed", "message": "HTTP 429"}]}
    _, warning = asyncio.run(M.located_exit(manager({}), "n", geo_429))
    assert "the check on start located no exit (geo: HTTP 429)" in warning, warning


@pytest.mark.parametrize(
    ("failed", "ip", "check_on_start", "stops"),
    [
        (["geo"], "198.51.100.7", False, False),  # the geolocation service answered 429: start, warn
        (["geo"], "198.51.100.7", True, False),  # the exit was reached (IP check): only its place is unknown
        (["geo"], None, True, True),  # check_on_start, and nothing reached the exit: fail closed
        (["geo"], None, False, False),  # only located, nothing else checked: the fallback
        (["proxy_auth"], None, False, True),  # the path failed: no start, as before
        ([], "198.51.100.7", False, False),
    ],
)
def test_only_a_failed_path_stops_a_start(monkeypatch, failed, ip, check_on_start, stops):
    async def settings(_c):
        return SimpleNamespace(ip_echo_url="https://echo.example/", ip_echo_field=None, geo_url="https://geo.example/",
                               geoip_db="", geoip_asn_db="", stun_server="", quic_probe="")  # fmt: skip

    monkeypatch.setattr("lds.services.diag_settings.load", settings)
    report = {"summary": {"valid": not failed, "failed": failed, "ip": ip}, "checks": [
        {"name": n, "status": "failed", "message": "HTTP 429"} for n in failed]}  # fmt: skip
    me = manager({}, report, check_on_start)
    if stops:
        with pytest.raises(LdsError) as e:
            asyncio.run(M.check_network(me, "n", follow_exit=True))
        assert e.value.code == "network_check_failed"
    else:
        assert asyncio.run(M.check_network(me, "n", follow_exit=True)) is report
