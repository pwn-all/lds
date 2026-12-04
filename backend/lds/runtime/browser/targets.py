"""Map a point to the same element on another tab."""

from __future__ import annotations

import json
from typing import Any

from lds.core.errors import LdsError
from lds.runtime.browser import isolated
from lds.runtime.browser.cdp import CdpError

# The element a click at (x, y) means (the closest interactive ancestor of the element there) and how to find it
# again: its id, data-testid or name when unique, its text when unique among its tag. Never an input's value.
PICK_JS = r"""((x, y) => {
  const at = document.elementFromPoint(x, y);
  if (!at) return null;
  const el = at.closest('a[href], button, input, select, textarea, summary, label, [role], [contenteditable]') || at;
  const count = (s) => { try { return document.querySelectorAll(s).length; } catch { return 0; } };
  const str = (v) => '"' + v.replace(/["\\]/g, '\\$&') + '"';
  const sels = [];
  if (el.id) sels.push('#' + CSS.escape(el.id));
  if (el.getAttribute('data-testid')) sels.push(`[data-testid=${str(el.getAttribute('data-testid'))}]`);
  if (el.getAttribute('name')) sels.push(`${CSS.escape(el.localName)}[name=${str(el.getAttribute('name'))}]`);
  const flat = (e) => (e.innerText || '').trim().replace(/\s+/g, ' ');
  const text = flat(el).slice(0, 200);
  const same = text ? [...document.getElementsByTagName(el.localName)].filter((e) => flat(e) === text).length : 0;
  return {css: sels.find((s) => count(s) === 1) || null, text: same === 1 ? text : null,
          password: el.localName === 'input' && el.type === 'password'};
})"""
FOCUSED_JS = "(document.activeElement?.localName === 'input' && document.activeElement.type) || null"
# AX roles that name what a person clicks; a generic container's name is its whole text
ROLES = {"button", "link", "textbox", "searchbox", "checkbox", "radio", "combobox", "listbox", "option", "menuitem",
         "menuitemcheckbox", "menuitemradio", "tab", "switch", "slider", "spinbutton", "treeitem", "heading", "img",
         "cell", "row", "gridcell", "columnheader"}  # fmt: skip


async def _role(cdp: Any, session: str, x: float, y: float) -> dict[str, str] | None:
    """The role and accessible name of the AX node at (x, y) or its nearest ancestor with a role of ROLES, when no other
    node of the document has both (Accessibility.queryAXTree)."""
    at = await cdp.send(
        "DOM.getNodeForLocation", {"x": round(x), "y": round(y), "ignorePointerEventsNone": True}, session
    )
    nodes = (await cdp.send("Accessibility.getPartialAXTree", {"backendNodeId": at["backendNodeId"]}, session))["nodes"]
    by_id = {n["nodeId"]: n for n in nodes}
    node = next((n for n in nodes if n.get("backendDOMNodeId") == at["backendNodeId"]), nodes[-1] if nodes else None)
    while node is not None:
        role, name = (node.get("role") or {}).get("value"), (node.get("name") or {}).get("value")
        if role in ROLES and isinstance(name, str) and name.strip():
            root = (await cdp.send("DOM.getDocument", {"depth": 0}, session))["root"]["backendNodeId"]
            same = await cdp.send("Accessibility.queryAXTree", {"backendNodeId": root, "accessibleName": name,
                                                                "role": role}, session)  # fmt: skip
            return {"role": role, "name": name} if len(same.get("nodes", [])) == 1 else None
        node = by_id.get(node.get("parentId", ""))
    return None


async def pick(cdp: Any, session: str, x: float, y: float) -> tuple[dict[str, Any], bool]:
    """(the Target of a click at (x, y), whether it is a password input): a unique css (id, data-testid, name), else
    a unique role and name, else a unique text, else the point itself, marked fragile."""
    found = await isolated.evaluate(cdp, session, f"{PICK_JS}({float(x)}, {float(y)})")
    info = found if isinstance(found, dict) else {}
    password = bool(info.get("password"))
    if info.get("css"):
        return {"css": info["css"]}, password
    try:
        if role := await _role(cdp, session, x, y):
            return {**role, "exact": True}, password
    except (CdpError, KeyError, IndexError):
        pass  # no node or no AX tree at the point: the text or the point
    if info.get("text"):
        return {"text": info["text"], "exact": True}, password
    return {"xy": [round(x, 1), round(y, 1)], "fragile": True}, password


async def focused_password(cdp: Any, session: str) -> bool:
    """The focused element is a password input (the recorder, at the start of each typing run)."""
    return bool(await isolated.evaluate(cdp, session, FOCUSED_JS) == "password")


# the element at (x, y): a CSS path from the nearest unique id (else from html) and where in its box the point is
ANCHOR_JS = """((x, y) => {
  const el = document.elementFromPoint(x, y);
  if (!el) return null;
  const parts = [];
  for (let e = el; e; e = e.parentElement) {
    if (e.id && document.querySelectorAll('#' + CSS.escape(e.id)).length === 1) {
      parts.unshift('#' + CSS.escape(e.id));
      break;
    }
    let i = 1;
    for (let s = e.previousElementSibling; s; s = s.previousElementSibling) if (s.localName === e.localName) i++;
    parts.unshift(e === document.documentElement ? 'html' : `${CSS.escape(e.localName)}:nth-of-type(${i})`);
  }
  const r = el.getBoundingClientRect();
  const fx = r.width ? (x - r.left) / r.width : 0.5, fy = r.height ? (y - r.top) / r.height : 0.5;
  return {path: parts.join(' > '), fx, fy};
})"""
# the same fraction of the path's element on this page, or null (absent, or outside the viewport)
RESOLVE_JS = """((path, fx, fy) => {
  const e = document.querySelector(path);
  if (!e) return null;
  const r = e.getBoundingClientRect();
  const x = r.left + fx * r.width, y = r.top + fy * r.height;
  return x >= 0 && y >= 0 && x < innerWidth && y < innerHeight ? [x, y] : null;
})"""


async def anchor(cdp: Any, session: str, x: float, y: float) -> dict[str, Any] | None:
    found = await isolated.evaluate(cdp, session, f"{ANCHOR_JS}({float(x)}, {float(y)})")
    return found if isinstance(found, dict) else None


async def resolve(cdp: Any, session: str, a: dict[str, Any]) -> tuple[float, float] | None:
    args = f"{json.dumps(str(a.get('path', '')))}, {float(a.get('fx', 0.5))}, {float(a.get('fy', 0.5))}"
    try:
        found = await isolated.evaluate(cdp, session, f"{RESOLVE_JS}({args})")
    except LdsError:  # a path this page's querySelector rejects: not anchored
        return None
    return (float(found[0]), float(found[1])) if isinstance(found, list) and len(found) == 2 else None
