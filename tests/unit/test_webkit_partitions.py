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


def test_gtk_cookie_backup_keeps_the_two_jars_separate(tmp_path):
    import ctypes.util
    import sqlite3
    import time
    from contextlib import closing

    from lds.services import webkit_cookies

    if not ctypes.util.find_library("soup-3.0") or webkit.MAC or webkit.WINDOWS:
        pytest.skip("requires WebKitGTK's libsoup")
    expiry = int(time.time()) + 7200
    with closing(sqlite3.connect(tmp_path / "cookies.sqlite")) as db, db:
        db.execute("CREATE TABLE moz_cookies(id INTEGER PRIMARY KEY,name,value,host,path,expiry,isSecure,isHttpOnly,sameSite)")
        db.execute("INSERT INTO moz_cookies VALUES(NULL,'p','ordinary','frame.test','/',?,1,0,0)", (expiry,))
    with closing(sqlite3.connect(tmp_path / "cookies.sqlite.chips")) as db, db:
        db.execute(
            "CREATE TABLE chips(top,site,domain,path,name,value,expires,httpOnly,sameSite,modified,script,"
            "PRIMARY KEY(top,domain,path,name))"
        )
        for top in ("first", "second"):
            db.execute(
                "INSERT INTO chips VALUES(?,'frame.test','frame.test','/','p',?,?,1,0,unixepoch(),0)",
                (f"https://{top}.test", top, expiry),
            )
    saved = webkit_cookies.export_profile(tmp_path)
    assert len(json.loads(saved)["cookies"]) == 3
    with webkit_cookies._jars(tmp_path), pytest.raises(BlockingIOError):
        webkit_cookies.clear_profile(tmp_path)
    webkit_cookies.clear_profile(tmp_path)
    assert json.loads(webkit_cookies.export_profile(tmp_path))["cookies"] == []
    bad = json.loads(saved)
    del bad["cookies"][-1]["partitionKey"]
    with pytest.raises(ValueError, match="partition"):
        webkit_cookies.import_profile(tmp_path, json.dumps(bad))
    assert json.loads(webkit_cookies.export_profile(tmp_path))["cookies"] == []
    assert webkit_cookies.import_profile(tmp_path, saved) == 3
    assert json.loads(webkit_cookies.export_profile(tmp_path)) == json.loads(saved)
    stale = json.loads(saved)
    ordinary = next(c for c in stale["cookies"] if not c["partitioned"])
    ordinary["expires"] = int(time.time()) - 5
    webkit_cookies.clear_profile(tmp_path)
    assert webkit_cookies.import_profile(tmp_path, json.dumps(stale)) == 2  # expired since the export
    kept = json.loads(webkit_cookies.export_profile(tmp_path))["cookies"]
    assert [c["partitioned"] for c in kept] == [True, True]
    del stale["cookies"][-1]["partitionKey"]  # still refused as a whole
    with pytest.raises(ValueError, match="partition"):
        webkit_cookies.import_profile(tmp_path, json.dumps(stale))
