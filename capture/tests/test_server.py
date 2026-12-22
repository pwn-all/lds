"""server/server.py and the network echo's parsers (tls_echo.py) on recorded browser handshakes. Standard library only:
python3 -m unittest discover -s tests (from the repository root)."""

from __future__ import annotations

import hashlib
import html
import io
import ipaddress
import json
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import server  # noqa: E402
import tls_echo  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures"


def fixture(name: str) -> bytes:
    return bytes.fromhex((FIX / name).read_text().replace("\n", ""))


def http2_answers(preface: bytes) -> list[dict]:
    """The echo's "http2" for each request of a connection that sends these bytes."""
    sent, answers, p = bytearray(), [], 0
    tls_echo._serve_h2(SimpleNamespace(sendall=sent.extend), io.BytesIO(preface), {}, SimpleNamespace(requests=0))
    while p < len(sent):
        size = int.from_bytes(sent[p : p + 3], "big")
        if sent[p + 3] == 0:
            answers.append(json.loads(bytes(sent[p + 9 : p + 9 + size]))["http2"])
        p += 9 + size
    return answers


def first_http2(preface: bytes) -> dict:
    return http2_answers(preface)[0]


def akamai(preface: bytes) -> str:
    return first_http2(preface)["akamai_fingerprint"]


