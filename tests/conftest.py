from __future__ import annotations

import functools
import os
import shutil
import socket
import socketserver
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

import lds
from lds.api.app import create_app
from lds.core.config import Settings
from lds.core.container import Container
from lds.diagnostics.testlab import TestLab
from lds.runtime.browser.discovery import candidate_paths

# The ports above 1023 that browsers refuse to load (the Fetch standard's list): a test server asking for any free port
# never gets one of them
BLOCKED_PORTS = {1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566, *range(6665, 6670), 6679, 6697, 10080}
_server_bind = socketserver.TCPServer.server_bind


def _bind_to_a_loadable_port(self: socketserver.TCPServer) -> None:
    wanted = self.server_address
    _server_bind(self)
    while wanted[1] == 0 and self.server_address[1] in BLOCKED_PORTS:
        self.socket.close()
        self.socket, self.server_address = socket.socket(self.address_family, self.socket_type), wanted
        _server_bind(self)


socketserver.TCPServer.server_bind = _bind_to_a_loadable_port

# The runtime host and other `python -m lds...` children import the code under test, not whatever copy the venv's
# editable install points at (a stale one made every host reject today's environment fields)
_BACKEND = str(Path(lds.__file__).resolve().parents[1])
os.environ["PYTHONPATH"] = os.pathsep.join(p for p in (_BACKEND, os.environ.get("PYTHONPATH", "")) if p)

ADMIN = ("admin", "correct horse battery")
# a profile on a lab network nothing locates (no geolocation in the test): its own place, not the exit's, which a
# start that follows the exit would leave to the fallback with a warning (BrowserRuntimeManager.located_exit)
UNLOCATED = {"follow_exit": False}
UNLOCATED_LAB = {"browser": UNLOCATED}  # a Device Lab profile's configuration_settings for the same


def schema_env(**env: object) -> dict[str, object]:
    """`env` over the schema defaults of every protection POST /profiles turns on for a new profile (NEW_PROFILE_ENV):
    for a test about one setting, on a fake build without the features the others need."""
    from lds.schemas.environment import BrowserEnvironmentConfig
    from lds.services.profiles import NEW_PROFILE_ENV

    fields = BrowserEnvironmentConfig.model_fields
    return {**{k: fields[k].get_default() for k in NEW_PROFILE_ENV}, **env}


# The build the LDS Chromium tests use: the one the lane names (LDS_NATIVE_CHROME, else LDS_CHROMIUM), else the
# deployed build (DEVELOPMENT.md)
DEPLOYED_CHROME = "/opt/lds-chromium-159.0.8154.112/chrome"
NATIVE_CHROME = os.environ.get("LDS_NATIVE_CHROME") or os.environ.get("LDS_CHROMIUM") or DEPLOYED_CHROME


def lds_build_json(chrome: str | Path) -> Path:
    """A build's lds-build.json: beside its binary, or beside a macOS app bundle (discovery.manifest_path)."""
    from lds.runtime.browser.discovery import manifest_path

    return manifest_path(Path(chrome))


def _session_gpu_flags() -> list[str]:
    """SwiftShader for tests that launch a build themselves on Windows without an interactive desktop (a service, an
    SSH session), as on a host without a GPU: their numbers are SwiftShader's on every host; elsewhere Chromium's own
    fallback to it where the host has no usable GPU (an opt-in from Chromium 159 on). LDS itself probes each
    launch context and renders on its GPU where that has one (gpu.webgl_backend); in session 0 the
    GPU process once lost its context at start now and then (3 of 120 runs, then 0 of 20)."""
    if sys.platform != "win32":  # Chromium's own software fallback, as a session's (emulation: WebGL gpu or auto)
        return ["--enable-unsafe-swiftshader"]
    from lds.platform import windows

    if windows.interactive_desktop():
        return ["--enable-unsafe-swiftshader"]
    return ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--disable-features=SkiaGraphite"]


SESSION_GPU_FLAGS = _session_gpu_flags()


