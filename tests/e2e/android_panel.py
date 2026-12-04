"""Android panel check on a booted device (standalone; drives a running `lds serve` with Playwright).

    .venv/bin/python tests/e2e/android_panel.py --base-url http://127.0.0.1:8790/ --password '<admin password>' \
        --device <device name> --apk <path to an APK> [--screenshots DIR]

The device must be running (Start it first). The flow: the Android page, the panel of that device, the live
screen (first frame, a tap, a hardware key), a screenshot and a 10 s WebM recording download, every console form on
the Controls tab (each must toast "applied"), the Snapshots tab, the APK install through the file chooser, launch,
clear data and uninstall, and Logcat. It fails on page errors, CSP violations and failed asset/API requests.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright
from ui_smoke import Problems, nav, shot, sign_in

SLOW = 120_000  # an APK install or a recording can take a while


def controls(page: Page) -> None:
    page.get_by_role("tab", name="Controls").click()
    for button, toast in (
        ("Set location", "Location"),
        ("Set sensor", "Sensor"),
        ("Set battery", "Battery"),
        ("Apply shaping", "Network shaping"),
        ("Send simulated SMS", "Simulated SMS"),
        ("Simulate", "Simulated call"),
    ):
        page.get_by_role("button", name=button, exact=True).click()
        expect(page.get_by_text(f"{toast} applied").last).to_be_visible(timeout=30_000)
    # hang up the simulated call again (after the first toast is gone, so the check sees the new one)
    expect(page.get_by_text("Simulated call applied")).to_have_count(0, timeout=15_000)
    page.get_by_label("Action").select_option("cancel")
    page.get_by_role("button", name="Simulate", exact=True).click()
    expect(page.get_by_text("Simulated call applied").last).to_be_visible(timeout=30_000)


def apps(page: Page, apk: Path, package: str) -> None:
    page.get_by_role("tab", name="Apps").click()
    page.get_by_label("APK file").set_input_files(str(apk))
    expect(page.get_by_text(f"Install {apk.name}", exact=True)).to_be_visible(timeout=SLOW)  # not "… failed"
    row = page.get_by_role("row").filter(has=page.get_by_text(package, exact=True))
    expect(row).to_be_visible(timeout=30_000)
    row.get_by_role("button", name="Launch").click()
    expect(page.get_by_text(f"Launch {package}", exact=True)).to_be_visible(timeout=SLOW)
    row.get_by_role("button", name="Clear data").click()
    page.get_by_role("dialog").get_by_role("button", name="Clear data").click()
    expect(page.get_by_text(f"Clear data of {package}", exact=True)).to_be_visible(timeout=SLOW)
    row.get_by_role("button", name="Uninstall").click()
    page.get_by_role("dialog").get_by_role("button", name="Uninstall").click()
    expect(page.get_by_text(f"Uninstall {package}", exact=True)).to_be_visible(timeout=SLOW)
    expect(row).to_have_count(0, timeout=30_000)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--base-url", required=True)
    p.add_argument("--username", default="admin")
    p.add_argument("--password", required=True)
    p.add_argument("--setup-token")
    p.add_argument("--device", required=True, help="name of a running Android device")
    p.add_argument("--apk", type=Path, required=True)
    p.add_argument("--package", default="net.lds.probe")
    p.add_argument("--screenshots", type=Path)
    args = p.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    problems = Problems()
    with sync_playwright() as pw, tempfile.TemporaryDirectory() as tmp:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
        page.on("console", problems.console)
        page.on("pageerror", lambda e: problems.items.append(f"page error: {e}"))
        page.on("response", problems.response)
        try:
            page.goto(args.base_url)
            sign_in(page, args)
            nav(page, "Android")
            expect(page.get_by_role("heading", name="Android", exact=True)).to_be_visible()
            page.get_by_role("button", name=args.device, exact=True).click()
            panel = page.get_by_role("region", name=f"Device {args.device}")
            expect(panel.get_by_role("tab", name="Screen")).to_be_visible(timeout=10_000)

            t0 = time.monotonic()
            screen = panel.get_by_label("Android screen", exact=False)
            expect(screen.get_by_text("Waiting for the first frame…")).to_be_hidden(timeout=SLOW)
            print(f"first frame after {time.monotonic() - t0:.1f}s", flush=True)
            img = screen.locator("img")
            box = img.bounding_box()
            assert box, "no screen image"
            img.click(position={"x": box["width"] / 2, "y": box["height"] / 2})
            panel.get_by_role("button", name="Home", exact=True).click()
            shot(page, args.screenshots, "android-screen")
            with page.expect_download(timeout=SLOW) as dl:
                panel.get_by_role("button", name="Screenshot").click()
            png = Path(tmp) / "shot.png"
            dl.value.save_as(png)
            assert png.read_bytes().startswith(b"\x89PNG"), "screenshot is not a PNG"
            with page.expect_download(timeout=SLOW) as dl:
                panel.get_by_role("button", name="Record 10 s").click()
            webm = Path(tmp) / "rec.webm"
            dl.value.save_as(webm)
            assert webm.read_bytes().startswith(b"\x1a\x45\xdf\xa3"), "recording is not a WebM"
            print(f"recording {webm.stat().st_size} bytes", flush=True)

            controls(page)
            shot(page, args.screenshots, "android-controls")

            page.get_by_role("tab", name="Snapshots").click()
            save_snapshot = page.get_by_role("button", name="Save snapshot")
            if panel.get_by_text("Saving and loading snapshots requires hardware acceleration.").is_visible():
                expect(save_snapshot).to_be_disabled()
            else:
                expect(save_snapshot).to_be_enabled()
            shot(page, args.screenshots, "android-snapshots")

            apps(page, args.apk, args.package)
            shot(page, args.screenshots, "android-apps")

            page.get_by_role("tab", name="Logcat").click()
            expect(page.locator("pre").filter(has_text="ActivityManager")).to_be_visible(timeout=30_000)
            shot(page, args.screenshots, "android-logcat")
        except Exception:
            shot(page, args.screenshots, "android-failure")
            raise
        finally:
            browser.close()
    for item in problems.items:
        print("PROBLEM", item)
    print("android panel:", "FAILED" if problems.items else "OK")
    return 1 if problems.items else 0


if __name__ == "__main__":
    sys.exit(main())
