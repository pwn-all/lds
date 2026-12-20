"""Network checks: AS of the exit, parallel checks and history, the check on start keeps the stored one,
this machine's exit check, the exit's timezone at start, IPv4-only profiles and bulk proxy import."""

import asyncio
import time

import pytest

from lds.core.errors import LdsError
from lds.network import manager as nm
from lds.network.factory import build_dialer
from lds.network.geoip import is_hosting, lookup_asn
from lds.network.manager import parse_geo
from lds.network.proxies.dialers import DialError
from lds.services import consistency
from tests.network.test_network_protections import fake_build


def socks(lab, **extra):
    h, p = lab.endpoints["socks5"]
    return {"name": "lab socks", "kind": "socks5", "proxy": {"host": h, "port": p}, **extra}


def geo(lab):
    return "http://{}:{}/json".format(*lab.endpoints["geo"])


def make_asn_mmdb(path, asn=24940, org="Hetzner Online GmbH"):
    from mmdb_writer import MMDBWriter
    from netaddr import IPSet

    w = MMDBWriter(ip_version=4, database_type="GeoLite2-ASN", languages=["en"], description="LDS test")
    w.insert_network(IPSet(["127.0.0.0/8"]), {"autonomous_system_number": asn, "autonomous_system_organization": org})
    w.to_db_file(str(path))
    return path


# ---- AS of the exit ---------------------------------------------------------------------------------------------


def test_as_number_and_organisation_from_common_geolocation_answers():
    ipinfo = parse_geo({"ip": "1.2.3.4", "org": "AS24940 Hetzner Online GmbH", "timezone": "Europe/Berlin"})
    ip_api = parse_geo({"query": "1.2.3.4", "as": "AS3320 Deutsche Telekom AG", "isp": "DTAG", "hosting": False})
    ipapi_co = parse_geo({"ip": "1.2.3.4", "asn": "AS16509", "org": "Amazon.com, Inc."})
    ipwho = parse_geo({"ip": "1.2.3.4", "connection": {"asn": 14061, "org": "DigitalOcean, LLC"}})
    none = parse_geo({"ip": "1.2.3.4", "isp": "Some ISP"})
    assert (ipinfo["asn"], ipinfo["as_org"], ipinfo["hosting"]) == (24940, "Hetzner Online GmbH", None)
    assert (ip_api["asn"], ip_api["as_org"], ip_api["hosting"]) == (3320, "Deutsche Telekom AG", False)
    assert (ipapi_co["asn"], ipapi_co["as_org"]) == (16509, "Amazon.com, Inc.")
    assert (ipwho["asn"], ipwho["as_org"]) == (14061, "DigitalOcean, LLC")
    assert none["asn"] is None and none["as_org"] is None
    assert is_hosting(24940, None) and is_hosting(None, "Example Cloud Hosting") and is_hosting(None, "Acme VPS Ltd")
    assert not is_hosting(3320, "Deutsche Telekom AG") and not is_hosting(None, None)


