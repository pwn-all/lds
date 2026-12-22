"""Safari on the GStreamer ports. Run against a prefix with the RTC patches."""

import json
import re

import pytest

from lds.devicelab import engines
from lds.runtime import webkit
from tests.integration import test_webkit_safari_apis as safari

url = safari.url

pytestmark = pytest.mark.usefixtures("webkit_engine")


def expected_offer(av1=True):
    """The stable lines of a sendrecv offer with audio, video and a data channel."""
    session = """v=0
o=-
s=-
t=0 0
a=group:BUNDLE 0 1 2
a=extmap-allow-mixed"""
    audio = """m=audio 9 UDP/TLS/RTP/SAVPF 111 63 9 0 8 13 110 126
c=IN IP4 0.0.0.0
a=rtcp:9 IN IP4 0.0.0.0
a=setup:actpass
a=mid:0
a=extmap:1 urn:ietf:params:rtp-hdrext:ssrc-audio-level
a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time
a=extmap:3 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap:4 urn:ietf:params:rtp-hdrext:sdes:mid
a=sendrecv
a=rtcp-mux
a=rtcp-rsize
a=rtcp-xr:rcvr-rtt=all
a=rtpmap:111 opus/48000/2
a=rtcp-fb:111 transport-cc
a=fmtp:111 minptime=10;useinbandfec=1
a=rtpmap:63 red/48000/2
a=fmtp:63 111/111
a=rtpmap:9 G722/8000
a=rtpmap:0 PCMU/8000
a=rtpmap:8 PCMA/8000
a=rtpmap:13 CN/8000
a=rtpmap:110 telephone-event/48000
a=rtpmap:126 telephone-event/8000"""
    video = """m=video 9 UDP/TLS/RTP/SAVPF 96 97 98 99 100 101 102 103 35 36 104 107 108 109 114 115 37 38 116 117 118
c=IN IP4 0.0.0.0
a=rtcp:9 IN IP4 0.0.0.0
a=setup:actpass
a=mid:1
a=extmap:14 urn:ietf:params:rtp-hdrext:toffset
a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time
a=extmap:13 urn:3gpp:video-orientation
a=extmap:3 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01
a=extmap:5 http://www.webrtc.org/experiments/rtp-hdrext/playout-delay
a=extmap:6 http://www.webrtc.org/experiments/rtp-hdrext/video-content-type
a=extmap:7 http://www.webrtc.org/experiments/rtp-hdrext/video-timing
a=extmap:8 http://www.webrtc.org/experiments/rtp-hdrext/color-space
a=extmap:4 urn:ietf:params:rtp-hdrext:sdes:mid
a=extmap:10 urn:ietf:params:rtp-hdrext:sdes:rtp-stream-id
a=extmap:11 urn:ietf:params:rtp-hdrext:sdes:repaired-rtp-stream-id
a=sendrecv
a=rtcp-mux
a=rtcp-rsize
a=rtcp-xr:rcvr-rtt=all"""
    if not av1:
        video = video.replace(" 37 38 ", " ")
    lines = (session + "\n" + audio + "\n" + video).splitlines()
    for pt, rtx, codec in [
        (96, 97, "H264"),
        (98, 99, "H264"),
        (100, 101, "H264"),
        (102, 103, "H264"),
        (35, 36, "H265"),
        (104, 107, "VP8"),
        (108, 109, "VP9"),
        (114, 115, "VP9"),
        (37, 38, "AV1"),
        (116, 117, "red"),
    ]:
        if codec == "AV1" and not av1:
            continue
        lines.append(f"a=rtpmap:{pt} {codec}/90000")
        if codec != "red":
            lines.extend(f"a=rtcp-fb:{pt} {fb}" for fb in ("goog-remb", "transport-cc", "ccm fir", "nack", "nack pli"))
        if codec == "H264":
            mode, profile = int(pt < 100), "640c1f" if pt in (96, 100) else "42e01f"
            lines.append(f"a=fmtp:{pt} level-asymmetry-allowed=1;packetization-mode={mode};profile-level-id={profile}")
        if codec == "VP9":
            lines.append(f"a=fmtp:{pt} profile-id={0 if pt == 108 else 2}")
        lines.extend([f"a=rtpmap:{rtx} rtx/90000", f"a=fmtp:{rtx} apt={pt}"])
    return (
        lines
        + """a=rtpmap:118 ulpfec/90000
m=application 9 UDP/DTLS/SCTP webrtc-datachannel
c=IN IP4 0.0.0.0
a=setup:actpass
a=mid:2
a=sctp-port:5000
a=max-message-size:262144""".splitlines()
    )


