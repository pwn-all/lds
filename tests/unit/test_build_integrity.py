"""Build integrity: LDS trusts lds-build.json only for the binary whose SHA-256 it names, says why when it does not
(validator, capabilities, doctor) and warns about an engine older than engine_max_age_days."""

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete

from lds.models.orm import BrowserBuild, Profile
from lds.runtime.browser import discovery
from lds.schemas.environment import BrowserEnvironmentConfig as Env
from lds.services.capabilities import capability_report
from lds.services.consistency import FAIL_CLOSED, NO_BUILD, NO_BUILD_HINT, Context, validate

FEATURES = ["device_memory", "webgl_identity", "udp_relay"]


def make_build(d, sha=None, days=1, features=FEATURES):
    """A fake binary with lds-build.json; `sha` None names the binary's own SHA-256."""
    d.mkdir(exist_ok=True)
    chrome = d / "chrome"
    chrome.write_bytes(b"\x7fELF " + d.name.encode())
    built = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    meta = {"patches": [], "built_at": built, "features": features}
    meta["chrome_sha256"] = hashlib.sha256(chrome.read_bytes()).hexdigest() if sha is None else sha
    (d / "lds-build.json").write_text(json.dumps(meta))
    return chrome


def test_the_manifest_is_trusted_only_for_the_binary_it_names(tmp_path):
    chrome = make_build(tmp_path / "ok")
    info = discovery.lds_patch_info(chrome)
    assert info["features"] == FEATURES and "unverified" not in info
    chrome.write_bytes(b"\x7fELF swapped after the manifest")
    info = discovery.lds_patch_info(chrome)
    assert info["features"] == [] and info["claimed_features"] == FEATURES
    assert hashlib.sha256(chrome.read_bytes()).hexdigest() in info["unverified"]
    assert "no chrome_sha256" in discovery.lds_patch_info(make_build(tmp_path / "nosha", sha=""))["unverified"]
    missing = make_build(tmp_path / "gone")
    missing.unlink()
    assert "cannot be read" in discovery.lds_patch_info(missing)["unverified"]


def test_a_windows_build_is_trusted_only_with_every_dll_it_lists(tmp_path, monkeypatch):
    """chrome.exe is a loader: chrome.dll and its siblings must each have the SHA-256 binaries_sha256 names."""
    monkeypatch.setattr(discovery.sys, "platform", "linux")  # the ACL check is Windows'; this is the manifest's
    d = tmp_path / "lds-chromium-158.0.8127.88"
    d.mkdir()
    exe, dll = d / "chrome.exe", d / "chrome.dll"
    exe.write_bytes(b"MZ loader")
    dll.write_bytes(b"MZ browser")
    sha = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in (exe, dll)}
    meta = {"patches": [], "features": FEATURES, "chrome_sha256": sha["chrome.exe"]}
    (d / "lds-build.json").write_text(json.dumps(meta))
    assert "no binaries_sha256 with chrome.dll" in discovery.lds_patch_info(exe)["unverified"]
    (d / "lds-build.json").write_text(json.dumps({**meta, "binaries_sha256": sha}))
    assert discovery.lds_patch_info(exe)["features"] == FEATURES
    dll.write_bytes(b"MZ another browser")
    assert str(dll) in discovery.lds_patch_info(exe)["unverified"]
    dll.write_bytes(b"MZ browser")
    (d / "lds-build.json").write_text(json.dumps({**meta, "binaries_sha256": {**sha, "../x.dll": sha["chrome.dll"]}}))
    assert "not a file next to chrome.exe" in discovery.lds_patch_info(exe)["unverified"]


def test_the_hash_is_cached_by_size_and_mtime(tmp_path, monkeypatch):
    calls = []
    real = discovery.sha256_file
    monkeypatch.setattr(discovery, "sha256_file", lambda p: calls.append(p) or real(p))
    chrome = make_build(tmp_path / "c")
    assert discovery.lds_patch_info(chrome)["features"] and discovery.lds_patch_info(chrome)["features"]
    assert len(calls) == 1
    st = chrome.stat()
    os.utime(chrome, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))  # same size, rewritten
    discovery.lds_patch_info(chrome)
    assert len(calls) == 2


