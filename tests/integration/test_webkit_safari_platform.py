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


@pytest.mark.parametrize("platform", ["mac", "iphone", "ipad"])
def test_push_without_subscription(url, platform):
    needs("safari_push", "0132")
    script = """
    const manager = window.pushManager;
    const result = await manager.subscribe().catch(e => e.name);
    const n = window.Notification && new Notification("test", {navigate: "/target"});
    return JSON.stringify([manager === window.pushManager, await manager.getSubscription(), result,
        n ? n.navigate === location.origin + "/target" : null]);
    """
    assert page(url, script, device=identity(platform)) == [True, None, "NotAllowedError", True if platform == "mac" else None]


@pytest.mark.parametrize("platform", ["mac", "iphone", "ipad"])
def test_control_layout_and_colors(url, platform):
    script = """
    const d = document.body.appendChild(document.createElement("div"));
    d.innerHTML = `<svg style="-webkit-text-size-adjust:125%"><text>a</text></svg>
        <input type=checkbox switch style="appearance:none">
        <input type=checkbox switch style="width:auto;height:7px">
        <select style="height:32px;width:120px"><option>x</option></select>
        <select size=6><option>x</option></select><select><option>x</option></select>
        <select multiple><option>x</option></select>`;
    const inputs = d.querySelectorAll("input"), [menu,list,single,multi] = d.querySelectorAll("select");
    d.style.outlineColor = "-webkit-focus-ring-color";
    const colors = ["light","dark"].map(s => {d.style.colorScheme=s; return getComputedStyle(d).outlineColor});
    const types = ["reload","add-money","top-up","order","rent","support","contribute","tip"];
    return JSON.stringify([getComputedStyle(d.querySelector("text")).webkitTextSizeAdjust,
        getComputedStyle(inputs[0]).borderTopLeftRadius, inputs[1].offsetHeight,
        menu.offsetHeight && getComputedStyle(menu).borderTopLeftRadius, list.offsetHeight === single.offsetHeight,
        multi.offsetHeight === single.offsetHeight, colors, CSS.supports("appearance","-apple-pay-button"),
        types.filter(t => !CSS.supports("-apple-pay-button-type", t))]);
    """
    result = page(url, script, device=identity(platform))
    mobile = platform != "mac"
    if mobile:
        assert result[:4] == ["none", "0px", 31, "16px"]
    else:
        assert result[2] == 18
        assert result[6] == ["rgb(0, 103, 244)", "rgb(26, 169, 255)"]
    assert result[4:6] == [mobile, mobile]
    assert result[7:] == [True, []]


def test_profile_focus_color(url):
    device = dict(identity("mac"), focus_colors={"light": "112233ff"})
    script = """
    document.body.style.cssText = "color-scheme:light;outline-color:-webkit-focus-ring-color";
    return JSON.stringify(getComputedStyle(document.body).outlineColor);
    """
    assert page(url, script, device=device) == "rgb(17, 34, 51)"
