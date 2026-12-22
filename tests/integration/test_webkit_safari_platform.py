"""Safari platform defaults in WebKitGTK."""

import asyncio
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from lds.devicelab import engines
from lds.runtime import webkit
from tests.integration import test_webkit_safari_apis
from tests.integration.test_webkit_live import IPHONE_ENV, read
from tests.integration.test_webkit_safari_apis import needs, needs_webkit, page
from tests.unit.test_devicelab_engines import docs_of, iphone_doc, safari_doc, with_values

url = test_webkit_safari_apis.url
pytestmark = needs_webkit


def identity(platform):
    needs("safari_platform", "0131")
    doc = safari_doc() if platform == "mac" else iphone_doc()
    extra = {"platform.os_family": "ipados", "platform.navigator_platform": "MacIntel"} if platform == "ipad" else {}
    return engines.webkit_device(docs_of(with_values(doc, **{"browser.version": "27.2", **extra})))


@pytest.mark.parametrize("platform", ["mac", "iphone", "ipad"])
def test_page_settings(url, platform):
    script = """
    const frame = document.body.appendChild(document.createElement("iframe"));
    function probe(w) {
        const d = w.document, i = d.createElement("input");
        i.value = "ab"; i.setSelectionRange(0, 1, "none");
        const area = d.body.appendChild(d.createElement("textarea"));
        const div = d.body.appendChild(d.createElement("div"));
        div.innerHTML = '<math><maction actiontype="toggle" selection="2"><mi>a</mi><mi>b</mi></maction></math>';
        const selected = div.querySelector("mi+mi").getBoundingClientRect().width > 0;
        div.contentEditable = true; div.innerHTML = "<b>bold</b>plain";
        const range = d.createRange();
        range.setStart(div.firstChild.firstChild, 0); range.setEnd(div.lastChild, 5);
        w.getSelection().removeAllRanges(); w.getSelection().addRange(range);
        return [i.selectionDirection, d.queryCommandIndeterm("bold"), d.queryCommandState("bold"),
            w.CSS.supports("text-transform","math-auto"), w.getComputedStyle(area).resize,
            d.createElement("link").relList.supports("manifest"), selected];
    }
    const root = await navigator.storage.getDirectory();
    return JSON.stringify([probe(window), probe(frame.contentWindow), structuredClone(root).kind]);
    """
    expected = ["none", False, True, False, "both" if platform == "mac" else "none", True, True]
    assert page(url, script, device=identity(platform)) == [expected, expected, "directory"]


@pytest.mark.parametrize("platform", ["mac", "iphone", "ipad"])
def test_push_without_subscription(url, platform):
    needs("safari_push", "0132")
    script = """
    const manager = window.pushManager;
    const result = await manager.subscribe().catch(e => e.name);
    const n = window.Notification && new Notification("test", {navigate: "/target"});
    return JSON.stringify([manager === window.pushManager, await manager.getSubscription(), result,
        n ? n.navigate === location.origin + "/target" : null]);
    """
    assert page(url, script, device=identity(platform)) == [True, None, "NotAllowedError", True if platform == "mac" else None]


@pytest.mark.parametrize("platform", ["mac", "iphone", "ipad"])
def test_control_layout_and_colors(url, platform):
    script = """
    const d = document.body.appendChild(document.createElement("div"));
    d.innerHTML = `<svg style="-webkit-text-size-adjust:125%"><text>a</text></svg>
        <input type=checkbox switch style="appearance:none">
        <input type=checkbox switch style="width:auto;height:7px">
        <select style="height:32px;width:120px"><option>x</option></select>
        <select size=6><option>x</option></select><select><option>x</option></select>
        <select multiple><option>x</option></select>`;
    const inputs = d.querySelectorAll("input"), [menu,list,single,multi] = d.querySelectorAll("select");
    d.style.outlineColor = "-webkit-focus-ring-color";
    const colors = ["light","dark"].map(s => {d.style.colorScheme=s; return getComputedStyle(d).outlineColor});
    const types = ["reload","add-money","top-up","order","rent","support","contribute","tip"];
    return JSON.stringify([getComputedStyle(d.querySelector("text")).webkitTextSizeAdjust,
        getComputedStyle(inputs[0]).borderTopLeftRadius, inputs[1].offsetHeight,
        menu.offsetHeight && getComputedStyle(menu).borderTopLeftRadius, list.offsetHeight === single.offsetHeight,
        multi.offsetHeight === single.offsetHeight, colors, CSS.supports("appearance","-apple-pay-button"),
        types.filter(t => !CSS.supports("-apple-pay-button-type", t))]);
    """
    result = page(url, script, device=identity(platform))
    mobile = platform != "mac"
    if mobile:
        assert result[:4] == ["125%", "0px", 31, "16px"]
    else:
        assert result[2] == 18
        assert result[6] == ["rgb(0, 103, 244)", "rgb(26, 169, 255)"]
    assert result[4:6] == [mobile, mobile]
    assert result[7:] == [True, []]


