# ruff: noqa: S106
"""lds-client against a stub HTTP server: headers, paths, bodies, errors, cdp_url (python -m unittest discover)."""

import base64
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from lds_client import Client, LdsError

SEEN: list[dict] = []


SCHEMA = {"type": "object", "properties": {"profile_id": {"type": "string"}}, "required": ["profile_id"]}
MCP = {
    "tools/list": {"jsonrpc": "2.0", "id": 1, "result": {"tools": [
        {"name": "click", "description": "Click.", "inputSchema": SCHEMA}]}},
    "tools/call": {"jsonrpc": "2.0", "id": 1, "result": {
        "content": [{"type": "text", "text": "{}"}], "isError": False}},
    "nope": {"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "unknown tool 'nope'"}},
}  # fmt: skip


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def _answer(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else None
        SEEN.append({"method": self.command, "path": self.path, "auth": self.headers.get("Authorization"),
                     "type": self.headers.get("Content-Type"), "body": body})  # fmt: skip
        if self.path.endswith("/agent/click"):
            out, status = {"code": "obscured", "message": "div#x covers button", "hint": "close it",
                           "correlation_id": "c-1"}, 409  # fmt: skip
        elif self.path.endswith("/agent/screenshot"):
            out, status = {"mime": "image/jpeg", "data": base64.b64encode(b"\xff\xd8jpg").decode()}, 200
        elif self.path.endswith("/agent/handoff"):
            waiting = sum(1 for s in SEEN if s["path"].endswith("/agent/handoff")) < 3
            out, status = ({"status": "waiting", "left_s": 5} if waiting else {"status": "done", "by": "me"}), 200
        elif self.path.startswith("/api/v1/jobs/"):
            done = sum(1 for s in SEEN if s["path"].startswith("/api/v1/jobs/")) >= 2
            out, status = {"id": "j1", "status": "succeeded" if done else "running"}, 200
        elif self.path == "/api/v1/profiles":
            out, status = {"items": [{"id": "p1"}], "total": 1}, 200
        elif self.path == "/api/v1/mcp":
            out, status = MCP[body["method"] if body["params"].get("name") != "nope" else "nope"], 200
        elif self.path.endswith("/broken"):
            self.send_response(502)
            self.send_header("X-Correlation-ID", "c-2")
            self.end_headers()
            self.wfile.write(b"<html>bad gateway</html>")
            return
        else:
            out, status = {"ok": True}, 200
        raw = json.dumps(out).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = do_PUT = do_DELETE = _answer


class ClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        SEEN.clear()
        self.lds = Client(self.url, token="lds_tok/en+")

    def test_token_from_the_environment_or_a_file(self):
        with mock.patch.dict(os.environ, {"LDS_URL": self.url + "/", "LDS_TOKEN": "env"}, clear=True):
            c = Client()
            self.assertEqual((c.url, c.token), (self.url, "env"))
        with tempfile.NamedTemporaryFile("w", suffix=".token") as f, mock.patch.dict(os.environ, {}, clear=True):
            f.write("from-file\n")
            f.flush()
            self.assertEqual(Client(token_file=f.name).token, "from-file")
            with mock.patch.dict(os.environ, {"LDS_TOKEN_FILE": f.name}):
                self.assertEqual(Client().token, "from-file")
            self.assertEqual(Client(token="t").url, "http://127.0.0.1:8765")
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaises(LdsError) as e:
            Client()
        self.assertEqual(e.exception.code, "no_token")

    def test_headers_paths_and_bodies(self):
        self.assertEqual(self.lds.profiles(), [{"id": "p1"}])
        self.lds.start("p 1/x")
        self.lds.navigate("p1", "https://example.com/")
        self.lds.type("p1", "hi", target={"css": "#q"}, input="instant")
        self.lds.wait("p1")
        got = [(s["method"], s["path"], s["body"]) for s in SEEN]
        self.assertEqual(got, [
            ("GET", "/api/v1/profiles", None),
            ("POST", "/api/v1/profiles/p%201%2Fx/start?wait=true", None),
            ("POST", "/api/v1/profiles/p1/agent/navigate", {"url": "https://example.com/"}),
            ("POST", "/api/v1/profiles/p1/agent/type", {"text": "hi", "target": {"css": "#q"}, "input": "instant"}),
            ("POST", "/api/v1/profiles/p1/agent/wait", {"timeout_ms": 10000}),
        ])  # fmt: skip
        self.assertTrue(all(s["auth"] == "Bearer lds_tok/en+" for s in SEEN))
        self.assertEqual(SEEN[2]["type"], "application/json")

    def test_an_error_answer_is_an_lds_error(self):
        with self.assertRaises(LdsError) as e:
            self.lds.click("p1", {"css": "button"})
        err = e.exception
        self.assertEqual((err.code, err.status, err.hint, err.correlation_id), ("obscured", 409, "close it", "c-1"))
        self.assertIn("409 obscured", str(err))
        with self.assertRaises(LdsError) as e:
            self.lds.request("GET", "broken")
        self.assertEqual((e.exception.code, e.exception.status, e.exception.correlation_id), ("http_error", 502, "c-2"))
        with self.assertRaises(LdsError) as e:
            Client("http://127.0.0.1:1", token="t").profiles()
        self.assertEqual((e.exception.code, e.exception.status), ("unreachable", 0))

    def test_screenshot_handoff_and_jobs(self):
        self.assertEqual(self.lds.screenshot("p1"), b"\xff\xd8jpg")
        self.assertEqual(self.lds.handoff("p1", "log in please")["status"], "done")  # called again while waiting
        self.assertEqual(sum(s["path"].endswith("/handoff") for s in SEEN), 3)
        self.lds.run_flow("f 1", "p1", vars={"q": "x"})
        self.assertEqual(SEEN[-1]["path"], "/api/v1/automation/flows/f%201/run")
        self.assertEqual(SEEN[-1]["body"], {"profile_id": "p1", "vars": {"q": "x"}})
        self.assertEqual(self.lds.wait_job("j1", poll=0.01)["status"], "succeeded")

    def test_openai_tools_and_call_tool_go_through_mcp(self):
        self.assertEqual(
            self.lds.openai_tools(),
            [{"type": "function", "function": {"name": "click", "description": "Click.", "parameters": SCHEMA}}],
        )
        self.assertFalse(self.lds.call_tool("click", {"profile_id": "p1", "target": {"ref": 3}})["isError"])
        self.assertEqual(
            SEEN[-1]["body"],
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "click", "arguments": {"profile_id": "p1", "target": {"ref": 3}}},
            },
        )
        with self.assertRaises(LdsError) as e:
            self.lds.call_tool("nope")
        self.assertEqual((e.exception.code, e.exception.message), ("mcp_error", "-32602: unknown tool 'nope'"))

    def test_cdp_url_escapes_the_token(self):
        self.assertEqual(self.lds.cdp_url("p1"), f"ws{self.url[4:]}/api/v1/profiles/p1/cdp?token=lds_tok%2Fen%2B")
        self.assertTrue(Client("https://lds.example", token="t").cdp_url("p").startswith("wss://lds.example/api/v1/"))


if __name__ == "__main__":
    unittest.main()