async def test_check_reports_the_exit_as_and_flags_hosting(api, lab, tmp_path):
    await lab.start_socks5()
    await lab.start_geo()
    # a geolocation service that names the AS: its row says so, not a hosting network
    rep = (await api.post("/networks/check", json={"network": socks(lab), "geo_url": geo(lab)})).json()
    row = next(c for c in rep["checks"] if c["name"] == "asn")
    assert row["status"] == "ok" and (row["asn"], row["as_org"], row["hosting"]) == (64500, "LDS Test Lab", False)
    s = rep["summary"]
    assert (s["asn"], s["as_org"], s["hosting"], s["info"]) == (64500, "LDS Test Lab", False, [])

    # GeoLite2-ASN set: the database decides; a hosting AS is information, never a failure
    db = make_asn_mmdb(tmp_path / "GeoLite2-ASN.mmdb")
    city = tmp_path / "city.mmdb"
    from tests.network.test_network_check import make_mmdb

    make_mmdb(city)
    r = await api.put("/settings/diagnostics", json={"geoip_asn_db": str(city)})
    assert r.status_code >= 400 and r.json()["code"] == "geoip_asn_invalid"  # a City database is not an AS one
    r = await api.put("/settings/diagnostics", json={"geo_url": geo(lab), "geoip_asn_db": str(db)})
    assert r.status_code == 200 and r.json()["geoip_asn"]["database_type"] == "GeoLite2-ASN"
    rep = (await api.post("/networks/check", json={"network": socks(lab)})).json()
    s = rep["summary"]
    assert s["valid"] and (s["asn"], s["as_org"], s["hosting"]) == (24940, "Hetzner Online GmbH", True), rep
    assert s["info"] and "not a consumer connection" in s["info"][0] and rep["status"] == "ok"
    assert "residential" not in s["info"][0]  # a fact, not advice on looking like a consumer
    assert lookup_asn(db, "10.0.0.1")["found"] is False

    # nothing tells the AS: the row says why
    await lab.start_ip_echo()
    await api.put("/settings/diagnostics", json={"ip_echo_url": "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])})
    rep = (await api.post("/networks/check", json={"network": socks(lab)})).json()
    row = next(c for c in rep["checks"] if c["name"] == "asn")
    assert row["status"] == "skipped" and "GeoLite2-ASN" in row["message"] and rep["summary"]["asn"] is None


async def test_a_refused_database_upload_never_touches_the_configured_ones(api, container, tmp_path):
    """The upload is checked before it replaces anything: an AS upload of a City file, or a broken file under the
    configured name, leaves the configured database as it was; the other slot's file is never overwritten."""
    from tests.network.test_network_check import make_mmdb

    city = make_mmdb(tmp_path / "city.mmdb").read_bytes()
    r = await api.post("/settings/diagnostics/geoip", files={"file": ("GeoLite2-City.mmdb", city)})
    assert r.status_code == 201, r.text
    dest = container.settings.data_dir / "geoip" / "GeoLite2-City.mmdb"
    assert (await api.get("/settings/diagnostics")).json()["geoip_db"] == str(dest) and r.json()["path"] == str(dest)

    r = await api.post(
        "/settings/diagnostics/geoip", params={"asn": True}, files={"file": ("GeoLite2-City.mmdb", city)}
    )
    assert r.status_code == 409 and r.json()["code"] == "geoip_name_taken"  # the City slot's file
    r = await api.post("/settings/diagnostics/geoip", params={"asn": True}, files={"file": ("other.mmdb", city)})
    assert r.status_code >= 400 and r.json()["code"] == "geoip_asn_invalid"
    r = await api.post("/settings/diagnostics/geoip", files={"file": ("GeoLite2-City.mmdb", b"junk")})
    assert r.status_code >= 400 and r.json()["code"] == "geoip_invalid"
    stored = (await api.get("/settings/diagnostics")).json()
    assert (
        dest.read_bytes() == city and stored["geoip"]["database_type"] == "GeoLite2-City" and not stored["geoip_asn_db"]
    )
    assert sorted(p.name for p in dest.parent.iterdir()) == ["GeoLite2-City.mmdb"]  # no temporary file left
    asn = make_asn_mmdb(tmp_path / "asn.mmdb").read_bytes()
    r = await api.post("/settings/diagnostics/geoip", params={"asn": True}, files={"file": ("GeoLite2-ASN.mmdb", asn)})
    assert r.status_code == 201 and r.json()["database_type"] == "GeoLite2-ASN"
    stored = (await api.get("/settings/diagnostics")).json()
    assert stored["geoip_asn"]["database_type"] == "GeoLite2-ASN" and stored["geoip_db"] == str(dest)


# ---- Parallel checks and history ---------------------------------------------------------------------------------


async def test_independent_checks_run_in_parallel_in_a_fixed_order(container, lab, monkeypatch):
    await lab.start_socks5()

    async def slow(name):
        await asyncio.sleep(0.6)
        return {"ip": "127.0.0.1", "message": name} if name != "latency" else {"message": name}

    monkeypatch.setattr(container.networks, "_egress_ip", lambda *a: slow("egress"))
    monkeypatch.setattr(container.networks, "_latency", lambda *a: slow("latency"))
    monkeypatch.setattr(nm.NetworkManager, "_udp_stun", staticmethod(lambda *a: slow("udp")))
    from lds.network.manager import validate_body
    from lds.schemas.network import NetworkTestRequest

    req = NetworkTestRequest(ip_echo_url="http://x/", ping_url="http://x/", stun_server="127.0.0.1:3478")
    t0 = time.perf_counter()
    rep = await container.networks.check(validate_body(socks(lab)), req)
    assert time.perf_counter() - t0 < 1.5  # three 0.6 s checks side by side, not 1.8 s one after another
    names = [c["name"] for c in rep["checks"]]
    assert names == ["endpoint_reachable", "proxy_auth", "egress_ip", "asn", "latency", "udp_associate", "udp_quic"]
    assert rep["checks"][-1]["udp_associate_set"] is False and rep["checks"][-1]["status"] == "skipped"  # no probe


async def test_history_keeps_every_check_newest_first(api, container, lab, monkeypatch):
    await lab.start_socks5()
    await lab.start_geo()
    monkeypatch.setattr(nm, "HISTORY_KEEP", 3)
    net = (await api.post("/networks", json=socks(lab), params={"check": True, "geo_url": geo(lab)})).json()
    for _ in range(3):
        assert (await api.post(f"/networks/{net['id']}/test", json={"geo_url": geo(lab)})).status_code == 200
    items = (await api.get(f"/networks/{net['id']}/checks")).json()
    assert len(items) == 3 and [i["trigger"] for i in items] == ["manual"] * 3  # the oldest (save) went
    assert items[0]["report"]["summary"]["timezone"] == "Europe/Berlin" and items[0]["status"] == "ok"
    assert items[0]["created_at"] >= items[1]["created_at"] >= items[2]["created_at"]
    assert len((await api.get(f"/networks/{net['id']}/checks", params={"limit": 1})).json()) == 1
    assert (await api.get("/networks/nope/checks")).status_code == 404
    other = (await api.post("/networks", json={**socks(lab), "name": "other"}, params={"check": True})).json()
    assert [i["trigger"] for i in (await api.get(f"/networks/{other['id']}/checks")).json()] == ["save"]
    await api.delete(f"/networks/{other['id']}")
    assert await container.networks.history(other["id"]) == []  # deleted with the network


# ---- The check on start keeps the stored full check -------------------------------------------------------------


async def test_check_on_start_does_not_replace_the_stored_full_check(api, container, lab, tmp_path, monkeypatch):
    await lab.start_socks5(udp=True)
    await lab.start_geo()
    await lab.start_stun()
    await lab.start_ip_echo()
    build = await fake_build(container, tmp_path)
    stun = "{}:{}".format(*lab.endpoints["stun"])
    net = (await api.post("/networks", json=socks(lab, check_on_start=True),
                          params={"check": True, "geo_url": geo(lab), "stun_server": stun})).json()  # fmt: skip
    full = net["last_test"]
    assert full["summary"]["timezone"] == "Europe/Berlin" and full["summary"]["udp"] == "full"
    await api.put("/settings/diagnostics", json={"ip_echo_url": "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])})
    p = (await api.post("/profiles", json={"name": "s", "network_id": net["id"], "browser_build_id": build})).json()
    seen = {}

    async def launched(prof, start_check=None):
        seen["check"] = start_check
        raise LdsError("launch_reached", "the check passed")

    monkeypatch.setattr(container.browsers, "_build_spec", launched)
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.json()["code"] == "launch_reached", r.text
    assert seen["check"]["summary"]["valid"] and seen["check"]["summary"]["udp"] == "untested"  # reduced: no STUN
    stored = (await api.get(f"/networks/{net['id']}")).json()
    assert stored["last_test"] == full  # geo, timezone and UDP stay
    assert [i["trigger"] for i in (await api.get(f"/networks/{net['id']}/checks")).json()] == ["start", "save"]


# ---- this machine's exit and R4: the exit's timezone at start ------------------------------------------------------


async def test_profiles_without_a_zone_take_the_exit_timezone_at_start(api, container, lab, tmp_path):
    await lab.start_socks5()
    await lab.start_geo()
    build = await fake_build(container, tmp_path)
    net = (await api.post("/networks", json=socks(lab), params={"check": True, "geo_url": geo(lab)})).json()
    p = (await api.post("/profiles", json={"name": "tz", "network_id": net["id"], "browser_build_id": build})).json()
    assert "timezone" not in p["environment"]
    issues = {i["code"]: i for i in p["validation"]["issues"]}
    assert (
        issues["timezone_from_network"]["level"] == "info"
        and "Europe/Berlin" in issues["timezone_from_network"]["message"]
    )
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert spec.env["TZ"] == "Europe/Berlin" and "--lds-timezone=Europe/Berlin" in spec.args
    assert spec.environment["timezone"] == "Europe/Berlin"  # what diagnostics compare the page's zone with
    # a fresher zone from the check on start wins over the stored one
    fresh = {"summary": {"timezone": "Asia/Tokyo"}}
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]), fresh)
    assert spec.env["TZ"] == "Asia/Tokyo"
    # an explicit zone wins where the profile does not follow its exit (follow_exit: the exit's, 5251058)
    await api.patch(f"/profiles/{p['id']}", json={"environment": {"timezone": "America/Lima", "follow_exit": False}})
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert spec.env["TZ"] == "America/Lima"
    # every profile, not only one made from scratch: a clone (no new-profile defaults) takes the exit's zone too
    from lds.schemas.profile import ProfileCreate

    body = ProfileCreate(name="clone", network_id=net["id"], browser_build_id=build)
    clone = await container.profiles.create(body)
    spec, _ = await container.browsers._build_spec(clone)
    assert spec.env["TZ"] == "Europe/Berlin"


async def test_this_machines_exit_check_gives_profiles_without_a_network_their_zone(
    api, container, lab, tmp_path, monkeypatch
):
    monkeypatch.setattr(consistency, "host_timezone", lambda: "Etc/UTC")
    await lab.start_geo()
    build = await fake_build(container, tmp_path)
    p = (await api.post("/profiles", json={"name": "bare", "browser_build_id": build})).json()
    issues = {i["code"]: i["level"] for i in p["validation"]["issues"]}
    assert issues["timezone_network_unknown"] == "info" and issues["timezone_utc"] == "warning"
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert "TZ" not in spec.env  # nothing located yet: the host's zone, as validation says

    rep = (await api.post("/networks/host-exit/test", json={"geo_url": geo(lab)})).json()
    assert rep["kind"] == "direct" and rep["summary"]["timezone"] == "Europe/Berlin" and rep["network_id"] is None
    assert [i["trigger"] for i in (await api.get("/networks/host-exit/checks")).json()] == ["manual"]
    got = (await api.get(f"/profiles/{p['id']}")).json()  # revalidated by the check
    issues = {i["code"]: i for i in got["validation"]["issues"]}
    assert "this machine's exit" in issues["timezone_from_network"]["message"] and "timezone_utc" not in issues
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert spec.env["TZ"] == "Europe/Berlin"


async def test_webkit_lab_sessions_take_the_exit_zone(api, container, lab, monkeypatch):
    """On WebKit Device Lab sessions: without a zone of its own the runner gets the exit's (TZ) — the base profile
    network's, else this machine's exit check — and never the captured one; an explicit zone wins."""
    from lds.devicelab import engines, sessions, tls
    from tests.integration.test_devicelab_sessions import lab_profile, safari_doc

    seen: list = []
    zones = {None: "Asia/Tokyo"}

    def verify(env, docs, plan, **kw):
        seen.append(("env", env.get("timezone")))
        return {"summary": {}, "rows": []}

    async def exit_timezone(network_id, start_check=None):
        seen.append(("exit", network_id))
        return zones.get(network_id)

    async def exit_place(network_id, start_check=None):  # follow_exit (the default): the exit's whole place
        seen.append(("exit", network_id))
        tz = zones.get(network_id)  # a network's exit is located (its zone and country) or the start fails
        return {"timezone": tz, "latitude": None, "longitude": None, "country_code": "PE" if tz else None}

    async def no_route(*a, **kw):  # open_route(c, browser, target, session_id=...)
        return "no TLS route (test)"

    monkeypatch.setattr(sessions, "_page_built", lambda: None)
    monkeypatch.setattr(sessions.webkit, "available", lambda: True)
    async def live(sid, env, *args):
        assert seen[-1] == ("env", env.get("timezone"))  # verify and live use the same zone

    monkeypatch.setattr(container.extras["device_lab"].sessions, "_webkit_live", live)
    monkeypatch.setattr(engines, "webkit_verify", verify)
    monkeypatch.setattr(tls, "open_route", no_route)
    monkeypatch.setattr(container.browsers, "exit_timezone", exit_timezone)
    monkeypatch.setattr(container.browsers, "exit_place", exit_place)

    async def run(prof, base=None):
        seen.clear()
        body = {"profile_id": prof["id"], **({"base_profile_id": base} if base else {})}
        r = await api.post("/device-lab/sessions", json=body)
        assert r.status_code == 202, r.text
        job = await container.jobs.wait(r.json()["job_id"], timeout=60)
        assert job.status == "succeeded", job.error
        return list(seen)

    prof = await lab_profile(api, safari_doc())  # captured in Europe/London
    assert await run(prof) == [("exit", None), ("env", "Asia/Tokyo")]  # this machine's exit check
    await lab.start_socks5()
    net = (await api.post("/networks", json=socks(lab))).json()["id"]
    base = (await api.post("/profiles", json={"name": "base", "network_id": net})).json()["id"]
    zones[net] = "America/Lima"
    seen.clear()
    r = await api.post("/device-lab/sessions", json={"profile_id": prof["id"], "base_profile_id": base})
    job = await container.jobs.wait(r.json()["job_id"], timeout=60)
    assert job.status == "failed" and "network_unrouted" in str(job.error)  # no TLS route here: refused (7776586)
    assert seen == [("exit", net)]  # the base profile network's exit, looked up before the route
    zones.clear()
    assert await run(prof) == [("exit", None), ("env", None)]  # nothing located: no TZ, the host's zone
    zones[None] = "Asia/Tokyo"
    own = await lab_profile(api, safari_doc(), configuration_settings={"browser": {"timezone": "Europe/Paris"}})
    assert await run(own) == [("exit", None), ("env", "Asia/Tokyo")]  # follow_exit: the exit's, not its own
    kept = {"browser": {"timezone": "Europe/Paris", "follow_exit": False}}
    assert await run(await lab_profile(api, safari_doc(), configuration_settings=kept)) == [("env", "Europe/Paris")]


def test_zones_compare_by_name_and_utc_warns():
    from lds.diagnostics.service import same_timezone, same_zone_name
    from lds.schemas.environment import BrowserEnvironmentConfig as Env
    from lds.services.consistency import Context, validate

    assert same_timezone("Europe/Prague", "Europe/Berlin") and not same_zone_name("Europe/Prague", "Europe/Berlin")
    assert same_zone_name("Europe/Kiev", "Europe/Kyiv") and not same_zone_name(None, "UTC")
    net = {"network": "exit-de", "network_id": "n", "checked_at": "2026-11-19 10:00 UTC", "timezone": "Europe/Berlin"}
    ctx = Context(runtime="chromium", isolation="process", build_version="157.0.8103.78", network_check=net,
                  host_timezone="Etc/UTC")  # fmt: skip
    codes = lambda r: {i["code"]: i["level"] for i in r.issues}  # noqa: E731
    own = Env(timezone="Europe/Prague", follow_exit=False)  # a zone of its own (follow_exit takes the exit's)
    assert codes(validate(own, ctx))["timezone_vs_network"] == "warning"  # same offsets
    exit_zone = codes(validate(Env(), ctx))  # no zone: the exit's, not the host's UTC
    assert exit_zone["timezone_from_network"] == "info" and "timezone_utc" not in exit_zone
    unknown = Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                      network_check={**net, "timezone": None}, host_timezone="Etc/UTC")  # fmt: skip
    host = codes(validate(Env(), unknown))  # nothing located: the host's UTC, said so
    assert host["timezone_network_unknown"] == "info" and host["timezone_utc"] == "warning"
    fixed = {i["code"]: i["message"] for i in validate(Env(timezone="Etc/GMT+2", follow_exit=False), ctx).issues}
    assert "Etc/GMT+2: UTC or a fixed-offset Etc/* zone" in fixed["timezone_utc"]


