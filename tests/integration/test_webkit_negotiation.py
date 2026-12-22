"""How a connection of Safari's profiles negotiates: the names and places of media sections, the numbers of header
extensions, the negotiationneeded events, rollback and stop(). libwebrtc is Safari's engine and Chromium's; the same
expectations are checked on both."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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
    # what a call settled at once is not asked for after it
    "at once": ("a.addTransceiver(audio); await go(a, b); a.addTransceiver(video); await go(a, b);", "called|called"),
    "empty": ("await step('wait', () => sleep(100));", "wait"),
}


@pytest.mark.parametrize("name", NEEDED)
def test_negotiationneeded(ask, name):
    script, expected = NEEDED[name]
    assert ask(EVENTS + script) == expected.split("|")


SECTIONS = r"""
const state = p => p.getTransceivers().map(t => `${t.mid} ${t.direction} ${t.currentDirection}`).join(', ');
const both = () => out.push('a: ' + state(a) + ' | b: ' + state(b));
const connected = async p => { for (let i = 0; i < 160 && !/connected|failed/.test(p.connectionState); ++i) await sleep(50); return p.connectionState };
const vtrack = () => {
    const c = document.createElement('canvas'), x = c.getContext('2d'); c.width = c.height = 64;
    setInterval(() => { x.fillStyle = `rgb(${Date.now() % 255}, 9, 9)`; x.fillRect(0, 0, 64, 64) }, 50);
    return c.captureStream().getVideoTracks()[0];
};
const atrack = () => new AudioContext().createMediaStreamDestination().stream.getAudioTracks()[0];
const watch = (name, c) => { for (const e of ['open', 'closing', 'close', 'error'])
    c.addEventListener(e, x => out.push([name, e, x.error && x.error.name + ' ' + x.error.errorDetail + ' ' + x.error.message].filter(Boolean).join(' '))) };
// a section without what differs between two calls: the line, the ways, the role, what is left of the rest
const section = (d, i) => {
    const s = d.sdp.split(/^m=/m)[i + 1];
    return [s.match(/^\w+ \d+/)[0], (s.match(/^a=(sendrecv|sendonly|recvonly|inactive)/m) || [])[1], s.match(/^a=setup:(\w+)/m)[1],
        /^a=msid/m.test(s) && 'msid', /^a=ssrc/m.test(s) && 'ssrc', /^a=extmap/m.test(s) && 'extmap', /^a=rtpmap/m.test(s) && 'rtpmap',
        /^a=sctp-port/m.test(s) && 'sctp'].filter(Boolean).join(' ');
};
const group = d => (d.sdp.match(/^a=group:(.*?)\r?$/m) || [, 'none'])[1];
// the same description with its i-th section refused
const refuse = (d, i) => {
    const s = d.sdp.split(/^(?=m=)/m), mid = s[i + 1].match(/a=mid:(\S+)/)[1];
    s[i + 1] = s[i + 1].replace(/^m=(\w+) \d+/, 'm=$1 0');
    s[0] = s[0].replace(/^a=group:BUNDLE.*$/m, l => l.split(' ').filter(x => x !== mid).join(' '));
    return { type: d.type, sdp: s.join('') };
};
"""
REFUSED = {
    # a stopped section stays, refused, and the next new transceiver of any kind takes its place under a new name
    "stopped": (
        """
a.addTrack(atrack()); a.addTrack(vtrack()); b.addTrack(atrack()); b.addTrack(vtrack()); await call(a, b); await connected(a);
a.getTransceivers()[0].stop(); both(); await a.setLocalDescription(); out.push(section(a.localDescription, 0), group(a.localDescription));
await b.setRemoteDescription(a.localDescription); both(); await b.setLocalDescription(); out.push(section(b.localDescription, 0)); both();
await a.setRemoteDescription(b.localDescription); both(); out.push(section(await offer(a), 0), section(await offer(b), 0));
await call(b, a); out.push(section(a.localDescription, 0));
a.addTransceiver(video); await call(a, b); out.push(group(a.localDescription)); both(); out.push(await connected(a), await connected(b));""",
        [
            "0a 1v",
            "a: 0 stopped sendrecv, 1 sendrecv sendrecv | b: 0 sendrecv sendrecv, 1 sendrecv sendrecv",
            "audio 0 inactive actpass extmap rtpmap",
            "BUNDLE 1",
            "a: 0 stopped sendrecv, 1 sendrecv sendrecv | b: 0 stopped stopped, 1 sendrecv sendrecv",
            "audio 0 inactive active extmap rtpmap",
            "a: 0 stopped sendrecv, 1 sendrecv sendrecv | b: 1 sendrecv sendrecv",
            "a: 1 sendrecv sendrecv | b: 1 sendrecv sendrecv",
            "0- 1v",
            "0- 1v",
            "audio 0 inactive actpass rtpmap",
            "audio 0 inactive actpass rtpmap",
            "0- 1v",
            "audio 0 inactive active rtpmap",
            "2v 1v",
            "BUNDLE 2 1",
            "a: 1 sendrecv sendrecv, 2 sendrecv sendonly | b: 1 sendrecv sendrecv, 2 recvonly recvonly",
            "connected",
            "connected",
        ],
    ),
    # the data goes on when nothing else does
    "only data left": (
        """
