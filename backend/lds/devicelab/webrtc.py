"""WebRTC of a WebKit Device Lab session.

The LDS WebKitGTK prefix has WebRTC on GStreamer's webrtcbin with WebKit's own ICE agent (librice, its sockets in the
network process). Stock, that agent offers every interface address of this host and its STUN server sees this host's
public address, whatever the profile's network. Patch 0009 (LDS_WEBRTC_UDP_RELAY) sends every ICE datagram, and the
names it resolves, to the session's UDP relay (lds.devicelab.tls.Route.udp), which takes the profile's network, and
gives the page its host candidates under an mDNS name, as Safari does without capture permission. WebRTC is on in a
session only with that relay: a session without a route has no RTCPeerConnection.

The report's `network.webrtc_ice` row runs an ICE probe on the engine (a data channel offer; with the STUN server of
Settings → Diagnostics, `stun_server`, when one is set) and checks it: host candidates only under an mDNS name, no
related address, no ICE-TCP, and a server-reflexive address equal to what that STUN server answers through the
session's network (`exit_through`); against the device's own ICE shape from the capture (capabilities.webrtc_ice,
collector 1.2.0) when the snapshot has it.
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from lds.core.errors import LdsError
from lds.devicelab.schemas import ExpectedRow, ReportRow
from lds.network.gateway import is_local_destination
from lds.network.manager import stun_mapped, stun_request
from lds.network.proxies.dialers import DialError
from lds.runtime import webkit
from lds.services.accuracy import Accuracy

PARAMETER = "network.webrtc_ice"
MECHANISM = "NATIVE (LDS WebKitGTK: GStreamer WebRTC, ICE through the session's UDP relay, patch 0009)"
# The addresses a page learns are the device class's on this network (an mDNS host, the network's exit); the candidate
# lines have Safari's form (patches 0126 and 0127), their foundations are librice's own.
ACCURACY: Accuracy = "plausible"
PLAN_REASON = (
    "RTCPeerConnection on the engine's WebRTC (GStreamer, librice): every ICE datagram and name goes through the "
    "session's UDP relay on its network, host candidates carry an mDNS name as Safari's, no ICE-TCP"
)
NO_ROUTE = "WebRTC is on only with the session's UDP relay, and the session has no route: {why}"
LIMITS = "candidate lines have Safari's form with librice's foundations; TURN over TCP/TLS and ICE-TCP are not sent"
if sys.platform == "darwin":  # the Cocoa port: Safari's own libwebrtc, its sockets through the relay (mac 0017)
    MECHANISM = "NATIVE (LDS WebKit: libwebrtc, ICE through the session's UDP relay, native/webkit/mac 0017)"
    ACCURACY = "class"  # Safari's own candidate lines; the addresses are the device class's on this network
    PLAN_REASON = (
        "RTCPeerConnection on the engine's WebRTC (libwebrtc, Safari's): every ICE datagram and name goes through the "
        "session's UDP relay on its network, no interface of this Mac is offered, host candidates carry an mDNS name "
        "that is not announced on this Mac's LAN"
    )
    LIMITS = "IPv4 only; TURN over TCP/TLS and ICE-TCP are not sent"
SAFARI_ICE = {"types": ["host"], "protocols": ["udp"], "host": ["mdns"], "raddr_hidden": True}
# the capture page opens the camera before its ICE probe (collector 1.13+), and WebKit lifts its candidate
# filtering for a page with capture permission (RTCController), so the device's shape lists its own LAN address
CAPTURE_HOSTS = (
    "; the device's page saw {device}: with capture permission (the capture page opens the camera first) Safari lists "
    "the device's own addresses, without it an mDNS name; this check asks for no permission, and with it a session's "
    "page gets a home address made for the profile (0237; else the name either way), never an address of this host"
)
# call_async body: the candidates of a data-channel offer (with one STUN server when set), at most 8 s
PROBE = """const servers = __STUN__ ? [{urls: 'stun:' + __STUN__}] : [];
const pc = new RTCPeerConnection({iceServers: servers});
const lines = [];
pc.onicecandidate = (e) => { if (e.candidate && e.candidate.candidate) lines.push(e.candidate.candidate); };
pc.createDataChannel('lds');
await pc.setLocalDescription(await pc.createOffer());
await new Promise((done) => { const t = setTimeout(done, 8000);
  pc.onicegatheringstatechange = () => { if (pc.iceGatheringState === 'complete') { clearTimeout(t); done(); } }; });
