"""Safari platform defaults in WebKitGTK."""

import pytest

from lds.devicelab import engines
from tests.integration import test_webkit_safari_apis
from tests.integration.test_webkit_safari_apis import needs, needs_webkit, page
from tests.unit.test_devicelab_engines import docs_of, iphone_doc, safari_doc, with_values

url = test_webkit_safari_apis.url
pytestmark = needs_webkit


def identity(platform):
    needs("safari_platform", "0131")
    doc = safari_doc() if platform == "mac" else iphone_doc()
    extra = {"platform.os_family": "ipados", "platform.navigator_platform": "MacIntel"} if platform == "ipad" else {}
    return engines.webkit_device(docs_of(with_values(doc, **{"browser.version": "27.2", **extra})))


@pytest.mark.parametrize("platform", ["mac", "iphone", "ipad"])
def test_page_settings(url, platform):
    script = """
    const frame = document.body.appendChild(document.createElement("iframe"));
    function probe(w) {
        const d = w.document, i = d.createElement("input");
        i.value = "ab"; i.setSelectionRange(0, 1, "none");
        const area = d.body.appendChild(d.createElement("textarea"));
        const div = d.body.appendChild(d.createElement("div"));
        div.innerHTML = '<math><maction actiontype="toggle" selection="2"><mi>a</mi><mi>b</mi></maction></math>';
        const selected = div.querySelector("mi+mi").getBoundingClientRect().width > 0;
        div.contentEditable = true; div.innerHTML = "<b>bold</b>plain";
        const range = d.createRange();
        range.setStart(div.firstChild.firstChild, 0); range.setEnd(div.lastChild, 5);
        w.getSelection().removeAllRanges(); w.getSelection().addRange(range);
        return [i.selectionDirection, d.queryCommandIndeterm("bold"), d.queryCommandState("bold"),
            w.CSS.supports("text-transform","math-auto"), w.getComputedStyle(area).resize,
            d.createElement("link").relList.supports("manifest"), selected];
    }
    const root = await navigator.storage.getDirectory();
    return JSON.stringify([probe(window), probe(frame.contentWindow), structuredClone(root).kind]);
    """
    expected = ["none", False, True, False, "both" if platform == "mac" else "none", True, True]
    assert page(url, script, device=identity(platform)) == [expected, expected, "directory"]
