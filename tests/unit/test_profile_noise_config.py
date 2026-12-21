"""Per-profile noise and GPU identity in LDS (farbling spec v2 §11 backend, §12 U1-U9): the seed's lifecycle,
the switches a build gets, consistency statuses, the fail-closed start and the Device Lab rows."""

import base64
import hashlib
import json
import re

import pytest
from pydantic import ValidationError

from lds.core.errors import LdsError
from lds.devicelab.report import build_report
from lds.devicelab.resolve import MASKED, HostInfo, resolve
from lds.devicelab.schemas import DeviceSnapshotDoc, LabProfileCreate
from lds.models.orm import BrowserBuild, Profile
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig as Env
from lds.schemas.template import DeviceTemplateDoc
from lds.services.consistency import Context, validate
from tests.conftest import schema_env
from tests.unit.test_devicelab_resolve import doc, rows

pytestmark = pytest.mark.usefixtures("x86_host")  # the class rows of a PC with AVX2 and FMA, whatever runs this

SEED = "0123456789abcdef0123456789abcdef"
HEX32 = re.compile(r"^[0-9a-f]{32}$")
WIN_RENDERER = "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002504) Direct3D11 vs_5_0 ps_5_0, D3D11)"
WIN_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
)
ALL = ["user_agent", "client_hints", "platform", "webgl_caps", "webgl_identity", "profile_noise", "audio_arch"]


def switch(flags, name):
    return next((f.split("=", 1)[1] for f in flags if f.startswith(f"--{name}=")), None)


# ---- U1: schema ------------------------------------------------------------------------------------------------------


def test_u1_seed_pattern_noise_mode_and_identity_strings():
    assert Env(noise="profile", noise_seed=SEED).noise_seed == SEED
    assert Env().noise == "device" and Env().noise_seed is None
    for bad in (SEED.upper(), SEED[:-1], SEED + "0", "g" * 32, ""):
        with pytest.raises(ValidationError):
            Env(noise_seed=bad)
    with pytest.raises(ValidationError):
        Env(noise="random")
    ok = Env(webgl_identity={"mode": "device", "unmasked_renderer": "x" * 256, "webgpu": {"vendor": "nvidia"}})
    assert ok.webgl_identity.webgpu.vendor == "nvidia"
    assert Env(webgl_identity={"mode": "device", "webgpu": {"architecture": "ampere"}}).webgl_identity
    assert Env(webgl_identity={"mode": "masked"}).webgl_identity.mode == "masked"
    assert Env(webgl_identity={"mode": "device", "renderer": "Ünïcode GPU ™"}).webgl_identity  # printable, not ASCII
    for bad in (
        {"mode": "device"},
        {"mode": "device", "webgpu": {}},
        {"mode": "device", "renderer": "x" * 257},
        {"mode": "device", "renderer": ""},
        {"mode": "device", "renderer": "a\nb"},
        {"mode": "device", "renderer": "a\x85b"},
        {"mode": "device", "webgpu": {"device": "\x7f"}},
        {"mode": "other"},
        {"mode": "device", "renderer": "r", "extra": "x"},
    ):
        with pytest.raises(ValidationError):
            Env(webgl_identity=bad)


# ---- U2-U4: create, update, clone ------------------------------------------------------------------------------------


async def test_u2_create_draws_a_seed_in_every_mode(api):
    made = [
        (await api.post("/profiles", json={"name": f"p{n}", "environment": env})).json()
        for n, env in enumerate([{}, {"noise": "profile"}, {"noise": "device"}])
    ]
    made.append((await api.post("/profiles", json={"name": "t", "template_id": "desktop-windows"})).json())
    seeds = [p["environment"]["noise_seed"] for p in made]
    assert all(HEX32.match(s) for s in seeds) and len(set(seeds)) == 4
    given = (await api.post("/profiles", json={"name": "g", "environment": {"noise_seed": SEED}})).json()
    assert given["environment"]["noise_seed"] == SEED


async def test_u3_update_keeps_the_seed_unless_replaced_explicitly(api):
    p = (await api.post("/profiles", json={"name": "p", "environment": {"noise": "profile"}})).json()
    seed = p["environment"]["noise_seed"]
    url = f"/profiles/{p['id']}"
    r = (await api.patch(url, json={"environment": {"timezone": "Europe/Oslo", "noise": "profile"}})).json()
    assert r["environment"]["noise_seed"] == seed and r["environment"]["timezone"] == "Europe/Oslo"
    r = (await api.patch(url, json={"environment": {"noise": "device"}})).json()  # switching mode keeps it too
    assert (r["environment"]["noise"], r["environment"]["noise_seed"]) == ("device", seed)
    r = (await api.patch(url, json={"name": "renamed"})).json()
    assert r["environment"]["noise_seed"] == seed
    r = (await api.patch(url, json={"environment": {"noise": "profile", "noise_seed": None}})).json()  # "New seed"
    new = r["environment"]["noise_seed"]
    assert HEX32.match(new) and new != seed
    r = (await api.patch(url, json={"environment": {"noise_seed": SEED}})).json()
    assert r["environment"]["noise_seed"] == SEED
    assert (await api.patch(url, json={"environment": {"noise_seed": "XYZ"}})).status_code == 422