a.addTrack(atrack()); a.addTrack(vtrack()); const c = a.createDataChannel('c'); b.ondatachannel = e => e.channel.onmessage = m => out.push(m.data);
await call(a, b); await connected(a); for (const t of a.getTransceivers()) t.stop(); await call(a, b); both();
while (c.readyState !== 'open') await sleep(20);
c.send('still here'); await sleep(200); out.push(group(a.localDescription), a.connectionState);
a.addTransceiver(video); await call(a, b); both(); out.push(await connected(a));""",
        [
            "0a 1v 2d",
            "0- 1- 2d",
            "a:  | b: ",
            "still here",
            "BUNDLE 2",
            "connected",
            "3v 1- 2d",
            "a: 3 sendrecv sendonly | b: 3 recvonly recvonly",
            "connected",
        ],
    ),
    # what was stopped before it had a section never gets one, and stays in the list
    "never offered": (
        "const t = a.addTransceiver(audio); t.stop(); a.addTransceiver(video); await call(a, b); both(); await offer(a);",
        ["0v", "a: null stopped null, 0 sendrecv sendonly | b: 0 recvonly recvonly", "0v"],
    ),
    # an offer made before keeps the section; the next one refuses it
    "stopped after the offer": (
        """
const t = a.addTransceiver(audio); a.addTransceiver(video); const o = await offer(a); t.stop(); await a.setLocalDescription(o); await answer(a, b);
both(); await call(a, b); both();""",
        [
            "0a 1v",
            "a: 0 stopped sendonly, 1 sendrecv sendonly | b: 0 recvonly recvonly, 1 recvonly recvonly",
            "0- 1v",
            "a: 1 sendrecv sendonly | b: 1 recvonly recvonly",
        ],
    ),
    # the side that answers cannot refuse with stop(): it answers without a way, and refuses in its next offer
    "stopped by the callee": (
        """
a.addTrack(atrack()); a.addTrack(vtrack()); await a.setLocalDescription(); await b.setRemoteDescription(a.localDescription);
b.getTransceivers()[0].stop(); await b.setLocalDescription(); out.push(section(b.localDescription, 0), group(b.localDescription));
await a.setRemoteDescription(b.localDescription); both(); await call(b, a); both();""",
        [
            "audio 9 inactive active extmap rtpmap",
            "BUNDLE 0 1",
            "a: 0 sendrecv inactive, 1 sendrecv sendonly | b: 0 stopped inactive, 1 recvonly recvonly",
            "0- 1v",
            "a: 1 sendrecv sendonly | b: 1 recvonly recvonly",
        ],
    ),
    "taken back": (
        """
a.addTrack(atrack()); a.addTrack(vtrack()); await call(a, b); a.getTransceivers()[1].stop(); await a.setLocalDescription();
await a.setLocalDescription({type: 'rollback'}); both(); await call(a, b); both();""",
        [
            "0a 1v",
            "a: 0 sendrecv sendonly, 1 stopped sendonly | b: 0 recvonly recvonly, 1 recvonly recvonly",
            "0a 1-",
            "a: 0 sendrecv sendonly | b: 0 recvonly recvonly",
        ],
    ),
    "without a common codec": (
        r"""