def test_profile_focus_color(url):
    device = dict(identity("mac"), focus_colors={"light": "112233ff"})
    script = """
    document.body.style.cssText = "color-scheme:light;outline-color:-webkit-focus-ring-color";
    return JSON.stringify(getComputedStyle(document.body).outlineColor);
    """
    assert page(url, script, device=device) == "rgb(17, 34, 51)"


@pytest.mark.parametrize("platform", ["mac", "iphone", "ipad"])
def test_access_key_capture_volume_and_remote_prompt(url, platform):
    script = """
    const i = document.createElement("input"), a = new Audio();
    i.accessKey = "x"; a.volume = 0.25;
    const capture = "capture" in i;
    if (capture) i.capture = "environment";
    const v = document.body.appendChild(document.createElement("video"));
    await v.remote.prompt().catch(() => 0);  // the call's own gesture is spent on this one
    await new Promise(done => setTimeout(done, 200));
    const prompt = await v.remote.prompt().catch(e => e.name);
    return JSON.stringify([i.accessKeyLabel, capture, i.getAttribute("capture"), a.volume, prompt]);
    """
    mobile = platform != "mac"
    assert page(url, script, device=identity(platform)) == [
        "⌃⌥x", mobile, "environment" if mobile else None, 1 if platform == "iphone" else 0.25,
        "InvalidAccessError" if mobile else "NotSupportedError",
    ]


def test_compass_and_canvas_limits(url):
    script = """
    const e = document.createEvent("DeviceOrientationEvent");
    e.initDeviceOrientationEvent("x",false,false,1,2,3,"42",7);
    const c = document.createElement("canvas"); c.width = 8193; c.height = 8192;
    const x = c.getContext("2d", {willReadFrequently:true});
    x.fillRect(0,0,1,1);
    let pixel;
    try { pixel = x.getImageData(0,0,1,1).data[3]; } catch (error) { pixel = error.name; }
    return JSON.stringify([e.webkitCompassHeading,e.webkitCompassAccuracy,pixel]);
    """
    heading, accuracy, pixel = page(url, script, device=identity("iphone"))
    assert [heading, accuracy] == [42, 7]
    assert pixel in (0, "InvalidStateError")


def test_offer_ignores_legacy_dictionary_members(url):
    script = """
    const p = new RTCPeerConnection(), hits = [];
    await p.createOffer({get offerToReceiveAudio(){hits.push("audio");return false},
        get offerToReceiveVideo(){hits.push("video");return false}}).catch(()=>{});
    p.close(); return JSON.stringify(hits);
    """
    result = webkit.run({}, url, action="call_async", device=identity("mac"), script=script,
                        build_features=("webrtc",), webrtc_relay=1)
    assert json.loads(result["result"]) == []


async def test_finger_geometry_and_displacement(url):
    device = identity("iphone")
    env = dict(IPHONE_ENV, touch_input={"radius": 9, "force": 0.5})
    live = await webkit.Live.start(env, url, device=device, pointer="coarse", hover=False)
    try:
        await read(live, """document.body.style.cssText="touch-action:none;height:100vh";
            window.moves=[]; onpointerdown=e=>window.contact=[e.width,e.height,e.pressure];
            onpointermove=e=>moves.push([e.movementX,e.movementY]); 1""")
        for event, x in [("touchStart", 60), ("touchMove", 80), ("touchMove", 100), ("touchEnd", 100)]:
            await live.send({"type": "touch", "event": event, "x": x, "y": 100, "id": 1})
            await asyncio.sleep(0.15)
        assert await read(live, "JSON.stringify(contact)") == [18, 18, 0.5]
        assert [20, 0] in await read(live, "JSON.stringify(moves)")
    finally:
        await live.close()


