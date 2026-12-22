"""MediaSource in dedicated workers as Safari 27 has it (0164, 0247): names, appends, playback and their ends. Each
script opens its players itself; an ended worker or document must not end the page's process."""

import json
from pathlib import Path

import pytest

from tests.integration.test_webkit_safari_apis import needs, page, url  # noqa: F401

pytestmark = pytest.mark.usefixtures("webkit_engine")
MEDIA = json.loads((Path(__file__).parents[1] / "fixtures" / "webkit" / "worker_media.json").read_text(encoding="utf-8"))
TYPES = "video/mp4:avc1 video/mp4:mp4a audio/mp4:mp4a audio/mp4:mp4a.40 video/webm:vp8 video/webm:vp9 audio/webm:opus"
MAC = {"safari_platform": "mac", "safari272": "mac", "safari27": "mac", "managed_media_source": True, "media_types": TYPES}
IPHONE = {"safari_platform": "iphone", "safari272": "ios", "safari27": "ios", "managed_media_source": True,
          "media_source": "managed", "media_types": TYPES}  # fmt: skip
CASES = MEDIA["cases"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_media_sources_in_a_worker(url, case):  # noqa: F811
    needs("media_source_workers", "0164")
    device = IPHONE if "[iPhone]" in case["name"] else {} if "[stock]" in case["name"] else MAC
    script = f"return JSON.stringify(await (async () => {{ {MEDIA['prelude']}\n{case['script']} }})())"
    assert page(url, script, device=device) == case["answer"]
