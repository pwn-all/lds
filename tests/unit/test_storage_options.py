"""Identifying switches through a 0600 file, Widevine per profile and the frame rate limit."""

import io
import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from lds.cli import main as cli
from lds.cli.main import build_parser
from lds.core.errors import LdsError
from lds.devicelab.resolve import resolve
from lds.runtime.browser import emulation
from lds.runtime.browser.manager import _WIN_PASS_ENV
from lds.runtime.host import RuntimeHost
from lds.runtime.spec import RuntimeSpec
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services.consistency import FAIL_CLOSED, Context, validate
from tests.conftest import schema_env, stand_in
from tests.unit.test_devicelab_resolve import doc, host, profile, rows
from tests.unit.test_profile_noise_config import _fake_build

SEED = "0123456789abcdef0123456789abcdef"
IDENTIFYING = {
    "platform": "Win32",  # not identifying: stays on the command line
    "noise": "profile",
    "noise_seed": SEED,
    "webgl_identity": {"mode": "masked"},
    "webgl_caps": {"webgl2": False},
    "webgpu_caps": {"features": ["shader-f16"], "limits": {"maxBindGroups": 4}},  # the device's (patch 0028)
    "geolocation": {"latitude": 1.5, "longitude": 2.5},
    "client_hints": {"platform": "Windows", "brands": [{"brand": "Chromium", "version": "157"}]},
}
# ch_build_grease: the brand list left out (full_version_list) is the build's own, so the UA metadata is passed
FEATURES = frozenset(
    {"profile_noise", "webgl_identity", "webgl_caps", "webgpu_caps", "geolocation", "client_hints", "ch_build_grease"}
    | {"platform"}
)


def env(**kw):
    return BrowserEnvironmentConfig.model_validate(kw)


def ctx(features, **kw):
    return Context(runtime="chromium", isolation="process", build_version="157.0.8103.78",
                   build_patch={"features": sorted(features)}, **kw)  # fmt: skip


def codes(report, level):
    return {i["code"] for i in report.issues if i["level"] == level}


def test_identifying_switches_leave_the_command_line_with_switches_file():
    flags = emulation.native_flags(env(**IDENTIFYING), FEATURES)
    kept, moved = emulation.file_switches(flags, FEATURES | {"switches_file"})
    assert set(moved) == set(emulation.FILE_SWITCHES) and moved["lds-farbling-seed"] == SEED
    assert not [f for f in kept if f.removeprefix("--").partition("=")[0] in emulation.FILE_SWITCHES]
    assert kept and all(f in flags for f in kept)  # the other switches stay, in order
    assert emulation.file_switches(flags, FEATURES) == (flags, {})  # a build without the feature: as before
    with_file = validate(env(**IDENTIFYING), ctx(FEATURES | {"switches_file"}))
    assert "switches_file" in codes(with_file, "info") and "switches_on_command_line" not in codes(with_file, "info")
    without = validate(env(**IDENTIFYING), ctx(FEATURES))
    msg = next(i["message"] for i in without.issues if i["code"] == "switches_on_command_line")
    assert "lds-farbling-seed" in msg and "/proc/<pid>/cmdline" in msg
    assert not {"switches_file", "switches_on_command_line"} & codes(validate(env(), ctx(FEATURES)), "info")


def test_the_long_device_switches_go_to_the_file_only_on_a_build_that_takes_them():
    """A child's command line shows in /proc only up to 4096 bytes: the long device switches (font fallback, system
    colors, ...) go through the file on a build whose rows take them (switches_file_long), never on an older one,
    which would refuse them there and not start."""
    flags = ["--lds-font-fallback=W10=", "--lds-system-colors=e30=", "--lds-udp-relay=4000"]
    assert emulation.file_switches(flags, frozenset({"switches_file"})) == (flags, {})
    kept, moved = emulation.file_switches(flags, frozenset({"switches_file", "switches_file_long"}))
    assert kept == ["--lds-udp-relay=4000"] and moved == {"lds-font-fallback": "W10=", "lds-system-colors": "e30="}


def test_every_in_file_switch_is_moved():
    """Every row a Chromium patch adds with in_file goes to the file: --lds-file-cameras of a phone's two cameras (3.2
    KB) left on the command line hid the network service's --lds-udp-relay and stopped every Android session
    (udp_relay_unguarded)."""
    rows = set()
    for p in (Path(__file__).parents[2] / "native/chromium/patches").glob("*.patch"):
        row = r'^\+ *\{\.name = "(lds-[a-z0-9-]+)",?\n(?:\+(?!.*\.name = ).*\n)*?\+.*\.in_file = true\}'  # up to its end
        rows |= set(re.findall(row, p.read_text(encoding="utf-8"), re.M))
    rows.discard("lds-test-secret")  # lds_unittests' own row
    assert {"lds-file-cameras", "lds-audio-devices", "lds-font-fallback"} <= rows
    assert rows <= set(emulation.FILE_SWITCHES + emulation.LONG_FILE_SWITCHES)


