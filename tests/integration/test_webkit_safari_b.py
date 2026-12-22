"""Post-build integration tests for Safari WebKitGTK patches 0117-0123 (encoded images, Display P3 canvas,
HEIC/TIFF decoders & Accept header, media HTTP requests, localized UI strings, hyphenation, MediaCapabilities/WebCodecs).

Each test skips until the installed LDS WebKitGTK prefix's lds-webkit.json lists the corresponding patch feature."""

from __future__ import annotations

import base64
import json
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lds.devicelab import engines
from lds.runtime import webkit
from tests.conftest import webkit_or_fail
from tests.unit.test_devicelab_engines import docs_of, safari_doc

needs_webkit = pytest.mark.usefixtures("webkit_engine")

MAC27 = engines.webkit_device(docs_of(safari_doc()))

PAGE = (
    b"<!doctype html><meta charset=utf-8><title>safari-b</title>"
    b"<body><img id=img><video id=vid muted preload=metadata></video></body>"
)
# Minimal 8x8 uncompressed RGB TIFF (from capture/src/core/collect/deep/pixels.js)
TIFF_B64 = (
    "SUkqAPQAAAAXPr5/Pr5/Pr5/Pr5/Pr5/Pr5/Pr5/Pr5/Fz6+fz6+fz6+fz6+fz6+fz6+fz6+fz6+fxc+vn8+vn8+vn8+vn8+vn8+vn8+vn8+vn8"
    "XPr5/Pr5/Pr5/Pr5/Pr5/Pr5/Pr5/Pr5/Fz6+fz6+fz6+fz6+fz6+fz6+fz6+fz6+fxc+vn8+vn8+vn8+vn8+vn8+vn8+vn8+vn8"
    "XPr5/Pr5/Pr5/Pr5/Pr5/Pr5/Pr5/Pr5/Fz6+fz6+fz6+fz6+fz6+fz6+fz6+fz6+fwgACAAIAEgAAAABAAAASAAAAAEAAABMYXZjNjEuMTkuMTAx"
    "AA4A/gAEAAEAAAAAAAAAAAEEAAEAAAAIAAAAAQEEAAEAAAAIAAAAAgEDAAMAAADQAAAAAwEDAAEAAAAFgAAABgEDAAEAAAACAAAAEQEEAAEAAAAI"
    "AAAAFQEDAAEAAAADAAAAFgEEAAEAAABHAQAAFwEEAAEAAADIAAAAGgEFAAEAAADWAAAAGwEFAAEAAADeAAAAKAEDAAEAAAACAAAAMQECAA4AAADmAAAAAAAAAA=="
)


def needs(feature: str, patch: str) -> None:
    webkit_or_fail()
    if feature not in webkit.features():
        pytest.skip(
            f"LDS WebKitGTK prefix ({webkit.prefix()}) does not list {feature!r} in lds-webkit.json: "
            f"native/webkit {patch} is pending the next build"
        )


def page(url: str, script: str, env: dict | None = None, device: dict | None = None) -> dict:
    out = webkit.run(env or {}, url, action="call_async", script=script, timeout_ms=60000, device=device)
    return json.loads(out["result"])


@pytest.fixture(scope="module")
def server():
    seen: list[tuple[str, dict[str, str]]] = []
    media_body = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            seen.append((self.path, hdrs))
            if self.path == "/probe.png":
                body = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/probe.mp4":
                rng = hdrs.get("range", "")
                if rng.startswith("bytes="):
                    part = rng[6:].split(",")[0]
                    s_str, _, e_str = part.partition("-")
                    start = int(s_str) if s_str else 0
                    end = int(e_str) if e_str else len(media_body) - 1
                    chunk = media_body[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{start + len(chunk) - 1}/{len(media_body)}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(len(media_body)))
                    self.end_headers()
                    self.wfile.write(media_body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(PAGE)))
            self.end_headers()
            self.wfile.write(PAGE)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", seen
    finally:
        srv.shutdown()
        srv.server_close()