def test_build_age_and_doctor_warnings():
    assert discovery.build_age_days({"built_at": "2000-01-01T00:00:00Z"}) > 9000
    assert discovery.build_age_days({"built_at": "2000-01-01T00:00:00"}) > 9000  # no zone: UTC
    assert discovery.build_age_days({"built_at": "yesterday"}) is None and discovery.build_age_days(None) is None
    fresh = {"built_at": datetime.now(UTC).isoformat()}
    assert discovery.build_warnings(fresh, 42) == []
    old = {"built_at": "2000-01-01T00:00:00Z", "unverified": "X has SHA-256 a, its lds-build.json says b"}
    assert [w[0] for w in discovery.build_warnings(old, 42)] == ["chromium_build", "chromium_age"]


def test_validator_names_why_native_features_are_off():
    patch = {"features": [], "claimed_features": FEATURES, "unverified": "X has SHA-256 a, its lds-build.json says b"}
    ctx = Context(runtime="chromium", isolation="process", build_version="157.0.8103.78", build_patch=patch)
    r = validate(Env(device_memory=8), ctx)
    issue = next(i for i in r.issues if i["code"] == "build_unverified")
    assert issue["level"] == "error" and "lds-build.json says b" in issue["message"] and r.state == "invalid"
    assert r.params["device_memory"] == "UNSUPPORTED" and r.params["webgl_identity"] == "UNSUPPORTED"
    # stock Chromium (no lds-build.json) is not supported: refused as well, saying so
    stock = validate(Env(), Context("chromium", "process", "157"))
    issue = next(i for i in stock.issues if i["code"] == "build_unverified")
    assert discovery.NOT_LDS in issue["message"] and stock.state == "invalid"
    # no build at all: no_browser, which a start returns as its own 422 code
    none = validate(Env(), Context("chromium", "process", None))
    assert [i["code"] for i in none.issues] == ["no_browser"] and "no_browser" in FAIL_CLOSED


def test_discovery_finds_only_lds_builds(tmp_path, monkeypatch):
    """System Chrome, Playwright's and other stock binaries are not looked for; the configured path is listed (its
    start says why it does not run when it is not a verified LDS build)."""
    stock = tmp_path / "bin" / "chromium"
    stock.parent.mkdir()
    stock.write_bytes(b"#!/bin/sh\n")
    stock.chmod(0o755)
    pw = tmp_path / "ms-playwright" / "chromium-1" / "chrome-linux" / "chrome"
    pw.parent.mkdir(parents=True)
    pw.write_bytes(b"#!/bin/sh\n")
    pw.chmod(0o755)
    monkeypatch.setenv("PATH", str(stock.parent))
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "ms-playwright"))
    found = discovery.candidate_paths([stock])
    assert {f.path for f in found if f.source != "lds"} == {stock.resolve()}
    assert {f.source for f in found} <= {"configured", "lds"}
    assert discovery.refusal(None) == discovery.NOT_LDS and discovery.refusal(discovery.lds_patch_info(stock))
    assert discovery.refusal(discovery.lds_patch_info(make_build(tmp_path / "ok"))) is None


def row(bid, chrome):
    info = discovery.lds_patch_info(chrome)
    return BrowserBuild(
        id=bid, name=bid, path=str(chrome), version="157.0.8103.78", major=157, source="lds", available=True,
        lds_patch=info,
    )  # fmt: skip


async def test_the_sandbox_check_starts_chromium_without_resolving_a_name(tmp_path):
    """The doctor starts Chromium on about:blank. That start resolves no name on this host."""
    from lds.diagnostics.service import sandbox_check
    from tests.conftest import stand_in

    args = tmp_path / "args"
    chrome = stand_in(
        tmp_path / "chrome",
        "import sys\n"
        f"open({str(args)!r}, 'w').write('\\n'.join(sys.argv[1:]))\n"
        "print('<html></html>')\n",
    )
    seen = await sandbox_check(str(chrome))
    recorded = args.read_text().splitlines()
    assert seen["status"] == "ok"
    assert "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1" in recorded
    assert "--disable-background-networking" in recorded and "--disable-component-update" in recorded


