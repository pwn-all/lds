"""Calls of Safari's profiles: what a page sends and hears between its own connections and with Chromium, both ways, and
what the description, getStats() and the transports say of them."""

import asyncio
import json
import queue
import re
import socket
import threading
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.conftest import NATIVE_CHROME, chromium_or_skip
from tests.integration.test_webkit_rtc_identity import run

pytestmark = pytest.mark.usefixtures("webkit_engine")


@pytest.fixture(scope="module")
def signalling():
    """A page, and a mailbox for each side of a call: POST /send/<side> until GET /recv/<side> takes it."""
    boxes = defaultdict(queue.Queue)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def reply(self, body, kind="text/html"):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self.path.startswith("/recv/"):
                return self.reply(b"<!doctype html><body>call")
            try:
                self.reply(boxes[self.path[6:]].get(timeout=30))
            except queue.Empty:
                self.reply(b'{"timeout": true}')

        def do_POST(self):
            boxes[self.path[6:]].put(self.rfile.read(int(self.headers["Content-Length"])))
            self.reply(b"")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()


# Two connections of one page. A scenario adds the tracks; what each side sent and received comes back.
LOOPBACK = """
const a = new RTCPeerConnection(), b = new RTCPeerConnection(), out = {}, sleep = ms => new Promise(r => setTimeout(r, ms));
a.onicecandidate = e => b.addIceCandidate(e.candidate || undefined).catch(() => {});
b.onicecandidate = e => a.addIceCandidate(e.candidate || undefined).catch(() => {});
const source = color => {
    const c = document.createElement('canvas'), g = c.getContext('2d');
    c.width = 320; c.height = 240; let n = 0;
    const draw = () => { g.fillStyle = color; g.fillRect(0, 0, 320, 240); g.fillStyle = 'white'; g.fillRect(n++ % 300, 0, 9, 9) };
    draw(); setInterval(draw, 40);
    return c.captureStream(25);
};
const stream = source('red'), other = source('blue'), t = stream.getVideoTracks()[0], u = other.getVideoTracks()[0];
const negotiate = async (p, q, before) => {
    await p.setLocalDescription(); await q.setRemoteDescription(p.localDescription);
    await before?.();
    await q.setLocalDescription(); await p.setRemoteDescription(q.localDescription);
};
const rtp = async p => {
    const all = [...(await p.getStats()).values()];
    return {sent: all.filter(s => s.type === 'outbound-rtp').map(s => [s.mid, s.ssrc, s.framesEncoded ?? s.packetsSent]),
        received: all.filter(s => s.type === 'inbound-rtp').map(s => [s.mid, s.ssrc, s.framesDecoded ?? s.packetsReceived])};
};
const flows = async (ab, ba) => {
    for (let i = 0; i < 60; ++i) {
        out.rtp = [await rtp(a), await rtp(b)];
        const has = (side, n) => out.rtp[side].received.filter(s => s[2] > 5).length >= n;
        if (has(1, ab) && has(0, ba)) break;
        await sleep(200);
    }
};
const finish = () => {
    out.directions = [a, b].map(p => p.getTransceivers().map(x => [x.mid, x.currentDirection]));
    out.sdp = [a, b].map(p => p.localDescription.sdp);
    out.tracks = [t.id, u.id, stream.id, other.id];
    a.close(); b.close();
    return JSON.stringify(out);
};
"""


def loopback(url, scenario):
    return run(url, LOOPBACK + scenario + "return finish();")


def ssrcs(sdp):
    """(the ssrc of the media, the one of its retransmissions) of each section that sends video."""
    return [(int(a), int(b)) for a, b in re.findall(r"a=ssrc-group:FID (\d+) (\d+)", sdp)]