a.addTrack(atrack()); a.addTrack(vtrack()); await a.setLocalDescription();
const other = a.localDescription.sdp.replace(/a=rtpmap:(\d+) (?!rtx)(\w+)\/90000/g, 'a=rtpmap:$1 X$2/90000');
await b.setRemoteDescription({type: 'offer', sdp: other}); await b.setLocalDescription();
out.push(section(b.localDescription, 1), group(b.localDescription)); await a.setRemoteDescription(b.localDescription); both();
out.push(section(await offer(b), 1), section(await offer(a), 1));""",
        [
            "video 0 recvonly active extmap",
            "BUNDLE 0",
            "a: 0 sendrecv sendonly | b: 0 recvonly recvonly",
            "0a 1-",
            "0a 1-",
            "video 0 inactive actpass rtpmap",
            "video 0 inactive actpass rtpmap",
        ],
    ),
    # removing a track is a change of direction; the next track of the kind gets a transceiver of its own
    "removed track": (
        """
const s = a.addTrack(atrack()); await call(a, b); a.removeTrack(s); both(); out.push(s.track); await call(a, b); both();
out.push(a.addTrack(atrack()) === s); both(); await call(a, b);""",
        [
            "0a",
            "a: 0 recvonly sendonly | b: 0 recvonly recvonly",
            None,
            "0a",
            "a: 0 recvonly inactive | b: 0 recvonly inactive",
            False,
            "a: 0 recvonly inactive, null sendrecv null | b: 0 recvonly inactive",
            "0a 1a",
        ],
    ),
    # a transceiver that addTrack() took outlives the offer it was made for
    "taken over": (
        """
b.addTransceiver(audio); a.addTransceiver(video); a.addTransceiver(audio); await a.setLocalDescription(); await b.setRemoteDescription(a.localDescription);
b.addTrack(vtrack()); await b.setRemoteDescription({type: 'rollback'}); both(); await offer(b);
await b.setRemoteDescription(a.localDescription); await b.setLocalDescription(); both();""",
        [
            "a: 0 sendrecv null, 1 sendrecv null | b: null sendrecv null, null sendrecv null",
            "2a 3v",
            "a: 0 sendrecv null, 1 sendrecv null | b: null sendrecv null, 0 sendrecv sendrecv, 1 recvonly recvonly",
        ],
    ),
    "a section of the peer without its fingerprint": (
        r"""
a.addTrack(atrack()); await a.setLocalDescription();
await b.setRemoteDescription({type: 'offer', sdp: a.localDescription.sdp.replace(/a=fingerprint.*\r\n/g, '')}).catch(e => out.push(e.name));
await b.setRemoteDescription({type: 'offer', sdp: a.localDescription.sdp.replace(/(a=fingerprint:sha-256 )../g, (m, x) => x + (m.endsWith('00') ? '11' : '00'))});
await b.setLocalDescription(); await a.setRemoteDescription(b.localDescription); out.push(await connected(b));""",
        ["InvalidAccessError", "failed"],
    ),
}


@pytest.mark.parametrize("name", REFUSED)
def test_refused_sections(ask, name):
    script, expected = REFUSED[name]
    assert ask(SECTIONS + script) == expected


CHANNELS = {
    # refusing the section of the data ends its channels; the next channel opens it again
    "refused": (
        """
const c = a.createDataChannel('c'); watch('c', c); a.addTrack(atrack()); await a.setLocalDescription();
await b.setRemoteDescription(a.localDescription); const n = await b.createAnswer(); await b.setLocalDescription(n);
await a.setRemoteDescription(refuse(n, 1)); await sleep(200); out.push(c.readyState, a.sctp); out.push(section(await offer(a), 1));
a.createDataChannel('d'); const o = await offer(a); out.push(section(o, 1), group(o));""",
        [
            "c closing",
            "c error OperationError data-channel-failure Rejected data channel transport with mid=1",
            "c close",
            "closed",
            None,
            "0a 1-",
            "application 0 actpass sctp",
            "0a 1d",
            "application 9 actpass sctp",
            "BUNDLE 0 1",
        ],
    ),
    # a channel closed before it opened needs no section
    "closed early": (
        """
const c = a.createDataChannel('c'); watch('c', c); c.close(); out.push(c.readyState); await sleep(100); out.push(c.readyState);
a.addTransceiver(audio); await call(a, b); await connected(a);""",
        ["closing", "c close", "closed", "0a"],
    ),
    "closed after the offer": (
        """