async def test_u4_a_clone_gets_its_own_seed(api):
    p = (await api.post("/profiles", json={"name": "p", "environment": {"noise": "profile"}})).json()
    clones = (await api.post(f"/profiles/{p['id']}/clone", json={"count": 2})).json()
    seeds = {p["environment"]["noise_seed"], *(c["environment"]["noise_seed"] for c in clones)}
    assert len(seeds) == 3 and all(c["environment"]["noise"] == "profile" for c in clones)


# ---- U5: templates ---------------------------------------------------------------------------------------------------


async def test_u5_templates_never_carry_a_seed(api):
    tpl = {
        "id": "seeded",
        "name": "Seeded",
        "kind": "custom",
        "backend": "chromium_desktop",
        "os": "linux",
        "environment": {"noise": "profile", "noise_seed": SEED},
    }
    with pytest.raises(ValidationError, match="noise seed"):
        DeviceTemplateDoc.model_validate(tpl)
    assert (await api.post("/device-templates", json=tpl)).status_code == 422
    tpl["environment"].pop("noise_seed")
    assert (await api.post("/device-templates", json=tpl)).status_code in (200, 201)
    a = (await api.post("/profiles", json={"name": "a", "template_id": "seeded"})).json()
    b = (await api.post("/profiles", json={"name": "b", "template_id": "seeded"})).json()
    assert a["environment"]["noise"] == "profile" and a["environment"]["noise_seed"] != b["environment"]["noise_seed"]


# ---- U6, U6b: export and import --------------------------------------------------------------------------------------


async def _export(api, profile_id):
    exp = (await api.post(f"/profiles/{profile_id}/export", json={})).json()
    return (await api.get(f"/exports/{exp['file']}")).content


async def test_u6_round_trip_keeps_the_seed_and_csv_draws_one(api, tmp_path):
    from lds.core.config import Settings
    from lds.core.container import Container

    src = (await api.post("/profiles", json={"name": "src", "environment": {"noise": "profile"}})).json()
    pkg = await _export(api, src["id"])
    other = Container(Settings(data_dir=tmp_path / "machine-b", port=8765, gpu_probe=False))
    await other.start()
    try:
        res = await other.extras["packages"].import_package(pkg, mode="new")
        got = (await other.profiles.get(res["profile_id"])).environment
        assert (got["noise"], got["noise_seed"]) == ("profile", src["environment"]["noise_seed"])
    finally:
        await other.stop()
    csv = b"name,noise,timezone\nc1,profile,Europe/Oslo\nc2,,\n"
    r = (await api.post("/imports/profiles", files={"file": ("p.csv", csv, "text/csv")})).json()
    made = [(await api.get(f"/profiles/{c['id']}")).json()["environment"] for c in r["created"]]
    assert [e["noise"] for e in made] == ["profile", "profile"]  # a config file makes new profiles: noise on
    assert all(HEX32.match(e["noise_seed"]) for e in made) and made[0]["noise_seed"] != made[1]["noise_seed"]
    doc = json.dumps(
        [
            {"name": "j1", "environment": {"noise_seed": src["environment"]["noise_seed"]}},
            {"name": "j2", "environment": {"noise_seed": SEED}},
            {"name": "j3", "environment": {"noise_seed": SEED}},
        ]
    ).encode()
    r = (await api.post("/imports/profiles", files={"file": ("p.json", doc, "application/json")})).json()
    seeds = [(await api.get(f"/profiles/{c['id']}")).json()["environment"]["noise_seed"] for c in r["created"]]
    assert seeds[0] != src["environment"]["noise_seed"] and seeds[1] == SEED and seeds[2] not in (SEED, seeds[0])


async def test_u6b_import_next_to_the_source_merge_and_replace(api, container):
    src = (await api.post("/profiles", json={"name": "src", "environment": {"noise": "profile"}})).json()
    seed = src["environment"]["noise_seed"]
    pkg = await _export(api, src["id"])
    packages = container.extras["packages"]
    beside = await packages.import_package(pkg, mode="new")
    new_seed = (await container.profiles.get(beside["profile_id"])).environment["noise_seed"]
    assert HEX32.match(new_seed) and new_seed != seed  # next to its source: profiles never share a seed

    target = (await api.post("/profiles", json={"name": "target"})).json()
    await packages.import_package(pkg, mode="merge", target_profile_id=target["id"])
    merged = (await container.profiles.get(target["id"])).environment
    assert merged["noise"] == "profile" and merged["noise_seed"] == target["environment"]["noise_seed"]

    await api.patch(f"/profiles/{src['id']}", json={"environment": {"timezone": "Asia/Tokyo"}})
    await packages.import_package(pkg, mode="replace", target_profile_id=src["id"])
    back = (await container.profiles.get(src["id"])).environment
    assert back["noise_seed"] == seed and "timezone" not in back  # replaced from the package, seed kept

    other = (await api.post("/profiles", json={"name": "other"})).json()
    await packages.import_package(pkg, mode="replace", target_profile_id=other["id"])
    replaced = (await container.profiles.get(other["id"])).environment["noise_seed"]
    assert replaced not in (seed, other["environment"]["noise_seed"])  # the source still has the package's seed