class Parsers(unittest.TestCase):
    def test_chromium_158_client_hello(self) -> None:
        """Chromium 158 to 127.0.0.1 (no SNI): GREASE, X25519MLKEM768 first, h2 then http/1.1; JA4 sorts the shuffled
        extensions, so it is the same every connection."""
        h = tls_echo.parse_client_hello(fixture("chromium158_client_hello.hex"))
        self.assertEqual(tls_echo.ja4(h), "t13i1517h2_8daaf6152771_4980c97edce0")
        self.assertTrue(any(c & 0x0F0F == 0x0A0A for c in h["ciphers"]))
        self.assertEqual(h["key_shares"][1:], [4588, 29])
        self.assertEqual(h["alpn"], [b"h2", b"http/1.1"])
        self.assertTrue(tls_echo.ja3(h).startswith("771,4865-4866-4867-"))
        # what JA3 and JA4 leave out: ALPS for h2, one PSK mode, a 32-byte session id, each extension's length
        self.assertEqual((h["alps"], h["psk_modes"], h["session_id_length"], h["padding"]), (["h2"], [1], 32, None))
        self.assertEqual((h["record_version"], h["length"]), (0x0301, len(fixture("chromium158_client_hello.hex")) - 5))
        self.assertEqual(len(h["extension_lengths"]), len(h["extensions"]))

    def test_safari_client_hello(self) -> None:
        h = tls_echo.parse_client_hello(fixture("safari270_client_hello.hex"))
        self.assertEqual(tls_echo.ja4(h), "t13d2013h2_a09f3c656075_7f0f34a4126d")
        self.assertEqual(hashlib.md5(tls_echo.ja3(h).encode()).hexdigest(), "ecdf4f49dd59effc439639da29186671")  # noqa: S324

    def test_http2_akamai_fingerprints(self) -> None:
        self.assertEqual(
            akamai(fixture("chromium158_h2_preface.hex")), "1:65536;2:0;4:6291456;6:262144|15663105|0|m,a,s,p"
        )
        self.assertEqual(akamai(fixture("safari270_h2_preface.hex")), "2:0;3:100;4:2097152;9:1|10420225|0|m,s,a,p")

    def test_the_request_frames_order_and_priority(self) -> None:
        """The frames before the answer as [type, stream], without the SETTINGS ACK, and the HEADERS frame's own
        priority: a browser's differs from an HTTP library's."""
        settings, window = tls_echo._frame(4, 0, 0, bytes(6)), tls_echo._frame(8, 0, 0, bytes([0, 1, 0, 0]))
        block = bytes([0x82, 0x84, 0x87, 0x01, 1, ord("x")])  # GET / https, :authority
        weighted = tls_echo._frame(1, 0x25, 1, struct.pack(">IB", 0x80000000, 255) + block)
        ack = tls_echo._frame(4, 1, 0)
        with mock.patch.object(tls_echo, "_decoder", return_value=SimpleNamespace(decode=lambda _: [(":method", "GET")])):
            got = first_http2(tls_echo._PREFACE + settings + window + ack + weighted)
            self.assertEqual(got["frames"], [[4, 0], [8, 0], [1, 1]])
            self.assertEqual(got["headers_priority"], {"exclusive": True, "depends_on": 0, "weight": 256})
            # a connection used again: the later requests' frames are not the client's opening
            later = tls_echo._frame(8, 0, 0, bytes([0, 1, 0, 0])) + tls_echo._frame(1, 0x5, 3, block)
            again = http2_answers(tls_echo._PREFACE + settings + window + weighted + later)
            self.assertEqual([a["frames"] for a in again], [[[4, 0], [8, 0], [1, 1]]] * 2)
            plain = first_http2(tls_echo._PREFACE + settings + tls_echo._frame(1, 0x5, 1, block))
            self.assertIsNone(plain["headers_priority"])

    def test_what_arrived_lately_has_a_hard_limit(self) -> None:
        seen = tls_echo._Recent()
        for i in range(5000):
            seen.put((i, 0), i)
        seen.put((4000, 0), "again")
        self.assertEqual(len(seen._seen), 4096)
        self.assertEqual((seen.count(0), seen.count(4000)), (0, 1))  # the oldest went

    def test_quic_transport_parameters_with_their_values(self) -> None:
        """Numbers as numbers, the versions of version_information, only the length of a connection ID or an unknown
        parameter."""
        def param(pid: bytes, value: bytes) -> bytes:
            return pid + bytes([len(value)]) + value

        data = b"".join([param(b"\x01", b"\x80\x00\x75\x30"), param(b"\x0f", b"\x01\x02\x03"), param(b"\x1b", b"\x07"),
                         param(b"\x11", bytes.fromhex("000000011a2a3a4a00000001")), param(b"\x03", b"\x45\xc0")])  # fmt: skip
        body = struct.pack(">H", 0x0303) + bytes(32) + b"\0" + struct.pack(">HH", 2, 0x1301) + b"\x01\0"
        body += struct.pack(">HHH", 4 + len(data), 0x39, len(data)) + data
        hello = b"\x01" + len(body).to_bytes(3, "big") + body
        h = tls_echo.parse_client_hello(b"\x16\x03\x01" + struct.pack(">H", len(hello)) + hello)
        self.assertEqual(h["quic_parameters"], [1, 15, "GREASE", 17, 3])
        self.assertEqual(h["quic_values"], [[1, 30000], [15, {"length": 3}], ["GREASE", {"length": 1}],
                                            [17, ["00000001", "GREASE", "00000001"]], [3, 1472]])  # fmt: skip

    def test_padded_headers_keep_the_first_header_and_ignore_padding(self) -> None:
        prefix = tls_echo._PREFACE
        block = bytes([0x82, 0x87, 0x84])
        valid = tls_echo._frame(1, 0x0D, 1, bytes([2]) + block + bytes(2))
        self.assertEqual(akamai(prefix + valid), "|00|0|m,s,p")
        for data in (b"", bytes([1])):
            echo = SimpleNamespace(requests=0)
            bad = tls_echo._frame(1, 0x0D, 1, data)
            tls_echo._serve_h2(SimpleNamespace(sendall=lambda _: None), io.BytesIO(prefix + bad), {}, echo)
            self.assertEqual(echo.requests, 0)

    def test_a_second_request_on_the_connection_keeps_the_pseudo_header_order(self) -> None:
        """Without hpack (the standard library only), Chrome's second request names :authority by the dynamic table
        (index 62 here), which the static-table reading cannot: the connection's first order stays."""
        block = bytes([0x82, 0xBE, 0x87, 0x84])
        second = struct.pack(">I", len(block))[1:] + bytes([1, 0x05]) + struct.pack(">I", 3) + block
        sent = bytearray()
        with mock.patch.object(tls_echo, "_decoder", lambda: None):
            tls_echo._serve_h2(
                SimpleNamespace(sendall=sent.extend),
                io.BytesIO(fixture("chromium158_h2_preface.hex") + second),
                {},
                SimpleNamespace(requests=0),
            )
        orders, p = [], 0
        while p < len(sent):
            size = int.from_bytes(sent[p : p + 3], "big")
            if sent[p + 3] == 0:
                orders.append(
                    json.loads(bytes(sent[p + 9 : p + 9 + size]))["http2"]["akamai_fingerprint"].split("|")[3]
                )
            p += 9 + size
        self.assertEqual(orders, ["m,a,s,p", "m,a,s,p"])

    def test_cors_without_hpack_answers_the_one_page_origin(self) -> None:
        """HTTP/2 without the hpack package reads no Origin header: the answer names the one page origin."""
        sent = bytearray()
        echo = SimpleNamespace(requests=0, cors_origins=("https://cap.example",))
        with mock.patch.object(tls_echo, "_decoder", lambda: None):
            tls_echo._serve_h2(
                SimpleNamespace(sendall=sent.extend), io.BytesIO(fixture("chromium158_h2_preface.hex")), {}, echo
            )
        self.assertIn(b"https://cap.example", bytes(sent))
        self.assertNotIn("access-control-allow-origin", dict(tls_echo._cors(echo, "https://evil.example")))

    def test_echo_preserves_header_order_without_credentials(self) -> None:
        fields = [("user-agent", "browser"), ("cookie", "sample"), ("authorization", "sample")]
        decoder = SimpleNamespace(decode=lambda _: fields)
        with mock.patch.object(tls_echo, "_decoder", return_value=decoder):
            headers = first_http2(fixture("chromium158_h2_preface.hex"))["headers"]
        self.assertEqual(headers, [["user-agent", "browser"], ["cookie", ""], ["authorization", ""]])
        self.assertEqual(tls_echo._header("Proxy-Authorization", "sample"), ["Proxy-Authorization", ""])

    def test_a_closed_path_ends_the_connection_without_an_answer(self) -> None:
        for path, answered in ((tls_echo.CLOSED_PATH + "v.mp4", False), ("/", True)):
            decoder = SimpleNamespace(decode=lambda _, path=path: [(":method", "GET"), (":path", path)])
            with mock.patch.object(tls_echo, "_decoder", return_value=decoder):
                self.assertEqual(bool(http2_answers(fixture("chromium158_h2_preface.hex"))), answered)
        # HTTP/1.1 (a WebSocket's handshake): the request line decides
        hello = fixture("chromium158_client_hello.hex")
        for path, answered in ((tls_echo.CLOSED_PATH, False), ("/", True)):
            request = io.BytesIO(f"GET {path} HTTP/1.1\r\nhost: a.test\r\n\r\n".encode())
            sent = bytearray()
            conn = SimpleNamespace(makefile=lambda _, r=request: r, selected_alpn_protocol=lambda: "http/1.1",
                                   sendall=sent.extend, close=lambda: None)  # fmt: skip
            echo = SimpleNamespace(_context=lambda c=conn: SimpleNamespace(wrap_socket=lambda *_, **_k: c), requests=0,
                                   cors_origins=(), alt_svc="", loopback_origins=False)  # fmt: skip
            tls_echo.TlsEcho._handle(echo, SimpleNamespace(settimeout=lambda _: None, recv=lambda *_: hello))
            self.assertEqual(bytes(sent).startswith(b"HTTP/1.1 200"), answered)

    def test_loopback_origins_reach_the_echo(self) -> None:
        """--loopback-origins: LDS's Device Lab verify page on the visitor's own loopback reads the echo too (without
        it a session's TLS, HTTP/2 and header rows went unobserved); off by default."""
        argv = ["--home", "h", "--origin", "https://cap.example", "--echo-port", "8443", "--echo-cert", "c"]
        for extra, want in (([], False), (["--loopback-origins"], True)):
            with mock.patch.object(server, "State", side_effect=SystemExit) as state, self.assertRaises(SystemExit):
                server.main([*argv, *extra])
            with mock.patch.object(tls_echo, "TlsEcho") as made:
                server.start_echo(state.call_args.args[0])
            self.assertIs(made.call_args.kwargs["loopback_origins"], want)
        echo = SimpleNamespace(cors_origins=("https://cap.example",), loopback_origins=True)
        self.assertIn(("access-control-allow-origin", "http://127.0.0.1:8988"), tls_echo._cors(echo, "http://127.0.0.1:8988"))

    def test_a_quic_hello_says_how_many_clients_share_its_address(self) -> None:
        syns, quics, clients = (tls_echo._Recent() for _ in range(3))
        echo = SimpleNamespace(cors_origins=("x",), alt_svc="", syns=syns, quics=quics, clients=clients)
        extra = lambda: tls_echo.TlsEcho._extra(echo, ("192.0.2.1", 5), 0.0)["quic"]  # noqa: E731
        self.assertIsNone(extra())
        echo.quics.put("192.0.2.1", {"ja4": "q13d"})
        for client in (("192.0.2.1", "t13d_a"), ("192.0.2.1", "t13d_a"), ("192.0.2.9", "t13d_b")):
            echo.clients.put(client, True)
        self.assertEqual(extra(), {"ja4": "q13d", "address_ja4s": 1})
        echo.clients.put(("192.0.2.1", "t13d_b"), True)  # a phone and a computer behind one home router
        self.assertEqual(extra()["address_ja4s"], 2)

    def test_syn_as_p0f_reads_it(self) -> None:
        """A Windows 11 SYN (TTL 128 after 2 hops, MSS 1460, window 64240, ws 8, nop nop sok)."""
        tcp = struct.pack(">HHIIBBHHH", 50000, 8444, 1, 0, (8 << 4), 0x02, 64240, 0, 0) + bytes(
            [2, 4, 5, 180, 1, 3, 3, 8, 1, 1, 4, 2]
        )
        ip = struct.pack(
            ">BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp), 7, 0x4000, 126, 6, 0, bytes([203, 0, 113, 5]), bytes([10, 0, 0, 1])
        )
        (addr, f) = tls_echo.parse_syn(ip + tcp, 8444)
        self.assertEqual(addr, ("203.0.113.5", 50000))
        self.assertEqual((f["initial_ttl"], f["distance"], f["mss"], f["window_scale"]), (128, 2, 1460, 8))
        self.assertEqual(f["p0f"], "4:128+2:0:1460:64240,8:mss,nop,ws,nop,nop,sok:df,id+:0")
        self.assertEqual((f["tos"], f["length"], f["options_length"], f["ecn_flags"]), (0, 52, 12, []))
        ecn = bytearray(ip + tcp)
        ecn[1], ecn[32], ecn[33] = 0x02, ecn[32] | 1, 0xC2  # ECT(0) in the IP header; accurate ECN's three flags
        got = tls_echo.parse_syn(bytes(ecn), 8444)
        assert got is not None
        self.assertEqual((got[1]["tos"], got[1]["ecn_flags"]), (2, ["ae", "cwr", "ece"]))


