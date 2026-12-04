"""Web UI smoke test (standalone; drives a running `lds serve` with Playwright).

    .venv/bin/python tests/e2e/ui_smoke.py --base-url http://127.0.0.1:8790/ \
        --setup-token=<token from the setup link> --username admin --password 'long password'

Keep the '=': a URL-safe token may start with '-'. With an already set-up server, omit --setup-token.
The flow: setup or login, dashboard, create a
profile in the editor, start it, live view (frames + navigation), stop, the Privacy tab (an edit and a
template replace keep the noise seed, a new seed, CPU slowdown), export it and import the package as a new profile (dry run first), Camera Studio (a fake-capture test pattern checked in
Chromium at 1280x720; with --v4l2 also a v4l2loopback camera and its live preview, which needs
lds-helper), every section, both themes, delete everything it created. It fails on page errors, CSP
violations and failed asset/API requests.
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import ConsoleMessage, Locator, Page, Response, expect, sync_playwright

SECTIONS = {
    "Dashboard": "Dashboard",
    "Profiles": "Profiles",
    "Network Center": "Network Center",
    "Device Templates": "Device Templates",
    "Device Lab": "My Devices",
    "Android": "Android",
    "Camera Studio": "Camera Studio",
    "Diagnostics": "Diagnostics",
    "Jobs & Events": "Jobs & Events",
    "Settings": "Settings",
}

SEED = re.compile(r"^[0-9a-f]{32}$")

# Device Lab sub-navigation: link -> page heading
DEVICE_LAB = {
    "Device Capture": "Device Capture",
    "My Devices": "My Devices",
    "Benchmarks": "Benchmarks",
    "Configuration Profiles": "Configuration Profiles",
    "Validator": "Configuration Validator",
    "LDS Sessions": "LDS Sessions",
    "Import / Export": "Import / Export",
    "Capabilities": "Capabilities",
}


class Problems:
    def __init__(self) -> None:
        self.items: list[str] = []

    def console(self, msg: ConsoleMessage) -> None:
        text = msg.text
        if "Content Security Policy" in text or "Refused to" in text:
            self.items.append(f"CSP: {text}")
        elif msg.type == "error" and "status of 4" not in text:  # expected 4xx are checked separately
            self.items.append(f"console error: {text}")

    def response(self, resp: Response) -> None:
        # 401 from auth/status-less calls before login and 409 "not running" probes are expected.
        if resp.status >= 500 or (resp.status == 404 and "/assets/" in resp.url):
            self.items.append(f"HTTP {resp.status} {resp.request.method} {resp.url}")


def shot(page: Page, out: Path | None, name: str) -> None:
    if out:
        page.screenshot(path=str(out / f"{name}.png"), full_page=False)


def sign_in(page: Page, args: argparse.Namespace) -> None:
    landing = re.compile("^(Sign in|Create the administrator|Dashboard)$")
    expect(page.get_by_role("heading", name=landing)).to_be_visible(timeout=15_000)
    if "#/setup" in page.url:
        if not args.setup_token:
            sys.exit("server needs setup: pass --setup-token")
        page.get_by_label("Setup token").fill(args.setup_token)
        page.get_by_label("Username").fill(args.username)
        page.get_by_label("Password", exact=True).fill(args.password)
        page.get_by_label("Repeat password").fill(args.password)
        page.get_by_role("button", name="Create and sign in").click()
    elif "#/login" in page.url:
        page.get_by_label("Username").fill(args.username)
        page.get_by_label("Password").fill(args.password)
        page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("heading", name="Dashboard")).to_be_visible(timeout=15_000)
    expect(page.get_by_role("status").filter(has_text="Live")).to_be_visible(timeout=15_000)


def nav(page: Page, section: str) -> None:
    page.get_by_role("navigation", name="Main").get_by_role("link", name=section, exact=True).click()


def row(page: Page, name: str) -> Locator:
    return page.get_by_role("row").filter(has=page.get_by_text(name, exact=True))


def create_profile(page: Page, name: str) -> None:
    nav(page, "Profiles")
    expect(page.get_by_role("heading", name="Profiles")).to_be_visible()
    page.locator("body").press("n")
    dialog = page.get_by_role("dialog")  # "New profile", then "Edit profile — <name>" after saving
    expect(dialog).to_have_accessible_name("New profile")
    dialog.get_by_label("Device template").select_option("desktop-linux")
    dialog.get_by_label("Name").fill(name)
    dialog.get_by_role("tab", name="Device").click()
    dialog.get_by_label("Hardware concurrency (CPU threads)").fill("4")
    dialog.get_by_role("tab", name="Advanced").click()
    dialog.get_by_role("button", name="Create profile").click()
    expect(page.get_by_text(f"Saved {name}")).to_be_visible(timeout=15_000)
    # the editor switches to edit mode and shows the validation report
    expect(dialog.get_by_role("cell", name="hardware_concurrency")).to_be_visible()
    expect(dialog.get_by_text("EMULATED").first).to_be_visible()
    dialog.get_by_role("button", name="Close", exact=True).click()
    expect(row(page, name)).to_be_visible()


def privacy(page: Page, name: str) -> None:
    """Privacy tab: a new profile's protections, a new seed behind a confirmation, and the static CPU slowdown."""
    nav(page, "Profiles")
    row(page, name).get_by_role("button", name=f"Edit {name}").click()
    dialog = page.get_by_role("dialog", name=f"Edit profile — {name}")
    dialog.get_by_role("tab", name="Privacy").click()
    # a new profile has every protection on
    expect(dialog.get_by_label("GPU identity mode")).to_have_value("masked")
    dialog.get_by_role("button", name="Help: GPU identity mode").click()  # the selected mode's text is in its (?)
    expect(dialog.get_by_text("its strings, WebGPU adapter info, WebGL limits")).to_be_visible()  # the bucket, no option
    page.keyboard.press("Escape")  # closes the popover only
    expect(dialog.get_by_label("Noise mode")).to_have_value("profile")
    seed = dialog.get_by_label("Seed", exact=True)
    expect(seed).to_have_value(SEED)  # drawn at create, in every mode
    old = seed.input_value()
    slowdown = dialog.get_by_label("Static CPU slowdown (main thread)")
    slowdown.fill("1.5")
    dialog.get_by_role("tab", name="Browser").click()
    timezone = dialog.get_by_label("Timezone (IANA)")
    timezone.fill("Europe/Berlin")
    save(dialog)
    # the template's environment replaces the timezone, but keeps the Privacy tab and its seed
    dialog.get_by_role("tab", name="General").click()
    dialog.get_by_role("button", name="Replace environment with this template's values").click()
    save(dialog)
    dialog.get_by_role("tab", name="Browser").click()
    expect(timezone).to_have_value("")
    dialog.get_by_role("tab", name="Privacy").click()
    expect(seed).to_have_value(old)  # neither an ordinary edit nor a template replace draws a new seed
    expect(slowdown).to_have_value("1.5")
    dialog.get_by_role("button", name="New seed").click()
    confirm = page.get_by_role("dialog", name="Draw a new noise seed?")
    expect(confirm).to_contain_text("fingerprint will change on every site")  # noise: profile
    confirm.get_by_role("button", name="New seed").click()
    expect(seed).to_have_value("new seed: drawn when you save")
    save(dialog)
    expect(seed).to_have_value(SEED)
    assert seed.input_value() != old, "the seed did not change"
    expect(slowdown).to_have_value("1.5")
    dialog.get_by_role("button", name="Close", exact=True).click()