async def test_capabilities_doctor_and_default_build(container, tmp_path, monkeypatch):
    bad = row("swapped", make_build(tmp_path / "swapped", sha="ab" * 32, days=100))
    good = row("verified", make_build(tmp_path / "verified", days=100))

    async def builds():
        return [bad, good]

    sandboxed: list[str] = []

    async def sandbox(path):
        sandboxed.append(path)
        return {"status": "ok", "message": "stub"}

    monkeypatch.setattr(container.browsers, "list_builds", builds)
    monkeypatch.setattr("lds.diagnostics.service.sandbox_check", sandbox)
    # a profile without a build gets the verified one, though the unverified one is listed first
    assert (await container.browsers.resolve_build(Profile())).id == "verified"

    caps = {c["feature"]: c for c in (await capability_report(container))["capabilities"]}
    assert caps["browser.emulation.native"]["status"] == caps["browser.profiles"]["status"] == "AVAILABLE"
    assert "not run" in caps["browser.profiles"]["reason"] and "ab" * 32 in caps["browser.profiles"]["reason"]
    assert caps["network.webrtc_udp_proxy_mode"]["status"] == "AVAILABLE"  # from the verified build
    assert (
        caps["browser.engine_age"]["status"] == "OUTDATED"
        and "engine_max_age_days (42)" in caps["browser.engine_age"]["reason"]
    )
    await container.extras["diagnostics"].doctor()
    assert sandboxed == [good.path]  # the sandbox check runs the verified build only

    stock = BrowserBuild(id="system", name="chromium", path="/usr/bin/chromium", version="157.0.8103.78", major=157,
                         source="system", available=True, lds_patch=None)  # a row discovery made before; fmt: skip

    async def only_bad():
        return [stock, bad]  # newest first in list_builds: stock was builds[0], the old fallback

    monkeypatch.setattr(container.browsers, "list_builds", only_bad)
    caps = {c["feature"]: c for c in (await capability_report(container))["capabilities"]}
    assert caps["browser.emulation.native"]["status"] == "UNAVAILABLE"
    assert caps["network.webrtc_udp_proxy_mode"]["status"] == "UNAVAILABLE"
    # only an unverified (or stock) build: nothing is picked and every browser capability says why
    assert await container.browsers.resolve_build(Profile()) is None
    for name in ("browser.profiles", "browser.live_view", "browser.cdp_relay"):
        assert caps[name]["status"] == "UNAVAILABLE", name
    assert caps["browser.profiles"]["reason"].startswith(NO_BUILD) and "ab" * 32 in caps["browser.profiles"]["reason"]
    report = await container.extras["diagnostics"].doctor()
    chromium = next(c for c in report["checks"] if c["name"] == "chromium")
    assert chromium["status"] == "failed" and chromium["message"] == NO_BUILD and chromium["hint"] == NO_BUILD_HINT
    assert chromium["builds"][0]["patched"] is False
    # no verified build: the doctor runs no binary (as the CLI doctor), so no sandbox row
    assert sandboxed == [good.path] and not any(c["name"] == "chromium_sandbox" for c in report["checks"])
    container.settings.engine_max_age_days = 365
    assert {c["feature"]: c for c in (await capability_report(container))["capabilities"]}["browser.engine_age"][
        "status"
    ] == "AVAILABLE"

    container.settings.engine_max_age_days = 42
    monkeypatch.setattr(container.browsers, "list_builds", builds)
    report = await container.extras["diagnostics"].doctor()
    mine = [(c["name"], c["path"]) for c in report["checks"] if c.get("path") in {bad.path, good.path}]
    assert sorted(mine) == sorted(
        [("chromium_build", bad.path), ("chromium_age", bad.path), ("chromium_age", good.path)]
    )
    assert all(c["status"] == "warning" for c in report["checks"] if c.get("path") in {bad.path, good.path})


async def test_refresh_names_every_build_by_its_directory_and_patches(container, tmp_path, monkeypatch):
    """Follow-up f4: after LDS_CHROMIUM moved from -next to -wv the registry listed two "Configured Chromium" rows.
    Every refresh names each build by its install directory and patch range and marks only the configured one."""
    nxt, wv = make_build(tmp_path / "lds-chromium-157.0.8103.78-next"), make_build(tmp_path / "lds-chromium-157.0.8103.78-wv")
    meta = json.loads((wv.parent / "lds-build.json").read_text())
    meta["patches"] = [{"name": f"{n:04d}-lds-x.patch", "sha256": "0" * 64} for n in range(1, 19)]
    (wv.parent / "lds-build.json").write_text(json.dumps(meta))
    async with container.db.session() as s:
        await s.execute(delete(BrowserBuild))
        s.add(BrowserBuild(id="old", name="Configured Chromium", path=str(nxt), version="157.0.8103.78", major=157,
                           source="configured", available=True))  # fmt: skip
        await s.commit()

    async def version(path, timeout=15):
        return "157.0.8103.78"

    monkeypatch.setattr(discovery, "read_version", version)
    monkeypatch.setattr(
        discovery,
        "candidate_paths",
        lambda extra=None: [discovery.FoundBuild(wv, "configured"), discovery.FoundBuild(nxt, "lds")],
    )
    names = {b.path: (b.name, b.source) for b in await container.browsers.refresh_builds()}
    assert names[str(wv)] == ("LDS Chromium 157.0.8103.78-wv (configured)", "configured")
    assert names[str(nxt)] == ("LDS Chromium 157.0.8103.78-next", "lds")  # the old row, relabelled
    elsewhere = discovery.build_name(tmp_path / "build" / "chrome", "158.0.1.2", None, True)
    assert elsewhere == f"LDS Chromium 158.0.1.2 ({tmp_path / 'build'}) (configured)"[:128]  # the column's length


