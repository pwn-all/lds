import json

import pytest

from lds.devicelab import engines
from lds.runtime import webkit
from lds.services import cookies
from tests.unit.test_devicelab_engines import docs_of, iphone_doc, safari_doc, with_values


@pytest.mark.parametrize("version,enabled", [("26.1", False), ("26.2", True), ("27.3", True)])
@pytest.mark.parametrize("ios", [False, True])
def test_safari_262_selection(version, enabled, ios):
    doc = (
        with_values(iphone_doc(), **{"browser.family": "chrome", "platform.os_version": version})
        if ios
        else (safari_doc(**{"browser.version": version}))
    )
    device = engines.webkit_device(docs_of(doc))
    assert "LDS_PARTITIONED_COOKIES" not in webkit.device_env(device)
    assert "LDS_EXTERNAL_TEXTURE" not in webkit.device_env(device)
    selected = webkit.device_env(device, {"partitioned_cookies", "external_texture"})
    assert ("LDS_EXTERNAL_TEXTURE" in selected) == (enabled and not (webkit.MAC or webkit.WINDOWS))
    assert ("LDS_PARTITIONED_COOKIES" in selected) == (enabled and not (webkit.MAC or webkit.WINDOWS))


def test_cookie_import_requires_the_actual_partition():
    base = {"name": "p", "value": "1", "domain": "frame.test", "secure": True}
    rows = [dict(base, partitionKey={"topLevelSite": f"https://{top}.test"}) for top in ("a", "b")]
    rows.extend([dict(base, partitioned=True), dict(base, partitionKeyOpaque=True)])
    _, valid, skipped = cookies.parse(json.dumps(rows).encode())
    assert len(skipped) == len(valid) == 2
    assert cookies._key(valid[0]) != cookies._key(valid[1])
    assert cookies.to_netscape(rows)[1] == 4
