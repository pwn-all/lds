"""Root-only test network: a "server" namespace reachable from the root namespace over a veth, with a
WireGuard peer, an OpenVPN server and small TCP services bound to the tunnel addresses.

Used by tests/network/test_netns.py and by `python -m tests.network.netns_lab up|down` for manual or
Chromium end-to-end checks (client configs are written to /tmp/lds-netns-lab, readable by other users).
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import ipaddress
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

SRV = "ldst-srv"
HOST_IF, SRV_IF = "ldst-h", "ldst-s"
HOST_IP, SRV_IP = "10.250.0.1", "10.250.0.2"
WG_SRV, WG_CLIENT = "10.77.0.1", "10.77.0.2"
OVPN_NET = "10.88.0.0"
OUT = Path("/tmp/lds-netns-lab")

ECHO = r"""
import socket, sys, threading
host, port = sys.argv[1], int(sys.argv[2])
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind((host, port)); s.listen()
def serve(c, a):
    data = c.recv(4096)
    if data.startswith(b"GET "):  # tiny HTTP: answer with the caller's address (egress check)
        body = a[0].encode()
        c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nAccess-Control-Allow-Origin: *\r\n"
                  b"Content-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
    else:
        c.sendall(data)
    c.close()
while True:
    c, a = s.accept(); threading.Thread(target=serve, args=(c, a), daemon=True).start()
"""

# STUN Binding responder (RFC 5389 XOR-MAPPED-ADDRESS): WebRTC in a tunnel namespace gathers srflx candidates.
STUN = r"""
import socket, struct, sys
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind((sys.argv[1], int(sys.argv[2])))
while True:
    data, (ip, port) = s.recvfrom(2048)
    if len(data) < 20 or data[:2] != b"\x00\x01":
        continue
    xip = bytes(a ^ b for a, b in zip(socket.inet_aton(ip), b"\x21\x12\xa4\x42"))
    attr = struct.pack("!HHBBH", 0x0020, 8, 0, 1, port ^ 0x2112) + xip
    s.sendto(struct.pack("!HHI", 0x0101, len(attr), 0x2112A442) + data[8:20] + attr, (ip, port))
"""


def sh(*argv: str, check: bool = True, input_: str | None = None) -> str:
    r = subprocess.run(argv, capture_output=True, text=True, input=input_, check=False)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(argv)}: {r.stderr.strip()}")
    return r.stdout


def wg_keypair() -> tuple[str, str]:
    priv = sh("wg", "genkey").strip()
    return priv, sh("wg", "pubkey", input_=priv).strip()


def pki() -> dict[str, str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = dt.datetime.now(dt.UTC)

    def pem_key(k: ec.EllipticCurvePrivateKey) -> str:
        return k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                               serialization.NoEncryption()).decode()

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "LDS test CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(hours=1))
          .not_valid_after(now + dt.timedelta(days=2))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
          .sign(ca_key, hashes.SHA256()))

    def leaf(cn: str, eku: x509.ObjectIdentifier) -> tuple[str, str]:
        key = ec.generate_private_key(ec.SECP256R1())
        cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
                .issuer_name(ca_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(hours=1)).not_valid_after(now + dt.timedelta(days=2))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(True, False, True, False, False, False, False, False, False),
                               critical=True)
                .add_extension(x509.ExtendedKeyUsage([eku]), critical=False)
                .sign(ca_key, hashes.SHA256()))
        return cert.public_bytes(serialization.Encoding.PEM).decode(), pem_key(key)

    srv_cert, srv_key = leaf("lds-test-server", ExtendedKeyUsageOID.SERVER_AUTH)
    cli_cert, cli_key = leaf("lds-test-client", ExtendedKeyUsageOID.CLIENT_AUTH)
    return {"ca": ca.public_bytes(serialization.Encoding.PEM).decode(), "srv_cert": srv_cert, "srv_key": srv_key,
            "cli_cert": cli_cert, "cli_key": cli_key}


def _started(pid: int) -> str:
    """When process `pid` started (clock ticks since boot; "" for none): with it a pid names one process for good."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        return ""


