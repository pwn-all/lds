"""Storage privacy without a browser: third-party cookie setting, ephemeral profiles, backups on delete, cookie files."""

import asyncio
import hashlib
import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from lds.cli import main as cli
from lds.cli.main import build_parser
from lds.core.errors import LdsError
from lds.models.orm import Profile
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.schemas.profile import ProfileCreate
from lds.services import cookies
from tests.unit.test_profile_noise_config import _fake_build


def test_cookie_controls_pref():
    env = BrowserEnvironmentConfig()
    assert emulation.profile_prefs(env, "block")["profile"] == {"cookie_controls_mode": 1}
    assert emulation.profile_prefs(env, "allow")["profile"] == {"cookie_controls_mode": 2}  # Chromium's default


async def _prefs(container, pid):
    spec, _ = await container.browsers._build_spec(await container.profiles.get(pid))
    return spec


async def test_new_profiles_block_third_party_cookies_and_copies_keep_theirs(api, container, tmp_path):
    build = await _fake_build(container, tmp_path, sorted(emulation.NATIVE_FEATURES))  # a new profile's protections
    new = (await api.post("/profiles", json={"name": "new", "browser_build_id": build})).json()
    assert new["storage"] == {"password_store": "basic", "third_party_cookies": "block", "ephemeral": False}
    assert new["compatibility"]["params"]["third_party_cookies"] == "NATIVE"
    assert (await _prefs(container, new["id"])).prefs["profile"] == {"cookie_controls_mode": 1}
    # a partial storage PATCH keeps the other storage keys (it used to drop them)
    p = (await api.patch(f"/profiles/{new['id']}", json={"storage": {"password_store": "os_keyring"}})).json()
    assert p["storage"]["third_party_cookies"] == "block" and p["storage"]["password_store"] == "os_keyring"

    allow = (await api.post("/profiles", json={"name": "a", "storage": {"third_party_cookies": "allow"}})).json()
    assert allow["storage"]["third_party_cookies"] == "allow"
    await api.patch(f"/profiles/{allow['id']}", json={"browser_build_id": build})
    assert (await _prefs(container, allow["id"])).prefs["profile"] == {"cookie_controls_mode": 2}

    # its copies (a clone, a package imported as a new profile, e.g. on another machine) keep its storage
    clone = (await api.post(f"/profiles/{new['id']}/clone", json={})).json()[0]
    exp = (await api.post(f"/profiles/{new['id']}/export", json={})).json()
    pkg = (await api.get(f"/exports/{exp['file']}")).content
    imp = (await api.post("/imports/package", files={"file": ("p.ldsprofile", pkg)}, data={"mode": "new"})).json()
    await api.patch(f"/profiles/{imp['profile_id']}", json={"browser_build_id": build})
    for pid in (clone["id"], imp["profile_id"]):
        assert (await api.get(f"/profiles/{pid}")).json()["storage"] == p["storage"]
        assert (await _prefs(container, pid)).prefs["profile"] == {"cookie_controls_mode": 1}

    # a clone keeps an explicit choice; Android VMs have no Chromium pref to set
    clone = (await api.post(f"/profiles/{allow['id']}/clone", json={})).json()[0]
    assert clone["storage"]["third_party_cookies"] == "allow"
    avd = (await api.post("/profiles", json={"name": "vm", "runtime": "android_avd"})).json()
    assert avd["storage"]["third_party_cookies"] == "allow"