async def test_u6b_replace_takes_the_package_storage_whole(api, container):
    """A package from a profile stored before the storage options, replaced into a new profile (cookies blocked,
    ephemeral): the target ends with the source's storage, not the two merged."""
    src = (await api.post("/profiles", json={"name": "old"})).json()
    async with container.db.session() as s:  # as a profile stored before the options
        (await s.get(Profile, src["id"])).storage = {"password_store": "basic"}
        await s.commit()
    pkg = await _export(api, src["id"])
    target = (await api.post("/profiles", json={"name": "new", "storage": {"ephemeral": True}})).json()
    assert target["storage"] == {"password_store": "basic", "third_party_cookies": "block", "ephemeral": True}
    await container.extras["packages"].import_package(pkg, mode="replace", target_profile_id=target["id"])
    assert (await container.profiles.get(target["id"])).storage == {"password_store": "basic"}


# ---- U7: switches ----------------------------------------------------------------------------------------------------


def test_u7_native_flags():
    assert {"webgl_identity", "profile_noise"} <= emulation.NATIVE_FEATURES
    assert "farbling" not in emulation.NATIVE_FEATURES  # the per-site build must never get a profile seed
    feats = frozenset(ALL)
    profile = Env(noise="profile", noise_seed=SEED)
    assert f"--lds-farbling-seed={SEED}" in emulation.native_flags(profile, feats)
    for env, features in (
        (profile, frozenset({"farbling", "webgl_identity"})),
        (profile, frozenset()),
        (Env(noise="device", noise_seed=SEED), feats),
        (Env(noise="profile"), feats),
    ):
        assert switch(emulation.native_flags(env, features), "lds-farbling-seed") is None
    ident = {
        "mode": "device",
        "unmasked_vendor": "NVIDIA Corporation",
        "unmasked_renderer": WIN_RENDERER,
        "webgpu": {"vendor": "nvidia", "architecture": "ampere"},
    }
    raw = switch(emulation.native_flags(Env(webgl_identity=ident), feats), "lds-webgl-identity")
    assert json.loads(base64.b64decode(raw)) == {k: v for k, v in ident.items() if k != "mode"}
    raw = switch(
        emulation.native_flags(Env(webgl_identity={"mode": "masked", "renderer": "kept"}), feats), "lds-webgl-identity"
    )
    assert json.loads(base64.b64decode(raw)) == {"masked": True}
    for env, features in (
        (Env(webgl_identity={**ident, "mode": "host"}), feats),
        (Env(webgl_identity=ident), frozenset({"profile_noise"})),
    ):
        assert switch(emulation.native_flags(env, features), "lds-webgl-identity") is None


# ---- U8: consistency and the fail-closed start ---------------------------------------------------------------------


def ctx(features, **kw):
    return Context(
        runtime="chromium",
        isolation="process",
        build_version="157.0.8103.78",
        build_patch={"features": features},
        host="linux",
        **kw,
    )


def codes(report, level=None):
    return {i["code"] for i in report.issues if level is None or i["level"] == level}


def test_u8_consistency_statuses_and_errors(linux_gpu_host):
    profile = Env(noise="profile", noise_seed=SEED)
    r = validate(profile, ctx(["farbling", "webgl_identity"]))
    assert r.state == "invalid" and "noise_unsupported" in codes(r, "error") and r.params["noise"] == "UNSUPPORTED"
    r = validate(profile, ctx(ALL))
    assert "noise_unsupported" not in codes(r) and r.params["noise"] == "NATIVE (LDS patch)"
    assert "noise_profile" in codes(r, "info")  # L1 stated
    assert "noise_seed_missing" in codes(validate(Env(noise="profile"), ctx(ALL)), "error")
    assert validate(Env(), ctx([])).state != "invalid"  # device mode needs nothing

    win = Env(user_agent=WIN_UA, webgl_identity={"mode": "device", "unmasked_renderer": WIN_RENDERER})
    r = validate(win, ctx(ALL))
    assert r.params["webgl_identity"] == "EMULATED (LDS patch)" and "webgl_identity_reported" in codes(r, "info")
    assert "webgl_identity_os_mismatch" not in codes(r)
    linux = Env(webgl_identity={"mode": "device", "unmasked_renderer": WIN_RENDERER})  # this Linux host's UA
    assert "webgl_identity_os_mismatch" in codes(validate(linux, ctx(ALL)), "warning")
    mac_ua = WIN_UA.replace("Windows NT 10.0; Win64; x64", "Macintosh; Intel Mac OS X 10_15_7")
    safari = Env(user_agent=mac_ua, webgl_identity={"mode": "device", "unmasked_renderer": "Apple GPU"})
    assert "webgl_identity_os_mismatch" in codes(validate(safari, ctx(ALL)), "warning")  # Safari's format
    assert "webgl_identity_not_chrome" not in codes(r)
    odd = Env(
        user_agent=WIN_UA,
        webgl_identity={"mode": "device", "unmasked_renderer": WIN_RENDERER, "vendor": "NVIDIA Corporation"},
    )
    assert "webgl_identity_not_chrome" in codes(validate(odd, ctx(ALL)), "warning")
    r = validate(win, ctx(["profile_noise"]))  # fails closed, as noise
    assert r.params["webgl_identity"] == "UNSUPPORTED" and "webgl_identity_unsupported" in codes(r, "error")
    masked = validate(Env(webgl_identity={"mode": "masked"}), ctx([]))
    assert masked.state == "invalid" and "webgl_identity_unsupported" in codes(masked, "error")
    assert validate(Env(webgl_identity={"mode": "host"}), ctx([])).state != "invalid"
    assert "webgl_identity_no_bucket" in codes(validate(Env(webgl_identity={"mode": "masked"}), ctx(ALL)), "info")