def stable(sdp):
    transient = (
        "a=ice-",
        "a=fingerprint:",
        "a=msid:",
        "a=msid-semantic:",
        "a=ssrc",
        "a=candidate:",
        "a=end-of-candidates",
    )
    return ["o=-" if s.startswith("o=- ") else s for s in sdp.splitlines() if not s.startswith(transient)]


def run(address, script, device=None, version="27.3", webrtc_relay=1, **more):
    safari.needs("safari_rtc", "0126")
    safari.needs("ice_ports", "0125")
    # Two peers in the same web process, no external STUN or TURN server.
    env = {"platform": "MacIntel", "user_agent": f"Mozilla/5.0 (Macintosh) Version/{version} Safari/605.1.15"}
    result = webkit.run(
        env,
        address,
        script=script,
        device=device,
        action="call_async",
        timeout_ms=60000,
        build_features=("webrtc",),
        webrtc_relay=webrtc_relay,
        **more,
    )
    return json.loads(result["result"])


OFFER = """
const frame = document.body.appendChild(document.createElement('iframe'));
const w = frame.contentWindow, pc = new w.RTCPeerConnection(), host = [];
pc.addTransceiver('audio'); pc.addTransceiver('video'); pc.createDataChannel('probe');
const ready = new Promise(resolve => {
    pc.onicecandidate = ({candidate: c}) => {
        if (!c) resolve();
        else if (c.type === 'host') host.push([c.sdpMid, c.sdpMLineIndex, c.port, c.priority, c.candidate]);
    };
});
const offer = await pc.createOffer();
await pc.setLocalDescription(offer);
await Promise.race([ready, new Promise(r => setTimeout(r, 5000))]);
const mids = pc.getTransceivers().map(t => t.mid);
const caps = [w.RTCRtpSender, w.RTCRtpReceiver].map(r => ['audio','video'].map(k => r.getCapabilities(k)));
const local = pc.localDescription.sdp;
pc.close();
return JSON.stringify({offer: offer.sdp, host, local, mids, caps});
"""


@pytest.mark.parametrize("reference_time", [False, True])
def test_reference_time_feedback_by_release(url, reference_time):
    """0181: Safari 27.2 lists "rrtr" for every payload ahead of the first a=rtpmap; Safari 27.3 does not."""
    safari.needs("safari272", "0181")
    got = run(url, OFFER, {"safari_rtc": True, "safari_platform": "iphone", "rtc_reference_time": reference_time})
    for section in got["offer"].split("\r\nm=")[1:3]:
        first, *lines = section.split("\r\n")
        payloads = first.split()[3:]
        feedback = [line for line in lines if line.endswith(" rrtr")]
        assert feedback == ([f"a=rtcp-fb:{pt} rrtr" for pt in payloads] if reference_time else []), section
        if reference_time:
            at = lines.index(feedback[0])
            assert lines[at - 1] == "a=rtcp-xr:rcvr-rtt=all"
            assert lines[at + len(payloads)].startswith(f"a=rtpmap:{payloads[0]} ")


