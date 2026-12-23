"""A requested family uses real fallback glyphs after saving and starting its Chromium profile."""

import base64
import json
from pathlib import Path

import pytest

from tests.conftest import ADMIN, NATIVE_CHROME, chromium_or_skip, lds_build_json

SANS = Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")

pytestmark = pytest.mark.chromium


@pytest.mark.parametrize("automatic", [False, True], ids=["manual", "automatic"])
async def test_a_missing_family_uses_the_selected_font_for_rendering(api, container, live_server, automatic):
    from playwright.async_api import async_playwright, expect

    chromium_or_skip()
    # the system's file (fonts-liberation), else the test font library's (Windows and macOS: tests/conftest.py)
    sans = next((f for f in (SANS, container.settings.data_dir / "fonts" / SANS.name) if f.is_file()), SANS)
    available = (await api.get("/profiles/font-presets")).json()["available"]
    if not {"Liberation Sans", "Liberation Mono"} <= set(available):
        pytest.skip("needs fonts-liberation")
    wanted = "Arial" if automatic else "LDS QA Body Family"
    if automatic and wanted in available:
        pytest.skip("the automatic test needs Arial to be absent")
    await container.auth.setup(container.setup_token, *ADMIN)
    origin = f"http://{live_server}"
    async with async_playwright() as playwright:
        ui = await playwright.chromium.launch(executable_path=NATIVE_CHROME, headless=True)
        page = await ui.new_page()
        await page.goto(f"{origin}/#/profiles")
        await page.get_by_label("Username").fill(ADMIN[0])
        await page.get_by_label("Password").fill(ADMIN[1])
        await page.get_by_role("button", name="Sign in").click()
        await page.get_by_role("button", name="New profile").click()
        dialog = page.get_by_role("dialog")
        await dialog.get_by_label("Name", exact=True).fill("Font QA")
        await dialog.get_by_role("tab", name="Fonts").click()
        await dialog.get_by_role("checkbox", name="Restrict fonts to a set").check()
        auto = dialog.get_by_role("checkbox", name="Choose compatible substitutions automatically")
        await expect(auto).to_be_checked()
        if automatic:
            await dialog.get_by_label("Families", exact=True).fill(f"Liberation Mono\n{wanted}")
            await expect(dialog.get_by_text(f"{wanted} → Liberation Sans")).to_be_visible()
        else:
            await dialog.get_by_label("Families", exact=True).fill("Liberation Mono")
            await dialog.get_by_label("Requested family").fill(wanted)
            await dialog.get_by_label("Render with").select_option("Liberation Sans")
            await dialog.get_by_role("button", name="Set substitution").click()
            await expect(dialog.get_by_text(f"{wanted} → Liberation Sans")).to_be_visible()
            await dialog.get_by_role("button", name=f"Remove substitution for {wanted}").click()
            # without the manual substitution, an unknown Latin family has no stand-in of its kind in this set
            await expect(dialog.get_by_text("1 of 2 families need a font")).to_be_visible()
            await dialog.get_by_label("Requested family").fill(wanted.lower())
            await dialog.get_by_label("Render with").select_option("Liberation Sans")
            await dialog.get_by_role("button", name="Set substitution").click()
            await expect(dialog.get_by_text("Every configured family has a font or a substitution.")).to_be_visible()
        await dialog.get_by_role("button", name="Create profile").click()
        await expect(page.get_by_text("Saved Font QA")).to_be_visible()
        await ui.close()

        profile = next(p for p in (await api.get("/profiles")).json()["items"] if p["name"] == "Font QA")
        pid = profile["id"]
        fonts = profile["environment"]["fonts"]
        assert fonts["families"] == ["Liberation Mono", wanted]
        assert fonts["aliases"] == ({} if automatic else {wanted: "Liberation Sans"})
        assert fonts["auto_substitute"] is True
        body = {"automation": {"cdp_enabled": True}}
        if automatic:
            body["environment"] = {**profile["environment"], "font_platform": "mac"}  # Chromium's stock metric gate off
        edited = await api.patch(f"/profiles/{pid}", json=body)
        assert edited.status_code == 200, edited.text
        started = await api.post(f"/profiles/{pid}/start", params={"wait": True})
        assert started.json()["status"] == "RUNNING", started.text
        try:
            runtime = (await api.get(f"/profiles/{pid}/runtime")).json()
            assert runtime["font_substitutions"] == ({wanted: "Liberation Sans"} if automatic else {})
            if automatic:
                response = await api.post(f"/profiles/{pid}/diagnostics")
                assert response.status_code == 200, response.text
                report = response.json()
                analysis = report["analysis"]
                assert analysis["font_substitutions"] == {wanted: "Liberation Sans"}
                assert analysis["checks"]["fonts"]["result"] == "match", analysis["checks"]["fonts"]
                assert report["noise"]["key"][3]["aliases"][wanted] == "Liberation Sans"
            token = (container.settings.data_dir / "cli-token").read_text().strip()
            browser = await playwright.chromium.connect_over_cdp(
                f"ws://{live_server}/api/v1/profiles/{pid}/cdp?token={token}"
            )
            context = browser.contexts[0]
            await context.grant_permissions(["local-fonts"], origin=origin)
            page = await context.new_page()
            await page.goto(f"{origin}/api/v1/health")
            observed = await page.evaluate("""async ([wanted, sans]) => {
                const canvas = document.createElement('canvas');
                const ctx = canvas.getContext('2d', {willReadFrequently: true});
                const measure = (family) => {
                    ctx.clearRect(0, 0, canvas.width, canvas.height);
                    ctx.font = `24px "${family}", "Liberation Mono"`;
                    const text = 'Wide WWW, thin iii';
                    ctx.fillText(text, 2, 28);
                    const bytes = ctx.getImageData(0, 0, canvas.width, 48).data;
                    const hash = bytes.reduce((h, value) => Math.imul(h ^ value, 16777619), 2166136261);
                    return [ctx.measureText(text).width, hash];
                };
                // the substitute's own file: by its name it is absent (emulation.fontconfig_hidden)
                const bytes = Uint8Array.from(atob(sans), (c) => c.charCodeAt(0));
                document.fonts.add(await new FontFace('LDS QA Reference', bytes.buffer).load());
                return {
                    substituted: measure(wanted),
                    replacement: measure('LDS QA Reference'),
                    unconfigured: measure('LDS QA Missing Other Family'),
                    nextFamily: measure('Liberation Mono'),
                    families: (await window.queryLocalFonts()).map(font => font.family),
                };
            }""", [wanted, base64.b64encode(sans.read_bytes()).decode()])
            assert observed["substituted"] == observed["replacement"]
            assert observed["unconfigured"] == observed["nextFamily"]
            assert observed["substituted"] != observed["nextFamily"]
            features = json.loads(lds_build_json(NATIVE_CHROME).read_text())["features"]
            listed = "Liberation Sans" in observed["families"]  # a substitute of the profile's, not one of its families
            assert listed != ("hidden_substitutes_listed" in features) and wanted not in observed["families"]
            await browser.close()
        finally:
            await api.post(f"/profiles/{pid}/stop", params={"wait": True})


