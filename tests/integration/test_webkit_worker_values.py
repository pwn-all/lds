"""Worker identity of a WebKit session (deviceandbrowserinfo.com's hasInconsistentWorkerValues; native/webkit 0017).

A page and its dedicated, shared and service workers report the same navigator.userAgent, platform, languages,
language, hardwareConcurrency, Intl locale and time zone, and the same WebGL strings through an OffscreenCanvas
(VENDOR, RENDERER, UNMASKED_*): the values that site compares between the page and a blob: worker of its own (its
check is replayed here verbatim). Pages come from a local HTTP server (127.0.0.1); each probe is one launch of the
WebKit runner (lds.runtime.webkit.run) with an iPhone environment.

WebGL for an OffscreenCanvas needs patch 0017 (webkit.features() has "webgl_workers"): the runner then turns
AllowWebGLInWorkers on, and every realm has the page's WebGL whichever thread draws first. Without 0017 the switch
stays off, so no realm has OffscreenCanvas WebGL (asserted: never half on, which would leave WebGL to the first thread
only) and the site's check fails on the WebGL strings alone; the tests of 0017 itself skip there.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lds.runtime import webkit

pytestmark = pytest.mark.usefixtures("webkit_engine")  # the patched WebKitGTK: a stock library fails, none skips

IPHONE = {
    "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/26.2 Mobile/15E148 Safari/604.1",
    "platform": "iPhone",
    "hardware_concurrency": 6,
    "locale": "en-US",
    "timezone": "Europe/Prague",
    "screen": {"width": 402, "height": 874},
}
IDENTITY = ("userAgent", "platform", "languages", "language", "hardwareConcurrency", "deviceMemory", "intlLocale",
            "timeZone", "tzOffset")  # fmt: skip
GL = ("offscreen_webgl", "offscreen_webgl2")

PROBE_JS = r"""
function gl(c, kind) {
  let g; try { g = c.getContext(kind); } catch (e) { return 'throws ' + e; }
  if (!g) return null;
  const x = g.getExtension('WEBGL_debug_renderer_info');
  return [g.getParameter(g.VENDOR), g.getParameter(g.RENDERER), x && g.getParameter(x.UNMASKED_VENDOR_WEBGL),
          x && g.getParameter(x.UNMASKED_RENDERER_WEBGL), g.getParameter(g.VERSION)].join(' | ');
}
function probe() {
  const n = self.navigator, o = {userAgent: n.userAgent, platform: n.platform, languages: JSON.stringify(n.languages),
    language: n.language, hardwareConcurrency: n.hardwareConcurrency, deviceMemory: String(n.deviceMemory)};
  const r = Intl.DateTimeFormat().resolvedOptions(); o.intlLocale = r.locale; o.timeZone = r.timeZone;
  o.tzOffset = new Date(2026, 0, 1).getTimezoneOffset() + '/' + new Date(2026, 6, 1).getTimezoneOffset();
  for (const k of ['webgl', 'webgl2']) o['offscreen_' + k] = gl(new OffscreenCanvas(8, 8), k);
  if (self.document) for (const k of ['webgl', 'webgl2']) o['canvas_' + k] = gl(document.createElement('canvas'), k);
  return o;
}
if (typeof document === 'undefined') {
  if (self.constructor.name === 'SharedWorkerGlobalScope') self.onconnect = e => e.ports[0].postMessage(probe());
  else if (self.constructor.name === 'ServiceWorkerGlobalScope') {
    self.addEventListener('install', () => self.skipWaiting());
    self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
    self.addEventListener('message', e => e.ports[0].postMessage(probe()));
  } else postMessage(probe());
}
// deviceandbrowserinfo.com's worker (device_info.min.js, read): a blob: dedicated worker
const SITE_WORKER = "var f={};f.userAgent=navigator.userAgent;f.languages=JSON.stringify(navigator.languages);" +
  "f.hardwareConcurrency=navigator.hardwareConcurrency;f.platform=navigator.platform;" +
  "try{var g=new OffscreenCanvas(1,1).getContext('webgl');var x=g.getExtension('WEBGL_debug_renderer_info');" +
  "f.webGLVendor=g.getParameter(x.UNMASKED_VENDOR_WEBGL);f.webGLRenderer=g.getParameter(x.UNMASKED_RENDERER_WEBGL);}" +
  "catch(_){f.webGLVendor='NA';f.webGLRenderer='NA';}self.postMessage(f);";