async def test_the_spec_carries_them_apart_from_the_command_line(api, container, tmp_path):
    feats = sorted(FEATURES | {"switches_file", "user_agent"})
    body = {"name": "q2", "browser_build_id": await _fake_build(container, tmp_path, feats),
            "environment": schema_env(**IDENTIFYING, webgl="swiftshader")}  # fmt: skip
    # SwiftShader: the Windows bucket whatever this host's GPU is (a stand-in build has no probe: masked under another
    # OS's identity would not start on an unknown GPU)
    p = (await api.post("/profiles", json=body)).json()
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert spec.file_switches["lds-farbling-seed"] == SEED and set(spec.file_switches) == set(emulation.FILE_SWITCHES)
    assert not [a for a in spec.args if SEED in a or a.startswith(("--lds-webgl-", "--lds-ua-", "--lds-geolocation",
                                                                   "--lds-webgpu-caps"))]  # fmt: skip


async def test_the_runtime_hands_chromium_a_0600_file_and_removes_it(tmp_path):
    """A stand-in browser records what it got: the switch, whether others may open the file, its content; the file
    is gone after."""
    record = tmp_path / "record"
    chrome = stand_in(tmp_path / "chrome", f"""import json, sys
from pathlib import Path
sys.path[:0] = {sys.path!r}
from lds.core.paths import others_may_open
f = Path(next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--lds-switches-file=")))
Path({str(record)!r}).write_text(json.dumps([others_may_open(f), json.loads(f.read_text()), sys.argv[1:]]))
""")
    system = {k: os.environ[k] for k in _WIN_PASS_ENV if k in os.environ}  # Windows: as a launch (Winsock)
    run = tmp_path / "t"
    run.mkdir(mode=0o700)
    spec = RuntimeSpec(
        profile_id="p", chrome_path=str(chrome), args=["--lds-platform=Win32"], env={**system, "TMPDIR": str(run), "HOME": str(run)},
        file_switches={"lds-farbling-seed": SEED}, user_data_dir=str(tmp_path / "ud"), lock_path=str(tmp_path / "l"),
        log_dir=str(tmp_path), socket_path=str(tmp_path / "s.sock"), status_path=str(tmp_path / "st.json"),
        environment={},
    )  # fmt: skip
    (tmp_path / "ud").mkdir()
    assert await RuntimeHost(spec, install_signal_handlers=False).run() == 2  # the stand-in exits: start failed
    others, content, argv = json.loads(record.read_text())
    assert others is None and content == {"lds-farbling-seed": SEED}
    assert f"--lds-switches-file={run / 'lds-switches.json'}" in argv and SEED not in " ".join(argv)
    assert not (run / "lds-switches.json").exists()


def test_protected_content_is_blocked_unless_the_profile_allows_it():
    """None and False are Chrome's "Don't allow sites to use content protection services" (its own
    pref, any build); True needs the build's CDM. The Widevine component stays wherever the build has it, as in Chrome."""
    for state in (None, False):
        off = validate(env(enable_widevine=state), ctx(FEATURES))
        assert off.params["enable_widevine"] == "NATIVE" and "widevine_off" in codes(off, "info")
        message = next(i["message"] for i in off.issues if i["code"] == "widevine_off")
        assert message.startswith("protected content blocked") and "enable_widevine = false" in message
        assert emulation.profile_prefs(env(enable_widevine=state), "allow")["webkit"]["webprefs"][
            "encrypted_media_enabled"] is False  # fmt: skip
    assert emulation.profile_prefs(env(enable_widevine=True), "allow")["webkit"]["webprefs"]["encrypted_media_enabled"]
    asked = validate(env(enable_widevine=True), ctx(FEATURES))
    assert asked.params["enable_widevine"] == "UNSUPPORTED" and "widevine_unsupported" in codes(asked, "error")
    assert "widevine_unsupported" in FAIL_CLOSED
    for state in (False, True):
        ungated = validate(env(enable_widevine=state), ctx(FEATURES | {"widevine"}))
        assert ungated.params["enable_widevine"] == "NATIVE" and ungated.state != "invalid"
    gated = FEATURES | emulation.WIDEVINE
    on = validate(env(enable_widevine=True), ctx(gated))
    assert on.params["enable_widevine"] == "NATIVE (LDS patch)" and "widevine_on" in codes(on, "info")
    assert on.state != "invalid"
    off = validate(env(), ctx(gated))
    assert off.params["enable_widevine"] == "NATIVE" and "widevine_off" in codes(off, "info")
    assert "component stays" in next(i["message"] for i in off.issues if i["code"] == "widevine_off")
    for state in (None, False, True):  # the component, allowed to play or not
        assert "--lds-widevine" in emulation.native_flags(env(enable_widevine=state), frozenset(gated))
    assert "--lds-widevine" not in emulation.native_flags(env(), frozenset(FEATURES | {"widevine_switch"}))
    # allowed on a Windows identity: the row names the missing VMP data
    chrome = {"client_hints": {"platform": "Windows", "brand": "Google Chrome"}}
    on = next(i["message"] for i in validate(env(**chrome, enable_widevine=True), ctx(gated)).issues
              if i["code"] == "widevine_on")  # fmt: skip
    assert "VMP" in on
    # the CDM is a component the updater installs: background networking off keeps component updates for it
    assert "--disable-component-update" not in emulation.chromium_flags(
        env(enable_widevine=True, disable_background_networking=True)
    )
    assert "--disable-component-update" in emulation.chromium_flags(env(disable_background_networking=True))
    assert "--disable-component-update" not in emulation.chromium_flags(env())
    # whenever the updater runs, its downloads take the browser's network stack (the proxy), never BITS on Windows
    quiet = "--component-updater=disable-background-downloads"
    assert quiet in emulation.chromium_flags(env(enable_widevine=True, disable_background_networking=True))
    assert quiet in emulation.chromium_flags(env())
    assert quiet not in emulation.chromium_flags(env(disable_background_networking=True))


