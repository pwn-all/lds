"""lds-capture server: the capture page plus what only a server sees. Standard library only.

  python3 server.py --home DIR --dist ../dist [--port 8443 --cert C --key K] [--origin https://host:8443]
                    [--echo-port 8444 [--syn] [--quic] [--loopback-origins]] [--stun-port 3478]
                    [--p0f-socket /run/p0f.sock]

- The page (the built dist/), with <meta name="lds-capture-server"> (and <meta name="lds-echo">) written in: the page
  then runs in server mode. Its own TLS with --cert/--key, or plain HTTP behind a reverse proxy (--behind-proxy: the
  client address from X-Forwarded-For when the peer is loopback).
- GET /api/net: the client's address, the request headers in the order the browser sent them, and p0f's view of the
  client (its API socket, when p0f runs: OS, link/MTU, distance, uptime).
- GET (POST) /api/headers?id=ID&d=DESTINATION: notes that request's headers (in memory, the last 100 captures);
  GET /api/headers?report=ID gives them to the page and forgets them. The page itself carries its navigation's headers.
- POST /api/submit with "Authorization: Bearer <token>": a capture run ({"snapshot": lds.device-snapshot, ...}) into
  <home>/inbox/<id>.json (0600). <home>/token is the token (made on first start). Short-lived extra tokens are lines
  "<token> <expiry, unix s>" in <home>/compare-tokens, read per request (delete a line to revoke); their runs go to
  <home>/inbox-compare.
- --echo-port: the network echo (tls_echo.py: TLS ClientHello with JA3/JA4, HTTP/2 SETTINGS/WINDOW_UPDATE/PRIORITY/
  pseudo-header order, header order, with --syn the TCP SYN (CAP_NET_RAW), with --quic the QUIC Initial (needs the
  cryptography package)); the page fetches it cross-origin (CORS for --origin only; --loopback-origins: also a page
  on the visitor's own http://127.0.0.1 or localhost, LDS's Device Lab verify page, as LDS's tls_echo_url).
- --stun-port: a STUN binding responder (RFC 8489) on UDP: WebRTC's server-reflexive candidate is the address it saw.

- --autosave (env LDS_CAPTURE_AUTOSAVE=1; off by default): POST /api/autosave stores every capture without a token
  (same rate limit, size cap and disk guard), and the page starts a capture on open, saves it and shows a banner
  saying so.
- --rate N: submissions per client address (IPv6: per /64) per hour, 30 by default; raise it when many devices share
  one network's address.

Nothing else is stored; no request is logged with a token. No run is written when the disk would keep less than
512 MiB free.
"""

from __future__ import annotations

import argparse
import contextlib
import hmac
import html
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import struct
import sys
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

UTC = timezone.utc  # noqa: UP017 -- datetime.UTC is Python 3.11+, Ubuntu 22.04 has 3.10
MAX_BODY = 4 * 1024 * 1024
MAX_RUNS = 5000
MIN_FREE = 512 * 1024 * 1024  # bytes the disk keeps free: no run is written below it
RATE = (30, 3600)  # submissions per client (IPv6: per /64) per window, s
MAX_CLIENTS = 10000  # clients whose submissions are counted: the one longest without any goes first
MAX_CONNECTIONS = 256  # a thread each
WORKERS = 8  # runs read, parsed and stored at a time (a 4 MiB run can take 100 MiB as objects)
BODY_TIME, BODY_RATE = 30, 14 * 1024  # s for a whole body, and one more per this many bytes
WAIT = 10  # s a run waits for one of the WORKERS
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}
PERMISSIONS = "camera=(self), microphone=(self), geolocation=(), payment=(), usb=(), serial=(), hid=()"
ORIGIN = re.compile(r"^https://[A-Za-z0-9.-]+(:\d{1,5})?$")


# ---- STUN (RFC 8489): a Binding request gets XOR-MAPPED-ADDRESS --------------------------------------------------
COOKIE = 0x2112A442


