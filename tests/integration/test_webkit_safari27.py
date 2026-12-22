"""Safari 27 WebKit answers in the page, a new about:blank realm and a dedicated worker."""

from pathlib import Path

import pytest

from lds.devicelab import engines
from tests.integration import test_webkit_safari_apis
from tests.integration.test_webkit_safari_apis import apple_pay_page, needs, needs_webkit, page
from tests.integration.test_webkit_safari_gpu import BOTH
from tests.unit.test_devicelab_engines import docs_of, iphone_doc, safari_doc, with_values

url = test_webkit_safari_apis.url
pytestmark = needs_webkit
CAPTURE = Path(__file__).resolve().parents[2] / "capture"


def identity(version="27.3", phone=False):
    needs("safari27", "0109")
    doc = iphone_doc() if phone else safari_doc()
    return engines.webkit_device(docs_of(with_values(doc, **{"browser.version": version, "cpu.nan_sign": 127})))


REALMS = """
const frame = document.createElement("iframe");
document.body.appendChild(frame);
const inspect = w => {
    const p = w.SVGPathElement.prototype, e = w.HTMLElement.prototype;
    const input = w.document.createElement("input");
    input.type = "color"; input.alpha = true; input.colorSpace = "display-p3";
    const list = new w.DataTransfer().items;
    list.add("hello", "text/plain");
    const ns = Object.getOwnPropertyDescriptor(w, "browser");
    return {
        paths: Object.getOwnPropertyNames(w).filter(k => k.startsWith("SVGPathSeg")),
        legacy: Object.getOwnPropertyNames(p).filter(k => /createSVGPathSeg|pathSegList/i.test(k)),
        indexed: [typeof list.item, list[0].kind],
        input: [input.alpha, input.colorSpace, "switch" in input],
        editing: ["autocorrect", "writingSuggestions", "enterKeyHint", "autocapitalize"].map(k => k in e),
        dom: [typeof input.currentCSSZoom, new w.ImageData(1,1).colorSpace,
              "altitudeAngle" in w.PointerEvent.prototype, "azimuthAngle" in w.PointerEvent.prototype,
              new w.Request("https://example.org/").duplex, typeof w.navigator.globalPrivacyControl],
        attribution: ["attributionSourceNonce", "attributionSourceId", "attributionDestination"].map(k =>
            k in w.HTMLAnchorElement.prototype),
        browser: [Object.hasOwn(ns,"value"), String(w.browser)],
        builtins: [typeof w.Symbol.dispose, typeof w.Symbol.asyncDispose, typeof w.SuppressedError,
                   typeof w.Iterator.zip, typeof w.DisposableStack, typeof w.AsyncDisposableStack]
    };
};
return JSON.stringify([inspect(window), inspect(frame.contentWindow)]);
"""


@pytest.mark.parametrize("phone", [False, True])
def test_dom_properties_including_the_initial_empty_document(url, phone):
    expected = {
        "paths": [],
        "legacy": [],
        "indexed": ["undefined", "string"],
        "input": [True, "display-p3", True],
        "editing": [True, True, True, phone],
        "dom": ["number", "srgb", True, True, "half", "boolean"],
        "attribution": [True, False, False],
        "browser": [True, "[object WebPageNamespace]"],
        "builtins": ["symbol", "symbol", "function", "function", "function", "function"],
    }
    assert page(url, REALMS, device=identity(phone=phone)) == [expected, expected]


def test_older_identity_preserves_the_legacy_surface(url):
    script = """return JSON.stringify([typeof SVGPathSeg, typeof Iterator.zip, typeof DisposableStack,
        "alpha" in HTMLInputElement.prototype, "remote" in HTMLMediaElement.prototype,
        "coordinator" in MediaSession.prototype, CSS.supports("hyphenate-limit-chars","5")]);"""
    assert page(url, script, device=identity("26.3")) == [
        "function",
        "undefined",
        "undefined",
        False,
        False,
        False,
        False,
    ]


