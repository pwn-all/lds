import base64
import os

KEY = base64.b64encode(os.urandom(32)).decode()


async def test_import_wireguard_openvpn_and_ssh_config(api):
    wg = f"[Interface]\nPrivateKey = {KEY}\nAddress = 10.8.0.2/32\nDNS = 10.8.0.1\n\n[Peer]\nPublicKey = {KEY}\n" \
         "Endpoint = 198.51.100.1:51820\nAllowedIPs = 0.0.0.0/0\n"
    r = await api.post("/networks/import", files={"file": ("office.conf", wg.encode())})
    assert r.status_code == 201, r.text
    net = (await api.get(f"/networks/{r.json()['networks'][0]['id']}")).json()
    assert net["kind"] == "wireguard" and KEY not in str(net["config"]["wireguard"].get("private_key", ""))
    assert net["config"]["wireguard"]["private_key_ref"].startswith("secret:")
    assert net["compatibility"]["requires_os_isolation"] is True

    ovpn = "client\ndev tun\nremote vpn.example 1194\n<ca>\n-----BEGIN CERTIFICATE-----\nAA\n-----END CERTIFICATE-----\n</ca>\n" \
           "<key>\n-----BEGIN PRIVATE KEY-----\nBB\n-----END PRIVATE KEY-----\n</key>\n"
    r = await api.post("/networks/import", files={"file": ("work.ovpn", ovpn.encode())})
    body = r.json()
    assert r.status_code == 201 and body["networks"][0]["inline_blocks"] == ["ca", "key"]
    net = (await api.get(f"/networks/{body['networks'][0]['id']}")).json()
    assert "PRIVATE KEY" not in str(net) and set(net["config"]["openvpn"]["inline_refs"]) == {"ca", "key"}

    bad = ovpn.replace("dev tun", "dev tun\nup /tmp/pwn.sh")
    r = await api.post("/networks/import", files={"file": ("evil.ovpn", bad.encode())})
    assert r.status_code == 400 and r.json()["code"] == "ovpn_forbidden"

    sshcfg = "Host jump\n  HostName 192.0.2.7\n  User qa\n  Port 2222\n  IdentityFile ~/.ssh/id_ed25519\n" \
             "  LocalForward 9000 127.0.0.1:80\n  ProxyJump other\nHost *\n  ServerAliveInterval 30\n"
    r = await api.post("/networks/import", files={"file": ("config", sshcfg.encode())}, data={"dry_run": "true"})
    res = r.json()
    assert res["dry_run"] and res["networks"] == [{"name": "jump", "kind": "ssh", "inline_blocks": []}]
    assert any("IdentityFile" in w for w in res["warnings"]) and any("ProxyJump" in w for w in res["warnings"])
    assert (await api.get("/networks")).json().__len__() == 2  # dry run created nothing
    r = await api.post("/networks/import", files={"file": ("config", b"Host x\n  ProxyCommand nc %h %p\n")})
    assert r.status_code == 400 and r.json()["code"] == "ssh_forbidden"


async def test_api_rejects_raw_openvpn_with_inline_or_scripts(api):
    r = await api.post("/networks", json={"name": "o", "kind": "openvpn", "openvpn": {
        "config": "client\nremote a 1\n<ca>\nx\n</ca>\n"}})
    assert r.status_code == 400 and r.json()["code"] == "ovpn_inline"
    r = await api.post("/networks", json={"name": "o", "kind": "openvpn", "openvpn": {
        "config": "client\nremote a 1\nplugin /x.so\n", "inline_refs": {"ca": "secret:x"}}})
    assert r.status_code == 400 and r.json()["code"] == "ovpn_forbidden"