async def test_widevine_fails_closed_and_blocked_keeps_the_component(api, container, tmp_path):
    without = await _fake_build(container, tmp_path, ["user_agent"])
    body = {"name": "w", "browser_build_id": without, "environment": schema_env(enable_widevine=True)}
    p = (await api.post("/profiles", json=body)).json()
    r = await api.post(f"/profiles/{p['id']}/start")
    assert r.status_code == 422 and r.json()["code"] == "widevine_unsupported", r.text
    with pytest.raises(LdsError) as e:
        await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert e.value.code == "widevine_unsupported"
    ungated = await _fake_build(container, tmp_path, ["user_agent", "widevine"])
    await api.patch(f"/profiles/{p['id']}", json={"browser_build_id": ungated, "environment": {"enable_widevine": False}})
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert spec.prefs["webkit"]["webprefs"]["encrypted_media_enabled"] is False  # blocked by Chrome's own pref
    with_cdm = await _fake_build(container, tmp_path, ["user_agent", "widevine", "widevine_switch"])
    await api.patch(f"/profiles/{p['id']}", json={"browser_build_id": with_cdm, "environment": {"enable_widevine": True}})
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    assert "--lds-widevine" in spec.args and "--disable-component-update" not in spec.args
    assert spec.prefs["webkit"]["webprefs"]["encrypted_media_enabled"] is True
    cdm = Path(spec.user_data_dir) / "WidevineCdm"
    cdm.mkdir(parents=True)  # downloaded while it was allowed
    await api.patch(
        f"/profiles/{p['id']}",
        json={"environment": {"enable_widevine": None, "disable_background_networking": False}},
    )
    spec, _ = await container.browsers._build_spec(await container.profiles.get(p["id"]))
    # blocked: the component and its CDM stay, as in a Chrome whose user blocked protected content; the pref blocks
    assert "--lds-widevine" in spec.args and "--disable-component-update" not in spec.args and cdm.is_dir()
    assert spec.prefs["webkit"]["webprefs"]["encrypted_media_enabled"] is False


def test_frame_rate_limit_is_a_lowering_switch():
    assert "--lds-max-fps=30" in emulation.native_flags(env(max_fps=30), frozenset({"max_fps"}))
    assert not [f for f in emulation.native_flags(env(max_fps=30), frozenset()) if "max-fps" in f]
    applied = validate(env(max_fps=30), ctx({"max_fps"}))
    assert applied.params["max_fps"] == "NATIVE (LDS patch)"
    assert any(i["code"] == "max_fps" and "only lowers" in i["message"] for i in applied.issues)
    assert "max_fps_unsupported" in codes(validate(env(max_fps=30), ctx(set())), "warning")
    for bad in (0, 1001):
        with pytest.raises(ValueError):
            env(max_fps=bad)


