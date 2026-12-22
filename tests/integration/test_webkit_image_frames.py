"""Frame metadata, lifetime and decode promises on the page and in a worker."""

import pytest

from tests.integration.test_webkit_safari_apis import needs, page, url  # noqa: F401
from tests.integration.test_webkit_safari_gpu import BOTH

pytestmark = pytest.mark.usefixtures("webkit_engine")
DEVICE = {"safari27": "mac", "safari_platform": "mac", "image_decoders": "heif,tiff"}


def both(url, script):
    needs("safari_image_decoder", "0170")
    return page(url, "async function run() {" + script + "}" + BOTH, device=DEVICE)


def test_image_decoder_reentrant_settlement(url):  # noqa: F811
    script = """
    const data = Uint8Array.from(atob('R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=='), c=>c.charCodeAt(0));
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
        d.close();
    }
    return results;
    """
    closed = ["frame", "AbortError", "InvalidStateError"]
    assert both(url, script) == [[closed, ["frame", "AbortError", "frame"], closed]] * 2
