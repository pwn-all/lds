"""Runtime-host extension: serves the diagnostics page inside the profile's own network context."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import html
import json
import re
import secrets
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from lds.core.errors import LdsError
from lds.core.logging import get_logger
from lds.platform import fontconfig
from lds.runtime.browser.cdp import CdpClosed, CdpError

log = get_logger(__name__)
PAGE_DIR = Path(__file__).resolve().parent / "page"
CAPTURE_PAGE = PAGE_DIR.parents[1] / "web" / "dist" / "capture.html"  # Device Lab capture page (Vite build)
SERVICE_WORKER = CAPTURE_PAGE.with_name("capture-sw.js")  # its service worker, served next to it (worker_scopes)
_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8"}
MAX_BODY = 4 * 1024 * 1024


def capture_page(echo: str = "") -> bytes:
    """The capture page, naming the network echo its collectors read (`echo`, Settings → Diagnostics tls_echo_url) in
    <meta name="lds-echo"> as lds-capture's server does (capture/server/server.py): the session's ClientHello,
    HTTP/2, request headers and QUIC Initial as a site sees them, for the rows that compare them with the device's.
    The echo must answer this loopback page (lds.diagnostics.tls_echo --loopback-origins); no-referrer as the capture
    server's Referrer-Policy, so the echo sees the device's set of headers (no Referer)."""
    page = CAPTURE_PAGE.read_bytes()
    if not echo.startswith("https://"):
        return page
    meta = (f'\n<meta name="lds-echo" content="{html.escape(echo, quote=True)}">\n'
            '<meta name="referrer" content="no-referrer">')  # fmt: skip
    # right after the opening tag: the inline script's own text has "</head>" before the document's
    at = page.find(b"<head>") + len(b"<head>")
    return page[:at] + meta.encode() + page[at:]


def stable_port(profile_id: str) -> int:
    """Same port every run keeps the page's origin stable, so storage persistence can be observed."""
    return 20000 + int(hashlib.sha256(profile_id.encode()).hexdigest()[:4], 16) % 10000