def stun_answer(data: bytes, addr: tuple[str, int]) -> bytes | None:
    """The Binding success response to a Binding request from `addr`, or None for anything else."""
    if len(data) < 20:
        return None
    typ, length, cookie = struct.unpack_from(">HHI", data)
    if typ != 0x0001 or cookie != COOKIE or length % 4 or len(data) < 20 + length:
        return None
    tid = data[8:20]
    ip = ipaddress.ip_address(addr[0].split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    mask = struct.pack(">I", COOKIE) + (tid if ip.version == 6 else b"")
    xaddr = bytes(a ^ b for a, b in zip(ip.packed, mask, strict=False))
    attr = struct.pack(">HHBBH", 0x0020, 4 + len(xaddr), 0, 1 if ip.version == 4 else 2, addr[1] ^ (COOKIE >> 16))
    attr += xaddr
    return struct.pack(">HHI", 0x0101, len(attr), COOKIE) + tid + attr


def serve_stun(host: str, port: int) -> socket.socket:
    fam = socket.AF_INET6 if ":" in host else socket.AF_INET
    udp = socket.socket(fam, socket.SOCK_DGRAM)
    if fam == socket.AF_INET6:
        udp.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    udp.bind((host, port))

    def loop() -> None:
        while True:
            try:
                data, addr = udp.recvfrom(2048)
                if (out := stun_answer(data, addr)) is not None:
                    udp.sendto(out, addr)
            except (OSError, ValueError, struct.error):
                continue

    threading.Thread(target=loop, name="stun", daemon=True).start()
    return udp


# ---- p0f's API socket (p0f v3: docs/README "API access") -------------------------------------------------------
P0F_QUERY = struct.Struct("=IB16s")
P0F_REPLY = struct.Struct("=9Ih2B32s32s32s32s32s32s")  # 232 bytes, the host's byte order as p0f writes it


def p0f_reply(data: bytes) -> dict[str, Any] | None:
    """p0f's answer as JSON fields; None when p0f has not seen the address (status 0x20)."""
    f = P0F_REPLY.unpack(data[: P0F_REPLY.size])
    magic, status = f[0], f[1]
    if magic != 0x50304602 or status != 0x10:
        return None
    s = [b.split(b"\0", 1)[0].decode("latin-1") or None for b in f[12:18]]
    return {
        "os": s[0],
        "flavor": s[1],
        "http": s[2],
        "link": s[4],
        "language": s[5],
        "distance": f[9] if f[9] >= 0 else None,
        "uptime_min": f[5] or None,
        "match_q": f[11],
        "bad_sw": f[10],
        "total_conn": f[4],
    }


def p0f_query(path: str, ip: str) -> dict[str, Any] | None:
    a = ipaddress.ip_address(ip)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(2)
        s.connect(path)
        s.sendall(P0F_QUERY.pack(0x50304601, a.version, a.packed.ljust(16, b"\0")))
        data = b""
        while len(data) < P0F_REPLY.size and (chunk := s.recv(P0F_REPLY.size - len(data))):
            data += chunk
    return p0f_reply(data) if len(data) == P0F_REPLY.size else None


# ---- the page ------------------------------------------------------------------------------------------------------
WORKER_CSP = "default-src 'none'; worker-src 'self'; connect-src 'self'"
# this one worker compiles WebAssembly (two small modules it carries); the page's own CSP does not allow it
WASM_WORKER, WASM_CSP = "instruction-set.js", "default-src 'none'; script-src 'wasm-unsafe-eval'"
# every Client Hint: which of them, and what, the browser then sends beside what JavaScript says
ACCEPT_CH = ", ".join(
    f"Sec-CH-{name}"
    for name in "UA-Arch UA-Bitness UA-Form-Factors UA-Full-Version UA-Full-Version-List UA-Model UA-Platform-Version "
    "UA-WoW64 DPR Device-Memory Viewport-Width Viewport-Height Width Prefers-Color-Scheme Prefers-Reduced-Motion "
    "Prefers-Reduced-Transparency".split()
)
ACCEPT_CH += ", Downlink, ECT, RTT, Save-Data"
# GET /api/headers?id=<32 hex>&d=<destination> notes the request's headers; ?report=<id> gives them back, &done=1 for
# the last time
# (a destination again with "-referer", "-cookie" or "-both": the same request carrying them)
HEADERS_ID, DESTINATION = re.compile(r"[0-9a-f]{32}"), re.compile(r"[a-z]{1,16}(-(referer|cookie|both))?")
NOTED_CAPTURES, NOTED_REQUESTS, NOTED_BYTES = 100, 48, 8192
NOTED_ANSWERS = {  # an empty answer of the type each destination expects
    **dict.fromkeys(("script", "module", "worker"), TYPES[".js"]),
    "style": TYPES[".css"],
    "iframe": TYPES[".html"],
    "font": TYPES[".woff2"],
    "eventsource": "text/event-stream",
}
PRIVATE = {"authorization", "proxy-authorization", "cookie"}  # their presence is noted, not their value
# what a reverse proxy adds or writes itself: not the browser's
PROXY = re.compile(
    r"x-forwarded-.*|x-real-ip|x-client-ip|x-cluster-client-ip|true-client-ip|x-request-id|x-correlation-id|x-amzn-.*"
    r"|cf-.*|cdn-loop|forwarded|via|traceparent|tracestate|x-b3-.*"
)
REWRITTEN = {"host", "connection", "content-length"}  # behind a proxy also these are its own
# what browsers send: behind a proxy a header of another name can be the proxy's, and only its name is noted
BROWSERS = re.compile(
    r"accept(-.*)?|user-agent|sec-.*|referer|origin|cookie|authorization|dnt|priority|upgrade-insecure-requests"
    r"|range|te|cache-control|pragma|content-type|if-.*|downlink|ect|rtt|save-data|dpr|device-memory|width"
    r"|viewport-width|last-event-id|purpose|available-dictionary|dictionary-id|access-control-.*"
)
STAGES = ("runs", "complete", "fonts")  # the saves of one capture in their order, each stored once
SAVED_CAPTURES = 1000


# nobody listens there: without the echo, whose /closed/ ends a connection unanswered (tls_echo.CLOSED_PATH), the page
# asks this port what each kind of request says about a refused connection (messages.js)
CLOSED_PORT = 10099


def csp(echo_origin: str | None, host: str | None = None) -> str:
    closed = [echo_origin] if echo_origin else [f"https://{host}:{CLOSED_PORT}"] if host else []
    sockets = [o.replace("https:", "wss:") for o in closed]
    return "; ".join(
        [
            "default-src 'none'",
            "script-src 'self'",
            "style-src 'self' 'unsafe-inline'",  # the probes' own style elements; the page has no user content
            "img-src 'self' data: blob:",
            "font-src 'self'",
            " ".join(["media-src 'self' blob: mediastream:", *closed]),
            "worker-src 'self' blob:",
            "frame-src 'self'",
            " ".join(["connect-src 'self'", *closed, *sockets]),
            "base-uri 'none'",
            "form-action 'none'",
            "frame-ancestors 'none'",
        ]
    )


def page_with_meta(index: bytes, info: dict[str, Any], echo_url: str | None) -> bytes:
    """index.html with the server-mode meta tags (escaped) before </head>."""
    tags = f'<meta name="lds-capture-server" content="{html.escape(json.dumps(info), quote=True)}">\n'
    if echo_url:
        tags += f'<meta name="lds-echo" content="{html.escape(echo_url, quote=True)}">\n'
    assert index.count(b"</head>") == 1, "index.html must have one </head>"
    return index.replace(b"</head>", tags.encode() + b"</head>")


def valid_run(doc: object) -> bool:
    if not isinstance(doc, dict):
        return False
    snap = doc.get("snapshot")
    return (
        isinstance(snap, dict)
        and snap.get("format") == "lds.device-snapshot"
        and isinstance(snap.get("observations"), list)
    )


def whole(doc: dict[str, Any]) -> dict[str, Any]:
    """The run as it is stored: the page sends the first run's document once, as the snapshot, null in the report."""
    report = doc.get("report")
    runs = report.get("runs") if isinstance(report, dict) else None
    docs = runs.get("docs") if isinstance(runs, dict) else None
    if isinstance(docs, list) and docs and docs[0] is None:
        docs[0] = doc["snapshot"]
    return doc


class State:
    def __init__(self, a: argparse.Namespace) -> None:
        self.home = Path(a.home)
        self.dist = Path(a.dist).resolve()
        self.behind_proxy = a.behind_proxy
        self.p0f = a.p0f_socket
        self.autosave = a.autosave
        self.rate = (a.rate, RATE[1]) if a.rate else RATE
        self.inbox, self.compare_inbox = self.home / "inbox", self.home / "inbox-compare"
        for d in (self.home, self.inbox, self.compare_inbox):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
        tok = self.home / "token"
        if not tok.exists():
            fd = os.open(tok, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_urlsafe(32) + "\n")
            print(f"lds-capture: a new token is in {tok}", file=sys.stderr)
        self.token = tok.read_text().strip()
        assert len(self.token) >= 32, "the token must be at least 32 characters"
        self.echo_origin = None
        echo_url = None
        if a.echo_port:
            host = a.origin.split("://", 1)[1].split(":")[0]
            echo_url = f"https://{host}:{a.echo_port}/fp"
            self.echo_origin = f"https://{host}:{a.echo_port}"
        stun = f"stun:{a.origin.split('://', 1)[1].split(':')[0]}:{a.stun_port}" if a.stun_port else None
        info = {"echo": echo_url, "stun": stun, "submit": True, "p0f": bool(a.p0f_socket), "autosave": a.autosave}
        self.page = page_with_meta((self.dist / "index.html").read_bytes(), info, echo_url)
        https = ORIGIN.match(a.origin) and a.origin.startswith("https://")
        self.csp = csp(self.echo_origin, a.origin.split("://", 1)[1].split(":")[0] if https else None)
        self.hits: dict[str, deque[float]] = {}  # the client that submitted last is last
        self.workers = threading.BoundedSemaphore(WORKERS)
        self.lock = threading.Lock()
        # per capture id the headers per destination, None once they were given back; the oldest goes first
        self.noted: OrderedDict[str, dict[str, list[list[str]]] | None] = OrderedDict()
        self.saved: OrderedDict[str, dict[str, str]] = OrderedDict()  # capture id: the run stored per stage
        self.stage_lock = threading.Lock()  # held over a save: the same stage sent twice at once is stored once
        self.save_lock = threading.Lock()

    def save(self, inbox: Path, doc: dict[str, Any]) -> str | None:
        """Check both limits against the final record and publish it before the next writer checks. ValueError: it
        holds a number JSON has no form for (NaN, 1e999)."""
        doc["received_at"] = datetime.now(UTC).isoformat()
        data = json.dumps(doc, allow_nan=False).encode()
        with self.save_lock:
            if sum(1 for _ in inbox.glob("*.json")) >= MAX_RUNS or shutil.disk_usage(inbox).free < MIN_FREE + len(data):
                return None
            rid = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(4)
            tmp = inbox / f".{rid}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                tmp.replace(inbox / f"{rid}.json")
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            return rid

    def save_stage(self, inbox: Path, doc: dict[str, Any]) -> str | None:
        """save(), once per stage of a capture: a page that lost the answer sends the same again and gets the same id. A
        stage names the one before it, as this server stored them, whatever the page knows. One that arrives after a
        later stage is stored too (the later one can have left documents out for its size) and names it."""
        capture, stage = doc.get("capture"), doc.get("stage")
        if not (isinstance(capture, str) and HEADERS_ID.fullmatch(capture) and stage in STAGES):
            return self.save(inbox, doc)
        key, at = f"{inbox.name}/{capture}", STAGES.index(stage)
        with self.stage_lock:
            done = self.saved.get(key, {})
            if stage in done:
                return done[stage]
            if later := [done[s] for s in STAGES[at + 1 :] if s in done]:
                doc["replaced_by"] = later[-1]
            if before := [done[s] for s in STAGES[:at] if s in done]:
                doc["replaces"] = before[-1]
            rid = self.save(inbox, doc)
            if rid is not None:
                self.saved[key] = {**done, stage: rid}
                while len(self.saved) > SAVED_CAPTURES:
                    self.saved.popitem(last=False)
            return rid

    def compare_tokens(self) -> list[str]:
        try:
            lines = (self.home / "compare-tokens").read_text().splitlines()
        except OSError:
            return []
        now = time.time()
        return [
            p[0]
            for p in map(str.split, lines)
            if len(p) == 2 and len(p[0]) >= 32 and p[1].isdigit() and int(p[1]) > now
        ]

    def allowed(self, client: str) -> bool:
        limit, window = self.rate
        now = time.monotonic()
        with self.lock:
            q = self.hits.pop(client, None) or deque()
            while q and now - q[0] > window:
                q.popleft()
            if ok := len(q) < limit:
                q.append(now)
            self.hits[client] = q
            while len(self.hits) > MAX_CLIENTS or now - next(iter(self.hits.values()))[-1] > window:
                del self.hits[next(iter(self.hits))]
            return ok


class Server(ThreadingHTTPServer):
    """At most MAX_CONNECTIONS connections at a time; more are closed unanswered."""

    daemon_threads = True

    def __init__(self, *a: Any) -> None:
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(*a)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:  # no thread was started
            self.slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


COMMON = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}