class Stun(unittest.TestCase):
    def request(self) -> bytes:
        return struct.pack(">HHI", 0x0001, 0, server.COOKIE) + bytes(range(12))

    def mapped(self, answer: bytes) -> tuple[str, int]:
        typ, length, cookie = struct.unpack_from(">HHI", answer)
        self.assertEqual((typ, cookie, length), (0x0101, server.COOKIE, len(answer) - 20))
        atype, alen, _, fam, xport = struct.unpack_from(">HHBBH", answer, 20)
        self.assertEqual(atype, 0x0020)
        mask = struct.pack(">I", server.COOKIE) + (answer[8:20] if fam == 2 else b"")
        raw = bytes(a ^ b for a, b in zip(answer[28 : 28 + alen - 4], mask, strict=False))
        return str(ipaddress.ip_address(raw)), xport ^ (server.COOKIE >> 16)

    def test_xor_mapped_address_v4_v6_and_mapped(self) -> None:
        self.assertEqual(
            self.mapped(server.stun_answer(self.request(), ("198.51.100.7", 54321))), ("198.51.100.7", 54321)
        )
        self.assertEqual(self.mapped(server.stun_answer(self.request(), ("2001:db8::5", 1234))), ("2001:db8::5", 1234))
        self.assertEqual(self.mapped(server.stun_answer(self.request(), ("::ffff:192.0.2.9", 9))), ("192.0.2.9", 9))

    def test_not_a_binding_request(self) -> None:
        self.assertIsNone(server.stun_answer(b"\x00\x01\x00\x00" + b"\x00" * 16, ("192.0.2.1", 1)))  # no magic cookie
        self.assertIsNone(server.stun_answer(b"short", ("192.0.2.1", 1)))

    def test_over_udp(self) -> None:
        port = free_port(socket.SOCK_DGRAM)
        server.serve_stun("127.0.0.1", port)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as c:
            c.settimeout(3)
            c.sendto(self.request(), ("127.0.0.1", port))
            self.assertEqual(self.mapped(c.recv(2048)), ("127.0.0.1", c.getsockname()[1]))


