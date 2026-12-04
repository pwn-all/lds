"""server/check.py: install.sh's and the Docker image's domain check and self-test, on loopback."""

from __future__ import annotations

import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
import check  # noqa: E402
import server  # noqa: E402


def free_port(kind: int = socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Domain(unittest.TestCase):
    def test_the_token_comes_back_through_the_name(self) -> None:
        port = free_port()
        self.assertEqual(check.domain("localhost", listen_port=port, probe_port=port, timeout=3), [])

    def test_another_server_answers(self) -> None:
        class Other(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"someone else")

            def log_message(self, *a: object) -> None:
                pass

        other = ThreadingHTTPServer(("127.0.0.1", 0), Other)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        try:
            got = check.domain("127.0.0.1.nip.invalid", free_port(), other.server_port, 3)  # does not resolve
            self.assertIn("does not resolve", got[0])
            got = check.domain("localhost", free_port(), other.server_port, 3)
            self.assertIn("answered by another server", " ".join(got))
        finally:
            other.shutdown()
            other.server_close()

    def test_a_private_address_is_refused_on_port_80(self) -> None:
        self.assertIn("not a public address", check.domain("localhost")[0])

    def test_port_in_use(self) -> None:
        with socket.socket(socket.AF_INET6) as s:
            s.bind(("::", 0))
            s.listen()
            got = check.domain("localhost", s.getsockname()[1], s.getsockname()[1], 3)
        self.assertIn("in use", got[0])


class Selftest(unittest.TestCase):
    def test_page_net_and_stun(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            dist = Path(t) / "dist"
            dist.mkdir()
            (dist / "index.html").write_text("<!doctype html><html><head></head><body></body></html>")
            port, stun = free_port(), free_port(socket.SOCK_DGRAM)
            argv = ["--home", f"{t}/home", "--dist", str(dist), "--port", str(port),
                    "--origin", f"https://127.0.0.1:{port}", "--stun-port", str(stun)]  # fmt: skip
            threading.Thread(target=server.main, args=(argv,), daemon=True).start()
            got = {name: (ok, detail) for name, ok, detail in check.selftest(f"http://127.0.0.1:{port}", timeout=3)}
        self.assertEqual(got["page"], (True, "server mode"))
        self.assertEqual(got["/api/net"], (True, "this machine seen as 127.0.0.1"))
        self.assertTrue(got["STUN"][0] and "saw 127.0.0.1:" in got["STUN"][1], got["STUN"])
        self.assertNotIn("echo", got)  # no --echo-port: nothing to test
        self.assertNotIn("p0f", got)


if __name__ == "__main__":
    unittest.main()
