"""Runtime-host extension: the agent's tools on a page, as control methods agent.<tool>.

Tools run on the supervisor's page session. The accessibility tree, DOM, page and standard input APIs support
the tools of a profile launched with automation enabled.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from html.parser import HTMLParser
from typing import Any

from pydantic import BaseModel, ValidationError

from lds.automation import tools as T
from lds.core.errors import LdsError
from lds.runtime import input as I
from lds.runtime.browser.cdp import CdpClosed, CdpError

SUBTREE_MAX = 2000  # a target with a bigger subtree gets a box test instead of the descendant test
CANDIDATES = 20  # matches of a target looked at for a visible one
NAVIGATE_WAIT_S = 30  # navigate waits this long for the load, then answers "waiting"
LINE_TEXT = 300  # characters of a name or value in a snapshot line
HIDDEN_ROLES = {"InlineTextBox", "LineBreak"}
NAMELESS_HIDDEN = {"generic", "none", "GenericContainer", "Ignored"}
BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "br", "dd", "details", "div", "dl", "dt", "fieldset", "figcaption",
    "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p",
    "pre", "section", "summary", "table", "tr", "ul",
}  # fmt: skip
SKIP_TAGS = {"script", "style", "noscript", "template", "head"}


def mode(spec: Any) -> str:
    return "automation" if spec.cdp_relay else "off"


def clip(s: str, n: int = LINE_TEXT) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def ax_text(nodes: list[dict[str, Any]], max_bytes: int) -> tuple[str, int, bool]:
    """The snapshot format of lds.automation.tools.SnapshotArgs: (text, lines, truncated). Ignored and layout-only
    nodes are left out with their children moved up; a StaticText line repeats no name its parent shows, and has no
    ref (a text node is clicked through its element)."""
    by_id = {n["nodeId"]: n for n in nodes}
    roots = [n for n in nodes if n.get("parentId") not in by_id]
    lines: list[str] = []
    size, tail = 0, "... (truncated)"
    stack: list[tuple[dict[str, Any], int, str]] = [(n, 0, "") for n in reversed(roots)]
    while stack:
        n, depth, parent_name = stack.pop()
        role = str((n.get("role") or {}).get("value") or "")
        name = str((n.get("name") or {}).get("value") or "")
        shown = not n.get("ignored") and role not in HIDDEN_ROLES and not (role in NAMELESS_HIDDEN and not name)
        if role == "StaticText" and name.strip() == parent_name.strip():
            shown = False
        if shown:
            line = "  " * depth + f"- {role}" + (f" {json.dumps(clip(name), ensure_ascii=False)}" if name else "")
            if (ref := n.get("backendDOMNodeId")) and role != "StaticText":
                line += f" [ref={ref}]"
            extra = []
            if (value := (n.get("value") or {}).get("value")) not in (None, ""):
                extra.append(f"value: {json.dumps(clip(str(value)), ensure_ascii=False)}")
            props = {p["name"]: (p.get("value") or {}).get("value") for p in n.get("properties", [])}
            if props.get("checked") not in (None, False, "false"):
                extra.append("checked: " + ("true" if props["checked"] in (True, "true") else '"mixed"'))
            if props.get("disabled") is True:
                extra.append("disabled: true")
            if extra:
                line += " {" + ", ".join(extra) + "}"
            cost = len(line.encode()) + 1
            if size + cost + len(tail) + 1 > max_bytes:
                lines.append(tail)
                return "\n".join(lines), len(lines) - 1, True
            lines.append(line)
            size += cost
        kids = [by_id[c] for c in n.get("childIds", []) if c in by_id]
        stack.extend((k, depth + (1 if shown else 0), name if shown else parent_name) for k in reversed(kids))
    return "\n".join(lines), len(lines), False


class _Text(HTMLParser):
    """Visible text of HTML markup: block elements start lines, table cells are tab-separated."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        if tag in SKIP_TAGS:
            self.skip += 1
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")
        elif tag in {"td", "th"}:
            self.parts.append("\t")

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(data)


def html_text(markup: str) -> str:
    p = _Text()
    p.feed(markup)
    p.close()
    lines = (" ".join(chunk.split()) for chunk in "".join(p.parts).split("\n"))
    return "\n".join(line for line in lines if line)