async def test_ephemeral_profile_starts_fresh_and_refuses_stored_data_operations(api, container, tmp_path):
    build = await _fake_build(container, tmp_path, sorted(emulation.NATIVE_FEATURES))  # a new profile's protections
    p = (await api.post("/profiles", json={"name": "eph", "browser_build_id": build,
                                           "storage": {"ephemeral": True}})).json()  # fmt: skip
    paths = container.profiles.paths(p["id"])
    (paths.user_data / "kept").write_text("stored data")
    paths.ephemeral.mkdir()
    (paths.ephemeral / "Cookies").write_text("left by a crashed run")
    spec = await _prefs(container, p["id"])
    assert spec.user_data_dir == str(paths.ephemeral) and not any(paths.ephemeral.iterdir())
    assert (paths.user_data / "kept").read_text() == "stored data"
    assert spec.environment["noise_seed"] == p["environment"]["noise_seed"]  # same identity every run
    (paths.ephemeral / "Cookies").write_text("this run")
    await container.browsers._on_exit(p["id"])
    assert not paths.ephemeral.exists() and (paths.user_data / "kept").exists()

    for r in (
        await api.post(f"/profiles/{p['id']}/snapshot", json={}),
        await api.post(f"/profiles/{p['id']}/export", json={"include_user_data": True}),
        await api.post(f"/profiles/{p['id']}/clone", json={"include_user_data": True}),
    ):
        assert r.status_code == 409 and "does not keep site data" in r.json()["message"], r.text
    assert (await api.post(f"/profiles/{p['id']}/export", json={})).status_code == 200  # identity only

    await api.patch(f"/profiles/{p['id']}", json={"storage": {"ephemeral": False}})
    snap = (await api.post(f"/profiles/{p['id']}/snapshot", json={})).json()
    async with container.db.session() as s:  # as a profile stored before the option: its package has no ephemeral key
        row = await s.get(Profile, p["id"])
        row.storage = {"password_store": "basic"}
        await s.commit()
    exp = (await api.post(f"/profiles/{p['id']}/export", json={"include_user_data": True})).json()
    pkg = (await api.get(f"/exports/{exp['file']}")).content
    await api.patch(f"/profiles/{p['id']}", json={"storage": {"ephemeral": True}})
    assert (await api.post(f"/snapshots/{snap['id']}/restore")).status_code == 409
    # replace import with browser data takes the package's storage whole: its source keeps data, so the target does
    (paths.user_data / "kept").write_text("changed since the export")
    r = await api.post("/imports/package", files={"file": ("p.ldsprofile", pkg)},
                       data={"mode": "replace", "target_profile_id": p["id"]})  # fmt: skip
    assert r.status_code == 200, r.text
    assert (await api.get(f"/profiles/{p['id']}")).json()["storage"] == {"password_store": "basic"}
    assert (paths.user_data / "kept").read_text() == "stored data"
    assert (await _prefs(container, p["id"])).user_data_dir == str(paths.user_data)
    # a package that says ephemeral and carries browser data (not one LDS exports): the same guard
    exp = (await api.post(f"/profiles/{p['id']}/export", json={"include_user_data": True})).json()
    pkg = _with_storage((await api.get(f"/exports/{exp['file']}")).content, {"ephemeral": True})
    r = await api.post("/imports/package", files={"file": ("p.ldsprofile", pkg)},
                       data={"mode": "replace", "target_profile_id": p["id"]})  # fmt: skip
    assert r.status_code == 409 and "does not keep site data" in r.json()["message"], r.text
    assert (await api.get(f"/profiles/{p['id']}")).json()["storage"] == {"password_store": "basic"}


def _with_storage(pkg, storage):
    """The package with `storage` in profile.json and the manifest's checksum to match."""
    src = zipfile.ZipFile(io.BytesIO(pkg))
    files = {n: src.read(n) for n in src.namelist()}
    doc = json.loads(files["profile.json"])
    files["profile.json"] = json.dumps({**doc, "storage": {**doc["storage"], **storage}}).encode()
    manifest = json.loads(files["manifest.json"])
    manifest["files"]["profile.json"] = hashlib.sha256(files["profile.json"]).hexdigest()
    files["manifest.json"] = json.dumps(manifest).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)
    return out.getvalue()


async def _wait_job(api, job_id):
    for _ in range(200):
        j = (await api.get(f"/jobs/{job_id}")).json()
        if j["status"] in {"succeeded", "failed"}:
            return j
        await asyncio.sleep(0.05)
    raise AssertionError("job did not finish")


async def test_delete_keeps_snapshots_and_exports_unless_asked(api, container):
    data = container.settings.data_dir

    async def with_backups(name):
        pid = (await api.post("/profiles", json={"name": name})).json()["id"]
        (container.profiles.paths(pid).user_data / "Cookies").write_text("secret")
        assert (await api.post(f"/profiles/{pid}/snapshot", json={})).status_code == 201
        exp = (await api.post(f"/profiles/{pid}/export", json={"include_user_data": True})).json()
        return pid, data / "exports" / exp["file"]

    kept, kept_pkg = await with_backups("keep")
    r = (await api.delete(f"/profiles/{kept}")).json()
    assert r["backups"] == {"snapshots": 1, "exports": 1, "deleted": False}
    assert kept_pkg.is_file() and len(list((data / "snapshots" / kept).glob("*.tar.gz"))) == 1

    gone, gone_pkg = await with_backups("gone")
    # another profile's export under a name that looks like this profile's: matched by its manifest, so kept
    lookalike = gone_pkg.with_name(f"other-{gone[:8]}.ldsprofile")
    lookalike.write_bytes(kept_pkg.read_bytes())
    r = (await api.delete(f"/profiles/{gone}", params={"delete_backups": True})).json()
    assert r["backups"] == {"snapshots": 1, "exports": 1, "deleted": True}
    assert not gone_pkg.exists() and not (data / "snapshots" / gone).exists() and lookalike.is_file()
    assert kept_pkg.is_file()  # someone else's backups stay

    bulk, bulk_pkg = await with_backups("bulk")
    job = (await api.post("/profiles/bulk", json={"ids": [bulk], "action": "delete", "delete_backups": True})).json()
    assert (await _wait_job(api, job["job_id"]))["result"]["failed"] == 0
    assert not bulk_pkg.exists() and not (data / "snapshots" / bulk).exists()


