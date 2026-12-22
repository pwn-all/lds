"""How a connection of Safari's profiles negotiates: the names and places of media sections, the numbers of header
extensions, the negotiationneeded events, rollback and stop(). libwebrtc is Safari's engine and Chromium's; the same
expectations are checked on both."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.conftest import NATIVE_CHROME, chromium_or_skip
from tests.integration.test_webkit_rtc_identity import run

HELPERS = r"""
const out = [], sleep = ms => new Promise(r => setTimeout(r, ms)), video = 'video', audio = 'audio';
const a = new RTCPeerConnection(), b = new RTCPeerConnection();
a.onicecandidate = e => b.addIceCandidate(e.candidate || undefined).catch(() => {});
b.onicecandidate = e => a.addIceCandidate(e.candidate || undefined).catch(() => {});
// "0a 1v 2d": the name and the kind of each section, "0-" for a refused one
const names = d => d.sdp.split(/^m=/m).slice(1).map(s =>
    s.match(/^a=mid:(.+?)\r?$/m)[1] + (/^\w+ 0 /.test(s) && !/a=bundle-only/.test(s) ? '-' : /^app/.test(s) ? 'd' : s[0])).join(' ');
const offer = async p => { const o = await p.createOffer(); out.push(names(o)); return o };
const answer = async (p, q) => {
    await q.setRemoteDescription(p.localDescription); await q.setLocalDescription();
    await p.setRemoteDescription(q.localDescription);
};
const call = async (p, q) => { await p.setLocalDescription(); await answer(p, q); out.push(names(p.localDescription)) };
const own = p => p.getTransceivers().map(t => t.mid);
// the number of each header extension of each section, in the order of the lines
const extensions = d => d.sdp.split(/^m=/m).slice(1).map(s =>
    [...s.matchAll(/^a=extmap:(\S+) (\S+?)\r?$/gm)].map(m => m[1] + ' ' + m[2].match(/[a-z:-]+(?=(-\d+)*$)/)[0].split(':').pop()));