pc.close();
return JSON.stringify(lines);"""


def plan_shape(device: Any) -> tuple[dict[str, Any], str]:
    """The ICE shape a session's page gets against the device's (capabilities.webrtc_ice; Safari's default when not
    captured), and a note when the device's page saw addresses (capture permission), which LDS never gives."""
    if not isinstance(device, dict):
        return SAFARI_ICE, ""
    if set(device.get("host") or []) - {"mdns"}:
        return {**device, "host": ["mdns"]}, CAPTURE_HOSTS.format(device=json.dumps(device))
    return device, ""


def parse(lines: list[str]) -> list[dict[str, str]]:
    """Each candidate line's type, transport, address and related address ("" when it names none)."""
    out = []
    for line in lines:
        t = line.removeprefix("a=").split()
        if len(t) < 8 or t[6] != "typ":
            continue
        raddr = t[t.index("raddr") + 1] if "raddr" in t[8:-1] else ""
        out.append({"type": t[7], "protocol": t[2].lower(), "address": t[4], "raddr": raddr})
    return out


def _kind(address: str) -> str:
    return "mdns" if address.endswith(".local") else "ipv6" if ":" in address else "ipv4"


def shape(cands: list[dict[str, str]]) -> dict[str, Any]:
    """The capture page's ICE shape (capabilities.webrtc_ice) of these candidates."""
    return {
        "types": sorted({c["type"] for c in cands}),
        "protocols": sorted({c["protocol"] for c in cands}),
        "host": sorted({_kind(c["address"]) for c in cands if c["type"] == "host"}),
        "raddr_hidden": all(c["raddr"] in ("", "0.0.0.0", "::") for c in cands),  # noqa: S104 - an address, not a bind
    }


async def exit_through(route: Any, stun: str) -> str | None:
    """The address the STUN server `stun` ("host:port") answers through the session's UDP, as the engine's ICE agent
    gets it, by the relay's tiers (lds.network.udp_relay.StunPlan): that server through the proxy where it carries the
    port, else a tier-2 server's answer through it, else tier 3's exit IP; None when nothing answers."""
    relay = getattr(route, "udp", None)
    if relay is None or not stun:
        return None
    plan = relay.stun
    host, _, port = stun.rpartition(":")
    asked = []
    if relay._open is not None:
        asked = [(host, int(port))] if not relay.ports or int(port) in relay.ports else []
        for server in plan.servers if plan is not None else []:
            h, _, p = server.rpartition(":")
            asked += [(h, int(p))] if not relay.ports or int(p) in relay.ports else []
    for h, p in asked:
        if (got := await _ask(relay, h, p)) is not None:
            return got
    return plan.exit_ip if plan is not None else None


async def _ask(relay: Any, host: str, port: int) -> str | None:
    """The mapped address a STUN server answers through the relay's association, None without an answer."""
    try:
        addresses = await relay._resolve(host) if not host.replace(".", "").isdigit() else [host]
        if not addresses or (relay.block_local and is_local_destination(addresses[0])):
            return None  # the relay would drop the engine's datagrams to it too (block_local_destinations)
        session = await relay._open()
    except (LdsError, OSError, DialError):
        return None
    try:
        tid, packet = stun_request()
        for _ in range(3):
            session.send(addresses[0], port, packet)
            try:
                _h, _p, reply = await session.recv(timeout=3)
                return stun_mapped(reply, tid)[0]
            except (DialError, LdsError):
                continue
        return None
    finally:
        await session.close()


def tiers(route: Any) -> str:
    """Which tiers answered the engine's STUN requests in the session (the relay's counts), for the row's reason."""
    from lds.devicelab.tls import UDP_DIRECT

    relay = getattr(route, "udp", None)
    stats = getattr(relay, "stats", None) or {}
    used = [f"tier {n} ×{stats[f'stun_tier{n}']}" for n in (1, 2, 3) if stats.get(f"stun_tier{n}")]
    plan = getattr(relay, "stun", None)
    if plan is None:
        return "STUN tiers off (webrtc_no_udp hide)" if relay is not None and route.udp_path != UDP_DIRECT else ""
    return "STUN answered by " + (", ".join(used) if used else "no tier")