def _session_headless_flags() -> list[str]:
    """For tests that launch a build headless with --dump-dom themselves: on Windows without an interactive desktop
    Chrome's sandboxed network service dies at start (USER32 does not initialize in its sandbox; stock Chrome's too,
    seen with Chrome for Testing 158) and --dump-dom never returns. An LDS session survives it (the service
    has restarted by its first navigation); here it runs unsandboxed. The build must not be one the sandbox cannot read
    (its install directory's ACL), which hid this."""
    if sys.platform != "win32":  # Chromium's own software fallback, as a session's (emulation: WebGL gpu or auto)
        return ["--enable-unsafe-swiftshader"]
    from lds.platform import windows

    return [] if windows.interactive_desktop() else ["--disable-features=NetworkServiceSandbox"]


SESSION_HEADLESS_FLAGS = _session_headless_flags()


@pytest.fixture(autouse=True)
def _no_os_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never write to the developer's login keyring: `secrets_backend = auto` resolves to master.key."""
    try:
        from keyring.backends import fail
    except ImportError:  # extra not installed: usable_keyring() is None anyway
        return
    monkeypatch.setattr("keyring.core._keyring_backend", fail.Keyring())


@pytest.fixture(autouse=True)
def _no_desktop_session(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test finds this user's desktop session (a container of its own Settings too): no browser window opens on a
    desktop a person uses, but in a test marked desktop (opt-in, tests/integration/test_desktop_session.py)."""
    from lds.platform import desktop

    if not request.node.get_closest_marker("desktop"):
        monkeypatch.setattr(desktop, "find", lambda: None)


@pytest.fixture(autouse=True)
def _host_zone_and_ipv6(monkeypatch: pytest.MonkeyPatch) -> None:
    """Validation does not depend on the test machine: its zone (UTC on a server) and its IPv6 are pinned; the tests of
    those warnings set them themselves."""
    from lds.services import consistency

    monkeypatch.setattr(consistency, "host_timezone", lambda: "Europe/Berlin")
    monkeypatch.setattr(consistency, "host_has_global_ipv6", lambda: False)


@pytest.fixture
def x86_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """An x86-64-v3 host (AVX2 and FMA, no AVX-512), whatever CPU runs the test: the device class rows (raster, libm,
    WebAudio paths) of a test that models a Linux or Windows PC (an arm64 Mac has no x86 flags)."""
    from lds.runtime.browser import emulation

    monkeypatch.setattr(emulation, "host_cpu_flags", lambda: frozenset({*emulation._ML3, "avx", "sse4_1"}))
    monkeypatch.setattr(emulation.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(emulation, "ARM_HOST", False)


@pytest.fixture
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """emulation's flags as on a Linux PC, whatever OS runs the test: there a profile without a declared OS (a Linux
    identity) keeps Chrome's PlatformAudioEncoder default, which a Windows or Mac host turns off (Linux has no AAC)."""
    from lds.runtime.browser import emulation

    monkeypatch.setattr(emulation.sys, "platform", "linux")


@pytest.fixture
def linux_gpu_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """lds.runtime.browser.gpu runs as on a Linux PC, whatever OS runs the test: a profile without a declared OS is no
    Mac's (no Apple bucket) and the host GPU counts in a Windows session without a desktop (an SSH run). Only gpu's
    view of the host changes (gpu.sys); a test of another host sets gpu.sys.platform."""
    from types import SimpleNamespace

    from lds.runtime.browser import gpu

    monkeypatch.setattr(gpu, "sys", SimpleNamespace(platform="linux"))