const answer = (w) => new Promise((res, rej) => { w.onmessage = e => res(e.data); w.onerror = e => rej(new Error(e.message)); });
async function realms(workerFirst) {
  const out = {};
  if (workerFirst) out.dedicated = await answer(new Worker('/probe.js'));
  out.page = probe();
  if (!workerFirst) out.dedicated = await answer(new Worker('/probe.js'));
  const site = await answer(new Worker(URL.createObjectURL(new Blob([SITE_WORKER], {type: 'text/javascript'}))));
  const s = new SharedWorker('/probe.js');
  out.shared = await new Promise((res, rej) => { s.port.onmessage = e => res(e.data); s.onerror = rej; s.port.start(); });
  const reg = await navigator.serviceWorker.register('/probe.js');
  const sw = reg.active || await new Promise(r => {
    const w = reg.installing || reg.waiting; w.onstatechange = () => { if (w.state === 'activated') r(w); }; });
  out.service = await new Promise(r => { const ch = new MessageChannel(); ch.port1.onmessage = e => r(e.data); sw.postMessage(0, [ch.port2]); });
  // the site's comparison (isSameAsMainJsContext), its main-context WebGL being a page canvas
  const g = document.createElement('canvas').getContext('webgl'), x = g && g.getExtension('WEBGL_debug_renderer_info');
  out.site = {worker: site, same: !!x && site.webGLVendor === g.getParameter(x.UNMASKED_VENDOR_WEBGL) &&
    site.webGLRenderer === g.getParameter(x.UNMASKED_RENDERER_WEBGL) && site.userAgent === navigator.userAgent &&
    site.languages === JSON.stringify(navigator.languages) && site.platform === navigator.platform &&
    site.hardwareConcurrency === navigator.hardwareConcurrency};
  return out;
}
"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/probe.js":
            body, kind = PROBE_JS.encode(), "text/javascript"
        else:
            body, kind = b"<!doctype html><title>lds</title><script src=/probe.js></script>", "text/html"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture(scope="module")
def port():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()


def has_0017() -> bool:
    return "webgl_workers" in webkit.features()


def probe(port: int, env: dict, worker_first: bool = False, **kw) -> dict:
    """Every realm's values in one launch, with WebGL for an OffscreenCanvas wherever the library has 0017."""
    script = f"return JSON.stringify(await realms({json.dumps(worker_first)}))"
    out = webkit.run(env, f"http://127.0.0.1:{port}/", action="call_async", script=script, timeout_ms=60000,
                     webgl={"workers": True} if has_0017() else None, **kw)  # fmt: skip
    return json.loads(out["result"])


def test_workers_report_the_pages_identity(port):
    """userAgent, platform, languages, language, cores, Intl locale and time zone: the same in every realm (and
    deviceMemory absent, as in Safari); OffscreenCanvas WebGL is the page canvas's in every realm with 0017, absent
    in every realm without it."""
    r = probe(port, IPHONE)
    page = r["page"]
    assert (page["platform"], page["hardwareConcurrency"], page["deviceMemory"]) == ("iPhone", 6, "undefined"), page
    assert (page["intlLocale"], page["timeZone"], page["userAgent"]) == ("en-US", "Europe/Prague", IPHONE["user_agent"])
    for realm in ("dedicated", "shared", "service"):
        assert {k: r[realm][k] for k in IDENTITY} == {k: page[k] for k in IDENTITY}, realm
    want = (page["canvas_webgl"], page["canvas_webgl2"]) if has_0017() else (None, None)
    assert page["canvas_webgl"].startswith("WebKit | WebKit WebGL | Apple Inc. | Apple GPU"), page
    for realm in ("page", "dedicated", "shared", "service"):
        assert tuple(r[realm][k] for k in GL) == want, (realm, r[realm])
    site = r["site"]
    assert {k: site["worker"][k] for k in ("userAgent", "platform", "hardwareConcurrency")} == {
        "userAgent": page["userAgent"], "platform": "iPhone", "hardwareConcurrency": 6}  # fmt: skip
    # the site's verdict: consistent with 0017; without it only the worker's WebGL ("NA") differs
    assert site["same"] is has_0017(), site
    assert (site["worker"]["webGLVendor"] == "NA") is not has_0017(), site


def test_worker_webgl_whichever_thread_draws_first(port):
    """With 0017, a worker that draws WebGL before the page leaves the page its WebGL (stock WebKitGTK with the switch
    alone gave it to the first thread only), and a worker reports the profile's GPU identity (0005) as the page."""
    if not has_0017():
        pytest.skip("needs native/webkit patch 0017 (LDS_WEBGL_IN_WORKERS) in the library this host loads")
    ident = {"mode": "device", "vendor": "LDS Vendor", "renderer": "LDS Renderer", "unmasked_vendor": "LDS GPU Inc.",
             "unmasked_renderer": "Apple M2 GPU"}  # fmt: skip
    r = probe(port, {**IPHONE, "webgl_identity": ident}, worker_first=True)
    page = r["page"]
    assert page["canvas_webgl"].startswith("LDS Vendor | LDS Renderer | LDS GPU Inc. | Apple M2 GPU"), page
    for realm in ("page", "dedicated", "shared", "service"):
        assert tuple(r[realm][k] for k in GL) == (page["canvas_webgl"], page["canvas_webgl2"]), (realm, r[realm])
    assert r["site"]["same"] is True, r["site"]