def test_payment_request_conversion_and_cancel(url):
    script = """
    const errors = [];
    for (const value of [{}, {countryCode:"US", supportedNetworks:["visa"], merchantCapabilities:["supports3DS"],
        currencyCode:"USD"}]) {
        try { new ApplePaySession(3, value); } catch(e) { errors.push(e.name); }
    }
    const s = new ApplePaySession(3, {countryCode:"US",currencyCode:"USD",supportedNetworks:["visa"],
        merchantCapabilities:["supports3DS"],total:{label:"test",amount:"1.00"}});
    const event = await new Promise(resolve => { s.oncancel=resolve; s.begin(); });
    return JSON.stringify([errors,event.type,event.sessionError,event.sessionError === event.sessionError]);
    """
    assert test_webkit_safari_apis.apple_pay_page(script, identity("mac")) == [
        ["TypeError", "TypeError"], "cancel", {"code": "unknown", "info": {}}, True,
    ]


def test_brotli_round_trip_and_invalid_input(url):
    script = """
    async function probe(w) {
        const bytes = Uint8Array.from({length:75000}, (_,i) => i%251);
        const stream = new w.ReadableStream({start(c) {
            c.enqueue(bytes.slice(0,100)); c.enqueue(bytes.slice(100)); c.close();
        }});
        const encoded = await new w.Response(stream.pipeThrough(new w.CompressionStream("brotli"))).arrayBuffer();
        const decode = async data => {
            const chunks = new w.ReadableStream({start(c) {
                c.enqueue(data.slice(0,1)); c.enqueue(data.slice(1)); c.close();
            }});
            return new w.Response(chunks.pipeThrough(new w.DecompressionStream("brotli"))).arrayBuffer();
        };
        const result = new Uint8Array(await decode(new Uint8Array(encoded)));
        return [result.length, result.every((v,i) => v === bytes[i]),
            await decode(new Uint8Array(encoded.slice(0,-1))).then(()=>false,e=>e.name),
            await decode(new Uint8Array([...new Uint8Array(encoded),1])).then(()=>false,e=>e.name)];
    }
    const code = "(" + probe.toString() + ")(self).then(postMessage.bind(self))";
    const worker = new Worker(URL.createObjectURL(new Blob([code],{type:"text/javascript"})));
    const answer = await new Promise((resolve,reject)=>{worker.onmessage=e=>resolve(e.data);worker.onerror=reject;});
    return JSON.stringify([await probe(window),answer]);
    """
    expected = [75000, True, "TypeError", "TypeError"]
    assert page(url, script, device=identity("mac")) == [expected, expected]


class PlatformPage(test_webkit_safari_apis.Page):
    def do_GET(self):
        if self.path == "/sw.js":
            content = b"""let answer;
                oninstall = e => {answer=[typeof InstallEvent,e.constructor.name,typeof e.addRoutes];self.skipWaiting()};
                onmessage = e => e.ports[0].postMessage(answer);"""
            mime = "text/javascript"
        else:
            content = b"""<!doctype html><script>
                const i = document.createElement('input');
                i.value='ab';i.setSelectionRange(0,1,'none');window.early=i.selectionDirection;
                </script><input id=field value=abc autofocus>"""
            mime = "text/html"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Last-Modified", "Thu, 01 Jan 1970 00:00:00 GMT")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


@pytest.mark.parametrize("platform", ["mac", "iphone"])
def test_first_script_autofocus_epoch_and_worker_settings(platform):
    device = identity(platform)
    server = ThreadingHTTPServer(("127.0.0.1", 0), PlatformPage)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    script = """
    const field = document.getElementById("field");
    // autofocus takes effect with the page's first rendering, which may come after its load event
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    const focus = [document.activeElement === field,field.selectionStart,field.selectionEnd];
    const reg = await navigator.serviceWorker.register("/sw.js");
    const sw = (await navigator.serviceWorker.ready).active;
    const ch = new MessageChannel();
    const install = await new Promise(r => {ch.port1.onmessage=e=>r(e.data); sw.postMessage(1,[ch.port2])});
    await reg.unregister();
    const worker = new Worker(URL.createObjectURL(new Blob([
        'onmessage=e=>postMessage(structuredClone(e.data).kind)'],{type:"text/javascript"})));
    const root = await navigator.storage.getDirectory();
    const kind = await new Promise(r=>{worker.onmessage=e=>r(e.data); worker.postMessage(root)});
    return JSON.stringify([early,focus,Math.abs(Date.parse(document.lastModified)-Date.now()) < 60000,install,kind]);
    """
    caret = 0 if platform == "mac" else 3
    try:
        assert page(f"http://127.0.0.1:{server.server_port}/", script, device=device) == [
            "none", [True, caret, caret], True, ["function", "InstallEvent", "function"], "directory",
        ]
    finally:
        server.shutdown()
        server.server_close()


