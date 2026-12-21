import asyncio
import sys

import pytest


async def test_profile_crud_clone_archive_and_validation(api):
    r = await api.post("/profiles", json={"name": "Win QA", "template_id": "desktop-windows", "tags": ["qa"],
                                          "group_name": "team-a"})
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["runtime"] == "chromium" and p["environment"]["platform"] == "Win32"
    assert p["validation_state"] in {"valid", "warning"}
    # only a verified LDS build runs (stock Chromium is not supported): its patch applies the UA metadata
    assert p["compatibility"]["params"]["user_agent"] == "NATIVE (LDS patch)"

    r = await api.post("/profiles", json={"name": "Phone", "template_id": "android-chrome-phone"})
    assert r.json()["runtime"] == "chromium_mobile"

    bad = await api.patch(f"/profiles/{p['id']}", json={"environment": {"viewport": {"width": 3000, "height": 900},
                                                                         "screen": {"width": 1920, "height": 1080}}})
    assert bad.json()["validation_state"] == "invalid"
    r = await api.post(f"/profiles/{p['id']}/start")
    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert (await api.get(f"/profiles/{p['id']}")).json()["status"] == "ERROR"
    await api.patch(f"/profiles/{p['id']}", json={"environment": {"languages": ["de-DE", "de"]}})

    clones = (await api.post(f"/profiles/{p['id']}/clone", json={"count": 3, "name": "Copy"})).json()
    assert [c["name"] for c in clones] == ["Copy 1", "Copy 2", "Copy 3"]
    assert clones[0]["environment"]["languages"] == ["de-DE", "de"]

    assert (await api.get("/profiles", params={"group": "team-a"})).json()["total"] == 4
    assert (await api.get("/profiles", params={"q": "Copy"})).json()["total"] == 3
    await api.post(f"/profiles/{clones[0]['id']}/archive")
    assert (await api.get("/profiles", params={"q": "Copy"})).json()["total"] == 2
    assert (await api.get("/profiles", params={"archived": True})).json()["total"] == 1
    r = await api.post(f"/profiles/{clones[0]['id']}/start")
    assert r.status_code == 409

    r = await api.post("/profiles", json={"name": "x", "network_id": "nope"})
    assert r.status_code == 422 and r.json()["code"] == "bad_reference"
    assert (await api.delete(f"/profiles/{clones[1]['id']}")).status_code == 200
    assert (await api.get(f"/profiles/{clones[1]['id']}")).status_code == 404


async def test_bulk_job_moves_groups_and_reports_progress(api):
    ids = [(await api.post("/profiles", json={"name": f"b{i}"})).json()["id"] for i in range(5)]
    job = (await api.post("/profiles/bulk", json={"ids": [*ids, "missing"], "action": "move_group",
                                                  "group_name": "moved"})).json()
    for _ in range(100):
        j = (await api.get(f"/jobs/{job['job_id']}")).json()
        if j["status"] in {"succeeded", "failed"}:
            break
        await asyncio.sleep(0.05)
    assert j["status"] == "succeeded" and j["result"]["failed"] == 1
    assert (await api.get("/profiles", params={"group": "moved"})).json()["total"] == 5


async def test_templates_and_capabilities(api):
    tpls = {t["id"]: t for t in (await api.get("/device-templates")).json()}
    ios = tpls["ios-safari-compat"]
    assert ios["compatibility"]["compatibility_preset"] is True
    assert "Chromium" in ios["name"] and "not Safari" in ios["data"]["description"]  # never presented as Safari
    p = (await api.post("/profiles", json={"name": "iOS UA", "template_id": "ios-safari-compat"})).json()
    if p["validation_state"] != "invalid":  # no Chromium build: nothing else is validated
        mismatch = next(i for i in p["validation"]["issues"] if i["code"] == "engine_mismatch")
        assert mismatch["level"] == "warning" and "userAgentData" in mismatch["message"]
    assert tpls["android-avd-pixel"]["backend"] == "android_avd"
    r = await api.post("/device-templates/import", files={"file": ("t.yaml", b"schema_version: 1\nid: my-dev\n"
                       b"name: Mine\nkind: custom\nbackend: chromium_desktop\nos: linux\n")})
    assert r.status_code == 201
    r = await api.post("/device-templates/import", files={"file": ("t.yaml", b"id: desktop-linux\nname: x\n"
                       b"kind: custom\nbackend: chromium_desktop\nos: linux\n")})
    assert r.status_code == 409
    caps = {c["feature"]: c for c in (await api.get("/capabilities")).json()["capabilities"]}
    assert caps["network.udp_over_http_connect"]["status"] == "UNSUPPORTED"
    events = (await api.get("/events")).json()
    assert any(e["action"] == "template.import" for e in events)


