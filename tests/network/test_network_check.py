"""Checking a proxy before it is added: validity, ping, exit IP and location (timezone, city, country), UDP."""

from lds.network.manager import parse_geo


def socks(lab, **proxy):
    h, p = lab.endpoints["socks5"]
    return {"name": "lab socks", "kind": "socks5", "proxy": {"host": h, "port": p, **proxy}}


def opts(lab):
    out = {"geo_url": "http://{}:{}/json".format(*lab.endpoints["geo"])}
    if "stun" in lab.endpoints:
        out["stun_server"] = "{}:{}".format(*lab.endpoints["stun"])
    return out


async def test_check_reports_location_udp_and_ping_without_saving(api, lab):
    await lab.start_socks5(users={"u": "s3cr3t"})
    await lab.start_geo()
    await lab.start_stun()
    r = await api.post("/networks/check", json={"network": socks(lab, username="u", password="s3cr3t",
                                                                udp_associate=True), **opts(lab)})
    assert r.status_code == 200, r.text
    rep = r.json()
    s = rep["summary"]
    assert s["valid"] is True and rep["status"] == "ok", rep
    assert (s["ip"], s["country_code"], s["city"], s["timezone"]) == ("127.0.0.1", "DE", "Berlin", "Europe/Berlin")
    assert (s["latitude"], s["longitude"]) == (52.5244, 13.4105) and s["org"] == "AS64500 LDS Test Lab"
    assert s["udp"] == "full" and s["udp_ip"] == "127.0.0.1" and not s["warnings"]
    assert s["ping_ms"] > 0
    assert lab.stats.stun_from and all(port in lab.stats.udp_relay_ports for _, port in lab.stats.stun_from)
    assert "s3cr3t" not in r.text
    assert (await api.get("/networks")).json() == []  # nothing was saved


async def test_create_with_check_refuses_a_broken_proxy_unless_forced(api, lab):
    await lab.start_socks5(users={"u": "right"})
    await lab.start_geo()
    await lab.start_stun()
    body = socks(lab, username="u", password="wrong")
    rep = (await api.post("/networks/check", json={"network": body, **opts(lab)})).json()
    assert rep["summary"]["valid"] is False and "proxy_auth" in rep["summary"]["failed"] and rep["status"] == "failed"

    r = await api.post("/networks", json=body, params={"check": True, **opts(lab)})
    assert r.status_code == 422 and r.json()["code"] == "network_check_failed"
    assert r.json()["details"]["report"]["summary"]["valid"] is False
    assert (await api.get("/networks")).json() == []

    r = await api.post("/networks", json=body, params={"check": True, "force": True, **opts(lab)})
    assert r.status_code == 201
    assert r.json()["last_test"]["summary"]["valid"] is False  # saved with the failed report to look at

    good = (await api.post("/networks", json={**socks(lab, username="u", password="right"), "name": "good"},
                           params={"check": True, **opts(lab)})).json()
    assert good["last_test"]["summary"]["timezone"] == "Europe/Berlin" and good["last_test_at"]


async def test_editing_reuses_the_stored_password_and_udp_problems_are_warnings(api, lab):
    await lab.start_socks5(users={"u": "pw"}, udp=False)
    await lab.start_geo()
    await lab.start_stun()
    net = (await api.post("/networks", json=socks(lab, username="u", password="pw", udp_associate=True))).json()
    body = {**socks(lab, username="u", udp_associate=True), "name": "renamed"}  # password left empty: keep it
    rep = (await api.post("/networks/check", json={"network": body, "network_id": net["id"], **opts(lab)})).json()
    s = rep["summary"]
    assert s["valid"] is True and s["udp"] == "none" and s["warnings"], rep  # TCP fine, UDP refused
    assert rep["status"] == "warning"  # usable, with a problem off the TCP path
    r = await api.put(f"/networks/{net['id']}", json=body, params={"check": True, **opts(lab)})
    assert r.status_code == 200 and r.json()["name"] == "renamed"
    assert r.json()["last_test"]["summary"]["udp"] == "none"


async def test_http_proxy_and_ssh_checks(api, lab):
    await lab.start_http_proxy()
    await lab.start_geo()
    known = await lab.start_ssh({"qa": "pw"})
    h, p = lab.endpoints["http_proxy"]
    rep = (await api.post("/networks/check", json={
        "network": {"name": "h", "kind": "http", "proxy": {"host": h, "port": p}}, **opts(lab)})).json()
    assert rep["summary"]["valid"] and rep["summary"]["udp"] == "unsupported"
    assert rep["summary"]["city"] == "Berlin"  # the geolocation request went through the HTTP proxy

    sh, sp = lab.endpoints["ssh"]
    ssh = {"name": "s", "kind": "ssh", "ssh": {"host": sh, "port": sp, "username": "qa", "auth": "password",
                                               "password": "pw"}}
    rep = (await api.post("/networks/check", json={"network": ssh, **opts(lab)})).json()
    assert not rep["summary"]["valid"] and rep["ssh_host_key"]["known_hosts_line"].split()[1:] == known.split()[1:]
    line = rep["ssh_host_key"]["known_hosts_line"]
    rep = (await api.post("/networks/check", json={"network": ssh, "trust_host_key": line, **opts(lab)})).json()
    assert rep["summary"]["valid"] and rep["summary"]["timezone"] == "Europe/Berlin", rep


