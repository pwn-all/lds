"""WebRTC UDP by route in a real LDS profile on the LDS Chromium build.

R3: Chromium's disable_non_proxied_udp disables WebRTC UDP whether or not there is a proxy (P2PPortAllocator sets
PORTALLOCATOR_DISABLE_UDP | _STUN | _UDP_RELAY), so a direct profile with it gathers nothing over UDP (Twilio's network
test: TURN UDP fails). webrtc_policy auto gives a direct route default_public_interface_only: a STUN server on this
machine gets the request. Pages come from a local HTTP server; the STUN server is the test lab's. Runs as a regular
user (sandbox); LDS_NATIVE_CHROME selects the build.
"""

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lds.runtime import control
from tests.conftest import NATIVE_CHROME, chromium_or_skip, lds_build_json

NATIVE = Path(os.environ.get("LDS_NATIVE_CHROME", NATIVE_CHROME))


def _features() -> set[str]:
    try:
        return set(json.loads(lds_build_json(NATIVE).read_text())["features"])
    except (OSError, ValueError, KeyError):
        return set()


pytestmark = [pytest.mark.chromium, pytest.mark.skipif(not _features(), reason="no LDS Chromium build")]

# ICE gathering against one STUN server: the candidates' types and protocols, once gathering completes (or 8 s).
GATHER = """async stun => {
  const pc = new RTCPeerConnection({iceServers: [{urls: stun}]});
  const seen = [];
  pc.onicecandidate = e => { if (e.candidate) seen.push([e.candidate.type, e.candidate.protocol]); };
  pc.createDataChannel('x');
  await pc.setLocalDescription(await pc.createOffer());
  await new Promise(r => { pc.onicegatheringstatechange = () => pc.iceGatheringState === 'complete' && r();
                           setTimeout(r, 8000); });
  pc.close();
  return seen; }"""


class _Page(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"<!doctype html><title>udp</title>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def settings(settings):
    settings.chromium_path = NATIVE
    return settings


@pytest.fixture
def page():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()


async def gather(api, container, page, stun, env):
    build = {b["path"]: b for b in (await api.get("/browser-builds")).json()}[str(NATIVE.resolve())]
    p = (await api.post("/profiles", json={"name": "r3", "browser_build_id": build["id"], "environment": env})).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    try:
        sock = container.browsers.socket_path(p["id"])
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        js = f"({GATHER})({json.dumps(stun)})"
        return p, await control.call(sock, "evaluate", {"expression": js})
    finally:
        await api.post(f"/profiles/{p['id']}/stop")


async def test_direct_profile_sends_webrtc_udp_with_auto_and_none_with_disable_non_proxied_udp(
    api, container, lab, page
):
    """Measured: the same direct profile, the same STUN server on this machine. disable_non_proxied_udp (the old
    default) sends it nothing and gathers no UDP candidate; auto (the new default) asks it and gathers over UDP."""
    chromium_or_skip()
    await lab.start_stun()
    stun = "stun:{}:{}".format(*lab.endpoints["stun"])

    p, seen = await gather(api, container, page, stun, {"webrtc_policy": "disable_non_proxied_udp"})
    assert not [c for c in seen if c[1] == "udp"] and not lab.stats.stun_from, seen

    p, seen = await gather(api, container, page, stun, {})
    assert p["environment"]["webrtc_policy"] == "auto"
    assert lab.stats.stun_from, "auto on a direct route: the STUN server got a binding request"
    assert [c for c in seen if c[1] == "udp"], seen