async def _fake_build(container, tmp_path, features, on_disk=None):
    """A build row whose cached features are `features`; its lds-build.json says `on_disk` (default the same) and
    names the SHA-256 of its binary."""
    d = tmp_path / f"b{len(list(tmp_path.iterdir()))}"
    d.mkdir()
    (d / "chrome").write_text(f"#!/bin/sh\n# {d.name}\n")
    sha = hashlib.sha256((d / "chrome").read_bytes()).hexdigest()
    (d / "lds-build.json").write_text(
        json.dumps({"patches": [], "chrome_sha256": sha, "features": on_disk or features})
    )
    async with container.db.session() as s:
        b = BrowserBuild(
            name="fake",
            path=str(d / "chrome"),
            version="157.0.8103.78",
            major=157,
            source="imported",
            available=True,
            lds_patch={"patches": [], "features": features},
        )
        s.add(b)
        await s.commit()
        return b.id


async def test_u8_profile_noise_fails_closed_without_the_build_feature(api, container, tmp_path):
    old = await _fake_build(container, tmp_path, ["user_agent", "webgl_identity", "farbling"])  # the per-site build
    p = (
        await api.post(
            "/profiles", json={"name": "p", "browser_build_id": old, "environment": schema_env(noise="profile")}
        )
    ).json()
    assert p["validation_state"] == "invalid" and p["compatibility"]["params"]["noise"] == "UNSUPPORTED"
    r = await api.post(f"/profiles/{p['id']}/start")
    assert r.status_code == 422 and r.json()["code"] == "noise_unsupported", r.text
    got = (await api.get(f"/profiles/{p['id']}")).json()
    assert got["status"] == "ERROR" and "profile_noise" in got["status_reason"]
    # even without the validator in front, the spec builder refuses: no seed reaches a build without the feature
    with pytest.raises(LdsError) as e:
        await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert e.value.code == "noise_unsupported" and e.value.status == 422

    new = await _fake_build(container, tmp_path, ["user_agent", "webgl_identity", "profile_noise"])
    p = (await api.patch(f"/profiles/{p['id']}", json={"browser_build_id": new})).json()
    assert p["validation_state"] != "invalid" and p["compatibility"]["params"]["noise"] == "NATIVE (LDS patch)"
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert f"--lds-farbling-seed={p['environment']['noise_seed']}" in spec.args
    assert "profile_noise" in spec.native_features

    # the binary was swapped for the per-site build after LDS cached its features: the launch reads the manifest
    swapped = await _fake_build(
        container, tmp_path, ["webgl_identity", "profile_noise"], ["webgl_identity", "farbling"]
    )
    p = (await api.patch(f"/profiles/{p['id']}", json={"browser_build_id": swapped})).json()
    with pytest.raises(LdsError) as e:
        await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert e.value.code == "noise_unsupported"


async def test_privacy_protections_fail_closed_at_launch_too(api, container, tmp_path):
    # the build's manifest lost the features between the validated start and the launch (a queued start)
    on = ["webrtc_off", "battery_fixed", "strip_tracking_params"]
    swapped = await _fake_build(container, tmp_path, on, ["user_agent"])
    good = await _fake_build(container, tmp_path, on)
    for env, code, flag in (
        ({"webrtc_policy": "off"}, "webrtc_off_unsupported", "--lds-webrtc-off"),
        ({"battery": "fixed"}, "battery_unsupported", "--lds-battery-fixed"),
        ({"strip_tracking_params": True}, "strip_tracking_params_unsupported", "--lds-strip-tracking-params"),
    ):
        body = {"name": code, "browser_build_id": swapped, "environment": schema_env(**env)}
        p = (await api.post("/profiles", json=body)).json()
        with pytest.raises(LdsError) as e:
            await container.browsers._build_spec(await container.profiles.get(p["id"]))
        assert e.value.code == code and e.value.status == 422
        await api.patch(f"/profiles/{p['id']}", json={"browser_build_id": good})
        spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
        assert flag in spec.args, spec.args


# ---- noise on getImageData: the project's opt-in (patch 0059, WebKit 0048) --------------------------------