NOW = 1_800_000_000


def test_cookie_files_parse_both_formats_and_explain_skipped_rows():
    fmt, got, skipped = cookies.parse(json.dumps([
        {"name": "sid", "value": "1", "domain": ".example.org", "path": "/", "expires": NOW + 10, "secure": True,
         "httpOnly": True, "sameSite": "None", "session": False, "size": 4},  # Storage.getCookies
        {"name": "ext", "value": "2", "domain": "example.org", "expirationDate": NOW + 10, "sameSite": "no_restriction",
         "hostOnly": True},  # a browser-extension export
        {"name": "chips", "value": "3", "domain": "w.example", "partitionKey":
            {"topLevelSite": "https://top.example", "hasCrossSiteAncestor": False}, "expires": -1},
        {"name": "old", "value": "x", "domain": "example.org", "expires": 1000},
        {"name": "bad", "value": "x", "domain": "exa mple.org"},
        {"name": "ss", "value": "x", "domain": "a.org", "sameSite": "sideways"},
    ]).encode())  # fmt: skip
    assert fmt == "json" and [c["name"] for c in got] == ["sid", "ext", "chips"]
    assert got[0] == {"name": "sid", "value": "1", "domain": ".example.org", "path": "/", "secure": True,
                      "httpOnly": True, "expires": NOW + 10.0, "sameSite": "None"}  # fmt: skip
    assert got[1]["sameSite"] == "None" and got[1]["domain"] == "example.org"  # host-only stays host-only
    assert "expires" not in got[2] and got[2]["partitionKey"]["topLevelSite"] == "https://top.example"
    assert [(s["row"], s["reason"]) for s in skipped] == [
        (4, "expired"), (5, "bad domain 'exa mple.org'"), (6, "bad sameSite 'sideways'")
    ]  # fmt: skip

    text, omitted = cookies.to_netscape([*got[:3], {"name": "s", "value": "v", "domain": "h.org", "path": "/",
                                                    "expires": -1, "session": True}])  # fmt: skip
    assert omitted == 1 and "not encrypted" in text and "1 partitioned" in text
    assert f"#HttpOnly_.example.org\tTRUE\t/\tTRUE\t{NOW + 10}\tsid\t1" in text
    fmt, back, skipped = cookies.parse(text.encode() + b"broken line\n")
    assert fmt == "netscape" and skipped == [{"row": 7, "reason": "expected 7 tab-separated fields"}]
    assert [(c["name"], c["domain"], c["httpOnly"], "expires" in c) for c in back] == [
        ("sid", ".example.org", True, True), ("ext", "example.org", False, True), ("s", "h.org", False, False)
    ]  # fmt: skip

    fmt, neg, skipped = cookies.parse(b"example.org\tFALSE\t/\tFALSE\t-1\tsess\tval\n")
    assert fmt == "netscape" and skipped == [] and len(neg) == 1 and "expires" not in neg[0]

    with pytest.raises(LdsError) as e:
        cookies.parse(b"[" + b" " * cookies.MAX_FILE + b"]")
    assert e.value.status == 413
    with pytest.raises(LdsError):
        cookies.parse(b'{"cookies": 1}')