def _record(name: str, pid: int) -> None:  # turnserver's own --pidfile is another file: it has only the pid
    (OUT / f"{name}.pid").write_text(f"{pid} {_started(pid)}")


def down() -> None:
    for pidfile in OUT.glob("*.pid") if OUT.exists() else []:
        pid, _, started = pidfile.read_text().partition(" ")
        # root kills here: never a process that got the pid of an earlier lab's
        if pid.isdigit() and started and _started(int(pid)) == started:
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid), 9)
        pidfile.unlink(missing_ok=True)
    sh("ip", "netns", "del", SRV, check=False)
    sh("ip", "link", "del", HOST_IF, check=False)
    (OUT / "lab.json").unlink(missing_ok=True)  # browser tests skip on it; a stale one made them fail after the root lane


def _spawn_in_srv(name: str, *argv: str) -> None:
    log = (OUT / f"{name}.log").open("ab")
    p = subprocess.Popen(["ip", "netns", "exec", SRV, *argv], stdout=log, stderr=log, start_new_session=True)
    _record(name, p.pid)


def up() -> dict[str, object]:
    down()
    OUT.mkdir(exist_ok=True)
    OUT.chmod(0o755)
    sh("ip", "netns", "add", SRV)
    sh("ip", "link", "add", HOST_IF, "type", "veth", "peer", "name", SRV_IF)
    sh("ip", "link", "set", SRV_IF, "netns", SRV)
    sh("ip", "addr", "add", f"{HOST_IP}/30", "dev", HOST_IF)
    sh("ip", "link", "set", HOST_IF, "up")
    sh("ip", "-n", SRV, "addr", "add", f"{SRV_IP}/30", "dev", SRV_IF)
    sh("ip", "-n", SRV, "link", "set", SRV_IF, "up")
    sh("ip", "-n", SRV, "link", "set", "lo", "up")
    # WireGuard peer
    s_priv, s_pub = wg_keypair()
    c_priv, c_pub = wg_keypair()
    sh("ip", "-n", SRV, "link", "add", "wgs", "type", "wireguard")
    keyf = Path("/etc/wireguard/ldst-srv.key")  # wg's AppArmor profile only reads /etc/wireguard
    keyf.write_text(s_priv)
    keyf.chmod(0o600)
    sh("ip", "netns", "exec", SRV, "wg", "set", "wgs", "listen-port", "51820", "private-key", str(keyf),
       "peer", c_pub, "allowed-ips", f"{WG_CLIENT}/32")
    keyf.unlink()
    sh("ip", "-n", SRV, "addr", "add", f"{WG_SRV}/24", "dev", "wgs")
    sh("ip", "-n", SRV, "link", "set", "wgs", "up")
    wg_client = (f"[Interface]\nPrivateKey = {c_priv}\nAddress = {WG_CLIENT}/32\nDNS = {WG_SRV}\n\n"
                 f"[Peer]\nPublicKey = {s_pub}\nEndpoint = {SRV_IP}:51820\nAllowedIPs = 0.0.0.0/0\n"
                 "PersistentKeepalive = 5\n")
    (OUT / "client-wg.conf").write_text(wg_client)
    # OpenVPN server
    certs = pki()
    srv_dir = OUT / "ovpn-server"
    srv_dir.mkdir(exist_ok=True)
    for k in ("ca", "srv_cert", "srv_key"):
        (srv_dir / f"{k}.pem").write_text(certs[k])
    (srv_dir / "srv_key.pem").chmod(0o600)
    (srv_dir / "server.conf").write_text(
        f"port 1194\nproto udp\ndev tun\ntopology subnet\nserver {OVPN_NET} 255.255.255.0\n"
        f"ca {srv_dir}/ca.pem\ncert {srv_dir}/srv_cert.pem\nkey {srv_dir}/srv_key.pem\ndh none\n"
        'push "dhcp-option DNS 10.88.0.1"\nkeepalive 2 10\ndata-ciphers AES-256-GCM\nverb 3\n'
        "persist-key\npersist-tun\n")
    _spawn_in_srv("openvpn-server", "openvpn", "--config", str(srv_dir / "server.conf"))
    ovpn_client = (f"client\ndev tun\nproto udp\nremote {SRV_IP} 1194\nnobind\nremote-cert-tls server\n"
                   f"data-ciphers AES-256-GCM\nverb 3\n<ca>\n{certs['ca']}</ca>\n<cert>\n{certs['cli_cert']}</cert>\n"
                   f"<key>\n{certs['cli_key']}</key>\n")
    (OUT / "client.ovpn").write_text(ovpn_client)
    # wait for the OpenVPN server tun before binding services to it
    for _ in range(100):
        if "10.88.0.1" in sh("ip", "-n", SRV, "addr", check=False):
            break
        time.sleep(0.1)
    for name, host in (("echo-wg", WG_SRV), ("echo-ovpn", "10.88.0.1"), ("echo-veth", SRV_IP)):
        _spawn_in_srv(name, sys.executable, "-c", ECHO, host, "7000")
    _spawn_in_srv("stun", sys.executable, "-c", STUN, "0.0.0.0", "3478")  # behind both tunnels
    turn = coturn()
    # A service in the root namespace: reachable directly from the host, never through the tunnels
    # (the server namespace does not forward), so a profile can only reach it by bypassing its tunnel.
    log = (OUT / "echo-host.log").open("ab")
    p = subprocess.Popen([sys.executable, "-c", ECHO, HOST_IP, "7001"], stdout=log, stderr=log,
                         start_new_session=True)
    _record("echo-host", p.pid)
    time.sleep(0.5)
    for f in OUT.iterdir():
        if f.is_file() and f.suffix in {".conf", ".ovpn"}:
            f.chmod(0o644)  # test material only: the unprivileged test runner reads it
    info = {"wg_conf": str(OUT / "client-wg.conf"), "ovpn_conf": str(OUT / "client.ovpn"),
            "wg_echo": f"{WG_SRV}:7000", "ovpn_echo": "10.88.0.1:7000", "outside_echo": f"{SRV_IP}:7000", "host_echo": f"{HOST_IP}:7001",
            "srv_ip": SRV_IP, "wg_stun": f"{WG_SRV}:3478", "ovpn_stun": "10.88.0.1:3478", **turn}
    (OUT / "lab.json").write_text(json.dumps(info))
    (OUT / "lab.json").chmod(0o644)
    return info