def p0f_bytes(status: int = 0x10) -> bytes:
    s = lambda t: t.encode().ljust(32, b"\0")  # noqa: E731
    return server.P0F_REPLY.pack(
        0x50304602,
        status,
        1,
        2,
        3,
        600,
        0,
        0,
        0,
        2,
        0,
        0,
        s("Windows"),
        s("NT kernel"),
        s(""),
        s(""),
        s("Ethernet or modem"),
        s(""),
    )


class P0f(unittest.TestCase):
    def test_reply(self) -> None:
        self.assertEqual(server.P0F_REPLY.size, 232)
        r = server.p0f_reply(p0f_bytes())
        self.assertEqual(
            (r["os"], r["flavor"], r["link"], r["distance"], r["uptime_min"]),
            ("Windows", "NT kernel", "Ethernet or modem", 2, 600),
        )
        self.assertIsNone(server.p0f_reply(p0f_bytes(0x20)))


def free_port(kind: int = socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        t = Path(cls.tmp.name)
        dist = t / "dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text("<!doctype html><html><head><title>x</title></head><body></body></html>")
        (dist / "realm-probe.js").write_text("void 0")
        (dist / "instruction-set.js").write_text("void 0")
        (dist / "assets" / "a.js").write_text("void 0")
        (t / "secret.txt").write_text("no")
        cls.sock = str(t / "p0f.sock")
        p0f = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        p0f.bind(cls.sock)
        p0f.listen(4)

        def answer() -> None:  # a stand-in for p0f: checks the query, answers Windows
            while True:
                c, _ = p0f.accept()
                q = c.recv(64)
                magic, typ, addr = server.P0F_QUERY.unpack(q)
                c.sendall(
                    p0f_bytes()
                    if magic == 0x50304601 and typ == 4 and addr[:4] == bytes([127, 0, 0, 1])
                    else p0f_bytes(0x20)
                )
                c.close()

        threading.Thread(target=answer, daemon=True).start()
        cls.home = t / "home"
        cls.port = free_port()
        argv = ["--home", str(cls.home), "--dist", str(dist), "--port", str(cls.port), "--p0f-socket", cls.sock]
        threading.Thread(target=server.main, args=(argv,), daemon=True).start()
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", cls.port), 0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        cls.token = (cls.home / "token").read_text().strip()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def get(self, path: str) -> tuple[int, dict[str, str], bytes]:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def post(self, body: object, token: str | None) -> int:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/submit",
            data=json.dumps(body).encode(),
            method="POST",
            headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:  # noqa: S310
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_page_has_the_server_meta_and_a_strict_csp(self) -> None:
        code, h, body = self.get("/")
        self.assertEqual(code, 200)
        self.assertIn(b'<meta name="lds-capture-server" content="{&quot;echo&quot;: null', body)
        self.assertIn("script-src 'self'", h["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", h["Content-Security-Policy"])
        self.assertNotIn(str(server.CLOSED_PORT), h["Content-Security-Policy"])

    def test_the_page_may_ask_where_a_connection_ends_unanswered(self) -> None:
        """The echo's own path for it; without an echo, the port nobody listens on."""
        for echo, to in (("https://a.test:8443", "a.test:8443"), (None, f"a.test:{server.CLOSED_PORT}")):
            rules = dict(r.split(" ", 1) for r in server.csp(echo, "a.test").split("; "))
            self.assertEqual(rules["connect-src"], f"'self' https://{to} wss://{to}")
            self.assertTrue(rules["media-src"].endswith(f" https://{to}"))
            self.assertEqual(rules["script-src"], "'self'")
        probe = (Path(server.__file__).parents[1] / "src/core/collect/deep/messages.js").read_text()
        self.assertIn(f"location.hostname}}:{server.CLOSED_PORT}/`", probe)
        self.assertIn(f"new URL('{tls_echo.CLOSED_PATH}', echo)", probe)

    def test_favicon_has_no_content(self) -> None:
        code, headers, body = self.get("/favicon.ico")
        self.assertEqual((code, body), (204, b""))
        self.assertNotIn("Content-Length", headers)
        self.assertEqual(self.get("/missing.ico")[0], 404)

    def test_static_files_only_inside_dist(self) -> None:
        code, h, _ = self.get("/realm-probe.js")
        self.assertEqual(code, 200)
        # a worker's CSP is its script's: the realm probe starts nested workers and asks ./api/net for its headers
        self.assertIn("worker-src 'self'", h["Content-Security-Policy"])
        self.assertIn("connect-src 'self'", h["Content-Security-Policy"])
        self.assertIn("immutable", self.get("/assets/a.js")[1]["Cache-Control"])
        for bad in ("/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt", "/nope.js"):
            self.assertEqual(self.get(bad)[0], 404, bad)

    def test_net_has_the_headers_in_order_and_p0f(self) -> None:
        code, _, body = self.get("/api/net")
        net = json.loads(body)
        self.assertEqual((code, net["ip"]), (200, "127.0.0.1"))
        self.assertEqual(net["headers"][0][0], "Accept-Encoding")  # urllib's own order
        self.assertEqual(net["p0f"]["os"], "Windows")

    def test_headers_are_noted_per_destination_and_forgotten_once_read(self) -> None:
        rid = "0123456789abcdef" * 2
        for dest, kind in (("image", None), ("script-both", "text/javascript"), ("eventsource", "text/event-stream")):
            code, h, body = self.get(f"/api/headers?id={rid}&d={dest}")
            self.assertEqual((code, body), (200 if kind else 204, b""))
            self.assertTrue(kind is None or h["Content-Type"].startswith(kind))
        r = urllib.request.Request(  # noqa: S310
            f"http://127.0.0.1:{self.port}/api/headers?id={rid}&d=beacon",
            data=b"x",
            headers={"Cookie": "a=secret", "X-Forwarded-For": "203.0.113.9", "X-Last": "1"},
        )
        with urllib.request.urlopen(r) as f:  # noqa: S310
            self.assertEqual(f.status, 204)
        self.assertIn("beacon", json.loads(self.get(f"/api/headers?report={rid}")[2])["requests"])  # asked for again below
        seen = json.loads(self.get(f"/api/headers?report={rid}&done=1")[2])["requests"]
        self.assertEqual(list(seen), ["image", "script-both", "eventsource", "beacon"])
        self.assertEqual(seen["beacon"][0], ["POST", "HTTP/1.1"])
        names = [k.lower() for k, _ in seen["beacon"][1:]]
        self.assertIn(["Cookie", ""], seen["beacon"])  # that there is one, not what it holds
        self.assertNotIn("x-forwarded-for", names)
        self.get(f"/api/headers?id={rid}&d=late")  # after the report was given back
        self.assertEqual(json.loads(self.get(f"/api/headers?report={rid}")[2])["requests"], {})

    def test_noted_headers_are_bounded(self) -> None:
        for bad in ("id=xyz&d=image", "id=" + "0" * 32, "id=" + "0" * 32 + "&d=../x", "id=" + "0" * 32 + "&d=image-other", "id=" + "0" * 32 + "&d=a&b=c&e=f", ""):
            self.assertEqual(self.get("/api/headers?" + bad)[0], 400, bad)
        for i in range(server.NOTED_CAPTURES + 3):
            self.get(f"/api/headers?id={i:032x}&d=image")
        self.assertEqual(json.loads(self.get(f"/api/headers?report={0:032x}")[2])["requests"], {})  # the oldest went
        last = f"{server.NOTED_CAPTURES + 2:032x}"
        for i in range(server.NOTED_REQUESTS + 3):
            self.get(f"/api/headers?id={last}&d={'abcd'[i // 16] * (i % 16 + 1)}")
        self.assertEqual(len(json.loads(self.get(f"/api/headers?report={last}")[2])["requests"]), server.NOTED_REQUESTS)

    def test_the_page_carries_its_navigation_headers_escaped(self) -> None:
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}/", headers={"X-Odd": '"><script>', "Cookie": "a=secret"})  # noqa: S310
        with urllib.request.urlopen(r) as f:  # noqa: S310
            page, accept = f.read().decode(), f.headers["Accept-CH"]
        self.assertNotIn('"><script>', page)
        self.assertNotIn("secret", page)
        meta = page.split('<meta name="lds-navigation" content="')[1].split('">')[0]
        self.assertIn(["X-Odd", '"><script>'], json.loads(html.unescape(meta)))
        self.assertIn("Sec-CH-UA-Platform-Version", accept)

    def test_only_the_instruction_set_worker_may_compile_webassembly(self) -> None:
        self.assertNotIn("wasm", self.get("/")[1]["Content-Security-Policy"])
        self.assertNotIn("wasm", self.get("/realm-probe.js")[1]["Content-Security-Policy"])
        self.assertIn("'wasm-unsafe-eval'", self.get("/instruction-set.js")[1]["Content-Security-Policy"])

    def test_net_keeps_header_names_without_credential_values(self) -> None:
        fields = {"Cookie": "sample", "Authorization": "sample", "Proxy-Authorization": "sample"}
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/net", headers=fields)
        with urllib.request.urlopen(req, timeout=5) as r:  # noqa: S310
            headers = dict(json.load(r)["headers"])
            self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertEqual([headers[k] for k in fields], ["", "", ""])

    def test_free_space_covers_the_stored_document_including_the_receipt_time(self) -> None:
        run = {"snapshot": {"format": "lds.device-snapshot", "observations": []}}
        free = server.MIN_FREE + len(json.dumps(run).encode())
        with mock.patch.object(server.shutil, "disk_usage", return_value=SimpleNamespace(free=free)):
            self.assertEqual(self.post(run, self.token), 507)

    def test_body_limit_applies_before_storage(self) -> None:
        run = {"snapshot": {"format": "lds.device-snapshot", "observations": []}}
        with mock.patch.object(server, "MAX_BODY", len(json.dumps(run).encode()) - 1):
            self.assertEqual(self.post(run, self.token), 413)

    def test_submit_needs_a_token_and_a_capture_run(self) -> None:
        run = {"snapshot": {"format": "lds.device-snapshot", "observations": []}}
        self.assertEqual(self.post(run, None), 401)
        self.assertEqual(self.post(run, "x" * 40), 401)
        self.assertEqual(self.post({"snapshot": {}}, self.token), 422)
        self.assertEqual(self.post(run, self.token), 201)
        saved = list((self.home / "inbox").glob("*.json"))
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].stat().st_mode & 0o777, 0o600)

    def test_autosave_is_off_by_default(self) -> None:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/autosave",
            data=b"{}",
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)  # noqa: S310
        self.assertEqual(e.exception.code, 404)
        e.exception.close()
        self.assertIn(b"&quot;autosave&quot;: false", self.get("/")[2])

    def test_compare_tokens_expire(self) -> None:
        run = {"snapshot": {"format": "lds.device-snapshot", "observations": []}}
        good, old = "c" * 40, "d" * 40
        (self.home / "compare-tokens").write_text(f"{good} {int(time.time()) + 600}\n{old} {int(time.time()) - 1}\n")
        self.assertEqual(self.post(run, old), 401)
        self.assertEqual(self.post(run, good), 201)
        self.assertEqual(len(list((self.home / "inbox-compare").glob("*.json"))), 1)
        (self.home / "compare-tokens").unlink()


