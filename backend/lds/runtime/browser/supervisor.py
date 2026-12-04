"""Applies the environment to every target (pages, OOPIFs, workers) before their scripts run."""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from typing import Any

from lds.core.logging import get_logger
from lds.runtime.browser.cdp import CdpClosed, CdpConnection, CdpError
from lds.schemas.environment import BrowserEnvironmentConfig

log = get_logger(__name__)

PAGE_TYPES = {"page", "iframe"}
AUTO_ATTACH = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}


class Supervisor:
    def __init__(self, cdp: CdpConnection, env: BrowserEnvironmentConfig, *, observe_connections: bool = False) -> None:
        self.cdp = cdp
        self.env = env
        self.sessions: dict[str, dict[str, Any]] = {}  # sessionId -> targetInfo
        self.by_target: dict[str, str] = {}  # targetId -> sessionId
        self.errors: dict[str, str] = {}  # CDP method -> last error (unsupported on this build, etc.)
        self.applied: dict[str, int] = {}  # CDP method -> number of targets it was applied to
        self._ready: dict[str, asyncio.Event] = {}
        self.observe_connections = observe_connections
        self._root_frames: dict[str, str] = {}
        self._connections: dict[str, deque[tuple[str, str, dict[str, Any]]]] = {}

    async def start(self) -> None:
        self.cdp.on("Target.attachedToTarget", self._on_attached)
        self.cdp.on("Target.detachedFromTarget", self._on_detached)
        self.cdp.on("Target.targetInfoChanged", self._on_info_changed)
        if self.observe_connections:
            self.cdp.on("Page.frameNavigated", self._on_frame_navigated)
            self.cdp.on("Network.responseReceived", self._on_response)
        await self.cdp.send("Target.setDiscoverTargets", {"discover": True})
        await self.cdp.send("Target.setAutoAttach", AUTO_ATTACH)

    def ready_event(self, target_id: str) -> asyncio.Event:
        return self._ready.setdefault(target_id, asyncio.Event())

    async def _on_info_changed(self, params: dict[str, Any], _parent: str | None) -> None:
        """Keep URL and title of attached targets current (the live view lists them)."""
        info = params.get("targetInfo", {})
        session = self.by_target.get(info.get("targetId", ""))
        if session in self.sessions:
            self.sessions[session].update(url=info.get("url"), title=info.get("title"))

    async def _on_detached(self, params: dict[str, Any], _parent: str | None) -> None:
        sid = params.get("sessionId", "")
        info = self.sessions.pop(sid, None)
        self._root_frames.pop(sid, None)
        self._connections.pop(sid, None)
        if info:
            self.by_target.pop(info.get("targetId", ""), None)
            self._ready.pop(info.get("targetId", ""), None)

    def _on_frame_navigated(self, params: dict[str, Any], session: str | None) -> None:
        frame = params["frame"]
        if session and self.sessions.get(session, {}).get("type") == "page" and "parentId" not in frame:
            self._root_frames[session] = frame["id"]

    def _on_response(self, params: dict[str, Any], session: str | None) -> None:
        if not session or params.get("type") != "Document" or not (frame := self._root_frames.get(session)):
            return
        if params.get("frameId") != frame or not (loader := params.get("loaderId")):
            return
        response = params["response"]
        if not response.get("url", "").startswith(("http://", "https://")):
            return
        source = "browser_response"
        for field, name in (
            ("fromServiceWorker", "service_worker"),
            ("fromPrefetchCache", "prefetch_cache"),
            ("fromDiskCache", "disk_cache"),
        ):
            if response.get(field):
                source = name
                break
        tls = response.get("securityDetails") if source == "browser_response" else None
        sample = {
            "http_status": response.get("status"),
            "http_protocol": response.get("protocol"),
            "source": source,
            "connection_reused": response.get("connectionReused") if source == "browser_response" else None,
            "tls": {"version": tls.get("protocol"), "cipher": tls.get("cipher")} if tls else None,
        }
        self._connections.setdefault(session, deque(maxlen=4)).appendleft((frame, loader, sample))

    async def page_connection(self, session: str) -> dict[str, Any] | None:
        samples = self._connections.get(session)
        if not samples:
            return None
        tree = await self.cdp.send("Page.getFrameTree", {}, session, timeout=5)
        frame = tree["frameTree"]["frame"]
        for frame_id, loader, sample in samples:
            if frame_id == frame["id"] and loader == frame["loaderId"]:
                return sample
        return None

    async def _run(self, method: str, params: dict[str, Any], session: str) -> bool:
        try:
            await self.cdp.send(method, params, session)
            self.applied[method] = self.applied.get(method, 0) + 1
            return True
        except CdpError as e:
            self.errors[method] = str(e.error.get("message", e))
        except (CdpClosed, TimeoutError):
            pass
        return False

    async def _on_attached(self, params: dict[str, Any], _parent: str | None) -> None:
        session = params["sessionId"]
        info = params["targetInfo"]
        ttype = info.get("type", "")
        self.sessions[session] = info
        self.by_target[info["targetId"]] = session
        try:
            if ttype in PAGE_TYPES:
                # Nested auto-attach catches OOPIFs and dedicated workers of this page.
                await self._run("Target.setAutoAttach", AUTO_ATTACH, session)
            if ttype == "page" and self.observe_connections:
                await self._run("Page.enable", {}, session)
                with contextlib.suppress(CdpError, CdpClosed, TimeoutError):
                    tree = await self.cdp.send("Page.getFrameTree", {}, session, timeout=5)
                    if session in self.sessions:
                        self._root_frames.setdefault(session, tree["frameTree"]["frame"]["id"])
                        await self._run(
                            "Network.enable", {"maxTotalBufferSize": 0, "maxResourceBufferSize": 0,
                                               "maxPostDataSize": 0}, session,
                        )  # fmt: skip
        finally:
            if params.get("waitingForDebugger"):
                await self._run("Runtime.runIfWaitingForDebugger", {}, session)
            self.ready_event(info["targetId"]).set()

    def pages(self) -> list[dict[str, Any]]:
        return [dict(i, sessionId=s) for s, i in self.sessions.items() if i.get("type") == "page"]

    def forget(self, target_id: str) -> None:
        """Drop a target we closed ourselves; its detach event arrives later, asynchronously."""
        session = self.by_target.pop(target_id, None)
        if session is not None:
            self.sessions.pop(session, None)
            self._root_frames.pop(session, None)
            self._connections.pop(session, None)
        self._ready.pop(target_id, None)

    def page_session(self, target_id: str | None = None) -> tuple[str, str] | None:
        """(target, session) of the requested page, or of the most recently attached one."""
        if target_id:
            session = self.by_target.get(target_id)
            return (target_id, session) if session else None
        pages = self.pages()
        return (pages[-1]["targetId"], pages[-1]["sessionId"]) if pages else None
