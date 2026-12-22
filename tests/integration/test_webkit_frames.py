"""Video frames taken from a page's own pictures, as Safari 27 gives them: their formats and bytes, the canvas they
leave behind, and the frames a worker reads from one track and writes to another."""

import pytest

from tests.integration.test_webkit_safari_apis import page, url  # noqa: F401

pytestmark = pytest.mark.usefixtures("webkit_engine")
MAC = {"safari_platform": "mac", "safari272": "mac", "safari27": "mac"}

WEBGL = """
const out = {};
for (const [name, attributes] of [['plain', {}], ['kept', {preserveDrawingBuffer: true}], ['straight', {premultipliedAlpha: false}]]) for (const attached of [false, true]) {
    const canvas = document.createElement('canvas'); canvas.width = canvas.height = 4; if (attached) document.body.append(canvas);
    const gl = canvas.getContext('webgl', attributes); gl.enable(gl.SCISSOR_TEST);
    gl.scissor(0, 0, 4, 2); gl.clearColor(.5, .25, 0, .5); gl.clear(gl.COLOR_BUFFER_BIT); gl.scissor(0, 2, 4, 2); gl.clearColor(0, 0, 1, 1); gl.clear(gl.COLOR_BUFFER_BIT);
    const frame = new VideoFrame(canvas, {timestamp: 0}), bytes = new Uint8Array(frame.allocationSize()); await frame.copyTo(bytes);
    out[name + (attached ? ' attached' : '')] = [frame.format, [...bytes.slice(0, 4)], [...bytes.slice(-4)], gl.getError(), gl.isContextLost()];
}
return JSON.stringify(out);"""


def test_a_frame_of_a_webgl_canvas_leaves_its_context_alone(url):  # noqa: F811
    upright, straight = [[0, 64, 128, 128], [255, 0, 0, 255], 0, False], [[0, 32, 64, 128], [255, 0, 0, 255], 0, False]
    out = page(url, WEBGL, device=MAC)
    assert set(out) == {n + a for n in ("plain", "kept", "straight") for a in ("", " attached")}
    for name, (format, *rest) in out.items():
        assert format == "BGRA" and rest == (straight if name.startswith("straight") else upright), name


STREAM = """
const canvas = document.createElement('canvas'); canvas.width = canvas.height = 64; document.body.append(canvas);
const gl = canvas.getContext('webgl'), video = document.createElement('video'); video.muted = true; video.srcObject = canvas.captureStream(30); document.body.append(video);
let n = 0; const timer = setInterval(() => { gl.clearColor(1, 0, 1, 1); gl.clear(gl.COLOR_BUFFER_BIT); ++n }, 33);
await video.play(); for (let i = 0; i < 100 && (n < 20 || video.readyState < 3); ++i) await new Promise(r => setTimeout(r, 50)); clearInterval(timer);
const g = document.createElement('canvas').getContext('2d'); g.drawImage(video, 0, 0, 8, 8);
return JSON.stringify([video.videoWidth, gl.isContextLost(), gl.getError(), [...g.getImageData(2, 2, 1, 1).data]]);"""


def test_a_stream_of_a_webgl_canvas_leaves_its_context_alone(url):  # noqa: F811
    assert page(url, STREAM, device=MAC) == [64, False, 0, [255, 0, 255, 255]]


FORMATS = """
const out = {}, half = 'rgba(200, 100, 50, .5)';
const drawn = canvas => { canvas.width = canvas.height = 4; const g = canvas.getContext('2d'); g.fillStyle = half; g.fillRect(0, 0, 2, 4); g.fillStyle = '#0f0'; g.fillRect(2, 0, 1, 4); return canvas };
const canvas = drawn(document.createElement('canvas')), image = new Image(); image.src = canvas.toDataURL(); await image.decode();
const show = async (name, frame) => { const bytes = new Uint8Array(frame.allocationSize()), layout = await frame.copyTo(bytes), space = frame.colorSpace.toJSON();
    out[name] = [frame.format, frame.codedWidth, frame.timestamp, frame.duration, space.primaries, space.fullRange, layout[0].stride, [...bytes.slice(4, 16)]]; };
await show('image', new VideoFrame(image, {timestamp: 0})); await show('canvas', new VideoFrame(canvas, {timestamp: 0}));
await show('offscreen', new VideoFrame(drawn(new OffscreenCanvas(4, 4)), {timestamp: 0})); await show('bitmap', new VideoFrame(await createImageBitmap(canvas), {timestamp: 0}));
await show('frame', new VideoFrame(new VideoFrame(canvas, {timestamp: 5}), {timestamp: 7, duration: 3}));
return JSON.stringify(out);"""


def test_the_formats_of_frames(url):  # noqa: F811
    """An image is laid out once, without its alpha; canvases keep premultiplied BGRA."""
    premultiplied = [50, 100, 199, 128, 0, 255, 0, 255, 0, 0, 0, 0]
    assert page(url, FORMATS, device=MAC) == {
        "image": ["RGBA", 4, 0, None, None, True, 16, [99, 50, 25, 255, 0, 255, 0, 255, 0, 0, 0, 255]],
        "canvas": ["BGRA", 4, 0, None, None, None, 16, premultiplied],
        "offscreen": ["BGRA", 4, 0, None, "bt709", True, 16, premultiplied],
        "bitmap": ["BGRA", 4, 0, None, "bt709", True, 16, premultiplied],
        "frame": ["BGRA", 4, 7, 3, None, None, 16, premultiplied],
    }


GENERATOR = """
const worker = new Worker(URL.createObjectURL(new Blob([`onmessage = async e => { try {
    const generator = new VideoTrackGenerator(), out = [generator.track.kind, generator.muted];
    const reader = new MediaStreamTrackProcessor({track: e.data}).readable.getReader(), writer = generator.writable.getWriter(); postMessage(generator.track, [generator.track]);
    for (let i = 0; i < 8; ++i) { const {value, done} = await reader.read(); if (done) break; out.push(value.codedWidth); await writer.write(value) }
    postMessage(out) } catch (x) { postMessage([String(x)]) } }`])));
const canvas = document.createElement('canvas'); canvas.width = 64; canvas.height = 48; const g = canvas.getContext('2d'); let n = 0;
const timer = setInterval(() => { g.fillStyle = n++ % 2 ? '#f00' : '#0f0'; g.fillRect(0, 0, 64, 48) }, 50), track = canvas.captureStream(20).getVideoTracks()[0];
let shown; const told = new Promise(done => { worker.onmessage = e => { if (!(e.data instanceof MediaStreamTrack)) return done(e.data);
    const video = document.createElement('video'); video.muted = true; video.srcObject = new MediaStream([e.data]); document.body.append(video); shown = video.play().then(() => [video.videoWidth, video.videoHeight], String) }; });
worker.postMessage(track, [track]); const out = [typeof VideoTrackGenerator, typeof MediaStreamTrackProcessor, await told, await shown]; clearInterval(timer);
return JSON.stringify(out);"""


def test_a_worker_reads_a_track_and_writes_another(url):  # noqa: F811
    """Both interfaces are the workers' only; the generated track plays in the page."""
    assert page(url, GENERATOR, device=MAC) == ["undefined", "undefined", ["video", False] + [64] * 8, [64, 48]]