def coturn() -> dict[str, str]:
    """A coturn behind the WireGuard tunnel with TCP and TLS listeners only (WebKit's TURN over TCP and TLS):
    lab.json's wg_turn "host:tcp_port:tls_port", turn_ca (its certificate) and turn_log (its log, where each
    connection's client address shows); nothing without coturn's turnserver."""
    if not shutil.which("turnserver"):
        return {}
    cert, key = OUT / "turn.pem", OUT / "turn.key"
    sh("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-subj",
       "/CN=ldst-turn", "-addext", f"subjectAltName=IP:{WG_SRV}", "-days", "30", "-keyout", str(key), "-out", str(cert))
    cert.chmod(0o644)
    key.chmod(0o600)
    _spawn_in_srv("turn", "turnserver", "-n", "--listening-ip", WG_SRV, "--relay-ip", WG_SRV, "--listening-port", "3478",
                  "--tls-listening-port", "5349", "--cert", str(cert), "--pkey", str(key), "--min-port", "49160",
                  "--max-port", "49260", "--lt-cred-mech", "--user", "lds:pw", "--realm", "lds.test", "--no-udp",
                  "--no-dtls", "--no-cli", "--userdb", str(OUT / "turn.db"), "--pidfile", str(OUT / "turnserver"),
                  "--log-file", "stdout", "--simple-log", "--verbose")  # fmt: skip
    return {"wg_turn": f"{WG_SRV}:3478:5349", "turn_ca": str(cert), "turn_log": str(OUT / "turn.log")}


def wg_server_down() -> None:
    sh("ip", "-n", SRV, "link", "set", "wgs", "down")


def wg_server_up() -> None:
    sh("ip", "-n", SRV, "link", "set", "wgs", "up")


if __name__ == "__main__":
    {"up": lambda: print(json.dumps(up(), indent=1)), "down": down}[sys.argv[1]]()
    _ = base64, ipaddress  # keep imports used by callers that extend the lab