@pytest.mark.parametrize("version,modern", [("27.2", False), ("27.3", True)])
@pytest.mark.parametrize("phone", [False, True])
def test_minor_release_in_window_blank_frame_and_worker(url, version, modern, phone):
    script = """
    const frame = document.createElement("iframe");
    document.body.appendChild(frame);
    function common(w) {
        return ["DisposableStack", "SuppressedError", "QuotaExceededError"].map(k => k in w)
            .concat("globalPrivacyControl" in w.navigator);
    }
    const inspect = w => {
        const names = [...w.getComputedStyle(w.document.documentElement)];
        return [common(w), "SVGPathSeg" in w, "headingOffset" in w.HTMLElement.prototype,
            "RemotePlayback" in w, "MediaSessionCoordinator" in w,
            ...["-webkit-hyphenate-limit-lines", "hyphenate-limit-lines", "user-select", "object-view-box",
                "corner-top-left-shape", "-webkit-tap-highlight-color"].map(k => names.includes(k))];
    };
    const code = "postMessage((" + common.toString() + ")(self))";
    const worker = new Worker(URL.createObjectURL(new Blob([code], {type:"text/javascript"})));
    const answer = await new Promise((resolve,reject) => {worker.onmessage = e => resolve(e.data); worker.onerror = reject;});
    worker.terminate();
    return JSON.stringify([inspect(window), inspect(frame.contentWindow), answer]);
    """
    common = [modern] * 4
    expected = [common, not modern, modern, True, not phone, not modern, *([modern] * 4), modern or phone]
    assert page(url, script, device=identity(version, phone)) == [expected, expected, common]


def test_css_and_link_relations(url):
    script = """
    const s = new CSSStyleSheet();
    s.replaceSync("@media all {} @media not all {} @supports (display:grid) {} @supports (unknown:none) {}");
    const d = document.body.style;
    d.hyphenateLimitChars = "5"; d.userSelect = "none"; d.hyphenateLimitLines = "2"; d.ApplePayButtonStyle = "black";
    const link = document.createElement("link");
    return JSON.stringify({
      matches: [...s.cssRules].map(rule => rule.matches),
      tech: ["color-COLRv1","color-CBDT","incremental","features-graphite","variations"].map(v => CSS.supports("font-tech("+v+")")),
      css: ["corner-shape:squircle","dynamic-range-limit:standard","hyphenate-limit-chars:5",
            "-apple-pay-button-style:black","object-view-box:inset(10%)","user-select:none"].map(v => CSS.supports("("+v+")")),
      values: [d.hyphenateLimitChars, d.userSelect, d.hyphenateLimitLines, d.ApplePayButtonStyle],
      names: ["cornerTopLeftShape","dynamicRangeLimit","objectViewBox","fontVariantEmoji"].map(k => k in d),
      face: ["ascentOverride","descentOverride","lineGapOverride"].map(k => k in FontFace.prototype),
      rel: ["preload","modulepreload","preconnect","dns-prefetch","manifest","expect"].filter(v => link.relList.supports(v))
    });"""
    assert page(url, script, device=identity()) == {
        "matches": [True, False, True, False],
        "tech": [False] * 4 + [True],
        "css": [True] * 6,
        "values": ["5", "none", "2", "black"],
        "names": [True, True, True, False],
        "face": [True] * 3,
        "rel": ["preload", "modulepreload", "preconnect", "dns-prefetch", "manifest", "expect"],
    }