@needs_webkit
def test_0117_safari_encoded_png_and_jpeg_containers(server):
    needs("safari_image_encoder", "0117")
    base_url, _ = server
    script = """
      const c = document.createElement('canvas');
      c.width = 33; c.height = 17;
      const g = c.getContext('2d');
      g.fillStyle = '#336699'; g.fillRect(0, 0, 33, 17);
      return JSON.stringify({
        png: c.toDataURL('image/png'),
        jpg_def: c.toDataURL('image/jpeg'),
        jpg_08: c.toDataURL('image/jpeg', 0.8),
        jpg_10: c.toDataURL('image/jpeg', 1.0),
      });
    """
    res = page(f"{base_url}/", script, device=MAC27)
    png = base64.b64decode(res["png"].split(",", 1)[1])
    chunks = []
    pos = 8
    while pos < len(png):
        length = struct.unpack(">I", png[pos : pos + 4])[0]
        ctype = png[pos + 4 : pos + 8].decode("ascii")
        chunks.append((ctype, png[pos + 8 : pos + 8 + length]))
        pos += 12 + length
    names = [n for n, _ in chunks]
    assert names[:3] == ["IHDR", "sRGB", "eXIf"] and "sBIT" not in names and names[-1] == "IEND"
    assert chunks[2][1].startswith(b"MM\x00\x2a")

    def jpeg_markers(data: bytes) -> list[int]:
        out, i = [], 2
        while i + 1 < len(data):
            m = data[i + 1]
            out.append(m)
            if m == 0xDA:
                break
            seg_len = struct.unpack(">H", data[i + 2 : i + 4])[0]
            i += 2 + seg_len
        return out

    jpg_def = base64.b64decode(res["jpg_def"].split(",", 1)[1])
    jpg_08 = base64.b64decode(res["jpg_08"].split(",", 1)[1])
    assert 0xE0 in jpeg_markers(jpg_def) and 0xE1 in jpeg_markers(jpg_def)
    assert 0xE2 not in jpeg_markers(jpg_def)  # no ICC profile for sRGB
    assert 0xED not in jpeg_markers(jpg_def)  # no Photoshop APP13 on default quality
    assert 0xED in jpeg_markers(jpg_08)  # Photoshop APP13 present for explicit quality


@needs_webkit
def test_0118_canvas_display_p3_color_space(server):
    needs("canvas_color_space", "0118")
    base_url, _ = server
    script = """
      const c = document.createElement('canvas'); c.width = 4; c.height = 4;
      const g = c.getContext('2d', { colorSpace: 'display-p3' });
      const attrs = g.getContextAttributes();
      const id = new ImageData(2, 2, { colorSpace: 'display-p3' });
      const gl = document.createElement('canvas').getContext('webgl2');
      return JSON.stringify({
        ctxColorSpace: attrs.colorSpace,
        imageDataColorSpace: id.colorSpace,
        glColorSpace: gl ? gl.drawingBufferColorSpace : null,
      });
    """
    res = page(f"{base_url}/", script, device=MAC27)
    assert res["ctxColorSpace"] == "display-p3"
    assert res["imageDataColorSpace"] == "display-p3"
    assert res["glColorSpace"] == "srgb"


@needs_webkit
def test_0119_extra_image_decoders_and_accept_header(server):
    needs("extra_image_decoders", "0119")
    base_url, seen = server
    seen.clear()
    script = f"""
      const img = document.getElementById('img');
      await new Promise((res, rej) => {{ img.onload = res; img.onerror = rej; img.src = '/probe.png'; }});
      const tiffBlob = await (await fetch('data:image/tiff;base64,{TIFF_B64}')).blob();
      const bmp = await createImageBitmap(tiffBlob);
      return JSON.stringify({{ tiffSize: [bmp.width, bmp.height] }});
    """
    res = page(f"{base_url}/", script, device=MAC27)
    assert res["tiffSize"] == [8, 8]
    png_reqs = [h for path, h in seen if path == "/probe.png"]
    assert png_reqs, "expected /probe.png fetch"
    accept = png_reqs[-1].get("accept", "")
    assert "image/jxl,image/heic,image/heic-sequence," in accept


@needs_webkit
def test_0120_safari_media_http_requests(server):
    needs("safari_media_requests", "0120")
    base_url, seen = server
    seen.clear()
    script = """
      const v = document.getElementById('vid');
      v.src = '/probe.mp4';
      await new Promise((res) => setTimeout(res, 800));
      return JSON.stringify({ readyState: v.readyState });
    """
    page(f"{base_url}/", script, device=MAC27)
    reqs = [h for path, h in seen if path == "/probe.mp4"]
    assert reqs, "expected /probe.mp4 request"
    first = reqs[0]
    assert first.get("accept-encoding") == "identity"
    assert first.get("range") == "bytes=0-1"
    assert "x-playback-session-id" in first and len(first["x-playback-session-id"]) == 36
    assert "icy-metadata" not in first
    assert first.get("connection", "").lower() != "close"