async def test_scheduled_bulk_action_waits_for_not_before(api):
    from datetime import UTC, datetime, timedelta

    ids = [(await api.post("/profiles", json={"name": f"sched{i}"})).json()["id"] for i in range(2)]
    when = (datetime.now(UTC) + timedelta(seconds=2)).isoformat()
    job = (await api.post("/profiles/bulk", json={"ids": ids, "action": "archive", "not_before": when})).json()
    await asyncio.sleep(0.8)
    assert (await api.get(f"/jobs/{job['job_id']}")).json()["status"] == "queued"
    for _ in range(80):
        j = (await api.get(f"/jobs/{job['job_id']}")).json()
        if j["status"] == "succeeded":
            break
        await asyncio.sleep(0.1)
    assert j["status"] == "succeeded" and datetime.fromisoformat(j["started_at"]) >= datetime.fromisoformat(when)
    assert (await api.get("/profiles", params={"archived": True})).json()["total"] == 2


async def test_new_profiles_turn_off_chromium_background_networking_copies_keep_theirs(api, container):
    from lds.schemas.profile import ProfileCreate

    new = (await api.post("/profiles", json={"name": "new", "template_id": "desktop-windows"})).json()
    # a stored template is a full dump: only the body's own keys count as set, so the template gets the defaults too
    assert new["environment"]["disable_background_networking"] is True and new["environment"]["block_trackers"] is True
    vm = (await api.post("/profiles", json={"name": "vm", "runtime": "android_avd"})).json()  # no switches, no gateway
    assert not vm["environment"]["disable_background_networking"] and not vm["environment"]["block_trackers"]
    off =(await api.post("/profiles", json={"name": "off", "environment": {"disable_background_networking": False}}))
    assert off.json()["environment"]["disable_background_networking"] is False
    # a config file (YAML/JSON/TOML/CSV) describes a new profile too: the same default, unless the file sets it
    yml = b"profiles:\n  - name: Y1\n  - name: Y2\n    environment: {disable_background_networking: false}\n"
    r = (await api.post("/imports/profiles", files={"file": ("p.yaml", yml)})).json()
    got = [(await api.get(f"/profiles/{x['id']}")).json()["environment"]["disable_background_networking"]
           for x in r["created"]]
    assert got == [True, False]
    # created inside LDS (package import, Device Lab, clone): the body's values, here the schema defaults
    imported = await container.profiles.create(ProfileCreate(name="imported"))
    assert imported.environment["disable_background_networking"] is False
    assert imported.storage["third_party_cookies"] == "allow"  # the schema's (Chromium's), not the new-profile block
    clone = (await api.post(f"/profiles/{imported.id}/clone", json={})).json()[0]
    assert clone["environment"]["disable_background_networking"] is False


async def test_new_profiles_with_a_font_set_choose_substitutions_by_default(api, container):
    from lds.schemas.profile import ProfileCreate

    body = {"name": "Font defaults", "environment": {"fonts": {"families": ["Arial"]}}}
    response = await api.post("/profiles", json=body)
    assert response.status_code == 201 and response.json()["environment"]["fonts"]["auto_substitute"] is True
    imported = await container.profiles.create(ProfileCreate.model_validate(body))
    assert imported.environment["fonts"]["auto_substitute"] is False

    body["environment"]["fonts"]["auto_substitute"] = False
    response = await api.post("/profiles", json=body)
    assert response.status_code == 201 and response.json()["environment"]["fonts"]["auto_substitute"] is False


