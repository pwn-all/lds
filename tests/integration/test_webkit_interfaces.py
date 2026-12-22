"""Release-specific bindings on the combined GTK build."""

import asyncio

import pytest

from lds.runtime import webkit
from tests.integration.test_webkit_live import IPHONE_ENV, read
from tests.integration.test_webkit_safari_apis import needs, page, url  # noqa: F401

pytestmark = pytest.mark.usefixtures("webkit_engine")


def profile(modern):
    return {
        "safari27" if modern else "safari272": "mac" if modern else "ios",
        "safari_platform": "mac" if modern else "iphone",
        "webgpu": True,
        "touch_events": not modern,
        "web_page_namespace": not modern,
    }


@pytest.mark.parametrize("modern", [True, False])
def test_graphics_and_window(url, modern):  # noqa: F811
    needs("safari27", "0160")
    values = page(
        url,
        """
        const own = (c, k) => Object.hasOwn(c.prototype, k);
        const errors = [GPUValidationError, GPUOutOfMemoryError, GPUInternalError];
        const b = Object.getOwnPropertyDescriptor(window, 'browser');
        const frame = document.body.appendChild(document.createElement('iframe')).contentWindow;
        return JSON.stringify({
            errors: errors.map(c => [Object.getPrototypeOf(c).name || '',
                Object.getPrototypeOf(c.prototype).constructor.name, own(c, 'message'), new c('x').message]),
            texture: own(GPUTexture, 'textureBindingViewDimension'),
            groups: ['Min','Max'].map(s => own(GPUAdapterInfo, 'subgroup'+s+'Size')),
            colors: [WebGLRenderingContext, WebGL2RenderingContext].map(c =>
                typeof Object.getOwnPropertyDescriptor(c.prototype, 'drawingBufferColorSpace')?.set),
            angle: new PointerEvent('pointerdown', {azimuthAngle: 0.5}).azimuthAngle,
            notifications: ['showNotification','getNotifications'].map(k => own(ServiceWorkerRegistration, k)),
            browser: b ? [b.writable, b.value === window.browser, !!b.value?.runtime] : null,
            blank: [typeof frame.Touch, typeof frame.ImageDecoder, typeof frame.WebTransport]
        });
        """,
        device=profile(modern),
    )
    assert values == {
        "errors": [["GPUError" if modern else "", "GPUError" if modern else "Object", not modern, "x"]] * 3,
        "texture": modern,
        "groups": [modern] * 2,
        "colors": ["function"] * 2,
        "angle": 0.5,
        "notifications": [modern, modern],
        "browser": None if modern else [False, True, True],
        "blank": ["undefined", "function", "function"] if modern else ["function", "undefined", "function"],
    }


@pytest.mark.parametrize("modern", [True, False])
def test_style_and_ranges(url, modern):  # noqa: F811
    values = page(
        url,
        """
        const style = document.body.style;
        style.fitTolerance = '3px';
        const sheet = new CSSStyleSheet();
        sheet.replaceSync('@container card (width > 5px) {}');
        const el = document.body.appendChild(document.createElement('p'));
        el.textContent = 'Sample text';
        const r = new Range();
        r.selectNodeContents(el);
        const h = new Highlight(r);
        CSS.highlights.set('test', h);
        const {x,y} = r.getBoundingClientRect();
        return JSON.stringify([
            style.getPropertyValue('fit-tolerance'), 'hyphenateLimitChars' in style,
            CSS.supports('hyphenate-limit-chars','5'),
            CSS.supports('(width: if(style(--a: 1): 1px; else: 2px))'),
            ...['color-COLRv1','color-CBDT','incremental','features-graphite'].map(t=>CSS.supports('font-tech('+t+')')),
            sheet.cssRules[0].conditions?.[0].name ?? null,
            CSS.highlights.highlightsFromPoint?.(x+1,y+1)[0]?.ranges[0] === r
        ]);
        """,
        device=profile(modern),
    )
    # Safari 27.3 refuses these font technologies, as 27.2 does
    assert values == ["3px", *([modern] * 3), *([False] * 4), "card" if modern else None, modern]


@pytest.mark.parametrize("modern", [True, False])
def test_navigation_transition(url, modern):  # noqa: F811
    values = page(
        url,
        """
        const order = [];
        navigation.addEventListener('navigate', e => {
            e.intercept({
                async precommitHandler(c) {
                    order.push('before');
                    await Promise.resolve();
                    c.redirect('#second');
                    c.addHandler(() => order.push('added'));
                },
                async handler() {
                    order.push(location.hash);
                    const t = navigation.transition;
                    if (t.committed) {
                        await t.committed;
                        order.push(new URL(t.to.url).hash);
                    }
                }
            });
        }, {once:true});
        await navigation.navigate('#first').finished;
        return JSON.stringify([typeof NavigationPrecommitController, ...order]);
        """,
        device=profile(modern),
    )
    assert values == (["function", "before", "#second", "added", "#second"] if modern else ["undefined", "#first"])