def save(dialog: Locator) -> None:
    """Save the open profile editor and wait until the saved profile is back."""
    expect(dialog.get_by_text("Unsaved changes")).to_be_visible()
    dialog.get_by_role("button", name="Save", exact=True).click()
    expect(dialog.get_by_text("Unsaved changes")).to_have_count(0, timeout=15_000)


def live_view(page: Page, name: str, base_url: str, out: Path | None) -> None:
    r = row(page, name)
    r.get_by_role("button", name=f"Start {name}").click()
    expect(r.get_by_text("RUNNING")).to_be_visible(timeout=90_000)
    r.get_by_role("button", name=f"Live view of {name}").click()
    expect(page.get_by_text("Connecting to the page…")).to_be_hidden(timeout=30_000)
    canvas = page.get_by_label(re.compile("^Remote page"))
    page.wait_for_function("c => c.width > 0", arg=canvas.element_handle(), timeout=15_000)
    frame = "c => c.toDataURL()"
    before = canvas.evaluate(frame)
    page.locator("#live-url").fill(base_url.rstrip("/") + "/api/v1/health")
    page.get_by_role("button", name="Go").click()
    page.wait_for_function(f"([c, b]) => ({frame})(c) !== b", arg=[canvas.element_handle(), before], timeout=20_000)
    runtime = page.get_by_role("complementary", name="Runtime information")
    expect(runtime.get_by_text("Pages (1)")).to_be_visible(timeout=10_000)
    page.get_by_role("button", name="New tab").click()  # POST profiles/{id}/open, then the stream follows it
    expect(runtime.get_by_text("Pages (2)")).to_be_visible(timeout=20_000)
    expect(page.get_by_text("Connecting to the page…")).to_be_hidden(timeout=30_000)
    canvas.click(position={"x": 20, "y": 20})
    page.keyboard.type("x")  # keyboard forwarding must not throw
    shot(page, out, "live-view")
    page.get_by_role("button", name="Stop").click()
    expect(page.locator('[data-status="STOPPED"]')).to_be_visible(timeout=60_000)