@pytest.mark.parametrize(
    "scenario, directions, streams",
    [
        # addTrack() before the offer comes takes part in the offered section
        ("a.addTrack(t, stream); b.addTrack(u, other); await negotiate(a, b); await flows(1, 1);", ["0"], 1),
        ("a.addTrack(t, stream); await negotiate(a, b, () => b.addTrack(u, other)); await flows(1, 1);", ["0"], 1),
        # a track put in place of none starts to flow without a negotiation
        (
            "a.addTrack(t, stream); await negotiate(a, b, () => { b.getTransceivers()[0].direction = 'sendrecv' });"
            "await b.getTransceivers()[0].sender.replaceTrack(u); await flows(1, 1);",
            ["0"],
            1,
        ),
        # the other side offers next; the handshake's sides stay
        (
            "a.addTrack(t, stream); await negotiate(a, b); await flows(1, 0);"
            "b.addTrack(u, other); await negotiate(b, a); await flows(1, 1);",
            ["0"],
            1,
        ),
    ],
    ids=["early", "answer", "warm", "reversed"],
)
def test_both_sides_send(signalling, scenario, directions, streams):
    got = loopback(signalling, scenario)
    assert got["directions"] == [[[mid, "sendrecv"] for mid in directions]] * 2, got["directions"]
    for me, peer in ((0, 1), (1, 0)):
        described = ssrcs(got["sdp"][me])
        assert len(described) == streams
        sent = {ssrc for _, ssrc, count in got["rtp"][me]["sent"] if count}
        assert sent == {ssrc for ssrc, _ in described}, "the packets have the ssrc of the description"
        assert sent == {ssrc for _, ssrc, count in got["rtp"][peer]["received"] if count > 5}


def test_a_transceiver_of_the_page_waits_for_its_own_section(signalling):
    """addTransceiver() is not taken for an offered section (JSEP 5.10): the answer has a new receive-only one."""
    got = loopback(
        signalling,
        "a.addTrack(t, stream); b.addTransceiver(u, {streams: [other]}); await negotiate(a, b); await flows(1, 0);",
    )
    assert got["directions"] == [[["0", "sendonly"]], [[None, None], ["0", "recvonly"]]], got["directions"]


def test_description_names_each_sender_as_libwebrtc_does(signalling):
    got = loopback(signalling, "a.addTrack(t, stream); await negotiate(a, b, () => b.addTrack(u, other));")
    offer, answer = got["sdp"]
    video, _, streams, _ = got["tracks"]
    media, repair = ssrcs(offer)[0]
    msid = f"{streams} {video}"
    assert f"a=msid:{msid}\r\n" in offer
    cname = re.search(rf"a=ssrc:{media} cname:(\S{{16}})\r\n", offer)[1]
    assert f"a=ssrc:{repair} cname:{cname}\r\n" in offer
    assert f"a=ssrc:{media} msid:{msid}\r\n" in offer and " msid:" not in answer.partition("a=ssrc:")[2]
    assert re.search(r"^o=- \d{17,19} 2 IN IP4 127\.0\.0\.1\r$", offer, re.M)
    assert "a=setup:actpass" in offer and "a=setup:active" in answer


def test_a_later_fingerprint_is_compared_too(signalling):
    """The certificate the peer has shown is not that of the new description: the call ends."""
    scenario = """a.addTrack(t, stream); await negotiate(a, b); await flows(1, 0); const before = b.connectionState;
        await a.setLocalDescription(); await b.setRemoteDescription(a.localDescription); await b.setLocalDescription();
        const sdp = b.localDescription.sdp.replace(/a=fingerprint:sha-256 (..)/g, (_, x) => `a=fingerprint:sha-256 ${x === '00' ? '01' : '00'}`);
        await a.setRemoteDescription({type: 'answer', sdp}).catch(e => out.refused = e.name);
        for (let i = 0; i < 50 && a.connectionState === 'connected'; ++i) await sleep(100);
        out.states = [before, a.connectionState, a.getSenders()[0].transport.state];"""
    got = loopback(signalling, scenario)
    assert got["states"] == ["connected", "failed", "failed"] and "refused" not in got


STATS = """
const ac = new AudioContext(), d = ac.createMediaStreamDestination(), o = ac.createOscillator();
o.connect(d); o.start(); ac.resume();
const at = d.stream.getAudioTracks()[0], dc = a.createDataChannel('x');
b.ondatachannel = e => { e.channel.onmessage = m => out.message = m.data };
dc.onopen = () => dc.send('hello');
a.addTrack(at, stream); a.addTrack(t, stream);
await negotiate(a, b, () => { b.addTrack(at.clone(), other); b.addTrack(u, other) });
await flows(2, 2);
await sleep(1500);
out.all = [];
for (const p of [a, b]) out.all.push([...(await p.getStats()).entries()]);
const digest = async bytes => [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))]
    .map(x => x.toString(16).padStart(2, '0').toUpperCase()).join(':');
out.remote = [];
for (const p of [a, b]) {
    const chain = p.getSenders()[0].transport.getRemoteCertificates();
    out.remote.push([chain.length, await digest(chain[0])]);
}
"""