async def test_doctor_warns_about_a_utc_host(container, monkeypatch):
    from lds.diagnostics import service

    monkeypatch.setattr(service, "host_timezone", lambda: "Etc/UTC")
    report = await container.extras["diagnostics"].doctor()
    row = next(c for c in report["checks"] if c["name"] == "host_timezone")
    assert row["status"] == "warning" and "Etc/UTC" in row["message"]


# ---- IPv4 only -------------------------------------------------------------------------------------------------


async def test_ipv4_only_gateway_dialers_refuse_ipv6_targets():
    proxied = build_dialer({"kind": "socks5", "host": "127.0.0.1", "port": 1, "ip_family": "ipv4"})
    for target in ("2001:db8::1", "::1"):
        with pytest.raises(DialError) as e:
            await proxied.open_tcp(target, 443)
        assert e.value.code == "ipv6_refused"
    assert build_dialer({"kind": "socks5", "host": "127.0.0.1", "port": 1}).ipv4_only is False


async def test_ip_family_flags_gateway_and_lds_default(api, container, tmp_path):
    from lds.runtime.browser import emulation
    from lds.schemas.environment import BrowserEnvironmentConfig as Env

    assert "--force-fieldtrials=WebRTC-IPv6Default/Disabled/" in emulation.chromium_flags(Env(ip_family="ipv4"))
    assert not any("fieldtrials" in f for f in emulation.chromium_flags(Env(ip_family="auto")))
    assert "--lds-ipv4-only" in emulation.native_flags(Env(ip_family="ipv4"), frozenset({"ipv4_only"}))
    assert "--lds-ipv4-only" not in emulation.native_flags(Env(ip_family="ipv4"), frozenset())
    # LDS's choice when the profile has none, at every start (no stored value: a policy change moves it)
    assert [consistency.ip_family(Env(webrtc_policy=w), k) for w, k in [("default", None), ("default", "direct"),
            ("default", "socks5"), ("default", "wireguard"), ("disable_non_proxied_udp", None), ("off", None),
            ("auto", None), ("auto", "socks5")]] == [
        "ipv4", "ipv4", "auto", "auto", "auto", "auto", "ipv4", "auto"]  # fmt: skip
    assert consistency.ip_family(Env(ip_family="auto", webrtc_policy="default"), None) == "auto"

    old = await fake_build(container, tmp_path, sorted(emulation.NATIVE_FEATURES - {"ipv4_only"}))
    p = (await api.post("/profiles", json={"name": "v4", "browser_build_id": old,
                                           "environment": {"webrtc_policy": "default"}})).json()  # fmt: skip
    assert "ip_family" not in p["environment"]  # nothing stored: decided at start
    assert p["compatibility"]["params"]["ip_family"] == "UNSUPPORTED"
    assert "ip_family_unsupported" in {i["code"] for i in p["validation"]["issues"]}
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert "--force-fieldtrials=WebRTC-IPv6Default/Disabled/" in spec.args and "--lds-ipv4-only" not in spec.args

    new = await fake_build(container, tmp_path)
    p = (await api.patch(f"/profiles/{p['id']}", json={"browser_build_id": new})).json()
    assert p["compatibility"]["params"]["ip_family"] == "NATIVE (LDS patch)"
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert "--lds-ipv4-only" in spec.args

    net = (
        await api.post("/networks", json={"name": "h", "kind": "http", "proxy": {"host": "127.0.0.1", "port": 3128}})
    ).json()
    proxied = (await api.post("/profiles", json={"name": "px", "network_id": net["id"], "browser_build_id": old,
                                                 "environment": {"webrtc_policy": "default", "follow_exit": False}})).json()  # fmt: skip
    spec, _ = await container.browsers._build_spec(await container.profiles.get(proxied["id"]))
    assert "ip_family" not in spec.gateway and "--lds-ipv4-only" not in spec.args  # the proxy's exit decides
    p = (await api.patch(f"/profiles/{proxied['id']}", json={"environment": {"ip_family": "ipv4"}})).json()
    assert p["compatibility"]["params"]["ip_family"] == "NATIVE"
    assert "ip_family_proxy" in {i["code"] for i in p["validation"]["issues"]}
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert spec.gateway["ip_family"] == "ipv4"
    p = (await api.patch(f"/profiles/{proxied['id']}", json={"browser_build_id": new})).json()
    assert p["compatibility"]["params"]["ip_family"] == "NATIVE (LDS patch)"  # the proxy still resolves names
    assert "ip_family_proxy" in {i["code"] for i in p["validation"]["issues"]}
    default = (await api.post("/profiles", json={"name": "d", "browser_build_id": old})).json()
    # webrtc_policy auto on a direct route: STUN over the default route shows an address, so LDS picks ipv4
    assert default["compatibility"]["params"]["ip_family"] == "UNSUPPORTED"
    no_udp = {"environment": {"webrtc_policy": "disable_non_proxied_udp"}}
    p = (await api.patch(f"/profiles/{default['id']}", json=no_udp)).json()
    assert p["compatibility"]["params"]["ip_family"] == "NATIVE"  # no WebRTC UDP: no address to show
    spec, _ = await container.browsers._build_spec(await container.profiles.get(default["id"]))
    assert not any("fieldtrials" in a or a == "--lds-ipv4-only" for a in spec.args)
    p = (await api.patch(f"/profiles/{default['id']}", json={"environment": {"webrtc_policy": "default"}})).json()
    assert p["compatibility"]["params"]["ip_family"] == "UNSUPPORTED"  # the policy change moved LDS's choice