b.ondatachannel = () => out.push('channel'); const c = a.createDataChannel('c'); watch('c', c); await a.setLocalDescription();
c.close(); await sleep(100); out.push(c.readyState); await answer(a, b); await connected(a); await sleep(400); await offer(a);""",
        ["c close", "closed", "0d"],
    ),
}


@pytest.mark.parametrize("name", CHANNELS)
def test_ended_channels(ask, name):
    script, expected = CHANNELS[name]
    assert ask(SECTIONS + script) == expected


PREFERENCES = r"""
const lists = {}; for (const k of [audio, video]) lists[k] = RTCRtpSender.getCapabilities(k).codecs;
const pick = (k, ...l) => l.flatMap(n => lists[k].filter(c => c.mimeType.split('/')[1] === n));
const names = d => { const s = d.sdp.split(/^m=/m)[1]; return [...new Set(s.split(/\r?\n/)[0].split(' ').slice(3).map(n => s.match(new RegExp('a=rtpmap:' + n + ' ([^/]+)'))[1]))].join(' ') };
for (const [k, ...l] of [[video, 'VP8'], [video, 'rtx', 'VP8'], [video, 'ulpfec', 'VP8', 'red', 'rtx'], [video, 'VP9', 'VP8', 'ulpfec'],
    [audio, 'red', 'opus'], [audio, 'telephone-event', 'opus'], [audio, 'PCMA', 'CN', 'PCMU'], [video, 'rtx'], [audio, 'CN']]) {
    const p = new RTCPeerConnection(), t = p.addTransceiver(k), all = names(await p.createOffer());
    try { t.setCodecPreferences(pick(k, ...l)); out.push(names(await p.createOffer())) } catch (e) { out.push(e.name) }
    t.setCodecPreferences([]); out.push(names(await p.createOffer()) === all); p.close();
}
"""


def test_codec_preferences_are_the_whole_list(ask):
    """Retransmission, redundancy and tones are in an offer only if the page listed them, where it listed them."""
    got = ask("{" + PREFERENCES + "}")
    assert got[1::2] == [True] * 9
    assert got[::2] == [
        "VP8",
        "VP8 rtx",
        "ulpfec VP8 rtx red",
        "VP9 VP8 ulpfec",
        "red opus",
        "telephone-event opus",
        "PCMA CN PCMU",
        "InvalidModificationError",
        "InvalidModificationError",
    ]


SWITCH = r"""
const codecs = RTCRtpReceiver.getCapabilities(video).codecs, pick = (...l) => l.flatMap(n => codecs.filter(c => c.mimeType === 'video/' + n));
const canvas = document.createElement('canvas'), g = canvas.getContext('2d'); let n = 0; canvas.width = 320; canvas.height = 240;
const timer = setInterval(() => { g.fillStyle = `rgb(${n * 7 % 256},0,0)`; g.fillRect(0, 0, 320, 240); g.fillStyle = '#fff'; g.fillRect(n++ % 300, 20, 20, 20) }, 40);
a.addTrack(canvas.captureStream(25).getVideoTracks()[0]);
const shown = document.createElement('video'); shown.muted = true; document.body.append(shown); b.ontrack = e => { shown.srcObject = new MediaStream([e.track]); shown.play().catch(() => {}) };
const stats = async (p, type) => { const r = await p.getStats(); for (const s of r.values()) if (s.type === type && s.kind === video) return {codec: r.get(s.codecId)?.mimeType, ssrc: s.ssrc, lost: s.packetsLost, frames: s.framesDecoded}; return {} };
const over = async (what, first) => { let sent, got; for (let i = 0; i < 100; ++i) { sent = await stats(a, 'outbound-rtp'); got = await stats(b, 'inbound-rtp'); if (sent.codec === 'video/' + what && got.codec === sent.codec) break; await sleep(50) }
    const {frames} = got; for (let i = 0; i < 100 && got.frames < frames + 10; ++i) { await sleep(50); got = await stats(b, 'inbound-rtp') }
    out.push([sent.codec, got.codec, got.frames >= frames + 10, got.lost, first === undefined || sent.ssrc === first && got.ssrc === first]); return sent.ssrc };
