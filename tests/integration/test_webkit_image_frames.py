"""Frame metadata, lifetime and decode promises on the page and in a worker."""

import pytest

from tests.integration.test_webkit_safari_apis import needs, page, url  # noqa: F401
from tests.integration.test_webkit_safari_gpu import BOTH

pytestmark = pytest.mark.usefixtures("webkit_engine")
DEVICE = {"safari27": "mac", "safari_platform": "mac", "image_decoders": "heif,tiff"}


def both(page_url, script):
    needs("safari_image_decoder", "0170")
    return page(page_url, "async function run() {" + script + "}" + BOTH, device=DEVICE)


def test_image_decoder_reentrant_settlement(url):  # noqa: F811
    script = """
    const data = Uint8Array.from(atob('R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAkQBADs='), c=>c.charCodeAt(0));
    const results = [];
    for (const action of ['close','reset','deselect']) {
        const d = new ImageDecoder({data, type:'image/gif'});
        await d.tracks.ready;
        let next;
        Object.defineProperty(Object.prototype, 'then', {configurable:true, get() {
            if (!Object.hasOwn(this,'image')) return;
            delete Object.prototype.then;
            if (action === 'deselect') d.tracks.selectedTrack.selected = false;
            else d[action]();
            next = decode();
        }});
        function decode() {
            return d.decode().then(({image}) => { image.close(); return 'frame' }, e => e.name);
        }
        const a = decode(), b = decode();
        results.push([await a, await b, await next]);
        delete Object.prototype.then;
        try { d.close(); } catch (e) { results.push(e.name); }
    }
    return results;
    """
    # Both promises of a frame are settled at once, before the page's code runs.
    three = ["frame"] * 3
    assert both(url, script) == [[["frame", "frame", "InvalidStateError"], "InvalidStateError", three, three]] * 2


# Four 64 x 64 HEVC picture samples at 10 Hz, generated from a solid red frame.
SEQUENCE = (
    "AAAAHGZ0eXBoZXZjAAACAGhldmNpc28ybXA0MQAAAAhmcmVlAAAATW1kYXQAAAAUKAGvEYD1kqh//MxF/XUBeBsONE8AAAAKAgHQ"
    "CX4QxiP6CgAAAAsCAdAR/9RDBiH6CgAAAAwCAdAYn/3EMBiE+goAAAOEbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAAZAA"
    "AQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAgAAAq90cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAAZAAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAA"
    "AAABAAAAAAAAAAAAAAAAAABAAAAAAEAAAABAAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAAGQAAAAAAABAAAAAAInbWRpYQAA"
    "ACBtZGhkAAAAAAAAAAAAAAAAAAAoAAAAEABVxAAAAAAALWhkbHIAAAAAAAAAAHBpY3QAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIA"
    "AAAB0m1pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAAZJzdGJsAAAB"
    "CnN0c2QAAAAAAAAAAQAAAPpodmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAAEAAQABIAAAASAAAAAAAAAABFUxhdmM2MS4xOS4x"
    "MDEgbGlieDI2NQAAAAAAAAAAAAAAGP//AAAAdmh2Y0MBAWAAAACQAAAAAAAe8AD8/fj4AAAPA6AAAQAYQAEMAf//AWAAAAMAkAAA"
    "AwAAAwAekoCQoQABAClCAQEBYAAAAwCQAAADAAADAB6gIIEFlkqSTK8BaAgAAAMACAAAAwBQQKIAAQAHRAHBcrQiQAAAAApmaWVs"
    "AQAAAAAQcGFzcAAAAAEAAAABAAAAFGJ0cnQAAAAAAAAFZAAAAAAAAAAYc3R0cwAAAAAAAAABAAAABAAABAAAAAAUc3RzcwAAAAAA"
    "AAABAAAAAQAAABxzdHNjAAAAAAAAAAEAAAABAAAABAAAAAEAAAAkc3RzegAAAAAAAAAAAAAABAAAABgAAAAOAAAADwAAABAAAAAU"
    "c3RjbwAAAAAAAAABAAAALAAAAGF1ZHRhAAAAWW1ldGEAAAAAAAAAIWhkbHIAAAAAAAAAAG1kaXJhcHBsAAAAAAAAAAAAAAAALGls"
    "c3QAAAAkqXRvbwAAABxkYXRhAAAAAQAAAABMYXZmNjEuNy4xMDM="
)