def visit_sections(page: Page, out: Path | None) -> None:
    for link, heading in SECTIONS.items():
        nav(page, link)
        expect(page.get_by_role("heading", name=heading, exact=True)).to_be_visible()
        page.wait_for_timeout(300)
        shot(page, out, "section-" + re.sub(r"\W+", "-", link.lower()))
    nav(page, "Device Lab")
    for link, heading in DEVICE_LAB.items():
        page.get_by_role("navigation", name="Device Lab").get_by_role("link", name=link, exact=True).click()
        expect(page.get_by_role("heading", name=heading, exact=True)).to_be_visible()
        page.wait_for_timeout(300)
        shot(page, out, "device-lab-" + re.sub(r"\W+", "-", link.lower()))


def themes(page: Page, out: Path | None) -> None:
    nav(page, "Settings")
    page.get_by_label("Dark").check()
    expect(page.locator("html")).to_have_class(re.compile(r"\bdark\b"))
    nav(page, "Dashboard")
    page.wait_for_timeout(500)
    shot(page, out, "dashboard-dark")
    page.reload()  # persisted in localStorage
    expect(page.locator("html")).to_have_class(re.compile(r"\bdark\b"))
    nav(page, "Settings")
    page.get_by_label("Light").check()
    expect(page.locator("html")).not_to_have_class(re.compile(r"\bdark\b"))
    nav(page, "Dashboard")
    page.wait_for_timeout(500)
    shot(page, out, "dashboard-light")
    nav(page, "Settings")
    page.get_by_label("System").check()


def export_import(page: Page, name: str, tmp: Path) -> None:
    nav(page, "Profiles")
    row(page, name).get_by_role("button", name=f"More actions for {name}").click()
    page.get_by_role("menuitem", name="Export…").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Export", exact=True).click()
    with page.expect_download() as dl:
        dialog.get_by_role("link", name="Download .ldsprofile").click()
    package = tmp / dl.value.suggested_filename
    dl.value.save_as(package)
    dialog.get_by_role("button", name="Close", exact=True).click()
    page.get_by_role("button", name="More ways to add profiles").click()  # the caret of "New profile"
    page.get_by_role("menuitem", name="Import package…").click()
    dialog.get_by_label("Package file (.ldsprofile)").set_input_files(str(package))
    dialog.get_by_role("button", name="Preview (dry run)").click()
    expect(dialog.get_by_role("status", name="Import preview")).to_contain_text(name)
    dialog.get_by_role("button", name="Import (new)").click()
    expect(dialog).to_have_count(0, timeout=30_000)
    expect(row(page, name)).to_have_count(1, timeout=15_000)  # the original ...
    expect(row(page, f"{name} (imported)")).to_have_count(1, timeout=15_000)  # ... and the renamed copy