const again = async (p, q) => { await p.setLocalDescription(); await answer(p, q) };
await again(a, b); for (let i = 0; i < 100 && a.connectionState !== 'connected'; ++i) await sleep(50); for (let i = 0; i < 100 && !(await stats(b, 'inbound-rtp')).frames; ++i) await sleep(50);
const start = await stats(a, 'outbound-rtp'), first = await over(start.codec.slice(6)), ta = a.getTransceivers()[0], tb = b.getTransceivers()[0];
tb.setCodecPreferences(pick('VP8', 'rtx')); await again(b, a); await over('VP8', first);
tb.setCodecPreferences([]); ta.setCodecPreferences(pick('VP9', 'H264', 'rtx')); await again(a, b); await over('VP9', first);
ta.setCodecPreferences(pick('H264', 'VP9', 'rtx')); await again(a, b); await over('H264', first); await again(a, b); await over('H264', first);
clearInterval(timer);
"""


def test_the_encoder_follows_a_later_description(ask):
    """A codec that a later description puts first, or leaves alone, is sent from then on, in the same stream."""
    first, *later = ask(SWITCH)
    assert first[0] == first[1] and first[2:] == [True, 0, True]
    assert later == [[f"video/{c}", f"video/{c}", True, 0, True] for c in ("VP8", "VP9", "H264", "H264")]


REFUSED_FIRST = r"""
const tone = () => new AudioContext().createMediaStreamDestination().stream.getAudioTracks()[0];
a.addTransceiver(video); a.addTrack(tone()); const o = await a.createOffer(), track = tone(); b.addTrack(track);
const sdp = o.sdp.replace('BUNDLE 0 1', 'BUNDLE 1').replace(/^m=video 9([^]*?)a=sendrecv/m, 'm=video 0$1a=inactive');
await b.setRemoteDescription({type: 'offer', sdp}); await b.setLocalDescription(); out.push(names(b.localDescription));
out.push(b.getTransceivers().filter(t => t.sender.track).map(t => [t.mid, t.currentDirection, t.sender.track === track]));
"""


def test_a_track_finds_its_section_after_a_refused_one(ask):
    assert ask(REFUSED_FIRST) == ["0- 1a", [["1", "sendrecv", True]]]


APART = r"""
const strip = d => ({type: d.type, sdp: d.sdp.replace(/a=group:BUNDLE.*\r\n/, '')});
const canvas = document.createElement('canvas'), g = canvas.getContext('2d'); let n = 0; canvas.width = 160; canvas.height = 120;
const timer = setInterval(() => { g.fillStyle = `rgb(${n++ * 7 % 256},0,0)`; g.fillRect(0, 0, 160, 120) }, 40), track = () => canvas.captureStream(25).getVideoTracks()[0];
a.addTrack(track()); a.addTransceiver(video, {direction: 'recvonly'}); b.addTrack(track()); b.addTrack(track());
await a.setLocalDescription(); await b.setRemoteDescription(strip(a.localDescription)); await b.setLocalDescription(); await a.setRemoteDescription(strip(b.localDescription));
const read = async p => { const all = [...(await p.getStats()).values()]; return [all.filter(s => s.type === 'transport' && s.dtlsState === 'connected').length,
    ...['inbound-rtp', 'outbound-rtp'].map(type => all.filter(s => s.type === type && (s.framesDecoded ?? s.framesEncoded) > 5).map(s => s.mid).sort().join('')),
    new Set(all.filter(s => /^(in|out)bound-rtp$/.test(s.type)).map(s => s.transportId)).size] };
let last; for (let i = 0; i < 200; ++i) { last = [await read(a), await read(b)]; if (last[0][1] === '01' && last[1][1] === '0') break; await sleep(50) }
clearInterval(timer); out.push(...last);
"""


def test_sections_without_a_group_have_transports_of_their_own(ask):
    """An answer without the offer's BUNDLE group: each section is received over its own connection, at both ends."""
    assert ask(APART) == [[2, "01", "0", 2], [2, "0", "01", 2]]