"""


@pytest.fixture(scope="module")
def page():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<!doctype html><body>negotiation")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()


@pytest.fixture(params=[pytest.param("chromium", marks=pytest.mark.chromium), "webkit"])
def ask(request, page):
    if request.param == "webkit":
        request.getfixturevalue("webkit_engine")
        return lambda script: run(page, HELPERS + script + "\na.close(); b.close(); return JSON.stringify(out);")
    chromium_or_skip()
    from playwright.sync_api import sync_playwright

    def chromium(script):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=NATIVE_CHROME)
            tab = browser.new_page()
            tab.goto(page)
            got = tab.evaluate(f"async () => {{{HELPERS}{script}\na.close(); b.close(); return JSON.stringify(out)}}")
            browser.close()
            return json.loads(got)

    return chromium


NAMES = {
    # an offer nobody applied uses its names up, applied sections keep theirs
    "repeated": (
        "a.addTransceiver(audio); a.createDataChannel('d'); await offer(a); await offer(a);"
        "await a.setLocalDescription(await offer(a)); await offer(a); a.addTransceiver(video); await offer(a); await offer(a);",
        ["0a 1d", "2a 3d", "4a 5d", "4a 5d", "4a 5d 6v", "4a 5d 7v"],
    ),
    # what is not applied yet stands in the order of creation, data last
    "grown": (
        "a.addTransceiver(audio); await offer(a); a.addTransceiver(video); await offer(a); a.createDataChannel('d');"
        "await offer(a); a.addTransceiver(audio); await offer(a); await call(a, b);",
        ["0a", "1a 2v", "3a 4v 5d", "6a 7v 8a 9d", "6a 7v 8a 9d"],
    ),
    "data first": (
        "a.createDataChannel('d'); await offer(a); a.addTransceiver(audio); await offer(a); await call(a, b); await call(a, b);",
        ["0d", "1a 2d", "1a 2d", "1a 2d"],
    ),
    "data later": (
        "a.addTransceiver(audio); await call(a, b); a.createDataChannel('d'); await offer(a); await call(a, b);"
        "a.addTransceiver(video); await call(a, b); b.addTransceiver(audio); await call(b, a); await offer(a);",
        ["0a", "0a 1d", "0a 1d", "0a 1d 2v", "0a 1d 2v 3a", "0a 1d 2v 3a"],
    ),
    # an offer made earlier than the last one is applied
    "earlier": (
        "a.addTransceiver(audio); await offer(a); a.addTransceiver(video); a.createDataChannel('d');"
        "const o = await offer(a); await offer(a); await a.setLocalDescription(o); await answer(a, b); out.push(own(a));"
        "await offer(a);",
        ["0a", "1a 2v 3d", "4a 5v 6d", ["1", "2"], "1a 2v 3d"],
    ),
    # a section of an offer taken back has no name any more
    "taken back": (
        "a.addTransceiver(audio); await call(a, b); a.addTransceiver(video); await a.setLocalDescription(await offer(a));"
        "out.push(own(a)); await a.setLocalDescription({type: 'rollback'}); out.push(own(a)); await offer(a); await call(a, b);",
        ["0a", "0a 1v", ["0", "1"], ["0", None], "0a 2v", "0a 2v"],
    ),
    # the transceivers made for a peer's offer leave with it
    "peer's taken back": (
        "a.addTransceiver(audio); a.addTransceiver(video); await a.setLocalDescription();"
        "await b.setRemoteDescription(a.localDescription); out.push(own(b));"
        "await b.setRemoteDescription({type: 'rollback'}); out.push(own(b)); b.addTransceiver(video); await offer(b);",
        [["0", "1"], [], "2v"],
    ),
}


@pytest.mark.parametrize("name", NAMES)
def test_names_and_places_of_sections(ask, name):
    script, expected = NAMES[name]
    assert ask(script) == expected


TWCC = "draft-holmer-rmcat-transport-wide-cc-extensions"
A = ["ssrc-audio-level", "abs-send-time", TWCC, "mid"]
V = [
    "toffset",
    "abs-send-time",
    "video-orientation",
    TWCC,
    "playout-delay",
    "video-content-type",
    "video-timing",
    "color-space",
    "mid",
    "rtp-stream-id",
    "repaired-rtp-stream-id",
]


def numbered(numbers, names):
    return [f"{n} {name}" for n, name in zip(numbers.split(), names, strict=True)]


EXTENSIONS = {
    "video": ("a.addTransceiver(video);", ["1 2 3 4 5 6 7 8 9 10 11"]),
    "audio": ("a.addTransceiver(audio);", ["1 2 3 4"]),
    "audio, video": ("a.addTransceiver(audio); a.addTransceiver(video);", ["1 2 3 4", "14 2 13 3 5 6 7 8 4 10 11"]),
    # the first section has its own numbers, the next ones take what is free from the top
    "video, audio": ("a.addTransceiver(video); a.addTransceiver(audio);", ["1 2 3 4 5 6 7 8 9 10 11", "14 2 4 9"]),
    "audio after video": (
        "a.addTransceiver(video); await a.setLocalDescription(); a.addTransceiver(audio);",
        ["1 2 3 4 5 6 7 8 9 10 11", "14 2 4 9"],
    ),
}


@pytest.mark.parametrize("name", EXTENSIONS)
def test_numbers_of_header_extensions(ask, name):
    script, numbers = EXTENSIONS[name]
    kinds = [A if len(line.split()) == 4 else V for line in numbers]
    got = ask(script + "out.push(extensions(await a.createOffer()));")[0]
    assert got == [numbered(line, kind) for line, kind in zip(numbers, kinds, strict=True)]


def test_numbers_of_the_peer_stay(ask):
    """A side that answered goes on with its peer's numbers, and gives a new section the ones still free."""
    script = r"""
a.addTransceiver(audio);
const sdp = (await a.createOffer()).sdp.replace(/a=extmap:1 /, 'a=extmap:5 ').replace(/a=extmap:4 /, 'a=extmap:7 ')
    .replace(/a=extmap:2 .*\r\n/, '');
await b.setRemoteDescription({type: 'offer', sdp}); await b.setLocalDescription();
out.push(extensions(b.localDescription)); b.addTransceiver(video); out.push(extensions(await b.createOffer()));
"""
    negotiated = ["5 ssrc-audio-level", f"3 {TWCC}", "7 mid"]
    added = numbered("1 2 14 3 13 6 12 8 7 10 11", V)
    got = ask(script)
    assert [sorted(got[0][0]), sorted(got[1][0])] == [sorted(negotiated)] * 2
    assert got[1][1] == added


