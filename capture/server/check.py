"""Checks for install.sh and the Docker image. Standard library only.

  python3 check.py domain DOMAIN [--listen-port 80]
      Before Let's Encrypt is asked: DOMAIN has A/AAAA records on the internet and http://DOMAIN/ reaches this
      machine. A random token is served on --listen-port (80, or the port a reverse proxy forwards
      /.well-known/acme-challenge/ to) and fetched back on port 80 through each of DOMAIN's addresses, as the CA's
      HTTP-01 check does.
  python3 check.py selftest https://DOMAIN[:PORT] [--insecure]
      After the start: the page (in server mode), /api/net (with p0f's view of this machine), the network echo
      (JA4) and STUN, all through DOMAIN as a visitor reaches them.

One line per check; exit 0 when everything passed, 1 otherwise.
"""

from __future__ import annotations

import argparse
import contextlib
import html
import http.client
import ipaddress
import json
import re
import secrets
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PATH = "/.well-known/acme-challenge/"


def _serve_token(port: int, token: str) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            ok = self.path == PATH + token
            body = token.encode() if ok else b"not found\n"
            self.send_response(200 if ok else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a: Any) -> None:
            pass

    class Dual(ThreadingHTTPServer):
        address_family = socket.AF_INET6

        def server_bind(self) -> None:
            with contextlib.suppress(OSError):
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            super().server_bind()

    try:
        srv: ThreadingHTTPServer = Dual(("::", port), Handler)
    except OSError as e:
        if e.errno == 98:  # EADDRINUSE; any other error (no IPv6 on the host): IPv4 only
            raise
        srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)  # noqa: S104 -- Let's Encrypt comes from outside
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def domain(name: str, listen_port: int = 80, probe_port: int = 80, timeout: float = 10) -> list[str]:
    """Problems that would make Let's Encrypt's HTTP-01 check fail ([] when there are none)."""
    try:
        addrs = sorted({ai[4][0] for ai in socket.getaddrinfo(name, probe_port, type=socket.SOCK_STREAM)})
    except socket.gaierror:
        return [f"{name} does not resolve: create an A (and/or AAAA) record pointing at this server's public address"]
    private = [a for a in addrs if not ipaddress.ip_address(a).is_global]
    if private and probe_port == 80:  # a test may probe a loopback name on another port
        return [f"{name} resolves to {', '.join(private)}, not a public address: Let's Encrypt must reach it"]
    token = secrets.token_urlsafe(24)
    try:
        srv = _serve_token(listen_port, token)
    except OSError as e:
        why = "it is in use (another web server?)" if e.errno == 98 else e.strerror
        return [f"cannot listen on port {listen_port} for the check: {why}. Stop that program, or forward "
                f"{PATH} from it to another port and pass --acme-port"]  # fmt: skip
    ok, wrong, unreachable = [], [], []
    try:
        for a in addrs:
            c = http.client.HTTPConnection(a, probe_port, timeout=timeout)
            try:
                c.request("GET", PATH + token, headers={"Host": name, "User-Agent": "lds-capture-install"})
                r = c.getresponse()
                body = r.read(200)
                (ok if r.status == 200 and body == token.encode() else wrong).append(f"{a} (HTTP {r.status})")
            except OSError as e:
                unreachable.append(f"{a} ({type(e).__name__})")
            finally:
                c.close()
    finally:
        srv.shutdown()
        srv.server_close()
    problems = []
    if wrong:
        problems.append(f"http://{name}/ on {', '.join(wrong)} is answered by another server, not this machine: point "
                        f"the record at this server, or forward {PATH} to this machine")  # fmt: skip
    if not ok and unreachable:
        problems.append(f"http://{name}/ is not reachable on {', '.join(unreachable)}: open TCP port 80 in the "
                        "firewall (and the provider's security group) and point the record at this server")  # fmt: skip
    elif unreachable:
        print(f"warning: {name} also resolves to {', '.join(unreachable)}, which does not answer", file=sys.stderr)
    return problems