@pytest.fixture(scope="module")
def reported(signalling):
    from tests.conftest import webkit_or_fail

    webkit_or_fail()
    return loopback(signalling, STATS)


def of(got, side, kind, media=None):
    return [s for _, s in got["all"][side] if s["type"] == kind and media in (None, s.get("kind"))]


def test_statistics_link_to_each_other(reported):
    """Names of libwebrtc's shape, each reference to an entry of the same report."""
    for side in (0, 1):
        entries = dict(reported["all"][side])
        assert {s["type"] for s in entries.values()} == {
            *("candidate-pair", "certificate", "codec", "data-channel", "inbound-rtp", "local-candidate"),
            *("media-source", "outbound-rtp", "peer-connection", "remote-candidate", "remote-inbound-rtp"),
            *("remote-outbound-rtp", "transport"),
        }
        for name, entry in entries.items():
            assert name == entry["id"]
            for member, value in entry.items():
                if member.endswith("Id") and member != "remoteId" and isinstance(value, str):
                    assert value in entries, (name, member, value)
        assert "P" in entries and "T01" in entries
        assert next(s["id"] for s in of(reported, side, "data-channel")).startswith("D")
        for flow in ("inbound", "outbound"):
            for kind in ("audio", "video"):
                (entry,) = of(reported, side, f"{flow}-rtp", kind)
                assert entry["id"] == f"{'I' if flow == 'inbound' else 'O'}T01{kind[0].upper()}{entry['ssrc']}"


def test_statistics_count_the_call(reported):
    assert reported["message"] == "hello"
    for side in (0, 1):
        (sent,), (received,) = (
            of(reported, side, "outbound-rtp", "video"),
            of(reported, 1 - side, "inbound-rtp", "video"),
        )
        (source,) = of(reported, side, "media-source", "video")
        codecs = {name: s["mimeType"] for name, s in reported["all"][side] if s["type"] == "codec"}
        assert codecs[sent["codecId"]] == "video/H264"
        assert received["frameWidth"] == sent["frameWidth"] == 320
        # every frame of the track is sent, and the first one alone is a key frame unless the peer asks
        assert sent["framesEncoded"] >= source["frames"] * 0.8
        assert sent["keyFramesEncoded"] <= 1 + sent["firCount"] + sent["pliCount"]
        assert sent["qpSum"] > 0 and sent["totalEncodeTime"] >= 0
        assert sent["targetBitrate"] <= 600000  # 320x240
        for kind, name in (("audio", "audio/opus"), ("video", "video/H264")):
            (entry,) = of(reported, side, "inbound-rtp", kind)
            theirs = {n: s["mimeType"] for n, s in reported["all"][side] if s["type"] == "codec"}
            assert theirs[entry["codecId"]] == name
            assert entry["packetsLost"] == 0
            for remote in of(reported, side, "remote-inbound-rtp", kind):
                assert remote["packetsLost"] == 0
        (audio,) = of(reported, side, "inbound-rtp", "audio")
        assert audio["totalAudioEnergy"] > 0 and audio["audioLevel"] > 0


def test_transports_have_the_sides_and_certificates_of_the_description(reported):
    printed = [re.search(r"a=fingerprint:sha-256 (\S+)", sdp)[1] for sdp in reported["sdp"]]
    assert printed[0] != printed[1], "each connection has a certificate of its own"
    for side, ice, dtls in ((0, "controlling", "server"), (1, "controlled", "client")):
        (transport,) = of(reported, side, "transport")
        assert (transport["iceRole"], transport["dtlsRole"]) == (ice, dtls)
        assert transport["dtlsState"] == "connected" and transport["iceState"] in ("connected", "completed")
        assert transport["dtlsCipher"] == "TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256"
        named = {c["id"]: c for c in of(reported, side, "certificate")}
        assert named[transport["localCertificateId"]]["fingerprint"] == printed[side]
        assert named[transport["remoteCertificateId"]]["fingerprint"] == printed[1 - side]
        # getRemoteCertificates(): the peer's certificate alone, in DER
        assert reported["remote"][side] == [1, printed[1 - side]]


