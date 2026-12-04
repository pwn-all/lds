from lds.models.orm import Secret


async def test_network_secrets_are_extracted_and_tests_are_real(api, container, lab):
    await lab.start_tcp_echo()
    await lab.start_socks5(users={"u": "s3cr3t-pass"})
    await lab.start_dns()
    await lab.start_ip_echo()
    host, port = lab.endpoints["socks5"]
    r = await api.post("/networks", json={"name": "lab socks", "kind": "socks5",
                                          "proxy": {"host": host, "port": port, "username": "u",
                                                    "password": "s3cr3t-pass"}})
    assert r.status_code == 201, r.text
    net = r.json()
    assert "s3cr3t-pass" not in r.text
    assert net["config"]["proxy"]["password_ref"].startswith("secret:")
    assert net["compatibility"]["udp"].startswith("if the server supports")
    async with container.db.session() as s:
        row = await s.get(Secret, net["config"]["proxy"]["password_ref"].removeprefix("secret:"))
        assert row.ciphertext and b"s3cr3t-pass" not in row.ciphertext

    dns_h, dns_p = lab.endpoints["dns"]
    echo_h, echo_p = lab.endpoints["tcp_echo"]
    ip_h, ip_p = lab.endpoints["http_ip_echo"]
    rep = (await api.post(f"/networks/{net['id']}/test", json={
        "tcp_target": f"{echo_h}:{echo_p}", "udp_dns_server": f"{dns_h}:{dns_p}", "dns_name": "lds.test",
        "ip_echo_url": f"http://{ip_h}:{ip_p}/"})).json()
    checks = {c["name"]: c for c in rep["checks"]}
    assert rep["status"] == "ok", rep
    assert checks["udp_associate"]["answers"] == ["127.0.0.1"]
    assert checks["egress_ip"]["ip"] == "127.0.0.1"

    # updating without a password keeps the stored secret
    r = await api.put(f"/networks/{net['id']}", json={"name": "lab socks 2", "kind": "socks5",
                                                      "proxy": {"host": host, "port": port, "username": "u"}})
    assert r.json()["config"]["proxy"]["password_ref"] == net["config"]["proxy"]["password_ref"]
    rep = (await api.post(f"/networks/{net['id']}/test", json={})).json()
    assert {c["name"]: c["status"] for c in rep["checks"]}["proxy_auth"] == "ok"

    prof = (await api.post("/profiles", json={"name": "uses net", "network_id": net["id"]})).json()
    assert (await api.delete(f"/networks/{net['id']}")).status_code == 409
    await api.delete(f"/profiles/{prof['id']}")
    assert (await api.delete(f"/networks/{net['id']}")).status_code == 200
    async with container.db.session() as s:
        assert await s.get(Secret, net["config"]["proxy"]["password_ref"].removeprefix("secret:")) is None


async def test_http_network_reports_udp_unsupported_and_ssh_asks_to_trust_key(api, lab):
    await lab.start_http_proxy()
    known = await lab.start_ssh({"qa": "pw"})
    h, p = lab.endpoints["http_proxy"]
    net = (await api.post("/networks", json={"name": "h", "kind": "http", "proxy": {"host": h, "port": p}})).json()
    rep = (await api.post(f"/networks/{net['id']}/test", json={})).json()
    checks = {c["name"]: c for c in rep["checks"]}
    assert checks["udp"]["status"] == "unsupported" and checks["proxy_auth"]["status"] == "ok"

    sh, sp = lab.endpoints["ssh"]
    ssh = (await api.post("/networks", json={"name": "s", "kind": "ssh", "ssh": {
        "host": sh, "port": sp, "username": "qa", "auth": "password", "password": "pw"}})).json()
    rep = (await api.post(f"/networks/{ssh['id']}/test", json={})).json()
    assert rep["status"] == "failed" and rep["ssh_host_key"]["known_hosts_line"].split()[1:] == known.split()[1:]
    rep = (await api.post(f"/networks/{ssh['id']}/test", json={
        "trust_host_key": rep["ssh_host_key"]["known_hosts_line"],
        "tcp_target": f"{h}:{p}"})).json()
    assert rep["status"] == "ok", rep