async def test_configured_geo_service_is_used_and_profiles_are_warned(api, container, lab):
    await lab.start_socks5()
    await lab.start_geo()
    container.settings.diag_geo_url = "http://{}:{}/json".format(*lab.endpoints["geo"])
    net = (await api.post("/networks", json=socks(lab), params={"check": True})).json()
    assert net["last_test"]["summary"]["country_code"] == "DE"
    own = {"timezone": "America/New_York", "follow_exit": False}  # its own zone (following, the exit's wins)
    p = (await api.post("/profiles", json={"name": "tz", "network_id": net["id"], "environment": own})).json()
    assert "timezone_vs_network" in {i["code"] for i in p["validation"]["issues"]}
    p = (await api.patch(f"/profiles/{p['id']}", json={"environment": {"timezone": "Europe/Berlin"}})).json()
    assert "timezone_vs_network" not in {i["code"] for i in p["validation"]["issues"]}


async def test_timezone_and_coordinates_apply_once_from_the_last_network_check(api, container, lab):
    await lab.start_socks5()
    await lab.start_geo()
    container.settings.diag_geo_url = "http://{}:{}/json".format(*lab.endpoints["geo"])
    net = (await api.post("/networks", json=socks(lab), params={"check": True})).json()
    p = (await api.post("/profiles", json={"name": "geo", "network_id": net["id"], "environment": {
        "timezone": "America/New_York", "geolocation": {"latitude": 1, "longitude": 2, "accuracy": 20},
        "follow_exit": False}})).json()  # fmt: skip
    r = await api.post(f"/profiles/{p['id']}/network-location")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["applied"] == {"timezone": "Europe/Berlin",
                               "geolocation": {"latitude": 52.5244, "longitude": 13.4105, "accuracy": 20}}
    assert body["source"]["network"] == "lab socks" and body["source"]["checked_at"]
    env = body["profile"]["environment"]
    assert env["timezone"] == "Europe/Berlin" and env["geolocation"]["latitude"] == 52.5244
    assert env["noise_seed"] == p["environment"]["noise_seed"]  # the rest of the profile is untouched
    issues = {i["code"]: i["message"] for i in body["profile"]["validation"]["issues"]}
    assert "'lab socks'" in issues["timezone_matches_network"] and "geolocation_matches_network" in issues
    assert "timezone_vs_network" not in issues
    rec = next(e for e in await container.audit.list() if e.action == "profile.network_location")
    assert rec.target_id == p["id"] and rec.details["applied"] == body["applied"]
    assert rec.details["source"]["network"] == "lab socks" and rec.details["source"]["checked_at"]

    # once: a later check that finds another exit changes nothing, the report says so
    await container.networks.store_test(net["id"], {**net["last_test"], "summary": {
        **net["last_test"]["summary"], "timezone": "Asia/Tokyo", "latitude": 35.6, "longitude": 139.7}})
    p2 = (await api.post(f"/profiles/{p['id']}/validate")).json()
    assert {i["code"] for i in p2["issues"]} >= {"timezone_vs_network"}
    assert (await api.get(f"/profiles/{p['id']}")).json()["environment"]["timezone"] == "Europe/Berlin"

    bare = (await api.post("/profiles", json={"name": "no-net"})).json()
    r = await api.post(f"/profiles/{bare['id']}/network-location")
    assert r.status_code == 409 and r.json()["code"] == "no_network"
    unchecked = (await api.post("/networks", json={**socks(lab), "name": "unchecked"})).json()
    p3 = (await api.post("/profiles", json={"name": "u", "network_id": unchecked["id"]})).json()
    r = await api.post(f"/profiles/{p3['id']}/network-location")
    assert r.status_code == 409 and r.json()["code"] == "no_network_location"
    # what a geolocation service answered is checked before it reaches the profile
    await container.networks.store_test(unchecked["id"], {"status": "ok", "checks": [], "summary": {
        "timezone": "Europe/Berlin", "latitude": 200.0, "longitude": 13.4}})
    r = await api.post(f"/profiles/{p3['id']}/network-location")
    assert r.status_code == 422 and r.json()["code"] == "bad_network_location"
    assert "timezone" not in (await api.get(f"/profiles/{p3['id']}")).json()["environment"]


