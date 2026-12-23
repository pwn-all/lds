"""BrowserRuntimeManager: Chromium builds, launch specs, runtime hosts, adoption after restarts."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import json
import os
import shutil
import signal
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import psutil
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from sqlalchemy import select

from lds.core.config import Settings
from lds.core.errors import Conflict, LdsError
from lds.core.events import EventBus
from lds.core.logging import get_logger
from lds.core.paths import ensure_private_dir, run_dir
from lds.core.states import STARTABLE
from lds.media.audio import audio_devices_switch, render_wav, silent_wav
from lds.media.cameras.manager import CLASS_CAMERA, file_cameras_switch
from lds.models.db import Database
from lds.models.orm import BrowserBuild, Profile, RuntimeInstance
from lds.network import settings as net_settings
from lds.network.gateway import upstream_is_local
from lds.network.manager import NetworkManager
from lds.platform import cpu_affinity, desktop
from lds.runtime import control
from lds.runtime.browser import discovery, emulation, gpu
from lds.runtime.display import screen_size, window_extent, xvfb_path
from lds.runtime.spec import RuntimeSpec, read_status, write_spec
from lds.schemas.environment import BrowserEnvironmentConfig, FontSet, resolve_for_build
from lds.schemas.network import NetworkTestRequest
from lds.schemas.profile import MediaConfig, StorageConfig
from lds.security.crypto import open_data_key
from lds.services import apple_names, chrome_ranges, data_lock, exit_locale
from lds.services.audit import AuditManager
from lds.services.consistency import (
    BATTERY_UNSUPPORTED,
    BUILD_UNVERIFIED,
    DEVICE_LAB_GROUP,
    FAIL_CLOSED,
    GEOLOCATION_UNSUPPORTED,
    IDENTITY_HINT,
    IDENTITY_UNSUPPORTED,
    NO_BUCKET,
    NO_BUCKET_HINT,
    NO_BUILD,
    NO_BUILD_HINT,
    NOISE_HINT,
    NOISE_REALTIME_UNSUPPORTED,
    NOISE_UNSUPPORTED,
    PROXY_MODE_KINDS,
    READBACK_HINT,
    READBACK_UNSUPPORTED,
    STEALTH_UNSUPPORTED,
    STRIP_UNSUPPORTED,
    UNVERIFIED_HINT,
    WEBRTC_OFF_UNSUPPORTED,
    WIDEVINE_UNSUPPORTED,
    Context,
    automation_stealth,
    ip_family,
)
from lds.services.data_lock import profile_in_use
from lds.services.profiles import ProfileManager
from lds.services.scheduler import ResourceScheduler

log = get_logger(__name__)
_PASS_ENV = ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
_WIN_PASS_ENV = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "PROGRAMDATA", "PROGRAMFILES",
                 "PROGRAMFILES(X86)", "COMMONPROGRAMFILES", "ALLUSERSPROFILE", "NUMBER_OF_PROCESSORS",
                 "PROCESSOR_ARCHITECTURE", "USERNAME", "USERDOMAIN")  # fmt: skip
UNSEALED = "the profile's data stays unencrypted until its next run ends or the server restarts"
# proxy mode: Chromium resolves no name on this host but the gateway's address (stock switch, NATIVE)
HOST_RESOLVER_RULES = "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"
WEBRTC_UDP = {  # real routing and dropping of datagrams, not reported values: NATIVE (LDS patch)
    "relay": "NATIVE (LDS patch, --lds-udp-relay): WebRTC UDP through the SOCKS5 proxy, names resolved through it",
    "relay_no_udp": "NATIVE (LDS patch, --lds-udp-relay): WebRTC sends no UDP (webrtc_policy disable_non_proxied_udp); "
    "the relay carries only names{quic} through the SOCKS5 proxy",
    "web_ports": "NATIVE (LDS patch, --lds-udp-relay): WebRTC UDP through the SOCKS5 proxy to ports 80/443 only (the "
    "network check found it relays no other): a TURN server on 443/udp works, TURN on other ports gets no reply",
    "web_ports_no_udp": "NATIVE (LDS patch, --lds-udp-relay): no WebRTC UDP, because the network check found the "
    "proxy relays UDP only to ports 80/443 and STUN/TURN use other ports (webrtc_policy disable_non_proxied_udp: "
    "calls use TURN over TCP through the proxy); the relay carries names{quic} through the proxy. A TURN server on "
    "443/udp would pass the proxy: webrtc_policy default_public_interface_only lets WebRTC use it",
    "resolve_only": "NATIVE (LDS patch, --lds-udp-relay): no WebRTC UDP (the proxy carries none), names resolved "
    "through the proxy",
    "off": "NATIVE (LDS patch, --lds-webrtc-off): no WebRTC, so no UDP to relay",
    "": "NATIVE: webrtc.ip_handling_policy pref only (the build has no udp_relay feature)",
}


def direct_doh(config: dict[str, Any]) -> str:
    """A direct network's DoH templates (its dns_servers' https:// entries) as Chromium's Local State takes them: space
    separated (a template without {?dns} is asked with POST); "" without one."""
    return " ".join(s for s in config.get("dns_servers") or [] if s.startswith("https://"))


def webrtc_udp_label(spec: RuntimeSpec) -> str:
    """isolation_effective.webrtc_udp of a gateway profile in process isolation: the real reason there is or is not
    a relay (in process isolation `udp_relay` is None only for WebRTC off or a build without udp_relay). With
    disable_non_proxied_udp Chromium's port allocator sends no UDP at all, relay or not."""
    policy = (spec.prefs.get("webrtc") or {}).get("ip_handling_policy")
    if spec.udp_relay in {"relay", "web_ports"} and policy == "disable_non_proxied_udp":
        quic = " and QUIC" if "--lds-quic-relay" in spec.args else ""
        return WEBRTC_UDP["relay_no_udp" if spec.udp_relay == "relay" else "web_ports_no_udp"].format(quic=quic)
    return WEBRTC_UDP[spec.udp_relay or ("off" if "--lds-webrtc-off" in spec.args else "")] + stun_tiers(spec)


def stun_tiers(spec: RuntimeSpec) -> str:
    """What the relay does with a page's STUN request (lds.network.udp_relay.StunPlan): the tiers a session can use."""
    if not spec.udp_relay or (spec.prefs.get("webrtc") or {}).get("ip_handling_policy") == "disable_non_proxied_udp":
        return ""
    plan = spec.stun_plan
    if plan is None:
        return "; webrtc_no_udp hide: a STUN request the proxy does not carry gets no answer (no srflx candidate)"
    tier3 = (
        "tier 3: the relay answers with the exit check's IP and a port of its own"
        if plan.get("exit_ip")
        else "no tier 3: no exit check saw the exit's IP"
    )
    if spec.udp_relay == "resolve_only":
        return f"; a page's STUN request: {tier3}"
    tier2 = (
        f"tier 2: through the proxy to {', '.join(plan['servers'])} (the real mapped address, from the server asked)"
        if plan.get("servers")
        else "no tier 2 (Settings → Network has no STUN redirect server)"
    )
    first = "to another port" if spec.udp_relay == "web_ports" else "the server does not answer through the proxy"
    return f"; a page's STUN request: tier 1 through the proxy; where {first}: {tier2}; then {tier3}"


def quic_label(spec: RuntimeSpec) -> str:
    """isolation_effective.quic of a gateway profile in process isolation: QUIC through the relay, or why not."""
    if "--lds-quic-relay" in spec.args:
        web = " (the proxy relays UDP to ports 80/443 only, where QUIC goes)" if spec.udp_relay == "web_ports" else ""
        return "NATIVE (LDS patch, --lds-quic-relay): QUIC/HTTP-3 through the SOCKS5 proxy's UDP, by the relay" + web
    if "--disable-quic" in spec.args:
        return "NATIVE (--disable-quic): no QUIC, every request over TCP through the proxy"
    why = (
        "the build has no quic_udp_relay feature"
        if "quic_udp_relay" not in spec.native_features
        else "the proxy relays no UDP"
        if spec.udp_relay == "resolve_only"
        else "the network check got no QUIC reply through the proxy"
        if spec.udp_relay
        else "WebRTC is off, so no UDP relay runs"
    )
    return f"NATIVE: no QUIC through a proxy, as in stock Chromium ({why}); HTTP/3 sites load over TCP"


WIDEVINE_HINT = "latest-component-updated-widevine-cdm"  # chrome_paths.cc FILE_COMPONENT_WIDEVINE_CDM_HINT


def newest_cdm(where: Path) -> Path | None:
    """The newest Widevine CDM version directory in `where` (a profile's WidevineCdm, LDS's cache) with its manifest."""

    def version(d: Path) -> tuple[int, ...]:
        return tuple(int(x) for x in d.name.split(".")) if all(x.isdigit() for x in d.name.split(".")) else ()

    try:
        cdms = [d for d in where.iterdir() if d.is_dir() and version(d) and (d / "manifest.json").is_file()]
    except OSError:
        return None
    return max(cdms, key=version, default=None)


def keep_widevine(user_data: Path, cache: Path) -> None:
    """The Widevine CDM Chromium's component updater installed in a profile into LDS's cache: the component installer's
    newest version directory there (Linux's hint file names it too; macOS and Windows register the CDM at runtime and
    write none). An ephemeral profile (every Device Lab session) starts without it, and the CDM arrives during a run
    (Linux loads it only on the next): without the cache such a profile never has Widevine when the page asks
    (capabilities.eme MISMATCH)."""
    src = newest_cdm(user_data / "WidevineCdm")  # only a CDM inside this profile
    if src is None or (cache / src.name).exists():
        return  # once per version
    ensure_private_dir(cache)
    tmp = cache / f".{src.name}.partial"
    shutil.rmtree(tmp, True)
    shutil.copytree(src, tmp, symlinks=False)
    tmp.rename(cache / src.name)


def seed_widevine(user_data: Path, cache: Path) -> None:
    """A profile without a CDM of its own gets the newest cached one and Chromium's hint file naming it,
    so the CDM loads on this run, as it would on a profile's second run (macOS and Windows: their component installer
    registers the version directory at start, the hint file is Linux's)."""
    base = user_data / "WidevineCdm"
    if (base / WIDEVINE_HINT).exists() or (newest := newest_cdm(cache)) is None:
        return
    ensure_private_dir(base)
    shutil.copytree(newest, base / newest.name, symlinks=False, dirs_exist_ok=True)
    (base / WIDEVINE_HINT).write_text(json.dumps({"Path": str(base / newest.name)}), encoding="utf-8")


async def exit_ip(networks: Any, network_id: str | None, start_check: dict[str, Any] | None = None) -> str | None:
    """The exit IP of a profile's route as exit_place takes it: the check on start's, else the network's last check's
    (an IPv4 address; None without one): what the WebRTC relay's tier 3 answers a page's STUN with."""
    ip = ((start_check or {}).get("summary") or {}).get("ip")
    if not ip and network_id is not None:
        with contextlib.suppress(LdsError):
            ip = (await networks.exit_location(network_id) or {}).get("ip")
    with contextlib.suppress(ValueError, TypeError):
        return str(ipaddress.IPv4Address(ip))
    return None


async def plan_stun(
    networks: Any, no_udp: str | None, network_id: str | None, start_check: dict[str, Any] | None, servers: list[str]
) -> dict[str, Any] | None:
    """The relay's StunPlan (lds.network.udp_relay) for a profile whose WebRTC UDP goes to an LDS relay (`no_udp`: its
    webrtc_no_udp, None the default; `servers`: Settings → Network stun_redirect_servers): None with hide (a page's STUN
    the proxy does not carry gets no answer, the older behaviour). Chromium's launch and a WebKit session's route."""
    if (no_udp or "exit_ip") != "exit_ip":
        return None
    return {"exit_ip": await exit_ip(networks, network_id, start_check), "servers": list(servers)}


def udp_relayed(start_check: dict[str, Any] | None, net: Any = None, key: str = "udp") -> str | None:
    """What the check on start saw the SOCKS5 proxy relay (summary `udp`: full, web_ports: 80/443 only, none; `quic`:
    ok, failed); without one, what the network's last check saw (as validation tells it). None: no check tested it
    (no STUN server or QUIC probe in Settings → Diagnostics, not SOCKS5 with udp_associate)."""
    for report in (start_check, net.last_test if net is not None else None):
        found = ((report or {}).get("summary") or {}).get(key)
        if found in {"full", "web_ports", "none", "ok", "failed"}:
            return str(found)
    return None


