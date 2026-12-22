"""WebCodecs in a Safari session on WebKitGTK."""

import pytest

from lds.runtime import webkit
from tests.integration import test_webkit_safari_apis
from tests.integration.test_webkit_safari_apis import needs, needs_webkit, page
from tests.integration.test_webkit_safari_platform import identity

url = test_webkit_safari_apis.url
pytestmark = [needs_webkit, pytest.mark.skipif(webkit.MAC, reason="GStreamer port")]


@pytest.fixture(params=["mac", "iphone"])
def device(request):
    needs("safari_webcodecs", "0200")
    return identity(request.param)


def test_audio_support_and_configure(url, device):
    script = """
    const out = {};
    for (const codec of ["mp3", "flac", "vorbis"]) {
        const cfg = {codec, sampleRate:48000, numberOfChannels:1, bitrate:96000};
        const supported = (await AudioEncoder.isConfigSupported(cfg)).supported;
        const decode = (await AudioDecoder.isConfigSupported(cfg)).supported;
        const failure = await new Promise(resolve => {
            const enc = new AudioEncoder({output(){}, error(e){resolve([e.name,e.message,enc.state])}});
            enc.configure(cfg);
            enc.flush().then(() => resolve("success"), () => {});
        });
        out[codec] = [supported, decode, failure];
    }
    return JSON.stringify(out);
    """
    result = page(url, script, device=device)
    for codec, label in (("flac", "FLAC"), ("mp3", "MP3"), ("vorbis", "Vorbis")):
        message = f"AudioEncoder initialization failed with error: {label} encoding is not supported"
        assert result[codec] == [False, codec == "mp3", ["NotSupportedError", message, "closed"]]