EVERY_PROTECTION = {
    "noise": "profile", "webgl_identity": {"mode": "masked"}, "webgl": "auto",
    "global_privacy_control": True, "strip_tracking_params": True, "battery": "fixed", "netinfo": "4g",
    "block_trackers": True, "disable_background_networking": True, "block_sensors": True,
    "webrtc_policy": "auto", "webgpu": "disabled", "quic": True,  # every profile's (WebRTC auto: R3)
}  # fmt: skip


async def test_new_browser_profiles_get_every_protection_copies_and_vms_do_not(api, container):
    """A new browser profile (POST /profiles, a template, a config file) gets every
    protection unless its body sets one; an Android VM, a clone, a package and a Device Lab session do not."""
    from lds.schemas.profile import ProfileCreate

    def picked(env):
        return {k: env.get(k) for k in EVERY_PROTECTION}

    for body in ({"name": "plain"}, {"name": "tpl", "template_id": "desktop-windows"}):
        new = (await api.post("/profiles", json=body)).json()
        assert picked(new["environment"]) == EVERY_PROTECTION, body
        assert new["storage"]["third_party_cookies"] == "block" and len(new["environment"]["noise_seed"]) == 32
    yml = b"profiles:\n  - name: Y1\n  - name: Y2\n    environment: {webrtc_policy: 'off', quic: false}\n"
    created = (await api.post("/imports/profiles", files={"file": ("p.yaml", yml)})).json()["created"]
    made = [(await api.get(f"/profiles/{x['id']}")).json()["environment"] for x in created]
    assert picked(made[0]) == EVERY_PROTECTION
    assert picked(made[1]) == {**EVERY_PROTECTION, "webrtc_policy": "off", "quic": False}  # the file's own
    own = (await api.post("/profiles", json={"name": "own", "environment": {"noise": "device", "webgl_identity": None}}))
    assert (own.json()["environment"]["noise"], own.json()["environment"].get("webgl_identity")) == ("device", None)
    # an Android VM gets none of them: it takes no Chromium switch or pref and has no LDS gateway
    vm = (await api.post("/profiles", json={"name": "vm", "runtime": "android_avd"})).json()
    assert vm["environment"]["noise"] == "device" and "webgl_identity" not in vm["environment"]
    assert vm["environment"]["quic"] is True
    assert vm["storage"].get("third_party_cookies") != "block"
    # created inside LDS (a package import, a Device Lab session, a clone): the schema defaults, as stored profiles
    inner = await container.profiles.create(ProfileCreate(name="inner"))
    assert inner.environment["noise"] == "device" and "webgl_identity" not in inner.environment
    assert inner.environment["webgl"] == "auto"  # WebGL auto is every profile's
    assert inner.environment["webrtc_policy"] == "auto" and inner.environment["quic"]  # all profiles
    clone = (await api.post(f"/profiles/{inner.id}/clone", json={})).json()[0]
    assert picked(clone["environment"]) == picked(inner.environment)