def test_heif_track_before_decode_and_after_rewind(url):  # noqa: F811
    needs("extra_image_decoders", "0119")
    script = """
    const data = Uint8Array.from(atob('DATA'), c=>c.charCodeAt(0));
    const d = new ImageDecoder({data, type:'image/heic-sequence'});
    await d.tracks.ready;
    const track = d.tracks.selectedTrack;
    const results = [track.animated, track.frameCount];
    for (const frameIndex of [3,0,1,2,3,1]) {
        const {image} = await d.decode({frameIndex});
        results.push([image.codedWidth,image.timestamp,image.duration]);
        image.close();
    }
    d.close();
    return results;
    """
    assert both(url, script.replace("DATA", SEQUENCE)) == [[True, 4, *[[64, 0, 100000]] * 6]] * 2


def test_tiff_alpha(url):  # noqa: F811
    needs("extra_image_decoders", "0119")
    # 1 x 1 uncompressed TIFF with unassociated alpha.
    encoded = (
        "SUkqAAwAAADIZDKACgAAAQMAAQAAAAEAAAABAQMAAQAAAAEAAAACAQMABAAAAIoAAAADAQMAAQAAAAEAAAAGAQMAAQAAAAIAAAAR"
        "AQQAAQAAAAgAAAAVAQMAAQAAAAQAAAAXAQQAAQAAAAQAAAAcAQMAAQAAAAEAAABSAQMAAQAAAAIAAAAAAAAACAAIAAgACAA="
    )
    script = """
    const data = Uint8Array.from(atob('DATA'), c=>c.charCodeAt(0));
    const img = new Image();
    img.src = URL.createObjectURL(new Blob([data],{type:'image/tiff'}));
    await img.decode();
    const c = document.createElement('canvas').getContext('2d');
    c.drawImage(img,0,0);
    return JSON.stringify([...c.getImageData(0,0,1,1).data]);
    """
    assert page(url, script.replace("DATA", encoded), device=DEVICE) == pytest.approx([200, 100, 50, 128], abs=1)


def test_random_access_webp_timeline(url):  # noqa: F811
    # Four opaque full-canvas samples. None requires a predecessor for compositing.
    encoded = (
        "UklGRuQAAABXRUJQVlA4WAoAAAACAAAADwAADwAAQU5JTQYAAAD/////AABBTk1GKAAAAAAAAAAAAA8AAA8AAGQAAAJWUDhMDwAA"
        "AC8PwAMABxD9j/4HIqL/AQBBTk1GKAAAAAAAAAAAAA8AAA8AAGQAAABWUDhMDwAAAC8PwAMAB9D/iP4HIqL/AQBBTk1GKAAAAAAA"
        "AAAAAA8AAA8AAGQAAABWUDhMDwAAAC8PwAMABxDR//4HIqL/AQBBTk1GKAAAAAAAAAAAAA8AAA8AAGQAAABWUDhMEAAAAC8PwAMA"
        "B9D//kf/AxHR/wA="
    )
    script = """
    const data = Uint8Array.from(atob('DATA'), c=>c.charCodeAt(0));
    const d = new ImageDecoder({data, type:'image/webp'});
    const results = [];
    for (const frameIndex of [3,0,1,2,3,1]) {
        const {image} = await d.decode({frameIndex});
        results.push([image.timestamp,image.duration]);
        image.close();
    }
    d.close();
    return results;
    """
    assert both(url, script.replace("DATA", encoded)) == [[[0, 100000]] * 6] * 2  # Safari gives a frame no time of its own