def test_geolocation_answers_of_common_services():
    ip_api = {"status": "success", "country": "Germany", "countryCode": "DE", "regionName": "Berlin",
              "city": "Berlin", "lat": 52.52, "lon": 13.4, "timezone": "Europe/Berlin", "isp": "ISP", "query": "1.2.3.4"}
    ipwho = {"ip": "1.2.3.4", "country": "Japan", "country_code": "JP", "city": "Tokyo", "latitude": 35.6,
             "longitude": 139.7, "timezone": {"id": "Asia/Tokyo", "utc": "+09:00"}}
    offset_only = {"ip": "1.2.3.4", "country": "LB", "time_zone": "+02:00"}
    a, b, c = parse_geo(ip_api), parse_geo(ipwho), parse_geo(offset_only)
    assert (a["ip"], a["country"], a["country_code"], a["timezone"], a["org"]) == (
        "1.2.3.4", "Germany", "DE", "Europe/Berlin", "ISP")
    assert (b["country_code"], b["city"], b["timezone"], b["latitude"]) == ("JP", "Tokyo", "Asia/Tokyo", 35.6)
    assert c["country_code"] == "LB" and c["timezone"] is None  # an offset is not a usable timezone


def make_mmdb(path):
    """A GeoLite2-City-shaped database: loopback is "in Lima"."""
    from mmdb_writer import MMDBWriter
    from netaddr import IPSet

    w = MMDBWriter(ip_version=4, database_type="GeoLite2-City", languages=["en"], description="LDS test")
    w.insert_network(IPSet(["127.0.0.0/8"]), {
        "city": {"names": {"en": "Lima"}}, "country": {"iso_code": "PE", "names": {"en": "Peru"}},
        "subdivisions": [{"names": {"en": "Lima Province"}}],
        "location": {"time_zone": "America/Lima", "latitude": -12.04, "longitude": -77.03}})
    w.to_db_file(str(path))
    return path


async def test_local_check_ip_from_a_json_field_location_from_maxmind_and_latency(api, lab, tmp_path):
    await lab.start_socks5()
    await lab.start_ip_echo(as_json=True)
    await lab.start_ip_echo()
    await lab.start_stun()
    db = make_mmdb(tmp_path / "GeoLite2-City.mmdb")
    settings = {"ip_echo_url": "http://{}:{}/".format(*lab.endpoints["http_ip_echo_json"]), "ip_echo_field": "meta.ip",
                "geoip_db": str(db), "ping_url": "http://{}:{}/".format(*lab.endpoints["http_ip_echo"]),
                "stun_server": "{}:{}".format(*lab.endpoints["stun"])}
    r = await api.put("/settings/diagnostics", json=settings)
    assert r.status_code == 200 and r.json()["geoip"]["database_type"] == "GeoLite2-City"
    assert (await api.get("/settings/diagnostics")).json()["ip_echo_field"] == "meta.ip"

    rep = (await api.post("/networks/check", json={"network": socks(lab)})).json()  # endpoints from Settings
    s = rep["summary"]
    assert s["valid"] and (s["ip"], s["city"], s["country_code"], s["timezone"]) == (
        "127.0.0.1", "Lima", "PE", "America/Lima"), rep
    assert s["region"] == "Lima Province" and s["geo_source"].startswith("GeoLite2-City")
    assert {c["name"] for c in rep["checks"]} >= {"egress_ip", "geoip", "latency", "udp_associate"}
    assert "geo" not in {c["name"] for c in rep["checks"]}  # no geolocation service was contacted
    assert all(s[k] is not None and s[k] >= 0 for k in ("ping_ms", "ping_direct_ms", "ping_via_proxy_ms"))  # loopback: ~0
    assert s["exit_to_target_ms"] is not None and s["ping_target"] == "127.0.0.1"
    assert s["udp"] == "full"

    bad = dict(settings, ip_echo_field="missing")
    await api.put("/settings/diagnostics", json=bad)
    rep = (await api.post("/networks/check", json={"network": socks(lab)})).json()
    egress = next(c for c in rep["checks"] if c["name"] == "egress_ip")
    assert egress["status"] == "failed" and "missing" in egress["message"] and not rep["summary"]["valid"]


async def test_geoip_database_is_validated_and_can_be_uploaded(api, container, tmp_path):
    junk = tmp_path / "junk.mmdb"
    junk.write_bytes(b"not a database")
    r = await api.put("/settings/diagnostics", json={"geoip_db": str(junk)})
    assert r.status_code >= 400 and r.json()["code"] == "geoip_invalid"
    r = await api.put("/settings/diagnostics", json={"ping_url": "ftp://example.com"})
    assert r.status_code == 422

    db = make_mmdb(tmp_path / "upload.mmdb")
    r = await api.post("/settings/diagnostics/geoip", files={"file": ("GeoLite2 City.mmdb", db.read_bytes())})
    assert r.status_code == 201 and r.json()["database_type"] == "GeoLite2-City"
    stored = (await api.get("/settings/diagnostics")).json()
    assert stored["geoip_db"] == str(container.settings.data_dir / "geoip" / "GeoLite2_City.mmdb")
    assert stored["geoip"]["database_type"] == "GeoLite2-City"
    r = await api.post("/settings/diagnostics/geoip", files={"file": ("x.mmdb", b"junk")})
    assert r.status_code >= 400 and not (container.settings.data_dir / "geoip" / "x.mmdb").exists()


