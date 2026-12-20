import base64
import hashlib
import io
import sys
import tarfile
import zipfile

import pytest

# the archive is a Linux build's (chrome-linux/chrome with its lds-build.json); a macOS build is an app bundle
pytestmark = pytest.mark.skipif(sys.platform == "darwin", reason="a Linux build archive; macOS' builds are app bundles")


def fake_chrome_tar(version="141.0.7390.37", manifest=True) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        script = f"#!/bin/sh\necho 'Chromium {version}'\n".encode()
        info = tarfile.TarInfo("chrome-linux/chrome")
        info.size, info.mode = len(script), 0o755
        t.addfile(info, io.BytesIO(script))
        sha = hashlib.sha256(script).hexdigest()  # LDS trusts the features only for this binary
        meta = f'{{"patches": [{{"name": "0001.patch"}}], "chrome_sha256": "{sha}", "features": ["timezone"]}}'.encode()
        info = tarfile.TarInfo("chrome-linux/lds-build.json")
        info.size = len(meta)
        if manifest:  # without one: stock Chromium
            t.addfile(info, io.BytesIO(meta))
    return buf.getvalue()


@pytest.mark.skipif(sys.platform != "linux", reason="a shell script stands in for Linux's chrome (Windows imports chrome.exe, macOS Chromium.app)")
async def test_import_browser_build_with_checksum_and_signature(api):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    data = fake_chrome_tar()
    digest = hashlib.sha256(data).hexdigest()
    r = await api.post("/browser-builds/import", files={"file": ("c.tar.gz", data)}, data={"sha256": "0" * 64})
    assert r.status_code == 400 and r.json()["code"] == "checksum_mismatch"
    key = Ed25519PrivateKey.generate()
    pub = base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()
    bad_sig = base64.b64encode(key.sign(b"other")).decode()
    r = await api.post("/browser-builds/import", files={"file": ("c.tar.gz", data)},
                       data={"sha256": digest, "signature": bad_sig, "public_key": pub})
    assert r.json()["code"] == "bad_signature"
    sig = base64.b64encode(key.sign(bytes.fromhex(digest))).decode()
    r = await api.post("/browser-builds/import", files={"file": ("c.tar.gz", data)},
                       data={"sha256": digest, "signature": sig, "public_key": pub, "name": "Pinned 141"})
    assert r.status_code == 201, r.text
    build = r.json()
    assert build["version"] == "141.0.7390.37" and build["sha256"] == digest
    assert build["lds_patch"]["features"] == ["timezone"]
    builds = {b["id"]: b for b in (await api.get("/browser-builds")).json()}
    assert builds[build["id"]]["source"] == "imported"
    assert (await api.delete(f"/browser-builds/{build['id']}")).status_code == 200


@pytest.mark.skipif(sys.platform != "linux", reason="a shell script stands in for Linux's chrome (Windows imports chrome.exe, macOS Chromium.app)")
async def test_import_refuses_a_stock_chromium(api):
    """Stock Chromium is not supported: a build without a verified lds-build.json is never registered."""
    data = fake_chrome_tar(manifest=False)
    r = await api.post("/browser-builds/import", files={"file": ("c.tar.gz", data)},
                       data={"sha256": hashlib.sha256(data).hexdigest()})  # fmt: skip
    assert r.status_code == 422 and r.json()["code"] == "build_unverified" and "not an LDS build" in r.json()["message"]
    assert not [b for b in (await api.get("/browser-builds")).json() if b["source"] == "imported"]


async def test_import_rejects_unsafe_archives(api):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        info = zipfile.ZipInfo("chrome-linux/chrome")
        info.external_attr = 0o120777 << 16
        z.writestr(info, "/bin/sh")
    data = buf.getvalue()
    r = await api.post("/browser-builds/import", files={"file": ("c.zip", data)},
                       data={"sha256": hashlib.sha256(data).hexdigest()})
    assert r.json()["code"] == "archive_link"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        info = tarfile.TarInfo("../../escape")
        info.size = 1
        t.addfile(info, io.BytesIO(b"x"))
    data = buf.getvalue()
    r = await api.post("/browser-builds/import", files={"file": ("c.tar.gz", data)},
                       data={"sha256": hashlib.sha256(data).hexdigest()})
    assert r.json()["code"] == "archive_unsafe"


async def test_import_system_image_rejects_path_traversal_in_source_properties(container, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from lds.core.errors import LdsError

    sdk_root = tmp_path / "sdk"
    sdk_root.mkdir()
    monkeypatch.setitem(container.extras, "android", SimpleNamespace(require_sdk=lambda: SimpleNamespace(root=sdk_root)))

    for props_text in (
        "AndroidVersion.ApiLevel=34\nSystemImage.TagId=..\nSystemImage.Abi=escaped\n",
        "AndroidVersion.ApiLevel=34\nSystemImage.TagId=google_apis\nSystemImage.Abi=..\n",
        "AndroidVersion.ApiLevel=..\nSystemImage.TagId=google_apis\nSystemImage.Abi=x86_64\n",
    ):
        archive = tmp_path / "img.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("x86_64/source.properties", props_text)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        with pytest.raises(LdsError) as e:
            await container.extras["runtime_imports"].import_system_image(archive, digest)
        assert e.value.code == "not_a_system_image"
    assert list(sdk_root.iterdir()) == []