REPORTS = """
const tone = () => {
    const ac = new AudioContext(), d = ac.createMediaStreamDestination(), o = ac.createOscillator();
    o.connect(d); o.start(); ac.resume(); return d.stream.getAudioTracks()[0];
};
const connected = async () => { for (let i = 0; i < 200 && [a, b].some(p => p.connectionState !== 'connected'); ++i) await sleep(50) };
const reports = async p => Object.fromEntries([...(await p.getStats()).values()].filter(s => /^remote-(in|out)bound/.test(s.type)).map(s =>
    [s.type.slice(7, -4) + ' ' + s.ssrc, [s.reportsSent ?? null, s.roundTripTimeMeasurements ?? 0, s.fractionLost ?? null, s.kind]]));
// every stream has been reported on and measured, or 20 s have passed
const heard = async (atA, atB) => {
    for (let i = 0; i < 40; ++i) {
        out.reports = [await reports(a), await reports(b)];
        if ([atA, atB].every((n, k) => Object.values(out.reports[k]).filter(s => s[1] > 0).length >= n)) break;
        await sleep(500);
    }
    out.rtp = [await rtp(a), await rtp(b)];
};
"""


def test_each_stream_has_its_own_reports(signalling):
    """A side that only receives measures the way too, and two senders of one kind do not share their reports."""
    got = loopback(
        signalling,
        REPORTS
        + "a.addTrack(tone(), stream); a.addTrack(tone(), stream); a.addTrack(t, stream); await negotiate(a, b); await connected(); await heard(3, 3);",
    )
    sent = {ssrc for _, ssrc, _ in got["rtp"][0]["sent"]}
    assert len(sent) == 3
    of_a, of_b = got["reports"]
    assert set(of_a) == {f"inbound {ssrc}" for ssrc in sent} and set(of_b) == {f"outbound {ssrc}" for ssrc in sent}
    for reports, measured, lost, _ in of_a.values():
        assert reports is None and measured > 0 and lost == 0
    for reports, measured, lost, _ in of_b.values():
        assert reports > 0 and measured > 0 and lost is None
    # video has a report every second, audio every five
    sent = {kind: max(count for count, _, _, k in of_b.values() if k == kind) for kind in ("audio", "video")}
    assert sent["video"] > 2 * sent["audio"]


def test_reports_without_a_bundle(signalling):
    got = loopback(
        signalling,
        REPORTS
        + """
const strip = d => ({type: d.type, sdp: d.sdp.replace(/a=group:BUNDLE[^\\r\\n]*\\r\\n/, '')});
a.addTrack(tone(), stream); a.addTrack(t, stream); await a.setLocalDescription(); await b.setRemoteDescription(strip(a.localDescription));
await b.setLocalDescription(); await a.setRemoteDescription(strip(b.localDescription)); await connected();
out.transports = new Set(b.getTransceivers().map(x => x.receiver.transport)).size; await heard(2, 2);""",
    )
    assert got["transports"] == 2
    assert all(measured > 0 for side in got["reports"] for _, measured, _, _ in side.values())
    assert [len(side) for side in got["reports"]] == [2, 2]


@pytest.mark.parametrize("number", [0xFFFFFFFE, 0xFFFFFFFF])
def test_the_last_stream_numbers(signalling, number):
    """A page may write any number into its description."""
    got = loopback(
        signalling,
        """
a.addTrack(t, stream); const o = await a.createOffer();
await a.setLocalDescription({type: 'offer', sdp: o.sdp.split(/a=ssrc:(\\d+) /.exec(o.sdp)[1]).join('NUMBER')});
await b.setRemoteDescription(a.localDescription); await b.setLocalDescription(); await a.setRemoteDescription(b.localDescription);
await flows(1, 0);""".replace("NUMBER", str(number)),
    )
    assert f"a=ssrc:{number} cname" in got["sdp"][0]
    assert [mid for mid, ssrc, frames in got["rtp"][1]["received"] if frames > 5] == ["0"]