def test_migration_moves_stored_profiles_to_the_webrtc_and_quic_defaults(tmp_path):
    """The old defaults (WebRTC off or default_public_interface_only, quic false) become the
    new ones in place, in profiles and templates; a policy chosen otherwise stays. 0009 then moves
    disable_non_proxied_udp, the default 0003 wrote, to auto."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from lds.models.db import MIGRATIONS_DIR, migrate
    from lds.models.orm import DeviceTemplate, Profile

    path = tmp_path / "lds.db"
    migrate(path)
    old = {"off": "auto", "default_public_interface_only": "auto", "default": "default", "disable_non_proxied_udp": "auto"}
    engine = create_engine(f"sqlite:///{path}")
    with Session(engine) as s:
        for policy in old:
            env = {"webrtc_policy": policy, "quic": False, "noise": "profile"}
            s.add(Profile(id=policy, name=policy, environment=env))
        tpl = {"id": "t", "environment": {"webrtc_policy": "off", "quic": False}}
        s.add(DeviceTemplate(id="t", name="t", kind="desktop", backend="chromium_desktop", os="linux", data=tpl))
        s.commit()
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{path}")
    command.downgrade(cfg, "0002")  # data only: nothing written back
    command.upgrade(cfg, "head")
    with Session(engine) as s:  # webgl auto: 0004_gpu after it
        for policy, now in old.items():
            assert s.get(Profile, policy).environment == {"webrtc_policy": now, "noise": "profile", "webgl": "auto"}
        tpl_env = {"webrtc_policy": "auto", "webgl": "auto"}
        assert s.get(DeviceTemplate, "t").data["environment"] == tpl_env
    engine.dispose()


def test_migration_drops_what_compatibility_branches_read(tmp_path):
    """0008 (no compatibility branches): a profile stored without third_party_cookies gets
    "allow", what it ran with; network configs lose ssh.local_forwards and kill_switch; stock build rows an earlier
    LDS discovered go, and a profile pinned to one gets the default build."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from lds.models.db import MIGRATIONS_DIR, migrate
    from lds.models.orm import BrowserBuild, NetworkConfig, Profile

    path = tmp_path / "lds.db"
    migrate(path)
    engine = create_engine(f"sqlite:///{path}")
    ssh = {"host": "h", "port": 22, "username": "u", "auth": "agent", "local_forwards": [{"listen_port": 9000}]}
    with Session(engine) as s:
        s.add(BrowserBuild(id="sys", name="c", path="/usr/bin/chromium", version="157.0.1.2", major=157, source="system"))
        s.add(BrowserBuild(id="lds", name="l", path="/opt/x/chrome", version="157.0.1.2", major=157, source="lds"))
        s.add(Profile(id="old", name="old", storage={"password_store": "basic"}, browser_build_id="sys"))
        s.add(Profile(id="new", name="new", storage={"third_party_cookies": "block"}, browser_build_id="lds"))
        s.add(NetworkConfig(id="n", name="n", kind="ssh", config={"ssh": ssh, "kill_switch": False}))
        s.commit()
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{path}")
    command.downgrade(cfg, "0007")
    command.upgrade(cfg, "head")
    with Session(engine) as s:
        old, new = s.get(Profile, "old"), s.get(Profile, "new")
        assert old.storage == {"password_store": "basic", "third_party_cookies": "allow"}
        assert new.storage == {"third_party_cookies": "block"} and new.browser_build_id == "lds"
        assert old.browser_build_id is None and s.get(BrowserBuild, "sys") is None
        assert s.get(NetworkConfig, "n").config == {"ssh": {k: v for k, v in ssh.items() if k != "local_forwards"}}
    engine.dispose()


async def test_a_template_keeps_its_webgl_backend(api):
    """WebGL auto is the schema default, not a new-profile protection: a template's own backend stays."""
    for webgl in ("disabled", "swiftshader", "gpu"):
        tpl = {"id": f"t-{webgl}", "name": webgl, "kind": "custom", "backend": "chromium_desktop", "os": "linux"}
        r = await api.post("/device-templates", json={**tpl, "environment": {"webgl": webgl}})
        assert r.status_code in (200, 201), r.text
        p = (await api.post("/profiles", json={"name": webgl, "template_id": tpl["id"]})).json()
        assert p["environment"]["webgl"] == webgl and p["environment"]["webgl_identity"] == {"mode": "masked"}


async def test_patching_one_environment_key_keeps_the_others(api):
    """A client that PATCHes one key must not turn a new profile's protections back to the schema defaults."""
    p = (await api.post("/profiles", json={"name": "keep", "environment": {"languages": ["de-DE", "de"]}})).json()
    r = await api.patch(f"/profiles/{p['id']}", json={"environment": {"timezone": "UTC"}})
    env = r.json()["environment"]
    assert env["timezone"] == "UTC" and {k: env.get(k) for k in EVERY_PROTECTION} == EVERY_PROTECTION
    assert env["noise_seed"] == p["environment"]["noise_seed"]
    assert (env["languages"], env["locale"]) == (["de-DE", "de"], "de-DE")  # not the schema default's en-US
    env = (await api.patch(f"/profiles/{p['id']}", json={"environment": {"languages": ["fr-FR"]}})).json()["environment"]
    assert env["locale"] == "fr-FR" and env["timezone"] == "UTC"  # a locale left out follows the new languages
    env = (await api.patch(f"/profiles/{p['id']}", json={"environment": {"locale": "fr-CA"}})).json()["environment"]
    assert (env["languages"], env["locale"]) == (["fr-FR"], "fr-CA")
    # an explicit null still unsets a key (and a null seed draws a new one)
    env = (await api.patch(f"/profiles/{p['id']}", json={"environment": {"webgl_identity": None, "noise_seed": None}}))
    env = env.json()["environment"]
    assert "webgl_identity" not in env and env["timezone"] == "UTC" and env["webrtc_policy"] == "auto"
    assert env["noise_seed"] != p["environment"]["noise_seed"]


