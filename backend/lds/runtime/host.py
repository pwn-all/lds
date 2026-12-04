"""`lds-runtime`: owns one profile's Chromium, CDP supervisor and network gateway.

Runs in its own session so it survives restarts of `lds serve`. Chromium is attached through
`--remote-debugging-pipe`: if this process dies, the pipe closes and Chromium exits (fail-closed).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import psutil

from lds.core.errors import LdsError
from lds.core.logging import configure_logging, get_logger
from lds.core.paths import try_lock
from lds.network import blocklist
from lds.network.factory import build_dialer
from lds.network.gateway import Socks5Gateway
from lds.platform import cpu_affinity
from lds.runtime.browser import emulation
from lds.runtime.browser.cdp import CdpClosed, CdpConnection, CdpError
from lds.runtime.browser.supervisor import Supervisor
from lds.runtime.control import ControlServer
from lds.runtime.display import host_screen, window_extent
from lds.runtime.spec import RuntimeSpec
from lds.schemas.environment import BrowserEnvironmentConfig

log = get_logger("lds.runtime")
WINDOWS = sys.platform == "win32"


# in user_data_dir: LDS set Local State dns_over_https.mode=off (proxy mode), undone once the profile has no proxy
DOH_OFF_MARKER = ".lds-doh-off"


def _merge(dst: dict[str, Any], src: dict[str, Any]) -> None:
    for k, v in src.items():
        if v is None:  # a key LDS owns that the profile no longer sets
            dst.pop(k, None)
        elif isinstance(v, dict):
            if not isinstance(dst.get(k), dict):
                dst[k] = {}
            _merge(dst[k], v)
        else:
            dst[k] = v


def _merge_json(path: Path, *sources: dict[str, Any]) -> None:
    """Merge `sources` into the JSON object in `path`. A missing file starts empty; an unparsable one is moved aside
    (`<name>.lds-bad`) and starts empty; any other read error fails the start rather than drop Chromium's state."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    data: Any = {}
    with contextlib.suppress(FileNotFoundError):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:  # also UnicodeDecodeError
            data = None
        if not isinstance(data, dict):
            path.replace(path.with_name(path.name + ".lds-bad"))
            log.warning("json_state_unparsable", path=str(path))
            data = {}
    for src in sources:
        _merge(data, src)
    tmp = path.with_suffix(".lds-tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


NETWORK_SERVICE = "--utility-sub-type=network.mojom.NetworkService"
RELAY_UNGUARDED_HINT = (
    "the build must hand every --lds-* switch to its child processes (patch 0014, feature child_switches): install a "
    "build made by native/chromium/build.sh"
)


def _switches(p: psutil.Process) -> list[str]:
    # headed Chromium rewrites its process title: one space-joined string instead of NUL-separated arguments
    argv = p.cmdline()
    return [*argv[0].split(), *argv[1:]] if argv else []


def network_service_switches(browser_pid: int) -> list[str] | None:
    """The command line of the process that runs Chromium's network service: its utility process, or the browser when
    it runs the service in process; None while there is none."""
    browser = psutil.Process(browser_pid)
    own = _switches(browser)
    if "--single-process" in own or any(
        a.startswith("--enable-features=") and "NetworkServiceInProcess" in a for a in own
    ):
        return own
    for child in browser.children(recursive=True):
        with contextlib.suppress(psutil.Error):
            if NETWORK_SERVICE in (argv := _switches(child)):
                return argv
    return None


async def guard_network_service(browser_pid: int, required: list[str], timeout: float = 15) -> None:
    """Every UDP socket the relay must carry (WebRTC, QUIC) belongs to the network service. Started without
    the relay's switches, it would send UDP around the proxy: the run stops instead (fail closed)."""
    deadline = time.monotonic() + timeout
    while (argv := await asyncio.to_thread(network_service_switches, browser_pid)) is None:
        if time.monotonic() > deadline:
            raise LdsError(
                "udp_relay_unguarded",
                f"Chromium's network service did not start within {timeout:g} s, so its UDP relay switches could not "
                "be checked; the run was stopped",
                hint=RELAY_UNGUARDED_HINT,
            )
        await asyncio.sleep(0.2)
    if missing := [s for s in required if s not in argv]:
        # /proc shows a child's command line (its process title) only up to one page: what follows is not seen
        cut = len("\0".join(argv)) + 1 >= 4096
        why = " (its command line in /proc is cut at 4096 bytes: a long --lds-* switch must go through "
        why += "--lds-switches-file, feature switches_file_long)"
        raise LdsError(
            "udp_relay_unguarded",
            f"Chromium's network service runs without {', '.join(missing)}: its UDP could leave around the proxy, so "
            "the run was stopped" + (why if cut else ""),
            hint=RELAY_UNGUARDED_HINT,
        )


def gpu_pids(browser_pid: int) -> list[int]:
    """Chromium's GPU process(es) among the browser's descendants (the unsandboxed zygote forks it)."""
    try:
        children = psutil.Process(browser_pid).children(recursive=True)
    except psutil.Error:
        return []
    out = []
    for c in children:
        with contextlib.suppress(psutil.Error):
            if "--type=gpu-process" in " ".join(c.cmdline()):
                out.append(c.pid)
    return out


SWITCHES_FILE_MAX = 100 * 1024  # patch 0014 (win-0014 too): Chromium reads at most this, else exits with code 64
# CreateProcess takes 32767 characters with the NUL; 64 for --remote-debugging-io-pipes, which _spawn_windows adds
WINDOWS_COMMAND_LINE_MAX = 32767 - 64
ARG_MAX_LINUX = 128 * 1024  # MAX_ARG_STRLEN: one argument with its NUL, else exec fails with E2BIG


def check_window_fits(env: BrowserEnvironmentConfig, mode: str, screen: tuple[int, int] | None) -> None:
    """LD9: the OS keeps a headed window on this host's own screen (its display, the person's desktop) within it: a
    larger one opened smaller than its page (a Mac identity at scale 2, 1470x835, was 970x550 on a 1920x1080 desktop:
    outerWidth under innerWidth). Such a start fails before Chromium runs, never with a clipped window. `screen`:
    display.host_screen()'s."""
    if mode not in ("display", "desktop") or screen is None:
        return
    right, bottom = window_extent(env)
    if right > screen[0] or bottom > screen[1]:
        raise LdsError(
            "window_exceeds_screen",
            f"the profile's window would end at {right}x{bottom} px, beyond this screen's {screen[0]}x{screen[1]}: the "
            "OS would open it smaller than its page (outerWidth under innerWidth)",
            hint="run the profile headless, or give it a smaller screen, viewport or device scale factor",
        )


def check_launch_limits(argv: list[str], file_switches: dict[str, str] | None, platform: str = sys.platform) -> None:
    """Fails the start, before Chromium runs, where Chromium could not start: a switches file above what patch 0014
    reads, a command line above what Windows' CreateProcess or one argument above what Linux's exec takes."""

    def longest(values: dict[str, str]) -> str:
        top = sorted(values.items(), key=lambda kv: -len(kv[1]))[:3]
        return ", ".join(f"{k} ({len(v)} bytes)" for k, v in top)

    hint = "a long value comes from the profile's device (fonts, voices, captured lists): shorten it in the profile"
    if file_switches is not None and (size := len(json.dumps(file_switches).encode())) > SWITCHES_FILE_MAX:
        raise LdsError(
            "switches_file_too_large",
            f"Chromium's switches file would be {size} bytes, above the {SWITCHES_FILE_MAX} it reads, so the browser "
            f"would not start; the longest: {longest(file_switches)}",
            hint=hint,
        )
    named = {a.partition("=")[0]: a for a in argv[1:]}
    if platform == "win32" and (n := len(subprocess.list2cmdline(argv))) > WINDOWS_COMMAND_LINE_MAX:
        raise LdsError(
            "command_line_too_long",
            f"Chromium's command line would be {n} characters, above the {WINDOWS_COMMAND_LINE_MAX} Windows starts a "
            f"process with; the longest: {longest(named)}",
            hint=hint,
        )
    if platform == "linux" and (n := max(len(a.encode()) + 1 for a in argv)) > ARG_MAX_LINUX:
        raise LdsError(
            "command_line_too_long",
            f"a Chromium switch would be {n} bytes, above the {ARG_MAX_LINUX} Linux passes as one argument; the "
            f"longest: {longest(named)}",
            hint=hint,
        )


def _rotate(path: Path, limit: int = 10 * 1024 * 1024) -> None:
    if path.exists() and path.stat().st_size > limit:
        path.replace(path.with_suffix(path.suffix + ".1"))


class RuntimeHost:
    def __init__(self, spec: RuntimeSpec, *, install_signal_handlers: bool = True) -> None:
        self.spec = spec
        self.install_signal_handlers = install_signal_handlers
        self.env = BrowserEnvironmentConfig.model_validate(spec.environment)
        self.state = "starting"
        self.started_at = time.time()
        self.proc: asyncio.subprocess.Process | None = None
        self.cdp: CdpConnection | None = None
        self.supervisor: Supervisor | None = None
        self.gateway: Socks5Gateway | None = None
        self.udp_relay: Any = None  # lds.network.udp_relay.TunUdpRelay in a namespace with SOCKS5 UDP
        self.audio: Any = None  # lds.media.audio.VirtualAudio: the profile's microphone and speakers
        self.version: dict[str, Any] = {}
        self.display: Any = None  # lds.runtime.display.VirtualDisplay: no display on this machine
        self.stop_event = asyncio.Event()
        self.control = ControlServer(Path(spec.socket_path))
        self.control.methods.update(
            {
                "status": self.m_status,
                "stop": self.m_stop,
                "open_url": self.m_open_url,
                "cdp": self.m_cdp,
                "evaluate": self.m_evaluate,
                "navigate": self.m_navigate,
                "emulation.update": self.m_emulation_update,
                "screen.rotate": self.m_screen_rotate,
                "timezone.update": self.m_timezone_update,
                "gpu_quota.update": self.m_gpu_quota_update,
            }
        )
        self.gpu_quota: dict[str, Any] | None = None  # env.gpu_throttling_rate: {rate, cgroup, pids, error}
        self.extensions: list[Any] = []  # optional features (diagnostics, screencast) register here
        # the identifying --lds-* switches (spec.file_switches): Chromium reads this 0600 file once, at start
        self.switches_file = Path(spec.env["TMPDIR"]) / "lds-switches.json" if spec.file_switches else None
        # patch 0070: the CPU rate the browser reads every 250 ms (--lds-cpu-throttling); a calibration rewrites it
        throttles = "cpu_throttling" in spec.native_features
        self.cpu_rate_file = Path(spec.env["TMPDIR"]) / "lds-cpu-rate" if throttles else None
        # patch 0091: the zone the browser reads every second (--lds-timezone-file); an exit re-check of a
        # rotating proxy rewrites it (timezone.update)
        live_zone = "timezone_live" in spec.native_features and "timezone" in spec.native_features and self.env.timezone
        self.tz_file = Path(spec.env["TMPDIR"]) / "lds-timezone" if live_zone else None
        # patch 0094: the languages the browser reads every second (--lds-languages-file, after the start's Intl
        # locale, which stays); a new exit in another country rewrites them (timezone.update)
        live_langs = "languages_live" in spec.native_features
        self.lang_file = Path(spec.env["TMPDIR"]) / "lds-languages" if live_langs else None

    # ---- control methods -------------------------------------------------
    async def m_status(self, _p: dict[str, Any]) -> dict[str, Any]:
        mem = 0
        if self.proc is not None:
            with contextlib.suppress(psutil.Error):
                parent = psutil.Process(self.proc.pid)
                mem = sum(p.memory_info().rss for p in [parent, *parent.children(recursive=True)])
        sup = self.supervisor
        extension_status = {k: v for ext in self.extensions if hasattr(ext, "status") for k, v in ext.status().items()}
        return {
            **extension_status,
            "profile_id": self.spec.profile_id,
            "state": self.state,
            "host_pid": os.getpid(),
            "browser_pid": self.proc.pid if self.proc else None,
            "browser": self.version,
            "headless": self.spec.headless,
            "xvfb": self.display.snapshot() if self.display else None,  # headed on an LDS-managed virtual display
            "display_mode": self.spec.display_mode,  # desktop: a window on this user's desktop session
            "webgl_rendering": self.spec.webgl_rendering,  # the GPU or SwiftShader (two modes)
            "started_at": self.started_at,
            "rss_bytes": mem,
            "cdp_relay": self.spec.cdp_relay,  # automation through the token relay over the pipe, no port
            "automation_stealth": self.spec.automation_stealth,  # patch 0063: the relay's client leaves no trace
            "gateway": dict(self.gateway.snapshot(), port=self.gateway.port, upstream=self.gateway.dialer.describe())
            if self.gateway
            else None,
            "udp_relay": self.udp_relay.snapshot() if self.udp_relay else None,
            "audio": self.audio.snapshot() if self.audio else None,
            "font_substitutions": self.spec.font_substitutions,
            "emulation": {
                # every value is a launch switch, pref or env, CPU throttling too (patch 0070); nothing over DevTools
                "mode": "native",
                "native": self.spec.native_features,
                "switches_file": sorted(self.spec.file_switches),  # names only: --lds-switches-file, not the cmdline
                "applied": {k: n for k, n in sup.applied.items() if k.startswith("Emulation.")} if sup else {},
                "errors": sup.errors if sup else {},
                "cpu_throttling_rate": self.env.cpu_throttling_rate,
                "tls_min_version": self.env.tls_min_version,
            },
            "gpu_quota": self.gpu_quota,
            "pages": [{"id": p["targetId"], "url": p.get("url"), "title": p.get("title")} for p in sup.pages()]
            if sup
            else [],
        }

    async def m_stop(self, _p: dict[str, Any]) -> dict[str, Any]:
        self.stop_event.set()
        return {"stopping": True}

    async def m_open_url(self, p: dict[str, Any]) -> dict[str, Any]:
        url = str(p.get("url", "about:blank"))
        if not (url == "about:blank" or url.startswith(("http://", "https://"))):
            raise LdsError("bad_url", "only http(s) URLs can be opened")
        return {"target_id": await self.open_page(url)}

    async def m_cdp(self, p: dict[str, Any]) -> Any:
        """Single CDP call for the control plane (browser-level or a page session). No Emulation domain: values are
        launch switches and the supervisor throttles the CPU itself."""
        assert self.cdp is not None
        method = str(p["method"])
        if method.split(".", 1)[0] not in {
            "Browser",
            "Target",
            "Page",
            "Runtime",
            "Network",
            "Storage",
            "DOM",
            "Input",
        }:
            raise LdsError("cdp_denied", f"domain of {method} is not allowed")
        try:
            return await self.cdp.send(method, p.get("params") or {}, p.get("session_id"))
        except CdpError as e:
            raise LdsError("cdp_error", str(e)) from e

    async def m_evaluate(self, p: dict[str, Any]) -> Any:
        """Evaluate an expression in a page (control socket only; used by diagnostics and tests)."""
        assert self.cdp is not None and self.supervisor is not None
        found = self.supervisor.page_session(p.get("target_id"))
        if found is None:
            raise LdsError("no_page", "no page to evaluate in")
        _target, session = found
        res = await self.cdp.send(
            "Runtime.evaluate",
            {
                "expression": str(p["expression"]),
                "awaitPromise": True,
                "returnByValue": True,
                "userGesture": bool(p.get("user_gesture")),
            },
            session,
            timeout=float(p.get("timeout", 30)),
        )
        if "exceptionDetails" in res:  # the error itself ("NotAllowedError: ..."), not only "Uncaught (in promise)"
            d = res["exceptionDetails"]
            raise LdsError("js_exception", str((d.get("exception") or {}).get("description") or d.get("text")))
        return res.get("result", {}).get("value")

    async def m_gpu_quota_update(self, p: dict[str, Any]) -> dict[str, Any]:
        """The GPU process's cgroup quota at another rate (Device Lab's live calibration), with a restarted GPU
        process moved in again."""
        rate = p.get("rate")
        if self.gpu_quota is None or not isinstance(rate, int | float) or not 1 <= rate <= 20:
            raise LdsError("bad_request", "the browser runs without a GPU quota, or the rate is not in 1..20")
        await self._gpu_quota(float(rate))
        return dict(self.gpu_quota)

    async def _gpu_quota(self, rate: float) -> None:
        """env.gpu_throttling_rate: the GPU process (found among the browser's descendants; Chromium starts it with the
        browser) joins a cgroup of its own at 1/rate of this host's CPUs. A failure is recorded, the browser runs on."""
        from lds.platform.linux import cgroup

        assert self.proc is not None
        q: dict[str, Any] = {"rate": rate, "cgroup": None, "pids": [], "error": None}
        try:
            cg = Path(self.gpu_quota["cgroup"]) if self.gpu_quota and self.gpu_quota["cgroup"] else None
            cg = cg or cgroup.gpu_cgroup(self.spec.profile_id[:13])
            q["cgroup"] = str(cg)
            cgroup.set_share(cg, rate)
            for _ in range(50):  # the GPU process starts with the browser, a moment after it answers on the pipe
                if pids := gpu_pids(self.proc.pid):
                    break
                await asyncio.sleep(0.1)
            q["pids"] = cgroup.join(cg, pids)
            if not q["pids"]:
                q["error"] = "no GPU process found among the browser's processes"
        except (LdsError, OSError) as e:
            q["error"] = e.message if isinstance(e, LdsError) else f"{e.strerror or e}"
        self.gpu_quota = q
        if q["error"]:
            log.warning("gpu_quota_failed", profile=self.spec.profile_id, error=q["error"])

    async def m_emulation_update(self, p: dict[str, Any]) -> dict[str, Any]:
        """Change CPU throttling of the running browser (live calibration): every renderer's JavaScript threads take
        the new rate from the file within 250 ms (patch 0070)."""
        try:
            env = BrowserEnvironmentConfig.model_validate(
                {**self.env.model_dump(mode="json"), "cpu_throttling_rate": p.get("cpu_throttling_rate")}
            )
        except ValueError as e:
            raise LdsError("bad_params", str(e)) from e
        if self.cpu_rate_file is None:
            return {"cpu_throttling_rate": self.env.cpu_throttling_rate,
                    "error": "this build has no CPU throttling (patch 0070, cpu_throttling)"}  # fmt: skip
        self.env = env
        self._write_cpu_rate(env.cpu_throttling_rate)
        await asyncio.sleep(0.4)  # the browser's next read of the file
        return {"cpu_throttling_rate": env.cpu_throttling_rate, "error": None}

    async def m_screen_rotate(self, p: dict[str, Any]) -> dict[str, Any]:
        """Turn the profile's screen: patch 0041 takes Emulation.updateScreen's rotation alone as the
        device turned, in every page (screen.orientation, its change event, the screen's and view's sides); a build
        without it refuses (screen_rotation), and a desktop's screen does not turn."""
        angle = p.get("angle")
        if angle not in (0, 90, 180, 270):
            raise LdsError("bad_params", "angle is 0, 90, 180 or 270")
        if "screen_rotation" not in self.spec.native_features or not self.env.screen:
            raise LdsError("not_supported", "turning the screen needs a profile screen and patch 0041's "
                           "screen_rotation (build feature)", status=409)  # fmt: skip
        if not self.env.mobile:  # a desktop's view turned gave innerWidth beyond outerWidth
            raise LdsError("not_supported", "only a phone's or tablet's screen turns; a desktop monitor's angle is "
                           "the profile's screen_rotation at the start", status=409)  # fmt: skip
        assert self.cdp is not None
        try:
            screens = (await self.cdp.send("Emulation.getScreenInfos")).get("screenInfos") or [{}]
            await self.cdp.send("Emulation.updateScreen", {"screenId": screens[0].get("id", "0"), "rotation": angle})
        except CdpError as e:
            raise LdsError("cdp_error", str(e)) from e
        return {"angle": angle}

    async def m_timezone_update(self, p: dict[str, Any]) -> dict[str, Any]:
        """Move the running browser to a new exit (mid-session): its zone, and given `languages` its
        languages. The browser reads the files within a second: every renderer, worker and later renderer takes the
        zone (patch 0091); every page's navigator.languages and Accept-Language the languages (patch 0094); no
        DevTools. The Intl locale stays the start's, as in Chrome, whose Intl locale is its UI locale: a change of
        languages leaves it until a restart (Chrome for Testing 158, open and new tabs alike)."""
        zone = str(p.get("timezone") or "")
        langs = p.get("languages")
        start_locale = self.env.locale or self.env.languages[0]
        new = {"timezone": zone, **({"languages": langs, "locale": start_locale} if langs else {})}
        try:
            env = BrowserEnvironmentConfig.model_validate({**self.env.model_dump(mode="json"), **new})
        except ValueError as e:
            raise LdsError("bad_params", str(e)) from e
        if self.tz_file is None:
            return {"timezone": self.env.timezone,
                    "error": "this build has no live time zone (patch 0091, timezone_live)"}  # fmt: skip
        if langs and self.lang_file is None:
            return {"timezone": self.env.timezone,
                    "error": "this build has no live languages (patch 0094, languages_live)"}  # fmt: skip
        self.env = env
        self._write_zone(zone)
        if langs:
            self._write_languages()
        await asyncio.sleep(1.2)  # the browser's next read of the files
        return {"timezone": zone, **({"languages": env.languages} if langs else {}), "error": None}

    async def m_navigate(self, p: dict[str, Any]) -> dict[str, Any]:
        assert self.cdp is not None and self.supervisor is not None
        found = self.supervisor.page_session(p.get("target_id"))
        if found is None:
            raise LdsError("no_page", "no page to navigate")
        _target, session = found
        url = str(p.get("url", ""))
        if not url.startswith(("http://", "https://")):
            raise LdsError("bad_url", "only http(s) URLs can be opened")
        await self.cdp.send("Page.enable", {}, session)
        loaded = asyncio.get_running_loop().create_future()

        def on_load(_params: dict[str, Any], sid: str | None) -> None:
            if sid == session and not loaded.done():
                loaded.set_result(True)

        self.cdp.on("Page.loadEventFired", on_load)
        timeout = min(float(p.get("timeout", 15)), 60)
        try:
            try:
                res = await self.cdp.send("Page.navigate", {"url": url}, session, timeout=timeout)
            except TimeoutError:
                with contextlib.suppress(CdpError, CdpClosed, TimeoutError):
                    await self.cdp.send("Page.stopLoading", {}, session, timeout=5)
                return {"ok": False, "error": "ERR_TIMED_OUT (no response within the navigation timeout)"}
            if res.get("errorText"):
                return {"ok": False, "error": res["errorText"]}
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(loaded, timeout)
            return {"ok": True}
        finally:
            self.cdp.off("Page.loadEventFired", on_load)

    # ---- browser lifecycle ----------------------------------------------
    async def open_page(self, url: str) -> str:
        """Create a tab, wait until the supervisor applied the environment, then navigate."""
        assert self.cdp is not None and self.supervisor is not None
        res = await self.cdp.send("Target.createTarget", {"url": "about:blank"})
        target_id = res["targetId"]
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.supervisor.ready_event(target_id).wait(), 10)
        session = self.supervisor.by_target.get(target_id)
        if url != "about:blank" and session:
            await self.cdp.send("Page.navigate", {"url": url}, session)
        return str(target_id)

    def _argv(self) -> list[str]:
        s = self.spec
        argv = [
            s.chrome_path,
            f"--user-data-dir={s.user_data_dir}",
            "--remote-debugging-pipe",
            "--no-first-run",
            "--no-default-browser-check",
            "--no-startup-window",
            *s.args,
        ]
        # the pipe is LDS's own control: manual work is not automation (stock Blink switch); automation stealth
        # keeps it with the relay too
        if not s.cdp_relay or s.automation_stealth:
            argv.append("--disable-blink-features=AutomationControlled")
        if s.headless:
            argv.append("--headless=new")
        if self.gateway is not None:
            argv += [f"--proxy-server=socks5://127.0.0.1:{self.gateway.port}", "--proxy-bypass-list=<-loopback>"]
        else:  # the profile's own network, never this machine's proxy settings (Windows': WPAD lookups on the LAN)
            argv.append("--no-proxy-server")
        if s.udp_relay and self.udp_relay is not None:
            argv.append(f"--lds-udp-relay={self.udp_relay.port}")
        if self.switches_file is not None:
            argv.append(f"--lds-switches-file={self.switches_file}")
        if self.cpu_rate_file is not None:
            self._write_cpu_rate(self.env.cpu_throttling_rate)
            argv.append(f"--lds-cpu-throttling={self.cpu_rate_file}")
        if self.tz_file is not None and self.env.timezone:
            self._write_zone(self.env.timezone)
            argv.append(f"--lds-timezone-file={self.tz_file}")
        if self.lang_file is not None:
            self._write_languages()
            argv.append(f"--lds-languages-file={self.lang_file}")
        return argv

    @staticmethod
    def _write_whole(path: Path, text: str) -> None:
        """`text` into `path` whole: the browser polls it and never reads a half-written value. Windows refuses the
        swap while the browser has the file open for its read: tried again."""
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        for wait in (0.01, 0.05, 0.25, None):
            try:
                tmp.replace(path)
                return
            except PermissionError:
                if wait is None:
                    raise
                time.sleep(wait)

    def _write_zone(self, zone: str) -> None:
        assert self.tz_file is not None
        self._write_whole(self.tz_file, zone + "\n")

    def _write_languages(self) -> None:
        """Patch 0094's file: the start's Intl locale (--lds-locale's, else the first language, --lang's; kept), the
        languages."""
        assert self.lang_file is not None
        locale, langs = self.env.locale or self.env.languages[0], ",".join(self.env.languages)
        self._write_whole(self.lang_file, f"{locale}\n{langs}\n")

    def _write_cpu_rate(self, rate: float | None) -> None:
        assert self.cpu_rate_file is not None
        self._write_whole(self.cpu_rate_file, f"{rate or 1:g}\n")

    def _apply_prefs(self) -> None:
        """Merge LDS-managed prefs and the permissions (content settings) into Default/Preferences, and the
        browser-wide ones into Local State; the profile lock guarantees Chromium is not running."""
        ud = Path(self.spec.user_data_dir)
        _merge_json(ud / "Default" / "Preferences", self.spec.prefs, emulation.permission_prefs(self.spec.permissions))
        local_state, marker = dict(self.spec.local_state), ud / DOH_OFF_MARKER
        dns = dict(local_state.get("dns_over_https") or {})
        doh = dns.get("mode")  # LDS's "off" (a proxy), "secure" (a direct DoH)
        prev = marker.read_text(encoding="utf-8").strip() if marker.exists() else ""
        if doh is None and prev:  # LDS's mode goes, Chromium's stock one comes back
            dns["mode"] = None
        if prev == "secure" and doh != "secure":  # LDS's templates go with it, also under a proxy's "off"
            dns["templates"] = None
        if dns:
            local_state["dns_over_https"] = dns
        if local_state:
            _merge_json(ud / "Local State", local_state)
        if doh is not None:
            marker.write_text(doh, encoding="utf-8")
        else:
            marker.unlink(missing_ok=True)

    async def _launch(self) -> None:
        self._apply_prefs()
        argv = self._argv()
        check_launch_limits(argv, self.spec.file_switches if self.switches_file is not None else None)
        if self.spec.display_mode in ("display", "desktop"):
            check_window_fits(self.env, self.spec.display_mode, host_screen(self.env))
        if self.switches_file is not None:
            self.switches_file.unlink(missing_ok=True)
            # Windows: no modes; the private run directory's ACL (this user, SYSTEM, Administrators) is the file's
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(self.switches_file, flags, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.spec.file_switches, f)
        if WINDOWS:
            await self._spawn_windows(argv)
        else:
            await self._spawn_posix(argv)
        assert self.proc is not None and self.cdp is not None
        log_path = Path(self.spec.log_dir) / "chrome.log"
        try:
            self.version = await self.cdp.send("Browser.getVersion", timeout=30)
            if self.switches_file is not None:  # read by now: the browser hands them on through its environment
                self.switches_file.unlink(missing_ok=True)
        except (CdpClosed, TimeoutError) as e:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.proc.wait(), 2)
            code = self.proc.returncode
            raise LdsError(
                "browser_start_failed" if code is None else "browser_exited_at_start",
                (
                    f"Chromium exited with code {code} during start"
                    if code is not None
                    else "Chromium did not answer on the debugging pipe"
                )
                + f"; see {log_path}",
                hint="run `lds doctor`; on Ubuntu 23.10+ the sandbox needs an AppArmor userns profile",
            ) from e
        if self.spec.udp_relay and self.udp_relay is not None:  # before LDS opens any target (fail closed)
            quic = ["--lds-quic-relay"] if "--lds-quic-relay" in self.spec.args else []
            await guard_network_service(self.proc.pid, [f"--lds-udp-relay={self.udp_relay.port}", *quic])
        self.supervisor = Supervisor(self.cdp, self.env, observe_connections=self.spec.cdp_relay)
        await self.supervisor.start()
        if self.env.gpu_throttling_rate is not None:
            await self._gpu_quota(self.env.gpu_throttling_rate)
        for url in self.spec.start_urls or ["about:blank"]:
            await self.open_page(url)

    async def _spawn_posix(self, argv: list[str]) -> None:
        r_in, w_in = os.pipe()  # we write -> browser reads fd 3
        r_out, w_out = os.pipe()  # browser writes fd 4 -> we read
        hi_r, hi_w = 200, 201
        os.dup2(r_in, hi_r)
        os.dup2(w_out, hi_w)

        cpus = list(self.spec.cpu_affinity)

        def child_fds() -> None:
            os.dup2(hi_r, 3)
            os.dup2(hi_w, 4)
            cpu_affinity.pin_this_process(cpus)  # before exec: every process Chromium starts inherits it

        log_path = Path(self.spec.log_dir) / "chrome.log"
        _rotate(log_path)
        logf = log_path.open("ab")
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=logf,
                stderr=logf,
                env=self.spec.env,
                cwd=self.spec.env.get("HOME", "/"),
                # Parent fds 3/4 are taken (lock, log, event loop), so the subprocess error pipe is
                # elsewhere; the child keeps only 3/4, which child_fds() turns into the CDP pipe.
                close_fds=True,
                pass_fds=(3, 4),
                preexec_fn=child_fds,
                start_new_session=True,
            )
        finally:
            logf.close()
            for fd in (r_in, w_out, hi_r, hi_w):
                os.close(fd)
        self.cdp = await CdpConnection.from_fds(r_out, w_in)

    async def _spawn_windows(self, argv: list[str]) -> None:
        """The DevTools pipe as Chromium takes it on Windows (--remote-debugging-io-pipes: its two inherited handles);
        our ends overlapped, as the proactor loop needs. Chromium is in this host's job object (main), which kills it
        when the host ends, as the pipe's close and the process group do on POSIX."""
        import _winapi
        from asyncio import windows_utils

        # duplex: the proactor's write transport probes its end with a read to see the pipe close (as asyncio's stdin)
        in_r, in_w = windows_utils.pipe(duplex=True, overlapped=(False, True))  # we write, the browser reads
        out_r, out_w = windows_utils.pipe(duplex=False, overlapped=(True, False))  # the browser writes, we read
        for h in (in_r, out_w):
            os.set_handle_inheritable(h, True)
        log_path = Path(self.spec.log_dir) / "chrome.log"
        _rotate(log_path)
        logf = log_path.open("ab")
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *argv,
                f"--remote-debugging-io-pipes={in_r},{out_w}",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=logf,
                stderr=logf,
                env=self.spec.env,
                cwd=self.spec.env.get("USERPROFILE") or self.spec.env.get("HOME") or None,
                close_fds=True,  # only the handle list (and the standard handles) are inherited
                startupinfo=subprocess.STARTUPINFO(lpAttributeList={"handle_list": [in_r, out_w]}),
            )
        except BaseException:
            for h in (in_w, out_r):
                _winapi.CloseHandle(h)
            raise
        finally:
            logf.close()
            for h in (in_r, out_w):
                _winapi.CloseHandle(h)
        self.cdp = await CdpConnection.from_pipes(windows_utils.PipeHandle(out_r), windows_utils.PipeHandle(in_w))

    async def _close_browser(self) -> None:
        if self.proc is None or self.proc.returncode is not None:
            return
        if self.cdp is not None:
            with contextlib.suppress(CdpClosed, CdpError, TimeoutError):
                await self.cdp.send("Browser.close", timeout=5)
        try:
            await asyncio.wait_for(self.proc.wait(), self.spec.stop_timeout_s)
            return
        except TimeoutError:
            log.warning("browser_close_timeout", pid=self.proc.pid)
        if WINDOWS:  # the browser's own job objects end its children with it
            with contextlib.suppress(ProcessLookupError):
                self.proc.kill()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.proc.wait(), 5)
            return
        for sig in (signal.SIGTERM, signal.SIGKILL):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, sig)
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
                return
            except TimeoutError:
                continue

    def _write_status(self, reason: str, detail: dict[str, Any] | None = None) -> None:
        status = {
            "profile_id": self.spec.profile_id,
            "reason": reason,
            "ended_at": time.time(),
            "exit_code": self.proc.returncode if self.proc else None,
            **(detail or {}),
        }
        path = Path(self.spec.status_path)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(status), encoding="utf-8")
        tmp.replace(path)

    async def _start_loopback_udp_relay(self) -> None:
        from lds.network.proxies.socks5_udp import Socks5UdpSession
        from lds.network.udp_relay import AAAA, WEB_PORTS, LoopbackUdpRelay, StunPlan, resolve_through_proxy

        g = self.spec.gateway or {}
        gateway = self.gateway
        assert gateway is not None
        # Through the proxy, never this machine's resolver: the network's DNS servers, then the configured fallbacks.
        servers = list(self.spec.dns_servers)

        async def resolve(name: str) -> list[str]:
            return await resolve_through_proxy(gateway.dialer, servers, name)

        async def resolve6(name: str) -> list[str]:  # an IPv6 port's lookups (0117): its datagrams go nowhere
            return await resolve_through_proxy(gateway.dialer, servers, name, qtype=AAAA)

        async def open_session() -> Socks5UdpSession:
            return await Socks5UdpSession.open(g["host"], g["port"], g.get("username"), g.get("password"), timeout=15)

        relay = LoopbackUdpRelay(
            None if self.spec.udp_relay == "resolve_only" else open_session,  # resolve only: no association, no UDP
            resolve,
            blocked=gateway.blocked,  # tracker block lists: HTTP/3 through the relay is refused like TCP
            block_local=self.spec.block_local_destinations,
            ports=WEB_PORTS if self.spec.udp_relay == "web_ports" else frozenset(),
            resolve6=resolve6,
            stun=StunPlan(**self.spec.stun_plan, resolve=resolve) if self.spec.stun_plan is not None else None,
        )
        await relay.start()
        self.udp_relay = relay

    def _start_udp_relay(self, helper: Any, connector: Any) -> None:
        from lds.network.proxies.socks5_udp import Socks5UdpSession
        from lds.network.udp_relay import StunPlan, TunUdpRelay, open_tun

        g, pid = self.spec.gateway or {}, self.spec.profile_id

        async def udp_connector(host: str, port: int) -> Any:
            return await helper.connect(pid, host, port, udp=True)

        async def open_session() -> Socks5UdpSession:
            return await Socks5UdpSession.open(
                g["host"],
                g["port"],
                g.get("username"),
                g.get("password"),
                timeout=15,
                tcp_connector=connector,
                udp_connector=udp_connector,
            )

        assert self.spec.udp_tun is not None
        self.udp_relay = TunUdpRelay(
            open_tun(self.spec.udp_tun),
            open_session,
            block_local=self.spec.block_local_destinations,
            resolvers=frozenset(self.spec.dns_servers),  # the network's own DNS servers, also on a private address
            # tiers 1 and 3 (tier 2 only to servers given as addresses: this relay resolves no names)
            stun=StunPlan(**self.spec.stun_plan) if self.spec.stun_plan is not None else None,
        )
        self.udp_relay.start()

    async def run(self) -> int:
        loop = asyncio.get_running_loop()
        if self.install_signal_handlers and not WINDOWS:  # off when embedded in the server (camera checks)
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                loop.add_signal_handler(sig, self.stop_event.set)
        await self.control.start()
        reason, detail, code = "stopped", {}, 0
        try:
            if self.spec.gateway is not None:
                connector = None
                if self.spec.helper_socket:
                    from lds.platform.linux.helper_client import HelperClient

                    helper, pid = HelperClient(self.spec.helper_socket), self.spec.profile_id

                    async def connector(host: str, port: int) -> Any:
                        return await helper.connect(pid, host, port)

                    if self.spec.udp_tun:
                        self._start_udp_relay(helper, connector)
                self.gateway = Socks5Gateway(
                    build_dialer(self.spec.gateway, connector),
                    blocked=blocklist.load(self.spec.blocklists),
                    block_local=self.spec.block_local_destinations and self.spec.upstream_local,
                    resolvers=self.spec.name_servers,
                )
                await self.gateway.start()
                if self.spec.udp_relay:
                    await self._start_loopback_udp_relay()
            for ext in self.extensions:
                await ext.start(self)
            if d := self.spec.display:
                from lds.runtime.display import VirtualDisplay

                # next to Chromium's TMPDIR: a private run directory removed when the run ends
                self.display = VirtualDisplay(d["xvfb"], d["width"], d["height"], Path(self.spec.env["TMPDIR"]))
                self.spec.env = {**self.spec.env, **(await self.display.start())}
            if self.spec.audio:
                from lds.media.audio import VirtualAudio

                self.audio = VirtualAudio(Path(self.spec.audio["dir"]), self.spec.audio)
                self.spec.env = {**self.spec.env, **(await self.audio.start())}
            await self._launch()
            self.state = "running"
            log.info("runtime_running", profile=self.spec.profile_id, pid=self.proc.pid if self.proc else None)
            assert self.proc is not None
            waiter = asyncio.create_task(self.proc.wait())
            stopper = asyncio.create_task(self.stop_event.wait())
            done, _ = await asyncio.wait({waiter, stopper}, return_when=asyncio.FIRST_COMPLETED)
            if stopper in done:
                self.state = "stopping"
                await self._close_browser()
            else:
                reason, code = "browser_exited", 4
                detail = {"message": f"Chromium exited with code {self.proc.returncode}"}
            for t in (waiter, stopper):
                t.cancel()
        except LdsError as e:
            reason, code, detail = "failed", 2, e.to_dict()
            log.error("runtime_failed", **e.to_dict())
        except Exception as e:
            reason, code, detail = "failed", 2, {"code": "internal", "message": f"{type(e).__name__}: {e}"}
            log.exception("runtime_crashed")
        finally:
            self.state = "stopped"
            await self._close_browser()
            if self.switches_file is not None:
                self.switches_file.unlink(missing_ok=True)
            if self.gpu_quota and self.gpu_quota["cgroup"]:
                from lds.platform.linux import cgroup

                with contextlib.suppress(LdsError):
                    cgroup.remove(Path(self.gpu_quota["cgroup"]))
            for ext in self.extensions:
                with contextlib.suppress(Exception):
                    await ext.stop()
            if self.audio is not None:
                await self.audio.stop()
            if self.display is not None:
                await self.display.stop()
            if self.udp_relay is not None:
                await self.udp_relay.stop()
            if self.gateway is not None:
                await self.gateway.stop()
            await self.control.stop()
            self._write_status(reason, detail)
        return code


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="lds-runtime")
    ap.add_argument("--spec", required=True)
    args = ap.parse_args(argv)
    spec_path = Path(args.spec)
    spec = RuntimeSpec.model_validate_json(spec_path.read_text(encoding="utf-8"))
    spec_path.unlink(missing_ok=True)
    configure_logging(Path(spec.log_dir) / "runtime.log")
    lock_fd = os.open(spec.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    if not try_lock(lock_fd):
        Path(spec.status_path).write_text(
            json.dumps({"profile_id": spec.profile_id, "reason": "locked", "message": "profile is already in use"}),
            encoding="utf-8",
        )
        return 3
    os.ftruncate(lock_fd, 0)
    os.write(lock_fd, f"{os.getpid()}\n".encode())
    if WINDOWS:  # this host and Chromium in one job object that ends with the host (the POSIX process group)
        from lds.runtime.webkit.runner_win import kill_with_this_process

        kill_with_this_process(cpu_affinity.mask(spec.cpu_affinity))  # its CPUs too (resource_limits.cpu_cores)
    if WINDOWS and spec.display_mode == "private":  # Chromium's windows on a window station of this run's own
        from lds.platform import windows

        try:
            windows.use_private_desktop(spec.profile_id[:13])
        except OSError as e:
            failed = {"profile_id": spec.profile_id, "reason": "failed", "code": "private_desktop_failed",
                      "message": f"no window station for the browser: {e}", "hint": "set it to headless"}  # fmt: skip
            Path(spec.status_path).write_text(json.dumps(failed), encoding="utf-8")
            return 2
    host = RuntimeHost(spec)
    from lds.runtime.extensions import load_extensions  # diagnostics page, screencast

    host.extensions = load_extensions(host)
    return asyncio.run(host.run())


if __name__ == "__main__":
    sys.exit(main())