class Proxy(unittest.TestCase):
    def test_only_a_configured_loopback_proxy_supplies_the_client_address(self) -> None:
        headers = {"X-Forwarded-For": "192.0.2.1, 192.0.2.2"}
        for enabled, peer, want in (
            (True, "127.0.0.1", "192.0.2.2"),
            (True, "192.0.2.3", "192.0.2.3"),
            (False, "127.0.0.1", "127.0.0.1"),
        ):
            handler = server.handler(SimpleNamespace(behind_proxy=enabled))
            request = SimpleNamespace(client_address=(peer, 1234), headers=headers)
            self.assertEqual(handler.client(request), want)


RUN = json.dumps({"snapshot": {"format": "lds.device-snapshot", "observations": []}}).encode()


class Requests(unittest.TestCase):
    """What a client can send, byte for byte, to a server behind a proxy."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dist = Path(tmp.name) / "dist"
        dist.mkdir()
        (dist / "index.html").write_text("<html><head></head><body></body></html>")
        a = SimpleNamespace(home=f"{tmp.name}/home", dist=str(dist), behind_proxy=True, p0f_socket="", autosave=True,
                            rate=1000, echo_port=0, stun_port=0, origin="")  # fmt: skip
        self.st = server.State(a)
        self.srv = server.Server(("127.0.0.1", 0), server.handler(self.st))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def head(self, path: str = "/api/autosave", length: object = len(RUN), more: str = "") -> bytes:
        size = "" if length is None else f"Content-Length: {length}\r\n"
        text = f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n{size}{more}\r\n"
        return text.encode("latin-1")

    def talk(self, data: bytes) -> list[int]:
        """The status codes of everything the server answers to `data` before it closes the connection."""
        with socket.create_connection(self.srv.server_address, 5) as s:
            s.sendall(data)
            s.shutdown(socket.SHUT_WR)
            out = b""
            while part := s.recv(65536):
                out += part
        return [int(x[:3]) for x in out.split(b"HTTP/1.1 ")[1:]]

    def stored(self) -> int:
        return len(list(self.st.inbox.glob("*.json")))

    def test_a_refused_body_is_never_the_next_request(self) -> None:
        inner = b"GET /api/net HTTP/1.1\r\nHost: x\r\n\r\n"
        after = self.head() + RUN
        n = len(inner)
        self.assertEqual(self.talk(self.head("/api/submit", n) + inner + after), [401, 201])
        self.assertEqual(self.talk(self.head("/nothing", n) + inner + after), [404, 201])
        self.assertEqual(self.talk(self.head(length=n).replace(b"json", b"text") + inner + after), [415, 201])
        # a length that is missing, doubled, not a number or over the limit: the answer ends the connection
        self.assertEqual(self.talk(self.head(length=None) + inner), [411])
        self.assertEqual(self.talk(self.head(length=n, more="Content-Length: 0\r\n") + inner), [411])
        self.assertEqual(self.talk(self.head(length="+3") + inner), [411])
        self.assertEqual(self.talk(self.head(length=server.MAX_BODY + 1) + inner), [413])
        chunked = self.head(length=n, more="Transfer-Encoding: chunked\r\n")
        self.assertEqual(self.talk(chunked + inner), [411])
        self.assertEqual(self.talk(b"GET / HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % n + inner), [200])

    def test_malformed_requests_get_an_answer(self) -> None:
        bad = self.head("/api/submit", more="Authorization: Bearer \xe9" + "x" * 40 + "\r\n")
        self.assertEqual(self.talk(bad + RUN), [401])
        self.assertEqual(self.talk(self.head(more="X-Forwarded-For: a:b\r\n") + RUN), [400])
        for path in (b"/a\0b.js", b"/" + b"a" * 300 + b".js"):
            self.assertEqual(self.talk(b"GET " + path + b" HTTP/1.1\r\nHost: x\r\n\r\n"), [404])

    def send(self, **more: object) -> None:
        run = {"snapshot": {"format": "lds.device-snapshot", "observations": [1]}, **more}
        body = json.dumps(run).encode()
        self.assertEqual(self.talk(self.head(length=len(body)) + body), [201])

    def test_each_stage_of_a_capture_is_stored_once(self) -> None:
        """A page that lost the answer sends the same again; the complete capture names the runs' save it replaces."""
        capture = "ab" * 16
        for stage in ("runs", "runs", "complete", "complete", "fonts", "runs"):  # the last: late, after what replaced it
            self.send(capture=capture, stage=stage, replaces="what the page knew")
        self.send(capture="ef" * 16, stage="complete")
        self.send(capture="ef" * 16, stage="runs")  # overtaken on the way
        self.send(capture="cd" * 16, stage="complete")
        runs = {f.stem: json.loads(f.read_bytes()) for f in self.st.inbox.glob("*.json")}
        stage = {(d["capture"][:2], d["stage"]): (rid, d.get("replaces")) for rid, d in runs.items()}
        self.assertEqual(len(runs), 6)
        late = next(d for d in runs.values() if d["capture"][:2] == "ef" and d["stage"] == "runs")
        self.assertEqual(late["replaced_by"], stage["ef", "complete"][0])
        self.assertEqual(stage["ab", "runs"][1], "what the page knew")  # this server knows of none before it
        self.assertEqual(stage["ab", "complete"][1], stage["ab", "runs"][0])
        self.assertEqual(stage["ab", "fonts"][1], stage["ab", "complete"][0])
        self.assertIsNone(stage["cd", "complete"][1])
        for odd in ({"capture": "x", "stage": "runs"}, {"capture": capture, "stage": ["runs"]}, {"capture": 5}):
            self.send(**odd)  # stored as they are: nothing is matched by them
        self.assertEqual(self.stored(), 9)

    def test_a_save_that_fails_leaves_nothing_behind(self) -> None:
        body = b'{"capture": "%s", "stage": "runs", "snapshot": {"format": "lds.device-snapshot", "observations": [NaN]}}'
        body = body.replace(b"%s", b"12" * 16)
        self.assertEqual(self.talk(self.head(length=len(body)) + body), [400])
        self.assertEqual(len(self.st.saved), 0)

    def test_the_first_document_is_sent_once_and_stored_twice(self) -> None:
        self.send(report={"runs": {"docs": [None, {"observations": [2]}]}})
        self.send(report={"runs": {"docs": "?"}})
        self.send(report=None)
        got = [json.loads(f.read_bytes()) for f in self.st.inbox.glob("*.json")]
        whole = next(d for d in got if d["report"] and d["report"]["runs"]["docs"] != "?")
        self.assertEqual(whole["report"]["runs"]["docs"], [whole["snapshot"], {"observations": [2]}])

    def test_behind_a_proxy_its_own_headers_are_left_out(self) -> None:
        rid = "ef" * 16
        rows = "X-Edge-Client: 192.0.2.7\r\nX-Forwarded-Port: 443\r\nX-Request-ID: 7\r\nCF-Ray: 1\r\nConnection: close\r\nAccept: */*\r\n"
        ask = f"GET /api/headers?id={rid}&d=image HTTP/1.1\r\nHost: x\r\n{rows}\r\n"
        self.assertEqual(self.talk(ask.encode()), [204])
        self.assertEqual(self.st.noted[rid]["image"], [["GET", ""], ["X-Edge-Client", ""], ["Accept", "*/*"]])

    def test_only_json_numbers_are_stored(self) -> None:
        for value in (b"NaN", b"-Infinity", b"1e999"):
            body = RUN.replace(b"[]", b"[" + value + b"]")
            self.assertEqual(self.talk(self.head(length=len(body)) + body), [400])
        self.assertEqual(self.stored(), 0)

    def test_a_slow_body_and_a_busy_server(self) -> None:
        with mock.patch.object(server, "BODY_TIME", 0.3), socket.create_connection(self.srv.server_address, 5) as s:
            start = time.monotonic()
            s.sendall(self.head() + RUN[:5])
            self.assertEqual(s.recv(100), b"")
            self.assertLess(time.monotonic() - start, 3)
        for _ in range(server.WORKERS):  # also: the slow body gave its worker back
            self.assertTrue(self.st.workers.acquire(timeout=1))
        with mock.patch.object(server, "WAIT", 0.1):
            self.assertEqual(self.talk(self.head() + RUN), [503])
        self.st.workers.release()
        self.assertEqual(self.talk(self.head() + RUN), [201])

    def test_connections_and_counted_clients_are_bounded(self) -> None:
        for _ in range(server.MAX_CONNECTIONS):
            self.srv.slots.acquire()
        self.assertEqual(self.talk(b""), [])
        with socket.create_connection(self.srv.server_address, 5) as s:
            self.assertEqual(s.recv(100), b"")  # closed unanswered
        self.srv.slots.release()
        self.assertEqual(self.talk(self.head() + RUN), [201])
        with mock.patch.object(server, "MAX_CLIENTS", 3):
            for client in "abcad":
                self.assertTrue(self.st.allowed(client))
            self.assertEqual(list(self.st.hits), ["c", "a", "d"])  # the longest silent one went
        self.st.rate = (1, 3600)
        self.assertFalse(self.st.allowed("a"))
        self.st.rate = (1, 0)
        self.assertTrue(self.st.allowed("a"))
        self.assertEqual(list(self.st.hits), ["a"])  # the others' window is over

    def test_an_ipv6_client_is_its_64(self) -> None:
        for address in ("2001:db8::1", "2001:db8::2", "::ffff:192.0.2.1", "192.0.2.1"):
            self.assertEqual(self.talk(self.head(more=f"X-Forwarded-For: {address}\r\n") + RUN), [201])
        self.assertEqual({k: len(v) for k, v in self.st.hits.items()}, {"20010db800000000": 2, "192.0.2.1": 2})