def test_media_no_receivers_and_no_group_session(url):
    script = """
    const video = document.createElement("video"), remote = video.remote;
    const fail = p => p.then(() => "ok", e => e.name);
    const {promise, resolve} = Promise.withResolvers();
    const id = await remote.watchAvailability(resolve);
    const available = await promise;
    await remote.cancelWatchAvailability(id);
    const empty = await fail(remote.prompt());
    video.disableRemotePlayback = true;
    const disabled = await fail(remote.prompt());
    const track = video.addTextTrack("subtitles");
    video.removeTextTrack(track);
    const s = navigator.mediaSession;
    const actions = ["play","pause","seekbackward","seekforward","previoustrack","nexttrack","skipad","stop","seekto",
        "togglemicrophone","togglecamera","togglescreenshare","voiceactivity"];
    for (const name of actions) s.setActionHandler(name, null);
    s.playlist = [new MediaMetadata({title:"x", trackIdentifier:"song"})];
    return JSON.stringify([remote.state, available, empty, disabled, video.textTracks.length, s.coordinator.state,
        await fail(s.coordinator.join()), s.readyState, s.playlist[0].trackIdentifier, typeof s.setCameraActive,
        typeof s.setMicrophoneActive, typeof s.setScreenshareActive, typeof SourceBuffer.prototype.changeType,
        "configuration" in AudioTrack.prototype, "configuration" in VideoTrack.prototype,
        typeof HTMLVideoElement.prototype.showCaptionDisplaySettings]);"""
    assert page(url, script, device=identity()) == [
        "disconnected",
        False,
        "NotSupportedError",
        "InvalidStateError",
        0,
        "closed",
        "InvalidStateError",
        "havenothing",
        "song",
        "function",
        "function",
        "function",
        "function",
        True,
        True,
        "function",
    ]


RUNTIME = """
async function check() {
    let disposed = 0;
    const sync = new DisposableStack(), asyncStack = new AsyncDisposableStack();
    sync.defer(() => ++disposed); sync.dispose();
    asyncStack.defer(async () => ++disposed); await asyncStack.disposeAsync();
    const key = Symbol("key"), reads = [];
    let calls = 0;
    const proxy = new Proxy({a:[1],b:[2],[key]:[3]}, {
        ownKeys() { ++calls; return ["b",key,"a"]; },
        get(obj, prop) { reads.push(prop === key ? "symbol" : prop); return obj[prop]; }
    });
    const first = Iterator.zipKeyed(proxy).next().value;
    let strict, closed = false, refusal;
    try { Iterator.zip([[1],[2,3]], {mode:"strict"}).toArray() } catch (e) { strict = e.name }
    function* source() { try { yield 1; yield 2; } finally { closed = true; } }
    const it = Iterator.zip([source(),[3,4]]);
    it.next(); it.return();
    const b = new ArrayBuffer(0, {maxByteLength:2**34});
    b.resize(8);
    try { new ArrayBuffer(0, {maxByteLength:2**35}); } catch (e) { refusal = String(e) }
    let invalid;
    try { new Request("https://example.org/", {duplex:"full"}); } catch (e) { invalid = e.name; }
    const quota = new QuotaExceededError("full", {quota:42, requested:64});
    const memory64 = WebAssembly.validate(new Uint8Array([0,97,115,109,1,0,0,0,5,3,1,4,0]));
    const m = new WebAssembly.Memory({address:"i64",initial:0n,maximum:2n**40n});
    return {
        quota:[quota instanceof DOMException, quota.name, quota.code, quota.message, quota.quota, quota.requested],
        invalid, memory64, disposed, strict, closed, memory:[b.maxByteLength,b.byteLength,refusal,m.buffer.byteLength],
        zipped: Iterator.zip([[1],[2,3]], {mode:"longest",padding:[0]}).toArray(),
        traps: [calls, reads, first.b, first[key], first.a],
        keyed: Iterator.zipKeyed({x:[2,3],y:[4]}).toArray(),
        chunks: Iterator.from([1,2,3]).chunks(2).toArray(), windows: Iterator.from([1,2,3]).windows(2).toArray(),
        includes: Iterator.from([NaN]).includes(NaN), join: Iterator.from([1,2]).join("-"),
        calendars: Intl.supportedValuesOf("calendar"),
        hindi: new Intl.DateTimeFormat("hi",{dateStyle:"medium", timeStyle:"short", timeZone:"UTC"}).format(Date.UTC(2024,8,9,17,5)),
        other: [typeof navigator.globalPrivacyControl,new Request("https://example.org/").duplex],
    };
}
const code = check.toString() + "\\n" + depths.toString() + "\\ncheck().then(v => postMessage([v,depths()]),e => postMessage(String(e)))";
const worker = new Worker(URL.createObjectURL(new Blob([code],{type:"text/javascript"})));
const answer = await new Promise((resolve,reject) => { worker.onmessage = e => resolve(e.data); worker.onerror = reject; });
worker.terminate();
return JSON.stringify([await check(),answer]);
"""