def test_device_lab_takes_the_snapshot_refresh_rate_as_the_limit():
    snap = {"s1": doc("windows_chrome_nvidia", {("display", "refresh_rate_hz"): 29.97})}
    r = resolve(profile(), snap, host(features=["user_agent", "max_fps"]))
    row = rows(r)["display.refresh_rate_hz"]
    assert r.env.max_fps == 30 and row.plan == "APPLY" and row.mechanism == "NATIVE (LDS patch)"
    assert "only lowers" in row.reason
    r = resolve(profile(), snap, host(features=["user_agent"]))  # a build without the patch: not claimed
    assert r.env.max_fps is None and rows(r)["display.refresh_rate_hz"].plan == "UNSUPPORTED"


def test_cli_reads_the_profile_password_from_stdin_never_argv(monkeypatch):
    """`lds profile password` and `lds profile start` read it from the terminal, or one line of stdin per answer."""
    sent = []

    def call(method, path, **kw):
        sent.append((method, path, kw.get("json")))
        return {"data_encrypted": True} if method == "GET" else {}

    monkeypatch.setattr(cli, "Client", lambda settings: SimpleNamespace(call=call))
    for argv, stdin, body in (
        (["password", "p1"], "old password\nnew password\n", {"password": "old password", "new_password": "new password"}),
        (["password", "p1", "--remove"], "old password\n", {"password": "old password", "new_password": None}),
        (["start", "p1"], "old password\n", {"password": "old password"}),
    ):
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        cli.cmd_profile(build_parser().parse_args(["profile", *argv]), None)
        assert sent[-1][2] == body, argv



def test_a_cdm_the_component_updater_brought_is_kept_and_seeds_an_ephemeral_profile(tmp_path):
    """A Device Lab session's profile is ephemeral: the CDM Chromium installed in one run (its hint file) is cached and
    a later profile without one starts with it and its hint file, so Widevine loads on that first run."""
    import json

    from lds.runtime.browser.manager import WIDEVINE_HINT, keep_widevine, seed_widevine

    first = tmp_path / "run1"
    cdm = first / "WidevineCdm" / "4.10.2891.0"
    (cdm / "_platform_specific" / "linux_x64").mkdir(parents=True)
    (cdm / "manifest.json").write_text("{}")
    (cdm / "_platform_specific" / "linux_x64" / "libwidevinecdm.so").write_bytes(b"cdm")
    (first / "WidevineCdm" / WIDEVINE_HINT).write_text(json.dumps({"Path": str(cdm)}))
    cache = tmp_path / "cache"
    keep_widevine(first, cache)
    assert (cache / "4.10.2891.0" / "manifest.json").is_file() and not list(cache.glob(".*"))
    fresh = tmp_path / "run2"
    fresh.mkdir()
    seed_widevine(fresh, cache)
    seeded = fresh / "WidevineCdm" / "4.10.2891.0"
    assert json.loads((fresh / "WidevineCdm" / WIDEVINE_HINT).read_text()) == {"Path": str(seeded)}
    assert (seeded / "_platform_specific" / "linux_x64" / "libwidevinecdm.so").read_bytes() == b"cdm"
    outside = tmp_path / "run3"  # a hint naming a directory outside the profile is never cached
    (outside / "WidevineCdm").mkdir(parents=True)
    (outside / "WidevineCdm" / WIDEVINE_HINT).write_text(json.dumps({"Path": str(tmp_path / "run1" / "WidevineCdm")}))
    keep_widevine(outside, tmp_path / "cache2")
    assert not (tmp_path / "cache2").exists()


def test_a_cdm_installed_without_a_hint_file_is_kept_too(tmp_path):
    """macOS and Windows: Chromium registers the CDM at runtime and writes no hint file (Linux's, for its zygote), so
    the component installer's newest version directory is cached: the next ephemeral profile has Widevine at start
    (on a Mac 4.10.3112.0 arrived 70 s into the first run, the seeded second run had it at once)."""
    from lds.runtime.browser.manager import WIDEVINE_HINT, keep_widevine, seed_widevine

    first = tmp_path / "run1" / "WidevineCdm"
    for version in ("4.10.2891.0", "4.10.3112.0", "not-a-version"):
        (first / version / "_platform_specific" / "mac_arm64").mkdir(parents=True)
        (first / version / "manifest.json").write_text("{}")
    (first / "4.10.9999.0").mkdir()  # no manifest: not a CDM
    cache = tmp_path / "cache"
    keep_widevine(tmp_path / "run1", cache)
    assert [p.name for p in cache.iterdir()] == ["4.10.3112.0"]
    seed_widevine(tmp_path / "run2", cache)
    assert (tmp_path / "run2" / "WidevineCdm" / "4.10.3112.0" / "manifest.json").is_file()
    assert (tmp_path / "run2" / "WidevineCdm" / WIDEVINE_HINT).is_file()  # Linux reads it; the others ignore it
