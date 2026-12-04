"""BarcodeDetector.detect() with the device's formats (patch 0061) and Android's chooser-only date
fields (patch 0062) in the LDS Chromium build, through real profiles and no script but the page's own: symbols
drawn on a canvas decode as Chrome on Android and on a Mac report them, and an Android profile's <input type=date> is
Android's, whose showPicker() opens a chooser without ending the renderer. Needs a build installed by
native/chromium/build.sh with patches 0061 and 0062 (LDS_NATIVE_CHROME selects it; written, skipped until
the rebuild); runs as a regular user."""

import json
from typing import Any

import pytest

from lds.runtime import control
from lds.services.consistency import PATCHED
from tests.integration.test_native_platform_media import MANIFEST, PHONE, identity, page, settings, start  # noqa: F401

NEEDED = {"barcode_formats", "barcode_decoder", "api_platform", "android_date_chooser"}
pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(
        not set(MANIFEST.get("features", [])) >= NEEDED, reason=f"no LDS Chromium build with {sorted(NEEDED)}"
    ),
]

# lds/barcode_decoder_unittest.cc's symbols: a QR Code with "LDS 0061" and the UPC-A 123456789012
QR = ["#######...###.#######", "#.....#.#.#.#.#.....#", "#.###.#.#..#..#.###.#", "#.###.#.##....#.###.#",
      "#.###.#.#####.#.###.#", "#.....#.###...#.....#", "#######.#.#.#.#######", "..........#.#........",
      "..#..####..#.#.#####.", "##..#....#####....#.#", "#.###.###..#.##..#...", "#..#...#...#.#..#..##",
      "####.####.###....#.#.", "........#.#........##", "#######.###.#########", "#.....#.#...#.#......",
      "#.###.#..##....#.##.#", "#.###.#..#.#..###....", "#.###.#.##..#...#####", "#.....#..#..###.....#",
      "#######..#...#.#.####"]  # fmt: skip
UPC_A = "#.#..##..#..#..##.####.#.#...##.##...#.#.####.#.#.#...#..#..#...###.#..###..#.##..##.##.##..#.#"
DETECT = """(async () => {
  const draw = (rows) => {  // 4 pixels a module, 10 white modules around
    const c = document.createElement('canvas'), g = c.getContext('2d')
    c.width = (rows[0].length + 20) * 4; c.height = (rows.length + 20) * 4
    g.fillStyle = '#fff'; g.fillRect(0, 0, c.width, c.height); g.fillStyle = '#000'
    rows.forEach((row, y) => [...row].forEach((m, x) => m === '#' && g.fillRect((x + 10) * 4, (y + 10) * 4, 4, 4)))
    return c
  }
  const plain = (found) => found.map((b) => ({ rawValue: b.rawValue, format: b.format,
    corners: b.cornerPoints.map((p) => [p.x, p.y]), box: [b.boundingBox.x, b.boundingBox.y, b.boundingBox.width,
    b.boundingBox.height] }))
  const qr = draw(QR_ROWS), upc = draw(Array(20).fill(UPC_ROW))
  return { qr: plain(await new BarcodeDetector().detect(qr)),
           qr_as_ean: plain(await new BarcodeDetector({ formats: ['ean_13', 'upc_a'] }).detect(qr)),
           upc: plain(await new BarcodeDetector().detect(upc)) }
})()""".replace("QR_ROWS", json.dumps(QR)).replace("UPC_ROW", json.dumps(UPC_A))
DATE = """(() => {
  const i = document.createElement('input'); i.type = 'date'; i.value = '2026-11-22'; document.body.append(i)
  return { display: getComputedStyle(i).display, value: i.value }
})()"""


async def run(sock, expression: str, gesture: bool = False) -> Any:
    return await control.call(sock, "evaluate", {"expression": expression, "timeout": 60, "user_gesture": gesture},
                              timeout=90)  # fmt: skip


@pytest.mark.parametrize("os_name", ["android", "macos"])
async def test_detect_decodes_the_devices_formats_as_its_detector_reports_them(api, container, page, os_name):  # noqa: F811
    env = {**identity(os_name), **(PHONE if os_name == "android" else {})}
    p, sock = await start(api, container, env)
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        seen = await run(sock, DETECT)
        (qr,) = seen["qr"]
        assert (qr["rawValue"], qr["format"]) == ("LDS 0061", "qr_code")
        # clockwise from the symbol's top-left, the box around them (21 modules of 4 pixels at 40, 40)
        assert all(abs(c - w) <= 1.5 for p_, w_ in zip(qr["corners"], [[40, 40], [124, 40], [124, 124], [40, 124]],
                                                       strict=True) for c, w in zip(p_, w_, strict=True)), qr  # fmt: skip
        assert qr["box"][:2] == [40, 40] and 83 <= qr["box"][2] <= 85, qr
        assert seen["qr_as_ean"] == []  # only the formats the page asks for
        (upc,) = seen["upc"]
        # Play services reports UPC-A in 12 digits; Vision has no UPC-A: the same symbol is an EAN-13 there
        want = ("123456789012", "upc_a") if os_name == "android" else ("0123456789012", "ean_13")
        assert (upc["rawValue"], upc["format"]) == want
        report = (await api.post(f"/profiles/{p['id']}/validate")).json()
        assert (report["params"]["barcode_formats"], report["accuracy"]["barcode_formats"]) == (PATCHED, "class")
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})


async def test_an_android_profiles_date_field_is_androids_and_its_picker_opens(api, container, page):  # noqa: F811
    p, sock = await start(api, container, {**identity("android"), **PHONE})
    try:
        assert (await control.call(sock, "navigate", {"url": page}))["ok"]
        # chooser-only (InputMultipleFieldsUI off) with android.css: one inline-flex box, not Linux's inline-block
        assert await run(sock, DATE) == {"display": "inline-flex", "value": "2026-11-22"}
        # Android's dialog is the calendar popup here: it opens, and the renderer answers afterwards
        opened = "(() => { const i = document.querySelector('input'); i.showPicker(); return i.matches(':open') })()"
        assert await run(sock, opened, gesture=True) is True
        assert await run(sock, "document.querySelector('input').value") == "2026-11-22"
    finally:
        await api.post(f"/profiles/{p['id']}/stop", params={"wait": True})
