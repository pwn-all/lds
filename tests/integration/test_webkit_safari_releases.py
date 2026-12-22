"""What a page can tell Safari 27.2 and 27.3 apart by: results, exceptions and their texts, one script for each. The
expected values are those of the two releases' public sources; null where a value needs what a test host has not. A
script marked "page" needs a document with an address and runs in the page itself."""

import json
from pathlib import Path

import pytest

from tests.integration.test_webkit_safari_apis import needs, page, url  # noqa: F401

pytestmark = pytest.mark.usefixtures("webkit_engine")
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "webkit"
IPHONE = {"safari_platform": "iphone", "safari272": "ios", "apple_css": "ios", "render_theme": "ios", "webgpu": True}
RELEASES = {"27.2": IPHONE, "27.3": {**IPHONE, "safari27": "ios"}}
# E: the function's result or the exception it ends with; each script gets an empty document of its own
RUN = """const results = [];
  for (const [script, inPage] of %s) {
    const frame = document.body.appendChild(document.createElement('iframe')); frame.width = 400; frame.height = 300;
    frame.offsetWidth;  // the size of its window
    const w = inPage ? window : frame.contentWindow, F = w.eval('(async()=>{})').constructor;
    const run = new F(`const E = async f => { try { const r = await f(); return r === undefined ? 'undefined' : r }
      catch (e) { return e.name + ': ' + e.message } }; { ${script} }`);
    const late = new Promise(r => setTimeout(() => r('no answer'), 4000));
    let value; try { value = await Promise.race([run(), late]) } catch (e) { value = `threw ${e.name}: ${e.message}` }
    results.push(value === undefined ? null : value); frame.remove();
  }
  return JSON.stringify(results);"""


def differences(address, name, release):
    cases = [c for c in json.loads((FIXTURES / name).read_text(encoding="utf-8")) if c[release] is not None]
    got = []
    for i in range(0, len(cases), 40):  # a page for each part: one that ends the process names its scripts
        part = cases[i : i + 40]
        got += page(address, RUN % json.dumps([[c["script"], c.get("page", False)] for c in part]), device=RELEASES[release])
    return [(c["script"], c[release], value) for c, value in zip(cases, got, strict=True) if value != c[release]]


@pytest.mark.parametrize(
    "name", ["safari_semantics.json", "safari_css.json", "safari_layout.json", "safari_pages.json"]
)
@pytest.mark.parametrize("release", RELEASES)
def test_scripts_answer_as_that_release(url, release, name):  # noqa: F811
    needs("safari27", "0109")
    assert differences(url, name, release) == []