def test_safari_offer_and_candidates(url):
    got = run(url, OFFER)
    for audio, video in got["caps"]:
        assert [c["mimeType"] for c in audio["codecs"]] == [
            "audio/opus",
            "audio/red",
            "audio/G722",
            "audio/PCMU",
            "audio/PCMA",
            "audio/CN",
            "audio/telephone-event",
            "audio/telephone-event",
        ]
        assert [c["mimeType"] for c in video["codecs"]][:6] == [
            "video/H264",
            "video/rtx",
            "video/H264",
            "video/H264",
            "video/H264",
            "video/H265",
        ]
        for media, section in [(audio, "audio"), (video, "video")]:
            lines = got["offer"].split("m=" + section)[1].split("m=")[0].splitlines()
            assert [e["uri"] for e in media["headerExtensions"]] == [
                s.split(" ", 1)[1] for s in lines if s.startswith("a=extmap:")
            ]
    av1 = any(c["mimeType"] == "video/AV1" for pair in got["caps"] for c in pair[1]["codecs"])
    assert stable(got["offer"]) == expected_offer(av1)
    assert stable(got["local"]) == stable(got["offer"])
    assert got["mids"] == ["0", "1"]
    assert {row[0] for row in got["host"]} == {"0", "1", "2"}
    for mid, index, port, priority, candidate in got["host"]:
        assert str(index) == mid and 49152 <= port <= 65535
        assert priority == 2113937151 and " network-cost 999" in candidate and " network-id " not in candidate
        section = got["local"].split("m=")[index + 1]
        ufrag = re.search(r"a=ice-ufrag:(\S+)", section)[1]
        # the page's candidate names the session it belongs to, the line in the description does not
        assert f" generation 0 ufrag {ufrag} network-cost 999" in candidate
        assert "a=" + candidate.replace(f" ufrag {ufrag}", "") in section


ADDRESSES = """
const hosts = async () => {
    const a = new RTCPeerConnection(), b = new RTCPeerConnection(), seen = [];
    a.onicecandidate = b.onicecandidate = ({candidate: c}) => c?.type === 'host' && seen.push(c.address);
    let message = '';
    b.ondatachannel = e => e.channel.onmessage = m => message = m.data;
    const dc = a.createDataChannel('loop');
    dc.onopen = () => dc.send('loopback');
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    const gather = async (pc, desc) => {
        await pc.setLocalDescription(desc);
        for (let i = 0; i < 100 && !pc.localDescription.sdp.includes('a=candidate:'); ++i) await sleep(50);
        return pc.localDescription;
    };
    await b.setRemoteDescription(await gather(a, await a.createOffer()));
    await a.setRemoteDescription(await gather(b, await b.createAnswer()));
    for (let i = 0; i < 80 && !message; ++i) await sleep(100);
    const lines = a.localDescription.sdp.split('\\r\\n').filter(l => / typ host/.test(l)).map(l => l.split(' ')[4]);
    a.close(); b.close();
    return [[...new Set(seen)], [...new Set(lines)], message];
};
const before = await hosts();
(await navigator.mediaDevices.getUserMedia({audio: true})).getTracks().forEach(t => t.stop());
return JSON.stringify([before, await hosts(), await hosts()]);
"""


def test_home_address_after_capture_permission(url):
    """0237: an mDNS name until the page may use a microphone, then the profile's own address, and the peers connect."""
    safari.needs("safari_lan_candidates", "0237")
    device = {"safari_rtc": True, "capture_devices": [("microphone", "MacBook Air Microphone", "")]}
    before, *after = run(url, ADDRESSES, device, permissions={"microphone": "granted"})
    assert len(before[0]) == 2 and all(name.endswith(".local") for name in before[0] + before[1])
    assert before[2] == "loopback"
    for hosts, lines, message in after:
        assert hosts == lines and len(hosts) == 1 and hosts[0].startswith("192.168."), hosts
        assert message == "loopback"
    assert after[0] == after[1]


