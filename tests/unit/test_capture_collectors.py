"""The capture page's collectors (capture/src/core) as the backend reads them: the catalog both sides know, the values
that depend on the page the collectors run in (the public capture page or the session's), and how a session's value
is compared with a device's."""

import copy
import re
from pathlib import Path

from lds.devicelab.report import build_report
from lds.devicelab.resolve import COMPARED, COMPARED_VIEW, OWN, resolve
from lds.devicelab.schemas import DeviceSnapshotDoc, LabProfileCreate
from lds.devicelab.validator import CATALOG, DEEP, validate_snapshot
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


def deep_names() -> dict[str, list[str]]:
    """The names of capture/src/core/collect/deep/index.ts's deepProbes()."""
    out: dict[str, list[str]] = {}
    text = (ROOT / "capture/src/core/collect/deep/index.ts").read_text(encoding="utf-8")
    for category, name in re.findall(r"^    \['([a-z]+)', '([a-z_0-9]+)', (?:api|measure)\(", text, re.M):
        out.setdefault(category, []).append(name)
    return out


def test_the_deep_measurements_are_known_and_never_missing():
    """Collector 1.19.0's once-per-capture measurements: the same names on both sides, an object when available, and no
    warning for a page that does not make them or a browser without the API."""
    page = deep_names()
    assert {c: sorted(ns) for c, ns in page.items()} == {c: sorted(ns) for c, ns in DEEP.items()}
    assert not {(c, n) for c, ns in DEEP.items() for n in ns} & {(c, n) for c, ns in CATALOG.items() for n in ns}

    def deep(value, status="available"):
        doc = upgrade(host_doc(), values=copy.deepcopy(SAMPLE_1_11))
        doc["collector_version"] = "1.19.0"
        doc["observations"].append({"category": "cpu", "name": "math_bits", "value": value, "status": status})
        return [i for i in validate_snapshot(doc).issues if "math_bits" in i.message]

    assert deep({"sin": "AAAA"}) == []
    assert deep(None, "unsupported") == []
    assert [i.severity for i in deep([1, 2])] == ["error"]


def test_a_refresh_rate_read_on_a_millisecond_clock():
    """A median frame interval of whole milliseconds is 16 or 17: 62.5 or 58.8 Hz for a 60 Hz panel. The rate over the
    whole span (display.frame_pacing) is the display's; without it the usual rate behind the median."""

    def fps(rate: float, clock: float, hz: float | None = None) -> int | None:
        doc = upgrade(host_doc())
        next(o for o in doc["observations"] if o["name"] == "refresh_rate_hz").update(value=rate, status="available")
        doc["conditions"]["timer_resolution_ms"] = clock
        if hz is not None:
            doc["observations"].append(
                {"category": "display", "name": "frame_pacing", "value": {"hz": hz}, "status": "available"}
            )
        snap = DeviceSnapshotDoc.model_validate(doc)
        r = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": snap}, patched_host())
        assert r.env is not None
        return r.env.max_fps

    assert [fps(r, 1) for r in (58.8, 62.5, 30.3, 125, 111.1)] == [60, 60, 30, 120, 120]
    assert [fps(r, 0.1) for r in (59.9, 163.9, 58.8)] == [60, 164, 59]  # a fine clock: as measured
    assert fps(163.9, 0.1, 165.01) == 165
    assert [fps(58.8, 1, hz) for hz in (60.004, 60.564, 119.2)] == [60, 60, 120]  # a busy device's span is a little off
    assert [fps(59.9, 0.1, hz) for hz in (59.94, 119.88, 143.97, 85.02)] == [60, 120, 144, 85]