def probe(env: dict[str, Any], route: Any, stun: str, **run: Any) -> list[str]:
    """The ICE candidate lines the engine gives a page in this session (WebRTC through the route's relay)."""
    script = PROBE.replace("__STUN__", json.dumps(stun or ""))
    out = webkit.run(env, "about:blank", action="call_async", script=script, build_features=("webrtc",),
                     webrtc_relay=route.udp_port, proxy=route.url, timeout_ms=20000, **run)  # fmt: skip
    found = json.loads(out["result"])
    return [str(x) for x in found] if isinstance(found, list) else []


def report_row(planned: ExpectedRow, route: Any, lines: list[str] | str, stun: str, expected: str | None) -> ReportRow:
    """The session's ICE against the plan (the device's ICE shape when captured) and the network's exit. `lines`: the
    probe's candidates, or why it did not run."""
    base = planned.model_dump(exclude={"plan", "mechanism", "reason", "alternative", "accuracy"})
    if isinstance(lines, str):
        return ReportRow(**base, mechanism="UNSUPPORTED", result="UNSUPPORTED", reason=lines)
    cands = parse(lines)
    seen = shape(cands)
    srflx = sorted({c["address"] for c in cands if c["type"] == "srflx"})
    observed = {**seen, "srflx": srflx}
    from lds.devicelab.tls import NO_UDP

    path = route.udp_path or f"no UDP: {NO_UDP.get(route.udp_none, route.udp_none)}"
    # tier 3 (StunPlan): the relay answers a STUN request with the exit IP where the network carries no UDP
    answers = route.udp_path or getattr(getattr(getattr(route, "udp", None), "stun", None), "exit_ip", None)
    problems = []
    if not cands:
        problems.append("the engine gathered no candidate")
    if any(k != "mdns" for k in seen["host"]):
        problems.append("a host candidate carries an address instead of an mDNS name")
    if not seen["raddr_hidden"]:
        problems.append("a candidate names its related address")
    if "tcp" in seen["protocols"]:
        problems.append("an ICE-TCP candidate")
    if stun and answers and srflx != ([expected] if expected else []):
        problems.append(
            f"server-reflexive {srflx or 'none'}, the STUN server sees the network as {expected or 'nothing'}"
        )
    if not answers and srflx:
        problems.append(f"server-reflexive {srflx} on a network that carries no UDP")
    want, note = plan_shape(planned.source)
    # The capture has no ICE servers. Only the optional STUN probe can add a server-reflexive candidate.
    types = [t for t in seen["types"] if not (stun and t == "srflx")]
    if types != want.get("types") or any(want.get(k) != seen[k] for k in ("host", "protocols", "raddr_hidden")):
        problems.append(f"the device's ICE shape is {json.dumps(want)}")
    checked = (
        f"STUN {stun}: exit {expected}" if stun else "no STUN server set (Settings → Diagnostics): exit not checked"
    )
    used = tiers(route)
    reason = f"{PLAN_REASON}{note}; UDP: {path}; {checked}{'; ' + used if used else ''}; {LIMITS}"
    if problems:
        return ReportRow(**base, observed=observed, mechanism=MECHANISM, accuracy=ACCURACY, result="MISMATCH",
                         reason=f"{'; '.join(problems)}; {reason}")  # fmt: skip
    return ReportRow(**base, observed=observed, mechanism=MECHANISM, accuracy=ACCURACY, result="APPLIED",
                     reason=reason)  # fmt: skip


async def check(route: Any, env: dict[str, Any], planned: ExpectedRow, stun: str) -> ReportRow:
    """Probe and report, for a session whose plan has the row."""
    expected = await exit_through(route, stun)
    try:
        lines: list[str] | str = await asyncio.to_thread(probe, env, route, stun)
    except (RuntimeError, ValueError) as e:
        lines = f"the ICE probe did not run on WebKit: {e}"[:300]
    return report_row(planned, route, lines, stun, expected)
