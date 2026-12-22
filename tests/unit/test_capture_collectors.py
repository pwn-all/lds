"""The capture page's collectors (capture/src/core) as the backend reads them: the catalog both sides know, the values
that depend on the page the collectors run in (the public capture page or the session's), and how a session's value
is compared with a device's."""

import copy
import re
from pathlib import Path

from lds.devicelab.report import build_report
from lds.devicelab.resolve import COMPARED, COMPARED_VIEW, OWN, resolve
from lds.devicelab.schemas import DeviceSnapshotDoc, LabProfileCreate
from lds.devicelab.validator import CATALOG
from tests.support.capture_catalog import capture_catalog
from tests.unit.test_devicelab_report import VERSION, by_param, host_doc, patched_host
from tests.unit.test_devicelab_validator import SAMPLE_1_11, upgrade

ROOT = Path(__file__).resolve().parents[2]


def test_the_backend_catalog_is_the_capture_pages():
    """Every name the capture page emits has a type in the validator's catalog and the other way round: a name only
    one side knows is neither type-checked nor reported missing (capabilities.media_type_answers, collector 1.13.0)."""
    page = capture_catalog()
    assert set(page) == set(CATALOG)
    for category, names in page.items():
        assert len(names) == len(set(names)), category
        assert set(names) == set(CATALOG[category]), (category, set(names) ^ set(CATALOG[category]))


# getComputedStyle(document.documentElement) as each page lists it: the engine's properties and the page's own custom
# properties (the public capture page's palette, the session page's Tailwind theme)
ENGINE_STYLE = ["accent-color", "align-content", "color", "display", "zoom"]
CAPTURE_PAGE_STYLE = sorted([*ENGINE_STYLE, "--accent", "--accent-fg", "--bg", "--fg", "--line"])
SESSION_PAGE_STYLE = sorted([*ENGINE_STYLE, "--color-amber-300", "--color-black", "--font-sans", "--spacing"])


def keys(style: list[str], window: list[str] | None = None) -> dict:
    lists = {"window": window or ["Array", "chrome", "window"], "navigator": ["userAgent"], "computed_style": style}
    return {**lists, "counts": {k: len(v) for k, v in lists.items()}}


def report_of(device_keys: dict, session_keys: dict) -> dict:
    values = {**copy.deepcopy(SAMPLE_1_11), ("capabilities", "global_keys"): device_keys}
    device = DeviceSnapshotDoc.model_validate(upgrade(host_doc(), values=values))
    r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": device}, patched_host())
    assert r.env is not None
    values = {**copy.deepcopy(SAMPLE_1_11), ("capabilities", "global_keys"): session_keys}
    session = DeviceSnapshotDoc.model_validate(upgrade(host_doc(), values=values))
    return by_param(build_report(r.rows, session, r.env, VERSION, None, None))["capabilities.global_keys"]


def test_global_keys_compare_the_engines_surface_not_the_pages_stylesheet():
    """capabilities.global_keys' computed_style listed the capturing page's own custom properties (--*): a device's
    capture (the public capture page) and a session's (the session page) never had the same list, so an engine with
    the device's surface was UNSUPPORTED. They are left out of the comparison (and, from collector 1.17.1, of the
    capture); a real difference of the engine's surface still shows."""
    assert COMPARED["capabilities.global_keys"][0] == "browser"
    row = report_of(keys(CAPTURE_PAGE_STYLE), keys(SESSION_PAGE_STYLE))
    assert (row["result"], row["mechanism"]) == ("APPLIED", OWN), row
    assert row["observed"]["computed_style"] == ENGINE_STYLE and row["observed"]["counts"]["computed_style"] == 5
    assert row["source"]["computed_style"] == ENGINE_STYLE
    other = report_of(keys(CAPTURE_PAGE_STYLE), keys(SESSION_PAGE_STYLE, ["Array", "window"]))  # no window.chrome
    assert other["result"] == "UNSUPPORTED", other
    view = COMPARED_VIEW["capabilities.global_keys"]
    assert view(None) is None and view({"window": []}) == {"window": []}  # nothing to filter: as it was


def test_media_type_answers_is_checked_from_collector_1_13():
    """capabilities.media_type_answers (collector 1.13.0) is a dict; an earlier document is complete without it."""
    from lds.devicelab.validator import validate_snapshot

    def missing(doc: dict) -> list[str]:
        return [i.message for i in validate_snapshot(doc).issues if i.code == "not_collected" and "media_type_answers" in i.message]

    older = upgrade(host_doc(), version="1.12.2")
    assert missing(older) == []
    newer = upgrade(host_doc(), version="1.13.0")
    assert len(missing(newer)) == 1 and missing(newer)[0].endswith(", media_type_answers"), missing(newer)
    newer["observations"].append({"category": "capabilities", "name": "media_type_answers", "value": ["audio/mpeg"],
                                  "status": "available", "source": "", "method": "api", "note": ""})  # fmt: skip
    types = [i.message for i in validate_snapshot(newer).issues if i.code == "type"]
    assert types == ["capabilities.media_type_answers must be a dict, got list"], types


def test_every_capture_page_has_the_same_viewport_meta():
    """The viewport, the safe area and a phone's layout follow the page's viewport meta: the public capture page (a
    device's capture), the session's capture page and the WebKit probe's page (engines.PROBE_PAGE) have the same one,
    so a session is measured as its device was (the public page's viewport-fit=cover read cover's insets as auto)."""
    from lds.devicelab.engines import PROBE_PAGE

    meta = re.compile(r'<meta name="viewport" content="([^"]*)"')
    pages = {
        "capture/index.html": (ROOT / "capture/index.html").read_text(encoding="utf-8"),
        "frontend/capture.html": (ROOT / "frontend/capture.html").read_text(encoding="utf-8"),
        "engines.PROBE_PAGE": PROBE_PAGE.decode(),
    }
    found = {name: meta.findall(html) for name, html in pages.items()}
    assert found == {name: ["width=device-width, initial-scale=1.0"] for name in pages}, found


def test_the_built_capture_pages_are_of_the_current_collector():
    """backend/lds/web/dist (git-ignored, `npm run build` in frontend/) serves the session's and the LAN capture
    page: a build of older sources would measure sessions with an older collector than the devices' captures (their
    new names unobserved, fixed probes not fixed). Skipped where the UI is not built."""
    import pytest

    version = re.search(r"COLLECTOR_VERSION = '([\d.]+)'", (ROOT / "capture/src/core/types.ts").read_text())
    assert version, "COLLECTOR_VERSION not found in types.ts"
    pages = [ROOT / "backend/lds/web/dist/capture.html", ROOT / "capture/dist/index.html"]
    built = [p for p in pages if p.is_file()]
    if not built:
        pytest.skip("no capture page built (cd frontend && npm run build)")
    for page in built:
        text = page.read_text(encoding="utf-8")
        if page.name == "index.html":  # the public page loads its script from assets/
            text = "".join(f.read_text(encoding="utf-8") for f in (page.parent / "assets").glob("*.js"))
        assert re.search(rf"[\"'`]{re.escape(version[1])}[\"'`]", text), f"{page} is not of collector {version[1]}: build it again"