@pytest.fixture(autouse=True)
def _no_variations_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never fetch Google's variations seed (lds.services.variations): a Chrome identity starts without one, as
    a fresh Chrome before its first fetch; the tests of the seed put theirs in place."""
    from lds.core.errors import LdsError
    from lds.services import variations

    async def refuse(*_a: object, **_k: object) -> tuple[bytes, str]:
        raise LdsError("seed_failed", "tests do not fetch the variations seed")

    monkeypatch.setattr(variations, "fetch_seed", refuse)


AS_ROOT = "Chromium tests run as a regular user (sandbox); see DEVELOPMENT.md"


def stand_in(path: Path, script: str) -> Path:
    """An executable at `path` (Windows: `path`.cmd) that runs the Python `script` with this interpreter: a #! script
    on POSIX; on Windows a batch file beside it, as CreateProcess runs only an .exe or one."""
    if sys.platform == "win32":
        path.with_suffix(".py").write_text(script, encoding="utf-8")
        path = path.with_suffix(".cmd")
        path.write_text(f'@"{sys.executable}" "{path.with_suffix(".py")}" %*\n', encoding="utf-8")
        return path
    path.write_text(f"#!{sys.executable}\n{script}", encoding="utf-8")
    path.chmod(0o700)
    return path


def as_root() -> bool:
    """uid 0 on a POSIX host (Windows has no uid)."""
    return getattr(os, "geteuid", lambda: -1)() == 0


def pytest_configure(config: pytest.Config) -> None:
    """macOS: tmp_path under /tmp, not $TMPDIR (/var/folders/...), whose length leaves a test's unix socket over the
    104 bytes of sun_path."""
    if sys.platform == "darwin" and not config.option.basetemp:
        import tempfile

        tempfile.tempdir = "/tmp"  # pytest makes its own private pytest-of-<user> under it


def pytest_runtest_setup(item: pytest.Item) -> None:
    """A test marked chromium skips as root, also one that has LDS launch the build: it would exit at start."""
    if item.get_closest_marker("chromium") and as_root():
        pytest.skip(AS_ROOT)


def chromium_or_skip() -> None:
    """Skips without an LDS build; returns no path: a test names its build (NATIVE_CHROME) or lets LDS pick it, as the
    first found would be the live service's /opt build, not the newest."""
    if as_root():
        pytest.skip(AS_ROOT)
    if not candidate_paths([Path(p)] if (p := os.environ.get("LDS_NATIVE_CHROME")) else []):  # e.g. a candidate
        pytest.skip("no Chromium build on this machine")


_GPU_BASELINES: dict[str | None, dict] = {}


async def record_gpu_baseline(container: Container) -> None:
    """What the registration probe (off in `settings`) records for the default build: its WebGL on this machine, so
    WebGL auto picks SwiftShader on a GPU-less host as on a server, and each raster class's CPU canvas. Probed once per
    binary per test session."""
    from lds.models.orm import Profile
    from lds.runtime.browser import gpu
    from lds.runtime.browser.manager import _raster_arches, display_available

    build = await container.browsers.resolve_build(Profile())
    sha = (build.lds_patch or {}).get("chrome_sha256")
    if sha not in _GPU_BASELINES:
        seen = await gpu.probe(Path(build.path), display_available())
        assert seen, "the probe page did not report"
        if arches := _raster_arches(build):  # what each raster class draws (Device Lab picks the capture's)
            seen["gpu.raster"] = await gpu.raster_probe(Path(build.path), arches)
        _GPU_BASELINES[sha] = seen | {"gpu.sha256": sha}
    container.browsers.gpu.update(build.id, _GPU_BASELINES[sha])


def chrome_refuses(chrome: Path, *switches: str) -> bool:
    """A build with switch_validation (patch 0014) exits 64 with an `LDS: --lds-...` line, before loading anything,
    when a --lds-* switch is unknown or malformed."""
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory(prefix="lds-refuse-") as profile:
        r = subprocess.run(
            [str(chrome), "--headless", "--no-first-run", f"--user-data-dir={profile}", "--dump-dom", *switches,
             "about:blank"],
            capture_output=True, text=True, timeout=120,
        )  # fmt: skip
    return r.returncode == 64 and "LDS: --lds-" in r.stderr and r.stdout == ""


def no_webkitgtk() -> bool:
    """This host has no WebKitGTK at all (GI bindings, xvfb): the WebKit tests skip. A stock WebKitGTK is not that."""
    from lds.runtime import webkit

    return webkit.status()[0] == "missing"