class Autosave(unittest.TestCase):
    """--autosave: every capture is stored without a token, and the page is told so."""

    def test_autosave_stores_without_a_token(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            dist = Path(t) / "dist"
            dist.mkdir()
            (dist / "index.html").write_text("<html><head></head><body></body></html>")
            port = free_port()
            argv = ["--home", f"{t}/home", "--dist", str(dist), "--port", str(port), "--autosave"]
            threading.Thread(target=server.main, args=(argv,), daemon=True).start()
            for _ in range(100):
                try:
                    socket.create_connection(("127.0.0.1", port), 0.2).close()
                    break
                except OSError:
                    time.sleep(0.05)
            page = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read()
            self.assertIn(b"&quot;autosave&quot;: true", page)
            run = json.dumps({"snapshot": {"format": "lds.device-snapshot", "observations": []}}).encode()
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/autosave",
                data=run,
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5) as r:  # noqa: S310
                self.assertEqual(r.status, 201)
            inbox = Path(t) / "home" / "inbox"
            self.assertEqual(inbox.stat().st_mode & 0o777, 0o700)
            saved = list(inbox.glob("*.json"))
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0].stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(saved[0].read_bytes())["snapshot"], json.loads(run)["snapshot"])


class Rate(unittest.TestCase):
    """--rate: the submissions one client address may store per hour (devices behind one network address share it)."""

    def post_many(self, extra: list[str], n: int) -> list[int]:
        with tempfile.TemporaryDirectory() as t:
            dist = Path(t) / "dist"
            dist.mkdir()
            (dist / "index.html").write_text("<html><head></head><body></body></html>")
            port = free_port()
            argv = ["--home", f"{t}/home", "--dist", str(dist), "--port", str(port), "--autosave", *extra]
            threading.Thread(target=server.main, args=(argv,), daemon=True).start()
            for _ in range(100):
                try:
                    socket.create_connection(("127.0.0.1", port), 0.2).close()
                    break
                except OSError:
                    time.sleep(0.05)
            run = json.dumps({"snapshot": {"format": "lds.device-snapshot", "observations": []}}).encode()
            codes = []
            for _ in range(n):
                req = urllib.request.Request(f"http://127.0.0.1:{port}/api/autosave", data=run, method="POST",
                                             headers={"Content-Type": "application/json"})  # fmt: skip
                try:
                    with urllib.request.urlopen(req, timeout=5) as r:  # noqa: S310
                        codes.append(r.status)
                except urllib.error.HTTPError as e:
                    codes.append(e.code)
            return codes

    def test_the_default_allows_30_per_hour(self) -> None:
        codes = self.post_many([], 31)
        self.assertEqual(codes[:30], [201] * 30)
        self.assertEqual(codes[30], 429)

    def test_a_raised_rate_admits_more(self) -> None:
        self.assertEqual(self.post_many(["--rate", "40"], 40), [201] * 40)

    def test_the_rate_must_be_positive(self) -> None:
        with self.assertRaises(SystemExit):
            server.main(["--home", "/nonexistent", "--rate", "0"])

if __name__ == "__main__":
    unittest.main()
