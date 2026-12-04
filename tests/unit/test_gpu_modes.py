"""Two WebGL modes: this host's GPU where the launch context has one and the profile presents this
host's OS, else SwiftShader; each launch context probed and kept on its own (a Windows server's desktop session has
the GPU, its session 0 and an RDP session may not), the effective rendering named where the session mode is."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from lds.devicelab.resolve import HostInfo, resolve
from lds.devicelab.schemas import DeviceSnapshotDoc, LabProfileCreate
from lds.platform import desktop
from lds.runtime import webkit
from lds.runtime.browser import gpu, manager
from lds.schemas.environment import BrowserEnvironmentConfig as Env
from lds.services.consistency import validate
from tests.conftest import stand_in
from tests.unit.test_gpu_buckets import AMPERE, FAKE_CHROME, NO_GPU, NVIDIA_GL
from tests.unit.test_profile_noise_config import ctx

WIN_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
UHD = "ANGLE (Intel, Intel(R) UHD Graphics 770 (0x0000A780) Direct3D11 vs_5_0 ps_5_0, D3D11)"
WARP = "ANGLE (Microsoft, Microsoft Basic Render Driver (0x0000008C) Direct3D11 vs_5_0 ps_5_0, D3D11)"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "devicelab"


@pytest.mark.parametrize("host_os", ["linux", "win32", "darwin"])
def test_auto_is_the_gpu_only_with_one_in_the_context_and_for_this_hosts_os(monkeypatch, host_os):
    monkeypatch.setattr(gpu, "sys", SimpleNamespace(platform=host_os))
    own = {"linux": "linux", "win32": "windows", "darwin": "macos"}[host_os]
    other = "android" if own != "android" else "linux"
    for hardware, baseline in ((True, AMPERE), (False, NO_GPU), (None, None)):
        for os_name in (None, own, other):
            same = os_name in (None, own)
            want = "gpu" if same and hardware is not False else "swiftshader"  # not checked: stock, the host's own
            assert gpu.webgl_backend("auto", baseline, os_name) == want, (hardware, os_name)
            for chosen in ("gpu", "swiftshader", "disabled"):  # an explicit choice wins
                assert gpu.webgl_backend(chosen, baseline, os_name) == chosen
    assert gpu.backend_for(Env(user_agent=WIN_UA, platform="Win32"), AMPERE) == (
        "gpu" if own == "windows" else "swiftshader"
    )


def test_each_launch_context_is_kept_on_its_own(tmp_path):
    b = gpu.Baselines(tmp_path)
    b.update("b1", {"gpu.hardware": True, "gpu.unmasked_renderer": UHD, "webgl.extensions": ["X"]})  # the build's
    b.update("b1", {"gpu.raster": {"x64-ml3": {}}})
    assert b.get("b1", "headless") == b.get("b1")  # no probe there yet: the build's own keys
    b.update("b1", {"gpu.hardware": False, "gpu.unmasked_renderer": WARP}, "desktop:rdp")
    b.update("b1", {"gpu.hardware": True, "gpu.unmasked_renderer": UHD}, "desktop:console")
    rdp, console = b.get("b1", "desktop:rdp"), b.get("b1", "desktop:console")
    assert rdp == {"gpu.raster": {"x64-ml3": {}}, "gpu.hardware": False, "gpu.unmasked_renderer": WARP}
    assert console["gpu.hardware"] is True and "webgl.extensions" not in console  # another context's values: none
    b.update("b1", {"webgl.extensions": ["Y"]}, "desktop:console")  # a verify run there merges its keys
    again = gpu.Baselines(tmp_path)  # a restart reads it back from disk
    assert again.get("b1", "desktop:console")["webgl.extensions"] == ["Y"] and again.context("b1", "nowhere") is None


def test_the_context_key_names_a_windows_sessions_connection(monkeypatch):
    windows = SimpleNamespace(session_protocol=lambda session=None: "rdp" if session == 2 else "console")
    import lds.platform

    monkeypatch.setitem(sys.modules, "lds.platform.windows", windows)
    monkeypatch.setattr(lds.platform, "windows", windows, raising=False)
    monkeypatch.setattr(manager, "sys", SimpleNamespace(platform="win32"))
    assert manager.gpu_context("desktop", desktop.Desktop("2")) == "desktop:rdp"
    assert manager.gpu_context("desktop", desktop.Desktop("1")) == "desktop:console"
    assert manager.gpu_context("display", None) == "display:console"
    assert manager.gpu_context("private", None) == "private" and manager.gpu_context("headless", None) == "headless"
    monkeypatch.setattr(manager, "sys", SimpleNamespace(platform="darwin"))
    assert manager.gpu_context("desktop", desktop.Desktop("gui/501")) == "desktop"


async def test_each_context_is_probed_where_its_sessions_run(monkeypatch):
    calls = []

    async def probe(path, display, timeout=45, how=None, env=None):
        calls.append((how, env))
        return {"gpu.hardware": True}

    monkeypatch.setattr(gpu, "probe", probe)
    linux = desktop.Desktop("c2", {"DISPLAY": ":1"})  # Linux: headed on the session's display
    assert await manager._probe_in(Path("chrome"), "desktop", linux) == {"gpu.hardware": True}
    await manager._probe_in(Path("chrome"), "headless", None)
    assert calls == [("display", {"DISPLAY": ":1"}), ("headless", None)]

    started = []

    class Relayed:  # a Windows or macOS desktop session: the module through its relay, headless there
        returncode = None

        def __init__(self):
            self.stdout = SimpleNamespace(readline=self.readline)

        async def readline(self):
            return json.dumps({"gpu.hardware": True, "gpu.unmasked_renderer": UHD}).encode() + b"\n"

        async def wait(self):
            self.returncode = 0
            return 0

        def kill(self):
            raise AssertionError("it exits by itself")

    async def open_pipes(session, argv, env, cwd=None):
        started.append((session, argv[1:], cwd))
        return Relayed()

    monkeypatch.setattr(desktop, "open_pipes", open_pipes)
    seen = await manager._probe_in(Path("chrome"), "desktop:console", desktop.Desktop("1"))
    assert seen["gpu.unmasked_renderer"] == UHD and len(calls) == 2
    assert started == [("1", ["-m", "lds.runtime.browser.gpu", "chrome", "headless"], desktop.BACKEND)]


def test_the_module_reports_the_probe_on_stdout(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(gpu, "CAPS_PAGE", tmp_path / "unbuilt.html")  # the stand-in logs no caps page's line
    line = 'LDS-GPU-PROBE{"vendor":"Google Inc. (NVIDIA Corporation)","renderer":"' + NVIDIA_GL + '","sampled":[255,0,0,255]}'
    chrome = stand_in(tmp_path / "chrome", FAKE_CHROME.format(args=str(tmp_path / "args"), line=line))
    assert gpu.main([str(chrome), "headless"]) == 0
    seen = json.loads(capsys.readouterr().out)
    assert seen["gpu.hardware"] is True and seen["gpu.probe"] == "headless"


def test_software_renderers_include_windows_basic_render_driver():
    assert gpu.is_software(WARP) and gpu.is_software("ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero)))")
    assert not gpu.is_software(UHD) and not gpu.is_software("ANGLE (NVIDIA, NVIDIA GeForce RTX 4090 (0x2684) D3D11)")


def test_the_doctor_names_the_rds_policy_in_an_rdp_session():
    status, _message, hint = gpu.doctor_check({"gpu.hardware": False, "gpu.unmasked_renderer": WARP}, context="desktop:rdp")
    assert status == "warning" and "bEnumerateHWBeforeSW=1" in hint
    assert "bEnumerateHWBeforeSW" not in gpu.doctor_check(NO_GPU, context="headless")[2]


def test_rendering_and_vendor_mismatch(linux_gpu_host):
    assert gpu.rendering("swiftshader", AMPERE) == "SwiftShader (software)"
    assert gpu.rendering("gpu", AMPERE) == NVIDIA_GL and gpu.rendering("disabled", AMPERE) == "WebGL off"
    assert [gpu.gpu_vendor(r) for r in (UHD, NVIDIA_GL, WARP, "Apple GPU", "Mesa Intel(R) UHD Graphics 770")] == [
        "intel", "nvidia", None, "apple", "intel"]  # fmt: skip
    assert gpu.vendor_mismatch(UHD, AMPERE) == ("intel", "nvidia") and gpu.vendor_mismatch(NVIDIA_GL, AMPERE) is None
    assert gpu.vendor_mismatch(UHD, NO_GPU) is None  # SwiftShader names no vendor of its own
    feats = ["webgl_identity", "webgl_caps"]
    device = Env(webgl_identity={"mode": "device", "unmasked_vendor": "Google Inc. (Intel)", "unmasked_renderer": UHD})
    codes = {i["code"]: i["level"] for i in validate(device, ctx(feats, gpu_baseline=AMPERE)).issues}
    assert codes["host_gpu_vendor"] == "warning"
    assert "host_gpu_vendor" not in {i["code"] for i in validate(device, ctx(feats, gpu_baseline=NO_GPU)).issues}
    windows = Env(user_agent=WIN_UA, platform="Win32", webgl="gpu")  # this Linux host's GPU chosen: a warning
    assert "host_gpu_rendering" in {i["code"] for i in validate(windows, ctx(feats, gpu_baseline=AMPERE)).issues}
    auto = validate(windows.model_copy(update={"webgl": "auto"}), ctx(feats, gpu_baseline=AMPERE))
    swift = next(i for i in auto.issues if i["code"] == "webgl_swiftshader")
    assert swift["level"] == "info" and "presents windows" in swift["message"]


def test_webkit_renders_on_this_hosts_gpu_only_when_chosen():
    feats = {"webgl_swiftshader", "webgpu_swiftshader"}
    assert webkit.engine_env({}, features=feats)["LDS_WEBGL_SWIFTSHADER"] == "1"  # the earlier rule, the default
    assert webkit.engine_env({"webgl": "auto"}, features=feats)["LDS_WEBGL_SWIFTSHADER"] == "1"
    on_gpu = webkit.engine_env({"webgl": "gpu"}, features=feats)
    assert "LDS_WEBGL_SWIFTSHADER" not in on_gpu and "LDS_SWIFTSHADER_LIMITS" not in on_gpu  # the port's stock GL
    assert webkit.webgl_rendering({}, feats) == "SwiftShader (software)"
    assert webkit.webgl_rendering({"webgl": "gpu"}, feats).startswith("this host's GPU")


def test_device_lab_safari_on_a_mac_with_a_gpu_takes_it():
    """A WebKit session decides it in Device Lab (no launch does again): a Mac's Safari on a Mac's GPU, a Windows
    host's or a GPU-less Mac's on SwiftShader."""
    safari = {"s": DeviceSnapshotDoc.model_validate(json.loads((FIXTURES / "macos_safari_m1.json").read_text()))}
    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": ["webgl_caps"]}
    metal = {"gpu.hardware": True, "gpu.unmasked_renderer": "ANGLE (Apple, ANGLE Metal Renderer: Apple M5 Pro)"}
    prof = LabProfileCreate(name="p", source_snapshot_id="s")
    for os_name, baseline, on_gpu in (("macos", metal, True), ("windows", dict(AMPERE), False),
                                      ("macos", dict(NO_GPU), False)):  # fmt: skip
        host = HostInfo(os_name, build, True, {"Helvetica"}, baseline, webkit=True)
        env = resolve(prof, safari, host).env.model_dump(mode="json")
        assert webkit.webgl_software(env, {"webgl_swiftshader"}) is not on_gpu, (os_name, baseline)


def test_device_lab_gpu_chosen_draws_on_one_only_where_there_is_one():
    """GPU rendering gpu of a WebKit session: this host's GPU only where the launch context has one (else WebKit's
    stock backend is Mesa's software GL under Safari's strings: SwiftShader and webgl_no_gpu), another OS's with
    host_gpu_rendering. WebGL auto of another OS's profile stays auto, the launch decides it the same."""
    safari = {"s": DeviceSnapshotDoc.model_validate(json.loads((FIXTURES / "macos_safari_m1.json").read_text()))}
    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": ["webgl_caps"]}
    metal = {"gpu.hardware": True, "gpu.unmasked_renderer": "ANGLE (Apple, ANGLE Metal Renderer: Apple M5 Pro)"}
    uhd = {"gpu.hardware": True, "gpu.unmasked_renderer": UHD}
    chosen = LabProfileCreate(name="p", source_snapshot_id="s", configuration_settings={"webgl": {"backend": "gpu"}})
    feats = frozenset({"webgl_swiftshader"})
    for os_name, baseline, on_gpu, warns in (("macos", metal, True, set()), ("windows", uhd, True, {"host_gpu_rendering"}),
                                             ("linux", dict(NO_GPU), False, {"webgl_no_gpu"}),
                                             ("macos", None, False, {"webgl_no_gpu"})):  # fmt: skip
        host = HostInfo(os_name, build, True, {"Helvetica"}, baseline, webkit=True, webkit_features=feats)
        r = resolve(chosen, safari, host)
        assert webkit.webgl_software(r.env.model_dump(mode="json"), feats) is not on_gpu, (os_name, baseline)
        codes = {i.code for i in r.issues} & {"host_gpu_rendering", "webgl_no_gpu"}
        assert codes == warns, (os_name, baseline)
        row = next(x for x in r.rows if x.parameter == "gpu.backend")
        assert row.plan == "APPLY" and row.mechanism == "NATIVE (LDS patch)", row  # 0071's switch, not UNSUPPORTED
        assert row.requested == ("gpu" if on_gpu else "swiftshader")
        assert on_gpu or "no GPU renders WebGL" in row.reason
    chrome = {"s": DeviceSnapshotDoc.model_validate(json.loads((FIXTURES / "windows_chrome_nvidia.json").read_text()))}
    auto = LabProfileCreate(name="p", source_snapshot_id="s")
    for baseline, why in ((dict(NO_GPU), "no GPU renders WebGL"), (metal, "GPU is no windows device's")):
        r = resolve(auto, chrome, HostInfo("macos", build, True, {"Arial"}, baseline))
        row = next(x for x in r.rows if x.parameter == "gpu.backend")
        assert r.env.webgl == "auto" and row.requested == "swiftshader" and why in row.reason, row
