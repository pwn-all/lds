"""A third-party frame under two TLS sites, through the session's TLS proxy."""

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


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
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


@pytest.mark.skipif(not tls_proxy.available(), reason="needs curl_cffi")
@pytest.mark.usefixtures("webkit_engine")
def test_top_site_cookie_jar(tmp_path, monkeypatch):
    needs("partitioned_cookies", "0230")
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
                return JSON.stringify({{own,...await p}});""",
            )
            got = json.loads(result["result"])
            assert "error" not in got, got
            assert got["own"]["partitioned"] and got["first"] == "top=yes"
            assert got["opaque"] == "SecurityError"
            assert got["before"] == got["inherited"]
            return got

        try:
            for top, value in (("first", "A"), ("second", "B"), ("first", "")):
                got = run(top, value)
                expected = value or "A"
                names = {f"dom={expected}", f"server={expected}"}
                assert (got["before"] == "") if value else (set(got["before"].split("; ")) == names)
                assert set(got["after"].split("; ")) == set(got["nested"].split("; ")) == names
                assert set(got["sent"].split("; ")) == set(got["x"].split("; ")) == names | {f"hidden={expected}"}
                assert got["w"] == got["ws"] == got["sent"]
                assert set(got["upgraded"].split("; ")) == names | {"upgrade=yes"}
                assert got["omitted"] == "" and got["h"] is None
                assert {c["name"] for c in got["list"]} == {"dom", "server"}
                assert all(c["partitioned"] for c in got["list"])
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
        finally:
            server.shutdown()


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