async def test_an_unlisted_family_is_usable_by_name_but_not_listed(api, container, live_server):
    """Patch 0197: a device's own list leaves out names that work in a page (a Mac's: Courier, Times)."""
    from playwright.async_api import async_playwright

    chromium_or_skip()
    features = json.loads(lds_build_json(NATIVE_CHROME).read_text())["features"]
    if "fonts_unlisted" not in features:
        pytest.skip("needs a build with fonts_unlisted")
    available = (await api.get("/profiles/font-presets")).json()["available"]
    if not {"Liberation Sans", "Liberation Mono"} <= set(available):
        pytest.skip("needs fonts-liberation")
    fonts = {"families": ["Liberation Sans", "Liberation Mono"], "unlisted": ["Liberation Mono"]}
    created = await api.post(
        "/profiles",
        json={"name": "Unlisted", "environment": {"fonts": fonts}, "automation": {"cdp_enabled": True}},
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    started = await api.post(f"/profiles/{pid}/start", params={"wait": True})
    assert started.json()["status"] == "RUNNING", started.text
    origin = f"http://{live_server}"
    try:
        token = (container.settings.data_dir / "cli-token").read_text().strip()
        async with async_playwright() as playwright:
            browser = await playwright.chromium.connect_over_cdp(
                f"ws://{live_server}/api/v1/profiles/{pid}/cdp?token={token}"
            )
            context = browser.contexts[0]
            await context.grant_permissions(["local-fonts"], origin=origin)
            page = await context.new_page()
            await page.goto(f"{origin}/api/v1/health")
            seen = await page.evaluate("""async () => {
                const ctx = document.createElement('canvas').getContext('2d');
                const width = (font) => { ctx.font = '24px ' + font; return ctx.measureText('Wide WWW, thin iii').width };
                const local = new FontFace('By Local', 'local("Liberation Mono")');
                document.fonts.add(await local.load());
                return {
                    listed: [...new Set((await queryLocalFonts()).map((f) => f.family))],
                    sans: width('"Liberation Sans"'), mono: width('"Liberation Mono", "Liberation Sans"'),
                    local: width('"By Local", "Liberation Sans"'),
                };
            }""")
            await browser.close()
        assert seen["listed"] == ["Liberation Sans"]
        assert seen["mono"] == seen["local"] != seen["sans"]
    finally:
        await api.post(f"/profiles/{pid}/stop", params={"wait": True})