async def test_mac_click_and_tab_focus(url):
    live = await webkit.Live.start({}, url, device=identity("mac"))
    try:
        await read(live, """document.body.innerHTML = '<input id=a><button style="position:fixed;left:0;top:40px;width:120px;height:40px" id=b>click</button><input id=c>';
            a.focus(); b.onclick=()=>window.clicked=document.activeElement===b; 1""")
        for event in ("mouseMoved", "mousePressed", "mouseReleased"):
            await live.send({"type": "mouse", "event": event, "x": 60, "y": 60, "button": "left"})
        await asyncio.sleep(0.4)
        assert await read(live, "JSON.stringify(clicked)") is False
        await read(live, "a.focus(); 1")
        for event in ("keyDown", "keyUp"):
            await live.send({"type": "key", "event": event, "key": "Tab"})
        await asyncio.sleep(0.4)
        assert await read(live, "JSON.stringify(document.activeElement.id)") == "c"
    finally:
        await live.close()


# A synthetic 1000-unit font with 900 ascent, a 500-unit zero and distinct mask glyph
# advances of 200 (white bullet), 300 (bullet), 400 (square) and 500 (black circle).
PROBE_WOFF = (
    "d09GRgABAAAAAAKsAAoAAAAAA9gAAQAAAAAAAAAAAAAAAAAAAAAAAAAAAABPUy8yAAABZAAAADMAAABghRDqH2NtYXAAAAG0AAAARAAA"
    "AGRGkFJ+Z2x5ZgAAAgwAAAAgAAAAwFAlC8hoZWFkAAAA9AAAADYAAAA2LhnJKmhoZWEAAAEsAAAAHQAAACQD6gNbaG10eAAAAZgAAAAb"
    "AAAAIA6mAABsb2NhAAAB+AAAABIAAAASAPAAwG1heHAAAAFMAAAAGAAAACAACgAGbmFtZQAAAiwAAABzAAAA2IKD+8hwb3N0AAACoAAA"
    "AAwAAAAgAAMAAAABAAAAAQAA5bZ1X18PPPUAAwPoAAAAAOdPwysAAAAA50/DKwAAAAAAZAH0AAAAAwACAAAAAAAAeJxjYGRgYG75PwdI"
    "BjEwMKQAIVAEBXAAAFg6A0oAAAB4nGNgZGBg4GBgYQDRDAxMDGgAAAG0ABF4nGNgZrzKOIGBlYGFgQBoYFBgZGBQgPPtgQBIGag+Y275"
    "P4eBgbmFIQVNC1AxAEAJB5kAeJxj/MLAwAjEDCeAtA4QT4DwmYMgNABlMgWwAHicY2BgYGJgYGAGYhEgyQimWRgCgLQAEILEDRgq2DQU"
    "lFQXqJ5Xffb/P6bI/4v/+3/eu//wVsots1syYDNQAABeYxaXAAAADAAYACQAMAA8AEgAVABgAAB4nGNgZACBFMYvDMwMDIaCxoJA5j8e"
    "BoYhIg4AUawiMXicdcmxDkRQEIXh/3JZBL2tVNtJPME+g6i0JJdGIrmJ99/BFBQ7yUy+MwdImDEcY4jOe0zAS9JlS0GujsUVIcam8sn4"
    "qANKWrXlzVcdi4fOb5Pr3bKvoz9d30OjgQ7PxoSjl13YWRm5/+u/TfNsfg5fH68AeJxjYGbACwAAfQAE"
)