def camera_studio(page: Page, prefix: str, v4l2: bool, out: Path | None) -> None:
    nav(page, "Camera Studio")
    expect(page.get_by_role("heading", name="Camera Studio", exact=True)).to_be_visible()
    cameras = [("chromium_fake_capture", f"{prefix}-fake", "ready")]
    if v4l2:
        cameras.append(("v4l2loopback", f"{prefix}-v4l2", "running"))
    for backend, cam, started in cameras:
        page.get_by_role("button", name="New camera").click()
        dialog = page.get_by_role("dialog")
        dialog.get_by_label("Internal name (LDS only)").fill(cam)
        dialog.get_by_label("Backend").select_option(backend)
        if backend == "v4l2loopback":
            dialog.get_by_label("OS device name (registered in the OS)").fill("LDS Smoke Cam")
        dialog.get_by_label("Kind").select_option("test_pattern")
        dialog.get_by_role("button", name="1280×720").click()
        dialog.get_by_role("button", name="Create camera").click()
        expect(dialog).to_have_count(0)
        r = row(page, cam)
        r.get_by_role("button", name=f"Start {cam}").click()
        expect(r.locator(f'[data-status="{started}"]')).to_be_visible(timeout=30_000)
        panel = page.get_by_role("complementary", name=f"Camera {cam}")
        if backend == "v4l2loopback":
            preview = panel.get_by_role("img", name=f"Live preview of {cam}")
            page.wait_for_function("i => i.naturalWidth > 0", arg=preview.element_handle(), timeout=15_000)
        panel.get_by_role("button", name="Check in Chromium").click()
        # requested and observed resolution side by side, both 1280x720
        expect(panel.get_by_role("cell", name="1280×720", exact=True)).to_have_count(2, timeout=60_000)
        if backend == "v4l2loopback":
            expect(panel.get_by_role("cell", name="LDS Smoke Cam", exact=True).first).to_be_visible()
        shot(page, out, f"camera-{backend}")
        panel.get_by_role("button", name=f"Delete {cam}").click()
        page.get_by_role("dialog").get_by_role("button", name="Delete").click()
        expect(r).to_have_count(0, timeout=15_000)


def delete_profiles(page: Page, name: str) -> None:
    nav(page, "Profiles")
    rows = row(page, name)
    expect(rows.first).to_be_visible()  # the list may still be loading (count() does not wait)
    for i in range(rows.count()):
        rows.nth(i).get_by_role("checkbox").check()
    page.get_by_role("toolbar", name="Bulk actions").get_by_role("button", name="Delete").click()
    page.get_by_role("dialog").get_by_role("button", name="Delete").click()
    expect(rows).to_have_count(0, timeout=30_000)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--base-url", required=True, help="where the UI is served, e.g. http://127.0.0.1:8790/")
    p.add_argument("--setup-token", help="first-run setup token (omit when the admin exists)")
    p.add_argument("--username", default="admin")
    p.add_argument("--password", required=True)
    p.add_argument("--screenshots", type=Path, help="directory for screenshots")
    p.add_argument("--no-runtime", action="store_true", help="skip starting a browser profile")
    p.add_argument("--v4l2", action="store_true", help="also test a v4l2loopback camera (needs lds-helper)")
    args = p.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    problems = Problems()
    name = f"ui-smoke-{int(time.time())}"
    with sync_playwright() as pw, tempfile.TemporaryDirectory() as tmp:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.on("console", problems.console)
        page.on("pageerror", lambda e: problems.items.append(f"page error: {e}"))
        page.on("response", problems.response)
        try:
            page.goto(args.base_url)
            sign_in(page, args)
            shot(page, args.screenshots, "dashboard")
            create_profile(page, name)
            if not args.no_runtime:
                live_view(page, name, args.base_url, args.screenshots)
            privacy(page, name)
            export_import(page, name, Path(tmp))
            camera_studio(page, name, args.v4l2, args.screenshots)
            visit_sections(page, args.screenshots)
            themes(page, args.screenshots)
            delete_profiles(page, name)
            delete_profiles(page, f"{name} (imported)")
        except Exception:
            shot(page, args.screenshots, "failure")
            raise
        finally:
            browser.close()
    for item in problems.items:
        print("PROBLEM", item)
    print("ui smoke:", "FAILED" if problems.items else "OK")
    return 1 if problems.items else 0


if __name__ == "__main__":
    sys.exit(main())