@needs_webkit
def test_0121_russian_ui_validation_strings(server):
    needs("safari_ui_strings", "0121")
    base_url, _ = server
    script = """
      const mk = (h) => { const d = document.createElement('div'); d.innerHTML = h; return d.firstElementChild; };
      return JSON.stringify({
        text: mk('<input required>').validationMessage,
        checkbox: mk('<input type=checkbox required>').validationMessage,
        email: mk('<input type=email value=a>').validationMessage,
        url: mk('<input type=url value=a>').validationMessage,
        range_low: mk('<input type=number min=5 value=1>').validationMessage,
      });
    """
    res = page(f"{base_url}/", script, env={"locale": "ru", "languages": ["ru"]}, device=MAC27)
    assert res["text"] == "Заполните это поле"
    assert res["checkbox"] == "Установите флажок здесь"
    assert res["email"] == "Введите адрес e\u2011mail"
    assert res["url"] == "Введите URL-адрес"
    assert res["range_low"] == "Значение должно быть больше или равно 5"


# word, break points of the first letters of each line in a box of seven monospace characters: Safari 27 on macOS and iOS
HYPHENATED = {
    "en": ("incomprehensibilities", [5, 11, 17]),
    "en-GB": ("incomprehensibilities", [5, 8, 14]),
    "de": ("Geschwindigkeitsbegrenzung", [2, 8, 11, 16, 22]),
    "fr": ("anticonstitutionnellement", [4, 10, 16, 21]),
    "es": ("electroencefalografista", [4, 9, 15, 21]),
    "it": ("precipitevolissimevolmente", [5, 11, 16, 21]),
    "pt": ("inconstitucionalissimamente", [6, 12, 18, 22]),
    "nl": ("aansprakelijkheidsverzekering", [3, 9, 13, 18, 23]),
    "sv": ("realisationsvinstbeskattning", [5, 7, 12, 17, 19, 24]),
    "da": ("arbejdsmarkedsuddannelserne", [2, 7, 10, 16, 22]),
    "fi": ("epäjärjestelmällistyttämättömyydellänsä", [6, 12, 18, 23, 28, 34]),
    "pl": ("konstantynopolitańczykowianeczka", [3, 9, 15, 21, 26]),
    "hu": ("megszentségteleníthetetlenségeskedéseitekért", [3, 8, 13, 18, 23, 28, 33, 38]),
    "hr": ("prijestolonasljednikovičičinima", [6, 12, 17, 23, 29]),
    "ca": ("anticonstitucionalment", [4, 10, 15]),
    "tr": ("muvaffakiyetsizleştiricileştiriveremeyebileceklerimizdenmişsinizcesine", []),
    "bg": ("непротивоконституционствувателствувайте", []),
    "sl": ("starocerkvenoslovanščina", []),
}
# these need every pattern of their dictionary (native/webkit/hyphenation.py)
HYPHENATED_MERGED = {
    "nb": ("menneskerettighetsorganisasjon", [3, 8, 14, 20, 26]),
    "cs": ("nejneobhospodařovávatelnějšími", [5, 10, 16, 20, 26]),
    "ru": ("достопримечательность", [5, 10, 16]),
    "uk": ("дихлордифенілтрихлорметилметан", [6, 10, 16, 22, 27]),
    "el": ("ηλεκτροεγκεφαλογράφημα", [3, 8, 13, 18]),
    "sk": ("najneobhospodarovateľnejšieho", [5, 10, 16, 21, 27]),
}


@needs_webkit
def test_0122_hyphenation_breaks_safari_languages(server):
    needs("safari_hyphenation", "0122")
    want = dict(HYPHENATED)
    if (webkit.prefix() / "share/hyphen/COPYRIGHT.tex-hyphen").exists():  # a prefix built with the merged dictionaries
        want |= HYPHENATED_MERGED
    base_url, _ = server
    script = """
      const words = WORDS;
      const host = document.createElement('div');
      host.style.cssText = 'position:absolute;left:-9999px;top:0;width:calc(7ch + 1px);font:16px monospace;line-height:20px';
      document.body.append(host);
      const out = {};
      for (const [lang, word] of Object.entries(words)) {
        const d = document.createElement('div'); d.lang = lang; d.style.hyphens = 'auto'; d.textContent = word;
        host.append(d);
        const t = d.firstChild, r = document.createRange(), at = [];
        let top = null;
        for (let i = 0; i < word.length; i++) {
          r.setStart(t, i); r.setEnd(t, i + 1);
          const b = r.getBoundingClientRect();
          if (top !== null && b.top > top + 1) at.push(i);
          top = b.top;
        }
        out[lang] = at;
      }
      return JSON.stringify(out);
    """.replace("WORDS", json.dumps({lang: word for lang, (word, _) in want.items()}))
    assert page(f"{base_url}/", script, device=MAC27) == {lang: breaks for lang, (_, breaks) in want.items()}


