"""Launch spec handed from `lds serve` to `lds-runtime` (file 0600, deleted on read: it holds secrets)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field


class RuntimeSpec(BaseModel):
    profile_id: str
    chrome_path: str
    args: list[str]
    # switches the runtime hands Chromium in a 0600 file of TMPDIR (--lds-switches-file), not on its command line
    file_switches: dict[str, str] = Field(default_factory=dict)
    env: dict[str, str]
    user_data_dir: str
    lock_path: str
    log_dir: str
    socket_path: str
    status_path: str
    environment: dict[str, Any]
    font_substitutions: dict[str, str] = Field(default_factory=dict)
    permissions: dict[str, str] = Field(default_factory=dict)  # content settings (emulation.permission_prefs)
    prefs: dict[str, Any] = Field(default_factory=dict)  # merged into Default/Preferences
    start_urls: list[str] = Field(default_factory=list)
    gateway: dict[str, Any] | None = None  # resolved dialer spec (contains credentials)
    # automation.cdp_enabled: the token relay multiplexes clients over the DevTools pipe (no debugging port); pages
    # keep navigator.webdriver true. Off: --disable-blink-features=AutomationControlled
    cdp_relay: bool = False
    # automation.stealth with the relay: navigator.webdriver stays false (the stock switch above) and
    # --lds-automation-stealth (patch 0063) is on the command line
    automation_stealth: bool = False
    input_speed: float | None = None  # automation.input_speed: the agent's natural input (lds.runtime.input)
    headless: bool = False
    # no display on this machine: an LDS-managed Xvfb for this run {"xvfb": path, "width": px, "height": px}
    display: dict[str, Any] | None = None
    # where the window is (BrowserRuntimeManager.display_mode): "display" (the server's own), "desktop" (this user's
    # desktop session, `desktop` naming it: lds.platform.desktop), "xvfb", "private" (Windows: a window station of the
    # runtime's own, lds.platform.windows.use_private_desktop) or "headless"
    display_mode: str = "display"
    desktop: str | None = None
    # what draws its WebGL (gpu.rendering): this host's GPU by its renderer string, SwiftShader, or off
    webgl_rendering: str | None = None
    native_features: list[str] = Field(default_factory=list)  # applied by an LDS-patched Chromium itself
    stop_timeout_s: float = 10.0
    # Set when the runtime lives in a profile network namespace and reaches its proxy through lds-helper.
    helper_socket: str | None = None
    udp_tun: str | None = None  # tun device whose UDP the runtime relays through the SOCKS5 proxy
    namespace_udp: bool = False  # OS isolation: the launch chose a UDP relay device for the namespace (prepare)
    # proxy mode with an LDS-patched Chromium (--lds-udp-relay): WebRTC UDP through the SOCKS5 proxy ("relay"), the
    # same to ports 80/443 only ("web_ports": the proxy relays no other), or names through the proxy and no UDP at all
    # ("resolve_only": the proxy carries no UDP)
    udp_relay: Literal["relay", "web_ports", "resolve_only"] | None = None
    # the relay's answer to a page's STUN the proxy does not carry (webrtc_no_udp "exit_ip"): lds.network.udp_relay
    # StunPlan's {"exit_ip": the exit check's IP or None, "servers": Settings → Network stun_redirect_servers}
    stun_plan: dict[str, Any] | None = None
    block_local_destinations: bool = True  # Settings → Network: gateway and UDP relays refuse local destinations
    # the gateway's upstream is direct or on this host or its LAN (gateway.upstream_is_local): only then are local
    # destinations through it this host's, and the gateway refuses them
    upstream_local: bool = True
    local_state: dict[str, Any] = Field(default_factory=dict)  # merged into <user_data_dir>/Local State
    # resolve WebRTC names through the proxy: the network's DNS servers, then the fallbacks of Settings → Network
    # ("ip[:port]" over TCP or an https:// DoH URL); with a UDP tun, the namespace's resolvers (its resolv.conf)
    dns_servers: list[str] = Field(default_factory=list)
    # the network's own DNS servers alone: the gateway resolves page names with them through the proxy (tcp_ip-4)
    name_servers: list[str] = Field(default_factory=list)
    # the logical CPUs Chromium's process tree may run on (resource_limits.cpu_cores, lds.platform.cpu_affinity)
    cpu_affinity: list[int] = Field(default_factory=list)
    blocklists: list[str] = Field(default_factory=list)  # files of domains the gateway refuses (tracker blocking)
    audio: dict[str, Any] | None = None  # virtual microphone and speakers (lds.media.audio), with "dir"


def write_spec(path: Path, spec: RuntimeSpec) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(spec.model_dump_json())


def read_status(path: Path) -> dict[str, Any] | None:
    try:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return data
    except (OSError, ValueError):
        return None