def test_runtime_and_worker_stack(url):
    cpu = (CAPTURE / "src/core/collect/deep/cpu.js").read_text()
    depths = cpu[cpu.index("function depths()") :].split("\n}", 1)[0] + "\n}\n"
    main, worker = page(url, depths + RUNTIME, device=identity())
    assert main == {
        "quota": [True, "QuotaExceededError", 22, "full", 42, 64],
        "memory64": True,
        "invalid": "TypeError",
        "disposed": 2,
        "strict": "TypeError",
        "closed": True,
        "memory": [2**34, 8, "RangeError: Out of memory", 0],
        "zipped": [[1, 2], [0, 3]],
        "traps": [1, ["b", "symbol", "a"], 2, 3, 1],
        "keyed": [{"x": 2, "y": 4}],
        "chunks": [[1, 2], [3]],
        "windows": [[1, 2], [2, 3]],
        "includes": True,
        "join": "1-2",
        "calendars": [
            "buddhist",
            "chinese",
            "coptic",
            "dangi",
            "ethioaa",
            "ethiopic",
            "gregory",
            "hebrew",
            "indian",
            "islamic-civil",
            "islamic-tbla",
            "islamic-umalqura",
            "iso8601",
            "japanese",
            "persian",
            "roc",
        ],
        "hindi": "9 सित॰ 2024, शाम 5:05",
        "other": ["boolean", "half"],
    }
    assert worker[0] == main
    for name, target in (("plain", 4196), ("closure", 4197), ("args8", 1936)):
        assert worker[1][name] == pytest.approx([target] * 3, abs=16)


def test_https_capabilities_and_generation_errors():
    script = """
    const caps = await PublicKeyCredential.getClientCapabilities();
    const pay = new ApplePayError("unknown", "emailAddress", "check");
    const auth = [AuthenticatorResponse, AuthenticatorAssertionResponse, AuthenticatorAttestationResponse].map(C => {
        try { new C(); return "constructed"; } catch (e) { return e.name; }
    });
    auth.push(AuthenticatorAssertionResponse.prototype instanceof AuthenticatorResponse,
              AuthenticatorAttestationResponse.prototype instanceof AuthenticatorResponse);
    const generate = (alg, use) => crypto.subtle.generateKey(alg,false,[use]).then(() => "ok", String);
    const aes = await Promise.all([128,192,256].map(length => generate({name:"AES-CFB-8",length},"encrypt")));
    const rsa = await generate({name:"RSASSA-PKCS1-v1_5",hash:"SHA-256",modulusLength:1024,publicExponent:new Uint8Array([3])},"sign");
    return JSON.stringify([[pay.code,pay.contactField,pay.message,pay.domain], auth, ApplePaySession.supportsVersion(15), ApplePaySession.supportsVersion(16),
        typeof ApplePaySession.applePayCapabilities, Object.keys(caps).filter(k => k.startsWith("extension:") && caps[k]).sort(), aes, rsa]);"""
    assert apple_pay_page(script, identity()) == [
        ["unknown", "emailAddress", "check", None],
        ["TypeError", "TypeError", "TypeError", True, True],
        True,
        False,
        "undefined",
        ["extension:largeBlob", "extension:prf"],
        ["NotSupportedError: AES-CFB support is deprecated"] * 3,
        "OperationError: The operation failed for an operation-specific reason",
    ]


