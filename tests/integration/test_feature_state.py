"""The unbranded LDS build applies Chromium's field-trial testing config (fieldtrial_testing_config.json: about 1000
studies, many with web-visible features no Chrome stable has) unless it is told not to. Every LDS Chromium profile
launches with the stock --disable-field-trial-config: chrome://version names no testing-config study, and the page
surface the testing config removes on this build (fenced frames, XSLTProcessor, Topics, Attribution Reporting) is
there as the build's defaults have it: XSLT until Chromium 158, which turned it off by default (its json5
status is no longer "stable"; Chrome 158 has no XSLTProcessor either), Topics and Attribution Reporting until Chromium
159, which has neither (Google Chrome 159 neither). Runs on any LDS build (a stock switch); a regular user (sandbox)."""

from __future__ import annotations

import asyncio
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lds.runtime import control
from tests.conftest import NATIVE_CHROME, chromium_or_skip, lds_build_json

pytestmark = pytest.mark.chromium

# Studies Chromium creates itself without a seed (UKM's sampling) and the one LDS forces (ip_family ipv4)
# LDS's own; and MetricsAndCrashSampling, the fallback sampling trial Chromium creates in code on Windows and Android
# (chrome_browser_sampling_trials.cc: no feature, not the testing config); ClientIdBackupCorrectnessFix, a client-side
# trial from Chromium 159 on POSIX (client_id_backup_correctness_fix_field_trial.cc: its "Default" group on stable and
# unbranded builds, which overrides no feature); StudyAdditionalDelayMainJob, the name base::FeatureList gives the
# parameter LDS passes a phone (emulation.py: --enable-features=AdditionalDelayMainJob:AdditionalDelay/100ms)
OWN_STUDIES = {"UkmSamplingRate", "WebRTC-IPv6Default", "MetricsAndCrashSampling", "ClientIdBackupCorrectnessFix",
               "StudyAdditionalDelayMainJob"}  # fmt: skip
# Present at the build's defaults, absent under the testing config
DEFAULT_SURFACE = """[typeof HTMLFencedFrameElement, typeof XSLTProcessor, 'browsingTopics' in document,
  'attributionSrc' in HTMLImageElement.prototype]"""


@pytest.fixture
def settings(settings):
    settings.chromium_path = Path(NATIVE_CHROME)  # the lane's build, not the first one found
    return settings


class _Page(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<!doctype html><title>f</title>")

    def log_message(self, *_a: object) -> None:
        pass


async def version_page(sock: str) -> str:
    """The text of chrome://version with its command-line variations (a page LDS's navigate does not open)."""
    t = await control.call(sock, "cdp", {"method": "Target.createTarget",
                                         "params": {"url": "chrome://version/?show-variations-cmd"}})  # fmt: skip
    s = await control.call(sock, "cdp", {"method": "Target.attachToTarget",
                                         "params": {"targetId": t["targetId"], "flatten": True}})  # fmt: skip
    for _ in range(100):
        res = await control.call(sock, "cdp", {"method": "Runtime.evaluate", "session_id": s["sessionId"],
                                               "params": {"expression": "document.body.innerText",
                                                          "returnByValue": True}})  # fmt: skip
        text = str(res.get("result", {}).get("value") or "")
        if re.search(r"Command-line Variations\s*--", text):  # filled in after the page loads
            return text
        await asyncio.sleep(0.2)
    raise AssertionError(f"chrome://version shows no command-line variations: {text[-1500:]}")


@pytest.mark.parametrize(
    "env", [{}, {"mobile": True, "viewport": {"width": 412, "height": 915}}], ids=["desktop", "phone"]
)
async def test_no_testing_config_study_is_on(api, container, env):
    chromium_or_skip()
    p = (await api.post("/profiles", json={"name": "features", "environment": env})).json()
    r = await api.post(f"/profiles/{p['id']}/start", params={"wait": True})
    assert r.status_code == 200 and r.json()["status"] == "RUNNING", r.text
    sock = str(container.browsers.socket_path(p["id"]))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Page)  # a secure context (loopback) for the [SecureContext] API
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert (await control.call(sock, "navigate", {"url": f"http://127.0.0.1:{srv.server_address[1]}/"}))["ok"]
        major = int(json.loads(lds_build_json(NATIVE_CHROME).read_text())["chromium_version"].split(".")[0])
        assert (await control.call(sock, "evaluate", {"expression": DEFAULT_SURFACE})) == [
            "function", "function" if major < 158 else "undefined", major < 159, major < 159,
        ]  # fmt: skip
        text = await version_page(sock)
        assert "field-trial-config" not in "".join(re.findall(r"Variations Source\s+(.+)", text)), text[-3000:]
        assert "--disable-field-trial-config" in text.partition("Command-line Variations")[2]
        forced = re.search(r'--force-fieldtrials="([^"]*)"', text)
        studies = {s.lstrip("*") for s in (forced.group(1).split("/")[::2] if forced else []) if s}
        assert studies <= OWN_STUDIES, sorted(studies - OWN_STUDIES)
    finally:
        srv.shutdown()
        await api.post(f"/profiles/{p['id']}/stop")
