"""A third-party frame under two TLS sites, through the session's TLS proxy."""

import contextlib
import json
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lds.runtime import tls_proxy, webkit
from lds.runtime.tls_proxy import websocket
from lds.services import webkit_cookies
from tests.integration.test_webkit_safari_apis import needs

HOSTS = ("first.test", "second.test", "frame.test")
FRAME = b"""<script>
onmessage = async ({data, origin}) => {
  try {
    const before = document.cookie;
    const blank = document.createElement('iframe');
    document.body.append(blank);
    const inherited = blank.contentDocument.cookie;
    const changes = [];
    cookieStore.onchange = e => changes.push(...e.changed, ...e.deleted);
    if (data) {
      document.cookie = 'plain=bad; Secure; SameSite=None; Path=/';
      document.cookie = 'unsafe=bad; SameSite=None; Partitioned; Path=/';
      document.cookie = 'dom='+data+'; Secure; SameSite=None; Partitioned; Path=/; Max-Age=900000';
      await cookieStore.set({name:'api', value:data, partitioned:true, sameSite:'none'});
      await cookieStore.delete({name:'api', partitioned:true});
      await fetch('/set?'+data, {credentials:'include'});
    }
    await fetch('/set?X', {credentials:'omit'});
    const sent = await (await fetch('/echo', {credentials:'include'})).text();
    const omitted = await (await fetch('/echo', {credentials:'omit'})).text();
    const xhr = new XMLHttpRequest();
    xhr.open('GET','/echo'); xhr.withCredentials = true;
    const x = await new Promise(resolve => {xhr.onload = () => resolve(xhr.responseText); xhr.send();});
    const worker = new Worker('/worker.js');
    const w = await new Promise(resolve => {worker.onmessage = e=>resolve(e.data);worker.postMessage(1)});
    worker.terminate();
    const list = await cookieStore.getAll();
    const h = await cookieStore.get('hidden');
    const nested = document.createElement('iframe');
    nested.srcdoc = '<p>nested</p>';
    await new Promise(resolve => {nested.onload = resolve; document.body.append(nested)});
    const after = document.cookie, nestedCookies = nested.contentDocument.cookie;
    const socket = new WebSocket('wss://'+location.host+'/upgrade');
    const ws = await new Promise((ok,bad)=>{ socket.onmessage=e=>ok(e.data); socket.onerror=()=>bad('ws') });
    socket.close();
    const inner = document.createElement('iframe');
    inner.src = origin+'/inner';
    const first = await new Promise(ok=>{
       inner.onload=()=>inner.contentWindow.postMessage(1,'*');
       onmessage=e=>ok(e.data); document.body.append(inner);
    });
    const sandbox = document.createElement('iframe');
    sandbox.sandbox='allow-scripts';
    sandbox.src = '/inner';
    const opaque = await new Promise(ok=>{
       sandbox.onload=()=>sandbox.contentWindow.postMessage(1,'*');
       onmessage=e=>ok(e.data); document.body.append(sandbox);
    });
    parent.postMessage({before,inherited,first,opaque,after,sent,omitted,x,w,list,h,changes,ws,upgraded:document.cookie,
                        nested:nestedCookies}, '*');
  } catch (e) { parent.postMessage({error:String(e)}, '*'); }
};
</script><body></body>"""


# In a frame whose path has a separator of the change listeners' keys
EVENTS = b"""<script>
onmessage = async () => {
  try {
    const sleep = ms => new Promise(r => setTimeout(r, ms)), changes = [];
    cookieStore.onchange = e => changes.push(...e.changed.map(c => ['+', c.name]), ...e.deleted.map(c => ['-', c.name]));
    document.cookie = 'plain=1; Secure; Partitioned; Path=/';
    const stored = document.cookie;
    await sleep(300);
    await cookieStore.delete({name:'plain', partitioned:true});
    document.cookie = 'plain=2; Secure; Partitioned; Path=/';
    await sleep(300);
    await fetch('/drop', {credentials:'include'});
    await sleep(300);
    const xhr = new XMLHttpRequest();
    xhr.open('GET', '/login', true, 'user', 'secret'); xhr.withCredentials = true;
    const login = await new Promise(r => {xhr.onloadend = () => r([xhr.status, xhr.responseText]); xhr.send()});
    const socket = new WebSocket('wss://' + location.host + '/refused');
    await new Promise(r => socket.onclose = r);
    parent.postMessage({stored, changes, login, after:document.cookie}, '*');
  } catch (e) { parent.postMessage({error:String(e)}, '*'); }
};
</script>"""


