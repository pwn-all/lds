"""A third-party frame under two TLS sites, through the session's TLS proxy."""

import json
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lds.runtime import tls_proxy, webkit
from tests.integration.test_webkit_safari_apis import needs

pytestmark = pytest.mark.usefixtures("webkit_engine")
HOSTS = ("first.test", "second.test", "frame.test")
FRAME = b"""<script>
onmessage = async ({data}) => {
  try {
    const before = document.cookie;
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
    const sent = await (await fetch('/echo', {credentials:'include'})).text();
    const omitted = await (await fetch('/echo', {credentials:'omit'})).text();
    const xhr = new XMLHttpRequest();
    xhr.open('GET','/echo'); xhr.withCredentials = true;
    const x = await new Promise(resolve => {xhr.onload = () => resolve(xhr.responseText); xhr.send();});
    const list = await cookieStore.getAll();
    const h = await cookieStore.get('hidden');
    const nested = document.createElement('iframe');
    nested.srcdoc = '<p>nested</p>';
    await new Promise(resolve => {nested.onload = resolve; document.body.append(nested)});
    parent.postMessage({before,after:document.cookie,sent,omitted,x,list,h,changes,
                        nested:nested.contentDocument.cookie}, '*');
  } catch (e) { parent.postMessage({error:String(e)}, '*'); }
};
</script><body></body>"""


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(302 if self.path.startswith("/set?") else 200)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "text/html")
        body = b"<body></body>"
        if self.path == "/frame":
            body = FRAME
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
def test_top_site_cookie_jar(tmp_path, monkeypatch):
    needs("partitioned_cookies", "0230")
    from curl_cffi.const import CurlOpt

    with (
        tls_proxy.TlsProxy(ca_dir=tmp_path / "ca", impersonate="safari270") as proxy,
        ThreadingHTTPServer(("127.0.0.1", 0), Site) as server,
    ):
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
                script=f"""const f=document.createElement('iframe');
                f.src='https://frame.test:{port}/frame';
                const p=new Promise(r=>onmessage=e=>r(e.data));
                f.onload=()=>f.contentWindow.postMessage('{value}','*'); document.body.append(f);
                return JSON.stringify(await p);""",
            )
            got = json.loads(result["result"])
            assert "error" not in got, got
            return got

        try:
            for top, value in (("first", "A"), ("second", "B"), ("first", "")):
                got = run(top, value)
                expected = value or "A"
                names = {f"dom={expected}", f"server={expected}"}
                assert (got["before"] == "") if value else (set(got["before"].split("; ")) == names)
                assert set(got["after"].split("; ")) == set(got["nested"].split("; ")) == names
                assert set(got["sent"].split("; ")) == set(got["x"].split("; ")) == names | {f"hidden={expected}"}
                assert got["omitted"] == "" and got["h"] is None
                assert {c["name"] for c in got["list"]} == {"dom", "server"}
                assert all(c["partitioned"] for c in got["list"])
                if value:
                    assert [c.get("value") for c in got["changes"] if c["name"] == "api"] == [value, None]
            private = run("first", profile=None)
            assert private["sent"] == private["before"] == private["after"] == ""
        finally:
            server.shutdown()