def stock_webkit_or_skip() -> str:
    """LDS_STOCK_WEBKIT_LIB: a directory holding the distribution's libwebkit2gtk-4.1.so.0, for the checks that the
    backend refuses it. LDS is never compared with the stock library."""
    stock = os.environ.get("LDS_STOCK_WEBKIT_LIB")
    if not stock or not (Path(stock) / "libwebkit2gtk-4.1.so.0").exists():
        pytest.skip("set LDS_STOCK_WEBKIT_LIB to a directory holding the stock libwebkit2gtk-4.1.so.0")
    return stock


# The name a test gives a loopback echo it reaches through a WebKit session's proxy: Network.framework (the Cocoa port)
# never sends localhost or a loopback address to the proxy (the runner refuses them, runner_mac.LOCAL_HOSTS), a
# *.localhost name it does, and the proxy's curl resolves that to loopback itself (RFC 6761).
LOOPBACK_NAME = "lds-echo.localhost" if sys.platform == "darwin" else "localhost"


def is_web_process(name: str | None) -> bool:
    """A WebKit web process by its process name: WebKitGTK's (Linux's comm keeps 15 characters), the Windows port's
    WebKitWebProcess.exe, the Cocoa port's XPC service (com.apple.WebKit.WebContent, .Development in LDS's build)."""
    return (name or "").startswith(("WebKitWebProces", "com.apple.WebKit.WebContent"))


def webkit_or_fail() -> None:
    """The WebKit backend needs the LDS WebKitGTK prefix (/opt/lds-webkitgtk-*, or LDS_WEBKIT_PREFIX): a test that
    runs it fails with the reason when there is none or it is stock (never a silent skip) and skips only without
    WebKitGTK."""
    from lds.runtime import webkit

    state, why = webkit.status()
    if state == "missing":
        pytest.skip(why)
    if state != "ok":
        pytest.fail(why, pytrace=False)


@pytest.fixture
def webkit_engine() -> None:
    """For tests that run the WebKit backend: see webkit_or_fail."""
    webkit_or_fail()


@functools.cache
def open_fonts_cache() -> Path | None:
    """Windows and macOS have no Android font (Linux's tests take fonts-noto-core's), and an Android profile without
    one does not start: AOSP's open fonts and the Linux desktop's (`lds fonts fetch android desktop`: the fixtures'
    devices are Linux captures), fetched once into this cache
    (LDS_TEST_OPEN_FONTS, default ~/.cache/lds-test-open-fonts), go into each test's font library. None on Linux, or
    when the fetch fails (the Android tests then say android_fonts_missing)."""
    if sys.platform not in ("win32", "darwin"):
        return None
    import asyncio
    import concurrent.futures

    from lds.devicelab import open_fonts
    from lds.devicelab.fonts import FontLibrary

    root = Path(os.environ.get("LDS_TEST_OPEN_FONTS") or Path.home() / ".cache" / "lds-test-open-fonts")
    library = FontLibrary(root)
    try:  # in a thread of its own: no event loop of the test's runs there
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            pool.submit(asyncio.run, open_fonts.fetch(library, ["android", "desktop"])).result()
    except Exception as e:  # a host without the network still runs every other test
        print(f"open fonts not fetched for the tests: {e}", file=sys.stderr)
        return None
    return library.dir


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # gpu_probe off: no test container runs the /opt builds at start; a test that needs a baseline records one
    # desktop_session off: today's display modes (no window in the user's desktop session from an SSH or CI run)
    s = Settings(data_dir=tmp_path / "data", port=8765, max_parallel_browsers=4, start_timeout_s=60,
                 min_free_disk_mb=10, min_free_ram_mb=64, gpu_probe=False, desktop_session=False)
    if (cache := open_fonts_cache()) is not None:  # hard links (a copy across volumes): the test may delete its own
        library = s.data_dir / "fonts"
        library.mkdir(parents=True)
        for font in cache.iterdir():
            if font.is_file() and not font.name.startswith("."):
                try:
                    os.link(font, library / font.name)
                except OSError:
                    shutil.copyfile(font, library / font.name)
    return s