class Site(BaseHTTPRequestHandler):
    def answer(self, status, body=b"", **headers):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        sent = self.headers.get("Cookie", "").encode()
        if self.path.startswith("/events"):
            return self.answer(200, EVENTS, Content_Type="text/html")
        if self.path == "/drop":
            return self.answer(200, Set_Cookie="plain=; Secure; Partitioned; Path=/; Max-Age=0")
        if self.path == "/login" and not self.headers.get("Authorization"):
            return self.answer(
                401, WWW_Authenticate='Basic realm="frame"', Set_Cookie="step=1; Secure; Partitioned; Path=/"
            )
        if self.path == "/login":
            return self.answer(200, sent)
        if self.path == "/refused":
            return self.answer(403, Set_Cookie="refused=1; Secure; Partitioned; Path=/")
        if self.path == "/upgrade":
            self.protocol_version = "HTTP/1.1"
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", websocket.accept_key(self.headers["Sec-WebSocket-Key"]))
            self.send_header("Set-Cookie", "upgrade=yes; Secure; SameSite=None; Partitioned; Path=/")
            self.send_header("Set-Cookie", "private=1; Secure; SameSite=None; Partitioned; HttpOnly; Path=/")
            self.end_headers()
            websocket.write_message(self.connection, 1, self.headers.get("Cookie", "").encode())
            self.close_connection = True
            return
        self.send_response(302 if self.path.startswith("/set?") else 200)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "application/javascript" if self.path == "/worker.js" else "text/html")
        body = b"<body></body>"
        if self.path == "/frame":
            body = FRAME
        elif self.path == "/inner":
            body = b"""<script>onmessage=()=>{try{parent.postMessage(document.cookie,'*')}
                       catch(e){parent.postMessage(e.name,'*')}}</script>"""
        elif self.path == "/worker.js":
            body = b"onmessage=async()=>postMessage(await(await fetch('/echo',{credentials:'include'})).text());"
        elif self.path == "/echo":
            body = self.headers.get("Cookie", "").encode()
        elif self.path.startswith("/set?"):
            part = "; Secure; SameSite=None; Partitioned; Path=/; Max-Age=900000"
            self.send_header("Set-Cookie", "hidden=" + self.path[-1] + part + "; HttpOnly")
            self.send_header("Set-Cookie", "server=" + self.path[-1] + part)
            self.send_header("Set-Cookie", "ordinary=bad; SameSite=None; Secure; Path=/")
            self.send_header("Location", "/echo")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@contextlib.contextmanager
def sites(tmp_path, monkeypatch):
    """The proxy and the port at which it finds the three hosts."""
    from curl_cffi.const import CurlOpt

    with (
        tls_proxy.TlsProxy(ca_dir=tmp_path / "ca", impersonate="safari270") as proxy,
        ThreadingHTTPServer(("127.0.0.1", 0), Site) as server,
    ):
        proxy.partitioned_cookies = True
        port = server.server_port
        contexts = {host: proxy.context_for(host) for host in HOSTS}
        for context in contexts.values():
            context.set_alpn_protocols(["http/1.1"])
        default = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        default.sni_callback = lambda sock, host, _: setattr(sock, "context", contexts[host])
        server.socket = default.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        session = tls_proxy._session

        def local(proxy_server, **kw):
            client = session(proxy_server, **kw)
            client.verify = str(proxy.ca_cert_path)
            client.curl_options[CurlOpt.RESOLVE] = [f"{host}:{port}:127.0.0.1" for host in HOSTS]
            return client

        monkeypatch.setattr(tls_proxy, "_session", local)
        try:
            yield proxy, port
        finally:
            server.shutdown()


@pytest.mark.skipif(not tls_proxy.available(), reason="needs curl_cffi")
@pytest.mark.usefixtures("webkit_engine")
def test_cookies_of_a_frame_follow_events_and_answers(tmp_path, monkeypatch):
    """A cookie without SameSite is stored, its deletion is announced, a request that is sent again has the cookies of
    the refusal, and a refused WebSocket handshake stores its cookies."""
    needs("partitioned_cookies", "0230")
    with sites(tmp_path, monkeypatch) as (proxy, port):
        result = webkit.run(
            {},
            f"https://first.test:{port}/",
            action="call_async",
            timeout_ms=45000,
            device={"partitioned_cookies": True},
            proxy=proxy.url,
            trust={host: proxy.leaf_pem(host) for host in HOSTS},
            script=f"""const f = document.createElement('iframe'); f.src = 'https://frame.test:{port}/events|x';
                const p = new Promise(r => onmessage = e => r(e.data));
                f.onload = () => f.contentWindow.postMessage(1, '*'); document.body.append(f);
                return JSON.stringify(await p);""",
        )
    got = json.loads(result["result"])
    assert got.get("stored") == "plain=1", got
    assert got["changes"][:4] == [["+", "plain"], ["-", "plain"], ["+", "plain"], ["-", "plain"]]
    assert got["login"] == [200, "step=1"]
    assert set(got["after"].split("; ")) == {"step=1", "refused=1"}