CERTIFICATES = """
const make = extra => RTCPeerConnection.generateCertificate({...extra});
const own = await make({name: 'ECDSA', namedCurve: 'P-256', expires: 100000}), now = Date.now();
const rsa = await make({name: 'RSASSA-PKCS1-v1_5', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256'});
const pc = new RTCPeerConnection({certificates: [own]});
pc.createDataChannel('x');
const printed = (await pc.createOffer()).sdp.match(/a=fingerprint:sha-256 (\\S+)/)[1];
pc.close();
return JSON.stringify({printed, left: own.expires - now, days: (rsa.expires - now) / 86400000,
    own: own.getFingerprints(), rsa: rsa.getFingerprints()});
"""


def test_certificates_of_the_page(signalling):
    got = run(signalling, CERTIFICATES)
    assert 90000 < got["left"] <= 100000, "expires is in milliseconds"
    assert 29.9 < got["days"] < 30.1
    for kind in ("own", "rsa"):
        ((name, value),) = [(f["algorithm"], f["value"]) for f in got[kind]]
        assert name == "sha-256" and re.fullmatch(r"([0-9a-f]{2}:){31}[0-9a-f]{2}", value)
    assert got["printed"] == got["own"][0]["value"].upper()


# One side of a call between the browsers: a picture of its color and a tone, and what it sees and hears of the other.
SIDE = """
const [room, me, plan, host] = ARGS, peer = me === 'caller' ? 'callee' : 'caller', out = {};
const send = m => fetch(`/send/${room}-${peer}`, {method: 'POST', body: JSON.stringify(m)});
const recv = async () => {
    const m = await (await fetch(`/recv/${room}-${me}`)).json();
    if (m.timeout) throw Error('the other side says nothing');
    return m;
};
const sleep = ms => new Promise(r => setTimeout(r, ms)), pc = new RTCPeerConnection();
const c = document.createElement('canvas'), g = c.getContext('2d');
c.width = 320; c.height = 240; let n = 0;
const draw = () => {
    g.fillStyle = me === 'caller' ? 'rgb(200,40,40)' : 'rgb(40,40,200)'; g.fillRect(0, 0, 320, 240);
    g.fillStyle = 'white'; g.fillRect(n++ % 300, 0, 8, 8);
};
draw(); setInterval(draw, 40);
const ac = new AudioContext(), dest = ac.createMediaStreamDestination(), osc = ac.createOscillator();
osc.frequency.value = me === 'caller' ? 440 : 1200; osc.connect(dest); osc.start(); ac.resume();
const stream = new MediaStream([...dest.stream.getTracks(), ...c.captureStream(25).getTracks()]), seen = {};
pc.ontrack = ({track}) => {
    const media = new MediaStream([track]), element = document.createElement(track.kind);
    element.muted = element.autoplay = element.playsInline = true; element.srcObject = media;
    document.body.append(element); element.play().catch(() => 0);
    if (track.kind === 'video') return seen.video = element;
    seen.audio = ac.createAnalyser(); seen.audio.fftSize = 2048;
    ac.createMediaStreamSource(media).connect(seen.audio);
};
// Chromium's page reaches this host by its address; the names of WebKit's candidates resolve in its own process only.
const described = async () => {
    for (let i = 0; i < 60 && pc.iceGatheringState !== 'complete'; ++i) await sleep(100);
    return {type: pc.localDescription.type,
        sdp: pc.localDescription.sdp.replace(/^(a=candidate:\\S+ \\d+ \\S+ \\d+) \\S+ /gm, `$1 ${host} `)};
};
const tracks = () => stream.getTracks().forEach(t => pc.addTrack(t, stream));
const prefer = type => {
    const x = pc.getTransceivers().find(t => t.receiver.track.kind === 'video');
    const all = RTCRtpReceiver.getCapabilities('video').codecs;
    x.setCodecPreferences([...all.filter(c => c.mimeType === type), ...all.filter(c => c.mimeType !== type)]);
};
const offer = async () => {
    await pc.setLocalDescription(); await send(await described()); await pc.setRemoteDescription(await recv());
};
const answer = async before => {
    await pc.setRemoteDescription(await recv()); before?.();
    await pc.setLocalDescription(); await send(await described());
};
const measure = async () => {
    const all = [...(await pc.getStats()).values()], codec = id => all.find(s => s.id === id)?.mimeType;
    const got = {}, small = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
    for (const s of all) if (s.type === 'inbound-rtp') got[s.kind] = [codec(s.codecId), s.framesDecoded ?? s.packetsReceived];
    for (const s of all) if (s.type === 'transport') got.transport = [s.iceRole, s.dtlsRole];
    if (seen.video?.videoWidth) {
        small.drawImage(seen.video, 100, 100, 1, 1, 0, 0, 1, 1);
        got.color = [...small.getImageData(0, 0, 1, 1).data].slice(0, 3);
    }
    if (seen.audio) {
        const bins = new Float32Array(1024); seen.audio.getFloatFrequencyData(bins);
        const loudest = bins.indexOf(Math.max(...bins));
        got.tone = bins[loudest] > -80 ? loudest * ac.sampleRate / 2048 : 0;
    }
    return got;
};
const media = async () => {
    for (let i = 0; i < 60; ++i) {
        out.media = await measure();
        if (out.media.video?.[1] > 5 && out.media.audio?.[1] > 20 && out.media.color && out.media.tone) break;
        await sleep(200);
    }
};
try {
    await plan();
    out.directions = pc.getTransceivers().map(t => t.currentDirection);
} catch (e) { out.error = String(e) }
await send({done: true}); await recv().catch(() => 0);
pc.close();
"""
PLANS = {
    "answer": "if (me === 'caller') { tracks(); await offer() } else await answer(tracks); await media();",
    "early": "tracks(); await (me === 'caller' ? offer : answer)(); await media();",
    "vp8": "if (me === 'caller') { tracks(); prefer('video/VP8'); await offer() } else await answer(tracks); await media();",
    "h264": "if (me === 'caller') { tracks(); prefer('video/H264'); await offer() } else await answer(tracks); await media();",
    # the side that answered offers next
    "reversed": "if (me === 'caller') { tracks(); await offer(); await answer() }"
    " else { await answer(); tracks(); await offer() } await media();",
    # messages up to the size the descriptions allow
    "data": "const got = [], on = d => { d.binaryType = 'arraybuffer'; d.onmessage = e => got.push(e.data.byteLength ?? e.data);"
    " const go = () => { d.send(me); for (const size of [70000, 200000, 262144, 3]) d.send(new Uint8Array(size)) };"
    " d.readyState === 'open' ? go() : d.onopen = go }; pc.ondatachannel = e => on(e.channel);"
    " if (me === 'caller') { on(pc.createDataChannel('x')); await offer() } else await answer();"
    " for (let i = 0; i < 100 && got.length < 5; ++i) await sleep(100); out.got = got;",
    # how often the peer's reports come, and what became of the lost packets
    "losses": "if (me === 'caller') { tracks(); await offer() } else await answer(tracks); await media();"
    " const last = {}; out.reports = {video: 0, audio: 0};"
    " const start = performance.now(), passed = () => (performance.now() - start) / 1000;"
    " for (; passed() < 9 || (!out.reports.audio && passed() < 25); await sleep(50))"
    " for (const s of (await pc.getStats()).values()) if (s.type === 'remote-inbound-rtp' && last[s.kind] !== s.timestamp)"
    " { last[s.kind] = s.timestamp; ++out.reports[s.kind] }"
    " out.reports.seconds = passed();"
    " for (const s of (await pc.getStats()).values()) if (/^(in|out)bound-rtp$/.test(s.type)) out[s.type[0] + s.kind] = s;",
}