async def test_ip_family_info_on_a_dual_stack_host(monkeypatch):
    from lds.schemas.environment import BrowserEnvironmentConfig as Env
    from lds.services.consistency import Context, validate

    def ctx(ipv6):
        return Context(runtime="chromium", isolation="process", build_version="157.0.8103.78", host_ipv6=ipv6)

    shows = Env(webrtc_policy="default_public_interface_only")  # STUN outside a proxy: WebRTC shows an address
    auto = shows.model_copy(update={"ip_family": "auto"})
    assert "ip_family_auto" in {i["code"] for i in validate(auto, ctx(True)).issues}  # the user's auto only
    assert "ip_family_auto" not in {i["code"] for i in validate(shows, ctx(True)).issues}  # LDS picks ipv4 there
    assert "ip_family_auto" not in {i["code"] for i in validate(auto, ctx(False)).issues}
    for policy in ("off", "disable_non_proxied_udp"):  # no address to show (the latter sends no WebRTC UDP, R3)
        hidden = auto.model_copy(update={"webrtc_policy": policy})
        assert "ip_family_auto" not in {i["code"] for i in validate(hidden, ctx(True)).issues}


# ---- Bulk proxy import ----------------------------------------------------------------------------------------


async def test_bulk_proxy_import_previews_validates_and_keeps_secrets(api, container):
    text = "\n".join([
        "# a comment",
        "10.0.0.1:3128",
        "10.0.0.2:1080:alice:pa:ss",  # a password may hold ':'
        "socks5h://bob:s%40cret@proxy.example.com:1080",
        "https://carol:pw@[2001:db8::5]:8443",
        "dave:pw2@10.0.0.3:8080",
        "socks4://10.0.0.4:1080",
        "ftp://10.0.0.5:21",
        "10.0.0.6:http",
        "10.0.0.7:8080:onlyuser",
        "socks4://user:pw@10.0.0.8:1080",
        "10.0.0.1:3128",
        "bad host!:80",
        "10.0.0.9:1080:erin:p@ss",  # '@' in a password, not user:pass@host:port
        "10.0.0.10:1080:a@b.example:pw",  # and in a user name
        "1.2.3.4:8080:user:pa@x:99",  # never a different host
    ])  # fmt: skip
    r = await api.post("/networks/import-proxies", json={"text": text, "kind": "http", "name_prefix": "imp "})
    assert r.status_code == 200, r.text
    prev = r.json()
    by = {i["line"]: i for i in prev["items"]}
    assert prev["dry_run"] and prev["valid"] == 9 and prev["errors"] == 6 and prev["created"] == []
    assert (by[14]["host"], by[14]["port"], by[14]["username"], by[14]["password"]) == ("10.0.0.9", 1080, "erin", True)
    assert (by[15]["host"], by[15]["username"]) == ("10.0.0.10", "a@b.example")
    assert (by[16]["host"], by[16]["port"], by[16]["username"]) == ("1.2.3.4", 8080, "user")
    assert (await api.get("/networks")).json() == []  # a preview creates nothing
    assert (by[2]["kind"], by[2]["host"], by[2]["port"], by[2]["name"]) == (
        "http",
        "10.0.0.1",
        3128,
        "imp 10.0.0.1:3128",
    )
    assert by[3]["username"] == "alice" and by[3]["password"] is True
    assert (by[4]["kind"], by[4]["host"], by[4]["username"]) == ("socks5", "proxy.example.com", "bob")
    assert (by[5]["kind"], by[5]["host"]) == ("https", "2001:db8::5") and by[6]["username"] == "dave"
    assert by[7]["kind"] == "socks4" and by[7]["password"] is False
    assert "unknown scheme" in by[8]["error"] and "bad port" in by[9]["error"]
    assert "expected host:port" in by[10]["error"] and "SOCKS4" in by[11]["error"]
    assert "line 2" in by[12]["error"] and "host" in by[13]["error"]
    for secret in ("pa:ss", "s@cret", "s%40cret", "pw2", "p@ss", "pa@x:99"):
        assert secret not in r.text

    r = await api.post("/networks/import-proxies", json={"text": text, "kind": "http", "dry_run": False})
    done = r.json()
    assert len(done["created"]) == 9 and not done["dry_run"]
    nets = {n["name"]: n for n in (await api.get("/networks")).json()}
    alice = nets["10.0.0.2:1080 alice"]
    assert "password" not in alice["config"]["proxy"] and alice["config"]["proxy"]["password_ref"].startswith("secret:")
    assert (await container.networks.resolved_spec(alice["id"]))["password"] == "pa:ss"
    bob = nets["proxy.example.com:1080 bob"]
    assert (await container.networks.resolved_spec(bob["id"]))["password"] == "s@cret"
    assert (await container.networks.resolved_spec(nets["1.2.3.4:8080 user"]["id"]))["password"] == "pa@x:99"
    again = (await api.post("/networks/import-proxies", json={"text": "10.0.0.1:3128"})).json()
    assert again["valid"] == 0 and "already exists" in again["items"][0]["error"]
    r = await api.post("/networks/import-proxies", json={"text": "x:1\n" * 1001})
    assert r.status_code == 413