def sweep_tmp(run: Path, running: set[str]) -> list[str]:
    """Remove the t-<id> TMPDIRs and a-<id> audio dirs under `run` of every profile not in `running`."""
    keep = {f"{p}{i[:13]}" for i in running for p in ("t-", "a-")}
    gone = sorted(d.name for d in run.glob("[ta]-*") if d.is_dir() and d.name not in keep)
    for name in gone:
        shutil.rmtree(run / name, ignore_errors=True)
    return gone


def binaries_digest(build: BrowserBuild) -> str | None:
    """What a GPU baseline was measured with: the build's binaries where its manifest lists them (a Mac app's
    framework, Windows' chrome.dll: the launcher whose chrome_sha256 the manifest names stays the same across
    rebuilds), else chrome_sha256 (Linux's chrome is the browser)."""
    info = build.lds_patch or {}
    files = info.get("binaries_sha256")
    if isinstance(files, dict) and files:
        return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    return info.get("chrome_sha256")


def _raster_arches(build: BrowserBuild) -> list[str]:
    """The raster classes (patch 0031) this build has and this CPU runs, and with patch 0071 x86-64-v3 with each
    vendor's estimates ("x64-ml3+intel"); none for a build without patch 0031."""
    features = (build.lds_patch or {}).get("features", [])
    if "raster_arch" not in features:
        return []
    needs = emulation.raster_cpu(features)
    arches = [a for a in needs if not emulation.cpu_missing(a, needs)]
    if "raster_vendor" in features and "x64-ml3" in arches:
        arches += ["x64-ml3+intel", "x64-ml3+amd"]
    return arches


def display_available() -> bool:
    if sys.platform.startswith("linux"):
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    if sys.platform == "win32":  # a service or an SSH session has no desktop a window shows on
        from lds.platform import windows

        return windows.interactive_desktop()
    if sys.platform == "darwin":  # likewise outside the logged-in user's window server session
        from lds.platform import macos

        return macos.gui_session()
    return True


HEADED = {"display", "desktop", "private"}  # the modes validation counts as a display (Xvfb: virtual_display)


def display_mode(
    desktop_session: bool, env: BrowserEnvironmentConfig | None = None
) -> tuple[str, desktop.Desktop | None]:
    """Where a session's browser runs (RuntimeSpec.display_mode): this process' display; else
    this user's own desktop session, a physical window there (LDS outside it: over SSH, as a service); else an
    LDS-managed Xvfb, or on Windows a window station of its own (headed: fewer headless traits) when the profile's
    window fits its screen (Windows clamps a larger one: its outer size would not be the profile's); else headless.
    The profile's headless wins; `desktop_session` off (Settings; the tests): neither the desktop nor the station."""
    headless = env.headless if env is not None else None
    if headless:
        return "headless", None
    if display_available():
        return "display", None
    if desktop_session and (desk := desktop.find()) is not None:
        return "desktop", desk
    if xvfb_path():
        return "xvfb", None
    if desktop_session and sys.platform == "win32":
        from lds.platform import windows

        screen = windows.private_desktop_screen()
        right, bottom = window_extent(env) if env is not None else (0, 0)
        if screen and right <= screen[0] and bottom <= screen[1]:
            return "private", None
    # headed asked for without a display: as before (validation's no_display)
    return ("display" if headless is False else "headless"), None


def gpu_context(mode: str, desk: desktop.Desktop | None) -> str:
    """The launch context a GPU probe is kept for (gpu.Baselines): the display mode, on Windows with
    the connection of the session a window shows in (an RDP session's default adapter is software, the console's the
    GPU). Each context's GPU is probed where its sessions run: a Windows desktop session's through its relay."""
    if sys.platform == "win32" and mode in ("display", "desktop"):
        from lds.platform import windows

        return f"{mode}:{windows.session_protocol(int(desk.session) if desk else None)}"
    return mode


async def _probe_in(path: Path, ctx: str, desk: desktop.Desktop | None) -> dict[str, Any] | None:
    """gpu.probe where `ctx`'s sessions run: a Windows or macOS desktop session's (headless there, no window flashes on
    the person's desktop; that session's adapter all the same) and a Windows window station of its own through
    `python -m lds.runtime.browser.gpu`, a Linux desktop session headed on its display, else in this process."""
    mode = ctx.split(":")[0]
    if mode in ("desktop", "private") and (mode == "private" or (desk is not None and desk.relayed)):
        argv = [sys.executable, "-m", "lds.runtime.browser.gpu", str(path), "headless" if mode == "desktop" else mode]
        proc: Any
        if desk is not None and mode == "desktop":
            proc = await desktop.open_pipes(desk.session, argv, dict(os.environ), desktop.BACKEND)
        else:
            proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL,
                                                        stdout=asyncio.subprocess.PIPE, cwd=desktop.BACKEND,
                                                        stderr=asyncio.subprocess.DEVNULL,
                                                        creationflags=0x08000000)  # fmt: skip
        line = b""
        try:
            with contextlib.suppress(TimeoutError):
                line = await asyncio.wait_for(proc.stdout.readline(), 120)
                await asyncio.wait_for(proc.wait(), 15)  # it has stopped its Chromium: let it remove the directory
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        with contextlib.suppress(ValueError):
            seen = json.loads(line or b"null")
            return seen if isinstance(seen, dict) else None
        return None
    if mode == "desktop" and desk is not None:  # Linux: headed on the session's display
        return await gpu.probe(path, True, how="display", env=desk.env)
    return await gpu.probe(path, mode == "display", how=mode if mode in ("display", "xvfb", "headless") else None)


async def windows_instance_rules_here() -> str:
    """emulation.windows_instance_rules of this Windows host's fonts under the build's own configuration ("": no named
    instance needs a name, or the build has no fontconfig library)."""
    from lds.platform import fontconfig

    dll = fontconfig.library_path()
    if dll is None:
        return ""
    system = {"FONTCONFIG_FILE": str(fontconfig.system_conf())}
    _rc, out = await asyncio.to_thread(fontconfig.emulate, ["fc-list", "-f", emulation.INSTANCE_FORMAT], system, dll)
    return emulation.windows_instance_rules(out)