@pytest.mark.skipif(not tls_proxy.available(), reason="needs curl_cffi")
@pytest.mark.usefixtures("webkit_engine")
def test_top_site_cookie_jar(tmp_path, monkeypatch):
    needs("partitioned_cookies", "0230")
    with sites(tmp_path, monkeypatch) as (proxy, port):

        def run(top, value="", profile=tmp_path / "profile"):
            result = webkit.run(
                {},
                f"https://{top}.test:{port}/",
                action="call_async",
                timeout_ms=45000,
                device={"partitioned_cookies": True},
                cookie_profile=profile,
                proxy=proxy.url,
                trust={host: proxy.leaf_pem(host) for host in HOSTS},
                script=f"""document.cookie='top=yes; Secure; SameSite=None; Partitioned; Path=/';
                const own = await cookieStore.get('top');
                const f=document.createElement('iframe');
                f.src='https://frame.test:{port}/frame';
                const p=new Promise(r=>onmessage=e=>r(e.data));
                f.onload=()=>f.contentWindow.postMessage('{value}','*'); document.body.append(f);
                const got = await p, own_frame = document.createElement('iframe');
                own_frame.srcdoc = '<p>own</p>';
                await new Promise(r => {{own_frame.onload = r; document.body.append(own_frame)}});
                return JSON.stringify({{own, enabled: own_frame.contentWindow.navigator.cookieEnabled, ...got}});""",
            )
            got = json.loads(result["result"])
            assert "error" not in got, got
            # Safari 27's CookieStore items have no `partitioned` member
            assert got["own"] == {"name": "top", "value": "yes"} and got["first"] == "top=yes" and got["enabled"], got
            assert got["opaque"] == "SecurityError"
            assert got["before"] == got["inherited"]
            return got

        for top, value in (("first", "A"), ("second", "B"), ("first", "")):
            got = run(top, value)
            expected = value or "A"
            names = {f"dom={expected}", f"server={expected}"}
            assert (got["before"] == "") if value else (set(got["before"].split("; ")) == names)
            assert set(got["after"].split("; ")) == names
            # A srcdoc frame, as the empty one ("inherited"), has the cookies of the frame that made it
            assert set(got["nested"].split("; ")) == names
            assert set(got["sent"].split("; ")) == set(got["x"].split("; ")) == names | {f"hidden={expected}"}
            assert got["w"] == got["ws"] == got["sent"]
            assert set(got["upgraded"].split("; ")) == names | {"upgrade=yes"}
            assert got["omitted"] == "" and got["h"] is None
            assert {c["name"] for c in got["list"]} == {"dom", "server"}
            if value:
                assert [c.get("value") for c in got["changes"] if c["name"] == "api"] == [value, None]
        profile = tmp_path / "profile"
        backup = webkit_cookies.export_profile(profile)
        assert len(json.loads(backup)["cookies"]) == 6
        webkit_cookies.clear_profile(profile)
        assert run("first")["sent"] == ""
        assert webkit_cookies.import_profile(profile, backup) == 6
        assert set(run("second")["sent"].split("; ")) == {"dom=B", "server=B", "hidden=B"}
        private = run("first", profile=None)
        assert private["sent"] == private["before"] == private["after"] == ""


@pytest.mark.skipif(not tls_proxy.available(), reason="needs curl_cffi")
@pytest.mark.parametrize("enabled", [False, True])
def test_websocket_upgrade_cookies(tmp_path, enabled):
    with (
        tls_proxy.TlsProxy(ca_dir=tmp_path / "ca", impersonate="safari270") as proxy,
        ThreadingHTTPServer(("127.0.0.1", 0), Site) as server,
    ):
        proxy.partitioned_cookies = enabled
        threading.Thread(target=server.serve_forever, daemon=True).start()
        origin = f"127.0.0.1:{server.server_port}"
        try:
            with socket.create_connection(proxy.address, timeout=10) as conn, conn.makefile("rb") as stream:
                conn.sendall(
                    f"GET http://{origin}/upgrade HTTP/1.1\r\nHost: {origin}\r\nCookie: p=first\r\n".encode()
                    + b"Connection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
                    + b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n"
                )
                assert stream.readline().startswith(b"HTTP/1.1 101"), proxy.last_error
                headers = []
                while (line := stream.readline()) and line != b"\r\n":
                    headers.append(line)
                values = [line.strip() for line in headers if line.lower().startswith(b"set-cookie:")]
                expected = [
                    b"Set-Cookie: upgrade=yes; Secure; SameSite=None; Partitioned; Path=/",
                    b"Set-Cookie: private=1; Secure; SameSite=None; Partitioned; HttpOnly; Path=/",
                ]
                assert values == (expected if enabled else [])
                assert websocket.read_message(stream) == (1, b"p=first")
        finally:
            server.shutdown()