async def test_refresh_rechecks_imported_builds(container, tmp_path, monkeypatch):
    chrome = make_build(tmp_path / "imported", sha="ab" * 32)
    stale = {"patches": [], "features": FEATURES}  # stored by an import before LDS checked the hash
    async with container.db.session() as s:
        s.add(BrowserBuild(id="imp", name="imp", path=str(chrome), version="157.0.8103.78", major=157,
                           source="imported", available=True, lds_patch=stale))  # fmt: skip
        await s.commit()
    monkeypatch.setattr(discovery, "candidate_paths", lambda extra=None: [])
    build = next(b for b in await container.browsers.refresh_builds() if b.id == "imp")
    assert build.available and build.lds_patch["features"] == [] and "ab" * 32 in build.lds_patch["unverified"]


async def test_ranges_use_the_default_build_of_a_profile(api, container, tmp_path, monkeypatch):
    bad = row("swapped", make_build(tmp_path / "swapped", sha="ab" * 32))
    bad.major, bad.version = 158, "158.0.1.1"
    good = row("verified", make_build(tmp_path / "verified"))

    async def builds():
        return [bad, good]

    monkeypatch.setattr(container.browsers, "list_builds", builds)
    r = await api.post("/profiles/ranges", json={"environment": {}})
    assert r.status_code == 200 and r.json()["build"]["id"] == "verified", r.text
    r = await api.post("/profiles/ranges", json={"environment": {}, "browser_build_id": "swapped"})
    assert r.json()["build"]["id"] == "swapped"


async def test_the_default_is_the_newest_verified_build_of_one_major(container, tmp_path, monkeypatch):
    """Two verified 157 builds: the newer version, then the newer manifest, wins whatever the database order; an
    unverified row is never the default."""
    rows = [
        ("old", "157.0.8103.78", 30),  # e.g. the live build without the newer patches
        ("next", "157.0.8103.78", 1),
        ("patch", "157.0.8103.9", 0),  # a lower patch number: older, though built later
    ]
    async with container.db.session() as s:
        await s.execute(delete(BrowserBuild))  # the builds this host has
        for bid, version, days in rows:
            chrome = make_build(tmp_path / bid, days=days)
            s.add(BrowserBuild(id=bid, name=bid, path=str(chrome), version=version, major=157, source="lds",
                               available=True, lds_patch=discovery.lds_patch_info(chrome)))  # fmt: skip
        s.add(BrowserBuild(id="pw", name="pw", path=str(make_build(tmp_path / "pw")), version="999.0.0.0", major=999,
                           source="lds", available=True, lds_patch=None))  # fmt: skip
        await s.commit()
    (tmp_path / "pw" / "lds-build.json").unlink()  # its manifest is gone: unverified
    assert [b.id for b in await container.browsers.list_builds()] == ["pw", "next", "old", "patch"]
    assert (await container.browsers.resolve_build(Profile())).id == "next"


async def test_a_profile_pinned_to_an_unverified_build_is_refused_as_such(api, container, tmp_path):
    """A profile pinned to a build gets it (not the default build), and its start says the build is not an LDS
    build, not that the host has none; a pinned build whose binary is gone is none."""
    (tmp_path / "sys").mkdir()
    chrome = tmp_path / "sys" / "chrome"
    chrome.write_bytes(b"\x7fELF stock")
    async with container.db.session() as s:
        s.add(BrowserBuild(id="sys", name="chromium", path=str(chrome), version="157.0.8103.78", major=157,
                           source="configured", available=True, lds_patch=None))  # fmt: skip
        s.add(BrowserBuild(id="gone", name="gone", path=str(tmp_path / "gone"), version="157.0.8103.78", major=157,
                           source="lds", available=False, lds_patch=None))  # fmt: skip
        await s.commit()
    assert (await container.browsers.resolve_build(Profile(browser_build_id="sys"))).id == "sys"
    assert await container.browsers.resolve_build(Profile(browser_build_id="gone")) is None  # binary removed
    p = (await api.post("/profiles", json={"name": "pinned", "browser_build_id": "sys"})).json()
    r = await api.post(f"/profiles/{p['id']}/start")
    assert r.status_code == 422 and r.json()["code"] == "build_unverified", r.text
    assert discovery.NOT_LDS in r.json()["message"]