@pytest.mark.parametrize("runs", [1, 50000])
def test_relaxed_simd_cold_and_warm(url, runs):
    source = (CAPTURE / "public/instruction-set.js").read_text().split("self.onmessage", 1)[0]
    source = source.replace("    i.f()", f"    for (let k=0;k<{runs};++k) i.f()")
    result = page(url, source + "return JSON.stringify(await read());", device=identity())
    expected = {
        "dot_i16": "02ff00017d0147fe40d4c02bbf003802",
        "dot_add_i32": "03000000c6ffffff03000000fb020000",
        "swizzle": "0000000000000000000000007f000008",
        "trunc_s": "00000000ffffff7ffbffffffffffff7f",
        "trunc_u": "00000000005ed0b200000000ffffffff",
        "trunc_f64_s": "ffffff7fffffff7f0000000000000000",
        "laneselect_i8": "7ffff08f017f110548489c9c010e040c",
        "laneselect_i32": "7ffff08f017f110548489c9c010e040c",
        "min": "0000c07f00000080000000000000c07f",
        "q15mulr": "ff7f0180852200000000000000000000",
    }
    expected.update(f32_madd="0000803290c275329c99994ad7a33035", f32_nmadd="000000c048e11ac0989999ca713dae41")
    assert result["nan"] == ["7fc00000"] * 4
    assert result.get("relaxed"), result
    assert {key: result["relaxed"][key] for key in expected} == expected


# Keep operands and results as integer bits across the JS boundary. Floating-point
# JS values would lose the payload before the assertion.
SCALAR_WASM = """
const results = [];
for (const wide of [false, true]) {
    const t = wide ? 126 : 127, toFloat = wide ? 191 : 190, toBits = wide ? 189 : 188;
    const sign = wide ? 1n << 63n : 1n << 31n, one = wide ? 0x3ff0000000000000n : 0x3f800000n;
    const inf = wide ? 0x7ff0000000000000n : 0x7f800000n, nan = wide ? 0x7ff8000000000000n : 0x7fc00000n;
    const input = v => wide ? v : Number(v);
    function literal(value) {
        return [wide ? 68 : 67, ...Array.from({length:wide ? 8 : 4}, (_,i) =>
            Number((value >> BigInt(8*i)) & 255n))];
    }
    function run(expr, a=0n, b=0n) {
        const body = [0, ...expr, toBits, 11];
        const bytes = new Uint8Array([0,97,115,109,1,0,0,0,1,7,1,96,2,t,t,1,t,3,2,1,0,5,3,1,0,1,
            7,9,2,1,102,0,0,1,109,2,0,10,body.length+2,1,body.length,...body]);
        const {f,m} = new WebAssembly.Instance(new WebAssembly.Module(bytes)).exports;
        new Uint8Array(m.buffer).set(literal(sign | nan).slice(1));
        const x = input(a), y = input(b);
        let result;
        for (let i=0;i<RUNS;++i) result = f(x,y);
        return BigInt.asUintN(wide ? 64 : 32, BigInt(result)).toString(16);
    }
    const operands = [[sign|one,0n], [inf,sign|inf], [inf,inf], [inf,0n], [0n,0n]];
    const lhs = [32,0,toFloat], rhs = [32,1,toFloat];
    const values = operands.map(([a,b],i) => {
        const op = (wide ? 159 : 145) + i;
        const code = [...lhs, ...(i ? rhs : []), op];
        const folded = [...literal(a), ...(i ? literal(b) : []), op];
        return [run(code,a,b),run(folded),run(code,sign|nan|0x321n,one),run(code,sign|nan,one)];
    });
    results.push([values,run(literal(sign|nan)),run(lhs,sign|nan),run([65,0,wide ? 43 : 42,0,0])]);
}
return JSON.stringify(results);
"""


@pytest.mark.parametrize("runs", [1, 50000])
def test_scalar_wasm_default_nan_and_payloads(url, runs):
    result = page(url, SCALAR_WASM.replace("RUNS", str(runs)), device=identity())
    for row, positive, negative in zip(
        result, ("7fc00000", "7ff8000000000000"), ("ffc00000", "fff8000000000000"), strict=True
    ):
        assert row == [[[positive, positive, negative[:-3] + "321", negative]] * 5, negative, negative, negative]