FORWARD_ERROR_CORRECTION = r"""
// each format's name; FlexFEC with the lines it has
const lines = d => { const s = d.sdp.split(/^m=/m)[1].split(/\r?\n/), at = s[0].split(' ').slice(3), of = (k, n) => s.filter(l => l.startsWith(`a=${k}:${n} `)).map(l => l.split(' ').slice(1).join(' '));
    const n = at.find(n => of('rtpmap', n)[0] === 'flexfec-03/90000'); return n ? [s.find(l => /^a=(send|recv|inact)/.test(l)).slice(2), ...of('rtcp-fb', n), ...of('fmtp', n)] : null };
const all = RTCRtpReceiver.getCapabilities(video).codecs, fec = all.filter(c => /flexfec/.test(c.mimeType)), vp8 = all.filter(c => /VP8/.test(c.mimeType));
out.push(fec.map(c => [c.mimeType, c.clockRate, c.sdpFmtpLine]), RTCRtpSender.getCapabilities(video).codecs.some(c => /flexfec/.test(c.mimeType)));
const t = a.addTransceiver(video, {direction: 'recvonly'}); out.push(lines(await a.createOffer()));
for (const way of ['sendrecv', 'sendonly', 'inactive']) { t.direction = way; out.push(lines(await a.createOffer())) }
t.direction = 'recvonly'; t.setCodecPreferences(vp8); out.push(lines(await a.createOffer())); t.setCodecPreferences([...vp8, ...fec]); out.push(lines(await a.createOffer()));
try { t.setCodecPreferences(fec) } catch (e) { out.push(e.name) }
await a.setLocalDescription(); await b.setRemoteDescription(a.localDescription); await b.setLocalDescription(); out.push(lines(b.localDescription));
// a peer which only sends and names it: the answer takes it
const peer = way => ({type: 'offer', sdp: ['v=0', 'o=- 1 2 IN IP4 127.0.0.1', 's=-', 't=0 0', 'a=group:BUNDLE 0', 'm=video 9 UDP/TLS/RTP/SAVPF 104 39', 'c=IN IP4 0.0.0.0', 'a=rtcp-mux',
    'a=ice-ufrag:abcd', 'a=ice-pwd:' + 'a'.repeat(24), 'a=fingerprint:sha-256 ' + Array(32).fill('AB').join(':'), 'a=setup:actpass', 'a=mid:0', 'a=' + way, 'a=rtpmap:104 VP8/90000',
    'a=rtpmap:39 flexfec-03/90000', 'a=rtcp-fb:39 transport-cc', 'a=fmtp:39 repair-window=10000000', ''].join('\r\n')});
for (const [way, own] of [['sendonly'], ['sendrecv'], ['sendrecv', 'sendrecv'], ['recvonly', 'sendrecv']]) {
    const p = new RTCPeerConnection(); await p.setRemoteDescription(peer(way)); if (own) p.getTransceivers()[0].direction = own;
    await p.setLocalDescription(); out.push(lines(p.localDescription)); p.close();
}
"""


def test_forward_error_correction_is_of_sections_that_only_receive(ask):
    window = "repair-window=10000000"
    offered, answered = ["recvonly", "goog-remb", "transport-cc", window], ["recvonly", "transport-cc", window]
    assert ask(FORWARD_ERROR_CORRECTION) == [
        [["video/flexfec-03", 90000, window]],
        False,
        offered,
        *[None] * 3,
        None,
        offered,
        "InvalidModificationError",
        None,
        answered,
        answered,
        None,
        None,
    ]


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


ANSWERS = json.loads((Path(__file__).parents[1] / "fixtures/webkit/sdp_answers.json").read_text(encoding="utf-8"))
OFFERS = r"""
const transport = 'a=ice-ufrag:abcd\r\na=ice-pwd:abcdefghijklmnopqrstuvwx\r\na=fingerprint:sha-256 ' + Array(32).fill('AB').join(':') +
    '\r\na=setup:actpass\r\n';
for (const sdp of %s) {
    const c = new RTCPeerConnection();
    out.push(await c.setRemoteDescription({type: 'offer', sdp: sdp.replaceAll('$T', transport)}).then(() => 'ok', e => e.name + ': ' + e.message));
    c.close();
}
"""


@pytest.mark.parametrize("part", range(3))
def test_an_offer_is_refused_for_the_reason_safari_gives(page, webkit_engine, part):
    """One description for each text the parser and the checks after it have, and some that are accepted."""
    cases = ANSWERS[part::3]
    got = run(page, HELPERS + OFFERS % json.dumps([c["sdp"] for c in cases]) + "return JSON.stringify(out);")
    assert [(c["sdp"][-120:], c["answer"], x) for c, x in zip(cases, got, strict=True) if x != c["answer"]] == []