async def test_follow_exit_locates_the_exit_at_start_when_the_proxy_moved(api, container, lab, tmp_path, monkeypatch):
    """A residential exit moved from New York to Chicago and the sessions kept the stored check's zone. A
    profile that follows its exit checks it on start (an IP check is set), without check_on_start, and asks the
    geolocation URL without a local GeoIP database; the stored check's place counts only for the same exit IP."""
    await lab.start_socks5()
    await lab.start_geo()
    await lab.start_ip_echo()
    build = await fake_build(container, tmp_path)
    net = (await api.post("/networks", json=socks(lab), params={"check": True, "geo_url": geo(lab)})).json()
    assert not net["config"]["check_on_start"] and net["last_test"]["summary"]["timezone"] == "Europe/Berlin"
    p = (await api.post("/profiles", json={"name": "f", "network_id": net["id"], "browser_build_id": build})).json()
    assert p["environment"].get("follow_exit", True)
    moved = {"ip": "203.0.113.7", "timezone": "America/New_York", "latitude": 26.1, "longitude": -80.1}
    monkeypatch.setattr(container.networks, "exit_location", lambda network_id: asyncio.sleep(0, moved))
    seen = {}

    async def launched(prof, start_check=None):
        seen["check"] = start_check
        raise LdsError("launch_reached", "the check passed")

    monkeypatch.setattr(container.browsers, "_build_spec", launched)
    start = f"/profiles/{p['id']}/start"
    assert (await api.post(start, params={"wait": True})).json()["code"] == "launch_reached"
    assert seen["check"] is None  # no IP check set: nothing to check the exit with, the stored check stands
    echo = "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])
    await api.put("/settings/diagnostics", json={"ip_echo_url": echo, "geo_url": geo(lab)})
    assert (await api.post(start, params={"wait": True})).json()["code"] == "launch_reached"
    assert seen["check"]["summary"]["timezone"] == "Europe/Berlin"  # located now, not the stored exit's zone
    place = await container.browsers.exit_place(net["id"], seen["check"])
    assert place["timezone"] == "Europe/Berlin" and place["latitude"] != moved["latitude"]
    unlocated = await container.browsers.exit_place(net["id"], {"summary": {"ip": "198.51.100.1"}})
    assert unlocated["timezone"] is None  # another exit than the stored one: none of its place
    same = await container.browsers.exit_place(net["id"], {"summary": {"ip": moved["ip"]}})
    assert same["timezone"] == "America/New_York"  # the same exit: the stored place stands
    # a start that follows the exit takes a located one; one it cannot locate runs with the fallback place and a
    # warning (no exit_unlocated refusal)
    place, warning = await container.browsers.located_exit(net["id"], seen["check"])
    assert place["country_code"] == "DE" and warning is None
    # another exit: none of the stored place, its own zone and languages
    place, warning = await container.browsers.located_exit(net["id"], {"summary": {"ip": "198.51.100.1"}})
    assert place["timezone"] is None and "198.51.100.1 and located no country and zone" in warning, warning
    assert "its own time zone (else this machine's) and languages" in warning, warning
    # none seen: the stored check stands, its zone is kept and only its country is missing
    place, warning = await container.browsers.located_exit(net["id"], None)
    assert place["timezone"] == "America/New_York" and "no check on start" in warning, warning
    assert "last check located no country: it runs with its own languages and locale" in warning, warning
    assert (await container.browsers.located_exit(None, None))[1] is None  # no network: this machine is the exit
    await api.put("/settings/diagnostics", json={"geo_url": geo(lab)})  # the service alone names the exit IP too
    assert (await api.post(start, params={"wait": True})).json()["code"] == "launch_reached"
    assert seen["check"]["summary"]["timezone"] == "Europe/Berlin"