def test_safari_272_runtime(url):
    """0181: what every Safari 27 release shares (the worker's stack, the Hindi day period, ARM's NaN in WebAssembly)
    and what only 27.3 has (relaxed SIMD, several memories, SVG in ClipboardItem) or only 27.2 (the type() methods)."""
    needs("safari272", "0181")
    cpu = (CAPTURE / "src/core/collect/deep/cpu.js").read_text()
    depths = cpu[cpu.index("function depths()") :].split("\n}", 1)[0] + "\n}\n"
    source = (CAPTURE / "public/instruction-set.js").read_text().split("self.onmessage", 1)[0]
    script = """
    const code = depths.toString() + ";postMessage(depths())";
    const worker = new Worker(URL.createObjectURL(new Blob([code],{type:"text/javascript"})));
    const stack = await new Promise((resolve,reject) => { worker.onmessage = e => resolve(e.data); worker.onerror = reject; });
    const time = new Intl.DateTimeFormat("hi-IN",{timeStyle:"short",timeZone:"UTC"}).format(new Date(Date.UTC(2024,8,9,17,5)));
    const module = (...sections) => WebAssembly.validate(new Uint8Array([0,97,115,109,1,0,0,0,...sections]));
    return JSON.stringify({stack, time, nan: (await read()).nan, relaxed: !!(await read()).relaxed,
        memories: [module(5,3,1,0,1), module(5,5,2,0,1,0,1), module(5,3,1,4,1)],
        type: ["Memory","Table","Global"].map(k => "type" in WebAssembly[k].prototype),
        svg: ClipboardItem.supports("image/svg+xml"), png: ClipboardItem.supports("image/png")});"""
    old, new = (page(url, depths + source + script, device=identity(v, phone=True)) for v in ("27.2", "27.3"))
    for got in (old, new):
        for name, target in (("plain", 4197), ("closure", 4197), ("args8", 1936)):
            assert got["stack"][name] == pytest.approx([target] * 3, abs=16)
        assert got["time"] == "शाम 5:05" and got["nan"] == ["7fc00000"] * 4 and got["png"] is True
    assert [old[k] for k in ("relaxed", "memories", "type", "svg")] == [False, [True, False, False], [True] * 3, False]
    assert [new[k] for k in ("relaxed", "memories", "type", "svg")] == [True, [True] * 3, [False] * 3, True]


def test_zip_iteration_order_and_undefined_inputs(url):
    script = """
    async function run() {
        const log = [];
        const row = Iterator.zipKeyed({a:[1], get b(){log.push("b");}}, {
            mode:"longest", padding:{get b(){log.push("padding");}}
        }).next().value;
        log.push(Object.keys(row), row.a);
        function* outer() {
            try {
                yield {next(){return {done:false}}, return(){log.push("inner"); return {}}};
                yield null;
            } finally { log.push("outer"); }
        }
        try { Iterator.zip(outer()); } catch (e) { log.push(e.name); }
        const longer = {
            next(){return {done:false, get value(){log.push("value"); throw Error();}}},
            return(){log.push("return"); return {}}
        };
        try { Iterator.zip([[],longer], {mode:"strict"}).next(); } catch(e) { log.push(e.name); }
        return log;
    }
    """
    expected = ["b", ["a"], 1, "inner", "outer", "TypeError", "return", "TypeError"]
    assert page(url, script + BOTH, device=identity()) == [expected] * 2


def test_hindi_day_period_preserves_literal(url):
    script = """
    async function run() {
        const format = new Intl.DateTimeFormat("hi-Latn", {dateStyle:"long", timeStyle:"short", timeZone:"UTC"});
        return format.format(Date.UTC(2024,8,9,12,5));
    }
    """
    assert page(url, script + BOTH, device=identity()) == ["9 September, 2024, 12:05 dopahar par"] * 2


def test_cfb_errors_depend_on_operation(url):
    script = """
    async function run() {
        const bytes = new Uint8Array(16);
        return Promise.all([
            crypto.subtle.digest("AES-CFB-8", bytes).catch(String),
            crypto.subtle.importKey("raw", bytes, "aes-cfb-8", false, ["encrypt"]).catch(String)
        ]);
    }
    """
    expected = ["NotSupportedError: The operation is not supported.", "NotSupportedError: AES-CFB support is deprecated"]
    assert page(url, script + BOTH, device=identity()) == [expected] * 2