class Relay:
    """The session relay's datagrams, to this host: WebKit's candidates are its ports there. Of the media `loses` every
    n-th datagram."""

    def __init__(self, address, loses=0):
        self.address, self.outer, self.loses, self.media = address, {}, loses, 0
        self.inner = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.inner.bind(("127.0.0.1", 0))
        self.port = self.inner.getsockname()[1]
        threading.Thread(target=self.leave, daemon=True).start()

    def is_lost(self, data):
        if not self.loses or data[0] >> 6 != 2:  # RTP and RTCP
            return False
        self.media += 1
        return self.media % self.loses == 0

    def leave(self):
        while True:
            data, source = self.inner.recvfrom(70000)
            if data[:4] != b"\0\0\0\1" or self.is_lost(data[10:]):  # IPv4
                continue
            if source not in self.outer:
                self.outer[source] = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self.outer[source].bind((self.address, source[1]))
                threading.Thread(target=self.enter, args=(self.outer[source], source), daemon=True).start()
            try:
                self.outer[source].sendto(data[10:], (socket.inet_ntoa(data[4:8]), int.from_bytes(data[8:10], "big")))
            except OSError:  # a candidate nothing here reaches
                pass

    def enter(self, outer, target):
        while True:
            try:
                data, (address, port) = outer.recvfrom(70000)
            except OSError:  # the answer to a datagram nobody took
                continue
            if not self.is_lost(data):
                self.inner.sendto(b"\0\0\0\1" + socket.inet_aton(address) + port.to_bytes(2, "big") + data, target)