@pytest.fixture
async def container(settings: Settings) -> AsyncIterator[Container]:
    c = Container(settings)
    await c.start()
    try:
        yield c
    finally:
        await c.browsers.stop_all()
        await c.stop()
        # A server keeps its run directory (profiles outlive it); a finished test does not need it.
        import shutil

        from lds.core.paths import run_dir

        shutil.rmtree(run_dir(settings.data_dir), ignore_errors=True)


@pytest.fixture
async def api(container: Container) -> AsyncIterator[httpx.AsyncClient]:
    """Client authenticated with the CLI token (bearer: no CSRF needed)."""
    app = create_app(container, manage_lifecycle=False)
    token = (container.settings.data_dir / "cli-token").read_text().strip()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765/api/v1",
                                 headers={"Authorization": f"Bearer {token}"}, timeout=120) as client:
        yield client


@pytest.fixture
async def anon(container: Container) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(container, manage_lifecycle=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765/api/v1",
                                 timeout=60) as client:
        yield client


def free_port() -> int:
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = int(s.getsockname()[1])
        if port not in BLOCKED_PORTS:
            return port


@pytest.fixture
async def live_server(container: Container) -> AsyncIterator[str]:
    """The real uvicorn server on a free port, in the test's event loop."""
    import asyncio

    import uvicorn

    container.settings.port = free_port()
    app = create_app(container, manage_lifecycle=False)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=container.settings.port, log_config=None,
                                           timeout_graceful_shutdown=10))  # as `lds serve`'s
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    yield f"127.0.0.1:{container.settings.port}"
    server.should_exit = True
    await task


async def allow_local_destinations(api: httpx.AsyncClient) -> None:
    """The test lab listens on loopback: profile gateways, WebKit routes and UDP relays refuse local destinations by
    default (Settings → Network, block_local_destinations), so a test that reaches the lab through them allows them."""
    current = (await api.get("/networks/settings")).json()  # PUT replaces them all: keep the others
    r = await api.put("/networks/settings", json={**current, "block_local_destinations": False})
    assert r.status_code == 200, r.text


@pytest.fixture
async def lab() -> AsyncIterator[TestLab]:
    lab = TestLab()
    yield lab
    await lab.stop()


# Safari's TURN over TLS (Network.framework: no ALPN, SNI for a name only), as Safari on macOS sends it:
# what WebKit 0083 makes the session's relay send on GTK and Windows
SAFARI_TURN_JA4 = {"name": "t13d201200_a09f3c656075_7f0f34a4126d", "ip": "t13i201100_a09f3c656075_7f0f34a4126d"}


def tls_turn_server(host: str, cert: tuple[bytes, bytes], hellos: list[bytes], tmp: Path) -> int:
    """A TURN server over TLS on `host` for one connection: keeps its ClientHello in `hellos`, completes the handshake
    with `cert` (PEM certificate, key) if the client accepts it and answers each read upper-cased. Its port."""
    import socket
    import ssl
    import struct
    import threading
    import time

    pem = tmp / f"turn-leaf-{len(hellos)}-{os.urandom(4).hex()}.pem"
    pem.write_bytes(cert[0] + cert[1])
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(pem)
    srv = socket.create_server((host, 0))

    def serve() -> None:
        conn, _ = srv.accept()
        srv.close()
        conn.settimeout(20)
        with conn:
            head = conn.recv(5, socket.MSG_PEEK)
            if len(head) == 5:
                size, deadline = 5 + struct.unpack("!H", head[3:5])[0], time.monotonic() + 10
                while len(peek := conn.recv(size, socket.MSG_PEEK)) < size and time.monotonic() < deadline:
                    time.sleep(0.01)
                hellos.append(peek)
            try:
                with ctx.wrap_socket(conn, server_side=True) as tls:
                    while data := tls.recv(65536):
                        tls.sendall(data.upper())
            except OSError:  # ssl.SSLError among them: the client refused the certificate
                pass

    threading.Thread(target=serve, daemon=True).start()
    return srv.getsockname()[1]