async def test_cookie_preview_works_stopped_and_apply_needs_a_running_browser(api):
    pid = (await api.post("/profiles", json={"name": "c"})).json()["id"]
    files = {"file": ("cookies.txt", b"127.0.0.1\tFALSE\t/\tFALSE\t0\tk\tv\n")}
    r = await api.post(f"/profiles/{pid}/cookies/import", files=files, data={"dry_run": "true"})
    body = r.json()
    assert r.status_code == 200 and body["cookies"] == 1 and body["domains"] == {"127.0.0.1": 1}
    assert "not encrypted" in body["warnings"][0]
    r = await api.post(f"/profiles/{pid}/cookies/import", files=files)
    assert r.status_code == 409 and r.json()["code"] == "not_running"
    r = await api.get(f"/profiles/{pid}/cookies", params={"format": "netscape"})
    assert r.status_code == 409 and r.json()["code"] == "not_running"


async def test_cookie_import_counts_only_cookies_that_read_back(container, monkeypatch):
    """Chromium's Storage.setCookies reports success also for cookies its store then refuses."""
    store: list[dict] = []

    async def cdp(profile_id, method, params):
        if method == "Storage.setCookies":  # as the cookie store: SameSite=None needs Secure
            store.extend(c for c in params["cookies"] if c.get("sameSite") != "None" or c["secure"])
            return {}
        return {"cookies": store}

    mgr = container.extras["cookies"]
    monkeypatch.setattr(mgr, "_running", lambda pid: container.profiles.get(pid))
    monkeypatch.setattr(mgr, "_cdp", cdp)
    pid = (await container.profiles.create(ProfileCreate(name="c"))).id
    data = json.dumps([{"name": "ok", "value": "1", "domain": "a.org", "sameSite": "None", "secure": True},
                       {"name": "none", "value": "1", "domain": "a.org", "sameSite": "None"}]).encode()  # fmt: skip
    res = await mgr.import_file(pid, data)
    assert res["imported"] == 1 and [(f["name"], f["reason"]) for f in res["failed"]] == [("none", cookies.REFUSED)]


def test_cli_profile_create_sends_only_what_the_file_sets(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(cli, "Client", lambda settings: SimpleNamespace(call=lambda *a, **kw: sent.append(kw["json"])))
    (tmp_path / "p.json").write_text(json.dumps({"name": "x", "storage": {"password_store": "basic"}}))
    cli.cmd_profile(build_parser().parse_args(["profile", "create", "--config", str(tmp_path / "p.json")]), None)
    assert sent[0]["storage"] == {"password_store": "basic"}  # the server gives a new profile its defaults


def test_cli_profile_commands():
    a = build_parser().parse_args(["profile", "delete", "p1", "--delete-backups"])
    assert a.action == "delete" and a.delete_backups is True
    a = build_parser().parse_args(["profile", "cookies-export", "p1", "--format", "netscape", "-o", "c.txt"])
    assert (a.format, a.output) == ("netscape", "c.txt")
    assert build_parser().parse_args(["profile", "cookies-import", "p1", "c.txt", "--dry-run"]).dry_run is True


@pytest.mark.parametrize("expiry", [b"-2", b"-" + b"9" * 5000, b"9" * 400], ids=["negative", "long", "overflow"])
def test_invalid_netscape_expiry_skips_only_that_row(expiry):
    row = b"example.org\tFALSE\t/\tFALSE\t%s\tsess\tval\n"
    fmt, accepted, skipped = cookies.parse(row % expiry + row % b"-1")
    assert fmt == "netscape" and len(accepted) == 1 and "expires" not in accepted[0]
    assert [item["row"] for item in skipped] == [1]


async def test_bulk_profile_export_records_the_requesting_actor(container):
    pid = (await container.profiles.create(ProfileCreate(name="export"))).id
    job = await container.jobs.submit("profiles.bulk", {"action": "export", "ids": [pid], "actor": "operator"})
    done = await container.jobs.wait(job.id, 10)
    assert done.status == "succeeded" and done.result["failed"] == 0
    events = [event for event in await container.audit.list(20, None) if event.action == "profile.export"]
    assert [(event.target_id, event.actor) for event in events] == [(pid, "operator")]


async def test_cookie_import_skips_empty_writes(container, monkeypatch):
    methods = []

    async def cdp(_pid, method, _params):
        methods.append(method)
        return {}

    mgr = container.extras["cookies"]
    monkeypatch.setattr(mgr, "_running", container.profiles.get)
    monkeypatch.setattr(mgr, "_cdp", cdp)
    pid = (await container.profiles.create(ProfileCreate(name="empty"))).id
    result = await mgr.import_file(pid, b"invalid row\n")
    assert result["skipped_count"] == 1 and result["imported"] == 0
    assert "Storage.setCookies" not in methods