def cut(text: str, max_bytes: int) -> tuple[str, bool]:
    raw = text.encode()
    if len(raw) <= max_bytes:
        return text, False
    tail = "\n... (truncated)"
    return raw[: max_bytes - len(tail)].decode(errors="ignore") + tail, True


def xpath_literal(s: str) -> str:
    if '"' not in s:
        return f'"{s}"'
    if "'" not in s:
        return f"'{s}'"
    return "concat(" + ", '\"', ".join(f'"{p}"' for p in s.split('"')) + ")"


NOT_TEXT = "not(self::script or self::style or self::head or self::title)"


def text_xpath(text: str, exact: bool) -> str:
    """The innermost elements whose text (with their descendants', spaces normalised) is `text`: whole and
    case-sensitive, or a substring in any case. An element none of whose children matches is innermost: a match of a
    descendant is a match of the child above it. XPath 1.0 has no lower-case(): translate() folds the case of the
    characters the text itself has."""
    own = "normalize-space(.)"
    if exact:
        test = f"{own}={xpath_literal(' '.join(text.split()))}"
    else:
        pairs = {c.upper(): c.lower() for c in text if len(c.upper()) == 1 and c.upper() != c.lower()}
        upper, lower = "".join(pairs), "".join(pairs.values())
        folded = f"translate({own}, {xpath_literal(upper)}, {xpath_literal(lower)})" if pairs else own
        test = f"contains({folded}, {xpath_literal(' '.join(text.lower().split()))})"
    match = f"{NOT_TEXT} and {test}"
    return f"//*[{match}][not(*[{match}])]"


def centre(quad: list[float]) -> tuple[float, float]:
    return sum(quad[0::2]) / 4, sum(quad[1::2]) / 4


def bbox(quad: list[float]) -> tuple[float, float, float, float]:
    return min(quad[0::2]), min(quad[1::2]), max(quad[0::2]), max(quad[1::2])


def area(quad: list[float]) -> float:
    x0, y0, x1, y1 = bbox(quad)
    return (x1 - x0) * (y1 - y0)


def describe_target(t: T.Target) -> str:
    if t.role is not None:
        return f"role {t.role}" + (f" named {t.name!r}" if t.name is not None else "")
    for k in ("css", "text", "ref", "xy"):
        if (v := getattr(t, k)) is not None:
            return f"{k} {v!r}"
    return "?"


def node_label(node: dict[str, Any]) -> str:
    """button#buy.primary: tag, id and the first two classes of a DOM.Node."""
    attrs = node.get("attributes") or []
    pairs = dict(zip(attrs[0::2], attrs[1::2], strict=False))
    label = str(node.get("localName") or node.get("nodeName", "?")).lower()
    if pairs.get("id"):
        label += f"#{pairs['id']}"
    for c in (pairs.get("class") or "").split()[:2]:
        label += f".{c}"
    return label