DESCRIPTIONS = r"""
const track = new AudioContext().createMediaStreamDestination().stream.getAudioTracks()[0];
const say = p => p.then(() => 'ok', e => e.name + ': ' + e.message.split("'RTCPeerConnection': ").pop());
"""
DESCRIBED = {
    "an error of the engine ends the negotiation": (
        """a.addTrack(track, new MediaStream()); const o = await a.createOffer(); await a.setLocalDescription(o);
out.push(await say(b.setRemoteDescription({type: 'offer', sdp: o.sdp.replace(/a=ice-(ufrag|pwd):.*\\r\\n/g, '')})));
out.push(await say(b.setRemoteDescription(o)), b.signalingState);""",
        [
            "InvalidAccessError: Failed to set remote offer sdp: Called with SDP without ice-ufrag and ice-pwd.",
            "ok",
            "have-remote-offer",
        ],
    ),
    "a provisional answer, then the answer": (
        """a.addTrack(track, new MediaStream()); await a.setLocalDescription(); await b.setRemoteDescription(a.localDescription);
const {sdp} = await b.createAnswer();
for (const type of ['pranswer', 'pranswer', 'answer']) for (const [c, set] of [[b, 'setLocalDescription'], [a, 'setRemoteDescription']])
    out.push(await say(c[set]({type, sdp})), c.signalingState);
for (let i = 0; i < 100 && a.connectionState !== 'connected'; ++i) await sleep(50);
out.push(a.connectionState);""",
        ["ok", "have-local-pranswer", "ok", "have-remote-pranswer"] * 2 + ["ok", "stable"] * 2 + ["connected"],
    ),
    "an own offer the page has changed": (
        """for (const [from, to] of [[/a=ice-ufrag:.*/, 'a=ice-ufrag:abcd'], [/a=mid:0/, 'a=mid:7'], [/a=fingerprint:.*\\r\\n/g, ''],
    [/a=rtcp-mux\\r\\n/, ''], [/m=audio/, 'm=video'], ['a=setup:actpass', 'a=setup:active']]) {
    const p = new RTCPeerConnection(); p.addTrack(track, new MediaStream()); const o = await p.createOffer();
    out.push(await say(p.setLocalDescription({type: 'offer', sdp: o.sdp.replace(from, to)}))); p.close();
}""",
        [
            "ok",
            "InvalidAccessError: Failed to set local offer sdp: A BUNDLE group contains a MID='0' matching no m= section.",
            "InvalidAccessError: Failed to set local offer sdp: Called with SDP without DTLS fingerprint.",
            "InvalidAccessError: Failed to set local offer sdp: rtcp-mux must be enabled when BUNDLE is enabled.",
            "OperationError: Failed to set local offer sdp: Transceiver type does not match media description type.",
            "ok",
        ],
    ),
}


@pytest.mark.parametrize("name", DESCRIBED)
def test_changed_and_provisional_descriptions(ask, name):
    script, expected = DESCRIBED[name]
    assert ask(DESCRIPTIONS + script) == expected


def test_candidates_come_after_the_gathering_state(ask):
    """A description names the candidates the page has had an event for, and gathering takes the engine's three steps of
    50 ms."""
    script = """
const lines = p => (p.localDescription.sdp.match(/^a=candidate/gm) || []).length;
for (let i = 0; i < 6; ++i) {
    const p = new RTCPeerConnection(), log = []; let started, ended, seen = 0;
    p.onicegatheringstatechange = () => { log.push(p.iceGatheringState); if (p.iceGatheringState === 'complete') ended = performance.now(); else started = performance.now() };
    p.onicecandidate = e => { if (!e.candidate) return; ++seen; if (p.iceGatheringState !== 'gathering' || lines(p) !== seen) log.push([p.iceGatheringState, lines(p), seen]) };
    if (i % 2) p.addTransceiver(audio); else p.createDataChannel('x');
    await p.setLocalDescription(); log.push(lines(p), p.iceGatheringState);
    for (let n = 0; n < 60 && !ended; ++n) await sleep(20);
    out.push([...log, seen > 0, ended - started > 90 && ended - started < 400]); p.close();
}
"""
    assert ask(script) == [[0, "new", "gathering", "complete", True, True]] * 6
