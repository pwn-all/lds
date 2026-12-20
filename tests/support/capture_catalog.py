"""The capture page's parameter catalog (capture/src/core/collect/catalog.ts), read from its source: every name a
capture emits, per category."""

from __future__ import annotations

import re
from pathlib import Path

CATALOG_TS = Path(__file__).resolve().parents[2] / "capture/src/core/collect/catalog.ts"


def capture_catalog() -> dict[str, list[str]]:
    src = CATALOG_TS.read_text(encoding="utf-8")
    body = src[src.index("export const CATALOG = {") : src.index("} as const satisfies")]
    return {m[1]: re.findall(r"'([a-z0-9_.]+)'", m[2]) for m in re.finditer(r"(\w+): \[(.*?)\]", body, re.S)}