@pytest.mark.skipif(sys.platform != "linux", reason="a Linux host's case: its fc-list and /var/tmp")
async def test_profiles_with_the_hosts_identity_show_the_linux_desktop_fonts_where_it_lacks_them(
    api, container, monkeypatch, tmp_path
):
    """At launch for every profile: a host with few font families (here: DejaVu only) gives a profile without a
    font set that keeps its identity its own families plus the Linux desktop ones the font library has, through the
    profile's fontconfig; nothing is stored in the profile. Another identity, an own set, a host that has the set, a
    library without them and a host family name no set can hold keep the host's fonts as they are."""
    import shutil
    import subprocess
    import sys
    import xml.etree.ElementTree as ET

    from lds.services import font_presets
    from tests.unit.test_profile_noise_config import _fake_build

    monkeypatch.setattr(sys, "platform", "linux")
    host = {"DejaVu Sans", "DejaVu Serif", "DejaVu Sans Mono"}  # installed here: the spec's fc-list check finds them
    lab = container.extras["device_lab"]
    assert container.browsers.font_library is lab.fonts

    def fake(system, available):  # the host's fc-list; the cached system fonts plus the library
        async def sys_fams():
            return set(system)

        async def lib_fams(_platform=None):
            return set(available)

        monkeypatch.setattr(font_presets, "installed_families", sys_fams)
        monkeypatch.setattr(lab.fonts, "available_families", lib_fams)

    feats = ["user_agent", "profile_noise", "profile_noise_readback", "webgl_identity", "webrtc_off", "battery_fixed",
             "strip_tracking_params"]  # profile_noise_readback: a new profile's getImageData noise
    build = await _fake_build(container, tmp_path, feats)

    async def fontconfig(body):
        p = (await api.post("/profiles", json={"browser_build_id": build, **body})).json()
        assert ("fonts" in p["environment"]) == ("fonts" in body.get("environment", {})), p["environment"]
        prof = await container.profiles.get(p["id"])
        # SwiftShader: the Windows identity's masked WebGL has no bucket for this host's GPU otherwise
        prof.environment = {**prof.environment, "webgl": "swiftshader"}
        spec, _ = await container.browsers._build_spec(prof)
        conf = spec.env.get("FONTCONFIG_FILE")
        return open(conf).read() if conf else None

    fake(host, host | {"Noto Color Emoji", "noto sans", "Roboto"})  # Roboto: no Linux desktop family, never added
    want = sorted(host | {"Noto Color Emoji", "Noto Sans"})  # only fonts pages can see
    for body in ({"name": "plain"}, {"name": "linux", "template_id": "desktop-linux"}):
        conf = await fontconfig(body)
        assert conf and all(f"<string>{f}</string>" in conf for f in want) and "Roboto" not in conf, conf
    assert (await api.get("/profiles/font-presets")).json()["host_identity"]["families"] == want
    # another OS's identity: its OS's preset, this host's fonts only as hidden fallbacks, never under their own names
    with monkeypatch.context() as inventory:
        inventory.setattr("lds.devicelab.fonts.parse_families", lambda _text: host | {"Liberation Sans"})
        win = await fontconfig({"name": "win", "template_id": "desktop-windows"})
    hidden = '</string></test><edit name="family" mode="assign" binding="same"><string>LDS Hidden Family</string>'
    assert win
    rules = ET.fromstring(win).findall("match[@target='pattern']")
    aliases = {
        m.findtext("test/string"): m.findtext("edit/string")
        for m in rules
        if m.find("edit[@mode='prepend']") is not None
    }
    assert aliases.get("Arial") == "Liberation Sans", win
    if shutil.which("fc-pattern"):
        conf = tmp_path / "windows.conf"
        conf.write_text(win)
        resolved = subprocess.check_output(
            ["fc-pattern", "-c", "-f", "%{family[0]}", "Arial"],
            env={"FONTCONFIG_FILE": str(conf)},
            text=True,
        )
        assert resolved == "Liberation Sans"
    assert f"<string>Liberation Sans{hidden}" in win, win
    assert all(
        f'<patelt name="family"><string>{f}</string></patelt>' not in win or f"<string>{f}{hidden}" in win
        for f in host
    ), win
    ua = {"name": "ua", "environment": {"user_agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/{major}.0.0.0"}}
    assert await fontconfig(ua) is None
    own = await fontconfig({"name": "own", "environment": {"fonts": {"families": ["DejaVu Serif"]}}})
    assert own and "<string>DejaVu Serif</string>" in own and "Noto" not in own

    desktop = set(font_presets.LINUX_DESKTOP)
    odd = {*host, "Fira & Friends"}  # FontSet refuses & < > " and backslashes: no set rather than a 500
    for system, available in ((desktop, desktop), (host, host), (odd, odd | {"Noto Color Emoji"})):
        fake(system, available)
        assert await fontconfig({"name": "bare"}) is None, system
        assert (await api.get("/profiles/font-presets")).json()["host_identity"] is None


