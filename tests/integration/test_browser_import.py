"""Import portable browser data from the UI and read it back from Chromium."""

import json

import pytest

from tests.conftest import ADMIN, NATIVE_CHROME, chromium_or_skip
from tests.unit.test_browser_import import BOOKMARKS

pytestmark = pytest.mark.chromium


async def test_a_bookmark_import_is_read_by_chromium(api, container, live_server):
    from playwright.async_api import async_playwright, expect

    chromium_or_skip()
    await container.auth.setup(container.setup_token, *ADMIN)
    async with async_playwright() as playwright:
        ui = await playwright.chromium.launch(executable_path=NATIVE_CHROME, headless=True)
        page = await ui.new_page()
        await page.goto(f"http://{live_server}/#/profiles")
        await page.get_by_label("Username").fill(ADMIN[0])
        await page.get_by_label("Password").fill(ADMIN[1])
        await page.get_by_role("button", name="Sign in").click()
        await page.get_by_role("button", name="More ways to add profiles").click()  # the caret of "New profile"
        await page.get_by_role("menuitem", name="Import from browser…").click()
        dialog = page.get_by_role("dialog")
        await dialog.get_by_label("Source browser").select_option("edge")
        await dialog.get_by_label("New profile name").fill("Imported Edge profile")
        await dialog.get_by_label("Bookmarks file").set_input_files(
            {"name": "Bookmarks", "mimeType": "application/json", "buffer": json.dumps(BOOKMARKS).encode()}
        )
        await dialog.get_by_role("button", name="Import profile").click()
        await expect(dialog).not_to_be_visible()
        await ui.close()

        profile = next(p for p in (await api.get("/profiles")).json()["items"] if p["name"] == "Imported Edge profile")
        pid = profile["id"]
        edited = await api.patch(f"/profiles/{pid}", json={"automation": {"cdp_enabled": True}})
        assert edited.status_code == 200, edited.text
        started = await api.post(f"/profiles/{pid}/start", params={"wait": True})
        assert started.json()["status"] == "RUNNING", started.text
        try:
            token = (container.settings.data_dir / "cli-token").read_text().strip()
            endpoint = f"ws://{live_server}/api/v1/profiles/{pid}/cdp?token={token}"
            imported = await playwright.chromium.connect_over_cdp(endpoint)
            bookmark_page = await imported.contexts[0].new_page()
            await bookmark_page.goto("chrome://bookmarks/")
            tree = await bookmark_page.evaluate("() => chrome.bookmarks.getTree()")
            folder = tree[0]["children"][0]["children"][0]
            assert folder["title"] == "Docs folder"
            assert folder["children"][0]["url"] == "https://example.test/docs"
            await imported.close()
        finally:
            await api.post(f"/profiles/{pid}/stop")