MIDS = """
const pc = new RTCPeerConnection(), out = [];
const mids = async () => {
    const o = await pc.createOffer();
    out.push([...o.sdp.matchAll(/^a=mid:(.+?)\\r?$/gm)].map(m => m[1]));
    return o;
};
pc.addTransceiver('audio'); pc.createDataChannel('d');
await mids(); await mids();
await pc.setLocalDescription(await mids());
await mids();
pc.addTransceiver('video');
await mids();
pc.close();
return JSON.stringify(out);
"""


def test_mids_of_repeated_offers(url):
    """An offer nobody applied uses its names up; the next one gives new names, and applied sections keep theirs."""
    assert run(url, MIDS) == [["0", "1"], ["2", "3"], ["4", "5"], ["4", "5"], ["4", "5", "6"]]


CALL = """
const a = new RTCPeerConnection(), b = new RTCPeerConnection(), ac = new AudioContext();
const dest = ac.createMediaStreamDestination(), osc = ac.createOscillator();
osc.connect(dest); osc.start(); ac.resume();
const canvas = document.createElement('canvas'), ctx = canvas.getContext('2d');
const timer = setInterval(() => {ctx.fillStyle = Date.now() % 2 ? 'red' : 'blue'; ctx.fillRect(0,0,300,150)}, 40);
const stream = canvas.captureStream(15);
stream.addTrack(dest.stream.getAudioTracks()[0]);
a.addTrack(stream.getAudioTracks()[0], stream);
a.addTrack(stream.getVideoTracks()[0], stream);
let message = '', received = {}, ids = [], channels = [];
b.ondatachannel = e => { channels.push(e.channel); e.channel.onmessage = m => message = m.data; };
const dc = a.createDataChannel('loop');
dc.onopen = () => dc.send('loopback');
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function gather(pc, desc) {
    await pc.setLocalDescription(desc);
    for (let i=0; i<100 && !pc.localDescription.sdp.includes('a=candidate:'); ++i) await sleep(50);
    return pc.localDescription;
}
try {
    await b.setRemoteDescription(await gather(a, await a.createOffer()));
    const answer = await b.createAnswer();
    await a.setRemoteDescription(await gather(b, answer));
    for (let i=0; i<80; ++i) {
        await sleep(250);
        const stats = await b.getStats();
        ids = [...stats.keys()];
        stats.forEach(s => {
            if (s.type === 'inbound-rtp' && s.packetsReceived > 0)
                received[s.kind] = stats.get(s.codecId)?.payloadType;
        });
        if (message && received.audio && received.video) break;
    }
    return JSON.stringify({message, received, ids, state: b.connectionState,
        answer:answer.sdp, local:b.localDescription.sdp, mids:b.getTransceivers().map(t => t.mid)});
} finally {
    clearInterval(timer); osc.stop(); stream.getTracks().forEach(t => t.stop()); ac.close(); a.close(); b.close();
}
"""


def test_safari_audio_video_and_data_loopback(url):
    got = run(url, CALL)
    assert got["message"] == "loopback" and got["state"] == "connected", got
    assert got["mids"] == ["0", "1"]
    assert "a=group:BUNDLE 0 1 2" in got["answer"] and "a=rtpmap:111 opus/48000/2" in got["answer"]
    assert stable(got["answer"]) == stable(got["local"])
    assert got["received"]["audio"] == 111
    video = got["received"]["video"]
    assert video in (96, 98, 100, 102, 35, 104, 108, 114, 37)
    assert f"a=rtpmap:{video} " in got["answer"]
    assert {"P", "T01"} <= set(got["ids"])
    assert all("stats" not in name and "candidate" not in name for name in got["ids"])


def test_older_apple_identity_without_a_codec_capture(url):
    got = run(url, OFFER, version="18.5")
    av1 = "a=rtpmap:37 AV1/90000" in got["offer"]
    assert stable(got["offer"]) == expected_offer(av1)
    assert got["mids"] == ["0", "1"]