async def test_a_template_font_set_reaches_the_profile(api):
    tpl = {"id": "my-fonts", "name": "My fonts", "kind": "custom", "backend": "chromium_desktop", "os": "linux",
           "environment": {"fonts": {"families": ["DejaVu Sans", "Arial"]}}}
    assert (await api.post("/device-templates", json=tpl)).status_code in (200, 201)
    p = (await api.post("/profiles", json={"name": "t", "template_id": "my-fonts"})).json()
    assert p["environment"]["fonts"]["families"] == ["DejaVu Sans", "Arial"]


def test_the_doctor_check_names_the_missing_linux_desktop_fonts():
    from lds.services.font_presets import LINUX_DESKTOP, desktop_fonts_check

    status, message, hint = desktop_fonts_check({"DejaVu Sans", "DejaVu Serif", "DejaVu Sans Mono", "noto color emoji"})
    assert status == "warning" and "Liberation Sans" in message and "Noto Color Emoji" not in message
    assert hint and "fonts-liberation" in hint and "font library" in hint
    assert desktop_fonts_check(set(LINUX_DESKTOP))[0] == "ok"


async def test_font_presets_and_this_machines_families(api, container, monkeypatch):
    from lds.runtime.browser.android_fonts import RELEASES
    from lds.services.font_presets import android_font_set

    body = (await api.get("/profiles/font-presets")).json()
    # Android's set where this host has its fonts.xml's files (Roboto, Noto: a Linux host; Windows has none)
    android = {"android"} if await android_font_set(RELEASES[-1], container.extras["device_lab"].fonts) else set()
    assert {p["id"] for p in body["presets"]} == {"windows-11", "macos", "linux"} | android
    assert body["available"] == sorted(body["available"])
    import shutil

    if shutil.which("fc-list"):  # the system fonts fontconfig lists (the editor marks the rest missing)
        assert body["available"]
    # the editor's preview of automatic substitutions: the launch's own rule (font_presets.similar_substitutions)
    async def available(_platform=None):
        return {"DejaVu Sans Mono", "Liberation Sans", "DejaVu Serif"}

    monkeypatch.setattr(container.extras["device_lab"].fonts, "available_families", available)
    families = ["Menlo", "Arial", "Helvetica Neue", "DejaVu Serif"]
    r = await api.post("/profiles/font-substitutions", json={"families": families})
    assert r.status_code == 200, r.text
    assert r.json()["substitutions"] == {
        "Menlo": {"family": "DejaVu Sans Mono", "how": "mono"},
        "Arial": {"family": "Liberation Sans", "how": "metric"},
        "Helvetica Neue": {"family": "Liberation Sans", "how": "sans"},
    }
    bad = await api.post("/profiles/font-substitutions", json={"families": "Arial"})
    assert bad.status_code == 422 and bad.json()["code"] == "invalid_families"