class BrowserRuntimeManager:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        bus: EventBus,
        audit: AuditManager,
        profiles: ProfileManager,
        networks: NetworkManager,
        scheduler: ResourceScheduler,
    ) -> None:
        self.settings = settings
        self.db = db
        self.bus = bus
        self.audit = audit
        self.profiles = profiles
        self.networks = networks
        self.scheduler = scheduler
        self.run_dir = run_dir(settings.data_dir)
        self._watchers: dict[str, asyncio.Task[None]] = {}
        self._exit_followers: dict[str, asyncio.Task[None]] = {}  # a rotating proxy's exit re-check
        self._stop_requested: set[str] = set()
        self.isolation: Any = None  # OS isolation provider (Linux netns via lds-helper), set by the container
        self.camera_flags: Any = None  # callable(profile) -> list[str], set by the camera manager
        self.gpu = gpu.Baselines(settings.data_dir)  # what WebGL each build showed on this machine
        self._probes: dict[tuple[str, str], asyncio.Task[None]] = {}  # (build id, launch context)
        self._probe_failed: dict[tuple[str, str], str | None] = {}  # (build, context) -> the binary whose probe failed
        self.font_library: Any = None  # Device Lab's FontLibrary: the Linux desktop fonts of host-identity profiles
        # profile id -> the exit's values its last launch applied (follow_exit): what a Device Lab verify expects
        self.exit_applied: dict[str, dict[str, Any]] = {}
        self.start_warnings: dict[str, str] = {}  # profile id -> what its last launch could not apply (located_exit)

    # ---- builds -----------------------------------------------------------------
    async def refresh_builds(self) -> list[BrowserBuild]:
        extra = [self.settings.chromium_path] if self.settings.chromium_path else []
        found = discovery.candidate_paths(extra)
        async with self.db.session() as s:
            known = {b.path: b for b in (await s.scalars(select(BrowserBuild))).all()}
            seen = set()
            for f in found:
                version = await discovery.read_version(f.path)
                if version is None:
                    continue
                key = str(f.path)
                seen.add(key)
                row = known.get(key)
                if row is None:
                    row = BrowserBuild(path=key, version=version, major=int(version.split(".")[0]))
                    s.add(row)
                row.version, row.major, row.available = version, int(version.split(".")[0]), True
                row.lds_patch = await asyncio.to_thread(discovery.lds_patch_info, f.path)  # hashes the binary
                # labels follow this refresh: a build that stopped being the configured one loses the mark
                row.source = f.source
                row.name = discovery.build_name(f.path, version, row.lds_patch, f.source == "configured")
            for key, row in known.items():
                if key in seen:
                    continue
                if row.source != "imported":
                    row.available = Path(key).is_file()
                if Path(key).is_file():  # imported or no longer discovered: its labels follow the binary too
                    row.lds_patch = await asyncio.to_thread(discovery.lds_patch_info, Path(key))
            await s.commit()
        builds = await self.list_builds()
        ctx, desk = self.launch_context()
        for b in builds:  # registration: what WebGL a new or rebuilt binary gets here now, in the background
            if b.available and not discovery.refusal(b.lds_patch) and not self._gpu_current(b, ctx):
                self._probe_failed.pop((b.id, ctx), None)  # a refresh retries a probe that failed
                self._probe(b, ctx, desk)
        return builds

    def launch_context(self, env: BrowserEnvironmentConfig | None = None) -> tuple[str, desktop.Desktop | None]:
        """The GPU context (gpu_context) a session of `env` would start in now, and its desktop session."""
        mode, desk = display_mode(self.settings.desktop_session, env)
        return gpu_context(mode, desk), desk

    def _gpu_current(self, build: BrowserBuild, ctx: str) -> bool:
        sha = binaries_digest(build)
        here, top = self.gpu.context(build.id, ctx) or {}, self.gpu.get(build.id) or {}
        raster = bool(_raster_arches(build)) and gpu.RASTER_PAGE.is_file()  # a baseline from before the raster probe
        return (
            "gpu.hardware" in here
            and here.get("gpu.sha256") == sha
            and (not raster or ("gpu.raster" in top and top.get("gpu.sha256") == sha))
            and (here.get("gpu.caps_page") or not gpu.CAPS_PAGE.is_file())  # a probe from before the page was built
        )

    def _probe(self, build: BrowserBuild, ctx: str, desk: desktop.Desktop | None) -> asyncio.Task[None] | None:
        """The running probe of this build in this context, or a new one; None when probing is off
        (settings.gpu_probe) or it failed there for this binary (only refresh_builds tries again, not every launch)."""
        sha, key = binaries_digest(build), (build.id, ctx)
        if not self.settings.gpu_probe or (key in self._probe_failed and self._probe_failed[key] == sha):
            return None
        if key not in self._probes:
            raster = _raster_arches(build)
            top = self.gpu.get(build.id) or {}
            if top.get("gpu.raster") and top.get("gpu.sha256") == sha:  # {}: recorded before the page was built
                raster = []  # the CPU raster is the build's, in every context
            self._probes[key] = asyncio.create_task(self._run_probe(build.id, build.path, sha, raster, ctx, desk))
        return self._probes[key]

    async def _run_probe(
        self, build_id: str, path: str, sha: str | None, raster: list[str], ctx: str, desk: desktop.Desktop | None
    ) -> None:
        key, caps_page = (build_id, ctx), gpu.CAPS_PAGE.is_file()  # what this probe can measure
        try:
            seen = await _probe_in(Path(path), ctx, desk)
            if seen is None:
                log.warning("gpu_probe_failed", build=build_id, path=path, context=ctx)
                self._probe_failed[key] = sha
                return
            if raster and gpu.RASTER_PAGE.is_file():  # what each raster class draws: Device Lab picks the device's
                self.gpu.update(build_id, {"gpu.raster": await gpu.raster_probe(Path(path), raster), "gpu.sha256": sha})
            self.gpu.update(build_id, seen | {"gpu.sha256": sha, "gpu.caps_page": caps_page}, ctx)
            log.info("gpu_probe", build=build_id, context=ctx, hardware=seen["gpu.hardware"],
                     renderer=seen["gpu.unmasked_renderer"])  # fmt: skip
        except Exception:  # a launch that waits for it goes on without a baseline, as when nothing was checked
            log.exception("gpu_probe_failed", build=build_id, path=path, context=ctx)
            self._probe_failed[key] = sha
        finally:
            self._probes.pop(key, None)

    async def host_gpu(
        self, build: BrowserBuild, ctx: str | None = None, desk: desktop.Desktop | None = None
    ) -> dict[str, Any] | None:
        """This machine's GPU baseline with this build in launch context `ctx` (None: where a session would start
        now), probed there first when it has none for this binary yet."""
        if ctx is None:
            ctx, desk = self.launch_context()
        if not self._gpu_current(build, ctx) and (task := self._probe(build, ctx, desk)):
            await asyncio.shield(task)
        return self.gpu.get(build.id, ctx)

    async def list_builds(self) -> list[BrowserBuild]:
        """Newest first: by full version, then by the manifest's built_at (two builds of one Chromium version)."""

        def newest(b: BrowserBuild) -> tuple[tuple[int, ...], str]:
            version = tuple(int(p) if p.isdigit() else 0 for p in b.version.split("."))
            return version, str((b.lds_patch or {}).get("built_at") or "")

        async with self.db.session() as s:
            return sorted((await s.scalars(select(BrowserBuild))).all(), key=newest, reverse=True)

    async def resolve_build(self, profile: Profile) -> BrowserBuild | None:
        build = await self._pick_build(profile)
        if build is not None:
            # the binary at this path may have been swapped since the last refresh: every caller (launch, validation,
            # Device Lab plan and session record) sees the manifest on disk now, not the cached row (not persisted)
            build.lds_patch = await asyncio.to_thread(discovery.lds_patch_info, Path(build.path))
        return build

    async def _pick_build(self, profile: Profile) -> BrowserBuild | None:
        """The profile's own build or the configured one, whatever it is (its start says why it does not run), else
        the newest verified LDS build; never an unverified or stock one by default (stock is not supported)."""
        rows = await self.list_builds()
        builds = [b for b in rows if b.available]
        if profile.browser_build_id:
            return next((b for b in rows if b.id == profile.browser_build_id and b.available), None)
        if self.settings.chromium_path:
            configured = str(Path(self.settings.chromium_path).resolve())
            match = next((b for b in builds if b.path == configured), None)
            if match:
                return match
        return next((b for b in builds if not discovery.refusal(b.lds_patch)), None)

    async def context_for(self, profile: Profile) -> Context:
        build = await self.resolve_build(profile)
        profile_env = None
        with contextlib.suppress(ValueError):  # its validation reports a bad one
            profile_env = BrowserEnvironmentConfig.model_validate(profile.environment)
        network_kind = None
        network_udp = False
        network_check = None
        if profile.network_id:
            with contextlib.suppress(LdsError):
                net = await self.networks.get(profile.network_id)
                network_kind = net.kind
                network_udp = net.kind == "socks5" and bool(net.config["proxy"].get("udp_associate"))
                network_check = await self.networks.exit_location(net.id)
        else:  # the host's own exit: its last check, if the user ran one (Network Center → This machine)
            network_check = await self.networks.exit_location(None)
        mode, desk = display_mode(self.settings.desktop_session, profile_env)
        virtual_mic = (profile.media or {}).get("microphone") == "virtual"
        camera_backend = None
        if profile.camera_id and self.camera_flags is not None:
            camera_backend = await self.camera_flags.backend_of(profile.camera_id)
        from lds.services.font_presets import CORE_FONTS, HOST_OS

        # a Windows or Mac identity with a set, or on a host of another OS: the fonts it can show here (core_fonts)
        font_families = None
        if profile_env is not None and self.font_library is not None:
            osn = chrome_ranges.target_os(profile_env)
            if osn in CORE_FONTS and (profile_env.fonts or osn != HOST_OS):
                from lds.devicelab.fonts import identity_platform

                font_families = frozenset(await self.font_library.available_families(identity_platform(osn)))
        return Context(
            runtime=profile.runtime,
            isolation=profile.isolation,
            build_version=build.version if build else None,
            build_patch=build.lds_patch if build else None,
            gpu_baseline=self.gpu.get(build.id, gpu_context(mode, desk)) if build else None,  # as a launch now
            template=await self.profiles.templates.doc(profile.template_id) if profile.template_id else None,
            network_kind=network_kind,
            network_udp=network_udp,
            network_check=network_check,
            camera_backend=camera_backend,
            os_isolation_available=bool(self.isolation and await self.isolation.available()),
            tcp_fingerprint_available=bool(self.isolation and await self.isolation.feature("tcp_fingerprint")),
            display_available=mode in HEADED,
            xvfb_available=xvfb_path() is not None,
            automation=bool((profile.automation or {}).get("cdp_enabled")),
            automation_stealth=automation_stealth(profile.automation),
            permissions=dict(profile.permissions),
            fake_microphone=(profile.media or {}).get("microphone") == "fake_file",
            microphone_file=(profile.media or {}).get("microphone_file"),
            virtual_microphone=virtual_mic,
            microphone_stream=((profile.media or {}).get("microphone_source") or {}).get("kind") == "stream",
            pulseaudio_available=shutil.which("pulseaudio") is not None,
            blocklist_domains=sum(b["domains"] for b in await net_settings.blocklists(self.db)),
            storage=dict(profile.storage or {}),
            snapshot=profile.group_name == DEVICE_LAB_GROUP,
            cpu_cores=(profile.resource_limits or {}).get("cpu_cores"),
            font_families=font_families,
        )

    # ---- paths --------------------------------------------------------------
    def socket_path(self, profile_id: str) -> Path:
        return self.run_dir / f"{profile_id}.sock"

    def tmp_dir(self, profile_id: str) -> Path:
        """Chromium puts its SingletonSocket under TMPDIR; unix socket paths must stay under 108 bytes."""
        return ensure_private_dir(self.run_dir / f"t-{profile_id[:13]}")

    async def _drop_tmp(self, profile_id: str) -> None:
        """The run's TMPDIR and audio directory: removed at every exit, including a host that died without stop."""
        short = profile_id[:13]
        await asyncio.to_thread(shutil.rmtree, self.run_dir / f"t-{short}", True)
        await asyncio.to_thread(shutil.rmtree, self.run_dir / f"a-{short}", True)
        if sys.platform.startswith("linux"):
            from lds.platform.linux import cgroup

            ok, where = cgroup.status()
            cg = Path(where) / f"lds-gpu-{short}"
            if ok and cg.exists():
                with contextlib.suppress(Exception):
                    cgroup.remove(cg)

    def status_path(self, profile_id: str) -> Path:
        return self.profiles.paths(profile_id).root / "runtime-status.json"

    # ---- lifecycle ------------------------------------------------------------
    async def request_start(
        self, profile_id: str, actor: str = "system", *, wait: bool = False, password: str | None = None
    ) -> Profile:
        """`password`: a profile with a password; its data is opened at launch and sealed again when it exits."""
        async with self.profiles.lock(profile_id):
            p = await self.profiles.get(profile_id)
            if p.runtime == "android_avd":
                raise LdsError(
                    "wrong_runtime",
                    "this profile runs an Android VM; start its device instead",
                    hint="use /api/v1/devices/{id}/start",
                )
            if p.status in {"RUNNING", "STARTING", "QUEUED", "VALIDATING"}:
                return p  # idempotent
            if p.status not in STARTABLE:
                raise Conflict(f"profile is {p.status}")
            if p.archived_at is not None:
                raise Conflict("profile is archived", hint="unarchive it first")
            key = None
            if p.data_key is not None:
                if not password:
                    raise LdsError(
                        "password_required",
                        "this profile's data is encrypted: give its password to start it",
                        status=422,
                    )
                try:
                    key = await asyncio.to_thread(open_data_key, p.data_key, password)
                except LdsError as e:  # a wrong password leaves a trace (never the password itself)
                    if e.code == "bad_password":
                        await self.audit.record(
                            "profile.start",
                            actor=actor,
                            target_type="profile",
                            target_id=profile_id,
                            outcome="denied",
                            details={"reason": e.code},
                        )
                    raise
            await self.profiles.set_status(profile_id, "VALIDATING")
            report = await self.profiles.revalidate(profile_id)
            if report.state == "invalid":
                errors = [i for i in report.issues if i["level"] == "error"]
                first = next((i for i in errors if i["code"] in FAIL_CLOSED), errors[0])
                await self.profiles.set_status(profile_id, "ERROR", first["message"])
                code = first["code"] if first["code"] in FAIL_CLOSED else "validation_failed"
                raise LdsError(code, first["message"], status=422, details=report.to_dict())
            if profile_in_use(self.profiles.paths(profile_id).lock):
                await self.profiles.set_status(profile_id, "ERROR", "profile data is in use by another process")
                raise Conflict(
                    "profile data is in use by another process",
                    hint="a runtime from an earlier session may still be running; stop it first",
                )
            await self.profiles.set_status(profile_id, "QUEUED")
        ram = int((p.resource_limits or {}).get("ram_mb") or 0)
        fut = self.scheduler.submit(profile_id, "browser", p.priority, lambda pid: self._launch(pid, key), ram_mb=ram)
        await self.audit.record(
            "profile.start",
            actor=actor,
            target_type="profile",
            target_id=profile_id,
            details={"automation_stealth": True} if automation_stealth(p.automation) else None,
        )
        if wait:
            try:
                await fut
            except asyncio.CancelledError as e:
                raise LdsError("start_cancelled", "start was cancelled", status=409) from e
        return await self.profiles.get(profile_id)

    async def check_network(self, network_id: str | None, *, follow_exit: bool = False) -> dict[str, Any] | None:
        """The network's "check on start": a network that fails its check does not get the profile (fail closed).

        Reduced to the IP check, the local GeoIP databases and, where it picks the relay mode (SOCKS5 with
        udp_associate), UDP through the STUN server and the QUIC probe of Settings → Diagnostics; no location service
        or ping, so a start does not wait on them. It joins the history and never replaces the network's stored full
        check. Returns the report: its exit zone is the freshest for the timezone, its UDP result picks the relay mode
        (_build_spec). `follow_exit` (the profile takes every place-bound value from the exit): it also runs without
        check_on_start when Settings → Diagnostics has an IP check or a geolocation URL, and asks that URL where the
        local GeoIP database locates no zone: the stored check may be of an exit the proxy has left since (a
        residential exit can move from New York to Chicago while sessions keep New York's zone). Only the location
        failing does not stop the start (located_exit warns)."""
        if not network_id:
            return None
        net = await self.networks.get(network_id)
        from lds.services import diag_settings

        d = await diag_settings.load(self)  # reads .db and .settings, which this manager has too
        locate = follow_exit and bool(d.ip_echo_url or d.geo_url)  # the geolocation answer names the exit IP too
        if not (net.config.get("check_on_start") or locate):
            return None
        socks_udp = net.kind == "socks5" and bool(net.config["proxy"].get("udp_associate"))
        req = NetworkTestRequest(
            ip_echo_url=d.ip_echo_url or None,
            ip_echo_field=d.ip_echo_field or None,
            # with a local GeoIP database only where it locates no zone (DB-IP Lite in a country of several zones)
            geo_url=(d.geo_url or None) if locate else None,
            stun_server=(d.stun_server or None) if socks_udp else None,
            quic_probe=(d.quic_probe or None) if socks_udp else None,
        )
        geoip = Path(d.geoip_db) if d.geoip_db else None
        asn = Path(d.geoip_asn_db) if d.geoip_asn_db else None
        report = await self.networks.test(network_id, req, "system", geoip, asn, trigger="start")
        summary = report["summary"]
        # an exit the check reached that no service located (a 429) starts with the fallback place and a warning
        # (located_exit); a failed path, or with check_on_start an exit never reached, does not
        blocked = set(summary["failed"]) - {"geo"} or (net.config.get("check_on_start") and not summary.get("ip"))
        if not summary["valid"] and blocked:
            failed = [c for c in report["checks"] if c["status"] == "failed"]
            reason = "; ".join(f"{c['name']}: {c.get('message')}" for c in failed) or "no check succeeded"
            raise LdsError(
                "network_check_failed",
                f"network {net.name} did not pass its check before start: {reason}",
                status=422,
                hint="fix the network or turn off its check on start (Network Center)",
                details={"report": report},
            )
        return report

    async def exit_timezone(self, network_id: str | None, start_check: dict[str, Any] | None = None) -> str | None:
        """The zone the exit of a profile's route is in (exit_place)."""
        return (await self.exit_place(network_id, start_check)).get("timezone")

    async def exit_place(self, network_id: str | None, start_check: dict[str, Any] | None = None) -> dict[str, Any]:
        """Where the exit of a profile's route is (timezone, position, country): the check on start's, else the stored
        check's (exit_location: the network's, without one this machine's own IP); none of the stored check's when the
        check on start saw another exit IP (the proxy moved: its place is not this exit's)."""
        loc: dict[str, Any] = {}
        with contextlib.suppress(LdsError):
            loc = await self.networks.exit_location(network_id) or {}
        fresh = (start_check or {}).get("summary") or {}
        if fresh.get("ip") and fresh["ip"] != loc.get("ip"):
            loc = {}
        return {k: fresh.get(k) or loc.get(k) for k in ("timezone", "latitude", "longitude", "country_code")}

    async def located_exit(
        self, network_id: str | None, start_check: dict[str, Any] | None
    ) -> tuple[dict[str, Any], str | None]:
        """exit_place for a start that follows its exit, and a warning when a network's exit is not located (its zone
        and country): the start goes on with the fallback place values, what was located and, for the rest, the
        profile's own languages and zone (else this machine's): no exit_unlocated refusal (a geolocation
        lookup answering 429 would stop the start)."""
        place = await self.exit_place(network_id, start_check)
        if network_id is None or (place.get("timezone") and place.get("country_code")):
            return place, None
        net = await self.networks.get(network_id)
        seen = ((start_check or {}).get("summary") or {}).get("ip")
        failed = "; ".join(f"{c['name']}: {c.get('message')}" for c in (start_check or {}).get("checks", [])
                           if c.get("status") == "failed")  # fmt: skip
        missing = " and ".join(x for x, got in (("country", place.get("country_code")), ("zone", place.get("timezone")))
                               if not got)  # fmt: skip
        if seen:
            why = f"the check on start saw the exit {seen} and located no {missing}"
        elif start_check:  # only its location failed (check_network lets nothing else through)
            why = f"the check on start located no exit ({failed or 'no IP'})"
        else:
            why = ("no check on start could test the exit (Settings → Diagnostics has no IP-check or geolocation URL) "
                   f"and the network's last check located no {missing}")  # fmt: skip
        kept = [x for x, located in (("time zone (else this machine's)", place.get("timezone")),
                                     ("languages and locale", place.get("country_code"))) if not located]  # fmt: skip
        log.warning("exit_unlocated", network=network_id, ip=seen)
        return place, (
            f"the profile follows the exit of network {net.name}, but {why}: it runs with its own "
            + " and ".join(kept)
            + " (Settings → Diagnostics: an IP-check URL with a GeoIP City database, or a geolocation URL)"
        )

    async def _build_spec(
        self, p: Profile, start_check: dict[str, Any] | None = None
    ) -> tuple[RuntimeSpec, str | None]:
        """`start_check`: the report of the check on start (check_network), None when there was none."""
        build = await self.resolve_build(p)
        if build is None:
            raise LdsError("no_browser", NO_BUILD, status=422, hint=NO_BUILD_HINT)
        env = resolve_for_build(BrowserEnvironmentConfig.model_validate(p.environment), build.version)
        if env.follow_exit:
            place, unlocated = await self.located_exit(p.network_id, start_check)
        else:
            place, unlocated = await self.exit_place(p.network_id, start_check), None
        self.start_warnings.pop(p.id, None)
        if unlocated:  # an exit the start could not locate: its RUNNING status says so
            self.start_warnings[p.id] = unlocated
        if env.follow_exit:  # everything a page ties to a place is the exit's (services.exit_locale)
            # a captured list: the language's voice its default; a class list follows the languages
            voices = [v.model_dump() for v in env.speech_voices] if env.speech_voices else None
            got = exit_locale.exit_values(place, voices=voices, os_name=chrome_ranges.target_os(env))
            if "geolocation" not in (build.lds_patch or {}).get("features", []):
                got.pop("geolocation", None)  # a build without patch 0013 has no way to report a position
            if got:
                env = BrowserEnvironmentConfig.model_validate({**env.model_dump(mode="json"), **got})
            self.exit_applied[p.id] = got
        # no zone: the exit's, applied like an explicit one (TZ, --lds-timezone); none located: the host's (validation)
        elif env.timezone is None and (tz := place.get("timezone")):
            env = env.model_copy(update={"timezone": tz})
        net = await self.networks.get(p.network_id) if p.network_id else None
        kind = net.kind if net else None
        udp_check = udp_relayed(start_check, net)
        env = env.model_copy(update={"ip_family": ip_family(env, kind)})  # LDS's choice when the profile has none
        paths = self.profiles.paths(p.id)
        paths.create()
        mode, desk = display_mode(self.settings.desktop_session, env)
        xvfb = xvfb_path() if mode == "xvfb" else None
        headless = mode == "headless"
        gateway = None
        netns = None
        udp = False  # the namespace relays UDP through the SOCKS5 proxy
        if p.isolation == "os":
            if self.isolation is None:
                raise LdsError("os_isolation_unavailable", "OS isolation is not available on this platform")
            plan = await self.isolation.plan(p)
            netns = plan["kind"]
            # the check saw no UDP, or only web ports (in a namespace only WebRTC would use it): no tun (prepare)
            udp = bool(plan.get("udp")) and udp_check in {None, "full"}
            if plan["gateway"]:
                gateway = await self.networks.resolved_spec(p.network_id)  # type: ignore[arg-type]
        elif kind in PROXY_MODE_KINDS:
            gateway = await self.networks.resolved_spec(p.network_id)  # type: ignore[arg-type]
        if gateway is not None and env.ip_family == "ipv4":
            gateway["ip_family"] = "ipv4"  # the LDS gateway's dialer refuses IPv6 targets (the proxy resolves names)
        # fail closed again at launch: resolve_build read the manifest from disk now, after the start was validated
        if why := discovery.refusal(build.lds_patch):
            raise LdsError("build_unverified", BUILD_UNVERIFIED.format(why), status=422, hint=UNVERIFIED_HINT)
        build_features = frozenset((build.lds_patch or {}).get("features", []))
        native = build_features & (emulation.NATIVE_FEATURES | emulation.GATED_FEATURES)
        # the cores the page is told about are the ones its workers get, cpu_cores or by default
        # hardwareConcurrency's (macOS, a build before patch 0093: none, validation says)
        cores = (p.resource_limits or {}).get("cpu_cores")
        cores = cpu_affinity.cores(cores, env.hardware_concurrency, len(cpu_affinity.host_cpus()))
        cpus = cpu_affinity.choose(cores, p.id) if cpu_affinity.applies(build_features) else []
        if cpus and env.hardware_concurrency is None:  # Windows' own count (dwNumberOfProcessors) ignores the job's
            env = env.model_copy(update={"hardware_concurrency": len(cpus)})
        size = screen_size(env, "screen" in native)  # the virtual display's, in device pixels
        if env.noise == "profile" and not ("profile_noise" in native and env.noise_seed):
            raise LdsError("noise_unsupported", NOISE_UNSUPPORTED, status=422, hint=NOISE_HINT)
        if env.noise == "profile" and env.noise_readback and "profile_noise_readback" not in native:
            raise LdsError("noise_readback_unsupported", READBACK_UNSUPPORTED, status=422, hint=READBACK_HINT)
        if "audio_realtime" in (env.noise_surfaces or ()) and "noise_audio_realtime" not in build_features:
            raise LdsError("noise_realtime_unsupported", NOISE_REALTIME_UNSUPPORTED, status=422, hint=NOISE_HINT)
        if env.webgl_identity and env.webgl_identity.mode != "host" and "webgl_identity" not in native:
            raise LdsError("webgl_identity_unsupported", IDENTITY_UNSUPPORTED, status=422, hint=IDENTITY_HINT)
        if env.webrtc_policy == "off" and "webrtc_off" not in native:
            raise LdsError("webrtc_off_unsupported", WEBRTC_OFF_UNSUPPORTED, status=422)
        if env.battery == "fixed" and "battery_fixed" not in native:
            raise LdsError("battery_unsupported", BATTERY_UNSUPPORTED, status=422)
        if env.strip_tracking_params and "strip_tracking_params" not in native:
            raise LdsError("strip_tracking_params_unsupported", STRIP_UNSUPPORTED, status=422)
        if env.geolocation and "geolocation" not in native:
            raise LdsError("geolocation_unsupported", GEOLOCATION_UNSUPPORTED, status=422)
        if env.enable_widevine and "widevine" not in build_features:
            raise LdsError("widevine_unsupported", WIDEVINE_UNSUPPORTED, status=422)
        stealth = automation_stealth(p.automation)
        if stealth and "automation_stealth" not in native:
            raise LdsError("automation_stealth_unsupported", STEALTH_UNSUPPORTED, status=422)
        ctx = gpu_context(mode, desk)
        baseline = self.gpu.get(build.id, ctx)
        if env.webgl == "auto" or (env.webgl_identity and env.webgl_identity.mode == "masked"):
            baseline = await self.host_gpu(build, ctx, desk)
            env = gpu.resolve(env, baseline, build_features)
            if gpu.foreign_without_bucket(env):  # checked now, after the probe the validation may lack
                os_name, host = gpu.bucket_os(env), gpu.host_os()
                why = "no bucket fits this machine's GPU"
                raise LdsError("webgl_identity_no_bucket", NO_BUCKET.format(os=os_name, why=why, host=host),
                               status=422, hint=NO_BUCKET_HINT.format(os=os_name))  # fmt: skip
        # LDS-patched Chromium with a gateway (proxy mode, or a proxy namespace without UDP): WebRTC's UDP sockets
        # send to the runtime's relay on loopback, whatever the prefs, extensions or policies say. It carries UDP
        # through a SOCKS5 proxy that relays it (udp_associate, and not refuted by the check on start), only to ports
        # 80/443 when the check found the proxy relays no other ("web_ports"), else it is "resolve only": WebRTC names
        # through the proxy, every datagram dropped.
        relay_mode: Literal["relay", "web_ports", "resolve_only"] | None = None
        if gateway is not None and not udp and env.webrtc_policy != "off" and "udp_relay" in build_features:
            socks_udp = gateway.get("kind") == "socks5" and bool(gateway.get("udp_associate"))
            relay_mode = "resolve_only"
            if netns is None and socks_udp and udp_check != "none":
                relay_mode = "web_ports" if udp_check == "web_ports" else "relay"
        # auto: UDP takes the route TCP takes. Chromium's disable_non_proxied_udp sends no WebRTC UDP at all
        # (P2PPortAllocator: PORTALLOCATOR_DISABLE_UDP | _STUN | _UDP_RELAY), so it is for routes UDP cannot follow.
        one_network = placeholder = False  # 0003's placeholder network, with the relay or without (0092)
        if env.webrtc_policy == "off":  # no WebRTC at all (and the strictest pref): nothing to relay or force
            pass
        elif relay_mode and "webrtc_mdns_host" in build_features and env.webrtc_policy in ("auto", "default"):
            # any gateway with the relay, UDP through the proxy or not: 0003's placeholder
            # network under Chrome's own policy, one mDNS host candidate (never an address of this machine, never
            # announced on its LAN); the relay carries what the proxy relays and drops every other datagram
            one_network = True
            env = env.model_copy(update={"webrtc_policy": "default"})
        elif relay_mode == "relay" or (relay_mode == "web_ports" and env.webrtc_policy != "auto"):
            if env.webrtc_policy != "disable_non_proxied_udp":  # proxied UDP, but no host addresses as candidates
                # an older build (no webrtc_mdns_host) or the profile's own choice: no host candidate at all
                env = env.model_copy(update={"webrtc_policy": "default_public_interface_only"})
        elif gateway is not None and not udp:  # no UDP (or only web ports) through the proxy: none around it either
            env = env.model_copy(update={"webrtc_policy": "disable_non_proxied_udp"})
        elif env.webrtc_policy in ("auto", "default") and "webrtc_mdns_direct" in build_features:
            # direct, a VPN, or a proxy namespace relaying UDP: the same placeholder network on the default route
            # (--lds-webrtc-placeholder), Chrome's own policy: its one mDNS host candidate, no interface of this machine
            one_network = placeholder = True
            env = env.model_copy(update={"webrtc_policy": "default"})
        elif env.webrtc_policy == "auto":  # direct, a VPN, or a proxy namespace relaying UDP: the default route only
            env = env.model_copy(update={"webrtc_policy": "default_public_interface_only"})
        camera = await self.camera_flags.os_label(p) if self.camera_flags is not None and p.camera_id else None
        args = emulation.chromium_flags(env, native) + emulation.native_flags(env, native, camera)
        args += emulation.platform_flags(env, build.lds_patch or {})  # the presented platform's API set
        if placeholder:
            args.append("--lds-webrtc-placeholder")
        no_ipv6 = f"--force-fieldtrials={emulation.WEBRTC_NO_IPV6}"
        if one_network and "webrtc_placeholder_ipv6" in build_features:
            # 0117: the placeholder network sends and hears no IPv6 itself, so WebRTC keeps its IPv6 any-address
            # ports as stock Chrome on a device without IPv6: getStats has two host candidates per protocol (all
            # names, TCP's on port 9), the offer one mDNS host; the trial would leave one per protocol
            args = [a for a in args if a != no_ipv6]
        elif one_network and no_ipv6 not in args:
            args.append(no_ipv6)  # the placeholder network is IPv4 only
        if emulation.google_chrome(env):  # Google's variations of its platform
            from lds.services import variations

            osname = emulation.VARIATIONS_PLATFORM[chrome_ranges.target_os(env) or "linux"]
            major = int(build.version.split(".")[0])
            seed = await variations.seed_file(self.networks, self.settings.data_dir / "variations", p.network_id,
                                              osname, major)  # fmt: skip
            args += emulation.variations_flags(env, build_features, seed, place.get("country_code"))
        if (p.storage or {}).get("password_store", "basic") == "basic":
            if sys.platform.startswith("linux"):
                args.append("--password-store=basic")
            elif sys.platform == "darwin":  # the login keychain asks, and outside a window server session refuses:
                args.append("--use-mock-keychain")  # cookies were not kept from one start to the next
        if mode == "desktop" and "--disable-backgrounding-occluded-windows" not in args:
            # a person's windows may cover it (Windows opens it behind the one in front): it renders on, as on Xvfb,
            # for the live view and the agent (stock switch; an occluded window's page was hidden, no frames came)
            args.append("--disable-backgrounding-occluded-windows")
        if headless:
            if emulation.forced_scale_in_headless(env):  # Windows: the scale is the screen's (headless_screen_flag)
                args = [a for a in args if not a.startswith("--force-device-scale-factor=")]
            args += emulation.headless_screen_flag(env)
        local_state: dict[str, Any] = {}
        if gateway is not None and netns is None:
            # Chromium sends DoH around the proxy (LOAD_BYPASS_PROXY) and resolves some names itself (WebRTC without
            # the relay): no DoH, and no DNS of this host but for the gateway's own address (Local State, stock switch)
            local_state["dns_over_https"] = {"mode": "off"}
            args.append(HOST_RESOLVER_RULES)  # enough even against forced DoH, so no DoH patch (native/chromium/README)
        elif kind == "direct" and netns is None and (doh := direct_doh(net.config if net else {})):
            # a direct network's own resolver (tcp_ip-4): Chromium's stock secure DNS with the network's DoH templates
            # (its plain addresses have no Chromium switch: they apply to a tunnel or through a proxy)
            local_state["dns_over_https"] = {"mode": "secure", "templates": doh}
        if stealth:
            args.append("--lds-automation-stealth")  # the V8 inspector runs no page code for the client (0063)
        if gateway is not None and "proxy_locked" in build_features:
            args.append("--lds-proxy-locked")  # host policies and extensions cannot change proxy, DoH or WebRTC
        quic_failed = udp_relayed(start_check, net, "quic") == "failed"  # no QUIC reply through the proxy: TCP
        if relay_mode in {"relay", "web_ports"} and env.quic and not quic_failed and "quic_udp_relay" in build_features:
            args.append("--lds-quic-relay")  # HTTP/3 through the same relay (patch 0018); else TCP, as stock
        storage = p.storage or {}
        prefs = emulation.profile_prefs(env, StorageConfig.model_validate(storage).third_party_cookies)
        ch_platform = env.client_hints.platform if env.client_hints else None
        # a Mac names its cameras, microphones and speakers in its system language, the profile's (apple_names)
        mac = ch_platform == "macOS" or env.platform == "MacIntel"
        language = env.locale or env.languages[0]

        def named(label: str) -> str:
            return apple_names.device_name(label, language, "macos") if mac else label

        # a profile without its own devices lists its class's (a template's laptop) or none, never this machine's
        klass = emulation.class_devices(env)
        cameras: list[str] = []  # the V4L2 devices the profile sees (patch 0050): its own, none without one
        if self.camera_flags is not None and p.camera_id:
            facing = (emulation.camera_facing(env, camera) or {}).get(camera or "")
            # the fake microphone needs Chromium's fake device, which replaces every camera: its file goes there
            files = "file_cameras" in build_features and (p.media or {}).get("microphone") != "fake_file"
            # with 0067 a file camera has the device's modes and the device's other cameras are listed too (a phone's
            # four), playing the same picture (0065 alone gives cameras of one file one device id)
            modes = files and "camera_formats" in build_features
            formats = (env.camera_formats or {}) if modes else {}
            # 0096: each camera's ImageCapture state, the device camera's (exposure, ISO, focus, photo sizes...)
            photos = (env.camera_photo or {}) if files and "camera_photo" in build_features else {}
            others = [(named(n), way, formats.get(n), photos.get(n))
                      for n, way in (env.camera_facing or {}).items() if n != camera]  # fmt: skip
            # 0110: a phone's frames turned to its screen as Chrome on Android turns them (portrait: 480x640)
            phone = files and "camera_rotation" in build_features and emulation.android(env) and env.mobile
            args += await self.camera_flags.chromium_flags(
                p, file_cameras=files, facing=facing, label=named(camera) if files and camera else None,
                others=others if modes else [], formats=formats.get(camera or ""), live="camera_live" in build_features,
                photo=photos.get(camera or ""), display=(env.screen_rotation or 0) if phone else None,
            )  # fmt: skip
            prefs.update(await self.camera_flags.profile_prefs(p))
            cameras = await self.camera_flags.video_devices(p)
        elif "file_cameras" in build_features:  # 0065 lists these cameras only: the class's black one, else none
            args.append(file_cameras_switch(str(CLASS_CAMERA), named(klass["camera"]), klass["facing"])
                        if klass else "--lds-file-cameras=")  # fmt: skip
        if "video_devices" in native:
            args.append(f"--lds-video-devices={','.join(cameras)}")
        media = p.media or {}
        if media.get("microphone") == "fake_file":
            wav = Path(str(media.get("microphone_file")))
            if not wav.is_file():
                raise LdsError("microphone_file_missing", f"{wav} does not exist")
            # Chromium's fake device replaces *all* capture devices; the validator rejects a bound V4L2 camera.
            if "--use-fake-device-for-media-stream" not in args:
                args.append("--use-fake-device-for-media-stream")
            args.append(f"--use-file-for-fake-audio-capture={wav}")
        audio: dict[str, Any] | None = None
        linux = sys.platform.startswith("linux")
        src = media.get("microphone_source") or {}
        virtual = media.get("microphone") == "virtual"
        if virtual and src.get("kind") == "file" and not Path(str(src.get("path"))).is_file():
            raise LdsError("microphone_file_missing", f"{src.get('path')} does not exist")
        # patch 0068, any OS: a stream microphone the engine reads from LDS's ring file and the output format silent
        # in the engine; with it no PulseAudio at all
        live = "audio_live" in build_features
        engine = "audio_devices" in build_features and "--use-fake-device-for-media-stream" not in args
        # Chrome on Android lists only the default output (AudioManagerAndroid), unnamed; in desktop mode too (its
        # Client Hints say Linux, navigator.platform stays Android's)
        phone = ch_platform == "Android" or env.platform == "Linux armv81"
        output = env.audio_output.model_dump() if env.audio_output and live else None
        if output and "audio_output_latency" not in build_features:
            output.pop("output_latency", None)  # an older build refuses the key
        # patch 0085: the devices' groupId classes (captured, else the class's) and Chrome on Windows's
        # "Communications" entries; an older build refuses both
        named_groups = {named(k): v for k, v in {**(klass or {}).get("groups", {}),
                                                 **media.get("device_groups", {})}.items()}  # fmt: skip
        grouping: dict[str, Any] = (
            {"groups": named_groups, "communications": ch_platform == "Windows"}
            if "audio_device_groups" in build_features
            else {}
        )
        # patch 0098: the platform's echo canceller (echoCancellation "all"), the profile's or its OS's
        echo_modes = "audio_echo_modes" in build_features
        aec = emulation.echo_canceller(env, media.get("echo_canceller"))
        a_dir = self.run_dir / f"a-{p.id[:13]}"  # short: it may hold a unix socket
        if virtual and engine and (src.get("kind") != "stream" or live):
            # patch 0066: the microphone a WAV the engine loops (0068: a stream, LDS's ring), the devices by name
            cfg = MediaConfig.model_validate(media)
            assert cfg.microphone_source is not None  # a virtual microphone has one (MediaConfig)
            ring = None
            if cfg.microphone_source.kind == "stream":
                ring = a_dir / "mic.ring"
                audio = {**media, "dir": str(a_dir), "ring": str(ring)}  # the runtime host feeds it (VirtualAudio)
                wav = ring
            else:
                wav = await render_wav(cfg.microphone_source, self.tmp_dir(p.id) / "microphone.wav",
                                       cfg.sample_rate, cfg.channels)  # fmt: skip
            inputs = [(named(label), str(wav)) for label in (cfg.microphone_label, *cfg.microphone_extra_labels)]
            if cfg.microphone_default_index and ch_platform in {"macOS", "Windows"}:
                # Chrome's own ranking pref puts the device's picked microphone before "default" (enumerateDevices,
                # getUserMedia's first choice): a device name, "default" for the default entry
                ranking = [name for name, _ in inputs]
                ranking.insert(min(cfg.microphone_default_index, len(ranking)), "default")
                prefs.setdefault("media", {})["audio_input"] = {"user_preference_ranking": ranking}
            outputs = [] if phone else [named(cfg.speakers_label)]
            latency = cfg.microphone_latency if "audio_device_groups" in build_features else None
            if live and output is None:
                # no output format of the profile's: the one its PulseAudio server gave (VirtualAudio, the
                # microphone's rate in stereo), not this host's default output (Chromium's 44100 without one)
                output = {"sample_rate": cfg.sample_rate, "channels": 2}
            args.append(audio_devices_switch(inputs, outputs, cfg.sample_rate, cfg.channels,
                                             default_named=ch_platform in {"macOS", "Windows"},
                                             live=str(ring) if ring else None, output=output,
                                             input_latency=latency, echo_canceller=aec and echo_modes,
                                             **grouping))  # fmt: skip
            if not linux:  # the audio service reads the file: sandboxed by default on Windows and macOS
                args = emulation.disable_features(args, "AudioServiceSandbox")
            if env.audio_output and linux and not live:  # the output's format: the profile's PulseAudio sink here
                audio = {"speakers_label": cfg.speakers_label, "dir": str(a_dir)}
        elif virtual:
            if "--use-fake-device-for-media-stream" in args:
                raise LdsError(
                    "virtual_mic_with_fake_capture",
                    "Chromium's fake capture device (a fake-capture camera) replaces every microphone",
                    hint="use a v4l2loopback camera or no camera with the virtual microphone",
                )
            audio = {**media, "dir": str(a_dir)}
        elif engine and (live or not (env.audio_output and linux)):
            # no microphone of its own: the class's silent one, else none (0066 lists only these); the speakers by
            # name, the profile's output in the engine (0068); this machine's devices never (media_devices-1)
            mics: list[tuple[str, str]] = []
            if klass:
                mics.append((named(klass["microphone"]), str(silent_wav(self.tmp_dir(p.id) / "class-microphone.wav"))))
            speakers = (
                [] if phone else [named(klass["speakers"] if klass else str(media.get("speakers_label", "Speakers")))]
            )
            args.append(audio_devices_switch(mics, speakers, 48000, 1,
                                             default_named=ch_platform in {"macOS", "Windows"}, output=output,
                                             echo_canceller=aec and echo_modes and bool(mics),
                                             **grouping))  # fmt: skip
            if klass and not linux:  # the audio service reads the WAV: sandboxed by default on Windows and macOS
                args = emulation.disable_features(args, "AudioServiceSandbox")
        elif env.audio_output and linux:  # speakers only (PulseAudio, a build without 0068): no microphone appears
            audio = {"speakers_label": media.get("speakers_label", "Speakers"), "dir": str(a_dir)}
        if audio is not None and env.audio_output:
            audio["output"] = env.audio_output.model_dump()
        procenv = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(paths.home),
            "TMPDIR": str(self.tmp_dir(p.id)),
            "XDG_CONFIG_HOME": str(paths.home / ".config"),
            "XDG_CACHE_HOME": str(paths.home / ".cache"),
            "LANG": "C.UTF-8",
        }
        shown = desk.env if desk and desk.env else os.environ  # Linux: the desktop session's display variables
        for k in _PASS_ENV:
            if k in shown and (not headless or k in {"XDG_RUNTIME_DIR"}):
                procenv[k] = shown[k]
        if sys.platform == "win32":  # the system's own (Winsock needs SystemRoot), the user's folders the profile's
            procenv |= {k: os.environ[k] for k in _WIN_PASS_ENV if k in os.environ}
            procenv |= {"TEMP": procenv["TMPDIR"], "TMP": procenv["TMPDIR"], "USERPROFILE": procenv["HOME"],
                        "APPDATA": str(paths.home / "AppData" / "Roaming"),
                        "LOCALAPPDATA": str(paths.home / "AppData" / "Local")}  # fmt: skip
        procenv.update(emulation.process_env(env))
        from lds.services.font_presets import host_identity_fonts, identity_fonts, platform_fonts

        # an Android identity's fonts.xml, else the Linux desktop fonts for this host's own identity, else
        # another OS's identity its OS's preset: never this host's fonts under their own names
        fonts = (
            env.fonts
            or await platform_fonts(env, self.font_library)
            or await host_identity_fonts(env, self.font_library)
            or identity_fonts(env)
        )
        font_substitutions: dict[str, str] = {}
        # Windows, macOS: an LDS build with win-0033's or mac-0033's fontconfig (its manifest names it) matches pages'
        # fonts as Linux's
        fontconfig_build = linux or (
            sys.platform in ("win32", "darwin") and bool((build.lds_patch or {}).get("fontconfig"))
        )
        if fonts is None and fontconfig_build and emulation.font_platform(env) == "android":
            raise LdsError(
                "android_fonts_missing",
                "none of the fonts Android's fonts.xml names is on this host: the profile would show this host's "
                "fonts, so it does not start",
                hint="`lds fonts fetch android` (POST /device-lab/fonts/open) downloads AOSP's files into the font "
                "library; or upload the device's own (adb pull /system/fonts), or give the profile a font set",
            )
        if fonts and fontconfig_build:
            conf, font_substitutions, fallback = await self._fontconfig(paths.root, env, fonts, procenv)
            procenv["FONTCONFIG_FILE"] = conf
            if fallback and "font_fallback" in native:  # Chrome on Android's fallback over fonts.xml (patch 0053)
                args.append(f"--lds-font-fallback={fallback}")  # 7 KB: to the file below (switches_file_long)
            # system-ui, form controls: a family of the set, or an alias of it (Device Lab's BlinkMacSystemFont)
            if system := emulation.system_font_family(env, [*fonts.families, *fonts.aliases]):
                args.append(f"--system-font-family={system}")
        else:
            (paths.root / emulation.FONT_MANIFEST).unlink(missing_ok=True)
            system_text = env.font_render == "system" and "font_render_system" in build_features  # DirectWrite's own
            if sys.platform == "win32" and fontconfig_build and not system_text:
                # this host's fonts with the names Windows gives them ("Sitka Small" among them)
                if conf := await self._windows_fontconfig(paths.root):
                    procenv["FONTCONFIG_FILE"] = conf
            if fontconfig_build and not system_text and (system := emulation.system_font_family(env, [])):
                args.append(f"--system-font-family={system}")  # Windows' system-ui (Segoe UI) over this host's fonts
        user_data = paths.user_data
        cdms = self.settings.data_dir / "browsers" / "widevine-cdm"
        await asyncio.to_thread(keep_widevine, paths.user_data, cdms)
        if storage.get("ephemeral"):  # a fresh dir (also after a crash); the stored user-data stays untouched
            user_data = paths.ephemeral
            await asyncio.to_thread(keep_widevine, user_data, cdms)  # what the last run's component updater brought
            await asyncio.to_thread(shutil.rmtree, user_data, True)
            ensure_private_dir(user_data)
        if build_features >= emulation.WIDEVINE:  # the component, allowed to play or not (profile_prefs)
            await asyncio.to_thread(seed_widevine, user_data, cdms)
        nets = await net_settings.load(self.db)
        stun_plan = None  # a page's STUN the proxy does not carry still shows the exit
        sends_udp = (prefs.get("webrtc") or {}).get("ip_handling_policy") != "disable_non_proxied_udp"
        if (relay_mode or udp) and sends_udp and env.webrtc_policy != "off":
            stun_plan = await plan_stun(self.networks, env.webrtc_no_udp, p.network_id, start_check,
                                        nets.stun_redirect_servers)  # fmt: skip
        net_dns = list(net.config.get("dns_servers") or []) if net else []
        # once over every switch, also the cameras', microphones' and font fallback's added above: on the command line
        # a long one hid the network service's --lds-udp-relay from /proc (udp_relay_unguarded)
        args, file_switches = emulation.file_switches(args, build_features)
        spec = RuntimeSpec(
            profile_id=p.id,
            chrome_path=build.path,
            args=args,
            file_switches=file_switches,
            env=procenv,
            user_data_dir=str(user_data),
            lock_path=str(paths.lock),
            log_dir=str(paths.logs),
            socket_path=str(self.socket_path(p.id)),
            status_path=str(self.status_path(p.id)),
            environment=env.model_dump(mode="json"),
            font_substitutions=font_substitutions,
            permissions=emulation.permission_overrides(env, p.permissions),
            prefs=prefs,
            start_urls=list(p.start_urls),
            gateway=gateway,
            cdp_relay=bool((p.automation or {}).get("cdp_enabled")),
            automation_stealth=stealth,
            input_speed=(p.automation or {}).get("input_speed"),
            headless=headless,
            display={"xvfb": xvfb, "width": size[0], "height": size[1]} if xvfb else None,
            display_mode=mode,
            desktop=desk.session if desk else None,
            webgl_rendering=gpu.rendering(env.webgl, baseline),
            native_features=sorted(native),
            helper_socket=str(self.settings.helper_socket) if netns == "proxy" else None,
            udp_relay=relay_mode,
            stun_plan=stun_plan,
            namespace_udp=udp,
            block_local_destinations=nets.block_local_destinations,
            upstream_local=await upstream_is_local(gateway or {}),
            local_state=local_state,
            audio=audio,
            # the loopback relay resolves WebRTC names with them; the tun relay lets the namespace's resolvers through
            dns_servers=[*net_dns, *nets.stun_fallback_resolvers] if relay_mode else net_dns if udp else [],
            name_servers=net_dns if gateway is not None else [],
            cpu_affinity=cpus,
            blocklists=await net_settings.blocklist_paths(self.db, self.settings.data_dir)
            if env.block_trackers and gateway is not None
            else [],
        )
        return spec, netns

    async def _windows_fontconfig(self, root: Path) -> str | None:
        """A Windows profile without a font set: the build's own configuration plus windows_instance_rules_here and the
        fonts Windows' packages share, which DirectWrite lists (None: neither, or no fontconfig library; the build's
        configuration as it is)."""
        from lds.platform import fontconfig

        rules, dirs = await windows_instance_rules_here(), fontconfig.package_font_dirs()
        if (not rules and not dirs) or fontconfig.library_path() is None:
            return None
        fc_root = ensure_private_dir(root / "fontconfig")
        conf = fc_root / "fonts.conf"
        system = Path(fontconfig.system_conf())
        conf.write_text(emulation.windows_host_fontconfig(system, fc_root / "cache", rules, dirs), encoding="utf-8")
        return str(conf)

    async def _fontconfig(
        self, root: Path, env: BrowserEnvironmentConfig, env_fonts: FontSet, procenv: dict[str, str]
    ) -> tuple[str, dict[str, str], str | None]:
        """Write the profile's font allow-list; refuse a set with no font (pages would render blank). An Android set
        is its release's fonts.xml (and its families in Skia's order for --lds-font-fallback, else None); every other
        set is closed (no /etc/fonts rules: no alias such as Cousine -> Liberation Mono names a family the set lacks)
        but that of a profile that keeps this Linux host's identity. A set with the device's faces pins them to
        the library's files and leaves <profile>/fonts-manifest.json with the SHA-256 of each, which `lds doctor`
        compares with the library (diagnostics.service.font_manifest_check)."""
        from lds.devicelab.fonts import digests, foreign_files, identity_platform, parse_families, platforms
        from lds.runtime.browser import android_fonts
        from lds.runtime.webkit import GENERICS
        from lds.services.font_presets import (
            HOST_OS,
            font_key,
            keeps_host_identity,
            similar_substitutions,
            windows_names,
        )

        fc_root = ensure_private_dir(root / "fontconfig")
        conf = fc_root / "fonts.conf"
        library = self.settings.data_dir / "fonts"
        lib = library if library.is_dir() else None
        manifest = root / emulation.FONT_MANIFEST
        fc_env = {k: procenv[k] for k in ("PATH", "HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME")}

        async def fc(config: Path, tool: str, *args: str) -> str:
            """The output of `tool -f ARGS` (fc-list, fc-match) under `config`."""
            if sys.platform in ("win32", "darwin"):  # the build's own fontconfig answers (lds.platform.fontconfig)
                from lds.platform import fontconfig

                dll = fontconfig.library_path()
                if dll is None:
                    raise LdsError("fontconfig_missing", "no fontconfig library: the LDS Chromium build has none")
                _rc, text = await asyncio.to_thread(
                    fontconfig.emulate, [tool, "-f", *args], {"FONTCONFIG_FILE": str(config)}, dll
                )
                return text
            try:
                proc = await asyncio.create_subprocess_exec(
                    tool, "-f", *args, env={**fc_env, "FONTCONFIG_FILE": str(config)},
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                )  # fmt: skip
            except OSError as e:
                raise LdsError("fontconfig_missing", f"{tool}: {e}", hint="apt install fontconfig") from e
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), 60)
            except TimeoutError as e:
                proc.kill()
                await proc.wait()
                raise LdsError("fontconfig_timeout", f"{tool} did not finish scanning the fonts in 60 s") from e
            return out.decode(errors="replace")

        async def families(config: Path) -> set[str]:
            return parse_families(await fc(config, "fc-list", "%{family}\n"))

        substitutions: dict[str, str] = {}
        fallback: str | None = None
        if env_fonts.android:
            cat = await asyncio.to_thread(android_fonts.catalog, env_fonts.android, lib)
            emoji = None
            if env_fonts.android_emoji_3d:
                from lds.devicelab.open_fonts import emoji_3d_path

                emoji = await asyncio.to_thread(emoji_3d_path, library)
            af = android_fonts.resolve(env_fonts.android, cat, emoji_3d=emoji)
            af = android_fonts.for_probe(af, env_fonts.android_probe)
            text = await asyncio.to_thread(android_fonts.fontconfig, af, fc_root)
            fallback = android_fonts.fallback_switch(af) if af.chain else None
            manifest.unlink(missing_ok=True)
        else:
            # the library's files of another OS than the identity's (one without any, this host's) never load: a Windows
            # identity takes Windows' Arial, a Mac one the Mac's
            osn = identity_platform(chrome_ranges.target_os(env) or HOST_OS)
            reject = await asyncio.to_thread(foreign_files, lib, osn)
            aliases = {**emulation.platform_aliases(env, env_fonts.families), **env_fonts.aliases}
            # closed (this host's font files without its rules) unless the profile is this Linux host itself: a device's
            # set is the families it has, a Linux identity's too (an Android tablet's desktop mode saw Cousine, Arimo
            # and Tinos through 30-metric-aliases.conf); on Windows and macOS the "system" configuration is the OS's
            # own fonts (a Linux identity's set there showed all of Windows' families)
            closed = emulation.font_platform(env) or not (keeps_host_identity(env) and sys.platform.startswith("linux"))
            closed = closed or env_fonts.library_only
            cache = fc_root / "cache" if closed else None
            only = env_fonts.library_only  # the library's files alone: no font of this host, fallback and emoji too
            if closed and not only and lib is not None and osn not in (None, HOST_OS):
                # another OS's identity whose OS's files the user imported: those alone, as a Device Lab session of such
                # a device (resolve._library_fonts): else a Windows identity on a Mac host takes the Mac's
                # Symbol.ttf (fontconfig prefers the higher fontversion), a Mac one on Windows Windows' Arial
                only = await asyncio.to_thread(lambda: any(p == osn for p, _how in platforms(lib).values()))
            # a Windows device's list names named instances as DirectWrite does ("Sitka Small"): the set's scan rules
            # keep such a name only where the list has it
            instances = await windows_instance_rules_here() if closed and sys.platform == "win32" else ""
            if closed and not instances and emulation.font_platform(env) == "win" and lib is not None:
                # elsewhere the font library's Windows files (a licensed PC's) name theirs so too: a Windows PC's
                # SitkaVF.ttf gives "Sitka Small", which a core font check needs
                found = fc_root / "instances.conf"
                found.write_text(emulation.fontconfig_conf(None, lib, cache=fc_root / "cache", library_only=True,
                                                           reject=reject), encoding="utf-8")  # fmt: skip
                instances = emulation.windows_instance_rules(await fc(found, "fc-list", emulation.INSTANCE_FORMAT))
            if closed and emulation.font_platform(env) == "mac":  # local() by CoreText's names, as Chrome on a Mac
                instances = emulation.coretext_name_rules()
            hashes = await asyncio.to_thread(digests, library) if env_fonts.faces else {}  # now, not a cached copy
            faces = emulation.face_files(env_fonts.faces, lib, hashes)
            if env_fonts.auto_substitute:
                scan = fc_root / "inventory.conf"
                inventory_conf = emulation.fontconfig_conf(
                    None, lib, cache=cache, scan_rules=instances, library_only=only, reject=reject
                )
                scan.write_text(inventory_conf, encoding="utf-8")
                inventory = await families(scan)
                named = {font_key(f) for f in env_fonts.families}
                pinned = {font_key(f) for f, _ps, _file in faces} & named
                missing_pins = pinned - {font_key(f) for f, _ps, file in faces if file}
                available = {f for f in inventory if font_key(f) not in missing_pins}
                explicit = {font_key(name) for name in aliases} | pinned
                wanted = [name for name in env_fonts.families if font_key(name) not in explicit]
                # metric-compatible first, else the most similar family of its kind: measured as present, named
                substitutions = {name: t for name, (t, _how) in similar_substitutions(wanted, available).items()}
                aliases.update(substitutions)
            if closed and not emulation.GENERIC_FONTS.get(emulation.font_platform(env) or ""):
                # no table of the identity's generic families (Linux's Monospace): they resolve within the set as this
                # host's rules order it (as a WebKit session's), not to whichever font sorts first (monospace was
                # DejaVu Sans)
                probe = fc_root / "generics.conf"
                probe.write_text(
                    emulation.fontconfig_conf(
                        env_fonts.families, lib, aliases, cache if only else None, faces, env_fonts.fallback,
                        library_only=only, reject=reject,
                    ),
                    encoding="utf-8",
                )  # fmt: skip
                for g in GENERICS:
                    pattern = g.replace("-", r"\-")  # fc-match's "-" starts a size: sans\-serif is the family
                    if g not in aliases and (t := (await fc(probe, "fc-match", "%{family[0]}", pattern)).strip()):
                        aliases[g] = t
            names = env_fonts.families
            if names is not None and emulation.font_platform(env) == "win":  # its files' other Windows names
                names = [*names, *windows_names(names)]
            text = emulation.fontconfig_conf(
                names, lib, aliases, cache, faces, env_fonts.fallback, scan_rules=instances,
                local_aliases=env_fonts.local_aliases,
                library_only=only, script_fallback=emulation.font_platform(env) in ("mac", "win"), reject=reject,
                unlisted=emulation.unlisted_families(env),
                # a Linux identity's: its sans-serif, as fontconfig's 49-sansserif.conf adds it
                default_family=emulation.LAST_RESORT_FAMILY.get(emulation.font_platform(env) or "")
                or aliases.get("sans-serif"),
            )  # fmt: skip
            if faces:
                rows = [{**f.model_dump(), "file": hashes.get(f.sha256)} for f in env_fonts.faces]
                manifest.write_text(json.dumps({"faces": rows}, indent=1) + "\n", encoding="utf-8")
            else:
                manifest.unlink(missing_ok=True)
        conf.write_text(text, encoding="utf-8")
        if not await families(conf):
            raise LdsError(
                "font_set_empty",
                "none of the profile's font families is installed on this machine",
                status=422,
                hint="install the fonts or upload them to the Device Lab font library",
            )
        return str(conf), substitutions, fallback

    async def _launch(self, profile_id: str, key: X25519PrivateKey | None = None) -> None:
        p = await self.profiles.set_status(profile_id, "STARTING")
        proc: asyncio.subprocess.Process | None = None
        relayed: int | None = None  # a host the desktop session's relay started: no child of this process
        try:
            if key is not None:
                await asyncio.to_thread(data_lock.unseal, self.profiles.paths(profile_id), key)
            start_check = await self.check_network(
                p.network_id, follow_exit=(p.environment or {}).get("follow_exit", True)
            )
            spec, netns = await self._build_spec(p, start_check)
            Path(spec.status_path).unlink(missing_ok=True)
            # a killed run's socket: _wait_ready would ask whatever holds its port now (Windows: another runtime's)
            self.socket_path(profile_id).unlink(missing_ok=True)
            spec_path = self.run_dir / f"{profile_id}.spec.json"
            argv = [sys.executable, "-m", "lds.runtime.host", "--spec", str(spec_path)]
            log_path = Path(spec.log_dir) / "host.log"
            if netns is not None:
                effective = await self.isolation.prepare(p, udp=spec.namespace_udp)
                spec.udp_tun = effective["namespace"].get("udp_tun")
                write_spec(spec_path, spec)
                host_pid = await self.isolation.spawn(p, argv, log_path)
            else:
                write_spec(spec_path, spec)
                if spec.desktop is not None and sys.platform in ("win32", "darwin"):  # the host in that session
                    relayed = host_pid = await desktop.spawn(spec.desktop, argv, dict(os.environ), str(Path.cwd()),
                                                             log_path)  # fmt: skip
                else:
                    with log_path.open("ab") as logf:
                        proc = await asyncio.create_subprocess_exec(
                            *argv,
                            stdin=asyncio.subprocess.DEVNULL,
                            stdout=logf,
                            stderr=logf,
                            start_new_session=True,
                            env=dict(os.environ),
                            # Windows: outside the server's console and its Ctrl+C, as the new session on POSIX; a
                            # hidden console, not none (DETACHED): a venv's python.exe starts the real interpreter,
                            # which opened a console window of its own on the desktop for every session
                            creationflags=desktop.NO_WINDOW if sys.platform == "win32" else 0,
                        )
                    host_pid = proc.pid
                effective = {
                    "level": "process",
                    "process": True,
                    "filesystem": "per-profile directory (0700)",
                    "network": "browser proxy mode" if spec.gateway else "host network stack",
                    "pid_namespace": False,
                }
                if spec.gateway:  # what keeps DNS and WebRTC of the profile inside the proxy (launch parameters)
                    effective["dns"] = "NATIVE (Local State dns_over_https.mode=off, --host-resolver-rules)" + (
                        "; the gateway resolves page names with the network's DNS servers through the proxy"
                        if spec.name_servers else "; page names: the proxy's resolver")  # fmt: skip
                    effective["webrtc_udp"] = webrtc_udp_label(spec)
                    effective["quic"] = quic_label(spec)
                    effective["proxy_locked"] = "--lds-proxy-locked" in spec.args
                elif (spec.local_state.get("dns_over_https") or {}).get("mode") == "secure":
                    effective["dns"] = "NATIVE (Local State dns_over_https.mode=secure: the network's DoH templates)"
            if spec.cpu_affinity:  # resource_limits.cpu_cores
                how = "job object affinity" if sys.platform == "win32" else "sched_setaffinity"
                effective["cpu_affinity"] = f"NATIVE ({how}): logical CPUs {spec.cpu_affinity}"
            ctime = psutil.Process(host_pid).create_time()
            status = await self._wait_ready(profile_id, host_pid, proc)
            async with self.db.session() as s:
                s.add(
                    RuntimeInstance(
                        profile_id=profile_id,
                        kind="browser",
                        host_pid=host_pid,
                        host_create_time=ctime,
                        browser_pid=status.get("browser_pid"),
                        socket_path=str(self.socket_path(profile_id)),
                        netns=netns,
                        info={
                            "browser": status.get("browser"),
                            "headless": spec.headless,
                            "display": spec.display_mode,
                        },
                    )
                )
                await s.commit()
            await self.profiles.set_status(
                profile_id, "RUNNING", self.start_warnings.pop(profile_id, None), isolation_effective=effective
            )
            self._watch(profile_id, host_pid, ctime, proc)
            self._follow_exit(p, spec, start_check)
        except BaseException as e:
            if proc is not None and proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()  # its profile lock is free before the data is sealed again
            if relayed is not None:
                with contextlib.suppress(psutil.Error):
                    host = psutil.Process(relayed)
                    host.kill()  # Windows: its job object ends Chromium with it
                    await asyncio.to_thread(host.wait, 10)
            if p.isolation == "os" and self.isolation is not None:
                with contextlib.suppress(LdsError):  # the namespace kills whatever started inside it
                    await self.isolation.release(profile_id)
            why = await self._seal(profile_id)
            await self._drop_tmp(profile_id)
            reason = (
                "start timed out"
                if isinstance(e, asyncio.CancelledError)
                else (e.message if isinstance(e, LdsError) else f"{type(e).__name__}: {e}")
            )
            if why:
                reason = f"{reason}; {UNSEALED}: {why}"
            await self.profiles.set_status(profile_id, "ERROR", reason, force=True)
            self.bus.publish("profile.error", id=profile_id, message=reason)
            raise

    async def _wait_ready(
        self, profile_id: str, host_pid: int, proc: asyncio.subprocess.Process | None
    ) -> dict[str, Any]:
        sock = self.socket_path(profile_id)
        while True:
            if (proc is not None and proc.returncode is not None) or not psutil.pid_exists(host_pid):
                st = read_status(self.status_path(profile_id)) or {}
                msg = st.get("message") or st.get("reason") or "runtime host exited during start"
                raise LdsError(st.get("code", "start_failed"), msg, hint=st.get("hint"))
            if sock.exists():
                with contextlib.suppress(LdsError):
                    status: dict[str, Any] = await control.call(sock, "status", timeout=5)
                    if status.get("state") == "running":
                        return status
            await asyncio.sleep(0.2)

    def _watch(self, profile_id: str, pid: int, ctime: float, proc: asyncio.subprocess.Process | None) -> None:
        old = self._watchers.get(profile_id)
        if old and not old.done():
            old.cancel()
        self._watchers[profile_id] = asyncio.create_task(self._watcher(profile_id, pid, ctime, proc))

    @staticmethod
    def _alive(pid: int, ctime: float) -> bool:
        try:
            p = psutil.Process(pid)
            return abs(p.create_time() - ctime) < 1 and p.status() != psutil.STATUS_ZOMBIE
        except psutil.Error:
            return False

    async def _watcher(self, profile_id: str, pid: int, ctime: float, proc: asyncio.subprocess.Process | None) -> None:
        if proc is not None:
            await proc.wait()
        else:
            while self._alive(pid, ctime):
                await asyncio.sleep(1)
        await self._on_exit(profile_id)

    def _follow_exit(self, p: Profile, spec: RuntimeSpec, start_check: dict[str, Any] | None) -> None:
        """a profile whose zone is its exit's (follow_exit, or no zone of its own) on a network with
        exit_recheck_s (a rotating proxy) takes a new exit's zone mid-session, on a Chromium build with patch 0091;
        one that follows the exit takes its languages too, with patch 0094 (the Intl locale at the next start)."""
        raw = p.environment or {}
        zone = spec.environment.get("timezone")
        follows = raw.get("follow_exit", True) or not raw.get("timezone")
        if p.network_id and zone and follows and "timezone_live" in spec.native_features:
            ip = ((start_check or {}).get("summary") or {}).get("ip")
            langs = spec.environment.get("languages") if raw.get("follow_exit", True) else None
            if "languages_live" not in spec.native_features:
                langs = None
            os_name = chrome_ranges.target_os(BrowserEnvironmentConfig.model_validate(spec.environment))
            follow = self.follow_exit_zone(p.id, p.network_id, zone, ip, languages=langs, os_name=os_name)
            self._exit_followers[p.id] = asyncio.create_task(follow)

    async def _runtime_zone(self, profile_id: str, got: dict[str, Any]) -> str | None:
        """The running Chromium's zone, and with `got`'s languages its languages (runtime host timezone.update: the
        files patches 0091 and 0094 read); None, or why not."""
        params = {k: got[k] for k in ("timezone", "languages") if got.get(k)}
        res = await control.call(self.socket_path(profile_id), "timezone.update", params, timeout=15)
        return res.get("error")

    async def follow_exit_zone(
        self,
        owner: str,
        network_id: str,
        zone: str,
        ip: str | None,
        apply: Any = None,
        languages: list[str] | None = None,
        os_name: str | None = None,
    ) -> None:
        """Every exit_recheck_s: the network's IP check and the local GeoIP database (reduced, as the check on start;
        history only); a new exit IP in another zone, or with `languages` (they follow the exit: the profile's of now)
        in a country of other languages, goes to `apply(got)` with the exit's values (exit_locale.exit_values on
        `os_name`; default: the profile `owner`'s running Chromium, which takes the languages only when it was given
        them), which answers None or why it cannot (that ends the follower). The caller cancels it with the session
        (_on_exit; a Device Lab WebKit session's _close_live).
        shortcut: a server restart does not restart it for the runtimes it adopts, until their next start; the
        position (patch 0013) stays the start's. So do the Intl locale and the speech voices, as in Chrome: its Intl
        locale is its UI locale, which a change of languages leaves until a restart, and it fires no voiceschanged
        for one (Chrome for Testing 158); the default voice stays the one of the locale."""
        from lds.services import diag_settings

        apply = apply or (lambda got: self._runtime_zone(owner, got if languages else {"timezone": got["timezone"]}))

        interval = (await self.networks.get(network_id)).config.get("exit_recheck_s")
        while interval:
            await asyncio.sleep(interval)
            d = await diag_settings.load(self)
            if not d.ip_echo_url:
                continue  # nothing to check the exit with (Settings → Diagnostics)
            req = NetworkTestRequest(ip_echo_url=d.ip_echo_url, ip_echo_field=d.ip_echo_field or None,
                                     geo_url=(d.geo_url or None) if not d.geoip_db else None)  # fmt: skip
            dbs = [Path(x) if x else None for x in (d.geoip_db, d.geoip_asn_db)]
            try:
                report = await self.networks.test(network_id, req, "system", *dbs, trigger="recheck")
            except LdsError as e:
                log.warning("exit_recheck_failed", owner=owner, error=e.message)
                continue
            summary = report.get("summary") or {}
            new_ip, tz = summary.get("ip"), summary.get("timezone")
            if not new_ip or new_ip == ip or not tz:
                continue
            got = {**exit_locale.exit_values(summary, os_name=os_name), "timezone": tz}
            moved = bool(languages and got.get("languages") and got["languages"] != languages)
            if tz != zone or moved:
                try:
                    why = await apply(got)
                except (LdsError, RuntimeError) as e:  # not taken (the runtime is busy or going away): next time
                    log.warning("exit_zone_update_failed", owner=owner, error=str(e))
                    continue
                if why:
                    log.warning("exit_zone_update_failed", owner=owner, error=why)
                    return
                changed = {"timezone": tz}
                if moved:  # the Intl locale, the UI's, and the voices stay the start's until a restart, as in Chrome
                    changed |= {"languages": got["languages"]}
                log.info("exit_zone_changed", owner=owner, old=zone, **changed)
                if owner in self.exit_applied:  # what a Device Lab verify of the session expects from now on
                    self.exit_applied[owner] = {**self.exit_applied[owner], **changed}
                self.bus.publish("profile.exit_changed", id=owner, **changed)
                zone, languages = tz, got["languages"] if moved else languages
            ip = new_ip

    async def _on_exit(self, profile_id: str) -> None:
        if follower := self._exit_followers.pop(profile_id, None):
            follower.cancel()
        st = read_status(self.status_path(profile_id)) or {}
        reason = st.get("reason")
        requested = profile_id in self._stop_requested
        self._stop_requested.discard(profile_id)
        if reason == "stopped" or requested:
            new, msg = "STOPPED", None
        elif reason == "browser_exited" and st.get("exit_code") == 0:
            new, msg = "STOPPED", "browser was closed"
        elif reason == "failed":
            new, msg = "ERROR", st.get("message", "runtime failed")
        elif reason == "browser_exited":
            new, msg = "CRASHED", st.get("message")
        else:
            new, msg = "CRASHED", "runtime host died without a status"
        if self.isolation is not None:  # kills whatever still runs in the namespace, before the data is sealed
            with contextlib.suppress(Exception):
                await self.isolation.release(profile_id)
        if why := await self._seal(profile_id):
            new, msg = "ERROR", f"{UNSEALED}: {why}"
        self.scheduler.release(profile_id)
        await self._drop_tmp(profile_id)
        paths, cdms = self.profiles.paths(profile_id), self.settings.data_dir / "browsers" / "widevine-cdm"
        for user_data in (paths.user_data, paths.ephemeral):  # a Device Lab session deletes its profile next
            await asyncio.to_thread(keep_widevine, user_data, cdms)
        await asyncio.to_thread(shutil.rmtree, paths.ephemeral, True)  # site data of the run
        await self.profiles.set_status(profile_id, new, msg, force=True)
        if self.camera_flags is not None:  # a photo's ring feeder stops with its last profile
            with contextlib.suppress(LdsError):
                if camera := (await self.profiles.get(profile_id)).camera_id:
                    await self.camera_flags.release(camera)
        async with self.db.session() as s:
            ri = await s.scalar(
                select(RuntimeInstance).where(
                    RuntimeInstance.profile_id == profile_id, RuntimeInstance.ended_at.is_(None)
                )
            )
            if ri is not None:
                ri.ended_at, ri.exit_reason = datetime.now(UTC), reason or "unknown"
                await s.commit()
        await self.audit.record(
            "profile.exit",
            target_type="profile",
            target_id=profile_id,
            outcome="ok" if new == "STOPPED" else "error",
            details={"status": new, "reason": msg},
        )

    async def _seal(self, profile_id: str) -> str | None:
        """Seal a profile's data again (it has a password) or finish an interrupted change of its password, once no
        browser runs on it: its runtime host is gone, so a browser left on the data is stopped here. None, or why its
        data stays unencrypted for now (the next start or exit, or a server restart, seals it)."""
        paths = self.profiles.paths(profile_id)
        try:
            p = await self.profiles.get(profile_id)
            public = (p.data_key or {}).get("public")
            if public and not await asyncio.to_thread(data_lock.stop_orphans, paths):
                return "a browser still runs on it"
            await asyncio.to_thread(data_lock.recover, paths, public)
        except (OSError, LdsError) as e:
            log.error("profile_seal_failed", profile=profile_id, error=str(e))
            return str(e)
        return None

    async def stop(self, profile_id: str, actor: str = "system", *, wait: bool = True, timeout: float = 30) -> Profile:
        p = await self.profiles.get(profile_id)
        if p.status in {"QUEUED", "VALIDATING"}:
            self.scheduler.cancel(profile_id)
            return await self.profiles.set_status(profile_id, "STOPPED", "start cancelled", force=True)
        if p.status in {"STOPPED", "CREATED", "ERROR", "CRASHED", "IMPORT_FAILED"}:
            return p
        self._stop_requested.add(profile_id)
        if p.status != "STOPPING":
            await self.profiles.set_status(profile_id, "STOPPING", force=True)
        await self.audit.record("profile.stop", actor=actor, target_type="profile", target_id=profile_id)
        with contextlib.suppress(LdsError):
            await control.call(self.socket_path(profile_id), "stop", timeout=5)
        if not wait:
            return await self.profiles.get(profile_id)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            p = await self.profiles.get(profile_id)
            if p.status not in {"STOPPING", "RUNNING", "STARTING"}:
                return p
            await asyncio.sleep(0.2)
        await self._kill_host(profile_id)
        await asyncio.sleep(1)
        return await self.profiles.get(profile_id)

    async def _kill_host(self, profile_id: str) -> None:
        async with self.db.session() as s:
            ri = await s.scalar(
                select(RuntimeInstance).where(
                    RuntimeInstance.profile_id == profile_id, RuntimeInstance.ended_at.is_(None)
                )
            )
        if ri and ri.host_pid and ri.host_create_time and self._alive(ri.host_pid, ri.host_create_time):
            log.warning("killing_runtime_host", profile=profile_id, pid=ri.host_pid)
            with contextlib.suppress(ProcessLookupError, psutil.NoSuchProcess):
                psutil.Process(ri.host_pid).kill()  # Windows: its job object ends Chromium with it
        if ri and ri.browser_pid and sys.platform != "win32":
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(ri.browser_pid, signal.SIGKILL)

    async def runtime_status(self, profile_id: str) -> dict[str, Any]:
        result: dict[str, Any] = await control.call(self.socket_path(profile_id), "status")
        return result

    async def adopt_all(self) -> dict[str, int]:
        """After a server restart: re-attach live runtime hosts, settle profiles whose runtime is gone."""
        adopted = settled = 0
        async with self.db.session() as s:
            active = (
                await s.scalars(
                    select(Profile).where(
                        Profile.status.in_(["VALIDATING", "QUEUED", "STARTING", "RUNNING", "STOPPING"])
                    )
                )
            ).all()
        for p in active:
            async with self.db.session() as s:
                ri = await s.scalar(
                    select(RuntimeInstance)
                    .where(RuntimeInstance.profile_id == p.id, RuntimeInstance.ended_at.is_(None))
                    .order_by(RuntimeInstance.started_at.desc())
                )
            alive = bool(ri and ri.host_pid and ri.host_create_time and self._alive(ri.host_pid, ri.host_create_time))
            if alive and ri is not None:
                with contextlib.suppress(LdsError):
                    st = await control.call(self.socket_path(p.id), "status", timeout=5)
                    if st.get("profile_id") == p.id:
                        await self.profiles.set_status(p.id, "RUNNING", None, force=True)
                        self.scheduler.hold(p.id, "browser")
                        self._watch(p.id, ri.host_pid, ri.host_create_time, None)  # type: ignore[arg-type]
                        adopted += 1
                        continue
            await self._on_exit(p.id)
            settled += 1
        async with self.db.session() as s:  # profiles with a password that were not running: finish what a crash left
            locked = (await s.scalars(select(Profile.id).where(Profile.data_key.is_not(None)))).all()
        for pid in set(locked) - {p.id for p in active}:
            await self._seal(pid)
        # TMPDIRs a kill of the server or of a runtime host mid-exit left behind
        await asyncio.to_thread(sweep_tmp, self.run_dir, set(self._watchers))
        return {"adopted": adopted, "settled": settled}

    async def shutdown(self) -> None:
        """Server stops; runtimes keep running (independent runtime). Only watchers end."""
        probes = [*self._probes.values()]
        for t in [*self._watchers.values(), *self._exit_followers.values(), *probes]:
            t.cancel()
        self._watchers.clear()
        self._exit_followers.clear()
        await asyncio.gather(*probes, return_exceptions=True)  # their Chromium and Xvfb are stopped first

    async def stop_all(self) -> None:
        async with self.db.session() as s:
            ids = (await s.scalars(select(Profile.id).where(Profile.status.in_(["RUNNING", "STARTING"])))).all()
        await asyncio.gather(*(self.stop(i) for i in ids), return_exceptions=True)