class DiagnosticsExtension:
    def __init__(self) -> None:
        self.host: Any = None
        self.server: asyncio.Server | None = None
        self.port = 0
        self.origin_stable = True
        self._waiting: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._headers: dict[str, dict[str, str]] = {}
        self._echo = ""  # the network echo the Device Lab run's capture page reads (devicelab_run)

    async def start(self, host: Any) -> None:
        self.host = host
        try:
            self.server = await asyncio.start_server(self._handle, "127.0.0.1", stable_port(host.spec.profile_id))
        except OSError:
            self.origin_stable = False
            self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        if host.gateway is not None:
            host.gateway.local_bypass.add(("127.0.0.1", self.port))
        host.control.methods["diagnostics.run"] = self.run
        host.control.methods["devicelab.run"] = self.devicelab_run

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()

    async def _collect(self, page: str, query: dict[str, str], timeout: float) -> tuple[str, dict[str, Any]]:
        """Open `page` in a new tab, wait for its POST /result, close the tab. Returns (nonce, report)."""
        nonce = secrets.token_urlsafe(16)
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        origin = f"http://127.0.0.1:{self.port}"
        # queryLocalFonts() without a prompt, for this origin only (an override for this browser session); and
        # getScreenDetails() when the device's capture page had window-management granted (its screens or label)
        e = self.host.env
        granted = e.screens or e.screen_label or e.screen_internal
        for name in ["local-fonts", "window-management"] if granted else ["local-fonts"]:
            with contextlib.suppress(CdpError, CdpClosed, TimeoutError):
                await self.host.cdp.send(
                    "Browser.setPermission", {"permission": {"name": name}, "setting": "granted", "origin": origin}
                )
        self._waiting[nonce] = fut
        target = None
        press = None
        completed = False
        try:
            target = await self.host.open_page(f"{origin}/{page}?{urlencode({'nonce': nonce, **query})}")
            press = asyncio.create_task(self._press(target)) if page == "lab.html" else None
            # CPU throttling slows the page too
            timeout *= max(1.0, self.host.env.cpu_throttling_rate or 1.0)
            timeout *= max(1.0, float((getattr(self.host, "gpu_quota", None) or {}).get("rate") or 1.0))  # GPU's quota
            try:
                report = await asyncio.wait_for(fut, timeout)
            except TimeoutError as e:
                raise LdsError("diagnostics_timeout", "the diagnostics page did not report back") from e
            completed = True
            return nonce, report
        finally:
            if press is not None:
                press.cancel()
            self._waiting.pop(nonce, None)
            if not completed or page != "diag.html":
                self._headers.pop(nonce, None)
            await self._capture_permission(origin, "prompt")  # the next run sees the stock prompt state
            if target is not None:
                with contextlib.suppress(Exception):
                    await self.host.cdp.send("Target.closeTarget", {"targetId": target})
                self.host.supervisor.forget(target)

    async def _capture_permission(self, origin: str, setting: str) -> None:
        """Camera and microphone for the verify page's origin: granted only once its scan has run (POST /capture),
        as the device's capture page measured them after the person's consent; a page with capture permission
        gets host candidates without mDNS, which would change its network.webrtc_ice."""
        for name in ("camera", "microphone"):
            with contextlib.suppress(CdpError, CdpClosed, TimeoutError):
                await self.host.cdp.send(
                    "Browser.setPermission", {"permission": {"name": name}, "setting": setting, "origin": origin}
                )

    async def _press(self, target: str) -> None:
        """A press in the capture page's corner, as the person's tap on the device (its browser.tap): a
        phone profile's browser makes the mouse a finger (patch 0042), a desktop's stays a mouse. Waits until
        /lab.html is complete (module script and pointerdown listener registered), brings the tab to the front,
        and retries pressing until the page saw its pointerdown and reports sticky user activation
        (navigator.userActivation.hasBeenActive), so a press dropped before first paint or under load never leaves
        audio.output_latency or browser.tap unobserved. Activation alone is not enough: a phone's first touch the
        browser dropped before the page's first frame leaves the next press a move, whose end activates the page
        with no pointerdown (browser.tap records the first pointerdown)."""
        found = None
        for _ in range(150):  # 15 s at most for the page's document
            await asyncio.sleep(0.1)
            found = self.host.supervisor.page_session(target)
            if found is None:
                continue
            with contextlib.suppress(CdpError, CdpClosed, TimeoutError):
                where = "location.pathname + ' ' + document.readyState"
                params = {"expression": where, "returnByValue": True}
                got = await self.host.cdp.send("Runtime.evaluate", params, found[1])
                path, _, state = str(((got or {}).get("result") or {}).get("value") or "").partition(" ")
                if path.endswith("/lab.html") and state == "complete":
                    break
        else:
            return
        if found is None:
            return
        await asyncio.sleep(0.2)  # let the first paint commit before dispatching input
        with contextlib.suppress(CdpError, CdpClosed, TimeoutError):
            await self.host.cdp.send("Page.bringToFront", {}, found[1])
        world = await self._press_world(found[1])
        active = "Boolean(navigator.userActivation && navigator.userActivation.hasBeenActive)"
        for _ in range(60):  # retry until the press lands (cancelled once /result arrives)
            found = self.host.supervisor.page_session(target)
            if found is None:
                return
            for kind in ("mousePressed", "mouseReleased"):
                with contextlib.suppress(CdpError, CdpClosed, TimeoutError):
                    params = {"type": kind, "x": 2, "y": 2, "button": "left", "clickCount": 1}
                    await self.host.cdp.send("Input.dispatchMouseEvent", params, found[1])
            await asyncio.sleep(0.25)
            params = {"expression": active, "returnByValue": True}
            if world is not None:
                params |= {"expression": f"pressed && {active}", "contextId": world}
            try:
                got = await self.host.cdp.send("Runtime.evaluate", params, found[1])
            except (CdpError, CdpClosed, TimeoutError):
                world = None  # the page's document was replaced: its activation, as before
                continue
            if (got or {}).get("result", {}).get("value") is True:
                return

    async def _press_world(self, session: str) -> int | None:
        """An isolated world on the capture page's frame that notes the page's pointerdown, once the page has drawn
        two frames (a touch before its first frame is dropped): the page's scripts do not see it, nor a global of it
        (the page lists its window's own keys). None where CDP makes none (the press then waits for activation)."""
        arm = (
            "var pressed = false; addEventListener('pointerdown', () => { pressed = true }, true);"
            " Promise.race([new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))),"
            " new Promise((r) => setTimeout(r, 2000))]).then(() => 1)"
        )
        with contextlib.suppress(CdpError, CdpClosed, TimeoutError, KeyError, TypeError, ValueError):
            tree = await self.host.cdp.send("Page.getFrameTree", {}, session)
            params = {"frameId": tree["frameTree"]["frame"]["id"], "worldName": "lds-press"}
            world = int((await self.host.cdp.send("Page.createIsolatedWorld", params, session))["executionContextId"])
            params = {"expression": arm, "contextId": world, "awaitPromise": True, "returnByValue": True}
            await self.host.cdp.send("Runtime.evaluate", params, session)
            return world
        return None

    async def run(self, params: dict[str, Any]) -> dict[str, Any]:
        query = {"stun": str(params["stun"])} if params.get("stun") else {}
        if params.get("camera"):
            query["camera"] = "1"
        # endpoints the page requests through the profile's network (only the page itself is in local_bypass)
        query.update({f"net_{k}": str(v) for k, v in (params.get("net") or {}).items()})
        nonce, report = await self._collect("diag.html", query, float(params.get("timeout", 30)))
        report["http_headers"] = self._headers.pop(nonce, {})
        report["origin_stable"] = self.origin_stable
        report["fontconfig"] = await self._fontconfig_families()
        status = await self.host.m_status({})
        report["emulation"] = status["emulation"]
        report["browser"] = status["browser"]
        return report

    async def devicelab_run(self, params: dict[str, Any]) -> dict[str, Any]:
        """Device Lab verification: the capture page in verify mode observes (and benchmarks) this session."""
        if not CAPTURE_PAGE.is_file():
            raise LdsError(
                "web_ui_not_built",
                "the Device Lab capture page is not built",
                status=409,
                hint="cd frontend && npm run build",
            )
        query = {
            "mode": "verify",
            "bench": ",".join(str(b) for b in params.get("bench") or []),
            "fonts": "1" if params.get("fonts") else "0",
        }
        self._echo = str(params.get("echo") or "")  # the page this run serves names it (capture_page)
        _nonce, doc = await self._collect("lab.html", query, float(params.get("timeout", 120)))
        status = await self.host.m_status({})
        return {
            "doc": doc,
            "emulation": status["emulation"],
            "browser": status["browser"],
            "fontconfig": await self._fontconfig_families(),
        }

    async def _fontconfig_families(self) -> list[list[str]] | None:
        """Family names of each font the profile's fontconfig lets the browser use (pages list the first one);
        None without a profile font set."""
        env = self.host.spec.env
        if "FONTCONFIG_FILE" not in env:
            return None
        argv = ["fc-list", "--format", "%{family}\\n"]
        if not shutil.which("fc-list", path=env.get("PATH")):  # Windows, macOS: the library answers (no fc-list there)
            rc, text = await asyncio.to_thread(fontconfig.emulate, argv, env)
            out = text.encode() if rc == 0 else b""
        else:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *argv, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
                )
            except OSError:
                return None
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), 60)
            except TimeoutError:
                proc.kill()
                return None
        if not out:
            return None
        fonts = {
            tuple(re.sub(r"\\(.)", r"\1", n) for n in re.split(r"(?<!\\),", line))  # "\," is a comma in a name
            for line in out.decode(errors="replace").splitlines()
            if line
        }
        return [list(f) for f in sorted(fonts)]

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            lines = head.decode("latin-1").split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            headers = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:] if ln)}
            url = urlsplit(target)
            query = parse_qs(url.query)
            nonce = query.get("nonce", [""])[0]
            if method == "GET" and url.path in {"/diag.html", "/diag.js"}:
                if url.path == "/diag.html" and nonce in self._waiting:
                    self._headers[nonce] = {
                        k: v
                        for k, v in headers.items()
                        if k in {"user-agent", "accept-language", "sec-gpc", "dnt"} or k.startswith("sec-ch-ua")
                    }
                body = (PAGE_DIR / url.path.lstrip("/")).read_bytes()
                await self._reply(writer, 200, body, _TYPES[Path(url.path).suffix])
            elif method == "GET" and url.path == "/lab.html" and CAPTURE_PAGE.is_file():
                await self._reply(writer, 200, capture_page(self._echo), _TYPES[".html"])
            elif method == "GET" and url.path == "/capture-sw.js" and SERVICE_WORKER.is_file():
                await self._reply(writer, 200, SERVICE_WORKER.read_bytes(), _TYPES[".js"])
            elif method == "POST" and url.path == "/capture" and nonce in self._waiting:
                await self._capture_permission(f"http://127.0.0.1:{self.port}", "granted")
                await self._reply(writer, 204, b"")
            elif method == "POST" and url.path == "/result" and nonce in self._waiting:
                length = int(headers.get("content-length", "0"))
                fut = self._waiting[nonce]
                if not 0 <= length <= MAX_BODY:
                    if not fut.done():  # fail now instead of waiting for the timeout
                        fut.set_exception(LdsError("result_too_large", f"the page's result exceeds {MAX_BODY} bytes"))
                    await self._reply(writer, 413, b"too large")
                    return
                data = json.loads(await asyncio.wait_for(reader.readexactly(length), 30))
                if not fut.done() and isinstance(data, dict):
                    if isinstance(data.get("error"), str) and len(data) == 1:  # the page reports its own failure
                        fut.set_exception(LdsError("page_failed", f"the page failed: {data['error'][:500]}"))
                    else:
                        fut.set_result(data)
                await self._reply(writer, 204, b"")
            else:
                await self._reply(writer, 404, b"not found")
        except (asyncio.IncompleteReadError, TimeoutError, ValueError, RecursionError, ConnectionError):
            pass
        finally:
            writer.close()

    @staticmethod
    async def _reply(writer: asyncio.StreamWriter, code: int, body: bytes, ctype: str = "text/plain") -> None:
        reason = {200: "OK", 204: "No Content", 404: "Not Found", 413: "Payload Too Large"}[code]
        writer.write(
            f"HTTP/1.1 {code} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\nConnection: close\r\n\r\n".encode()
            + body
        )
        await writer.drain()
