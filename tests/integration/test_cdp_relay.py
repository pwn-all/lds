"""Playwright attaches to a running profile through the authenticated LDS relay, which the runtime host multiplexes
over its own DevTools pipe: Chromium opens no debugging port another local user could reach."""

import base64
import hashlib
import json

import psutil
import pytest

from lds.runtime import control
from tests.conftest import chromium_or_skip

pytestmark = pytest.mark.chromium


def listening(browser_pid: int) -> list[str]:
    """TCP listeners of the profile's whole Chromium process tree."""
    browser = psutil.Process(browser_pid)
    procs = [browser, *browser.children(recursive=True)]
    return [f"{p.pid} {c.laddr}" for p in procs for c in p.net_connections("tcp") if c.status == psutil.CONN_LISTEN]


@pytest.mark.parametrize("ephemeral", [False, True])
async def test_playwright_connect_over_cdp_through_relay(api, container, live_server, lab, ephemeral):
    chromium_or_skip()
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import async_playwright

    await lab.start_ip_echo()
    url = "http://{}:{}/".format(*lab.endpoints["http_ip_echo"])
    p = (
        await api.post(
            "/profiles",
            json={
                "name": "automated",
                "automation": {"cdp_enabled": True},
                "environment": {"timezone": "Asia/Kolkata"},
                "storage": {"ephemeral": ephemeral},
            },
        )
    ).json()
    assert (await api.post(f"/profiles/{p['id']}/start", params={"wait": True})).json()["status"] == "RUNNING"
    rt = (await api.get(f"/profiles/{p['id']}/runtime")).json()
    assert rt["cdp_relay"] is True and "cdp_port" not in rt
    assert listening(rt["browser_pid"]) == []  # no debugging port on this machine's loopback
    token = (container.settings.data_dir / "cli-token").read_text().strip()
    async with async_playwright() as pw:
        with pytest.raises(PlaywrightError):  # no token, no browser
            await pw.chromium.connect_over_cdp(f"ws://{live_server}/api/v1/profiles/{p['id']}/cdp", timeout=5000)
        endpoint = f"ws://{live_server}/api/v1/profiles/{p['id']}/cdp?token={token}"
        browser = await pw.chromium.connect_over_cdp(endpoint)
        second = await pw.chromium.connect_over_cdp(endpoint)  # two clients share the pipe, each its own sessions
        ctx = browser.contexts[0]
        page = await ctx.new_page()
        await page.goto(url)
        assert await page.evaluate("document.body.innerText") == "127.0.0.1"
        # pages opened by automation get the profile environment too (the runtime supervisor attaches)
        tz = await page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone")
        assert tz in {"Asia/Kolkata", "Asia/Calcutta"}  # ICU reports the canonical legacy id
        assert url in [x.url for x in second.contexts[0].pages]  # the other client sees the page too
        await page.close()
        await second.close()
        await browser.close()  # closes the CDP connection, not the profile's browser
    sock = container.browsers.socket_path(p["id"])
    target = (await control.call(sock, "open_url", {"url": url}))["target_id"]  # LDS's own control still works
    assert await control.call(sock, "evaluate", {"target_id": target, "expression": "1 + 1"}) == 2
    rt = (await api.get(f"/profiles/{p['id']}/runtime")).json()
    assert rt["state"] == "running" and listening(rt["browser_pid"]) == []
    if ephemeral:
        return
    plain = (await api.post("/profiles", json={"name": "not automated"})).json()
    await api.post(f"/profiles/{plain['id']}/start", params={"wait": True})
    assert (await api.get(f"/profiles/{plain['id']}/runtime")).json()["cdp_relay"] is False
    async with async_playwright() as pw:
        with pytest.raises(PlaywrightError):  # automation off: the relay refuses
            await pw.chromium.connect_over_cdp(
                f"ws://{live_server}/api/v1/profiles/{plain['id']}/cdp?token={token}", timeout=5000
            )


async def test_local_passkey_registration_and_sign_in_via_profile_relay(api, container, live_server, lab):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from playwright.async_api import async_playwright

    chromium_or_skip()
    await lab.start_ip_echo()
    url = f"http://localhost:{lab.endpoints['http_ip_echo'][1]}/"
    created = await api.post("/profiles", json={
        "name": "Passkey QA", "automation": {"cdp_enabled": True}, "storage": {"ephemeral": True},
    })
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    started = await api.post(f"/profiles/{pid}/start", params={"wait": True})
    assert started.json()["status"] == "RUNNING", started.text
    token = (container.settings.data_dir / "cli-token").read_text().strip()
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.connect_over_cdp(
                f"ws://{live_server}/api/v1/profiles/{pid}/cdp?token={token}"
            )
            context = browser.contexts[0]
            page = await context.new_page()
            await page.goto(url)
            assert page.url == url
            cdp = await context.new_cdp_session(page)
            await cdp.send("WebAuthn.enable")
            await cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
                "protocol": "ctap2", "transport": "internal", "hasResidentKey": True,
                "hasUserVerification": True, "isUserVerified": True,
            }})
            try:
                result = await page.evaluate("""async () => {
                    const credential = await navigator.credentials.create({publicKey: {
                        challenge: crypto.getRandomValues(new Uint8Array(32)),
                        rp: {name: 'Local Passkey QA', id: location.hostname},
                        user: {id: new Uint8Array([42]), name: 'qa', displayName: 'QA'},
                        pubKeyCredParams: [{type: 'public-key', alg: -7}],
                        authenticatorSelection: {residentKey: 'required', userVerification: 'required'},
                        timeout: 5000,
                    }});
                    const challenge = crypto.getRandomValues(new Uint8Array(32));
                    const signed = await navigator.credentials.get({publicKey: {
                        challenge, userVerification: 'required', timeout: 5000,
                    }});
                    const bytes = (buffer) => Array.from(new Uint8Array(buffer));
                    return {
                        id: credential.id, signedId: signed.id,
                        key: bytes(credential.response.getPublicKey()),
                        signature: bytes(signed.response.signature),
                        authenticatorData: bytes(signed.response.authenticatorData),
                        clientData: bytes(signed.response.clientDataJSON),
                        challenge: bytes(challenge),
                    };
                }""")
            finally:
                await cdp.send("WebAuthn.disable")
                await cdp.detach()
                await browser.close()
    finally:
        await api.post(f"/profiles/{pid}/stop", params={"wait": True})

    assert result["signedId"] == result["id"]
    client_data = bytes(result["clientData"])
    challenge = base64.urlsafe_b64encode(bytes(result["challenge"])).rstrip(b"=").decode("ascii")
    parsed = json.loads(client_data)
    fields = {
        "type": "webauthn.get", "challenge": challenge, "origin": url.rstrip("/"), "crossOrigin": False,
    }
    assert {field: parsed[field] for field in fields} == fields
    authenticator_data = bytes(result["authenticatorData"])
    assert authenticator_data[:32] == hashlib.sha256(b"localhost").digest()
    assert authenticator_data[32] & 0x05 == 0x05  # presence and verification in the local test
    key = serialization.load_der_public_key(bytes(result["key"]))
    assert isinstance(key, ec.EllipticCurvePublicKey)
    key.verify(bytes(result["signature"]), authenticator_data + hashlib.sha256(client_data).digest(),
               ec.ECDSA(hashes.SHA256()))
