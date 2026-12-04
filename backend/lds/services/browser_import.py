"""Import portable data from a user-selected Chromium-family profile."""

from __future__ import annotations

import json
from itertools import count
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import ValidationError

from lds.core.errors import LdsError
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.schemas.profile import ProfileCreate

BrowserSource = Literal["chrome", "edge", "brave"]
MAX_BROWSER_FILE = 8 * 1024 * 1024
ROOTS = ("bookmark_bar", "other", "synced")


def _object(data: bytes, kind: str) -> dict[str, Any]:
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError) as e:
        raise LdsError("browser_import_format", f"{kind} must contain a JSON object", status=422) from e
    if not isinstance(doc, dict):
        raise LdsError("browser_import_format", f"{kind} must contain a JSON object", status=422)
    return doc


def _http_url(value: Any) -> bool:
    if not isinstance(value, str) or len(value) > 8192 or any(ord(ch) <= 32 or ord(ch) == 127 for ch in value):
        return False
    try:
        parts = urlsplit(value)
        return (
            parts.scheme in {"http", "https"}
            and bool(parts.hostname)
            and parts.username is None
            and "\\" not in parts.netloc
            and parts.port != 0
        )
    except ValueError:
        return False


def _bookmarks(data: bytes) -> tuple[bytes, int, int]:
    doc = _object(data, "Bookmarks")
    roots = doc.get("roots")
    if doc.get("version") != 1 or not isinstance(roots, dict) or not any(key in roots for key in ROOTS):
        raise LdsError("browser_import_format", "expected a Chromium Bookmarks file with version 1", status=422)
    ids = count(1)
    imported = skipped = 0

    def node(value: Any, depth: int) -> dict[str, Any] | None:
        nonlocal imported, skipped
        if depth > 64:
            raise LdsError("browser_import_format", "bookmark folders exceed 64 levels", status=422)
        if not isinstance(value, dict) or not isinstance(value.get("name"), str):
            raise LdsError("browser_import_format", "invalid bookmark entry", status=422)
        common = {"id": str(next(ids)), "guid": str(uuid4()), "name": value["name"], "date_added": "0"}
        kind = value.get("type")
        if kind == "folder" and isinstance(children := value.get("children"), list):
            return {
                **common,
                "type": "folder",
                "date_modified": "0",
                "children": [entry for child in children if (entry := node(child, depth + 1)) is not None],
            }
        if kind != "url":
            raise LdsError("browser_import_format", "invalid bookmark entry type", status=422)
        if not _http_url(value.get("url")):
            skipped += 1
            return None
        imported += 1
        return {**common, "type": "url", "url": value["url"]}

    clean = {}
    for key in ROOTS:
        root = roots.get(key, {"type": "folder", "name": key, "children": []})
        if not isinstance(root, dict) or root.get("type") != "folder":
            raise LdsError("browser_import_format", "bookmark roots must be folders", status=422)
        clean[key] = node(root, 0)
    return json.dumps({"version": 1, "roots": clean}).encode(), imported, skipped


def prepare(
    name: str, bookmark_file: bytes | None, preference_file: bytes | None
) -> tuple[ProfileCreate, bytes | None, dict[str, int]]:
    if bookmark_file is None and preference_file is None:
        raise LdsError("browser_import_format", "select Bookmarks, Preferences, or both", status=422)

    bookmarks: bytes | None = None
    imported = skipped = 0
    if bookmark_file is not None:
        bookmarks, imported, skipped = _bookmarks(bookmark_file)
    urls: list[str] = []
    languages: list[str] = []
    if preference_file is not None:
        doc = _object(preference_file, "Preferences")
        session = doc.get("session")
        if isinstance(session, dict) and session.get("restore_on_startup") in (4, 6):
            entries = session.get("startup_urls")
            if isinstance(entries, list):
                urls = list(dict.fromkeys(url for url in entries if _http_url(url)))[:20]
        intl = doc.get("intl")
        if isinstance(intl, dict) and isinstance(tags := intl.get("accept_languages"), str):
            languages = list(dict.fromkeys(v for tag in tags.split(",") if (v := tag.strip())))[:16]
    try:
        env = BrowserEnvironmentConfig(languages=languages) if languages else None
        profile = ProfileCreate(name=name, environment=env, start_urls=urls)
    except ValidationError as e:
        raise LdsError("browser_import_format", "invalid portable browser settings", status=422) from e
    return (
        profile,
        bookmarks,
        {
            "bookmarks": imported,
            "skipped_bookmarks": skipped,
            "languages": len(languages),
            "start_urls": len(urls),
        },
    )