async def test_clone_with_user_data_refuses_in_use_lock(api, container):
    import os

    from lds.core.paths import try_lock

    p = (await api.post("/profiles", json={"name": "locked-clone"})).json()
    lock_path = container.profiles.paths(p["id"]).lock
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        assert try_lock(fd)
        r = await api.post(f"/profiles/{p['id']}/clone", json={"include_user_data": True})
        assert r.status_code == 409 and "in use" in r.json()["message"]
        r = await api.post(f"/profiles/{p['id']}/archive")
        assert r.status_code == 409 and r.json()["code"] == "conflict"
    finally:
        os.close(fd)


async def test_the_migration_gives_the_brand_lists_lds_wrote_to_the_build(api, container):
    """Lists of only Chromium and a GREASE entry (Chromium 131's, from the templates, Device Lab and the editor of
    earlier versions) and an empty list next to one are dropped, so the build sends its own; both lists empty (a
    non-Chromium identity) and a list with another brand stay."""
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from lds.models.db import MIGRATIONS_DIR
    from lds.models.orm import DeviceTemplate, Profile

    old = [{"brand": "Chromium", "version": "{major}"}, {"brand": "Not_A Brand", "version": "24"}]
    old_full = [{"brand": "Chromium", "version": "{full}"}, {"brand": "Not_A Brand", "version": "24.0.0.0"}]
    chrome = [{"brand": "Google Chrome", "version": "{major}"}, {"brand": "Not_A Brand", "version": "24"}]
    cases = {  # stored lists -> lists after the migration (None: left to the build)
        "template": ((old, old_full), (None, None)),
        "tablet": ((old, []), (None, None)),
        "safari": (([], []), ([], [])),
        "chrome": ((chrome, []), (chrome, None)),
    }
    ids = {}
    for name, ((brands, full), _) in cases.items():
        ch = {"brands": brands, "full_version_list": full, "platform": "Windows", "platform_version": "15.0.0"}
        ids[name] = (await api.post("/profiles", json={"name": name, "environment": {"client_hints": ch}})).json()["id"]
    tpl = {"id": "old-win", "name": "Old", "kind": "custom", "backend": "chromium_desktop", "os": "windows",
           "environment": {"client_hints": {"brands": old, "full_version_list": old_full, "platform": "Windows"}}}
    assert (await api.post("/device-templates", json=tpl)).status_code in (200, 201)

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{container.settings.db_path}")
    rev = next(r for r in ScriptDirectory.from_config(cfg).walk_revisions() if "brand lists" in (r.doc or ""))
    await asyncio.to_thread(command.downgrade, cfg, rev.down_revision)
    await asyncio.to_thread(command.upgrade, cfg, "head")

    async with container.db.session() as s:
        for name, (_, want) in cases.items():
            ch = (await s.get(Profile, ids[name])).environment["client_hints"]
            assert (ch.get("brands"), ch.get("full_version_list")) == want, name
            assert ch["platform"] == "Windows", name
        ch = (await s.get(DeviceTemplate, "old-win")).data["environment"]["client_hints"]
        assert not {"brands", "full_version_list"} & ch.keys() and ch["platform"] == "Windows", ch


async def test_routes_api_uses_only_the_running_profiles_namespace(api, container, monkeypatch):
    from types import SimpleNamespace

    from lds.schemas.profile import ProfileCreate

    seen = []

    async def routes(profile_id):
        seen.append(profile_id)
        return {"allowed_interfaces": ["lo"], "kind": "none"}

    monkeypatch.setitem(container.extras, "isolation", SimpleNamespace(routes=routes))
    profile = await container.profiles.create(ProfileCreate(name="offline", isolation="os"), actor="test")
    path = f"/profiles/{profile.id}/network/routes"
    assert (await api.get(path)).status_code == 409 and seen == []
    await container.profiles.set_status(profile.id, "RUNNING", force=True)
    assert (await api.get(path)).json() == {"allowed_interfaces": ["lo"], "kind": "none"}
    assert seen == [profile.id]