# Offer the receiver an extra codec before each of the two it can use.
RESTRICTED = r"""
const a = new RTCPeerConnection(), b = new RTCPeerConnection();
try {
    a.addTransceiver('audio'); a.addTransceiver('video');
    const offer = await a.createOffer();
    const caps = [RTCRtpSender, RTCRtpReceiver].map(r => ['audio','video'].map(k => r.getCapabilities(k)));
    const remote = offer.sdp.replace('SAVPF 0\r\n', 'SAVPF 111 0\r\n')
        .replace('a=rtpmap:0 ', 'a=rtpmap:111 opus/48000/2\r\na=rtpmap:0 ')
        .replace('SAVPF 104\r\n', 'SAVPF 37 38 104\r\n')
        .replace('a=rtpmap:104 ', 'a=rtpmap:37 AV1/90000\r\na=rtpmap:38 rtx/90000\r\na=fmtp:38 apt=37\r\na=rtpmap:104 ');
    await b.setRemoteDescription({type:'offer', sdp:remote});
    const answer = await b.createAnswer();
    await b.setLocalDescription(answer);
    const reoffer = await b.createOffer();
    return JSON.stringify({offer:offer.sdp, remote, answer:answer.sdp,
        local:b.localDescription.sdp, reoffer:reoffer.sdp, caps});
} finally { a.close(); b.close(); }
"""


def test_device_codec_lists_restrict_both_directions_and_remote_offer(url):
    safari.needs("safari_rtc_codecs", "0130")
    mid = "urn:ietf:params:rtp-hdrext:sdes:mid"
    capture = {
        f"{side}.{kind}": {"codecs": [{"mime_type": mime, "clock_rate": rate}], "header_extensions": [mid]}
        for side in ("sender", "receiver")
        for kind, mime, rate in (("audio", "audio/PCMU", 8000), ("video", "video/VP8", 90000))
    }
    device = {"safari_rtc": True, "webrtc_codecs": engines.webrtc_lists(capture)}
    got = run(url, RESTRICTED, device, "27.2")
    assert "SAVPF 111 0" in got["remote"] and "SAVPF 37 38 104" in got["remote"]
    for audio, video in got["caps"]:
        assert [c["mimeType"] for c in audio["codecs"]] == ["audio/PCMU"]
        assert [c["mimeType"] for c in video["codecs"]] == ["video/VP8"]
        assert audio["headerExtensions"] == video["headerExtensions"] == [{"uri": mid}]
    for key in ("offer", "answer", "local", "reoffer"):
        lines = stable(got[key])
        assert [line for line in lines if line.startswith("m=")] == [
            "m=audio 9 UDP/TLS/RTP/SAVPF 0",
            "m=video 9 UDP/TLS/RTP/SAVPF 104",
        ]
        assert [line for line in lines if line.startswith("a=rtpmap:")] == [
            "a=rtpmap:0 PCMU/8000",
            "a=rtpmap:104 VP8/90000",
        ]
        assert [line for line in lines if line.startswith("a=extmap:")] == [f"a=extmap:4 {mid}"] * 2
        assert "apt=37" not in got[key]


def test_device_without_av1_retains_other_payload_and_extension_ids(url):
    safari.needs("safari_rtc_codecs", "0130")
    video = [
        "h264/90000/1/640c",
        "h264/90000/1/42e0",
        "h264/90000/0/640c",
        "h264/90000/0/42e0",
        "h265/90000",
        "vp8/90000",
        "vp9/90000/0",
        "vp9/90000/2",
        "rtx/90000",
        "red/90000",
        "ulpfec/90000",
    ]
    device = {"safari_rtc": True, "webrtc_codecs": {"sender.video": video, "receiver.video": video}}
    got = run(url, OFFER, device, "27.2")
    assert stable(got["offer"]) == stable(got["local"]) == expected_offer(False)
    for _, caps in got["caps"]:
        assert [c["mimeType"] for c in caps["codecs"]] == [
            "video/H264",
            "video/rtx",
            "video/H264",
            "video/H264",
            "video/H264",
            "video/H265",
            "video/VP8",
            "video/VP9",
            "video/VP9",
            "video/red",
            "video/ulpfec",
        ]