@pytest.mark.parametrize("platform", ["mac", "ipad"])
def test_text_controls_with_probe_font(url, platform):
    script = """
    const face = new FontFace("Probe","url(data:font/woff;base64,FONT)");
    document.fonts.add(await face.load());
    const s = document.body.appendChild(document.createElement("span"));
    s.textContent = "x"; s.style.cssText = "display:inline-block;font:20px Probe";
    const masks = ["circle","disc","square"].map(m => (s.style.webkitTextSecurity=m,s.offsetWidth));
    const i = document.body.appendChild(document.createElement("input"));
    i.style.cssText = "appearance:none;padding:0;border:0;font:20px Probe";
    i.size=10; const first=i.offsetWidth; i.size=20;
    return JSON.stringify([masks,2*first-i.offsetWidth]);
    """.replace("FONT", PROBE_WOFF)
    masks, extra = page(url, script, device=identity(platform))
    assert masks == ([4, 6, 8] if platform == "mac" else [10, 10, 10])
    assert extra == pytest.approx(10 if platform == "mac" else 2, abs=1)


@pytest.mark.parametrize("platform", ["mac", "iphone"])
def test_source_buffer_initial_budget(url, platform):
    script = """
    const video = document.body.appendChild(document.createElement("video"));
    video.disableRemotePlayback = true;
    const source = new ManagedMediaSource();
    const open = new Promise(resolve => source.onsourceopen=resolve);
    video.src = URL.createObjectURL(source); await open;
    const sb = source.addSourceBuffer('video/mp4; codecs="avc1.42E01E"');
    try {sb.appendBuffer(new Uint8Array(8*1024*1024));return JSON.stringify("accepted");}
    catch(e) {return JSON.stringify(e.name);}
    """
    assert page(url, script, device=identity(platform)) == ("accepted" if platform == "mac" else "QuotaExceededError")


@pytest.mark.parametrize("natural", [True, False])
async def test_smooth_scroll_direction(url, natural):
    device = dict(identity("mac"), natural_scroll=natural)
    live = await webkit.Live.start({}, url, device=device)
    try:
        await read(live, """window.wheels=[];
            onwheel=e=>wheels.push([e.webkitDirectionInvertedFromDevice, Math.sign(e.deltaY)]); 1""")
        await asyncio.sleep(0.4)  # the page's scrolling thread learns of the listener with the next frame
        await live.send({"type": "wheel", "x": 60, "y": 60, "deltaX": 0, "deltaY": 120})
        await asyncio.sleep(0.4)
        assert [natural, 1] in await read(live, "JSON.stringify(wheels)")
    finally:
        await live.close()


@pytest.mark.parametrize(
    ("platform", "metrics", "line", "fonts"),
    [
        ("mac", [36, 8], 45, ["13px", "13px", "13px", "13px", "11px", "10px", "13px/700", "10px/510", "38px/860"]),
        ("iphone", [37, 9], 48, ["13px", "13px", "14px", "13px", "12px", "17px", "17px/590", "11px/400", "38px/860"]),
        ("ipad", [37, 9], 48, ["13px", "13px", "14px", "13px", "12px", "17px", "17px/590", "11px/400", "38px/860"]),
    ],
)
def test_line_metrics_and_system_fonts(url, platform, metrics, line, fonts):
    """An iPhone's CoreText metrics are whole pixels, rounded up; font keywords as Safari computes them."""
    needs("coretext_ios", "0183")
    script = """
    const g = document.createElement("canvas").getContext("2d");
    g.font = "40px Arial";
    const m = g.measureText("Hamburgefonstiv"), d = document.body.appendChild(document.createElement("span"));
    d.style.cssText = 'position:absolute;white-space:nowrap;font:40px Arial'; d.textContent = "Hamburgefonstiv";
    const line = d.getBoundingClientRect(), of = (f, weight) => {
        d.style.font = f; const s = getComputedStyle(d); return s.fontSize + (weight ? "/" + s.fontWeight : ""); };
    return JSON.stringify([[m.fontBoundingBoxAscent, m.fontBoundingBoxDescent], line.height,
        m.actualBoundingBoxRight === m.width && Math.abs(line.width - m.width) < 1 / 32,
        [...["caption", "icon", "menu", "message-box", "small-caption", "status-bar"].map((f) => of(f)),
            ...["headline", "caption2", "title4"].map((f) => of("-apple-system-" + f, true))]]);
    """
    assert page(url, script, device=identity(platform)) == [metrics, line, True, fonts]