@pytest.mark.parametrize("modern", [True, False])
def test_touch_bindings(url, modern):  # noqa: F811
    values = page(
        url,
        """
        if (!window.Touch) return JSON.stringify([typeof TouchEvent, typeof TouchList]);
        const t = document.createTouch(window, document.body, 4, 5, 6, 7, 8);
        const l = document.createTouchList(t);
        const e = new TouchEvent('touchmove',{touches:l,scale:2,rotation:30});
        const before = [e.touches[0] === t,e.scale,e.rotation];
        e.initTouchEvent('touchstart',true,true,window,0,0,0,0,0,false,true,false,false,l,l,l,1.5,90);
        return JSON.stringify([...before,e.type,e.altKey,e.scale,e.rotation,t.touchType,t.force,
            'webkitForce' in t,'radiusX' in t,'radiusY' in t,'rotationAngle' in t,'altitudeAngle' in t,'azimuthAngle' in t]);
        """,
        device=profile(modern),
    )
    if modern:
        assert values == ["undefined", "undefined"]
    else:
        assert values == [True, 2, 30, "touchstart", True, 1.5, 90, "direct", 0, False, True, True, True, True, True]


@pytest.mark.parametrize("modern", [True, False])
def test_worker_media_source(url, modern):  # noqa: F811
    needs("media_source_workers", "0164")
    device = profile(modern) | {"managed_media_source": True, "key_features": {"MediaSource": modern}}
    values = page(
        url,
        """
        const src = new Blob([`
            postMessage([typeof MediaSource, typeof ManagedMediaSource, typeof MediaSourceHandle]);
        `], {type:'text/javascript'});
        const worker = new Worker(URL.createObjectURL(src));
        const result = await new Promise((resolve,reject)=>{
            worker.onmessage = e => resolve(e.data);
            worker.onerror = reject;
        });
        worker.terminate();
        return JSON.stringify([typeof MediaSourceHandle, self.MediaSource?.canConstructInDedicatedWorker ?? null, ...result]);
        """,
        device=device,
    )
    assert values == ["undefined", None, "undefined", "undefined", "undefined"]


def test_legacy_media_keys(url):  # noqa: F811
    needs("legacy_encrypted_media", "0165")
    got = page(
        url,
        """
        const v = document.createElement('video');
        const keys = new WebKitMediaKeys('com.apple.fps.1_0');
        v.webkitSetMediaKeys(keys);
        const systems = ['', 'com.apple.fps','com.apple.fps.1_0','com.apple.fps.2_0','com.apple.fps.3_0,1','com.apple.fps.4_0'];
        return JSON.stringify([v.webkitKeys === keys, 'onwebkitneedkey' in Element.prototype,
            MediaError.MEDIA_ERR_ENCRYPTED,MediaError.prototype.MEDIA_ERR_ENCRYPTED,
            systems.map(k => WebKitMediaKeys.isTypeSupported(k)), systems.map(k => {
                try { return new WebKitMediaKeys(k).keySystem === k; } catch (e) { return e.name; }
            })]);
        """,
        device=profile(True),
    )
    assert got == [
        True, True, 5, 5, [False, True, True, True, True, False],
        ["InvalidAccessError", True, True, True, True, "NotSupportedError"],
    ]


def test_setup_and_credentials(url):  # noqa: F811
    device = profile(True) | {
        "apple_pay": "can-pay",
        "webauthn": {"uvpaa": True, "conditional": True, "hybrid": True, "capabilities": {}},
    }
    values = page(
        url,
        """
        const setup = new ApplePaySetup({});
        const failure = async p => p.then(() => 'resolved', e => e.name);
        return JSON.stringify([
            typeof ApplePaySetupFeature, await failure(setup.getSetupFeatures()), await failure(setup.begin([])),
            Object.getPrototypeOf(DigitalCredential) === Credential,
            DigitalCredential.userAgentAllowsProtocol('org-iso-mdoc'),
            DigitalCredential.userAgentAllowsProtocol('invalid'),
            await failure(navigator.credentials.get({digital:{requests:[]}})),
            await failure(navigator.credentials.get({digital:{requests:[{protocol:'unsupported',data:{}}]}}))
        ]);
        """,
        device=device,
    )
    # The loopback page is a secure context. Payment sessions also check for HTTPS.
    assert values == ["function", "InvalidAccessError", "InvalidAccessError", True, True, False, "TypeError", "TypeError"]