def test_noise_readback_is_an_opt_in_of_profile_noise():
    from lds.devicelab import engines
    from lds.runtime import webkit

    assert Env().noise_readback is False and "profile_noise_readback" in emulation.NATIVE_FEATURES
    feats = frozenset({*ALL, "profile_noise_readback"})
    on = Env(noise="profile", noise_seed=SEED, noise_readback=True)
    assert "--lds-farbling-readback" in emulation.native_flags(on, feats)
    for env, features in (
        (Env(noise="profile", noise_seed=SEED), feats),  # the default: getImageData exact
        (on, frozenset(ALL)),  # a build without patch 0059
        (Env(noise="device", noise_seed=SEED, noise_readback=True), feats),  # nothing to read back
        (Env(noise="profile", noise_readback=True), feats),  # no seed, no key
    ):
        assert "--lds-farbling-readback" not in emulation.native_flags(env, features)

    r = validate(on, ctx([*ALL, "profile_noise_readback"]))
    assert r.params["noise_readback"] == "NATIVE (LDS patch)" and r.accuracy["noise_readback"] == "plausible"
    assert "getImageData of a 2D canvas too" in next(i["message"] for i in r.issues if i["code"] == "noise_profile")
    # a page's pixel test sees it in about one load in ten on every host (measured: 102 and 93 of 1000)
    assert "pixel data as modified" in next(i["message"] for i in r.issues if i["code"] == "noise_readback_seen")
    assert "noise_readback_seen" in codes(r, "info")  # the default of a new profile: no warning state
    r = validate(on, ctx(ALL))  # fails closed, as noise
    assert r.state == "invalid" and "noise_readback_unsupported" in codes(r, "error")
    off = validate(Env(noise="profile", noise_seed=SEED), ctx(ALL))
    assert "noise_readback" not in off.params and "noise_readback_unsupported" not in codes(off)

    # WebKitGTK: LDS_NOISE_READBACK with the key, only where the library has patch 0048
    wk = {"noise": "profile", "noise_seed": SEED, "noise_readback": True}
    assert webkit.engine_env(wk)["LDS_NOISE_READBACK"] == "1"
    assert "LDS_NOISE_READBACK" not in webkit.engine_env({**wk, "noise_readback": False})
    assert "LDS_NOISE_READBACK" not in webkit.engine_env({**wk, "noise": "device"})
    assert webkit.FEATURE_MARKERS["noise_readback"] == ("LDS_NOISE_READBACK",)
    assert engines.applies("fingerprint.noise_readback", "noise_readback", True) is None
    assert engines.applies("fingerprint.noise_readback", "noise_readback", True, frozenset({"noise_readback"})) == (
        "NATIVE (LDS patch)"
    )


def test_noise_readback_lab_rows_and_report():
    win = {"s1": doc("windows_chrome_nvidia")}

    def lab(noise="profile", seed=SEED):
        cfg = {"noise": noise, "noise_seed": seed, "noise_readback": True}
        return LabProfileCreate(name="p", source_snapshot_id="s1", configuration_settings=cfg)

    r = resolve(lab(), win, lab_host([*ALL, "profile_noise_readback"]))
    row = rows(r)["fingerprint.noise_readback"]
    assert r.env.noise_readback and (row.plan, row.mechanism, row.accuracy) == (
        "APPLY",
        "NATIVE (LDS patch)",
        "plausible",
    )
    assert "getImageData" in row.reason and not [i for i in r.issues if i.code != "core_fonts"]  # no Windows fonts here
    session = DeviceSnapshotDoc.model_validate(json.loads(doc("windows_chrome_nvidia").model_dump_json()))
    rep = {x["parameter"]: x for x in build_report(r.rows, session, r.env, "157.0.8103.78", None, None)["rows"]}
    assert rep["fingerprint.noise_readback"]["result"] == "INFO"

    r = resolve(lab(), win, lab_host())  # a build without patch 0059: the plan is INVALID, the session fails closed
    assert "noise_readback_unsupported" in {i.code for i in r.issues} and not r.env.noise_readback
    assert rows(r)["fingerprint.noise_readback"].plan == "UNSUPPORTED"
    r = resolve(lab(noise="device"), win, lab_host([*ALL, "profile_noise_readback"]))
    assert not r.env.noise_readback and rows(r)["fingerprint.noise_readback"].plan == "NOT_REQUESTED"
    assert "fingerprint.noise_readback" not in rows(resolve(lab_profile(noise="profile"), win, lab_host()))


async def test_noise_readback_fails_closed_at_launch(api, container, tmp_path):
    feats = ["user_agent", "profile_noise", "profile_noise_readback"]
    good = await _fake_build(container, tmp_path, feats)
    swapped = await _fake_build(container, tmp_path, feats, ["user_agent", "profile_noise"])  # lost after validation
    env = schema_env(noise="profile", noise_readback=True)
    p = (await api.post("/profiles", json={"name": "r", "browser_build_id": good, "environment": env})).json()
    assert p["environment"]["noise_readback"] is True and p["validation_state"] != "invalid"
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert "--lds-farbling-readback" in spec.args
    await api.patch(f"/profiles/{p['id']}", json={"browser_build_id": swapped})
    with pytest.raises(LdsError) as e:
        await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert e.value.code == "noise_readback_unsupported" and e.value.status == 422