class AgentExtension:
    def __init__(self) -> None:
        self.host: Any = None
        self.lock = asyncio.Lock()  # DOM.getDocument renumbers nodeIds: one resolution at a time
        self.calls = 0
        self.last: dict[str, Any] | None = None

    async def start(self, host: Any) -> None:
        self.host = host
        for name in T.ARGS:
            if name != "handoff" and hasattr(self, f"m_{name}"):
                host.control.methods[f"agent.{name}"] = self._method(name)
        host.control.methods["agent.mode"] = self._mode

    async def _mode(self, _params: dict[str, Any]) -> str:
        """This run's mode, which the server audits (the stored settings may change while the profile runs)."""
        return mode(self.host.spec)

    async def stop(self) -> None:
        return None

    def status(self) -> dict[str, Any]:
        return {"agent": {"mode": mode(self.host.spec), "calls": self.calls, "last": self.last}}

    def _method(self, name: str) -> Any:
        model: type[BaseModel] = T.ARGS[name]
        fn = getattr(self, f"m_{name}")

        async def run(params: dict[str, Any]) -> Any:
            if mode(self.host.spec) == "off":
                raise LdsError(
                    "automation_disabled",
                    "this run of the profile started without Automation",
                    status=409,
                    hint="turn on Automation in the profile editor and restart the profile",
                )
            try:
                args = model.model_validate(params)
            except ValidationError as e:
                raise LdsError("bad_arguments", f"the arguments of {name} do not match its schema", status=422) from e
            self.calls += 1
            self.last = {"tool": name, "at": time.time()}
            try:
                return await fn(args)
            except CdpClosed as e:
                raise LdsError("browser_gone", "the browser closed during the call", status=409) from e

        return run

    # ---- CDP helpers -----------------------------------------------------------------------------------------------
    def _page(self, target_id: str | None) -> tuple[str, str]:
        sup = self.host.supervisor
        found: tuple[str, str] | None = sup.page_session(target_id) if sup else None
        if found is None:
            raise LdsError("no_page", f"no page {target_id}" if target_id else "the profile has no page", status=404)
        return found

    async def _send(self, method: str, params: dict[str, Any], session: str, timeout: float = 30) -> dict[str, Any]:
        res: dict[str, Any] = await self.host.cdp.send(method, params, session, timeout=timeout)
        return res

    async def _resolve(self, session: str, t: T.Target) -> list[int]:
        """backendNodeIds of the target's matches in document order (a ref: itself, if it still exists)."""
        if t.ref is not None:
            try:
                await self._send("DOM.describeNode", {"backendNodeId": t.ref}, session)
            except CdpError:
                return []
            return [t.ref]
        async with self.lock:
            root = (await self._send("DOM.getDocument", {"depth": 0}, session))["root"]
            if t.role is not None:
                q: dict[str, Any] = {"backendNodeId": root["backendNodeId"], "role": t.role}
                if t.name is not None and t.exact:
                    q["accessibleName"] = t.name
                found = (await self._send("Accessibility.queryAXTree", q, session))["nodes"]
                if t.name is not None and not t.exact:
                    want = t.name.casefold()
                    found = [n for n in found if want in str((n.get("name") or {}).get("value", "")).casefold()]
                return [n["backendDOMNodeId"] for n in found if n.get("backendDOMNodeId")][:CANDIDATES]
            if t.css is not None:
                try:
                    res = await self._send(
                        "DOM.querySelectorAll", {"nodeId": root["nodeId"], "selector": t.css}, session
                    )
                except CdpError as e:
                    raise LdsError("bad_selector", f"{t.css!r} is not a CSS selector: {e}", status=422) from e
                ids = res["nodeIds"][:CANDIDATES]
            else:
                assert t.text is not None
                query = {"query": text_xpath(t.text, t.exact), "includeUserAgentShadowDOM": False}
                search = await self._send("DOM.performSearch", query, session)
                try:
                    n = min(int(search["resultCount"]), CANDIDATES)
                    ids = []
                    if n:
                        rng = {"searchId": search["searchId"], "fromIndex": 0, "toIndex": n}
                        ids = (await self._send("DOM.getSearchResults", rng, session))["nodeIds"]
                finally:
                    with contextlib.suppress(CdpError):
                        await self._send("DOM.discardSearchResults", {"searchId": search["searchId"]}, session)
            return [
                (await self._send("DOM.describeNode", {"nodeId": i}, session))["node"]["backendNodeId"] for i in ids
            ]

    async def _resolve_one(self, session: str, t: T.Target) -> list[int]:
        ids = await self._resolve(session, t)
        if not ids:
            raise LdsError(
                "no_target",
                f"nothing on the page matches {describe_target(t)}",
                status=404,
                hint="take a snapshot and use a ref, role or text from it; a ref is valid only on the page load "
                "that gave it",
            )
        return ids

    async def _quads(self, session: str, bid: int) -> list[list[float]]:
        try:
            quads = (await self._send("DOM.getContentQuads", {"backendNodeId": bid}, session))["quads"]
        except CdpError:  # not rendered (display: none, detached)
            return []
        return [q for q in quads if area(q) > 0]

    async def _label(self, session: str, bid: int) -> str:
        try:
            return node_label((await self._send("DOM.describeNode", {"backendNodeId": bid}, session))["node"])
        except CdpError:
            return f"node {bid}"

    async def _subtree(self, session: str, bid: int) -> set[int]:
        node = await self._send("DOM.describeNode", {"backendNodeId": bid, "depth": -1, "pierce": True}, session)
        out: set[int] = set()
        stack = [node["node"]]
        while stack:
            n = stack.pop()
            out.add(n["backendNodeId"])
            stack += n.get("children", []) + n.get("shadowRoots", []) + n.get("pseudoElements", [])
            if n.get("contentDocument"):
                stack.append(n["contentDocument"])
        return out

    async def _visible_point(self, session: str, t: T.Target) -> tuple[float, float, int | None, float | None]:
        """Where to act on the target: xy as given, else the centre of the first match that is rendered, scrolled into
        view first; and its width for Fitts' law (the box's smaller side; None for xy)."""
        if t.xy is not None:
            return t.xy[0], t.xy[1], None, None
        for bid in await self._resolve_one(session, t):
            with contextlib.suppress(CdpError):
                await self._send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": bid}, session)
            if quads := await self._quads(session, bid):
                x, y = centre(quads[0])
                x0, y0, x1, y1 = bbox(quads[0])
                return x, y, bid, min(x1 - x0, y1 - y0)
        raise LdsError(
            "not_visible",
            f"{describe_target(t)} matches, but nothing of it is rendered",
            status=409,
            hint="it may be hidden (display: none) or need a scroll or a click that shows it",
        )

    async def _hit_check(self, session: str, bid: int, x: float, y: float) -> None:
        """The node at (x, y) must be the target or inside it: else a layer covers it and a click would land there."""
        vv = (await self._send("Page.getLayoutMetrics", {}, session))["cssVisualViewport"]
        # getNodeForLocation takes document coordinates (DocumentToFrame); content quads are the viewport's
        # shortcut: exact at a pinch-zoom scale of 1 only, which LDS's profiles keep; upgrade if one zooms
        loc = {"x": round(x + vv.get("pageX", 0)), "y": round(y + vv.get("pageY", 0))}
        # no ignorePointerEventsNone: it would hit pointer-events: none layers, which a real click passes through
        try:
            hit = (await self._send("DOM.getNodeForLocation", loc, session))["backendNodeId"]
        except CdpError:
            return  # nothing hit-testable there (outside the document): the click goes to the viewport as asked
        if hit == bid:
            return
        inside = await self._subtree(session, bid)
        if len(inside) > SUBTREE_MAX:
            tq, hq = await self._quads(session, bid), await self._quads(session, hit)
            if tq and hq:
                (a0, b0, a1, b1), (c0, d0, c1, d1) = bbox(tq[0]), bbox(hq[0])
                if a0 - 1 <= c0 and b0 - 1 <= d0 and c1 <= a1 + 1 and d1 <= b1 + 1:
                    return
        elif hit in inside:
            return
        cover = await self._label(session, hit)
        raise LdsError(
            "obscured",
            f"{cover} covers {await self._label(session, bid)} at ({x:.0f}, {y:.0f})",
            status=409,
            hint=f"close or click {cover} first (a dialog, a cookie banner), or scroll",
        )

    async def _click_at(
        self,
        target_id: str,
        session: str,
        t: T.Target,
        button: str = "left",
        count: int = 1,
        mode: T.InputMode = "natural",
    ) -> dict[str, Any]:
        x, y, bid, w = await self._visible_point(session, t)
        if bid is not None:
            await self._hit_check(session, bid, x, y)
        action = {"do": "click", "x": x, "y": y, "w": w, "button": button, "count": count}
        played = await I.run_actions(self.host, target_id, [action], mode)
        node = await self._label(session, bid) if bid is not None else None
        return {
            "x": round(x, 1),
            "y": round(y, 1),
            "node": node,
            "path": played.get("path"),
            "events": played.get("events"),
            "input": mode,
            "duration_ms": played["duration_ms"],
        }

    async def _loaded(self, session: str, timeout: float, loader: str | None = None) -> bool:
        """Whether the main frame's document (or the one `loader` brings) fired load within `timeout`. Turning
        lifecycle events on replays the ones the current document already reached
        (InspectorPageAgent::setLifecycleEventsEnabled)."""
        cdp = self.host.cdp
        main = (await self._send("Page.getFrameTree", {}, session))["frameTree"]["frame"]["id"]
        done: asyncio.Future[bool] = asyncio.get_running_loop().create_future()

        def on(p: dict[str, Any], sid: str | None) -> None:
            mine = sid == session and p.get("frameId") == main and loader in (None, p.get("loaderId"))
            if mine and p.get("name") == "load" and not done.done():
                done.set_result(True)

        cdp.on("Page.lifecycleEvent", on)
        try:
            await self._send("Page.enable", {}, session)
            await self._send("Page.setLifecycleEventsEnabled", {"enabled": False}, session)
            await self._send("Page.setLifecycleEventsEnabled", {"enabled": True}, session)
            return await asyncio.wait_for(done, timeout)
        except TimeoutError:
            return False
        finally:
            cdp.off("Page.lifecycleEvent", on)

    # ---- the tools ---------------------------------------------------------------------------------------------------
    async def m_tabs(self, _a: T.TabsArgs) -> dict[str, Any]:
        pages = self.host.supervisor.pages() if self.host.supervisor else []
        return {"tabs": [{"target_id": p["targetId"], "url": p.get("url"), "title": p.get("title")} for p in pages]}

    async def m_open(self, a: T.OpenArgs) -> dict[str, Any]:
        return {"target_id": await self.host.open_page(a.url), "status": "opened"}

    async def m_navigate(self, a: T.NavigateArgs) -> dict[str, Any]:
        target, session = self._page(a.target_id)
        await self._send("Page.enable", {}, session)
        try:
            res = await self._send("Page.navigate", {"url": a.url}, session, timeout=NAVIGATE_WAIT_S)
        except TimeoutError:
            return {"target_id": target, "status": "waiting", "hint": "still loading: call wait without a target"}
        if res.get("errorText"):
            raise LdsError("navigation_failed", f"{a.url}: {res['errorText']}", status=422)
        if res.get("loaderId") and not await self._loaded(session, NAVIGATE_WAIT_S, res["loaderId"]):
            return {"target_id": target, "status": "waiting", "hint": "still loading: call wait without a target"}
        return {"target_id": target, "status": "loaded"}

    async def m_snapshot(self, a: T.SnapshotArgs) -> dict[str, Any]:
        target, session = self._page(a.target_id)
        nodes = (await self._send("Accessibility.getFullAXTree", {}, session, timeout=60))["nodes"]
        text, lines, truncated = ax_text(nodes, a.max_bytes)
        history = await self._send("Page.getNavigationHistory", {}, session)
        entry = history["entries"][history["currentIndex"]]
        return {"target_id": target, "url": entry.get("url"), "title": entry.get("title"), "text": text,
                "lines": lines, "truncated": truncated}  # fmt: skip

    async def m_screenshot(self, a: T.ScreenshotArgs) -> dict[str, Any]:
        target, session = self._page(a.target_id)
        shot = await self._send("Page.captureScreenshot", {"format": "jpeg", "quality": 80}, session, timeout=60)
        return {"target_id": target, "mime": "image/jpeg", "data": shot["data"]}

    async def m_page_connection(self, a: T.PageArgs) -> dict[str, Any]:
        target, session = self._page(a.target_id)
        try:
            observed = await self.host.supervisor.page_connection(session)
        except CdpError as e:
            raise LdsError("page_unavailable", "the tab changed or closed during the check", status=409) from e
        except TimeoutError as e:
            raise LdsError("timeout", "the browser did not report the current document", status=504) from e
        gateway = self.host.spec.gateway or {}
        return {"target_id": target, "gateway_kind": gateway.get("kind"), "observation": observed}

    async def m_click(self, a: T.ClickArgs) -> dict[str, Any]:
        target, session = self._page(a.target_id)
        return {"target_id": target, **await self._click_at(target, session, a.target, a.button, a.count, a.input)}

    async def m_type(self, a: T.TypeArgs) -> dict[str, Any]:
        target, session = self._page(a.target_id)
        clicked = None
        if a.target is not None:
            clicked = await self._click_at(target, session, a.target, mode=a.input)
            if self._has_mobile_keyboard():
                await self._wait_for_mobile_keyboard(session)
        played = await I.run_actions(self.host, target, [{"do": "type", "text": a.text}], a.input)
        ms = played["duration_ms"] + (clicked["duration_ms"] if clicked else 0)
        return {"target_id": target, "typed": len(a.text), "clicked": clicked, "path": played["path"],
                "input": a.input, "duration_ms": ms}  # fmt: skip

    def _has_mobile_keyboard(self) -> bool:
        spec = self.host.spec
        return I.touch_profile(self.host) and (
            "lds-virtual-keyboard" in spec.file_switches
            or any(arg.startswith("--lds-virtual-keyboard=") for arg in spec.args)
        )

    async def _wait_for_mobile_keyboard(self, session: str) -> None:
        # A tap's input acknowledgement can arrive before the focused field updates the browser's keyboard state.
        # The keyboard reduces the visual viewport when it opens. A tap on page content may never open it.
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            metrics = await self._send("Page.getLayoutMetrics", {}, session)
            if metrics["cssVisualViewport"]["clientHeight"] < metrics["cssLayoutViewport"]["clientHeight"]:
                return
            await asyncio.sleep(0.02)

    async def m_press(self, a: T.PressArgs) -> dict[str, Any]:
        target, _session = self._page(a.target_id)
        played = await I.run_actions(self.host, target, [{"do": "key", "key": a.key}], a.input)
        return {"target_id": target, "pressed": a.key, "path": played["path"], "input": a.input,
                "duration_ms": played["duration_ms"]}  # fmt: skip

    async def m_scroll(self, a: T.ScrollArgs) -> dict[str, Any]:
        target, session = self._page(a.target_id)
        if a.target is not None:
            x, y, _bid, _w = await self._visible_point(session, a.target)
        else:
            vv = (await self._send("Page.getLayoutMetrics", {}, session))["cssVisualViewport"]
            x, y = vv["clientWidth"] / 2, vv["clientHeight"] / 2
        action = {"do": "scroll", "x": x, "y": y, "dx": a.dx, "dy": a.dy}
        played = await I.run_actions(self.host, target, [action], a.input)
        return {"target_id": target, "x": round(x, 1), "y": round(y, 1), "path": played["path"], "input": a.input,
                "duration_ms": played["duration_ms"]}  # fmt: skip

    async def m_wait(self, a: T.WaitArgs) -> dict[str, Any]:
        target, session = self._page(a.target_id)
        start = time.monotonic()
        deadline = start + a.timeout_ms / 1000
        if a.target is None:
            ok = await self._loaded(session, a.timeout_ms / 1000)
        else:
            while not (ok := bool(await self._resolve(session, a.target))) and time.monotonic() < deadline:
                await asyncio.sleep(0.25)
        ms = round((time.monotonic() - start) * 1000)
        return {"target_id": target, "status": "done" if ok else "timeout", "ms": ms}

    async def m_extract(self, a: T.ExtractArgs) -> dict[str, Any]:
        target, session = self._page(a.target_id)
        if a.target is not None:
            bid = (await self._resolve_one(session, a.target))[0]
            markup = (await self._send("DOM.getOuterHTML", {"backendNodeId": bid}, session))["outerHTML"]
        else:
            async with self.lock:
                root = (await self._send("DOM.getDocument", {"depth": 1}, session))["root"]
                el = next((n for n in root.get("children", []) if n.get("nodeType") == 1), root)
                markup = (await self._send("DOM.getOuterHTML", {"nodeId": el["nodeId"]}, session))["outerHTML"]
        text, truncated = cut(html_text(markup), a.max_bytes)
        return {"target_id": target, "text": text, "truncated": truncated}

    async def m_locate(self, a: T.LocateArgs) -> dict[str, Any]:
        target, session = self._page(a.target_id)
        ids = await self._resolve_one(session, a.target) if a.target.xy is None else []
        if a.target.xy is not None:
            vv = (await self._send("Page.getLayoutMetrics", {}, session))["cssVisualViewport"]
            loc = {"x": round(a.target.xy[0] + vv.get("pageX", 0)), "y": round(a.target.xy[1] + vv.get("pageY", 0))}
            ids = [(await self._send("DOM.getNodeForLocation", loc, session))["backendNodeId"]]
        quads = await self._quads(session, ids[0])
        box = None
        if quads:
            x0, y0, x1, y1 = bbox(quads[0])
            box = {"x": round(x0, 1), "y": round(y0, 1), "width": round(x1 - x0, 1), "height": round(y1 - y0, 1)}
        return {"target_id": target, "ref": ids[0], "node": await self._label(session, ids[0]), "box": box,
                "matches": len(ids)}  # fmt: skip