def test_a_macos_app_is_verified_by_every_mach_o_file_and_its_manifest_beside_it(tmp_path):
    """mac/manifest.py: lds-build.json beside Chromium.app (the bundle stays as signed), binaries_sha256 of each Mach-O
    file in it; a changed framework, or a name outside the bundle, refuses the build."""
    import hashlib
    import json

    from lds.runtime.browser import discovery

    app = tmp_path / "lds-chromium-158" / "Chromium.app"
    exe = app / "Contents" / "MacOS" / "Chromium"
    fw = app / "Contents" / "Frameworks" / "Chromium Framework.framework" / "Chromium Framework"
    for p, body in ((exe, b"\xcf\xfa\xed\xfelauncher"), (fw, b"\xcf\xfa\xed\xfebrowser")):
        p.parent.mkdir(parents=True)
        p.write_bytes(body)
    digest = {f"Chromium.app/{p.relative_to(app).as_posix()}": hashlib.sha256(p.read_bytes()).hexdigest()
              for p in (exe, fw)}  # fmt: skip
    doc = {"patches": [], "features": ["x"], "chrome_sha256": digest["Chromium.app/Contents/MacOS/Chromium"],
           "binaries_sha256": digest}  # fmt: skip
    assert discovery.manifest_path(exe) == app.parent / "lds-build.json"
    (app.parent / "lds-build.json").write_text(json.dumps(doc))
    assert discovery.lds_patch_info(exe)["features"] == ["x"]
    def rewrite(body):  # same size: a later mtime, as Windows' timer tick may leave it unchanged (binary_sha256's cache)
        st = fw.stat()
        fw.write_bytes(body)
        os.utime(fw, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

    rewrite(b"\xcf\xfa\xed\xfeplanted")
    assert "SHA-256" in discovery.lds_patch_info(exe)["unverified"]
    rewrite(b"\xcf\xfa\xed\xfebrowser")
    (app.parent / "lds-build.json").write_text(json.dumps({**doc, "binaries_sha256": {**digest, "../x": "0"}}))
    assert "not a file in Chromium.app" in discovery.lds_patch_info(exe)["unverified"]
    # mac-0033's fontconfig library beside the app is verified as the bundle's files are
    lib = app.parent / "liblds_fontconfig.dylib"
    lib.write_bytes(b"\xcf\xfa\xed\xfefontconfig")
    beside = {**digest, lib.name: hashlib.sha256(lib.read_bytes()).hexdigest()}
    (app.parent / "lds-build.json").write_text(json.dumps({**doc, "binaries_sha256": beside}))
    assert discovery.lds_patch_info(exe)["features"] == ["x"]
    lib.write_bytes(b"\xcf\xfa\xed\xfeplanted")
    assert "SHA-256" in discovery.lds_patch_info(exe)["unverified"]


def test_a_windows_install_moves_aside_the_files_a_process_has_mapped(tmp_path, monkeypatch):
    """win/manifest.py's clear: Windows deletes no DLL a process has mapped (a running session's chrome.dll), but lets
    it be moved; the install then starts from an empty directory, and the next one deletes what nothing maps now."""
    import importlib.util
    from pathlib import Path

    script = Path(__file__).resolve().parents[2] / "native/chromium/win/manifest.py"
    spec = importlib.util.spec_from_file_location("win_manifest", script)
    manifest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(manifest)
    dest = tmp_path / "lds-chromium-158"
    (dest / "locales").mkdir(parents=True)
    for name in ("chrome.dll", "chrome.exe", "locales/en-US.pak"):
        (dest / name).write_bytes(b"old")
    unlink = Path.unlink

    def mapped(p, *a, **k):
        if p.name == "chrome.dll":
            raise PermissionError(5, "Access is denied", str(p))
        unlink(p, *a, **k)

    monkeypatch.setattr(Path, "unlink", mapped)
    manifest.clear(dest)
    old = tmp_path / "lds-chromium-158.old"
    assert list(dest.iterdir()) == [] and [p.name.split("-", 1)[1] for p in old.iterdir()] == ["chrome.dll"]
    monkeypatch.setattr(Path, "unlink", unlink)  # its process has ended
    manifest.clear(dest)
    assert list(old.iterdir()) == []