@needs_webkit
def test_0123_media_capabilities_and_webcodecs_answers(server):
    needs("safari_media_capabilities", "0123")
    base_url, _ = server
    script = """
      const mc = navigator.mediaCapabilities;
      const rec = await mc.encodingInfo({ type: 'record', video: { contentType: 'video/mp4; codecs="avc1.640034"', width: 1280, height: 720, framerate: 30, bitrate: 2_000_000 } });
      const decH264 = await mc.decodingInfo({ type: 'media-source', video: { contentType: 'video/mp4; codecs="avc1.640034"', width: 1280, height: 720, framerate: 30, bitrate: 2_000_000 } });
      const decAv1High = await mc.decodingInfo({ type: 'media-source', video: { contentType: 'video/mp4; codecs="av01.1.16M.08"', width: 1280, height: 720, framerate: 30, bitrate: 2_000_000 } });
      const decAv14k60 = await mc.decodingInfo({ type: 'media-source', video: { contentType: 'video/mp4; codecs="av01.0.16M.08"', width: 3840, height: 2160, framerate: 60, bitrate: 20_000_000 } });
      const wcH264_10 = await VideoDecoder.isConfigSupported({ codec: 'avc1.6E0033', codedWidth: 1280, codedHeight: 720, hardwareAcceleration: 'prefer-hardware' });
      const wcEnc8k = await VideoEncoder.isConfigSupported({ codec: 'avc1.640034', width: 7680, height: 4320, framerate: 60, bitrate: 8_000_000, hardwareAcceleration: 'prefer-hardware' });
      return JSON.stringify({
        rec: [rec.supported, rec.smooth, rec.powerEfficient],
        decH264: [decH264.supported, decH264.smooth, decH264.powerEfficient],
        decAv1High: decAv1High.supported,
        decAv14k60: decAv14k60.supported,
        wcH264_10: wcH264_10.supported,
        wcEnc8k: wcEnc8k.supported,
      });
    """
    res = page(f"{base_url}/", script, device=MAC27)
    assert res["rec"] == [False, False, False]
    assert res["decH264"] == [True, True, True]
    assert res["decAv1High"] is False
    assert res["decAv14k60"] is False
    assert res["wcH264_10"] is False
    assert res["wcEnc8k"] is True


# contentType: decodingInfo's supported, smooth and powerEfficient for 1920x1080 at 30 frames a second, on a Mac
DECODES = {
    'video/webm; codecs="vp8"': (True, True, False),
    'video/webm; codecs="vp09.00.10.08"': (True, True, True),
    'video/mp4; codecs="vp09.00.40.08"': (True, True, True),
    'video/mp4; codecs="avc1.42E01E"': (True, True, True),
    'video/mp4; codecs="av01.0.16M.08"': (True, True, True),
    "video/mp4; codecs=hvc1.1.6.L93.B0": (True, None, True),  # smooth on a Mac, not on an iPhone
    'video/webm; codecs="vp9"': (False,) * 3,  # Safari reads the parameters of the long name only
    'video/webm; codecs="vp09.00.61.08"': (False,) * 3,
    'video/mp4; codecs="vp8"': (False,) * 3,
    'video/mp4; codecs="av01.0.04M.08"': (False,) * 3,  # Level 3.0 and 3.1 end below 1920x1080
    'video/mp4; codecs="av01.0.05M.08"': (False,) * 3,
    'video/webm; codecs="av01.0.16M.08"': (False,) * 3,
}


@needs_webkit
def test_0123_decoding_answers_follow_the_codecs_parameters(server):
    needs("safari_media_capabilities", "0123")
    base_url, _ = server
    script = f"""const out = {{}};
      for (const contentType of {json.dumps(list(DECODES))}) for (const type of ['file', 'media-source']) {{
        const r = await navigator.mediaCapabilities.decodingInfo({{type, video: {{contentType, width: 1920, height: 1080,
          bitrate: 5e6, framerate: 30}}}});
        (out[contentType] ??= []).push([r.supported, r.smooth, r.powerEfficient]);
      }}
      return JSON.stringify(out);"""
    device = MAC27 | {"media_types": MAC27["media_types"] + " video/webm:vp8 video/mp4:vp9 video/mp4:hvc1"}  # not in the fixture
    got = page(f"{base_url}/", script, device=device)
    for name, (supported, smooth, efficient) in DECODES.items():
        for answer in got[name]:
            assert (answer[0], answer[2]) == (supported, efficient) and answer[1] in (True, False), (name, answer)
            assert smooth is None or answer[1] is smooth, (name, answer)