def handler(st: State) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "lds-capture"
        sys_version = ""
        protocol_version = "HTTP/1.1"
        timeout = 30

        def handle(self) -> None:
            # a failed handshake (plain HTTP to the TLS port, a scanner): nothing to answer
            with contextlib.suppress(ssl.SSLError, ConnectionError, TimeoutError):
                super().handle()

        def log_message(self, fmt: str, *args: object) -> None:
            text = "".join(c if c.isprintable() else f"\\x{ord(c):02x}" for c in fmt % args)  # no terminal codes
            sys.stderr.write(f"{datetime.now(UTC).isoformat(timespec='seconds')} {text}\n")

        def client(self) -> str:
            peer = self.client_address[0]
            if st.behind_proxy and ipaddress.ip_address(peer).is_loopback:
                peer = self.headers.get("X-Forwarded-For", "").split(",")[-1].strip() or peer
            return peer

        def send(self, code: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
            self.send_response(code)
            for k, v in {**COMMON, **(extra or {})}.items():
                self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            if code != 204:
                self.send_header("Content-Length", str(len(body)))
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def json(self, code: int, obj: object) -> None:
            self.send(code, json.dumps(obj).encode(), "application/json", {"Cache-Control": "no-store"})

        def length(self) -> int | None:
            """The body's length; None when the request does not give exactly one (chunked, missing, two)."""
            v = self.headers.get_all("Content-Length") or []
            if len(v) != 1 or "Transfer-Encoding" in self.headers or not re.fullmatch("[0-9]{1,10}", v[0].strip()):
                return None
            return int(v[0])

        def body(self, length: int, keep: bool = True) -> bytes:
            """The body, read within BODY_TIME and its share of BODY_RATE (not `keep`: read past)."""
            end, parts = time.monotonic() + BODY_TIME + length / BODY_RATE, []
            while length:
                if (left := end - time.monotonic()) <= 0:
                    raise TimeoutError
                self.connection.settimeout(left)
                if not (part := self.rfile.read1(min(length, 1 << 16))):
                    raise ConnectionError("the body ended early")
                length -= len(part)
                if keep:
                    parts.append(part)
            self.connection.settimeout(self.timeout)
            return b"".join(parts)

        def refuse(self, code: int, error: str) -> None:
            """An answer given without the body. The body must not be parsed as the next request: it is read past, and
            one of unknown length or over the limit ends the connection."""
            length = self.length()
            if length is None or length > MAX_BODY:
                self.close_connection = True
            else:
                self.body(length, keep=False)
            self.json(code, {"error": error})

        def file(self, path: str) -> Path | None:
            """The file of dist/ that `path` names, except the page itself."""
            try:
                f = (st.dist / path.lstrip("/")).resolve()
                ok = path.startswith("/") and f.is_relative_to(st.dist) and f.is_file()
            except (OSError, ValueError):  # a name no file can have (a NUL, too long)
                return None
            return f if ok and f.suffix in TYPES and f.name != "index.html" else None

        def do_GET(self) -> None:
            if "Transfer-Encoding" in self.headers or self.headers.get("Content-Length", "0") != "0":
                self.close_connection = True  # a body nobody reads
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                # the navigation's own headers, for browser.request_headers: escaped, in this answer only
                own = html.escape(json.dumps(self.own_headers()), quote=True)
                meta = f'<meta name="lds-navigation" content="{own}">\n'.encode()
                self.send(
                    200,
                    st.page.replace(b"</head>", meta + b"</head>"),
                    TYPES[".html"],
                    {
                        "Accept-CH": ACCEPT_CH,
                        "Content-Security-Policy": st.csp,
                        "Cache-Control": "no-store",
                        "Permissions-Policy": PERMISSIONS,
                    },
                )
                return
            if path == "/favicon.ico":
                self.send(204, b"", TYPES[".ico"])
                return
            if path == "/api/net":
                self.net()
                return
            if path == "/api/headers":
                self.noted()
                return
            if f := self.file(path):
                cache = "public, max-age=31536000, immutable" if f.parent.name == "assets" else "no-cache"
                # a script's CSP is its worker's: the realm probe's dedicated worker starts a nested one, and every
                # realm asks ./api/net which headers its request carried
                self.send(
                    200,
                    f.read_bytes(),
                    TYPES[f.suffix],
                    {
                        "Cache-Control": cache,
                        "Content-Security-Policy": WASM_CSP if f.name == WASM_WORKER else WORKER_CSP,
                    },
                )
            else:
                self.send(404, b"not found\n", "text/plain; charset=utf-8")

        do_HEAD = do_GET

        def own_headers(self) -> list[list[str]]:
            """The method and protocol, then the browser's headers in its order, without a proxy's and without what a
            private one holds. Behind a proxy the protocol is empty: the browser's own ended there."""

            def shown(name: str) -> bool:
                return name not in PRIVATE and (not st.behind_proxy or BROWSERS.fullmatch(name) is not None)

            rows = [
                [k, v if shown(k.lower()) else ""]
                for k, v in self.headers.items()
                if not PROXY.fullmatch(k.lower()) and not (st.behind_proxy and k.lower() in REWRITTEN)
            ]
            if sum(len(k) + len(v) for k, v in rows) > NOTED_BYTES:
                rows = []
            return [[self.command, "" if st.behind_proxy else self.request_version], *rows]

        def noted(self) -> None:
            q: dict[str, list[str]] = {}
            with contextlib.suppress(ValueError):  # more than two fields: none of them
                q = parse_qs(self.path.partition("?")[2], max_num_fields=2)
            if HEADERS_ID.fullmatch(rid := q.get("report", [""])[0]):
                with st.lock:
                    seen = dict(st.noted.get(rid) or {})
                    if "done" in q:
                        st.noted[rid] = None  # a request that arrives after this is not noted
                        while len(st.noted) > NOTED_CAPTURES:
                            st.noted.popitem(last=False)
                self.json(200, {"requests": seen, "proxied": st.behind_proxy})
                return
            rid, dest = q.get("id", [""])[0], q.get("d", [""])[0]
            if not HEADERS_ID.fullmatch(rid) or not DESTINATION.fullmatch(dest):
                self.json(400, {"error": "bad id or destination"})
                return
            with st.lock:
                noted = st.noted.setdefault(rid, {})
                if noted is not None and dest not in noted and len(noted) < NOTED_REQUESTS:
                    noted[dest] = self.own_headers()
                while len(st.noted) > NOTED_CAPTURES:
                    st.noted.popitem(last=False)
            ctype = NOTED_ANSWERS.get(dest.partition("-")[0])
            self.send(200 if ctype else 204, b"", ctype or "text/plain", {"Cache-Control": "no-store"})

        def net(self) -> None:
            ip = self.client()
            out: dict[str, Any] = {
                "ip": ip,
                "http_version": self.request_version,
                "headers": [[k, "" if k.lower() in PRIVATE else v] for k, v in self.headers.items()],
                "p0f": None,
                "p0f_note": "p0f does not run on this server",
            }
            if st.p0f:
                try:
                    out["p0f"] = p0f_query(st.p0f, ip)
                    out["p0f_note"] = "" if out["p0f"] else "p0f has not seen this address"
                except (OSError, ValueError, struct.error) as e:
                    out["p0f_note"] = f"p0f did not answer: {type(e).__name__}"
            self.json(200, out)

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/api/headers":  # a POST and a beacon: noted, the body read past
                length = self.length()
                if length is None or length > NOTED_BYTES:
                    self.refuse(413, "body too large")
                    return
                self.body(length, keep=False)
                self.noted()
                return
            if path not in ("/api/submit", "/api/autosave") or (path == "/api/autosave" and not st.autosave):
                self.refuse(404, "not found")
                return
            auth = self.headers.get("Authorization", "")
            tok = auth[7:].strip().encode("utf-8", "replace") if auth.startswith("Bearer ") else b""
            if path == "/api/autosave":
                inbox = st.inbox  # autosave: every visitor's capture is stored, as the page's banner says
            elif tok and hmac.compare_digest(tok, st.token.encode()):
                inbox = st.inbox
            elif tok and any(hmac.compare_digest(tok, t.encode()) for t in st.compare_tokens()):
                inbox = st.compare_inbox
            else:
                self.refuse(401, "a valid token is needed")
                return
            try:
                ip = ipaddress.ip_address(self.client())
            except ValueError:
                self.refuse(400, "X-Forwarded-For has no client address")
                return
            ip = getattr(ip, "ipv4_mapped", None) or ip
            if not st.allowed(ip.packed[:8].hex() if ip.version == 6 else str(ip)):
                self.refuse(429, "too many runs, try later")
                return
            length = self.length()
            if length is None:
                self.refuse(411, "length required")
                return
            if length == 0 or length > MAX_BODY:
                self.refuse(413, "body too large")
                return
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                self.refuse(415, "json only")
                return
            if not st.workers.acquire(timeout=WAIT):
                self.refuse(503, "busy, try again")
                return
            try:
                self.store(inbox, length)
            finally:
                st.workers.release()

        def store(self, inbox: Path, length: int) -> None:
            data = self.body(length)
            try:
                doc = json.loads(data)
                if not valid_run(doc):
                    self.json(422, {"error": "not a capture run"})
                    return
                rid = st.save_stage(inbox, whole(doc))
            except (ValueError, RecursionError):
                self.json(400, {"error": "bad json"})
                return
            if rid is None:
                self.json(507, {"error": "inbox full"})
                return
            self.log_message("saved run %s (%d bytes)", rid, length)
            self.json(201, {"id": rid})

    return Handler


def start_echo(a: argparse.Namespace) -> Any:
    """tls_echo.TlsEcho, from tls_echo.py beside this file."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import tls_echo

    echo = tls_echo.TlsEcho(
        host=a.public_bind or a.bind,
        port=a.echo_port,
        cert_file=a.echo_cert or a.cert,
        key_file=a.echo_key or a.key,
        cors_origins=(a.origin,),
        quic=a.quic,
        syn=a.syn,
        loopback_origins=a.loopback_origins,
    )
    put = echo.syns.put
    # JA4T is under the FoxIO License (no hosted service): the SYN's raw fields and its p0f signature only
    echo.syns.put = lambda key, value: put(key, {k: v for k, v in value.items() if k != "ja4t"})
    return echo


def _positive(v: str) -> int:
    n = int(v)
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return n


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="lds-capture server: the page, /api/net, /api/submit, echo, STUN, p0f")
    p.add_argument("--home", required=True, help="state: token, compare-tokens, inbox/, inbox-compare/")
    p.add_argument(
        "--dist", default=str(Path(__file__).resolve().parents[1] / "dist"), help="the built page (npm run build)"
    )
    p.add_argument("--bind", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8443)
    p.add_argument("--cert", help="TLS certificate chain (PEM) for the page; without it plain HTTP (behind a proxy)")
    p.add_argument("--key", help="its private key (PEM)")
    p.add_argument(
        "--behind-proxy", action="store_true", help="take the client address from X-Forwarded-For (loopback peers)"
    )
    p.add_argument(
        "--public-bind", default="", help="where the echo and STUN listen (default: --bind); behind a proxy: 0.0.0.0"
    )
    p.add_argument("--origin", default="", help="the page's public origin, https://host[:port] (for the echo and STUN)")
    p.add_argument("--echo-port", type=int, default=0, help="the network echo's TLS port (0: none)")
    p.add_argument("--echo-cert", help="the echo's certificate (default: --cert)")
    p.add_argument("--echo-key", help="the echo's key (default: --key)")
    p.add_argument("--syn", action="store_true", help="the echo records each connection's TCP SYN (CAP_NET_RAW)")
    p.add_argument("--quic", action="store_true", help="the echo reads QUIC Initials (needs the cryptography package)")
    p.add_argument(
        "--loopback-origins",
        action="store_true",
        help="the echo answers a page on the visitor's own loopback too (LDS's Device Lab verify page, tls_echo_url)",
    )
    p.add_argument("--stun-port", type=int, default=0, help="the STUN responder's UDP port (0: none)")
    p.add_argument("--p0f-socket", default="", help="p0f's API socket (p0f -s PATH)")
    p.add_argument(
        "--autosave",
        action="store_true",
        default=os.environ.get("LDS_CAPTURE_AUTOSAVE") == "1",
        help="store every capture without a token and show the page's 'data is stored' banner "
        "(env LDS_CAPTURE_AUTOSAVE=1; default off)",
    )
    p.add_argument(
        "--rate",
        type=_positive,
        default=0,
        help=f"submissions per client address (IPv6: per /64) per hour (default {RATE[0]}): raise it when many "
        "devices share one network's address",
    )
    a = p.parse_args(argv)
    if (a.echo_port or a.stun_port) and not ORIGIN.match(a.origin):
        p.error("--echo-port and --stun-port need --origin https://host[:port]")
    if a.echo_port and not (a.echo_cert or a.cert):
        p.error("--echo-port needs a certificate (--cert or --echo-cert)")
    st = State(a)
    srv = Server((a.bind, a.port), handler(st))
    if a.cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(a.cert, a.key)
        ctx.set_alpn_protocols(["http/1.1"])
        srv.socket = ctx.wrap_socket(
            srv.socket, server_side=True, do_handshake_on_connect=False
        )  # in the handler thread
    if a.echo_port:
        start_echo(a)
    if a.stun_port:
        serve_stun(a.public_bind or a.bind, a.stun_port)
    print(
        f"lds-capture on {'https' if a.cert else 'http'}://{a.bind}:{a.port} (echo {a.echo_port or 'off'}, stun "
        f"{a.stun_port or 'off'}, p0f {a.p0f_socket or 'off'}), home {st.home}",
        file=sys.stderr,
        flush=True,
    )
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