def test_model_in_markup(url):  # noqa: F811
    result = page(
        url,
        """
        document.body.innerHTML = '<model interactive autoplay loop></model>';
        const e = document.querySelector('model');
        const initial = [e instanceof HTMLModelElement, e.complete, e.currentSrc, e.offsetWidth, e.offsetHeight,
            e.interactive, e.loop, e.autoplay, e.duration, e.paused, e.playbackRate];
        e.stageMode = 'orbit';
        const old = e.ready;
        e.src = '/missing.usdz';
        return JSON.stringify([...initial, e.getAttribute('stagemode'), await old.catch(e => e.name),
            await e.ready.catch(e => e.name), document.createElement('model') instanceof HTMLModelElement]);
        """,
        device=profile(True),
    )
    assert result == [True, False, "", 300, 150, True, True, True, 0, True, 1, "orbit", "AbortError", "NetworkError", True]


@pytest.mark.parametrize("modern", [True, False])
def test_transport(url, modern):  # noqa: F811
    needs("safari_transport", "0169")
    result = page(
        url,
        """
        const target = 'https://example.invalid/';
        const invalid = (s, options) => {
            try { new WebTransport(s, options); return ''; } catch (e) { return e.name; }
        };
        const t = new WebTransport(target);
        const d = t.datagrams;
        const errors = Promise.all([t.ready, t.closed].map(p =>
            p.catch(e => [e instanceof WebTransportError, e.name, e.source, e.message])));
        const types = ['responseHeaders' in t, 'exportKeyingMaterial' in t,
            Object.hasOwn(WebTransportSendStream.prototype, 'getWriter'),
            typeof WebTransportWriter === 'function' && Object.getPrototypeOf(WebTransportWriter) === WritableStreamDefaultWriter,
            'incomingMaxBufferedDatagrams' in d, 'outgoingHighWaterMark' in d];
        t.close();
        return JSON.stringify([types, invalid('http://example.invalid'), invalid(target+'#a'),
            invalid(target,{protocols:['abc','abc']}), await errors]);
        """,
        device=profile(modern),
    )
    error = [True, "WebTransportError", "session", ""]
    assert result == [[modern] * 5 + [not modern], "SyntaxError", "SyntaxError", "SyntaxError", [error, error]]


@pytest.mark.parametrize("modern", [True, False])
def test_image_decoder_window_and_worker(url, modern):  # noqa: F811
    needs("safari_image_decoder", "0170")
    got = page(
        url,
        """
        async function probe(data) {
            const api = [typeof ImageDecoder, typeof ImageTrack, typeof ImageTrackList];
            if (typeof ImageDecoder === 'undefined') return api;
            const name = p => p.then(() => '', e => e.name);
            const d = new ImageDecoder({type:'image/png', data, premultiplyAlpha:'none',
                colorSpaceConversion:'none', preferAnimation:false});
            const pending = name(d.decode());
            d.reset();
            await Promise.all([d.tracks.ready, d.completed]);
            const track = d.tracks[0];
            const values = [api, await ImageDecoder.isTypeSupported('image/png'),
                await ImageDecoder.isTypeSupported('image/unknown'), d.type, d.complete,
                d.tracks.length, d.tracks.selectedIndex, track === d.tracks.selectedTrack,
                [...d.tracks][0] === track, track.frameCount, track.animated, track.repetitionCount, await pending];
            const first = await d.decode({frameIndex:0,completeFramesOnly:true});
            const pixels = new Uint8Array(first.image.allocationSize());
            await first.image.copyTo(pixels);
            values.push(first.complete, first.image instanceof VideoFrame, first.image.codedWidth,
                first.image.codedHeight, pixels[1] > 240, await name(d.decode({frameIndex:1})));
            first.image.close();
            track.selected = false;
            values.push(d.tracks.selectedIndex, await name(d.decode()));
            d.close();
            values.push(d.tracks.length, await name(d.decode()));
            const stream = new ReadableStream({start(c) {
                c.enqueue(new Uint8Array(data,0,8)); c.enqueue(new Uint8Array(data,8)); c.close();
            }});
            const s = new ImageDecoder({type:'image/png', data:stream, desiredWidth:4, desiredHeight:3});
            const f = await s.decode({completeFramesOnly:false});
            await s.completed;
            values.push(s.complete,f.image.codedWidth,f.image.codedHeight);
            f.image.close();
            s.close();
            return values;
        }
        const canvas = document.createElement('canvas');
        canvas.width = canvas.height = 2;
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = '#00ff00'; ctx.fillRect(0,0,2,2);
        const data = await (await new Promise(resolve => canvas.toBlob(resolve))).arrayBuffer();
        const worker = new Worker(URL.createObjectURL(new Blob([
            probe.toString(), ';onmessage=e=>probe(e.data).then(postMessage.bind(self),e=>postMessage(String(e)))'
        ],{type:'text/javascript'})));
        const response = new Promise((resolve,reject) => {
            worker.onmessage = e => resolve(e.data); worker.onerror = reject;
        });
        worker.postMessage(data);
        const results = [await probe(data), await response];
        worker.terminate();
        return JSON.stringify(results);
        """,
        device=profile(modern),
    )
    expected = [
        ["function"] * 3, True, False, "image/png", True, 1, 0, True, True, 1, False, 0, "AbortError",
        True, True, 2, 2, True, "RangeError", -1, "InvalidStateError", 0, "InvalidStateError", True, 4, 3,
    ] if modern else ["undefined"] * 3
    assert got == [expected, expected]