async def test_u8_gpu_identity_fails_closed_without_a_verified_build_feature(api, container, tmp_path):
    old = await _fake_build(container, tmp_path, ["user_agent", "profile_noise"])
    env = schema_env(webgl_identity={"mode": "masked"})
    p = (await api.post("/profiles", json={"name": "g", "browser_build_id": old, "environment": env})).json()
    assert p["validation_state"] == "invalid" and p["compatibility"]["params"]["webgl_identity"] == "UNSUPPORTED"
    r = await api.post(f"/profiles/{p['id']}/start")
    assert r.status_code == 422 and r.json()["code"] == "webgl_identity_unsupported", r.text
    got = (await api.get(f"/profiles/{p['id']}")).json()
    assert got["status"] == "ERROR" and "webgl_identity" in got["status_reason"]
    with pytest.raises(LdsError) as e:  # the spec builder refuses too
        await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert e.value.code == "webgl_identity_unsupported" and e.value.status == 422

    new = await _fake_build(container, tmp_path, ["webgl_identity"])
    p = (await api.patch(f"/profiles/{p['id']}", json={"browser_build_id": new})).json()
    assert (
        p["validation_state"] != "invalid" and p["compatibility"]["params"]["webgl_identity"] == "EMULATED (LDS patch)"
    )
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert switch(spec.args, "lds-webgl-identity")

    # the binary changes after its lds-build.json was written: the manifest's features are not trusted any more
    chrome = next(b.path for b in await container.browsers.list_builds() if b.id == new)
    with open(chrome, "a") as f:
        f.write("# rebuilt without a new manifest\n")
    report = await container.profiles.revalidate(p["id"])
    assert {"build_unverified", "webgl_identity_unsupported"} <= {i["code"] for i in report.issues}
    with pytest.raises(LdsError) as e:
        await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert e.value.code == "build_unverified" and e.value.status == 422


# ---- U9: Device Lab --------------------------------------------------------------------------------------------------


def lab_host(features=tuple(ALL), os_name="linux"):
    build = {"id": "b1", "version": "157.0.8103.78", "major": 157, "features": list(features)}
    return HostInfo(os_name, build, True, {"DejaVu Sans"})


# a Windows host: masked is the Windows bucket there whatever the backend
WINDOWS = "windows"


def lab_profile(identity="host", noise="device", seed=SEED):
    return LabProfileCreate(
        name="p",
        source_snapshot_id="s1",
        configuration_settings={"webgl": {"identity": identity}, "noise": noise, "noise_seed": seed},
    )


def test_u9_lab_identity_rows():
    win = {"s1": doc("windows_chrome_nvidia")}
    r = resolve(lab_profile("device"), win, lab_host())
    got = rows(r)
    for name in ("gpu.webgl.unmasked_vendor", "gpu.webgl.unmasked_renderer"):
        assert got[name].plan == "APPLY" and got[name].mechanism == "EMULATED (LDS patch)"
        assert got[name].reason == "reported strings only; rendering stays on the host GPU"
    ident = r.env.webgl_identity
    assert ident.mode == "device" and ident.unmasked_renderer == got["gpu.webgl.unmasked_renderer"].source
    assert "NVIDIA" in ident.unmasked_renderer and got["gpu.webgl.precision"].plan == "UNSUPPORTED"
    assert got["gpu.webgl.renderer"].plan == "INFO"

    r = resolve(lab_profile("device"), win, lab_host(["profile_noise"]))  # a build without patch 0006
    assert r.env.webgl_identity is None
    assert rows(r)["gpu.webgl.unmasked_renderer"].plan == "UNSUPPORTED"
    assert "webgl_identity" in rows(r)["gpu.webgl.unmasked_renderer"].reason

    r = resolve(lab_profile("masked"), win, lab_host(os_name=WINDOWS))
    assert r.env.webgl_identity.mode == "masked" and rows(r)["gpu.webgl.unmasked_renderer"].requested == MASKED
    r = resolve(lab_profile("host"), win, lab_host())
    assert r.env.webgl_identity is None and "not substituted" in rows(r)["gpu.webgl.unmasked_renderer"].reason


def test_u9_lab_noise_rows_and_report():
    win = {"s1": doc("windows_chrome_nvidia")}
    r = resolve(lab_profile(noise="profile"), win, lab_host())
    got = rows(r)
    assert (r.env.noise, r.env.noise_seed) == ("profile", SEED)
    assert got["fingerprint.noise"].plan == "APPLY" and got["fingerprint.noise"].mechanism == "NATIVE (LDS patch)"
    assert (
        got["audio.offline_render_hash"].plan == "INFO"
        and "profile noise on" in got["audio.offline_render_hash"].reason
    )
    session = DeviceSnapshotDoc.model_validate(json.loads(doc("windows_chrome_nvidia").model_dump_json()))
    rep = {x["parameter"]: x for x in build_report(r.rows, session, r.env, "157.0.8103.78", None, None)["rows"]}
    assert rep["fingerprint.noise"]["result"] == "INFO" and rep["audio.offline_render_hash"]["result"] == "INFO"
    assert "profile noise on" in rep["audio.offline_render_hash"]["reason"]
    assert rep["fingerprint.noise"]["observed"]["audio.offline_render_hash"] == session.value(
        "audio", "offline_render_hash"
    )

    r = resolve(lab_profile(noise="profile"), win, lab_host(["webgl_identity", "farbling"]))
    assert r.env.noise == "device" and rows(r)["fingerprint.noise"].plan == "UNSUPPORTED"
    assert "profile noise" not in rows(r)["audio.offline_render_hash"].reason  # not applied: not claimed
    r = resolve(lab_profile(noise="profile", seed=None), win, lab_host())
    assert rows(r)["fingerprint.noise"].plan == "UNSUPPORTED"
    assert "profile noise" not in rows(r)["audio.offline_render_hash"].reason
    r = resolve(lab_profile(), win, lab_host())
    assert r.env.noise == "device" and rows(r)["fingerprint.noise"].plan == "NOT_REQUESTED"
    assert "profile noise" not in rows(r)["audio.offline_render_hash"].reason


