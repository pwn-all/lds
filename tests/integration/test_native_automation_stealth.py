"""Patch 0063 in the LDS Chromium build (these tests skip until a build's lds-build.json lists automation_stealth):
a profile under automation in stealth mode, driven by Playwright over the
LDS relay, against the same profile without the mode.

Each probe is page code that plants a trap the V8 inspector springs only for a client with Runtime enabled (Playwright
enables it on every page) and counts how often it fired, synchronously, as a detector would: stock, every probe fires
(so each one really sees the client); in stealth mode none fires more than with no client at all (NO_CLIENT),
navigator.webdriver is false, and Playwright still evaluates, calls an exposed function, reaches a frame, clicks and
types, and gets a page error with its stack.

Needs a build installed by native/chromium/build.sh (LDS_NATIVE_CHROME selects it); runs as a regular user."""

import asyncio

import pytest

from tests.integration.test_device_mechanisms_browser import diagnostics
from tests.integration.test_native_device_surfaces import MANIFEST, NATIVE

pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(
        "automation_stealth" not in MANIFEST.get("features", []),
        reason="no LDS Chromium build with automation_stealth (patch 0063 is not built yet)",
    ),
]

# a getter on the error's prototype chain: only the inspector reads an error that is not console's first argument
PROTO = "Object.create(Error.prototype, { name: { get() { hit++; return 'Error' } } })"
PROBES = {
    "error_prototype_getter": f"const e = new Error('x'); Object.setPrototypeOf(e, {PROTO}); console.debug('lds', e)",
    "error_prototype_proxy": "const e = new Error('x'); Object.setPrototypeOf(e, new Proxy(Error.prototype, "
    "{ get(t, k, r) { hit++; return Reflect.get(t, k, r) } })); console.debug('lds', e)",
    # V8's own stack getter formats the stack lazily through the page's Error.prepareStackTrace
    "prepare_stack_trace": "const saved = Error.prepareStackTrace; Error.prepareStackTrace = () => { hit++; return '' }; "
    "console.debug('lds', new Error('x')); Error.prepareStackTrace = saved",
    # a built-in getter in the preview (RegExp.prototype.flags) reads the regexp's own accessor
    "builtin_getter": "const re = /x/; Object.defineProperty(re, 'global', { get() { hit++; return false } }); "
    "console.debug('lds', re)",
    "collection_length": "const l = document.querySelectorAll('body'); "
    "Object.defineProperty(l, 'length', { get() { hit++; return 1 } }); console.debug('lds', l)",
    "table_columns": "const c = ['a']; Object.defineProperty(c, 0, { get() { hit++; return 'a' } }); "
    "console.table([{ a: 1 }], c)",
}
# What the probes count with no client at all (measured on Chromium 158: a page that reports by
# fetch, no DevTools): V8 writes every console call's text (V8ConsoleMessage::createForConsoleAPI) with or without a
# client, which runs Error's and RegExp's toString (name, message, flags) and reads console.table's columns. Stealth
# mode is this, not zero; a client without it springs more.
NO_CLIENT = {"error_prototype_getter": 1, "error_prototype_proxy": 3, "prepare_stack_trace": 0, "builtin_getter": 1,
             "collection_length": 0, "table_columns": 1, "exception": 0}  # fmt: skip
# an uncaught error (not handled: Blink reports only those) goes to the client as Runtime.exceptionThrown
THROWN = f"""new Promise((done) => {{ let hit = 0; setTimeout(() => {{ const e = new Error('x');
  Object.setPrototypeOf(e, {PROTO}); setTimeout(() => done(hit), 200); throw e }}) }})"""
PAGE = """<input id="t"><button id="b" onclick="window.clicked = true">b</button>
<iframe srcdoc="<p id=f>frame</p>"></iframe>"""


@pytest.fixture
def settings(settings):
    settings.chromium_path = NATIVE
    return settings


@pytest.mark.parametrize("stealth", [False, True])
async def test_the_page_sees_the_client_only_without_stealth(api, container, live_server, lab, stealth):
    from playwright.async_api import async_playwright

    await lab.start_ip_echo()
    url = "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])
    body = {"name": "stealth", "automation": {"cdp_enabled": True, "stealth": stealth}}
    p = (await api.post("/profiles", json=body)).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING", p
    rt = (await api.get(f"/profiles/{p['id']}/runtime")).json()
    assert rt["cdp_relay"] is True and rt["automation_stealth"] is stealth
    token = (container.settings.data_dir / "cli-token").read_text().strip()
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(f"ws://{live_server}/api/v1/profiles/{p['id']}/cdp?token={token}")
        page = await browser.contexts[0].new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(e))  # Playwright cannot wrap a bound builtin
        await page.goto(url)
        hits = {name: await page.evaluate(f"(() => {{ let hit = 0; {probe}; return hit }})()")
                for name, probe in PROBES.items()}  # fmt: skip
        hits["exception"] = await page.evaluate(THROWN)
        webdriver = await page.evaluate("navigator.webdriver")
        if stealth:  # what a page sees with nothing attached
            assert hits == NO_CLIENT and webdriver is False, (hits, webdriver)
        else:  # each probe sees a client with Runtime enabled: none would be a test of nothing
            assert all(hits[k] > NO_CLIENT[k] for k in hits) and webdriver is True, (hits, webdriver)
        # the automation itself works: evaluate, an exposed function (Runtime.addBinding), frames, input
        await page.expose_function("ldsAdd", lambda a, b: a + b)
        assert await page.evaluate("ldsAdd(2, 3)") == 5
        await page.set_content(PAGE)
        frame = next(f for f in page.frames if f != page.main_frame)
        assert await frame.inner_text("#f") == "frame"
        await page.click("#b")
        await page.fill("#t", "typed")
        await page.keyboard.type("!")
        assert await page.evaluate("[window.clicked, document.querySelector('#t').value]") == [True, "typed!"]
        # a page error keeps its stack: in stealth mode the frames V8 captured, not the page's stack getter
        await page.evaluate("setTimeout(function ldsThrower() { throw new Error('boom') })")
        for _ in range(50):
            if any(e.message == "boom" for e in errors):
                break
            await asyncio.sleep(0.1)
        boom = next(e for e in errors if e.message == "boom")
        assert "ldsThrower" in (boom.stack or ""), boom.stack
        await browser.close()
    checks = (await diagnostics(api, p["id"]))["analysis"]["checks"]
    assert (checks["webdriver"]["observed"], checks["webdriver"]["result"]) == (not stealth, "match"), checks
    assert checks["automation_stealth"]["result"] == ("match" if stealth else "not_configured")
    issues = {i["code"]: i["message"] for i in (await api.get(f"/profiles/{p['id']}")).json()["validation"]["issues"]}
    assert ("stealth mode" in issues["automation_webdriver"]) is stealth
    starts = [e.details for e in await container.audit.list(100, None) if e.action == "profile.start"]
    assert ({"automation_stealth": True} in starts) is stealth, starts