EVENTS = r"""
a.onnegotiationneeded = () => out.push('a ' + a.signalingState);
b.onnegotiationneeded = () => out.push('b ' + b.signalingState);
const go = async (p, q) => { await p.setLocalDescription(); await answer(p, q); await sleep(80); out.push('called') };
const step = async (name, f) => { out.push(name); await f(); await sleep(80) };
"""
NEEDED = {
    # one event for one change, none for what the description already has
    "caller": (
        """
await step('add', () => a.addTransceiver(audio)); await step('add', () => a.addTransceiver(video)); await go(a, b);
await step('data', () => a.createDataChannel('x')); await step('data', () => a.createDataChannel('y')); await go(a, b);
await step('data', () => a.createDataChannel('z'));
await step('direction', () => a.getTransceivers()[0].direction = 'recvonly'); await go(a, b);
await step('same', () => a.getTransceivers()[0].direction = 'recvonly');""",
        "add|a stable|add|called|data|a stable|data|called|data|direction|a stable|called|same",
    ),
    "callee": (
        """
a.addTransceiver(audio); a.createDataChannel('d'); await sleep(80); await go(a, b);
await step('add', () => b.addTransceiver(audio)); await go(b, a);
await step('direction', () => b.getTransceivers()[0].direction = 'inactive');
await step('data', () => b.createDataChannel('e')); await go(b, a);""",
        "a stable|called|add|b stable|called|direction|b stable|data|called",
    ),
    # what the answer left open is asked for again
    "left open": (
        """
a.addTransceiver(audio); await sleep(80);
await step('add', () => b.addTransceiver(video)); await go(a, b); await go(b, a);
await step('restart', () => a.restartIce()); await go(a, b);""",
        "a stable|add|b stable|b stable|called|called|restart|a stable|called",
    ),
    # nothing is asked for while an offer waits
    "waiting": (
        """
a.addTransceiver(audio); await sleep(80); await a.setLocalDescription();
await step('add', () => a.addTransceiver(video)); await step('answer', () => answer(a, b));""",
        "a stable|add|answer|a stable",
    ),
    "empty": ("await step('wait', () => sleep(100));", "wait"),
}


@pytest.mark.parametrize("name", NEEDED)
def test_negotiationneeded(ask, name):
    script, expected = NEEDED[name]
    assert ask(EVENTS + script) == expected.split("|")


STOP = r"""
const t = a.addTransceiver(audio); a.addTransceiver(video); await call(a, b);
t.stop(); out.push([t.direction, t.currentDirection, a.getTransceivers().length]);
await call(a, b); out.push([t.mid, t.direction, t.currentDirection, a.getTransceivers().length, b.getTransceivers().length]);
"""


def test_a_stopped_transceiver_leaves_with_the_next_call(ask):
    got = ask(STOP)
    assert got[0] == "0a 1v" and got[1] == ["stopped", got[1][1], 2]
    assert got[3] == [None, "stopped", "stopped", 1, got[3][4]]


def test_a_page_may_use_a_connection_while_it_applies_a_description(ask):
    """Descriptions are applied, and addresses gathered, off the main thread; what the page does meanwhile waits for
    neither."""
    script = """
const busy = async n => {
    const p = new RTCPeerConnection(), q = new RTCPeerConnection();
    p.onicecandidate = e => q.addIceCandidate(e.candidate || undefined).catch(() => {});
    q.onicecandidate = e => p.addIceCandidate(e.candidate || undefined).catch(() => {});
    p.addTransceiver(audio); p.createDataChannel('0');
    const touch = x => { for (let i = 0; i < 10; ++i) { x.createDataChannel('t' + i); x.getTransceivers(); x.currentLocalDescription } };
    const offered = p.setLocalDescription(); touch(p); await offered;
    await q.setRemoteDescription(p.localDescription);
    const answered = q.setLocalDescription(); touch(q); await sleep(n); touch(q); await answered;
    await p.setRemoteDescription(q.localDescription); touch(p);
    for (let i = 0; i < 100 && p.connectionState !== 'connected'; ++i) await sleep(50);
    out.push(p.connectionState); p.close(); q.close();
};
for (let n = 0; n < 6; ++n) await busy(n);
"""
    assert ask(script) == ["connected"] * 6