def test_u9_lab_masked_report():
    win = doc("windows_chrome_nvidia")
    r = resolve(lab_profile("masked"), {"s1": win}, lab_host(os_name=WINDOWS))
    data = json.loads(win.model_dump_json())
    for o in data["observations"]:
        if o["name"] in ("webgl.unmasked_vendor", "webgl.unmasked_renderer"):
            o.update(value=None, status="unavailable")
    masked = DeviceSnapshotDoc.model_validate(data)
    rep = {x["parameter"]: x for x in build_report(r.rows, masked, r.env, "157.0.8103.78", None, None)["rows"]}
    assert rep["gpu.webgl.unmasked_renderer"]["result"] == "APPLIED"
    rep = {x["parameter"]: x for x in build_report(r.rows, win, r.env, "157.0.8103.78", None, None)["rows"]}
    assert rep["gpu.webgl.unmasked_renderer"]["result"] == "MISMATCH"  # the host's renderer was readable


async def test_u9_lab_profile_seed_is_drawn_once_and_kept(api):
    from tests.integration.test_devicelab_api import save

    snap = await save(api, "windows_chrome_nvidia")
    p = (await api.post("/device-lab/profiles", json={"name": "lab", "source_snapshot_id": snap["id"]})).json()
    seed = p["configuration_settings"]["noise_seed"]
    assert HEX32.match(seed)
    cfg = {**p["configuration_settings"], "noise": "profile", "noise_seed": None}
    p2 = (await api.patch(f"/device-lab/profiles/{p['id']}", json={"configuration_settings": cfg})).json()
    assert p2["configuration_settings"]["noise"] == "profile" and p2["configuration_settings"]["noise_seed"] == seed
    dup = (await api.post(f"/device-lab/profiles/{p['id']}/duplicate")).json()
    assert (
        HEX32.match(dup["configuration_settings"]["noise_seed"]) and dup["configuration_settings"]["noise_seed"] != seed
    )
    resolved = (await api.get(f"/device-lab/profiles/{p['id']}/resolved")).json()
    assert resolved["env"]["noise_seed"] == seed  # every session's browser profile gets this seed


async def test_u9_lab_profile_stored_before_the_noise_change_reads_with_defaults(api, container):
    from lds.models.orm import LabProfile
    from tests.integration.test_devicelab_api import save

    snap = await save(api, "windows_chrome_nvidia")
    p = (await api.post("/device-lab/profiles", json={"name": "old", "source_snapshot_id": snap["id"]})).json()
    old = {k: v for k, v in p["configuration_settings"].items() if k not in ("noise", "noise_seed")}
    old["webgl"] = {k: v for k, v in old["webgl"].items() if k != "identity"}
    async with container.db.session() as s:
        (await s.get(LabProfile, p["id"])).configuration_settings = old
        await s.commit()
    cfg = (await api.get(f"/device-lab/profiles/{p['id']}")).json()["configuration_settings"]
    assert cfg["webgl"]["identity"] == "auto" and cfg["noise"] == "device" and cfg["noise_seed"] is None
    listed = next(x for x in (await api.get("/device-lab/profiles")).json()["items"] if x["id"] == p["id"])
    assert listed["configuration_settings"] == cfg
    p2 = (await api.patch(f"/device-lab/profiles/{p['id']}", json={"configuration_settings": cfg})).json()
    assert HEX32.match(p2["configuration_settings"]["noise_seed"])  # drawn on save, as before


async def test_u9_lab_import_next_to_the_source_gets_its_own_seed(api):
    from tests.unit.test_devicelab_portability import make_source, upload

    snap, other, prof = await make_source(api)
    seed = prof["configuration_settings"]["noise_seed"]
    data = (await api.get("/device-lab/export", params={"kind": "profile", "id": prof["id"]})).content
    r = (await upload(api, data, mode="apply", decisions={i["id"]: "copy" for i in (snap, other, prof)})).json()
    new = next(i["new_id"] for i in r["items"] if i["id"] == prof["id"] and i["result"] == "copied")
    copy = (await api.get(f"/device-lab/profiles/{new}")).json()["configuration_settings"]["noise_seed"]
    assert HEX32.match(copy) and copy != seed
    await api.patch(f"/device-lab/profiles/{prof['id']}", json={"name": "renamed"})
    r = (await upload(api, data, mode="apply", decisions={prof["id"]: "replace"})).json()
    assert next(i["result"] for i in r["items"] if i["id"] == prof["id"]) == "replaced"
    got = (await api.get(f"/device-lab/profiles/{prof['id']}")).json()["configuration_settings"]["noise_seed"]
    assert got == seed  # replaced into the exporting profile: its seed stays


# ---- diagnostics -----------------------------------------------------------------------------------------------------