def _get(url: str, ctx: ssl.SSLContext, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "lds-capture-selftest"})  # noqa: S310 -- https/http only
    with urllib.request.urlopen(req, context=ctx, timeout=timeout) as r:  # noqa: S310
        return r.read()


def stun(host: str, port: int, timeout: float) -> str:
    """The address a STUN binding request was seen from (XOR-MAPPED-ADDRESS, RFC 8489)."""
    tid = secrets.token_bytes(12)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.sendto(struct.pack("!HHI", 1, 0, 0x2112A442) + tid, (host, port))
        data = s.recv(2048)
    if data[8:20] != tid:
        raise ValueError("answer to another request")
    p = 20
    while p + 4 <= len(data):
        kind, size = struct.unpack_from("!HH", data, p)
        if kind == 0x20 and data[p + 5] == 1:
            xport = struct.unpack_from("!H", data, p + 6)[0] ^ 0x2112
            xip = struct.unpack_from("!I", data, p + 8)[0] ^ 0x2112A442
            return f"{socket.inet_ntoa(struct.pack('!I', xip))}:{xport}"
        p += 4 + size + (-size % 4)
    raise ValueError("no XOR-MAPPED-ADDRESS")


def selftest(origin: str, insecure: bool = False, timeout: float = 10) -> list[tuple[str, bool, str]]:
    """(check, passed, detail) for the page, /api/net, the echo and STUN."""
    # --insecure: a self-signed or staging certificate, which the script says is not for real use
    ctx = ssl._create_unverified_context() if insecure else ssl.create_default_context()  # noqa: S323
    out: list[tuple[str, bool, str]] = []
    info: dict[str, Any] = {}
    for _ in range(15):  # the server may still be starting
        try:
            page = _get(origin + "/", ctx, timeout).decode("utf-8", "replace")
            break
        except OSError as e:
            err = e
            time.sleep(1)
    else:
        return [("page", False, f"{origin}/ did not answer: {err}")]
    m = re.search(r'<meta name="lds-capture-server" content="([^"]*)"', page)
    if m:
        info = json.loads(html.unescape(m.group(1)))
    out.append(("page", bool(m), "server mode" if m else "no server-mode meta: is this lds-capture's server?"))
    try:
        net = json.loads(_get(origin + "/api/net", ctx, timeout))
        p0f = net.get("p0f")
        out.append(("/api/net", True, f"this machine seen as {net.get('ip')}"))
        if info.get("p0f"):
            seen = f"{p0f.get('os') or 'no OS match'} {p0f.get('flavor') or ''}".strip() if p0f else net.get("p0f_note")
            out.append(("p0f", bool(p0f), str(seen)))
    except (OSError, ValueError) as e:
        out.append(("/api/net", False, str(e)))
    if info.get("echo"):
        try:
            fp = json.loads(_get(info["echo"], ctx, timeout))
            ja4 = (fp.get("tls") or {}).get("ja4")
            out.append(("echo", bool(ja4), f"JA4 {ja4}" + (", TCP SYN read" if fp.get("tcp") else "")))
        except (OSError, ValueError) as e:
            out.append(("echo", False, f"{info['echo']}: {e}"))
    if info.get("stun"):
        _, host, port = info["stun"].split(":")
        try:
            out.append(("STUN", True, f"udp {port}: saw {stun(host, int(port), timeout)}"))
        except (OSError, ValueError) as e:
            out.append(("STUN", False, f"udp {host}:{port}: {e}"))
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("domain")
    d.add_argument("name")
    d.add_argument("--listen-port", type=int, default=80)
    s = sub.add_parser("selftest")
    s.add_argument("origin")
    s.add_argument("--insecure", action="store_true", help="do not verify the certificate (self-signed, staging)")
    a = p.parse_args(argv)
    if a.cmd == "domain":
        problems = domain(a.name, a.listen_port)
        for x in problems:
            print(f"error: {x}", file=sys.stderr)
        if not problems:
            print(f"ok: http://{a.name}/ reaches this machine")
        return 1 if problems else 0
    results = selftest(a.origin.rstrip("/"), a.insecure)
    for name, passed, detail in results:
        print(f"  {'ok  ' if passed else 'FAIL'} {name}: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