def test_timezone_for_databases_without_one(tmp_path):
    """DB-IP Lite has no time zones: one is taken from tzdata only where the country has a single offset."""
    from pathlib import Path

    from mmdb_writer import MMDBWriter
    from netaddr import IPSet

    from lds.network.geoip import country_zone, lookup

    w = MMDBWriter(ip_version=4, database_type="DBIP-City-Lite", languages=["en"], description="LDS test")
    w.insert_network(IPSet(["10.1.0.0/16"]), {"country": {"iso_code": "PE"}, "location": {"latitude": -8.1, "longitude": -79.0}})
    w.insert_network(IPSet(["10.2.0.0/16"]), {"country": {"iso_code": "US"}, "location": {"latitude": 47.6, "longitude": -122.3}})
    db = tmp_path / "dbip.mmdb"
    w.to_db_file(str(db))
    pe, us = lookup(Path(db), "10.1.2.3"), lookup(Path(db), "10.2.3.4")
    assert (pe["timezone"], pe["timezone_source"]) == ("America/Lima", "derived")
    assert us["timezone"] is None  # several offsets: no guess that could be an hour off
    # Germany's zones share the offsets, but the nearest zone.tab city put Frankfurt in Europe/Busingen
    assert country_zone("FR") == "Europe/Paris" and country_zone("DE") is None and country_zone("RU") is None


async def test_a_database_without_the_zone_asks_the_geolocation_service(api, lab, tmp_path):
    """DB-IP Lite locates a country of several zones without one (country_zone does not guess, also
    where they share the offsets: Frankfurt is not Europe/Busingen); the geolocation URL of Settings → Diagnostics
    then gives the exit's zone. A service that fails behind a located database is a warning, not an unusable
    network. A database with the zone is asked alone."""
    from mmdb_writer import MMDBWriter
    from netaddr import IPSet

    from tests.conftest import free_port

    await lab.start_socks5()
    await lab.start_ip_echo()
    await lab.start_geo()
    w = MMDBWriter(ip_version=4, database_type="DBIP-City-Lite", languages=["en"], description="LDS test")
    w.insert_network(IPSet(["127.0.0.0/8"]), {"country": {"iso_code": "DE"},
                                              "location": {"latitude": 50.11, "longitude": 8.68}})  # fmt: skip
    dbip = tmp_path / "dbip.mmdb"
    w.to_db_file(str(dbip))
    settings = {"ip_echo_url": "http://{}:{}/".format(*lab.endpoints["http_ip_echo"]), "geoip_db": str(dbip),
                "geo_url": opts(lab)["geo_url"]}  # fmt: skip
    assert (await api.put("/settings/diagnostics", json=settings)).status_code == 200
    rep = (await api.post("/networks/check", json={"network": socks(lab)})).json()
    assert {"geoip", "geo"} <= {c["name"] for c in rep["checks"]}, rep
    assert rep["summary"]["valid"] and rep["summary"]["timezone"] == "Europe/Berlin"  # the service's
    down = f"http://127.0.0.1:{free_port()}/json"  # nothing listens there
    assert (await api.put("/settings/diagnostics", json={**settings, "geo_url": down})).status_code == 200
    rep = (await api.post("/networks/check", json={"network": socks(lab)})).json()
    s = rep["summary"]
    assert rep["status"] == "warning" and s["valid"] and s["country_code"] == "DE" and s["timezone"] is None, rep
    await api.put("/settings/diagnostics", json={**settings, "geoip_db": str(make_mmdb(tmp_path / "city.mmdb"))})
    rep = (await api.post("/networks/check", json={"network": socks(lab)})).json()
    assert "geo" not in {c["name"] for c in rep["checks"]} and rep["summary"]["timezone"] == "America/Lima"


async def test_a_proxy_that_relays_udp_with_udp_associate_off_gets_a_hint(api, lab):
    """The check finds UDP relayed although the network does not say so."""
    await lab.start_socks5()
    await lab.start_geo()
    await lab.start_stun()
    rep = (await api.post("/networks/check", json={"network": socks(lab), **opts(lab)})).json()
    s = rep["summary"]
    assert s["udp"] == "full" and any("udp_associate is off" in w for w in s["warnings"]), s