def test_diagnostics_identity_and_noise_rows():
    from lds.diagnostics.service import analyze, noise_baseline, realism

    params = {"webgl_identity": "EMULATED (LDS patch)", "noise": "NATIVE (LDS patch)"}
    gl = {
        "available": True,
        "debugRendererInfo": True,
        "vendor": "WebKit",
        "renderer": "WebKit WebGL",
        "unmaskedVendor": "NVIDIA Corporation",
        "unmaskedRenderer": WIN_RENDERER,
    }
    canvas = {"hash": "h1", "stableWithinPage": True, "audioSum": 124.04, "audioStableWithinPage": True}
    raw = {"webgl": gl, "canvas": canvas, "webgpu": {"available": False}}
    env = Env(
        user_agent=WIN_UA,
        noise="profile",
        noise_seed=SEED,
        webgl_identity={
            "mode": "device",
            "unmasked_vendor": "NVIDIA Corporation",
            "unmasked_renderer": WIN_RENDERER,
            "webgpu": {"vendor": "nvidia"},
        },
    )
    key = ["157.0.8103.78", "profile", SEED]
    first = analyze(env, params, raw, noise_baseline(key, None))["checks"]
    assert (
        first["webgl_identity"]["result"] == "match"
        and first["webgl_identity"]["mechanism"] == params["webgl_identity"]
    )
    assert first["webgpu_identity"]["result"] == "unverified"  # no WebGPU adapter on this host
    assert first["noise"]["result"] == "unverified" and first["noise"]["mechanism"] == "NATIVE (LDS patch)"
    last = {"key": key, "values": {"canvas": "h1", "audio": 124.04}}
    assert analyze(env, params, raw, noise_baseline(key, last))["checks"]["noise"]["result"] == "stable"  # not 'match'
    moved = {"key": key, "values": {"canvas": "h0", "audio": 124.04}}
    assert analyze(env, params, raw, noise_baseline(key, moved))["checks"]["noise"]["result"] == "mismatch"
    other_build = noise_baseline(["158.0.1.1", "profile", SEED], last)
    assert other_build["values"] is None and "build changed" in other_build["note"]
    assert "font set" in noise_baseline([*key[:3], {"families": ["Arial"], "aliases": {}}], last)["note"]
    shaky = {**raw, "canvas": {**canvas, "audioStableWithinPage": False}}
    assert analyze(env, params, shaky, noise_baseline(key, last))["checks"]["noise"]["result"] == "mismatch"
    wrong = {**raw, "webgl": {**gl, "unmaskedRenderer": "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device))"}}
    assert analyze(env, params, wrong)["checks"]["webgl_identity"]["result"] == "mismatch"
    codes = {n["code"] for n in realism(env, raw)["notes"]}
    assert "webgl_identity_reported" in codes and "webgl_os_mismatch" not in codes

    masked = Env(webgl_identity={"mode": "masked"})
    hidden = {**gl, "debugRendererInfo": False, "unmaskedVendor": None, "unmaskedRenderer": None}
    assert analyze(masked, params, {"webgl": hidden})["checks"]["webgl_identity"]["result"] == "match"
    assert analyze(masked, params, {"webgl": gl})["checks"]["webgl_identity"]["result"] == "mismatch"
    codes = {n["code"] for n in realism(masked, {"webgl": hidden})["notes"]}
    assert "webgl_masked" in codes and "webgl_os_mismatch" not in codes
    assert "webgl_identity" not in analyze(Env(), {}, raw)["checks"]


def test_diagnostics_noise_key_names_the_binary_and_fonts(tmp_path):
    from types import SimpleNamespace

    from lds.diagnostics.service import noise_key

    chrome = tmp_path / "chrome"
    chrome.write_bytes(b"\x7fELF built")
    sha = hashlib.sha256(chrome.read_bytes()).hexdigest()
    (tmp_path / "lds-build.json").write_text(json.dumps({"patches": [], "chrome_sha256": sha}))
    build = SimpleNamespace(version="157.0.8103.78", path=str(chrome))
    key = noise_key(build, Env(noise="profile", noise_seed=SEED, fonts={"families": ["Arial"]}))
    assert key == [["157.0.8103.78", sha], "profile", SEED, {"families": ["Arial"], "aliases": {}, "android": None}]
    android = Env(fonts={"families": ["sans-serif"], "android": 16, "android_probe": []})
    assert noise_key(build, android)[3]["android_probe"] == []
    local = Env(fonts={"families": ["Webdings"], "aliases": {"Webdings": "Noto Sans Symbols"},
                       "local_aliases": ["Webdings"]})
    assert noise_key(build, local)[3]["local_aliases"] == ["Webdings"]
    pinned = Env(
        noise="profile",
        noise_seed=SEED,
        fonts={"families": ["Arial"], "faces": [{"family": "Arial", "postscript_name": "Arial", "sha256": sha}]},
    )
    assert noise_key(build, pinned)[3]["faces"] == [pinned.fonts.faces[0].model_dump()]
    chrome.write_bytes(b"\x7fELF swapped under the same manifest")  # another binary: not the old baseline
    swapped = hashlib.sha256(chrome.read_bytes()).hexdigest()
    assert noise_key(build, Env(noise_seed=SEED))[0] == ["157.0.8103.78", swapped]
    plain = SimpleNamespace(version="157.0.1.1", path="/usr/bin/chromium")  # no LDS manifest: its path
    assert noise_key(plain, Env(noise_seed=SEED)) == [["157.0.1.1", "/usr/bin/chromium"], "device", None, None]