def test_transport_timeout(url):  # noqa: F811
    needs("safari_transport", "0169")
    got = page(
        url,
        """
        const start = performance.now();
        const t = new WebTransport("https://example.invalid/");
        const result = await Promise.all([t.ready, t.closed].map(p => p.catch(e => [e.name,e.source,e.message])));
        return JSON.stringify([performance.now() - start, result]);
        """,
        device=profile(False),
    )
    assert 29000 <= got[0] < 45000
    assert got[1] == [["WebTransportError", "session", ""]] * 2


async def test_touch_contact_and_rotation(url):  # noqa: F811
    needs("safari_pointer", "0141")
    env = IPHONE_ENV | {"touch_input": {"radius": 11, "force": 0.5}}
    live = await webkit.Live.start(env, url, device=profile(False), pointer="coarse", hover=False)
    try:
        await read(
            live,
            """
            window.contacts = [];
            for (const name of ['touchstart', 'touchmove']) {
                addEventListener(name, e => {
                    e.preventDefault();
                    const t = e.touches[0];
                    contacts.push([e.touches.length,t.radiusX,t.radiusY,t.force,t.touchType,e.scale,e.rotation]);
                }, {passive:false});
            }
            JSON.stringify(true)
            """,
        )
        for event, finger, x, y in [
            ("touchStart", 0, 80, 100),
            ("touchStart", 1, 130, 100),
            ("touchMove", 1, 80, 200),
            ("touchEnd", 1, 80, 200),
            ("touchEnd", 0, 80, 100),
        ]:
            await live.send({"type": "touch", "event": event, "id": finger, "x": x, "y": y})
            await asyncio.sleep(0.1)
        contacts = await read(live, "JSON.stringify(contacts)")
        assert contacts[0] == [1, 11, 11, 0, "direct", 1, 0]
        assert contacts[-1] == [2, 11, 11, 0, "direct", 2, 90]
    finally:
        await live.close()


def test_gstreamer_worker_media_source_gate(url):  # noqa: F811
    """Even a caller explicitly setting the worker preference cannot bypass the platform check."""
    needs("media_source_workers", "0164")
    script = """
    function run() {
        const C = self.MediaSource || self.ManagedMediaSource;
        if (!C) return postMessage("blocked");
        const ms = new C(), handle = ms.handle;
        postMessage(handle, [handle]);
        ms.onsourceopen = async () => {
            const types = ['audio/mp4; codecs="mp4a.40.2"', 'video/mp4; codecs="mp4a.40.2"'];
            const sb = ms.addSourceBuffer(types[0]);
            const segment = await new Promise(resolve => onmessage = e => resolve(e.data));
            const update = fn => new Promise((resolve, reject) => {
                sb.onupdateend = resolve;
                sb.onerror = () => reject(Error("append"));
                fn();
            });
            sb.mode = 'sequence';
            for (let i = 0; ; ++i) {
                sb.changeType(types[i % 2]);
                if (i === 8) sb.onupdatestart = () => postMessage("appending");
                await update(() => sb.appendBuffer(segment));
                if (i > 2) await update(() => sb.remove(0, sb.buffered.end(0) - 0.5));
            }
        };
    }
    const v = document.querySelector('video');
    v.muted = true;
    const w = new Worker(URL.createObjectURL(new Blob(['('+run.toString()+')()'], {type:'text/javascript'})));
    const result = await new Promise((resolve, reject) => {
        w.onerror = e => reject(Error(e.message));
        w.onmessage = async ({data}) => {
            if (typeof data === 'string') {
                w.terminate();
                v.srcObject = null;
                return resolve(data);
            }
            v.srcObject = data;
            v.play().catch(() => {});
            const stream = new AudioContext().createMediaStreamDestination().stream;
            const recorder = new MediaRecorder(stream, {mimeType:'audio/mp4'});
            const chunks = [];
            recorder.ondataavailable = e => chunks.push(e.data);
            recorder.onstop = async () => w.postMessage(await new Blob(chunks).arrayBuffer());
            recorder.start();
            setTimeout(() => recorder.stop(), 1000);
        };
    });
    return JSON.stringify([MediaSource.canConstructInDedicatedWorker, result]);
    """
    out = webkit.run(
        {}, url, action="call_async", script=script, device=profile(True), build_features={"media_source_workers"}
    )
    assert out["result"] == '[false,"blocked"]'
