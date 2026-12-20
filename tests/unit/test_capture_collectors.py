"""The capture page's collectors (capture/src/core) as the backend reads them: the catalog both sides know, the values
that depend on the page the collectors run in (the public capture page or the session's), and how a session's value
is compared with a device's."""

import re
from pathlib import Path

from lds.devicelab.validator import CATALOG
from tests.unit.test_devicelab_report import host_doc
from tests.unit.test_devicelab_validator import upgrade

ROOT = Path(__file__).resolve().parents[2]


def capture_catalog() -> dict[str, list[str]]:
    """CATALOG of capture/src/core/collect/catalog.ts: every name a capture emits, per category."""
    src = (ROOT / "capture/src/core/collect/catalog.ts").read_text(encoding="utf-8")
    body = src[src.index("export const CATALOG = {") : src.index("} as const satisfies")]
    return {m[1]: re.findall(r"'([a-z0-9_.]+)'", m[2]) for m in re.finditer(r"(\w+): \[(.*?)\]", body, re.S)}


def test_the_backend_catalog_is_the_capture_pages():
    """Every name the capture page emits has a type in the validator's catalog and the other way round: a name only
    one side knows is neither type-checked nor reported missing (capabilities.mixvisit_mime, collector 1.13.0)."""
    page = capture_catalog()
    assert set(page) == set(CATALOG)
    for category, names in page.items():
        assert len(names) == len(set(names)), category
        assert set(names) == set(CATALOG[category]), (category, set(names) ^ set(CATALOG[category]))


def test_mixvisit_mime_is_checked_from_collector_1_13():
    """capabilities.mixvisit_mime (collector 1.13.0) is a dict; an earlier document is complete without it."""
    from lds.devicelab.validator import validate_snapshot

    def missing(doc: dict) -> list[str]:
        return [i.message for i in validate_snapshot(doc).issues if i.code == "not_collected" and "mixvisit_mime" in i.message]

    older = upgrade(host_doc(), version="1.12.2")
    assert missing(older) == []
    newer = upgrade(host_doc(), version="1.13.0")
    assert len(missing(newer)) == 1 and missing(newer)[0].endswith(", mixvisit_mime"), missing(newer)
    newer["observations"].append({"category": "capabilities", "name": "mixvisit_mime", "value": ["audio/mpeg"],
                                  "status": "available", "source": "", "method": "api", "note": ""})  # fmt: skip
    types = [i.message for i in validate_snapshot(newer).issues if i.code == "type"]
    assert types == ["capabilities.mixvisit_mime must be a dict, got list"], types