async def call(url, name, first, loses=0):
    chromium_or_skip()
    from playwright.async_api import async_playwright

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))
        host = probe.getsockname()[0]
    relay = Relay(host, loses)

    def script(me):
        return (
            f"const ARGS = [{json.dumps(f'{name}-{first}')}, '{me}', async () => {{{PLANS[name]}}}, '{host}'];" + SIDE
        )

    sides = {first: "caller", "webkit" if first == "chromium" else "chromium": "callee"}
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=NATIVE_CHROME,
            args=["--disable-features=WebRtcHideLocalIpsWithMdns", "--autoplay-policy=no-user-gesture-required"],
        )
        page = await browser.new_page()
        await page.goto(url)
        theirs, ours = await asyncio.gather(
            page.evaluate(f"async () => {{{script(sides['chromium'])} return out}}"),
            asyncio.to_thread(
                run, url, script(sides["webkit"]) + "return JSON.stringify(out)", webrtc_relay=relay.port
            ),
        )
        await browser.close()
    return {"chromium": theirs, "webkit": ours}, sides


@pytest.mark.chromium
@pytest.mark.parametrize("first", ["chromium", "webkit"])
@pytest.mark.parametrize("name", [n for n in PLANS if n not in ("data", "losses")])
async def test_call_between_the_browsers(signalling, name, first):
    got, sides = await call(signalling, name, first)
    for engine, side in sides.items():
        mine, media = got[engine], got[engine].get("media", {})
        assert "error" not in mine, got
        assert mine["directions"] == ["sendrecv", "sendrecv"], got
        color, tone = ((40, 40, 200), 1200) if side == "caller" else ((200, 40, 40), 440)
        assert media["color"] == pytest.approx(color, abs=12), got
        assert media["tone"] == pytest.approx(tone, abs=30), got
        assert media["audio"][0] == "audio/opus"
        if name in ("vp8", "h264"):
            assert media["video"][0] == f"video/{name.upper()}"
        assert media["transport"][0] == ("controlling" if side == "caller" else "controlled")


@pytest.mark.chromium
@pytest.mark.parametrize("first", ["chromium", "webkit"])
async def test_messages_between_the_browsers(signalling, first):
    got, sides = await call(signalling, "data", first)
    for engine, side in sides.items():
        other = "callee" if side == "caller" else "caller"
        assert got[engine].get("got") == [other, 70000, 200000, 262144, 3], got


@pytest.mark.chromium
async def test_call_that_loses_packets(signalling):
    """What libwebrtc does about them: video is asked for again at once and audio never, and each has reports of its own
    pace, video every second or less and audio every five."""
    got, _ = await call(signalling, "losses", "chromium", loses=20)
    theirs, ours = got["chromium"], got["webkit"]
    assert "error" not in theirs and "error" not in ours, got
    assert theirs["ovideo"]["nackCount"] > 0 and theirs["ovideo"]["retransmittedPacketsSent"] > 0
    assert theirs["oaudio"]["nackCount"] == 0, "nobody asks for lost audio"
    assert ours["iaudio"]["packetsLost"] > 0 and ours["iaudio"]["concealedSamples"] > 0
    assert ours["ivideo"]["packetsLost"] > 0 and ours["ivideo"]["nackCount"] > 0
    assert ours["ivideo"]["framesDecoded"] > 150  # of 25 a second
    for reports in (theirs["reports"], ours["reports"]):  # audio's come 2.5 to 7.5 s apart, and some of them are lost
        assert reports["video"] >= 5 and 1 <= reports["audio"] <= reports["seconds"] / 2.5 + 1, reports
