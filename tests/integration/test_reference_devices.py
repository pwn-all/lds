"""Device Lab against captures of real devices, the reference for what an identity must expose. Each capture file in
LDS_REFERENCE_CAPTURES (a directory of files the capture page exported or a collector received: a snapshot document,
or {"snapshot": ...}; they are personal data and never part of the repository) becomes a lab profile, a session of
it runs here on the engine of the device's browser, and the capture page inside the session reads every signal
again. Each compared signal must be the device's (APPLIED) or say why it cannot be (UNSUPPORTED or INFO, with a
reason); a MISMATCH fails the test with the requested and the observed value.

    LDS_REFERENCE_CAPTURES=/path/to/captures   the captures (without it the tests skip)
    LDS_REFERENCE_FILTER=<regex>               only the files whose name or device name matches
    LDS_REFERENCE_REPORT=/path/report.jsonl    one line per capture: every row's requested and observed value
    LDS_REFERENCE_FONTS=/path/font-library     a font library to start each session's from: an Android device's
                                               fonts.xml files and the open CJK, emoji and script fonts, as a
                                               deployment has them (`lds fonts fetch android cjk emoji scripts
                                               desktop`); without it only this host's font directories

The sessions run as a deployment runs them: the registration probe is on (this host's GPU and the CPU raster class
whose output is the capture's, which Device Lab picks the device's class from), not off as in the other tests. With
LDS_REFERENCE_FONTS, give pytest a --basetemp on the library's filesystem: each test's library is hard links to it.

Runs as a regular user (the Chromium sandbox) with the LDS Chromium build (LDS_NATIVE_CHROME) and, for a device
whose browser engine is WebKit (Safari, and every browser on iOS), the LDS WebKitGTK prefix."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from lds.core.config import Settings
from lds.devicelab.schemas import DeviceSnapshotDoc
from lds.diagnostics.browser import CAPTURE_PAGE
from tests.conftest import chromium_or_skip, webkit_or_fail

ROOT = os.environ.get("LDS_REFERENCE_CAPTURES")
FILTER = re.compile(os.environ.get("LDS_REFERENCE_FILTER") or ".")
REPORT = os.environ.get("LDS_REFERENCE_REPORT")
FONTS = os.environ.get("LDS_REFERENCE_FONTS")
# The results a session row may have besides APPLIED when the device's value cannot be had on this host; each needs a
# reason. NOT_REQUESTED: a signal the capture's collector version did not read.
EXPLAINED = ("UNSUPPORTED", "INFO", "NOT_REQUESTED")


def doc_of(data: dict[str, Any]) -> dict[str, Any]:
    """The snapshot document of a capture file: a collector's inbox item wraps it with the page's report."""
    return data["snapshot"] if isinstance(data.get("snapshot"), dict) else data


def captures() -> list[Path]:
    if not ROOT:
        return []
    files = sorted(Path(ROOT).glob("*.json"))
    out = []
    for f in files:
        try:
            name = doc_of(json.loads(f.read_text()))["device"]["name"]
        except (OSError, ValueError, KeyError, TypeError):
            name = ""
        if FILTER.search(f.name) or FILTER.search(name):
            out.append(f)
    return out


def observed(doc: dict[str, Any], category: str, name: str) -> Any:
    return DeviceSnapshotDoc.model_validate(doc).value(category, name)


def engine_of(doc: dict[str, Any]) -> str:
    """blink or webkit: the engine of the captured browser (every browser on iOS is WebKit), gecko and others are not
    identities LDS runs."""
    return str(observed(doc, "browser", "engine") or "").lower()


def write_report(line: dict[str, Any]) -> None:
    if REPORT:
        with open(REPORT, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")


pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(not ROOT, reason="LDS_REFERENCE_CAPTURES names no directory of real-device captures"),
    pytest.mark.skipif(not CAPTURE_PAGE.is_file(), reason="the capture page is not built (npm run build)"),
    pytest.mark.skipif(
        not (shutil.which("pulseaudio") and shutil.which("fc-list")), reason="pulseaudio or fontconfig missing"
    ),
]


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """A deployment's settings: the registration probe on, the font library LDS_REFERENCE_FONTS names."""
    s = settings.model_copy(update={"gpu_probe": True})
    if FONTS:
        library = s.data_dir / "fonts"
        library.mkdir(parents=True, exist_ok=True)
        fonts = [f for f in Path(FONTS).iterdir() if f.is_file() and not f.name.startswith(".")]
        assert fonts, f"LDS_REFERENCE_FONTS={FONTS} holds no font"
        for font in fonts:
            if not (library / font.name).exists():
                try:
                    os.link(font, library / font.name)
                except OSError:
                    shutil.copyfile(font, library / font.name)
    return s


@pytest.mark.parametrize("path", captures(), ids=lambda p: p.stem)
async def test_a_session_of_a_real_device_exposes_what_the_device_exposed(path: Path, api, container) -> None:
    doc = doc_of(json.loads(path.read_text()))
    engine = engine_of(doc)
    if engine not in ("blink", "webkit"):
        pytest.skip(f"{engine or 'an unknown'} engine: not an identity LDS runs")
    chromium_or_skip()
    if engine == "webkit":
        webkit_or_fail()
    snap = (await api.post("/device-lab/snapshots", json={"doc": doc})).json()
    assert snap.get("validation_status") not in (None, "INVALID"), snap
    cfg = {"browser": {"follow_exit": False}}  # the device's own zone and languages, not a network exit's
    r = await api.post(
        "/device-lab/profiles",
        json={"name": doc["device"]["name"][:128], "source_snapshot_id": snap["id"], "configuration_settings": cfg},
    )
    assert r.status_code == 201, r.text
    r = await api.post("/device-lab/sessions", json={"profile_id": r.json()["id"]})
    assert r.status_code == 202, r.text
    job = await container.jobs.wait(r.json()["job_id"], timeout=900)
    s = (await api.get(f"/device-lab/sessions/{r.json()['id']}")).json()
    rows = {x["parameter"]: x for x in (s.get("validation_report") or {}).get("rows", [])}
    counts: dict[str, int] = {}
    for x in rows.values():
        counts[x["result"]] = counts.get(x["result"], 0) + 1
    mismatched = {p: {k: x.get(k) for k in ("requested", "observed", "reason")}
                  for p, x in rows.items() if x["result"] == "MISMATCH"}  # fmt: skip
    unexplained = sorted(p for p, x in rows.items() if x["result"] in EXPLAINED[:2] and not x.get("reason"))
    write_report({
        "file": path.name, "device": doc["device"], "collector": doc.get("collector_version"), "engine": engine,
        "job": job.status, "session": s.get("status"), "status_reason": s.get("status_reason"), "counts": counts,
        "mismatched": mismatched, "unexplained": unexplained,
        "rows": {p: {k: x.get(k) for k in ("result", "requested", "observed", "mechanism", "accuracy", "reason")}
                 for p, x in rows.items()},
    })  # fmt: skip
    if s.get("status") == "running":
        await api.post(f"/device-lab/sessions/{s['id']}/stop")
    assert job.status == "succeeded" and s["status"] == "running", (job.error, s["status"], s["status_reason"])
    assert rows, "the session's report has no rows"
    assert not mismatched, mismatched
    assert not unexplained, f"rows without a reason: {unexplained}"
